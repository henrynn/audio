import { useState } from "react";
import { api } from "../api";
import { bytes, ms } from "../format";
import type { AudioInfo, Sample } from "../types";
import { toWav16kMono } from "../wav";

export function AudioPicker(props: {
  samples: Sample[];
  audio: AudioInfo | null;
  onAudio: (a: AudioInfo | null, reference?: string) => void;
  /** Realtime needs PCM WAV: convert in the browser before upload. */
  convertToWav?: boolean;
}) {
  const [mode, setMode] = useState<"sample" | "upload">("sample");
  const [over, setOver] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  async function upload(file: File) {
    setBusy(true);
    setErr(null);
    try {
      const info = await api.upload(props.convertToWav ? await toWav16kMono(file) : file);
      if (info.duration_ms == null) info.duration_ms = await browserDuration(file);
      props.onAudio(info);
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="stack">
      <div className="seg">
        <button className={mode === "sample" ? "on" : ""} onClick={() => setMode("sample")}>Built-in sample</button>
        <button className={mode === "upload" ? "on" : ""} onClick={() => setMode("upload")}>Upload file</button>
      </div>
      {mode === "sample" ? (
        <select
          value={props.audio?.id.startsWith("sample:") ? props.audio.id : ""}
          onChange={(e) => {
            const s = props.samples.find((x) => x.id === e.target.value);
            props.onAudio(s ?? null, s?.reference);
          }}
        >
          <option value="">Choose a sample…</option>
          {props.samples.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
        </select>
      ) : (
        <label
          className={`dropzone ${over ? "over" : ""}`}
          onDragOver={(e) => { e.preventDefault(); setOver(true); }}
          onDragLeave={() => setOver(false)}
          onDrop={(e) => {
            e.preventDefault();
            setOver(false);
            const f = e.dataTransfer.files[0];
            if (f) upload(f);
          }}
        >
          <input type="file" accept="audio/*,.wav,.mp3,.flac,.ogg,.opus,.m4a,.webm" hidden
            onChange={(e) => e.target.files?.[0] && upload(e.target.files[0])} />
          {busy
            ? props.convertToWav ? "Converting to 16 kHz WAV and uploading…" : "Uploading…"
            : "Drop an audio file here or click to choose (wav, mp3, flac, ogg, m4a, webm)"}
        </label>
      )}
      {err && <div className="error-box">{err}</div>}
      {props.audio && (
        <div className="stack">
          <audio controls src={api.audioUrl(props.audio.id)} />
          <span className="small muted">
            {props.audio.name} · {props.audio.duration_ms ? ms(props.audio.duration_ms) : "duration unknown"} · {bytes(props.audio.size)}
            {props.audio.size > 25 * 1024 * 1024 && " · over 25 MB: Azure OpenAI engines will reject it"}
          </span>
        </div>
      )}
    </div>
  );
}

function browserDuration(file: File): Promise<number | null> {
  return new Promise((resolve) => {
    const a = new Audio();
    a.preload = "metadata";
    a.onloadedmetadata = () => resolve(Number.isFinite(a.duration) ? a.duration * 1000 : null);
    a.onerror = () => resolve(null);
    a.src = URL.createObjectURL(file);
  });
}
