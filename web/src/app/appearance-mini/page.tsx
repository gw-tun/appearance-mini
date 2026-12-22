import { AppearanceMini, type Section } from "./AppearanceMini";
import type { Clock, Query } from "./miniClient";

export const metadata = { title: "Appearance Mini" };

type Params = Record<string, string | string[] | undefined>;
const first = (part: Params[string]) => Array.isArray(part) ? part[0] : part;

export default async function AppearanceMiniPage({ searchParams }: { searchParams: Promise<Params> }) {
  const params = await searchParams;
  const section = first(params.view);
  const clock = first(params.clock);
  const appearanceImage = first(params.ai);
  const attributes = (Array.isArray(params.a) ? params.a : [params.a]).filter((phrase): phrase is string => !!phrase?.trim());
  const initial: Query | null = appearanceImage || attributes.length ? {
    ...(appearanceImage ? { appearance_image_id: appearanceImage } : { attributes }),
    clock: (clock === "ingest" || clock === "capture" ? clock : "recorded") satisfies Clock,
    recording_id: first(params.recording),
    camera_key: first(params.camera),
    since: first(params.since),
    until: first(params.until),
  } : null;
  const initialSection: Section = section === "ingestion" || section === "demand" || section === "indexed" ?
    section : initial ? "indexed" : params.job ? "demand" : "ingestion";
  return <AppearanceMini initial={initial} initialJob={first(params.job)} initialSection={initialSection} />;
}
