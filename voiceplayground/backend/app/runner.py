"""Executes a batch run: N engines x R repeats, parallel or sequential, then scores."""
from __future__ import annotations

import asyncio
import random
from pathlib import Path

from . import storage
from .engines.base import EngineError
from .engines.registry import get_registry
from .metrics.score import score_engine
from .models import Attempt, EngineRun, Run

_save_lock = asyncio.Lock()


async def _save(run: Run) -> None:
    async with _save_lock:
        await asyncio.to_thread(storage.save_run, run)


def rescore(run: Run) -> None:
    dur = run.audio.get("duration_ms")
    for er in run.engines:
        er.metrics = score_engine(er, run.reference, run.normalization, dur, run.audio.get("speakers"))


async def _run_engine(run: Run, er: EngineRun) -> None:
    reg = get_registry()
    engine = reg.get(er.engine_id)
    er.status = "running"
    path = Path(run.audio["path"])
    params = dict(er.params)
    if engine.type.startswith("mock"):
        params["_reference"] = run.reference
    for att in er.attempts:
        att.status = "running"
        await _save(run)
        try:
            att.result = await engine.transcribe(path, params)
            att.status = "done"
        except EngineError as e:
            att.status, att.error = "error", str(e)
        except Exception as e:  # network / unexpected
            att.status, att.error = "error", f"{type(e).__name__}: {e}"
        await _save(run)
    er.status = "done" if any(a.status == "done" for a in er.attempts) else "error"
    er.metrics = score_engine(er, run.reference, run.normalization, run.audio.get("duration_ms"),
                              run.audio.get("speakers"))
    await _save(run)


async def execute(run: Run) -> None:
    run.status = "running"
    for er in run.engines:
        er.attempts = [Attempt(index=i) for i in range(run.repeats)]
    await _save(run)
    order = list(run.engines)
    random.shuffle(order)  # avoid systematic first-mover bias in sequential mode
    if run.concurrency == "parallel":
        await asyncio.gather(*(_run_engine(run, er) for er in order))
    else:
        for er in order:
            await _run_engine(run, er)
    run.status = "done" if any(er.status == "done" for er in run.engines) else "error"
    rescore(run)
    await _save(run)
