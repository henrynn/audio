import { useEffect, useRef, useState } from "react";
import { api } from "../api";
import { ms } from "../format";
import { startMic, type MicHandle } from "../live/audio";
import { ConversationPlayer, defaultSessionOptions, type SessionOptions, type CommunicationProvider, type ConversationRecord, type ConversationEvent } from "../live/conversation";
import "./communication.css";

type State = "idle" | "connecting" | "listening" | "speaking" | "stopping";
type Route = "speech_cascade" | "realtime" | "gpt_live";
const routes: { id: Route; title: string; detail: string }[] = [
  { id: "speech_cascade", title: "01 · Three-stage pipeline", detail: "Azure Speech STT → text model → Azure TTS" },
  { id: "realtime", title: "02 · Realtime model", detail: "Azure Realtime / GPT Realtime with native or Azure voices" },
  { id: "gpt_live", title: "03 · GPT Live", detail: "Native full-duplex audio · listens while speaking" },
];
const routeFor = (p?: Pick<CommunicationProvider, "type">): Route =>
  p?.type === "speech_cascade" || p?.type === "gpt_live" ? p.type : "realtime";

function settingType(value: unknown): string {
  return value && typeof value === "object" && "type" in value && typeof value.type === "string"
    ? value.type : "not reported";
}

export function LiveCommunication() {
  const [providers, setProviders] = useState<CommunicationProvider[]>([]);
  const [providerId, setProviderId] = useState("");
  const [route, setRoute] = useState<Route>("realtime");
  const [voice, setVoice] = useState("");
  const [voiceLiveTurn, setVoiceLiveTurn] = useState<"server_vad" | "azure_semantic_vad">("azure_semantic_vad");
  const [voiceLiveInterrupt, setVoiceLiveInterrupt] = useState(true);
  const [variant, setVariant] = useState("");
  const [options, setOptions] = useState<SessionOptions>(defaultSessionOptions);
  const [browserNoiseSuppression, setBrowserNoiseSuppression] = useState(true);
  const [state, setState] = useState<State>("idle");
  const [error, setError] = useState<string | null>(null);
  const [record, setRecord] = useState<ConversationRecord | null>(null);
  const [history, setHistory] = useState<ConversationRecord[]>([]);
  const [muted, setMuted] = useState(false);
  const [level, setLevel] = useState(0);
  const mic = useRef<MicHandle | null>(null);
  const player = useRef<ConversationPlayer | null>(null);
  const socket = useRef<WebSocket | null>(null);
  const generation = useRef(0);
  const attempt = useRef(0);
  const ready = useRef(false);
  const timer = useRef<number | null>(null);
  const alive = useRef(false);

  function cleanup() {
    attempt.current++;
    ready.current = false;
    if (timer.current != null) window.clearTimeout(timer.current);
    timer.current = null;
    mic.current?.stop();
    mic.current = null;
    player.current?.close();
    player.current = null;
    const sock = socket.current;
    socket.current = null;
    sock?.close();
  }

  useEffect(() => {
    alive.current = true;
    api.communicationProviders().then((items) => {
      if (!alive.current) return;
      setProviders(items);
      const first = items.find((p) => routeFor(p) === "realtime" && !p.problems.length)
        ?? items.find((p) => !p.problems.length) ?? items[0];
      setRoute(routeFor(first));
      setProviderId(first?.id ?? "");
    }).catch((e: Error) => { if (alive.current) setError(e.message); });
    api.conversations().then((items) => { if (alive.current) setHistory(items); })
      .catch((e: Error) => { if (alive.current) setError(e.message); });
    return () => { alive.current = false; cleanup(); };
  }, []);

  useEffect(() => {
    if (state === "idle") { setLevel(0); return; }
    const id = window.setInterval(() => {
      setLevel(mic.current?.level() ?? 0);
      if (state === "speaking" && !player.current?.isPlaying()) setState("listening");
    }, 100);
    return () => window.clearInterval(id);
  }, [state]);

  const provider = providers.find((p) => p.id === providerId);
  const choices = providers.filter((p) => routeFor(p) === route);
  const activeVoice = provider?.voices.includes(voice) ? voice : provider?.voices[0] ?? "";
  const [previewing, setPreviewing] = useState(false);
  const preview = useRef<HTMLAudioElement>(null);

  function choose(id: string) {
    preview.current?.pause();
    setProviderId(id);
    setVoice("");
  }

  async function previewVoice() {
    if (!provider || !activeVoice || !preview.current) return;
    setPreviewing(true);
    setError(null);
    try {
      preview.current.src = `/api/communication/voice-preview?${new URLSearchParams({ provider_id: provider.id, voice: activeVoice })}`;
      await preview.current.play();
    } catch {
      if (alive.current) setError("Voice preview failed. Check the Azure Speech resource and voice.");
    } finally { if (alive.current) setPreviewing(false); }
  }

  async function start() {
    preview.current?.pause();
    cleanup();
    const token = attempt.current;
    setError(null);
    setRecord(null);
    setMuted(false);
    setState("connecting");
    generation.current = 0;
    const fail = (message: string) => {
      if (token !== attempt.current || !alive.current) return;
      cleanup();
      setState("idle");
      setError(message);
      setRecord((cur) => cur ? { ...cur, status: "error", error: message } : null);
      api.conversations().then((items) => { if (alive.current) setHistory(items); })
        .catch((e: Error) => console.error("Could not refresh voice sessions", e));
    };
    try {
      const playback = new ConversationPlayer();
      player.current = playback;
      await playback.resume();
      if (token !== attempt.current) return;
      const handle = await startMic((pcm) => {
        const sock = socket.current;
        if (!ready.current || sock?.readyState !== WebSocket.OPEN) return;
        if (sock.bufferedAmount > 24000 * 2 * 3) {
          fail("Connection too slow for live audio. The conversation was stopped.");
          return;
        }
        sock.send(pcm);
      }, fail, { sampleRate: 24000, chunkMs: 50, noiseSuppression: browserNoiseSuppression });
      if (token !== attempt.current) { handle.stop(); return; }
      mic.current = handle;
      const sock = new WebSocket(api.communicationWsUrl());
      socket.current = sock;
      sock.binaryType = "arraybuffer";
      timer.current = window.setTimeout(() => fail("Timed out connecting to the Voice Agent."), 150000);
      sock.onopen = () => sock.send(JSON.stringify({
        provider_id: providerId, variant, voice: activeVoice,
        ...(provider?.type === "voice_live" ? { voice_live_turn: voiceLiveTurn, voice_live_interrupt: voiceLiveInterrupt } : {}),
        session_options: provider?.type === "foundry_voice_agent" ? {
          ...options,
          acknowledgement_phrases: options.acknowledgement_phrases.map((p) => p.trim()).filter(Boolean),
          interruption_phrases: options.interruption_phrases.map((p) => p.trim()).filter(Boolean),
        } : {},
        browser_noise_suppression: browserNoiseSuppression,
        browser_audio_settings: {
          noiseSuppression: handle.settings.noiseSuppression ?? null,
          echoCancellation: handle.settings.echoCancellation ?? null,
          autoGainControl: handle.settings.autoGainControl ?? null,
        },
      }));
      sock.onmessage = (message: MessageEvent) => {
        if (token !== attempt.current) return;
        try {
          if (message.data instanceof ArrayBuffer) {
            const header = provider?.type === "gpt_live" ? 20 : 4;
            if (message.data.byteLength < header) throw new Error("Invalid voice audio frame.");
            const frame = new DataView(message.data);
            if (ready.current && frame.getUint32(0, true) === generation.current) {
              const timing = header === 20 ? { start: frame.getFloat64(4, true), end: frame.getFloat64(12, true) } : undefined;
              const timeline = timing && !(Number.isNaN(timing.start) && Number.isNaN(timing.end)) ? timing : undefined;
              player.current?.push(message.data.slice(header), timeline);
              setState((cur) => cur === "stopping" ? cur : "speaking");
            }
            return;
          }
          const m = JSON.parse(message.data);
          if (m.type === "ready") {
            if (m.sample_rate !== 24000) throw new Error("Unsupported Voice Agent sample rate.");
            if (timer.current != null) window.clearTimeout(timer.current);
            timer.current = null;
            ready.current = true;
            setRecord(m.record);
            setState("listening");
          } else if (m.type === "interrupted") {
            generation.current = m.generation;
            player.current?.clear();
            setState((cur) => cur === "stopping" ? cur : "listening");
          } else if (m.type === "event") {
            const event: ConversationEvent = m.event;
            setRecord((cur) => cur ? { ...cur, events: [...cur.events, event] } : null);
            if (event.kind === "response_done" && !player.current?.isPlaying()) {
              setState((cur) => cur === "stopping" ? cur : "listening");
            }
          } else if (m.type === "session_config") {
            setRecord((cur) => cur ? { ...cur, session_config: m.config } : null);
          } else if (m.type === "done") {
            const finished: ConversationRecord = m.record;
            cleanup();
            setRecord(finished);
            setState("idle");
            setHistory((items) => [finished, ...items.filter((r) => r.id !== finished.id)].slice(0, 100));
          } else if (m.type === "error") fail(m.message);
        } catch (e) { fail((e as Error).message); }
      };
      sock.onerror = () => fail("Voice connection failed. Check the backend, Azure login and project access.");
      sock.onclose = (event) => fail(event.code === 4401
        ? "Login expired. Reload and sign in again." : "Voice connection closed unexpectedly. Check saved session diagnostics.");
    } catch (e) { fail((e as Error).message); }
  }

  function stop() {
    if (state === "connecting") { cleanup(); setState("idle"); return; }
    const sock = socket.current;
    if (sock?.readyState !== WebSocket.OPEN) return;
    ready.current = false;
    mic.current?.stop();
    mic.current = null;
    player.current?.clear();
    setState("stopping");
    sock.send(JSON.stringify({ type: "end" }));
    timer.current = window.setTimeout(() => {
      cleanup();
      if (alive.current) {
        setState("idle");
        setError("Timed out saving the conversation. Refresh saved sessions to check its status.");
      }
    }, 15000);
  }

  const noiseProfiles = providers.filter((p) => p.experiment_group && p.experiment_group === provider?.experiment_group);
  const running = state !== "idle";
  const transcripts = record?.events.filter((e) => ["user_transcript", "agent_transcript"].includes(e.kind)) ?? [];
  const liveTranscript = (speaker: "user" | "agent") => record?.events
    .filter((e) => e.kind === `${speaker}_transcript_fragment`)
    .sort((a, b) => (a.start_ms ?? 0) - (b.start_ms ?? 0)).map((e) => e.text).join("") ?? "";
  const latencies = (r: ConversationRecord) => r.events.flatMap((e) => e.kind === "first_audio" && e.latency_ms != null ? [e.latency_ms] : []);
  const average = (values: number[]) => values.length ? ms(values.reduce((a, b) => a + b, 0) / values.length) : "—";

  return <section className="communication">
    <div className="topbar"><b>Live Communication</b><span className="muted small">Hands-free voice agents · one conversation at a time · A/B comparison</span></div>
    <div className="communication-routes" role="group" aria-label="Voice architecture">
      {routes.map((item) => <button key={item.id} className="card communication-route" type="button"
        aria-pressed={route === item.id} disabled={running || previewing} onClick={() => {
          setRoute(item.id);
          const candidates = providers.filter((p) => routeFor(p) === item.id);
          choose((candidates.find((p) => !p.problems.length) ?? candidates[0])?.id ?? "");
        }}>
        <b>{item.title}</b><span className="small">{item.detail}</span>
      </button>)}
    </div>
    <div className="layout">
      <div>
        <div className="card">
          <h2>Connection</h2>
          <label className="field">{route === "speech_cascade" ? "Text model" : "Voice technology"}
            <select value={providerId} disabled={running || previewing} onChange={(e) => choose(e.target.value)}>
              {!choices.length && <option value="">No provider configured for this route</option>}
              {choices.map((p) => <option key={p.id} value={p.id}>{p.label}{p.problems.length ? " (setup required)" : ""}</option>)}
            </select>
          </label>
          {provider?.agent_name && <p className="small muted">{provider.agent_name}<br />{provider.project_endpoint}</p>}
          {provider?.deployment && <p className="small muted">Deployment: <code>{provider.deployment}</code></p>}
          {!!provider?.voices.length && <label className="field">Voice
            <select value={activeVoice} disabled={running || previewing} onChange={(e) => {
              preview.current?.pause();
              setVoice(e.target.value);
            }}>
              {provider.voices.map((v) => <option key={v}>{v}</option>)}
            </select>
          </label>}
          <audio ref={preview} hidden />
          {provider?.type === "speech_cascade" && <button className="btn small" disabled={running || previewing || !!provider.problems.length}
            onClick={() => void previewVoice()}>{previewing ? "Loading preview…" : "Preview voice"}</button>}
          {provider?.type === "voice_live" && <fieldset disabled={running}>
            <label className="field">Turn detection
              <select value={voiceLiveTurn} onChange={(e) => setVoiceLiveTurn(e.target.value === "server_vad" ? "server_vad" : "azure_semantic_vad")}>
                <option value="azure_semantic_vad">Smart · Azure semantic VAD</option>
                <option value="server_vad">Basic · server VAD</option>
              </select>
            </label>
            <label className="row"><input type="checkbox" checked={voiceLiveInterrupt} onChange={(e) => setVoiceLiveInterrupt(e.target.checked)} /> Allow interruptions</label>
          </fieldset>}
          {provider?.type === "speech_cascade" && <p className="small muted">Speech SDK silence segmentation. New speech interrupts the current reply.</p>}
          {provider?.type === "gpt_live" && <p className="small muted">Turn-taking is native to GPT Live. Web search: {provider.web_search ? "enabled by the server; relevant context may be sent to search" : "off"}.</p>}
          {provider?.problems.map((problem) => <p className="error-box" key={problem}>{problem}</p>)}
          <label className="field">Trial label (for A/B notes, not a session override)
            <input type="text" maxLength={100} disabled={running} value={variant} onChange={(e) => setVariant(e.target.value)} placeholder="e.g. Baseline · short answers" />
          </label>
          {provider?.type === "foundry_voice_agent" && <>
          <p className="small muted">By default all settings are inherited from the selected Foundry Agent. Live controls never create or modify Agent versions.</p>
          <details className="communication-experiments">
            <summary>Session experiments · turn detection and noise reduction</summary>
            <fieldset disabled={running}>
              <label className="field">Turn detection
                <select value={options.turn_detection} onChange={(e) => setOptions({
                  ...options, turn_detection: e.target.value as SessionOptions["turn_detection"],
                })}>
                  <option value="inherit">Inherit Foundry settings</option>
                  <option value="semantic">Azure semantic VAD multilingual · tune enabled decisions</option>
                </select>
              </label>
              {options.turn_detection === "semantic" && <>
                <p className="small muted">Requires an Agent preconfigured with azure-speech-streaming, such as a turn-test provider. Transcription cannot be switched during a session. Unsupported settings fail explicitly; there is no automatic fallback.</p>
                <p className="small">Speech-start detection · preconfigured on turn-test Agents; cannot be toggled during a session.</p>
                <fieldset>
                  <label className="row"><input type="checkbox" checked={options.use_classifier} onChange={(e) => setOptions({
                    ...options, use_classifier: e.target.checked,
                  })} />Contextual turn-taking classifier (microsoft-decision-1)</label>
                  <label className="field">Classifier threshold · higher admits fewer turns
                    <input type="number" min={0} max={1} step={0.05} disabled={!options.use_classifier}
                      value={options.turn_taking_threshold} onChange={(e) => setOptions({ ...options, turn_taking_threshold: Number(e.target.value) })} />
                  </label>
                  <div className="communication-fields">
                    <label className="field">Word fallback · agent speaking
                      <input type="number" min={1} step={1} value={options.speaking_num_words}
                        onChange={(e) => setOptions({ ...options, speaking_num_words: Number(e.target.value) })} />
                    </label>
                    <label className="field">Word fallback · agent silent
                      <input type="number" min={1} step={1} value={options.silent_num_words}
                        onChange={(e) => setOptions({ ...options, silent_num_words: Number(e.target.value) })} />
                    </label>
                  </div>
                  <label className="field">Acknowledgement phrases · one per line
                    <textarea rows={4} value={options.acknowledgement_phrases.join("\n")}
                      onChange={(e) => setOptions({ ...options, acknowledgement_phrases: e.target.value.split("\n") })} />
                  </label>
                  <label className="field">Interruption phrases · one per line
                    <textarea rows={3} value={options.interruption_phrases.join("\n")}
                      onChange={(e) => setOptions({ ...options, interruption_phrases: e.target.value.split("\n") })} />
                  </label>
                  <p className="small muted">Exact acknowledgement phrases do not take the turn. Interruption phrases do. Otherwise the classifier decides, with word counts as fallback. No classifier runs while the agent is silent.</p>
                </fieldset>
                <p className="small">Text end-of-utterance detection · microsoft-decision-1 / high · preconfigured; only the timeout is tuned live.</p>
                <label className="field">End-of-utterance timeout (ms)
                  <input type="number" min={1} step={100} disabled={!options.end_of_utterance_detection}
                    value={options.eou_timeout_ms} onChange={(e) => setOptions({ ...options, eou_timeout_ms: Number(e.target.value) })} />
                </label>
              </>}
              <label className="field">Service noise profile · selects an Agent before connecting
                <select value={providerId} disabled={!noiseProfiles.length} onChange={(e) => setProviderId(e.target.value)}>
                  {!noiseProfiles.length && <option value={providerId}>Inherited · select a turn-test provider above to compare modes</option>}
                  {noiseProfiles.map((p) => <option key={p.id} value={p.id}>{p.noise_mode}</option>)}
                </select>
              </label>
              <p className="small muted">Noise frontends cannot be changed in an active session. Isolated profiles all use server echo cancellation, including none. Headset and personal modes clean speech detection, not recognition; background speech may still appear in transcripts.</p>
              <button className="btn small" onClick={() => setOptions(defaultSessionOptions)}>Reset service overrides</button>
            </fieldset>
          </details>
          </>}
          <label className="row"><input type="checkbox" disabled={running} checked={browserNoiseSuppression}
            onChange={(e) => setBrowserNoiseSuppression(e.target.checked)} />Browser noise suppression</label>
          <p className="small muted">Keep browser processing identical across trials. Echo cancellation and auto gain are requested for all routes.</p>
          <div className="row">
            <button className="btn primary" disabled={running || previewing || !provider || !!provider.problems.length} onClick={start}>Start conversation</button>
            <button className="btn" disabled={!running || state === "stopping"} onClick={stop}>{state === "connecting" ? "Cancel" : "Stop"}</button>
            <button className="btn" disabled={!ready.current || state === "stopping"} onClick={() => {
              const next = !muted; setMuted(next); mic.current?.setPaused(next);
            }}>{muted ? "Unmute microphone" : "Mute microphone"}</button>
          </div>
          <p role="status">{state}{muted && running ? " · microphone muted" : ""}</p>
          <progress aria-label="Microphone level" value={level} max={1} />
          <p className="small muted">Use headphones. Speak over the agent to interrupt. Microphone requires localhost or HTTPS. Audio is streamed, not recorded; transcripts and diagnostics are saved on this server.</p>
          {error && <div role="alert" className="error-box">{error}</div>}
        </div>
        {record && <div className="card">
          <h2>Session diagnostics</h2>
          <p className="small">Connect {ms(record.connect_ms)} · First audio {average(latencies(record))} · timed responses: {latencies(record).length}</p>
          <p className="small muted">{record.route === "gpt_live"
            ? "GPT Live has no authoritative turn boundary; turn latency and interruption counts are not reported."
            : record.route === "speech_cascade" ? "First audio: final STT segment → first TTS audio; excludes STT segmentation time."
            : "First audio: service speech-stopped → first response audio; excludes browser playback."}</p>
          {record.conversation_id && <p className="small">Conversation: <code>{record.conversation_id}</code></p>}
          <pre className="communication-config">{JSON.stringify(record.session_config, null, 2)}</pre>
          <details><summary>Requested settings, sent session patch and browser audio</summary>
            <pre className="communication-config">{JSON.stringify({
              requested_settings: record.requested_config, sent_session_patch: record.session_update, browser_audio: record.browser_audio,
            }, null, 2)}</pre>
          </details>
        </div>}
      </div>
      <div className="card">
        <h2>Conversation</h2>
        {record?.route === "gpt_live"
          ? <p className="muted small">Continuous transcripts by speaker. Audio and speech can overlap; these are not turn boundaries.</p>
          : !transcripts.length && <p className="muted">Start a conversation and speak to see transcripts here.</p>}
        <div className="communication-transcript" aria-live="polite">
          {record?.route === "gpt_live" && (["user", "agent"] as const).map((speaker) => <article key={speaker}>
            <div className="small muted">{speaker === "user" ? "You" : "Agent"}</div><p>{liveTranscript(speaker)}</p>
          </article>)}
          {transcripts.map((event, i) => <article key={i}>
            <div className="small muted">{event.kind === "user_transcript" ? "You" : "Agent"}{event.backchannel ? " · backchannel (no interruption)" : ""} · {ms(event.t_ms)}</div>
            <p>{event.text}</p>
          </article>)}
        </div>
        {record?.events.filter((e) => e.kind === "tool_error" || e.kind === "tool_event").map((e, i) =>
          <p className={e.kind === "tool_error" ? "error-box" : "small muted"} key={i}>{e.text}</p>)}
      </div>
    </div>
    <div className="card">
      <div className="row"><h2>Saved conversations · A/B comparison</h2><button className="btn small" disabled={running} onClick={() => {
        api.conversations().then(setHistory).catch((e: Error) => setError(e.message));
      }}>Refresh saved sessions</button></div>
      <p className="small muted">Select another provider or change session experiments, then run another trial. Trial labels do not change settings. Different conversations are not a controlled benchmark.</p>
      <div className="communication-table"><table className="list">
        <thead><tr><th>Trial</th><th>Turn / noise settings</th><th>Status</th><th>Connect</th><th>First audio (avg)</th><th>Responses</th><th>Interruptions / backchannels</th><th>Input / output</th><th /></tr></thead>
        <tbody>{history.map((r) => <tr key={r.id}>
          <td>{r.variant || r.label}<div className="small muted">{r.variant && `${r.label} · `}{new Date(r.created_at * 1000).toLocaleString()}</div></td>
          <td className="small">{settingType(r.session_config.turn_detection)}<div className="muted">Noise: {r.session_config.noise_reduction_reported
            ? r.session_config.noise_reduction == null ? "none" : settingType(r.session_config.noise_reduction)
            : "not reported"}</div></td>
          <td>{r.status}{r.error && <div className="error-box">{r.error}</div>}</td>
          <td>{ms(r.connect_ms)}</td><td>{average(latencies(r))}</td><td>{r.route === "gpt_live" ? "—" : r.events.filter((e) => e.kind === "first_audio").length}</td>
          <td>{r.route === "gpt_live" ? "—" : `${r.interruptions} / ${r.events.filter((e) => e.backchannel).length}`}</td><td>{ms(r.input_audio_ms)} / {ms(r.output_audio_ms)}</td>
          <td><button className="btn small" disabled={running} onClick={() => { setRecord(r); setError(r.error); }}>View</button></td>
        </tr>)}</tbody>
      </table></div>
    </div>
  </section>;
}
