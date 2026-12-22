// orgen-holder: short-lived public URLs for files a provider must fetch (video and audio references).
//
//   PUT    /u/<prefix>/<name>   (token)  store the body; answers {"url": ".../f/<prefix>/<key>/<name>"}
//   PUT    /u/<name>            (token)  the same, under the prefix "shared"
//   GET    /f/<prefix>/<key>/<name>     public (Range supported); with SIGNING_KEY set, needs ?exp=&sig=
//   HEAD   /f/<prefix>/<key>/<name>
//   DELETE /f/<prefix>/<key>/<name> (token)
//   GET    /stats               (token)  {"objects", "bytes", "by_prefix": {prefix: {objects, bytes}}}
//
// Storage is Workers KV (binding FILES). Every object expires on its own (X-TTL seconds, 60 s to 7 days,
// default 6 h), so nothing needs cleaning up. Secrets: TOKEN (required; HOLDER_TOKEN is read when TOKEN is unset), SIGNING_KEY (optional).

const KV_MAX = 25 * 2 ** 20; // KV's value limit
const TTL_MIN = 60;
const TTL_MAX = 7 * 24 * 3600;
const TTL_DEFAULT = 6 * 3600;
const NAME_MAX = 120;
const NAME_IN_MAX = 200;
const PART = /^[A-Za-z0-9_-][A-Za-z0-9._-]*$/;
const KEY = /^[0-9a-f]{16}$/;

function text(status, body) {
  return new Response(body + "\n", { status, headers: { "Content-Type": "text/plain; charset=utf-8",
                                                         "X-Content-Type-Options": "nosniff" } });
}

function json(body) {
  return new Response(JSON.stringify(body), { headers: { "Content-Type": "application/json" } });
}

function same(a, b) {
  // constant-time comparison of two strings
  if (typeof a !== "string" || typeof b !== "string" || a.length !== b.length) return false;
  let d = 0;
  for (let i = 0; i < a.length; i++) d |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return d === 0;
}

function authorised(request, env) {
  const token = env.TOKEN || env.HOLDER_TOKEN;  // HOLDER_TOKEN: the secret's name on deploys made before TOKEN
  return Boolean(token) && same(request.headers.get("Authorization") || "", `Bearer ${token}`);
}

function hex(buf) {
  return [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

async function sign(env, path, exp) {
  const key = await crypto.subtle.importKey("raw", new TextEncoder().encode(env.SIGNING_KEY),
    { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  return hex(await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(`${path}\n${exp}`)));
}

async function readCapped(request, max) {
  // read the body as a stream and stop at the limit, so a lying Content-Length cannot exhaust memory
  if (!request.body) return new ArrayBuffer(0);
  const reader = request.body.getReader();
  const parts = [];
  let total = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    total += value.byteLength;
    if (total > max) {
      await reader.cancel();
      return null;
    }
    parts.push(value);
  }
  const out = new Uint8Array(total);
  let at = 0;
  for (const p of parts) { out.set(p, at); at += p.byteLength; }
  return out.buffer;
}

function cutName(name) {
  if (name.length <= NAME_MAX) return name;
  const dot = name.lastIndexOf(".");
  const ext = dot > 0 && name.length - dot <= 10 ? name.slice(dot) : "";
  return name.slice(0, NAME_MAX - ext.length) + ext;
}

function ttlOf(request) {
  const n = Number.parseInt(request.headers.get("X-TTL") || "", 10);
  if (!Number.isFinite(n)) return TTL_DEFAULT;
  return Math.min(TTL_MAX, Math.max(TTL_MIN, n));
}

async function put(request, env, parts, origin) {
  if (!authorised(request, env)) return text(401, "token required");
  const [prefix, rawName] = parts.length === 1 ? ["shared", parts[0]] : parts;
  if (prefix.length > 64 || !PART.test(prefix) || rawName.length > NAME_IN_MAX || !PART.test(rawName)) {
    return text(400, "bad name: use letters, digits, '.', '_' or '-' (prefix up to 64, name up to 200)");
  }
  const max = Number(env.MAX_BYTES) || KV_MAX;
  const declared = Number(request.headers.get("Content-Length"));
  if (Number.isFinite(declared) && declared > max) return text(413, `too large: at most ${max} bytes`);
  const body = await readCapped(request, max);
  if (body === null) return text(413, `too large: at most ${max} bytes`);
  const name = cutName(rawName);
  const key = hex(crypto.getRandomValues(new Uint8Array(8)));
  const path = `/f/${prefix}/${key}/${name}`;
  const ttl = ttlOf(request);
  const type = (request.headers.get("Content-Type") || "application/octet-stream").slice(0, 200);
  await env.FILES.put(path.slice(3), body, { expirationTtl: ttl, metadata: { type, size: body.byteLength, prefix } });
  let url = origin + path;
  if (env.SIGNING_KEY) {
    const exp = Math.floor(Date.now() / 1000) + ttl;
    url += `?exp=${exp}&sig=${await sign(env, path, exp)}`;
  }
  return json({ url });
}

async function get(request, env, path, head) {
  if (env.SIGNING_KEY) {
    const q = new URL(request.url).searchParams;
    const exp = q.get("exp") || "";
    const sig = q.get("sig") || "";
    if (!/^\d+$/.test(exp) || Number(exp) < Date.now() / 1000 || !same(sig, await sign(env, path, exp))) {
      return text(403, "link expired or not signed");
    }
  }
  const { value, metadata } = await env.FILES.getWithMetadata(path.slice(3), "arrayBuffer");
  if (value === null) return text(404, "not found (it may have expired)");
  const size = value.byteLength;
  const headers = { "Content-Type": (metadata && metadata.type) || "application/octet-stream",
                    "Accept-Ranges": "bytes", "Cache-Control": "private, max-age=60",
                    "X-Content-Type-Options": "nosniff" };
  const range = /^bytes=(\d*)-(\d*)$/.exec(request.headers.get("Range") || "");
  if (range && (range[1] || range[2])) {
    let start = range[1] ? Number(range[1]) : Math.max(0, size - Number(range[2]));
    let end = range[1] && range[2] ? Math.min(Number(range[2]), size - 1) : size - 1;
    if (start >= size || start > end) {
      return new Response(null, { status: 416, headers: { "Content-Range": `bytes */${size}` } });
    }
    const part = value.slice(start, end + 1);
    return new Response(head ? null : part, { status: 206, headers: {
      ...headers, "Content-Range": `bytes ${start}-${end}/${size}`, "Content-Length": String(part.byteLength) } });
  }
  return new Response(head ? null : value, { headers: { ...headers, "Content-Length": String(size) } });
}

async function stats(env) {
  const out = { objects: 0, bytes: 0, by_prefix: {} };
  let cursor;
  do {
    const page = await env.FILES.list({ cursor });
    for (const k of page.keys) {
      const m = k.metadata || {};
      const p = m.prefix || k.name.split("/")[0];
      const size = Number(m.size) || 0;
      out.objects += 1;
      out.bytes += size;
      out.by_prefix[p] = out.by_prefix[p] || { objects: 0, bytes: 0 };
      out.by_prefix[p].objects += 1;
      out.by_prefix[p].bytes += size;
    }
    cursor = page.list_complete ? undefined : page.cursor;
  } while (cursor);
  return json(out);
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const parts = url.pathname.split("/").slice(1);
    const m = request.method;
    if (parts[0] === "u" || m === "PUT") {
      if (m !== "PUT") return text(405, "use PUT");
      const rest = parts[0] === "u" ? parts.slice(1) : [];
      if (rest.length < 1 || rest.length > 2 || rest.some((s) => !s)) return text(400, "bad path: PUT /u/<prefix>/<name>");
      return put(request, env, rest, url.origin);
    }
    if (parts[0] === "stats" && parts.length === 1) {
      if (m !== "GET") return text(405, "use GET");
      return authorised(request, env) ? stats(env) : text(401, "token required");
    }
    if (parts[0] === "f" && parts.length === 4 && PART.test(parts[1]) && KEY.test(parts[2]) && PART.test(parts[3])) {
      if (m === "GET" || m === "HEAD") return get(request, env, url.pathname, m === "HEAD");
      if (m === "DELETE") {
        if (!authorised(request, env)) return text(401, "token required");
        await env.FILES.delete(url.pathname.slice(3));
        return text(200, "deleted");
      }
      return text(405, "use GET, HEAD or DELETE");
    }
    if (parts[0] === "f") return text(404, "not found");
    return text(404, "orgen-holder");
  },
};
