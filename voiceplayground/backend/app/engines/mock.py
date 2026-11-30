"""Local mock engine: corrupts the reference text and sleeps to imitate service latency.

Lets you exercise the whole UI / metrics pipeline without Azure resources. Results are
clearly labelled "mock" everywhere.
"""
from __future__ import annotations

import asyncio
import random
import time
from pathlib import Path
from typing import Any

from .. import audio as audio_mod
from ..config import EngineConfig
from ..metrics.normalize import tokenize
from ..models import BatchResult, BatchTimings, Segment
from .base import BatchEngine, Param


class MockBatch(BatchEngine):
    type = "mock_batch"
    description = "Simulated engine (no network) for UI / pipeline testing"

    @classmethod
    def param_schema(cls, cfg: EngineConfig) -> list[Param]:
        return [
            Param("error_pct", "int", cfg.params.get("error_pct", 8), help="Token error rate to inject (%)"),
            Param("base_latency_ms", "int", cfg.params.get("base_latency_ms", 400)),
            Param("rtf_pct", "int", cfg.params.get("rtf_pct", 5), help="Processing time as % of audio duration"),
            Param("seed", "int", cfg.params.get("seed", 1)),
        ]

    async def transcribe(self, audio_path: Path, params: dict[str, Any]) -> BatchResult:
        ref = params.get("_reference") or "this is a mock transcript"
        rng = random.Random(f"{params.get('seed')}-{ref}")
        rate = float(params.get("error_pct") or 0) / 100
        toks = tokenize(ref)
        out: list[str] = []
        for t in toks:
            r = rng.random()
            if r < rate / 3:
                continue  # deletion
            if r < 2 * rate / 3:
                out.append(t[::-1] if len(t) > 1 else "错" if not t.isascii() else "x")  # substitution
                continue
            out.append(t)
            if r < rate:
                out.append("uh" if t.isascii() else "嗯")  # insertion
        joined = "".join(
            (" " if i and (w.isascii() or out[i - 1].isascii()) else "") + w for i, w in enumerate(out)
        )
        dur = audio_mod.probe_duration_ms(audio_path) or 5000.0
        t0 = time.perf_counter()
        upload = 20 + audio_path.stat().st_size / 5e5  # ~ 0.5 MB/ms is fake but monotonic in size
        proc = float(params.get("base_latency_ms") or 0) + dur * float(params.get("rtf_pct") or 0) / 100
        jitter = rng.uniform(0.9, 1.15)
        await asyncio.sleep((upload + proc * jitter) / 1000)
        e2e = (time.perf_counter() - t0) * 1000
        return BatchResult(
            text=joined,
            segments=[Segment(text=joined, start_ms=0, end_ms=dur)],
            service_duration_ms=dur,
            timings=BatchTimings(upload_ms=upload, ttfb_ms=e2e - 2, e2e_ms=e2e),
            request_summary={"mock": True, **{k: v for k, v in params.items() if not k.startswith("_")}},
            raw={"mock": True},
        )
