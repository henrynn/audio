"""Speech-to-speech translation metrics.

Quality (needs a reference translation)
  BLEU, chrF++        sacreBLEU (tokenizer "zh" for Chinese targets, "char" for ja/ko/th, else "13a")
  ASR-BLEU            BLEU of an ASR transcript of the *synthesized speech* (see translate/evaluate.py) —
                      the standard metric for speech output (e.g. SeamlessM4T, CVSS)
Latency (SimulEval-style, computation-aware: wall-clock on the backend)
  StartOffset         first translated text / first translated audio after speech onset
  AL, LAAL            Average Lagging over target tokens (Ma et al. 2019; LAAL: Papi et al. 2022)
                      d_i = source audio consumed (ms) when token i was emitted
  Segment latency     per source segment: translation text / first audio after that segment's speech end
  EndOffset           when the translated speech would finish playing (sequential playback) after the
                      speaker stopped
Stability
  Normalized Erasure  erased target tokens across partial updates / final tokens (Arivazhagan et al. 2020)
"""
from __future__ import annotations

import bisect
import re
from typing import Any

from ..models import EngineRun, NormalizationOptions, RealtimeSession, RtEvent
from ..translate.base import TARGET_LOCALE
from .normalize import tokenize
from .realtime_score import elapsed, wall_time
from .score import _stats, accuracy


AUDIO_EARLY_MS = 500  # a sentence's audio may start this much before its final text (spoken from partial)
BURST_GAP_MS = 300  # continuous audio streams: a new burst of chunks after this idle gap = next sentence


# Catch-up playback policy, mirrored in frontend/src/live/stretch.ts (catchupRate):
# while earlier translated speech is still queued, play new audio faster (pitch preserved).
CATCHUP_MIN_BACKLOG_S = 0.5
CATCHUP_GAIN = 0.1
CATCHUP_MAX_RATE = 1.25


def catchup_rate(backlog_s: float, max_rate: float = CATCHUP_MAX_RATE) -> float:
    if backlog_s < CATCHUP_MIN_BACKLOG_S:
        return 1.0
    return min(max_rate, 1.0 + CATCHUP_GAIN * backlog_s)


def simulate_playback(chunks: list, catchup: bool) -> tuple[dict[float, float], float | None]:
    """Sequential playback of synthesized chunks [(arrival_ms, duration_ms)]: each plays when it has
    arrived and the previous one has finished. With catch-up, a chunk that arrives while speech is
    still queued plays at catchup_rate(backlog). Returns (arrival -> playback start, end time)."""
    starts: dict[float, float] = {}
    cursor: float | None = None
    for t, d in sorted(chunks):
        st = t if cursor is None else max(cursor, t)
        rate = catchup_rate((st - t) / 1000.0) if catchup else 1.0
        starts.setdefault(t, st)
        cursor = st + d / rate
    return starts, cursor


def bleu_tokenizer(target_language: str) -> str:
    t = target_language.lower()
    if t.startswith("zh") or t == "yue":
        return "zh"
    if t.split("-")[0] in ("ja", "ko", "th"):
        return "char"
    return "13a"


def mt_quality(hyp: str, ref: str, target_language: str) -> dict[str, Any]:
    from sacrebleu.metrics import BLEU, CHRF

    if not ref.strip():
        return {}
    tok = bleu_tokenizer(target_language)
    bleu = BLEU(tokenize=tok, effective_order=True).sentence_score(hyp, [ref])
    chrf = CHRF(word_order=2).sentence_score(hyp, [ref])
    return {"bleu": bleu.score, "chrf": chrf.score, "bleu_tokenizer": tok}


def target_tokens(text: str, target_language: str) -> list[str]:
    # characters for CJK targets, words otherwise (same rule as the WER/CER tokenizer)
    return tokenize(text.lower())


def _audio_consumed(session: RealtimeSession, t_ms: float) -> float:
    """Source audio position (ms) that had been sent when wall time t_ms was reached."""
    st = session.send_times
    if not st:
        return 0.0
    i = bisect.bisect_right(st, t_ms) - 1
    if i < 0:
        return 0.0
    if session.chunk_ends:
        return session.chunk_ends[i]
    return min(session.audio_ms, (i + 1) * session.options.chunk_ms)


def average_lagging(delays: list[float], src_ms: float, hyp_len: int, ref_len: int | None = None) -> float | None:
    """AL (ref_len None) or LAAL (ref_len given): mean over i<=tau of d_i - (i-1)*|X|/|Y|."""
    if not delays or src_ms <= 0:
        return None
    y = max(hyp_len, ref_len or 0) if ref_len else hyp_len
    rate = src_ms / max(1, y)
    tau = next((i + 1 for i, d in enumerate(delays) if d >= src_ms), len(delays))
    return sum(delays[i] - i * rate for i in range(tau)) / tau


def normalized_erasure(evs: list[RtEvent], target_language: str) -> float | None:
    erased, prev, final_tokens = 0, [], 0
    for e in evs:
        if e.kind == "tgt_partial":
            cur = target_tokens(e.text, target_language)
            common = 0
            for a, b in zip(prev, cur):
                if a != b:
                    break
                common += 1
            erased += len(prev) - common
            prev = cur
        elif e.kind == "tgt_final":
            cur = target_tokens(e.text, target_language)
            common = 0
            for a, b in zip(prev, cur):
                if a != b:
                    break
                common += 1
            erased += len(prev) - common if prev else 0
            final_tokens += len(cur)
            prev = []
    return erased / final_tokens if final_tokens else None


def score_translation(er: EngineRun, session: RealtimeSession, source_ref: str, target_ref: str,
                      target_language: str, opts: NormalizationOptions,
                      evaluation: dict[str, Any] | None = None) -> dict[str, Any]:
    att = er.attempts[0] if er.attempts else None
    out: dict[str, Any] = {"attempts_ok": 0, "attempts_total": len(er.attempts)}
    if att is None or att.rt is None:
        return out
    evs = att.rt.events
    out["attempts_ok"] = 1 if att.status == "done" else 0
    out["errors"] = [e.text for e in evs if e.kind == "error"][:5]

    src_finals = [e for e in evs if e.kind == "final" and e.text.strip()]
    if any(e.seg is not None for e in src_finals):
        # the engine returned its own source text: score that, not the side captions (seg=None)
        src_finals = [e for e in src_finals if e.seg is not None]
    src_finals.sort(key=lambda e: (e.seg if e.seg is not None else 1 << 30, e.t_ms))
    tgt_finals = sorted((e for e in evs if e.kind == "tgt_final" and e.text.strip()), key=lambda e: (e.seg or 0, e.t_ms))
    src_text = " ".join(e.text.strip() for e in src_finals)
    tgt_text = " ".join(e.text.strip() for e in tgt_finals)
    out["text"] = src_text  # kept as "text" so shared UI pieces (transcripts) work
    out["source_text"] = src_text
    out["translation"] = tgt_text
    out["segments"] = len(src_finals)
    out["detected_languages"] = sorted({e.lang for e in src_finals if e.lang})
    out["source_transcript"] = bool(src_text.strip())
    if source_ref.strip() and src_text.strip():
        out["accuracy"] = accuracy(source_ref, src_text, opts, prefix=session.stopped_at_ms is not None)
    q = mt_quality(tgt_text, target_ref, target_language)
    if q:
        out["quality"] = q

    lat: dict[str, Any] = {}
    if att.rt.request_summary.get("connect_ms") is not None:
        lat["connect_ms"] = _stats([att.rt.request_summary["connect_ms"]])
    onset = session.onset_ms
    t_onset = wall_time(session, onset) if onset is not None else None
    first_txt = next((e for e in evs if e.kind in ("tgt_partial", "tgt_final") and e.text.strip() and e.t_ms >= 0), None)
    first_aud = next((e for e in evs if e.kind == "audio_start" and e.t_ms >= 0), None)
    if t_onset is not None and first_txt:
        lat["start_text_ms"] = _stats([elapsed(session, t_onset, first_txt.t_ms)])
    if t_onset is not None and first_aud:
        lat["start_audio_ms"] = _stats([elapsed(session, t_onset, first_aud.t_ms)])

    # Segment latency reference: the service's own segment end when it reports one; otherwise
    # (e.g. Live Interpreter with open-range LID returns no timing) the end of the last VAD speech
    # segment heard before the output arrived ("time since the speaker last paused").
    all_finals = [e for e in evs if e.kind == "final"]
    seg_end = {e.seg: e.seg_end_ms for e in all_finals if e.seg is not None and e.seg_end_ms is not None}
    out["segment_timing"] = "service" if seg_end else "vad"

    def ref_time(seg, t_ms):
        if seg in seg_end:
            return wall_time(session, seg_end[seg])
        heard = _audio_consumed(session, t_ms)
        ends = [b for a, b in session.vad_segments if b <= heard + 1]
        return wall_time(session, ends[-1]) if ends else None

    # Per-sentence latency. Text and audio of a sentence are measured from the same reference (the
    # end of the speech it translates). Columns:
    #   text_ms   final translated text arrives
    #   audio_ms  that sentence's translated audio arrives (delivery latency)
    #   heard_ms  that audio starts *playing* (adds the playback backlog: queued earlier speech)
    # Audio start per sentence: its own audio_start event (per-segment engines) or, for engines
    # streaming one continuous track (personal voice), the audio burst that arrives inside the
    # sentence's window [its final - EARLY, next sentence's final - EARLY). Matching by time window
    # (not "next burst") keeps one audio-less fragment from shifting every later sentence.
    # Punctuation-only fragments ("?", ",") are listed but excluded from the statistics.
    starts = [e for e in evs if e.kind == "audio_start"]
    continuous = len(starts) == 1 and len(tgt_finals) > 1
    by_seg_start = {e.seg: e.t_ms for e in starts}
    chunks_sorted = sorted(att.rt.request_summary.get("audio_chunks") or [])
    if not chunks_sorted:  # runs recorded before per-chunk timing: one chunk per segment
        durs = {e.seg: e.audio_ms or 0.0 for e in evs if e.kind == "audio_end"}
        chunks_sorted = sorted([e.t_ms, durs.get(e.seg, 0.0)] for e in starts)
    play_at, end_1x = simulate_playback(chunks_sorted, catchup=False)
    play_cu, end_cu = simulate_playback(chunks_sorted, catchup=True)
    bursts: list[float] = []
    if continuous:
        prev_t = None
        for t, _d in chunks_sorted:
            if prev_t is None or t - prev_t > BURST_GAP_MS:
                bursts.append(t)
            prev_t = t
    content = [e for e in tgt_finals if re.search(r"\w", e.text)]
    windows: dict[int, tuple[float, float]] = {}
    for i, e in enumerate(content):
        lo = e.t_ms - AUDIO_EARLY_MS if i else float("-inf")
        hi = content[i + 1].t_ms - AUDIO_EARLY_MS if i + 1 < len(content) else float("inf")
        windows[id(e)] = (lo, hi)

    def playback_start(a_t: float, table: dict[float, float]) -> float | None:
        if a_t in table:
            return table[a_t]
        return next((v for k, v in table.items() if k >= a_t), None)

    sentences, text_lat, audio_lat, heard_lat, heard_cu_lat = [], [], [], [], []
    for e in tgt_finals:
        row: dict[str, Any] = {"seg": e.seg, "text": e.text, "final_at_ms": e.t_ms}
        if not re.search(r"\w", e.text):
            row["punctuation"] = True
            sentences.append(row)
            continue
        tw = ref_time(e.seg, e.t_ms)
        if tw is not None:
            row["ref_wall_ms"] = tw
            row["text_ms"] = elapsed(session, tw, e.t_ms)
            text_lat.append(row["text_ms"])
            if continuous:
                lo, hi = windows[id(e)]
                a_t = next((b for b in bursts if lo <= b < hi), None)
                if a_t is None:
                    row["merged"] = True  # spoken together with a neighbouring sentence's audio
            else:
                a_t = by_seg_start.get(e.seg)
            if a_t is not None:
                row["audio_at_ms"] = a_t
                row["audio_ms"] = elapsed(session, tw, a_t)
                audio_lat.append(row["audio_ms"])
                if (pb := playback_start(a_t, play_at)) is not None:
                    row["heard_at_ms"] = pb
                    row["heard_ms"] = elapsed(session, tw, pb)
                    heard_lat.append(row["heard_ms"])
                if (pc := playback_start(a_t, play_cu)) is not None:
                    row["heard_catchup_ms"] = elapsed(session, tw, pc)
                    heard_cu_lat.append(row["heard_catchup_ms"])
        sentences.append(row)
    out["sentences"] = sentences
    if text_lat:
        lat["segment_text_ms"] = _stats(text_lat)
    if audio_lat:
        lat["segment_audio_ms"] = _stats(audio_lat)
    if heard_lat:
        lat["segment_heard_ms"] = _stats(heard_lat)
    if heard_cu_lat:
        lat["segment_heard_catchup_ms"] = _stats(heard_cu_lat)

    # Playback simulation -> EndOffset: each chunk plays as soon as it has arrived and the previous
    # one finished. Uses per-chunk arrival times when recorded (exact for engines that stream one
    # continuous audio stream, e.g. personal voice); otherwise whole segments from audio_start.
    total_out = sum(d for _t, d in chunks_sorted)
    out["audio_streaming"] = "continuous" if continuous else "per-segment"
    if end_1x is not None and session.send_times:
        spoken = [b if session.stopped_at_ms is None else min(b, session.stopped_at_ms)
                  for a, b in session.vad_segments if session.stopped_at_ms is None or a < session.stopped_at_ms]
        last = spoken[-1] if spoken else session.audio_ms
        if (t_end := wall_time(session, last)) is not None:
            lat["end_offset_ms"] = _stats([elapsed(session, t_end, end_1x)])
            if end_cu is not None:
                lat["end_offset_catchup_ms"] = _stats([elapsed(session, t_end, end_cu)])
    out["output_audio_ms"] = total_out
    speech_ms = sum(b - a for a, b in session.vad_segments)
    if speech_ms and total_out:
        out["speech_ratio"] = total_out / speech_ms  # output speech duration / source speech duration

    # Average Lagging on committed (final) target tokens
    delays: list[float] = []
    n_tokens = 0
    for e in tgt_finals:
        toks = target_tokens(e.text, target_language)
        d = _audio_consumed(session, e.t_ms)
        delays += [d] * len(toks)
        n_tokens += len(toks)
    # |X| = end of the last speech, not the whole recording: a mic left open after the speaker stops
    # (trailing silence) would otherwise inflate the ideal pace and drive AL negative. Delays are
    # capped at |X| (all source has been "read" once the speech is over).
    spoken_ends = [b for a, b in session.vad_segments
                   if session.stopped_at_ms is None or a < session.stopped_at_ms]
    src_ms = min(spoken_ends[-1], session.stopped_at_ms or 1e18) if spoken_ends else (session.stopped_at_ms or session.audio_ms)
    delays = [min(d, src_ms) for d in delays]
    if delays:
        al = average_lagging(delays, src_ms, n_tokens)
        if al is not None:
            lat["al_ms"] = _stats([al])
        if target_ref.strip():
            laal = average_lagging(delays, src_ms, n_tokens, len(target_tokens(target_ref, target_language)))
            if laal is not None:
                lat["laal_ms"] = _stats([laal])
    out["latency"] = lat
    out["tgt_partials"] = sum(1 for e in evs if e.kind == "tgt_partial")
    ne = normalized_erasure(evs, target_language)
    if ne is not None:
        out["normalized_erasure"] = ne

    ev = (evaluation or {}).get(er.key)
    if ev:
        out["evaluation"] = ev
    out["target_locale"] = TARGET_LOCALE.get(target_language)
    return out
