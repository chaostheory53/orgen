import csv
import json
from datetime import datetime, timezone

import pytest

from orgen.cli import main
from orgen.export import export_plan, run_export_step
from orgen.media import sha256_file
from orgen.picks import Picks
from orgen.plan import OUT, PICK, LocalRequest, Plan, Step, new_plan_id
from orgen.pricing.quote import Quote, QuoteLine
from orgen.project import Project
from orgen.provenance import Generation, write_generation

from .conftest import make_image_step, make_step, tiny_png
from .test_previews import T0

KEY = "sk-or-v1-" + "e" * 24


@pytest.fixture
def p(tmp_path):
    return Project.init(tmp_path / "proj", "demo", 10.0)


def gen(p, gen_id, step, take, files, *, prompt="warm light", cost=0.05, qa=None):
    d = p.gens_dir / gen_id
    d.mkdir(parents=True)
    outputs = {}
    for key, (name, size) in files.items():
        tiny_png(d, size=size, name=name)
        outputs[key] = str((d / name).relative_to(p.dir))
    g = Generation(id=gen_id, plan_id="pl", step_id=step.id, take=take, request={"prompt": prompt}, inputs={},
                   parents=[], model=step.request.model, provider="seed", seed=7 + take, job_id="j",
                   cost_estimate=0.04, cost_actual=cost, outputs=outputs,
                   output_sha={k: sha256_file(p.dir / v) for k, v in outputs.items()}, status="completed",
                   qa=qa or {}, created=T0)
    write_generation(p, g)
    step.takes[take - 1].gen_id, step.takes[take - 1].status = gen_id, "completed"
    return g


def two_step_plan(p, workflow=None):
    still = make_image_step(p.root, step_id="stills-1", takes=2)
    clip = make_step(p.root, step_id="final")
    plan = Plan(id=new_plan_id("t"), workflow=workflow, steps=[still, clip], created=datetime.now(timezone.utc))
    gen(p, "g-s1", still, 1, {"image_1": ("a.png", (64, 48))})
    gen(p, "g-s2", still, 2, {"image_1": ("b.png", (64, 40))})
    gen(p, "g-f1", clip, 1, {"clip": ("clip.png", (32, 18))}, qa={"drift": 0.71, "drift_flag": False})
    return plan


def test_export_picked_outputs_and_manifest(p):
    plan = two_step_plan(p, workflow="guide-clip@abc")
    Picks(p).pick("g-s2", by="cli")
    Picks(p).pick("g-f1", by="cli")
    r = export_plan(p, plan)
    assert r.dir == p.dir / "exports" / "guide-clip" / plan.id
    assert sorted(f.name for f in r.files) == ["final-1.png", "stills-1-1.png"]
    m = json.loads(r.manifest.read_text())
    assert m["plan"] == plan.id and m["workflow"] == "guide-clip@abc"
    row = next(x for x in m["files"] if x["step"] == "stills-1")
    assert row["take"] == 2 and row["gen_id"] == "g-s2" and row["seed"] == 9 and row["cost"] == 0.05
    assert row["cost_kind"] == "actual" and row["picked"] is True and row["provider"] == "seed"
    assert row["sha256"] == sha256_file(r.dir / "stills-1-1.png") and row["source"].endswith("b.png")
    assert row["prompt"] == "warm light"
    assert next(x for x in m["files"] if x["step"] == "final")["qa"] == "drift 0.71"


def test_export_all_takes_when_asked(p):
    plan = two_step_plan(p)
    r = export_plan(p, plan, only_picked=False)
    assert r.dir.parent.name == "plans" and len(r.files) == 3


def test_export_nothing_picked_says_so(p):
    with pytest.raises(ValueError, match="nothing picked"):
        export_plan(p, two_step_plan(p))


def test_export_csv_matches_json(p):
    plan = two_step_plan(p)
    r = export_plan(p, plan, only_picked=False)
    rows = list(csv.DictReader(r.csv.open()))
    js = json.loads(r.manifest.read_text())["files"]
    assert [x["file"] for x in rows] == [x["file"] for x in js]
    assert rows[0].keys() == js[0].keys()
    assert [x["sha256"] for x in rows] == [x["sha256"] for x in js]


def test_export_never_overwrites_and_is_idempotent(p):
    plan = two_step_plan(p)
    first = export_plan(p, plan, only_picked=False)
    again = export_plan(p, plan, only_picked=False)
    assert sorted(f.name for f in again.files) == sorted(f.name for f in first.files)
    assert len(list(first.dir.glob("*.png"))) == 3
    (first.dir / "final-1.png").write_bytes(b"someone else's file")
    third = export_plan(p, plan, only_picked=False)
    assert (first.dir / "final-1-2.png").exists() and (first.dir / "final-1.png").read_bytes() == b"someone else's file"
    assert "final-1-2.png" in [f.name for f in third.files]


def test_export_scrubs_prompts(p, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", KEY)
    still = make_image_step(p.root, step_id="i01")
    plan = Plan(id=new_plan_id("t"), workflow=None, steps=[still], created=datetime.now(timezone.utc))
    gen(p, "g1", still, 1, {"image_1": ("a.png", (8, 8))},
        prompt=f"use {KEY} and data:image/png;base64,{'A' * 200}")
    r = export_plan(p, plan, only_picked=False)
    text = r.manifest.read_text() + r.csv.read_text()
    assert KEY not in text and "[redacted]" in text and "A" * 100 not in text


def test_export_step_resolves_placeholders(p):
    plan = two_step_plan(p, workflow="guide-clip@abc")
    tiny_png(p.root, name="mine.png")
    exp = Step(id="export", kind="local", request=LocalRequest(id="export", op="export", inputs={
        "final": [f"{OUT}final"], "stills": [f"{PICK}stills-1"], "notes": ["mine.png"]}), res=None, takes=[],
        refs=[], checks=[], warnings=[], quote=Quote(lines=[QuoteLine(label="free", usd=0)], total=0,
                                                       confidence="exact"), inputs_sha={})
    plan.steps.append(exp)
    Picks(p).pick("g-s1", by="cli")
    r = run_export_step(p, plan, exp)
    names = sorted(f.name for f in r.files)
    assert names == ["final-1.png", "mine.png", "stills-1-1.png"]
    rows = {x["file"]: x for x in json.loads(r.manifest.read_text())["files"]}
    assert rows["mine.png"]["step"] == "provided" and rows["final-1.png"]["picked"] is False
    assert rows["stills-1-1.png"]["gen_id"] == "g-s1"


def test_export_step_waits_for_a_missing_pick(p):
    plan = two_step_plan(p)
    exp = Step(id="export", kind="local", request=LocalRequest(id="export", op="export", inputs={
        "stills": [f"{PICK}stills-1"]}), res=None, takes=[], refs=[], checks=[], warnings=[],
        quote=Quote(lines=[], total=0, confidence="exact"), inputs_sha={})
    with pytest.raises(ValueError, match="stills-1 has no pick"):
        run_export_step(p, plan, exp)


def test_cli_export(p, monkeypatch, capsys):
    monkeypatch.chdir(p.dir)
    plan = two_step_plan(p)
    plan.save(p.plans_dir)
    Picks(p).pick("g-f1", by="cli")
    assert main(["export", plan.id]) == 0
    out = capsys.readouterr().out
    assert "✓ exported 1 file(s)" in out and "manifest.json" in out
    assert main(["export", plan.id, "--all"]) == 0
    assert "3 file(s)" in capsys.readouterr().out
