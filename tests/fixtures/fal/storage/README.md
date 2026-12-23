# fal storage stand-ins

Not recordings. Written on 2026-12-23 from fal's docs and its official clients, because a real upload
may cost money and needs the person's yes. No call was made.

Sources: fal.ai/docs/model-apis/storage, fal.ai/docs/documentation/model-apis/fal-cdn.md,
fal-js `libs/client/src/storage.ts`, fal `projects/fal/src/fal/toolkit/file/providers/fal.py`.

| file | stands in for |
|---|---|
| `initiate.json` | `POST https://rest.fal.ai/storage/upload/initiate?storage_type=fal-cdn-v3` with `Authorization: Key …`, body `{"file_name", "content_type"}`: answers `upload_url` (a signed PUT target, no auth header) and `file_url` (the CDN URL passed to models) |

Also used, with no fixture: `PUT <upload_url>` (raw bytes, `Content-Type`), the
`X-Fal-Object-Lifecycle-Preference: {"expiration_duration_seconds": N}` header on initiate, and
`POST https://rest.fal.ai/storage/files/delete` with `{"file_url": …}` (needs the key's `assets:write`
permission). Whether storage is billed is not stated in the docs read. Uploads over 90 MB use fal's
multipart flow, which orgen does not implement: it refuses such files.

Re-check these against a first real upload once the person agrees to one.
