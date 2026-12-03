"""Live translation session over one WebSocket: the browser streams audio, the server fans it out.

Protocol
  client -> server  text  {"type":"start", ...spec}           first message (see StartSpec)
                    bytes PCM16 mono 16 kHz, any chunk size   microphone, or a file paced by the browser
                    text  {"type":"pause"} / {"type":"resume"}  client stopped / restarted sending
                    text  {"type":"end"}                        no more audio; finish and score
  server -> client  text  {"type":"ready", "run":..., "engines":[{key,index,label}]}
                    text  {"type":"event", "engine":key, "event":{...}}
                    bytes [engine index:uint8][seg:uint16 LE] + PCM16 16 kHz  synthesized translation audio
                    text  {"type":"done", "run_id":...} / {"type":"error", "message":...}
Timing: T(p) = arrival time of the chunk containing audio position p (backend clock).
"""
from __future__ import annotations

import asyncio
import json
import struct
import time
import uuid
import wave
from pathlib import Path
from typing import Any, Literal

import numpy as np
from fastapi import WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field

from .. import audio as audio_mod
from .. import settings, storage
from ..auth import SCOPES, entra_token
from ..engines.registry import get_registry
from ..metrics.translation_score import score_translation
from ..models import (Attempt, EngineRun, EngineRunRequest, NormalizationOptions, RealtimeResult,
                      RealtimeOptions, RealtimeSession, Run, TranslationSpec)
from ..realtime.pcm import StreamingVad, VadConfig, energy_vad, resample, to_pcm16
from ..realtime.session import rescore_realtime
from .base import OUT_RATE, TranslateContext

OPEN_TIMEOUT_S = 30
TAIL_TIMEOUT_S = 30


class StartSpec(BaseModel):
    mode: Literal["translate", "realtime"] = "translate"
    source: Literal["mic", "file"] = "mic"
    audio_id: str | None = None  # file source: the uploaded/sample audio being streamed by the browser
    audio_name: str = "Microphone"
    reference: str = ""  # source-language reference transcript
    reference_translation: str = ""
    source_language: str = "auto"
    target_language: str = "en"
    engines: list[EngineRunRequest]
    normalization: NormalizationOptions = Field(default_factory=NormalizationOptions)
    options: RealtimeOptions = Field(default_factory=RealtimeOptions)


def output_dir(run_id: str) -> Path:
    d = settings.DATA_DIR / "out" / run_id
    d.mkdir(parents=True, exist_ok=True)
    return d


def _write_wav(path: Path, pcm: bytes, rate: int = OUT_RATE) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)


def rescore_translation(run: Run) -> None:
    assert run.realtime is not None and run.translation is not None
    tr = run.translation
    for er in run.engines:
        er.metrics = score_translation(er, run.realtime, run.reference, tr.reference_translation,
                                       tr.target_language, run.normalization, tr.evaluation)


async def run_live_ws(ws: WebSocket, build_engine_runs, active: dict[str, Run]) -> None:
    await ws.accept()
    loop = asyncio.get_running_loop()
    send_q: asyncio.Queue[Any] = asyncio.Queue()

    async def sender():
        while (m := await send_q.get()) is not None:
            if isinstance(m, bytes):
                await ws.send_bytes(m)
            else:
                await ws.send_text(json.dumps(m, ensure_ascii=False))

    sender_task = asyncio.create_task(sender())
    run: Run | None = None
    live: list[tuple[int, Any, TranslateContext]] = []
    try:
        first = await ws.receive_text()
        spec = StartSpec.model_validate_json(first)
        engine_runs: list[EngineRun] = build_engine_runs(spec.engines, spec.mode)
        if spec.source == "file" and spec.audio_id:
            from ..main import _resolve_audio  # late import: avoid a cycle at module load

            info = _resolve_audio(spec.audio_id)
            audio = {k: info[k] for k in ("id", "name", "path", "size", "mime", "duration_ms")}
        else:
            audio = {"id": None, "name": spec.audio_name or "Microphone", "path": None, "size": 0,
                     "mime": "audio/wav", "duration_ms": None}
        run = Run(id=time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6], created_at=time.time(),
                  mode=spec.mode, status="running", audio=audio, reference=spec.reference,
                  normalization=spec.normalization, engines=engine_runs,
                  realtime=RealtimeSession(source="browser-file" if spec.source == "file" else "mic",
                                           options=spec.options.model_copy(update={"speed": 1, "chunk_ms": 20})),
                  translation=TranslationSpec(source_language=spec.source_language,
                                              target_language=spec.target_language,
                                              reference_translation=spec.reference_translation)
                  if spec.mode == "translate" else None)
        active[run.id] = run
        storage.save_run(run)
        s = run.realtime
        reg = get_registry()

        async def open_one(i: int) -> None:
            er = run.engines[i]
            att = Attempt(index=0, status="running", rt=RealtimeResult(sample_rate=OUT_RATE))
            er.attempts, er.status = [att], "running"
            eng = reg.new_instance(er.engine_id)
            att.rt.sample_rate = eng.sample_rate

            def on_event(ev, key=er.key):
                send_q.put_nowait({"type": "event", "engine": key, "event": ev.model_dump()})

            def on_audio(seg: int, pcm: bytes, idx=i):
                send_q.put_nowait(struct.pack("<BH", idx, seg & 0xFFFF) + pcm)

            # events are forwarded only after "ready" (which carries the pre-start ones, rebased)
            ctx = TranslateContext(loop, att.rt, source_language=spec.source_language,
                                   target_language=spec.target_language, on_event=None,
                                   on_audio=on_audio if spec.mode == "translate" else None)
            ctx.reference = spec.reference
            ctx.audio_ms = audio.get("duration_ms") or 0
            ctx.pending_on_event = on_event  # type: ignore[attr-defined]
            ctx.reference_source = spec.reference  # type: ignore[attr-defined]  (mock engine replays refs)
            ctx.reference_translation = spec.reference_translation  # type: ignore[attr-defined]
            ctx.expected_audio_ms = audio.get("duration_ms") or 0  # type: ignore[attr-defined]
            res = eng.resource
            try:
                if res is not None and res.auth == "entra":
                    await entra_token(SCOPES[res.kind])  # token fetch isn't session setup
                t = time.perf_counter()
                await asyncio.wait_for(eng.open(ctx, er.params), OPEN_TIMEOUT_S)
                att.rt.request_summary = {**eng.summary(), "connect_ms": (time.perf_counter() - t) * 1000}
                live.append((i, eng, ctx))
            except Exception as e:
                att.status, er.status = "error", "error"
                att.error = str(e) if str(e) else type(e).__name__
                ctx.emit("error", att.error)
                await eng.close()

        await asyncio.gather(*(open_one(i) for i in range(len(run.engines))))
        if not live:
            raise RuntimeError("no engine could be opened")

        t0 = time.perf_counter()
        for _, _, ctx in live:
            ctx.t0 = t0
            for ev in ctx.result.events:
                ev.t_ms -= (t0 - ctx._t_open) * 1000
        s.started = True
        pub = {k: v for k, v in run.model_dump().items() if k != "audio"} | {"audio": {**audio, "path": None}}
        await send_q.put({"type": "ready", "run": pub,
                          "engines": [{"key": run.engines[i].key, "index": i, "label": run.engines[i].label}
                                      for i, _, _ in sorted(live, key=lambda x: x[0])]})
        for _, _, ctx in live:
            ctx.on_event = ctx.pending_on_event  # type: ignore[attr-defined]

        src = bytearray()
        received_ms = 0.0
        vad = StreamingVad()
        committed_ms = 0.0
        committed_end = 0.0

        async def commit(at: float, end: float) -> None:
            nonlocal committed_ms, committed_end
            for _, eng, _ in live:
                if eng.needs_commit:
                    await eng.commit(end)
            s.commits.append((at, end))
            committed_ms, committed_end = at, end

        while True:
            msg = await ws.receive()
            if msg.get("type") == "websocket.disconnect":
                break
            if msg.get("bytes"):
                if s.paused:
                    continue
                pcm = msg["bytes"]
                if len(pcm) % 2:
                    raise ValueError("Audio chunks must contain complete PCM16 samples")
                src += pcm
                received_ms += len(pcm) / 32.0  # 16 kHz * 2 bytes = 32 bytes/ms
                by_rate = {16000: pcm}
                for _, eng, _ in live:
                    if eng.sample_rate not in by_rate:
                        x = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
                        by_rate[eng.sample_rate] = to_pcm16(resample(x, 16000, eng.sample_rate))
                    await eng.push(by_rate[eng.sample_rate], received_ms)
                s.send_times.append((time.perf_counter() - t0) * 1000)
                s.chunk_ends.append(received_ms)
                s.sent_audio_ms = received_ms
                if spec.mode == "realtime":
                    s.audio_ms = received_ms
                    vad.push(pcm)
                    s.vad_segments = vad.snapshot(received_ms)
                    s.onset_ms = s.vad_segments[0][0] if s.vad_segments else None
                    if s.options.commit_mode == "interval" and received_ms - committed_ms >= s.options.interval_ms:
                        await commit(received_ms, received_ms)
                    elif s.options.commit_mode == "vad":
                        for _, end in vad.segments:
                            if end > committed_end and received_ms >= end + s.options.commit_delay_ms:
                                await commit(received_ms, end)
                    await send_q.put({
                        "type": "progress",
                        "session": s.model_dump(exclude={"send_times", "chunk_ends"}),
                        "send_time": s.send_times[-1], "chunk_end": received_ms,
                    })
            elif msg.get("text"):
                ctl = json.loads(msg["text"]).get("type")
                now = (time.perf_counter() - t0) * 1000
                if ctl == "pause" and not s.paused:
                    s.paused = True
                    s.pauses.append([now, None])
                elif ctl == "resume" and s.paused:
                    s.paused = False
                    s.pauses[-1][1] = now
                elif ctl in ("end", "stop"):
                    if s.paused:
                        s.paused = False
                        s.pauses[-1][1] = now
                    if ctl == "stop" and audio.get("duration_ms") and received_ms < audio["duration_ms"] - 500:
                        s.stopped_at_ms = received_ms
                    break
                if spec.mode == "realtime":
                    await send_q.put({"type": "progress",
                                      "session": s.model_dump(exclude={"send_times", "chunk_ends"})})

        if spec.mode == "realtime" and received_ms > committed_ms:
            end = s.vad_segments[-1][1] if s.vad_segments else received_ms
            await commit(received_ms, end)

        # ---- drain engines
        async def finish_one(i: int, eng, ctx: TranslateContext) -> None:
            er = run.engines[i]
            try:
                await eng.finish(s.options.tail_timeout_ms / 1000 if spec.mode == "realtime" else TAIL_TIMEOUT_S)
            except Exception as e:
                ctx.emit("error", f"{type(e).__name__}: {e}")
            finally:
                await eng.close()
                ctx.emit("closed")
            await asyncio.sleep(0.05)  # thread-safe emits
            att = er.attempts[0]
            ok = (any(ev.kind in ("tgt_final", "final") for ev in att.rt.events)
                  and not any(ev.kind == "error" for ev in att.rt.events))
            att.status = er.status = "done" if ok else "error"
            if not ok and not att.error:
                errs = [ev.text for ev in att.rt.events if ev.kind == "error"]
                att.error = errs[0] if errs else "no transcript received"
            # store synthesized audio (concatenated in segment order) for playback / ASR-BLEU
            # arrival time + duration of every synthesized chunk (ms): exact playback simulation for EndOffset
            att.rt.request_summary["audio_chunks"] = [[round(t, 1), round(len(b) / 32.0, 1)] for t, _seg, b in ctx.audio_chunks]
            chunks = sorted(ctx.audio_chunks, key=lambda c: (c[1], c[0]))
            if chunks:
                _write_wav(output_dir(run.id) / f"{i}.wav", b"".join(c[2] for c in chunks))
                att.rt.request_summary["output_wav"] = f"{i}.wav"

        await asyncio.gather(*(finish_one(i, e, c) for i, e, c in live))
        live.clear()  # already closed

        # ---- source audio: keep mic recordings so runs can be replayed / re-evaluated
        s.audio_ms = received_ms
        x = np.frombuffer(bytes(src), dtype="<i2").astype(np.float32) / 32768.0
        # finer pause detection than ASR sessions: fluent speech rarely pauses for 350 ms, and the
        # segment-latency fallback needs every short pause as a reference point
        s.vad_segments = (vad.snapshot(received_ms) if spec.mode == "realtime" else
                          [(round(a, 1), round(b, 1)) for a, b in energy_vad(x, 16000, VadConfig(min_silence_ms=200))])
        s.onset_ms = s.vad_segments[0][0] if s.vad_segments else 0.0
        if spec.source != "file" and src:
            p = settings.AUDIO_DIR / f"mic-{run.id}.wav"
            _write_wav(p, bytes(src), 16000)
            run.audio = audio_mod.describe(p, name=f"Microphone {time.strftime('%H:%M:%S')}", audio_id=f"mic-{run.id}")
        run.status = "done" if any(er.status == "done" for er in run.engines) else "error"
        if spec.mode == "realtime":
            rescore_realtime(run)
        else:
            rescore_translation(run)
        storage.save_run(run)
        await send_q.put({"type": "done", "run_id": run.id})
    except WebSocketDisconnect:
        pass
    except Exception as e:
        if run is not None:
            run.status = "error"
            for er in run.engines:
                if er.status in ("pending", "running"):
                    er.status = "error"
            storage.save_run(run)
        try:
            await send_q.put({"type": "error", "message": f"{type(e).__name__}: {e}"})
        except Exception:
            pass
    finally:
        for _, eng, _ in live:
            try:
                await eng.close()
            except Exception:
                pass
        if run is not None:
            active.pop(run.id, None)
        await send_q.put(None)
        try:
            await asyncio.wait_for(sender_task, 5)
        except Exception:
            sender_task.cancel()
        try:
            await ws.close()
        except Exception:
            pass
