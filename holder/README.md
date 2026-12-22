# orgen-holder

A small Cloudflare Worker that gives orgen short-lived public URLs for the files a provider must fetch
itself (video and audio references over the inline limit). Files live in Workers KV and expire on their own
(6 hours by default, 60 seconds to 7 days with `X-TTL`), so nothing needs cleaning up.

| route | auth | what |
|---|---|---|
| `PUT /u/<prefix>/<name>` | token | store the body (25 MB at most); answers `{"url"}` |
| `PUT /u/<name>` | token | the same, under the prefix `shared` |
| `GET` / `HEAD /f/<prefix>/<key>/<name>` | public | the file, with `Range` support |
| `DELETE /f/<prefix>/<key>/<name>` | token | remove it before it expires |
| `GET /stats` | token | objects and bytes, in all and by prefix (`orgen holder stats`) |

orgen uses the project's name as the prefix. With the secret `SIGNING_KEY` set, every URL carries
`?exp=…&sig=…` (an HMAC-SHA256 of the path and the expiry) and a GET without a valid, unexpired signature is
refused; without it, URLs are plain.

## Setup

```bash
cd holder
cp wrangler.jsonc wrangler.local.jsonc       # gitignored: your real ids live here
npx wrangler kv namespace create FILES --config wrangler.local.jsonc   # the id goes in wrangler.local.jsonc, never wrangler.jsonc
npx wrangler secret put TOKEN --config wrangler.local.jsonc        # a long random string; the same value goes in .env
npx wrangler secret put SIGNING_KEY --config wrangler.local.jsonc  # optional
npx wrangler deploy --config wrangler.local.jsonc
```

Then in your project's `.env`:

```
ORGEN_HOLDER_URL=https://orgen-holder.<your-subdomain>.workers.dev
ORGEN_HOLDER_TOKEN=<the TOKEN value>
```

## Tests

`node --test holder/test` (Node 20 or newer, no dependencies; `pytest` runs them too when node is installed).
