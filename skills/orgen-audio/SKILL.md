---
name: orgen-audio
description: Use when the person wants a voice-over (speech), a piece of music, or a transcript (speech to text, with an SRT) planned, priced and run through orgen. Covers choosing a model and a voice, prices that show `?` or `≈`, extracting a video's sound, transcripts to SRT, and music that is unverified until a first real call. Pair with the orgen skill for the rules.
---

# Audio with orgen

Three operations, each planned, quoted and approved like any other (`plan` → show the quote verbatim →
`approve` → `run`):

| kind | what you get | how it runs |
|---|---|---|
| `speech` | `audio.mp3` or `audio.wav`: the text, spoken | an async speech job (like a video job) |
| `music` | `audio.wav`: a song, at the model's own rate | one streamed call |
| `transcribe` | `transcript.json` and `transcript.srt` | one call |

## Speech

1. Find a model: `suggest kind=speech chars=<length of the text>` (cheapest first), or `catalog
   kind=speech` for each model's voices and formats.
2. Pick a **voice from that model's list** (orgen refuses one it does not offer). Formats are mp3 or wav.
3. `plan` with `audio: {kind: "speech", model, text, voice}` (up to 10,000 characters per step; split
   longer text into several steps). `takes: 2` gives the person two reads to choose from.

## Music

`plan` with `audio: {kind: "music", model, prompt}`; `seconds` adds a length hint to the prompt (the
model decides). The price is the model's per-song price, but music through orgen is **unverified for
a model until a first real call**: the plan says so. Say it to the person.

## Transcribe

`plan` with `audio: {kind: "transcribe", model, source: "talk.wav"}` (`language`, `diarize` when the
model offers them). A video must have its sound extracted first: `orgen audio extract clip.mp4`
(free, local). Files over 20 MB need hosting (`orgen setup`: fal storage, S3, the holder, R2 or your own URL). The SRT is timed by segment when the
model returns segments, else one cue for the whole file.

## Prices

Audio listings price in different ways, and orgen shows exactly what it knows:

- per character (speech): exact;
- per second of output or input: `≈` (speech at about 15 characters a second);
- per token, or nothing published: `?` with a ceiling. Plan again with `max_usd` the person chose.

A price is never shown as $0 unless the model id ends in `:free`. Never round a `?` away.

## Terminal

`orgen models --kind speech|stt|music`, `orgen suggest speech --chars 1200`, `orgen plan speech --text
"…" --model … --voice …`, `orgen plan music --prompt "…" --model …`, `orgen plan transcribe talk.wav
--model …`, `orgen audio extract clip.mp4`.
