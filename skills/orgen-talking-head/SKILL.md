---
name: orgen-talking-head
description: Use when the person wants a presenter speaking to camera (a lip-synced avatar or talking-head clip) through orgen's talking-head workflow - a portrait, a script and a voice per hook and language, and a clip that lasts as long as the voice. Covers the consent rule for a real person's face, the fictional presenter default, why the quote is an estimate, the run-time refusal of a longer voice, and the picks. Pair with the orgen skill for the rules.
---

# The talking-head workflow

talking-head turns a brief and a few opening lines into presenter clips, as **one** plan with one quote and
one approval:

1. **portrait**: a head-and-shoulders portrait of a **fictional** presenter (not a real or famous person),
   2 takes. The person **picks** one. Skipped when they give their own `portrait`.
2. **script** (hook × language): a chat model writes `script.json`, the spoken words. The person **picks**
   each script before the voice is paid for.
3. **voice** (hook × language): the picked script, spoken by the voice for its language.
4. **talk** (hook × language): the avatar model (default `heygen/avatar-iv`) animates the portrait to speak
   that voice. The clip lasts **as long as the voice**: there is no duration to choose.
5. **timing** (optional, only with `timed_captions`): each voice is transcribed with word timings, so the
   burned-in captions start when their words are spoken. A cheap paid call per voice.
6. **export**: the clips, the voices, the portrait, a manifest and one finished clip per take with the
   script's captions burned in (the avatar's own voice is kept). Made here with ffmpeg, free.

The first wave makes the portrait and the scripts; after the picks, `continue_plan` sends the voices and
the clips under the same approval.

## A real person's face needs consent

A face from the person's own files (a portrait, a video, or a picture an earlier step drew from their
photo) may show a real person, so any avatar plan, in this workflow or a plain shot, is refused until
`consent` is set (in a shot file, `"consent"` next to the prompt):

- `self`: the face is theirs;
- `permission`: they have that person's written permission to make them speak.

Never set `consent` for the person: ask them, and pass what they say. Do not help make a real person
(a public figure, a colleague, anyone) say things they have not agreed to, with or without the flag. With
no portrait, the presenter is fictional and no consent is needed. Providers also run their own filters on
real faces; a refusal there is theirs, not orgen's.

## The quote is an estimate (≈)

The model bills per second of output, and the voice does not exist yet at plan time. orgen quotes each
clip at the longest the voice may run: the voice step's character cap (a script may run to half again its
planned length) spoken slowly, at 12 characters a second. Shown with `≈`: for example 10 s planned → up to
300 characters → quoted at 25 s → `≈$1.25` at $0.05/s. Show it verbatim, `≈` included.

Before the clip is sent, the run measures the voice. A voice longer than the length approved is
**refused**, nothing is sent for that clip, and the plan must be planned again. When the person brings an
audio file they already have (`in.audios` with a local file in their own workflow), the quote uses its real
length. A voice given as a URL is refused: its length cannot be checked.

## Inputs

- `brief`, `hooks` (required); `languages` (default `en`), `seconds` (default 10, speech per clip),
  `aspect` (9:16, 16:9 or 1:1), `presenter` (who the fictional presenter is).
- `portrait` + `consent`: their own portrait, with consent as above.
- `scripts`: script.json files they already have, one per hook × language, in matrix order.

```bash
orgen workflow new mypresenter --from talking-head
orgen plan --workflow mypresenter --in brief="Why a steel bottle beats plastic" \
    --in hooks="Stop scrolling | Three reasons in ten seconds" --in languages="en|es"
```

To use another avatar model, set `defaults.video_model` in their workflow JSON (`orgen models --kind video`
lists them; the HeyGen avatar models take audio and have no duration list). Keep the matrix small: each
hook × language is a script, a voice and a clip.
