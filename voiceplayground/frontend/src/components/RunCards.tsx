import { useState } from "react";
import { api } from "../api";
import { pct } from "../format";
import type { Normalization, Run } from "../types";
import { NormalizationForm, StatusIcon } from "./common";
import { DiffLegend, DiffView } from "./DiffView";
import { SpeakerTranscript } from "./Speakers";

/** Per-engine transcript (diff against the reference when present) + request details. */
export function TranscriptsCard({ run }: { run: Run }) {
  const hasRef = run.reference.trim().length > 0;
  return (
    <div className="card">
      <h2>Transcripts</h2>
      {hasRef && <DiffLegend />}
      {run.engines.map((e) => {
        const a = e.metrics?.accuracy;
        const firstErr = e.attempts.find((x) => x.error)?.error ?? e.metrics?.errors?.[0];
        const att = e.attempts[0];
        const details = att?.result
          ? { params: e.params, request: att.result.request_summary, timings: e.attempts.map((x) => x.result?.timings ?? x.error) }
          : att?.rt
            ? { params: e.params, request: att.rt.request_summary, events: att.rt.events.length }
            : null;
        return (
          <details className="engine-out" key={e.key} open>
            <summary>
              <b>{e.label}</b>
              <StatusIcon status={e.status} />
              {a && <span className="small muted">{a.metric} {pct(a.error_rate)}</span>}
            </summary>
            <div style={{ padding: "6px 0 0 16px" }}>
              {firstErr && <div className="error-box">{firstErr}</div>}
              {a ? (
                <DiffView ops={a.ops} />
              ) : e.metrics?.text != null ? (
                <div className="diff">{e.metrics.text || <i className="muted">(empty)</i>}</div>
              ) : null}
              {e.metrics?.diarization && (
                <details open>
                  <summary className="small muted">By speaker</summary>
                  <SpeakerTranscript engine={e} />
                </details>
              )}
              {details && (
                <details>
                  <summary className="small muted">Request &amp; timings</summary>
                  <pre>{JSON.stringify(details, null, 2)}</pre>
                </details>
              )}
            </div>
          </details>
        );
      })}
    </div>
  );
}

/** Recompute metrics with a new reference / normalization. No service calls. */
export function RescoreCard({ run, onUpdate }: { run: Run; onUpdate?: (r: Run) => void }) {
  const [ref, setRef] = useState(run.reference);
  const [norm, setNorm] = useState<Normalization>(run.normalization);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  async function rescore() {
    setBusy(true);
    setErr(null);
    try {
      onUpdate?.(await api.rescore(run.id, ref, norm));
    } catch (e) {
      setErr(String((e as Error).message));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="card">
      <h2>Re-score</h2>
      <p className="small muted" style={{ marginTop: 0 }}>Change the reference or normalization and recompute metrics. No services are called again.</p>
      <div className="stack">
        <textarea value={ref} onChange={(e) => setRef(e.target.value)} placeholder="Reference transcript" />
        <NormalizationForm value={norm} onChange={setNorm} />
        <div className="row">
          <button className="btn primary" disabled={busy} onClick={rescore}>Re-score</button>
          {err && <span className="error-box">{err}</span>}
        </div>
      </div>
    </div>
  );
}
