"""Turn raw engine results into comparable metrics."""
from __future__ import annotations

import math
import statistics
from typing import Any

from ..models import EngineRun, NormalizationOptions
from .align import align, align_prefix
from .normalize import metric_name, prepare


def accuracy(reference: str, hypothesis: str, opts: NormalizationOptions,
             prefix: bool = False) -> dict[str, Any]:
    """prefix=True: only part of the audio was heard, so score against the matching prefix of
    the reference (trailing unheard reference words are not counted as deletions)."""
    ref_t = prepare(reference, opts)
    hyp_t = prepare(hypothesis, opts)
    fn = align_prefix if prefix else align
    a = fn(ref_t, hyp_t)
    # CER on all non-space characters, always reported as a secondary metric.
    char_opts = opts.model_copy(update={"tokenizer": "char"})
    ac = fn(prepare(reference, char_opts), prepare(hypothesis, char_opts))
    rate = a.error_rate
    return {
        "prefix": prefix,
        "ref_tokens_total": len(ref_t),
        "metric": metric_name(ref_t, opts.tokenizer),
        "error_rate": None if rate is None or math.isinf(rate) else rate,
        "cer": None if ac.error_rate is None or math.isinf(ac.error_rate) else ac.error_rate,
        "hits": a.hits,
        "subs": a.subs,
        "dels": a.dels,
        "ins": a.ins,
        "ref_tokens": a.ref_len,
        "hyp_tokens": len(hyp_t),
        "ops": a.ops,
    }


def _stats(values: list[float]) -> dict[str, float] | None:
    vals = sorted(v for v in values if v is not None)
    if not vals:
        return None

    def pct(p: float) -> float:
        k = (len(vals) - 1) * p
        lo, hi = math.floor(k), math.ceil(k)
        return vals[lo] + (vals[hi] - vals[lo]) * (k - lo)

    return {
        "n": len(vals),
        "mean": statistics.fmean(vals),
        "p50": pct(0.5),
        "p90": pct(0.9),
        "min": vals[0],
        "max": vals[-1],
        "std": statistics.pstdev(vals) if len(vals) > 1 else 0.0,
    }


def score_engine(er: EngineRun, reference: str, opts: NormalizationOptions,
                 audio_duration_ms: float | None, speakers: list[dict] | None = None) -> dict[str, Any]:
    ok = [a for a in er.attempts if a.status == "done" and a.result is not None]
    out: dict[str, Any] = {"attempts_ok": len(ok), "attempts_total": len(er.attempts)}
    if not ok:
        return out
    first = ok[0].result
    assert first is not None
    out["text"] = first.text
    out["detected_locales"] = first.detected_locales
    out["speakers"] = first.speakers
    out["has_word_timestamps"] = any(w.start_ms is not None for w in first.words)
    from .speakers import speaker_metrics

    diar = speaker_metrics(((s.speaker, s.start_ms, s.end_ms) for s in first.segments), speakers)
    if diar:
        out["diarization"] = diar

    if reference.strip():
        acc = accuracy(reference, first.text, opts)
        out["accuracy"] = acc
        # If repeats produced different text, report the spread of error rates too.
        rates = []
        for a in ok:
            r = accuracy(reference, a.result.text, opts)["error_rate"]  # type: ignore[union-attr]
            if r is not None:
                rates.append(r)
        if len(set(round(r, 6) for r in rates)) > 1:
            out["error_rate_stats"] = _stats(rates)

    t = [a.result.timings for a in ok]  # type: ignore[union-attr]
    lat = {
        "e2e_ms": _stats([x.e2e_ms for x in t]),
        "ttfb_ms": _stats([x.ttfb_ms for x in t]),
        "upload_ms": _stats([x.upload_ms for x in t]),
        "first_token_ms": _stats([x.first_token_ms for x in t]),
    }
    out["latency"] = {k: v for k, v in lat.items() if v}
    dur = audio_duration_ms or first.service_duration_ms
    if dur and lat["e2e_ms"]:
        # Processing time ~ time between upload complete and response; falls back to e2e.
        proc = [
            (x.e2e_ms - (x.upload_ms or 0.0)) for x in t if x.e2e_ms is not None
        ]
        out["rtf"] = _stats([p / dur for p in proc])
        out["audio_duration_ms"] = dur
    return out
