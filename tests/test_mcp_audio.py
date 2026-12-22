"""Audio and storyboard-film through the MCP server and the CLI (Task 9)."""
import json
from datetime import datetime, timezone

import pytest

mcp = pytest.importorskip("mcp")

from mcp.client import Client  # noqa: E402

from orgen.cli import main  # noqa: E402
from orgen.mcp_server import build_server  # noqa: E402
from orgen.plan import Plan  # noqa: E402

from .conftest import FIXTURES, tiny_audio  # noqa: E402
from .test_cli import API, plans, proj  # noqa: E402,F401
from .test_cli_image import iproj  # noqa: E402,F401
from .test_previews import make_gen  # noqa: E402

pytestmark = pytest.mark.anyio
CAT = FIXTURES / "catalog"


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def aproj(iproj, respx_mock):  # noqa: F811
    respx_mock.get(f"{API}/audio/speech/models").respond(
        json={"data": json.loads((CAT / "audio_speech_models.json").read_text())})
    respx_mock.get(f"{API}/audio/transcriptions/models").respond(
        json={"data": json.loads((CAT / "audio_transcriptions_models.json").read_text())})
    respx_mock.get(f"{API}/models", params={"output_modalities": "speech"}).respond(
        json=json.loads((CAT / "speech_listing.json").read_text()))
    respx_mock.get(f"{API}/models", params={"output_modalities": "transcription"}).respond(
        json=json.loads((CAT / "transcription_listing.json").read_text()))
    respx_mock.get(f"{API}/models").respond(json={"data": json.loads((CAT / "chat_models.json").read_text())})
    return iproj


def text(r) -> str:
    return "\n".join(c.text for c in r.content if c.type == "text")


async def call(server, name, args=None):
    async with Client(server) as c:
        return await c.call_tool(name, args or {})


async def test_mcp_plan_audio_speech_quote(aproj):
    r = await call(build_server(project_dir=aproj.dir), "plan", {"audio": {
        "kind": "speech", "text": "Welcome home.", "model": "elevenlabs/eleven-multilingual-v2", "voice": "george"}})
    t = text(r)
    assert "speech · 13 chars · voice george" in t and "call `approve`" in t
    assert plans(aproj)[0].steps[0].kind == "speech"


async def test_mcp_plan_audio_refuses_mixed_with_workflow(aproj):
    r = await call(build_server(project_dir=aproj.dir), "plan",
                   {"audio": {"kind": "music", "prompt": "x", "model": "google/lyria-4"}, "workflow": "guide-clip"})
    assert r.is_error and "audio" in text(r) and plans(aproj) == []
    r = await call(build_server(project_dir=aproj.dir), "plan",
                   {"audio": {"kind": "music", "prompt": "x", "model": "google/lyria-4"}, "shot": "s01"})
    assert r.is_error and plans(aproj) == []


async def test_mcp_catalog_speech_stt_music(aproj):
    s = build_server(project_dir=aproj.dir)
    sp = text(await call(s, "catalog", {"kind": "speech"}))
    assert "hexgrad/kokoro-82m" in sp and "$0.00099/1k chars" in sp
    assert "openai/whisper-1" in text(await call(s, "catalog", {"kind": "stt"}))
    mu = text(await call(s, "catalog", {"kind": "music"}))
    assert "google/lyria-4" in mu and "per song" in mu and "gpt" not in mu.lower()


async def test_mcp_status_audio_paths_no_urls(aproj):
    from orgen.model import MusicRequest, TranscribeRequest
    from orgen.ops.audio import plan_music, plan_transcribe
    from .test_audio_runner import SONG, STT
    song = tiny_audio(aproj.root, 1, name="song.wav")
    tiny_audio(aproj.root, 1, name="talk.wav")
    steps = [plan_music(aproj, MusicRequest(id="music", model="google/lyria-4", prompt="x"), SONG),
             plan_transcribe(aproj, TranscribeRequest(id="transcript", model="x/stt", source="talk.wav"), STT,
                             host=None)]
    plan = Plan(id="au1", workflow=None, steps=steps, created=datetime.now(timezone.utc), status="done")
    g1 = "au1-music-t1"
    (aproj.gens_dir / g1).mkdir(parents=True)
    (aproj.gens_dir / g1 / "audio.wav").write_bytes(song.read_bytes())
    make_gen(aproj, g1, {"audio": f"gens/{g1}/audio.wav"}, plan_id="au1", take=1)
    g2 = "au1-transcript-t1"
    (aproj.gens_dir / g2).mkdir(parents=True)
    (aproj.gens_dir / g2 / "transcript.json").write_text(json.dumps({"text": "hello there " * 40}))
    make_gen(aproj, g2, {"transcript": f"gens/{g2}/transcript.json"}, plan_id="au1", take=1)
    steps[0].takes[0].gen_id, steps[0].takes[0].status = g1, "completed"
    steps[1].takes[0].gen_id, steps[1].takes[0].status = g2, "completed"
    plan.save(aproj.plans_dir)
    r = await call(build_server(project_dir=aproj.dir), "status", {"plan_id": "au1"})
    t = text(r)
    assert f"gens/{g1}/audio.wav (1.0 s)" in t and "hello there" in t
    assert ("hello there " * 40).strip() not in t  # the transcript is cut to its first 200 characters
    assert "https://" not in t and all(c.type == "text" for c in r.content)


def test_cli_models_music(aproj, capsys):
    assert main(["models", "--kind", "music"]) == 0
    out = capsys.readouterr().out
    lines = [x for x in out.splitlines() if x.strip()]
    assert [x.split()[0] for x in lines] == ["google/lyria-3-clip-preview", "google/lyria-3-pro-preview",
                                             "google/lyria-4"]
    assert "$0.04 per song" in lines[0] and "48000 Hz" in lines[0]


def test_suggest_speech_cheapest_first(aproj, capsys):
    assert main(["suggest", "speech", "--chars", "1000"]) == 0
    lines = [x for x in capsys.readouterr().out.splitlines() if x.strip()]
    assert "hexgrad/kokoro-82m" in lines[0] and "$0.0010 for 1000 chars" in lines[0]
    assert main(["suggest", "stt", "--seconds", "60"]) == 0
    first = capsys.readouterr().out.splitlines()[0]
    assert "openai/whisper-large-v3-turbo" in first and "≈$0.0002 for 60 s" in first and "/min" in first
    assert main(["suggest", "music"]) == 0
    assert "google/lyria-3-clip-preview" in capsys.readouterr().out.splitlines()[0]


def test_studio_plans_storyboard_film_fetching_audio_kinds(aproj, capsys):
    (aproj.dir / "in.json").write_text(json.dumps({"brief": "a fox at dawn", "voiceover": "The fox wakes.",
                                                  "music_brief": "warm strings"}))
    assert main(["plan", "--workflow", "storyboard-film", "--inputs", "in.json"]) == 0
    out = capsys.readouterr().out
    pl = plans(aproj)[0]
    kinds = {s.id: s.kind for s in pl.steps}
    assert kinds["voice"] == "speech" and kinds["music"] == "music" and kinds["shotlist"] == "text"
    assert "clips-6" in kinds and "orgen-last:clips-5" in pl.steps[[s.id for s in pl.steps].index("clips-6")] \
        .request.first_frame
    assert "problem(s)" not in out
    assert "shot list · 6 shots" in out and "split the grid into 6 panels (3×2)" in out
    assert "the picked shot list of shotlist (shot 3)" in out


def test_plan_renders_left_out_steps(aproj, capsys):
    (aproj.dir / "in.json").write_text(json.dumps({"brief": "a fox"}))
    assert main(["plan", "--workflow", "storyboard-film", "--inputs", "in.json"]) == 0
    out = capsys.readouterr().out
    assert "music: left out (no music_brief)" in out and "voice: left out (no voiceover)" in out


async def test_mcp_run_sync_only_plan_says_done(aproj, tmp_path):
    from orgen.backends.fake import FakeBackend

    from .conftest import tiny_video
    from .test_mcp_approve import Opener, answer, approve
    fb = FakeBackend([], tiny_video(tmp_path, name="o.mp4"))
    s = build_server(project_dir=aproj.dir, opener=Opener(), backend_factory=lambda st: fb)
    r = await call(s, "plan", {"audio": {"kind": "music", "prompt": "calm piano", "model": "google/lyria-4"}})
    pid = text(r).split("plan_id `")[1].split("`")[0]
    await approve(s, pid, cb=answer())
    r = await call(s, "run", {"plan_id": pid})
    t = text(r)
    assert not r.is_error and "collecting in the background" not in t and f"✓ ran plan {pid}: done" in t
    assert len(fb.chats) == 1
    st = await call(s, "status", {"plan_id": pid})
    assert "nothing to collect" not in text(st) and "done" in text(st)


async def test_mcp_run_sync_only_plan_failed_gets_a_cross(aproj, tmp_path):
    from orgen.backends.fake import FakeBackend

    from .conftest import tiny_video
    from .test_mcp_approve import Opener, answer, approve
    fb = FakeBackend([], tiny_video(tmp_path, name="o.mp4"))
    fb.music_script = [([b""], 0.0)]  # an empty reply: the take fails its check
    s = build_server(project_dir=aproj.dir, opener=Opener(), backend_factory=lambda st: fb)
    r = await call(s, "plan", {"audio": {"kind": "music", "prompt": "calm piano", "model": "google/lyria-4"}})
    pid = text(r).split("plan_id `")[1].split("`")[0]
    await approve(s, pid, cb=answer())
    t = text(await call(s, "run", {"plan_id": pid}))
    assert f"✗ ran plan {pid}: failed" in t and "✓ ran plan" not in t
