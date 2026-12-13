"""``ExtensionContext.events()``: ``/api/events`` of a listening ``lovia web``,
followed across drops until the client closes."""

from __future__ import annotations

import asyncio
import contextlib
import socket
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

pytest.importorskip("fastapi")
uvicorn = pytest.importorskip("uvicorn")

from lovia.testing import ScriptedProvider, text  # noqa: E402
from lovia.web import default_app  # noqa: E402
from lovia.web.api.deps import RouterDeps  # noqa: E402
from lovia.web.config import models as models_module  # noqa: E402
from lovia.web.extensions import ExtensionContext  # noqa: E402


class _Server(uvicorn.Server):  # type: ignore[misc, name-defined]
    @contextlib.contextmanager
    def capture_signals(self) -> Iterator[None]:  # the test runner's stay
        yield


@pytest.fixture
async def served(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    write_config: Callable[..., Path],
) -> AsyncIterator[tuple[ExtensionContext, RouterDeps]]:
    """An extension's context on a listening server, and the server's deps."""
    from sse_starlette.sse import AppStatus

    home, workspace = tmp_path / "home", tmp_path / "workspace"
    workspace.mkdir()
    write_config(home=home)
    monkeypatch.chdir(workspace)
    turns: list[Any] = [text("hello"), text("A title")]
    monkeypatch.setattr(
        models_module, "provider_from_string", lambda *a, **k: ScriptedProvider(turns)
    )
    app = default_app(home=home, workspace=workspace)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = int(sock.getsockname()[1])
    server = _Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    )
    task = asyncio.create_task(server.serve())
    api = httpx.AsyncClient(
        base_url=f"http://127.0.0.1:{port}",
        timeout=httpx.Timeout(30.0, read=None),
        trust_env=False,
    )
    for _ in range(250):
        if server.started:
            break
        await asyncio.sleep(0.02)
    assert server.started, "the server did not start"
    yield ExtensionContext(data=tmp_path / "data", api=api), app.state.deps
    await api.aclose()
    AppStatus.should_exit = True  # what uvicorn's signal handler does
    server.should_exit = True
    try:
        await asyncio.wait_for(task, 30)
    finally:
        AppStatus.should_exit = False


async def _until(check: Callable[[], bool]) -> None:
    for _ in range(500):
        if check():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("timed out")


async def test_events_reconnect_after_a_drop_and_end_with_the_client(
    served: tuple[ExtensionContext, RouterDeps],
) -> None:
    ctx, deps = served
    events = ctx.events(retry=0.05)
    assert await anext(events) == ("connected", {})
    await _until(lambda: bool(deps.bus._subs))

    res = await ctx.api.post("/api/chat", json={"message": "hi"})
    assert res.status_code == 200, res.text
    session_id = res.json()["session_id"]
    seen: list[str] = []
    async for name, data in events:
        assert isinstance(data, dict)
        seen.append(name)
        if name == "run_finished":
            assert data["session_id"] == session_id
            break
    assert seen[:2] == ["session_created", "run_started"]

    # The server lets a reader that fell behind go: it comes back.
    for sub in list(deps.bus._subs):
        deps.bus._drop(sub)
    assert await anext(events) == ("disconnected", {})
    assert await anext(events) == ("connected", {})

    # A server that stops closes the client: the events end, mid-stream.
    async def rest() -> list[str]:
        return [name async for name, _ in events]

    reading = asyncio.create_task(rest())
    await asyncio.sleep(0.1)
    await ctx.api.aclose()
    assert await asyncio.wait_for(reading, 5) == ["disconnected"]


async def test_a_refused_connection_is_tried_again(
    tmp_path: Path, unused_tcp_port: int
) -> None:
    away = ExtensionContext(
        data=tmp_path,
        api=httpx.AsyncClient(base_url=f"http://127.0.0.1:{unused_tcp_port}"),
    )
    events = away.events(retry=0.05)
    waiting = asyncio.ensure_future(anext(events))
    await asyncio.sleep(0.3)  # several refusals, none raised
    assert not waiting.done()
    await away.api.aclose()
    with pytest.raises(StopAsyncIteration):
        await asyncio.wait_for(waiting, 5)


async def test_breaking_out_closes_the_stream(
    served: tuple[ExtensionContext, RouterDeps],
) -> None:
    ctx, deps = served
    async for name, _ in ctx.events():
        assert name == "connected"
        await _until(lambda: bool(deps.bus._subs))
        break
    await _until(lambda: not deps.bus._subs)
