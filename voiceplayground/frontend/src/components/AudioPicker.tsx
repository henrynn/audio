import { useRef, useState } from "react";
import { api } from "../api";
import { bytes, ms } from "../format";
import type { AudioInfo, Sample } from "../types";
import { toWav16kMono, type WavProgress } from "../wav";

type PreparationProgress = {
  filename: string;
  stage: WavProgress["stage"] | "uploading" | "processing" | "metadata" | "complete";
  percent?: number;
  loaded?: number;
  total?: number | null;
};

const STAGE_LABELS: Record<PreparationProgress["stage"], string> = {
  reading: "Reading audio file",
  decoding: "Decoding audio",
  resampling: "Converting to 16 kHz mono",
  encoding: "Encoding WAV",
  uploading: "Uploading audio",
  processing: "Processing on server",
  metadata: "Reading audio duration",
  complete: "Audio ready",
};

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
  const [progress, setProgress] = useState<PreparationProgress | null>(null);
  const uploading = useRef(false);

  async function upload(file: File) {
    if (uploading.current) return;
    uploading.current = true;
    setBusy(true);
    setOver(false);
    setErr(null);
    setProgress({ filename: file.name, stage: props.convertToWav ? "reading" : "uploading" });
    try {
      const prepared = props.convertToWav
        ? await toWav16kMono(file, (update) => setProgress({ filename: file.name, ...update }))
        : file;
      setProgress({ filename: file.name, stage: "uploading" });
      const info = await api.upload(prepared, (update) => setProgress({
        filename: file.name, ...update,
        percent: update.stage === "uploading" && update.total
          ? Math.min(100, Math.floor(update.loaded / update.total * 100))
          : undefined,
      }));
      if (info.duration_ms == null) {
        setProgress({ filename: file.name, stage: "metadata" });
        info.duration_ms = await browserDuration(file);
      }
      props.onAudio(info);
      setProgress({ filename: file.name, stage: "complete", percent: 100 });
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      uploading.current = false;
      setBusy(false);
    }
  }

  return (
    <div className="stack">
      <div className="seg">
        <button disabled={busy} className={mode === "sample" ? "on" : ""} onClick={() => { setMode("sample"); setProgress(null); setErr(null); }}>Built-in sample</button>
        <button disabled={busy} className={mode === "upload" ? "on" : ""} onClick={() => setMode("upload")}>Upload file</button>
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
        <div
          className={`dropzone ${over ? "over" : ""} ${progress ? "has-progress" : ""}`}
          aria-busy={busy}
          onDragOver={(e) => { e.preventDefault(); if (!uploading.current) setOver(true); }}
          onDragLeave={() => setOver(false)}
          onDrop={(e) => {
            e.preventDefault();
            setOver(false);
            if (uploading.current) return;
            const f = e.dataTransfer.files[0];
            if (f) upload(f);
          }}
        >
          {progress && <PreparationStatus progress={progress} convert={!!props.convertToWav} failed={err !== null} />}
          {!busy && (
            <label className="upload-select">
              <input type="file" accept="audio/*,.wav,.mp3,.flac,.ogg,.opus,.m4a,.webm" hidden
                onChange={(e) => {
                  const file = e.target.files?.[0];
                  e.target.value = "";
                  if (file) upload(file);
                }} />
              {progress ? "Drop or click to choose another file"
                : "Drop an audio file here or click to choose (wav, mp3, flac, ogg, m4a, webm)"}
            </label>
          )}
        </div>
      )}
      {err && <div className="error-box" role="alert">{err}</div>}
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

function PreparationStatus({ progress: p, convert, failed }: {
  progress: PreparationProgress; convert: boolean; failed: boolean;
}) {
  const steps = convert ? ["Convert", "Upload", "Ready"] : ["Upload", "Ready"];
  const current = p.stage === "complete" || p.stage === "processing" || p.stage === "metadata" ? steps.length - 1
    : p.stage === "uploading" ? steps.length - 2 : 0;
  const label = failed ? "Audio preparation failed" : STAGE_LABELS[p.stage];
  return (
    <div className={`audio-preparation ${failed ? "failed" : ""} ${p.stage === "complete" && !failed ? "complete" : ""}`}>
      <ol className="preparation-steps" aria-label="Audio preparation steps">
        {steps.map((step, index) => {
          const done = index < current || (p.stage === "complete" && !failed);
          return (
            <li key={step} className={done ? "done" : index === current ? "active" : ""}
              aria-current={!done && index === current ? "step" : undefined}>
              <span className="step-marker" aria-hidden>{done ? "\u2713" : index + 1}</span>
              {step}
            </li>
          );
        })}
      </ol>
      <div className="preparation-filename" title={p.filename}>{p.filename}</div>
      <div className="preparation-heading">
        <span role="status">{label}</span>
        {!failed && p.percent != null && <span className="preparation-percent">{p.percent}%</span>}
      </div>
      {!failed && <progress max={100} value={p.percent} aria-label={label} />}
      {!failed && p.stage === "uploading" && p.loaded != null && (
        <div className="small muted">{p.loaded === 0 ? "0 B" : bytes(p.loaded)}{p.total != null && ` / ${bytes(p.total)}`} transferred</div>
      )}
      {!failed && p.stage === "processing" && (
        <div className="small muted">Upload finished. Waiting for the server to prepare your audio.</div>
      )}
    </div>
  );
}

function browserDuration(file: File): Promise<number | null> {
  return new Promise((resolve) => {
    const a = new Audio();
    a.preload = "metadata";
    const url = URL.createObjectURL(file);
    const finish = (duration: number | null) => { URL.revokeObjectURL(url); resolve(duration); };
    a.onloadedmetadata = () => finish(Number.isFinite(a.duration) ? a.duration * 1000 : null);
    a.onerror = () => finish(null);
    a.src = url;
  });
}
