"""A run that ended on a reply cut at the output limit, as the stream's
``run_completed`` and the chat's detail mark it for the page."""

from __future__ import annotations

from dataclasses import replace

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from lovia import Agent  # noqa: E402
from lovia.messages import AssistantTurn  # noqa: E402

from ..scripted_provider import ScriptedProvider, text  # noqa: E402
from .test_web import _app, _parse_sse  # noqa: E402


def _cut(content: str, reasoning: str | None = None) -> AssistantTurn:
    return replace(text(content, reasoning=reasoning), finish_reason="length")


@pytest.mark.parametrize(
    ("script", "marked"),
    [
        ([_cut("Half an")], ("assistant", "Half an")),
        # Cut before it said anything, past the retries: its thinking is kept…
        ([_cut("", "hmm")] * 3, ("assistant", "")),
        # …or nothing is, and what came last is the runner's word to the model.
        ([_cut("")] * 3, ("user", None)),
    ],
    ids=["after some text", "while reasoning", "with nothing kept"],
)
def test_a_cut_answer_is_marked_live_and_on_reload(
    script: list[AssistantTurn], marked: tuple[str, str | None]
) -> None:
    c = TestClient(_app(Agent(name="bot", model=ScriptedProvider(script))))
    with c.stream(
        "POST", "/api/chat/stream", json={"message": "q", "session_id": "s1"}
    ) as res:
        body = "".join(res.iter_text())
    done = next(d for e, d in _parse_sse(body) if e == "run_completed")
    assert isinstance(done, dict) and done["cut"] is True

    entries = c.get("/api/sessions/s1").json()["entries"]
    assert [e["cut"] for e in entries] == [False] * (len(entries) - 1) + [True]
    role, content = marked
    assert entries[-1]["role"] == role
    if content is not None:
        assert (entries[-1]["content"] or "") == content


def test_a_run_that_recovered_from_a_cut_is_not_marked() -> None:
    script = [_cut("", "hmm"), text("done")]
    c = TestClient(_app(Agent(name="bot", model=ScriptedProvider(script))))
    with c.stream(
        "POST", "/api/chat/stream", json={"message": "q", "session_id": "s1"}
    ) as res:
        body = "".join(res.iter_text())
    done = next(d for e, d in _parse_sse(body) if e == "run_completed")
    assert isinstance(done, dict) and "cut" not in done
    entries = c.get("/api/sessions/s1").json()["entries"]
    assert not any(e["cut"] for e in entries)
