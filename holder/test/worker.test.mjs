// The holder Worker against an in-memory KV (node --test holder/test). No dependencies.
import { test } from "node:test";
import assert from "node:assert/strict";
import worker from "../src/worker.js";

const BASE = "https://holder.example.test";
const TOKEN = "t".repeat(32);

class KV {
  constructor() { this.m = new Map(); this.puts = []; }
  async put(k, v, o = {}) { this.puts.push({ k, o }); this.m.set(k, { v: new Uint8Array(v), meta: o.metadata }); }
  async get(k, type) { const e = this.m.get(k); return e ? (type === "arrayBuffer" ? e.v.buffer : e.v) : null; }
  async getWithMetadata(k, type) { const e = this.m.get(k); return e ? { value: e.v.buffer, metadata: e.meta } : { value: null, metadata: null }; }
  async delete(k) { this.m.delete(k); }
  async list({ cursor } = {}) { return { keys: [...this.m].map(([name, e]) => ({ name, metadata: e.meta })), list_complete: true }; }
}

function env(extra = {}) { return { FILES: new KV(), TOKEN, ...extra }; }
const auth = { Authorization: `Bearer ${TOKEN}` };
function req(method, path, { body, headers = {} } = {}) {
  return new Request(BASE + path, { method, body, headers });
}
async function put(e, path, bytes, headers = {}) {
  return worker.fetch(req("PUT", path, { body: bytes, headers: { ...auth, "Content-Type": "video/mp4", ...headers } }), e);
}

test("put, get, head, range and delete round trip", async () => {
  const e = env();
  const r = await put(e, "/u/myproj/clip.mp4", new Uint8Array([1, 2, 3, 4, 5]));
  assert.equal(r.status, 200);
  const { url } = await r.json();
  assert.match(url, /^https:\/\/holder\.example\.test\/f\/myproj\/[0-9a-f]{16}\/clip\.mp4$/);
  const path = new URL(url).pathname;
  const g = await worker.fetch(req("GET", path), e);
  assert.equal(g.status, 200);
  assert.equal(g.headers.get("Content-Type"), "video/mp4");
  assert.deepEqual([...new Uint8Array(await g.arrayBuffer())], [1, 2, 3, 4, 5]);
  const h = await worker.fetch(req("HEAD", path), e);
  assert.equal(h.status, 200);
  assert.equal(h.headers.get("Content-Length"), "5");
  const part = await worker.fetch(req("GET", path, { headers: { Range: "bytes=1-2" } }), e);
  assert.equal(part.status, 206);
  assert.equal(part.headers.get("Content-Range"), "bytes 1-2/5");
  assert.deepEqual([...new Uint8Array(await part.arrayBuffer())], [2, 3]);
  assert.equal((await worker.fetch(req("DELETE", path), e)).status, 401);
  assert.equal((await worker.fetch(req("DELETE", path, { headers: auth }), e)).status, 200);
  assert.equal((await worker.fetch(req("GET", path), e)).status, 404);
});

test("a put without a prefix goes under shared", async () => {
  const e = env();
  const { url } = await (await put(e, "/u/a.png", new Uint8Array([9]))).json();
  assert.match(new URL(url).pathname, /^\/f\/shared\/[0-9a-f]{16}\/a\.png$/);
});

test("bad names are refused", async () => {
  for (const path of ["/u/../x.mp4", "/u/a%2Fb.mp4", "/u/", "/u/p/" + "x".repeat(500), "/u/a b/c.mp4",
                      "/u/p/q/r.mp4", "/u/.hidden"]) {
    const e = env();
    const r = await put(e, path, new Uint8Array([1]));
    assert.equal(r.status, 400, path);
    assert.equal(e.FILES.m.size, 0, path);
  }
});

test("long names are cut, keeping the extension", async () => {
  const e = env();
  const { url } = await (await put(e, "/u/p/" + "n".repeat(130) + ".mp4", new Uint8Array([1]))).json();
  const name = new URL(url).pathname.split("/").pop();
  assert.equal(name.length, 120);
  assert.ok(name.endsWith(".mp4"));
});

test("size is checked before reading", async () => {
  const e = env();
  const r = await put(e, "/u/p/big.mp4", new Uint8Array([1]), { "Content-Length": String(26 * 2 ** 20) });
  assert.equal(r.status, 413);
  assert.equal(e.FILES.m.size, 0);
});

test("size is checked after reading too", async () => {
  const e = env({ MAX_BYTES: "4" });
  const r = await put(e, "/u/p/big.mp4", new Uint8Array([1, 2, 3, 4, 5]));
  assert.equal(r.status, 413);
  assert.equal(e.FILES.m.size, 0);
});

test("ttl is clamped and passed to KV", async () => {
  for (const [given, want] of [["10", 60], ["3600", 3600], ["99999999", 604800], [undefined, 21600], ["x", 21600]]) {
    const e = env();
    await put(e, "/u/p/a.mp4", new Uint8Array([1]), given ? { "X-TTL": given } : {});
    assert.equal(e.FILES.puts[0].o.expirationTtl, want, String(given));
  }
});

test("the token is required on put, delete and stats", async () => {
  const e = env();
  for (const [m, p] of [["PUT", "/u/p/a.mp4"], ["GET", "/stats"], ["DELETE", "/f/p/0123456789abcdef/a.mp4"]]) {
    for (const headers of [{}, { Authorization: "Bearer wrong" }, { Authorization: TOKEN }]) {
      const r = await worker.fetch(req(m, p, { body: m === "PUT" ? new Uint8Array([1]) : undefined, headers }), e);
      assert.equal(r.status, 401, `${m} ${p} ${JSON.stringify(headers)}`);
    }
  }
  assert.equal(e.FILES.m.size, 0);
  const none = { FILES: new KV() };  // no TOKEN configured: everything that needs it is refused
  assert.equal((await put(none, "/u/p/a.mp4", new Uint8Array([1]))).status, 401);
});

test("stats by prefix", async () => {
  const e = env();
  await put(e, "/u/a/1.mp4", new Uint8Array(3));
  await put(e, "/u/a/2.mp4", new Uint8Array(4));
  await put(e, "/u/b/3.mp4", new Uint8Array(5));
  const r = await worker.fetch(req("GET", "/stats", { headers: auth }), e);
  assert.equal(r.status, 200);
  assert.deepEqual(await r.json(), { objects: 3, bytes: 12, by_prefix: { a: { objects: 2, bytes: 7 }, b: { objects: 1, bytes: 5 } } });
});

test("signatures bind path and expiry", async () => {
  const e = env({ SIGNING_KEY: "k".repeat(32) });
  const { url } = await (await put(e, "/u/p/a.mp4", new Uint8Array([1]), { "X-TTL": "600" })).json();
  const u = new URL(url);
  assert.ok(u.searchParams.get("exp") && /^[0-9a-f]{64}$/.test(u.searchParams.get("sig")));
  assert.equal((await worker.fetch(req("GET", u.pathname + u.search), e)).status, 200);
  assert.equal((await worker.fetch(req("GET", u.pathname), e)).status, 403);
  const later = new URL(url);
  later.searchParams.set("exp", String(Number(u.searchParams.get("exp")) + 1000));
  assert.equal((await worker.fetch(req("GET", later.pathname + later.search), e)).status, 403);
  const { url: other } = await (await put(e, "/u/p/b.mp4", new Uint8Array([2]))).json();
  const moved = new URL(other);
  moved.searchParams.set("sig", u.searchParams.get("sig"));
  moved.searchParams.set("exp", u.searchParams.get("exp"));
  assert.equal((await worker.fetch(req("GET", moved.pathname + moved.search), e)).status, 403);
  const past = new URL(url);
  past.searchParams.set("exp", "1");
  assert.equal((await worker.fetch(req("GET", past.pathname + past.search), e)).status, 403);
});

test("plain urls without a signing key", async () => {
  const e = env();
  const { url } = await (await put(e, "/u/p/a.mp4", new Uint8Array([1]))).json();
  assert.equal(new URL(url).search, "");
});

test("unknown routes and methods", async () => {
  const e = env();
  assert.equal((await worker.fetch(req("GET", "/"), e)).status, 404);
  assert.equal((await worker.fetch(req("POST", "/u/p/a.mp4", { headers: auth, body: "x" }), e)).status, 405);
  assert.equal((await worker.fetch(req("GET", "/f/p/notakey/a.mp4"), e)).status, 404);
});

test("size is checked while streaming", async () => {
  const e = env({ MAX_BYTES: "4" });
  let pulled = 0;
  const body = new ReadableStream({
    pull(c) { pulled += 1; if (pulled > 10) { c.close(); return; } c.enqueue(new Uint8Array([1, 2])); },
  });
  const r = await worker.fetch(new Request(BASE + "/u/p/big.mp4", {
    method: "PUT", body, duplex: "half", headers: { ...auth, "Content-Type": "video/mp4" } }), e);
  assert.equal(r.status, 413);
  assert.equal(e.FILES.m.size, 0);
  assert.ok(pulled < 10, `read ${pulled} chunks`);
});

test("a long content type is cut and files are not sniffed", async () => {
  const e = env();
  const r = await put(e, "/u/p/a.bin", new Uint8Array([1]), { "Content-Type": "x/" + "y".repeat(5000) });
  assert.equal(r.status, 200);
  assert.ok(e.FILES.puts[0].o.metadata.type.length <= 200);
  const g = await worker.fetch(req("GET", new URL((await r.json()).url).pathname), e);
  assert.equal(g.headers.get("X-Content-Type-Options"), "nosniff");
});

test("an older deploy's HOLDER_TOKEN secret works when TOKEN is not set", async () => {
  const e = { FILES: new KV(), HOLDER_TOKEN: TOKEN };
  assert.equal((await put(e, "/u/p/a.txt", new Uint8Array([1]))).status, 200);
  assert.equal((await worker.fetch(req("GET", "/stats", { headers: { Authorization: "Bearer wrong" } }), e)).status, 401);
  const both = { FILES: new KV(), TOKEN, HOLDER_TOKEN: "h".repeat(32) };  // TOKEN wins when both are set
  assert.equal((await worker.fetch(req("GET", "/stats", { headers: { Authorization: `Bearer ${"h".repeat(32)}` } }), both)).status, 401);
});
