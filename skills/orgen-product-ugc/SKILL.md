---
name: orgen-product-ugc
description: Use when the person wants a set of short product ads from a packshot through orgen's product-ugc workflow - scene stills and clips per format and aspect, a script and a voice-over per hook and language, SRT captions, a finished ad per combination (voice, optional music bed, burned-in captions) and a manifest laid out as the matrix. Covers inputs, faceless formats, reading the stills and the scripts at their picks, the voice map, keeping the matrix small, and the export. Pair with the orgen skill for the rules.
---

# The product-ugc workflow

product-ugc turns photos of a product and a short brief into an ad set, as **one** plan with one quote and
one approval. The pieces are made on a **matrix**: every combination of the lists the person gives.

1. **scenes** (format × aspect): the packshot is placed into a scene for each format and aspect, 2 takes
   each. Every aspect is its own render (**separate renders**, not crops of one picture). The person
   **picks** one still per cell.
2. **clips** (format × aspect): one clip from each picked still (its first frame), with the format's
   action and camera words, at the same aspect.
   - **drift** (optional, per clip): a cheap vision model scores each clip's contact sheet against the
     packshots: shape and colours, label and text, the product staying whole (0–10 each, with a note). It is
     advice, never a gate: read low scores before picking, and redo a bad clip with `redo` (`clips-3`).
     Leave it out with `skip: ["drift"]`.
3. **script** (hook × language): a chat model writes `script.json`: the voice-over (at most 3 words a
   second) and its caption lines (42 characters at most). The person **picks** each script. These words
   go public in an ad, so they are read before the voice is paid for.
4. **voice** (hook × language): the picked script's voice-over, spoken by the voice for its language.
5. **timing** (optional, only with `timed_captions`): each voice is transcribed with word timings, so the
   captions start when their words are heard instead of being spread evenly. A cheap paid call per voice.
6. **export**: the clips, the voices, an `.srt` of captions per voice (timed over the voice's real length,
   here and free), the picked stills, and a manifest whose `matrix` lists every combination of format,
   aspect, hook and language with its clip, voice and captions files (also as `manifest-matrix.csv`).
   It also makes **one finished ad per combination** (`ad-<n>-….mp4`, here with ffmpeg, free): the clip, its
   voice, the captions burned in and, when the `music` input is given, a music bed that ducks under the
   voice. A voice longer than the clip holds the clip's last frame. The manifest's `assembled` list says what
   went into each. To edit by hand instead, the separate files are all there; set
   `"assemble": {"burn_captions": false}` (or drop `params.assemble`) on the export step to change it.

The first wave makes the scenes and the scripts; after the picks, `continue_plan` sends the clips and the
voices under the same approval.

## Inputs

- `packshots` (required): photos of the product, any source (import AI-made ones with origin `ai`).
- `brief` (required): what the product is, who it is for, what it does.
- `hooks` (required): opening lines, one script each. On the CLI separate them with `|`, since hooks hold
  commas: `--in hooks="Stop scrolling | You need this"`. In an inputs JSON they are a list.
- `formats` (`hands-demo`, `product-only` by default; `orgen presets formats`, MCP `list_presets`
  kind `formats`), `aspects` (`9:16` and `1:1`; `4:5` only with a video model that offers it: Seedance 2.0 does not, so use
  `3:4` there or change `video_model`), `languages` (`en`), `seconds` (5).
- `scene_stills`: stills the person already has, **one per format × aspect, in matrix order** (the
  first format with each aspect, then the next format). The scenes are skipped. A wrong count is refused
  with the order spelled out.
- `scripts`: `script.json` files the person already has, one per hook × language, in matrix order. The
  scripts are skipped and the words are fixed in the plan (and its hash).

## Faceless formats only

The built-in formats show hands, a first-person view, or the product alone: `hands-demo`, `pov-unbox`,
`product-only`, `flat-lay`. People on camera run into real-person filters and need lipsync; they come with
a later avatar workflow. A project can add its own formats in `presets/formats.json` (name, description,
scene, action, camera).

## Voices

The voice step's `voice` is a **voice map** keyed by language: `{"by": "language", "en": "af_heart",
"es": "ef_dora", …}`. A language with no entry is a ✗ in the plan ("no voice for language fr"); add one
from the model's list (`catalog` kind `speech`). The voice quote is `≈`: it expects 20 characters a second
until the script is picked and is quoted at half again that, the most it may send; a longer picked script is
refused before anything is sent ("plan again with `scripts` provided").

## Keeping the matrix small

The plan grows as cells × takes. 2 formats × 3 aspects is 6 cells: 12 scene takes, 6 clips. 3 hooks × 2
languages is 6 scripts and 6 voices. A matrix is capped at 50 copies per step. Start with one aspect and
one language, pick what works, then plan again with more; re-planning is free. Show the person the quote
verbatim, including the `?` of the scripts and the `≈` of the voices.

## When things go wrong

- A script reply that does not fit (no JSON, empty, too many words, no captions) fails that take; its
  voice is not sent. Plan again, or write the script yourself and give it as `scripts`.
- A picked still or script edited after its pick is refused at `continue_plan` (its hash is checked).
- A first frame whose shape is not the clip's aspect gets a `!` warning in the plan; the provider may crop
  or pad it.
