"use client";

import { useCallback, useEffect, useState } from "react";
import { ImportRecordings } from "./ImportRecordings";
import { IndexedAppearance } from "./IndexedAppearance";
import { OnDemandAppearance } from "./OnDemandAppearance";
import { button, message, primary, request, type DemoInfo, type Library, type Query } from "./miniClient";

const sections = { ingestion: "Ingestion", indexed: "Indexed search", demand: "On-demand search" };
export type Section = keyof typeof sections;

export function AppearanceMini({ initial, initialJob, initialSection }: {
  initial: Query | null;
  initialJob?: string;
  initialSection: Section;
}) {
  const [section, setSection] = useState(initialSection);
  const [library, setLibrary] = useState<Library>({ recordings: [], runs: [] });
  const [available, setAvailable] = useState(false);
  const [demo, setDemo] = useState<DemoInfo>();
  const [error, setError] = useState("");

  const refresh = useCallback(async () => {
    const [data, capability] = await Promise.all([
      request<Library>("/ingestion"), request<{ attributes: boolean; demo?: DemoInfo }>("/capabilities"),
    ]);
    setLibrary(data);
    setAvailable(capability.attributes);
    setDemo(capability.demo);
    setError("");
  }, []);

  useEffect(() => {
    const poll = () => { void refresh().catch(cause => setError(message(cause))); };
    poll();
    const timer = window.setInterval(poll, 2500);
    return () => window.clearInterval(timer);
  }, [refresh]);

  function navigate(next: Section) {
    setSection(next);
    const url = new URL(window.location.href);
    url.searchParams.set("view", next);
    window.history.replaceState(null, "", url);
  }

  return <div className="space-y-6">
    <header className="border-b border-border pb-5">
      <div className="flex flex-wrap items-center gap-3">
        <h1 className="text-3xl font-bold tracking-tight">Appearance Mini</h1>
        {demo && <span className="rounded-full border border-amber-300 bg-amber-50 px-3 py-1 text-xs font-medium text-amber-900">Local demo · CPU</span>}
      </div>
      {demo && <p className="mt-2 text-sm text-muted">Test the real SigLIP 2 model with {demo.labeled_crops} labeled crops from {demo.title}. Automatic detection and tracking require CUDA.</p>}
      <nav aria-label="Appearance Mini" className="mt-4 flex flex-wrap gap-2">
        {(Object.keys(sections) as Section[]).map(key =>
          <button key={key} type="button" aria-current={section === key ? "page" : undefined}
            className={section === key ? primary : button} onClick={() => navigate(key)}>{sections[key]}</button>)}
      </nav>
    </header>
    {error && <p role="alert" className="rounded-lg border border-border p-3 text-sm text-red-500">{error}</p>}
    <div hidden={section !== "ingestion"}><ImportRecordings library={library} refresh={refresh} demo={demo} onSearch={() => navigate("indexed")} /></div>
    <div hidden={section !== "indexed"}><IndexedAppearance initial={initial} recordings={library.recordings} available={available} demo={demo} /></div>
    <div hidden={section !== "demand"}><OnDemandAppearance recordings={library.recordings} initialJob={initialJob} demo={demo} /></div>
  </div>;
}
