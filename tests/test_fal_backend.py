"""The fal video backend: fal's queue API (submit, status, result), the request body built from a fal
endpoint's own input schema, `fal:` model ids in plans, and a price that stays `?` (fal publishes prices
only with a key). Queue answers are hand-written from fal's docs (tests/fixtures/fal/queue/README.md)."""
import json
from pathlib import Path

import httpx
import pytest

from orgen.backends.base import BackendError, DispatchUncertain, Job, JobStatus, NotSubmitted
from orgen.backends.fal import QUEUE, FalBackend
from orgen.backends.route import RoutingBackend
from orgen.catalog.fal import FAL_API, FAL_PREFIX, fal_entries, fal_ids, fal_video_caps
from orgen.catalog.video import find_video_caps
from orgen.model import VideoRequest
from orgen.ops.video import plan_shot
from orgen.ops.video_body import build_fal_body
from orgen.pricing.video import VideoPriceReq, price_video
from orgen.project import Project

from .conftest import tiny_png
from .test_cli_workflow import wproj  # noqa: F401
from .test_cli_image import iproj, proj  # noqa: F401

FIX = Path(__file__).parent / "fixtures" / "fal"
REF = "bytedance/seedance-2.5/reference-to-video"
I2V = "bytedance/seedance-2.5/image-to-video"
RID = "0f3c8a52-5d6e-4b1a-9c2d-7e8f90a1b2c3"
BASE = f"{QUEUE}/bytedance/seedance-2.5/requests/{RID}"
KEY = "fal-test-key-k9x2q7"


def load(name: str) -> dict:
    return json.loads((FIX / name).read_text())


def entry(name: str = "openapi-seedance-2.5-reference-to-video.json") -> dict:
    return load(name)["models"][0]


def backend(client: httpx.Client) -> FalBackend:
    return FalBackend(KEY, client, sleep=lambda s: None)


# ----- caps and ids -----

def test_caps_keep_the_schema_fields_so_the_body_sends_only_what_fal_takes():
    caps = fal_video_caps(entry())
    assert {"prompt", "image_urls", "video_urls", "audio_urls", "duration", "seed"} <= set(caps.passthrough)


def test_find_video_caps_reads_a_fal_entry_under_its_prefixed_id(video_catalog):
    caps = find_video_caps(video_catalog + [entry()], FAL_PREFIX + REF)
    assert caps.id == "fal:" + REF and caps.seed and "video" in caps.inputs
    with pytest.raises(KeyError, match="fal"):
        find_video_caps(video_catalog, "fal:no/such-model")


def test_fal_ids_are_found_anywhere_in_a_spec():
    spec = {"model": "fal:a/b", "steps": [{"params": {"model": "openai/sora"}}, {"x": ["fal:c/d/e", 3]}]}
    assert fal_ids(spec) == {"fal:a/b", "fal:c/d/e"}


def test_fal_entries_fetch_each_endpoint_with_its_schema_and_no_key(respx_mock):
    route = respx_mock.get(FAL_API + "/models").respond(json=load("openapi-seedance-2.5-reference-to-video.json"))
    with httpx.Client() as c:
        got = fal_entries(c, {"fal:" + REF})
    assert got and got[0]["endpoint_id"] == REF
    req = route.calls[0].request
    assert req.url.params["endpoint_id"] == REF and req.url.params["expand"] == "openapi-3.0"
    assert "authorization" not in {k.lower() for k in req.headers}


def test_fal_entries_name_an_endpoint_fal_does_not_have(respx_mock):
    respx_mock.get(FAL_API + "/models").respond(404, json=load("unknown-endpoint-404.json"))
    with httpx.Client() as c, pytest.raises(KeyError, match="fal has no endpoint no/such-model"):
        fal_entries(c, {"fal:no/such-model"})


# ----- price -----

def test_a_fal_price_is_unknown_never_zero():
    caps = find_video_caps([entry()], FAL_PREFIX + REF)
    q = price_video(caps, VideoPriceReq(duration=5, res="480p", aspect="16:9", audio=False))
    assert q.total is None and q.confidence == "unknown" and q.show() == "?"
    assert "FAL_KEY" in q.note and "--max-usd" in q.note


def test_a_fal_shot_plans_with_a_question_mark_and_needs_a_ceiling(tmp_path, video_catalog):
    p = Project.init(tmp_path / "proj", "demo", 8.0)
    tiny_png(p.root, name="still.png")
    (p.shots_dir / "s.json").write_text(json.dumps({"prompt": "@Image1 at dusk", "images": ["still.png"],
                                                    "duration": 5, "model": "fal:" + REF}))
    models = video_catalog + [entry()]
    open_plan = plan_shot(p, "s", models=models)
    assert open_plan.max_usd is None and open_plan.steps[0].quote.show() == "?"
    capped = plan_shot(p, "s", models=models, ceiling_usd=1.5)
    assert capped.max_usd == 1.5
    assert not [c for c in capped.steps[0].checks if c.status == "bad"]


# ----- body -----

def test_body_uses_the_endpoint_field_names(tmp_path):
    caps = find_video_caps([entry()], FAL_PREFIX + REF)
    img = tiny_png(tmp_path, name="look.png")
    req = VideoRequest(id="s", model=caps.id, prompt="@Image1 walks", images=[img.name], duration=6,
                       aspect_ratio="9:16", generate_audio=False, passthrough={"bitrate_mode": "high", "nope": 1})
    body = build_fal_body(req, caps, root=tmp_path, res="480p", seed=7, video_urls=["https://h.example/g.mp4"],
                          audio_urls=[])
    assert body["model"] == "fal:" + REF and body["prompt"] == "@Image1 walks"
    assert body["duration"] == "6"  # the schema's enum holds strings
    assert body["resolution"] == "480p" and body["aspect_ratio"] == "9:16" and body["seed"] == 7
    assert body["generate_audio"] is False
    assert body["image_urls"][0].startswith("data:image/png;base64,")
    assert body["video_urls"] == ["https://h.example/g.mp4"] and "audio_urls" not in body
    assert body["bitrate_mode"] == "high" and "nope" not in body  # only fields the endpoint takes


def test_body_frames_go_to_the_frame_fields_and_unsupported_ones_are_dropped(tmp_path):
    caps = find_video_caps([entry("openapi-seedance-2.5-image-to-video.json")], FAL_PREFIX + I2V)
    a, b = tiny_png(tmp_path, name="a.png"), tiny_png(tmp_path, name="b.png")
    req = VideoRequest(id="s", model=caps.id, prompt="turn", first_frame=a.name, last_frame=b.name, duration=5,
                       aspect_ratio="16:9")
    body = build_fal_body(req, caps, root=tmp_path, res="720p", seed=3, video_urls=[], audio_urls=[])
    assert body["image_url"].startswith("data:") and body["end_image_url"].startswith("data:")
    assert "seed" not in body  # this endpoint has no seed
    assert "aspect_ratio" not in body  # it lists no aspect ratios (always `auto`)


# ----- queue API -----

def test_submit_posts_to_the_queue_with_the_key_and_without_the_model_field(respx_mock):
    route = respx_mock.post(f"{QUEUE}/{REF}").respond(200, json=load("queue/submit.json"))
    with httpx.Client() as c:
        job = backend(c).submit_video({"model": "fal:" + REF, "prompt": "p", "duration": "5"})
    sent = route.calls[0].request
    assert sent.headers["authorization"] == f"Key {KEY}"
    assert json.loads(sent.content) == {"prompt": "p", "duration": "5"}
    assert job.id == f"fal:bytedance/seedance-2.5/requests/{RID}"


def test_submit_refusals_and_unreachable_are_not_submitted(respx_mock):
    respx_mock.post(f"{QUEUE}/{REF}").respond(422, json={"detail": [{"msg": f"bad prompt {KEY}"}]})
    with httpx.Client() as c, pytest.raises(NotSubmitted) as e:
        backend(c).submit_video({"model": "fal:" + REF, "prompt": "p"})
    assert KEY not in str(e.value) and "422" in str(e.value)
    respx_mock.post(f"{QUEUE}/{REF}").mock(side_effect=httpx.ConnectError("down"))
    with httpx.Client() as c, pytest.raises(NotSubmitted, match="nothing was sent"):
        backend(c).submit_video({"model": "fal:" + REF, "prompt": "p"})


def test_submit_429_waits_then_gives_up_without_sending(respx_mock):
    route = respx_mock.post(f"{QUEUE}/{REF}").respond(429)
    with httpx.Client() as c, pytest.raises(NotSubmitted, match="rate limited"):
        backend(c).submit_video({"model": "fal:" + REF, "prompt": "p"})
    assert route.call_count == 4


@pytest.mark.parametrize("answer", [httpx.Response(500), httpx.Response(200, json={"no": "id"}),
                                    httpx.ReadTimeout("slow")])
def test_submit_answers_that_may_hide_a_job_are_uncertain(respx_mock, answer):
    route = respx_mock.post(f"{QUEUE}/{REF}")
    route.mock(side_effect=answer) if isinstance(answer, Exception) else route.mock(return_value=answer)
    with httpx.Client() as c, pytest.raises(DispatchUncertain, match="fal.ai/dashboard"):
        backend(c).submit_video({"model": "fal:" + REF, "prompt": "p"})


def test_submit_refuses_a_model_that_is_not_fal():
    with httpx.Client() as c, pytest.raises(NotSubmitted, match="not a fal model"):
        backend(c).submit_video({"model": "openai/sora-2", "prompt": "p"})


def test_a_response_url_off_the_queue_is_never_trusted(respx_mock):
    respx_mock.post(f"{QUEUE}/{REF}").respond(200, json={**load("queue/submit.json"),
                                                         "response_url": "https://evil.example/r/1"})
    with httpx.Client() as c:
        job = backend(c).submit_video({"model": "fal:" + REF, "prompt": "p"})
    assert job.id == f"fal:bytedance/seedance-2.5/requests/{RID}"  # rebuilt from the endpoint and request id


@pytest.mark.parametrize("fixture,status,detail", [("status-in-queue.json", "pending", "queue position 2"),
                                                   ("status-in-progress.json", "in_progress", None)])
def test_status_while_waiting(respx_mock, fixture, status, detail):
    respx_mock.get(f"{BASE}/status").respond(200, json=load(f"queue/{fixture}"))
    with httpx.Client() as c:
        st = backend(c).get_video(Job(id=f"fal:bytedance/seedance-2.5/requests/{RID}"))
    assert st.status == status and st.status_detail == detail and not st.terminal


def test_status_completed_fetches_the_result_and_its_video_url(respx_mock):
    respx_mock.get(f"{BASE}/status").respond(200, json=load("queue/status-completed.json"))
    result = respx_mock.get(BASE).respond(200, json=load("queue/result.json"))
    with httpx.Client() as c:
        st = backend(c).get_video(Job(id=f"fal:bytedance/seedance-2.5/requests/{RID}"))
    assert result.calls[0].request.headers["authorization"] == f"Key {KEY}"
    assert st.status == "completed" and st.urls == ["https://media.example/files/clip-0f3c.mp4"]
    assert st.usage is None  # fal does not say what it billed: the ledger keeps the estimate


def test_a_failed_result_is_a_failed_take(respx_mock):
    respx_mock.get(f"{BASE}/status").respond(200, json=load("queue/status-completed.json"))
    respx_mock.get(BASE).respond(422, json=load("queue/result-error.json"))
    with httpx.Client() as c:
        st = backend(c).get_video(Job(id=f"fal:bytedance/seedance-2.5/requests/{RID}"))
    assert st.status == "failed" and "could not be downloaded" in str(st.error)


def test_status_poll_retries_a_rate_limit_and_reports_other_errors(respx_mock):
    respx_mock.get(f"{BASE}/status").mock(side_effect=[httpx.Response(429),
                                                       httpx.Response(200, json=load("queue/status-in-queue.json"))])
    with httpx.Client() as c:
        assert backend(c).get_video(Job(id=f"fal:bytedance/seedance-2.5/requests/{RID}")).status == "pending"
    respx_mock.get(f"{BASE}/status").respond(500, text=f"oops {KEY}")
    with httpx.Client() as c, pytest.raises(BackendError) as e:
        backend(c).get_video(Job(id=f"fal:bytedance/seedance-2.5/requests/{RID}"))
    assert KEY not in str(e.value)


@pytest.mark.parametrize("job_id", ["openrouter-job-1", "fal:../../etc/requests/x", "fal:a/b/requests/x y"])
def test_a_job_id_that_is_not_a_fal_request_is_refused(job_id):
    with httpx.Client() as c, pytest.raises(BackendError):
        backend(c).get_video(Job(id=job_id))


def test_download_sends_no_key_and_only_over_https(respx_mock, tmp_path):
    media = respx_mock.get("https://media.example/files/clip-0f3c.mp4").respond(200, content=b"MP4")
    st = JobStatus(id="fal:x", status="completed", urls=["https://media.example/files/clip-0f3c.mp4"])
    with httpx.Client() as c:
        backend(c).download_video(st, tmp_path / "clip.mp4")
    assert (tmp_path / "clip.mp4").read_bytes() == b"MP4"
    assert "authorization" not in {k.lower() for k in media.calls[0].request.headers}
    with httpx.Client() as c, pytest.raises(BackendError):
        backend(c).download_video(st.model_copy(update={"urls": ["http://media.example/x.mp4"]}), tmp_path / "y.mp4")


# ----- routing -----

class Recorder:
    def __init__(self, name):
        self.name, self.calls = name, []

    def __getattr__(self, attr):
        def call(*a, **k):
            self.calls.append(attr)
            return f"{self.name}:{attr}"
        return call


def test_routing_sends_fal_models_and_jobs_to_fal_and_the_rest_to_openrouter(tmp_path):
    orr, fal = Recorder("or"), Recorder("fal")
    r = RoutingBackend(openrouter=orr, fal=fal)
    assert r.submit_video({"model": "fal:a/b"}) == "fal:submit_video"
    assert r.submit_video({"model": "google/veo-3"}) == "or:submit_video"
    assert r.get_video(Job(id="fal:a/b/requests/1")) == "fal:get_video"
    assert r.get_video(Job(id="j1")) == "or:get_video"
    assert r.download_video(JobStatus(id="fal:a/b/requests/1", status="completed"), tmp_path / "c") == "fal:download_video"
    assert r.submit_image({"model": "x"}) == "or:submit_image" and r.chat({}) == "or:chat"


def test_routing_without_a_fal_key_refuses_before_sending():
    r = RoutingBackend(openrouter=Recorder("or"), fal=None)
    with pytest.raises(NotSubmitted, match="FAL_KEY"):
        r.submit_video({"model": "fal:a/b"})
    with pytest.raises(BackendError, match="FAL_KEY"):
        r.get_video(Job(id="fal:a/b/requests/1"))


def test_routing_without_an_openrouter_key_refuses_openrouter_calls():
    r = RoutingBackend(openrouter=None, fal=Recorder("fal"))
    with pytest.raises(NotSubmitted, match="OPENROUTER_API_KEY"):
        r.submit_video({"model": "google/veo-3"})


# ----- wiring: settings, studio, runner -----

def test_settings_read_fal_key(tmp_path, monkeypatch):
    from orgen.config import load_settings
    monkeypatch.setenv("FAL_KEY", KEY)
    assert load_settings(tmp_path).fal_key.get_secret_value() == KEY


def test_studio_backend_routes_by_the_keys_it_has(tmp_path):
    from orgen.config import Settings
    from orgen.studio import Studio
    p = Project.init(tmp_path / "proj", "demo", 8.0)
    with httpx.Client() as c:
        b = Studio(p, Settings(fal_key=KEY), c).backend()
        assert isinstance(b, RoutingBackend) and isinstance(b.fal, FalBackend) and b.openrouter is None
        with pytest.raises(ValueError, match="OPENROUTER_API_KEY"):
            Studio(p, Settings(), c).backend()


def test_studio_plans_a_fal_shot_from_that_endpoint_s_schema(tmp_path, respx_mock, video_catalog):
    from orgen.catalog.fetch import API
    from orgen.config import Settings
    from orgen.runner import _bodies
    from orgen.studio import PlanSpec, Studio
    p = Project.init(tmp_path / "proj", "demo", 8.0)
    tiny_png(p.root, name="still.png")
    (p.shots_dir / "s.json").write_text(json.dumps({"prompt": "@Image1 at dusk", "images": ["still.png"],
                                                    "duration": 5, "model": "fal:" + REF}))
    respx_mock.get(API + "/videos/models").respond(json={"data": video_catalog})
    fal = respx_mock.get(FAL_API + "/models").respond(json=load("openapi-seedance-2.5-reference-to-video.json"))
    with httpx.Client() as c:
        plan = Studio(p, Settings(), c).plan(PlanSpec(shot="s", max_usd=2))
    step = plan.steps[0]
    assert fal.call_count == 1 and step.caps.id == "fal:" + REF and plan.max_usd == 2
    body = _bodies(p, step, {})(step.takes[0])
    assert body["model"] == "fal:" + REF and body["image_urls"][0].startswith("data:")
    assert "input_references" not in body and "frame_images" not in body  # not the OpenRouter shape


def test_studio_plans_an_openrouter_shot_without_calling_fal(tmp_path, respx_mock, video_catalog):
    from orgen.catalog.fetch import API
    from orgen.config import Settings
    from orgen.studio import PlanSpec, Studio
    p = Project.init(tmp_path / "proj", "demo", 8.0)
    (p.shots_dir / "s.json").write_text(json.dumps({"prompt": "sea", "model": video_catalog[0]["id"]}))
    respx_mock.get(API + "/videos/models").respond(json={"data": video_catalog})
    with httpx.Client() as c:
        Studio(p, Settings(), c).plan(PlanSpec(shot="s"))
    assert not [call for call in respx_mock.calls if "fal.ai" in str(call.request.url)]


def test_fal_key_is_scrubbed_like_every_other_secret(tmp_path, monkeypatch):
    import io
    from orgen.cli import Ctx
    from orgen.config import Settings
    from orgen.provenance import _secrets
    s = Settings(openrouter_key="or-k9", fal_key=KEY, holder_token="ho-k9", mcp_token="mc-k9")
    assert set(s.secret_values()) == {"or-k9", KEY, "ho-k9", "mc-k9"}
    out = io.StringIO()
    with httpx.Client() as c:
        Ctx(s, c, io.StringIO(), out, None).say(f"fal said {KEY}")
    assert KEY not in out.getvalue()
    p = Project.init(tmp_path / "proj", "demo", 8.0)
    monkeypatch.setenv("FAL_KEY", KEY)
    assert KEY in _secrets(p)


def test_cli_models_fal_shows_the_model_id_to_use_and_takes_it_back(respx_mock, capsys):
    respx_mock.get(FAL_API + "/models").respond(json=load("openapi-seedance-2.5-reference-to-video.json"))
    from orgen.cli import main
    assert main(["models", "--source", "fal", "--id", "fal:" + REF]) == 0  # the prefixed id works too
    out = capsys.readouterr().out
    assert f"model: fal:{REF}" in out and "--max-usd" in out
    assert respx_mock.calls[0].request.url.params["endpoint_id"] == REF


def test_a_workflow_whose_video_model_is_fal_plans_from_its_schema(wproj, respx_mock, video_catalog):  # noqa: F811
    from orgen.catalog.fetch import API
    from orgen.config import Settings
    from orgen.studio import PlanSpec, Studio
    from orgen.workflows import load_workflow
    respx_mock.get(API + "/videos/models").respond(json={"data": video_catalog})
    fal = respx_mock.get(FAL_API + "/models").respond(json=load("openapi-seedance-2.5-reference-to-video.json"))
    wf = load_workflow(None, "guide-clip").model_dump(mode="json", exclude_none=True)
    wf["defaults"]["video_model"] = "fal:" + REF
    (wproj.dir / "workflows").mkdir(exist_ok=True)
    (wproj.dir / "workflows" / "guide-fal.json").write_text(json.dumps(wf))
    with httpx.Client() as c:
        plan = Studio(wproj, Settings(), c).plan(PlanSpec(
            workflow="guide-fal", skip=["critique"], max_usd=3,
            inputs={"structure_frames": ["frame1.png", "frame2.png"], "look_refs": ["look.png"], "duration": 5}))
    videos = [s for s in plan.steps if s.kind == "video"]
    assert fal.called and videos and all(s.caps.id == "fal:" + REF for s in videos)
    assert all(s.quote.show() == "?" for s in videos)


def test_a_take_that_may_have_been_sent_points_to_its_own_provider(tmp_path, video_catalog):
    from orgen.runner import ACTIVITY, FAL_ACTIVITY, _activity
    p = Project.init(tmp_path / "proj", "demo", 8.0)
    (p.shots_dir / "f.json").write_text(json.dumps({"prompt": "x", "model": "fal:" + REF}))
    (p.shots_dir / "o.json").write_text(json.dumps({"prompt": "x", "model": video_catalog[0]["id"]}))
    models = video_catalog + [entry()]
    assert _activity(plan_shot(p, "f", models=models).steps[0]) == FAL_ACTIVITY and "fal.ai" in FAL_ACTIVITY
    assert _activity(plan_shot(p, "o", models=models).steps[0]) == ACTIVITY == \
        "check openrouter.ai/activity before resubmitting"


# ----- review fixes -----

def test_routing_without_an_openrouter_key_refuses_chat_and_audio_as_not_sent():
    r = RoutingBackend(openrouter=None, fal=Recorder("fal"))
    for call in (lambda: r.chat({}), lambda: r.transcribe({}), lambda: r.music({})):
        with pytest.raises(NotSubmitted, match="OPENROUTER_API_KEY"):
            call()
    with pytest.raises(BackendError):
        r.get_image(Job(id="j"))


@pytest.mark.parametrize("answer", [httpx.Response(503), httpx.Response(202, json={"status": "IN_PROGRESS"}),
                                    httpx.Response(401, json={"detail": "auth"}),
                                    httpx.Response(302, headers={"Location": "https://x.example/"})])
def test_a_result_that_cannot_be_read_yet_keeps_the_take_for_resume(respx_mock, answer):
    respx_mock.get(f"{BASE}/status").respond(200, json=load("queue/status-completed.json"))
    respx_mock.get(BASE).mock(return_value=answer)
    with httpx.Client() as c, pytest.raises(BackendError):
        backend(c).get_video(Job(id=f"fal:bytedance/seedance-2.5/requests/{RID}"))


def test_completed_with_an_error_is_failed_and_odd_status_json_is_an_error(respx_mock):
    respx_mock.get(f"{BASE}/status").respond(200, json={"status": "COMPLETED", "error": "NSFW content detected",
                                                        "error_type": "content_policy_violation"})
    with httpx.Client() as c:
        st = backend(c).get_video(Job(id=f"fal:bytedance/seedance-2.5/requests/{RID}"))
    assert st.status == "failed" and "NSFW" in str(st.error)
    respx_mock.get(f"{BASE}/status").respond(200, json=["not", "a", "dict"])
    with httpx.Client() as c, pytest.raises(BackendError):
        backend(c).get_video(Job(id=f"fal:bytedance/seedance-2.5/requests/{RID}"))


def test_caps_come_from_the_schema_the_post_takes_not_the_first_input_by_name():
    e = entry()
    schemas = e["openapi"]["components"]["schemas"]
    decoy = {"AaaFrameInput": {"type": "object", "properties": {"frame_url": {"type": "string"}}}}
    e["openapi"]["components"]["schemas"] = {**decoy, **schemas}
    caps = fal_video_caps(e)
    assert "video_urls" in caps.passthrough and "frame_url" not in caps.passthrough


def test_key_limit_and_balance_cap_only_the_openrouter_steps(tmp_path, video_catalog):
    from orgen.budget import Room, check_budget
    from orgen.plan import Plan
    p = Project.init(tmp_path / "proj", "demo", 8.0)
    (p.shots_dir / "f.json").write_text(json.dumps({"prompt": "x", "model": "fal:" + REF}))
    plan = plan_shot(p, "f", models=video_catalog + [entry()], ceiling_usd=5)
    room = Room(project_left=8, session_left=20, key_left=2, balance=2)
    checks = check_budget(plan, room)
    assert not [c for c in checks if c.status == "bad"], checks
    assert check_budget(plan, room.model_copy(update={"project_left": 4}))[0].status == "bad"
    no_key = check_budget(plan, Room(project_left=8, session_left=20, key_left=None, balance=None))
    assert not [c for c in no_key if "key's limit" in c.text]  # nothing goes through the OpenRouter key


def test_the_fal_note_says_the_ceiling_is_not_enforced():
    caps = find_video_caps([entry()], FAL_PREFIX + REF)
    note = price_video(caps, VideoPriceReq(duration=5, res="480p", aspect="16:9", audio=False)).note
    assert "does not enforce" in note and "fal.ai/dashboard" in note


def test_starting_a_fal_plan_without_fal_key_refuses_before_the_approval_is_spent(tmp_path, video_catalog):
    from orgen.config import Settings
    from orgen.runner import RunError
    from orgen.studio import Studio
    p = Project.init(tmp_path / "proj", "demo", 8.0)
    (p.shots_dir / "f.json").write_text(json.dumps({"prompt": "x", "model": "fal:" + REF}))
    plan = plan_shot(p, "f", models=video_catalog + [entry()], ceiling_usd=1)
    with httpx.Client() as c, pytest.raises((RunError, ValueError), match="FAL_KEY"):
        Studio(p, Settings(openrouter_key="or-k9"), c).start(plan.id, on_status=lambda s: None)


# ----- minors -----

def test_other_frame_field_names_are_read_and_sent(tmp_path):
    e = entry("openapi-seedance-2.5-image-to-video.json")
    sch = e["openapi"]["components"]["schemas"]["Seedance25ImageToVideoInput"]["properties"]
    for k in ("image_url", "end_image_url"):
        sch.pop(k)
    sch["first_frame_url"], sch["tail_image_url"] = {"type": "string"}, {"type": "string"}
    caps = find_video_caps([e], FAL_PREFIX + I2V)
    assert caps.frame_types == ["first_frame", "last_frame"] and "image" in caps.inputs
    a, b = tiny_png(tmp_path, name="a.png"), tiny_png(tmp_path, name="b.png")
    req = VideoRequest(id="s", model=caps.id, prompt="turn", first_frame=a.name, last_frame=b.name)
    body = build_fal_body(req, caps, root=tmp_path, res="720p", seed=None, video_urls=[], audio_urls=[])
    assert body["first_frame_url"].startswith("data:") and body["tail_image_url"].startswith("data:")


def test_a_request_fal_no_longer_has_is_a_failed_take(respx_mock):
    respx_mock.get(f"{BASE}/status").respond(404, json={"detail": "Request not found"})
    with httpx.Client() as c:
        st = backend(c).get_video(Job(id=f"fal:bytedance/seedance-2.5/requests/{RID}"))
    assert st.status == "failed" and "no longer" in str(st.error)


def test_poll_waits_as_long_as_retry_after_says():
    waits = []
    with respx_mock_ctx() as m:
        m.get(f"{BASE}/status").mock(side_effect=[httpx.Response(429, headers={"Retry-After": "7"}),
                                                  httpx.Response(200, json=load("queue/status-in-queue.json"))])
        with httpx.Client() as c:
            FalBackend(KEY, c, sleep=waits.append).get_video(Job(id=f"fal:bytedance/seedance-2.5/requests/{RID}"))
    assert waits == [7.0]


def respx_mock_ctx():
    import respx
    return respx.mock(assert_all_called=False)


def test_fal_ids_ignore_prose_that_starts_with_fal():
    assert fal_ids({"prompt": "fal: a quiet street at dusk", "model": "fal:a/b"}) == {"fal:a/b"}


def test_doctor_is_content_with_only_a_fal_key(tmp_path, monkeypatch, capsys):
    from orgen.cli import main
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setenv("FAL_KEY", KEY)
    monkeypatch.chdir(tmp_path)
    code = main(["doctor"])
    out = capsys.readouterr().out
    assert "✓ FAL_KEY set" in out and KEY not in out and code == 0, out


@pytest.mark.parametrize("prop,want", [({"type": "integer", "enum": [5, 10]}, 5),
                                       ({"type": "string", "enum": ["5s", "8s"]}, "5s"),
                                       ({"type": "string", "enum": ["5", "10"]}, "5")])
def test_duration_is_sent_in_the_form_the_endpoint_lists(tmp_path, prop, want):
    e = entry()
    sch = e["openapi"]["components"]["schemas"]["Seedance25ReferenceToVideoInput"]["properties"]
    sch["duration"] = prop
    caps = find_video_caps([e], FAL_PREFIX + REF)
    assert 5 in caps.durations
    req = VideoRequest(id="s", model=caps.id, prompt="walk", duration=5)
    body = build_fal_body(req, caps, root=tmp_path, res="480p", seed=None, video_urls=[], audio_urls=[])
    assert body["duration"] == want


def test_preflight_warns_about_inputs_a_fal_endpoint_cannot_take(tmp_path):
    from orgen.preflight.video import check_video
    caps = find_video_caps([entry("openapi-seedance-2.5-image-to-video.json")], FAL_PREFIX + I2V)
    assert "image_url" in caps.passthrough and "image_urls" not in caps.passthrough
    a, b, c = (tiny_png(tmp_path, name=n) for n in ("a.png", "b.png", "c.png"))
    req = VideoRequest(id="s", model=caps.id, prompt="turn", first_frame=a.name, images=[b.name, c.name],
                       passthrough={"draft": True, "no_such_field": 1})
    pf = check_video(req, caps, root=tmp_path, res="720p", takes=1, hosting=None, host_max_mb=None)
    text = " | ".join(pf.warnings)
    assert "2 image reference(s) not sent" in text and "no_such_field" in text, text
    assert "draft" not in text
    assert not [c for c in pf.checks if "OpenRouter" in c.text]  # that warning is about OpenRouter's API


@pytest.mark.parametrize("value", ["<your key>", "your-key-here", "xxx", "changeme"])
def test_doctor_flags_a_key_that_is_still_a_placeholder(tmp_path, monkeypatch, capsys, value):
    from orgen.cli import main
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-v1-" + "a" * 40)
    monkeypatch.setenv("FAL_KEY", value)
    monkeypatch.chdir(tmp_path)
    code = main(["doctor"])
    out = capsys.readouterr().out
    assert "✗ FAL_KEY looks like a placeholder" in out and value not in out and code == 1, out


# ----- fal prices (recorded with a key: fixtures/fal/pricing.json) -----

PRICES = load("pricing.json")["prices"]
KLING = "fal-ai/kling-video/v2.1/master/text-to-video"


def priced(price_for: str = REF) -> dict:
    e = entry()
    e["pricing"] = next(p for p in PRICES if p["endpoint_id"] == price_for)
    return e


def test_fal_units_become_skus_orgen_can_price():
    from orgen.catalog.fal import fal_skus
    assert fal_skus({"unit_price": 0.28, "unit": "seconds"}) == {"duration_seconds": 0.28}
    assert fal_skus({"unit_price": 0.0214, "unit": "1000 tokens"}) == {"video_tokens": pytest.approx(0.0000214)}
    assert fal_skus({"unit_price": 0.025, "unit": "megapixels"}) == {}
    assert fal_skus(None) == {} and fal_skus({"unit": "seconds"}) == {}


def test_fetch_fal_prices_sends_the_key_only_to_fals_pricing_api(respx_mock):
    from orgen.catalog.fal import fetch_fal_prices
    route = respx_mock.get(f"{FAL_API}/models/pricing").respond(200, json=load("pricing.json"))
    with httpx.Client() as c:
        got = fetch_fal_prices(c, KEY, [REF, KLING])
    req = route.calls.last.request
    assert req.headers["Authorization"] == f"Key {KEY}"
    assert req.url.params.get_list("endpoint_id") == [REF, KLING]
    assert got[KLING] == {"endpoint_id": KLING, "unit_price": 0.28, "unit": "seconds", "currency": "USD"}


def test_a_refused_price_lookup_leaves_prices_unknown_and_never_shows_the_key(respx_mock):
    from orgen.catalog.fal import fetch_fal_prices
    respx_mock.get(f"{FAL_API}/models/pricing").respond(401, json=load("pricing-no-key-401.json"))
    with httpx.Client() as c:
        assert fetch_fal_prices(c, KEY, [REF]) == {}
    respx_mock.get(f"{FAL_API}/models/pricing").mock(side_effect=httpx.ConnectError(f"boom {KEY}"))
    with httpx.Client() as c:
        assert fetch_fal_prices(c, KEY, [REF]) == {}


def test_fal_entries_attach_prices_only_when_there_is_a_key(respx_mock):
    respx_mock.get(f"{FAL_API}/models").respond(200, json=load("openapi-seedance-2.5-reference-to-video.json"))
    prices = respx_mock.get(f"{FAL_API}/models/pricing").respond(200, json=load("pricing.json"))
    with httpx.Client() as c:
        assert "pricing" not in fal_entries(c, {FAL_PREFIX + REF})[0] and not prices.called
        got = fal_entries(c, {FAL_PREFIX + REF}, key=KEY)[0]
    assert got["pricing"]["unit"] == "1000 tokens" and prices.call_count == 1


def test_a_per_second_fal_price_quotes_exactly():
    e = priced(KLING)
    caps = find_video_caps([e], FAL_PREFIX + REF)
    q = price_video(caps, VideoPriceReq(duration=5, res="480p", aspect="16:9", audio=False))
    assert q.confidence == "exact" and q.total == pytest.approx(1.40) and q.show() == "$1.40"
    assert "fal.ai/dashboard" in q.note


def test_a_per_token_fal_price_is_an_estimate_from_bytedances_formula():
    caps = find_video_caps([priced(REF)], FAL_PREFIX + REF)
    q = price_video(caps, VideoPriceReq(duration=5, res="480p", aspect="16:9", audio=False))
    assert q.confidence == "estimate" and q.show().startswith("≈$")
    w, h = 854, 480
    assert q.total == pytest.approx(w * h * 24 * 5 / 1024 * 0.0000214, rel=0.02)
    assert "size" in q.note and "fal.ai/dashboard" in q.note


def test_studio_plans_a_priced_fal_shot_without_a_ceiling(tmp_path, respx_mock, video_catalog, monkeypatch):
    from orgen.config import Settings
    from orgen.studio import Studio
    import orgen.studio as studio_mod
    monkeypatch.setattr(studio_mod, "fetch_catalog", lambda kind, client=None, refresh=False: video_catalog)
    respx_mock.get(f"{FAL_API}/models").respond(200, json=load("openapi-seedance-2.5-reference-to-video.json"))
    respx_mock.get(f"{FAL_API}/models/pricing").respond(200, json=load("pricing.json"))
    p = Project.init(tmp_path / "proj", "demo", 8.0)
    (p.shots_dir / "f.json").write_text(json.dumps({"prompt": "x", "model": "fal:" + REF, "duration": 5,
                                                     "resolution": "480p"}))
    with httpx.Client() as c:
        models = Studio(p, Settings(fal_key=KEY), c).video_models({"model": "fal:" + REF})
    plan = plan_shot(p, "f", models=models)
    assert plan.max_usd is not None and plan.max_usd > 0


def test_cli_shows_a_fal_price_when_there_is_a_key(respx_mock, tmp_path, monkeypatch, capsys):
    from orgen.cli import main
    monkeypatch.setenv("FAL_KEY", "a1b2c3d4-e5f6:" + "9" * 32)
    monkeypatch.chdir(tmp_path)
    respx_mock.get(f"{FAL_API}/models").respond(200, json=load("openapi-seedance-2.5-reference-to-video.json"))
    respx_mock.get(f"{FAL_API}/models/pricing").respond(200, json=load("pricing.json"))
    assert main(["models", "--source", "fal", "--id", REF, "--refresh"]) == 0
    out = capsys.readouterr().out
    assert "$0.0214 per 1000 tokens" in out and "9" * 32 not in out


def test_cli_says_per_second_not_per_seconds(respx_mock, tmp_path, monkeypatch, capsys):
    from orgen.cli import main
    monkeypatch.setenv("FAL_KEY", "a1b2c3d4-e5f6:" + "9" * 32)
    monkeypatch.chdir(tmp_path)
    e = load("openapi-seedance-2.5-reference-to-video.json")
    e["models"][0]["endpoint_id"] = KLING
    respx_mock.get(f"{FAL_API}/models").respond(200, json=e)
    respx_mock.get(f"{FAL_API}/models/pricing").respond(200, json=load("pricing.json"))
    assert main(["models", "--source", "fal", "--id", KLING, "--refresh"]) == 0
    assert "price $0.28 per second (fal)" in capsys.readouterr().out


def test_estimated_alternatives_keep_their_approximate_sign(tmp_path, video_catalog):
    from orgen.render import render_plan_text
    p = Project.init(tmp_path / "proj", "demo", 8.0)
    a, b = tiny_png(p.root, name="a.png"), tiny_png(p.root, name="b.png")
    e = entry("openapi-seedance-2.5-image-to-video.json")
    e["pricing"] = next(x for x in PRICES if x["endpoint_id"] == I2V)
    (p.shots_dir / "f.json").write_text(json.dumps({"prompt": "x", "model": "fal:" + I2V, "duration": 5,
                                                     "resolution": "480p", "first_frame": a.name,
                                                     "last_frame": b.name}))
    text = render_plan_text(plan_shot(p, "f", models=video_catalog + [e]), None)
    alt = next(line for line in text.splitlines() if "same take at" in line)
    assert "720p ≈$" in alt and " $" not in alt.split("same take at")[1].replace("≈$", ""), alt


def test_a_locked_account_is_not_sent_and_says_why(respx_mock):
    """Recorded from fal on 2026-12-22: the first real submit, refused for an empty balance."""
    respx_mock.post(f"{QUEUE}/{REF}").respond(403, json=load("queue/submit-403-balance.json"))
    with httpx.Client() as c, pytest.raises(NotSubmitted, match="Exhausted balance") as e:
        backend(c).submit_video({"model": FAL_PREFIX + REF, "prompt": "x"})
    assert KEY not in str(e.value)


# ----- open review issues -----

def test_with_no_response_url_the_status_url_says_where_the_request_is(respx_mock):
    ans = {k: v for k, v in load("queue/submit.json").items() if k != "response_url"}
    ans["status_url"] = f"{QUEUE}/fal-ai/ns/app/requests/{RID}/status"
    respx_mock.post(f"{QUEUE}/fal-ai/ns/app/v2/image-to-video").respond(200, json=ans)
    with httpx.Client() as c:
        job = backend(c).submit_video({"model": "fal:fal-ai/ns/app/v2/image-to-video", "prompt": "p"})
    assert job.id == f"fal:fal-ai/ns/app/requests/{RID}"  # not the owner/app guess (fal-ai/ns)


def test_a_status_fal_does_not_document_stops_the_wait_without_failing_the_take(respx_mock):
    from orgen.backends.fal import UNKNOWN_POLLS
    respx_mock.get(f"{BASE}/status").respond(200, json={"status": "PAUSED"})
    job = Job(id=f"fal:bytedance/seedance-2.5/requests/{RID}")
    with httpx.Client() as c:
        b = backend(c)
        for _ in range(UNKNOWN_POLLS - 1):
            assert b.get_video(job).status == "paused"
        with pytest.raises(BackendError, match="'PAUSED', which orgen does not know, 20 times.*orgen resume"):
            b.get_video(job)


def test_a_known_status_resets_the_count_of_unknown_ones(respx_mock):
    from orgen.backends.fal import UNKNOWN_POLLS
    route = respx_mock.get(f"{BASE}/status")
    job = Job(id=f"fal:bytedance/seedance-2.5/requests/{RID}")
    with httpx.Client() as c:
        b = backend(c)
        route.respond(200, json={"status": "PAUSED"})
        for _ in range(UNKNOWN_POLLS - 1):
            b.get_video(job)
        route.respond(200, json=load("queue/status-in-progress.json"))
        b.get_video(job)
        route.respond(200, json={"status": "PAUSED"})
        assert b.get_video(job).status == "paused"


def test_a_skipped_step_s_fal_endpoint_is_not_fetched(wproj, respx_mock, video_catalog):  # noqa: F811
    from orgen.catalog.fetch import API
    from orgen.config import Settings
    from orgen.studio import PlanSpec, Studio
    from orgen.workflows import load_workflow
    respx_mock.get(API + "/videos/models").respond(json={"data": video_catalog})
    fal = respx_mock.get(FAL_API + "/models").respond(json=load("openapi-seedance-2.5-reference-to-video.json"))
    wf = load_workflow(None, "guide-clip").model_dump(mode="json", exclude_none=True, by_alias=True)
    crit = next(s for s in wf["steps"] if s["id"] == "critique")
    crit.setdefault("params", {})["note_model"] = "fal:" + REF  # a fal id only in the step that is skipped
    (wproj.dir / "workflows").mkdir(exist_ok=True)
    (wproj.dir / "workflows" / "guide-x.json").write_text(json.dumps(wf))
    with httpx.Client() as c:
        Studio(wproj, Settings(), c).plan(PlanSpec(
            workflow="guide-x", skip=["critique"], max_usd=3,
            inputs={"structure_frames": ["frame1.png", "frame2.png"], "look_refs": ["look.png"], "duration": 5}))
    assert not fal.called
