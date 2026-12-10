import json

import pytest

from orgen.backends.base import JobStatus
from orgen.backends.fake import FakeBackend
from orgen.jobs import collect_take, wait_for

from .conftest import FIXTURES, tiny_video


def script(name):
    return json.loads((FIXTURES / "jobs" / f"{name}.json").read_text())


def test_wait_reports_each_status_change_once(tmp_path):
    seq = [{"status": "pending"}, {"status": "pending"}, {"status": "in_progress", "progress": 10},
           {"status": "in_progress", "progress": 10}, {"status": "completed"}]
    fb = FakeBackend([seq], tiny_video(tmp_path))
    seen, sleeps = [], []
    st = wait_for(fb, fb.submit_video({}), poll_s=15, on_status=lambda s: seen.append(s.status), sleep=sleeps.append)
    assert st.status == "completed" and seen == ["pending", "in_progress", "completed"]
    assert sleeps == [15, 15, 15, 15]


def test_wait_times_out_with_job_id(tmp_path):
    fb = FakeBackend([script("slow")], tiny_video(tmp_path))
    t = iter(range(0, 10_000, 100))
    job = fb.submit_video({})
    with pytest.raises(TimeoutError, match=job.id):
        wait_for(fb, job, deadline_s=250, sleep=lambda s: None, clock=lambda: next(t))


def test_collect_completed_writes_clip_last_sheet(tmp_path):
    fb = FakeBackend([script("completed")], tiny_video(tmp_path, name="src.mp4"))
    st = wait_for(fb, fb.submit_video({}), sleep=lambda s: None)
    guide = tiny_video(tmp_path, name="guide.mp4")
    out = collect_take(fb, st, tmp_path / "take1", guide=guide)
    assert set(out) == {"job", "clip", "last", "sheet"} and all(p.exists() for p in out.values())
    assert json.loads(out["job"].read_text())["status"] == "completed"


def test_collect_failed_writes_only_job_json(tmp_path):
    fb = FakeBackend([script("failed")], tiny_video(tmp_path))
    st = wait_for(fb, fb.submit_video({}), sleep=lambda s: None)
    assert collect_take(fb, st, tmp_path / "t", guide=None) == {}
    assert sorted(p.name for p in (tmp_path / "t").iterdir()) == ["job.json"]
    assert json.loads((tmp_path / "t" / "job.json").read_text())["error"]["code"] == "moderation"


def test_job_json_is_redacted(tmp_path):
    fb = FakeBackend([], tiny_video(tmp_path))
    st = JobStatus(id="j", status="failed", error={"echo": "data:image/png;base64," + "A" * 500})
    collect_take(fb, st, tmp_path / "t", guide=None)
    assert "A" * 100 not in (tmp_path / "t" / "job.json").read_text()
