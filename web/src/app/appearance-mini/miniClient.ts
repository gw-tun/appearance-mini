export const miniApi = "/api/appearance-mini";

export type DemoInfo = {
  title: string;
  camera_key: string;
  text_query: string;
  on_demand_query: string;
  labeled_crops: number;
};

export type Clock = "recorded" | "ingest" | "capture";

export type Query = {
  attributes?: string[];
  appearance_image_id?: string;
  recording_id?: string;
  camera_key?: string;
  since?: string;
  until?: string;
  clock: Clock;
  offset?: number;
};

export type Recording = {
  id: string;
  name: string;
  camera_key: string;
  duration_seconds: number;
  recorded_start: string | null;
};

export type ImportRun = {
  run_id: string;
  recording_id: string;
  state: string;
  stop_requested: boolean;
  retry_crops: boolean;
  index_finished_at: string | null;
  name: string;
  duration_seconds: number;
  decoded_seconds: number;
  pending: number;
  ready: number;
  failed: number;
  error: string | null;
};

export type Library = { recordings: Recording[]; runs: ImportRun[] };

export type Hit = {
  id: number;
  run_id: string;
  track_key: number;
  object_class: string;
  name: string;
  camera_key: string;
  score: number;
  media_start: number;
  media_end: number;
  media_seconds: number;
  indexed_at: string;
  recorded_at: string | null;
  legacy_capture_at: string | null;
  folded_ids?: number[];
};

export type Point = Hit & { x: number; y: number };

export type Results = {
  hits: Hit[];
  more: boolean;
  approximate: boolean;
  coverage: { embedded: number; tracked: number };
};

export type Observation = {
  id: string;
  track_key: number;
  object_class: string;
  score: number;
  recorded_at: string;
  media_seconds: number;
};

export type Job = {
  id: string;
  state: string;
  stop_requested: boolean;
  error: string | null;
  progress: { parts?: number; done?: number; media_seconds?: number; recording?: string };
  counts: Record<string, number>;
  threshold: number | null;
  default_minimum_score: number | null;
  results: Observation[];
  more: boolean;
};

export async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${miniApi}${path}`, { cache: "no-store", ...init });
  const body = await response.json();
  if (!response.ok) {
    const detail = body.detail;
    throw new Error(typeof detail === "string" ? detail :
      Array.isArray(detail) ? detail.map(issue => issue.msg).join(" ") : "Appearance Mini could not complete the request.");
  }
  return body as T;
}

export function post<T>(path: string, data?: object) {
  return request<T>(path, {
    method: "POST",
    ...(data ? { headers: { "Content-Type": "application/json" }, body: JSON.stringify(data) } : {}),
  });
}

export const panel = "rounded-xl border border-border bg-surface p-5";
export const field = "w-full rounded-lg border border-border bg-field px-3 py-2 text-sm";
export const button = "rounded-lg border border-border px-3 py-2 text-sm font-medium disabled:opacity-45";
export const primary = `${button} border-emerald-700 bg-emerald-700 text-white hover:bg-emerald-800`;

export function message(cause: unknown) {
  return cause instanceof Error ? cause.message : "Appearance Mini is unavailable.";
}

export function timestamp(value: string | null, localClock = false) {
  if (!value) return "Time unavailable";
  return localClock ? value.replace("T", " ") : new Date(value).toLocaleString();
}

export function localDateTime(value: Date) {
  return new Date(value.getTime() - value.getTimezoneOffset() * 60_000).toISOString().slice(0, 19);
}

export function mediaTime(seconds: number) {
  const whole = Math.floor(seconds);
  return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, "0")}`;
}
