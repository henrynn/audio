"""Create four new, isolated Voice Agent profiles; never version an existing name."""
from __future__ import annotations

import argparse
import asyncio
import copy
import re
import sys
from pathlib import Path

import yaml
from azure.core.exceptions import ResourceNotFoundError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.communication import (  # noqa: E402
    SessionOptions, _plain, _provider, event_value, session_overrides,
    verify_overrides, voice_client,
)

PROFILES = {
    "none": "none",
    "deep": "azure_deep_noise_suppression",
    "headset": "azure_deep_noise_suppression_headset",
    "personal": "azure_personal_noise_suppression",
}


def test_definition(source: dict, mode: str, languages: list[str]) -> dict:
    definition = copy.deepcopy(source)
    if definition.get("kind") != "voice" or not definition.get("model"):
        raise ValueError("The source must be a model-backed Voice Agent")
    audio_input = definition.setdefault("audio", {}).setdefault("input", {})
    old_turn = audio_input.get("turn_detection") or {}
    requested = session_overrides(SessionOptions(turn_detection="semantic", noise_reduction=mode))
    audio_input.update(requested["audio"]["input"])
    audio_input["transcription"]["language"] = ",".join(languages)
    if isinstance(old_turn.get("auto_truncate"), bool):
        audio_input["turn_detection"]["auto_truncate"] = old_turn["auto_truncate"]
    if mode == "none":
        audio_input.pop("noise_reduction", None)
    definition["store"] = False
    return definition


async def create_profiles(provider_id: str, prefix: str, languages: list[str]) -> list[dict]:
    provider = _provider(provider_id)
    names = {suffix: f"{prefix}-{suffix}" for suffix in PROFILES}
    for name in names.values():
        if not re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", name):
            raise ValueError(f"Invalid new Agent name: {name}")
        if name == provider.agent_name:
            raise ValueError("A test Agent must not use the source Agent name")

    profiles = []
    async with voice_client(provider) as client:
        source = await client.agents.get(provider.agent_name)
        version = event_value(event_value(source, "versions"), "latest")
        source_version = event_value(version, "version")
        definition = _plain(event_value(version, "definition"))
        if not isinstance(definition, dict):
            raise ValueError("Source Agent did not return its definition")
        for name in names.values():
            try:
                await client.agents.get(name)
            except ResourceNotFoundError:
                continue
            raise ValueError(f"Refusing to create a version of existing Agent {name}; use a fresh prefix")

        print(f"Source Agent version: {source_version}; source will not be modified.", flush=True)
        for suffix, mode in PROFILES.items():
            name = names[suffix]
            desired = test_definition(definition, mode, languages)
            created = await client.agents.create_version(name, body={
                "definition": desired,
                "description": f"VoicePlayground isolated turn-detection experiment; noise={mode}",
                "metadata": {"voiceplayground_source": provider.agent_name, "voiceplayground_noise": mode},
            })
            saved = await client.agents.get_version(name, event_value(created, "version"))
            verify_overrides(_plain(event_value(saved, "definition")), desired, "definition")
            print(f"Created and verified {name}, version {event_value(saved, 'version')}", flush=True)
            profiles.append({
                "id": f"{provider.id}.turn.{suffix}",
                "label": f"Foundry turn test - {suffix}",
                "type": "foundry_voice_agent",
                "project_endpoint": provider.project_endpoint,
                "agent_name": name,
                "experiment_group": prefix,
                "noise_mode": mode,
            })

        current = await client.agents.get(provider.agent_name)
        current_version = event_value(event_value(event_value(current, "versions"), "latest"), "version")
        if current_version != source_version:
            raise RuntimeError("The source Agent version changed externally during provisioning; inspect before testing")
        print(f"Source Agent unchanged at version {source_version}.", flush=True)
    return profiles


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", required=True, help="Existing communication provider ID to copy")
    parser.add_argument("--prefix", required=True, help="Fresh Agent-name prefix; adds -none/-deep/-headset/-personal")
    parser.add_argument("--languages", nargs="+", required=True, help="Speech locales, e.g. zh-CN en-US")
    args = parser.parse_args()
    profiles = asyncio.run(create_profiles(args.provider, args.prefix, args.languages))
    print("\nAdd these entries to communication in your local engine configuration:")
    print(yaml.safe_dump(profiles, sort_keys=False))


if __name__ == "__main__":
    main()
