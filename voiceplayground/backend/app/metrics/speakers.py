"""Speaker diarization metrics.

Inputs are time-stamped segments (speaker, start_ms, end_ms). The reference comes from a sample's
`speakers` turns (samples/manifest.json); hypotheses come from batch segments or realtime finals.

  speakers_detected  distinct speaker labels the engine produced
  speaker_confusion  share of speech (time where reference and hypothesis overlap) attributed to the
                     wrong speaker after the best one-to-one label mapping. This is the confusion term
                     of DER, normalised by jointly covered speech so it is independent of how much
                     speech the engine missed (that shows up in WER/CER).
  turns_correct      reference turns whose dominant hypothesis label maps to the right speaker
"""
from __future__ import annotations

from itertools import permutations
from typing import Any, Iterable

IGNORE = {None, "", "Unknown", "unknown"}


def _segs(items: Iterable[tuple[Any, Any, Any]]) -> list[tuple[str, float, float]]:
    return [(str(s), float(a), float(b)) for s, a, b in items
            if s not in IGNORE and a is not None and b is not None and b > a]


def _overlap(a0: float, a1: float, b0: float, b1: float) -> float:
    return max(0.0, min(a1, b1) - max(a0, b0))


def _best_mapping(ref: list[str], hyp: list[str], ov: dict[tuple[str, str], float]) -> dict[str, str]:
    """ref speaker -> hyp label maximising matched overlap (exhaustive for small sets, else greedy)."""
    if len(ref) <= 7 and len(hyp) <= 7:
        best, best_v = {}, -1.0
        if len(hyp) >= len(ref):
            for perm in permutations(hyp, len(ref)):
                v = sum(ov.get((r, h), 0.0) for r, h in zip(ref, perm))
                if v > best_v:
                    best, best_v = dict(zip(ref, perm)), v
        else:
            for perm in permutations(ref, len(hyp)):
                v = sum(ov.get((r, h), 0.0) for r, h in zip(perm, hyp))
                if v > best_v:
                    best, best_v = dict(zip(perm, hyp)), v
        return best
    pairs = sorted(ov.items(), key=lambda kv: -kv[1])
    out, used = {}, set()
    for (r, h), _v in pairs:
        if r not in out and h not in used:
            out[r] = h
            used.add(h)
    return out


def speaker_metrics(hyp_items: Iterable[tuple[Any, Any, Any]],
                    ref_turns: list[dict[str, Any]] | None = None) -> dict[str, Any] | None:
    hyp = _segs(hyp_items)
    if not hyp:
        return None
    hyp_spk = sorted({s for s, _a, _b in hyp})
    out: dict[str, Any] = {"speakers_detected": len(hyp_spk), "labels": hyp_spk}
    ref = _segs((t.get("speaker"), t.get("start_ms"), t.get("end_ms")) for t in (ref_turns or []))
    if not ref:
        return out
    ref_spk = sorted({s for s, _a, _b in ref})
    out["speakers_reference"] = len(ref_spk)
    ov: dict[tuple[str, str], float] = {}
    for rs, r0, r1 in ref:
        for hs, h0, h1 in hyp:
            o = _overlap(r0, r1, h0, h1)
            if o:
                ov[(rs, hs)] = ov.get((rs, hs), 0.0) + o
    total = sum(ov.values())
    if total <= 0:
        return out
    mapping = _best_mapping(ref_spk, hyp_spk, ov)
    matched = sum(ov.get((r, h), 0.0) for r, h in mapping.items())
    out["speaker_confusion"] = 1.0 - matched / total
    out["mapping"] = mapping
    correct = 0
    for rs, r0, r1 in ref:
        per: dict[str, float] = {}
        for hs, h0, h1 in hyp:
            o = _overlap(r0, r1, h0, h1)
            if o:
                per[hs] = per.get(hs, 0.0) + o
        if per and mapping.get(rs) == max(per, key=per.get):
            correct += 1
    out["turns_correct"], out["turns_total"] = correct, len(ref)
    return out
