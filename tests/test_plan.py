import re

from orgen.plan import Plan, new_plan_id, plan_hash, refresh_inputs_sha

from .conftest import make_plan, make_step, tiny_png


def test_new_plan_id_shape():
    assert re.fullmatch(r"\d{8}-\d{6}-s01-[0-9a-f]{4}", new_plan_id("s01"))


def test_hash_stable_across_save_load(tmp_path):
    p = make_plan(tmp_path)
    path = p.save(tmp_path / "plans")
    assert path == tmp_path / "plans" / f"{p.id}.json"
    q = Plan.load(path)
    assert q.hash == p.hash == plan_hash(p) and q == p


def test_hash_changes_when_input_file_changes(tmp_path):
    p = make_plan(tmp_path)
    before = p.hash
    tiny_png(tmp_path, size=(32, 32), name="s01.png")  # re-rendered input, same path
    step = p.steps[0]
    step.inputs_sha = refresh_inputs_sha(step, tmp_path)
    assert p.hash != before


def test_refresh_inputs_sha_keeps_urls_and_marks_missing(tmp_path):
    s = make_step(tmp_path, videos=["https://x.example/g.mp4", "gone.mp4"], first_frame=None)
    shas = refresh_inputs_sha(s, tmp_path)
    assert shas["https://x.example/g.mp4"] == "https://x.example/g.mp4" and shas["gone.mp4"] == "missing"


def test_hash_changes_with_takes_model_res_prompt_seed(tmp_path):
    base = make_plan(tmp_path)
    h = base.hash
    variants = [
        make_plan(tmp_path, takes=2),
        make_plan(tmp_path, model="t/other"),
        make_plan(tmp_path, resolution="720p"),
        make_plan(tmp_path, prompt="different"),
    ]
    for v in variants:
        v.id = base.id
        assert v.hash != h
    seeded = Plan.model_validate(base.model_dump())
    seeded.steps[0].takes[0].seed = 7
    assert seeded.hash != h


def test_hash_ignores_status_and_job_ids(tmp_path):
    p = make_plan(tmp_path)
    h = p.hash
    p.status = "running"
    p.steps[0].takes[0].job_id = "job-1"
    p.steps[0].takes[0].status = "submitted"
    p.steps[0].takes[0].gen_id = "g1"
    p.steps[0].checks = []
    assert p.hash == h


def test_max_usd_none_when_unknown_without_ceiling(tmp_path):
    assert make_plan(tmp_path, total=None).max_usd is None
    assert make_plan(tmp_path, total=None, ceiling=1.5).max_usd == 1.5
    assert make_plan(tmp_path, total=0.5, takes=3).max_usd == 1.5


def test_max_usd_sums_steps(tmp_path):
    p = make_plan(tmp_path, steps=[make_step(tmp_path, step_id="a"), make_step(tmp_path, step_id="b", total=0.25)])
    assert p.max_usd == 0.75


def test_save_is_atomic(tmp_path):
    p = make_plan(tmp_path)
    d = tmp_path / "plans"
    d.mkdir()
    (d / f"{p.id}.json").write_text("old")
    p.save(d)
    assert Plan.load(d / f"{p.id}.json").id == p.id
    assert not list(d.glob("*.tmp"))


def test_hash_covers_stored_caps(tmp_path):
    from orgen.catalog.video import VideoCaps
    p = make_plan(tmp_path)
    p.steps[0].caps = VideoCaps(id="t/m", name="T", seed=True)
    h = p.hash
    p.steps[0].caps.seed = False
    assert p.hash != h


def test_hash_stable_across_processes(tmp_path):
    import subprocess
    import sys
    from orgen.catalog.video import VideoCaps
    p = make_plan(tmp_path)
    p.steps[0].caps = VideoCaps(id="t/m", name="T", inputs={"text", "image", "video", "audio"})
    path = p.save(tmp_path / "plans")
    code = "import sys; from orgen.plan import Plan; print(Plan.load(sys.argv[1]).hash)"
    hashes = {subprocess.run([sys.executable, "-c", code, str(path)], capture_output=True, text=True,
                             env={"PYTHONHASHSEED": str(seed), "PATH": ""}).stdout.strip() for seed in range(6)}
    assert hashes == {p.hash}
