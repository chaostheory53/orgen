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


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    with httpx.Client(timeout=30, follow_redirects=False) as c:
        for name, path in FILES.items():
            r = c.get(API + path)
            r.raise_for_status()
            data = r.json().get("data", [])
            (OUT / f"{name}.json").write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n")
            print(f"{name}: {len(data)} entries")


if __name__ == "__main__":
    main()
