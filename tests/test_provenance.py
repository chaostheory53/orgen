from datetime import datetime, timezone

from orgen.project import Project
from orgen.provenance import Generation, find_by_output_hash, write_generation


def gen(**kw):
    base = dict(id="g1", plan_id="p1", step_id="s01", take=1, request={"prompt": "x"}, inputs={"a.png": "aa"},
                parents=[], model="t/m", provider=None, seed=1, job_id="j1", cost_estimate=0.5, cost_actual=None,
                outputs={"clip": "gens/g1/clip.mp4"}, output_sha={"clip": "f" * 64}, status="completed",
                created=datetime(2026, 12, 10, tzinfo=timezone.utc))
    return Generation(**{**base, **kw})


def test_write_and_find_generation_by_output_hash(tmp_path):
    p = Project.init(tmp_path / "d", "d", None)
    path = write_generation(p, gen())
    assert path == p.gens_dir / "g1" / "gen.json"
    found = find_by_output_hash(p, "f" * 64)
    assert found is not None and found.id == "g1" and found.picked is False
    assert find_by_output_hash(p, "0" * 64) is None


def test_generation_file_has_no_data_urls_or_key(tmp_path, monkeypatch):
    secret = "sk-or-v1-" + "z" * 24
    monkeypatch.setenv("OPENROUTER_API_KEY", secret)
    p = Project.init(tmp_path / "d", "d", None)
    req = {"prompt": "x", "frame_images": [{"image_url": {"url": "data:image/png;base64," + "Q" * 5000}}],
           "echo": f"Bearer {secret}"}
    text = write_generation(p, gen(request=req)).read_text()
    assert "Q" * 100 not in text and secret not in text
    assert (p.gens_dir / "index.jsonl").read_text().count("g1") == 1
