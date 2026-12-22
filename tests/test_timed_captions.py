"""Captions timed by a transcript: the script's words, placed when they are heard."""
import json

from .test_expand import p  # noqa: F401

from orgen.audio import timed_caption_segments, transcript_words

WORDS = {"words": [{"word": "Stop", "start": 0.2, "end": 0.5}, {"word": "scrolling.", "start": 0.5, "end": 1.0},
                   {"word": "Hot", "start": 1.8, "end": 2.0}, {"word": "coffee", "start": 2.0, "end": 2.4},
                   {"word": "all", "start": 2.4, "end": 2.6}, {"word": "day", "start": 2.6, "end": 3.0}]}


def long_voices(fb, secs=3.4):
    """Voices of a real length (the fake's are 0.5 s)."""
    from pathlib import Path

    from orgen.backends.fake import _silence

    def speak(status, dest):
        _silence(Path(dest), secs)
        return Path(dest)
    fb.download_speech = speak


def test_lines_start_when_their_first_word_is_heard():
    segs = timed_caption_segments(["Stop scrolling.", "Hot coffee all day."], WORDS, 3.4)
    assert segs == [{"start": 0.2, "end": 1.8, "text": "Stop scrolling."},
                    {"start": 1.8, "end": 3.4, "text": "Hot coffee all day."}]


def test_a_misheard_word_is_placed_between_its_neighbours():
    heard = json.loads(json.dumps(WORDS))
    heard["words"][2]["word"] = "Hut"  # the first word of line 2 misheard
    segs = timed_caption_segments(["Stop scrolling.", "Hot coffee all day."], heard, 3.4)
    assert 1.0 < segs[1]["start"] < 2.0


def test_a_transcript_of_other_words_gives_no_timing():
    assert timed_caption_segments(["Something else entirely"], WORDS, 3.4) is None


def test_segments_without_word_times_are_spread_by_characters():
    words = transcript_words({"segments": [{"start": 0.0, "end": 2.0, "text": "ab abcd"}]})
    assert [w[0] for w in words] == ["ab", "abcd"] and words[1][1] > 0.6


def test_the_export_times_captions_by_the_transcript_of_that_voice(p, tmp_path):  # noqa: F811
    from orgen.runner import continue_plan
    from .test_product_ugc_e2e import BASE, first_wave, kw, load, pick_all
    plan, appr, fb, out = first_wave(p, tmp_path, {"timed_captions": "yes", "hooks": ["Stop scrolling"]})
    long_voices(fb)
    timing = [s for s in plan.steps if s.id.startswith("timing")]
    assert [s.request.source for s in timing] == ["orgen-out:voice-1"]
    export = next(s for s in plan.steps if s.id == "export")
    assert "timing-1" in export.depends_on  # the export waits for the transcript
    fb.transcribe_script = [{"text": "Stop scrolling. Hot coffee all day.", **WORDS, "usage": {"cost": 0.00001}}]
    pick_all(p, plan, "scenes", 4, "image_1")
    pick_all(p, plan, "script", 1, "script")
    done = continue_plan(p, load(p, plan), appr, **kw(fb))
    assert done.status == "done"
    exp = p.dir / next(s for s in done.steps if s.id == "export").bound["exported"]
    srt = next(exp.parent.glob("captions-*.srt")).read_text()
    assert "00:00:00,200 --> 00:00:01,800\nStop scrolling." in srt  # evenly timed, it would start at 0


def test_lines_heard_at_once_still_each_get_time_on_screen():
    heard = {"words": [{"word": "a", "start": 0.2, "end": 0.3}, {"word": "b", "start": 0.2, "end": 0.3},
                       {"word": "c", "start": 5.0, "end": 6.0}]}
    segs = timed_caption_segments(["a", "b", "c"], heard, 9.0)
    assert all(s["end"] - s["start"] >= 0.39 for s in segs)
