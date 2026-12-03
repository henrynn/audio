"""Azure Speech SDK continuous recognition fed by a PushAudioInputStream at the pacer's rate.

One adapter covers several catalog entries via params:
  * standard real-time (fixed locale)                   postprocessing=None
  * + TrueText                                          postprocessing=TrueText
  * + monolingual post-stream refinement                postprocessing=PostRefinement, language_mode=fixed
  * + multilingual post-stream refinement (SDK>=1.50)   postprocessing=PostRefinement, language_mode=open_range
  * MAI-Transcribe-2-Streaming via SDK (SDK>=1.52)      model=mai-transcribe-2-streaming
  * + real-time diarization                             diarization=true -> ConversationTranscriber
    (fixed locale or continuous LID; not open-range LID; MAI-2 streaming returns no speaker IDs)

Never use AudioConfig(filename=...) for latency tests: the SDK reads files faster than real time.
"""
from __future__ import annotations

import asyncio
from typing import Any

from ..auth import SCOPES, entra_token
from ..config import EngineConfig
from ..engines.base import EngineError, Param, as_list
from .base import RealtimeEngine, SessionContext

TICKS_PER_MS = 10_000  # SDK offsets/durations are in 100 ns ticks


class SpeechSdkEngine(RealtimeEngine):
    type = "speech_sdk"
    description = "Azure Speech SDK continuous recognition (push stream, real-time pacing)"
    resource_kind = "speech"
    sample_rate = 16000
    needs_commit = False  # service-side endpointing

    @classmethod
    def param_schema(cls, cfg: EngineConfig) -> list[Param]:
        p = cfg.params
        return [
            Param("language_mode", "enum", p.get("language_mode", "fixed"),
                  ["fixed", "candidates", "open_range", "model_default"],
                  help="fixed = one locale (other languages get transcribed phonetically!); candidates = continuous "
                       "language ID over candidate_locales (code-switching); open_range = multilingual auto-detect; "
                       "model_default = let the model decide (MAI)"),
            Param("locale", "string", p.get("locale", "en-US"), help="Used when language_mode = fixed"),
            Param("candidate_locales", "list", p.get("candidate_locales", ["zh-CN", "en-US"]),
                  help="Used when language_mode = candidates (2-10 locales)"),
            Param("postprocessing", "enum", p.get("postprocessing", "None"), ["None", "TrueText", "PostRefinement"]),
            Param("model", "string", p.get("model", ""), help="e.g. mai-transcribe-2-streaming; empty = default model"),
            Param("segmentation_strategy", "enum", p.get("segmentation_strategy", "Default"), ["Default", "Semantic"]),
            Param("segmentation_silence_ms", "int", p.get("segmentation_silence_ms", 0),
                  help="0 = service default (~500). Higher = longer segments, later finals"),
            Param("phrase_list", "list", p.get("phrase_list", []), help="Phrases to boost, one per line"),
        ] + ([] if _is_mai(p.get("model")) else [
            Param("diarization", "bool", p.get("diarization", False),
                  help="Real-time speaker diarization (ConversationTranscriber): each final gets a speaker "
                       "label (Guest-1, Guest-2, ...). Works with fixed and candidates language modes"),
        ])

    def summary(self) -> dict[str, Any]:
        r = self.resource
        return {"sdk": _sdk_version(), "endpoint": r.endpoint if r else None, "region": r.region if r else None,
                "auth": ("entra (aad# token)" if r and r.auth == "entra" and r.resource_id else r.auth if r else None),
                "params": self.params,
                **({"recognizer": "ConversationTranscriber (diarization, no connection pre-open)"}
                   if getattr(self, "diarize", False) else {}),
                **({"language_mode_note": self.mode_note} if getattr(self, "mode_note", None) else {})}

    async def open(self, ctx: SessionContext, params: dict[str, Any]) -> None:
        import azure.cognitiveservices.speech as sdk

        self.ctx, self.params = ctx, params
        res = self.resource
        assert res is not None
        if res.auth == "entra":
            if res.resource_id:
                # "aad#<resource id>#<token>" + region: works without a custom subdomain.
                # Tokens last ~1h; sessions here are far shorter, so no refresh is needed.
                token = await entra_token(SCOPES["speech"])
                cfg = sdk.SpeechConfig(auth_token=f"aad#{res.resource_id}#{token}", region=res.region)
            else:
                try:
                    from azure.identity import DefaultAzureCredential
                except ImportError as e:
                    raise EngineError("auth: entra requires azure-identity (uv sync --extra entra)") from e
                cfg = sdk.SpeechConfig(token_credential=DefaultAzureCredential(), endpoint=res.endpoint)
        elif res.endpoint and "<" not in res.endpoint:
            cfg = sdk.SpeechConfig(subscription=res.key, endpoint=res.endpoint)
        else:
            cfg = sdk.SpeechConfig(subscription=res.key, region=res.region)

        mode = params.get("language_mode") or "fixed"
        self.diarize = bool(params.get("diarization"))
        self.mode_note = None
        if self.diarize and mode == "open_range":
            # ConversationTranscriber rejects open-range LID: use continuous LID over the candidates
            mode, self.mode_note = "candidates", "open_range -> candidates (diarization)"
        if mode == "fixed":
            cfg.speech_recognition_language = params.get("locale") or "en-US"
        if params.get("model"):
            cfg.model = params["model"]
        pp = params.get("postprocessing") or "None"
        if pp != "None":
            cfg.set_property(sdk.PropertyId.SpeechServiceResponse_PostProcessingOption, pp)
        if params.get("segmentation_strategy") == "Semantic":
            cfg.set_property(sdk.PropertyId.Speech_SegmentationStrategy, "Semantic")
        if int(params.get("segmentation_silence_ms") or 0) > 0:
            cfg.set_property(sdk.PropertyId.Speech_SegmentationSilenceTimeoutMs, str(int(params["segmentation_silence_ms"])))

        fmt = sdk.audio.AudioStreamFormat(samples_per_second=16000, bits_per_sample=16, channels=1)
        self.stream = sdk.audio.PushAudioInputStream(stream_format=fmt)
        audio_cfg = sdk.audio.AudioConfig(stream=self.stream)
        kwargs: dict[str, Any] = {"speech_config": cfg, "audio_config": audio_cfg}
        if mode == "open_range":
            kwargs["auto_detect_source_language_config"] = sdk.languageconfig.AutoDetectSourceLanguageConfig()
        elif mode == "candidates":
            cands = as_list(params.get("candidate_locales")) or ["zh-CN", "en-US"]
            # continuous LID: the language can switch within the session (default is at-start only)
            cfg.set_property(sdk.PropertyId.SpeechServiceConnection_LanguageIdMode, "Continuous")
            kwargs["auto_detect_source_language_config"] = sdk.languageconfig.AutoDetectSourceLanguageConfig(
                languages=cands)
        if self.diarize:
            if _is_mai(params.get("model")):
                raise EngineError("diarization: MAI-Transcribe-2-Streaming returns no speaker IDs")
            # speaker labels on partials too, so the live view can show who is talking
            cfg.set_property(sdk.PropertyId.SpeechServiceResponse_DiarizeIntermediateResults, "true")
            self.rec = sdk.transcription.ConversationTranscriber(**kwargs)
        else:
            self.rec = sdk.SpeechRecognizer(**kwargs)

        phrases = as_list(params.get("phrase_list"))
        if phrases:
            pl = sdk.PhraseListGrammar.from_recognizer(self.rec)
            for ph in phrases:
                pl.addPhrase(ph)

        loop = asyncio.get_running_loop()
        self.stopped = asyncio.Event()
        self.connected = asyncio.Event()
        last_partial = {"text": None}

        def speaker_of(r):
            s = getattr(r, "speaker_id", None) if self.diarize else None
            return s if s and s != "Unknown" else None

        def on_recognizing(evt):
            txt = evt.result.text or ""
            if txt != last_partial["text"]:
                last_partial["text"] = txt
                ctx.emit("partial", txt, speaker=speaker_of(evt.result))

        def on_recognized(evt):
            r = evt.result
            last_partial["text"] = None
            if r.reason == sdk.ResultReason.RecognizedSpeech and r.text:
                start = r.offset / TICKS_PER_MS
                ctx.emit("final", r.text, seg_start_ms=start, seg_end_ms=start + r.duration / TICKS_PER_MS,
                         speaker=speaker_of(r))

        def on_canceled(evt):
            d = evt.cancellation_details
            if d.reason == sdk.CancellationReason.Error:
                ctx.emit("error", f"{d.code}: {d.error_details}")
            loop.call_soon_threadsafe(self.stopped.set)

        if self.diarize:
            self.rec.transcribing.connect(on_recognizing)
            self.rec.transcribed.connect(on_recognized)
        else:
            self.rec.recognizing.connect(on_recognizing)
            self.rec.recognized.connect(on_recognized)
        self.rec.canceled.connect(on_canceled)
        self.rec.session_stopped.connect(lambda _e: loop.call_soon_threadsafe(self.stopped.set))

        # Pre-open the websocket so connection setup isn't charged to first-token latency.
        # ConversationTranscriber can't pre-open (Connection.open -> SPXERR_NOT_FOUND): there the
        # session_started event marks "connected", so its setup time is part of the first-token latency.
        if self.diarize:
            self.conn = None
            self.rec.session_started.connect(lambda _e: loop.call_soon_threadsafe(self.connected.set))
        else:
            self.conn = sdk.Connection.from_recognizer(self.rec)
            self.conn.connected.connect(lambda _e: loop.call_soon_threadsafe(self.connected.set))
            await asyncio.to_thread(self.conn.open, True)
        try:
            start = self.rec.start_transcribing_async if self.diarize else self.rec.start_continuous_recognition_async
            await asyncio.to_thread(lambda: start().get())
        except Exception as e:
            await asyncio.sleep(0.05)  # let the canceled callback land
            raise EngineError(self._first_error() or f"start failed: {e}") from e
        try:
            await asyncio.wait_for(self.connected.wait(), timeout=15)
        except TimeoutError as e:
            if self.stopped.is_set():
                raise EngineError(self._first_error() or "recognizer stopped while connecting") from e
            raise EngineError("timed out connecting to Speech service") from e
        ctx.emit("connected")

    def _first_error(self) -> str | None:
        """Root cause; later errors are usually knock-on state errors."""
        for ev in (self.ctx.result.events if self.ctx else []):
            if ev.kind == "error":
                return ev.text
        return None

    async def push(self, pcm: bytes, audio_end_ms: float) -> None:
        self.stream.write(pcm)  # non-blocking copy into the SDK's buffer

    async def finish(self, timeout_s: float) -> None:
        self.stream.close()  # end of stream -> SDK flushes and stops the session
        try:
            await asyncio.wait_for(self.stopped.wait(), timeout=timeout_s)
        except TimeoutError:
            self.ctx and self.ctx.emit("error", f"no session stop within {timeout_s:.0f}s")

    async def close(self) -> None:
        rec = getattr(self, "rec", None)
        if rec is not None:
            try:
                stop = rec.stop_transcribing_async if getattr(self, "diarize", False)                     else rec.stop_continuous_recognition_async
                await asyncio.wait_for(asyncio.to_thread(lambda: stop().get()), 10)
            except Exception:
                pass
            conn = getattr(self, "conn", None)
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass


def _is_mai(model: Any) -> bool:
    return "mai" in str(model or "").lower()


def _sdk_version() -> str:
    try:
        from importlib.metadata import version

        return version("azure-cognitiveservices-speech")
    except Exception:
        return "?"
