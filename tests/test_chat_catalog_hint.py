import pytest

from .test_cli_image import iproj, proj  # noqa: F401
from .test_cli_workflow import wproj  # noqa: F401
from .test_expand import p, run_expand, wf  # noqa: F401


def test_unknown_chat_model_hint_names_a_real_command(p):  # noqa: F811
    def edit(d):
        d["defaults"]["critique_model"] = "nobody/nothing"
    with pytest.raises(ValueError, match=r"orgen models --kind chat"):
        run_expand(p, w=wf(edit))


def test_chat_check_hint_names_a_real_command():
    from orgen.catalog.chat import chat_caps
    from orgen.pricing.chat import critique_checks
    caps = chat_caps({"id": "x/text-only", "architecture": {"input_modalities": ["text"]},
                      "pricing": {"prompt": "0.0000001", "completion": "0.0000004"}, "context_length": 1000})
    text = " ".join(c.text for c in critique_checks(caps))
    assert "catalog --kind chat" not in text and "models --kind chat" in text


@pytest.mark.anyio
async def test_mcp_catalog_lists_chat_models(wproj):  # noqa: F811
    pytest.importorskip("mcp")
    from orgen.mcp_server import build_server

    from .test_mcp_approve import client
    from .test_mcp_server import text
    async with client(build_server(project_dir=wproj.dir)) as c:
        r = await c.call_tool("catalog", {"kind": "chat"})
    assert not r.is_error and "google/gemini-2.5-flash-lite" in text(r)


@pytest.fixture
def anyio_backend():
    return "asyncio"
