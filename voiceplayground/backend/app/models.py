"""Unified data model shared by all engines, storage and the API."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class Word(BaseModel):
    text: str
    start_ms: float | None = None
    end_ms: float | None = None
    speaker: str | None = None


class Segment(BaseModel):
    text: str
    start_ms: float | None = None
    end_ms: float | None = None
    speaker: str | None = None
    locale: str | None = None


class BatchTimings(BaseModel):
    """All values in milliseconds, measured on the backend's monotonic clock from request start."""

    upload_ms: float | None = None  # request body fully handed to the socket
    ttfb_ms: float | None = None  # response headers received
    first_token_ms: float | None = None  # first streamed text delta (stream=true engines only)
    e2e_ms: float | None = None  # response body fully received
    auth_ms: float | None = None  # time spent obtaining auth (excluded from e2e)


class BatchResult(BaseModel):
    text: str = ""
    segments: list[Segment] = Field(default_factory=list)
    words: list[Word] = Field(default_factory=list)
    detected_locales: list[str] = Field(default_factory=list)
    speakers: int | None = None
    service_duration_ms: float | None = None  # audio duration reported by the service
    timings: BatchTimings = Field(default_factory=BatchTimings)
    http_status: int | None = None
    request_summary: dict[str, Any] = Field(default_factory=dict)  # what we sent (no secrets)
    raw: Any = None  # raw service response (kept for re-processing / debugging)


class EngineRunRequest(BaseModel):
    engine_id: str
    params: dict[str, Any] = Field(default_factory=dict)
    alias: str | None = None  # lets the same engine appear twice with different params


Status = Literal["pending", "running", "done", "error"]


class RtEvent(BaseModel):
    """One event from a realtime engine, stamped on the backend clock (ms since stream start).

    kind:
      connected  session ready to receive audio
      partial    provisional text of the current (not yet final) segment; replaces the previous partial
      final      final text of one segment; ``seg_end_ms`` = audio position where that speech ended
      error      service/connection error (``text`` = message)
      closed     engine finished
    """

    kind: Literal["connected", "partial", "final", "error", "closed",
                  # translation sessions:
                  "tgt_partial", "tgt_final", "audio_start", "audio_end"]
    t_ms: float
    text: str = ""
    seg_start_ms: float | None = None
    seg_end_ms: float | None = None
    seg: int | None = None  # translation: segment index the event belongs to
    audio_ms: float | None = None  # audio_end: duration of synthesized audio for the segment
    lang: str | None = None  # detected source language, when the service reports it
    speaker: str | None = None  # diarization label (e.g. "Guest-1") when the engine reports one


class RealtimeResult(BaseModel):
    events: list[RtEvent] = Field(default_factory=list)
    sample_rate: int | None = None
    request_summary: dict[str, Any] = Field(default_factory=dict)


class Attempt(BaseModel):
    index: int
    status: Status = "pending"
    result: BatchResult | None = None
    rt: RealtimeResult | None = None
    error: str | None = None


class EngineRun(BaseModel):
    key: str  # unique within a run (alias or engine_id)
    engine_id: str
    label: str
    params: dict[str, Any]
    status: Status = "pending"
    attempts: list[Attempt] = Field(default_factory=list)
    metrics: dict[str, Any] | None = None


class NormalizationOptions(BaseModel):
    lowercase: bool = True
    remove_punctuation: bool = True
    nfkc: bool = True  # full-width -> half-width etc.
    remove_fillers: bool = False
    extra_fillers: list[str] = Field(default_factory=list)
    tokenizer: Literal["auto", "word", "char"] = "auto"


class Run(BaseModel):
    id: str
    created_at: float
    mode: Literal["batch", "realtime", "translate"] = "batch"
    status: Status = "pending"
    audio: dict[str, Any]  # {id, name, path, duration_ms, size, mime}
    reference: str = ""
    normalization: NormalizationOptions = Field(default_factory=NormalizationOptions)
    repeats: int = 1
    concurrency: Literal["parallel", "sequential"] = "parallel"
    engines: list[EngineRun] = Field(default_factory=list)
    realtime: "RealtimeSession | None" = None
    translation: "TranslationSpec | None" = None


class TranslationSpec(BaseModel):
    source_language: str = "auto"  # auto | mixed | zh-CN | en-US ...
    target_language: str = "en"  # Translator / Live Interpreter code: en, zh-Hans, ja, ...
    reference_translation: str = ""
    evaluation: dict[str, Any] = Field(default_factory=dict)  # ASR-BLEU / LLM-judge results per engine


class RealtimeOptions(BaseModel):
    chunk_ms: int = Field(20, ge=10, le=200)
    speed: float = Field(1.0, ge=0)  # 1 = real time, 2 = twice as fast, 0 = as fast as possible
    commit_mode: Literal["vad", "interval", "end"] = "vad"
    commit_delay_ms: int = Field(300, ge=0, le=3000)
    interval_ms: int = Field(3000, ge=500, le=30000)
    tail_timeout_ms: int = Field(20000, ge=1000, le=120000)  # wait for trailing finals


class RealtimeSession(BaseModel):
    options: RealtimeOptions = Field(default_factory=RealtimeOptions)
    audio_ms: float = 0
    sample_rate: int = 16000
    vad_segments: list[tuple[float, float]] = Field(default_factory=list)
    commits: list[tuple[float, float]] = Field(default_factory=list)  # (at_ms, speech_end_ms)
    onset_ms: float | None = None
    # wall time (ms since stream start) at which chunk k was handed to all engines
    send_times: list[float] = Field(default_factory=list)
    started: bool = False
    # live state + pause/stop history (wall ms since stream start)
    sent_audio_ms: float = 0
    paused: bool = False
    pauses: list[list[float | None]] = Field(default_factory=list)  # [start, end] (end None while paused)
    stopped_at_ms: float | None = None  # audio position where the user stopped the stream early
    # browser-fed sessions (mic / client-paced file): audio end position of every received chunk,
    # parallel to send_times (chunk sizes vary, so position can't be derived from chunk_ms)
    chunk_ends: list[float] = Field(default_factory=list)
    source: Literal["file", "mic", "browser-file"] = "file"


Run.model_rebuild()
