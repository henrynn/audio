"""Load engines.yaml: Azure resources + the engine (option) catalog."""
from __future__ import annotations

import os
import re
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field

from . import settings

ResourceKind = Literal["speech", "aoai", "foundry"]


class Resource(BaseModel):
    id: str
    kind: ResourceKind
    endpoint: str = ""  # speech: https://<name>.cognitiveservices.azure.com, aoai: https://<name>.openai.azure.com, foundry: https://<name>.services.ai.azure.com
    auth: Literal["key", "entra"] = "key"
    key_env: str = ""  # name of env var holding the key (never the key itself)
    region: str = ""  # Speech SDK region; also shown in reports
    # ARM id of a Speech resource. With auth: entra the Speech SDK then authenticates with
    # "aad#<resource_id>#<token>" + region, which works without a custom subdomain.
    resource_id: str = ""

    @property
    def regional_endpoint(self) -> bool:
        """<region>.api.cognitive.microsoft.com: Entra tokens only work via the SDK's aad# form, not REST."""
        return bool(re.match(r"https://[a-z0-9]+\.api\.cognitive\.microsoft\.com/?$", self.endpoint or ""))

    @property
    def key(self) -> str:
        return os.environ.get(self.key_env, "") if self.key_env else ""

    def problems(self) -> list[str]:
        out = []
        if not self.endpoint or "<" in self.endpoint:
            out.append(f"resource '{self.id}': endpoint not configured")
        if self.auth == "key" and not self.key:
            out.append(f"resource '{self.id}': env var {self.key_env or '(key_env unset)'} is empty")
        if "${" in self.endpoint + self.region + self.resource_id:
            out.append(f"resource '{self.id}': unresolved ${{VAR}} (set it in .env)")
        return out


class EngineConfig(BaseModel):
    id: str
    type: str  # adapter type, see engines/registry.py
    label: str = ""
    mode: Literal["batch", "realtime", "translate"] = "batch"
    resource: str | None = None
    deployment: str | None = None  # Azure OpenAI deployment name
    enabled: bool = True
    params: dict[str, Any] = Field(default_factory=dict)  # defaults, overridable per run


class CommunicationProvider(BaseModel):
    id: str
    label: str
    type: Literal["foundry_voice_agent", "speech_cascade", "voice_live", "gpt_live"] = "foundry_voice_agent"
    project_endpoint: str = ""
    agent_name: str = ""
    resource: str = ""
    speech_resource: str = ""
    deployment: str = ""
    instructions: str = "Reply briefly and in the language the user speaks."
    voices: list[str] = Field(default_factory=list)
    voice_type: Literal["azure-standard", "azure-realtime-native"] = "azure-standard"
    speech_languages: list[str] = Field(default_factory=lambda: ["zh-CN", "en-US"], min_length=1, max_length=4)
    silence_ms: int = Field(500, ge=100, le=5000)
    delegation_deployment: str = ""
    web_search: bool = False
    experiment_group: str | None = None
    noise_mode: Literal[
        "none", "azure_deep_noise_suppression",
        "azure_deep_noise_suppression_headset", "azure_personal_noise_suppression",
    ] | None = None


class PlaygroundConfig(BaseModel):
    resources: dict[str, Resource] = Field(default_factory=dict)
    engines: list[EngineConfig] = Field(default_factory=list)
    # translation quality evaluation: {asr_engine, judge_resource, judge_deployment}
    evaluation: dict[str, Any] = Field(default_factory=dict)
    communication: list[CommunicationProvider] = Field(default_factory=list)
    source: str = ""


def load_config() -> PlaygroundConfig:
    path = settings.CONFIG_PATH if settings.CONFIG_PATH.exists() else settings.EXAMPLE_CONFIG_PATH
    raw: dict[str, Any] = {}
    if path.exists():
        # ${VAR} placeholders are filled from the environment / .env (unset ones stay literal)
        text = re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}",
                      lambda m: os.environ.get(m.group(1), m.group(0)), path.read_text(encoding="utf-8"))
        raw = yaml.safe_load(text) or {}
    resources = {
        rid: Resource(id=rid, **(r or {})) for rid, r in (raw.get("resources") or {}).items()
    }
    engines = [EngineConfig(**e) for e in (raw.get("engines") or [])]
    return PlaygroundConfig(resources=resources, engines=engines, evaluation=raw.get("evaluation") or {},
                            communication=raw.get("communication") or [],
                            source=str(path))
