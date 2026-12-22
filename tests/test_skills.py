import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SKILLS = ["orgen", "orgen-images", "orgen-video", "orgen-guide-clip", "orgen-audio", "orgen-storyboard-film",
          "orgen-product-ugc", "orgen-talking-head"]


def _front(text: str) -> dict[str, str]:
    m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    assert m, "no frontmatter"
    return dict(line.split(": ", 1) for line in m.group(1).splitlines() if ": " in line)


@pytest.mark.parametrize("name", SKILLS)
def test_skills_have_frontmatter(name):
    fm = _front((ROOT / "skills" / name / "SKILL.md").read_text())
    assert fm["name"] == name and len(fm["description"]) > 40


def _tool_names() -> set[str]:
    pytest.importorskip("mcp")
    import anyio
    from mcp.client import Client

    from orgen.mcp_server import build_server

    async def names():
        async with Client(build_server(project_dir=ROOT)) as c:
            return {t.name for t in (await c.list_tools()).tools}
    return anyio.run(names)


def test_orgen_skill_names_every_tool():
    text = (ROOT / "skills" / "orgen" / "SKILL.md").read_text()
    tools = _tool_names()
    missing = [t for t in sorted(tools) if f"`{t}`" not in text]
    assert not missing, missing
    # every backticked name in the tool table is a real tool
    table = re.findall(r"^\| `([a-z_]+)`", text, re.M)
    assert table and set(table) <= tools, set(table) - tools


def test_agents_md_repeats_the_rules():
    text = (ROOT / "AGENTS.md").read_text().lower()
    for rule in ("plan first", "never call `run` without", "never print `.env`", "quote verbatim",
                 "origin `ai`", "orgen mcp"):
        assert rule in text, rule


def test_orgen_skill_has_the_rules():
    text = (ROOT / "skills" / "orgen" / "SKILL.md").read_text().lower()
    for rule in ("plan first", "verbatim", "never call `run` without", "never print `.env`", "origin `ai`",
                 "never fetch", "orgen approve"):
        assert rule in text, rule


def test_new_skills_cover_m5():
    audio = (ROOT / "skills" / "orgen-audio" / "SKILL.md").read_text().lower()
    for word in ("speech", "music", "transcribe", "voice", "`?`", "srt", "unverified", "orgen audio extract"):
        assert word in audio, word
    film = (ROOT / "skills" / "orgen-storyboard-film" / "SKILL.md").read_text().lower()
    for word in ("shot list", "`shots`", "chain", "reference mode", "continuity", "music_brief", "voiceover",
                 "continue_plan", "sequence"):
        assert word in film, word
    main_skill = (ROOT / "skills" / "orgen" / "SKILL.md").read_text()
    assert "orgen-audio" in main_skill and "orgen-storyboard-film" in main_skill
    assert "storyboard-film" in (ROOT / "AGENTS.md").read_text()


def test_skills_cover_m6():
    ugc = (ROOT / "skills" / "orgen-product-ugc" / "SKILL.md").read_text().lower()
    for word in ("matrix", "hooks", "languages", "scene_stills", "scripts", "captions", "separate renders",
                 "faceless", "voice map", "manifest-matrix.csv", "continue_plan"):
        assert word in ugc, word
    main_skill = (ROOT / "skills" / "orgen" / "SKILL.md").read_text()
    assert "orgen-product-ugc" in main_skill
    assert "product-ugc" in (ROOT / "AGENTS.md").read_text()
    assert "product-ugc" in (ROOT / "README.md").read_text()


def test_skills_cover_the_talking_head():
    th = (ROOT / "skills" / "orgen-talking-head" / "SKILL.md").read_text().lower()
    for word in ("consent", "fictional", "as long as the voice", "≈", "refused", "portrait", "continue_plan",
                 "heygen/avatar-iv"):
        assert word in th, word
    assert "orgen-talking-head" in (ROOT / "skills" / "orgen" / "SKILL.md").read_text()
    assert "talking-head" in (ROOT / "AGENTS.md").read_text()
    assert "talking-head" in (ROOT / "README.md").read_text()
