import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import ts from "typescript";

const source = await readFile(new URL("../src/app/api/appearance-mini/[...path]/route.ts", import.meta.url), "utf8");
const compiled = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext } }).outputText;
const { GET, POST } = await import(`data:text/javascript;base64,${Buffer.from(compiled).toString("base64")}`);
const route = { params: Promise.resolve({ path: ["ingestion", "runs"] }) };

function localRequest(origin) {
  const request = new Request("http://127.0.0.1:3107/api/appearance-mini/ingestion/runs", {
    method: "POST",
    headers: { origin, host: "127.0.0.1:3107", "content-type": "application/json" },
    body: JSON.stringify({ inputs: [{ upload_id: "fixture" }] }),
  });
  Object.defineProperty(request, "nextUrl", {
    value: new URL("http://localhost:3107/api/appearance-mini/ingestion/runs"),
  });
  return request;
}

test("Mini proxy forwards the original same-origin browser host after Next normalizes loopback", async context => {
  const upstream = context.mock.method(globalThis, "fetch", async (url, options) => {
    assert.equal(url.pathname, "/ingestion/runs");
    assert.equal(options.method, "POST");
    assert.equal(options.duplex, "half");
    return Response.json({ state: "queued" }, { status: 202 });
  });
  const response = await POST(localRequest("http://127.0.0.1:3107"), route);
  assert.equal(response.status, 202);
  assert.equal((await response.json()).state, "queued");
  assert.equal(upstream.mock.callCount(), 1);
});

test("Mini proxy declines unrelated origins and routes without calling the backend", async context => {
  const upstream = context.mock.method(globalThis, "fetch", async () => Response.json({}));
  const response = await POST(localRequest("https://example.invalid"), route);
  assert.equal(response.status, 403);
  const unknown = await GET(new Request("http://127.0.0.1:3107/api/appearance-mini/health"),
    { params: Promise.resolve({ path: ["health"] }) });
  assert.equal(unknown.status, 404);
  assert.equal(upstream.mock.callCount(), 0);
});
