import copy
import importlib.util
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("azure.core")

spec = importlib.util.spec_from_file_location(
    "turn_setup", Path(__file__).resolve().parents[2] / "scripts" / "create_turn_detection_agents.py",
)
setup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(setup)


def source_definition():
    return {
        "kind": "voice", "model": "azure-realtime", "model_type": "managed",
        "instructions": "Keep these source instructions", "tools": [{"type": "mcp", "server_label": "existing"}],
        "store": True,
        "audio": {
            "input": {
                "format": {"type": "audio/pcm", "rate": 24000},
                "transcription": {"model": "azure-speech"},
                "turn_detection": {"type": "azure_semantic_vad", "auto_truncate": True, "keyword_interrupt": {}},
                "noise_reduction": {"type": "azure_deep_noise_suppression"},
            },
            "output": {"format": {"type": "audio/pcm", "rate": 24000}, "voice": {"name": "source-voice"}},
        },
    }


@pytest.mark.parametrize("mode", setup.PROFILES.values())
def test_isolated_definition_preserves_source_and_uses_valid_bilingual_noise_shapes(mode):
    source = source_definition()
    before = copy.deepcopy(source)
    definition = setup.test_definition(source, mode, ["zh-CN", "en-US"])
    assert source == before
    assert definition["model"] == source["model"]
    assert definition["instructions"] == source["instructions"]
    assert definition["tools"] == source["tools"]
    assert definition["audio"]["output"] == source["audio"]["output"]
    assert definition["store"] is False
    audio_input = definition["audio"]["input"]
    assert audio_input["transcription"] == {"model": "azure-speech-streaming", "language": "zh-CN,en-US"}
    assert "keyword_interrupt" not in audio_input["turn_detection"]
    assert audio_input["turn_detection"]["auto_truncate"] is True
    assert audio_input["turn_detection"]["end_of_utterance_detection"]["model"] == "microsoft-decision-1"
    if mode == "none":
        assert "noise_reduction" not in audio_input
    else:
        assert audio_input["noise_reduction"] == {"type": mode}
    assert audio_input["echo_cancellation"] == {"type": "server_echo_cancellation"}


@pytest.mark.asyncio
async def test_provisioning_refuses_existing_names_before_any_create(monkeypatch):
    provider = SimpleNamespace(agent_name="source-agent")
    monkeypatch.setattr(setup, "_provider", lambda _: provider)
    calls = []

    class Agents:
        async def get(self, name):
            if name == provider.agent_name:
                return {"versions": {"latest": {"version": "2", "definition": source_definition()}}}
            return {"name": name}

        async def create_version(self, *args, **kwargs):
            calls.append(args)
            raise AssertionError("An existing name must never be versioned")

    @asynccontextmanager
    async def client(_):
        yield SimpleNamespace(agents=Agents())

    monkeypatch.setattr(setup, "voice_client", client)
    with pytest.raises(ValueError, match="Refusing to create a version of existing Agent"):
        await setup.create_profiles("source-provider", "isolated-test", ["zh-CN", "en-US"])
    assert not calls
