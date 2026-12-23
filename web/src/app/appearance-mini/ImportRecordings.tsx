"use client";

import { useState } from "react";
import { button, field, mediaTime, message, panel, post, primary, request, type DemoInfo, type Library, type Recording } from "./miniClient";

const running = new Set(["queued", "indexing", "appearance"]);

type SelectedRecording = {
  key: number;
  file: File;
  start: string;
  recording?: Recording;
  error?: string;
};

export function ImportRecordings({ library, refresh, demo, onSearch }: {
  library: Library; refresh: () => Promise<void>; demo?: DemoInfo; onSearch: () => void;
}) {
  const [selected, setSelected] = useState<SelectedRecording[]>([]);
  const [camera, setCamera] = useState("Camera 1");
  const [zone, setZone] = useState(Intl.DateTimeFormat().resolvedOptions().timeZone);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");

  async function run(label: string, work: () => Promise<void>) {
    setBusy(label);
    setError("");
    try {
      await work();
      await refresh();
    } catch (cause) {
      setError(message(cause));
    } finally {
      setBusy("");
    }
  }

  const unstaged = selected.filter(item => !item.recording);
  const stagedIds = selected.flatMap(item => item.recording ? [item.recording.id] : []);
  const batch = selected.length > 1;

  function updateSelected(key: number, changes: Partial<SelectedRecording>) {
    setSelected(current => current.map(item => item.key === key ? { ...item, ...changes } : item));
  }

  async function stage() {
    for (const item of unstaged) {
      const form = new FormData();
      form.append("file", item.file);
      form.append("camera_key", camera.trim());
      if (item.start) {
        form.append("recorded_start", item.start);
        form.append("recording_timezone", zone.trim());
      }
      updateSelected(item.key, { error: undefined });
      try {
        const recording = await request<Recording>("/uploads?staged=true", { method: "POST", body: form });
        updateSelected(item.key, { recording });
      } catch (cause) {
        updateSelected(item.key, { error: message(cause) });
      }
    }
  }

  function startImport(ids: string[]) {
    return run("queueing", async () => {
      await post("/ingestion/runs", { inputs: ids.map(upload_id => ({ upload_id })) });
      setSelected(current => current.filter(item => !item.recording || !ids.includes(item.recording.id)));
    });
  }

  return <div className="grid gap-5 lg:grid-cols-[320px_1fr]">
    {demo ? <section className={`${panel} h-fit space-y-4`}>
      <h2 className="text-lg font-semibold">Load sample footage</h2>
      <p className="text-sm text-muted">{demo.title} · 36 seconds · {demo.labeled_crops} labeled crops</p>
      <p className="text-sm">Load the video and embed its labeled object crops. Then search using text or a reference photo.</p>
      {library.runs.length === 0 ? <button type="button" className={primary} disabled={!!busy}
        onClick={() => void run("demo", async () => { await post("/demo/load"); })}>
        {busy === "demo" ? "Loading sample…" : "Load demo footage"}
      </button> : <button type="button" className={primary} disabled={!library.runs.some(item => item.state === "completed")}
        onClick={onSearch}>Open indexed search</button>}
      <p className="text-xs text-muted">Big Buck Bunny © 2008 Blender Foundation · CC BY 3.0</p>
      {error && <p role="alert" className="text-sm text-red-500">{error}</p>}
    </section> : <form className={`${panel} h-fit space-y-4`} onSubmit={event => {
      event.preventDefault();
      void run("staging", stage);
    }}>
      <h2 className="text-lg font-semibold">Add recording</h2>
      <label className="block space-y-1 text-sm font-medium">
        <span>MP4 files</span>
        <input className={field} type="file" accept="video/mp4,.mp4" multiple disabled={!!busy}
          onChange={event => {
            const files = Array.from(event.target.files ?? []);
            if (files.length) setSelected(files.map((file, key) => ({ key, file, start: "" })));
            event.target.value = "";
          }} />
      </label>
      <label className="block space-y-1 text-sm font-medium">
        <span>Camera</span>
        <input className={field} value={camera} required maxLength={256} disabled={!!busy}
          onChange={event => setCamera(event.target.value)} />
      </label>
      {batch && <p className="text-xs text-muted">The camera and time zone apply to files staged together. Each file can have its own start time.</p>}
      {selected.length > 0 && <ol aria-label="Selected recordings" className="max-h-96 space-y-2 overflow-auto">
        {selected.map(item => <li key={item.key} className="space-y-2 rounded-lg border border-border p-3">
          <h3 className="break-all text-sm font-medium">{item.file.name}</h3>
          <label className="block space-y-1 text-sm">
            <span>Recorded start <span className="text-muted">(optional)</span></span>
            <input aria-label={batch ? `Recorded start for ${item.file.name}` : undefined}
              className={field} type="datetime-local" step="1" value={item.start} disabled={!!busy || !!item.recording}
              onChange={event => updateSelected(item.key, { start: event.target.value })} />
          </label>
          {item.recording && <p className="text-xs text-muted">Ready to ingest</p>}
          {item.error && <p role="alert" className="text-xs text-red-500">{item.error}</p>}
        </li>)}
      </ol>}
      {unstaged.some(item => item.start) && <label className="block space-y-1 text-sm font-medium">
        <span>Recording time zone</span>
        <input className={field} value={zone} required disabled={!!busy} onChange={event => setZone(event.target.value)} />
      </label>}
      <div className="flex flex-wrap items-center gap-2">
        {unstaged.length > 0 && <button className={stagedIds.length ? button : primary} disabled={!!busy}>
          {busy === "staging" ? "Staging…" : unstaged.some(item => item.error) ? "Retry failed uploads" :
            batch ? "Stage recordings" : "Stage recording"}
        </button>}
        {stagedIds.length > 0 && <button className={primary} type="button" disabled={!!busy}
          onClick={() => void startImport(stagedIds)}>
          {busy === "queueing" ? "Queueing…" : batch ? `Start ingestion (${stagedIds.length})` : "Start ingestion"}
        </button>}
      </div>
      {stagedIds.length > 0 && <p role="status" className="text-sm text-muted">
        {stagedIds.length} of {selected.length} selected files ready to ingest.
      </p>}
      {error && <p role="alert" className="text-sm text-red-500">{error}</p>}
    </form>}
    <section className={`${panel} space-y-3`}>
      <h2 className="text-lg font-semibold">Recording library</h2>
      {!library.recordings.length && <p className="text-sm text-muted">{demo ? "Load the sample to begin." : "Stage an MP4 to begin."}</p>}
      {library.recordings.map(recording => {
        const item = library.runs.find(row => row.recording_id === recording.id);
        const active = item && (running.has(item.state) || item.retry_crops);
        return <article key={recording.id} className="rounded-lg border border-border p-4">
          <div className="flex flex-wrap justify-between gap-2">
            <div><h3 className="break-all text-sm font-semibold">{recording.name}</h3>
              <p className="mt-1 text-xs text-muted">{recording.camera_key} · {mediaTime(recording.duration_seconds)}</p></div>
            <p className="h-fit rounded-full bg-default px-2.5 py-1 text-xs font-medium capitalize">
              {item?.stop_requested && active ? "Stopping…" : item?.retry_crops || item?.state === "appearance"
                ? "Embedding appearance" : item?.state ?? "Staged"}</p>
          </div>
          {item && <div className="mt-3 text-sm">
            <dl className="flex flex-wrap gap-x-5 gap-y-1 text-xs text-muted">
              <div><dt className="inline">Indexed </dt><dd className="inline tabular-nums">{mediaTime(item.decoded_seconds)}</dd></div>
              <div><dt className="inline">Ready </dt><dd className="inline tabular-nums">{item.ready}</dd></div>
              <div><dt className="inline">Pending </dt><dd className="inline tabular-nums">{item.pending}</dd></div>
              <div><dt className="inline">Failed </dt><dd className="inline tabular-nums">{item.failed}</dd></div>
            </dl>
            {item.error && <p className="mt-2 text-red-500">{item.error}</p>}
          </div>}
          <div className="mt-3 flex flex-wrap gap-2">
            {!item && <button type="button" className={button} disabled={!!busy} onClick={() => void startImport([recording.id])}>Start ingestion</button>}
            {item && active && !item.stop_requested && <button className={button} disabled={!!busy} onClick={() => void run(item.run_id, async () => {
              await post(`/ingestion/runs/${item.run_id}/stop`);
            })}>Stop</button>}
            {item && !active && ["failed", "interrupted", "stopped"].includes(item.state) &&
              <button className={button} disabled={!!busy} onClick={() => void run(item.run_id, async () => {
                await post(`/ingestion/runs/${item.run_id}/resume`);
              })}>Resume import</button>}
            {item && !active && item.failed > 0 && <button className={button} disabled={!!busy} onClick={() => void run(item.run_id, async () => {
              await post(`/appearance/${recording.id}/retry`);
            })}>Retry appearance</button>}
          </div>
        </article>;
      })}
    </section>
  </div>;
}
