"""Continuity across a chain (free) and the export with a sequence of in/out points (R10)."""
import json

import httpx

from orgen.board import render_board
from orgen.config import load_settings
from orgen.media import last_frame
from orgen.picks import Picks
from orgen.plan import Plan
from orgen.qa import CONTINUITY_FLAG, continuity_score, continuity_text
from orgen.studio import Studio

from .conftest import tiny_png, tiny_video
from .test_expand import p  # noqa: F401
from .test_staged_runner import img, vid
from .test_staged_runner_t3 import cont, gen, gid, to_board


def test_continuity_same_frame_high_different_low(tmp_path):
    clip = tiny_video(tmp_path, seconds=2, name="a.mp4")
    first = tmp_path / "first.png"
    import subprocess
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(clip), "-frames:v", "1", str(first)], check=True)
    assert continuity_score(first, clip) > 0.9
    other = tiny_png(tmp_path, size=(320, 180), name="flat.png")
    assert continuity_score(other, clip) < CONTINUITY_FLAG
    assert continuity_text({"continuity": {"score": 0.82, "flagged": False}}) == "✓ continuity 0.82"
    assert continuity_text({"continuity": {"score": 0.2, "flagged": True}}) == "⚑ continuity 0.20"
    assert continuity_text({}) is None


def _two_clips(p, tmp_path):  # noqa: F811
    plan, appr, fb = to_board(p, tmp_path)
    cont(p, plan, appr, fb)
    Picks(p).pick(gid(plan, "board"), "image_1", by="cli")
    fb.script = [vid(), vid(), vid()]
    cont(p, plan, appr, fb)
    Picks(p).pick(gid(plan, "clips-1"), "clip", by="cli")
    cont(p, plan, appr, fb)
    return plan, appr, fb


def test_continuity_written_on_next_clip(p, tmp_path):  # noqa: F811
    plan, appr, fb = _two_clips(p, tmp_path)
    c = gen(p, plan, "clips-2")["qa"]["continuity"]
    assert 0 <= c["score"] <= 1 and c["after"] == gid(plan, "clips-1") and "flagged" in c
    assert "continuity" not in gen(p, plan, "clips-1")["qa"]


def test_status_and_board_show_continuity(p, tmp_path):  # noqa: F811
    plan, appr, fb = _two_clips(p, tmp_path)
    text = "\n".join(Studio(p, load_settings(p.dir), httpx.Client()).status_lines(
        Plan.load(p.plans_dir / f"{plan.id}.json")))
    assert "continuity" in text
    assert "continuity" in render_board(p)


def test_export_sequence_in_out_points(p, tmp_path):  # noqa: F811
    plan, appr, fb = _two_clips(p, tmp_path)
    Picks(p).pick(gid(plan, "clips-2"), "clip", by="cli")
    cont(p, plan, appr, fb)
    Picks(p).pick(gid(plan, "clips-3"), "clip", by="cli")
    out = cont(p, plan, appr, fb)
    assert out.status == "done"
    exp = p.dir / next(s for s in out.steps if s.id == "export").bound["exported"]
    m = json.loads(exp.read_text())
    seq = m["sequence"]
    assert [r["order"] for r in seq] == [1, 2, 3] and seq[0]["step"] == "clips-1"
    assert seq[0]["in"] == 0.0 and seq[0]["out"] > 0 and seq[1]["start"] == seq[0]["out"]
    assert m["film_seconds"] == round(sum(r["out"] - r["in"] for r in seq), 3)
    assert all((exp.parent / r["file"]).exists() for r in seq)
    assert "continuity" in seq[1] and "continuity" not in seq[0]


def test_export_includes_audio_and_srt(tmp_path):
    from datetime import datetime, timezone

    from orgen.approval import sign
    from orgen.backends.fake import FakeBackend
    from orgen.export import export_plan
    from orgen.ops.audio import plan_music, plan_transcribe
    from orgen.model import MusicRequest, TranscribeRequest
    from orgen.project import Project
    from orgen.runner import run_plan
    from .conftest import tiny_audio
    from .test_audio_runner import SONG, STT
    from .test_runner import KEY, NOW, ROOMY, FakeHost
    p = Project.init(tmp_path / "proj", "demo", 8.0)
    tiny_audio(p.root, 1, name="talk.wav")
    steps = [plan_music(p, MusicRequest(id="music", model="google/lyria-4", prompt="x"), SONG),
             plan_transcribe(p, TranscribeRequest(id="transcript", model="x/stt", source="talk.wav"), STT, host=None)]
    plan = Plan(id="ex1", workflow=None, steps=steps, created=datetime.now(timezone.utc), status="approved")
    plan.save(p.plans_dir)
    run_plan(p, plan, sign(plan, "tty", KEY, NOW), backend=FakeBackend([], tiny_video(tmp_path, name="o.mp4")),
             host=FakeHost(), key=KEY, room=ROOMY, now=NOW, on_status=lambda s: None, sleep=lambda s: None)
    res = export_plan(p, Plan.load(p.plans_dir / "ex1.json"), only_picked=False)
    names = sorted(f.name for f in res.files)
    assert names == ["music-1.wav", "transcript-1.json", "transcript-2.srt"]
