import { CATCHUP_MAX_RATE, catchupRate, timeStretch } from "./stretch";

/* Browser audio for live sessions: microphone capture, paced file streaming, translated-speech playback.
   All PCM on the wire is mono 16-bit little-endian at 16 kHz, sent in 20 ms chunks (640 bytes). */

export const RATE = 16000;
const CHUNK = 320; // samples per 20 ms

function floatTo16(f: Float32Array): ArrayBuffer {
  const out = new Int16Array(f.length);
  for (let i = 0; i < f.length; i++) {
    const v = Math.max(-1, Math.min(1, f[i]));
    out[i] = v < 0 ? v * 0x8000 : v * 0x7fff;
  }
  return out.buffer;
}

/** Linear-interpolating resampler that keeps state between blocks. */
class Resampler {
  private pos = 0;
  private last = 0;
  constructor(private ratio: number) {} // in-rate / out-rate
  process(input: Float32Array): Float32Array {
    const out: number[] = [];
    while (this.pos < input.length) {
      const i = Math.floor(this.pos);
      const frac = this.pos - i;
      const a = i === 0 ? this.last : input[i - 1];
      const b = input[i];
      out.push(a + (b - a) * frac);
      this.pos += this.ratio;
    }
    this.pos -= input.length;
    this.last = input[input.length - 1] ?? this.last;
    return Float32Array.from(out);
  }
}

const WORKLET = `
class Tap extends AudioWorkletProcessor {
  process(inputs) { const ch = inputs[0] && inputs[0][0]; if (ch) this.port.postMessage(ch.slice(0)); return true; }
}
registerProcessor('tap', Tap);`;

export interface MicHandle {
  stop: () => void;
  level: () => number; // recent RMS 0..1
  setPaused: (p: boolean) => void;
  settings: MediaTrackSettings;
}

/** Captures mono PCM16; defaults preserve the arenas' 16 kHz / 20 ms wire format. */
export async function startMic(
  onChunk: (pcm: ArrayBuffer) => void,
  onError?: (message: string) => void,
  format: { sampleRate: number; chunkMs: number; noiseSuppression?: boolean } = { sampleRate: RATE, chunkMs: 20 },
): Promise<MicHandle> {
  if (!navigator.mediaDevices?.getUserMedia) {
    throw new Error("Microphone capture requires a supported browser on localhost or HTTPS.");
  }
  const stream = await navigator.mediaDevices.getUserMedia({
    audio: {
      channelCount: 1, echoCancellation: true,
      noiseSuppression: format.noiseSuppression ?? true, autoGainControl: true,
    },
  });
  const ctx = new AudioContext();
  const url = URL.createObjectURL(new Blob([WORKLET], { type: "application/javascript" }));
  try {
    await ctx.audioWorklet.addModule(url);
    await ctx.resume();
  } catch (error) {
    stream.getTracks().forEach((t) => t.stop());
    await ctx.close();
    URL.revokeObjectURL(url);
    throw error;
  }
  const src = ctx.createMediaStreamSource(stream);
  const tap = new AudioWorkletNode(ctx, "tap");
  const rs = new Resampler(ctx.sampleRate / format.sampleRate);
  const chunkSamples = Math.round(format.sampleRate * format.chunkMs / 1000);
  let buf: number[] = [];
  let rms = 0;
  let paused = false;
  tap.port.onmessage = (e: MessageEvent<Float32Array>) => {
    const f = rs.process(e.data);
    let s = 0;
    for (const v of f) s += v * v;
    rms = 0.8 * rms + 0.2 * Math.sqrt(s / Math.max(1, f.length));
    if (paused) return;
    for (const v of f) buf.push(v);
    while (buf.length >= chunkSamples) {
      onChunk(floatTo16(Float32Array.from(buf.slice(0, chunkSamples))));
      buf = buf.slice(chunkSamples);
    }
  };
  src.connect(tap);
  // keep the graph pulling without making the mic audible
  const mute = ctx.createGain();
  mute.gain.value = 0;
  tap.connect(mute).connect(ctx.destination);
  let stopped = false;
  for (const track of stream.getAudioTracks()) {
    track.onended = () => { if (!stopped) onError?.("Microphone disconnected or permission was revoked."); };
  }
  tap.onprocessorerror = () => onError?.("Microphone audio processing failed.");
  return {
    settings: stream.getAudioTracks()[0].getSettings(),
    stop: () => {
      if (stopped) return;
      stopped = true;
      tap.onprocessorerror = null;
      stream.getAudioTracks().forEach((t) => { t.onended = null; });
      tap.port.onmessage = null;
      src.disconnect();
      tap.disconnect();
      mute.disconnect();
      stream.getTracks().forEach((t) => t.stop());
      ctx.close();
      URL.revokeObjectURL(url);
    },
    level: () => Math.min(1, rms * 4),
    setPaused: (p) => {
      paused = p;
      if (p) buf = [];
    },
  };
}

/** Decodes an audio URL to 16 kHz mono PCM16. */
export async function loadPcm16(url: string): Promise<Int16Array> {
  const data = await (await fetch(url)).arrayBuffer();
  const decoded = await new AudioContext().decodeAudioData(data);
  const off = new OfflineAudioContext(1, Math.ceil(decoded.duration * RATE), RATE);
  const node = off.createBufferSource();
  node.buffer = decoded;
  node.connect(off.destination);
  node.start();
  const f = (await off.startRendering()).getChannelData(0);
  return new Int16Array(floatTo16(f));
}

export interface PacerHandle {
  pause: () => void;
  resume: () => void;
  stop: () => void;
  sentMs: () => number;
}

/** Sends a PCM buffer in 20 ms chunks at real-time pace (catching up if the timer fires late). */
export function paceFile(pcm: Int16Array, onChunk: (b: ArrayBuffer) => void, onEnd: () => void): PacerHandle {
  let k = 0;
  const total = Math.ceil(pcm.length / CHUNK);
  let start = performance.now();
  let pausedAt: number | null = null;
  let stopped = false;
  const tick = () => {
    if (stopped || pausedAt != null) return;
    const due = Math.min(total, Math.floor((performance.now() - start) / 20));
    while (k < due) {
      onChunk(pcm.slice(k * CHUNK, (k + 1) * CHUNK).buffer);
      k++;
    }
    if (k >= total) {
      stopped = true;
      window.clearInterval(id);
      onEnd();
    }
  };
  const id = window.setInterval(tick, 10);
  return {
    pause: () => { if (pausedAt == null) pausedAt = performance.now(); },
    resume: () => {
      if (pausedAt != null) {
        start += performance.now() - pausedAt;
        pausedAt = null;
      }
    },
    stop: () => { stopped = true; window.clearInterval(id); },
    sentMs: () => k * 20,
  };
}

/** Plays synthesized PCM16 @ 16 kHz chunks per engine; only the selected engine is audible.
    catchUp: while earlier speech is still queued, play new chunks faster (pitch preserved). */
export class TranslationPlayer {
  private ctx = new AudioContext({ sampleRate: RATE });
  private next = new Map<number, number>();
  selected: number | null = null;
  muted = false;
  catchUp = true;
  maxRate = CATCHUP_MAX_RATE;
  lastRate = 1;

  push(engine: number, pcm: ArrayBuffer) {
    if (this.muted || engine !== this.selected || pcm.byteLength < 2) return;
    const i16 = new Int16Array(pcm);
    const f = new Float32Array(i16.length);
    for (let i = 0; i < i16.length; i++) f[i] = i16[i] / 0x8000;
    const now = this.ctx.currentTime;
    const backlog = Math.max(0, (this.next.get(engine) ?? 0) - now);
    const rate = this.catchUp ? catchupRate(backlog, this.maxRate) : 1;
    const data = rate > 1 ? timeStretch(f, rate, RATE) : f;
    this.lastRate = rate;
    const buf = this.ctx.createBuffer(1, data.length, RATE);
    buf.getChannelData(0).set(data);
    const src = this.ctx.createBufferSource();
    src.buffer = buf;
    src.connect(this.ctx.destination);
    const at = Math.max(now + 0.02, this.next.get(engine) ?? 0);
    src.start(at);
    this.next.set(engine, at + buf.duration);
  }

  /** Seconds of translated speech still queued for the selected engine. */
  backlog(): number {
    if (this.selected == null) return 0;
    return Math.max(0, (this.next.get(this.selected) ?? 0) - this.ctx.currentTime);
  }

  select(engine: number | null) {
    this.selected = engine;
    this.next.clear();
  }

  resume() {
    return this.ctx.resume();
  }

  close() {
    this.ctx.close();
  }
}
