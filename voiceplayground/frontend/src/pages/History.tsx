import { useEffect, useState } from "react";
import { api } from "../api";
import { StatusIcon } from "../components/common";
import { RealtimeRunView } from "../components/RealtimeRunView";
import { RunView } from "../components/RunView";
import { TranslationRunView } from "../components/TranslationRunView";
import { ms, pct, when } from "../format";
import type { Run, RunSummary } from "../types";

export function History() {
  const [runs, setRuns] = useState<RunSummary[] | null>(null);
  const [open, setOpen] = useState<Run | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const load = () => api.runs().then(setRuns).catch((e) => setErr(e.message));
  useEffect(() => { load(); }, []);

  if (open)
    return (
      <div>
        <button className="btn" style={{ marginBottom: 12 }} onClick={() => { setOpen(null); load(); }}>← Back to history</button>
        {open.mode === "translate" && open.realtime && open.translation
          ? <TranslationRunView key={open.id} run={open} onUpdate={setOpen} />
          : open.mode === "realtime" && open.realtime
            ? <RealtimeRunView key={open.id} run={open} onUpdate={setOpen} />
            : <RunView key={open.id} run={open} onUpdate={setOpen} />}
      </div>
    );

  return (
    <div className="card">
      <h2>Run history</h2>
      {err && <div className="error-box">{err}</div>}
      {runs && runs.length === 0 && <p className="muted">No runs yet.</p>}
      {runs && runs.length > 0 && (
        <table className="list">
          <thead>
            <tr><th>When</th><th>Mode</th><th>Audio</th><th>Status</th><th>Engines (error rate · latency)</th><th /></tr>
          </thead>
          <tbody>
            {runs.map((r) => (
              <tr key={r.id} className="clickable" onClick={async () => setOpen(await api.run(r.id))}>
                <td className="small">{when(r.created_at)}</td>
                <td><span className="badge">{r.mode}</span></td>
                <td>{r.audio_name}{r.repeats > 1 && <span className="muted small"> · {r.repeats}×</span>}</td>
                <td><StatusIcon status={r.status} /></td>
                <td className="small">
                  {r.engines.map((e) => (
                    <div key={e.key}>
                      {r.mode === "translate"
                        ? <>{e.label}: {e.bleu != null ? `BLEU ${e.bleu.toFixed(1)}` : "no ref"} · first audio {ms(e.start_audio)}</>
                        : <>{e.label}: {e.metric ? `${e.metric} ${pct(e.error_rate)}` : "no ref"} ·{" "}
                          {r.mode === "realtime" ? `TTFT ${ms(e.ttft)} · tail ${ms(e.e2e_p50)}` : `E2E ${ms(e.e2e_p50)}`}</>}
                    </div>
                  ))}
                </td>
                <td>
                  <button className="btn small" onClick={async (ev) => {
                    ev.stopPropagation();
                    if (confirm(`Delete run ${r.id}?`)) { await api.deleteRun(r.id); load(); }
                  }}>Delete</button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}
