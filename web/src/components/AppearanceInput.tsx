"use client";

import { useEffect, useRef, useState } from "react";

export type ImageUploadResult = { id: string | null; detail?: string };

export function useImageReferenceUpload<T extends ImageUploadResult>(
  endpoint: string,
  clear: () => void,
  accept: (result: T, file: File) => void,
  onBlockingChange: (blocked: boolean) => void,
) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const version = useRef(0);
  useEffect(() => () => { version.current++; }, []);

  function cancel() {
    version.current++;
    setBusy(false);
    setError("");
    onBlockingChange(false);
  }

  async function upload(file?: File, signal?: AbortSignal) {
    const requestVersion = ++version.current;
    clear();
    onBlockingChange(Boolean(file));
    setError("");
    if (!file) { setBusy(false); return; }
    if (file.size > 5 * 1024 * 1024) {
      onBlockingChange(false);
      setBusy(false);
      setError("Choose a JPEG or PNG image of at most 5 MiB.");
      return;
    }
    setBusy(true);
    try {
      const body = new FormData();
      body.append("image", file);
      const response = await fetch(endpoint, { method: "POST", body, signal });
      const result: T = await response.json();
      if (!response.ok) throw new Error(typeof result.detail === "string" ? result.detail : "The image could not be uploaded.");
      if (version.current === requestVersion && !signal?.aborted) {
        accept(result, file);
        onBlockingChange(false);
      }
    } catch (cause) {
      if (version.current === requestVersion && !signal?.aborted) {
        setError(cause instanceof Error ? cause.message : "The image could not be uploaded.");
      }
    } finally {
      if (version.current === requestVersion) setBusy(false);
    }
  }

  return { busy, error, setError, cancel, upload };
}

export function ImageUploadControls({
  label, available, imageId, endpoint, upload, remove, onPreviewError, children,
}: {
  label: string; available: boolean; imageId: string; endpoint: string;
  upload: (file?: File) => Promise<void>; remove: () => void; onPreviewError: () => void;
  children?: React.ReactNode;
}) {
  return <div className="space-y-2">
    <input aria-label={`${label} image`} type="file" accept="image/jpeg,image/png" disabled={!available}
      onChange={event => { void upload(event.target.files?.[0]); event.target.value = ""; }} />
    <p className="text-xs text-neutral-500">One JPEG or PNG, up to 5 MiB and 20 megapixels.</p>
    {imageId && <div className="flex items-start gap-3">
      <div className="relative w-fit">
        {/* eslint-disable-next-line @next/next/no-img-element */}
        <img src={`${endpoint}/${encodeURIComponent(imageId)}/image`} alt={`${label} reference`}
          className="block max-h-40 max-w-full rounded" onError={onPreviewError} />
        {children}
      </div>
      <button type="button" className="text-sm underline" onClick={remove}>Remove</button>
    </div>}
  </div>;
}
