import { useRef, useState, type ReactNode } from "react";

/* Shared chart primitives — hand-rolled SVG so mark specs stay exact:
   thin bars, 4px rounded data-end anchored to the baseline, recessive grid,
   hover tooltip on every mark with a hit target larger than the mark. */

function niceMax(v: number): number {
  if (v <= 0) return 1;
  const p = Math.pow(10, Math.floor(Math.log10(v)));
  for (const m of [1, 2, 2.5, 5, 10]) if (m * p >= v) return m * p;
  return 10 * p;
}

function ticks(max: number, n = 4): number[] {
  return Array.from({ length: n + 1 }, (_, i) => (max * i) / n);
}

/** Bar with only the data-end (right) corners rounded; the baseline end stays square. */
function barPath(x0: number, y: number, w: number, h: number, r = 4): string {
  if (w <= 0) return "";
  const rr = Math.min(r, w, h / 2);
  return `M${x0},${y} H${x0 + w - rr} Q${x0 + w},${y} ${x0 + w},${y + rr} V${y + h - rr} Q${x0 + w},${y + h} ${x0 + w - rr},${y + h} H${x0} Z`;
}

interface TipState { x: number; y: number; content: ReactNode }

function useTip() {
  const ref = useRef<HTMLDivElement>(null);
  const [tip, setTip] = useState<TipState | null>(null);
  const show = (e: React.MouseEvent, content: ReactNode) => {
    const box = ref.current?.getBoundingClientRect();
    if (!box) return;
    setTip({ x: e.clientX - box.left + 12, y: e.clientY - box.top + 12, content });
  };
  const el = tip ? (
    <div className="tooltip" style={{ left: tip.x, top: tip.y }}>{tip.content}</div>
  ) : null;
  return { ref, show, hide: () => setTip(null), el };
}

export function ChartCard(props: { title: string; sub?: string; children: ReactNode; legend?: ReactNode }) {
  return (
    <div className="chart-card">
      <div className="ctitle">{props.title}</div>
      {props.sub && <div className="csub">{props.sub}</div>}
      {props.legend}
      {props.children}
    </div>
  );
}

/* ------------------------------------------------------------------ horizontal bars */
export interface BarDatum {
  label: string;
  value: number | null;
  whisker?: number | null; // e.g. p90 drawn as a thin line beyond the bar
  tooltip: ReactNode;
}

export function HBarChart(props: { data: BarDatum[]; format: (v: number) => string; width?: number; emptyText?: string }) {
  const { ref, show, hide, el } = useTip();
  const W = props.width ?? 440;
  const labelW = 150;
  const rowH = 26;
  const barH = 12;
  const padR = 64;
  const plotW = W - labelW - padR;
  const vals = props.data.flatMap((d) => [d.value ?? 0, d.whisker ?? 0]);
  const max = niceMax(Math.max(0, ...vals));
  const H = props.data.length * rowH + 24;
  const x = (v: number) => labelW + (v / max) * plotW;
  if (!props.data.some((d) => d.value != null)) {
    return <div className="muted small">{props.emptyText ?? "No data"}</div>;
  }
  return (
    <div ref={ref} style={{ position: "relative" }}>
      <svg width="100%" viewBox={`0 0 ${W} ${H}`} role="img">
        <g className="grid">
          {ticks(max).map((t) => (
            <g key={t}>
              <line x1={x(t)} x2={x(t)} y1={0} y2={H - 20} />
              <text x={x(t)} y={H - 6} textAnchor="middle">{props.format(t)}</text>
            </g>
          ))}
        </g>
        {props.data.map((d, i) => {
          const y = i * rowH + (rowH - barH) / 2;
          return (
            <g key={d.label + i} onMouseMove={(e) => show(e, d.tooltip)} onMouseLeave={hide}>
              <rect x={0} y={i * rowH} width={W} height={rowH} fill="transparent" />
              <text x={labelW - 8} y={y + barH / 2 + 4} textAnchor="end">
                {d.label.length > 23 ? d.label.slice(0, 22) + "…" : d.label}
              </text>
              {d.value != null && (
                <>
                  <path d={barPath(labelW, y, x(d.value) - labelW, barH)} fill="var(--series-1)" />
                  {d.whisker != null && d.whisker > d.value && (
                    <>
                      <line x1={x(d.value)} x2={x(d.whisker)} y1={y + barH / 2} y2={y + barH / 2}
                        stroke="var(--text-secondary)" strokeWidth={1.5} />
                      <line x1={x(d.whisker)} x2={x(d.whisker)} y1={y + 2} y2={y + barH - 2}
                        stroke="var(--text-secondary)" strokeWidth={1.5} />
                    </>
                  )}
                  <text className="value" x={x(Math.max(d.value, d.whisker ?? 0)) + 6} y={y + barH / 2 + 4}>
                    {props.format(d.value)}
                  </text>
                </>
              )}
              {d.value == null && (
                <text x={labelW + 4} y={y + barH / 2 + 4} className="muted">n/a</text>
              )}
            </g>
          );
        })}
      </svg>
      {el}
    </div>
  );
}

/* ------------------------------------------------------------------ stacked S/D/I */
export interface StackDatum { label: string; parts: number[]; tooltip: ReactNode }

export function HStackChart(props: { data: StackDatum[]; series: { name: string; color: string }[]; width?: number }) {
  const { ref, show, hide, el } = useTip();
  const W = props.width ?? 440;
  const labelW = 150, rowH = 26, barH = 12, padR = 40;
  const plotW = W - labelW - padR;
  const max = niceMax(Math.max(1, ...props.data.map((d) => d.parts.reduce((a, b) => a + b, 0))));
  const H = props.data.length * rowH + 24;
  const x = (v: number) => (v / max) * plotW;
  return (
    <div ref={ref} style={{ position: "relative" }}>
      <div className="legend">
        {props.series.map((s) => (
          <span key={s.name}><span className="sw" style={{ background: s.color }} />{s.name}</span>
        ))}
      </div>
      <svg width="100%" viewBox={`0 0 ${W} ${H}`} role="img">
        <g className="grid">
          {/* counts: keep ticks integral */}
          {ticks(max, max <= 5 ? max : max % 4 === 0 ? 4 : 5).map((t) => (
            <g key={t}>
              <line x1={labelW + x(t)} x2={labelW + x(t)} y1={0} y2={H - 20} />
              <text x={labelW + x(t)} y={H - 6} textAnchor="middle">{Math.round(t)}</text>
            </g>
          ))}
        </g>
        {props.data.map((d, i) => {
          const y = i * rowH + (rowH - barH) / 2;
          let acc = 0;
          const total = d.parts.reduce((a, b) => a + b, 0);
          const nonZero = d.parts.map((p, k) => (p > 0 ? k : -1)).filter((k) => k >= 0);
          const lastK = nonZero[nonZero.length - 1];
          return (
            <g key={d.label + i} onMouseMove={(e) => show(e, d.tooltip)} onMouseLeave={hide}>
              <rect x={0} y={i * rowH} width={W} height={rowH} fill="transparent" />
              <text x={labelW - 8} y={y + barH / 2 + 4} textAnchor="end">
                {d.label.length > 23 ? d.label.slice(0, 22) + "…" : d.label}
              </text>
              {d.parts.map((p, k) => {
                if (p <= 0) return null;
                const x0 = labelW + x(acc);
                acc += p;
                // 2px surface gap between adjacent segments; only the outermost segment gets the rounded end
                const w = Math.max(0, x(p) - (k === lastK ? 0 : 2));
                return k === lastK ? (
                  <path key={k} d={barPath(x0, y, w, barH)} fill={props.series[k].color} />
                ) : (
                  <rect key={k} x={x0} y={y} width={w} height={barH} fill={props.series[k].color} />
                );
              })}
              <text className="value" x={labelW + x(total) + 6} y={y + barH / 2 + 4}>{total}</text>
            </g>
          );
        })}
      </svg>
      {el}
    </div>
  );
}

/* ------------------------------------------------------------------ scatter */
export interface PointDatum { label: string; x: number; y: number; tooltip: ReactNode }

export function Scatter(props: {
  data: PointDatum[];
  xLabel: string;
  yLabel: string;
  fx: (v: number) => string;
  fy: (v: number) => string;
  width?: number;
}) {
  const { ref, show, hide, el } = useTip();
  const W = props.width ?? 440, H = 260;
  const m = { l: 50, r: 110, t: 16, b: 40 };
  const xMax = niceMax(Math.max(1e-9, ...props.data.map((d) => d.x)));
  const yMax = niceMax(Math.max(1e-9, ...props.data.map((d) => d.y)));
  const sx = (v: number) => m.l + (v / xMax) * (W - m.l - m.r);
  const sy = (v: number) => H - m.b - (v / yMax) * (H - m.t - m.b);
  if (!props.data.length) return <div className="muted small">Needs reference text and at least one successful engine.</div>;
  return (
    <div ref={ref} style={{ position: "relative" }}>
      <svg width="100%" viewBox={`0 0 ${W} ${H}`} role="img">
        <g className="grid">
          {ticks(xMax).map((t) => (
            <g key={"x" + t}>
              <line x1={sx(t)} x2={sx(t)} y1={m.t} y2={H - m.b} />
              <text x={sx(t)} y={H - m.b + 16} textAnchor="middle">{props.fx(t)}</text>
            </g>
          ))}
          {ticks(yMax).map((t) => (
            <g key={"y" + t}>
              <line x1={m.l} x2={W - m.r} y1={sy(t)} y2={sy(t)} />
              <text x={m.l - 6} y={sy(t) + 4} textAnchor="end">{props.fy(t)}</text>
            </g>
          ))}
        </g>
        <text x={(m.l + W - m.r) / 2} y={H - 4} textAnchor="middle">{props.xLabel}</text>
        <text x={14} y={(m.t + H - m.b) / 2} textAnchor="middle" transform={`rotate(-90 14 ${(m.t + H - m.b) / 2})`}>{props.yLabel}</text>
        {props.data.map((d, i) => (
          <g key={d.label + i} onMouseMove={(e) => show(e, d.tooltip)} onMouseLeave={hide}>
            <circle cx={sx(d.x)} cy={sy(d.y)} r={14} fill="transparent" />
            <circle cx={sx(d.x)} cy={sy(d.y)} r={5} fill="var(--series-1)" stroke="var(--surface-1)" strokeWidth={2} />
            {/* label sits up-right of the dot so points on the baseline don't collide with the axis */}
            <text x={sx(d.x) + 8} y={sy(d.y) - 8}>{d.label.length > 22 ? d.label.slice(0, 21) + "…" : d.label}</text>
          </g>
        ))}
      </svg>
      {el}
    </div>
  );
}
