"""Cascaded speech translation: ASR (Speech SDK) -> text translation -> TTS (neural voice).

Each ASR final starts its translation immediately (segments translate concurrently); TTS runs
in segment order so the output audio plays sequentially, like a human interpreter's turn-taking.
MT backends:
  translator  Azure Translator text API v3 on an AIServices / Translator resource
  llm         chat completions on an Azure OpenAI deployment (context-aware: previous segments)
"""
from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx

from ..auth import SCOPES, auth_headers, credential
from ..config import EngineConfig
from ..engines.base import EngineError, Param
from .base import OUT_RATE, VOICES, TranslateContext, TranslateEngine, source_language_config

TICKS_PER_MS = 10_000

LANG_NAMES = {"en": "English", "zh-Hans": "Simplified Chinese", "zh": "Simplified Chinese", "ja": "Japanese",
              "ko": "Korean", "fr": "French", "de": "German", "es": "Spanish", "it": "Italian",
              "pt": "Portuguese", "ru": "Russian"}


class CascadeEngine(TranslateEngine):
    type = "cascade"
    description = "Cascade: ASR (Speech SDK) → text translation (Translator or LLM) → neural TTS"
    resource_kind = "speech"

    @classmethod
    def param_schema(cls, cfg: EngineConfig) -> list[Param]:
        p = cfg.params
        return [
            Param("mt", "enum", p.get("mt", "translator"), ["translator", "llm"], help="Text translation backend"),
            Param("voice", "string", p.get("voice", ""), help="Neural voice for TTS; empty = default for target"),
            Param("llm_context_segments", "int", p.get("llm_context_segments", 2),
                  help="LLM only: previous segments given as context"),
            Param("auto_candidates", "list", p.get("auto_candidates", ["zh-CN", "en-US"]),
                  help="Source language 'auto': continuous LID over these (open range isn't supported by ASR)"),
            Param("segmentation_silence_ms", "int", p.get("segmentation_silence_ms", 0),
                  help="ASR end-of-segment silence; 0 = service default. Lower = earlier translation"),
        ]

    def problems(self) -> list[str]:
        p = super().problems()
        mt = self.cfg.params.get("mt", "translator")
        if mt == "translator" and self.other_resource("mt_resource") is None:
            p.append(f"engine '{self.cfg.id}': params.mt_resource (Translator / AIServices resource) not set")
        if mt == "llm" and (self.other_resource("llm_resource") is None or not self.cfg.params.get("llm_deployment")):
            p.append(f"engine '{self.cfg.id}': params.llm_resource / llm_deployment not set")
        return p

    def summary(self) -> dict[str, Any]:
        return {"asr_tts_endpoint": self.resource.endpoint if self.resource else None,
                "mt": self.params.get("mt"), "voice": self._voice(), "params": self.params}

    def _voice(self) -> str:
        v = (self.params.get("voice") or "").strip()
        return v or VOICES.get(self.ctx.target_language if self.ctx else "en", VOICES["en"])

    # ------------------------------------------------------------------ setup
    def _speech_config(self, sdk):
        res = self.resource
        assert res is not None
        if res.auth == "entra":
            if res.regional_endpoint and res.resource_id:
                tok = credential().get_token(SCOPES["speech"]).token
                return sdk.SpeechConfig(auth_token=f"aad#{res.resource_id}#{tok}", region=res.region)
            return sdk.SpeechConfig(endpoint=res.endpoint, token_credential=credential())
        return sdk.SpeechConfig(endpoint=res.endpoint, subscription=res.key)

    async def open(self, ctx: TranslateContext, params: dict[str, Any]) -> None:  # type: ignore[override]
        import azure.cognitiveservices.speech as sdk

        self.ctx, self.params = ctx, params
        self.sdk = sdk
        self.http = httpx.AsyncClient(timeout=httpx.Timeout(30))
        self.mt = params.get("mt") or "translator"
        self.history: list[tuple[str, str]] = []
        loop = asyncio.get_running_loop()
        self.loop = loop

        # --- ASR
        cfg = self._speech_config(sdk)
        if int(params.get("segmentation_silence_ms") or 0) > 0:
            cfg.set_property(sdk.PropertyId.Speech_SegmentationSilenceTimeoutMs, str(int(params["segmentation_silence_ms"])))
        kwargs = source_language_config(sdk, cfg, ctx.source_language, open_range_ok=False,
                                        candidates=params.get("auto_candidates") or None)
        fmt = sdk.audio.AudioStreamFormat(samples_per_second=16000, bits_per_sample=16, channels=1)
        self.stream = sdk.audio.PushAudioInputStream(stream_format=fmt)
        self.rec = sdk.SpeechRecognizer(speech_config=cfg, audio_config=sdk.audio.AudioConfig(stream=self.stream), **kwargs)
        self.stopped = asyncio.Event()
        connected = asyncio.Event()
        self.segments: asyncio.Queue[tuple[int, asyncio.Task] | None] = asyncio.Queue()
        state = {"seg": 0, "last": None}

        def lang_of(result) -> str | None:
            try:
                return result.properties.get(sdk.PropertyId.SpeechServiceConnection_AutoDetectSourceLanguageResult) or None
            except Exception:
                return None

        def on_recognizing(evt):
            if evt.result.text and evt.result.text != state["last"]:
                state["last"] = evt.result.text
                ctx.emit("partial", evt.result.text, seg=state["seg"])

        def on_recognized(evt):
            r = evt.result
            state["last"] = None
            if r.reason != sdk.ResultReason.RecognizedSpeech or not (r.text or "").strip():
                return
            seg = state["seg"]
            state["seg"] = seg + 1
            start = r.offset / TICKS_PER_MS
            ctx.emit("final", r.text, seg=seg, seg_start_ms=start, seg_end_ms=start + r.duration / TICKS_PER_MS,
                     lang=lang_of(r))
            loop.call_soon_threadsafe(self._enqueue, seg, r.text)

        def on_canceled(evt):
            d = evt.cancellation_details
            if d.reason == sdk.CancellationReason.Error:
                ctx.emit("error", f"ASR {d.code}: {d.error_details}")
            loop.call_soon_threadsafe(self.stopped.set)

        self.rec.recognizing.connect(on_recognizing)
        self.rec.recognized.connect(on_recognized)
        self.rec.canceled.connect(on_canceled)
        self.rec.session_stopped.connect(lambda _e: loop.call_soon_threadsafe(self.stopped.set))
        self.conn = sdk.Connection.from_recognizer(self.rec)
        self.conn.connected.connect(lambda _e: loop.call_soon_threadsafe(connected.set))

        # --- TTS (pre-connected so the first segment doesn't pay connection setup)
        tcfg = self._speech_config(sdk)
        tcfg.speech_synthesis_voice_name = self._voice()
        tcfg.set_speech_synthesis_output_format(sdk.SpeechSynthesisOutputFormat.Raw16Khz16BitMonoPcm)
        self.synth = sdk.SpeechSynthesizer(speech_config=tcfg, audio_config=None)
        self.tts_conn = sdk.Connection.from_speech_synthesizer(self.synth)

        await asyncio.gather(
            asyncio.to_thread(self.conn.open, True),
            asyncio.to_thread(self.tts_conn.open, True),
            self._warm_mt(),
        )
        await asyncio.to_thread(lambda: self.rec.start_continuous_recognition_async().get())
        try:
            await asyncio.wait_for(connected.wait(), timeout=15)
        except TimeoutError as e:
            errs = [ev.text for ev in ctx.result.events if ev.kind == "error"]
            raise EngineError(errs[0] if errs else "timed out connecting ASR") from e
        self.worker = asyncio.create_task(self._tts_worker())
        ctx.emit("connected")

    async def _warm_mt(self) -> None:
        """One tiny request so TLS/connection setup and token fetch don't land on segment 1."""
        try:
            await self._translate("hello", warm=True)
        except Exception as e:
            raise EngineError(f"MT warm-up failed: {e}") from e

    # ------------------------------------------------------------------ pipeline
    def _enqueue(self, seg: int, text: str) -> None:
        task = asyncio.create_task(self._translate_seg(seg, text))
        self.segments.put_nowait((seg, task))

    async def _translate_seg(self, seg: int, text: str) -> str:
        try:
            out = await self._translate(text)
        except Exception as e:
            self.ctx and self.ctx.emit("error", f"MT segment {seg}: {type(e).__name__}: {e}")
            return ""
        if out:
            self.ctx and self.ctx.emit("tgt_final", out, seg=seg)
        self.history.append((text, out))
        return out

    async def _translate(self, text: str, warm: bool = False) -> str:
        tgt = self.ctx.target_language if self.ctx else "en"
        if self.mt == "translator":
            res = self.other_resource("mt_resource")
            url = f"{res.endpoint.rstrip('/')}/translator/text/v3.0/translate?api-version=3.0&to={tgt}"
            r = await self.http.post(url, headers=await auth_headers(res), json=[{"Text": text}])
            if r.status_code >= 400:
                raise EngineError(f"Translator HTTP {r.status_code}: {r.text[:200]}")
            return r.json()[0]["translations"][0]["text"].strip()
        res = self.other_resource("llm_resource")
        n_ctx = 0 if warm else int(self.params.get("llm_context_segments") or 0)
        context = "\n".join(f"- {s} => {t}" for s, t in self.history[-n_ctx:]) if n_ctx else ""
        system = (f"You are a professional simultaneous interpreter. Translate the user's utterance into "
                  f"{LANG_NAMES.get(tgt, tgt)}. Keep names and technical terms; output only the translation."
                  + (f"\nPrevious utterances (source => translation), for context only:\n{context}" if context else ""))
        body = {"model": self.params.get("llm_deployment") or self.cfg.params.get("llm_deployment"),
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": text}]}
        r = await self.http.post(f"{res.endpoint.rstrip('/')}/openai/v1/chat/completions",
                                 headers=await auth_headers(res), json=body)
        if r.status_code >= 400:
            raise EngineError(f"LLM HTTP {r.status_code}: {r.text[:200]}")
        return (r.json()["choices"][0]["message"]["content"] or "").strip()

    async def _tts_worker(self) -> None:
        """Synthesizes segments strictly in order, streaming audio chunks as they arrive."""
        sdk, ctx = self.sdk, self.ctx
        assert ctx is not None
        while (item := await self.segments.get()) is not None:
            seg, task = item
            text = await task
            if not text:
                continue
            state = {"started": False, "bytes": 0}

            def on_chunk(evt, seg=seg, state=state):
                audio = evt.result.audio_data
                if not audio:
                    return
                if not state["started"]:
                    state["started"] = True
                    ctx.emit("audio_start", seg=seg)
                state["bytes"] += len(audio)
                ctx.emit_audio(seg, bytes(audio))

            self.synth.synthesizing.connect(on_chunk)
            try:
                res = await asyncio.to_thread(lambda: self.synth.speak_text_async(text).get())
                if res.reason != sdk.ResultReason.SynthesizingAudioCompleted:
                    ctx.emit("error", f"TTS segment {seg}: {res.cancellation_details.error_details}")
            finally:
                self.synth.synthesizing.disconnect_all()
            await asyncio.sleep(0)  # let threadsafe chunk callbacks land before audio_end
            ctx.emit("audio_end", seg=seg, audio_ms=state["bytes"] / (OUT_RATE * 2) * 1000)

    # ------------------------------------------------------------------ lifecycle
    async def push(self, pcm: bytes, audio_end_ms: float) -> None:
        self.stream.write(pcm)

    async def finish(self, timeout_s: float) -> None:
        t0 = time.perf_counter()
        self.stream.close()
        try:
            await asyncio.wait_for(self.stopped.wait(), timeout=timeout_s)
        except TimeoutError:
            self.ctx and self.ctx.emit("error", f"ASR: no session stop within {timeout_s:.0f}s")
        self.segments.put_nowait(None)  # drain: translate + speak whatever is queued
        remaining = max(1.0, timeout_s - (time.perf_counter() - t0))
        try:
            await asyncio.wait_for(asyncio.shield(self.worker), timeout=remaining)
        except TimeoutError:
            self.ctx and self.ctx.emit("error", "TTS backlog not finished before timeout")

    async def close(self) -> None:
        for name in ("rec",):
            rec = getattr(self, name, None)
            if rec is not None:
                try:
                    await asyncio.wait_for(asyncio.to_thread(lambda: rec.stop_continuous_recognition_async().get()), 10)
                except Exception:
                    pass
        for c in (getattr(self, "conn", None), getattr(self, "tts_conn", None)):
            try:
                c and c.close()
            except Exception:
                pass
        w = getattr(self, "worker", None)
        if w and not w.done():
            w.cancel()
        if hasattr(self, "http"):
            await self.http.aclose()
