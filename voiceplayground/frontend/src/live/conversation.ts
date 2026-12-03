export interface CommunicationProvider {
  id: string;
  label: string;
  type: "foundry_voice_agent";
  project_endpoint: string;
  agent_name: string;
  problems: string[];
  experiment_group: string | null;
  noise_mode: SessionOptions["noise_reduction"] | null;
}

export interface ConversationEvent {
  kind: string;
  t_ms: number;
  text: string;
  item_id: string | null;
  response_id: string | null;
  latency_ms: number | null;
  backchannel: boolean;
}

export interface SessionOptions {
  turn_detection: "inherit" | "semantic";
  speech_start_detection: boolean;
  use_classifier: boolean;
  turn_taking_threshold: number;
  speaking_num_words: number;
  silent_num_words: number;
  acknowledgement_phrases: string[];
  interruption_phrases: string[];
  end_of_utterance_detection: boolean;
  eou_timeout_ms: number;
  noise_reduction: "inherit" | "none" | "azure_deep_noise_suppression" | "azure_deep_noise_suppression_headset" | "azure_personal_noise_suppression";
}

export const defaultSessionOptions: SessionOptions = {
  turn_detection: "inherit",
  speech_start_detection: true,
  use_classifier: true,
  turn_taking_threshold: 0.5,
  speaking_num_words: 3,
  silent_num_words: 1,
  acknowledgement_phrases: ["mm-hm", "uh-huh", "okay", "yeah", "right", "got it"],
  interruption_phrases: ["stop", "wait", "hold on"],
  end_of_utterance_detection: true,
  eou_timeout_ms: 1500,
  noise_reduction: "inherit",
};

export interface ConversationRecord {
  id: string;
  created_at: number;
  provider_id: string;
  label: string;
  variant: string;
  agent_name: string;
  status: "connecting" | "running" | "done" | "error" | "disconnected";
  conversation_id: string | null;
  connect_ms: number | null;
  duration_ms: number;
  input_audio_ms: number;
  output_audio_ms: number;
  interruptions: number;
  requested_config: Record<string, unknown>;
  session_update: Record<string, unknown>;
  browser_audio: Record<string, unknown>;
  session_config: Record<string, unknown>;
  events: ConversationEvent[];
  error: string | null;
}

/** Unstretched 24 kHz voice-agent playback; clear stops queued AND currently playing nodes. */
export class ConversationPlayer {
  private ctx = new AudioContext({ sampleRate: 24000 });
  private nodes = new Set<AudioBufferSourceNode>();
  private next = 0;
  private closed = false;

  resume() { return this.ctx.resume(); }

  isPlaying() { return this.nodes.size > 0; }

  push(pcm: ArrayBuffer) {
    if (this.closed || !pcm.byteLength) return;
    if (pcm.byteLength % 2) throw new Error("Incomplete PCM16 audio from the server.");
    const samples = new DataView(pcm);
    const buffer = this.ctx.createBuffer(1, pcm.byteLength / 2, 24000);
    const data = buffer.getChannelData(0);
    for (let i = 0; i < data.length; i++) data[i] = samples.getInt16(i * 2, true) / 32768;
    const node = this.ctx.createBufferSource();
    node.buffer = buffer;
    node.connect(this.ctx.destination);
    node.onended = () => { this.nodes.delete(node); node.disconnect(); };
    const at = Math.max(this.ctx.currentTime + 0.02, this.next);
    node.start(at);
    this.next = at + buffer.duration;
    this.nodes.add(node);
  }

  clear() {
    for (const node of this.nodes) {
      node.onended = null;
      node.stop();
      node.disconnect();
    }
    this.nodes.clear();
    this.next = 0;
  }

  close() {
    if (this.closed) return;
    this.closed = true;
    this.clear();
    void this.ctx.close().catch((error: unknown) => console.error("Could not close voice playback", error));
  }
}
