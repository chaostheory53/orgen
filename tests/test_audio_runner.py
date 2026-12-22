"""Speech runs as a job; transcribe and music run as one sync call each (Task 4)."""
import json
import wave
from datetime import datetime, timezone

import pytest

from orgen.approval import sign
from orgen.backends.base import DispatchUncertain
from orgen.backends.fake import FakeBackend
from orgen.catalog.audio import MusicCaps, SpeechCaps, SttCaps
from orgen.model import MusicRequest, SpeechRequest, TranscribeRequest
from orgen.ops.audio import plan_music, plan_speech, plan_transcribe
from orgen.plan import Plan
from orgen.project import Project
from orgen.runner import RunError, continue_plan, resume_plan, run_plan

from .conftest import FIXTURES, tiny_audio, tiny_video
from .test_runner import KEY, NOW, ROOMY, FakeHost

VOICE = SpeechCaps(id="x/tts", name="X", voices=["ana"], formats=["mp3", "wav"], usd_per_char=0.00001)
STT = SttCaps(id="x/stt", name="S", response_formats=["json", "verbose_json"], timestamps=["segment"],
              usd_per_second=0.0001)
SONG = MusicCaps(id="google/lyria-4", name="Lyria 4", usd_per_request=0.1, sample_rate=48000)


@pytest.fixture
def p(tmp_path):
    return Project.init(tmp_path / "proj", "demo", 8.0)


def approved(p, *steps):
    plan = Plan(id="a1", workflow=None, steps=list(steps), created=datetime.now(timezone.utc), status="approved")
    plan.save(p.plans_dir)
    return plan, sign(plan, "tty", KEY, NOW)


def go(p, plan, appr, fb, msgs=None, wait=True):
    return run_plan(p, plan, appr, backend=fb, host=FakeHost(), key=KEY, room=ROOMY, now=NOW,
                    on_status=(msgs.append if msgs is not None else lambda s: None), sleep=lambda s: None, wait=wait)


def fake(tmp_path, script=()):
    return FakeBackend([list(s) for s in script], tiny_video(tmp_path, name="o.mp4"))


def speech_step(p, text="Hello, world.", takes=1):
    return plan_speech(p, SpeechRequest(id="vo", model="x/tts", text=text, voice="ana"), VOICE, takes=takes)


DONE = [{"status": "completed", "usage": {"cost": 0.0002}, "urls": ["https://cdn.example/a.mp3?sig=S"]}]


def ledger(p):
    return [json.loads(x) for x in (p.dir / "ledger.jsonl").read_text().splitlines()]


def test_speech_plan_runs_collects_and_ledgers(p, tmp_path):
    plan, appr = approved(p, speech_step(p))
    fb = fake(tmp_path, [DONE])
    out = go(p, plan, appr, fb)
    assert out.status == "done" and fb.submitted[0] == {"model": "x/tts", "input": "Hello, world.", "voice": "ana",
                                                        "response_format": "mp3"}
    g = json.loads((p.gens_dir / "a1-vo-t1" / "gen.json").read_text())
    assert g["outputs"]["audio"].endswith("audio.mp3") and g["cost_actual"] == 0.0002 and g["status"] == "completed"
    assert "cdn.example" not in (p.gens_dir / "a1-vo-t1" / "job.json").read_text()
    assert [e["status"] for e in ledger(p)] == ["submitted", "completed"]


def test_speech_resume_after_crash_collects_never_resubmits(p, tmp_path):
    plan, appr = approved(p, speech_step(p))
    fb = fake(tmp_path, [DONE])
    out = go(p, plan, appr, fb, wait=False)
    assert out.status == "running" and len(fb.submitted) == 1
    out = resume_plan(p, Plan.load(p.plans_dir / "a1.json"), backend=fb, on_status=lambda s: None,
                      sleep=lambda s: None)
    assert out.status == "done" and len(fb.submitted) == 1


def test_transcribe_writes_json_and_srt(p, tmp_path):
    tiny_audio(p.root, 2, name="talk.wav")
    st = plan_transcribe(p, TranscribeRequest(id="tx", model="x/stt", source="talk.wav"), STT, host=None)
    plan, appr = approved(p, st)
    fb = fake(tmp_path)
    fb.transcribe_script = [{"text": "hi there", "segments": [{"start": 0, "end": 1.2, "text": "hi there"}],
                             "usage": {"cost": 0.0002}}]
    out = go(p, plan, appr, fb)
    assert out.status == "done" and fb.chats[0]["input_audio"]["format"] == "wav"
    g = json.loads((p.gens_dir / "a1-tx-t1" / "gen.json").read_text())
    assert (p.dir / g["outputs"]["srt"]).read_text().startswith("1\n00:00:00,000 --> 00:00:01,200\nhi there")
    assert json.loads((p.dir / g["outputs"]["transcript"]).read_text())["text"] == "hi there"
    stored = json.loads((p.gens_dir / "a1-tx-t1" / "request.json").read_text())
    assert stored["input_audio"]["data"] == "[redacted]" and g["cost_actual"] == 0.0002


def test_music_writes_wav_at_model_rate(p, tmp_path):
    plan, appr = approved(p, plan_music(p, MusicRequest(id="mu", model="google/lyria-4", prompt="lo-fi"), SONG))
    fb = fake(tmp_path)
    fb.music_script = [([b"\x01\x00" * 4800, b"\x02\x00" * 4800], 0.1)]
    msgs = []
    out = go(p, plan, appr, fb, msgs=msgs)
    assert out.status == "done" and fb.chats[0]["stream"] is True
    g = json.loads((p.gens_dir / "a1-mu-t1" / "gen.json").read_text())
    with wave.open(str(p.dir / g["outputs"]["audio"])) as w:
        assert w.getframerate() == 48000 and w.getnframes() == 9600
    assert g["cost_actual"] == 0.1


def test_sync_first_wave_spends_the_approval(p, tmp_path):
    from orgen.approval import is_used
    plan, appr = approved(p, plan_music(p, MusicRequest(id="mu", model="google/lyria-4", prompt="lo-fi"), SONG))
    go(p, plan, appr, fake(tmp_path))
    assert is_used(appr)
    with pytest.raises(RunError):
        go(p, Plan.load(p.plans_dir / "a1.json"), appr, fake(tmp_path))


def test_music_broken_stream_is_uncertain_never_resent(p, tmp_path):
    plan, appr = approved(p, plan_music(p, MusicRequest(id="mu", model="google/lyria-4", prompt="lo-fi"), SONG,
                                        takes=2))
    fb = fake(tmp_path)
    fb.music_script = [DispatchUncertain("stream broke")]
    msgs = []
    out = go(p, plan, appr, fb, msgs=msgs)
    assert out.status == "failed" and len(fb.chats) == 1
    st = out.steps[0]
    assert [t.status for t in st.takes] == ["uncertain", "not_sent"]
    assert any("may have been sent" in m for m in msgs)
    assert [e["status"] for e in ledger(p)] == ["uncertain"] and ledger(p)[0]["est"] == pytest.approx(0.1)
    with pytest.raises(RunError):
        resume_plan(p, Plan.load(p.plans_dir / "a1.json"), backend=fb, on_status=lambda s: None)
    assert len(fb.chats) == 1
    with pytest.raises(RunError):
        continue_plan(p, Plan.load(p.plans_dir / "a1.json"), appr, backend=fb, host=FakeHost(), key=KEY,
                      room=ROOMY, now=NOW, on_status=lambda s: None)
    assert len(fb.chats) == 1


def test_audio_output_unreadable_is_failed_but_ledgered(p, tmp_path):
    plan, appr = approved(p, plan_music(p, MusicRequest(id="mu", model="google/lyria-4", prompt="lo-fi"), SONG))
    fb = fake(tmp_path)
    fb.music_script = [([b""], 0.1)]  # a WAV with no frames: nothing to hear
    out = go(p, plan, appr, fb)
    assert out.steps[0].takes[0].status == "failed" and out.status == "failed"
    assert ledger(p)[-1]["status"] == "failed" and ledger(p)[-1]["cost"] == 0.1


def test_speech_output_unreadable_is_failed(p, tmp_path):
    class Bad(FakeBackend):
        def download_speech(self, status, dest):
            dest.write_bytes(b"nope")
            return dest
    plan, appr = approved(p, speech_step(p))
    fb = Bad([DONE], tiny_video(tmp_path, name="o.mp4"))
    out = go(p, plan, appr, fb)
    assert out.steps[0].takes[0].status == "failed" and ledger(p)[-1]["cost"] == 0.0002


@pytest.fixture
def cproj(tmp_path, monkeypatch, respx_mock):
    api = "https://openrouter.ai/api/v1"
    cat = FIXTURES / "catalog"
    respx_mock.get(f"{api}/key").respond(json={"data": {"limit_remaining": None}})
    respx_mock.get(f"{api}/credits").respond(json={"data": {"total_credits": 20, "total_usage": 1}})
    respx_mock.get(f"{api}/audio/speech/models").respond(json={"data": json.loads((cat / "audio_speech_models.json").read_text())})
    respx_mock.get(f"{api}/audio/transcriptions/models").respond(
        json={"data": json.loads((cat / "audio_transcriptions_models.json").read_text())})
    respx_mock.get(f"{api}/models", params={"output_modalities": "speech"}).respond(
        json=json.loads((cat / "speech_listing.json").read_text()))
    respx_mock.get(f"{api}/models", params={"output_modalities": "transcription"}).respond(
        json=json.loads((cat / "transcription_listing.json").read_text()))
    respx_mock.get(f"{api}/models").respond(json={"data": json.loads((cat / "chat_models.json").read_text())})
    p = Project.init(tmp_path / "proj", "demo", 8.0)
    monkeypatch.chdir(p.dir)
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-v1-" + "c" * 24)
    monkeypatch.setattr("time.sleep", lambda s: None)
    return p


def test_single_op_audio_plans_through_studio(cproj, capsys, tmp_path):
    from orgen.cli import main
    from .test_cli import TTY, plans
    assert main(["plan", "speech", "--text", "Welcome home.", "--model", "elevenlabs/eleven-multilingual-v2",
                 "--voice", "george"]) == 0
    out = capsys.readouterr().out
    assert "speech · 13 chars · voice george · mp3" in out and "$0.00" in out
    assert main(["plan", "music", "--prompt", "calm piano", "--model", "google/lyria-3-clip-preview"]) == 0
    assert "$0.04" in capsys.readouterr().out
    tiny_audio(cproj.root, 1, name="talk.wav")
    assert main(["plan", "transcribe", "talk.wav", "--model", "openai/whisper-1", "--language", "en"]) == 0
    assert "transcribe · 1.0 s · language en" in capsys.readouterr().out
    assert main(["plan", "speech", "--text", "x", "--model", "elevenlabs/eleven-v4"]) == 1
    assert "choose a voice" in capsys.readouterr().out
    speech = next(pl for pl in plans(cproj) if pl.steps[0].kind == "speech" and not
                  any(c.status == "bad" for c in pl.steps[0].checks))
    assert main(["approve", speech.id], stdin=TTY("y\n")) == 0
    fb = fake(tmp_path, [DONE])
    assert main(["run", speech.id], backend_factory=lambda s: fb) == 0
    assert "done" in capsys.readouterr().out and len(fb.submitted) == 1


def test_cli_audio_flags_refused_elsewhere(cproj, capsys):
    from orgen.cli import main
    assert main(["plan", "s01", "--voice", "ana"]) == 1
    assert "--voice" in capsys.readouterr().out


def test_media_keys_for_audio(p, tmp_path):
    from orgen.provenance import Generation, media_keys
    g = Generation(id="g", plan_id="a", step_id="s", take=1, request={}, inputs={}, parents=[], model="m",
                   provider=None, seed=None, job_id=None, cost_estimate=None, cost_actual=None,
                   outputs={"audio": "a.wav", "job": "j", "reply": "r.txt", "transcript": "t.json", "srt": "t.srt"},
                   output_sha={}, status="completed", created=NOW)
    assert media_keys("speech", g) == ["audio"] and media_keys("music", g) == ["audio"]
    assert media_keys("transcribe", g) == ["transcript", "srt"]


def test_tampered_bound_prompt_in_plan_file_is_never_sent(p, tmp_path):
    """Final review #1: `bound` is not hashed, so a prompt written into it must never reach a body."""
    plan, appr = approved(p, plan_music(p, MusicRequest(id="mu", model="google/lyria-4", prompt="lo-fi"), SONG))
    f = p.plans_dir / "a1.json"
    data = json.loads(f.read_text())
    data["steps"][0]["bound"] = {"prompt": "NOT WHAT WAS APPROVED"}
    f.write_text(json.dumps(data))
    tampered = Plan.load(f)
    assert tampered.hash == plan.hash  # the approval still verifies: the body must not change
    fb = fake(tmp_path)
    go(p, tampered, appr, fb)
    sent = json.dumps(fb.chats)
    assert "NOT WHAT WAS APPROVED" not in sent and "lo-fi" in sent


def test_sync_output_error_records_failed_with_cost(p, tmp_path):
    """Final review #3: a billed reply that cannot be saved is recorded failed, its cost ledgered."""
    tiny_audio(p.root, 2, name="talk.wav")
    st = plan_transcribe(p, TranscribeRequest(id="tx", model="x/stt", source="talk.wav"), STT, host=None)
    plan, appr = approved(p, st)
    fb = fake(tmp_path)
    fb.transcribe_script = [{"text": "hi", "segments": [{"start": None, "end": 1.2, "text": "hi"}],
                             "usage": {"cost": 0.0002}}]
    msgs = []
    out = go(p, plan, appr, fb, msgs=msgs)
    take = out.steps[0].takes[0]
    assert take.status == "failed" and out.status == "failed"
    g = json.loads((p.gens_dir / "a1-tx-t1" / "gen.json").read_text())
    assert g["status"] == "failed" and g["cost_actual"] == 0.0002
    assert [e["cost"] for e in ledger(p) if e.get("step") == "tx" and e.get("status") == "failed"] == [0.0002]
    assert any("could not be saved" in m for m in msgs)
    assert (p.gens_dir / "a1-tx-t1" / "transcript.json").exists()  # what was received is kept
