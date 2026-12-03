"""Realtime metrics from timestamped events.

Time base: ``t_ms`` = backend clock since stream start. ``T(p)`` = wall time at which audio
position ``p`` had been handed to the engines (send time of the chunk containing p). With
1x pacing T(p) ~ p, but using recorded send times absorbs timer jitter.

  TTFT            first non-empty text (partial or final) - T(speech onset)
  final latency   per final: t(final) - T(end of the speech it covers)
  E2E (tail)      t(last final) - T(end of the last speech segment): speaker stops -> full transcript
  partial churn   #partials; #revisions = partials that don't extend the previous one
  Paused time between the reference point and the event is excluded from every latency.
"""
from __future__ import annotations

import bisect
import math
from typing import Any

from ..models import EngineRun, NormalizationOptions, RealtimeSession, RtEvent
from .score import _stats, accuracy


def wall_time(session: RealtimeSession, audio_ms: float) -> float | None:
    st = session.send_times
    if not st:
        return None
    if session.chunk_ends:  # variable-size chunks (browser-fed sessions)
        i = bisect.bisect_left(session.chunk_ends, min(audio_ms, session.chunk_ends[-1]))
        return st[min(i, len(st) - 1)]
    chunk = session.options.chunk_ms
    idx = max(0, math.ceil(min(audio_ms, session.audio_ms) / chunk) - 1)
    return st[min(idx, len(st) - 1)]


def elapsed(session: RealtimeSession, t_from: float, t_to: float) -> float:
    """t_to - t_from, minus any time the stream was paused in between.

    While paused no audio flows, so an engine can't detect end of speech; a final that only
    arrives after resume/stop would otherwise be charged the whole pause.
    """
    paused = 0.0
    for a, b in session.pauses:
        end = b if b is not None else t_to
        paused += max(0.0, min(end, t_to) - max(a, t_from))
    return t_to - t_from - paused


def join_finals(events: list[RtEvent]) -> str:
    # spaces between segments are harmless for CJK scoring (tokenizer ignores whitespace there)
    return " ".join(e.text.strip() for e in events if e.kind == "final" and e.text.strip())


def score_realtime(er: EngineRun, session: RealtimeSession, reference: str,
                   opts: NormalizationOptions, live: bool = False,
                   speakers: list[dict] | None = None) -> dict[str, Any]:
    """live=True: snapshot of a stream in progress (e.g. while paused). The trailing provisional
    partial is included in the scored text, and accuracy is against the reference prefix."""
    att = er.attempts[0] if er.attempts else None
    out: dict[str, Any] = {"attempts_ok": 0, "attempts_total": len(er.attempts)}
    if att is None or att.rt is None:
        return out
    evs = att.rt.events
    out["attempts_ok"] = 1 if att.status == "done" else 0
    text = join_finals(evs)
    out["text"] = text
    from .speakers import speaker_metrics

    diar = speaker_metrics(((e.speaker, e.seg_start_ms, e.seg_end_ms) for e in evs if e.kind == "final"),
                           speakers)
    if diar:
        out["diarization"] = diar
    out["errors"] = [e.text for e in evs if e.kind == "error"][:5]

    connected = next((e for e in evs if e.kind == "connected"), None)
    lat: dict[str, Any] = {}
    if connected is not None and att.rt.request_summary.get("connect_ms") is not None:
        lat["connect_ms"] = _stats([att.rt.request_summary["connect_ms"]])

    texty = [e for e in evs if e.kind in ("partial", "final") and e.text.strip() and e.t_ms >= 0]
    if texty and session.onset_ms is not None:
        t_onset = wall_time(session, session.onset_ms)
        if t_onset is not None:
            lat["ttft_ms"] = _stats([elapsed(session, t_onset, texty[0].t_ms)])
    if texty:
        lat["first_text_ms"] = _stats([texty[0].t_ms])

    finals = [e for e in evs if e.kind == "final" and e.text.strip()]
    per_final = []
    for f in finals:
        if f.seg_end_ms is None:
            continue
        tw = wall_time(session, f.seg_end_ms)
        if tw is not None:
            per_final.append(elapsed(session, tw, f.t_ms))
    if per_final:
        lat["final_ms"] = _stats(per_final)
    if finals and session.send_times:
        stop = session.stopped_at_ms
        spoken = [b if stop is None else min(b, stop) for a, b in session.vad_segments if stop is None or a < stop]
        last_speech = spoken[-1] if spoken else (stop if stop is not None else session.audio_ms)
        t_end = wall_time(session, last_speech)
        if t_end is not None:
            lat["e2e_ms"] = _stats([elapsed(session, t_end, finals[-1].t_ms)])
    out["latency"] = lat
    out["finals"] = len(finals)

    out["partials"] = sum(1 for e in evs if e.kind == "partial")
    out["revisions"] = count_revisions(evs)

    scored = text
    if live:
        last_final = max((i for i, e in enumerate(evs) if e.kind == "final"), default=-1)
        pending = next((e.text.strip() for e in reversed(evs[last_final + 1:]) if e.kind == "partial"), "")
        if pending:
            scored = f"{text} {pending}".strip()
            out["pending_partial"] = pending
    if reference.strip():
        partial_audio = live or session.stopped_at_ms is not None
        out["accuracy"] = accuracy(reference, scored, opts, prefix=partial_audio)
        if session.stopped_at_ms is not None:
            out["truncated"] = True  # audio stopped early: scored against the reference prefix
    return out


def count_revisions(evs: list[RtEvent]) -> int:
    """Partials that rewrite (rather than extend) the previous partial of the same segment."""
    revisions, prev = 0, ""
    for e in evs:
        if e.kind == "final":
            prev = ""  # next partial starts a new segment
        elif e.kind == "partial":
            cur = e.text.strip()
            if prev and not cur.startswith(prev):
                revisions += 1
            prev = cur
    return revisions
