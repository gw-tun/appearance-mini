import type { NextRequest } from "next/server";

const routes: Record<string, RegExp> = {
  GET: /^(capabilities|ingestion|search\/appearance-images\/[a-f0-9-]+(?:\/image)?|search\/jobs\/[a-f0-9-]+(?:\/observations\/[a-f0-9-]+\/(?:thumbnail|video))?|clips\/\d+\/(?:recording|tracks\/\d+\/crop))$/,
  POST: /^(demo\/load|uploads|ingestion\/runs(?:\/[a-f0-9-]+\/(?:resume|stop))?|appearance\/[a-f0-9-]+\/retry|search(?:\/appearance-images|\/map|\/seek\/\d+|\/jobs(?:\/[a-f0-9-]+\/stop)?)?|timeline\/lanes)$/,
};

async function proxy(request: NextRequest, context: { params: Promise<{ path: string[] }> }) {
  const path = (await context.params).path.join("/");
  if (!routes[request.method]?.test(path)) return Response.json({ detail: "Unknown Appearance Mini endpoint." }, { status: 404 });
  if (request.method === "POST") {
    const origin = request.headers.get("origin");
    // Next can normalize a loopback URL to localhost while keeping the actual Host.
    const host = request.headers.get("host");
    const requestOrigin = host ? `${request.nextUrl.protocol}//${host}` : request.nextUrl.origin;
    if ((origin && origin !== requestOrigin && origin !== request.nextUrl.origin) ||
        request.headers.get("sec-fetch-site") === "cross-site") {
      return Response.json({ detail: "Open Appearance Mini directly to make changes." }, { status: 403 });
    }
  }

  const backend = new URL(process.env.APPEARANCE_MINI_API ?? "http://127.0.0.1:8098");
  const source = new URL(`/${path}${request.nextUrl.search}`, backend);
  const requestHeaders = new Headers();
  for (const name of ["content-type", "content-length", "range", "if-none-match"]) {
    const value = request.headers.get(name);
    if (value) requestHeaders.set(name, value);
  }
  try {
    const options: RequestInit & { duplex?: "half" } = {
      method: request.method, headers: requestHeaders, cache: "no-store", redirect: "error",
      signal: request.signal,
      ...(request.method === "POST" && request.body ? { body: request.body, duplex: "half" } : {}),
    };
    const upstream = await fetch(source, options);
    const headers = new Headers({ "cache-control": "private, no-store" });
    for (const name of ["content-type", "content-range", "accept-ranges", "x-media-start", "x-no-crop", "etag"]) {
      const value = upstream.headers.get(name);
      if (value) headers.set(name, value);
    }
    return new Response(upstream.body, { status: upstream.status, headers });
  } catch {
    return Response.json({ detail: "The Appearance Mini backend is unavailable." }, { status: 503 });
  }
}

export const GET = proxy;
export const POST = proxy;
