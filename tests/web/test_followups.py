"""Tests for suggested follow-up questions."""

from __future__ import annotations

import pytest

pytest.importorskip("fastapi")

from lovia import Agent  # noqa: E402
from lovia.messages import Message  # noqa: E402
from lovia.web import create_app  # noqa: E402
from lovia.web.followups import (  # noqa: E402
    FollowupRequest,
    _last_exchange,
    coerce_suggestions,
    generate_followups,
    parse_followups,
)

from ..scripted_provider import ScriptedProvider, text  # noqa: E402


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("A?\nB?\nC?", ["A?", "B?", "C?"]),
        ("  A?  \n\n  B?  ", ["A?", "B?"]),
        # List decoration the model adds despite being told not to.
        ("- A?\n- B?", ["A?", "B?"]),
        ("1. A?\n2. B?", ["A?", "B?"]),
        ("1) A?\n(2) B?", ["A?", "B?"]),
        ("• A?\n— B?", ["A?", "B?"]),
        ('"A?"\n`B?`', ["A?", "B?"]),
        # The escape hatch, alone or as the only surviving line.
        ("NONE", []),
        ("  none  ", []),
        ("NONE\n", []),
        # Over-generation is capped, not an error.
        ("A?\nB?\nC?\nD?\nE?", ["A?", "B?", "C?"]),
        # Case-insensitive de-duplication.
        ("A?\na?\nB?", ["A?", "B?"]),
    ],
)
def test_parse_followups(raw: str, expected: list[str]) -> None:
    assert parse_followups(raw) == expected


def test_parse_followups_respects_limit() -> None:
    assert parse_followups("A?\nB?\nC?", limit=2) == ["A?", "B?"]
    assert parse_followups("A?\nB?", limit=0) == []


def test_parse_followups_truncates_a_runaway_line() -> None:
    """A model that answers with a paragraph must not blow out the chip row."""
    out = parse_followups("x" * 500)
    assert len(out) == 1
    assert len(out[0]) == 120


@pytest.mark.parametrize(
    "items,expected",
    [
        (["A?", "B?"], ["A?", "B?"]),
        (("A?", "B?"), ["A?", "B?"]),  # any iterable, not just list
        (["  A?  ", "", "   "], ["A?"]),  # stripped; blanks dropped
        # A bare string is one suggestion, not an iterable of characters.
        ("A?", ["A?"]),
        # Non-strings are coerced, never allowed through to the response model.
        ([1, 2], ["1", "2"]),
        (None, []),
        (123, []),
    ],
)
def test_coerce_suggestions(items: object, expected: list[str]) -> None:
    assert coerce_suggestions(items) == expected


def test_last_exchange_picks_the_final_pair() -> None:
    messages = [
        Message(role="user", content="first"),
        Message(role="assistant", content="one"),
        Message(role="user", content="second"),
        Message(role="assistant", content="two"),
    ]
    assert _last_exchange(messages) == ("second", "two")


def test_last_exchange_skips_tool_traffic() -> None:
    """Tool calls and results carry no follow-up signal; the pair spans them."""
    messages = [
        Message(role="user", content="what's the weather?"),
        Message(role="assistant", content=None),
        Message(role="tool", content="sunny, 21C", tool_call_id="c1"),
        Message(role="assistant", content="It's sunny and 21°C."),
    ]
    assert _last_exchange(messages) == (
        "what's the weather?",
        "It's sunny and 21°C.",
    )


def test_last_exchange_without_a_reply() -> None:
    assert _last_exchange([Message(role="user", content="hi")]) == ("hi", "")
    assert _last_exchange([]) == ("", "")


def _request(question: str, reply: str) -> FollowupRequest:
    return FollowupRequest(
        session_id="s1",
        agent="bot",
        messages=[
            Message(role="user", content=question),
            Message(role="assistant", content=reply),
        ],
    )


async def test_generate_followups_parses_the_model_reply() -> None:
    provider = ScriptedProvider(
        [text("How do I add auth?\nWhat about rate limits?\nCan I deploy it?")]
    )
    out = await generate_followups(
        _request("How do I build a FastAPI app?", "Start with a router…"),
        model=provider,
    )
    assert out == [
        "How do I add auth?",
        "What about rate limits?",
        "Can I deploy it?",
    ]


async def test_generate_followups_honours_none() -> None:
    provider = ScriptedProvider([text("NONE")])
    out = await generate_followups(
        _request("thanks, that worked!", "Glad it helped."), model=provider
    )
    assert out == []


async def test_generate_followups_skips_an_unanswered_turn() -> None:
    """No reply to hang a follow-up off — and no call spent finding that out."""
    provider = ScriptedProvider([text("unused")])
    request = FollowupRequest(
        session_id="s1", agent="bot", messages=[Message(role="user", content="hi")]
    )
    assert await generate_followups(request, model=provider) == []
    assert provider.calls == []


async def test_generate_followups_truncates_a_long_reply() -> None:
    provider = ScriptedProvider([text("A?")])
    await generate_followups(_request("q" * 5000, "r" * 9000), model=provider)
    prompt = provider.calls[0][-1].text
    # Both halves are cut, and the ellipsis marks where.
    assert "…" in prompt
    assert len(prompt) < 2400


async def test_generate_followups_keeps_both_ends_of_a_long_reply() -> None:
    """A long answer opens with what it covers and ends where it arrived."""
    provider = ScriptedProvider([text("A?")])
    reply = "OPENING " + "filler " * 2000 + " CONCLUSION"
    await generate_followups(_request("q", reply), model=provider)
    prompt = provider.calls[0][-1].text
    assert "OPENING" in prompt and "CONCLUSION" in prompt


async def test_generate_followups_shows_what_was_asked_earlier() -> None:
    """Earlier questions say what is covered; only the person's own count."""
    provider = ScriptedProvider([text("A?")])
    messages = [Message(role="user", content=f"old question {i}") for i in range(3)]
    messages += [
        Message(role="user", content="first question\nsecond line"),
        Message(role="assistant", content="first answer"),
        Message(role="user", content="try again", origin="runtime"),
        Message(role="user", content="e" * 900),
        Message(role="assistant", content="middle answer"),
        Message(role="user", content="last question"),
        Message(role="assistant", content="last answer"),
    ]
    await generate_followups(
        FollowupRequest(session_id="s1", agent="bot", messages=messages),
        model=provider,
    )
    prompt = provider.calls[0][-1].text
    assert "- first question second line\n" in prompt
    assert "old question 0" in prompt
    assert "try again" not in prompt  # the runner's prompt, not the person's
    assert "first answer" not in prompt and "middle answer" not in prompt
    assert "e" * 201 not in prompt
    assert prompt.count("last question") == 1
    assert prompt.endswith("ASSISTANT: last answer\n\nFollow-up questions:")


async def test_generate_followups_caps_the_earlier_questions() -> None:
    provider = ScriptedProvider([text("A?")])
    messages = [Message(role="user", content=f"asked {i}") for i in range(20)]
    messages.append(Message(role="assistant", content="answer"))
    await generate_followups(
        FollowupRequest(session_id="s1", agent="bot", messages=messages),
        model=provider,
    )
    prompt = provider.calls[0][-1].text
    assert "asked 12" not in prompt and "- asked 13\n" in prompt
    assert "USER: asked 19" in prompt


async def test_generate_followups_of_a_first_exchange_has_no_earlier_part() -> None:
    provider = ScriptedProvider([text("A?")])
    await generate_followups(_request("q", "r"), model=provider)
    assert provider.calls[0][-1].text.startswith("USER: q")


async def test_generate_followups_swallows_a_provider_failure() -> None:
    provider = ScriptedProvider([])  # raises on the first call
    assert await generate_followups(_request("q", "r"), model=provider) == []


# ---- HTTP integration ------------------------------------------------------

from fastapi.testclient import TestClient  # noqa: E402


def _app(provider: ScriptedProvider, **kw: object) -> object:
    kw.setdefault("titles", False)
    return create_app(Agent(name="bot", model=provider), **kw)  # type: ignore[arg-type]


def test_followups_are_off_by_default() -> None:
    """Off unless asked for — and provably without spending a model call."""
    provider = ScriptedProvider([text("Paris.")])
    c = TestClient(_app(provider))
    sid = c.post("/api/chat", json={"message": "capital of France?"}).json()[
        "session_id"
    ]

    res = c.post(f"/api/sessions/{sid}/followups")
    assert res.status_code == 200
    assert res.json() == {"followups": []}
    assert len(provider.calls) == 1  # the chat turn only
    assert c.get("/api/info").json()["features"]["followups"] is False


def test_followups_endpoint_suggests_questions() -> None:
    provider = ScriptedProvider(
        [text("Paris."), text("What's its population?\nBest time to visit?")]
    )
    c = TestClient(_app(provider, followups=True))
    sid = c.post("/api/chat", json={"message": "capital of France?"}).json()[
        "session_id"
    ]

    body = c.post(f"/api/sessions/{sid}/followups").json()
    assert body["followups"] == ["What's its population?", "Best time to visit?"]
    assert c.get("/api/info").json()["features"]["followups"] is True


def test_followups_accept_a_custom_suggester() -> None:
    """``followups=<callable>`` replaces the built-in LLM suggester wholesale."""
    seen: list[FollowupRequest] = []

    async def canned(request: FollowupRequest) -> list[str]:
        seen.append(request)
        return ["Tell me more", "Show an example"]

    provider = ScriptedProvider([text("Paris.")])
    c = TestClient(_app(provider, followups=canned))
    sid = c.post("/api/chat", json={"message": "capital of France?"}).json()[
        "session_id"
    ]

    body = c.post(f"/api/sessions/{sid}/followups").json()
    assert body["followups"] == ["Tell me more", "Show an example"]
    # No model call beyond the chat turn — the custom suggester owns it all.
    assert len(provider.calls) == 1
    assert seen[0].session_id == sid
    assert seen[0].agent == "bot"
    assert [m.role for m in seen[0].messages][-2:] == ["user", "assistant"]
    assert c.get("/api/info").json()["features"]["followups"] is True


def test_followups_from_a_failing_suggester_degrade_to_none() -> None:
    async def boom(request: FollowupRequest) -> list[str]:
        raise RuntimeError("vector store is down")

    provider = ScriptedProvider([text("Paris.")])
    c = TestClient(_app(provider, followups=boom))
    sid = c.post("/api/chat", json={"message": "capital of France?"}).json()[
        "session_id"
    ]

    res = c.post(f"/api/sessions/{sid}/followups")
    assert res.status_code == 200
    assert res.json() == {"followups": []}


def test_followups_from_a_sloppy_suggester_do_not_500() -> None:
    """A suggester returning non-strings must not break the response model.

    The docstring promises the chips are never load-bearing; building
    ``FollowupsResponse`` from a non-``str`` would raise *inside* the route and
    surface as a 500, so the coercion has to happen before that.
    """

    async def sloppy(request: FollowupRequest) -> list[str]:
        return [1, None, "  real question?  ", ""]  # type: ignore[list-item]

    provider = ScriptedProvider([text("Paris.")])
    c = TestClient(_app(provider, followups=sloppy))
    sid = c.post("/api/chat", json={"message": "capital of France?"}).json()[
        "session_id"
    ]

    res = c.post(f"/api/sessions/{sid}/followups")
    assert res.status_code == 200
    assert res.json()["followups"] == ["1", "None", "real question?"]


def test_followups_from_a_suggester_returning_a_bare_string() -> None:
    """One string is one chip — not a row of single-character chips."""

    async def one(request: FollowupRequest) -> str:  # type: ignore[misc]
        return "Tell me more"

    provider = ScriptedProvider([text("Paris.")])
    c = TestClient(_app(provider, followups=one))
    sid = c.post("/api/chat", json={"message": "capital of France?"}).json()[
        "session_id"
    ]

    assert c.post(f"/api/sessions/{sid}/followups").json()["followups"] == [
        "Tell me more"
    ]


def test_followups_for_an_unknown_session_are_404() -> None:
    c = TestClient(_app(ScriptedProvider([]), followups=True))
    assert c.post("/api/sessions/nope/followups").status_code == 404


def test_followup_model_overrides_the_agent_model() -> None:
    """The suggestion call can be pointed at a cheaper model than the agent's."""
    chat = ScriptedProvider([text("Paris.")])
    cheap = ScriptedProvider([text("What's its population?")])
    c = TestClient(_app(chat, followups=True, followup_model=cheap))
    sid = c.post("/api/chat", json={"message": "capital of France?"}).json()[
        "session_id"
    ]

    body = c.post(f"/api/sessions/{sid}/followups").json()
    assert body["followups"] == ["What's its population?"]
    assert len(chat.calls) == 1  # the agent's model never saw the suggestion prompt
    assert len(cheap.calls) == 1
