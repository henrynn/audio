import { useEffect, useRef, useState } from "react";
import { api } from "../api";
import { LANGUAGES, applyLanguageAll, languageForSample } from "../language";
import { AudioPicker } from "../components/AudioPicker";
import { NormalizationForm } from "../components/common";
import { EngineSelector, type Selection } from "../components/EngineSelector";
import { RunView } from "../components/RunView";
import { DEFAULT_NORMALIZATION, type AudioInfo, type EngineInfo, type Normalization, type Run, type Sample } from "../types";

export function BatchArena() {
  const [engines, setEngines] = useState<EngineInfo[]>([]);
  const [samples, setSamples] = useState<Sample[]>([]);
  const [audio, setAudio] = useState<AudioInfo | null>(null);
  const [reference, setReference] = useState("");
  const [selections, setSelectionsRaw] = useState<Selection[]>([]);
  const [language, setLanguage] = useState("");
  // every selection (incl. newly added engines/variants) follows the spoken-language choice
  const setSelections = (s: Selection[]) => setSelectionsRaw(applyLanguageAll(s, engines, language));
  const changeLanguage = (lang: string) => {
    setLanguage(lang);
    setSelectionsRaw((cur) => applyLanguageAll(cur.map((x) => ({ ...x, lang: undefined })), engines, lang));
  };
  const [norm, setNorm] = useState<Normalization>(DEFAULT_NORMALIZATION);
  const [repeats, setRepeats] = useState(1);
  const [concurrency, setConcurrency] = useState<"parallel" | "sequential">("parallel");
  const [run, setRun] = useState<Run | null>(null);
  const [error, setError] = useState<string | null>(null);
  const poll = useRef<number | null>(null);

  useEffect(() => {
    api.engines("batch").then(setEngines).catch((e) => setError(String(e.message)));
    api.samples().then(setSamples).catch(() => undefined);
    return () => { if (poll.current) window.clearTimeout(poll.current); };
  }, []);

  const running = run != null && (run.status === "running" || run.status === "pending");

  async function start() {
    if (!audio) return;
    setError(null);
    try {
      const r = await api.createBatchRun({
        audio_id: audio.id,
        reference,
        engines: selections.map((s) => ({ engine_id: s.engine_id, params: s.params, alias: s.alias.trim() || undefined })),
        normalization: norm,
        repeats,
        concurrency,
      });
      setRun(r);
      const tick = async () => {
        const cur = await api.run(r.id);
        setRun(cur);
        if (cur.status === "running" || cur.status === "pending") poll.current = window.setTimeout(tick, 700);
      };
      poll.current = window.setTimeout(tick, 400);
    } catch (e) {
      setError((e as Error).message);
    }
  }

  const blocker = !audio ? "Choose an audio file" : selections.length === 0 ? "Select at least one engine" : null;

  return (
    <>
      <div className="topbar">
        <b>Batch comparison</b>
        <label className="topbar-field">
          Spoken language
          <select value={language} onChange={(e) => changeLanguage(e.target.value)}>
            {LANGUAGES.map((l) => <option key={l.value} value={l.value}>{l.label}</option>)}
          </select>
        </label>
        <span className="small muted">
          Applies to every selected engine. A fixed locale that doesn't match the audio makes recognizers
          write other languages phonetically.
        </span>
      </div>
    <div className="layout">
      <div>
        <div className="card">
          <h2><span className="step">1</span>Audio</h2>
          <AudioPicker samples={samples} audio={audio} onAudio={(a, ref) => {
              setAudio(a);
              if (ref !== undefined) setReference(ref);
              if (a && "language" in a) changeLanguage(languageForSample(String(a.language), ref ?? ""));
            }} />
          <h3>Reference transcript (optional)</h3>
          <textarea value={reference} onChange={(e) => setReference(e.target.value)}
            placeholder="Ground-truth text. Without it, only latency is measured." />
          <div className="row small" style={{ marginTop: 4 }}>
            <label className="btn small">
              Load .txt
              <input type="file" accept=".txt" hidden onChange={async (e) => {
                const f = e.target.files?.[0];
                if (f) setReference(await f.text());
              }} />
            </label>
          </div>
        </div>

        <div className="card">
          <h2><span className="step">2</span>Engines <span className="muted small">({selections.length} selected)</span></h2>
          {engines.length === 0 && <p className="muted small">Loading engines…</p>}
          <EngineSelector engines={engines} selections={selections} onChange={setSelections} />
        </div>

        <div className="card">
          <h2><span className="step">3</span>Options</h2>
          <div className="row">
            <label className="field" style={{ width: 120 }}>
              Repeats per engine
              <input type="number" min={1} max={10} value={repeats} onChange={(e) => setRepeats(Math.min(10, Math.max(1, Number(e.target.value))))} />
            </label>
            <div className="field small">
              <span>Execution</span>
              <div className="seg">
                <button className={concurrency === "parallel" ? "on" : ""} onClick={() => setConcurrency("parallel")}>Parallel</button>
                <button className={concurrency === "sequential" ? "on" : ""} onClick={() => setConcurrency("sequential")}>Sequential</button>
              </div>
            </div>
          </div>
          <p className="small muted">Repeats give p50/p90 latency. Sequential avoids bandwidth contention between engines (order is shuffled).</p>
          <h3>Text normalization for scoring</h3>
          <NormalizationForm value={norm} onChange={setNorm} />
        </div>

        <div className="row" style={{ marginBottom: 16 }}>
          <button className="btn primary" disabled={!!blocker || running} onClick={start}>
            {running ? "Running…" : `Run ${selections.length || ""} engine${selections.length === 1 ? "" : "s"}`}
          </button>
          {blocker && <span className="small muted">{blocker}</span>}
        </div>
        {error && <div className="error-box">{error}</div>}
      </div>

      <div>
        {run ? (
          <RunView key={run.id} run={run} onUpdate={setRun} />
        ) : (
          <div className="card muted">
            <h2>Results</h2>
            Pick audio and engines, then run. Every engine gets the same file; you'll see WER/CER/MER, end-to-end latency, upload time,
            real-time factor, and a token-level diff against the reference.
          </div>
        )}
      </div>
    </div>
    </>
  );
}
