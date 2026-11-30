"""Realtime engine interface + the per-session context engines report into."""
from __future__ import annotations

import asyncio
import time
from abc import ABC, abstractmethod
from typing import Any

from ..config import EngineConfig, Resource
from ..engines.base import Param
from ..models import RealtimeResult, RtEvent


class SessionContext:
    """Shared clock + event sink. Thread-safe ``emit`` (SDK callbacks run on native threads)."""

    def __init__(self, loop: asyncio.AbstractEventLoop, result: RealtimeResult,
                 segments: list[tuple[float, float]], reference: str, audio_ms: float):
        self.loop = loop
        self.result = result
        self.segments = segments
        self.reference = reference
        self.audio_ms = audio_ms
        self.t0: float | None = None  # perf_counter at stream start; events before it are negative
        self._t_open = time.perf_counter()
        self.changed = asyncio.Event()

    def now_ms(self) -> float:
        base = self.t0 if self.t0 is not None else self._t_open
        return (time.perf_counter() - base) * 1000.0

    def emit(self, kind: str, text: str = "", **kw: Any) -> None:
        ev = RtEvent(kind=kind, t_ms=self.now_ms(), text=text, **kw)  # stamp in caller's thread
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is self.loop:
            self._append(ev)
        else:
            self.loop.call_soon_threadsafe(self._append, ev)

    def _append(self, ev: RtEvent) -> None:
        self.result.events.append(ev)
        self.changed.set()

    def finals(self) -> int:
        return sum(1 for e in self.result.events if e.kind == "final")


class RealtimeEngine(ABC):
    type: str = ""
    description: str = ""
    resource_kind: str | None = None
    sample_rate: int = 16000
    needs_commit: bool = False  # True: playground sends commits from the shared VAD schedule

    def __init__(self, cfg: EngineConfig, resource: Resource | None):
        self.cfg = cfg
        self.resource = resource
        self.ctx: SessionContext | None = None
        self.params: dict[str, Any] = {}

    @classmethod
    def param_schema(cls, cfg: EngineConfig) -> list[Param]:
        return []

    def defaults(self) -> dict[str, Any]:
        d = {p.name: p.default for p in self.param_schema(self.cfg)}
        d.update(self.cfg.params)
        return d

    def problems(self) -> list[str]:
        if self.resource_kind is None:
            return []
        if self.resource is None:
            return [f"engine '{self.cfg.id}': resource '{self.cfg.resource}' not defined"]
        if self.resource.kind != self.resource_kind:
            return [f"engine '{self.cfg.id}': needs a '{self.resource_kind}' resource"]
        return self.resource.problems()

    def summary(self) -> dict[str, Any]:
        """What was configured (no secrets), stored with the result."""
        return {}

    @abstractmethod
    async def open(self, ctx: SessionContext, params: dict[str, Any]) -> None:
        """Connect + configure. Must emit ``connected`` once ready for audio."""

    @abstractmethod
    async def push(self, pcm: bytes, audio_end_ms: float) -> None:
        """Hand one chunk over. Must not block the pacer (queue internally)."""

    async def commit(self, speech_end_ms: float) -> None:
        """Ask for a final of everything sent so far (engines with ``needs_commit``)."""

    @abstractmethod
    async def finish(self, timeout_s: float) -> None:
        """Signal end of audio and wait for trailing results."""

    async def close(self) -> None:
        pass
