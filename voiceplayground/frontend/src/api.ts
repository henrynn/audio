import type { AudioInfo, EngineInfo, Normalization, RealtimeOptions, Run, RunSummary, Sample } from "./types";
import type { CommunicationProvider, ConversationRecord } from "./live/conversation";

async function j<T>(res: Response, requestUrl = res.url): Promise<T> {
  if (res.status === 401 && requestUrl.includes("/api/")) {
    location.href = `/login?next=${encodeURIComponent(location.pathname + location.hash)}`; // session expired
  }
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`;
    try {
      const body = await res.json();
      msg = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail ?? body);
    } catch {
      /* not json */
    }
    throw new Error(msg);
  }
  return res.json() as Promise<T>;
}

export type UploadProgress =
  | { stage: "uploading"; loaded: number; total: number | null }
  | { stage: "processing" };

export const api = {
  communicationProviders: () => fetch("/api/communication/providers").then(j<CommunicationProvider[]>),
  conversations: () => fetch("/api/communication/sessions").then(j<ConversationRecord[]>),
  communicationWsUrl: () => `${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/api/communication/ws`,
  health: () => fetch("/api/health").then(j<{ ok: boolean; config: string; engines: number; config_errors: string[]; mock: boolean; login?: boolean }>),
  engines: (mode = "batch") => fetch(`/api/engines?mode=${mode}`).then(j<EngineInfo[]>),
  reloadEngines: () => fetch("/api/engines/reload", { method: "POST" }).then(j<{ engines: number; config_errors: string[] }>),
  probe: () => fetch("/api/resources/probe").then(j<Record<string, { ok: boolean; status?: number; problems: string[]; note?: string }>>),
  samples: () => fetch("/api/samples").then(j<Sample[]>),
  upload: (file: File, onProgress?: (progress: UploadProgress) => void) => {
    const fd = new FormData();
    fd.append("file", file);
    if (!onProgress) return fetch("/api/audio", { method: "POST", body: fd }).then(j<AudioInfo>);
    return new Promise<AudioInfo>((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open("POST", "/api/audio");
      xhr.upload.onprogress = (event) => onProgress({
        stage: "uploading", loaded: event.loaded, total: event.lengthComputable ? event.total : null,
      });
      xhr.upload.onload = () => onProgress({ stage: "processing" });
      xhr.onerror = () => reject(new Error("Upload failed. Check your connection and try again."));
      xhr.onabort = () => reject(new Error("Upload canceled."));
      xhr.onload = () => {
        if (xhr.status === 0) {
          reject(new Error("Upload failed: no response from the server."));
          return;
        }
        const response = new Response(xhr.responseText || null, { status: xhr.status, statusText: xhr.statusText });
        j<AudioInfo>(response, xhr.responseURL || "/api/audio").then(resolve, reject);
      };
      xhr.send(fd);
    });
  },
  audioUrl: (id: string) => `/api/audio/${encodeURIComponent(id)}`,
  createBatchRun: (body: {
    audio_id: string;
    reference: string;
    engines: { engine_id: string; params: Record<string, unknown>; alias?: string }[];
    normalization: Normalization;
    repeats: number;
    concurrency: string;
  }) =>
    fetch("/api/batch/runs", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }).then(j<Run>),
  createRealtimeRun: (body: {
    audio_id: string;
    reference: string;
    engines: { engine_id: string; params: Record<string, unknown>; alias?: string }[];
    normalization: Normalization;
    options: RealtimeOptions;
  }) =>
    fetch("/api/realtime/runs", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }).then(j<Run>),
  control: (id: string, action: "pause" | "resume" | "stop") =>
    fetch(`/api/runs/${id}/control`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ action }) })
      .then(j<{ action: string; paused: boolean; stop: boolean }>),
  snapshot: (id: string) => fetch(`/api/runs/${id}/snapshot`).then(j<Run>),
  eventsUrl: (id: string) => `/api/runs/${id}/events`,
  run: (id: string) => fetch(`/api/runs/${id}`).then(j<Run>),
  runs: () => fetch("/api/runs").then(j<RunSummary[]>),
  rescore: (id: string, reference: string, normalization: Normalization, reference_translation?: string) =>
    fetch(`/api/runs/${id}/rescore`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ reference, normalization, reference_translation }),
    }).then(j<Run>),
  evaluate: (id: string, asr_bleu = true, llm_judge = true) =>
    fetch(`/api/runs/${id}/evaluate`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ asr_bleu, llm_judge }),
    }).then(j<Run>),
  outputUrl: (id: string, idx: number) => `/api/runs/${id}/output/${idx}.wav`,
  liveWsUrl: () => `${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/api/live/ws`,
  deleteRun: (id: string) => fetch(`/api/runs/${id}`, { method: "DELETE" }).then(j<unknown>),
  exportUrl: (id: string) => `/api/runs/${id}/export.csv`,
};
