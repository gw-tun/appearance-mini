"use client";

import { useEffect, useRef, useState } from "react";
import {
  button, field, localDateTime, mediaTime, message, miniApi, panel, post, primary, request, timestamp,
  type DemoInfo, type Job, type Observation, type Recording,
} from "./miniClient";

export function OnDemandAppearance({ recordings, initialJob, demo }: { recordings: Recording[]; initialJob?: string; demo?: DemoInfo }) {
  const cameras = [...new Set(recordings.filter(recording => recording.recorded_start).map(recording => recording.camera_key))];
  const [camera, setCamera] = useState("");
  const [since, setSince] = useState("");
  const [until, setUntil] = useState("");
  const [description, setDescription] = useState("");
  const [jobId, setJobId] = useState(initialJob ?? "");
  const [job, setJob] = useState<Job>();
  const [score, setScore] = useState("");
  const [cutoff, setCutoff] = useState("default");
  const [offset, setOffset] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [selected, setSelected] = useState<Observation>();
  const submission = useRef<{ key: string; id: string } | undefined>(undefined);

  useEffect(() => {
    if (!jobId) return;
    let stop = false;
    let timer: number | undefined;
    const controller = new AbortController();
    async function poll() {
      try {
        const state = await request<Job>(`/search/jobs/${jobId}?minimum_score=${encodeURIComponent(cutoff)}&offset=${offset}`,
          { signal: controller.signal });
        if (stop) return;
        setJob(state);
        if (["queued", "processing", "draining"].includes(state.state)) timer = window.setTimeout(poll, 1250);
      } catch (cause) {
        if (stop) return;
        setError(message(cause));
        timer = window.setTimeout(poll, 3000);
      }
    }
    void poll();
    return () => {
      stop = true;
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [jobId, cutoff, offset]);

  async function start() {
    setBusy(true);
    setError("");
    try {
      const payload = { channel_id: camera, start_utc: new Date(since).toISOString(),
        end_utc: new Date(until).toISOString(), query: description.trim() };
      const key = JSON.stringify(payload);
      if (submission.current?.key !== key) submission.current = { key, id: crypto.randomUUID() };
      const fresh = await post<Job>("/search/jobs", { ...payload, submission_id: submission.current.id });
      setCutoff("default");
      setOffset(0);
      setSelected(undefined);
      setJob(fresh);
      setJobId(fresh.id);
      const url = new URL(window.location.href);
      url.searchParams.set("job", fresh.id);
      window.history.replaceState(null, "", url);
    } catch (cause) {
      setError(message(cause));
    } finally {
      setBusy(false);
    }
  }

  async function stop() {
    setError("");
    setBusy(true);
    try {
      setJob(await post<Job>(`/search/jobs/${jobId}/stop`));
    } catch (cause) {
      setError(message(cause));
    } finally {
      setBusy(false);
    }
  }

  function applyCutoff(value: string) {
    setOffset(0);
    setCutoff(value);
    setError("");
  }

  function useDemoInterval() {
    const recording = recordings.find(item => item.camera_key === demo?.camera_key && item.recorded_start);
    if (!demo || !recording?.recorded_start) return;
    const start = new Date(recording.recorded_start);
    setCamera(recording.camera_key);
    setSince(localDateTime(start));
    setUntil(localDateTime(new Date(start.getTime() + recording.duration_seconds * 1000)));
    setDescription(demo.on_demand_query);
  }

  const active = job && ["queued", "processing", "draining"].includes(job.state);
  return <div className="grid gap-5 lg:grid-cols-[320px_1fr]">
    <form className={`${panel} h-fit space-y-4`} onSubmit={event => { event.preventDefault(); void start(); }}>
      <h2 className="text-lg font-semibold">On-demand search</h2>
      {demo && <button type="button" className={button} disabled={!cameras.includes(demo.camera_key)} onClick={useDemoInterval}>
        Use sample interval and query
      </button>}
      <label className="block space-y-1 text-sm font-medium">Camera
        <select className={field} value={camera} required onChange={event => setCamera(event.target.value)}>
          <option value="">Select a camera</option>
          {cameras.map(key => <option key={key}>{key}</option>)}
        </select>
      </label>
      {cameras.length === 0 && <p className="text-xs text-muted">Stage a recording with its recorded start time to search this library.</p>}
      <label className="block space-y-1 text-sm font-medium">From
        <input type="datetime-local" step="1" value={since} required className={field}
          onChange={event => setSince(event.target.value)} />
      </label>
      <label className="block space-y-1 text-sm font-medium">To
        <input type="datetime-local" step="1" value={until} required className={field}
          onChange={event => setUntil(event.target.value)} />
      </label>
      <label className="block space-y-1 text-sm font-medium">Appearance description
        <textarea className={field} value={description} onChange={event => setDescription(event.target.value)}
          required maxLength={512} rows={3} placeholder="a person in a red jacket" />
      </label>
      <button className={primary} disabled={!camera || !description.trim() || !since || !until || busy}>Start search</button>
    </form>

    <section className={`${panel} space-y-4`}>
      <h2 className="text-lg font-semibold">Search progress</h2>
      {error && <p role="alert" className="text-sm text-red-500">{error}</p>}
      {!job && <p className="text-sm text-muted">{jobId ? "Loading search…" : "Start a search to see progress and matches."}</p>}
      {job && <>
        <div className="flex flex-wrap items-start justify-between gap-2 rounded-lg border border-border p-3">
          <div>
            <p className="text-sm font-semibold capitalize">{job.stop_requested && active ? "Stopping…" :
              job.state === "draining" ? "Embedding appearance" : job.state}</p>
            <p className="mt-1 text-xs text-muted">
              {job.progress.done ?? 0} of {job.progress.parts ?? 0} recording parts · {job.counts.ready ?? 0} crops ready
              {(job.counts.pending ?? 0) > 0 ? ` · ${job.counts.pending} pending` : ""}
            </p>
            {active && job.progress.recording && <p className="mt-1 text-xs text-muted">
              {job.progress.recording} · {mediaTime(job.progress.media_seconds ?? 0)}
            </p>}
            {job.error && <p role="status" className="mt-2 text-sm text-red-500">{job.error}</p>}
          </div>
          {active && !job.stop_requested && <button type="button" className={button} onClick={() => void stop()} disabled={busy}>Stop</button>}
        </div>
        <form className="flex flex-wrap items-end gap-2" onSubmit={event => {
          event.preventDefault();
          applyCutoff(score);
        }}>
          <label className="space-y-1 text-sm">Minimum similarity
            <input className={field} type="number" step="0.001" min="-1" max="1" required
              value={score} placeholder={job.threshold?.toFixed(3) ?? "No cutoff"} onChange={event => setScore(event.target.value)} />
          </label>
          <button className={button}>Apply</button>
          <button type="button" className={button} onClick={() => { setScore(""); applyCutoff("all"); }}>Show all scores</button>
          {job.default_minimum_score !== null && <button type="button" className={button}
            onClick={() => { setScore(""); applyCutoff("default"); }}>Reset default</button>}
        </form>
        {!job.results.length && <p className="text-sm text-muted">{active ? "No ready matches yet." : "No matches at this cutoff."}</p>}
        <ul className="space-y-2">
          {job.results.map(item => <li key={item.id}>
            <button type="button" className="flex w-full justify-between gap-2 rounded-lg border border-border p-3 text-left"
              onClick={() => setSelected(item)}>
              <span><span className="block text-sm font-semibold capitalize">{item.object_class}</span>
                <span className="text-xs text-muted">{timestamp(item.recorded_at)} · {mediaTime(item.media_seconds)}</span></span>
              <span className="font-mono text-sm">{item.score.toFixed(3)}</span>
            </button>
          </li>)}
        </ul>
        {(offset > 0 || job.more) && <div className="flex gap-2">
          <button className={button} disabled={!offset} onClick={() => setOffset(Math.max(0, offset - 50))}>Previous</button>
          <button className={button} disabled={!job.more} onClick={() => setOffset(offset + 50)}>Next</button>
        </div>}
        {selected && <Evidence key={selected.id} jobId={job.id} item={selected} close={() => setSelected(undefined)} />}
      </>}
    </section>
  </div>;
}

function Evidence({ jobId, item, close }: { jobId: string; item: Observation; close: () => void }) {
  const [missing, setMissing] = useState(false);
  const base = `${miniApi}/search/jobs/${jobId}/observations/${item.id}`;
  return <article className="space-y-3 rounded-lg border border-border p-3">
    <div className="flex items-center justify-between gap-3">
      <h3 className="font-semibold capitalize">{item.object_class} · {mediaTime(item.media_seconds)}</h3>
      <button className={button} type="button" onClick={close}>Close preview</button>
    </div>
    <div className="grid gap-3 sm:grid-cols-[1fr_3fr]">
      {missing ? <p role="status" className="text-sm text-muted">Crop evidence is unavailable.</p> :
        // eslint-disable-next-line @next/next/no-img-element
        <img className="max-h-52 rounded object-contain" src={`${base}/thumbnail`} alt="Observation crop" onError={() => setMissing(true)} />}
      <video className="w-full rounded bg-black" src={`${base}/video`} controls playsInline preload="metadata"
        aria-label="Observation footage" />
    </div>
  </article>;
}
