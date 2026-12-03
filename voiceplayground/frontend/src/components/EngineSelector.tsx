import { useEffect, useState } from "react";
import type { EngineInfo, ParamSpec } from "../types";

export interface Selection {
  uid: string;
  engine_id: string;
  alias: string;
  params: Record<string, unknown>;
  lang?: string; // spoken-language choice last applied to params (see language.ts)
}

let counter = 0;
export const newSelection = (e: EngineInfo, alias = ""): Selection => ({
  uid: `s${++counter}`,
  engine_id: e.id,
  alias,
  params: structuredClone(e.defaults),
});

/** Params driven by the page-level "Spoken language" control. */
export const LANGUAGE_PARAMS = new Set(["language_mode", "locale", "locales", "candidate_locales", "language"]);

function groupOf(e: EngineInfo): string {
  if (e.mock) return "Mock (local, no Azure calls)";
  if (e.type.startsWith("fast_")) return "Azure Speech · fast transcription";
  if (e.type === "aoai_audio") return "Azure OpenAI · /audio/transcriptions";
  if (e.type === "speech_sdk") return "Azure Speech SDK · streaming";
  if (e.type === "realtime_ws") return "Realtime API (WebSocket) · shared VAD commits";
  if (e.type === "live_interpreter") return "End-to-end · Live Interpreter";
  if (e.type === "cascade") return "Cascade · ASR → text translation → TTS";
  return "Other";
}

const same = (a: unknown, b: unknown) => JSON.stringify(a ?? null) === JSON.stringify(b ?? null);

/** Engines that can label speakers expose a boolean `diarization` param. */
export const supportsDiarization = (e: EngineInfo) => e.params.some((p) => p.name === "diarization");

/** Short "what's customized" text for a collapsed row (language and diarization: shown as controls). */
function summarize(e: EngineInfo, s: Selection): string {
  return e.params
    .filter((p) => !LANGUAGE_PARAMS.has(p.name) && p.name !== "diarization" && !same(s.params[p.name], e.defaults[p.name]))
    .map((p) => `${p.name.replace(/_/g, " ")}=${Array.isArray(s.params[p.name]) ? (s.params[p.name] as unknown[]).length + " items" : String(s.params[p.name])}`)
    .join(" · ");
}

function ParamInput({ spec, value, onChange }: { spec: ParamSpec; value: unknown; onChange: (v: unknown) => void }) {
  const label = spec.name.replace(/_/g, " ");
  if (spec.type === "bool")
    return (
      <label className="check small" title={spec.help}>
        <input type="checkbox" checked={Boolean(value)} onChange={(e) => onChange(e.target.checked)} />
        {label}
      </label>
    );
  if (spec.type === "enum")
    return (
      <label className="field" title={spec.help}>
        {label}
        <select value={String(value ?? "")} onChange={(e) => onChange(e.target.value)}>
          {(spec.options ?? []).map((o) => <option key={String(o)} value={String(o)}>{String(o)}</option>)}
        </select>
      </label>
    );
  if (spec.type === "int")
    return (
      <label className="field" title={spec.help}>
        {label}
        <input type="number" value={Number(value ?? 0)} onChange={(e) => onChange(Number(e.target.value))} />
      </label>
    );
  if (spec.type === "list")
    return (
      <label className="field full" title={spec.help}>
        {label} <span className="muted">{spec.help}</span>
        <textarea
          style={{ minHeight: 40 }}
          value={((value as string[]) ?? []).join("\n")}
          onChange={(e) => onChange(e.target.value.split("\n").map((s) => s.trim()).filter(Boolean))}
        />
      </label>
    );
  return (
    <label className="field full" title={spec.help}>
      {label} {spec.help && <span className="muted">{spec.help}</span>}
      <input type="text" value={String(value ?? "")} onChange={(e) => onChange(e.target.value)} />
    </label>
  );
}

export function EngineSelector(props: {
  engines: EngineInfo[];
  selections: Selection[];
  onChange: (s: Selection[]) => void;
}) {
  const { engines, selections, onChange } = props;
  const [drawer, setDrawer] = useState<string | null>(null); // engine id being customized
  const groups = new Map<string, EngineInfo[]>();
  for (const e of engines) {
    const g = groupOf(e);
    groups.set(g, [...(groups.get(g) ?? []), e]);
  }
  const toggle = (e: EngineInfo) => {
    const has = selections.some((s) => s.engine_id === e.id);
    onChange(has ? selections.filter((s) => s.engine_id !== e.id) : [...selections, newSelection(e)]);
  };
  const available = engines.filter((e) => !e.problems.length);
  const open = engines.find((e) => e.id === drawer) ?? null;
  const byId = new Map(engines.map((e) => [e.id, e]));
  const diarSel = selections.filter((s) => { const e = byId.get(s.engine_id); return e && supportsDiarization(e); });
  const allDiar = diarSel.length > 0 && diarSel.every((s) => Boolean(s.params.diarization));
  const setDiar = (pred: (s: Selection) => boolean, on: boolean) =>
    onChange(selections.map((s) => (pred(s) ? { ...s, params: { ...s.params, diarization: on } } : s)));
  const toggleRowDiar = (e: EngineInfo, mine: Selection[]) => {
    if (!mine.length) {
      const s = newSelection(e);
      onChange([...selections, { ...s, params: { ...s.params, diarization: true } }]);
      return;
    }
    const on = !mine.every((s) => Boolean(s.params.diarization));
    setDiar((s) => s.engine_id === e.id, on);
  };

  return (
    <div>
      <div className="row small" style={{ marginBottom: 6 }}>
        <button className="btn link" onClick={() => onChange([
          ...selections,
          ...available.filter((e) => !e.mock && !selections.some((s) => s.engine_id === e.id)).map((e) => newSelection(e)),
        ])}>Select all configured</button>
        <span className="muted">·</span>
        <button className="btn link" onClick={() => onChange([])}>Clear</button>
        {engines.some(supportsDiarization) && (
          <label className="diar-all" title="Turn speaker diarization on or off for every selected engine that supports it">
            <input type="checkbox" checked={allDiar} disabled={!diarSel.length}
              onChange={(ev) => setDiar((s) => diarSel.includes(s), ev.target.checked)} />
            Speaker diarization
            <span className="muted">{diarSel.length ? ` (${diarSel.length} selected support it)` : " (select an engine with a Speakers tag)"}</span>
          </label>
        )}
      </div>
      {[...groups.entries()].map(([g, list]) => (
        <div className="engine-group" key={g}>
          <div className="title">{g}</div>
          {list.map((e) => {
            const mine = selections.filter((s) => s.engine_id === e.id);
            const disabled = e.problems.length > 0;
            const custom = mine.map((s) => summarize(e, s)).filter(Boolean);
            return (
              <div className={`engine ${mine.length ? "selected" : ""} ${disabled ? "disabled" : ""}`} key={e.id}>
                <div className="head">
                  <input type="checkbox" disabled={disabled} checked={mine.length > 0} onChange={() => toggle(e)} aria-label={`select ${e.label}`} />
                  <span className="name" title={e.description}>
                    {e.label}
                    {(mine.length > 1 || custom.length > 0) && (
                      <span className="summary">
                        {mine.length > 1 && `${mine.length} variants`}
                        {mine.length > 1 && custom.length > 0 && " · "}
                        {custom.join(" | ")}
                      </span>
                    )}
                    {disabled && (
                      <span className="summary unavailable" title={e.problems.join("\n")}>
                        Unavailable: {e.problems[0].replace(/^(resource|engine) '[^']+': /, "")}
                      </span>
                    )}
                  </span>
                  {supportsDiarization(e) && (() => {
                    const on = mine.length > 0 && mine.every((s) => Boolean(s.params.diarization));
                    return (
                      <button type="button" className={`pill diar ${on ? "on" : ""}`} disabled={disabled}
                        aria-pressed={on}
                        title={on ? "Speaker diarization is on: click to turn off" : "This engine can label speakers: click to turn diarization on"}
                        onClick={() => toggleRowDiar(e, mine)}>
                        {on ? "✓ Speakers" : "Speakers"}
                      </button>
                    );
                  })()}
                  {e.region && <span className="badge">{e.region}</span>}
                  <button
                    className="btn icon"
                    disabled={disabled}
                    title="Customize parameters and variants"
                    aria-label={`customize ${e.label}`}
                    onClick={() => {
                      if (!mine.length) onChange([...selections, newSelection(e)]);
                      setDrawer(e.id);
                    }}
                  >⚙ ›</button>
                </div>
              </div>
            );
          })}
        </div>
      ))}
      {open && (
        <EngineDrawer
          engine={open}
          selections={selections}
          onChange={onChange}
          onClose={() => setDrawer(null)}
        />
      )}
    </div>
  );
}

function EngineDrawer(props: {
  engine: EngineInfo;
  selections: Selection[];
  onChange: (s: Selection[]) => void;
  onClose: () => void;
}) {
  const { engine: e, selections, onChange, onClose } = props;
  const mine = selections.filter((s) => s.engine_id === e.id);
  const update = (uid: string, patch: Partial<Selection>) =>
    onChange(selections.map((s) => (s.uid === uid ? { ...s, ...patch } : s)));
  const langParams = e.params.filter((p) => LANGUAGE_PARAMS.has(p.name));
  const otherParams = e.params.filter((p) => !LANGUAGE_PARAMS.has(p.name));

  useEffect(() => {
    const onKey = (ev: KeyboardEvent) => ev.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  return (
    <>
      <div className="drawer-backdrop" onClick={onClose} />
      <aside className="drawer" role="dialog" aria-label={`Customize ${e.label}`}>
        <div className="drawer-head">
          <div>
            <div style={{ fontWeight: 600 }}>{e.label}</div>
            <div className="small muted">{e.description}{e.region && ` · ${e.region}`}{e.deployment && ` · ${e.deployment}`}</div>
          </div>
          <button className="btn" onClick={onClose} aria-label="Close">Done</button>
        </div>
        <div className="drawer-body">
          {mine.length === 0 && <p className="muted small">Not selected. Add a variant to include this engine.</p>}
          {mine.map((s, idx) => (
            <div className="variant" key={s.uid}>
              <div className="vhead">
                <input
                  type="text"
                  placeholder={idx === 0 ? "variant name (optional)" : "variant name"}
                  value={s.alias}
                  onChange={(ev) => update(s.uid, { alias: ev.target.value })}
                  style={{ flex: 1 }}
                />
                <button className="btn small" title="Reset to defaults"
                  onClick={() => update(s.uid, { params: { ...structuredClone(e.defaults), ...Object.fromEntries(
                    langParams.map((p) => [p.name, s.params[p.name]])) } })}>Reset</button>
                <button className="btn small" onClick={() => onChange(selections.filter((x) => x.uid !== s.uid))}>Remove</button>
              </div>
              <div className="params">
                {otherParams.map((p) => (
                  <ParamInput key={p.name} spec={p} value={s.params[p.name]}
                    onChange={(v) => update(s.uid, { params: { ...s.params, [p.name]: v } })} />
                ))}
              </div>
              {langParams.length > 0 && (
                <details style={{ marginTop: 8 }}>
                  <summary className="small muted">
                    Language: {langParams.map((p) => `${p.name.replace(/_/g, " ")}=${String(s.params[p.name] ?? "") || "auto"}`).join(", ")}
                    {" "}(set by “Spoken language” at the top)
                  </summary>
                  <div className="params" style={{ marginTop: 6 }}>
                    {langParams.map((p) => (
                      <ParamInput key={p.name} spec={p} value={s.params[p.name]}
                        onChange={(v) => update(s.uid, { params: { ...s.params, [p.name]: v } })} />
                    ))}
                  </div>
                  <p className="small muted" style={{ margin: "6px 0 0" }}>Overrides here are replaced if you change the Spoken language again.</p>
                </details>
              )}
            </div>
          ))}
          <button className="btn small" onClick={() => onChange([...selections, newSelection(e, `v${mine.length + 1}`)])}>
            + Add variant (same engine, different params)
          </button>
        </div>
      </aside>
    </>
  );
}
