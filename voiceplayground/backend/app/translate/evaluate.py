"""On-demand quality evaluation for translation runs (costs extra service calls).

ASR-BLEU   transcribe each engine's synthesized speech (fast transcription, target locale) and
           score that transcript with BLEU / chrF++ against the reference translation. Also
           reports how faithfully the speech matches the engine's own translated text (TTS WER).
GEMBA-DA   reference-free LLM judge (Kocmi & Federmann 2023): 0-100 direct-assessment score of
           each segment's translation given its source, averaged over segments.
"""
from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any

import httpx

from ..auth import auth_headers
from ..engines.registry import get_registry
from ..metrics.score import accuracy
from ..metrics.translation_score import mt_quality
from ..models import NormalizationOptions, Run
from .base import TARGET_LOCALE
from .cascade import LANG_NAMES
from .session import output_dir

GEMBA_PROMPT = (
    "Score the following translation from {src_lang} to {tgt_lang} on a continuous scale from 0 to 100, "
    'where a score of zero means "no meaning preserved" and score of one hundred means '
    '"perfect meaning and grammar".\n\n{src_lang} source: "{source}"\n{tgt_lang} translation: "{target}"\nScore:'
)


async def _asr_bleu(run: Run, idx: int, engine_key: str, asr_engine_id: str) -> dict[str, Any]:
    assert run.translation is not None
    wav = output_dir(run.id) / f"{idx}.wav"
    if not wav.exists():
        return {"error": "no synthesized audio for this engine"}
    eng = get_registry().get(asr_engine_id)
    locale = TARGET_LOCALE.get(run.translation.target_language)
    params = {**eng.defaults(), "locales": [locale] if locale else []}
    res = await eng.transcribe(Path(wav), params)
    out: dict[str, Any] = {"asr_engine": asr_engine_id, "asr_text": res.text}
    ref = run.translation.reference_translation
    q = mt_quality(res.text, ref, run.translation.target_language)
    if q:
        out["asr_bleu"], out["asr_chrf"] = q["bleu"], q["chrf"]
    own = ((next(e for e in run.engines if e.key == engine_key).metrics) or {}).get("translation", "")
    if own.strip():
        out["tts_wer"] = accuracy(own, res.text, NormalizationOptions())["error_rate"]  # speech vs own text
    return out


async def _gemba(run: Run, engine_key: str, judge_resource: str, deployment: str) -> dict[str, Any]:
    """Document-level GEMBA-DA: the whole source vs the whole translation.

    Per-segment pairing is unreliable when an engine's segments don't line up with the source text
    (e.g. Live Interpreter in auto mode, whose source comes from side captions), so the judge sees
    full texts, split into ~600-character windows for long runs (averaged, weighted by length).
    Source = the run's source reference if given, else the engine's own recognized source.
    """
    assert run.translation is not None
    er = next(e for e in run.engines if e.key == engine_key)
    m = er.metrics or {}
    source = run.reference.strip() or (m.get("source_text") or "").strip()
    target = (m.get("translation") or "").strip()
    if not source or not target:
        return {"error": "need source text (reference or recognized) and a translation"}
    res = get_registry().cfg.resources[judge_resource]
    tgt_lang = LANG_NAMES.get(run.translation.target_language, run.translation.target_language)
    # windows: split both texts into the same number of proportional slices
    n = max(1, round(len(source) / 600))
    def slices(t: str) -> list[str]:
        k = len(t) / n
        return [t[round(i * k):round((i + 1) * k)] for i in range(n)]
    pairs = list(zip(slices(source), slices(target)))
    async with httpx.AsyncClient(timeout=90) as client:
        headers = await auth_headers(res)

        async def one(s: str, t: str) -> float | None:
            body = {"model": deployment, "messages": [{"role": "user", "content": GEMBA_PROMPT.format(
                src_lang="the source language", tgt_lang=tgt_lang, source=s, target=t)}]}
            r = await client.post(f"{res.endpoint.rstrip('/')}/openai/v1/chat/completions", headers=headers, json=body)
            if r.status_code >= 400:
                return None
            mm = re.search(r"\d+(\.\d+)?", r.json()["choices"][0]["message"]["content"] or "")
            return min(100.0, float(mm.group(0))) if mm else None

        scores = await asyncio.gather(*(one(s, t) for s, t in pairs))
    good = [(sc, len(s)) for sc, (s, _t) in zip(scores, pairs) if sc is not None]
    if not good:
        return {"error": "judge returned no scores"}
    avg = sum(sc * w for sc, w in good) / sum(w for _, w in good)
    return {"gemba_da": avg, "gemba_segments": len(good), "judge": deployment,
            "note": "document-level; source = " + ("reference" if run.reference.strip() else "engine's recognized source")}


async def evaluate_run(run: Run, asr_bleu: bool, llm_judge: bool) -> dict[str, Any]:
    assert run.translation is not None
    ev_cfg = get_registry().cfg.evaluation
    results: dict[str, Any] = dict(run.translation.evaluation)

    async def per_engine(idx: int, key: str) -> None:
        out = dict(results.get(key, {}))
        try:
            if asr_bleu:
                out.update(await _asr_bleu(run, idx, key, ev_cfg.get("asr_engine", "bt.fast.default.sea")))
        except Exception as e:
            out["asr_error"] = f"{type(e).__name__}: {e}"
        try:
            if llm_judge:
                out.update(await _gemba(run, key, ev_cfg.get("judge_resource", "aoai_eus2"),
                                        ev_cfg.get("judge_deployment", "gpt-5.4-mini")))
        except Exception as e:
            out["judge_error"] = f"{type(e).__name__}: {e}"
        results[key] = out

    await asyncio.gather(*(per_engine(i, er.key) for i, er in enumerate(run.engines) if er.status == "done"))
    return json.loads(json.dumps(results))
