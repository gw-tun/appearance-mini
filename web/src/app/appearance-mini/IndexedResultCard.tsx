import { useRef, useState } from "react";
import { button, mediaTime, miniApi, timestamp, type Clock, type Hit } from "./miniClient";

function cropUrl(hit: Hit) {
  return `${miniApi}/clips/${hit.id}/tracks/${hit.track_key}/crop`;
}

function ObjectCrop({ hit, alt = "", onMissing }: { hit: Hit; alt?: string; onMissing?: () => void }) {
  const [missing, setMissing] = useState(false);
  if (missing) {
    return <span className="grid size-full justify-items-center px-2 pt-2 text-center text-xs text-neutral-300">
      Crop unavailable
    </span>;
  }
  return (
    // The crop is served by Appearance Mini's local evidence API.
    // eslint-disable-next-line @next/next/no-img-element
    <img className="size-full object-contain" src={cropUrl(hit)} alt={alt}
      loading={alt ? "eager" : "lazy"} onError={() => {
        setMissing(true);
        onMissing?.();
      }} />
  );
}

function ClipPlayer({ hit }: { hit: Hit }) {
  const [failed, setFailed] = useState(false);
  return <div className="relative aspect-video bg-neutral-950">
    {failed ? <p role="status" className="grid size-full place-items-center p-4 text-center text-sm text-neutral-200">
      Recording preview unavailable.
    </p> : <video className="size-full" controls playsInline preload="metadata"
      aria-label="Source recording preview" src={`${miniApi}/clips/${hit.id}/recording`}
      onError={() => setFailed(true)} />}
  </div>;
}

function PreviewActions({ hit, close, seek, demo }: {
  hit: Hit; close: () => void; seek?: () => void; demo: boolean;
}) {
  const [missing, setMissing] = useState(false);
  const milliseconds = Math.round(hit.media_start * 1000);
  const fraction = milliseconds % 1000;
  const sourceOffset = mediaTime(milliseconds / 1000) + (fraction ? `.${String(fraction).padStart(3, "0")}` : "");
  return <div className="space-y-3 border-t border-border px-3 py-3">
    <div className="flex items-center gap-3">
      <div className="size-16 shrink-0 overflow-hidden rounded bg-neutral-800">
        <ObjectCrop hit={hit} alt="Stored object crop" onMissing={() => setMissing(true)} />
      </div>
      <div className="min-w-0">
        <p className="text-xs text-muted">Source offset <span className="font-mono text-neutral-900">{sourceOffset}</span></p>
        {demo && !missing && <a className="text-xs font-medium text-emerald-800 underline underline-offset-2"
          download="appearance-crop.jpg" href={cropUrl(hit)}>Download crop for photo search</a>}
      </div>
    </div>
    <div className="flex flex-wrap gap-2">
      {seek && <button type="button" className={button} onClick={seek}>Seek in results</button>}
      <button type="button" className={button} onClick={close}>Close preview</button>
    </div>
  </div>;
}

function ClipDetails({ hit, rank, clock }: { hit: Hit; rank?: number; clock?: Clock }) {
  const time = clock === "capture" ? hit.legacy_capture_at :
    clock === "ingest" ? hit.indexed_at :
    clock === "recorded" ? hit.recorded_at : hit.recorded_at ?? hit.legacy_capture_at;
  return <div className="space-y-2 p-3">
    <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
      <h3 className="min-w-0 truncate text-sm font-semibold" title={hit.camera_key}>
        {rank !== undefined && <><span className="tabular-nums">#{rank}</span> <span className="text-neutral-400">·</span> </>}
        {hit.camera_key}
      </h3>
      <span className="rounded bg-neutral-100 px-1.5 py-0.5 font-mono text-xs font-medium tabular-nums"
        title="SigLIP 2 cosine similarity">Similarity {hit.score.toFixed(4)}</span>
    </div>
    <p className="truncate text-xs text-muted" title={hit.name}>{hit.name}</p>
    <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted">
      <span className="rounded border border-border px-1.5 py-0.5 font-medium text-neutral-800 capitalize">{hit.object_class}</span>
      <span className="tabular-nums">{timestamp(time, clock === "capture" || (!clock && !hit.recorded_at))}</span>
      <span className="tabular-nums" title="Clip range in source recording">
        {mediaTime(hit.media_start)}–{mediaTime(hit.media_end)}
      </span>
    </div>
    {!!hit.folded_ids?.length && <p className="text-xs text-muted">
      {hit.folded_ids.length} overlapping {hit.folded_ids.length === 1 ? "clip" : "clips"}
    </p>}
  </div>;
}

export function IndexedResultCard({ hit, position, clock, selected, open, close, demo }: {
  hit: Hit; position: number; clock?: Clock; selected: boolean;
  open: () => void; close: () => void; demo: boolean;
}) {
  const trigger = useRef<HTMLButtonElement>(null);
  return <li id={`indexed-clip-${hit.id}`} tabIndex={-1}
    className={`scroll-m-5 overflow-hidden rounded-xl border bg-surface outline-none focus-visible:ring-2 focus-visible:ring-emerald-700 ${
      selected ? "border-emerald-700 ring-2 ring-emerald-700/25" : "border-border hover:shadow-sm"
    }`}>
    {selected ? <ClipPlayer hit={hit} /> :
      <button ref={trigger} type="button" onClick={open} aria-label={`Inspect ${hit.object_class} match ${position}`}
        className="group relative block aspect-video w-full bg-neutral-900 focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-emerald-400">
        <ObjectCrop hit={hit} />
        <span className="absolute inset-0 grid place-items-center bg-black/5 transition-colors group-hover:bg-black/20">
          <span className="rounded-full bg-neutral-950/85 px-3 py-1.5 text-xs font-medium text-white shadow-sm">
            <span aria-hidden="true">▶</span> Preview clip
          </span>
        </span>
      </button>}
    <ClipDetails hit={hit} rank={clock ? undefined : position} clock={clock} />
    {selected && <PreviewActions hit={hit} demo={demo} close={() => {
      close();
      requestAnimationFrame(() => trigger.current?.focus({ preventScroll: true }));
    }} />}
  </li>;
}

export function IndexedMapPreview({ hit, close, seek, demo }: {
  hit: Hit; close: () => void; seek: () => void; demo: boolean;
}) {
  return <article className="max-w-lg overflow-hidden rounded-xl border border-border bg-surface">
    <ClipPlayer hit={hit} />
    <ClipDetails hit={hit} />
    <PreviewActions hit={hit} close={close} seek={seek} demo={demo} />
  </article>;
}
