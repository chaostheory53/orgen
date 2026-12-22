# fal recordings

Recorded on 2026-12-22 from fal's public Platform API, with no key (the person agreed to these recordings).
Use them for tests; never call fal from a test.

| file | request |
|---|---|
| `models-page1.json` | `GET https://api.fal.ai/v1/models?limit=5` (has `next_cursor`, `has_more`) |
| `models-page2.json` | the same with `cursor=Mg` |
| `models-text-to-video.json` | `GET /v1/models?category=text-to-video&limit=100&status=active` |
| `models-image-to-video.json` | `GET /v1/models?category=image-to-video&limit=100&status=active` |
| `openapi-seedance-2.5-reference-to-video.json` | `GET /v1/models?endpoint_id=bytedance/seedance-2.5/reference-to-video&expand=openapi-3.0` (the input schema is the model's capabilities) |
| `openapi-seedance-2.5-image-to-video.json` | the same for `bytedance/seedance-2.5/image-to-video` (first and last frame, no seed, `aspect_ratio` fixed to `auto`) |
| `unknown-endpoint-404.json` | `GET /v1/models?endpoint_id=no/such-model&expand=openapi-3.0`: 404 `not_found` |
| `pricing.json` | `GET /v1/models/pricing?endpoint_id=…` for five endpoints, with `FAL_KEY` (recorded 2026-12-22; it carries no account data) |
| `pricing-no-key-401.json` | `GET /v1/models/pricing?endpoint_id=fal-ai/flux/dev` without a key: 401, so prices need `FAL_KEY` |

Not recorded yet: the queue API (submit, status, result), which spends money. `queue/` holds stand-ins for the queue answers, written from fal's docs (see its README).
