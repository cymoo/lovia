"""The MCP servers a chat can use: those of Settings → MCP, and its project's.

Each server is opened the same way (docs/design/coding-features.md §6):

- its ``name`` prefixes its tools (``github__create_issue``), and heads its
  own ``instructions`` in the prompt (core
  :func:`~lovia.plugins.mcp.server_instructions`);
- no retries — after a lost connection the server may already have done
  what was asked, and replaying the call inside one approved tool call
  could do it twice, past any approval;
- every tool asks first, with "always allow" for that tool in the chat —
  unless the workspace runs any shell command unasked ("full access"): a
  shell free to ``curl`` or ``gh`` reaches the same outside systems, so a
  prompt there would protect nothing (:func:`_permission`);
- a chat keeps its own connections between its runs (below); never another
  chat's, as a server's state — a browser's pages and logins — is the chat's;
- with ``defer``, its tools wait behind ``search_mcp_tools`` /
  ``call_mcp_tool`` (core :func:`~lovia.plugins.mcp.deferred_tools`), only
  their names in the prompt — asked and granted as themselves;
- a tool whose full name an earlier server's already has is left out;
- a Settings server's ``${VAR}`` references are filled in as it connects
  (a project's were when its file was read): one naming a variable that is
  not set does not connect, and says which.

Unlike the core :class:`~lovia.plugins.mcp.MCP` plugin, a server that cannot
be reached within :data:`CONNECT_TIMEOUT` does not fail the run: the run goes
on without its tools, the chat says which server it was (an
``mcp_unavailable`` frame), the model is told, and Settings shows it as that
server's last connection. A run's servers open at the same time; what they
give the run is put together in the order they are configured in.

**Kept connections** (:class:`MCPBook`, with ``idle``). A run leaves its
connections open for the chat's next run, which asks each for its tools
again: an answer means the connection is used as it is, anything else that
it is closed and opened anew — never a call sent again. A kept connection
closes when the chat's next run no longer has the server as it was connected
(edited, removed, turned off), :data:`IDLE_CLOSE` seconds after the chat's
last run, when the chat is deleted, and when the app shuts down. A
background task's run keeps none: its work is one run, and a finished task
would only hold the processes. Nor does a run outside a chat, or one on a
book without ``idle`` — those close theirs as they end.
"""

from __future__ import annotations

import asyncio
import logging
import re
import sys
import time
from collections.abc import AsyncIterator, Callable, Iterable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from typing import Any
from urllib.parse import urlsplit

from ..approvals import Verdict
from ..exceptions import UserError
from ..http_config import proxy_note, resolve_trust_env, tls_note
from ..plugins.base import PluginInstance
from ..plugins.mcp import (
    ElicitationHandler,
    MCPConnection,
    MCPServer,
    MCPServerStdio,
    MCPServerStreamableHTTP,
    deferred_tools,
    server_instructions,
)
from ..run_context import RunContext
from ..tools import Tool
from .config.mcp import fill_server
from .config.schema import MCPServerConfig
from .project_mcp import ProjectMCP
from .run_deps import chat_project, is_task_run
from .workspaces import WorkspaceRef

__all__ = [
    "CONNECT_TIMEOUT",
    "IDLE_CLOSE",
    "MCPBook",
    "MCPStatus",
    "SettingsMCP",
    "probe",
]

log = logging.getLogger("lovia.web.mcp")

# How long one server may take to start and list its tools. Generous for an
# ``npx`` server's first download; a dead host fails long before it.
CONNECT_TIMEOUT = 30.0

# How long after a chat's last run its connections stay open.
IDLE_CLOSE = 600.0


@dataclass(frozen=True)
class MCPStatus:
    """How the last connection to a server went — from a run or a test."""

    ok: bool
    at: float
    tools: tuple[str, ...] = ()
    error: str | None = None


# What a run reports when it started without some servers: (name, why).
Unavailable = Callable[[RunContext[Any], list[tuple[str, str]]], None]

_Kept = dict[str, tuple[MCPServerConfig, MCPConnection]]


@dataclass
class MCPBook:
    """The last connection to each server, as Settings shows it — kept for
    the life of the process, not saved — and where a run reports servers it
    had to start without.

    A status counts for the server only as it was then: a run still on the
    agents built before an edit may report after it, and an edited server
    must not show how its old command fared. Switching it on or off is no
    such change.

    With ``idle`` it also holds each chat's connections between its runs,
    for that many seconds after the last one (the module docstring has the
    rules) — for an owner that calls :meth:`close` as the app shuts down."""

    unavailable: Unavailable | None = None
    idle: float | None = None
    # Who answers when a server asks the user in the middle of a call
    # (:mod:`lovia.web.elicitations`); None: servers are told nobody can.
    elicitation: ElicitationHandler | None = None
    _status: dict[str, tuple[MCPServerConfig, MCPStatus]] = field(default_factory=dict)
    # chat -> server name -> (the server as it was connected, its connection)
    _kept: dict[str, _Kept] = field(default_factory=dict)
    _timers: dict[str, asyncio.TimerHandle] = field(default_factory=dict)
    _closing: set[asyncio.Task[None]] = field(default_factory=set)

    def record(self, cfg: MCPServerConfig, status: MCPStatus) -> None:
        self._status[cfg.name] = (_as_connected(cfg), status)

    def get(self, cfg: MCPServerConfig) -> MCPStatus | None:
        seen = self._status.get(cfg.name)
        return seen[1] if seen is not None and seen[0] == _as_connected(cfg) else None

    async def close(self, chat: str | None = None) -> None:
        """Close the connections kept for ``chat`` — for every chat, without."""
        for key in [chat] if chat is not None else list(self._kept):
            if (timer := self._timers.pop(key, None)) is not None:
                timer.cancel()
            await _close(conn for _, conn in self._kept.pop(key, {}).values())

    def _resume(self, chat: str) -> _Kept:
        """``chat``'s connections, for a run of it that starts."""
        if (timer := self._timers.pop(chat, None)) is not None:
            timer.cancel()
        return self._kept.setdefault(chat, {})

    def _rest(self, chat: str) -> None:
        """A run of ``chat`` ended: its connections close if none follows."""
        if not self._kept.get(chat):
            self._kept.pop(chat, None)
            return
        assert self.idle is not None

        def close() -> None:
            task = asyncio.ensure_future(self.close(chat))
            self._closing.add(task)  # held: the loop keeps only a weak one
            task.add_done_callback(self._closing.discard)

        loop = asyncio.get_running_loop()
        self._timers[chat] = loop.call_later(self.idle, close)


async def _close(conns: Iterable[MCPConnection]) -> None:
    for conn in conns:
        try:
            await conn.close()
        except Exception:  # noqa: BLE001 — best-effort teardown
            log.debug("closing MCP server %s failed", conn.prefix, exc_info=True)


def _as_connected(cfg: MCPServerConfig) -> MCPServerConfig:
    """``cfg`` without what doesn't change how it connects."""
    return cfg.model_copy(update={"enabled": True, "defer": False})


def server_for(
    cfg: MCPServerConfig, elicitation: ElicitationHandler | None = None
) -> MCPServer:
    """The core server for one entry, opened the way every one is."""
    if cfg.command is not None:
        return MCPServerStdio(
            name=cfg.name,
            command=cfg.command,
            args=list(cfg.args),
            env=dict(cfg.env) or None,
            cwd=cfg.cwd,
            retries=0,
            permission="ask",
            elicitation=elicitation,
        )
    assert cfg.url is not None  # one of the two, by validation
    return MCPServerStreamableHTTP(
        name=cfg.name,
        url=cfg.url,
        headers=dict(cfg.headers) or None,
        trust_env=cfg.trust_env,
        retries=0,
        permission="ask",
        elicitation=elicitation,
    )


@asynccontextmanager
async def deadline(seconds: float) -> AsyncIterator[None]:
    """``asyncio.timeout`` where there is one; before 3.11 a timer that
    cancels the body and raises the built-in ``TimeoutError``, which
    ``wait_for`` does not raise there."""
    if sys.version_info >= (3, 11):
        async with asyncio.timeout(seconds):
            yield
        return
    task = asyncio.current_task()
    assert task is not None
    fired = False

    def fire() -> None:
        nonlocal fired
        fired = True
        task.cancel()

    handle = asyncio.get_running_loop().call_later(seconds, fire)
    try:
        yield
    except asyncio.CancelledError:
        if fired:
            raise TimeoutError from None
        raise
    finally:
        handle.cancel()


async def connect(
    cfg: MCPServerConfig,
    timeout: float = CONNECT_TIMEOUT,
    elicitation: ElicitationHandler | None = None,
    *,
    fill: bool = False,
) -> MCPConnection:
    """Open ``cfg`` and list its tools, within ``timeout`` seconds; ``fill``:
    its variables filled in first (a Settings server's)."""
    if fill:
        try:
            cfg = fill_server(cfg)
        except ValueError as exc:
            raise UserError(f"{exc} in the environment lovia web started in") from None
    async with deadline(timeout):
        return await server_for(cfg, elicitation).open()


def describe(
    exc: BaseException,
    timeout: float = CONNECT_TIMEOUT,
    cfg: MCPServerConfig | None = None,
) -> str:
    """Why ``cfg`` could not be opened, in a line fit for a person."""
    # The SDK's transports fail inside task groups: the first real cause.
    while (inner := getattr(exc, "exceptions", None)) and isinstance(inner, tuple):
        exc = inner[0]
    if isinstance(exc, UserError):
        return str(exc)
    if cfg is not None and cfg.url and (diverted := _diverted(exc, cfg.url)):
        return diverted
    line = _cause(exc, timeout, cfg)
    if tls := tls_note(exc):
        line = f"{line.rstrip('.')}. {tls}"
    # A proxy in the way, or one skipped, shows only as a timeout or an HTTP
    # error the SDK words its own way: say which, when one applies.
    if cfg is not None and cfg.url:
        # Named as the forms show it (MCP servers, Web search), not as the
        # JSON key: the search form has no JSON.
        note = proxy_note(
            cfg.url,
            resolve_trust_env(cfg.trust_env),
            switch="the System proxy setting",
        )
        if note:
            line = f"{line.rstrip('.')}. {note}"
    return line


# mcp 2.x's words for a redirect it left unfollowed (1.x follows them).
_UNFOLLOWED = re.compile(r"Redirect to (\S+) not followed")


def _diverted(exc: BaseException, url: str) -> str | None:
    """What it likely means that the endpoint redirected to another host: a
    filtering proxy or gateway sending the request to its own warning or
    block page — or, less often, a server that moved. The SDK's own advice
    (try https, fix the server's proxy headers) is for a misconfigured
    server, and misleads here."""
    if not (match := _UNFOLLOWED.search(str(exc))):
        return None
    there, here = urlsplit(match.group(1)).hostname, urlsplit(url).hostname
    if not there or there == here:
        return None
    return (
        f"The request to {here} was redirected to {there}, and not followed. "
        "Most likely a proxy or gateway that filters sites answered with its "
        f"own page: this network blocks {here}, or asks before letting it "
        "through, and its administrator can allow it. If the service has "
        "moved instead, use its new address."
    )


def _cause(exc: BaseException, timeout: float, cfg: MCPServerConfig | None) -> str:
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        return f"no answer within {timeout:g} s"
    if isinstance(exc, FileNotFoundError):
        if exc.filename:
            return f"command not found: {exc.filename}"
        # Unnamed (how the process is spawned decides): say what was
        # started, not which file was missing.
        if cfg is not None and cfg.command:
            return f"could not start {cfg.command}: {exc.strerror or exc}"
    text = str(exc).strip()
    line = f"{type(exc).__name__}: {text}" if text else type(exc).__name__
    return line if len(line) <= 300 else line[:299] + "…"


# What the strictest providers take as a tool name (OpenAI: ^[a-zA-Z0-9_-]{1,64}$).
_TOOL_NAME = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _usable(conn: MCPConnection, taken: dict[str, str] | None = None) -> list[Tool]:
    """The connection's tools a model request can carry. One name over the
    limit (a long server name before a long tool name) would make the
    provider refuse every request of the run — such a tool is left out.

    So is one whose full name a server before it in ``taken`` (full name ->
    server) already has: unique server names still meet, as ``a`` +
    ``b__c`` and ``a__b`` + ``c`` do. Adds this server's names to it."""
    tools = []
    for t in conn.tools():
        if not _TOOL_NAME.match(t.name):
            log.warning("MCP tool %r left out: not a valid tool name", t.name)
        elif taken is not None and t.name in taken:
            log.warning(
                "MCP tool %r of %s left out: server %s has one of that name",
                t.name,
                conn.prefix,
                taken[t.name],
            )
        else:
            tools.append(t)
            if taken is not None:
                taken[t.name] = conn.prefix or ""
    return tools


def _permission(name: str) -> Callable[[dict[str, Any], RunContext[Any]], Verdict]:
    """``name``'s verdict, judged per call against the run's workspace."""
    scope = (f"mcp:{name}",)

    def decide(_args: dict[str, Any], ctx: RunContext[Any]) -> Verdict:
        ws = ctx.workspace
        if ws is not None and ws.policy.shell_default == "allow":
            return Verdict("allow")
        return Verdict("ask", scopes=scope)

    return decide


def _raw_names(conn: MCPConnection, tools: Sequence[Tool]) -> tuple[str, ...]:
    prefix = f"{conn.prefix}__" if conn.prefix else ""
    return tuple(t.name.removeprefix(prefix) for t in tools)


async def probe(
    cfg: MCPServerConfig, timeout: float = CONNECT_TIMEOUT, *, fill: bool = False
) -> MCPStatus:
    """Connect, list the tools, close: Settings' test button. ``fill`` as
    :func:`connect`'s."""
    try:
        conn = await connect(cfg, timeout, fill=fill)
    except Exception as exc:  # noqa: BLE001 — every failure is the answer
        return MCPStatus(ok=False, at=time.time(), error=describe(exc, timeout, cfg))
    try:
        return MCPStatus(ok=True, at=time.time(), tools=_raw_names(conn, _usable(conn)))
    finally:
        await conn.close()


class SettingsMCP:
    """The plugin: the servers of Settings → MCP — ``servers`` is all of
    them, each run takes those that are on — and, with ``project``, what the
    chat's project changes: global servers it has on or off for itself, and
    the ones its ``.mcp.json`` names that were turned on there
    (:mod:`lovia.web.project_mcp`)."""

    name = "mcp"

    def __init__(
        self,
        servers: Sequence[MCPServerConfig],
        book: MCPBook,
        *,
        project: ProjectMCP | None = None,
        timeout: float = CONNECT_TIMEOUT,
    ) -> None:
        self.servers = tuple(servers)
        self.book = book
        self.project = project
        self.timeout = timeout

    def servers_for(self, ctx: RunContext[Any]) -> Sequence[MCPServerConfig]:
        """This run's servers: the global ones that are on — by their own
        switch, or as the chat's project has them — behind the project's
        own, which also stand in for a global one of their name. Read when
        the run starts, so a server turned on a moment ago is there."""
        mine, on = self._split(ctx)
        return [*mine, *on]

    def _split(
        self, ctx: RunContext[Any]
    ) -> tuple[list[MCPServerConfig], list[MCPServerConfig]]:
        """:meth:`servers_for` in two: the project's own, variables filled
        in, and the global ones, as written."""
        key = chat_project(ctx) if self.project is not None else None
        if key is None:
            return [], [s for s in self.servers if s.enabled]
        assert self.project is not None
        here = self.project.overrides(key)
        on = [s for s in self.servers if here.get(s.name, s.enabled)]
        # A project on another machine: where its commands would run is
        # undecided, so its file is not read.
        if WorkspaceRef.parse(key).remote:
            return [], on
        mine = self.project.approved(key)
        named = {s.name for s in mine}
        return mine, [s for s in on if s.name not in named]

    async def _connection(
        self,
        cfg: MCPServerConfig,
        kept: _Kept | None,
        elicitation: ElicitationHandler | None,
        fill: bool,
    ) -> MCPConnection:
        """``cfg``'s connection: the one in ``kept`` if it still answers,
        else a new one, which goes there. ``fill`` as :func:`connect`'s."""
        if kept is not None and (seen := kept.get(cfg.name)) is not None:
            conn = seen[1]
            try:
                async with deadline(self.timeout):
                    await conn.refresh()
                return conn
            except Exception:  # noqa: BLE001 — gone, whatever it says: reopened
                log.info("MCP server %s: kept connection lost, reopening", cfg.name)
                del kept[cfg.name]
                await _close([conn])
        # The System proxy as it is now; a kept connection stays on its own.
        conn = await connect(cfg, self.timeout, elicitation, fill=fill)
        if kept is not None:
            kept[cfg.name] = (_as_connected(cfg), conn)
        return conn

    async def setup(self, ctx: RunContext[Any]) -> PluginInstance:
        tools: list[Tool] = []
        deferred: list[tuple[str | None, list[Tool]]] = []
        taken: dict[str, str] = {}  # full tool name -> its server
        failed: list[str] = []  # the servers' names
        book = self.book
        own, on = self._split(ctx)
        servers = [*own, *on]
        # The chat whose connections these are; None for a run that closes
        # its own as it ends.
        chat = ctx.session_id if book.idle is not None and not is_task_run() else None
        kept = book._resume(chat) if chat is not None else None
        mine: list[MCPConnection] = []  # this run's own, when none are kept
        # A background task has nobody watching it to answer: its servers are
        # told so as they connect, and fall back by themselves.
        asks = None if is_task_run() else book.elicitation

        async def aclose() -> None:
            if chat is not None:
                book._rest(chat)
            else:
                await _close(reversed(mine))

        async def reach(cfg: MCPServerConfig, fill: bool) -> MCPConnection | None:
            try:
                conn = await self._connection(cfg, kept, asks, fill)
            except Exception as exc:  # noqa: BLE001 — skipped, and said so
                why = describe(exc, self.timeout, cfg)
                log.warning("MCP server %s unavailable: %s", cfg.name, why)
                book.record(cfg, MCPStatus(ok=False, at=time.time(), error=why))
                # Said now, not after the rest: one that hangs costs the
                # whole timeout, and the chat should know meanwhile.
                if book.unavailable is not None:
                    book.unavailable(ctx, [(cfg.name, why)])
                return None
            if kept is None:
                mine.append(conn)
            return conn

        try:
            if kept:
                # Kept for a server this run doesn't have, or has otherwise.
                now = {s.name: _as_connected(s) for s in servers}
                gone = [n for n, (was, _) in kept.items() if now.get(n) != was]
                await _close([kept.pop(n)[1] for n in gone])
            # At once — and put together in the servers' own order, so which
            # of two tools of one name stays is not who connected first.
            conns = await asyncio.gather(
                *(reach(s, False) for s in own), *(reach(s, True) for s in on)
            )
            told = server_instructions(c for c in conns if c is not None)
            for cfg, conn in zip(servers, conns):
                if conn is None:
                    failed.append(cfg.name)
                    continue
                usable = _usable(conn, taken)
                mounted = [replace(t, permission=_permission(t.name)) for t in usable]
                if cfg.defer:
                    deferred.append((conn.prefix, mounted))
                else:
                    tools.extend(mounted)
                book.record(
                    cfg,
                    MCPStatus(ok=True, at=time.time(), tools=_raw_names(conn, usable)),
                )
            # Inside the try: it may raise, and what opened must still close.
            pair, listed = deferred_tools(deferred)
        except BaseException:
            # Cancelled (a stop) while opening: what opened must not leak.
            await aclose()
            raise
        missing = None
        if failed:
            # Names only: why it failed can be the server's own words, and
            # those don't belong in the system prompt.
            missing = (
                f"These MCP servers could not be reached for this run, so their "
                f"tools are missing: {', '.join(failed)}. If the user asks for "
                "them, say the server did not connect."
            )
        instructions = "\n\n".join(s for s in (told, listed, missing) if s) or None
        return PluginInstance(
            tools=[*tools, *pair], instructions=instructions, aclose=aclose
        )
