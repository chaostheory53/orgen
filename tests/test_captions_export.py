"""SRT captions for every voice-over, and the matrix manifest (M6 Task 7, R8, R9)."""
import csv
import json

from orgen.audio import caption_segments
from orgen.export import matrix_rows
from orgen.picks import Picks
from orgen.plan import Plan
from orgen.runner import continue_plan, run_plan

from .test_bound_speech import approve, fake, kw, plan_of, wf
from .test_expand import p  # noqa: F401


def test_caption_segments_proportional():
    segs = caption_segments(["ab", "abcd"], 3.0)
    assert [(s["start"], s["end"], s["text"]) for s in segs] == [(0.0, 1.0, "ab"), (1.0, 3.0, "abcd")]
    assert caption_segments([], 3.0) == []
    assert caption_segments(["x", "y", "z"], 1.0)[-1]["end"] == 1.0


def with_export(d=None):
    w = wf()
    data = w.model_dump(by_alias=True, exclude_none=True)
    data["steps"].append({"id": "export", "op": "export", "in": {"voice": "voice.outputs"}})
    from orgen.workflows.model import Workflow
    return Workflow.model_validate(data)


def run_to_export(p, tmp_path, fail_second=False):  # noqa: F811
    plan = plan_of(p, {"hooks": ["Stop scrolling"], "languages": ["en", "es"]}, w=with_export())
    appr = approve(p, plan)
    fb = fake(tmp_path)
    if fail_second:
        fb.script[1] = [{"status": "failed", "error": "provider error"}]
    run_plan(p, plan, appr, **kw(fb))
    for k in (1, 2):
        Picks(p).pick(f"{plan.id}-script-{k}-t1", "script", by="cli")
    msgs = []
    k = kw(fb)
    k["on_status"] = msgs.append
    out = continue_plan(p, Plan.load(p.plans_dir / f"{plan.id}.json"), appr, **k)
    return out, msgs


def manifest(p, plan):  # noqa: F811
    d = p.dir / "exports" / plan.workflow.split("@")[0] / plan.id
    return d, json.loads((d / "manifest.json").read_text())


def test_export_writes_captions_srt_per_voice(p, tmp_path):  # noqa: F811
    out, _ = run_to_export(p, tmp_path)
    d, m = manifest(p, out)
    caps = [r for r in m["files"] if r["group"] == "captions"]
    assert len(caps) == 2 and all(r["file"].startswith("captions-voice-") and r["file"].endswith(".srt") for r in caps)
    srt = (d / caps[0]["file"]).read_text()
    assert srt.startswith("1\n00:00:00,000 --> ") and "Stop scrolling." in srt and "\n2\n" in srt


def test_failed_voice_gets_no_captions_and_says_why(p, tmp_path):  # noqa: F811
    out, _ = run_to_export(p, tmp_path, fail_second=True)
    if out.status != "done":  # a failed take ends the plan before its export; export it now
        from orgen.export import run_export_step
        run_export_step(p, out, next(s for s in out.steps if s.id == "export"))
    d, m = manifest(p, out)
    assert len([r for r in m["files"] if r["group"] == "captions"]) == 1
    assert any("voice-2" in n and "no captions" in n for n in m.get("notes", []))


def test_matrix_rows_cross_product():
    clips = [({"format": f, "aspect": a}, f"clip-{f}-{a}.mp4") for f in ("pov", "hands") for a in ("9:16", "1:1")]
    voice = [({"hook": h, "language": "en"}, f"vo-{h}.mp3") for h in ("A", "B")]
    rows, axes, cut = matrix_rows({"clip": clips, "voice": voice})
    assert len(rows) == 8 and not cut and axes == ["format", "aspect", "hook", "language"]
    assert rows[0] == {"format": "pov", "aspect": "9:16", "hook": "A", "language": "en",
                       "clip": "clip-pov-9:16.mp4", "voice": "vo-A.mp3"}


def test_matrix_rows_join_on_shared_axis():
    voice = [({"hook": h, "language": lang}, f"vo-{h}{lang}.mp3") for h in ("A", "B") for lang in ("en", "es")]
    caps = [({"hook": h, "language": lang}, f"c-{h}{lang}.srt") for h in ("A", "B") for lang in ("en", "es")]
    rows, _, _ = matrix_rows({"voice": voice, "captions": caps})
    assert len(rows) == 4 and all(r["voice"][3:6] == r["captions"][2:5] for r in rows)


def test_matrix_capped_at_500():
    a = [({"a": str(i)}, f"a{i}") for i in range(30)]
    b = [({"b": str(i)}, f"b{i}") for i in range(30)]
    rows, _, cut = matrix_rows({"x": a, "y": b})
    assert cut and rows == []


def test_matrix_csv_columns(p, tmp_path):  # noqa: F811
    out, _ = run_to_export(p, tmp_path)
    d, m = manifest(p, out)
    assert len(m["matrix"]) == 2 and {r["language"] for r in m["matrix"]} == {"en", "es"}
    assert all(r["voice"] and r["captions"] for r in m["matrix"])
    with (d / "manifest-matrix.csv").open() as f:
        reader = csv.DictReader(f)
        assert reader.fieldnames == ["hook", "language", "voice", "captions"]
        assert len(list(reader)) == 2


def test_captions_skipped_when_script_changed_after_voice(p, tmp_path):  # noqa: F811
    from orgen.export import run_export_step
    out, _ = run_to_export(p, tmp_path)
    g = Picks(p).gen(f"{out.id}-script-1-t1")
    f = p.dir / g.outputs["script"]
    f.write_text(f.read_text().replace("Stop scrolling.", "Something else."))
    run_export_step(p, out, next(s for s in out.steps if s.id == "export"))
    d, m = manifest(p, out)
    caps = [r for r in m["files"] if r["group"] == "captions"]
    assert len(caps) == 1  # voice-2's script is untouched
    assert any("voice-1" in n and "script changed" in n for n in m.get("notes", []))
