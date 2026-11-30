import { useEffect, useRef, useState } from "react";
import { api } from "../api";
import { AudioPicker } from "../components/AudioPicker";
import { Timeline } from "../components/charts/Timeline";
import { StatusIcon } from "../components/common";
import { EngineSelector, type Selection } from "../components/EngineSelector";
import { TranslationRunView } from "../components/TranslationRunView";
import { ms } from "../format";
import { loadPcm16, paceFile, startMic, TranslationPlayer, type MicHandle, type PacerHandle } from "../live/audio";
import type { AudioInfo, EngineInfo, RtEvent, Run, Sample, Status } from "../types";
import { Bilingual } from "../components/Bilingual";

const SOURCE_LANGS = [
  { value: "auto", label: "Auto-detect (Live Interpreter open range)" },
  { value: "mixed", label: "Mixed Chinese + English" },
  { value: "zh-CN", label: "Chinese (zh-CN)" },
  { value: "en-US", label: "English (en-US)" },
  { value: "ja-JP", label: "Japanese (ja-JP)" },
  { value: "ko-KR", label: "Korean (ko-KR)" },
];
const TARGET_LANGS = [
  { value: "en", label: "English" },
  { value: "zh-Hans", label: "Chinese (Simplified)" },
  { value: "ja", label: "Japanese" },
  { value: "ko", label: "Korean" },
  { value: "fr", label: "French" },
  { value: "de", label: "German" },
  { value: "es", label: "Spanish" },
];

interface Live {
  runId: string | null;
  index: Record<string, number>; // engine key -> output index
  labels: Record<string, string>;
  events: Record<string, RtEvent[]>;
  statuses: Record<string, Status>;
  audioBytes: Record<number, number>;
  startedAt: number | null;
  paused: boolean;
  ending: boolean;
  source: "file" | "mic";
  durationMs: number | null;
}

export function TranslationArena() {
  const [engines, setEngines] = useState<EngineInfo[]>([]);
  const [samples, setSamples] = useState<Sample[]>([]);
  const [sourceKind, setSourceKind] = useState<"file" | "mic">("file");
  const [audio, setAudio] = useState<AudioInfo | null>(null);
  const [srcLang, setSrcLang] = useState("auto");
  const [tgtLang, setTgtLang] = useState("en");
  const [reference, setReference] = useState("");
  const [refTranslation, setRefTranslation] = useState("");
  const [selections, setSelections] = useState<Selection[]>([]);
  const [listen, setListen] = useState<string | null>(null);
  const [playSource, setPlaySource] = useState(false);
  const [catchUp, setCatchUp] = useState(true);
  const [live, setLive] = useState<Live | null>(null);
  const [final, setFinal] = useState<Run | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [, tick] = useState(0);
  const liveRef = useRef<Live | null>(null);
  const ws = useRef<WebSocket | null>(null);
  const player = useRef<TranslationPlayer | null>(null);
  const mic = useRef<MicHandle | null>(null);
  const pacer = useRef<PacerHandle | null>(null);
  const audioEl = useRef<HTMLAudioElement | null>(null);
  const sampleRef = useRef<Sample | null>(null);

  useEffect(() => {
    api.engines("translate").then(setEngines).catch((e) => setError(String(e.message)));
    api.samples().then(setSamples).catch(() => undefined);
    return () => cleanup();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  useEffect(() => {
    if (!live) return;
    const id = window.setInterval(() => tick((n) => n + 1), 100);
    return () => window.clearInterval(id);
  }, [live]);
  // reference translation follows the target language for built-in samples
  useEffect(() => {
    const s = sampleRef.current;
    if (s?.translations) setRefTranslation(s.translations[tgtLang] ?? "");
  }, [tgtLang]);

  function cleanup() {
    pacer.current?.stop();
    mic.current?.stop();
    audioEl.current?.pause();
    ws.current?.close();
    player.current?.close();
    pacer.current = mic.current = ws.current = player.current = null;
  }

  async function start() {
    setError(null);
    setFinal(null);
    try {
      const p = new TranslationPlayer();
      p.catchUp = catchUp;
      await p.resume();
      player.current = p;
      let pcm: Int16Array | null = null;
      if (sourceKind === "file") {
        if (!audio) return;
        pcm = await loadPcm16(api.audioUrl(audio.id)); // decode before connecting: no gap mid-stream
      }
      const l: Live = { runId: null, index: {}, labels: {}, events: {}, statuses: {}, audioBytes: {}, startedAt: null,
        paused: false, ending: false, source: sourceKind, durationMs: pcm ? (pcm.length / 16) : null };
      liveRef.current = l;
      setLive(l);
      const sock = new WebSocket(api.liveWsUrl());
      sock.binaryType = "arraybuffer";
      ws.current = sock;
      sock.onopen = () => sock.send(JSON.stringify({
        source: sourceKind, audio_id: sourceKind === "file" ? audio?.id : null,
        audio_name: sourceKind === "mic" ? "Microphone" : audio?.name,
        reference, reference_translation: refTranslation, source_language: srcLang, target_language: tgtLang,
        engines: selections.map((s) => ({ engine_id: s.engine_id, params: s.params, alias: s.alias.trim() || undefined })),
      }));
      sock.onmessage = async (msg) => {
        const cur = liveRef.current;
        if (!cur) return;
        if (msg.data instanceof ArrayBuffer) {
          const idx = new Uint8Array(msg.data)[0];
          cur.audioBytes[idx] = (cur.audioBytes[idx] ?? 0) + msg.data.byteLength - 3;
          player.current?.push(idx, msg.data.slice(3));
          return;
        }
        const m = JSON.parse(msg.data);
        if (m.type === "ready") {
          cur.runId = m.run.id;
          for (const e of m.engines) { cur.index[e.key] = e.index; cur.labels[e.key] = e.label; cur.statuses[e.key] = "running"; }
          for (const er of m.run.engines) if (!(er.key in cur.index)) cur.statuses[er.key] = "error";
          const first = listen && listen in cur.index ? listen : m.engines[0]?.key ?? null;
          setListen(first);
          player.current?.select(first != null ? cur.index[first] : null);
          cur.startedAt = performance.now();
          if (sourceKind === "mic") {
            mic.current = await startMic((b) => sock.readyState === 1 && sock.send(b));
          } else if (pcm) {
            if (playSource && audioEl.current) { audioEl.current.currentTime = 0; audioEl.current.play().catch(() => undefined); }
            pacer.current = paceFile(pcm, (b) => sock.readyState === 1 && sock.send(b), () => {
              cur.ending = true;
              sock.send(JSON.stringify({ type: "end" }));
            });
          }
        } else if (m.type === "event") {
          (cur.events[m.engine] ??= []).push(m.event);
          if (m.event.kind === "closed") cur.statuses[m.engine] = "done";
        } else if (m.type === "done") {
          const full = await api.run(m.run_id);
          cleanup();
          setFinal(full);
          liveRef.current = null;
          setLive(null);
        } else if (m.type === "error") {
          setError(m.message);
          cleanup();
          liveRef.current = null;
          setLive(null);
        }
      };
      sock.onerror = () => setError("WebSocket error (is the server running?)");
    } catch (e) {
      setError((e as Error).message);
      cleanup();
      liveRef.current = null;
      setLive(null);
    }
  }

  function control(action: "pause" | "resume" | "stop") {
    const cur = liveRef.current;
    const sock = ws.current;
    if (!cur || !sock) return;
    if (action === "pause") {
      pacer.current?.pause(); mic.current?.setPaused(true); audioEl.current?.pause();
      sock.send(JSON.stringify({ type: "pause" }));
      cur.paused = true;
    } else if (action === "resume") {
      pacer.current?.resume(); mic.current?.setPaused(false);
      if (playSource && sourceKind === "file") audioEl.current?.play().catch(() => undefined);
      sock.send(JSON.stringify({ type: "resume" }));
      cur.paused = false;
    } else {
      pacer.current?.stop(); mic.current?.stop(); mic.current = null; audioEl.current?.pause();
      sock.send(JSON.stringify({ type: cur.source === "mic" ? "end" : "stop" }));
      cur.ending = true;
    }
    tick((n) => n + 1);
  }

  function chooseListen(key: string | null) {
    setListen(key);
    const cur = liveRef.current;
    player.current?.select(key != null && cur ? cur.index[key] ?? null : null);
  }

  const blocker = sourceKind === "file" && !audio ? "Choose an audio file"
    : selections.length === 0 ? "Select at least one engine" : null;
  const hasPersonal = selections.some((s) => String(s.params.voice ?? "") === "personal-voice");

  return (
    <>
      <div className="topbar">
        <b>Speech translation</b>
        <label className="topbar-field">
          Source
          <select value={srcLang} onChange={(e) => setSrcLang(e.target.value)} disabled={!!live}>
            {SOURCE_LANGS.map((l) => <option key={l.value} value={l.value}>{l.label}</option>)}
          </select>
        </label>
        <label className="topbar-field">
          Target
          <select value={tgtLang} onChange={(e) => setTgtLang(e.target.value)} disabled={!!live}>
            {TARGET_LANGS.map((l) => <option key={l.value} value={l.value}>{l.label}</option>)}
          </select>
        </label>
        <span className="small muted">
          End-to-end Live Interpreter vs cascaded ASR → text translation → TTS.
          {hasPersonal && srcLang !== "auto" && " Personal voice always runs with auto-detected source (service requirement)."}
          {srcLang === "auto" && " In auto mode Live Interpreter returns no source transcript."}
        </span>
      </div>
      <div className="layout">
        <div>
          <div className="card">
            <h2><span className="step">1</span>Source</h2>
            <div className="seg" style={{ marginBottom: 8 }}>
              <button className={sourceKind === "file" ? "on" : ""} disabled={!!live} onClick={() => setSourceKind("file")}>Audio file</button>
              <button className={sourceKind === "mic" ? "on" : ""} disabled={!!live} onClick={() => setSourceKind("mic")}>🎙 Microphone</button>
            </div>
            {sourceKind === "file" ? (
              <>
                <AudioPicker convertToWav samples={samples} audio={audio} onAudio={(a, ref) => {
                  setAudio(a);
                  const smp = a && "sample_id" in a ? (a as Sample) : null;
                  sampleRef.current = smp;
                  if (ref !== undefined) setReference(ref);
                  setRefTranslation(smp?.translations?.[tgtLang] ?? "");
                  if (smp) setSrcLang(/[A-Za-z]{2,}/.test(smp.reference) && smp.language.startsWith("zh") ? "mixed" : smp.language);
                }} />
                {audio && <audio ref={audioEl} src={api.audioUrl(audio.id)} preload="auto" hidden />}
                <label className="check small" style={{ marginTop: 6 }}>
                  <input type="checkbox" checked={playSource} onChange={(e) => setPlaySource(e.target.checked)} />
                  Also play the source audio (use headphones; it mixes with the translation)
                </label>
              </>
            ) : (
              <p className="small muted" style={{ margin: 0 }}>
                Speak into your microphone; the browser streams 16 kHz audio to every selected engine and plays the
                translation of the engine you choose. <b>Use headphones</b> so the translated speech doesn't feed back into the mic.
              </p>
            )}
            <h3>Source reference (optional)</h3>
            <textarea value={reference} onChange={(e) => setReference(e.target.value)} placeholder="What was said — for source WER/CER" />
            <h3>Reference translation (optional)</h3>
            <textarea value={refTranslation} onChange={(e) => setRefTranslation(e.target.value)} placeholder="Human translation — for BLEU / chrF++ / ASR-BLEU" />
          </div>

          <div className="card">
            <h2><span className="step">2</span>Engines <span className="muted small">({selections.length} selected)</span></h2>
            {engines.length === 0 && <p className="muted small">Loading engines…</p>}
            <EngineSelector engines={engines} selections={selections} onChange={setSelections} />
          </div>

          <div className="card">
            <h2><span className="step">3</span>Playback</h2>
            <label className="check small">
              <input type="checkbox" checked={catchUp} onChange={(e) => { setCatchUp(e.target.checked); if (player.current) player.current.catchUp = e.target.checked; }} />
              Catch-up playback: when translated speech queues up, play it faster (up to 1.25×, pitch preserved)
            </label>
            <p className="small muted" style={{ margin: "4px 0 0" }}>
              Translated speech is often longer than the original, so it queues behind earlier sentences. Catch-up keeps the
              listener close to the speaker; results report "Heard" both at 1× and with catch-up.
            </p>
          </div>

          <div className="row" style={{ marginBottom: 16 }}>
            <button className="btn primary" disabled={!!blocker || !!live} onClick={start}>
              {live ? "Running…" : sourceKind === "mic" ? "🎙 Start live translation" : `Translate with ${selections.length || ""} engine${selections.length === 1 ? "" : "s"}`}
            </button>
            {blocker && <span className="small muted">{blocker}</span>}
          </div>
          {error && <div className="error-box">{error}</div>}
        </div>

        <div>
          {live && <LiveTranslation live={live} listen={listen} onListen={chooseListen} onControl={control}
            srcLang={srcLang} tgtLang={tgtLang}
            backlog={player.current?.backlog() ?? 0} rate={player.current?.lastRate ?? 1}
            micLevel={mic.current?.level() ?? 0} sentMs={pacer.current?.sentMs() ?? null} />}
          {!live && final && <TranslationRunView key={final.id} run={final} onUpdate={setFinal} />}
          {!live && !final && (
            <div className="card muted">
              <h2>Results</h2>
              Every engine receives the same audio at real-time pace (file) or live (microphone). You hear the selected
              engine's translation as it is produced; afterwards you get quality (BLEU, chrF++, ASR-BLEU, LLM judge),
              latency (StartOffset, AL/LAAL, segment latency, EndOffset) and stability metrics side by side.
            </div>
          )}
        </div>
      </div>
    </>
  );
}

function LiveTranslation(props: {
  live: Live; listen: string | null; onListen: (k: string | null) => void; srcLang: string; tgtLang: string;
  backlog: number; rate: number;
  onControl: (a: "pause" | "resume" | "stop") => void; micLevel: number; sentMs: number | null;
}) {
  const { live } = props;
  const now = live.startedAt != null ? performance.now() - live.startedAt : null;
  const keys = Object.keys(live.labels).length ? Object.keys(live.labels) : Object.keys(live.statuses);
  const total = live.durationMs;
  const sent = live.source === "file" ? props.sentMs ?? 0 : null;
  const state = live.runId == null ? "connecting engines…" : live.ending ? "finishing · waiting for the last translations"
    : live.paused ? "paused" : live.source === "mic" ? "listening" : "streaming";
  return (
    <div>
      <div className="card">
        <div className="row" style={{ justifyContent: "space-between" }}>
          <b>{live.source === "mic" ? "🎙 Microphone" : "Audio file"}</b>
          <span className="row small">
            <span className="muted">
              {state}
              {sent != null && total ? ` · ${ms(sent)} / ${ms(total)}` : now != null ? ` · ${ms(now)}` : ""}
            </span>
            {live.paused
              ? <button className="btn small primary" disabled={live.ending || live.runId == null} onClick={() => props.onControl("resume")}>▶ Resume</button>
              : <button className="btn small" disabled={live.ending || live.runId == null} onClick={() => props.onControl("pause")}>❚❚ Pause</button>}
            <button className="btn small" disabled={live.ending || live.runId == null} onClick={() => props.onControl("stop")}>
              ■ {live.source === "mic" ? "Stop & score" : "Stop"}
            </button>
          </span>
        </div>
        {live.source === "mic" ? (
          <div title="microphone level" style={{ height: 6, background: "var(--surface-2)", borderRadius: 3, margin: "8px 0 2px" }}>
            <div style={{ width: `${Math.round(props.micLevel * 100)}%`, height: 6, background: "var(--accent)", borderRadius: 3, transition: "width .1s" }} />
          </div>
        ) : (
          <div style={{ height: 4, background: "var(--surface-2)", borderRadius: 2, margin: "8px 0 2px" }}>
            <div style={{ width: `${total ? Math.min(100, ((sent ?? 0) / total) * 100) : 0}%`, height: 4, background: "var(--accent)", borderRadius: 2 }} />
          </div>
        )}
        <div className="row small" style={{ marginTop: 6 }}>
          <span className="muted">Listen to:</span>
          {keys.map((k) => (
            <label key={k} className="check"><input type="radio" name="listen" checked={props.listen === k} onChange={() => props.onListen(k)} />{live.labels[k] ?? k}</label>
          ))}
          <label className="check"><input type="radio" name="listen" checked={props.listen == null} onChange={() => props.onListen(null)} />mute</label>
          {props.listen != null && (
            <span className="badge" title="translated speech still queued for the engine you're listening to">
              behind {props.backlog.toFixed(1)} s{props.rate > 1.001 ? ` · playing ${props.rate.toFixed(2)}×` : ""}
            </span>
          )}
        </div>
      </div>
      {keys.map((k) => {
        const evs = live.events[k] ?? [];
        const lastSrcFinal = evs.map((e) => e.kind).lastIndexOf("final");
        const lastTgtFinal = evs.map((e) => e.kind).lastIndexOf("tgt_final");
        const srcFinals = evs.filter((e) => e.kind === "final" && e.text.trim()).map((e) => e.text.trim());
        const tgtFinals = evs.filter((e) => e.kind === "tgt_final").map((e) => e.text.trim());
        const srcPartial = [...evs].reverse().find((e, i) => e.kind === "partial" && evs.length - 1 - i > lastSrcFinal);
        const tgtPartial = [...evs].reverse().find((e, i) => e.kind === "tgt_partial" && evs.length - 1 - i > lastTgtFinal);
        const firstTxt = evs.find((e) => (e.kind === "tgt_partial" || e.kind === "tgt_final") && e.text.trim());
        const firstAud = evs.find((e) => e.kind === "audio_start");
        const err = evs.find((e) => e.kind === "error");
        const status = live.statuses[k] ?? "pending";
        const idx = live.index[k];
        const detected = [...new Set(evs.filter((e) => e.kind === "final" && e.lang).map((e) => e.lang as string))];
        return (
          <div className="card" key={k} style={{ padding: 12 }}>
            <div className="row" style={{ justifyContent: "space-between", marginBottom: 6 }}>
              <b>{live.labels[k] ?? k} {props.listen === k && "🔊"}</b>
              <span className="row small">
                {firstTxt && <span className="badge">first text {ms(firstTxt.t_ms)}</span>}
                {firstAud && <span className="badge">first audio {ms(firstAud.t_ms)}</span>}
                <span className="badge">{tgtFinals.length} segments</span>
                {idx != null && <span className="badge">{((live.audioBytes[idx] ?? 0) / 32000).toFixed(1)} s speech</span>}
                <StatusIcon status={status} />
              </span>
            </div>
            <Bilingual
              srcLabel={detected.length ? detected.join(" + ") : props.srcLang}
              tgtLabel={props.tgtLang}
              src={<>{srcFinals.join(" ")} {srcPartial && <span className="muted">{srcPartial.text}</span>}
                {!srcFinals.length && !srcPartial && <span className="muted small">{tgtFinals.length ? "(no source transcript from this engine)" : "waiting for speech…"}</span>}</>}
              tgt={<>{tgtFinals.join(" ")} {tgtPartial && <span className="muted">{tgtPartial.text}</span>}</>}
            />
            {err && <div className="error-box" style={{ marginTop: 6 }}>{err.text}</div>}
          </div>
        );
      })}
      {live.startedAt != null && (
        <div className="card">
          <h2>Live timeline</h2>
          <Timeline
            session={{ send_times: [], options: { chunk_ms: 20, speed: 1, commit_mode: "end", commit_delay_ms: 0, interval_ms: 0, tail_timeout_ms: 0 },
              audio_ms: live.durationMs ?? now ?? 0, vad_segments: [], commits: [] }}
            showCommits={false}
            nowMs={now}
            lanes={keys.map((k) => ({ key: k, label: live.labels[k] ?? k, events: live.events[k] ?? [] }))}
          />
        </div>
      )}
    </div>
  );
}
