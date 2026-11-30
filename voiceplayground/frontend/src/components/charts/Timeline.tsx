import { useEffect, useRef, useState, type ReactNode } from "react";
import { ms } from "../../format";
import type { RealtimeSession, RtEvent } from "../../types";

export interface Lane {
  key: string;
  label: string;
  events: RtEvent[];
  /** [arrival ms, duration ms] of each synthesized chunk; when given, speech bars show simulated playback */
  audioChunks?: [number, number][];
}

/** Playback windows of synthesized audio: each chunk plays once it has arrived and the previous one ended. */
function playbackSpans(chunks: [number, number][]): [number, number][] {
  const spans: [number, number][] = [];
  let cursor = -Infinity;
  for (const [t, d] of [...chunks].sort((a, b) => a[0] - b[0])) {
    const start = Math.max(cursor, t);
    const last = spans[spans.length - 1];
    if (last && start <= last[1] + 1) last[1] = start + d;
    else spans.push([start, start + d]);
    cursor = start + d;
  }
  return spans;
}

/** Maps an audio position to stream wall time. Uses recorded send times when available (finished
    runs); live, it estimates p / speed plus any pauses that started before that point. */
export function audioToWall(
  session: Pick<RealtimeSession, "send_times" | "options" | "audio_ms">,
  p: number,
  pauses: [number, number | null][] = [],
  nowMs: number | null = null,
): number {
  const st = session.send_times;
  const chunk = session.options.chunk_ms;
  if (st && st.length) {
    const idx = Math.max(0, Math.ceil(Math.min(p, session.audio_ms) / chunk) - 1);
    if (idx < st.length) return st[idx];
  }
  let w = p / (session.options.speed || 1);
  for (const [a, b] of pauses) {
    if (w >= a) w += (b ?? nowMs ?? a) - a;
  }
  return w;
}

/** to - from, minus paused time in between (mirrors backend metrics.realtime_score.elapsed). */
export function elapsedExcludingPauses(from: number, to: number, pauses: [number, number | null][] = []): number {
  let paused = 0;
  for (const [a, b] of pauses) paused += Math.max(0, Math.min(b ?? to, to) - Math.max(a, from));
  return to - from - paused;
}

function niceStep(span: number): number {
  const raw = span / 8;
  const p = Math.pow(10, Math.floor(Math.log10(raw)));
  for (const m of [1, 2, 2.5, 5, 10]) if (m * p >= raw) return m * p;
  return 10 * p;
}

/** Event timeline on the stream clock: audio speech (VAD) + commits on top, one lane per engine.
    Partial = thin tick, final = dot (hover for text and finalization latency). */
export function Timeline(props: {
  session: Pick<RealtimeSession, "send_times" | "options" | "audio_ms" | "vad_segments" | "commits">;
  lanes: Lane[];
  nowMs?: number | null;
  showCommits: boolean;
  /** [start, end] wall-time spans when streaming was paused (end null = still paused) */
  pauses?: [number, number | null][];
}) {
  const { session, lanes } = props;
  const wrap = useRef<HTMLDivElement>(null);
  const [tip, setTip] = useState<{ x: number; y: number; c: ReactNode } | null>(null);
  // render at the container's real pixel width so text stays 11px at any card width
  const [W, setW] = useState(900);
  useEffect(() => {
    const el = wrap.current;
    if (!el) return;
    const ro = new ResizeObserver(([e]) => setW(Math.max(480, Math.round(e.contentRect.width))));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  const labelW = 170, rowH = 30, top = 8, axisH = 24, padR = 16;
  const lastEvent = Math.max(0, ...lanes.flatMap((l) => l.events.map((e) => e.t_ms)));
  const audioWall = audioToWall(session, session.audio_ms, props.pauses ?? [], props.nowMs ?? null);
  const domain = Math.max(audioWall, lastEvent, props.nowMs ?? 0, 1000) * 1.03;
  const x = (t: number) => labelW + (Math.max(0, t) / domain) * (W - labelW - padR);
  const rows = lanes.length + 1;
  const H = top + rows * rowH + axisH;
  const step = niceStep(domain);
  const ticks: number[] = [];
  for (let t = 0; t <= domain; t += step) ticks.push(t);

  const show = (e: React.MouseEvent, c: ReactNode) => {
    const b = wrap.current?.getBoundingClientRect();
    if (b) setTip({ x: e.clientX - b.left + 12, y: e.clientY - b.top + 12, c });
  };
  const hide = () => setTip(null);
  const rowY = (i: number) => top + i * rowH;
  const wall = (p: number) => audioToWall(session, p, props.pauses ?? [], props.nowMs ?? null);

  return (
    <div ref={wrap} className="timeline" style={{ position: "relative" }}>
      <svg width={W} height={H} viewBox={`0 0 ${W} ${H}`} role="img" aria-label="Realtime event timeline">
        <g className="grid">
          {ticks.map((t) => (
            <g key={t}>
              <line x1={x(t)} x2={x(t)} y1={top} y2={H - axisH} />
              <text x={x(t)} y={H - 8} textAnchor="middle">{ms(t)}</text>
            </g>
          ))}
        </g>
        {(props.pauses ?? []).map(([a, b], i) => {
          const end = b ?? props.nowMs ?? a;
          return (
            <g key={"p" + i} onMouseMove={(e) => show(e, <div><b>Paused</b><br />{ms(a)} – {b == null ? "now" : ms(b)} ({ms(end - a)})</div>)} onMouseLeave={hide}>
              <rect x={x(a)} y={top} width={Math.max(2, x(end) - x(a))} height={H - axisH - top}
                fill="var(--text-muted)" opacity={0.12} />
              <text x={x(a) + 4} y={top + 10} style={{ fontSize: 10 }}>paused</text>
            </g>
          );
        })}
        {/* audio lane */}
        <text x={labelW - 8} y={rowY(0) + rowH / 2 + 4} textAnchor="end">Audio speech (VAD)</text>
        {session.vad_segments.map(([a, b], i) => {
          const xa = x(wall(a)), xb = x(wall(b));
          return (
            <g key={"v" + i} onMouseMove={(e) => show(e, <div><b>Speech segment {i + 1}</b><br />audio {ms(a)} – {ms(b)}</div>)} onMouseLeave={hide}>
              <rect x={xa} y={rowY(0) + 9} width={Math.max(2, xb - xa)} height={12} rx={2} fill="var(--text-muted)" opacity={0.35} />
            </g>
          );
        })}
        {props.showCommits && session.commits.map(([at, end], i) => (
          <g key={"c" + i} onMouseMove={(e) => show(e, <div><b>Commit {i + 1}</b><br />sent at audio {ms(at)} · covers speech to {ms(end)}</div>)} onMouseLeave={hide}>
            <rect x={x(wall(at)) - 4} y={rowY(0) + 2} width={8} height={rowH - 4} fill="transparent" />
            <line x1={x(wall(at))} x2={x(wall(at))} y1={rowY(0) + 4} y2={rowY(0) + rowH - 4}
              stroke="var(--text-secondary)" strokeWidth={1.5} strokeDasharray="2 2" />
          </g>
        ))}
        {/* engine lanes */}
        {lanes.map((lane, li) => {
          const y = rowY(li + 1);
          const cy = y + rowH / 2;
          return (
            <g key={lane.key}>
              <line x1={labelW} x2={W - padR} y1={cy} y2={cy} stroke="var(--grid)" />
              <text x={labelW - 8} y={cy + 4} textAnchor="end">{lane.label.length > 26 ? lane.label.slice(0, 25) + "…" : lane.label}</text>
              {lane.audioChunks && playbackSpans(lane.audioChunks).map(([a, b], i) => (
                <g key={"pb" + i} onMouseMove={(e) => show(e, <div><b>translated speech playing</b><br />{ms(a)} – {ms(b)} ({ms(b - a)})</div>)} onMouseLeave={hide}>
                  <rect x={x(a)} y={cy + 7} width={Math.max(3, x(b) - x(a))} height={5} rx={2} fill="var(--series-3)" />
                  <rect x={x(a)} y={cy + 4} width={Math.max(6, x(b) - x(a))} height={11} fill="transparent" />
                </g>
              ))}
              {lane.events.map((ev, i) => {
                if (ev.kind === "partial") {
                  return (
                    <g key={i} onMouseMove={(e) => show(e, <div><b>partial</b> @ {ms(ev.t_ms)}<br />{ev.text.slice(-80) || "(empty)"}</div>)} onMouseLeave={hide}>
                      <rect x={x(ev.t_ms) - 3} y={cy - 9} width={6} height={18} fill="transparent" />
                      <line x1={x(ev.t_ms)} x2={x(ev.t_ms)} y1={cy - 6} y2={cy + 6} stroke="var(--series-1)" strokeWidth={1} opacity={0.55} />
                    </g>
                  );
                }
                if (ev.kind === "final") {
                  const lat = ev.seg_end_ms != null ? elapsedExcludingPauses(wall(ev.seg_end_ms), ev.t_ms, props.pauses) : null;
                  return (
                    <g key={i} onMouseMove={(e) => show(e, (
                      <div style={{ whiteSpace: "normal", maxWidth: 360 }}>
                        <b>final</b> @ {ms(ev.t_ms)}{lat != null && <> · {ms(lat)} after speech end</>}<br />{ev.text}
                      </div>))} onMouseLeave={hide}>
                      <circle cx={x(ev.t_ms)} cy={cy} r={11} fill="transparent" />
                      <circle cx={x(ev.t_ms)} cy={cy} r={5} fill="var(--series-1)" stroke="var(--surface-1)" strokeWidth={2} />
                    </g>
                  );
                }
                if (ev.kind === "tgt_final") {
                  const xc = x(ev.t_ms);
                  return (
                    <g key={i} onMouseMove={(e) => show(e, <div style={{ whiteSpace: "normal", maxWidth: 360 }}><b>translation</b> @ {ms(ev.t_ms)}<br />{ev.text}</div>)} onMouseLeave={hide}>
                      <rect x={xc - 10} y={cy - 10} width={20} height={20} fill="transparent" />
                      <path d={`M${xc},${cy - 6} L${xc + 6},${cy} L${xc},${cy + 6} L${xc - 6},${cy} Z`} fill="var(--series-2)" stroke="var(--surface-1)" strokeWidth={2} />
                    </g>
                  );
                }
                if (ev.kind === "audio_start" && !lane.audioChunks) {
                  const end = lane.events.find((x) => x.kind === "audio_end" && x.seg === ev.seg);
                  const dur = end?.audio_ms ?? 0;
                  return (
                    <g key={i} onMouseMove={(e) => show(e, <div><b>translated speech</b> seg {(ev.seg ?? 0) + 1}<br />first audio @ {ms(ev.t_ms)} · {ms(dur)} long</div>)} onMouseLeave={hide}>
                      <rect x={x(ev.t_ms)} y={cy + 7} width={Math.max(3, x(ev.t_ms + dur) - x(ev.t_ms))} height={5} rx={2} fill="var(--series-3)" />
                      <rect x={x(ev.t_ms)} y={cy + 4} width={Math.max(6, x(ev.t_ms + dur) - x(ev.t_ms))} height={11} fill="transparent" />
                    </g>
                  );
                }
                if (ev.kind === "error") {
                  return (
                    <g key={i} onMouseMove={(e) => show(e, <div style={{ whiteSpace: "normal", maxWidth: 360 }}><b>error</b> @ {ms(ev.t_ms)}<br />{ev.text}</div>)} onMouseLeave={hide}>
                      <circle cx={x(ev.t_ms)} cy={cy} r={11} fill="transparent" />
                      <circle cx={x(ev.t_ms)} cy={cy} r={6} fill="var(--status-critical)" />
                      <text x={x(ev.t_ms)} y={cy + 4} textAnchor="middle" style={{ fill: "#fff", fontWeight: 700 }}>!</text>
                    </g>
                  );
                }
                return null;
              })}
            </g>
          );
        })}
        {props.nowMs != null && (
          <line x1={x(props.nowMs)} x2={x(props.nowMs)} y1={top} y2={H - axisH} stroke="var(--text-primary)" strokeWidth={1} />
        )}
      </svg>
      <div className="legend" style={{ marginTop: 4 }}>
        <span><span className="sw" style={{ background: "var(--text-muted)", opacity: 0.35 }} />speech (VAD)</span>
        {props.showCommits && <span>┆ commit (Realtime API engines)</span>}
        <span>│ partial</span>
        <span>● final</span>
        {lanes.some((l) => l.events.some((e) => e.kind === "tgt_final")) && (
          <>
            <span><span className="sw" style={{ background: "var(--series-2)", transform: "rotate(45deg)" }} />translation</span>
            <span><span className="sw" style={{ background: "var(--series-3)", height: 5 }} />translated speech (playback)</span>
          </>
        )}
        {(props.pauses ?? []).length > 0 && <span><span className="sw" style={{ background: "var(--text-muted)", opacity: 0.25 }} />paused</span>}
        <span><span className="sw" style={{ background: "var(--status-critical)", borderRadius: "50%" }} />! error</span>
      </div>
      {tip && <div className="tooltip" style={{ left: tip.x, top: tip.y }}>{tip.c}</div>}
    </div>
  );
}
