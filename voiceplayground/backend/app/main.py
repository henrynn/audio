"""FastAPI app: REST API + serves the built frontend."""
from __future__ import annotations

import asyncio
import csv
import io
import json
import os
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, HTTPException, UploadFile, WebSocket
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import audio as audio_mod
from . import runner, settings, storage
from .communication import router as communication_router
from .login import LoginMiddleware
from .engines.registry import get_registry
from .models import (EngineRun, EngineRunRequest, NormalizationOptions, RealtimeOptions,
                     RealtimeSession, Run)

app = FastAPI(title="voiceplayground", version="0.1.0")
app.add_middleware(LoginMiddleware)  # no-op unless APP_USERNAME / APP_PASSWORD are set

app.include_router(communication_router)


@app.on_event("startup")
def _mark_interrupted_runs() -> None:
    """Runs still 'running' at startup were cut off by a server restart; don't leave them hanging."""
    for r in storage.list_runs(1000):
        if r.status in ("pending", "running"):
            msg = "interrupted: the server restarted while this run was in progress"
            r.status = "error"
            for er in r.engines:
                if er.status in ("pending", "running"):
                    er.status = "error"
                for att in er.attempts:
                    if att.status in ("pending", "running"):
                        att.status, att.error = "error", msg
            storage.save_run(r)

SSE_END = chr(10) * 2  # blank line terminates an SSE message
ACTIVE: dict[str, Run] = {}  # runs currently executing (live objects, polled by the UI)
_tasks: set[asyncio.Task] = set()


# ---------------------------------------------------------------- samples / audio
def _samples() -> list[dict[str, Any]]:
    manifest = settings.SAMPLES_DIR / "manifest.json"
    if not manifest.exists():
        return []
    items = json.loads(manifest.read_text(encoding="utf-8"))
    out = []
    for s in items:
        p = settings.SAMPLES_DIR / s["file"]
        if p.exists():
            # `id` is the audio id used everywhere else ("sample:<sample_id>")
            out.append({**s, "sample_id": s["id"],
                        **audio_mod.describe(p, name=s.get("name"), audio_id=f"sample:{s['id']}")})
    return out


def _resolve_audio(audio_id: str) -> dict[str, Any]:
    if audio_id.startswith("sample:"):
        for s in _samples():
            if s["id"] == audio_id:
                return s
    else:
        for p in settings.AUDIO_DIR.glob(f"{audio_id}.*"):
            return audio_mod.describe(p, audio_id=audio_id)
    raise HTTPException(404, f"audio '{audio_id}' not found")


@app.get("/api/samples")
def list_samples():
    return [{k: v for k, v in s.items() if k != "path"} for s in _samples()]


@app.post("/api/audio")
async def upload_audio(file: UploadFile = File(...)):
    data = await file.read()
    if not data:
        raise HTTPException(400, "empty file")
    try:
        info = audio_mod.store_upload(data, file.filename or "upload.wav")
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return {k: v for k, v in info.items() if k != "path"}


@app.get("/api/audio/{audio_id}")
def get_audio(audio_id: str):
    info = _resolve_audio(audio_id)
    return FileResponse(info["path"], media_type=info["mime"])


# ---------------------------------------------------------------- engines
@app.get("/api/health")
def health():
    reg = get_registry()
    return {"ok": True, "config": reg.cfg.source, "engines": len(reg.engines),
            "config_errors": reg.errors, "mock": settings.ENABLE_MOCK,
            "login": bool(os.environ.get("APP_USERNAME") and os.environ.get("APP_PASSWORD"))}


@app.get("/api/engines")
def list_engines(mode: str = "batch"):
    return [e for e in get_registry().describe() if e["mode"] == mode]


@app.post("/api/engines/reload")
def reload_engines():
    reg = get_registry(reload=True)
    return {"engines": len(reg.engines), "config_errors": reg.errors, "config": reg.cfg.source}


@app.get("/api/resources/probe")
async def probe_resources():
    return await get_registry().probe_resources()


# ---------------------------------------------------------------- runs
class BatchRunRequest(BaseModel):
    audio_id: str
    reference: str = ""
    engines: list[EngineRunRequest]
    normalization: NormalizationOptions = Field(default_factory=NormalizationOptions)
    repeats: int = Field(1, ge=1, le=10)
    concurrency: str = "parallel"


def _engine_runs(reqs: list[EngineRunRequest], mode: str) -> list[EngineRun]:
    if not reqs:
        raise HTTPException(400, "select at least one engine")
    reg = get_registry()
    out, seen = [], set()
    for i, e in enumerate(reqs):
        eng = reg.engines.get(e.engine_id)
        if eng is None or eng.cfg.mode != mode:
            raise HTTPException(400, f"unknown {mode} engine '{e.engine_id}'")
        if eng.problems():
            raise HTTPException(400, "; ".join(eng.problems()))
        key = e.alias or e.engine_id
        if key in seen:
            key = f"{key}#{i + 1}"
        seen.add(key)
        label = eng.cfg.label or e.engine_id
        if e.alias:
            label = f"{label} ({e.alias})"
        out.append(EngineRun(key=key, engine_id=e.engine_id, label=label,
                             params={**eng.defaults(), **e.params}))
    return out


def _new_run(mode: str, audio: dict[str, Any], reference: str, norm: NormalizationOptions,
             engines: list[EngineRun], **kw: Any) -> Run:
    return Run(
        id=time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6],
        created_at=time.time(), mode=mode,
        audio={k: audio[k] for k in ("id", "name", "path", "size", "mime", "duration_ms", "speakers") if k in audio},
        reference=reference, normalization=norm, engines=engines, **kw,
    )


def _launch(run: Run, coro_fn) -> None:
    ACTIVE[run.id] = run
    storage.save_run(run)

    async def go():
        try:
            await coro_fn(run)
        except Exception as e:  # keep the run inspectable instead of hanging in "running"
            run.status = "error"
            for er in run.engines:
                if er.status in ("pending", "running"):
                    er.status = "error"
                    for att in er.attempts:
                        if att.status in ("pending", "running"):
                            att.status, att.error = "error", f"{type(e).__name__}: {e}"
            storage.save_run(run)
            raise e
        finally:
            ACTIVE.pop(run.id, None)
            if run.mode == "realtime":
                from .realtime.session import CONTROLS

                CONTROLS.pop(run.id, None)

    task = asyncio.create_task(go())
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


@app.post("/api/batch/runs")
async def create_batch_run(req: BatchRunRequest):
    audio = _resolve_audio(req.audio_id)
    run = _new_run("batch", audio, req.reference, req.normalization, _engine_runs(req.engines, "batch"),
                   repeats=req.repeats,
                   concurrency="sequential" if req.concurrency == "sequential" else "parallel")
    _launch(run, runner.execute)
    return _public(run)


class RealtimeRunRequest(BaseModel):
    audio_id: str
    reference: str = ""
    engines: list[EngineRunRequest]
    normalization: NormalizationOptions = Field(default_factory=NormalizationOptions)
    options: RealtimeOptions = Field(default_factory=RealtimeOptions)


@app.post("/api/realtime/runs")
async def create_realtime_run(req: RealtimeRunRequest):
    from .realtime.pcm import AudioFormatError, load_wav_mono
    from .realtime.session import execute_realtime

    audio = _resolve_audio(req.audio_id)
    try:
        load_wav_mono(Path(audio["path"]))
    except AudioFormatError as e:
        raise HTTPException(400, str(e)) from e
    run = _new_run("realtime", audio, req.reference, req.normalization, _engine_runs(req.engines, "realtime"),
                   realtime=RealtimeSession(options=req.options))
    _launch(run, execute_realtime)
    return _public(run)


@app.websocket("/api/live/ws")
async def live_ws(ws: WebSocket):
    """Browser-fed translation or realtime ASR session. See translate/session.py."""
    from .translate.session import run_live_ws

    await run_live_ws(ws, _engine_runs, ACTIVE)


@app.get("/api/runs/{run_id}/output/{idx}.wav")
def output_audio(run_id: str, idx: int):
    from .translate.session import output_dir

    p = output_dir(run_id) / f"{idx}.wav"
    if not p.exists():
        raise HTTPException(404, "no synthesized audio for this engine")
    return FileResponse(p, media_type="audio/wav")


class EvaluateRequest(BaseModel):
    asr_bleu: bool = True
    llm_judge: bool = True


@app.post("/api/runs/{run_id}/evaluate")
async def evaluate_translation(run_id: str, req: EvaluateRequest):
    """ASR-BLEU on the synthesized speech + GEMBA-DA LLM judge (extra service calls)."""
    from .translate.evaluate import evaluate_run
    from .translate.session import rescore_translation

    if run_id in ACTIVE:
        raise HTTPException(409, "run still in progress")
    run = _get(run_id)
    if run.mode != "translate" or run.translation is None:
        raise HTTPException(400, "only translation runs can be evaluated")
    run.translation.evaluation = await evaluate_run(run, req.asr_bleu, req.llm_judge)
    rescore_translation(run)
    storage.save_run(run)
    return _public(run)


class ControlRequest(BaseModel):
    action: str  # pause | resume | stop


@app.post("/api/runs/{run_id}/control")
def control_run(run_id: str, req: ControlRequest):
    """Pause / resume / stop a realtime stream that is in progress."""
    from .realtime.session import CONTROLS, SessionControl

    run = ACTIVE.get(run_id)
    if run is None or run.mode != "realtime" or run.realtime is None:
        raise HTTPException(409, "no realtime stream in progress for this run")
    if run.realtime.stopped_at_ms is not None or (run.realtime.started and run.realtime.sent_audio_ms >= run.realtime.audio_ms):
        raise HTTPException(409, "audio has already been fully sent")
    ctl = CONTROLS.setdefault(run_id, SessionControl())
    if req.action == "pause":
        ctl.pause()
    elif req.action == "resume":
        ctl.resume()
    elif req.action == "stop":
        ctl.request_stop()
    else:
        raise HTTPException(400, "action must be pause, resume or stop")
    return {"action": req.action, "paused": not ctl.running.is_set(), "stop": ctl.stop}


@app.get("/api/runs/{run_id}/snapshot")
async def snapshot_run(run_id: str):
    """Current metrics of a realtime run that is still streaming (e.g. while paused).
    async so it runs on the event-loop thread that appends events (no concurrent mutation)."""
    from .realtime.session import snapshot_realtime

    run = _get(run_id)
    if run.mode != "realtime" or run.realtime is None:
        raise HTTPException(400, "snapshots are only for realtime runs")
    return _public(snapshot_realtime(run))


@app.get("/api/runs/{run_id}/events")
async def stream_events(run_id: str):
    """Server-Sent Events: live realtime events for the UI's lanes.

    Messages: {"type":"session", ...} once audio starts streaming,
              {"type":"event", "engine": key, "event": {...}} per engine event,
              {"type":"status", "status", "engines": {key: status}} on changes,
              {"type":"end"} when the run is finished.
    """
    _get(run_id)

    async def gen():
        idx: dict[str, int] = {}
        last_status = None
        last_progress = None
        sent_session = False
        while True:
            run = ACTIVE.get(run_id) or storage.load_run(run_id)
            if run is None:
                return
            msgs: list[dict[str, Any]] = []
            if run.realtime and run.realtime.started and not sent_session:
                sent_session = True
                rs = run.realtime.model_dump(exclude={"send_times"})
                msgs.append({"type": "session", **rs})
            for er in run.engines:
                for att in er.attempts[:1]:
                    if att.rt is None:
                        continue
                    evs = att.rt.events
                    i = idx.get(er.key, 0)
                    for ev in evs[i:]:
                        msgs.append({"type": "event", "engine": er.key, "event": ev.model_dump()})
                    idx[er.key] = len(evs)
            if run.realtime and run.realtime.started:
                rs = run.realtime
                prog = (round(rs.sent_audio_ms), rs.paused, len(rs.pauses), rs.stopped_at_ms)
                if prog != last_progress:
                    last_progress = prog
                    msgs.append({"type": "progress", "sent_audio_ms": rs.sent_audio_ms, "paused": rs.paused,
                                 "pauses": rs.pauses, "stopped_at_ms": rs.stopped_at_ms})
            status = (run.status, tuple(er.status for er in run.engines))
            if status != last_status:
                last_status = status
                msgs.append({"type": "status", "status": run.status,
                             "engines": {er.key: er.status for er in run.engines}})
            for m in msgs:
                yield f"data: {json.dumps(m, ensure_ascii=False)}" + SSE_END
            if run_id not in ACTIVE and run.status in ("done", "error"):
                yield 'data: {"type": "end"}' + SSE_END
                return
            await asyncio.sleep(0.1)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def _get(run_id: str) -> Run:
    run = ACTIVE.get(run_id) or storage.load_run(run_id)
    if run is None:
        raise HTTPException(404, "run not found")
    return run


def _public(run: Run, include_raw: bool = False) -> dict[str, Any]:
    d = run.model_dump()
    d["audio"].pop("path", None)
    if not include_raw:
        for er in d["engines"]:
            for a in er["attempts"]:
                if a.get("result"):
                    a["result"]["raw"] = None
    return d


@app.get("/api/runs")
def list_runs():
    out = []
    for r in storage.list_runs():
        out.append({
            "id": r.id, "created_at": r.created_at, "mode": r.mode, "status": r.status,
            "audio_name": r.audio.get("name"), "has_reference": bool(r.reference.strip()),
            "repeats": r.repeats,
            "engines": [
                {"key": e.key, "label": e.label, "status": e.status,
                 "metric": (e.metrics or {}).get("accuracy", {}).get("metric"),
                 "error_rate": (e.metrics or {}).get("accuracy", {}).get("error_rate"),
                 "e2e_p50": ((e.metrics or {}).get("latency", {}).get("e2e_ms") or {}).get("p50"),
                 "ttft": ((e.metrics or {}).get("latency", {}).get("ttft_ms") or {}).get("p50"),
                 "bleu": ((e.metrics or {}).get("quality") or {}).get("bleu"),
                 "start_audio": ((e.metrics or {}).get("latency", {}).get("start_audio_ms") or {}).get("p50")}
                for e in r.engines
            ],
        })
    return out


@app.get("/api/runs/{run_id}")
def get_run(run_id: str, raw: bool = False):
    return _public(_get(run_id), include_raw=raw)


class RescoreRequest(BaseModel):
    reference: str
    reference_translation: str | None = None  # translation runs only
    normalization: NormalizationOptions = Field(default_factory=NormalizationOptions)


@app.post("/api/runs/{run_id}/rescore")
def rescore_run(run_id: str, req: RescoreRequest):
    active = ACTIVE.get(run_id)
    if active is not None and active.status not in ("done", "error"):  # status flips before ACTIVE.pop
        raise HTTPException(409, "run still in progress")
    run = _get(run_id)
    run.reference = req.reference
    run.normalization = req.normalization
    if run.mode == "realtime":
        from .realtime.session import rescore_realtime

        rescore_realtime(run)
    elif run.mode == "translate":
        from .translate.session import rescore_translation

        if run.translation is not None and req.reference_translation is not None:
            run.translation.reference_translation = req.reference_translation
        rescore_translation(run)
    else:
        runner.rescore(run)
    storage.save_run(run)
    return _public(run)


@app.delete("/api/runs/{run_id}")
def delete_run(run_id: str):
    if not storage.delete_run(run_id):
        raise HTTPException(404, "run not found")
    return {"deleted": run_id}


@app.get("/api/runs/{run_id}/export.csv")
def export_csv(run_id: str):
    run = _get(run_id)
    buf = io.StringIO()
    w = csv.writer(buf)
    if run.mode == "translate":
        return _export_translation_csv(run)
    rt = run.mode == "realtime"
    lat_cols = (["ttft_ms", "final_p50_ms", "final_p90_ms", "e2e_ms", "connect_ms", "partials", "revisions"]
                if rt else ["e2e_p50_ms", "e2e_p90_ms", "upload_p50_ms", "first_token_p50_ms", "rtf_p50"])
    w.writerow(["run_id", "mode", "engine", "label", "metric", "error_rate", "cer", "subs", "dels", "ins",
                "ref_tokens", *lat_cols, "attempts_ok", "attempts_total", "params", "text"])
    for e in run.engines:
        m = e.metrics or {}
        acc = m.get("accuracy") or {}
        lat = m.get("latency") or {}

        def p(k, q="p50"):
            return (lat.get(k) or {}).get(q)

        lat_vals = ([p("ttft_ms"), p("final_ms"), p("final_ms", "p90"), p("e2e_ms"), p("connect_ms"),
                     m.get("partials"), m.get("revisions")] if rt else
                    [p("e2e_ms"), p("e2e_ms", "p90"), p("upload_ms"), p("first_token_ms"),
                     (m.get("rtf") or {}).get("p50")])
        w.writerow([run.id, run.mode, e.key, e.label, acc.get("metric"), acc.get("error_rate"), acc.get("cer"),
                    acc.get("subs"), acc.get("dels"), acc.get("ins"), acc.get("ref_tokens"), *lat_vals,
                    m.get("attempts_ok"), m.get("attempts_total"),
                    json.dumps(e.params, ensure_ascii=False), m.get("text", "")])
    return Response(
        "﻿" + buf.getvalue(), media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{run.id}.csv"'},
    )


def _export_translation_csv(run: Run) -> Response:
    buf = io.StringIO()
    w = csv.writer(buf)
    cols = ["start_text_ms", "start_audio_ms", "segment_text_ms", "segment_audio_ms", "al_ms", "laal_ms",
            "end_offset_ms", "connect_ms"]
    w.writerow(["run_id", "engine", "label", "bleu", "chrf", "asr_bleu", "asr_chrf", "gemba_da", "src_metric",
                "src_error_rate", *cols, "normalized_erasure", "speech_ratio", "segments", "source_text", "translation"])
    for e in run.engines:
        m = e.metrics or {}
        q, ev, lat, acc = m.get("quality") or {}, m.get("evaluation") or {}, m.get("latency") or {}, m.get("accuracy") or {}
        w.writerow([run.id, e.key, e.label, q.get("bleu"), q.get("chrf"), ev.get("asr_bleu"), ev.get("asr_chrf"),
                    ev.get("gemba_da"), acc.get("metric"), acc.get("error_rate"),
                    *[(lat.get(c) or {}).get("p50") for c in cols], m.get("normalized_erasure"), m.get("speech_ratio"),
                    m.get("segments"), m.get("source_text", ""), m.get("translation", "")])
    return Response("﻿" + buf.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{run.id}.csv"'})


# ---------------------------------------------------------------- frontend
if settings.FRONTEND_DIST.exists():
    app.mount("/assets", StaticFiles(directory=settings.FRONTEND_DIST / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        f = settings.FRONTEND_DIST / path
        if path and f.is_file():
            return FileResponse(f)
        return FileResponse(settings.FRONTEND_DIST / "index.html")
