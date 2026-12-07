"""Adapters for the Azure Speech cascade and native GPT Live protocols."""
from __future__ import annotations

import asyncio
import base64
import json
import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace
from urllib.parse import urlencode, urlsplit

import httpx
import numpy as np
import websockets
from azure.core.exceptions import AzureError

from .auth import SCOPES, auth_headers, credential, entra_token
from .config import CommunicationProvider, Resource
from .translate.base import source_language_config

CASCADE_VOICES = ["en-US-AvaMultilingualNeural", "en-US-AndrewMultilingualNeural"]
GPT_LIVE_VOICES = ["marin", "cedar"]


def speech_config(sdk, res: Resource, token: str = ""):
    if res.auth == "key":
        return sdk.SpeechConfig(endpoint=res.endpoint, subscription=res.key)
    if res.regional_endpoint:
        return sdk.SpeechConfig(auth_token=f"aad#{res.resource_id}#{token}", region=res.region)
    return sdk.SpeechConfig(endpoint=res.endpoint, token_credential=credential())


async def speech_preview(res: Resource, voice: str) -> bytes:
    import azure.cognitiveservices.speech as sdk

    token = await entra_token(SCOPES["speech"]) if res.auth == "entra" and res.regional_endpoint else ""
    cfg = speech_config(sdk, res, token)
    cfg.speech_synthesis_voice_name = voice
    cfg.set_speech_synthesis_output_format(sdk.SpeechSynthesisOutputFormat.Riff24Khz16BitMonoPcm)
    synthesizer = sdk.SpeechSynthesizer(speech_config=cfg, audio_config=None)
    try:
        result = await asyncio.wait_for(asyncio.to_thread(
            synthesizer.speak_text_async("Hello! This is a preview of my voice. 你好，很高兴和你聊天。").get,
        ), 15)
    except (TimeoutError, asyncio.CancelledError):
        synthesizer.stop_speaking_async()
        raise
    if result.reason != sdk.ResultReason.SynthesizingAudioCompleted:
        raise RuntimeError(f"Voice preview failed: {result.cancellation_details.error_details}")
    return result.audio_data


class SpeechCascade:
    def __init__(self, provider, res, text_resource, voice, token, http):
        import azure.cognitiveservices.speech as sdk

        self.sdk = sdk
        self.provider, self.text_resource, self.http = provider, text_resource, http
        self.loop = asyncio.get_running_loop()
        self.events: asyncio.Queue[dict] = asyncio.Queue(512)
        self.ready = self.loop.create_future()
        self.closed = False
        self.turn: asyncio.Task | None = None
        self.response_id = None
        self.speaking = False
        self.history: list[dict[str, str]] = []
        self.pcm_tail = b""
        self.input_audio_buffer = SimpleNamespace(append=self.append)
        self.config = {
            "model": provider.deployment, "voice": voice, "sample_rate": 24000,
            "transcription": {"model": "azure-speech", "languages": provider.speech_languages},
            "turn_detection": {"type": "speech_segmentation", "silence_duration_ms": provider.silence_ms},
            "latency_reference": "final_stt_segment",
        }

        cfg = speech_config(sdk, res, token)
        cfg.set_property(sdk.PropertyId.Speech_SegmentationSilenceTimeoutMs, str(provider.silence_ms))
        languages = provider.speech_languages
        kwargs = source_language_config(sdk, cfg, "auto" if len(languages) > 1 else languages[0],
                                        open_range_ok=False, candidates=languages)
        fmt = sdk.audio.AudioStreamFormat(samples_per_second=16000, bits_per_sample=16, channels=1)
        self.stream = sdk.audio.PushAudioInputStream(stream_format=fmt)
        self.recognizer = sdk.SpeechRecognizer(speech_config=cfg, audio_config=sdk.audio.AudioConfig(stream=self.stream), **kwargs)
        self.recognizer.session_started.connect(lambda _: self.loop.call_soon_threadsafe(self.started))
        self.recognizer.session_stopped.connect(lambda _: self.loop.call_soon_threadsafe(self.failure, "Speech recognition stopped"))
        self.recognizer.canceled.connect(lambda e: self.loop.call_soon_threadsafe(
            self.failure, f"Speech recognition canceled: {e.cancellation_details.error_details or e.cancellation_details.reason}"))
        self.recognizer.speech_start_detected.connect(lambda _: self.loop.call_soon_threadsafe(self.speech_started))
        self.recognizer.recognizing.connect(lambda e: self.loop.call_soon_threadsafe(self.speech_started) if e.result.text else None)
        self.recognizer.recognized.connect(self.recognized)

        self.tts_cfg = speech_config(sdk, res, token)
        self.regional_resource = res if res.auth == "entra" and res.regional_endpoint else None
        self.tts_cfg.speech_synthesis_voice_name = voice
        self.tts_cfg.set_speech_synthesis_output_format(sdk.SpeechSynthesisOutputFormat.Raw24Khz16BitMonoPcm)
        self.synth = None

    def started(self):
        if not self.ready.done():
            self.ready.set_result(None)

    def failure(self, message):
        if self.closed:
            return
        if not self.ready.done():
            self.ready.set_exception(RuntimeError(message))
        else:
            self.emit("error", error={"message": message})

    def emit(self, kind, **fields):
        if self.closed:
            return
        if self.events.full():
            while not self.events.empty():
                self.events.get_nowait()
            self.events.put_nowait({"type": "error", "error": {"message": "Speech cascade output queue overflow"}})
            return
        self.events.put_nowait({"type": kind, **fields})

    async def open(self):
        await asyncio.to_thread(self.recognizer.start_continuous_recognition_async().get)
        await self.ready

    async def append(self, *, audio):
        raw = self.pcm_tail + audio
        groups = len(raw) // 6 * 6
        self.pcm_tail = raw[groups:]
        # Area-weighted 24 -> 16 kHz conversion, preserving phase across frames.
        if groups:
            samples = np.frombuffer(raw[:groups], dtype="<i2").astype(np.int32).reshape(-1, 3)
            out = np.column_stack(((2 * samples[:, 0] + samples[:, 1]) // 3,
                                   (samples[:, 1] + 2 * samples[:, 2]) // 3))
            self.stream.write(out.astype("<i2").tobytes())

    def speech_started(self):
        if self.closed or self.speaking:
            return
        self.speaking = True
        self.cancel_turn()
        self.emit("input_audio_buffer.speech_started")

    def recognized(self, event):
        result = event.result
        if result.reason in (self.sdk.ResultReason.RecognizedSpeech, self.sdk.ResultReason.NoMatch):
            self.loop.call_soon_threadsafe(self.final_segment, result.text.strip() if result.text else "")

    def final_segment(self, text):
        if self.closed:
            return
        self.speech_started()
        self.speaking = False
        if not text:
            return
        self.emit("input_audio_buffer.speech_stopped")
        self.emit("conversation.item.input_audio_transcription.completed", transcript=text)
        response_id = self.response_id = uuid.uuid4().hex
        self.turn = asyncio.create_task(self.reply(text, response_id))

    def cancel_turn(self):
        self.response_id = None
        if self.turn and not self.turn.done():
            self.turn.cancel()

    def synthesis_audio(self, response_id, pcm):
        if response_id == self.response_id:
            self.emit("response.output_audio.delta", response_id=response_id, delta=pcm)

    async def reply(self, text, response_id):
        self.emit("response.created", response={"id": response_id})
        user = {"role": "user", "content": text}
        try:
            headers = await auth_headers(self.text_resource)
            response = await self.http.post(
                self.text_resource.endpoint.rstrip("/") + "/openai/v1/chat/completions",
                headers=headers,
                json={"model": self.provider.deployment, "max_completion_tokens": 512,
                      "messages": [{"role": "system", "content": self.provider.instructions}, *self.history[-16:], user]},
            )
            if not response.is_success:
                raise RuntimeError(f"Text model '{self.provider.deployment}' returned HTTP {response.status_code}")
            result = response.json()["choices"][0]["message"]
            answer = (result.get("content") or result.get("refusal") or "").strip()
            if not answer:
                raise RuntimeError("Text model returned no answer to synthesize")

            sdk = self.sdk
            token = await entra_token(SCOPES["speech"]) if self.regional_resource else ""
            synth = self.synth = sdk.SpeechSynthesizer(speech_config=self.tts_cfg, audio_config=None)
            if self.regional_resource:
                synth.authorization_token = f"aad#{self.regional_resource.resource_id}#{token}"
            synth.synthesizing.connect(lambda e: self.loop.call_soon_threadsafe(
                self.synthesis_audio, response_id, e.result.audio_data))
            try:
                spoken = await asyncio.to_thread(synth.speak_text_async(answer).get)
            except asyncio.CancelledError:
                synth.stop_speaking_async()
                raise
            finally:
                self.synth = None
            if spoken.reason != sdk.ResultReason.SynthesizingAudioCompleted:
                raise RuntimeError(f"Speech synthesis failed: {spoken.cancellation_details.error_details}")
            self.history[:] = [*self.history[-14:], user, {"role": "assistant", "content": answer}]
            self.emit("response.output_audio_transcript.done", response_id=response_id, transcript=answer)
            self.emit("response.done", response={"id": response_id, "status": "completed"})
        except (AzureError, httpx.HTTPError, RuntimeError, OSError, ValueError, KeyError, IndexError) as error:
            self.failure(str(error) or type(error).__name__)

    async def __aiter__(self):
        while True:
            event = await self.events.get()
            if event["type"] == "response.output_audio.delta" and event["response_id"] != self.response_id:
                continue
            yield event

    async def close(self):
        self.closed = True
        self.cancel_turn()
        self.stream.close()
        if self.turn:
            await asyncio.gather(self.turn, return_exceptions=True)
        await asyncio.wait_for(asyncio.to_thread(self.recognizer.stop_continuous_recognition_async().get), 5)


@asynccontextmanager
async def cascade_connection(provider, resources, voice):
    res = resources[provider.speech_resource]
    txt = resources[provider.resource]
    token = await entra_token(SCOPES["speech"]) if res.auth == "entra" and res.regional_endpoint else ""
    async with httpx.AsyncClient(timeout=30, follow_redirects=False) as http:
        cascade = SpeechCascade(provider, res, txt, voice, token, http)
        try:
            await cascade.open()
            yield cascade
        finally:
            await cascade.close()


class JsonAudioSocket:
    def __init__(self, socket, input_type):
        self.socket, self.input_type = socket, input_type
        self.input_audio_buffer = SimpleNamespace(append=self.append)

    async def send(self, kind, **fields):
        await self.socket.send(json.dumps({"type": kind, "event_id": uuid.uuid4().hex, **fields}))

    async def append(self, *, audio):
        await self.send(self.input_type, audio=base64.b64encode(audio).decode("ascii"))

    async def recv(self):
        return json.loads(await self.socket.recv())


class VoiceLive(JsonAudioSocket):
    async def start(self, provider, voice, mode, interrupt):
        created = await self.recv()
        if created["type"] != "session.created":
            raise RuntimeError(created.get("error", {}).get("message") or "Voice Live did not create a session")
        requested = {
            "instructions": provider.instructions, "modalities": ["audio"],
            "input_audio_format": "pcm16", "input_audio_sampling_rate": 24000, "output_audio_format": "pcm16",
            "voice": {"type": provider.voice_type, "name": voice},
            "input_audio_transcription": {"model": "azure-speech"},
            "turn_detection": {"type": mode, "create_response": True, "interrupt_response": interrupt},
        }
        await self.send("session.update", session=requested)
        updated = await self.recv()
        if updated["type"] != "session.updated":
            raise RuntimeError(updated.get("error", {}).get("message") or "Voice Live did not confirm session settings")
        session = updated["session"]
        keys = ("input_audio_format", "input_audio_sampling_rate", "output_audio_format")
        if session.get("model") != provider.deployment or any(session.get(k) != requested[k] for k in keys):
            raise RuntimeError("Voice Live did not confirm the requested model and audio formats")
        for key in ("voice", "input_audio_transcription", "turn_detection"):
            if any((session.get(key) or {}).get(k) != v for k, v in requested[key].items()):
                raise RuntimeError(f"Voice Live did not confirm requested {key} settings")
        self.session_id = session.get("id")
        self.interrupt = interrupt
        self.config = {
            "model": session["model"], "voice": session["voice"], "sample_rate": 24000,
            "turn_detection": session["turn_detection"], "transcription": session["input_audio_transcription"],
        }

    async def __aiter__(self):
        async for message in self.socket:
            event = json.loads(message)
            kind = event["type"]
            if kind in ("response.audio.delta", "response.audio_transcript.done"):
                event["type"] = kind.replace("response.", "response.output_", 1)
            if kind == "session.updated":
                continue  # No later browser-driven updates are supported on this route.
            if kind == "input_audio_buffer.speech_started" and not self.interrupt:
                event["no_interrupt"] = True
            yield event


@asynccontextmanager
async def voice_live_connection(provider, resources, voice, mode, interrupt):
    res = resources[provider.resource]
    query = urlencode({"api-version": "2026-07-15", "model": provider.deployment})
    url = f"wss://{urlsplit(res.endpoint).netloc}/voice-live/realtime?{query}"
    headers = await auth_headers(res)
    async with websockets.connect(url, additional_headers=headers, proxy=None, close_timeout=3) as socket:
        connection = VoiceLive(socket, "input_audio_buffer.append")
        await connection.start(provider, voice, mode, interrupt)
        yield connection


def gpt_live_session(provider: CommunicationProvider, voice: str) -> dict:
    if provider.web_search and not provider.delegation_deployment:
        raise ValueError("Configure a Responses deployment to enable GPT Live web search")
    delegation = {"type": "client"}
    if provider.web_search:
        delegation = {"type": "responses", "responses": {
            "model": provider.delegation_deployment, "tools": [{"type": "web_search"}], "tool_choice": "auto",
        }}
    return {"model": provider.deployment, "instructions": provider.instructions,
            "audio": {"output": {"voice": voice}}, "delegation": delegation}


class GptLive(JsonAudioSocket):
    async def start(self, provider, voice):
        await self.send("session.start", session=gpt_live_session(provider, voice))
        event = await self.recv()
        if event["type"] == "error":
            raise RuntimeError(event.get("error", {}).get("message") or "GPT Live rejected session.start")
        if event["type"] != "session.started":
            raise RuntimeError(f"Expected GPT Live session.started, received {event['type']}")
        session = event["session"]
        self.session_id = session.get("id")
        actual_voice = session.get("audio", {}).get("output", {}).get("voice")
        fmt = session.get("audio", {}).get("format") or {}
        if (session.get("model") != provider.deployment or actual_voice != voice
                or fmt.get("type") != "audio/pcm" or fmt.get("rate") != 24000):
            raise RuntimeError("GPT Live did not confirm the requested model, voice and PCM24k format")
        if (session.get("delegation") or {}).get("type") != ("responses" if provider.web_search else "client"):
            raise RuntimeError("GPT Live did not confirm the requested delegation mode")
        self.web_search = provider.web_search
        self.config = {"model": session["model"], "voice": actual_voice, "sample_rate": 24000,
                       "web_search": self.web_search, "turn_detection": {"type": "native_duplex"}}

    async def end(self):
        await self.send("session.close")

    async def __aiter__(self):
        async for message in self.socket:
            event = json.loads(message)
            kind = event["type"]
            if kind == "session.closed":
                self.config["usage"] = event.get("usage")
                self.config["close_reason"] = event.get("reason")
                return
            if kind == "session.output_audio.delta":
                yield {**event, "type": "response.output_audio.delta"}
            elif kind in ("session.input_transcript.delta", "session.output_transcript.delta"):
                speaker = "user" if kind == "session.input_transcript.delta" else "agent"
                yield {**event, "type": f"{speaker}_transcript_fragment"}
            elif kind == "session.delegation.created" and not self.web_search:
                yield {"type": "local_tool_unavailable"}
            elif kind == "response.event" and self.web_search:
                nested = event.get("event") or {}
                if nested.get("type") == "response.failed":
                    yield {"type": "delegation_failed"}
                elif nested.get("type") in ("response.web_search_call.in_progress", "response.web_search_call.completed"):
                    yield {"type": "web_search_status", "status": nested["type"].rsplit(".", 1)[-1]}
            elif kind == "error":
                yield event
        raise ConnectionError("GPT Live disconnected without confirming session close")


@asynccontextmanager
async def gpt_live_connection(provider, resources, voice):
    res = resources[provider.resource]
    url = f"wss://{urlsplit(res.endpoint).netloc}/openai/v1/live/sessions"
    async with websockets.connect(url, additional_headers=await auth_headers(res), proxy=None, close_timeout=3) as socket:
        connection = GptLive(socket, "session.input_audio.append")
        await connection.start(provider, voice)
        yield connection
