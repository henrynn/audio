import { useMemo, useState } from "react";
import { api } from "../api";
import { ms, num, when } from "../format";
import type { EngineRun, LatencyKey, Normalization, Run } from "../types";
import { ChartCard, HBarChart, Scatter } from "./charts/charts";
import { Timeline } from "./charts/Timeline";
import { NormalizationForm, StatusIcon } from "./common";
import { Bilingual } from "./Bilingual";
import { DiffLegend, DiffView } from "./DiffView";

const lat = (e: EngineRun, k: LatencyKey) => e.metrics?.latency?.[k]?.p50 ?? null;
const pct1 = (v: number | null | undefined) => (v == null ? "–" : `${(v * 100).toFixed(1)}%`);
const sc = (v: number | null | undefined) => (v == null ? "–" : v.toFixed(1));

type Col = {
  key: string;
  label: string;
  title: string;
  get: (e: EngineRun) => number | null | undefined;
  fmt: (v: number) => string;
  better: "low" | "high";
};

const QUALITY: Col[] = [
  { key: "bleu", label: "BLEU", title: "sacreBLEU vs reference translation (higher is better)", get: (e) => e.metrics?.quality?.bleu, fmt: sc, better: "high" },
  { key: "chrf", label: "chrF++", title: "Character n-gram F-score with word bigrams (higher is better)", get: (e) => e.metrics?.quality?.chrf, fmt: sc, better: "high" },
  { key: "asr_bleu", label: "ASR-BLEU", title: "BLEU of an ASR transcript of the synthesized speech (run 'Evaluate quality')", get: (e) => e.metrics?.evaluation?.asr_bleu, fmt: sc, better: "high" },
  { key: "gemba", label: "GEMBA-DA", title: "Reference-free LLM judge, 0-100 (run 'Evaluate quality')", get: (e) => e.metrics?.evaluation?.gemba_da, fmt: sc, better: "high" },
  { key: "src", label: "Src WER/CER", title: "Source recognition error vs the source reference", get: (e) => e.metrics?.accuracy?.error_rate, fmt: (v) => pct1(v), better: "low" },
];
const LATENCY: Col[] = [
  { key: "st", label: "Start (text)", title: "StartOffset: first translated text after speech onset", get: (e) => lat(e, "start_text_ms"), fmt: ms, better: "low" },
  { key: "sa", label: "Start (audio)", title: "StartOffset: first translated audio after speech onset", get: (e) => lat(e, "start_audio_ms"), fmt: ms, better: "low" },
  { key: "segt", label: "Seg text p50", title: "Translation arrival after the end of each source segment", get: (e) => lat(e, "segment_text_ms"), fmt: ms, better: "low" },
  { key: "sega", label: "Seg audio p50", title: "Each sentence's translated audio arrives (delivery latency) after the end of its speech", get: (e) => lat(e, "segment_audio_ms"), fmt: ms, better: "low" },
  { key: "segh", label: "Seg heard p50", title: "Each sentence's translated audio starts playing: delivery + waiting for earlier translated speech to finish (playback backlog)", get: (e) => lat(e, "segment_heard_ms"), fmt: ms, better: "low" },
  { key: "seghc", label: "Seg heard (catch-up)", title: "Same, with catch-up playback: queued speech played up to 1.25x faster, pitch preserved (simulated from chunk arrival times)", get: (e) => lat(e, "segment_heard_catchup_ms"), fmt: ms, better: "low" },
  { key: "al", label: "AL", title: "Average Lagging (SimulEval) over committed target tokens, in ms of source", get: (e) => lat(e, "al_ms"), fmt: ms, better: "low" },
  { key: "laal", label: "LAAL", title: "Length-Adaptive AL (uses max(hyp, reference) length)", get: (e) => lat(e, "laal_ms"), fmt: ms, better: "low" },
  { key: "end", label: "EndOffset", title: "When the translated speech finishes playing (sequential playback) after the speaker stops", get: (e) => lat(e, "end_offset_ms"), fmt: ms, better: "low" },
  { key: "endc", label: "EndOffset (catch-up)", title: "EndOffset with catch-up playback (simulated)", get: (e) => lat(e, "end_offset_catchup_ms"), fmt: ms, better: "low" },
];
const STABILITY: Col[] = [
  { key: "ne", label: "Erasure", title: "Normalized Erasure: target tokens rewritten across partial updates / final tokens (lower = more stable)", get: (e) => e.metrics?.normalized_erasure, fmt: (v) => num(v, 2), better: "low" },
  { key: "ratio", label: "Speech ratio", title: "Synthesized speech duration / source speech duration", get: (e) => e.metrics?.speech_ratio, fmt: (v) => num(v, 2), better: "low" },
  { key: "conn", label: "Connect", title: "Session setup (excluded from latencies)", get: (e) => lat(e, "connect_ms"), fmt: ms, better: "low" },
];

export function TranslationRunView({ run, onUpdate }: { run: Run; onUpdate?: (r: Run) => void }) {
  const s = run.realtime!;
  const tr = run.translation!;
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [ref, setRef] = useState(run.reference);
  const [refT, setRefT] = useState(tr.reference_translation);
  const [norm, setNorm] = useState<Normalization>(run.normalization);
  const engines = run.engines;
  const ok = engines.filter((e) => e.metrics?.attempts_ok);
  const hasRefT = tr.reference_translation.trim().length > 0;
  const evaluated = engines.some((e) => e.metrics?.evaluation);

  const best = useMemo(() => {
    const out: Record<string, number> = {};
    for (const c of [...QUALITY, ...LATENCY, ...STABILITY]) {
      const vals = engines.map(c.get).filter((v): v is number => typeof v === "number");
      if (vals.length > 1) out[c.key] = c.better === "low" ? Math.min(...vals) : Math.max(...vals);
    }
    return out;
  }, [engines]);

  const table = (title: string, cols: Col[], note?: string) => {
    const shown = cols.filter((c) => engines.some((e) => c.get(e) != null));
    return (
      <div className="card">
        <h2>{title}</h2>
        {shown.length === 0 ? <p className="small muted">{note ?? "Not available for this run."}</p> : (
          <div className="table-wrap">
            <table className="metrics">
              <thead><tr><th>Engine</th>{shown.map((c) => <th key={c.key} title={c.title}>{c.label}</th>)}</tr></thead>
              <tbody>
                {engines.map((e) => (
                  <tr key={e.key}>
                    <td>{e.label}</td>
                    {shown.map((c) => {
                      const v = c.get(e);
                      return <td key={c.key} className={v != null && best[c.key] === v ? "best" : ""}>{v == null ? "–" : c.fmt(v)}</td>;
                    })}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {note && shown.length > 0 && <p className="small muted" style={{ marginBottom: 0 }}>{note}</p>}
      </div>
    );
  };

  async function evaluate() {
    setBusy(true);
    setErr(null);
    try {
      onUpdate?.(await api.evaluate(run.id));
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function rescore() {
    setBusy(true);
    setErr(null);
    try {
      onUpdate?.(await api.rescore(run.id, ref, norm, refT));
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div>
      <div className="card">
        <div className="row" style={{ justifyContent: "space-between" }}>
          <div>
            <b>{run.audio.name}</b>{" "}
            <span className="muted small">{ms(s.audio_ms)} · {when(run.created_at)} · run <code>{run.id}</code></span>
          </div>
          <div className="row">
            <StatusIcon status={run.status} />
            <span className="badge">{tr.source_language} → {tr.target_language}</span>
            <span className="badge">{s.source === "mic" ? "microphone" : "file · 1×"}</span>
            <a className="btn small" href={api.exportUrl(run.id)}>Export CSV</a>
          </div>
        </div>
        {!hasRefT && <p className="small muted">No reference translation, so BLEU/chrF/ASR-BLEU aren't computed. Add one under Re-score, or use the LLM judge (reference-free).</p>}
        {s.stopped_at_ms != null && <p className="small"><b>Stopped early</b> at {ms(s.stopped_at_ms)}; source accuracy is scored against the heard prefix of the reference.</p>}
        <div className="row" style={{ marginTop: 6 }}>
          <button className="btn primary" disabled={busy || ok.length === 0} onClick={evaluate}
            title="Transcribes each engine's synthesized speech (ASR-BLEU) and asks an LLM judge (GEMBA-DA). Extra service calls.">
            {busy ? "Working…" : evaluated ? "Re-run quality evaluation" : "Evaluate quality (ASR-BLEU + LLM judge)"}
          </button>
          {err && <span className="error-box">{err}</span>}
        </div>
      </div>

      {table("Translation quality", QUALITY, "BLEU/chrF++: sacreBLEU, single reference (noisy on short clips). ASR-BLEU scores what listeners actually hear. GEMBA-DA judges each segment against the engine's own recognized source.")}
      {table("Latency", LATENCY, "StartOffset/AL/LAAL/EndOffset follow SimulEval definitions, measured on the backend clock (computation included). Speech onset and ends come from the shared VAD.")}
      <div className="card">
        <h2>Per-sentence latency</h2>
        <p className="small muted" style={{ marginTop: 0 }}>
          Each sentence is measured from the end of the speech it translates. <b>Audio</b> = when its translated
          speech arrives (service speed). <b>Heard</b> = when it starts playing, which also includes waiting for earlier
          translated speech to finish. If Heard keeps growing while Audio stays flat, the service is keeping up and the
          delay is the playback backlog (translated speech longer than the original).
        </p>
        {engines.filter((e) => e.metrics?.sentences?.length).map((e) => (
          <details key={e.key} open={engines.length <= 2}>
            <summary><b>{e.label}</b> <span className="small muted">
              {e.metrics!.sentences!.filter((r) => !r.punctuation).length} sentences · text p50 {ms(lat(e, "segment_text_ms"))} · audio p50 {ms(lat(e, "segment_audio_ms"))} · heard p50 {ms(lat(e, "segment_heard_ms"))} (catch-up {ms(lat(e, "segment_heard_catchup_ms"))})
            </span></summary>
            <div className="table-wrap">
              <table className="metrics">
                <thead><tr><th>#</th><th style={{ textAlign: "left" }}>Translation</th><th title="final translated text after the speech ended">Text</th><th title="translated audio arrives">Audio</th><th title="translated audio starts playing at 1x (includes playback backlog)">Heard</th><th title="starts playing with catch-up playback (up to 1.25x, pitch preserved)">Heard (catch-up)</th><th title="audio minus text">Audio − text</th></tr></thead>
                <tbody>
                  {e.metrics!.sentences!.map((r, i) => {
                    const d = r.audio_ms != null && r.text_ms != null ? r.audio_ms - r.text_ms : null;
                    if (r.punctuation) return (
                      <tr key={i} className="muted"><td>{i + 1}</td><td style={{ textAlign: "left" }}>{r.text} <span className="small">(punctuation fragment, no audio of its own)</span></td><td /><td /><td /><td /><td /></tr>
                    );
                    return (
                      <tr key={i}>
                        <td>{i + 1}</td>
                        <td style={{ textAlign: "left", whiteSpace: "normal", maxWidth: 520 }}>{r.text}{r.merged && <span className="small muted"> (spoken together with a neighbouring sentence)</span>}</td>
                        <td>{ms(r.text_ms)}</td>
                        <td>{ms(r.audio_ms)}</td>
                        <td>{ms(r.heard_ms)}</td>
                        <td>{ms(r.heard_catchup_ms)}</td>
                        <td title={d != null && d < 0 ? "spoken from the provisional translation, before the final text" : ""}>
                          {d == null ? "–" : `${d >= 0 ? "+" : "−"}${ms(Math.abs(d))}`}{d != null && d < 0 ? " ⓘ" : ""}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </details>
        ))}
      </div>

      {table("Stability & output", STABILITY)}

      <div className="card">
        <h2>Event timeline</h2>
        <Timeline session={s} pauses={s.pauses} showCommits={false}
          lanes={engines.map((e) => ({ key: e.key, label: e.label, events: e.attempts[0]?.rt?.events ?? [],
            audioChunks: e.attempts[0]?.rt?.request_summary?.audio_chunks as [number, number][] | undefined }))} />
      </div>

      {ok.length > 0 && (
        <div className="charts" style={{ marginBottom: 16 }}>
          <ChartCard title="First translated audio" sub="StartOffset after speech onset · lower is better">
            <HBarChart format={ms} data={ok.map((e) => ({
              label: e.label, value: lat(e, "start_audio_ms"),
              tooltip: <div><b>{e.label}</b><br />first audio {ms(lat(e, "start_audio_ms"))} · first text {ms(lat(e, "start_text_ms"))}</div>,
            }))} />
          </ChartCard>
          <ChartCard title="Average Lagging" sub="ms of source speech the output lags behind · lower is better">
            <HBarChart format={ms} data={ok.map((e) => ({
              label: e.label, value: lat(e, "al_ms"),
              tooltip: <div><b>{e.label}</b><br />AL {ms(lat(e, "al_ms"))} · LAAL {ms(lat(e, "laal_ms"))}</div>,
            }))} />
          </ChartCard>
          <ChartCard title="EndOffset" sub="Translated speech finishes after the speaker stops · lower is better">
            <HBarChart format={ms} data={ok.map((e) => ({
              label: e.label, value: lat(e, "end_offset_ms"),
              tooltip: <div><b>{e.label}</b><br />EndOffset {ms(lat(e, "end_offset_ms"))}<br />output speech {ms(e.metrics?.output_audio_ms)}</div>,
            }))} />
          </ChartCard>
          {hasRefT && (
            <ChartCard title="Quality vs lag" sub="BLEU vs AL · top-left is best">
              <Scatter xLabel="AL" yLabel="BLEU" fx={ms} fy={(v) => v.toFixed(0)}
                data={ok.filter((e) => e.metrics?.quality && lat(e, "al_ms") != null).map((e) => ({
                  label: e.label, x: lat(e, "al_ms")!, y: e.metrics!.quality!.bleu,
                  tooltip: <div><b>{e.label}</b><br />BLEU {sc(e.metrics?.quality?.bleu)} · AL {ms(lat(e, "al_ms"))}</div>,
                }))} />
            </ChartCard>
          )}
        </div>
      )}

      <div className="card">
        <h2>Outputs</h2>
        {run.reference.trim() && <DiffLegend />}
        {engines.map((e, i) => {
          const m = e.metrics;
          const wav = e.attempts[0]?.rt?.request_summary?.output_wav;
          const errs = [e.attempts[0]?.error, ...(m?.errors ?? [])].filter(Boolean);
          return (
            <details className="engine-out" key={e.key} open>
              <summary>
                <b>{e.label}</b> <StatusIcon status={e.status} />
                {m?.quality && <span className="small muted">BLEU {sc(m.quality.bleu)} · chrF++ {sc(m.quality.chrf)}</span>}
              </summary>
              <div style={{ padding: "6px 0 0 16px" }} className="stack">
                {errs.length > 0 && <div className="error-box">{String(errs[0])}</div>}
                {wav ? <audio controls src={api.outputUrl(run.id, i)} /> : null}
                <Bilingual
                  srcLabel={m?.detected_languages?.join(" + ") || tr.source_language}
                  tgtLabel={tr.target_language}
                  src={m?.accuracy ? <DiffView ops={m.accuracy.ops} /> : (m?.source_text || "–")}
                  tgt={m?.translation || "–"}
                />
                <div className="small muted">
                  {m?.source_transcript === false && "This engine returned no source transcript (auto-detect mode). "}
                  {String(e.attempts[0]?.rt?.request_summary?.source_captions ?? "") && `Source captions: ${e.attempts[0]?.rt?.request_summary?.source_captions}. `}
                  {m?.segment_timing === "vad" && "Segment latency measured from VAD pauses (the service reported no segment timing; audio with background music may have no detectable pauses). "}
                  {m?.audio_streaming === "continuous" && "Speech is streamed as one continuous track; per-sentence audio starts are taken from the bursts of audio chunks, and EndOffset simulates playback chunk by chunk."}
                </div>
                {m?.evaluation?.asr_text && (
                  <>
                    <div className="small muted">What the synthesized speech says (ASR) {m.evaluation.tts_wer != null && `· differs from the text by ${pct1(m.evaluation.tts_wer)}`}</div>
                    <div className="diff">{m.evaluation.asr_text}</div>
                  </>
                )}
                {(m?.evaluation?.asr_error || m?.evaluation?.judge_error) && (
                  <div className="error-box">{m?.evaluation?.asr_error ?? ""} {m?.evaluation?.judge_error ?? ""}</div>
                )}
              </div>
            </details>
          );
        })}
      </div>

      <div className="card">
        <h2>Re-score</h2>
        <p className="small muted" style={{ marginTop: 0 }}>Edit the references and recompute metrics. No services are called.</p>
        <div className="stack">
          <label className="field">Source reference<textarea value={ref} onChange={(e) => setRef(e.target.value)} /></label>
          <label className="field">Reference translation ({tr.target_language})<textarea value={refT} onChange={(e) => setRefT(e.target.value)} /></label>
          <NormalizationForm value={norm} onChange={setNorm} />
          <div className="row"><button className="btn primary" disabled={busy} onClick={rescore}>Re-score</button></div>
        </div>
      </div>
    </div>
  );
}
