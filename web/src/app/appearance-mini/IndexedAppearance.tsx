"use client";

import { useEffect, useState } from "react";
import { ImageUploadControls, useImageReferenceUpload } from "@/components/AppearanceInput";
import {
  button, field, message, miniApi, panel, post, primary, timestamp,
  request, type Clock, type DemoInfo, type Hit, type Point, type Query, type Recording, type Results,
} from "./miniClient";

import { IndexedMapPreview, IndexedResultCard } from "./IndexedResultCard";

const photos = `${miniApi}/search/appearance-images`;
const pageSize = 20;
type View = "Results" | "Timeline" | "Vector map";
type MapData = { points: Point[] };

function timeValue(raw?: string) {
  if (!raw) return "";
  if (!/[Zz]|[+-]\d\d:\d\d$/.test(raw)) return raw.slice(0, 19);
  const date = new Date(raw);
  if (Number.isNaN(date.getTime())) return "";
  return new Date(date.getTime() - date.getTimezoneOffset() * 60_000).toISOString().slice(0, 19);
}

export function IndexedAppearance({ initial, recordings, available, demo }: {
  initial: Query | null; recordings: Recording[]; available: boolean; demo?: DemoInfo;
}) {
  const [mode, setMode] = useState<"text" | "photo">(initial?.appearance_image_id ? "photo" : "text");
  const [text, setText] = useState<string[]>(initial?.attributes ?? []);
  const [photo, setPhoto] = useState(initial?.appearance_image_id ?? "");
  const [recording, setRecording] = useState(initial?.recording_id ?? "");
  const [camera, setCamera] = useState(initial?.camera_key ?? "");
  const [clock, setClock] = useState<Clock>(initial?.clock ?? "recorded");
  const [since, setSince] = useState(timeValue(initial?.since));
  const [until, setUntil] = useState(timeValue(initial?.until));
  const [blocked, setBlocked] = useState(false);
  const upload = useImageReferenceUpload(photos, () => setPhoto(""), saved => {
    if (!saved.id) throw new Error("The image reference was not returned.");
    setPhoto(saved.id);
  }, setBlocked);

  const [query, setQuery] = useState(initial);
  const [view, setView] = useState<View>("Results");
  const [result, setResult] = useState<Results>();
  const [points, setPoints] = useState<Point[]>([]);
  const [inspect, setInspect] = useState<Hit>();
  const [highlight, setHighlight] = useState<number>();
  const [busy, setBusy] = useState(!!initial);
  const [error, setError] = useState("");

  useEffect(() => {
    if (!query) return;
    const controller = new AbortController();
    const submit = <T,>(path: string, body: object) => request<T>(path, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body), signal: controller.signal,
    });
    if (view === "Vector map") {
      void submit<MapData>("/search/map", { ...query, offset: 0, top_k: 150 }).then(data => {
        if (!controller.signal.aborted) setPoints(data.points);
      }).catch(cause => {
        if (!controller.signal.aborted) setError(message(cause));
      }).finally(() => {
        if (!controller.signal.aborted) setBusy(false);
      });
    } else {
      const endpoint = view === "Timeline" ? "/timeline/lanes" : "/search";
      void submit<Results>(endpoint, query).then(data => {
        if (!controller.signal.aborted) setResult(data);
      }).catch(cause => {
        if (!controller.signal.aborted) setError(message(cause));
      }).finally(() => {
        if (!controller.signal.aborted) setBusy(false);
      });
    }
    return () => controller.abort();
  }, [query, view]);

  useEffect(() => {
    if (highlight === undefined || !result) return;
    const card = document.getElementById(`indexed-clip-${highlight}`);
    card?.focus({ preventScroll: true });
    card?.scrollIntoView({ block: "nearest" });
  }, [highlight, result]);

  function closePreview() {
    setInspect(undefined);
    setHighlight(undefined);
  }

  function clearView() {
    setError("");
    setBusy(true);
    closePreview();
    setResult(undefined);
    setPoints([]);
  }

  function search() {
    clearView();
    const start = since && clock !== "capture" ? new Date(since).toISOString() : since;
    const end = until && clock !== "capture" ? new Date(until).toISOString() : until;
    const next: Query = {
      ...(mode === "text" ? { attributes: text } : { appearance_image_id: photo }),
      ...(recording ? { recording_id: recording } : {}),
      ...(camera ? { camera_key: camera } : {}),
      ...(start ? { since: start } : {}),
      ...(end ? { until: end } : {}),
      clock,
    };
    setView("Results");
    setQuery(next);
    const url = new URL(window.location.href);
    for (const key of ["a", "ai", "recording", "camera", "clock", "since", "until"]) url.searchParams.delete(key);
    if (mode === "text") text.forEach(value => url.searchParams.append("a", value));
    if (mode === "photo") url.searchParams.set("ai", photo);
    if (recording) url.searchParams.set("recording", recording);
    if (camera) url.searchParams.set("camera", camera);
    if (clock !== "recorded") url.searchParams.set("clock", clock);
    if (start) url.searchParams.set("since", start);
    if (end) url.searchParams.set("until", end);
    window.history.replaceState(null, "", url);
  }

  async function seek(hit: Hit) {
    if (!query) return;
    setError("");
    try {
      const target = await post<{ offset: number; id: number }>(`/search/seek/${hit.id}`, query);
      clearView();
      setView("Results");
      setQuery({ ...query, offset: target.offset });
      setHighlight(target.id);
    } catch (cause) {
      setError(message(cause));
    }
  }

  function useDemoQuery() {
    if (!demo) return;
    upload.cancel();
    setMode("text");
    setText([demo.text_query]);
    setPhoto("");
    setRecording(recordings.find(item => item.camera_key === demo.camera_key)?.id ?? "");
    setCamera("");
    setClock("recorded");
    setSince("");
    setUntil("");
  }

  const offset = query?.offset ?? 0;
  const selectedId = highlight ?? inspect?.id;
  const hasInput = mode === "text" ? text.some(value => value.trim()) : !!photo;
  return <div className="grid gap-5 lg:grid-cols-[18rem_minmax(0,1fr)]">
    <form className={`${panel} h-fit space-y-4`} onSubmit={event => {
      event.preventDefault();
      if (hasInput && !blocked && available) search();
    }}>
      <h2 className="text-lg font-semibold">Object search</h2>
      {demo && <div className="space-y-2 rounded-lg bg-default p-3">
        <p className="text-sm">Try “{demo.text_query}”. Download a matching crop to try photo search.</p>
        <button type="button" className={button} disabled={!available} onClick={useDemoQuery}>Use sample query</button>
      </div>}
      <div aria-label="Appearance mode" role="group" className="flex flex-wrap gap-2">
        {([["text", "Describe appearance"], ["photo", "Match a photo"]] as const).map(([key, title]) =>
          <button key={key} type="button" aria-pressed={key === mode} className={key === mode ? primary : button}
            onClick={() => { if (key !== mode) { upload.cancel(); setMode(key); } }}>{title}</button>)}
      </div>
      {mode === "text" ? <div className="space-y-2">
        {text.length > 1 && <ul aria-label="Appearance phrases" className="flex flex-wrap gap-1.5">
          {text.map((phrase, i) => <li key={i} className="rounded-full bg-default px-2.5 py-1 text-xs">
            {phrase} <button type="button" aria-label={`Remove ${phrase}`}
              onClick={() => setText(text.filter((_item, index) => index !== i))}>×</button></li>)}
        </ul>}
        <label className="block space-y-1 text-sm font-medium">
          <span>Appearance description</span>
          <input className={field} value={text.length === 1 ? text[0] : ""} maxLength={512} disabled={!available}
            placeholder={text.length > 1 ? "Replace with one description" : "a person in a red jacket"}
            onChange={event => setText(event.target.value ? [event.target.value] : [])} />
        </label>
      </div> : <ImageUploadControls label="Appearance" available={available} imageId={photo} endpoint={photos}
        upload={upload.upload} remove={() => { upload.cancel(); setPhoto(""); }}
        onPreviewError={() => upload.setError("The reference preview expired or is unavailable. Upload it again.")} />}
      {upload.busy && <p role="status" className="text-sm">Preparing reference photo…</p>}
      {upload.error && <div className="space-y-1"><p role="alert" className="text-sm text-red-500">{upload.error}</p>
        {blocked && <button type="button" className={button} onClick={() => upload.cancel()}>Clear upload</button>}</div>}
      <fieldset className="space-y-2 border-t border-border pt-3">
        <legend className="text-sm font-semibold">Search scope</legend>
        <label className="block space-y-1 text-sm">Camera
          <select className={field} value={camera} onChange={event => { setCamera(event.target.value); setRecording(""); }}>
            <option value="">All cameras</option>
            {[...new Set(recordings.map(item => item.camera_key))].map(name => <option key={name}>{name}</option>)}
          </select>
        </label>
        <label className="block space-y-1 text-sm">Recording
          <select className={field} value={recording} onChange={event => setRecording(event.target.value)}>
            <option value="">All recordings</option>
            {recordings.filter(item => !camera || item.camera_key === camera).map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
          </select>
        </label>
        <label className="block space-y-1 text-sm">Clock
          <select className={field} value={clock} onChange={event => setClock(event.target.value as Clock)}>
            <option value="recorded">Recorded (local time)</option>
            <option value="ingest">Indexed</option>
            <option value="capture">Legacy filename time</option>
          </select>
        </label>
        <label className="block space-y-1 text-sm">From
          <input className={field} type="datetime-local" step="1" value={since} onChange={event => setSince(event.target.value)} />
        </label>
        <label className="block space-y-1 text-sm">To
          <input className={field} type="datetime-local" step="1" value={until} onChange={event => setUntil(event.target.value)} />
        </label>
      </fieldset>
      <button className={primary} disabled={!available || blocked || !hasInput}>Search</button>
      {!available && <p className="text-xs text-muted">Appearance search needs an available encoder and indexed object crops.</p>}
    </form>
    <section id="mini-results" aria-label="Appearance search results" aria-busy={busy}
      className="@container min-w-0 space-y-4">
      <div role="group" aria-label="Result view" className="flex flex-wrap gap-1 border-b border-border pb-3">
        {(["Results", "Timeline", "Vector map"] as const).map(label =>
          <button type="button" key={label} aria-pressed={label === view} disabled={!query}
            className={`rounded-lg px-3 py-1.5 text-sm font-medium transition-colors disabled:opacity-45 ${
              label === view ? "bg-neutral-900 text-white" : "text-muted hover:bg-neutral-200"
            }`}
            onClick={() => {
              if (label === view || !query) return;
              clearView();
              setQuery({ ...query, offset: 0 });
              setView(label);
            }}>{label}</button>)}
      </div>
      {error && <p role="alert" className="rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-800">{error}</p>}
      {busy && <div role="status" className={`${panel} flex items-center gap-3 text-sm text-muted`}>
        <span aria-hidden="true" className="size-4 rounded-full border-2 border-neutral-300 border-t-emerald-700 motion-safe:animate-spin" />
        Searching Appearance…
      </div>}
      {!query && <p className={`${panel} text-sm text-muted`}>Enter a description or upload a photo to search indexed clips.</p>}
      {result && view !== "Vector map" && <>
        <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
          <h2 className="font-semibold">
            {result.hits.length === 0 ? "0 matches" :
              view === "Timeline" ? `${result.hits.length} matching ${result.hits.length === 1 ? "clip" : "clips"}` :
              result.hits.length === 1 ? `Match ${offset + 1}` : `Matches ${offset + 1}–${offset + result.hits.length}`}
          </h2>
          <p className="text-xs text-muted">
            {result.approximate ? "Approximate ranking" : "Exact ranking"} · {result.coverage.embedded} of {result.coverage.tracked} tracks embedded
          </p>
        </div>
        {!result.hits.length && <p className={`${panel} text-sm text-muted`}>No matching clips in this scope.</p>}
        {view === "Timeline" && query && <AppearanceTimeline hits={result.hits} clock={query.clock}
          selectedId={selectedId} onInspect={hit => setHighlight(hit.id)} />}
        {!!result.hits.length && <ol start={offset + 1}
          className="grid items-start gap-3 @min-[32rem]:grid-cols-2 @min-[49rem]:grid-cols-3">
          {result.hits.map((hit, index) => <IndexedResultCard key={`${hit.id}-${hit.track_key}`}
            hit={hit} position={offset + index + 1} clock={view === "Timeline" ? query?.clock : undefined}
            selected={selectedId === hit.id} demo={!!demo} close={closePreview} open={() => {
              setHighlight(undefined);
              setInspect(hit);
            }} />)}
        </ol>}
        {(offset > 0 || result.more) && <nav aria-label="Result pages" className="flex gap-2 border-t border-border pt-3">
          <button className={button} type="button" disabled={!offset} onClick={() => {
            clearView(); setQuery(query && { ...query, offset: Math.max(0, offset - pageSize) });
          }}>Previous</button>
          <button className={button} type="button" disabled={!result.more} onClick={() => {
            clearView(); setQuery(query && { ...query, offset: offset + pageSize });
          }}>Next</button>
        </nav>}
      </>}
      {view === "Vector map" && !busy && !error && <>
        <AppearanceMap points={points} selected={inspect} onInspect={setInspect} />
        {inspect && <IndexedMapPreview key={`${inspect.id}-${inspect.track_key}`} hit={inspect}
          close={closePreview} seek={() => void seek(inspect)} demo={!!demo} />}
      </>}
    </section>
  </div>;
}

function AppearanceTimeline({ hits, clock, selectedId, onInspect }: {
  hits: Hit[];
  clock: Clock;
  selectedId?: number;
  onInspect: (hit: Hit) => void;
}) {
  const entries = hits.flatMap(hit => {
    const value = clock === "capture" ? hit.legacy_capture_at :
      clock === "ingest" ? hit.indexed_at : hit.recorded_at;
    if (!value) return [];
    const at = Date.parse(value);
    return Number.isFinite(at) ? [{ hit, value, at }] : [];
  });
  if (!entries.length) return <p className="text-xs text-muted">No clip times available on this clock.</p>;
  const firstAt = Math.min(...entries.map(row => row.at));
  const lastAt = Math.max(...entries.map(({ at, hit }) => at + 1000 * (hit.media_end - hit.media_start)));
  const span = Math.max(lastAt - firstAt, 1000);
  const cameras = [...new Set(entries.map(({ hit }) => hit.camera_key))];
  return <div className="space-y-2 rounded-lg border border-border bg-surface p-3" aria-label="Match timeline">
    <div className="flex justify-between gap-2 text-xs text-muted">
      <time>{timestamp(entries[0].value, clock === "capture")}</time>
      <time>{timestamp(entries[entries.length - 1].value, clock === "capture")}</time>
    </div>
    {cameras.map(camera => <div key={camera} className="grid grid-cols-[6rem_1fr] items-center gap-2">
      <span className="truncate text-xs" title={camera}>{camera}</span>
      <div className="relative h-8 overflow-hidden rounded bg-default">
        {entries.filter(({ hit }) => hit.camera_key === camera).map(({ hit, at }) => <button
          key={hit.id} type="button" title={`${hit.object_class} · ${hit.score.toFixed(3)}`}
          aria-label={`Preview timeline clip ${hit.id}`} aria-pressed={selectedId === hit.id}
          className="absolute inset-y-1 min-w-2 rounded bg-emerald-700 hover:bg-emerald-600 focus:z-10 focus:ring-2 focus:ring-emerald-600 aria-pressed:bg-neutral-900"
          style={{ left: `${100 * (at - firstAt) / span}%`,
            width: `${100 * 1000 * (hit.media_end - hit.media_start) / span}%` }}
          onClick={() => onInspect(hit)} />)}
      </div>
    </div>)}
  </div>;
}

function AppearanceMap({ points, selected, onInspect }: {
  points: Point[]; selected?: Hit; onInspect: (point: Point) => void;
}) {
  if (!points.length) return <p className="text-sm text-muted">No embedded objects in this scope.</p>;
  const extent = (keys: number[]) => [Math.min(...keys), Math.max(...keys)] as const;
  const x = extent(points.map(point => point.x));
  const y = extent(points.map(point => point.y));
  const percent = (value: number, bounds: readonly [number, number]) =>
    bounds[0] === bounds[1] ? 50 : 5 + 90 * (value - bounds[0]) / (bounds[1] - bounds[0]);
  return <div className="space-y-2"><p className="text-sm font-medium">Appearance · objects</p>
    <div className="relative h-64 overflow-hidden rounded-lg border border-border bg-field" aria-label="Appearance projection">
      {points.map((point, index) => <button key={`${point.run_id}-${point.track_key}`} type="button"
        aria-label={`Inspect ${point.object_class} point ${index + 1}`}
        aria-pressed={point.id === selected?.id && point.track_key === selected.track_key}
        title={`${point.object_class} · ${point.score.toFixed(3)}`}
        style={{ left: `${percent(point.x, x)}%`, top: `${100 - percent(point.y, y)}%` }}
        className="absolute size-4 -translate-x-1/2 -translate-y-1/2 rounded-full border-2 border-white bg-emerald-700 focus:z-10 focus:ring-2 focus:ring-emerald-600 aria-pressed:z-10 aria-pressed:bg-neutral-900 aria-pressed:ring-2 aria-pressed:ring-emerald-700"
        onClick={() => onInspect(point)} />)}
    </div>
  </div>;
}
