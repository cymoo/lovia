"""Tests for ``lovia.web._uvicorn``: the Server every lovia server runs on."""

from __future__ import annotations

import pickle
import socket
import sys
import threading
from typing import Any

import pytest

pytest.importorskip("fastapi")
uvicorn = pytest.importorskip("uvicorn")

from fastapi import FastAPI  # noqa: E402

from lovia.web import _uvicorn  # noqa: E402


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def test_run_stops_past_a_connection_asyncio_never_let_go(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # What Windows' proactor loop leaves when a reset connection's cleanup
    # raises (python/cpython#160429): a client that never detaches, so
    # asyncio's Server.wait_closed() waits for ever.
    class Leaked:
        pass

    leaked = Leaked()  # held here: the server keeps its clients weakly

    async def leak_then_stop(self: uvicorn.Server) -> None:
        self.servers[0]._clients.add(leaked)

    monkeypatch.setattr(uvicorn.Server, "main_loop", leak_then_stop)
    monkeypatch.setitem(sys.modules, "uvloop", None)  # asyncio's loop, as on Windows
    config = uvicorn.Config(FastAPI(), port=_free_port(), log_level="warning")
    served = threading.Thread(target=_uvicorn.run, args=(config,), daemon=True)
    served.start()
    served.join(10)
    assert not served.is_alive()


def test_run_hands_the_reloader_a_server_its_workers_can_unpickle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import uvicorn.supervisors

    started: dict[str, Any] = {}

    class Reloader:
        def __init__(self, config: Any, *, target: Any, sockets: Any) -> None:
            started.update(target=target, sockets=sockets)

        def run(self) -> None:
            pass

    monkeypatch.setattr(uvicorn.supervisors, "ChangeReload", Reloader)
    config = uvicorn.Config("mod:app", reload=True, port=_free_port())
    _uvicorn.run(config)  # no startup failure: the workers start the app
    for sock in started["sockets"]:
        sock.close()
    # Spawned workers get the target pickled: the class must be importable.
    worker = pickle.loads(pickle.dumps(started["target"]))
    assert type(worker.__self__) is _uvicorn.Server


def test_run_exits_3_when_the_app_fails_to_start() -> None:
    async def broken(app: FastAPI):  # type: ignore[no-untyped-def]
        raise RuntimeError("no database")
        yield

    config = uvicorn.Config(FastAPI(lifespan=broken), port=_free_port())
    with pytest.raises(SystemExit) as exited:
        _uvicorn.run(config)
    assert exited.value.code == 3


def test_serve_refuses_reload_and_workers() -> None:
    from lovia.web import serve

    for option in ({"reload": True}, {"workers": 2}):
        with pytest.raises(TypeError, match="import string"):
            serve(FastAPI(), **option)
