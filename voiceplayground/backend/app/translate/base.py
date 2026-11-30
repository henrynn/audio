"""Shared pieces for speech-to-speech translation engines."""
from __future__ import annotations

import asyncio
from typing import Any, Callable

from ..models import RealtimeResult, RtEvent
from ..realtime.base import RealtimeEngine, SessionContext

OUT_RATE = 16000  # every engine's synthesized audio is normalized to 16 kHz mono PCM16

# Default neural voice per target language (multilingual voices where available)
VOICES = {
    "en": "en-US-AvaMultilingualNeural",
    "zh-Hans": "zh-CN-XiaoxiaoMultilingualNeural",
    "zh": "zh-CN-XiaoxiaoMultilingualNeural",
    "ja": "ja-JP-NanamiNeural",
    "ko": "ko-KR-SunHiNeural",
    "fr": "fr-FR-VivienneMultilingualNeural",
    "de": "de-DE-SeraphinaMultilingualNeural",
    "es": "es-ES-ElviraNeural",
    "it": "it-IT-ElsaNeural",
    "pt": "pt-BR-FranciscaNeural",
    "ru": "ru-RU-SvetlanaNeural",
}

# Locale used to transcribe synthesized output (ASR-BLEU) and to pick tokenization
TARGET_LOCALE = {"en": "en-US", "zh-Hans": "zh-CN", "zh": "zh-CN", "ja": "ja-JP", "ko": "ko-KR",
                 "fr": "fr-FR", "de": "de-DE", "es": "es-ES", "it": "it-IT", "pt": "pt-BR", "ru": "ru-RU"}


def strip_wav_header(b: bytes) -> bytes:
    """Speech SDK RIFF chunks start with a WAV header; return the raw PCM payload."""
    if b[:4] != b"RIFF":
        return b
    i = b.find(b"data", 12)
    return b[i + 8:] if i >= 0 else b[44:]


class TranslateContext(SessionContext):
    """SessionContext + synthesized-audio sink + a listener for pushing events to the client."""

    def __init__(self, loop: asyncio.AbstractEventLoop, result: RealtimeResult, *,
                 source_language: str, target_language: str,
                 on_event: Callable[[RtEvent], None] | None = None,
                 on_audio: Callable[[int, bytes], None] | None = None):
        super().__init__(loop, result, [], "", 0.0)
        self.source_language = source_language
        self.target_language = target_language
        self.on_event = on_event
        self.on_audio_cb = on_audio
        self.audio_chunks: list[tuple[float, int, bytes]] = []  # (t_ms, seg, pcm16@16k)

    def _append(self, ev: RtEvent) -> None:
        super()._append(ev)
        if self.on_event:
            self.on_event(ev)

    def emit_audio(self, seg: int, pcm: bytes) -> None:
        """Thread-safe: store a synthesized audio chunk and forward it to the client."""
        t = self.now_ms()

        def go():
            self.audio_chunks.append((t, seg, pcm))
            if self.on_audio_cb:
                self.on_audio_cb(seg, pcm)

        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is self.loop:
            go()
        else:
            self.loop.call_soon_threadsafe(go)


class TranslateEngine(RealtimeEngine):
    """Same lifecycle as realtime engines (open / push / finish / close); ctx is a TranslateContext."""

    sample_rate = 16000
    needs_commit = False
    ctx: TranslateContext | None

    def __init__(self, cfg, resource):
        super().__init__(cfg, resource)
        self.all_resources: dict[str, Any] = {}  # set by the registry (cascade needs several)

    def other_resource(self, key: str):
        rid = self.cfg.params.get(key)
        return self.all_resources.get(rid) if rid else None


AUTO_CANDIDATES = ["zh-CN", "en-US"]


def source_language_config(sdk, cfg, source_language: str, open_range_ok: bool = True,
                           candidates: list[str] | None = None) -> dict[str, Any]:
    """Speech SDK kwargs for the source-language choice; may set properties on cfg.

    open_range_ok: TranslationRecognizer (Live Interpreter) accepts open-range auto-detect; a plain
    SpeechRecognizer rejects it, so "auto" falls back to continuous LID over `candidates`.
    """
    if source_language == "auto" and open_range_ok:
        return {"auto_detect_source_language_config": sdk.languageconfig.AutoDetectSourceLanguageConfig()}
    if source_language == "auto":
        cfg.set_property(sdk.PropertyId.SpeechServiceConnection_LanguageIdMode, "Continuous")
        return {"auto_detect_source_language_config":
                sdk.languageconfig.AutoDetectSourceLanguageConfig(languages=candidates or AUTO_CANDIDATES)}
    if source_language == "mixed":
        cfg.set_property(sdk.PropertyId.SpeechServiceConnection_LanguageIdMode, "Continuous")
        return {"auto_detect_source_language_config":
                sdk.languageconfig.AutoDetectSourceLanguageConfig(languages=["zh-CN", "en-US"])}
    cfg.speech_recognition_language = source_language
    return {}


def v2_endpoint(https_endpoint: str) -> str:
    return https_endpoint.rstrip("/").replace("https://", "wss://") + "/stt/speech/universal/v2"
