---
name: orgen-images
description: Use when writing image requests for orgen (stills, edits, relights, angles, backgrounds, outpaints, upscales, variations, grids): references with roles, task and style presets, draft-then-final, and comparing models. Pair with the orgen skill for the rules.
---

# Image passes with orgen

## Give every reference a role

References are labelled `@Image1`, `@Image2` … in the order they are sent. Give each one a role, and
say in the prompt what to take from it:

- `structure`: keep the camera, the framing and every line of this one (a render, a sketch, a photo);
- `subject` / `product`: the thing that must stay recognisable;
- `style`, `light`: take materials, palette, mood or lighting from it, nothing else;
- `cast:<name>`: a person or character to keep consistent.

> Keep the camera and every line of @Image1 (structure). Take the materials and the late-afternoon
> light from @Image2 (style). No new objects.

A file made by another AI tool is not an original. Never give it the `structure` role when the
workflow asks for originals.

## Tasks and styles

`list_presets` shows them. A task is a prompt template plus reference roles: `t2i`, `multi-ref`,
`edit`, `variations`, `relight`, `angle`, `background`, `outpaint`, `upscale`, `grid`. A style adds a
short prompt fragment and may add style references. A project's own `styles/<name>.json` overrides a
built-in of the same name. Prefer a task + style over a long hand-written prompt; edit the preset JSON
when the person wants it different.

## Draft, then final

- Draft at the cheapest resolution the model offers (`1K` or lower), with `n` variations or 2–3 takes.
- The person picks (`pick`). Plan the final at the target resolution with the picked take's seed and
  the same prompt and references.
- The quote names the provider and pins it, so the bill matches it. A `≈` price is an estimate from
  published figures; a `?` needs a ceiling (`max_usd`).

## Compare

`plan` with `compare: ["model-b", "model-c"]` quotes the same request on each model as one plan, so
one approval covers the comparison and the outputs sit side by side on the board.

## Grids

For consistency across panels, generate one grid image (`task: grid`) and split it with
`orgen grid split IMG --rows R --cols C`. Regenerate a rejected panel as an `edit` with the grid as a
reference.
