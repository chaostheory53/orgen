# fal queue answers (mostly written from fal's docs)

These files are **not recordings**. A real submit spends money, so they were written by hand from the
shapes fal documents for its queue API (`https://queue.fal.run`): submit, status, result. The output
part is shaped like the `*Output` schema in the recorded Seedance OpenAPI (`video` is a `File` with
`url`, plus `seed`). Replace them with recordings once someone approves a real fal call.

| file | request it stands for |
|---|---|
| `submit.json` | `POST https://queue.fal.run/bytedance/seedance-2.5/reference-to-video` → 200 |
| `status-in-queue.json` | `GET …/requests/<id>/status` while queued |
| `status-in-progress.json` | the same while running |
| `status-completed.json` | the same when done |
| `result.json` | `GET …/requests/<id>` when done |
| `result-error.json` | the same for a request fal could not complete (422) |

The ids and media URLs are made up (`example` hosts); none of them was ever live.

One file **is** a recording: `submit-403-balance.json`, fal's answer to the first approved submit
(2026-12-22, `POST …/bytedance/seedance-2.5/image-to-video` → 403): the account had no balance, so nothing
was queued or billed. It carries no account data.
