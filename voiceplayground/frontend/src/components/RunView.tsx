import { useMemo, useState } from "react";
import { api } from "../api";
import { bytes, ms, num, pct, when } from "../format";
import type { EngineRun, Run } from "../types";
import { ChartCard, HBarChart, HStackChart, Scatter } from "./charts/charts";
import { StatusIcon } from "./common";
import { RescoreCard, TranscriptsCard } from "./RunCards";
import { DiarCells, DiarHeads } from "./Speakers";

type SortKey = "label" | "err" | "cer" | "e2e" | "e2e90" | "upload" | "first" | "rtf";

const acc = (e: EngineRun) => e.metrics?.accuracy;
const lat = (e: EngineRun, k: "e2e_ms" | "upload_ms" | "first_token_ms" | "ttfb_ms") => e.metrics?.latency?.[k];

function sortValue(e: EngineRun, k: SortKey): number | string | null {
  switch (k) {
    case "label": return e.label;
    case "err": return acc(e)?.error_rate ?? null;
    case "cer": return acc(e)?.cer ?? null;
    case "e2e": return lat(e, "e2e_ms")?.p50 ?? null;
    case "e2e90": return lat(e, "e2e_ms")?.p90 ?? null;
    case "upload": return lat(e, "upload_ms")?.p50 ?? null;
    case "first": return lat(e, "first_token_ms")?.p50 ?? null;
    case "rtf": return e.metrics?.rtf?.p50 ?? null;
  }
}

export function RunView({ run, onUpdate }: { run: Run; onUpdate?: (r: Run) => void }) {
  const [sort, setSort] = useState<{ k: SortKey; asc: boolean }>({ k: "err", asc: true });
  const running = run.status === "running" || run.status === "pending";
  const hasRef = run.reference.trim().length > 0;
  const metricName = run.engines.map((e) => acc(e)?.metric).find(Boolean) ?? "WER";
  const isRepeat = run.repeats > 1;
  const showCer = hasRef && metricName !== "CER"; // avoid a duplicate column when the primary metric is CER

  const rows = useMemo(() => {
    const r = [...run.engines];
    r.sort((a, b) => {
      const va = sortValue(a, sort.k), vb = sortValue(b, sort.k);
      if (va == null && vb == null) return 0;
      if (va == null) return 1;
      if (vb == null) return -1;
      const c = va < vb ? -1 : va > vb ? 1 : 0;
      return sort.asc ? c : -c;
    });
    return r;
  }, [run, sort]);

  const best = (k: SortKey) => {
    const vals = run.engines.map((e) => sortValue(e, k)).filter((v): v is number => typeof v === "number");
    return vals.length > 1 ? Math.min(...vals) : null;
  };
  const bests = { err: best("err"), cer: best("cer"), e2e: best("e2e"), e2e90: best("e2e90"), upload: best("upload"), first: best("first"), rtf: best("rtf") };

  const th = (k: SortKey, label: string, title?: string) => (
    <th title={title} onClick={() => setSort((s) => ({ k, asc: s.k === k ? !s.asc : true }))}>
      {label}{sort.k === k ? (sort.asc ? " ▲" : " ▼") : ""}
    </th>
  );
  const td = (k: keyof typeof bests, v: number | null | undefined, f: (x: number) => string) => (
    <td className={v != null && bests[k] != null && v === bests[k] ? "best" : ""}>{v == null ? "–" : f(v)}</td>
  );

  const done = run.engines.filter((e) => e.metrics?.attempts_ok);
  const latencyTip = (e: EngineRun) => {
    const s = lat(e, "e2e_ms");
    return (
      <div>
        <b>{e.label}</b><br />
        E2E p50 {ms(s?.p50)} · p90 {ms(s?.p90)}<br />
        upload p50 {ms(lat(e, "upload_ms")?.p50)} · n={s?.n ?? 0}
      </div>
    );
  };

  return (
    <div>
      <div className="card">
        <div className="row" style={{ justifyContent: "space-between" }}>
          <div>
            <b>{run.audio.name}</b>{" "}
            <span className="muted small">
              {run.audio.duration_ms ? ms(run.audio.duration_ms) : "duration ?"} · {bytes(run.audio.size)} · {when(run.created_at)} · run <code>{run.id}</code>
            </span>
          </div>
          <div className="row">
            <StatusIcon status={run.status} />
            <span className="badge">{run.repeats}× repeat</span>
            <span className="badge">{run.concurrency}</span>
            {!running && <a className="btn small" href={api.exportUrl(run.id)}>Export CSV</a>}
          </div>
        </div>
        {!hasRef && !running && (
          <p className="small muted">No reference text, so only latency is reported. Add a reference below and click Re-score to compute accuracy.</p>
        )}
        <div className="table-wrap" style={{ marginTop: 10 }}>
          <table className="metrics">
            <thead>
              <tr>
                {th("label", "Engine")}
                <th>Status</th>
                {hasRef && th("err", metricName, "Primary error rate (auto: WER for spaced languages, CER for CJK, MER for mixed)")}
                {hasRef && <th title="substitutions / deletions / insertions">S / D / I</th>}
                {showCer && th("cer", "CER", "Character error rate on all non-space characters")}
                {th("e2e", isRepeat ? "E2E p50" : "E2E", "Request start → full response received, incl. upload")}
                {isRepeat && th("e2e90", "E2E p90")}
                {th("upload", "Upload", "Request body handed to the network")}
                {th("first", "First token", "First streamed text delta (stream=true engines only)")}
                {th("rtf", "RTF", "(E2E − upload) / audio duration")}
                <th>Locale</th>
                <DiarHeads run={run} />
              </tr>
            </thead>
            <tbody>
              {rows.map((e) => {
                const a = acc(e);
                const ok = e.attempts.filter((x) => x.status === "done").length;
                return (
                  <tr key={e.key}>
                    <td>{e.label}</td>
                    <td>
                      <StatusIcon status={e.status} text={e.status === "running" ? `Running ${ok}/${e.attempts.length}` : undefined} />
                    </td>
                    {hasRef && td("err", a?.error_rate, (v) => pct(v))}
                    {hasRef && <td>{a ? `${a.subs} / ${a.dels} / ${a.ins}` : "–"}</td>}
                    {showCer && td("cer", a?.cer, (v) => pct(v))}
                    {td("e2e", lat(e, "e2e_ms")?.p50, ms)}
                    {isRepeat && td("e2e90", lat(e, "e2e_ms")?.p90, ms)}
                    {td("upload", lat(e, "upload_ms")?.p50, ms)}
                    {td("first", lat(e, "first_token_ms")?.p50, ms)}
                    {td("rtf", e.metrics?.rtf?.p50, (v) => num(v))}
                    <td>{e.metrics?.detected_locales?.join(", ") || "–"}</td>
                    <DiarCells run={run} engine={e} />
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
        <p className="small muted" style={{ marginBottom: 0 }}>★ best in column. Latency is measured on the backend's monotonic clock; network distance to each resource's region is included.</p>
      </div>

      {done.length > 0 && (
        <div className="charts" style={{ marginBottom: 16 }}>
          {hasRef && (
            <ChartCard title={`${metricName} by engine`} sub="Lower is better">
              <HBarChart
                format={(v) => pct(v, v < 0.1 ? 1 : 0)}
                data={done.map((e) => ({
                  label: e.label,
                  value: acc(e)?.error_rate ?? null,
                  tooltip: (
                    <div><b>{e.label}</b><br />{metricName} {pct(acc(e)?.error_rate)} · CER {pct(acc(e)?.cer)}<br />
                      S {acc(e)?.subs} · D {acc(e)?.dels} · I {acc(e)?.ins} of {acc(e)?.ref_tokens} ref tokens</div>
                  ),
                }))}
              />
            </ChartCard>
          )}
          <ChartCard title="End-to-end latency" sub={isRepeat ? "Bar = p50, whisker = p90" : "Single attempt per engine"}>
            <HBarChart
              format={ms}
              data={done.map((e) => ({
                label: e.label,
                value: lat(e, "e2e_ms")?.p50 ?? null,
                whisker: isRepeat ? lat(e, "e2e_ms")?.p90 ?? null : null,
                tooltip: latencyTip(e),
              }))}
            />
          </ChartCard>
          {hasRef && (
            <ChartCard title={`${metricName} vs latency`} sub="Bottom-left is best (accurate and fast)">
              <Scatter
                xLabel="E2E p50"
                yLabel={metricName}
                fx={ms}
                fy={(v) => pct(v, v > 0 && v < 0.1 ? 1 : 0)}
                data={done
                  .filter((e) => acc(e)?.error_rate != null && lat(e, "e2e_ms"))
                  .map((e) => ({
                    label: e.label,
                    x: lat(e, "e2e_ms")!.p50,
                    y: acc(e)!.error_rate!,
                    tooltip: <div><b>{e.label}</b><br />{metricName} {pct(acc(e)?.error_rate)} · E2E {ms(lat(e, "e2e_ms")?.p50)}</div>,
                  }))}
              />
            </ChartCard>
          )}
          {hasRef && (
            <ChartCard title="Error breakdown" sub="Token counts after normalization">
              <HStackChart
                series={[
                  { name: "Substitutions", color: "var(--series-1)" },
                  { name: "Deletions", color: "var(--series-2)" },
                  { name: "Insertions", color: "var(--series-3)" },
                ]}
                data={done.filter((e) => acc(e)).map((e) => ({
                  label: e.label,
                  parts: [acc(e)!.subs, acc(e)!.dels, acc(e)!.ins],
                  tooltip: <div><b>{e.label}</b><br />S {acc(e)!.subs} · D {acc(e)!.dels} · I {acc(e)!.ins}</div>,
                }))}
              />
            </ChartCard>
          )}
        </div>
      )}

      <TranscriptsCard run={run} />
      {!running && <RescoreCard run={run} onUpdate={onUpdate} />}
    </div>
  );
}
