"""A run that failed for good keeps no checkpoint, so its error is read back
from its run record: a chat opened afterwards says what the live page said."""

from __future__ import annotations

import logging
import re
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

import lovia.web  # noqa: E402
from lovia import Agent  # noqa: E402
from lovia.exceptions import ProviderError  # noqa: E402
from lovia.reliability import RetryPolicy  # noqa: E402
from lovia.runtime.model_turn import _IMAGES_HINT  # noqa: E402
from lovia.web.store import ChatStore  # noqa: E402

from ..scripted_provider import text  # noqa: E402
from .test_interrupted_runs import _Flaky, _gateway_down, _stream  # noqa: E402
from .test_supervisor import _client, _wait_run  # noqa: E402
from .test_web import _app  # noqa: E402


def _bad_key() -> ProviderError:
    err = ProviderError("HTTP 401: Incorrect API key provided", hint="check the key")
    err.status_code, err.retryable = 401, False
    return err


async def _fail(ac) -> None:
    evs = await _stream(
        ac, "/api/chat/stream", json={"message": "hello", "session_id": "s1"}
    )
    await _wait_run(ac, "s1", gone=True)
    assert [d["code"] for e, d in evs if e == "run_failed"] == ["provider_auth"]


async def test_a_failed_run_says_so_once_in_the_log(
    caplog: pytest.LogCaptureFixture,
) -> None:
    agent = Agent(name="bot", model=_Flaky([_gateway_down(), _gateway_down()]))
    retry = RetryPolicy(max_attempts=2, backoff_base=0.0)
    app = _app(agent, store=ChatStore.in_memory(), retry=retry)
    with caplog.at_level(logging.INFO, logger="lovia"):
        async with _client(app) as ac:
            evs = await _stream(
                ac, "/api/chat/stream", json={"message": "hello", "session_id": "s1"}
            )
            await _wait_run(ac, "s1", gone=True)
    assert "run_failed" in [e for e, _ in evs]
    said = [r for r in caplog.records if "upstream gateway" in r.getMessage()]
    assert any("run.retry" in r.getMessage() for r in said)  # quietly, at INFO
    # The failure said once, by the run's own end — not by the supervisor too.
    (loud,) = [r for r in said if r.levelno >= logging.WARNING]
    assert "run.interrupted" in loud.getMessage()


async def test_a_reopened_chat_says_why_its_last_run_failed() -> None:
    store = ChatStore.in_memory()
    agent = Agent(name="bot", model=_Flaky([_bad_key(), text("hi there")]))
    app = _app(agent, store=store, retry=RetryPolicy(max_attempts=1))
    async with _client(app) as ac:
        await _fail(ac)
        detail = (await ac.get("/api/sessions/s1")).json()
        # Nothing to resume or reconnect to: only the error.
        assert detail["active_run_id"] is None and detail["waiting"] is None
        assert detail["last_error"]["code"] == "provider_auth"
        assert "Incorrect API key" in detail["last_error"]["message"]
        assert "check the key" in detail["last_error"]["message"]
        assert [e["role"] for e in detail["entries"]] == ["user"]
        history = (await ac.get("/api/runs/history?session_id=s1")).json()
        # The run record tells it in the same shape.
        assert history[0]["status"] == "failed"
        assert history[0]["error"] == detail["last_error"]
        assert "error_code" not in history[0]

        # A run since then: the failure is no longer the chat's last word.
        evs = await _stream(
            ac, "/api/chat/stream", json={"message": "again", "session_id": "s1"}
        )
        await _wait_run(ac, "s1", gone=True)
        assert [e for e, _ in evs][-1] == "run_completed"
        detail = (await ac.get("/api/sessions/s1")).json()
        assert detail["last_error"] is None


async def test_a_refused_image_is_known_again_from_the_stored_error() -> None:
    """The page tells lovia's image hint by its first sentence (run-errors.js
    IMAGES_REFUSED) to say it in the reader's language: live in the frame's
    ``hint``, and afterwards in the record's text, where the hint is folded
    into the message."""
    source = (
        Path(lovia.web.__file__).parent / "static/js/chat/run-errors.js"
    ).read_text("utf-8")
    found = re.search(r"const IMAGES_REFUSED = /(.+)/;", source)
    assert found is not None
    images_refused = re.compile(found.group(1))

    refused = ProviderError("HTTP 400: invalid content", hint=_IMAGES_HINT)
    refused.status_code, refused.retryable = 400, False
    store = ChatStore.in_memory()
    agent = Agent(name="bot", model=_Flaky([refused]))
    app = _app(agent, store=store, retry=RetryPolicy(max_attempts=1))
    async with _client(app) as ac:
        evs = await _stream(
            ac, "/api/chat/stream", json={"message": "look", "session_id": "s1"}
        )
        await _wait_run(ac, "s1", gone=True)
        (frame,) = [d for e, d in evs if e == "run_failed"]
        last = (await ac.get("/api/sessions/s1")).json()["last_error"]
    assert images_refused.search(frame["hint"])
    assert last["code"] == "provider_error"
    assert images_refused.search(last["message"])
    # Not any mention of the sentence: a provider quoting it is not the hint.
    assert not images_refused.search("HTTP 400: 'This request carried images' no")


async def test_a_rewind_past_the_failed_run_takes_its_error() -> None:
    store = ChatStore.in_memory()
    agent = Agent(name="bot", model=_Flaky([_bad_key()]))
    app = _app(agent, store=store, retry=RetryPolicy(max_attempts=1))
    async with _client(app) as ac:
        await _fail(ac)
        res = await ac.post("/api/sessions/s1/rewind", json={"user_turn": 0})
        assert res.status_code == 200 and res.json()["entries"] == []
        # The record stays (run history), the notice does not.
        assert (await ac.get("/api/sessions/s1")).json()["last_error"] is None
        history = (await ac.get("/api/runs/history?session_id=s1")).json()
        assert history[0]["status"] == "failed"
