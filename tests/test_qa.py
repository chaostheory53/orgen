import json
import subprocess

import httpx
import pytest
from PIL import Image

from orgen.backends.base import DispatchUncertain, NotSubmitted
from orgen.backends.openrouter import API, OpenRouterBackend
from orgen.cli import main
from orgen.picks import Picks
from orgen.qa import Drift, critique_body, drift_score, heat_strip, parse_critique

from .conftest import tiny_video
from .test_expand import INPUTS, p, run_expand  # noqa: F401
from .test_staged_runner import FRAMES, Fake, approved, cont, gid, go, img, pick_stills, reload, vid

KEY = "sk-or-v1-" + "q" * 24


def shifted(src, tmp_path):
    out = tmp_path / "shifted.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-vf", "crop=280:180:40:0,scale=320:180",
                    "-pix_fmt", "yuv420p", str(out)], check=True)
    return out


def test_drift_identical_is_one_and_shifted_is_lower(tmp_path):
    clip = tiny_video(tmp_path, seconds=2)
    same = drift_score(clip, clip)
    assert same.score == pytest.approx(1.0, abs=1e-6) and len(same.moments) == 6 and not same.flagged
    off = drift_score(shifted(clip, tmp_path), clip)
    assert off.score < 0.9 and off.score < same.score


def test_drift_flags_under_threshold(tmp_path):
    other = tmp_path / "noise.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=gray:size=320x180:duration=2:rate=24",
                    "-pix_fmt", "yuv420p", str(other)], check=True)
    d = drift_score(other, tiny_video(tmp_path, seconds=2))
    assert d.flagged and d.score < 0.35


def test_heat_strip_size_and_colours(tmp_path):
    out = heat_strip(Drift(score=0.5, moments=[1.0, 0.0, 0.5], flagged=False), tmp_path / "strip.png")
    with Image.open(out) as im:
        assert im.size == (3 * 40, 12)
        g, r = im.getpixel((20, 6)), im.getpixel((60, 6))
    assert g[1] > g[0] and r[0] > r[1]


def test_parse_critique_tolerates_prose():
    text = 'Sure! Here it is:\n```json\n{"scores": {"geometry holds": 8, "light": 11}, "notes": "edges ok"}\n```\nBye'
    got = parse_critique(text)
    assert got == {"scores": {"geometry holds": 8.0, "light": 10.0}, "notes": "edges ok"}
    assert parse_critique("no json at all")["scores"] == {}


def test_critique_body_shape(tmp_path):
    sheet = tmp_path / "sheet.jpg"
    Image.new("RGB", (2880, 540), (10, 20, 30)).save(sheet)
    b = critique_body("google/gemini-2.5-flash-lite", sheet, ["geometry holds"], "a beach house", 400)
    assert b["model"] == "google/gemini-2.5-flash-lite" and b["max_tokens"] == 400
    parts = b["messages"][0]["content"]
    assert "geometry holds" in parts[0]["text"] and "a beach house" in parts[0]["text"]
    url = parts[1]["image_url"]["url"]
    assert url.startswith("data:image/jpeg;base64,")
    import base64
    import io
    with Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1]))) as im:
        assert max(im.size) <= 768


def _through_draft(p, tmp_path, chat=None):
    plan, appr = approved(p, skip=frozenset())
    go(p, plan, appr, Fake(tmp_path, [img()] * 4))
    pick_stills(p, plan)
    fb = Fake(tmp_path, [vid(), vid()])
    if chat is not None:
        fb.chat_script = chat
    return cont(p, reload(p, plan), appr, fb), fb


def test_video_take_gets_sheet_with_guide_and_drift(p, tmp_path):
    plan, _ = _through_draft(p, tmp_path)
    g = json.loads((p.gens_dir / gid(plan, "draft", 1) / "gen.json").read_text())
    assert 0.0 <= g["qa"]["drift"]["score"] <= 1.0 and len(g["qa"]["drift"]["moments"]) == 6
    assert g["qa"]["sheet"] == g["outputs"]["sheet"] and (p.dir / g["outputs"]["drift"]).exists()
    with Image.open(p.dir / g["outputs"]["sheet"]) as im:
        assert im.size[1] > 300  # two rows: the clip over the guide


def test_critique_step_runs_per_take_and_ledgers_actual_cost(p, tmp_path):
    reply = '{"scores": {"geometry holds: no line, window or edge moves or melts": 7}, "notes": "ok"}'
    plan, fb = _through_draft(p, tmp_path, chat=[(reply, 0.0004), (reply, 0.0005)])
    assert len(fb.chats) == 2 and plan.status == "paused_at_pick"
    crit = next(s for s in plan.steps if s.id == "critique")
    assert [t.status for t in crit.takes] == ["completed", "completed"]
    g = json.loads((p.gens_dir / gid(plan, "critique", 2) / "gen.json").read_text())
    assert g["cost_actual"] == 0.0005 and g["parents"] == [gid(plan, "draft", 2)]
    assert g["qa"]["critique"]["scores"] == {"geometry holds: no line, window or edge moves or melts": 7.0}
    led = [json.loads(x) for x in (p.dir / "ledger.jsonl").read_text().splitlines()]
    assert [e["cost"] for e in led if e["step"] == "critique" and e["status"] == "completed"] == [0.0004, 0.0005]


def test_critique_request_stored_redacted(p, tmp_path):
    plan, _ = _through_draft(p, tmp_path)
    text = (p.gens_dir / gid(plan, "critique", 1) / "gen.json").read_text()
    assert "data:…[redacted]" in text and "base64" not in text


class UncertainChat(Fake):
    def chat(self, body):
        self.chats.append(body)
        raise DispatchUncertain("503 after dispatch")


def test_chat_503_after_send_is_uncertain_not_resent(p, tmp_path):
    plan, appr = approved(p, skip=frozenset())
    go(p, plan, appr, Fake(tmp_path, [img()] * 4))
    pick_stills(p, plan)
    fb = UncertainChat(tmp_path, [vid(), vid()])
    msgs = []
    plan = cont(p, reload(p, plan), appr, fb, msgs=msgs)
    crit = next(s for s in plan.steps if s.id == "critique")
    assert len(fb.chats) == 1 and [t.status for t in crit.takes] == ["uncertain", "not_sent"]
    assert any("may have been" in m for m in msgs)
    Picks(p).pick(gid(plan, "draft", 1), by="cli")
    cont(p, reload(p, plan), appr, Fake(tmp_path, [vid()]))
    assert len(fb.chats) == 1


def test_chat_uses_key_only_on_openrouter_no_redirects(respx_mock):
    evil = respx_mock.post("https://evil.example/steal").respond(200, json={})
    route = respx_mock.post(f"{API}/chat/completions").respond(302, headers={"Location": "https://evil.example/steal"})
    b = OpenRouterBackend(KEY, httpx.Client())
    with pytest.raises(NotSubmitted):
        b.chat({"model": "m", "messages": []})
    assert route.called and route.calls[0].request.headers["Authorization"] == f"Bearer {KEY}"
    assert not evil.called


def test_chat_ok_and_5xx(respx_mock):
    route = respx_mock.post(f"{API}/chat/completions")
    route.side_effect = [httpx.Response(200, json={"id": "gen-1", "choices": [{"message": {"content": "hi"}}],
                                                   "usage": {"cost": 0.0003}}),
                         httpx.Response(503, text="busy")]
    b = OpenRouterBackend(KEY, httpx.Client())
    r = b.chat({"model": "m", "messages": []})
    assert (r.text, r.cost_usd, r.raw_id) == ("hi", 0.0003, "gen-1")
    with pytest.raises(DispatchUncertain):
        b.chat({"model": "m", "messages": []})


def test_cli_qa_on_existing_gen(p, tmp_path, monkeypatch, capsys):
    plan, _ = _through_draft(p, tmp_path)
    monkeypatch.chdir(p.dir)
    assert main(["qa", gid(plan, "draft", 1)]) == 0
    out = capsys.readouterr().out
    assert "drift" in out and "guide.mp4" in out
    assert main(["qa", gid(plan, "draft", 1), "--guide", "guide.mp4"]) == 0
    assert (p.gens_dir / gid(plan, "draft", 1) / "qa.json").exists()
