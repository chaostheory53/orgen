"""One-off: run the legacy single-file pricer over a request matrix and write a golden file.

    python3 scripts/make_video_golden.py LEGACY_ORGEN_PY MODELS_JSON OUT_JSON

Imports the legacy module by path. Never calls its load_env or the network. The output holds only
public catalogue data and numbers.
"""
from __future__ import annotations

import importlib.util
import json
import sys
import types


def load_legacy(path: str):
    try:
        import requests  # noqa: F401  (the legacy module imports it at top level)
    except ImportError:
        sys.modules["requests"] = types.ModuleType("requests")
    spec = importlib.util.spec_from_file_location("legacy_orgen", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def durations(m: dict) -> list[int]:
    pos = sorted(d for d in m.get("supported_durations") or [] if d > 0)
    if not pos:
        return [5]
    five = min(max(5, pos[0]), pos[-1])
    return sorted({pos[0], five})


def matrix(m: dict):
    tasks = [None] + (["extend"] if "extend" in (m.get("supported_tasks") or []) else [])
    quality = (m.get("supported_qualities") or [None])[0]
    for duration in durations(m):
        for res in m.get("supported_resolutions") or ["720p"]:
            for audio in (False, True):
                for n_images in (0, 2):
                    for video_s in (0, 5.0):
                        for task in tasks:
                            yield dict(duration=duration, res=res, aspect="16:9", audio=audio, quality=quality,
                                       task=task, n_images=n_images, video_s=video_s)


def main(legacy: str, models_json: str, out: str) -> None:
    mod = load_legacy(legacy)
    models = json.load(open(models_json))
    cases = []
    for m in models:
        for req in matrix(m):
            total, lines, _note = mod.price(m, req)
            cases.append(dict(model=m["id"], req=req, total=total, labels=[label for label, _ in lines]))
    with open(out, "w") as f:
        json.dump(cases, f, indent=1, ensure_ascii=False)
        f.write("\n")
    print(f"{len(cases)} cases from {len(models)} models")


if __name__ == "__main__":
    main(*sys.argv[1:4])
