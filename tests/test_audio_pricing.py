import json
from pathlib import Path

import pytest

from orgen.catalog.audio import (MusicCaps, SpeechCaps, SttCaps, find_music_caps, find_speech_caps, find_stt_caps,
                                 is_music_model, music_caps, speech_caps, stt_caps)
from orgen.catalog.chat import chat_caps
from orgen.catalog.overrides import sample_rate
from orgen.pricing.audio import price_music, price_speech, price_text, price_transcribe

CAT = Path(__file__).parent / "fixtures" / "catalog"
SPEECH = {m["id"]: m for m in json.loads((CAT / "audio_speech_models.json").read_text())}
STT = {m["id"]: m for m in json.loads((CAT / "audio_transcriptions_models.json").read_text())}
SPEECH_L = {m["id"]: m for m in json.loads((CAT / "speech_listing.json").read_text())["data"]}
STT_L = {m["id"]: m for m in json.loads((CAT / "transcription_listing.json").read_text())["data"]}
CHAT = {m["id"]: m for m in json.loads((CAT / "chat_models.json").read_text())}


def test_listing_fixture_field_names_pinned():
    """R1: the listings publish `pricing.prompt` / `pricing.completion` and `supported_voices`."""
    r = SPEECH_L["elevenlabs/eleven-v4"]
    assert set(r["pricing"]) == {"prompt", "completion"} and r["supported_voices"]
    assert set(STT_L["openai/whisper-1"]["pricing"]) == {"prompt", "completion"}


def test_speech_caps_from_catalogue_and_listing():
    c = speech_caps(SPEECH["elevenlabs/eleven-v3"], SPEECH_L.get("elevenlabs/eleven-v3"))
    assert isinstance(c, SpeechCaps) and c.formats == ["mp3", "pcm"] and c.speed == (0.7, 1.2)
    assert "george" in c.voices and c.takes_refs == 0
    free_voice = speech_caps(SPEECH["qwen/qwen-audio-3.1-tts-next"], None)
    assert free_voice.voices is None and free_voice.takes_refs == 3  # voice described in the text
    assert find_speech_caps(list(SPEECH.values()), [], "elevenlabs/eleven-v4").id == "elevenlabs/eleven-v4"
    with pytest.raises(KeyError, match="not in the speech catalogue"):
        find_speech_caps(list(SPEECH.values()), [], "nope/nope")


def test_speech_per_char_exact():
    c = speech_caps(SPEECH["elevenlabs/eleven-multilingual-v2"], SPEECH_L["elevenlabs/eleven-multilingual-v2"])
    assert c.usd_per_char == pytest.approx(0.00008)
    k = SpeechCaps(id="x/tts", name="x", usd_per_char=0.000015)
    q = price_speech(k, chars=1200, ceiling_usd=0.05)
    assert q.confidence == "exact" and q.total == pytest.approx(0.018) and q.show() == "$0.02"
    assert "1200 chars" in q.lines[0].label


def test_speech_per_second_approx():
    c = speech_caps(SPEECH["bytedance-seed/seed-audio-1-0"], SPEECH_L["bytedance-seed/seed-audio-1-0"])
    assert c.usd_per_char is None and c.usd_per_second == pytest.approx(0.0025)
    q = price_speech(c, chars=300, ceiling_usd=0.05)
    assert q.confidence == "estimate" and q.total == pytest.approx(20 * 0.0025) and q.show().startswith("≈")


def test_speech_no_price_is_ceiling_question():
    c = speech_caps(SPEECH["sesame/csm-1b"], None)  # not in the listing fixture
    q = price_speech(c, chars=100, ceiling_usd=0.05)
    assert q.show() == "?" and q.total is None and "$0.05" in q.note
    tok = speech_caps(SPEECH["google/gemini-2.5-flash-tts"], SPEECH_L["google/gemini-2.5-flash-tts"])
    assert tok.usd_per_char is None and tok.usd_per_second is None  # priced per token: not per character
    assert price_speech(tok, chars=100, ceiling_usd=0.05).show() == "?"


def test_stt_per_second_approx_from_duration():
    c = stt_caps(STT["cohere/transcribe-2-nano"], {"id": "cohere/transcribe-2-nano",
                                                    "pricing": {"prompt": "0.00000833", "completion": "0"}})
    assert isinstance(c, SttCaps) and c.usd_per_second == pytest.approx(0.00000833)
    assert "verbose_json" in c.response_formats and "segment" in c.timestamps
    q = price_transcribe(c, seconds=42.0, ceiling_usd=0.05)
    assert q.confidence == "estimate" and q.total == pytest.approx(42 * 0.00000833) and "42.0 s" in q.lines[0].label
    assert find_stt_caps(list(STT.values()), list(STT_L.values()), "cohere/transcribe-2-nano").id == "cohere/transcribe-2-nano"


def test_stt_unclear_units_are_question():
    """mai-transcribe lists 0.1 with no unit we can tell; token-priced models are not per second."""
    odd = stt_caps({"id": "microsoft/mai-transcribe-2", "output_modalities": []}, STT_L["microsoft/mai-transcribe-2"])
    assert odd.usd_per_second is None
    tok = stt_caps({"id": "openai/gpt-4o-transcribe", "output_modalities": []}, STT_L["openai/gpt-4o-transcribe"])
    assert tok.usd_per_second is None
    assert price_transcribe(tok, seconds=10, ceiling_usd=0.05).show() == "?"


def test_music_request_price_exact():
    clip = music_caps(CHAT["google/lyria-3-clip-preview"])
    assert isinstance(clip, MusicCaps) and clip.usd_per_request == pytest.approx(0.04)
    q = price_music(clip, ceiling_usd=0.2)
    assert q.confidence == "exact" and q.show() == "$0.04" and "per song" in q.lines[0].label
    assert price_music(music_caps(CHAT["google/lyria-4"]), ceiling_usd=0.2).total == pytest.approx(0.10)
    assert is_music_model(CHAT["google/lyria-4"]) and not is_music_model(CHAT["google/gemini-2.5-flash-lite"])
    assert find_music_caps(list(CHAT.values()), "google/lyria-4").id == "google/lyria-4"
    with pytest.raises(KeyError, match="not a music model"):
        find_music_caps(list(CHAT.values()), "google/gemini-2.5-flash-lite")


def test_audio_prices_never_free_by_accident():
    zero = dict(CHAT["google/lyria-4"], pricing={"prompt": "0", "completion": "0", "request": "0"})
    q = price_music(music_caps(zero), ceiling_usd=0.2)
    assert q.show() == "?" and q.total is None
    q = price_speech(SpeechCaps(id="x/zero", name="z"), chars=10, ceiling_usd=0.05)
    assert q.show() == "?"
    free = speech_caps({"id": "fish-audio/s3-pro:free", "output_modalities": []}, SPEECH_L["fish-audio/s3-pro:free"])
    assert free.free and price_speech(free, chars=10, ceiling_usd=0.05).show() == "$0.00"
    assert price_transcribe(SttCaps(id="y", name="y"), seconds=5, ceiling_usd=0.05).show() == "?"


def test_price_text_question_with_ceiling():
    c = chat_caps(CHAT["google/gemini-2.5-flash-lite"])
    q = price_text(c, prompt_chars=2000, max_tokens=1500, ceiling_usd=0.02)
    assert q.show() == "?" and "$0.02" in q.note and "≈$" in q.note


def test_lyria_sample_rate_48k_default_24k():
    assert sample_rate("google/lyria-4") == 48000 and sample_rate("google/lyria-3-clip-preview") == 48000
    assert sample_rate("openai/gpt-audio") == 24000
    assert music_caps(CHAT["google/lyria-4"]).sample_rate == 48000


def test_fetch_listings_keyless(respx_mock):
    import httpx

    from orgen.catalog.fetch import API, fetch_catalog
    route = respx_mock.get(API + "/models", params={"output_modalities": "speech"}).respond(
        json={"data": [{"id": "a/tts", "pricing": {"prompt": "0.00001", "completion": "0"}}]})
    with httpx.Client() as c:
        assert fetch_catalog("speech_listing", client=c)[0]["id"] == "a/tts"
    assert "authorization" not in {k.lower() for k in route.calls[0].request.headers}
