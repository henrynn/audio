"""Shared live conversation bridge. Browser audio is PCM16 mono at 24 kHz."""
from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import json
import logging
import math
import re
import struct
import time
import uuid
from collections.abc import Mapping
from contextlib import asynccontextmanager
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Response, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from . import settings
from .config import CommunicationProvider, Resource, load_config
from .communication_routes import (
    CASCADE_VOICES, GPT_LIVE_VOICES, cascade_connection, gpt_live_connection, speech_preview, voice_live_connection,
)

router = APIRouter(prefix="/api/communication")
log = logging.getLogger(__name__)
RATE = 24000


def event_value(event: Any, name: str) -> Any:
    value = getattr(event, name, None)
    if value is None and isinstance(event, Mapping):
        return event.get(name)
    return value


def audio_bytes(delta: Any) -> bytes:
    if isinstance(delta, bytes):
        pcm = delta
    elif isinstance(delta, str):
        try:
            pcm = base64.b64decode(delta, validate=True)
        except (ValueError, binascii.Error) as error:
            raise ValueError("Invalid base64 audio from Voice Agent") from error
    else:
        raise ValueError("Unsupported Voice Agent audio delta")
    if len(pcm) % 2:
        raise ValueError("Voice Agent returned an incomplete PCM16 sample")
    return pcm


def _plain(value: Any) -> Any:
    return value.as_dict() if hasattr(value, "as_dict") else value


def provider_voices(provider: CommunicationProvider) -> list[str]:
    if provider.type == "speech_cascade":
        return provider.voices or CASCADE_VOICES
    if provider.type == "gpt_live":
        return provider.voices or GPT_LIVE_VOICES
    if provider.type == "voice_live":
        return provider.voices or (["ava", "andrew"] if provider.voice_type == "azure-realtime-native" else CASCADE_VOICES)
    return []


def provider_problems(provider: CommunicationProvider, resources: dict[str, Resource] | None = None) -> list[str]:
    if provider.type != "foundry_voice_agent":
        resources = resources if resources is not None else load_config().resources
        problems = []
        required = [(provider.resource, "foundry" if provider.type == "voice_live" else "aoai")]
        if provider.type == "speech_cascade":
            required.append((provider.speech_resource, "speech"))
        for name, kind in required:
            res = resources.get(name)
            if res is None or res.kind != kind:
                problems.append(f"Configure a {kind} resource for {provider.label}")
                continue
            problems.extend(res.problems())
            url = urlsplit(res.endpoint)
            if url.scheme != "https" or not url.hostname or url.username or url.password or url.path.rstrip("/") or url.query or url.fragment:
                problems.append(f"Resource '{name}' must use an HTTPS base endpoint")
            if kind == "speech" and res.auth == "entra" and res.regional_endpoint and (not res.resource_id or not res.region):
                problems.append(f"Resource '{name}' needs a resource_id and region for regional Speech SDK authentication")
        if not provider.deployment or any(c in provider.deployment for c in ("<", "${")):
            problems.append(f"Configure a deployment for {provider.label}")
        if provider.type == "gpt_live" and any(v not in GPT_LIVE_VOICES for v in provider_voices(provider)):
            problems.append("Use marin or cedar for GPT Live")
        if provider.web_search and (not provider.delegation_deployment or any(c in provider.delegation_deployment for c in ("<", "${"))):
            problems.append("Configure the GPT Live Responses deployment before enabling web search")
        return problems
    url = urlsplit(provider.project_endpoint)
    problems = []
    if (url.scheme != "https" or not url.hostname or url.username or url.password or url.query
            or url.fragment or not re.fullmatch(r"/api/projects/[^/]+", url.path.rstrip("/"))
            or "<" in provider.project_endpoint or "${" in provider.project_endpoint):
        problems.append("Configure an HTTPS Foundry project endpoint ending in /api/projects/<project>")
    if not provider.agent_name or "<" in provider.agent_name or "${" in provider.agent_name:
        problems.append("Configure the existing Foundry voice agent name")
    if bool(provider.experiment_group) != bool(provider.noise_mode):
        problems.append("Configure experiment_group and noise_mode together for isolated noise profiles")
    return problems


def _provider(provider_id: str) -> CommunicationProvider:
    cfg = load_config()
    matches = [p for p in cfg.communication if p.id == provider_id]
    if len(matches) != 1:
        raise ValueError("Select a uniquely configured communication provider")
    provider = matches[0]
    problems = provider_problems(provider, cfg.resources)
    if problems:
        raise ValueError("; ".join(problems))
    return provider


@router.get("/providers")
def providers():
    cfg = load_config()
    return [{
        **p.model_dump(include={"id", "label", "type", "project_endpoint", "agent_name", "experiment_group",
                                "noise_mode", "deployment", "web_search"}),
        "voices": provider_voices(p),
        "problems": provider_problems(p, cfg.resources),
    } for p in cfg.communication]


@router.get("/voice-preview")
async def voice_preview(provider_id: str, voice: str):
    try:
        provider = _provider(provider_id)
        if provider.type != "speech_cascade" or voice not in provider_voices(provider):
            raise ValueError("Select an Azure Speech cascade voice for preview")
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    try:
        pcm = await speech_preview(load_config().resources[provider.speech_resource], voice)
    except Exception as error:
        log.exception("Live Communication voice preview failed")
        raise HTTPException(502, "Azure Speech did not generate the voice preview") from error
    return Response(pcm, media_type="audio/wav", headers={"Cache-Control": "private, max-age=3600"})


class ConversationEvent(BaseModel):
    kind: str
    t_ms: float
    text: str = ""
    item_id: str | None = None
    response_id: str | None = None
    latency_ms: float | None = None
    backchannel: bool = False
    start_ms: float | None = None
    end_ms: float | None = None


class ConversationRecord(BaseModel):
    id: str
    created_at: float
    provider_id: str
    label: str
    variant: str
    agent_name: str
    route: Literal["foundry_voice_agent", "speech_cascade", "voice_live", "gpt_live"] = "foundry_voice_agent"
    status: Literal["connecting", "running", "done", "error", "disconnected"] = "connecting"
    conversation_id: str | None = None
    connect_ms: float | None = None
    duration_ms: float = 0
    input_audio_ms: float = 0
    output_audio_ms: float = 0
    interruptions: int = 0
    requested_config: dict[str, Any] = Field(default_factory=dict)
    session_update: dict[str, Any] = Field(default_factory=dict)
    browser_audio: dict[str, Any] = Field(default_factory=dict)
    session_config: dict[str, Any] = Field(default_factory=dict)
    events: list[ConversationEvent] = Field(default_factory=list)
    error: str | None = None


def _save(record: ConversationRecord) -> None:
    directory = settings.DATA_DIR / "communication"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{record.id}.json"
    temporary = path.with_suffix(".tmp")
    temporary.write_text(record.model_dump_json(indent=2), encoding="utf-8")
    temporary.replace(path)


@router.get("/sessions")
def sessions():
    directory = settings.DATA_DIR / "communication"
    records = []
    for path in sorted(directory.glob("*.json"), reverse=True)[:100]:
        record = ConversationRecord.model_validate_json(path.read_text(encoding="utf-8"))
        records.append(record.model_dump())
    return records


@asynccontextmanager
async def voice_client(provider: CommunicationProvider):
    try:
        import aiohttp
        from azure.ai.projects.aio import AIProjectClient
        from azure.core.pipeline.transport import AioHttpTransport
        from azure.identity.aio import DefaultAzureCredential
    except ImportError as error:
        raise RuntimeError("Install voice dependencies: uv sync --extra entra --extra voice") from error

    async with DefaultAzureCredential(exclude_interactive_browser_credential=True) as credential:
        async with aiohttp.ClientSession(
            auto_decompress=False, headers={"Accept-Encoding": "gzip, deflate"},
        ) as http:
            transport = AioHttpTransport(session=http, session_owner=False)
            async with AIProjectClient(
                endpoint=provider.project_endpoint, credential=credential,
                allow_preview=True, transport=transport,
            ) as client:
                yield client


@asynccontextmanager
async def voice_connection(provider: CommunicationProvider):
    async with voice_client(provider) as client:
        async with client.beta.voice_agents.realtime.connect(agent_name=provider.agent_name) as connection:
            yield connection


def session_config(event: Any) -> dict[str, Any]:
    session = event_value(event, "session")
    audio = event_value(session, "audio")
    input_config, output_config = event_value(audio, "input"), event_value(audio, "output")
    for name, config in (("input", input_config), ("output", output_config)):
        fmt = event_value(config, "format")
        if event_value(fmt, "type") != "audio/pcm" or event_value(fmt, "rate") != RATE:
            raise ValueError(f"Configure Foundry {name} audio as PCM16 at 24000 Hz")
    detection = event_value(input_config, "turn_detection")
    if detection is None:
        raise ValueError("Enable turn detection in Foundry for hands-free conversation")
    if event_value(detection, "create_response") is False:
        raise ValueError("Enable automatic responses in Foundry for hands-free conversation")
    return {
        "model": event_value(session, "model"),
        "turn_detection": _plain(detection),
        "transcription": _plain(event_value(input_config, "transcription")),
        "noise_reduction": _plain(event_value(input_config, "noise_reduction")),
        "noise_reduction_reported": "noise_reduction" in (_plain(input_config) or {}),
        "echo_cancellation": _plain(event_value(input_config, "echo_cancellation")),
        "voice": _plain(event_value(output_config, "voice")),
        "sample_rate": RATE,
    }


Phrase = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class SessionOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    turn_detection: Literal["inherit", "semantic"] = "inherit"
    speech_start_detection: bool = True
    use_classifier: bool = True
    turn_taking_threshold: float = Field(0.5, ge=0, le=1)
    speaking_num_words: int = Field(3, ge=1)
    silent_num_words: int = Field(1, ge=1)
    acknowledgement_phrases: list[Phrase] = Field(
        default_factory=lambda: ["mm-hm", "uh-huh", "okay", "yeah", "right", "got it"], max_length=100,
    )
    interruption_phrases: list[Phrase] = Field(
        default_factory=lambda: ["stop", "wait", "hold on"], max_length=100,
    )
    end_of_utterance_detection: bool = True
    eou_timeout_ms: int = Field(1500, ge=1)
    noise_reduction: Literal[
        "inherit", "none", "azure_deep_noise_suppression",
        "azure_deep_noise_suppression_headset", "azure_personal_noise_suppression",
    ] = "inherit"


def session_overrides(options: SessionOptions) -> dict[str, Any]:
    audio_input: dict[str, Any] = {}
    if options.turn_detection == "semantic":
        audio_input["transcription"] = {"model": "azure-speech-streaming"}
        turn_detection: dict[str, Any] = {
            "type": "azure_semantic_vad_multilingual",
            "create_response": True,
            "interrupt_response": True,
        }
        if options.speech_start_detection:
            turn_detection["speech_start_detection"] = {
                "while_assistant_speaking": {
                    "acknowledgement_phrases": options.acknowledgement_phrases,
                    "interruption_phrases": options.interruption_phrases,
                    **({"turn_taking_classifier": {"threshold": options.turn_taking_threshold}}
                       if options.use_classifier else {}),
                    "num_words": options.speaking_num_words,
                },
                "while_assistant_not_speaking": {"num_words": options.silent_num_words},
            }
        if options.end_of_utterance_detection:
            turn_detection["end_of_utterance_detection"] = {
                "model": "microsoft-decision-1",
                "threshold_level": "high",
                "timeout_ms": options.eou_timeout_ms,
            }
        audio_input["turn_detection"] = turn_detection
    if options.noise_reduction != "inherit":
        # A session patch must explicitly clear inherited noise reduction; omission inherits.
        audio_input["noise_reduction"] = (
            None if options.noise_reduction == "none" else {"type": options.noise_reduction}
        )
    if not audio_input:
        return {}
    audio_input["echo_cancellation"] = {"type": "server_echo_cancellation"}
    return {"type": "realtime", "audio": {"input": audio_input}}


def session_patch(event: Any, requested: dict[str, Any]) -> dict[str, Any]:
    if not requested:
        return {}
    current = event_value(event_value(event_value(event, "session"), "audio"), "input")
    audio_input = dict(requested["audio"]["input"])
    for key in ("transcription", "noise_reduction"):
        if key in audio_input:
            try:
                verify_overrides(current, {key: audio_input[key]}, "session.audio.input")
            except ValueError as error:
                raise ValueError(
                    f"{key} must be configured before connecting; select a matching turn-test provider. {error}"
                ) from error
            del audio_input[key]
    if event_value(event_value(current, "echo_cancellation"), "type") == "server_echo_cancellation":
        audio_input.pop("echo_cancellation", None)
    turn = audio_input.get("turn_detection")
    current_turn = event_value(current, "turn_detection")
    if turn:
        for key in ("speech_start_detection", "end_of_utterance_detection"):
            if (event_value(current_turn, key) is not None) != (turn.get(key) is not None):
                raise ValueError(f"{key} must be enabled or disabled before connecting; select a matching preconfigured Agent")
    auto_truncate = event_value(current_turn, "auto_truncate")
    if turn and isinstance(auto_truncate, bool):
        audio_input["turn_detection"] = {**turn, "auto_truncate": auto_truncate}
    return {"type": "realtime", "audio": {"input": audio_input}} if audio_input else {}


def verify_overrides(actual: Any, requested: dict[str, Any], path: str = "session") -> None:
    actual = _plain(actual)
    for key, expected in requested.items():
        location = f"{path}.{key}"
        if not isinstance(actual, Mapping) or key not in actual:
            if expected is None and key != "noise_reduction":
                continue
            raise ValueError(f"Service did not report requested setting {location}; configuration was not verified")
        received = actual[key]
        if isinstance(expected, dict):
            verify_overrides(received, expected, location)
        elif received != expected:
            raise ValueError(f"Service did not retain requested setting {location}: expected {expected!r}, received {received!r}")


def verify_session_options(event: Any, requested: dict[str, Any], options: SessionOptions) -> None:
    session = event_value(event, "session")
    verify_overrides(session, requested)
    if options.turn_detection == "semantic":
        audio_input = event_value(event_value(session, "audio"), "input")
        turn = event_value(audio_input, "turn_detection")
        for key in ("speech_start_detection", "end_of_utterance_detection"):
            if not getattr(options, key) and event_value(turn, key) is not None:
                raise ValueError(f"Service retained {key} even though it was disabled")
        if options.speech_start_detection and event_value(turn, "keyword_interrupt") is not None:
            raise ValueError("Service retained keyword_interrupt, which cannot be combined with speech-start detection")
        speaking = event_value(event_value(turn, "speech_start_detection"), "while_assistant_speaking")
        silent = event_value(event_value(turn, "speech_start_detection"), "while_assistant_not_speaking")
        if options.speech_start_detection and event_value(silent, "turn_taking_classifier") is not None:
            raise ValueError("Service enabled a contextual classifier while the assistant was silent")
        if not options.use_classifier and event_value(speaking, "turn_taking_classifier") is not None:
            raise ValueError("Service retained the contextual classifier even though it was disabled")


def service_error(event: Any) -> str:
    error = event_value(event, "error")
    message = event_value(error, "message") or "Voice Agent rejected the request"
    code = event_value(error, "code")
    return f"{code}: {message}" if code else message


async def receive_session_config(connection: Any) -> tuple[Any, list[Any]]:
    pending = []
    try:
        async with asyncio.timeout(30):
            while True:
                event = await connection.recv()
                kind = event_value(event, "type")
                if kind == "session.updated":
                    return event, pending
                if kind == "error":
                    raise RuntimeError(service_error(event))
                pending.append(event)
    except TimeoutError as error:
        raise TimeoutError("Voice Agent did not confirm its session configuration within 30 seconds") from error


async def apply_overrides(connection: Any, requested: dict[str, Any]) -> tuple[Any, list[Any]]:
    # Raw JSON preserves advanced fields not yet exposed by the generated SDK models.
    await asyncio.wait_for(connection.send({"type": "session.update", "session": requested}), 15)
    return await receive_session_config(connection)


class StartSpec(BaseModel):
    provider_id: str
    variant: str = Field("", max_length=100)
    voice: str = Field("", max_length=100)
    voice_live_turn: Literal["server_vad", "azure_semantic_vad"] | None = None
    voice_live_interrupt: bool | None = None
    session_options: SessionOptions = Field(default_factory=SessionOptions)
    browser_noise_suppression: bool = True
    browser_audio_settings: dict[str, bool | None] = Field(default_factory=dict)


@router.websocket("/ws")
async def communication_ws(ws: WebSocket):
    await ws.accept()
    record: ConversationRecord | None = None
    tasks: list[asyncio.Task] = []
    started = time.perf_counter()
    write_lock = asyncio.Lock()
    disconnected = False

    async def send(message: dict | bytes) -> None:
        async with write_lock:
            if isinstance(message, bytes):
                await ws.send_bytes(message)
            else:
                await ws.send_json(message)

    try:
        spec = StartSpec.model_validate_json(await asyncio.wait_for(ws.receive_text(), 15))
        provider = _provider(spec.provider_id)
        voices = provider_voices(provider)
        if spec.voice and spec.voice not in voices:
            raise ValueError("Select a voice configured for this provider")
        requested = session_overrides(spec.session_options)
        if requested and provider.type != "foundry_voice_agent":
            raise ValueError("Foundry turn overrides are not supported by this route")
        if provider.type != "voice_live" and (spec.voice_live_turn is not None or spec.voice_live_interrupt is not None):
            raise ValueError("Voice Live turn settings are not supported by this route")
        voice = spec.voice or next(iter(voices), "")
        record = ConversationRecord(
            id=time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:8],
            created_at=time.time(), provider_id=provider.id, label=provider.label,
            variant=spec.variant.strip(), agent_name=provider.agent_name,
            route=provider.type, requested_config=requested,
            browser_audio={
                "requested": {
                    "noiseSuppression": spec.browser_noise_suppression,
                    "echoCancellation": True, "autoGainControl": True,
                },
                "reported": {
                    key: spec.browser_audio_settings.get(key)
                    for key in ("noiseSuppression", "echoCancellation", "autoGainControl")
                },
            },
        )
        _save(record)
        async with contextlib.AsyncExitStack() as stack:
            pending = []
            if provider.type == "foundry_voice_agent":
                connection = await asyncio.wait_for(stack.enter_async_context(voice_connection(provider)), 45)
                first = await asyncio.wait_for(connection.recv(), 30)
                if event_value(first, "type") != "session.created":
                    raise RuntimeError(service_error(first) if event_value(first, "error") else "Voice Agent did not create a session")
                record.conversation_id = event_value(first, "conversation_id")
                # session.created has service defaults, not the Agent definition.
                configured, pending = await receive_session_config(connection)
                record.session_config = session_config(configured)
                if provider.noise_mode is not None:
                    configured_input = event_value(event_value(event_value(configured, "session"), "audio"), "input")
                    verify_overrides(configured_input, {"noise_reduction": (
                        None if provider.noise_mode == "none" else {"type": provider.noise_mode}
                    )}, "session.audio.input")
                if record.requested_config:
                    record.session_update = session_patch(configured, record.requested_config)
                    if record.session_update:
                        configured, buffered = await apply_overrides(connection, record.session_update)
                        pending.extend(buffered)
                        record.session_config = session_config(configured)
                    verify_session_options(configured, record.requested_config, spec.session_options)
            else:
                resources = load_config().resources
                if provider.type == "voice_live":
                    mode = spec.voice_live_turn or "azure_semantic_vad"
                    interrupt = spec.voice_live_interrupt is not False
                    record.requested_config.update(voice=voice, turn_detection=mode, interrupt_response=interrupt)
                    adapter = voice_live_connection(provider, resources, voice, mode, interrupt)
                else:
                    factory = cascade_connection if provider.type == "speech_cascade" else gpt_live_connection
                    record.requested_config.update(voice=voice)
                    adapter = factory(provider, resources, voice)
                connection = await asyncio.wait_for(
                    stack.enter_async_context(adapter), 45,
                )
                record.session_config = connection.config
                record.conversation_id = getattr(connection, "session_id", None)
            record.connect_ms = (time.perf_counter() - started) * 1000
            started = time.perf_counter()
            record.status = "running"
            await send({"type": "ready", "record": record.model_dump(), "sample_rate": RATE})
            generation = 0
            active_response: str | None = None
            blocked: set[str] = set()
            speech_end: float | None = None
            timed_responses: set[str] = set()
            responding = False

            async def emit(
                kind: str, event: Any, text: str = "", latency: float | None = None, backchannel: bool = False,
            ) -> None:
                ev = ConversationEvent(
                    kind=kind, t_ms=(time.perf_counter() - started) * 1000, text=text,
                    item_id=event_value(event, "item_id"), response_id=event_value(event, "response_id"),
                    latency_ms=latency,
                    backchannel=backchannel,
                    start_ms=event_value(event, "start_ms"), end_ms=event_value(event, "end_ms"),
                )
                record.events.append(ev)
                await send({"type": "event", "event": ev.model_dump()})

            async def receive_service() -> None:
                nonlocal generation, active_response, speech_end, responding

                async def events():
                    for event in pending:
                        yield event
                    async for event in connection:
                        yield event

                async for event in events():
                    kind = event_value(event, "type")
                    response_id = event_value(event, "response_id")
                    if kind == "input_audio_buffer.speech_started":
                        if event_value(event, "no_interrupt"):
                            await emit("speech_started", event)
                            continue
                        if responding:
                            record.interruptions += 1
                        if active_response:
                            blocked.add(active_response)
                        generation += 1
                        responding = False
                        speech_end = None
                        await send({"type": "interrupted", "generation": generation})
                        await emit("speech_started", event)
                    elif kind == "input_audio_buffer.speech_stopped":
                        speech_end = (time.perf_counter() - started) * 1000
                        await emit("speech_stopped", event)
                    elif kind == "response.created":
                        response = event_value(event, "response")
                        active_response = event_value(response, "id")
                        responding = True
                        await emit("response_started", event)
                    elif kind == "response.output_audio.delta":
                        if response_id in blocked:
                            continue
                        pcm = audio_bytes(event_value(event, "delta"))
                        if not pcm:
                            continue
                        key = response_id or active_response or f"generation-{generation}"
                        if provider.type != "gpt_live" and key not in timed_responses:
                            timed_responses.add(key)
                            now = (time.perf_counter() - started) * 1000
                            latency = now - speech_end if speech_end is not None else None
                            await emit("first_audio", event, latency=latency)
                        record.output_audio_ms += len(pcm) / (RATE * 2) * 1000
                        prefix = struct.pack("<I", generation)
                        if provider.type == "gpt_live":
                            start, end = event.get("start_ms"), event.get("end_ms")
                            if start is None and end is None:
                                record.session_config["untimed_audio_frames"] = record.session_config.get("untimed_audio_frames", 0) + 1
                                start = end = math.nan
                            elif (not isinstance(start, (int, float)) or not isinstance(end, (int, float))
                                  or not math.isfinite(start) or not math.isfinite(end) or not 0 <= start <= end):
                                raise ValueError("GPT Live returned an invalid output audio timeline")
                            prefix += struct.pack("<dd", start, end)
                        await send(prefix + pcm)
                    elif kind in ("user_transcript_fragment", "agent_transcript_fragment"):
                        await emit(kind, event, event_value(event, "delta") or "")
                    elif kind == "conversation.item.input_audio_transcription.completed":
                        await emit(
                            "user_transcript", event, event_value(event, "transcript") or "",
                            backchannel=event_value(event, "backchannel") is True,
                        )
                    elif kind == "response.output_audio_transcript.done":
                        await emit("agent_transcript", event, event_value(event, "transcript") or event_value(event, "text") or "")
                    elif kind == "response.done":
                        response = event_value(event, "response")
                        if event_value(response, "status") == "failed":
                            error = event_value(event_value(response, "status_details"), "error")
                            raise RuntimeError(event_value(error, "message") or "Voice Agent response failed")
                        if event_value(response, "id") == active_response:
                            responding = False
                        await emit("response_done", event)
                    elif kind == "session.updated":
                        record.session_config = session_config(event)
                        if record.requested_config:
                            verify_session_options(event, record.requested_config, spec.session_options)
                        await send({"type": "session_config", "config": record.session_config})
                    elif kind in ("error", "conversation.item.input_audio_transcription.failed"):
                        raise RuntimeError(service_error(event))
                    elif kind in ("response.mcp_call.failed", "response.mcp_list_tools.failed"):
                        await emit("tool_error", event, f"Agent tool failure: {kind}")
                    elif kind == "response.function_call_arguments.done":
                        raise RuntimeError("The agent requested a client-side function; no local tool handler is configured")
                    elif kind in ("response.mcp_call.in_progress", "response.mcp_call.completed"):
                        await emit("tool_event", event, kind)
                    elif kind == "local_tool_unavailable":
                        await emit("tool_event", event, "GPT Live requested delegation; no client tools are configured.")
                    elif kind == "delegation_failed":
                        await emit("tool_error", event, "GPT Live Responses delegation failed.")
                    elif kind == "web_search_status":
                        await emit("tool_event", event, f"Web search: {event['status']}")
                if provider.type == "gpt_live" and record.status == "done":
                    return
                raise ConnectionError("Voice service disconnected before the conversation was stopped")

            async def receive_browser() -> str:
                while True:
                    message = await ws.receive()
                    if message["type"] == "websocket.disconnect":
                        return "disconnected"
                    if message.get("bytes") is not None:
                        pcm = message["bytes"]
                        if not pcm or len(pcm) % 2 or len(pcm) > RATE * 2:
                            raise ValueError("Expected 1 to 1000 ms of complete PCM16 microphone samples")
                        await asyncio.wait_for(connection.input_audio_buffer.append(audio=pcm), 15)
                        record.input_audio_ms += len(pcm) / (RATE * 2) * 1000
                    elif message.get("text"):
                        control = json.loads(message["text"])
                        if control.get("type") == "end":
                            return "done"
                        raise ValueError("Unsupported conversation control")

            browser_task = asyncio.create_task(receive_browser())
            service_task = asyncio.create_task(receive_service())
            tasks = [browser_task, service_task]

            async def stop_pumps() -> None:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

            stack.push_async_callback(stop_pumps)
            completed, _ = await asyncio.wait(tasks, timeout=3600, return_when=asyncio.FIRST_COMPLETED)
            if not completed:
                raise TimeoutError("Conversation reached the one-hour session limit")
            if service_task in completed:
                service_task.result()
            record.status = browser_task.result()
            disconnected = record.status == "disconnected"
            if provider.type == "gpt_live" and record.status == "done":
                try:
                    async with asyncio.timeout(8):
                        await connection.end()
                        await asyncio.shield(service_task)
                except TimeoutError:
                    raise RuntimeError("GPT Live did not confirm session close") from None
        record.duration_ms = (time.perf_counter() - started) * 1000
        _save(record)
        if not disconnected:
            await send({"type": "done", "record": record.model_dump()})
    except WebSocketDisconnect:
        disconnected = True
        if record:
            record.status = "disconnected"
    except Exception as error:
        log.exception("Live Communication session failed")
        if record:
            record.status, record.error = "error", str(error) or type(error).__name__
        try:
            await send({"type": "error", "message": str(error) or type(error).__name__})
        except (WebSocketDisconnect, RuntimeError, OSError):
            disconnected = True
    finally:
        if record:
            record.duration_ms = (time.perf_counter() - started) * 1000
            if record.status in ("connecting", "running"):
                record.status = "disconnected"
            _save(record)
        if not disconnected:
            await ws.close()
