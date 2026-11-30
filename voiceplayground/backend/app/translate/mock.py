"""Mock speech translation engine (no network): fixed-length segments with configurable lags.

Every `segment_ms` of received audio closes a source segment. Its source final arrives
`asr_lag_ms` later, the translation `mt_lag_ms` after that, and synthesized audio (a quiet
tone of `audio_ms_per_char` per character) `tts_lag_ms` after the translation. If the session
carries reference texts, segments replay them split evenly, so BLEU is meaningful.
"""
from __future__ import annotations

import asyncio
import math
from typing import Any

from ..config import EngineConfig
from ..engines.base import Param
from ..metrics.normalize import tokenize
from .base import OUT_RATE, TranslateContext, TranslateEngine


def _split(text: str, n: int) -> list[str]:
    toks = tokenize(text)
    if not toks or n <= 0:
        return [""] * max(n, 0)
    k = math.ceil(len(toks) / n)
    parts = [toks[i:i + k] for i in range(0, len(toks), k)]
    parts += [[]] * (n - len(parts))
    joiner = "" if all(len(t) == 1 and not t.isascii() for t in toks) else " "
    return [joiner.join(p) for p in parts[:n]]


class MockTranslate(TranslateEngine):
    type = "mock_translate"
    description = "Simulated speech translation (no network) for UI / pipeline testing"

    @classmethod
    def param_schema(cls, cfg: EngineConfig) -> list[Param]:
        p = cfg.params
        return [
            Param("segment_ms", "int", p.get("segment_ms", 2500)),
            Param("asr_lag_ms", "int", p.get("asr_lag_ms", 400)),
            Param("mt_lag_ms", "int", p.get("mt_lag_ms", 300)),
            Param("tts_lag_ms", "int", p.get("tts_lag_ms", 300)),
            Param("audio_ms_per_char", "int", p.get("audio_ms_per_char", 60)),
        ]

    async def open(self, ctx: TranslateContext, params: dict[str, Any]) -> None:  # type: ignore[override]
        self.ctx, self.params = ctx, params
        self.heard = 0.0
        self.closed_segs = 0
        self.tasks: set[asyncio.Task] = set()
        ctx.emit("connected")

    def _later(self, ms: float, coro_fn) -> None:
        async def run():
            await asyncio.sleep(ms / 1000)
            await coro_fn()

        t = asyncio.create_task(run())
        self.tasks.add(t)
        t.add_done_callback(self.tasks.discard)

    def _texts(self, seg: int) -> tuple[str, str]:
        ctx = self.ctx
        n = max(1, math.ceil((getattr(ctx, "expected_audio_ms", 0) or 1) / float(self.params["segment_ms"])))
        src_ref = getattr(ctx, "reference_source", "") or ""
        tgt_ref = getattr(ctx, "reference_translation", "") or ""
        src = _split(src_ref, n)[seg] if src_ref and seg < n else f"source segment {seg + 1}"
        tgt = _split(tgt_ref, n)[seg] if tgt_ref and seg < n else f"translated segment {seg + 1}"
        return src, tgt

    def _close_segment(self, seg: int, start: float, end: float) -> None:
        ctx = self.ctx
        assert ctx is not None
        src, tgt = self._texts(seg)
        p = self.params

        async def asr():
            ctx.emit("final", src, seg=seg, seg_start_ms=start, seg_end_ms=end)

            async def mt():
                ctx.emit("tgt_final", tgt, seg=seg)

                async def tts():
                    n = int(OUT_RATE * len(tgt) * float(p["audio_ms_per_char"]) / 1000)
                    ctx.emit("audio_start", seg=seg)
                    ctx.emit_audio(seg, b"\x00\x00" * max(n, 1))
                    ctx.emit("audio_end", seg=seg, audio_ms=n / OUT_RATE * 1000)

                self._later(float(p["tts_lag_ms"]), tts)

            self._later(float(p["mt_lag_ms"]), mt)

        ctx.emit("partial", src[: max(1, len(src) // 2)], seg=seg)
        self._later(float(p["asr_lag_ms"]), asr)

    async def push(self, pcm: bytes, audio_end_ms: float) -> None:
        self.heard = audio_end_ms
        seg_ms = float(self.params["segment_ms"])
        while (self.closed_segs + 1) * seg_ms <= self.heard:
            s = self.closed_segs
            self._close_segment(s, s * seg_ms, (s + 1) * seg_ms)
            self.closed_segs += 1

    async def finish(self, timeout_s: float) -> None:
        seg_ms = float(self.params["segment_ms"])
        if self.heard > self.closed_segs * seg_ms + 200:  # trailing partial segment
            s = self.closed_segs
            self._close_segment(s, s * seg_ms, self.heard)
            self.closed_segs += 1
        for _ in range(20):
            if not self.tasks:
                break
            await asyncio.wait(set(self.tasks), timeout=timeout_s)
