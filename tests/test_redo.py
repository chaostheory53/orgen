"""Redo one cell of a plan that has run (`orgen redo PLAN clips-3`): a new small plan with that step and what
depends on it, its other inputs taken from the original's picks, quoted afresh, and the original's export
taking the redo's result in place of the old one."""
import json

import pytest

from orgen.approval import sign
from orgen.picks import Picks
from orgen.plan import Plan, plan_hash
from orgen.redo import RedoError, plan_redo, redo_set
from orgen.runner import continue_plan, run_plan

from .test_expand import endpoints_for, p  # noqa: F401
from .test_expand_t3 import all_models
from .test_product_ugc_e2e import SPEECH, Fake, first_wave, kw, load, pick_all, script, speeches, videos
from .test_runner import KEY, NOW, FakeHost
from .test_staged_runner import vid


def finished(p, tmp_path):  # noqa: F811
    plan, appr, fb, out = first_wave(p, tmp_path)
    pick_all(p, plan, "scenes", 4, "image_1")
    pick_all(p, plan, "script", 2, "script")
    done = continue_plan(p, load(p, plan), appr, **kw(fb))
    assert done.status == "done"
    return done


def redo(p, plan, sid, **kw_):  # noqa: F811
    return plan_redo(p, plan, sid, models=all_models(), endpoints_for=endpoints_for, host=FakeHost(), **kw_)


def run(p, tmp_path, r, script_):  # noqa: F811
    r.status = "approved"
    r.save(p.plans_dir)
    fb = Fake(tmp_path, script_, [(script("Stop scrolling"), 0.0003)])
    return run_plan(p, r, sign(r, "tty", KEY, NOW), **kw(fb)), fb


def test_a_clip_is_redone_alone_from_its_picked_scene(p, tmp_path):  # noqa: F811
    plan = finished(p, tmp_path)
    r = redo(p, plan, "clips-3", takes=2)
    assert [s.id for s in r.steps] == ["clips-3", "drift-3"] and r.redo_of == plan.id
    st = r.steps[0]
    assert len(st.takes) == 2 and st.cell == next(s for s in plan.steps if s.id == "clips-3").cell
    scene = Picks(p).picks()  # the first frame is the file scenes-3's pick made, not a placeholder
    assert st.request.first_frame.startswith(".orgen/gens/") or "gens/" in st.request.first_frame
    assert scene and not [c for c in st.checks if c.status == "bad"]
    assert st.quote.total is not None and r.max_usd == pytest.approx(st.quote.total * 2 + r.steps[1].ceiling_usd)
    assert "redo of clips-3" in r.notes[0]


def test_redoing_a_scene_also_redoes_the_clip_that_starts_on_it(p):  # noqa: F811
    from .test_product_ugc_e2e import plan_for
    plan, _ = plan_for(p, {"brief": "b", "hooks": ["h"], "aspects": ["9:16", "1:1"]})
    assert [s.id for s in redo_set(plan, "scenes-2")] == ["scenes-2", "clips-2", "drift-2"]
    assert [s.id for s in redo_set(plan, "script-1")] == ["script-1", "voice-1"]


def test_a_redone_voice_speaks_the_picked_script_and_keeps_its_captions(p, tmp_path):  # noqa: F811
    plan = finished(p, tmp_path)
    r = redo(p, plan, "voice-2")
    st = r.steps[0]
    assert st.text_from is None and st.request.text == "You need this. Hot coffee all day."
    assert st.script_file and st.script_file.endswith("script.json") and st.quote.confidence == "exact"


def test_the_original_export_takes_the_redone_clip(p, tmp_path):  # noqa: F811
    plan = finished(p, tmp_path)
    old = json.loads((p.dir / next(s for s in plan.steps if s.id == "export").bound["exported"]).read_text())
    r = redo(p, plan, "clips-3")
    out, fb = run(p, tmp_path, r, [vid()])
    assert out.status == "done" and len(videos(fb)) == 1
    from orgen.export import run_export_step
    plan = load(p, plan)
    res = run_export_step(p, plan, next(s for s in plan.steps if s.id == "export"))
    m = json.loads(res.manifest.read_text())
    clip3 = [f for f in m["files"] if f["group"] == "clip" and f["step"] == "clips-3"]
    assert len(clip3) == 1 and clip3[0]["gen_id"].startswith(r.id)
    assert any("clips-3: from the redo" in n for n in m["notes"])
    assert len(m["matrix"]) == len(old["matrix"]) and len(m["assembled"]) == len(old["assembled"])


def test_a_redo_with_takes_to_pick_waits_for_its_pick_before_standing_in(p, tmp_path):  # noqa: F811
    plan = finished(p, tmp_path)
    r = redo(p, plan, "scenes-1")  # scenes are picked, and clips-1 waits for that pick
    assert [s.id for s in r.steps] == ["scenes-1", "clips-1", "drift-1"]
    from .test_staged_runner import img
    out, fb = run(p, tmp_path, r, [img(), img(), vid()])
    assert out.status == "paused_at_pick"
    from orgen.export import _Exporter
    assert "scenes-1" not in _Exporter(p, load(p, plan)).redone  # no pick yet: the old one stays


def test_redo_refuses_a_plan_that_has_not_run_and_an_unknown_step(p, tmp_path):  # noqa: F811
    from .test_product_ugc_e2e import plan_for
    plan, _ = plan_for(p, {"brief": "b", "hooks": ["h"]})
    with pytest.raises(RedoError, match="redo a cell once the plan has run"):
        redo(p, plan, "clips-1")
    plan.status = "done"
    with pytest.raises(RedoError, match="has no step nope"):
        redo(p, plan, "nope")
    with pytest.raises(RedoError, match="only a generated step"):
        redo(p, plan, "export")


def test_a_plan_without_redo_keeps_its_hash(p, tmp_path):  # noqa: F811
    from .test_product_ugc_e2e import plan_for
    plan, _ = plan_for(p, {"brief": "b", "hooks": ["h"]})
    h = plan_hash(plan)
    assert plan_hash(Plan.model_validate(json.loads(plan.model_dump_json()))) == h
    assert plan_hash(plan.model_copy(update={"redo_of": "x"})) != h


def test_a_talking_head_clip_redone_from_a_fictional_portrait_needs_no_consent(p, tmp_path):  # noqa: F811
    from .test_avatar import run_th
    plan, appr, fb, out = run_th(p, tmp_path)
    Picks(p).pick(f"{plan.id}-portrait-t1", "image_1", by="cli")
    Picks(p).pick(f"{plan.id}-script-1-t1", "script", by="cli")
    done = continue_plan(p, load(p, plan), appr, **kw(fb))
    assert done.status == "done"
    r = redo(p, done, "talk-1")
    st = r.steps[0]
    assert [s.id for s in r.steps] == ["talk-1"] and st.request.images[0].startswith(".orgen/gens/") or \
        "gens/" in st.request.images[0]
    assert not [c.text for c in st.checks if c.status == "bad"]
    assert st.est_audio_s is not None and st.quote.confidence == "estimate"


def test_cli_redo_prints_the_quote_and_export_runs_the_workflow_export_again(p, tmp_path, monkeypatch):  # noqa: F811
    import io

    from orgen import cli
    plan = finished(p, tmp_path)
    monkeypatch.setattr("orgen.studio.Studio.plan_redo",
                        lambda self, pid, sid, takes=None, max_usd=None: redo(p, load(p, plan), sid, takes=takes))
    monkeypatch.setattr("orgen.studio.Studio.key_budget", lambda self: __import__("orgen.budget").budget.KeyBudget())
    out = io.StringIO()
    rc = cli.run(["redo", plan.id, "clips-2"], out=out, stdin=io.StringIO(), project_dir=p.dir)
    text = out.getvalue()
    assert rc == 0 and "clips-2" in text and "next: `orgen approve" in text and "redo of clips-2" in text
    out = io.StringIO()
    assert cli.run(["export", plan.id], out=out, stdin=io.StringIO(), project_dir=p.dir) == 0, out.getvalue()
    m = json.loads((p.dir / "exports" / "product-ugc" / plan.id / "manifest.json").read_text())
    assert "matrix" in m and "assembled" in m  # the workflow's own export, not the flat list of picks


# ----- review fixes -----

def test_a_redo_stands_in_only_once_every_step_in_it_has_its_take(p, tmp_path):  # noqa: F811
    from orgen.export import _Exporter
    from .test_staged_runner import img
    plan = finished(p, tmp_path)
    r = redo(p, plan, "scenes-1")
    out, fb = run(p, tmp_path, r, [img(), img(), vid()])
    Picks(p).pick(f"{r.id}-scenes-1-t1", "image_1", by="cli")  # the new scene is picked, its clip not made yet
    ex = _Exporter(p, load(p, plan))
    assert ex.redone == {} and any("not used yet" in n for n in ex.notes)


def test_redo_waits_until_what_depends_on_the_cell_has_run(p, tmp_path):  # noqa: F811
    plan, appr, fb, out = first_wave(p, tmp_path)
    assert out.status == "paused_at_pick"
    with pytest.raises(RedoError, match=r"clips-1, drift-1 have not run yet .*so nothing is made twice"):
        redo(p, load(p, plan), "scenes-1")


def test_a_fixed_seed_moves_on_past_the_takes_being_redone(p, tmp_path):  # noqa: F811
    plan = finished(p, tmp_path)
    st = next(s for s in plan.steps if s.id == "scenes-2")
    st.request = st.request.model_copy(update={"seed": 7})
    r = redo(p, plan, "scenes-2")
    assert [t.seed for t in r.steps[0].takes] == [9, 10] and r.steps[0].request.seed == 9
    assert any("seed 7 gave the takes being redone" in n for n in r.notes)


def test_max_usd_is_the_redone_step_s_total_and_a_redo_of_a_redo_points_at_the_root(p, tmp_path):  # noqa: F811
    plan = finished(p, tmp_path)
    r = redo(p, plan, "voice-1", takes=4, ceiling_usd=1.0)
    assert r.steps[0].max_usd <= 1.0 + 1e-9
    out, fb = run(p, tmp_path, r, [SPEECH] * 4)
    r2 = redo(p, load(p, r), "voice-1")
    assert r2.redo_of == plan.id


def test_a_redone_voice_keeps_captions_timed_by_its_own_transcript(p, tmp_path):  # noqa: F811
    from orgen.export import run_export_step
    from .test_timed_captions import WORDS
    from .test_timed_captions import long_voices
    plan, appr, fb, out = first_wave(p, tmp_path, {"timed_captions": "yes", "hooks": ["Stop scrolling"]})
    long_voices(fb)
    fb.transcribe_script = [{"text": "x", **WORDS, "usage": {"cost": 0.00001}}]
    pick_all(p, plan, "scenes", 4, "image_1")
    pick_all(p, plan, "script", 1, "script")
    plan = continue_plan(p, load(p, plan), appr, **kw(fb))
    r = redo(p, plan, "voice-1")
    assert [s.id for s in r.steps] == ["voice-1", "timing-1"]
    r.status = "approved"
    r.save(p.plans_dir)
    fb2 = Fake(tmp_path, [SPEECH])
    long_voices(fb2)
    fb2.transcribe_script = [{"text": "x", **WORDS, "usage": {"cost": 0.00001}}]
    assert run_plan(p, r, sign(r, "tty", KEY, NOW), **kw(fb2)).status == "done"
    plan = load(p, plan)
    res = run_export_step(p, plan, next(s for s in plan.steps if s.id == "export"))
    srt = next(res.dir.glob("captions-*.srt")).read_text()
    assert "00:00:00,200 -->" in srt and any("voice-1: from the redo" in n for n in res.notes)


def test_an_unreadable_clip_is_a_note_not_a_crash_and_a_second_export_keeps_the_first(p, tmp_path):  # noqa: F811
    from orgen.export import run_export_step
    plan = finished(p, tmp_path)
    exp = p.dir / next(s for s in plan.steps if s.id == "export").bound["exported"]
    g = json.loads((p.gens_dir / f"{plan.id}-clips-1-t1" / "gen.json").read_text())
    (p.dir / g["outputs"]["clip"]).write_bytes(b"not a video")
    res = run_export_step(p, plan, next(s for s in plan.steps if s.id == "export"))
    assert any("not made" in n for n in res.notes) and exp.is_file()
    # the ad that could not be made this time is named, and its earlier file is left alone
    assert any(n.startswith("no longer part of this export") and "ad-1-" in n for n in res.notes)


def test_takes_on_a_text_step_is_refused_not_ignored(p, tmp_path):  # noqa: F811
    plan = finished(p, tmp_path)
    with pytest.raises(RedoError, match=r"script-1 is a text step: it makes one take"):
        redo(p, plan, "script-1", takes=3)


def test_a_redone_clip_is_held_to_the_packshots_again(p, tmp_path):  # noqa: F811
    plan = finished(p, tmp_path)
    old = next(s for s in plan.steps if s.kind == "critique" and s.request.subject == "clips-3")
    r = redo(p, plan, "clips-3", takes=2)
    assert [s.id for s in r.steps] == ["clips-3", old.id]
    drift = r.steps[1]
    assert drift.request == old.request and len(drift.takes) == 2  # one critique per take of the new clip
    assert drift.quote.lines and drift.ceiling_usd == pytest.approx(2 * old.ceiling_usd)
    with pytest.raises(RedoError, match="only a generated step can be redone"):
        redo(p, plan, old.id)
    out, fb = run(p, tmp_path, r, [vid(), vid()])
    assert out.status == "done" and len(fb.chats) == 2
