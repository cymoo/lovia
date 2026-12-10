"""A background command that exits on its own tells its chat's model, waking
an idle chat (``ProcessWatcher`` → ``notify_chat``)."""

from __future__ import annotations

import asyncio
import re
import sys
from dataclasses import replace
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from lovia import Agent  # noqa: E402
from lovia.transcript import InputEntry  # noqa: E402
from lovia.web import create_app, processes  # noqa: E402
from lovia.web.processes import exit_notice  # noqa: E402
from lovia.web.store import ChatStore  # noqa: E402
from lovia.workspace import Workspace  # noqa: E402
from lovia.workspace.types import ProcessStatus  # noqa: E402

from ..scripted_provider import ScriptedProvider, text  # noqa: E402
from .test_processes import CHAT, _until, _world  # noqa: E402

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell")


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(processes, "_EVERY", 0.05)


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, str, str]]:
    calls: list[tuple[str, str, str, str]] = []

    async def notify_chat(deps, sid, text, *, origin, source):  # type: ignore[no-untyped-def]
        calls.append((sid, text, origin, source))

    monkeypatch.setattr(processes, "notify_chat", notify_chat)
    return calls


async def _exited(session, *pids: str) -> None:
    async def done() -> None:
        while any(
            s.status == "running"
            for s in session.background_processes()
            if s.process_id in pids
        ):
            await asyncio.sleep(0.02)

    await asyncio.wait_for(done(), timeout=10)


async def test_an_exit_is_told_once(tmp_path, sent) -> None:
    async with _world(tmp_path) as w:
        pid = await w.spawn("sleep 0.2; exit 3")
        w.deps.processes.mark(CHAT, started=pid, title="Build it")
        await _until(lambda: sent)
        ((sid, body, origin, source),) = sent
        assert (sid, origin, source) == (CHAT, "process", f"process:{pid}")
        assert body == (
            f"[process {pid}: exited with code 3] Build it\n"
            "$ sleep 0.2; exit 3\n"
            f"Call read_process_output('{pid}') for its output."
        )
        await asyncio.sleep(0.3)  # several more looks
        assert len(sent) == 1


async def test_an_exit_before_the_first_look_is_told_too(tmp_path, sent) -> None:
    async with _world(tmp_path) as w:
        session = await w.session()
        pid = (await session.spawn("exit 0")).process_id
        await _exited(session, pid)
        w.deps.processes.mark(CHAT)
        await _until(lambda: sent)
        assert sent[0][1].startswith(f"[process {pid}: exited with code 0] exit 0\n")


async def test_exits_seen_together_are_one_message(tmp_path, sent) -> None:
    async with _world(tmp_path) as w:
        session = await w.session()
        a = (await session.spawn("exit 1")).process_id
        b = (await session.spawn("exit 2")).process_id
        await _exited(session, a, b)
        w.deps.processes.mark(CHAT)
        await _until(lambda: sent)
        ((_, body, _, source),) = sent
        assert source == f"process:{a},{b}"
        assert body.count("[process ") == 2 and "\n\n" in body


async def test_no_word_of_kills_stops_or_exits_already_read(tmp_path, sent) -> None:
    async with _world(tmp_path) as w:
        session = await w.session()
        by_model = await w.spawn("sleep 30")
        by_user = await w.spawn("sleep 30")
        read = (await session.spawn("exit 0")).process_id
        await _exited(session, read)
        await session.read_process_output(read)  # the model saw it end
        await session.kill_process(by_model)
        await w.deps.processes.stop(CHAT, by_user)
        w.deps.processes.mark(CHAT)
        await asyncio.sleep(0.3)
        assert sent == []


async def test_a_stopping_watcher_takes_its_notices_with_it(
    tmp_path, monkeypatch
) -> None:
    started = asyncio.Event()

    async def stuck(deps, sid, text, *, origin, source):  # type: ignore[no-untyped-def]
        started.set()
        await asyncio.Event().wait()  # a busy server, retrying

    monkeypatch.setattr(processes, "notify_chat", stuck)
    async with _world(tmp_path) as w:
        await w.spawn("exit 0")
        await asyncio.wait_for(started.wait(), timeout=10)
        (notice,) = w.deps.processes._notices
    # The watcher stopped on the way out of the world.
    assert notice.cancelled()


async def test_a_silenced_watcher_still_records_but_wakes_nobody(
    tmp_path, sent
) -> None:
    """Shutdown silences the watcher before the runs wind down: what is on
    its way is dropped, nothing new is sent, and records are still written."""
    from lovia.web.process_logs import load_records

    async with _world(tmp_path) as w:
        session = await w.session()
        await asyncio.sleep(0.05)  # the watcher under way, as at shutdown
        pending = asyncio.create_task(asyncio.Event().wait())
        w.deps.processes._notices.add(pending)
        await w.deps.processes.silence()
        assert pending.cancelled()

        pid = (await session.spawn("exit 4")).process_id
        w.deps.processes.mark(CHAT)
        await _until(lambda: load_records(w.folder))
        assert w.record(pid)[0].exit_code == 4
        assert sent == []


def test_the_chat_recognises_what_the_server_writes() -> None:
    """The chat draws an exit as a card by matching ``exit_notice``'s text
    (static/js/chat/process-notice.js): neither side can change it alone."""
    js = Path(__file__).parents[2] / "lovia/web/static/js/chat/process-notice.js"
    literal = re.search(r"const NOTICE = /(.+)/;", js.read_text()).group(1)  # type: ignore[union-attr]
    pattern = re.compile(literal)
    status = ProcessStatus(
        process_id="bg-1a2b3c",
        command="cd web\n  npm run  build\n",
        cwd=".",
        status="exited",
        exit_code=1,
        started_at=0.0,
    )
    m = pattern.match(exit_notice(status, "Build the\nfront end"))
    assert m is not None
    # Lines stay apart and as written; the title is one line.
    command = "cd web ↵ npm run  build"
    assert m.groups() == ("bg-1a2b3c", "1", "Build the front end", command)
    unknown = pattern.match(exit_notice(replace(status, exit_code=None)))
    assert unknown is not None
    assert unknown.groups()[1:3] == ("unknown", command)


async def test_an_exit_wakes_an_idle_chat(tmp_path) -> None:
    provider = ScriptedProvider([text("The build failed; reading its output.")])
    root = tmp_path / "ws"
    root.mkdir()
    agent = Agent(
        name="bot",
        model=provider,
        plugins=[Workspace.local(str(root), mode="trusted")],
    )
    deps = create_app(agent, store=ChatStore.in_memory(), titles=False).state.deps
    await deps.store.upsert(CHAT, agent="bot", title="chat")
    watcher = asyncio.create_task(deps.processes.run())
    try:
        await deps.workspaces.bind(CHAT, agent)
        session = deps.workspaces.get(CHAT)
        pid = (await session.spawn("exit 2")).process_id
        deps.processes.mark(CHAT)

        async def woken() -> bool:
            last = (await deps.store.latest_runs([CHAT])).get(CHAT)
            return last is not None and last.status == "completed"

        async def poll() -> None:
            while not await woken():
                await asyncio.sleep(0.02)

        await asyncio.wait_for(poll(), timeout=10)
        last = (await deps.store.latest_runs([CHAT]))[CHAT]
        assert last.source == f"process:{pid}"
        (entry,) = [
            e for e in await deps.session.load(CHAT) if isinstance(e, InputEntry)
        ]
        assert entry.origin == "process"
        assert f"[process {pid}: exited with code 2]" in str(entry.content)
    finally:
        watcher.cancel()
        await asyncio.gather(watcher, return_exceptions=True)
        await deps.workspaces.aclose(keep_records=False)
