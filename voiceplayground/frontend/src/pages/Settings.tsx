import { useEffect, useState } from "react";
import { api } from "../api";
import { StatusIcon } from "../components/common";
import type { EngineInfo } from "../types";

type Health = Awaited<ReturnType<typeof api.health>>;
type Probe = Awaited<ReturnType<typeof api.probe>>;

export function Settings() {
  const [health, setHealth] = useState<Health | null>(null);
  const [engines, setEngines] = useState<EngineInfo[]>([]);
  const [probe, setProbe] = useState<Probe | null>(null);
  const [probing, setProbing] = useState(false);

  const load = () => {
    api.health().then(setHealth);
    api.engines("batch").then(setEngines);
  };
  useEffect(load, []);

  return (
    <div>
      <div className="card">
        <h2>Configuration</h2>
        {health && (
          <div className="stack small">
            <div>Config file: <code>{health.config}</code></div>
            <div>{health.engines} batch engines loaded{health.mock && " (incl. mock engines; set PLAYGROUND_MOCK=0 in .env to hide)"}</div>
            {health.config_errors.map((e) => <div key={e} className="error-box">{e}</div>)}
          </div>
        )}
        <p className="small muted">
          Copy <code>config/engines.example.yaml</code> to <code>config/engines.yaml</code>, fill in endpoints, and put keys in
          <code>.env</code> (see <code>.env.example</code>). Then click Reload.
        </p>
        <div className="row">
          <button className="btn" onClick={async () => { await api.reloadEngines(); load(); }}>Reload config</button>
          <button className="btn" disabled={probing} onClick={async () => {
            setProbing(true);
            try { setProbe(await api.probe()); } finally { setProbing(false); }
          }}>{probing ? "Testing…" : "Test resource connectivity"}</button>
        </div>
        {probe && (
          <table className="list" style={{ marginTop: 12 }}>
            <thead><tr><th>Resource</th><th>Result</th><th>Details</th></tr></thead>
            <tbody>
              {Object.entries(probe).map(([rid, p]) => (
                <tr key={rid}>
                  <td><code>{rid}</code></td>
                  <td><StatusIcon status={p.ok ? "done" : "error"} text={p.ok ? `OK${p.status ? ` (${p.status})` : ""}` : "Failed"} /></td>
                  <td className="small">{[...p.problems, p.note].filter(Boolean).join("; ")}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      <div className="card">
        <h2>Engines</h2>
        <table className="list">
          <thead><tr><th>Engine</th><th>Type</th><th>Resource</th><th>Status</th></tr></thead>
          <tbody>
            {engines.map((e) => (
              <tr key={e.id}>
                <td>{e.label}<div className="small muted"><code>{e.id}</code>{e.deployment && <> · deployment <code>{e.deployment}</code></>}</div></td>
                <td className="small">{e.description}</td>
                <td className="small">{e.resource ?? "–"}{e.region && ` · ${e.region}`}{e.auth && ` · ${e.auth}`}</td>
                <td className="small">
                  {e.problems.length ? <StatusIcon status="error" text={e.problems.join("; ")} /> : <StatusIcon status="done" text="Ready" />}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
