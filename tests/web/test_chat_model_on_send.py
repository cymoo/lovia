"""A message that names a model for an existing chat runs on it and leaves
it the chat's own, as a PATCH would: the page sends the model its chip shows,
so a pick still on its way can't lose to the send."""

from __future__ import annotations

import pytest

pytest.importorskip("fastapi")

from .test_chat_model import _runs, _send, served  # noqa: E402, F401  (served: a fixture)


def test_a_message_naming_a_model_runs_on_it_and_keeps_it(served) -> None:  # noqa: F811
    client, _runtime, built = served
    sid = _send(client)
    _send(client, session_id=sid, model="fast")
    assert _runs(built) == {"main-model": 1, "fast-model": 1}
    assert client.get(f"/api/sessions/{sid}").json()["model"] == "fast"
    _send(client, session_id=sid)  # names none: the chat's own
    assert _runs(built) == {"main-model": 1, "fast-model": 2}
    _send(client, session_id=sid, model=None)  # back on the default
    assert _runs(built) == {"main-model": 2, "fast-model": 2}
    assert client.get(f"/api/sessions/{sid}").json()["model"] is None


def test_a_stream_naming_a_model_runs_on_it_and_keeps_it(served) -> None:  # noqa: F811
    client, _runtime, built = served
    sid = _send(client)
    res = client.post(
        "/api/chat/stream", json={"message": "hi", "session_id": sid, "model": "fast"}
    )
    assert res.status_code == 200, res.text
    assert "event: done" in res.text
    assert _runs(built) == {"main-model": 1, "fast-model": 1}
    assert client.get(f"/api/sessions/{sid}").json()["model"] == "fast"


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
    assert client.get(f"/api/sessions/{sid}").json()["model"] == "fast"
