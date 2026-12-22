---
name: orgen-video
description: Use when writing video shots for orgen (shots/<id>.json): one camera move per clip, references with roles, holding architecture and products steady, timed beats, and choosing frames mode or reference mode. Pair with the orgen skill for the rules.
---

# Video shots with orgen

A shot is `shots/<id>.json`: `prompt`, `model`, `duration`, and its inputs. `plan` with `shot: "<id>"`
quotes it; `compare` quotes it on other models in the same plan.

A `model` of `fal:<endpoint>` runs on fal (`orgen models --source fal` lists endpoints and what they take).
With `FAL_KEY` a fal step quotes fal's own price (`$` per second, `≈` per token); show it verbatim. Without a price it quotes `?`: plan it with `max_usd` and show `?` plus the ceiling the person approves, never `$0`. fal enforces no ceiling and reports no cost; the real cost is on fal.ai/dashboard.

## One move per clip

Describe one camera move from start to end: where it starts, the motion, where it ends, and its speed.
"Slow dolly in from the doorway to the window, ending on the view" beats a list of moves. Chain several
moves as several clips (the last frame of one can start the next: `orgen lastframe clip.mp4`).

## Effects, sparingly

In a workflow step, `params.effect` fills `{effect}` in the prompt with tested words: `slow-motion`,
`speed-ramp`, `rack-focus`, `light-sweep`, `reveal`, `shallow-depth`, `golden-hour`, `film-grain`
(`orgen presets effects`). Join two with `+` (`"slow-motion + film-grain"`). One effect per clip reads best;
a project adds its own in `presets/effects.json`.

## Frames or references, never both

- **Frames mode:** `first_frame` (and `last_frame`) pin the start and end images. Best when you have the
  exact stills.
- **Reference mode:** `images` / `videos` / `audios` as references, labelled `@Image1`, `@Video1` … Best
  when a guide video carries the camera move.
- Sending both makes some providers silently drop the references, so orgen refuses mixed requests.

## Give every reference a role, and hold what must hold

Say what each reference is for: `@Video1` is the camera move, `@Image1` is the look. Name what must not
change: "the balconies, windows and roofline stay exactly as in @Image1; only the light moves". Products
and architecture drift when the prompt is silent about them.

## Timed beats

For clips over ~5 s, give beats with times: "0–2 s: hold on the facade; 2–6 s: rise above the roofline;
6–8 s: settle on the sea". Keep each beat to one action.

## Review

Every clip gets a contact sheet (`show` returns it as an image; `orgen sheet clip.mp4 --guide guide.mp4`
puts the guide's frames under the clip's at the same moments) so drift is easy to see. Draft at 480p or
720p with 2 takes, pick, then plan the final at 1080p with the same seed and prompt.
