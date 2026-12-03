import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../api";
import { LANGUAGES, applyLanguageAll, languageForSample } from "../language";
import { AudioPicker } from "../components/AudioPicker";
import { Timeline, audioToWall, elapsedExcludingPauses } from "../components/charts/Timeline";
import { NormalizationForm, StatusIcon } from "../components/common";
import { EngineSelector, type Selection } from "../components/EngineSelector";
import { RealtimeMetricsTable, RealtimeRunView } from "../components/RealtimeRunView";
import { ms } from "../format";
import { startMic, type MicHandle } from "../live/audio";
import {
  DEFAULT_NORMALIZATION, DEFAULT_RT_OPTIONS,
  type AudioInfo, type EngineInfo, type Normalization, type RealtimeOptions, type RealtimeSession,
  type RtEvent, type Run, type Sample, type Status,
} from "../types";

interface Live {
  run: Run;
  session: RealtimeSession | null;
  events: Record<string, RtEvent[]>;
  statuses: Record<string, Status>;
  startedAt: number | null; // performance.now() when the session message arrived
  sentAudioMs: number;
  paused: boolean;
  pauses: [number, number | null][];
  stoppedAtMs: number | null;
  microphone?: boolean;
  ending?: boolean;
}

export function RealtimeArena() {
  const [engines, setEngines] = useState<EngineInfo[]>([]);
  const [samples, setSamples] = useState<Sample[]>([]);
  const [audio, setAudio] = useState<AudioInfo | null>(null);
  const [sourceKind, setSourceKind] = useState<"file" | "mic">("file");
  const [starting, setStarting] = useState(false);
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
  const [opts, setOpts] = useState<RealtimeOptions>(DEFAULT_RT_OPTIONS);
  const [playAlong, setPlayAlong] = useState(true);
  const [live, setLive] = useState<Live | null>(null);
  const [final, setFinal] = useState<Run | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [, tick] = useState(0);
  const liveRef = useRef<Live | null>(null);
  const esRef = useRef<EventSource | null>(null);
  const audioEl = useRef<HTMLAudioElement | null>(null);
  const mic = useRef<MicHandle | null>(null);
  const socket = useRef<WebSocket | null>(null);
  const generation = useRef(0);

  function cleanupMic() {
    generation.current++;
    mic.current?.stop();
    mic.current = null;
    socket.current?.close();
    socket.current = null;
  }

  useEffect(() => {
    api.engines("realtime").then(setEngines).catch((e) => setError(String(e.message)));
    api.samples().then(setSamples).catch(() => undefined);
    return () => {
      esRef.current?.close();
      cleanupMic();
    };
  }, []);

  // repaint live view at ~10 fps while streaming (events land in a ref, not state)
  useEffect(() => {
    if (!live) return;
    const id = window.setInterval(() => tick((n) => n + 1), 100);
    return () => window.clearInterval(id);
  }, [live]);

  const running = live != null || starting;
  const set = (p: Partial<RealtimeOptions>) => setOpts((o) => ({ ...o, ...p }));

  async function start() {
    if (sourceKind === "mic") {
      await startMicrophone();
      return;
    }
    if (!audio) return;
    setError(null);
    setFinal(null);
    try {
      const run = await api.createRealtimeRun({
        audio_id: audio.id,
        reference,
        engines: selections.map((s) => ({ engine_id: s.engine_id, params: s.params, alias: s.alias.trim() || undefined })),
        normalization: norm,
        options: opts,
      });
      const l: Live = { run, session: null, events: {}, statuses: {}, startedAt: null,
        sentAudioMs: 0, paused: false, pauses: [], stoppedAtMs: null };
      liveRef.current = l;
      setLive(l);
      const es = new EventSource(api.eventsUrl(run.id));
      esRef.current = es;
      es.onmessage = async (msg) => {
        const m = JSON.parse(msg.data);
        const cur = liveRef.current;
        if (!cur) return;
        if (m.type === "session") {
          cur.session = m as RealtimeSession;
          cur.startedAt = performance.now();
          if (playAlong && audioEl.current && opts.speed === 1) {
            audioEl.current.currentTime = 0;
            audioEl.current.play().catch(() => undefined);
          }
        } else if (m.type === "progress") {
          cur.sentAudioMs = m.sent_audio_ms;
          cur.paused = m.paused;
          cur.pauses = m.pauses;
          cur.stoppedAtMs = m.stopped_at_ms;
        } else if (m.type === "event") {
          (cur.events[m.engine] ??= []).push(m.event);
        } else if (m.type === "status") {
          cur.statuses = m.engines;
        } else if (m.type === "end") {
          es.close();
          audioEl.current?.pause();
          const full = await api.run(run.id);
          setFinal(full);
          liveRef.current = null;
          setLive(null);
        }
      };
      es.onerror = () => {
        // EventSource auto-reconnects; if the run already finished, fetch it once
        api.run(run.id).then((r) => {
          if (r.status === "done" || r.status === "error") {
            es.close();
            setFinal(r);
            liveRef.current = null;
            setLive(null);
          }
        }).catch(() => undefined);
      };
    } catch (e) {
      setError((e as Error).message);
    }
  }

  async function startMicrophone() {
    setError(null);
    setFinal(null);
    setStarting(true);
    const attempt = ++generation.current;
    const fail = (message: string) => {
      if (attempt !== generation.current) return;
      setError(message);
      cleanupMic();
      liveRef.current = null;
      setLive(null);
      setStarting(false);
    };
    try {
      const handle = await startMic((pcm) => {
        const cur = liveRef.current;
        const sock = socket.current;
        if (cur?.session && !cur.paused && !cur.ending && sock?.readyState === WebSocket.OPEN) {
          if (sock.bufferedAmount > 32000 * 5) {
            fail("Connection too slow for microphone streaming. Recording stopped.");
          } else sock.send(pcm);
        }
      }, fail);
      if (attempt !== generation.current) { handle.stop(); return; }
      mic.current = handle;
      const sock = new WebSocket(api.liveWsUrl());
      socket.current = sock;
      sock.onopen = () => sock.send(JSON.stringify({
        mode: "realtime", source: "mic", audio_name: "Microphone", reference,
        normalization: norm, options: { ...opts, speed: 1, chunk_ms: 20 },
        engines: selections.map((s) => ({ engine_id: s.engine_id, params: s.params, alias: s.alias.trim() || undefined })),
      }));
      sock.onmessage = async (msg) => {
        if (attempt !== generation.current) return;
        try {
          const m = JSON.parse(msg.data);
          if (m.type === "ready") {
            const run: Run = m.run;
            const cur: Live = { run, session: run.realtime, events: {}, statuses: {},
              startedAt: performance.now(), sentAudioMs: 0, paused: false, pauses: [],
              stoppedAtMs: null, microphone: true, ending: false };
            for (const e of run.engines) {
              cur.statuses[e.key] = e.status;
              cur.events[e.key] = [...(e.attempts[0]?.rt?.events ?? [])];
            }
            liveRef.current = cur;
            setLive(cur);
            setStarting(false);
          } else if (m.type === "progress") {
            const cur = liveRef.current;
            if (cur) {
              const sendTimes = cur.session?.send_times ?? [];
              const chunkEnds = cur.session?.chunk_ends ?? [];
              if (m.send_time != null) {
                sendTimes.push(m.send_time);
                chunkEnds.push(m.chunk_end);
              }
              cur.session = { ...m.session, send_times: sendTimes, chunk_ends: chunkEnds };
              cur.sentAudioMs = m.session.sent_audio_ms;
              cur.pauses = m.session.pauses;
            }
          } else if (m.type === "event") {
            const cur = liveRef.current;
            if (cur) {
              (cur.events[m.engine] ??= []).push(m.event);
              if (m.event.kind === "closed" && cur.statuses[m.engine] !== "error") cur.statuses[m.engine] = "done";
              if (m.event.kind === "error") cur.statuses[m.engine] = "error";
            }
          } else if (m.type === "done") {
            sock.onclose = null;
            mic.current?.stop();
            mic.current = null;
            const full = await api.run(m.run_id);
            if (attempt !== generation.current) return;
            cleanupMic();
            setFinal(full);
            liveRef.current = null;
            setLive(null);
            setStarting(false);
          } else if (m.type === "error") fail(m.message);
        } catch (e) { fail((e as Error).message); }
      };
      sock.onerror = () => fail("Microphone connection failed. Check the server and try again.");
      sock.onclose = () => fail("Microphone connection closed before results were saved.");
    } catch (e) { fail((e as Error).message); }
  }

  async function control(action: "pause" | "resume" | "stop") {
    const cur = liveRef.current;
    if (!cur) return;
    if (cur.microphone) {
      const sock = socket.current;
      if (!sock || sock.readyState !== WebSocket.OPEN || cur.ending) return;
      if (action === "stop") {
        mic.current?.stop();
        mic.current = null;
        cur.ending = true;
      } else {
        cur.paused = action === "pause";
        mic.current?.setPaused(cur.paused);
      }
      sock.send(JSON.stringify({ type: action === "stop" ? "end" : action }));
      tick((n) => n + 1);
      return;
    }
    try {
      await api.control(cur.run.id, action);
      // keep the play-along audio in step with what the engines receive
      const el = audioEl.current;
      if (el && playAlong && opts.speed === 1) {
        if (action === "resume") el.play().catch(() => undefined);
        else el.pause();
      }
      if (action === "pause") cur.paused = true; // optimistic; the stream confirms
      if (action === "resume") cur.paused = false;
      tick((n) => n + 1);
    } catch (e) {
      setError((e as Error).message);
    }
  }

  const blocker = sourceKind === "file" && !audio ? "Choose an audio file" : selections.length === 0 ? "Select at least one engine" : null;
  const usesCommits = selections.some((s) => engines.find((e) => e.id === s.engine_id)?.type === "realtime_ws");

  return (
    <>
      <div className="topbar">
        <b>Realtime comparison</b>
        <label className="topbar-field">
          Spoken language
          <select value={language} disabled={running} onChange={(e) => changeLanguage(e.target.value)}>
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
        <fieldset disabled={running} style={{ border: 0, padding: 0, margin: 0, minWidth: 0 }}>
        <div className="card">
          <h2><span className="step">1</span>Audio</h2>
          <div className="seg" style={{ marginBottom: 8 }}>
            <button className={sourceKind === "file" ? "on" : ""} onClick={() => setSourceKind("file")}>Audio file</button>
            <button className={sourceKind === "mic" ? "on" : ""} onClick={() => { setSourceKind("mic"); setReference(""); }}>Microphone</button>
          </div>
          {sourceKind === "file" ? <>
          <AudioPicker convertToWav samples={samples} audio={audio}
            onAudio={(a, ref) => {
              setAudio(a);
              if (ref !== undefined) setReference(ref);
              if (a && "language" in a) changeLanguage(languageForSample(String(a.language), ref ?? ""));
            }} />
          {audio && <audio ref={audioEl} src={api.audioUrl(audio.id)} preload="auto" hidden />}
          </> : <p className="small muted">
            Speak into your microphone. The same 16 kHz audio is sent to every selected engine.
            Pause, resume, or stop below; the recording is saved with the results.
          </p>}
          <h3>Reference transcript (optional)</h3>
          <textarea value={reference} onChange={(e) => setReference(e.target.value)}
            placeholder="Ground-truth text. Without it, only latency is measured." />
        </div>

        <div className="card">
          <h2><span className="step">2</span>Engines <span className="muted small">({selections.length} selected)</span></h2>
          {engines.length === 0 && <p className="muted small">Loading engines…</p>}
          <EngineSelector engines={engines} selections={selections} onChange={setSelections} />
        </div>

        <div className="card">
          <h2><span className="step">3</span>Streaming</h2>
          {sourceKind === "file" ? <>
          <div className="row">
            <div className="field small">
              <span>Pace</span>
              <div className="seg">
                {[1, 2, 0].map((v) => (
                  <button key={v} className={opts.speed === v ? "on" : ""} onClick={() => set({ speed: v })}>
                    {v === 0 ? "Max (accuracy only)" : `${v}×`}
                  </button>
                ))}
              </div>
            </div>
            <label className="field" style={{ width: 110 }}>
              Chunk (ms)
              <input type="number" min={10} max={200} value={opts.chunk_ms} onChange={(e) => set({ chunk_ms: Number(e.target.value) })} />
            </label>
          </div>
          </> : <p className="small muted">Microphone: real-time pace, 20 ms chunks.</p>}
          <h3>Commit points for Realtime API engines {usesCommits ? "" : <span className="muted">(none selected)</span>}</h3>
          <div className="row">
            <div className="seg">
              {(["vad", "interval", "end"] as const).map((m) => (
                <button key={m} className={opts.commit_mode === m ? "on" : ""} onClick={() => set({ commit_mode: m })}>
                  {m === "vad" ? "After each speech segment" : m === "interval" ? "Fixed interval" : "End only"}
                </button>
              ))}
            </div>
            {opts.commit_mode === "vad" && (
              <label className="field" style={{ width: 140 }}>
                Delay after speech (ms)
                <input type="number" min={0} max={3000} value={opts.commit_delay_ms} onChange={(e) => set({ commit_delay_ms: Number(e.target.value) })} />
              </label>
            )}
            {opts.commit_mode === "interval" && (
              <label className="field" style={{ width: 120 }}>
                Interval (ms)
                <input type="number" min={500} max={30000} value={opts.interval_ms} onChange={(e) => set({ interval_ms: Number(e.target.value) })} />
              </label>
            )}
          </div>
          <p className="small muted">
            MAI-Transcribe-2-Streaming and GPT realtime transcription have no server-side endpointing here, so the playground
            commits at the same points for all of them (energy VAD on the source audio). Speech SDK engines segment on their own.
          </p>
          {sourceKind === "file" && <label className="check small"><input type="checkbox" checked={playAlong} onChange={(e) => setPlayAlong(e.target.checked)} />Play the audio along (1× only)</label>}
          <h3>Text normalization for scoring</h3>
          <NormalizationForm value={norm} onChange={setNorm} />
        </div>
        </fieldset>

        <div className="row" style={{ marginBottom: 16 }}>
          <button className="btn primary" disabled={!!blocker || running} onClick={start}>
            {starting ? "Connecting microphone…" : running ? "Streaming…" : sourceKind === "mic" ? "Start microphone" : `Stream to ${selections.length || ""} engine${selections.length === 1 ? "" : "s"}`}
          </button>
          {starting && sourceKind === "mic" && <button className="btn" onClick={() => {
            cleanupMic(); setStarting(false);
          }}>Cancel</button>}
          {blocker && <span className="small muted">{blocker}</span>}
        </div>
        {error && <div className="error-box">{error}</div>}
        {live?.microphone && !live.ending && <label className="small">
          Microphone level <progress aria-label="Microphone level" max={1} value={mic.current?.level() ?? 0} />
        </label>}
      </div>

      <div>
        {live && <LiveView live={live} showCommits={usesCommits} onControl={control} />}
        {!live && final && <RealtimeRunView key={final.id} run={final} onUpdate={setFinal} />}
        {!live && !final && (
          <div className="card muted">
            <h2>Results</h2>
            All selected engines receive the same audio, chunk by chunk, at real-time pace. You'll see live partials and finals per
            engine, then TTFT, finalization latency, E2E, partial churn, accuracy and an event timeline.
          </div>
        )}
      </div>
    </div>
    </>
  );
}

function LiveView({ live, showCommits, onControl }: {
  live: Live; showCommits: boolean; onControl: (a: "pause" | "resume" | "stop") => void;
}) {
  const { run, session } = live;
  const now = live.startedAt != null ? performance.now() - live.startedAt : null;
  const [snap, setSnap] = useState<Run | null>(null);
  const [snapAt, setSnapAt] = useState<number | null>(null);
  const [snapErr, setSnapErr] = useState<string | null>(null);
  const loadSnap = useCallback(async () => {
    // brief wait so results already in flight at pause time are included
    await new Promise((r) => setTimeout(r, 600));
    setSnapErr(null);
    try {
      setSnap(await api.snapshot(run.id));
      setSnapAt(live.sentAudioMs);
    } catch (e) {
      setSnapErr((e as Error).message);
    }
  }, [run.id, live.sentAudioMs]);
  useEffect(() => {
    if (live.paused) loadSnap().catch(() => undefined);
    else setSnap(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [live.paused]);
  const audioMs = session?.audio_ms ?? run.audio.duration_ms ?? 0;
  const progress = audioMs ? Math.min(1, live.sentAudioMs / audioMs) : 0;
  const streaming = session != null && !live.ending && live.stoppedAtMs == null && (live.microphone || live.sentAudioMs < audioMs);
  const state = !session ? "connecting engines…"
    : live.ending ? "recording stopped · waiting for final results"
    : live.stoppedAtMs != null ? `stopped at ${ms(live.stoppedAtMs)} · waiting for final results`
    : !live.microphone && live.sentAudioMs >= audioMs ? "all audio sent · waiting for final results"
    : live.paused ? `paused at ${ms(live.sentAudioMs)}` : "streaming";
  return (
    <div>
      <div className="card">
        <div className="row" style={{ justifyContent: "space-between" }}>
          <b>{run.audio.name}</b>
          <span className="row small">
            <span className="muted">{state} · {ms(live.sentAudioMs)}{!live.microphone && ` / ${ms(audioMs)}`}</span>
            {live.paused ? (
              <button className="btn small primary" disabled={!streaming} onClick={() => onControl("resume")}>▶ Resume</button>
            ) : (
              <button className="btn small" disabled={!streaming} onClick={() => onControl("pause")}>❚❚ Pause</button>
            )}
            <button className="btn small" disabled={!streaming} title="Stop sending audio; engines finalize what they heard"
              onClick={() => onControl("stop")}>■ Stop</button>
          </span>
        </div>
        {!live.microphone && <div style={{ height: 4, background: "var(--surface-2)", borderRadius: 2, margin: "8px 0 4px" }}>
          <div style={{ width: `${progress * 100}%`, height: 4, background: "var(--accent)", borderRadius: 2 }} />
        </div>}
      </div>
      {live.paused && (
        <div className="card">
          <div className="row" style={{ justifyContent: "space-between" }}>
            <h2 style={{ margin: 0 }}>Statistics so far{snapAt != null && <span className="muted small"> · first {ms(snapAt)} of audio</span>}</h2>
            <button className="btn small" onClick={() => loadSnap().catch(() => undefined)}>Refresh</button>
          </div>
          {snap ? (
            <>
              <RealtimeMetricsTable run={snap} live />
              <p className="small muted" style={{ marginBottom: 0 }}>
                Snapshot while paused. Accuracy covers the audio heard so far, scored against the matching start of the
                reference, and includes each engine's pending (gray) text. E2E is shown when the run finishes.
              </p>
            </>
          ) : snapErr ? <div className="error-box">Couldn't load statistics: {snapErr}</div>
            : <p className="small muted">Computing…</p>}
        </div>
      )}
      {run.engines.map((e) => {
        const evs = live.events[e.key] ?? [];
        const finals = evs.filter((x) => x.kind === "final").map((x) => x.text.trim());
        const lastFinalIdx = evs.map((x) => x.kind).lastIndexOf("final");
        const partial = [...evs].reverse().find((x, i) => x.kind === "partial" && evs.length - 1 - i > lastFinalIdx);
        const err = evs.find((x) => x.kind === "error");
        const firstText = evs.find((x) => (x.kind === "partial" || x.kind === "final") && x.text.trim());
        const ttft = firstText && session?.onset_ms != null
          ? elapsedExcludingPauses(audioToWall(session, session.onset_ms, live.pauses), firstText.t_ms, live.pauses) : null;
        const status = live.statuses[e.key] ?? "pending";
        return (
          <div className="card" key={e.key} style={{ padding: 12 }}>
            <div className="row" style={{ justifyContent: "space-between", marginBottom: 6 }}>
              <b>{e.label}</b>
              <span className="row small">
                {ttft != null && <span className="badge">TTFT {ms(ttft)}</span>}
                <span className="badge">{finals.length} finals</span>
                <StatusIcon status={status} text={status === "running" && !evs.some((x) => x.kind === "connected") ? "Connecting" : undefined} />
              </span>
            </div>
            <div className="diff" style={{ minHeight: 28 }}>
              {finals.join(" ")} {partial && <span className="muted">{partial.text}</span>}
              {!finals.length && !partial && <span className="muted small">waiting for speech…</span>}
            </div>
            {err && <div className="error-box" style={{ marginTop: 6 }}>{err.text}</div>}
          </div>
        );
      })}
      {session && (
        <div className="card">
          <h2>Live timeline</h2>
          <Timeline
            session={session}
            showCommits={showCommits}
            nowMs={now}
            pauses={live.pauses}
            lanes={run.engines.map((e) => ({ key: e.key, label: e.label, events: live.events[e.key] ?? [] }))}
          />
        </div>
      )}
    </div>
  );
}
