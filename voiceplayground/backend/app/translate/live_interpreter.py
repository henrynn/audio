"""End-to-end speech translation: Azure Speech Live Interpreter (TranslationRecognizer, v2 endpoint).

Recognition, translation and synthesis happen in one service session; `voice: personal-voice`
keeps the speaker's timbre (limited-access feature), any neural voice name gives a standard voice.
"""
from __future__ import annotations

import asyncio
from typing import Any

from ..auth import credential
from ..config import EngineConfig
from ..engines.base import EngineError, Param
from .base import OUT_RATE, VOICES, TranslateContext, TranslateEngine, source_language_config, strip_wav_header, v2_endpoint

TICKS_PER_MS = 10_000


class LiveInterpreterEngine(TranslateEngine):
    type = "live_interpreter"
    description = "Live Interpreter: end-to-end speech translation + synthesis in one Speech session"
    resource_kind = "speech"

    @classmethod
    def param_schema(cls, cfg: EngineConfig) -> list[Param]:
        p = cfg.params
        return [
            Param("voice", "string", p.get("voice", "personal-voice"),
                  help="personal-voice (keeps the speaker's voice) or a neural voice name; empty = default for target"),
            # latency levers: speech is only synthesized once a segment is final, so shorter segments = earlier audio
            Param("segmentation_strategy", "enum", p.get("segmentation_strategy", "Default"), ["Default", "Semantic"],
                  help="Semantic: split at sentence boundaries, not only on silence"),
            Param("segmentation_silence_ms", "int", p.get("segmentation_silence_ms", 0),
                  help="End a segment after this much silence; 0 = service default (~500). Biggest latency lever "
                       "(measured: 150-250 ms halves Average Lagging). Ignored with Semantic (service rejects both)"),
            Param("llm", "bool", p.get("llm", False),
                  help="LLM-based Live Interpreter (endpoint ?setfeature=llm)"),
            Param("source_captions", "bool", p.get("source_captions", True),
                  help="Auto-detect mode returns no source text: run a side ASR on the same audio for captions "
                       "(display + source WER only; not part of the Live Interpreter path)"),
        ]

    def problems(self) -> list[str]:
        p = super().problems()
        r = self.resource
        if r is not None and r.regional_endpoint:
            p.append(f"resource '{r.id}': Live Interpreter needs a custom-domain endpoint")
        return p

    def summary(self) -> dict[str, Any]:
        out = {"endpoint": getattr(self, "endpoint", None) or (v2_endpoint(self.resource.endpoint) if self.resource else None),
               "params": self.params,
               "voice": self._voice()}
        if getattr(self, "captions", None) is not None:
            out["source_captions"] = "side ASR (continuous LID zh-CN/en-US); not part of the Live Interpreter path"
        if getattr(self, "forced_auto", False):
            out["note"] = "personal voice / LLM mode require auto-detected source language; ran with source=auto"
        return out

    def _voice(self) -> str:
        v = (self.params.get("voice") or "").strip()
        return v or VOICES.get(self.ctx.target_language if self.ctx else "en", VOICES["en"])

    async def open(self, ctx: TranslateContext, params: dict[str, Any]) -> None:  # type: ignore[override]
        import azure.cognitiveservices.speech as sdk

        self.ctx, self.params = ctx, params
        res = self.resource
        assert res is not None
        endpoint = v2_endpoint(res.endpoint) + ("?setfeature=llm" if params.get("llm") else "")
        self.endpoint = endpoint
        if res.auth == "entra":
            cfg = sdk.translation.SpeechTranslationConfig(endpoint=endpoint, token_credential=credential())
        else:
            cfg = sdk.translation.SpeechTranslationConfig(endpoint=endpoint, subscription=res.key)
        tgt = ctx.target_language
        cfg.add_target_language(tgt)
        cfg.voice_name = self._voice()
        cfg.set_speech_synthesis_output_format(sdk.SpeechSynthesisOutputFormat.Riff16Khz16BitMonoPcm)
        src_lang = ctx.source_language
        if (cfg.voice_name == "personal-voice" or params.get("llm")) and src_lang != "auto":
            # personal voice and the LLM backend only accept open-range language ID ("UND")
            src_lang = "auto"
            self.forced_auto = True
        kwargs = source_language_config(sdk, cfg, src_lang)
        semantic = params.get("segmentation_strategy") == "Semantic"
        if semantic:
            cfg.set_property(sdk.PropertyId.Speech_SegmentationStrategy, "Semantic")
        if not semantic and int(params.get("segmentation_silence_ms") or 0) > 0:
            cfg.set_property(sdk.PropertyId.Speech_SegmentationSilenceTimeoutMs, str(int(params["segmentation_silence_ms"])))
        # (Speech_SegmentationMaximumTimeMs was tried: the service rejects short caps with
        #  "Could not validate speech context", so it isn't offered.)

        fmt = sdk.audio.AudioStreamFormat(samples_per_second=16000, bits_per_sample=16, channels=1)
        self.stream = sdk.audio.PushAudioInputStream(stream_format=fmt)
        self.rec = sdk.translation.TranslationRecognizer(
            translation_config=cfg, audio_config=sdk.audio.AudioConfig(stream=self.stream), **kwargs)

        loop = asyncio.get_running_loop()
        self.stopped = asyncio.Event()
        connected = asyncio.Event()
        state = {"seg": 0, "syn_seg": 0, "syn_started": False, "syn_bytes": 0, "last_src": None, "last_tgt": None}

        def lang_of(result) -> str | None:
            try:
                return result.properties.get(sdk.PropertyId.SpeechServiceConnection_AutoDetectSourceLanguageResult) or None
            except Exception:
                return None

        def on_recognizing(evt):
            r = evt.result
            if r.text and r.text.strip(" .。") and r.text != state["last_src"]:
                state["last_src"] = r.text
                ctx.emit("partial", r.text, seg=state["seg"])
            tr = (r.translations.get(tgt) or "").strip()
            if tr and tr != state["last_tgt"]:
                state["last_tgt"] = tr
                ctx.emit("tgt_partial", tr, seg=state["seg"])

        def on_recognized(evt):
            r = evt.result
            state["last_src"] = state["last_tgt"] = None
            if r.reason != sdk.ResultReason.TranslatedSpeech or not (
                    (r.text or "").strip() or (r.translations.get(tgt) or "").strip()):
                return
            seg = state["seg"]
            src = (r.text or "").strip()
            src = "" if src.strip(" .。") == "" else src  # open-range LI returns no source text ("." / "")
            if src and getattr(self, "captions", None):
                self.captions.active = False  # LI returns its own source text (e.g. LLM mode): no duplicate captions
            if src and r.duration > 0:
                start = r.offset / TICKS_PER_MS
                ctx.emit("final", src, seg=seg, seg_start_ms=start, seg_end_ms=start + r.duration / TICKS_PER_MS,
                         lang=lang_of(r))
            elif src:  # text but no usable timing: scoring falls back to the shared VAD
                ctx.emit("final", src, seg=seg, lang=lang_of(r))
            # (no source text at all in open-range mode: side captions, if enabled, provide it)
            tr = (r.translations.get(tgt) or "").strip()
            if tr:
                ctx.emit("tgt_final", tr, seg=seg)
            state["seg"] = seg + 1

        def on_synthesizing(evt):
            audio = evt.result.audio
            seg = state["syn_seg"]
            if audio:
                pcm = strip_wav_header(bytes(audio))
                if not state["syn_started"]:
                    state["syn_started"] = True
                    ctx.emit("audio_start", seg=seg)
                state["syn_bytes"] += len(pcm)
                ctx.emit_audio(seg, pcm)
            else:  # empty chunk = this segment's synthesis is complete
                if state["syn_started"]:
                    ctx.emit("audio_end", seg=seg, audio_ms=state["syn_bytes"] / (OUT_RATE * 2) * 1000)
                    state["syn_seg"] = seg + 1
                state["syn_started"], state["syn_bytes"] = False, 0

        def on_canceled(evt):
            if evt.reason == sdk.CancellationReason.Error:
                ctx.emit("error", f"{evt.error_code}: {evt.error_details}")
            loop.call_soon_threadsafe(self.stopped.set)

        self.rec.recognizing.connect(on_recognizing)
        self.rec.recognized.connect(on_recognized)
        self.rec.synthesizing.connect(on_synthesizing)
        self.rec.canceled.connect(on_canceled)
        self.rec.session_stopped.connect(lambda _e: loop.call_soon_threadsafe(self.stopped.set))

        self.conn = sdk.Connection.from_recognizer(self.rec)
        self.conn.connected.connect(lambda _e: loop.call_soon_threadsafe(connected.set))
        self.captions = None
        if src_lang == "auto" and params.get("source_captions", True):
            self.captions = _SideCaptions(sdk, res, ctx)
        await asyncio.gather(asyncio.to_thread(self.conn.open, True),
                             *( [self.captions.open()] if self.captions else []))
        await asyncio.to_thread(lambda: self.rec.start_continuous_recognition_async().get())
        try:
            await asyncio.wait_for(connected.wait(), timeout=15)
        except TimeoutError as e:
            errs = [ev.text for ev in ctx.result.events if ev.kind == "error"]
            raise EngineError(errs[0] if errs else "timed out connecting to Live Interpreter") from e
        ctx.emit("connected")

    async def push(self, pcm: bytes, audio_end_ms: float) -> None:
        self.stream.write(pcm)
        if self.captions:
            self.captions.stream.write(pcm)

    async def finish(self, timeout_s: float) -> None:
        self.stream.close()
        if self.captions:
            self.captions.stream.close()
        try:
            await asyncio.wait_for(self.stopped.wait(), timeout=timeout_s)
        except TimeoutError:
            self.ctx and self.ctx.emit("error", f"no session stop within {timeout_s:.0f}s")
        if self.captions:
            try:
                await asyncio.wait_for(self.captions.stopped.wait(), timeout=10)
            except TimeoutError:
                pass

    async def close(self) -> None:
        cap = getattr(self, "captions", None)
        if cap is not None:
            await cap.close()
        rec = getattr(self, "rec", None)
        if rec is not None:
            try:
                await asyncio.wait_for(asyncio.to_thread(lambda: rec.stop_continuous_recognition_async().get()), 10)
            except Exception:
                pass
            try:
                self.conn.close()
            except Exception:
                pass


class _SideCaptions:
    """Source captions for Live Interpreter in auto-detect mode (classic mode returns no source transcript).
    Muted as soon as Live Interpreter returns source text of its own (LLM mode does).

    A separate SpeechRecognizer on the same audio. Its finals carry seg=None, so they show up as
    source text (and source WER) but never as Live Interpreter segment timing.
    """

    def __init__(self, sdk, res, ctx: TranslateContext):
        from .base import AUTO_CANDIDATES

        self.sdk, self.ctx = sdk, ctx
        cfg = sdk.SpeechConfig(endpoint=res.endpoint, token_credential=credential())
        cfg.set_property(sdk.PropertyId.SpeechServiceConnection_LanguageIdMode, "Continuous")
        self.stream = sdk.audio.PushAudioInputStream(sdk.audio.AudioStreamFormat(16000, 16, 1))
        self.rec = sdk.SpeechRecognizer(
            speech_config=cfg, audio_config=sdk.audio.AudioConfig(stream=self.stream),
            auto_detect_source_language_config=sdk.languageconfig.AutoDetectSourceLanguageConfig(languages=AUTO_CANDIDATES))
        self.stopped = asyncio.Event()
        self.active = True  # switched off once Live Interpreter itself returns source text

    async def open(self) -> None:
        sdk, ctx = self.sdk, self.ctx
        loop = asyncio.get_running_loop()

        def lang_of(r):
            try:
                return r.properties.get(sdk.PropertyId.SpeechServiceConnection_AutoDetectSourceLanguageResult) or None
            except Exception:
                return None

        self.rec.recognizing.connect(lambda e: self.active and e.result.text and ctx.emit("partial", e.result.text))
        self.rec.recognized.connect(lambda e: self.active and (e.result.reason == sdk.ResultReason.RecognizedSpeech
                                                               and e.result.text)
                                    and ctx.emit("final", e.result.text, lang=lang_of(e.result)))
        self.rec.session_stopped.connect(lambda _e: loop.call_soon_threadsafe(self.stopped.set))
        self.rec.canceled.connect(lambda _e: loop.call_soon_threadsafe(self.stopped.set))
        await asyncio.to_thread(lambda: self.rec.start_continuous_recognition_async().get())

    async def close(self) -> None:
        try:
            await asyncio.wait_for(asyncio.to_thread(lambda: self.rec.stop_continuous_recognition_async().get()), 10)
        except Exception:
            pass
