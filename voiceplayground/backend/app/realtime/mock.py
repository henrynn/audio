"""Mock realtime engine: replays the reference text as partials/finals timed to the audio.

Reference tokens are spread over the VAD speech segments in proportion to their length.
A token becomes a partial ``partial_lag_ms`` after the audio containing it was pushed; each
segment's final arrives ``final_lag_ms`` after its speech end was pushed. Error injection
reuses the batch mock's corruption so accuracy numbers are non-trivial.
"""
from __future__ import annotations

import asyncio
import random
from typing import Any

from ..config import EngineConfig
from ..engines.base import Param
from ..metrics.normalize import is_char_script, tokenize
from .base import RealtimeEngine, SessionContext


def _join(tokens: list[str]) -> str:
    out = ""
    for i, t in enumerate(tokens):
        if i and not (is_char_script(t[:1]) and is_char_script(tokens[i - 1][-1:])):
            out += " "
        out += t
    return out


class MockRealtime(RealtimeEngine):
    type = "mock_realtime"
    description = "Simulated streaming engine (no network) for UI / pipeline testing"
    sample_rate = 16000

    @classmethod
    def param_schema(cls, cfg: EngineConfig) -> list[Param]:
        p = cfg.params
        return [
            Param("partial_lag_ms", "int", p.get("partial_lag_ms", 350)),
            Param("final_lag_ms", "int", p.get("final_lag_ms", 700)),
            Param("connect_ms", "int", p.get("connect_ms", 120)),
            Param("error_pct", "int", p.get("error_pct", 5)),
            Param("revise", "bool", p.get("revise", True), help="Occasionally rewrite the last partial word"),
            Param("seed", "int", p.get("seed", 1)),
        ]

    async def open(self, ctx: SessionContext, params: dict[str, Any]) -> None:
        self.ctx, self.params = ctx, params
        rng = random.Random(f"{params.get('seed')}-{ctx.reference}")
        self.rng = rng
        toks = tokenize(ctx.reference or "this is a mock realtime transcript")
        rate = float(params.get("error_pct") or 0) / 100
        corrupted = []
        for t in toks:
            r = rng.random()
            if r < rate / 2:
                continue
            corrupted.append((t[::-1] if len(t) > 1 else ("x" if t.isascii() else "错")) if r < rate else t)
        segs = ctx.segments or [(0.0, ctx.audio_ms)]
        total = sum(b - a for a, b in segs) or 1.0
        # assign tokens to segments proportional to duration, then time them within the segment
        self.plan: list[tuple[int, float, str]] = []  # (segment index, audio time, token)
        n = len(corrupted)
        idx = 0
        for si, (a, b) in enumerate(segs):
            share = round(n * (b - a) / total) if si < len(segs) - 1 else n - idx
            share = max(0, min(share, n - idx))
            for k in range(share):
                self.plan.append((si, a + (b - a) * (k + 1) / (share + 1), corrupted[idx]))
                idx += 1
        self.segs = segs
        self.emitted = 0
        self.last_audio_ms = 0.0
        self.seg_done = [False] * len(segs)
        self.tasks: set[asyncio.Task] = set()
        await asyncio.sleep(float(params.get("connect_ms") or 0) / 1000)
        ctx.emit("connected")

    def _later(self, delay_ms: float, fn) -> None:
        async def run():
            await asyncio.sleep(delay_ms / 1000)
            fn()

        t = asyncio.create_task(run())
        self.tasks.add(t)
        t.add_done_callback(self.tasks.discard)

    async def push(self, pcm: bytes, audio_end_ms: float) -> None:
        ctx = self.ctx
        assert ctx is not None
        self.last_audio_ms = max(self.last_audio_ms, audio_end_ms)
        lag = float(self.params.get("partial_lag_ms") or 0)
        while self.emitted < len(self.plan) and self.plan[self.emitted][1] <= audio_end_ms:
            si = self.plan[self.emitted][0]
            upto = self.emitted + 1
            words = [w for s, _, w in self.plan[:upto] if s == si]
            text = _join(words)
            if self.params.get("revise") and len(words) > 2 and self.rng.random() < 0.15:
                wrong = _join(words[:-1] + [words[-1][::-1]])
                self._later(lag * 0.6, lambda t=wrong: ctx.emit("partial", t))
            self._later(lag, lambda t=text: ctx.emit("partial", t))
            self.emitted = upto
        for si, (a, b) in enumerate(self.segs):
            if not self.seg_done[si] and b <= audio_end_ms:
                self.seg_done[si] = True
                words = [w for s, _, w in self.plan if s == si]
                if words:
                    self._later(float(self.params.get("final_lag_ms") or 0),
                                lambda t=_join(words), a=a, b=b: ctx.emit("final", t, seg_start_ms=a, seg_end_ms=b))

    async def finish(self, timeout_s: float) -> None:
        # end of stream: finalize the segment in progress with the words heard so far
        ctx = self.ctx
        assert ctx is not None
        heard = self.last_audio_ms
        for si, (a, b) in enumerate(self.segs):
            if not self.seg_done[si] and a < heard:
                self.seg_done[si] = True
                words = [w for s, t, w in self.plan if s == si and t <= heard]
                if words:
                    self._later(float(self.params.get("final_lag_ms") or 0),
                                lambda t=_join(words), a=a, e=min(b, heard): ctx.emit("final", t, seg_start_ms=a, seg_end_ms=e))
        if self.tasks:
            await asyncio.wait(set(self.tasks), timeout=timeout_s)
