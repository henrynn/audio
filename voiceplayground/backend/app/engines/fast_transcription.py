"""Azure Speech fast transcription endpoint and its model variants.

All variants share ``POST {endpoint}/speechtotext/transcriptions:transcribe``; the model is
selected through the ``definition`` JSON:
  * default  -> Azure Transcribe (no enhancedMode)
  * llm      -> Azure LLM Speech (enhancedMode.task = transcribe)
  * mai      -> MAI-Transcribe-2 / 1.5 (enhancedMode.model)
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .. import audio as audio_mod
from ..auth import auth_headers
from ..config import EngineConfig
from ..models import BatchResult, Segment, Word
from .base import BatchEngine, EngineError, Param, as_list, shared_client, timed_post

API_VERSION = "2025-10-15"

# Regions that serve enhanced mode, from the "LLM speech" tab of
# https://learn.microsoft.com/azure/ai-services/speech-service/regions (updated 2026-11-20).
# Set params.skip_region_check: true in engines.yaml to bypass when Microsoft adds regions.
LLM_SPEECH_REGIONS = {"centralindia", "eastus", "northeurope", "southeastasia", "westeurope", "westus", "westus2"}
MAI_TRANSCRIBE_REGIONS = LLM_SPEECH_REGIONS | {"swedencentral"}


def _region_problem(engine, regions: set[str], feature: str) -> list[str]:
    r = engine.resource
    if r is None or engine.cfg.params.get("skip_region_check") or not r.region:
        return []
    if r.region.lower() in regions:
        return []
    return [f"{feature} isn't available in {r.region} (supported: {', '.join(sorted(regions))})"]


def _common_params() -> list[Param]:
    return [
        Param("diarization", "bool", False, help="Speaker diarization"),
        Param("max_speakers", "int", 2, help="Used when diarization is on"),
        Param("phrase_list", "list", [], help="Keyword biasing phrases, one per line"),
        Param(
            "profanity",
            "enum",
            "None",
            ["None", "Masked", "Removed", "Tags"],
            help="Default None so masking doesn't distort WER",
        ),
    ]


class FastTranscriptionBase(BatchEngine):
    resource_kind = "speech"
    variant = "default"

    def problems(self) -> list[str]:
        p = super().problems()
        r = self.resource
        if r is not None and r.auth == "entra" and r.regional_endpoint:
            p.append(f"resource '{r.id}': Entra auth for REST needs a custom-subdomain endpoint "
                     "(https://<name>.cognitiveservices.azure.com)")
        return p

    def _definition(self, p: dict[str, Any]) -> dict[str, Any]:
        d: dict[str, Any] = {"profanityFilterMode": p.get("profanity") or "None"}
        if p.get("diarization"):
            d["diarization"] = {"enabled": True, "maxSpeakers": int(p.get("max_speakers") or 2)}
        phrases = as_list(p.get("phrase_list"))
        if phrases:
            d["phraseList"] = {"phrases": phrases}
        return d

    async def transcribe(self, audio_path: Path, params: dict[str, Any]) -> BatchResult:
        assert self.resource is not None
        definition = self._definition(params)
        api_version = self.cfg.params.get("api_version", API_VERSION)
        url = (
            f"{self.resource.endpoint.rstrip('/')}/speechtotext/transcriptions:transcribe"
            f"?api-version={api_version}"
        )
        headers = await auth_headers(self.resource)
        files = {
            "audio": (audio_path.name, audio_path.read_bytes(), audio_mod.mime_of(audio_path)),
            "definition": (None, json.dumps(definition), "application/json"),
        }
        async with shared_client() as client:
            resp, body, timings = await timed_post(client, url, headers=headers, files=files)
        try:
            data = json.loads(body)
        except ValueError:
            data = body.decode("utf-8", "replace")
        if resp.status_code >= 400:
            msg = data.get("error", {}).get("message") if isinstance(data, dict) else str(data)
            raise EngineError(f"HTTP {resp.status_code}: {msg or data}", resp.status_code, data)
        result = parse_fast_response(data)
        result.timings = timings
        result.http_status = resp.status_code
        result.request_summary = {"url": url.split("?")[0], "api_version": api_version, "definition": definition}
        return result


def parse_fast_response(data: dict[str, Any]) -> BatchResult:
    combined = data.get("combinedPhrases") or []
    text = " ".join(c.get("text", "") for c in combined if c.get("text")).strip()
    segments, words, locales, speakers = [], [], [], set()
    for ph in data.get("phrases") or []:
        start = ph.get("offsetMilliseconds")
        dur = ph.get("durationMilliseconds")
        spk = ph.get("speaker")
        if spk is not None:
            speakers.add(spk)
        loc = ph.get("locale")
        if loc and loc not in locales:
            locales.append(loc)
        segments.append(
            Segment(
                text=ph.get("text", ""),
                start_ms=start,
                end_ms=(start + dur) if start is not None and dur is not None else None,
                speaker=str(spk) if spk is not None else None,
                locale=loc,
            )
        )
        for w in ph.get("words") or []:
            ws, wd = w.get("offsetMilliseconds"), w.get("durationMilliseconds")
            words.append(
                Word(
                    text=w.get("text", ""),
                    start_ms=ws,
                    end_ms=(ws + wd) if ws is not None and wd is not None else None,
                    speaker=str(spk) if spk is not None else None,
                )
            )
    if not text:
        text = " ".join(s.text for s in segments).strip()
    return BatchResult(
        text=text,
        segments=segments,
        words=words,
        detected_locales=locales,
        speakers=len(speakers) or None,
        service_duration_ms=data.get("durationMilliseconds"),
        raw=data,
    )


class FastDefault(FastTranscriptionBase):
    type = "fast_default"
    description = "Fast transcription, default Azure Transcribe model"

    @classmethod
    def param_schema(cls, cfg: EngineConfig) -> list[Param]:
        return [
            Param("locales", "list", [], help="e.g. zh-CN; empty = multi-lingual auto detect"),
            *_common_params(),
        ]

    def _definition(self, p):
        d = super()._definition(p)
        locs = as_list(p.get("locales"))
        if locs:
            d["locales"] = locs
        return d


class FastLLM(FastTranscriptionBase):
    type = "fast_llm"
    description = "Fast transcription + enhancedMode = Azure LLM Speech"

    def problems(self) -> list[str]:
        return super().problems() + _region_problem(self, LLM_SPEECH_REGIONS, "LLM Speech")

    @classmethod
    def param_schema(cls, cfg: EngineConfig) -> list[Param]:
        return [
            Param("locales", "list", [], help="Optional; model auto-detects"),
            Param(
                "prompt",
                "string",
                "",
                help="Output-format prompt, e.g. 'Output must be in lexical format.' or "
                "'Transcribe verbatim, including all filler words and disfluencies'",
            ),
            *_common_params(),
        ]

    def _definition(self, p):
        d = super()._definition(p)
        em: dict[str, Any] = {"enabled": True, "task": "transcribe"}
        if (p.get("prompt") or "").strip():
            em["prompt"] = [p["prompt"].strip()]
        d["enhancedMode"] = em
        locs = as_list(p.get("locales"))
        d["locales"] = locs
        return d


class FastMAI(FastTranscriptionBase):
    type = "fast_mai"
    description = "Fast transcription + enhancedMode.model = MAI-Transcribe"

    def problems(self) -> list[str]:
        return super().problems() + _region_problem(self, MAI_TRANSCRIBE_REGIONS, "MAI-Transcribe (batch)")

    @classmethod
    def param_schema(cls, cfg: EngineConfig) -> list[Param]:
        return [
            Param("model", "enum", cfg.params.get("model", "MAI-Transcribe-2"),
                  ["MAI-Transcribe-2", "MAI-Transcribe-1.5"]),
            Param("locale", "string", "", help="Single language code (e.g. zh); empty = auto"),
            Param("transcribe_style", "enum", "verbatim", ["verbatim", "clean"],
                  help="MAI-Transcribe-2 only"),
            Param("timestamps", "enum", "word", ["none", "segment", "word"],
                  help="MAI-Transcribe-2 only"),
            *_common_params(),
        ]

    def _definition(self, p):
        d = super()._definition(p)
        em: dict[str, Any] = {"enabled": True, "model": p.get("model") or "MAI-Transcribe-2"}
        if em["model"] == "MAI-Transcribe-2":
            opts = {}
            if p.get("transcribe_style"):
                opts["transcribeStyle"] = p["transcribe_style"]
            if p.get("timestamps"):
                opts["timestamps"] = p["timestamps"]
            if opts:
                em["modelOptions"] = opts
        d["enhancedMode"] = em
        if "diarization" in d:
            d["diarization"].pop("maxSpeakers", None)  # "maxSpeakers is not supported for MAI transcription yet"
        if (p.get("locale") or "").strip():
            d["locales"] = [p["locale"].strip()]
        return d


async def probe_speech(resource) -> dict[str, Any]:
    url = f"{resource.endpoint.rstrip('/')}/speechtotext/models/base?api-version=2024-11-15&top=1"
    async with shared_client() as client:
        r = await client.get(url, headers=await auth_headers(resource))
    return {"ok": r.status_code < 400, "status": r.status_code,
            "problems": [] if r.status_code < 400 else [r.text[:300]]}
