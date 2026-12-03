import { useEffect, useRef, useState } from "react";
import { api } from "../api";
import { ms } from "../format";
import { startMic, type MicHandle } from "../live/audio";
import { ConversationPlayer, defaultSessionOptions, type SessionOptions, type CommunicationProvider, type ConversationRecord, type ConversationEvent } from "../live/conversation";
import "./communication.css";

type State = "idle" | "connecting" | "listening" | "speaking" | "stopping";

function settingType(value: unknown): string {
  return value && typeof value === "object" && "type" in value && typeof value.type === "string"
    ? value.type : "not reported";
}

export function LiveCommunication() {
  const [providers, setProviders] = useState<CommunicationProvider[]>([]);
  const [providerId, setProviderId] = useState("");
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
      setProviderId(items.find((p) => !p.problems.length)?.id ?? items[0]?.id ?? "");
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

  async function start() {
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
        provider_id: providerId, variant,
        session_options: {
          ...options,
          acknowledgement_phrases: options.acknowledgement_phrases.map((p) => p.trim()).filter(Boolean),
          interruption_phrases: options.interruption_phrases.map((p) => p.trim()).filter(Boolean),
        },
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
            if (message.data.byteLength < 4) throw new Error("Invalid voice audio frame.");
            const epoch = new DataView(message.data).getUint32(0, true);
            if (epoch === generation.current) player.current?.push(message.data.slice(4));
            setState((cur) => cur === "stopping" ? cur : "speaking");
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

  const provider = providers.find((p) => p.id === providerId);
  const noiseProfiles = providers.filter((p) => p.experiment_group && p.experiment_group === provider?.experiment_group);
  const running = state !== "idle";
  const transcripts = record?.events.filter((e) => ["user_transcript", "agent_transcript"].includes(e.kind)) ?? [];
  const latencies = (r: ConversationRecord) => r.events.flatMap((e) => e.kind === "first_audio" && e.latency_ms != null ? [e.latency_ms] : []);
  const average = (values: number[]) => values.length ? ms(values.reduce((a, b) => a + b, 0) / values.length) : "—";

  return <section className="communication">
    <div className="topbar"><b>Live Communication</b><span className="muted small">Hands-free voice agents · one conversation at a time · A/B comparison</span></div>
    <div className="layout">
      <div>
        <div className="card">
          <h2>Connection</h2>
          <label className="field">Voice technology
            <select value={providerId} disabled={running} onChange={(e) => setProviderId(e.target.value)}>
              {!providers.length && <option value="">No communication providers configured</option>}
              {providers.map((p) => <option key={p.id} value={p.id}>{p.label}</option>)}
            </select>
          </label>
          {provider && <p className="small muted">{provider.agent_name}<br />{provider.project_endpoint}</p>}
          {provider?.problems.map((problem) => <p className="error-box" key={problem}>{problem}</p>)}
          <label className="field">Trial label (for A/B notes, not a session override)
            <input type="text" maxLength={100} disabled={running} value={variant} onChange={(e) => setVariant(e.target.value)} placeholder="e.g. Baseline · short answers" />
          </label>
          <p className="small muted">By default all settings are inherited from the selected Foundry Agent. Live controls never create or modify Agent versions. Dedicated turn-test providers are preconfigured copies; the original Agent remains unchanged.</p>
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
              <label className="row"><input type="checkbox" checked={browserNoiseSuppression}
                onChange={(e) => setBrowserNoiseSuppression(e.target.checked)} />Browser noise suppression</label>
              <p className="small muted">Disable browser noise suppression for service-noise comparisons and keep it identical across trials. Browser echo cancellation and auto gain remain requested. Reported device settings are saved; an unreported value is unknown.</p>
              <button className="btn small" onClick={() => setOptions(defaultSessionOptions)}>Reset service overrides</button>
            </fieldset>
          </details>
          <div className="row">
            <button className="btn primary" disabled={running || !provider || !!provider.problems.length} onClick={start}>Start conversation</button>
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
          <p className="small muted">First audio = backend-observed speech-stopped → first response audio. It excludes speaker playback and is not end-to-end conversational latency.</p>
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
        {!transcripts.length && <p className="muted">Start a conversation and speak. Final user and agent transcripts appear here when emitted by the configured agent.</p>}
        <div className="communication-transcript" aria-live="polite">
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
          <td>{r.variant || r.label}<div className="small muted">{new Date(r.created_at * 1000).toLocaleString()}</div></td>
          <td className="small">{settingType(r.session_config.turn_detection)}<div className="muted">Noise: {r.session_config.noise_reduction_reported
            ? r.session_config.noise_reduction == null ? "none" : settingType(r.session_config.noise_reduction)
            : "not reported"}</div></td>
          <td>{r.status}{r.error && <div className="error-box">{r.error}</div>}</td>
          <td>{ms(r.connect_ms)}</td><td>{average(latencies(r))}</td><td>{r.events.filter((e) => e.kind === "first_audio").length}</td>
          <td>{r.interruptions} / {r.events.filter((e) => e.backchannel).length}</td><td>{ms(r.input_audio_ms)} / {ms(r.output_audio_ms)}</td>
          <td><button className="btn small" disabled={running} onClick={() => { setRecord(r); setError(r.error); }}>View</button></td>
        </tr>)}</tbody>
      </table></div>
    </div>
  </section>;
}
