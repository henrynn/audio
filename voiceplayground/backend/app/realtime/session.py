"""Runs one realtime comparison session: N engines fed the same audio at the same pace."""
from __future__ import annotations

import asyncio
import time
from pathlib import Path

from .. import storage
from ..auth import SCOPES, entra_token
from ..engines.base import EngineError
from ..engines.registry import get_registry
from ..metrics.realtime_score import score_realtime
from ..models import Attempt, RealtimeResult, Run
from .base import RealtimeEngine, SessionContext
from .pcm import commit_schedule, energy_vad, load_wav_mono, resample, to_pcm16

OPEN_TIMEOUT_S = 25


class SessionControl:
    """Pause / resume / stop requests from the UI for one streaming session.

    Pausing stops sending audio entirely (no silence padding, which would shift audio
    positions against the engines' own offsets). Latencies stay correct because they are
    measured against the recorded send time of each chunk.
    """

    def __init__(self) -> None:
        self.running = asyncio.Event()
        self.running.set()
        self.stop = False

    def pause(self) -> None:
        self.running.clear()

    def resume(self) -> None:
        self.running.set()

    def request_stop(self) -> None:
        self.stop = True
        self.running.set()  # wake a paused pacer


CONTROLS: dict[str, SessionControl] = {}


def prepare_session(run: Run) -> dict[int, bytes]:
    """Decode audio, run VAD, build the commit schedule. Returns PCM16 per sample rate."""
    assert run.realtime is not None
    x, sr = load_wav_mono(Path(run.audio["path"]))
    s = run.realtime
    s.sample_rate = sr
    s.audio_ms = len(x) / sr * 1000
    x16 = resample(x, sr, 16000)
    s.vad_segments = [(round(a, 1), round(b, 1)) for a, b in energy_vad(x16, 16000)]
    s.onset_ms = s.vad_segments[0][0] if s.vad_segments else 0.0
    o = s.options
    s.commits = [(c.at_ms, c.speech_end_ms) for c in commit_schedule(
        s.vad_segments, s.audio_ms, o.commit_mode, o.commit_delay_ms, o.interval_ms)]
    return {16000: to_pcm16(x16), 24000: to_pcm16(resample(x, sr, 24000))}


def snapshot_realtime(run: Run) -> Run:
    """Metrics for a stream in progress, computed on a copy (the live run is not modified)."""
    assert run.realtime is not None
    snap = run.model_copy(deep=True)
    for er in snap.engines:
        er.metrics = score_realtime(er, snap.realtime, snap.reference, snap.normalization, live=True,
                                   speakers=snap.audio.get("speakers"))
    return snap


def rescore_realtime(run: Run) -> None:
    assert run.realtime is not None
    for er in run.engines:
        er.metrics = score_realtime(er, run.realtime, run.reference, run.normalization,
                                    speakers=run.audio.get("speakers"))


async def execute_realtime(run: Run) -> None:
    assert run.realtime is not None
    s, o = run.realtime, run.realtime.options
    loop = asyncio.get_running_loop()
    reg = get_registry()
    run.status = "running"

    pcm = await asyncio.to_thread(prepare_session, run)
    await asyncio.to_thread(storage.save_run, run)

    # ---- open every engine concurrently
    live: list[tuple[int, RealtimeEngine, SessionContext]] = []

    async def open_one(i: int) -> None:
        er = run.engines[i]
        att = Attempt(index=0, status="running", rt=RealtimeResult())
        er.attempts = [att]
        er.status = "running"
        eng: RealtimeEngine = reg.new_instance(er.engine_id)
        att.rt.sample_rate = eng.sample_rate
        ctx = SessionContext(loop, att.rt, s.vad_segments, run.reference, s.audio_ms)
        res = eng.resource
        if res is not None and res.auth == "entra":
            # token acquisition (first DefaultAzureCredential call can take seconds) isn't session setup
            t_auth = time.perf_counter()
            try:
                await entra_token(SCOPES[res.kind])
            except Exception as e:
                att.status, att.error, er.status = "error", f"Entra token: {e}", "error"
                ctx.emit("error", att.error)
                return
            auth_ms = (time.perf_counter() - t_auth) * 1000
        else:
            auth_ms = None
        t = time.perf_counter()
        try:
            await asyncio.wait_for(eng.open(ctx, er.params), OPEN_TIMEOUT_S)
            att.rt.request_summary = {**eng.summary(), "connect_ms": (time.perf_counter() - t) * 1000,
                                      "auth_ms": auth_ms}
            live.append((i, eng, ctx))
        except Exception as e:
            msg = str(e) if isinstance(e, EngineError) else f"{type(e).__name__}: {e}"
            att.status, att.error, er.status = "error", msg, "error"
            ctx.emit("error", msg)
            await eng.close()

    await asyncio.gather(*(open_one(i) for i in range(len(run.engines))))

    # ---- stream
    chunk_ms = o.chunk_ms
    n_chunks = max(1, int(-(-s.audio_ms // chunk_ms)))
    slices = {sr: (sr * chunk_ms // 1000) * 2 for sr in pcm}  # bytes per chunk per rate
    commits = list(s.commits)
    ci = 0
    t0 = time.perf_counter()
    for _, _, ctx in live:
        ctx.t0 = t0
        # re-base events stamped during open (connected etc.) to the stream clock
        for ev in ctx.result.events:
            ev.t_ms -= (t0 - ctx._t_open) * 1000
    s.started = True
    send_times: list[float] = []
    s.send_times = send_times
    ctl = CONTROLS.setdefault(run.id, SessionControl())
    paused_s = 0.0  # total pause time, shifts the pacing schedule

    def wall_ms() -> float:
        return (time.perf_counter() - t0) * 1000

    for k in range(n_chunks):
        if not ctl.running.is_set():
            t_p = time.perf_counter()
            s.paused = True
            s.pauses.append([wall_ms(), None])
            await ctl.running.wait()
            paused_s += time.perf_counter() - t_p
            s.pauses[-1][1] = wall_ms()
            s.paused = False
        if ctl.stop:
            s.stopped_at_ms = min(s.audio_ms, k * chunk_ms)
            break
        if o.speed > 0:
            target = t0 + paused_s + (k + 1) * chunk_ms / 1000 / o.speed  # chunk k is complete at its end time
            delay = target - time.perf_counter()
            if delay > 0:
                await asyncio.sleep(delay)
        else:
            await asyncio.sleep(0)
        end_ms = min(s.audio_ms, (k + 1) * chunk_ms)
        for _, eng, _ in live:
            b = slices[eng.sample_rate]
            await eng.push(pcm[eng.sample_rate][k * b:(k + 1) * b], end_ms)
        send_times.append(wall_ms())
        s.sent_audio_ms = end_ms
        while ci < len(commits) and commits[ci][0] <= end_ms + 1e-6:
            for _, eng, _ in live:
                if eng.needs_commit:
                    await eng.commit(commits[ci][1])
            ci += 1
    if s.stopped_at_ms is not None:
        # stopped early: finalize whatever was sent; it covers speech up to the stop point
        stop = s.stopped_at_ms
        speech_end = max([min(b, stop) for a, b in s.vad_segments if a < stop] or [stop])
        for _, eng, _ in live:
            if eng.needs_commit:
                await eng.commit(speech_end)
    else:
        for c in commits[ci:]:  # anything scheduled exactly at the end
            for _, eng, _ in live:
                if eng.needs_commit:
                    await eng.commit(c[1])
    CONTROLS.pop(run.id, None)

    # ---- drain
    tail = o.tail_timeout_ms / 1000

    async def finish_one(i: int, eng: RealtimeEngine, ctx: SessionContext) -> None:
        er = run.engines[i]
        try:
            await eng.finish(tail)
        except Exception as e:
            ctx.emit("error", f"{type(e).__name__}: {e}")
        finally:
            await eng.close()
            ctx.emit("closed")
        await asyncio.sleep(0)  # let thread-safe emits land
        att = er.attempts[0]
        att.status = "done" if any(ev.kind == "final" for ev in att.rt.events) else "error"
        if att.status == "error" and not att.error:
            errs = [ev.text for ev in att.rt.events if ev.kind == "error"]
            att.error = errs[0] if errs else "no final transcript received"
        er.status = att.status

    await asyncio.gather(*(finish_one(i, e, c) for i, e, c in live))
    run.status = "done" if any(er.status == "done" for er in run.engines) else "error"
    rescore_realtime(run)
    await asyncio.to_thread(storage.save_run, run)
