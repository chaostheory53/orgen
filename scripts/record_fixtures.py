"""Refresh tests/fixtures/catalog/* from OpenRouter's free, keyless catalogue endpoints.

No API key is sent. Run: .venv/bin/python scripts/record_fixtures.py
"""
from __future__ import annotations

import json
from pathlib import Path

import httpx

API = "https://openrouter.ai/api/v1"
OUT = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "catalog"
FILES = {
    "videos_models": "/videos/models",
    "images_models": "/images/models",
    "audio_speech_models": "/audio/speech/models",
    "audio_transcriptions_models": "/audio/transcriptions/models",
}
# one image model per pricing shape; any model priced per megapixel is added as found
IMAGE_ENDPOINT_SAMPLE = [
    "bytedance-seed/seedream-5-5",      # per image, a named variant, input images
    "black-forest-labs/flux-3-image",   # per-tier variants, edge/pixel limits
    "google/gemini-nano-banana-3",      # output tokens, two providers
    "openai/gpt-image-2",               # input text/image tokens + output tokens
    "recraft/recraft-v4",
    "qwen/qwen-image-3",
]


def _endpoints(c: httpx.Client, model_id: str) -> dict:
    r = c.get(f"{API}/images/models/{model_id}/endpoints")
    r.raise_for_status()
    return r.json().get("data", r.json())


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    with httpx.Client(timeout=30, follow_redirects=False) as c:
        for name, path in FILES.items():
            r = c.get(API + path)
            r.raise_for_status()
            data = r.json().get("data", [])
            (OUT / f"{name}.json").write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n")
            print(f"{name}: {len(data)} entries")
        epdir = OUT / "image_endpoints"
        epdir.mkdir(exist_ok=True)
        images = json.loads((OUT / "images_models.json").read_text())
        for m in images:
            mid = m["id"]
            try:
                data = _endpoints(c, mid)
            except httpx.HTTPError as e:
                print(f"  {mid}: {type(e).__name__}")
                continue
            units = {p.get("unit") for ep in data.get("endpoints", []) for p in ep.get("pricing", [])}
            if mid in IMAGE_ENDPOINT_SAMPLE or "megapixel" in units:
                f = epdir / (mid.replace("/", "__") + ".json")
                f.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n")
                print(f"  endpoints {mid}: {len(data.get('endpoints', []))} providers, units {sorted(map(str, units))}")


if __name__ == "__main__":
    main()
