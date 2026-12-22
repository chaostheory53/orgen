"""Avatar (lipsync) video: the clip lasts as long as its audio, so the quote is an estimate, a run refuses a
voice longer than the approval covers, and the talking-head workflow asks for consent for a real face."""
import json
from pathlib import Path

import pytest

from orgen.catalog.video import find_video_caps
from orgen.model import VideoRequest
from orgen.picks import Picks
from orgen.pricing.video import VideoPriceReq, audio_driven, price_video
from orgen.workflows import load_template
from orgen.workflows.expand import expand

from .conftest import tiny_audio, tiny_png
from .test_expand import endpoints_for, p  # noqa: F401
from .test_expand_t3 import all_models
from .test_runner import FakeHost

AVATAR = "heygen/avatar-iv"


@pytest.fixture
def caps(video_catalog):
    return find_video_caps(video_catalog, AVATAR)


def test_only_models_whose_length_follows_the_audio_are_audio_driven(video_catalog, caps):
    assert audio_driven(caps)
    assert audio_driven(find_video_caps(video_catalog, "heygen/heygen-avatar-6"))
    assert not audio_driven(find_video_caps(video_catalog, "bytedance/seedance-2.5"))


def test_an_avatar_quote_from_a_planned_length_is_an_estimate_with_headroom(caps):
    q = price_video(caps, VideoPriceReq(duration=5, res="720p", aspect="9:16", audio=False))
    assert q.confidence == "estimate" and q.show() == "≈$0.50"  # $0.05/s × 10 s (twice the 5 s planned)
    assert "as long as its audio" in q.note and "10s" in q.lines[0].label


def test_an_avatar_quote_from_a_known_audio_uses_its_length(caps):
    q = price_video(caps, VideoPriceReq(duration=5, res="720p", aspect="9:16", audio=False, audio_s=6.2))
    assert q.confidence == "estimate" and q.total == pytest.approx(0.35)  # 7 s: whole seconds, rounded up


def test_preflight_refuses_an_avatar_with_no_voice_and_measures_a_local_one(tmp_path, caps):
    from orgen.preflight.video import check_video
    face = tiny_png(tmp_path, name="face.png")
    none = check_video(VideoRequest(id="s", model=AVATAR, prompt="talk", images=[face.name], aspect_ratio="9:16",
                                    consent="self"),
                       caps, root=tmp_path, res="720p", takes=1, hosting=None, host_max_mb=None)
    assert any(c.status == "bad" and "audio" in c.text for c in none.checks)
    voice = tiny_audio(tmp_path, seconds=3, name="line.mp3")
    got = check_video(VideoRequest(id="s", model=AVATAR, prompt="talk", images=[face.name], audios=[voice.name],
                                   aspect_ratio="9:16", consent="self"), caps, root=tmp_path, res="720p", takes=1,
                      hosting="holder", host_max_mb=50)
    assert not [c for c in got.checks if c.status == "bad"], got.checks
    assert got.price_req.audio_s == pytest.approx(3, abs=0.2) and got.quote.total == pytest.approx(0.15)


def test_a_run_refuses_a_voice_longer_than_the_approval_covers(tmp_path, caps):
    from orgen.ops.video import plan_video_step
    from orgen.project import Project
    from orgen.runner import RunError, _audio_fits
    proj = Project.init(tmp_path / "proj", "demo", 8.0)
    face = tiny_png(proj.root, name="face.png")
    short = tiny_audio(proj.root, seconds=2, name="short.mp3")
    req = VideoRequest(id="s", model=AVATAR, prompt="talk", images=[face.name], audios=[short.name],
                       aspect_ratio="9:16", duration=5)
    step = plan_video_step(proj, req, caps, res="720p", takes=1, seed=None, host=FakeHost(), ceiling_usd=None)
    _audio_fits(step, req, proj.root)  # 2 s fits the 2 s it was quoted at
    long = tiny_audio(proj.root, seconds=9, name="long.mp3")
    with pytest.raises(RunError, match=r"lasts 9\.0 s.*more than the .* approved.*nothing was sent"):
        _audio_fits(step, req.model_copy(update={"audios": [long.name]}), proj.root)
    seedance = step.model_copy(update={"caps": caps.model_copy(update={"id": "x", "durations": [5]})})
    _audio_fits(seedance, req.model_copy(update={"audios": [long.name]}), proj.root)  # not audio-driven: no check


# ----- the talking-head workflow -----

BASE = {"brief": "a steel bottle that keeps coffee hot", "hooks": ["Stop scrolling"]}


def plan_th(p, inputs):  # noqa: F811
    return expand(p, load_template("talking-head"), {**BASE, **inputs}, models=all_models(),
                  endpoints_for=endpoints_for, host=FakeHost())


def bad(plan):
    return [c.text for s in plan.steps for c in s.checks if c.status == "bad"]


def test_talking_head_makes_a_fictional_presenter_when_no_portrait_is_given(p):  # noqa: F811
    plan = plan_th(p, {})
    ids = [s.id.rsplit("-", 1)[0] if s.id[-1].isdigit() else s.id for s in plan.steps]
    assert ids[:1] == ["portrait"] and "talk" in ids and "voice" in ids and ids[-1] == "export"
    portrait = next(s for s in plan.steps if s.id.startswith("portrait"))
    assert "fictional" in portrait.request.prompt and "not a real" in portrait.request.prompt.lower()
    talk = next(s for s in plan.steps if s.id.startswith("talk"))
    assert talk.caps.id == AVATAR and talk.quote.show() == "≈$1.25" and talk.est_audio_s == 25
    assert not bad(plan), bad(plan)


def test_a_real_portrait_needs_consent(p):  # noqa: F811
    tiny_png(p.root, size=(800, 800), name="me.png")
    refused = plan_th(p, {"portrait": "me.png"})
    assert any("consent" in t for t in bad(refused)), bad(refused)
    agreed = plan_th(p, {"portrait": "me.png", "consent": "self"})
    assert not bad(agreed), bad(agreed)
    talk = next(s for s in agreed.steps if s.id.startswith("talk"))
    assert any(c.status == "ok" and "consent: self" in c.text for c in talk.checks)
    assert not any(s.id.startswith("portrait") and s.kind == "image" for s in agreed.steps)


def test_the_template_is_listed_and_valid():
    from orgen.workflows import list_templates
    from orgen.workflows.check import check_workflow
    assert "talking-head" in list_templates()
    assert not [c for c in check_workflow(load_template("talking-head")) if c.status == "bad"]


# ----- end to end on the fake backend -----

def run_th(p, tmp_path, inputs=None, voice_s=2):  # noqa: F811
    from orgen.approval import sign
    from orgen.runner import run_plan
    from .test_product_ugc_e2e import SPEECH, Fake, kw, script
    from .test_runner import KEY, NOW
    from .test_staged_runner import img, vid
    plan = plan_th(p, inputs or {})
    assert not bad(plan), bad(plan)
    plan.status = "approved"
    plan.save(p.plans_dir)
    appr = sign(plan, "tty", KEY, NOW)
    fb = Fake(tmp_path, [img()] * 2 + [SPEECH] + [vid(0.1)], [(script("Stop scrolling"), 0.0003)])
    from orgen.backends.fake import _silence

    def speak(status, dest, _s=voice_s):  # a voice of the length the test wants
        _silence(Path(dest), _s)
        return Path(dest)
    fb.download_speech = speak
    out = run_plan(p, plan, appr, **kw(fb))
    return plan, appr, fb, out


def test_e2e_a_picked_portrait_speaks_the_picked_script(p, tmp_path):  # noqa: F811
    from orgen.runner import continue_plan

    from .test_product_ugc_e2e import kw, load
    plan, appr, fb, out = run_th(p, tmp_path)
    assert out.status == "paused_at_pick"
    Picks(p).pick(f"{plan.id}-portrait-t1", "image_1", by="cli")
    Picks(p).pick(f"{plan.id}-script-1-t1", "script", by="cli")
    done = continue_plan(p, load(p, plan), appr, **kw(fb))
    assert done.status == "done", [(s.id, [t.status for t in s.takes]) for s in done.steps]
    talk = [b for b in fb.submitted if b.get("model") == AVATAR]
    assert len(talk) == 1
    kinds = [r["type"] for r in talk[0]["input_references"]]
    assert kinds == ["image_url", "audio_url"] and "duration" not in talk[0]
    import json
    exp = p.dir / next(s for s in done.steps if s.id == "export").bound["exported"]
    ad = json.loads(exp.read_text())["assembled"]
    assert len(ad) == 1 and ad[0]["captions"] and ad[0]["voice_file"] is None  # the avatar's own voice is kept


def test_e2e_a_voice_longer_than_approved_is_refused_before_the_avatar_is_sent(p, tmp_path):  # noqa: F811
    from orgen.runner import RunError, continue_plan

    from .test_product_ugc_e2e import kw, load
    plan, appr, fb, out = run_th(p, tmp_path, voice_s=30)
    Picks(p).pick(f"{plan.id}-portrait-t1", "image_1", by="cli")
    Picks(p).pick(f"{plan.id}-script-1-t1", "script", by="cli")
    with pytest.raises(RunError, match=r"talk-1: the voice lasts 30\.0 s, more than the 25 s approved"):
        continue_plan(p, load(p, plan), appr, **kw(fb))
    assert not [b for b in fb.submitted if b.get("model") == AVATAR]


# ----- review fixes -----

def _pf(tmp_path, caps, **kw):
    from orgen.preflight.video import check_video
    face = tiny_png(tmp_path, name="face.png")
    req = VideoRequest(id="s", model=AVATAR, prompt="talk", images=[face.name], aspect_ratio="9:16",
                       **{"audios": ["voice.mp3"], **kw})
    return check_video(req, caps, root=tmp_path, res="720p", takes=1, hosting="holder", host_max_mb=50)


def _bad(pf):
    return [c.text for c in pf.checks if c.status == "bad"]


def test_an_avatar_voice_given_as_a_url_is_refused(tmp_path, caps):
    got = _pf(tmp_path, caps, audios=["https://cdn.example/voice.mp3"], consent="self")
    assert any("URL" in t and "length" in t for t in _bad(got)), _bad(got)


def test_an_avatar_voice_whose_length_cannot_be_read_is_refused(tmp_path, caps):
    (tmp_path / "voice.mp3").write_bytes(b"not audio")
    got = _pf(tmp_path, caps, consent="self")
    assert any("cannot read" in t for t in _bad(got)), _bad(got)


def test_the_run_guard_refuses_a_url_or_an_unreadable_voice(tmp_path, caps):
    from orgen.ops.video import plan_video_step
    from orgen.project import Project
    from orgen.runner import RunError, _audio_fits
    proj = Project.init(tmp_path / "proj", "demo", 8.0)
    face = tiny_png(proj.root, name="face.png")
    ok = tiny_audio(proj.root, seconds=2, name="ok.mp3")
    req = VideoRequest(id="s", model=AVATAR, prompt="talk", images=[face.name], audios=[ok.name],
                       aspect_ratio="9:16", consent="self")
    step = plan_video_step(proj, req, caps, res="720p", takes=1, seed=None, host=FakeHost(), ceiling_usd=None)
    with pytest.raises(RunError, match="cannot be measured"):
        _audio_fits(step, req.model_copy(update={"audios": ["https://cdn.example/v.mp3"]}), proj.root)
    (proj.root / "junk.mp3").write_bytes(b"not audio")
    with pytest.raises(RunError, match="cannot be measured|could not measure"):
        _audio_fits(step, req.model_copy(update={"audios": ["junk.mp3"]}), proj.root)


def test_a_real_face_needs_consent_in_a_plain_shot_too(tmp_path, caps):
    tiny_audio(tmp_path, seconds=2, name="voice.mp3")
    assert any("consent" in t for t in _bad(_pf(tmp_path, caps)))
    assert not _bad(_pf(tmp_path, caps, consent=" Self "))
    assert any("consent" in t for t in _bad(_pf(tmp_path, caps, consent="yes")))


def test_old_video_plans_keep_their_hash_without_consent():
    from orgen.plan import _request_dump
    assert "consent" not in _request_dump(VideoRequest(id="s", model="m", prompt="p"))


def test_talking_head_without_hosting_is_refused_at_plan_time(p):  # noqa: F811
    plan = expand(p, load_template("talking-head"), BASE, models=all_models(), endpoints_for=endpoints_for,
                  host=None)
    assert any("hosting" in t for t in bad(plan)), bad(plan)


def test_the_approved_avatar_length_follows_the_voice_steps_cap(p):  # noqa: F811
    from orgen.ops.audio import bound_chars
    plan = plan_th(p, {"seconds": 10})
    voice = next(s for s in plan.steps if s.id.startswith("voice"))
    talk = next(s for s in plan.steps if s.id.startswith("talk"))
    assert talk.est_audio_s == -(-bound_chars(voice.est_chars) // 12)  # 300 chars at 12 a second → 25 s
    assert talk.quote.show() == "≈$1.25"


def test_a_real_face_behind_an_image_step_still_needs_consent(p):  # noqa: F811
    tiny_png(p.root, size=(800, 800), name="me.png")
    wf = json.loads(json.dumps(load_template("talking-head").model_dump(by_alias=True)))
    wf["steps"][0].pop("when_missing")
    wf["steps"][0]["in"] = {"refs": "inputs.portrait"}
    from orgen.workflows import parse_workflow
    plan = expand(p, parse_workflow(wf, "test"), {**BASE, "portrait": "me.png"}, models=all_models(),
                  endpoints_for=endpoints_for, host=FakeHost())
    assert any("consent" in t for t in bad(plan)), bad(plan)


# ----- minors -----

def test_avatar_models_are_not_suggested_for_a_plain_clip(video_catalog):
    from orgen.suggest import suggest_video
    req = VideoPriceReq(duration=5, res="720p", aspect="9:16", audio=False, n_images=1)
    out = suggest_video(req, video_catalog, mode="reference", limit=100)
    avatar = next(s for s in out.items if s.model == AVATAR)
    assert not avatar.fits and "voice" in avatar.reason


def test_an_unknown_workflow_rule_is_refused():
    from orgen.workflows import parse_workflow
    from orgen.workflows.check import check_workflow
    wf = load_template("guide-clip").model_dump(by_alias=True)
    wf["rules"] = {"structure_must_be_orignal": True}
    got = [c.text for c in check_workflow(parse_workflow(wf, "test")) if c.status == "bad"]
    assert any("structure_must_be_orignal" in t and "structure_must_be_original" in t for t in got), got


def test_an_avatar_fed_by_a_voice_with_two_takes_is_refused(p):  # noqa: F811
    from orgen.workflows import parse_workflow
    wf = load_template("talking-head").model_dump(by_alias=True)
    next(s for s in wf["steps"] if s["id"] == "voice")["params"]["takes"] = 2
    plan = expand(p, parse_workflow(wf, "test"), BASE, models=all_models(), endpoints_for=endpoints_for,
                  host=FakeHost())
    assert any("one voice" in t and "2 takes" in t for t in bad(plan)), bad(plan)
