export interface ParamSpec {
  name: string;
  type: "string" | "bool" | "enum" | "list" | "int";
  default?: unknown;
  options?: unknown[];
  help?: string;
}

export interface EngineInfo {
  id: string;
  label: string;
  type: string;
  mode: string;
  description: string;
  resource: string | null;
  region: string | null;
  auth: string | null;
  deployment: string | null;
  mock: boolean;
  problems: string[];
  params: ParamSpec[];
  defaults: Record<string, unknown>;
}

export interface Sample {
  id: string; // audio id, "sample:<sample_id>"
  sample_id: string;
  name: string;
  language: string;
  reference: string;
  translations?: Record<string, string>;
  duration_ms: number | null;
  size: number;
  mime: string;
}

export interface AudioInfo {
  id: string;
  name: string;
  size: number;
  mime: string;
  duration_ms: number | null;
}

export interface Normalization {
  lowercase: boolean;
  remove_punctuation: boolean;
  nfkc: boolean;
  remove_fillers: boolean;
  extra_fillers: string[];
  tokenizer: "auto" | "word" | "char";
}

export interface Stats {
  n: number;
  mean: number;
  p50: number;
  p90: number;
  min: number;
  max: number;
  std: number;
}

export type Op = [string, string | null, string | null];

export interface Accuracy {
  metric: "WER" | "CER" | "MER";
  prefix?: boolean;
  ref_tokens_total?: number;
  error_rate: number | null;
  cer: number | null;
  hits: number;
  subs: number;
  dels: number;
  ins: number;
  ref_tokens: number;
  hyp_tokens: number;
  ops: Op[];
}

export interface EngineMetrics {
  attempts_ok: number;
  attempts_total: number;
  text?: string;
  detected_locales?: string[];
  speakers?: number | null;
  diarization?: {
    speakers_detected: number; labels: string[];
    speakers_reference?: number; speaker_confusion?: number; mapping?: Record<string, string>;
    turns_correct?: number; turns_total?: number;
  };
  has_word_timestamps?: boolean;
  accuracy?: Accuracy;
  error_rate_stats?: Stats;
  latency?: Partial<Record<LatencyKey, Stats>>;
  rtf?: Stats;
  audio_duration_ms?: number;
  // realtime
  errors?: string[];
  finals?: number;
  partials?: number;
  revisions?: number;
  truncated?: boolean;
  // translation
  source_text?: string;
  translation?: string;
  source_transcript?: boolean;
  segments?: number;
  segment_timing?: "service" | "vad";
  detected_languages?: string[];
  quality?: { bleu: number; chrf: number; bleu_tokenizer: string };
  evaluation?: {
    asr_text?: string; asr_bleu?: number; asr_chrf?: number; tts_wer?: number;
    gemba_da?: number; gemba_segments?: number; judge?: string; asr_error?: string; judge_error?: string; error?: string;
  };
  output_audio_ms?: number;
  speech_ratio?: number;
  normalized_erasure?: number;
  tgt_partials?: number;
  audio_streaming?: "continuous" | "per-segment";
  sentences?: { seg: number | null; text: string; final_at_ms: number; ref_wall_ms?: number;
    text_ms?: number; audio_at_ms?: number; audio_ms?: number; heard_at_ms?: number; heard_ms?: number;
    heard_catchup_ms?: number;
    punctuation?: boolean; merged?: boolean }[];
}

export type LatencyKey =
  | "e2e_ms" | "ttfb_ms" | "upload_ms" | "first_token_ms" // batch
  | "ttft_ms" | "final_ms" | "connect_ms" | "first_text_ms" // realtime (+ e2e_ms)
  | "start_text_ms" | "start_audio_ms" | "segment_text_ms" | "segment_audio_ms"
  | "al_ms" | "laal_ms" | "end_offset_ms" | "segment_heard_ms"
  | "segment_heard_catchup_ms" | "end_offset_catchup_ms"; // translation

export interface RtEvent {
  kind: "connected" | "partial" | "final" | "error" | "closed" | "tgt_partial" | "tgt_final" | "audio_start" | "audio_end";
  t_ms: number;
  text: string;
  seg_start_ms: number | null;
  seg_end_ms: number | null;
  seg?: number | null;
  audio_ms?: number | null;
  lang?: string | null;
  speaker?: string | null;
}

export interface RealtimeOptions {
  chunk_ms: number;
  speed: number;
  commit_mode: "vad" | "interval" | "end";
  commit_delay_ms: number;
  interval_ms: number;
  tail_timeout_ms: number;
}

export interface RealtimeSession {
  options: RealtimeOptions;
  audio_ms: number;
  sample_rate: number;
  vad_segments: [number, number][];
  commits: [number, number][];
  onset_ms: number | null;
  send_times: number[];
  started: boolean;
  sent_audio_ms: number;
  paused: boolean;
  pauses: [number, number | null][];
  stopped_at_ms: number | null;
  chunk_ends?: number[];
  source?: string;
}

export interface TranslationSpec {
  source_language: string;
  target_language: string;
  reference_translation: string;
  evaluation: Record<string, unknown>;
}

export interface Attempt {
  index: number;
  status: Status;
  error: string | null;
  result: {
    text: string;
    detected_locales: string[];
    timings: Record<string, number | null>;
    request_summary: Record<string, unknown>;
    http_status: number | null;
    segments?: { text: string; start_ms: number | null; end_ms: number | null; speaker: string | null }[];
  } | null;
  rt: { events: RtEvent[]; sample_rate: number | null; request_summary: Record<string, unknown> } | null;
}

export type Status = "pending" | "running" | "done" | "error";

export interface EngineRun {
  key: string;
  engine_id: string;
  label: string;
  params: Record<string, unknown>;
  status: Status;
  attempts: Attempt[];
  metrics: EngineMetrics | null;
}

export interface Run {
  id: string;
  created_at: number;
  mode: string;
  status: Status;
  audio: AudioInfo;
  reference: string;
  normalization: Normalization;
  repeats: number;
  concurrency: string;
  engines: EngineRun[];
  realtime: RealtimeSession | null;
  translation?: TranslationSpec | null;
}

export interface RunSummary {
  id: string;
  mode: "batch" | "realtime" | "translate";
  created_at: number;
  status: Status;
  audio_name: string;
  has_reference: boolean;
  repeats: number;
  engines: { key: string; label: string; status: Status; metric: string | null; error_rate: number | null; e2e_p50: number | null; ttft: number | null; bleu?: number | null; start_audio?: number | null }[];
}

export const DEFAULT_NORMALIZATION: Normalization = {
  lowercase: true,
  remove_punctuation: true,
  nfkc: true,
  remove_fillers: false,
  extra_fillers: [],
  tokenizer: "auto",
};

export const DEFAULT_RT_OPTIONS: RealtimeOptions = {
  chunk_ms: 20,
  speed: 1,
  commit_mode: "vad",
  commit_delay_ms: 300,
  interval_ms: 3000,
  tail_timeout_ms: 20000,
};
