"""Build engine instances from engines.yaml (+ built-in mock engines)."""
from __future__ import annotations

from typing import Any

from .. import settings
from ..config import EngineConfig, PlaygroundConfig, load_config
from .aoai_audio import AoaiAudio, probe_aoai
from .base import BatchEngine
from .fast_transcription import FastDefault, FastLLM, FastMAI, probe_speech
from .mock import MockBatch

ENGINE_TYPES: dict[str, type[BatchEngine]] = {
    c.type: c for c in (FastDefault, FastLLM, FastMAI, AoaiAudio, MockBatch)
}


def _realtime_types() -> dict[str, type]:
    # imported lazily: the Speech SDK native lib only loads when realtime is used
    from ..realtime.mock import MockRealtime
    from ..realtime.realtime_ws import RealtimeWsEngine
    from ..realtime.speech_sdk import SpeechSdkEngine

    return {c.type: c for c in (SpeechSdkEngine, RealtimeWsEngine, MockRealtime)}


def _translate_types() -> dict[str, type]:
    from ..translate.cascade import CascadeEngine
    from ..translate.live_interpreter import LiveInterpreterEngine
    from ..translate.mock import MockTranslate

    return {c.type: c for c in (LiveInterpreterEngine, CascadeEngine, MockTranslate)}

MOCK_ENGINES = [
    EngineConfig(id="mock.good", type="mock_batch", label="Mock · accurate & slow",
                 params={"error_pct": 3, "base_latency_ms": 900, "rtf_pct": 12, "seed": 1}),
    EngineConfig(id="mock.fast", type="mock_batch", label="Mock · fast & sloppy",
                 params={"error_pct": 15, "base_latency_ms": 250, "rtf_pct": 3, "seed": 2}),
    EngineConfig(id="mock.rt.fast", type="mock_realtime", mode="realtime", label="Mock RT · fast partials",
                 params={"partial_lag_ms": 250, "final_lag_ms": 500, "error_pct": 8, "seed": 3}),
    EngineConfig(id="mock.rt.refined", type="mock_realtime", mode="realtime", label="Mock RT · refined finals",
                 params={"partial_lag_ms": 300, "final_lag_ms": 1400, "error_pct": 2, "seed": 4}),
    EngineConfig(id="mock.tr.e2e", type="mock_translate", mode="translate", label="Mock S2ST · end-to-end",
                 params={"asr_lag_ms": 300, "mt_lag_ms": 0, "tts_lag_ms": 250}),
    EngineConfig(id="mock.tr.cascade", type="mock_translate", mode="translate", label="Mock S2ST · cascade",
                 params={"asr_lag_ms": 500, "mt_lag_ms": 400, "tts_lag_ms": 450}),
]


class Registry:
    def __init__(self, cfg: PlaygroundConfig):
        self.cfg = cfg
        self.engines: dict[str, Any] = {}  # BatchEngine | RealtimeEngine
        self.errors: list[str] = []
        cfgs = list(cfg.engines) + (MOCK_ENGINES if settings.ENABLE_MOCK else [])
        rt_types = _realtime_types() if any(c.mode == "realtime" for c in cfgs) else {}
        tr_types = _translate_types() if any(c.mode == "translate" for c in cfgs) else {}
        by_mode = {"batch": ENGINE_TYPES, "realtime": rt_types, "translate": tr_types}
        for ec in cfgs:
            if not ec.enabled:
                continue
            cls = by_mode[ec.mode].get(ec.type)
            if cls is None:
                self.errors.append(f"engine '{ec.id}': unknown type '{ec.type}'")
                continue
            res = cfg.resources.get(ec.resource) if ec.resource else None
            eng = cls(ec, res)
            if hasattr(eng, "all_resources"):
                eng.all_resources = cfg.resources  # engines spanning several resources (cascade)
            self.engines[ec.id] = eng

    def get(self, engine_id: str):
        return self.engines[engine_id]

    def new_instance(self, engine_id: str):
        """Realtime engines hold per-session state, so each session gets a fresh instance."""
        e = self.engines[engine_id]
        fresh = type(e)(e.cfg, e.resource)
        if hasattr(fresh, "all_resources"):
            fresh.all_resources = self.cfg.resources
        return fresh

    def describe(self) -> list[dict[str, Any]]:
        out = []
        for eid, e in self.engines.items():
            res = e.resource
            out.append({
                "id": eid,
                "label": e.cfg.label or eid,
                "type": e.type,
                "mode": e.cfg.mode,
                "description": e.description,
                "resource": res.id if res else None,
                "region": res.region if res else None,
                "auth": res.auth if res else None,
                "deployment": e.cfg.deployment,
                "mock": e.type.startswith("mock"),
                "problems": e.problems(),
                "params": [p.to_dict() for p in e.param_schema(e.cfg)],
                "defaults": e.defaults(),
            })
        return out

    async def probe_resources(self) -> dict[str, Any]:
        results: dict[str, Any] = {}
        for rid, res in self.cfg.resources.items():
            problems = res.problems()
            if problems:
                results[rid] = {"ok": False, "problems": problems}
                continue
            try:
                if res.kind == "speech" and res.auth == "entra" and res.regional_endpoint:
                    # REST rejects Entra tokens without a custom subdomain; the SDK's aad# form works.
                    from ..auth import SCOPES, entra_token

                    await entra_token(SCOPES["speech"])
                    results[rid] = {"ok": True, "problems": [],
                                    "note": "Entra token OK · Speech SDK only (REST needs a custom subdomain)"}
                elif res.kind == "speech":
                    results[rid] = await probe_speech(res)
                elif res.kind == "aoai":
                    results[rid] = await probe_aoai(res)
                else:  # foundry (MAI realtime): no cheap REST probe; configuration only
                    results[rid] = {"ok": True, "problems": [], "note": "config checked; connect test happens on first run"}
            except Exception as e:  # network errors etc.
                results[rid] = {"ok": False, "problems": [f"{type(e).__name__}: {e}"]}
        return results


_registry: Registry | None = None


def get_registry(reload: bool = False) -> Registry:
    global _registry
    if _registry is None or reload:
        _registry = Registry(load_config())
    return _registry
