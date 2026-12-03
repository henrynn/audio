import { useMemo, useState } from "react";
import { api } from "../api";
import { bytes, ms, pct, when } from "../format";
import type { EngineRun, LatencyKey, Run } from "../types";
import { ChartCard, HBarChart, Scatter } from "./charts/charts";
import { Timeline } from "./charts/Timeline";
import { StatusIcon } from "./common";
import { RescoreCard, TranscriptsCard } from "./RunCards";
import { DiarCells, DiarHeads } from "./Speakers";

type SortKey = "label" | "err" | "ttft" | "final" | "final90" | "e2e" | "connect" | "rev";

const acc = (e: EngineRun) => e.metrics?.accuracy;
const lat = (e: EngineRun, k: LatencyKey) => e.metrics?.latency?.[k];

function val(e: EngineRun, k: SortKey): number | string | null {
  switch (k) {
    case "label": return e.label;
    case "err": return acc(e)?.error_rate ?? null;
    case "ttft": return lat(e, "ttft_ms")?.p50 ?? null;
    case "final": return lat(e, "final_ms")?.p50 ?? null;
    case "final90": return lat(e, "final_ms")?.p90 ?? null;
    case "e2e": return lat(e, "e2e_ms")?.p50 ?? null;
    case "connect": return lat(e, "connect_ms")?.p50 ?? null;
    case "rev": return e.metrics?.revisions ?? null;
  }
}

export function RealtimeRunView({ run, onUpdate }: { run: Run; onUpdate?: (r: Run) => void }) {
  const s = run.realtime!;
  const hasRef = run.reference.trim().length > 0;
  const metricName = run.engines.map((e) => acc(e)?.metric).find(Boolean) ?? "WER";
  const running = run.status === "running" || run.status === "pending";
  const done = run.engines.filter((e) => e.metrics?.attempts_ok);
  const speedNote = s.options.speed !== 1;

  const hasCommitEngines = run.engines.some((e) => e.attempts[0]?.rt?.request_summary?.dialect);

  return (
    <div>
      <div className="card">
        <div className="row" style={{ justifyContent: "space-between" }}>
          <div>
            <b>{run.audio.name}</b>{" "}
            <span className="muted small">
              {ms(s.audio_ms)} · {bytes(run.audio.size)} · {when(run.created_at)} · run <code>{run.id}</code>
            </span>
          </div>
          <div className="row">
            <StatusIcon status={run.status} />
            <span className="badge">{s.options.speed === 0 ? "max speed" : `${s.options.speed}× speed`}</span>
            <span className="badge">{s.options.chunk_ms} ms chunks</span>
            <span className="badge">commit: {s.options.commit_mode}{s.options.commit_mode === "vad" ? ` +${s.options.commit_delay_ms} ms` : ""}</span>
            {!running && <a className="btn small" href={api.exportUrl(run.id)}>Export CSV</a>}
          </div>
        </div>
        {s.stopped_at_ms != null && (
          <p className="small"><b>Stopped early</b> at {ms(s.stopped_at_ms)} of {ms(s.audio_ms)}.{" "}
            {hasRef && "Accuracy is scored against the matching start of the reference (unheard words aren't counted)."}</p>
        )}
        {s.pauses.length > 0 && (
          <p className="small muted">Paused {s.pauses.length}× ({ms(s.pauses.reduce((t, [a, b]) => t + ((b ?? a) - a), 0))} total). No audio was sent while paused; latencies use actual send times, so pauses are excluded.</p>
        )}
        {speedNote && (
          <p className="small"><b>Note:</b> audio was streamed at {s.options.speed === 0 ? "maximum" : `${s.options.speed}×`} speed, so latency numbers aren't comparable with real-time use. Accuracy is still valid.</p>
        )}
        <RealtimeMetricsTable run={run} />
        <p className="small muted" style={{ marginBottom: 0 }}>
          ★ best in column. Times are on the backend clock from stream start; speech onset/end come from the shared VAD
          ({s.vad_segments.length} segments). Speech SDK engines report their own segment ends; Realtime API engines use the commit's speech end.
        </p>
      </div>

      <div className="card">
        <h2>Event timeline</h2>
        <Timeline
          session={s}
          pauses={s.pauses}
          showCommits={hasCommitEngines}
          lanes={run.engines.map((e) => ({ key: e.key, label: e.label, events: e.attempts[0]?.rt?.events ?? [] }))}
        />
      </div>

      {done.length > 0 && (
        <div className="charts" style={{ marginBottom: 16 }}>
          <ChartCard title="Time to first text (TTFT)" sub="After speech onset · lower is better">
            <HBarChart format={ms} data={done.map((e) => ({
              label: e.label, value: lat(e, "ttft_ms")?.p50 ?? null,
              tooltip: <div><b>{e.label}</b><br />TTFT {ms(lat(e, "ttft_ms")?.p50)}<br />first text at {ms(lat(e, "first_text_ms")?.p50)} on the stream clock</div>,
            }))} />
          </ChartCard>
          <ChartCard title="Finalization latency" sub="Bar = p50, whisker = p90 across segments">
            <HBarChart format={ms} data={done.map((e) => ({
              label: e.label, value: lat(e, "final_ms")?.p50 ?? null, whisker: lat(e, "final_ms")?.p90 ?? null,
              tooltip: <div><b>{e.label}</b><br />p50 {ms(lat(e, "final_ms")?.p50)} · p90 {ms(lat(e, "final_ms")?.p90)}<br />{lat(e, "final_ms")?.n ?? 0} finals</div>,
            }))} />
          </ChartCard>
          {hasRef && (
            <ChartCard title={`${metricName} by engine`} sub="Lower is better">
              <HBarChart format={(v) => pct(v, v < 0.1 ? 1 : 0)} data={done.map((e) => ({
                label: e.label, value: acc(e)?.error_rate ?? null,
                tooltip: <div><b>{e.label}</b><br />{metricName} {pct(acc(e)?.error_rate)}<br />S {acc(e)?.subs} · D {acc(e)?.dels} · I {acc(e)?.ins}</div>,
              }))} />
            </ChartCard>
          )}
          {hasRef ? (
            <ChartCard title={`${metricName} vs finalization latency`} sub="Bottom-left is best">
              <Scatter xLabel="Final p50" yLabel={metricName} fx={ms} fy={(v) => pct(v, v > 0 && v < 0.1 ? 1 : 0)}
                data={done.filter((e) => acc(e)?.error_rate != null && lat(e, "final_ms")).map((e) => ({
                  label: e.label, x: lat(e, "final_ms")!.p50, y: acc(e)!.error_rate!,
                  tooltip: <div><b>{e.label}</b><br />{metricName} {pct(acc(e)?.error_rate)} · final p50 {ms(lat(e, "final_ms")?.p50)}</div>,
                }))} />
            </ChartCard>
          ) : (
            <ChartCard title="End-to-end (tail) latency" sub="Speaker stops → last final arrives">
              <HBarChart format={ms} data={done.map((e) => ({
                label: e.label, value: lat(e, "e2e_ms")?.p50 ?? null,
                tooltip: <div><b>{e.label}</b><br />E2E {ms(lat(e, "e2e_ms")?.p50)}</div>,
              }))} />
            </ChartCard>
          )}
        </div>
      )}

      <TranscriptsCard run={run} />
      {!running && <RescoreCard run={run} onUpdate={onUpdate} />}
    </div>
  );
}

/** Metrics table for a realtime run. live=true: snapshot of a stream in progress (e.g. paused). */
export function RealtimeMetricsTable({ run, live = false }: { run: Run; live?: boolean }) {
  const [sort, setSort] = useState<{ k: SortKey; asc: boolean }>({ k: "err", asc: true });
  const hasRef = run.reference.trim().length > 0;
  const metricName = run.engines.map((e) => acc(e)?.metric).find(Boolean) ?? "WER";
  const rows = useMemo(() => {
    const r = [...run.engines];
    r.sort((a, b) => {
      const va = val(a, sort.k), vb = val(b, sort.k);
      if (va == null && vb == null) return 0;
      if (va == null) return 1;
      if (vb == null) return -1;
      const c = va < vb ? -1 : va > vb ? 1 : 0;
      return sort.asc ? c : -c;
    });
    return r;
  }, [run, sort]);

  const best = (k: SortKey) => {
    const v = run.engines.map((e) => val(e, k)).filter((x): x is number => typeof x === "number");
    return v.length > 1 ? Math.min(...v) : null;
  };
  const th = (k: SortKey, label: string, title?: string) => (
    <th title={title} onClick={() => setSort((p) => ({ k, asc: p.k === k ? !p.asc : true }))}>
      {label}{sort.k === k ? (sort.asc ? " ▲" : " ▼") : ""}
    </th>
  );
  const td = (k: SortKey, v: number | null | undefined, f: (x: number) => string) => {
    const b = best(k);
    return <td className={v != null && b != null && v === b ? "best" : ""}>{v == null ? "–" : f(v)}</td>;
  };
  return (
    <div className="table-wrap" style={{ marginTop: 10 }}>
      <table className="metrics">
        <thead>
          <tr>
            {th("label", "Engine")}
            {!live && <th>Status</th>}
            {hasRef && th("err", metricName)}
            {hasRef && <th title="substitutions / deletions / insertions">S / D / I</th>}
            {hasRef && live && <th title="reference tokens matched so far / total">Ref heard</th>}
            {th("ttft", "TTFT", "First text (partial or final) after speech onset")}
            {th("final", "Final p50", "Final transcript arrival after the end of the speech it covers")}
            {th("final90", "Final p90")}
            {!live && th("e2e", "E2E", "Speaker stops → full transcript: last final after the end of the last speech segment")}
            {live && <th>Finals</th>}
            {th("connect", "Connect", "Session setup, excluded from other latencies")}
            <th title="partial updates / revisions (partials that rewrite instead of extend)">Partials / rev.</th>
            <DiarHeads run={run} />
          </tr>
        </thead>
        <tbody>
          {rows.map((e) => {
            const a = acc(e);
            return (
              <tr key={e.key}>
                <td>{e.label}</td>
                {!live && <td><StatusIcon status={e.status} /></td>}
                {hasRef && td("err", a?.error_rate, (v) => pct(v))}
                {hasRef && <td>{a ? `${a.subs} / ${a.dels} / ${a.ins}` : "–"}</td>}
                {hasRef && live && <td>{a ? `${a.ref_tokens} / ${a.ref_tokens_total}` : "–"}</td>}
                {td("ttft", lat(e, "ttft_ms")?.p50, ms)}
                {td("final", lat(e, "final_ms")?.p50, ms)}
                {td("final90", lat(e, "final_ms")?.p90, ms)}
                {!live && td("e2e", lat(e, "e2e_ms")?.p50, ms)}
                {live && <td>{e.metrics?.finals ?? 0}</td>}
                {td("connect", lat(e, "connect_ms")?.p50, ms)}
                <td>{e.metrics?.partials != null ? `${e.metrics.partials} / ${e.metrics.revisions}` : "–"}</td>
                <DiarCells run={run} engine={e} />
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
