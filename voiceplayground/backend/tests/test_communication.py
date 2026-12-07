import asyncio
import base64
import copy
import json
import math
import struct
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import communication, settings
from app.communication_routes import GptLive, SpeechCascade, VoiceLive, gpt_live_session
from app.config import CommunicationProvider, PlaygroundConfig, Resource
from app.main import app


def test_gpt_live_search_is_server_only_and_requires_delegation_model():
    p = CommunicationProvider(id="live", label="Live", type="gpt_live", deployment="gpt-live-1",
                              delegation_deployment="backend")
    assert gpt_live_session(p, "cedar")["delegation"] == {"type": "client"}
    p.web_search = True
    delegation = gpt_live_session(p, "cedar")["delegation"]["responses"]
    assert delegation["model"] == "backend"
    assert delegation["tools"] == [{"type": "web_search"}]
    p.delegation_deployment = ""
    with pytest.raises(ValueError, match="Responses deployment"):
        gpt_live_session(p, "cedar")


def test_gpt_live_bridge_preserves_media_timeline_and_final_usage(monkeypatch, tmp_path):
    p = CommunicationProvider(id="live", label="Live", type="gpt_live", deployment="gpt-live-1", resource="aoai")
    resource = Resource(id="aoai", kind="aoai", endpoint="https://test.openai.azure.com", auth="entra")
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    monkeypatch.setattr(communication, "load_config", lambda: PlaygroundConfig(communication=[p], resources={"aoai": resource}))
    sent = []

    @asynccontextmanager
    async def connect(provider, resources, voice):
        events = asyncio.Queue()
        events.put_nowait({"type": "session.started", "session": {
            "id": "test-live", "model": provider.deployment, "delegation": {"type": "client"},
            "audio": {"output": {"voice": voice}, "format": {"type": "audio/pcm", "rate": 24000}},
        }})

        class Socket:
            async def send(self, raw):
                event = json.loads(raw)
                sent.append(event)
                if event["type"] == "session.input_audio.append":
                    events.put_nowait({"type": "session.input_transcript.delta", "delta": "hi", "start_ms": 5, "end_ms": 20})
                    events.put_nowait({"type": "session.output_audio.delta", "delta": "AAA=", "start_ms": 120, "end_ms": 121})
                    events.put_nowait({"type": "session.output_audio.delta", "delta": "AAA="})
                if event["type"] == "session.close":
                    events.put_nowait({"type": "session.closed", "usage": {"output_tokens": 2}, "reason": "close_requested"})

            async def recv(self):
                return json.dumps(await events.get())

            def __aiter__(self):
                return self

            async def __anext__(self):
                return await self.recv()

        adapter = GptLive(Socket(), "session.input_audio.append")
        await adapter.start(provider, voice)
        yield adapter

    monkeypatch.setattr(communication, "gpt_live_connection", connect)
    client = TestClient(app)
    with client.websocket_connect("/api/communication/ws") as ws:
        ws.send_json({"provider_id": p.id, "voice": "cedar"})
        assert ws.receive_json()["record"]["session_config"]["voice"] == "cedar"
        ws.send_bytes(b"\0\0")
        fragment = ws.receive_json()["event"]
        assert (fragment["kind"], fragment["start_ms"], fragment["end_ms"]) == ("user_transcript_fragment", 5, 20)
        assert ws.receive_bytes() == struct.pack("<Idd", 0, 120, 121) + b"\0\0"
        untimed = ws.receive_bytes()
        generation, start, end = struct.unpack("<Idd", untimed[:20])
        assert generation == 0 and math.isnan(start) and math.isnan(end) and untimed[20:] == b"\0\0"
        ws.send_json({"type": "end"})
        record = ws.receive_json()["record"]
        assert record["status"] == "done"
        assert record["session_config"]["usage"] == {"output_tokens": 2}
        assert record["session_config"]["untimed_audio_frames"] == 1
        assert [e["kind"] for e in record["events"]] == ["user_transcript_fragment"]
    assert client.get("/api/communication/sessions").json()[0]["id"] == record["id"]
    assert [event["type"] for event in sent] == ["session.start", "session.input_audio.append", "session.close"]


@pytest.mark.asyncio
async def test_voice_live_maps_audio_and_respects_disabled_barge_in():
    async def events():
        yield json.dumps({"type": "input_audio_buffer.speech_started"})
        yield json.dumps({"type": "response.audio.delta", "delta": "AAA="})

    adapter = VoiceLive(events(), "input_audio_buffer.append")
    adapter.interrupt = False
    speech, output = [event async for event in adapter]
    assert speech["no_interrupt"] is True
    assert output == {"type": "response.output_audio.delta", "delta": "AAA="}


@pytest.mark.asyncio
async def test_cascade_drops_already_queued_audio_on_barge_in():
    cascade = SpeechCascade.__new__(SpeechCascade)
    cascade.closed = cascade.speaking = False
    cascade.turn = None
    cascade.events = asyncio.Queue()
    cascade.response_id = "old-turn"
    cascade.synthesis_audio("old-turn", b"\0\0")
    cascade.speech_started()
    cascade.synthesis_audio("old-turn", b"\0\0")
    assert await anext(aiter(cascade)) == {"type": "input_audio_buffer.speech_started"}
    assert cascade.events.empty()


def created_session(rate=24000):
    return {
        "type": "session.created", "conversation_id": "conversation-test",
        "session": {"type": "realtime", "model": "azure-realtime", "audio": {
            "input": {
                "format": {"type": "audio/pcm", "rate": rate},
                "turn_detection": communication.session_overrides(
                    communication.SessionOptions(turn_detection="semantic"),
                )["audio"]["input"]["turn_detection"],
                "transcription": {"model": "azure-speech-streaming", "language": "zh-CN,en-US"},
                "noise_reduction": None, "echo_cancellation": {"type": "server_echo_cancellation"},
            },
            "output": {"format": {"type": "audio/pcm", "rate": rate}, "voice": "agent-configured-voice"},
        }},
    }


@pytest.fixture
def voice(monkeypatch, tmp_path):
    provider = CommunicationProvider(
        id="test.voice", label="Test Voice Agent",
        project_endpoint="https://test.services.ai.azure.com/api/projects/test",
        agent_name="configured-agent",
    )
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    monkeypatch.setattr(communication, "load_config", lambda: PlaygroundConfig(communication=[provider]))

    class Connection:
        def __init__(self):
            self.input_audio_buffer = self
            self.queue = asyncio.Queue()
            self.appended = []
            self.closed = False
            self.first = created_session()
            self.created = False
            self.initialized = False
            self.initial_update = None
            self.sent = []
            self.override_reply = None
            self.before_update = []

        async def recv(self):
            if not self.created:
                self.created = True
                return self.first
            if not self.initialized:
                self.initialized = True
                updated = copy.deepcopy(self.initial_update or self.first)
                updated["type"] = "session.updated"
                return updated
            return await self.queue.get()

        async def send(self, event):
            self.sent.append(event)
            updated = copy.deepcopy(self.initial_update or self.first)
            updated["type"] = "session.updated"

            def merge(target, patch):
                for key, value in patch.items():
                    if isinstance(value, dict) and key != "turn_detection":
                        merge(target.setdefault(key, {}), value)
                    else:
                        target[key] = value

            merge(updated["session"], event["session"])
            for pending in self.before_update:
                await self.queue.put(pending)
            await self.queue.put(self.override_reply or updated)

        async def append(self, *, audio):
            self.appended.append(audio)
            index = len(self.appended)
            if index > 1:
                await self.queue.put({
                    "type": "response.output_audio.delta", "response_id": "response-1",
                    "delta": base64.b64encode(b"\x07\x08" * 10).decode(),
                })
            for event in [
                {"type": "input_audio_buffer.speech_started"},
                # The previous response can still be in flight when barge-in is detected.
                *([{"type": "response.output_audio.delta", "response_id": "response-1",
                    "delta": b"\x07\x08" * 10}] if index > 1 else []),
                {"type": "input_audio_buffer.speech_stopped"},
                {"type": "conversation.item.input_audio_transcription.completed",
                 "item_id": f"user-{index}", "transcript": "Hello"},
                {"type": "response.created", "response": {"id": f"response-{index}"}},
                {"type": "response.output_audio.delta", "response_id": f"response-{index}",
                 "delta": base64.b64encode(b"\x01\x02" * 1200).decode()},
                {"type": "response.output_audio_transcript.done", "response_id": f"response-{index}",
                 "transcript": "Hello from the agent"},
            ]:
                await self.queue.put(event)

        def __aiter__(self):
            return self

        async def __anext__(self):
            return await self.recv()

    connection = Connection()

    @asynccontextmanager
    async def connect(p):
        assert p.agent_name == provider.agent_name
        try:
            yield connection
        finally:
            connection.closed = True

    monkeypatch.setattr(communication, "voice_connection", connect)
    return connection


def test_voice_conversation_audio_transcripts_barge_in_and_persistence(voice):
    client = TestClient(app)
    assert client.get("/api/communication/providers").json()[0]["problems"] == []
    with client.websocket_connect("/api/communication/ws") as ws:
        ws.send_json({"provider_id": "test.voice", "variant": "Trial A"})
        ready = ws.receive_json()
        assert ready["type"] == "ready" and ready["sample_rate"] == 24000
        for generation in (1, 2):
            ws.send_bytes(b"\0" * 2400)
            audio = []
            while True:
                message = ws.receive()
                if message.get("bytes"):
                    raw = message["bytes"]
                    audio.append((struct.unpack("<I", raw[:4])[0], raw[4:]))
                elif message.get("text"):
                    item = json.loads(message["text"])
                    assert item["type"] != "error", item
                    if item["type"] == "interrupted":
                        assert item["generation"] == generation
                        audio.clear()
                    if item["type"] == "event" and item["event"]["kind"] == "agent_transcript":
                        break
            assert audio == [(generation, b"\x01\x02" * 1200)]
        ws.send_json({"type": "end"})
        done = ws.receive_json()
        assert done["type"] == "done"
    assert voice.closed and len(voice.appended) == 2
    assert voice.sent == []
    saved = client.get("/api/communication/sessions").json()[0]
    assert saved["status"] == "done" and saved["variant"] == "Trial A"
    assert saved["conversation_id"] == "conversation-test"
    assert saved["input_audio_ms"] == 100
    assert saved["interruptions"] == 1
    assert saved["session_config"]["turn_detection"] == voice.first["session"]["audio"]["input"]["turn_detection"]
    assert len([e for e in saved["events"] if e["kind"] == "first_audio"]) == 2
    assert all(e["latency_ms"] >= 0 for e in saved["events"] if e["kind"] == "first_audio")


@pytest.mark.parametrize("failure", ["format", "input", "service"])
def test_voice_errors_are_reported_persisted_and_connections_closed(voice, failure):
    if failure == "format":
        voice.first = created_session(rate=16000)
    client = TestClient(app)
    with client.websocket_connect("/api/communication/ws") as ws:
        ws.send_json({"provider_id": "test.voice"})
        if failure != "format":
            assert ws.receive_json()["type"] == "ready"
        if failure == "input":
            ws.send_bytes(b"\x01")
        elif failure == "service":
            # Use append so the fake's queue is manipulated on the connection's own event loop.
            async def fail_append(*, audio):
                raise RuntimeError("Service append rejected")
            voice.append = fail_append
            voice.input_audio_buffer = SimpleNamespace(append=fail_append)
            ws.send_bytes(b"\0" * 2400)
        error = ws.receive_json()
        assert error["type"] == "error" and error["message"]
    assert voice.closed
    saved = client.get("/api/communication/sessions").json()[0]
    assert saved["status"] == "error" and saved["error"]


def test_unknown_provider_is_rejected_without_connecting(voice):
    with TestClient(app).websocket_connect("/api/communication/ws") as ws:
        ws.send_json({"provider_id": "unconfigured"})
        error = ws.receive_json()
        assert error["type"] == "error" and "configured" in error["message"]
    assert not voice.closed


def test_audio_deltas_accept_typed_bytes_and_reject_invalid_data():
    assert communication.audio_bytes(b"\x01\x02") == b"\x01\x02"
    assert communication.audio_bytes("AQI=") == b"\x01\x02"
    with pytest.raises(ValueError, match="base64"):
        communication.audio_bytes("%%%")
    with pytest.raises(ValueError, match="incomplete"):
        communication.audio_bytes(b"\x01")


def test_hands_free_session_requires_automatic_turn_responses():
    event = created_session()
    event["session"]["audio"]["input"]["turn_detection"]["create_response"] = False
    with pytest.raises(ValueError, match="automatic responses"):
        communication.session_config(event)


@pytest.mark.parametrize("noise", [
    "none", "azure_deep_noise_suppression",
    "azure_deep_noise_suppression_headset", "azure_personal_noise_suppression",
])
def test_noise_profile_is_verified_without_attempting_an_immutable_session_change(voice, noise):
    expected = None if noise == "none" else {"type": noise}
    voice.initial_update = created_session()
    voice.initial_update["session"]["audio"]["input"]["noise_reduction"] = expected
    with TestClient(app).websocket_connect("/api/communication/ws") as ws:
        ws.send_json({
            "provider_id": "test.voice", "session_options": {"noise_reduction": noise},
            "browser_noise_suppression": False,
            "browser_audio_settings": {"noiseSuppression": False},
        })
        ready = ws.receive_json()
        assert ready["type"] == "ready"
        assert voice.sent == []
        assert ready["record"]["requested_config"] == {"type": "realtime", "audio": {"input": {
            "noise_reduction": expected, "echo_cancellation": {"type": "server_echo_cancellation"},
        }}}
        assert ready["record"]["session_config"]["noise_reduction"] == expected
        assert ready["record"]["session_config"]["noise_reduction_reported"] is True
        assert ready["record"]["browser_audio"]["reported"]["noiseSuppression"] is False
        assert ready["record"]["browser_audio"]["reported"]["echoCancellation"] is None
        ws.send_json({"type": "end"})
        assert ws.receive_json()["type"] == "done"
    saved = TestClient(app).get("/api/communication/sessions").json()[0]
    assert saved["session_update"] == {}
    assert saved["requested_config"]["audio"]["input"]["noise_reduction"] == expected


def test_decision_overrides_use_nested_raw_json_and_streaming_transcription(voice):
    with TestClient(app).websocket_connect("/api/communication/ws") as ws:
        ws.send_json({"provider_id": "test.voice", "session_options": {
            "turn_detection": "semantic", "turn_taking_threshold": 0.75,
            "speaking_num_words": 4, "silent_num_words": 2, "eou_timeout_ms": 2200,
            "acknowledgement_phrases": ["mm-hm", " understood "],
            "interruption_phrases": ["stop now"],
        }})
        ready = ws.receive_json()
        assert ready["type"] == "ready", ready
        audio_input = voice.sent[0]["session"]["audio"]["input"]
        assert voice.sent[0]["session"]["type"] == "realtime"
        assert audio_input == {
            "turn_detection": {
                "type": "azure_semantic_vad_multilingual",
                "create_response": True, "interrupt_response": True,
                "speech_start_detection": {
                    "while_assistant_speaking": {
                        "acknowledgement_phrases": ["mm-hm", "understood"],
                        "interruption_phrases": ["stop now"],
                        "turn_taking_classifier": {"threshold": 0.75},
                        "num_words": 4,
                    },
                    "while_assistant_not_speaking": {"num_words": 2},
                },
                "end_of_utterance_detection": {
                    "model": "microsoft-decision-1", "threshold_level": "high", "timeout_ms": 2200,
                },
            },
        }
        assert ready["record"]["session_config"]["transcription"]["model"] == "azure-speech-streaming"
        ws.send_json({"type": "end"})
        assert ws.receive_json()["type"] == "done"


def test_decision_components_can_be_explicitly_disabled():
    options = communication.SessionOptions(
        turn_detection="semantic", speech_start_detection=False, end_of_utterance_detection=False,
    )
    requested = communication.session_overrides(options)
    turn = requested["audio"]["input"]["turn_detection"]
    assert "speech_start_detection" not in turn
    assert "end_of_utterance_detection" not in turn
    actual = copy.deepcopy(requested)
    communication.verify_session_options({"session": actual}, requested, options)
    actual["audio"]["input"]["turn_detection"]["end_of_utterance_detection"] = {"timeout_ms": 900}
    with pytest.raises(ValueError, match="retained end_of_utterance_detection"):
        communication.verify_session_options({"session": actual}, requested, options)


def test_classifier_can_be_removed_without_removing_phrase_rules():
    options = communication.SessionOptions(turn_detection="semantic", use_classifier=False)
    requested = communication.session_overrides(options)
    speaking = requested["audio"]["input"]["turn_detection"]["speech_start_detection"]["while_assistant_speaking"]
    assert "turn_taking_classifier" not in speaking
    assert speaking["acknowledgement_phrases"] and speaking["interruption_phrases"]
    communication.verify_session_options({"session": requested}, requested, options)
    actual = copy.deepcopy(requested)
    actual["audio"]["input"]["turn_detection"]["speech_start_detection"]["while_assistant_speaking"]["turn_taking_classifier"] = {"threshold": 0.5}
    with pytest.raises(ValueError, match="classifier"):
        communication.verify_session_options({"session": actual}, requested, options)


@pytest.mark.parametrize("failure", ["ignored", "unreported"])
def test_override_failure_is_explicit_and_never_starts_audio(voice, failure):
    reply = created_session()
    reply["type"] = "session.updated"
    if failure == "ignored":
        reply["session"]["audio"]["input"]["noise_reduction"] = {"type": "azure_deep_noise_suppression"}
    else:
        del reply["session"]["audio"]["input"]["noise_reduction"]
    voice.initial_update = reply
    with TestClient(app).websocket_connect("/api/communication/ws") as ws:
        ws.send_json({"provider_id": "test.voice", "session_options": {"noise_reduction": "none"}})
        ws.send_bytes(b"\0" * 2400)
        error = ws.receive_json()
        assert error["type"] == "error"
        assert "noise_reduction" in error["message"]
        assert "before connecting" in error["message"]
    assert voice.closed and not voice.appended and not voice.sent
    saved = TestClient(app).get("/api/communication/sessions").json()[0]
    assert saved["status"] == "error" and saved["requested_config"]


def test_events_before_override_ack_are_replayed_after_ready(voice):
    voice.before_update = [
        {"type": "response.created", "response": {"id": "greeting"}},
        {"type": "response.output_audio.delta", "response_id": "greeting", "delta": b"\x01\x02" * 10},
        {"type": "response.output_audio_transcript.done", "response_id": "greeting", "transcript": "Welcome"},
    ]
    with TestClient(app).websocket_connect("/api/communication/ws") as ws:
        ws.send_json({"provider_id": "test.voice", "session_options": {"turn_detection": "semantic"}})
        assert ws.receive_json()["type"] == "ready"
        assert ws.receive_json()["event"]["kind"] == "response_started"
        first_audio = ws.receive_json()["event"]
        assert first_audio["kind"] == "first_audio" and first_audio["latency_ms"] is None
        assert ws.receive_bytes() == struct.pack("<I", 0) + b"\x01\x02" * 10
        assert ws.receive_json()["event"]["text"] == "Welcome"
        ws.send_json({"type": "end"})
        assert ws.receive_json()["type"] == "done"


def test_backchannel_is_persisted_without_interrupting_active_audio(voice):
    async def backchannel_append(*, audio):
        for event in [
            {"type": "response.created", "response": {"id": "reply"}},
            {"type": "response.output_audio.delta", "response_id": "reply", "delta": b"\x01\x02" * 10},
            {"type": "conversation.item.input_audio_transcription.completed",
             "item_id": "backchannel", "transcript": "mm-hm", "backchannel": True},
            {"type": "response.output_audio.delta", "response_id": "reply", "delta": b"\x03\x04" * 10},
            {"type": "response.output_audio_transcript.done", "transcript": "Continuing my reply"},
        ]:
            await voice.queue.put(event)

    voice.input_audio_buffer = SimpleNamespace(append=backchannel_append)
    client = TestClient(app)
    with client.websocket_connect("/api/communication/ws") as ws:
        ws.send_json({"provider_id": "test.voice"})
        assert ws.receive_json()["type"] == "ready"
        ws.send_bytes(b"\0" * 2400)
        audio = []
        while True:
            message = ws.receive()
            if message.get("bytes"):
                audio.append(message["bytes"])
            else:
                item = json.loads(message["text"])
                assert item["type"] == "event", item
                if item["event"]["kind"] == "agent_transcript":
                    break
        assert audio == [struct.pack("<I", 0) + pcm * 10 for pcm in (b"\x01\x02", b"\x03\x04")]
        ws.send_json({"type": "end"})
        done = ws.receive_json()
        assert done["record"]["interruptions"] == 0
    saved = client.get("/api/communication/sessions").json()[0]
    transcript = next(e for e in saved["events"] if e["kind"] == "user_transcript")
    assert transcript["backchannel"] is True and transcript["text"] == "mm-hm"


@pytest.mark.parametrize("options", [
    {"turn_taking_threshold": 1.1}, {"eou_timeout_ms": 0},
    {"noise_reduction": "unsupported"}, {"acknowledgement_phrases": [" "]},
])
def test_invalid_experiment_options_are_reported_before_connecting(voice, options):
    with TestClient(app).websocket_connect("/api/communication/ws") as ws:
        ws.send_json({"provider_id": "test.voice", "session_options": options})
        assert ws.receive_json()["type"] == "error"
    assert not voice.closed and not voice.sent


def test_ready_waits_for_agent_configuration_instead_of_service_defaults(voice):
    voice.first = created_session(rate=16000)
    voice.initial_update = created_session()
    voice.initial_update["session"]["audio"]["output"]["voice"] = "actual-agent-voice"
    with TestClient(app).websocket_connect("/api/communication/ws") as ws:
        ws.send_json({"provider_id": "test.voice"})
        ready = ws.receive_json()
        assert ready["type"] == "ready"
        assert ready["record"]["session_config"]["voice"] == "actual-agent-voice"
        ws.send_json({"type": "end"})
        assert ws.receive_json()["type"] == "done"


def test_live_tuning_requires_preconfigured_streaming_transcription(voice):
    voice.initial_update = created_session()
    voice.initial_update["session"]["audio"]["input"]["transcription"]["model"] = "azure-speech"
    with TestClient(app).websocket_connect("/api/communication/ws") as ws:
        ws.send_json({"provider_id": "test.voice", "session_options": {"turn_detection": "semantic"}})
        error = ws.receive_json()
        assert error["type"] == "error" and "transcription must be configured before connecting" in error["message"]
    assert voice.closed and not voice.sent and not voice.appended


def test_rejected_live_settings_report_service_error_code(voice):
    voice.override_reply = {"type": "error", "error": {
        "code": "invalid_eou_config", "message": "Region does not support requested settings",
    }}
    with TestClient(app).websocket_connect("/api/communication/ws") as ws:
        ws.send_json({"provider_id": "test.voice", "session_options": {"turn_detection": "semantic"}})
        error = ws.receive_json()
        assert error["type"] == "error" and "invalid_eou_config" in error["message"]
    assert voice.closed and not voice.appended


@pytest.mark.parametrize("setting", ["speech_start_detection", "end_of_utterance_detection"])
def test_immutable_decision_toggle_is_rejected_before_streaming(voice, setting):
    with TestClient(app).websocket_connect("/api/communication/ws") as ws:
        ws.send_json({"provider_id": "test.voice", "session_options": {
            "turn_detection": "semantic", setting: False,
        }})
        error = ws.receive_json()
        assert error["type"] == "error" and f"{setting} must be enabled or disabled before connecting" in error["message"]
    assert not voice.sent and not voice.appended
