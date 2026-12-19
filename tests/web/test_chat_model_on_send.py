"""A message that names a model for an existing chat runs on it, whatever the
chat's saved model is, and saves nothing: the page names the pick whose save
is still on its way, so the run can't lose to it. Only a PATCH changes the
chat's own."""

from __future__ import annotations

from typing import Any

import pytest

pytest.importorskip("fastapi")

from lovia.exceptions import ProviderError  # noqa: E402
from lovia.reliability import RetryPolicy  # noqa: E402

from .test_chat_model import Model, _runs, _send, served  # noqa: E402, F401  (served: a fixture)


def _saved(client: Any, sid: str) -> str | None:
    return client.get(f"/api/sessions/{sid}").json()["model"]


def _interrupt(client: Any, built: dict[str, list[Model]], sid: str) -> None:
    """Cut the chat's next run off with a failed model call: a message then
    continues it."""
    provider = built["fast-model"][0]
    pop = provider._pop

    def down(entries: Any) -> Any:
        err = ProviderError("upstream gone")
        err.status_code, err.retryable = 502, True
        raise err

    provider._pop = down  # type: ignore[method-assign]
    client.app.state.deps.retry = RetryPolicy(max_attempts=1)  # no backoff
    client.post("/api/chat", json={"message": "long task", "session_id": sid})
    provider._pop = pop  # type: ignore[method-assign]
    assert client.get(f"/api/sessions/{sid}").json()["waiting"]["kind"] == "message"


def test_a_message_runs_on_the_model_it_names_and_saves_none(served) -> None:  # noqa: F811
    client, _runtime, built = served
    sid = _send(client, model="fast")
    _send(client, session_id=sid, model="main")
    assert _runs(built) == {"main-model": 1, "fast-model": 1}
    _send(client, session_id=sid, model=None)  # the default, named
    assert _runs(built) == {"main-model": 2, "fast-model": 1}
    assert _saved(client, sid) == "fast"
    _send(client, session_id=sid)  # names none: the chat's own
    assert _runs(built) == {"main-model": 2, "fast-model": 2}


def test_a_stream_runs_on_the_model_it_names_and_saves_none(served) -> None:  # noqa: F811
    client, _runtime, built = served
    sid = _send(client, model="fast")
    res = client.post(
        "/api/chat/stream", json={"message": "hi", "session_id": sid, "model": "main"}
    )
    assert res.status_code == 200, res.text
    assert "event: run_completed" in res.text
    assert _runs(built) == {"main-model": 1, "fast-model": 1}
    assert _saved(client, sid) == "fast"


@pytest.mark.parametrize("path", ["/api/chat", "/api/chat/stream"])
def test_a_continued_run_goes_on_on_the_model_named(served, path: str) -> None:  # noqa: F811
    client, _runtime, built = served
    sid = _send(client, model="fast")
    _interrupt(client, built, sid)
    before = _runs(built)
    res = client.post(
        path, json={"message": "go on", "session_id": sid, "model": "main"}
    )
    assert res.status_code == 200, res.text
    assert _runs(built) == {"main-model": 1, "fast-model": before["fast-model"]}
    assert client.get(f"/api/sessions/{sid}").json()["waiting"] is None  # continued
    assert _saved(client, sid) == "fast"


def test_a_model_this_server_lacks_is_refused_for_an_existing_chat(served) -> None:  # noqa: F811
    client, _runtime, built = served
    sid = _send(client, model="fast")
    for path in ("/api/chat", "/api/chat/stream"):
        res = client.post(
            path, json={"message": "hi", "session_id": sid, "model": "nope"}
        )
        assert res.status_code == 400, res.text
        assert res.json()["detail"]["code"] == "invalid_request"
    assert _runs(built) == {"main-model": 0, "fast-model": 1}  # nothing ran
    assert _saved(client, sid) == "fast"
