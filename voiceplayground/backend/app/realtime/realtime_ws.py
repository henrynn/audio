"""OpenAI-Realtime-style transcription sessions over WebSocket.

dialect "mai"  : MAI-Transcribe-2-Streaming  wss://{res}.services.ai.azure.com/mai/v1/realtime?intent=transcription
    delta        = newly finalized text (append)      intermediate = provisional suffix (replace)
    completed    = full final for audio since previous commit
dialect "aoai" : gpt-realtime-whisper / gpt-live-transcribe
                 wss://{res}.openai.azure.com/openai/v1/realtime?intent=transcription
    delta        = incremental text of the current item   completed = final for that item

Neither has server-side VAD in transcription mode here (turn_detection: null), so the
playground sends ``input_audio_buffer.commit`` from the shared VAD schedule; every
engine gets the same commit points. Completed events are matched to commits FIFO, which
gives each final its ``seg_end_ms`` (end of the speech that commit covered).
"""
from __future__ import annotations

import asyncio
import base64
import json
from collections import deque
from typing import Any

import websockets

from ..auth import auth_headers
from ..config import EngineConfig
from ..engines.base import EngineError, Param
from .base import RealtimeEngine, SessionContext

EV = "conversation.item.input_audio_transcription."


class RealtimeWsEngine(RealtimeEngine):
    type = "realtime_ws"
    description = "OpenAI-Realtime-compatible transcription WebSocket (MAI streaming, GPT realtime transcribe)"
    needs_commit = True

    def __init__(self, cfg, resource):
        super().__init__(cfg, resource)
        self.dialect = cfg.params.get("dialect", "aoai")
        self.resource_kind = "foundry" if self.dialect == "mai" else "aoai"
        self.sample_rate = 16000 if self.dialect == "mai" else 24000

    @classmethod
    def param_schema(cls, cfg: EngineConfig) -> list[Param]:
        p = cfg.params
        out = [Param("language", "string", p.get("language", ""), help="Language hint, e.g. en / zh; empty = auto")]
        if p.get("supports_delay"):
            out.append(Param("delay", "enum", p.get("delay", "medium"), ["minimal", "low", "medium", "high", "xhigh"],
                             help="Latency/accuracy trade-off (gpt-realtime-whisper)"))
        return out

    def problems(self) -> list[str]:
        p = super().problems()
        if not self.cfg.deployment:
            p.append(f"engine '{self.cfg.id}': deployment not set")
        return p

    def _url(self) -> str:
        assert self.resource is not None
        base = self.resource.endpoint.rstrip("/").replace("https://", "wss://").replace("http://", "ws://")
        path = "/mai/v1/realtime" if self.dialect == "mai" else "/openai/v1/realtime"
        return f"{base}{path}?intent=transcription"

    def summary(self) -> dict[str, Any]:
        return {"url": self._url(), "dialect": self.dialect, "deployment": self.cfg.deployment,
                "sample_rate": self.sample_rate, "params": self.params}

    async def open(self, ctx: SessionContext, params: dict[str, Any]) -> None:
        self.ctx, self.params = ctx, params
        assert self.resource is not None
        headers = await auth_headers(self.resource)
        try:
            self.ws = await websockets.connect(self._url(), additional_headers=headers, max_size=None,
                                               open_timeout=15, ping_interval=20)
        except Exception as e:
            raise EngineError(f"WebSocket connect failed: {type(e).__name__}: {e}") from e

        transcription: dict[str, Any] = {"model": self.cfg.deployment}
        if (params.get("language") or "").strip():
            transcription["language"] = params["language"].strip()
        if self.cfg.params.get("supports_delay") and params.get("delay"):
            transcription["delay"] = params["delay"]
        update = {
            "type": "session.update",
            "session": {
                "type": "transcription",
                "audio": {"input": {
                    "format": {"type": "audio/pcm", "rate": self.sample_rate},
                    "transcription": transcription,
                    "turn_detection": None,
                }},
            },
        }
        self._update = update
        await self.ws.send(json.dumps(update))
        try:
            async with asyncio.timeout(15):
                while True:
                    ev = json.loads(await self.ws.recv())
                    t = ev.get("type")
                    if t == "session.updated":
                        break
                    if t == "error":
                        raise EngineError(f"session.update rejected: {ev.get('error', ev)}")
        except TimeoutError as e:
            raise EngineError("no session.updated within 15s") from e

        self.q: asyncio.Queue[tuple[str, Any] | None] = asyncio.Queue()
        self.commits: deque[float] = deque()  # speech_end_ms per outstanding commit
        self.pending = 0
        self.all_done = asyncio.Event()
        self.all_done.set()
        self.finalized = ""  # mai: deltas since last completed
        self.items: dict[str, str] = {}  # aoai: item_id -> accumulated delta text
        self.sent_since_commit = 0
        self.sender = asyncio.create_task(self._send_loop())
        self.receiver = asyncio.create_task(self._recv_loop())
        ctx.emit("connected")

    async def _send_loop(self) -> None:
        while (item := await self.q.get()) is not None:
            kind, payload = item
            try:
                if kind == "audio":
                    await self.ws.send(json.dumps({"type": "input_audio_buffer.append",
                                                   "audio": base64.b64encode(payload).decode("ascii")}))
                else:
                    await self.ws.send(json.dumps({"type": "input_audio_buffer.commit"}))
            except Exception as e:
                self.ctx and self.ctx.emit("error", f"send failed: {e}")
                return

    async def _recv_loop(self) -> None:
        ctx = self.ctx
        assert ctx is not None
        try:
            async for raw in self.ws:
                ev = json.loads(raw)
                t = ev.get("type", "")
                if t == EV + "intermediate":  # MAI only: provisional suffix
                    ctx.emit("partial", self.finalized + (ev.get("intermediate") or ""))
                elif t == EV + "delta":
                    d = ev.get("delta") or ""
                    if self.dialect == "mai":
                        self.finalized += d
                        ctx.emit("partial", self.finalized)
                    else:
                        iid = ev.get("item_id") or "_"
                        self.items[iid] = self.items.get(iid, "") + d
                        ctx.emit("partial", self.items[iid])
                elif t == EV + "completed":
                    text = ev.get("transcript") or ""
                    seg_end = self.commits.popleft() if self.commits else None
                    self.finalized = ""
                    self.items.pop(ev.get("item_id") or "_", None)
                    if text.strip():
                        ctx.emit("final", text, seg_end_ms=seg_end)
                    self._resolve()
                elif t == EV + "failed" or t == "error":
                    err = ev.get("error") or ev
                    ctx.emit("error", json.dumps(err, ensure_ascii=False)[:500])
                    if t == EV + "failed":
                        if self.commits:
                            self.commits.popleft()
                        self._resolve()
        except websockets.ConnectionClosed as e:
            if self.pending:
                ctx.emit("error", f"connection closed: {e}")
        finally:
            self.pending = 0
            self.all_done.set()

    def _resolve(self) -> None:
        self.pending = max(0, self.pending - 1)
        if self.pending == 0:
            self.all_done.set()

    async def push(self, pcm: bytes, audio_end_ms: float) -> None:
        self.sent_since_commit += len(pcm)
        self.q.put_nowait(("audio", pcm))

    async def commit(self, speech_end_ms: float) -> None:
        if self.sent_since_commit == 0:
            return
        self.sent_since_commit = 0
        self.commits.append(speech_end_ms)
        self.pending += 1
        self.all_done.clear()
        self.q.put_nowait(("commit", None))

    async def finish(self, timeout_s: float) -> None:
        try:
            await asyncio.wait_for(self.all_done.wait(), timeout=timeout_s)
        except TimeoutError:
            self.ctx and self.ctx.emit("error", f"{self.pending} commit(s) without completed transcript after {timeout_s:.0f}s")

    async def close(self) -> None:
        if hasattr(self, "q"):
            self.q.put_nowait(None)
        for task in (getattr(self, "sender", None), getattr(self, "receiver", None)):
            if task:
                task.cancel()
        if hasattr(self, "ws"):
            try:
                await self.ws.close()
            except Exception:
                pass
