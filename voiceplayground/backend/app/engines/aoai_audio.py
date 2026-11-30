"""Azure OpenAI file transcription: gpt-transcribe, gpt-4o(-mini)-transcribe(-diarize), whisper.

Default route is the v1 API: ``POST {endpoint}/openai/v1/audio/transcriptions`` with
``model=<deployment>``. Set ``params.api_style: deployments`` (+ ``api_version``) in
engines.yaml to use ``/openai/deployments/{deployment}/audio/transcriptions`` instead.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .. import audio as audio_mod
from ..auth import auth_headers
from ..config import EngineConfig
from ..models import BatchResult, Segment, Word
from .base import BatchEngine, EngineError, Param, shared_client, timed_post

MAX_BYTES = 25 * 1024 * 1024


class AoaiAudio(BatchEngine):
    type = "aoai_audio"
    description = "Azure OpenAI /audio/transcriptions (gpt-transcribe, gpt-4o-transcribe, whisper)"
    resource_kind = "aoai"

    @classmethod
    def param_schema(cls, cfg: EngineConfig) -> list[Param]:
        model = (cfg.params.get("model_family") or cfg.deployment or "").lower()
        formats = ["json", "text"]
        if "whisper" in model:
            formats = ["json", "verbose_json", "text"]
        if "diarize" in model:
            formats = ["diarized_json", "json", "text"]
        schema = [
            Param("language", "string", "", help="ISO-639-1 hint, e.g. en / zh; empty = auto"),
            Param("prompt", "string", "", help="Context / vocabulary hint (not for -diarize)"),
            Param("response_format", "enum", formats[0], formats),
        ]
        if "whisper" not in model:
            schema.append(Param("stream", "bool", False,
                                help="Stream text deltas (measures first-token time)"))
        return schema

    def problems(self) -> list[str]:
        p = super().problems()
        if not self.cfg.deployment:
            p.append(f"engine '{self.cfg.id}': deployment not set")
        return p

    async def transcribe(self, audio_path: Path, params: dict[str, Any]) -> BatchResult:
        assert self.resource is not None
        size = audio_path.stat().st_size
        if size > MAX_BYTES:
            raise EngineError(f"file is {size / 1e6:.1f} MB; Azure OpenAI limit is 25 MB")
        base = self.resource.endpoint.rstrip("/")
        dep = self.cfg.deployment
        data: dict[str, str] = {}
        if self.cfg.params.get("api_style") == "deployments":
            ver = self.cfg.params.get("api_version", "2025-03-01-preview")
            url = f"{base}/openai/deployments/{dep}/audio/transcriptions?api-version={ver}"
        else:
            url = f"{base}/openai/v1/audio/transcriptions"
            data["model"] = dep or ""
        fmt = params.get("response_format") or "json"
        data["response_format"] = fmt
        if fmt == "verbose_json":
            data["timestamp_granularities[]"] = "word"
        if fmt == "diarized_json":
            data["chunking_strategy"] = "auto"
        if (params.get("language") or "").strip():
            data["language"] = params["language"].strip()
        if (params.get("prompt") or "").strip():
            data["prompt"] = params["prompt"].strip()
        stream = bool(params.get("stream"))
        if stream:
            data["stream"] = "true"

        state = {"first": None, "buf": b"", "deltas": [], "final": None}

        def on_chunk(chunk: bytes, t_ms: float) -> None:
            state["buf"] += chunk
            *lines, state["buf"] = state["buf"].split(b"\n")
            for line in lines:
                line = line.strip()
                if not line.startswith(b"data:"):
                    continue
                payload = line[5:].strip()
                if payload == b"[DONE]":
                    continue
                try:
                    ev = json.loads(payload)
                except ValueError:
                    continue
                if ev.get("type") == "transcript.text.delta":
                    if state["first"] is None and ev.get("delta"):
                        state["first"] = t_ms
                    state["deltas"].append(ev.get("delta", ""))
                elif ev.get("type") == "transcript.text.done":
                    state["final"] = ev.get("text")

        headers = await auth_headers(self.resource)
        files = {"file": (audio_path.name, audio_path.read_bytes(), audio_mod.mime_of(audio_path))}
        async with shared_client() as client:
            resp, body, timings = await timed_post(
                client, url, headers=headers, files=files, data=data,
                stream_handler=on_chunk if stream else None,
            )
        summary = {"url": url.split("?")[0], "form": data}
        if resp.status_code >= 400:
            try:
                err = json.loads(body)
                msg = err.get("error", {}).get("message", err)
            except ValueError:
                msg = body[:500].decode("utf-8", "replace")
            raise EngineError(f"HTTP {resp.status_code}: {msg}", resp.status_code, msg)

        if stream:
            text = state["final"] if state["final"] is not None else "".join(state["deltas"])
            result = BatchResult(text=text.strip(), raw={"stream_events": len(state["deltas"])})
            timings.first_token_ms = state["first"]
        elif fmt == "text":
            result = BatchResult(text=body.decode("utf-8", "replace").strip(), raw=None)
        else:
            result = parse_aoai_json(json.loads(body))
        result.timings = timings
        result.http_status = resp.status_code
        result.request_summary = summary
        return result


def parse_aoai_json(d: dict[str, Any]) -> BatchResult:
    segs, words, speakers = [], [], set()
    for s in d.get("segments") or []:
        spk = s.get("speaker")
        if spk is not None:
            speakers.add(spk)
        segs.append(Segment(
            text=(s.get("text") or "").strip(),
            start_ms=s["start"] * 1000 if s.get("start") is not None else None,
            end_ms=s["end"] * 1000 if s.get("end") is not None else None,
            speaker=str(spk) if spk is not None else None,
        ))
    for w in d.get("words") or []:
        words.append(Word(
            text=w.get("word", ""),
            start_ms=w["start"] * 1000 if w.get("start") is not None else None,
            end_ms=w["end"] * 1000 if w.get("end") is not None else None,
        ))
    text = (d.get("text") or " ".join(s.text for s in segs)).strip()
    lang = d.get("language")
    return BatchResult(
        text=text, segments=segs, words=words,
        detected_locales=[lang] if lang else [],
        speakers=len(speakers) or None,
        service_duration_ms=d["duration"] * 1000 if d.get("duration") else None,
        raw=d,
    )


async def probe_aoai(resource) -> dict[str, Any]:
    url = f"{resource.endpoint.rstrip('/')}/openai/v1/models"
    async with shared_client() as client:
        r = await client.get(url, headers=await auth_headers(resource))
    return {"ok": r.status_code < 400, "status": r.status_code,
            "problems": [] if r.status_code < 400 else [r.text[:300]]}
