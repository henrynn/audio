"""Engine adapter base classes and a timed HTTP helper."""
from __future__ import annotations

import re
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any, AsyncIterator

import httpx

from ..config import EngineConfig, Resource
from ..models import BatchResult, BatchTimings


@dataclass
class Param:
    """Describes one tunable parameter so the UI can render a form for it."""

    name: str
    type: str  # "string" | "bool" | "enum" | "list" | "int"
    default: Any = None
    options: list[Any] | None = None
    help: str = ""

    def to_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if v is not None}


def as_list(v: Any) -> list[str]:
    """List params may arrive as a list or as a comma/newline separated string."""
    if v is None:
        return []
    if isinstance(v, str):
        v = re.split(r"[,\n]", v)
    return [str(x).strip() for x in v if str(x).strip()]


class EngineError(Exception):
    def __init__(self, msg: str, status: int | None = None, body: Any = None):
        super().__init__(msg)
        self.status = status
        self.body = body


class BatchEngine(ABC):
    type: str = ""
    description: str = ""
    resource_kind: str | None = None  # "speech" | "aoai" | None (local)

    def __init__(self, cfg: EngineConfig, resource: Resource | None):
        self.cfg = cfg
        self.resource = resource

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

    @abstractmethod
    async def transcribe(self, audio_path: Path, params: dict[str, Any]) -> BatchResult: ...

    async def probe(self) -> dict[str, Any]:
        """Cheap connectivity check. Default: configuration only."""
        p = self.problems()
        return {"ok": not p, "problems": p}


async def timed_post(
    client: httpx.AsyncClient,
    url: str,
    *,
    headers: dict[str, str],
    files: dict | None = None,
    data: dict | None = None,
    json_body: Any = None,
    stream_handler=None,
) -> tuple[httpx.Response, bytes, BatchTimings]:
    """POST and record upload / TTFB / e2e on the monotonic clock.

    The body is pre-encoded (multipart or JSON) and then streamed through a generator so we
    know when the last byte was handed to the transport (``upload_ms``).
    ``stream_handler(chunk_bytes, elapsed_ms)`` lets callers parse SSE while recording
    first-token time.
    """
    req = client.build_request("POST", url, headers=headers, files=files, data=data, json=json_body)
    body = req.read()
    timings = BatchTimings()
    t0 = time.perf_counter()

    def ms() -> float:
        return (time.perf_counter() - t0) * 1000.0

    async def gen() -> AsyncIterator[bytes]:
        step = 64 * 1024
        for i in range(0, len(body), step):
            yield body[i : i + step]
        timings.upload_ms = ms()

    hdrs = dict(req.headers)
    hdrs.pop("transfer-encoding", None)
    hdrs["content-length"] = str(len(body))
    stream_req = client.build_request("POST", url, headers=hdrs, content=gen())
    resp = await client.send(stream_req, stream=True)
    timings.ttfb_ms = ms()
    chunks: list[bytes] = []
    try:
        async for chunk in resp.aiter_bytes():
            chunks.append(chunk)
            if stream_handler is not None:
                stream_handler(chunk, ms())
    finally:
        await resp.aclose()
    timings.e2e_ms = ms()
    return resp, b"".join(chunks), timings


def shared_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=httpx.Timeout(connect=15, read=900, write=300, pool=15))
