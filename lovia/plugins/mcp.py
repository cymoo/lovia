"""MCP client integration.

Wraps the official ``mcp`` Python SDK so MCP tools appear as ordinary
:class:`~lovia.tools.Tool` instances on an :class:`~lovia.Agent`. The dependency
is optional: importing this module is always fine, but constructing a transport
without ``mcp`` installed raises a clear :class:`~lovia.exceptions.UserError`.

Design mirrors :mod:`lovia.workspace`: the server object is **frozen config**, and
opening it yields a separate live :class:`MCPConnection`. This keeps per-run
usage concurrency-safe by construction (each run owns its own connection) while
still allowing an explicit, kept-alive connection across many runs.

Lifecycle::

    # Per-run (default): the runtime opens a fresh connection each run and
    # closes it afterwards. Just hand the server to the ``mcp`` plugin:
    agent = Agent(..., plugins=[MCP(MCPServerStdio(command="...", args=[...]))])

    # Persistent: open once, reuse across runs, close when done:
    server = MCPServerStdio(command="...", args=[...])
    async with server.session() as conn:
        agent = Agent(..., plugins=[MCP(conn)])
        await Runner.run(agent, "...")   # reuses the live connection
        await Runner.run(agent, "...")   # reused again

Supported transports:

* :class:`MCPServerStdio` — launch a subprocess and speak MCP over stdio.
* :class:`MCPServerStreamableHTTP` — connect to a streamable-HTTP MCP endpoint.

Caveats:

* A connection that drops is not reopened, and the call it cut is not sent
  again: the server may have done the work before the answer could come back.
  The tool error says so. A per-run connection is opened afresh by the next
  run; a persistent one (``server.session()``) is the caller's to reopen.

A server may ask the user for input in the middle of a tool call (MCP
*elicitation*) once its config names who answers::

    async def ask(request: Elicitation, ctx: RunContext | None):
        return {"version": input(f"[{request.server}] {request.message} ")}

    MCPServerStdio(command="...", elicitation=ask)

Deliberate non-goals (keep the surface small): MCP prompts, resource browsing,
sampling, OAuth, heartbeats/subscriptions, and hosted MCP.
"""

from __future__ import annotations

import asyncio
import base64
import difflib
import json
import logging
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field, replace
from typing import (
    Annotated,
    Any,
    AsyncIterator,
    Awaitable,
    Callable,
    Iterable,
    Literal,
    Mapping,
    Protocol,
    Sequence,
    Union,
    cast,
)

from pydantic import Field

from ..approvals import Verdict
from ..types import JsonObject
from ..exceptions import MCPError, ToolError, UserError
from ..http_config import client_options
from ..parts import (
    ContentPart,
    ImagePart,
    TextPart,
    coerce_parts,
    project_parts,
    sniff_image_mime,
)
from ..run_context import RunContext
from ..tools.base import (
    Permission,
    Tool,
    ToolResultRenderer,
    render_tool_result,
    run_tool,
    tool,
    truncate_tool_output,
)
from ..tools.progress import _slot as _progress_slot, progress_reporter
from .base import PluginInstance

logger = logging.getLogger(__name__)

_MCP_INSTALL_HINT = "Install the optional dependency with: pip install 'lovia[mcp]'"


# --------------------------------------------------------------------------- #
# Structured result + content rendering
# --------------------------------------------------------------------------- #
@dataclass
class MCPToolResult:
    """The structured value an MCP tool's ``invoke`` returns.

    ``content`` is the raw list of MCP content blocks (text/image/audio/
    embedded-resource). ``is_error`` mirrors the MCP ``isError`` flag.

    By default the MCP tool is given :func:`render_mcp_content` as its
    ``result_renderer``, which flattens this into a safe string. Pass a custom
    ``result_renderer`` on the server to receive this object untouched and
    decide exactly what the model sees.

    One result never arrives in this shape: without a custom renderer, a
    successful result carrying an image in a format and size the providers
    accept is returned as content parts instead (see :func:`_image_parts`).
    """

    content: list[Any] = field(default_factory=list)
    is_error: bool = False

    def __str__(self) -> str:
        return render_mcp_content(self.content, is_error=self.is_error)

    def model_dump(self, mode: str = "python") -> dict[str, Any]:
        """The result as a transcript stores it (``ToolResultEntry.raw``,
        through :func:`~lovia.transcript.to_json_safe`): each block's binary
        payload — an image's or audio's ``data``, a resource's ``blob`` —
        replaced by the placeholder the model read, so a session never keeps
        the base64 of a screenshot that was not sent. The object itself, as
        hooks and a custom renderer see it, is untouched."""
        blocks: list[Any] = []
        for block in self.content:
            data = _plain(block, mode)
            if isinstance(data, dict):
                if "data" in data:
                    data["data"] = _render_block(block)
                resource = data.get("resource")
                if isinstance(resource, dict) and "blob" in resource:
                    resource["blob"] = _render_block(block)
            blocks.append(data)
        return {"content": blocks, "is_error": self.is_error}


def _plain(obj: Any, mode: str) -> Any:
    """An MCP model (or a duck-typed stand-in) as plain data."""
    dump = getattr(obj, "model_dump", None)
    if callable(dump):
        return dump(mode=mode)
    if hasattr(obj, "__dict__"):
        return {k: _plain(v, mode) for k, v in vars(obj).items()}
    return obj


def _field(obj: Any, name: str, legacy: str, default: Any = None) -> Any:
    """Read an MCP model field: ``name`` on mcp 2.x, camelCase ``legacy`` on 1.x."""
    value = getattr(obj, name, None)
    return getattr(obj, legacy, default) if value is None else value


def _idempotent(entry: Any) -> bool:
    """Whether an MCP tool says a repeat call is harmless: read-only, or
    idempotent. Both hints default to false in the spec, as ``Tool.idempotent``
    does, so a tool with no annotations is not rerun by a resume."""
    ann = getattr(entry, "annotations", None)
    if ann is None:
        return False
    return bool(
        _field(ann, "read_only_hint", "readOnlyHint")
        or _field(ann, "idempotent_hint", "idempotentHint")
    )


def _approx_bytes(b64: str | None) -> int:
    """Approximate decoded byte length of a base64 string without decoding it."""
    if not b64:
        return 0
    n = len(b64)
    padding = b64.count("=", max(0, n - 2))
    return max(0, (n * 3) // 4 - padding)


def _human_size(num: int) -> str:
    size = float(num)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{int(size)} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{num} B"


def _render_block(block: Any) -> str:
    """Render one MCP content block as a model-facing string.

    Text passes through; an embedded *text* resource is inlined; binary content
    (images, audio, blob resources) becomes a compact ``[kind: meta]``
    placeholder — never the raw base64, which would blow up the context.
    """
    btype = getattr(block, "type", None)
    if btype == "text":
        return getattr(block, "text", "") or ""
    if btype in ("image", "audio"):
        mime = _field(block, "mime_type", "mimeType") or "application/octet-stream"
        size = _human_size(_approx_bytes(getattr(block, "data", None)))
        return f"[{btype}: {mime}, {size}]"
    if btype == "resource_link":
        uri = getattr(block, "uri", "") or ""
        return f"[resource link: {uri}]"
    if btype == "resource":
        resource = getattr(block, "resource", None)
        text = getattr(resource, "text", None)
        if text is not None:
            return str(text)
        uri = getattr(resource, "uri", "") or ""
        mime = _field(resource, "mime_type", "mimeType") or "application/octet-stream"
        size = _human_size(_approx_bytes(getattr(resource, "blob", None)))
        return f"[resource: {uri}, {mime}, {size}]"
    # Unknown block type: serialise compactly, dropping bulky binary fields.
    dump = getattr(block, "model_dump", None)
    if callable(dump):
        data = {k: v for k, v in dump().items() if k not in ("data", "blob")}
        return json.dumps(data, ensure_ascii=False)
    return str(block)


def render_mcp_content(content: list[Any], *, is_error: bool = False) -> str:
    """Flatten MCP content blocks into the string the model receives."""
    text = "\n".join(_render_block(b) for b in content)
    if is_error:
        return f"[tool error] {text}" if text else "[tool error]"
    return text


# The strictest per-image limit Anthropic documents, counted on the base64
# string as providers count it (about 3.7 MB of image).
_MAX_IMAGE_BASE64 = 5 * 1024 * 1024


def _sendable_image(data: Any) -> str | None:
    """The type to send this image block's ``data`` as, or ``None`` when a
    provider would not take it.

    A server's ``data`` is checked, not trusted: a refused image costs the
    model call a retry without it. The type is what the bytes are, not the
    server's label — a provider refuses a JPEG sent as ``image/png``.
    """
    if not isinstance(data, str) or not data or len(data) > _MAX_IMAGE_BASE64:
        return None
    try:
        raw = base64.b64decode(data, validate=True)
    except ValueError:  # binascii.Error: line-wrapped, a data: URL, ...
        return None
    return sniff_image_mime(raw[:16])


def _image_parts(content: list[Any]) -> list[ContentPart] | None:
    """``content`` as content parts, if it holds an image worth sending.

    An image block in a format and size the providers accept becomes an
    :class:`~lovia.parts.ImagePart`; every other block keeps its
    :func:`render_mcp_content` text, in order. ``None`` when no image
    qualifies, so a text-only result still flows through the renderer.
    """
    parts: list[ContentPart] = []
    seen = False
    for block in content:
        if getattr(block, "type", None) == "image":
            data = getattr(block, "data", None)
            mime = _sendable_image(data)
            if mime is not None:
                parts.append(ImagePart(data=data, mime_type=mime))
                seen = True
                continue
        text = _render_block(block)
        if text:
            parts.append(TextPart(text))
    return parts if seen else None


def _default_mcp_renderer(result: Any, ctx: RunContext[Any]) -> str:
    _ = ctx
    if isinstance(result, MCPToolResult):
        return render_mcp_content(result.content, is_error=result.is_error)
    return result if isinstance(result, str) else str(result)


# --------------------------------------------------------------------------- #
# Schema normalisation
# --------------------------------------------------------------------------- #
def normalize_schema(schema: object) -> JsonObject:
    """Coerce a (possibly loose) MCP input schema into a valid object schema.

    MCP servers emit ``None``, ``{}``, or ``{"type": "object"}`` without
    ``properties``. OpenAI-style function calling expects a well-formed object
    schema, so we guarantee one without otherwise touching the semantics.
    """
    if not isinstance(schema, dict) or not schema:
        return {"type": "object", "properties": {}}
    out = cast(JsonObject, dict(schema))
    if "type" not in out:
        out["type"] = "object"
    if out.get("type") == "object" and not isinstance(out.get("properties"), dict):
        out["properties"] = {}
    return out


# --------------------------------------------------------------------------- #
# Connection error classification
# --------------------------------------------------------------------------- #
_CONNECTION_CLOSED = -32000  # mcp.types.CONNECTION_CLOSED


def _is_connection_error(exc: BaseException) -> bool:
    """True only for genuine transport/connection failures: the ones after
    which nobody knows whether the server ran the call.

    Deliberately excludes cancellation, timeouts, and protocol/application
    errors (bad params, unknown tool), where the server answered.
    """
    if isinstance(exc, (asyncio.CancelledError, asyncio.TimeoutError, TimeoutError)):
        return False
    conn_types: tuple[type[BaseException], ...] = (ConnectionError, BrokenPipeError)
    try:  # anyio ships with mcp; its stream errors signal a dead transport.
        import anyio

        conn_types = conn_types + (
            anyio.BrokenResourceError,
            anyio.ClosedResourceError,
            anyio.EndOfStream,
        )
    except Exception:  # noqa: BLE001 - anyio absent → fall back to stdlib types
        pass
    if isinstance(exc, conn_types):
        return True
    # What the SDK raises for a request still waiting when the stream ends:
    # an McpError whose code is its CONNECTION_CLOSED.
    return getattr(getattr(exc, "error", None), "code", None) == _CONNECTION_CLOSED


# --------------------------------------------------------------------------- #
# Elicitation: a server asks the user for input in the middle of a call
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Elicitation:
    """What an MCP server asks the user for, in the middle of a tool call.

    Either a form — ``schema`` is the flat JSON Schema of the fields the
    server wants — or a link to open, when ``url`` is set (``schema`` is then
    ``None``): something the user does in their browser, which the server
    hears of by itself. ``message`` is the server's own words to the user;
    ``server`` is the :attr:`MCPServer.name` it was configured under.
    """

    server: str | None
    message: str
    schema: JsonObject | None = None
    url: str | None = None


ElicitationAnswer = Union[Mapping[str, Any], Literal["decline", "cancel"]]
"""A handler's answer: a mapping accepts — the form's values, or ``{}`` for
having agreed to open the link — ``"decline"`` is the user saying no, and
``"cancel"`` is no answer at all."""

ElicitationHandler = Callable[
    [Elicitation, "RunContext[Any] | None"], Awaitable[ElicitationAnswer]
]
"""Asks the user what a server wants to know (``MCPServer(elicitation=...)``).

Called with the request and the :class:`~lovia.run_context.RunContext` of the
run whose tool call the server is in (``None`` for a
:meth:`MCPConnection.call` outside any run). It is cancelled when that call
ends first — a stop, a timeout. Raising, or returning anything but an
:data:`ElicitationAnswer`, answers ``"cancel"``."""

_URL_ELICITATION_REQUIRED = -32042  # mcp.types.URL_ELICITATION_REQUIRED


def _elicitation(server: str | None, params: Any) -> Elicitation:
    """The request as lovia hands it on, from the SDK's params or the plain
    data of a ``-32042`` error."""
    if isinstance(params, Mapping):
        read: Callable[[str], Any] = params.get
    else:

        def read(name: str) -> Any:
            return getattr(params, name, None)

    url = read("url")
    schema = None if url else (read("requested_schema") or read("requestedSchema"))
    return Elicitation(
        server=server,
        message=str(read("message") or ""),
        schema=cast(JsonObject, _plain(schema, "json")) if schema else None,
        url=str(url) if url else None,
    )


def _required_links(exc: BaseException, server: str | None) -> list[Elicitation]:
    """The links a call's error says the user must open before it can run
    (``URLElicitationRequiredError``); empty for any other error."""
    error = getattr(exc, "error", None)
    if getattr(error, "code", None) != _URL_ELICITATION_REQUIRED:
        return []
    data = getattr(error, "data", None)
    asked = data.get("elicitations") if isinstance(data, Mapping) else None
    found = [_elicitation(server, item) for item in asked or ()]
    return [request for request in found if request.url]


async def _answer(
    handler: ElicitationHandler, request: Elicitation, ctx: "RunContext[Any] | None"
) -> ElicitationAnswer:
    """``handler``'s answer to ``request``; ``"cancel"`` when it raises or
    answers with anything else, so a broken handler never accepts."""
    try:
        answer = await handler(request, ctx)
    except Exception:  # noqa: BLE001 - whatever it raised, nobody answered
        logger.warning(
            "mcp.elicitation: the handler for server %r raised; answered 'cancel'",
            request.server,
            exc_info=True,
        )
        return "cancel"
    if isinstance(answer, Mapping) or answer in ("decline", "cancel"):
        return answer
    logger.warning(
        "mcp.elicitation: the handler for server %r returned %s; answered "
        "'cancel'. Return a mapping (accept), 'decline' or 'cancel'.",
        request.server,
        type(answer).__name__,
    )
    return "cancel"


@dataclass(eq=False)
class _InFlight:
    """One tool call under way on a connection: whose run it is in, and the
    handlers answering what the server asked while it ran."""

    ctx: "RunContext[Any] | None"
    asking: "set[asyncio.Task[ElicitationAnswer]]" = field(default_factory=set)


# --------------------------------------------------------------------------- #
# Live connection
# --------------------------------------------------------------------------- #
@dataclass
class MCPConnection:
    """A live MCP session plus the lovia tools bound to it.

    Created by :meth:`MCPServer.open` / :meth:`MCPServer.session`; not usually
    constructed directly. Implements the same minimal surface the runtime needs
    from a server (``close_after_run`` + :meth:`open`), so a persistent connection
    can be passed directly to :class:`MCP`.
    """

    transport: Callable[[], Any]
    prefix: str | None = None
    include_tools: set[str] | None = None
    exclude_tools: set[str] | None = None
    permission: Permission = "allow"
    retries: int | None = None
    timeout: float | None = None
    max_output_chars: int | None = None
    result_renderer: ToolResultRenderer | None = None
    close_after_run: bool = False
    defer: bool = False
    elicitation: ElicitationHandler | None = None
    # What the server's ``initialize`` answer says about using it; ``None``
    # when it says nothing.
    instructions: str | None = field(default=None, init=False)
    _in_flight: list[_InFlight] = field(default_factory=list, repr=False)
    _session: Any = field(default=None, repr=False)
    # The task the transport was entered in, and the event that lets it leave.
    _holder: "asyncio.Task[None] | None" = field(default=None, repr=False)
    _release: asyncio.Event | None = field(default=None, repr=False)
    _tools: list[Tool] | None = field(default=None, repr=False)

    # -- MCPServerLike adapter: a live connection "opens" to itself ---------- #
    async def open(self) -> "MCPConnection":
        return self

    async def __aenter__(self) -> "MCPConnection":
        return self

    async def __aexit__(self, *_: Any) -> None:
        await self.close()

    # -- tools --------------------------------------------------------------- #
    def tools(self) -> list[Tool]:
        if self._tools is None:
            raise MCPError(
                "MCP connection has no tools loaded.",
                hint="Open the connection before requesting its tools.",
            )
        return list(self._tools)

    async def call(self, name: str, args: dict[str, Any]) -> MCPToolResult:
        """Call the server's tool ``name`` (its own name, unprefixed) directly,
        outside any run — for code that wraps one tool in its own."""
        return await self._call(name, args)

    async def refresh(self) -> None:
        """List the server's tools again, for a connection kept across runs:
        :meth:`tools` then gives what the server has now. Raises when the
        server no longer answers — close the connection and open another."""
        self._tools = None
        await self._load_tools()

    # -- lifecycle ----------------------------------------------------------- #
    async def close(self) -> None:
        """Close the connection; safe from any task, and every caller waits
        for the same teardown."""
        self._session = None
        holder, release = self._holder, self._release
        if holder is None or release is None:
            return
        release.set()
        # Not ``await holder``: a cancel of this task must not cut the
        # transport's exit short, and the holder's own end (a server gone
        # mid-connection) is not this task's cancellation.
        await asyncio.wait([holder])
        if not holder.cancelled() and (exc := holder.exception()) is not None:
            raise exc

    async def _open_session(self) -> None:
        try:
            from mcp import ClientSession
        except ImportError as exc:  # pragma: no cover - import guard
            raise UserError(
                "MCP support requires the optional 'mcp' package.",
                hint=_MCP_INSTALL_HINT,
            ) from exc
        opened: asyncio.Future[tuple[Any, Any]] = (
            asyncio.get_running_loop().create_future()
        )
        release = asyncio.Event()

        # The SDK's task scopes must be left by the task that entered them,
        # or anyio cancels that task: a task of their own enters and leaves
        # them, so the connection can be closed from any task (a run's
        # teardown, a timeout's, a finalizer's).
        async def hold() -> None:
            stack = AsyncExitStack()
            try:
                transport = await stack.enter_async_context(self.transport())
                read, write = transport[0], transport[1]
                # The callback is what declares the capability: without a
                # handler the server is told nobody can be asked.
                asks: dict[str, Any] = (
                    {"elicitation_callback": self._on_elicitation}
                    if self.elicitation is not None
                    else {}
                )
                session = await stack.enter_async_context(
                    ClientSession(read, write, **asks)
                )
                info = await session.initialize()
            except BaseException:
                # Unwound without the error, which then reaches the opener
                # as raised rather than grouped by the SDK's task groups.
                await stack.aclose()
                raise
            try:
                opened.set_result((session, info))
                await release.wait()
            finally:
                await stack.aclose()

        def failed_opening(task: "asyncio.Task[None]") -> None:
            if opened.done():
                return
            if task.cancelled():
                opened.cancel()
            else:
                opened.set_exception(
                    task.exception() or MCPError("MCP connection ended while opening.")
                )

        holder = asyncio.create_task(hold(), name=f"mcp:{self.prefix or 'server'}")
        holder.add_done_callback(failed_opening)
        try:
            session, info = await asyncio.shield(opened)
        except BaseException:
            opened.cancel()
            holder.cancel()
            await asyncio.wait([holder])
            if not holder.cancelled():
                holder.exception()  # retrieved: the opener's own error propagates
            raise
        self._session, self._holder, self._release = session, holder, release
        self.instructions = (getattr(info, "instructions", None) or "").strip() or None

    def _require_session(self) -> Any:
        if self._session is None:
            raise MCPError(
                "MCP connection is closed.",
                hint="Open it per run, or keep it alive with 'async with server.session()'.",
            )
        return self._session

    # -- listing ------------------------------------------------------------- #
    async def _list_all_tools(self) -> list[Any]:
        from mcp.types import PaginatedRequestParams

        session = self._require_session()
        out: list[Any] = []
        # `params=` is the one pagination spelling both SDK majors accept.
        params: PaginatedRequestParams | None = None
        while True:
            result = await session.list_tools(params=params)
            out.extend(result.tools)
            cursor = _field(result, "next_cursor", "nextCursor")
            if not cursor:
                break
            params = PaginatedRequestParams(cursor=cursor)
        return out

    def _keep(self, name: str) -> bool:
        if self.include_tools is not None and name not in self.include_tools:
            return False
        if self.exclude_tools is not None and name in self.exclude_tools:
            return False
        return True

    async def _load_tools(self) -> None:
        if self._tools is not None:
            return
        renderer = self.result_renderer or _default_mcp_renderer
        tools: list[Tool] = []
        for entry in await self._list_all_tools():
            raw_name = entry.name
            if not self._keep(raw_name):
                continue
            display = f"{self.prefix}__{raw_name}" if self.prefix else raw_name
            tools.append(
                Tool(
                    name=display,
                    description=getattr(entry, "description", None) or "",
                    parameters=normalize_schema(
                        _field(entry, "input_schema", "inputSchema")
                    ),
                    invoke=self._make_invoke(raw_name),
                    permission=self.permission,
                    retries=self.retries,
                    timeout=self.timeout,
                    max_output_chars=self.max_output_chars,
                    result_renderer=renderer,
                    idempotent=_idempotent(entry),
                )
            )
        # The tool list is part of the cached prompt prefix: a server that
        # lists in another order next run must not change it.
        self._tools = sorted(tools, key=lambda t: t.name)

    # -- invocation ---------------------------------------------------------- #
    def _make_invoke(
        self, tool_name: str
    ) -> Callable[[dict[str, Any], RunContext[Any]], Any]:
        async def invoke(
            args: dict[str, Any], ctx: RunContext[Any]
        ) -> MCPToolResult | list[ContentPart]:
            result = await self._call(tool_name, args, ctx)
            # Parts bypass renderers, so a custom one keeps the raw result:
            # it was promised the last word on what the model sees.
            if self.result_renderer is None and not result.is_error:
                return _image_parts(result.content) or result
            return result

        return invoke

    async def _invoke_once(
        self, tool_name: str, args: dict[str, Any], ctx: RunContext[Any] | None
    ) -> MCPToolResult:
        session = self._require_session()
        # What the server asks while this call runs is asked for its run.
        flight = _InFlight(ctx)
        self._in_flight.append(flight)
        try:
            # Only in a run's tool call is anyone listening: elsewhere the
            # server is not asked for progress at all. Bound here, in the
            # call's own context — the SDK runs the callback from its receive
            # loop.
            if _progress_slot.get() is None:
                result = await session.call_tool(tool_name, args)
            else:
                report = progress_reporter()

                async def on_progress(
                    progress: float, total: float | None, message: str | None
                ) -> None:
                    report(message or "", progress, total)

                result = await session.call_tool(
                    tool_name, args, progress_callback=on_progress
                )
        finally:
            self._in_flight.remove(flight)
            # A question outlives the call that may have asked it only while
            # another call it may belong to still runs: the SDK waits for the
            # answer in its receive loop, so one left open after a stop or a
            # timeout would hold up the whole connection.
            for asking in flight.asking:
                if not any(asking in other.asking for other in self._in_flight):
                    asking.cancel()
        content = list(getattr(result, "content", None) or [])
        is_error = bool(_field(result, "is_error", "isError", False))
        return MCPToolResult(content=content, is_error=is_error)

    async def _on_elicitation(self, _context: Any, params: Any) -> Any:
        """The SDK's elicitation callback: the server's question, answered."""
        from mcp import types

        request = _elicitation(self.prefix, params)
        answer = await self._ask(request)
        result = types.ElicitResult(action="cancel")
        if isinstance(answer, str):
            result = types.ElicitResult(action=answer)
        else:
            try:
                # A link has no form to send back.
                result = types.ElicitResult(
                    action="accept", content=None if request.url else dict(answer)
                )
            except ValueError:  # pydantic's ValidationError
                # Raised from here, the SDK would tell the server its own
                # request was invalid.
                logger.warning(
                    "mcp.elicitation: the handler for server %r answered values "
                    "a form cannot hold; answered 'cancel'. Use strings, "
                    "numbers, booleans or lists of strings.",
                    self.prefix,
                )
        logger.info(
            "mcp.elicitation: server=%r %s -> %s",
            self.prefix,
            "url" if request.url else "form",
            result.action,
        )
        return result

    async def _ask(self, request: Elicitation) -> ElicitationAnswer:
        """Ask the handler on behalf of the calls under way; ``"cancel"`` when
        the question belongs to no call, or to no one run."""
        handler, calls = self.elicitation, list(self._in_flight)
        if handler is None or not calls:
            # Outside a tool call nobody is waiting on the server: a kept
            # connection must not put a question to the user out of nowhere.
            logger.info(
                "mcp.elicitation: server %r asked outside a tool call; "
                "answered 'cancel'",
                self.prefix,
            )
            return "cancel"
        runs = {call.ctx.run_id if call.ctx is not None else None for call in calls}
        if len(runs) > 1:
            logger.warning(
                "mcp.elicitation: server %r asked while calls of several runs "
                "share its connection, so the run it asks for is unknown; "
                "answered 'cancel'. Give each run its own connection (the "
                "default) for a server that asks.",
                self.prefix,
            )
            return "cancel"
        # A task of its own, so the call ending can cancel the question
        # without cancelling the SDK's receive loop, which awaits it here.
        asking = asyncio.ensure_future(_answer(handler, request, calls[0].ctx))
        for call in calls:
            call.asking.add(asking)
        try:
            await asyncio.wait([asking])
        finally:
            for call in calls:
                call.asking.discard(asking)
            if not asking.done():  # the connection itself is closing
                asking.cancel()
        return "cancel" if asking.cancelled() else asking.result()

    async def _open_links(
        self, tool_name: str, links: list[Elicitation], ctx: RunContext[Any] | None
    ) -> MCPError:
        """The error for a call refused until the user opens ``links``, after
        asking the handler to show them. The link never reaches the model."""
        if self.elicitation is None:
            return MCPError(
                f"MCP tool {tool_name!r} needs the user to open a link first, "
                "and nothing here can show it to them",
                hint="Pass elicitation=... to the MCP server's config to show "
                "the user what the server asks.",
                tool_name=tool_name,
            )
        for link in links:
            if isinstance(await _answer(self.elicitation, link, ctx), str):
                return MCPError(
                    f"MCP tool {tool_name!r} needs the user to open a link "
                    "first, and they did not",
                    tool_name=tool_name,
                )
        return MCPError(
            f"MCP tool {tool_name!r} is waiting for the user to finish a step "
            "in their browser",
            hint="Call the tool again once the user says they are done.",
            tool_name=tool_name,
        )

    async def _call(
        self,
        tool_name: str,
        args: dict[str, Any],
        ctx: RunContext[Any] | None = None,
    ) -> MCPToolResult:
        try:
            return await self._invoke_once(tool_name, args, ctx)
        except (MCPError, asyncio.CancelledError):
            raise
        except Exception as exc:  # noqa: BLE001 - normalised into MCPError below
            if links := _required_links(exc, self.prefix):
                raise await self._open_links(tool_name, links, ctx) from exc
            if _is_connection_error(exc):
                # Lost mid-call: the server may have finished the work before
                # the answer could come back. Not reopened and sent again:
                # that could do its work twice.
                raise MCPError(
                    f"MCP tool {tool_name!r} lost its connection to the server; "
                    "the call may or may not have taken effect",
                    hint="Check the outcome on the server before repeating it.",
                    tool_name=tool_name,
                ) from exc
            raise MCPError(
                f"MCP tool {tool_name!r} failed: {exc}",
                hint="Check that the MCP server is running and reachable.",
                tool_name=tool_name,
            ) from exc


# --------------------------------------------------------------------------- #
# Server config (frozen, factory)
# --------------------------------------------------------------------------- #
class MCPServerLike(Protocol):
    """What the :class:`MCP` plugin needs from each server entry.

    Satisfied by both :class:`MCPServer` config (``close_after_run=True``) and a
    live :class:`MCPConnection` (``close_after_run=False``).
    """

    # Read-only so frozen-dataclass configs (e.g. ``MCPServer``) satisfy the
    # protocol. A plain ``close_after_run: bool`` would demand a *settable*
    # attribute, which a ``@dataclass(frozen=True)`` field is not.
    @property
    def close_after_run(self) -> bool: ...

    # Whether this server's tools are deferred (searchable via
    # ``search_mcp_tools`` instead of listed on the agent). Same read-only
    # rationale as ``close_after_run``.
    @property
    def defer(self) -> bool: ...

    async def open(self) -> MCPConnection: ...


@dataclass(frozen=True, kw_only=True)
class MCPServer:
    """Base config for an MCP server. Use a concrete transport subclass.

    Immutable configuration only — opening it yields a separate
    :class:`MCPConnection` that owns the live session. Keyword-only on
    purpose: the first positional slot would otherwise be ``name``, so
    ``MCPServerStdio("npx")`` would silently configure a prefix instead of
    a command.
    """

    name: str | None = None
    include_tools: list[str] | None = None
    exclude_tools: list[str] | None = None
    permission: Permission = "allow"
    retries: int | None = None
    timeout: float | None = None
    # Cap (in chars) on each tool's rendered output — MCP servers are the
    # likeliest source of huge text payloads (inlined embedded resources).
    # ``None`` defers to the agent's ``max_tool_output_chars``.
    max_output_chars: int | None = None
    result_renderer: ToolResultRenderer | None = None
    close_after_run: bool = True
    # Withhold this server's tools from the agent's tool list: the model
    # discovers them with ``search_mcp_tools`` and invokes them with
    # ``call_mcp_tool``. Only the tool *names* reach the system prompt, so a
    # large server stops crowding the context with unused schemas.
    defer: bool = False
    # Who answers when the server asks the user for input in the middle of a
    # call. ``None``: the server is told nobody can be asked.
    elicitation: ElicitationHandler | None = None

    def _make_transport(self) -> Callable[[], Any]:  # pragma: no cover - overridden
        raise NotImplementedError

    async def open(self) -> MCPConnection:
        """Open a fresh connection owned by the caller (the runtime, per run)."""
        return await self._open_connection(close_after_run=self.close_after_run)

    @asynccontextmanager
    async def session(self) -> AsyncIterator[MCPConnection]:
        """Open a persistent connection for reuse across multiple runs."""
        conn = await self._open_connection(close_after_run=False)
        try:
            yield conn
        finally:
            await conn.close()

    async def _open_connection(self, *, close_after_run: bool) -> MCPConnection:
        conn = MCPConnection(
            transport=self._make_transport(),
            prefix=self.name,
            include_tools=set(self.include_tools) if self.include_tools else None,
            exclude_tools=set(self.exclude_tools) if self.exclude_tools else None,
            permission=self.permission,
            retries=self.retries,
            timeout=self.timeout,
            max_output_chars=self.max_output_chars,
            result_renderer=self.result_renderer,
            close_after_run=close_after_run,
            defer=self.defer,
            elicitation=self.elicitation,
        )
        try:
            await conn._open_session()
            await conn._load_tools()
        except BaseException:
            await conn.close()
            raise
        return conn


@dataclass(frozen=True, kw_only=True)
class MCPServerStdio(MCPServer):
    """Run a local MCP server as a subprocess and connect over stdio."""

    command: str
    args: list[str] | None = None
    env: dict[str, str] | None = None
    # The directory the server starts in; None: the current one.
    cwd: str | None = None

    def _make_transport(self) -> Callable[[], Any]:
        try:
            from mcp import StdioServerParameters
            from mcp.client.stdio import stdio_client
        except ImportError as exc:  # pragma: no cover - import guard
            raise UserError(
                "MCP support requires the optional 'mcp' package.",
                hint=_MCP_INSTALL_HINT,
            ) from exc
        params = StdioServerParameters(
            command=self.command,
            args=list(self.args or []),
            env=self.env,
            cwd=self.cwd,
        )
        return lambda: stdio_client(params)


@dataclass(frozen=True, kw_only=True)
class MCPServerStreamableHTTP(MCPServer):
    """Connect to a remote MCP server over streamable HTTP."""

    url: str
    headers: dict[str, str] | None = None
    # Through the machine's proxy, its bypass list kept; None:
    # LOVIA_HTTP_TRUST_ENV, else on (see lovia.http_config.resolve_trust_env).
    trust_env: bool | None = None

    def _make_transport(self) -> Callable[[], Any]:
        try:
            from importlib import import_module

            module = import_module("mcp.client.streamable_http")
            from mcp.shared import _httpx_utils as sdk_http
        except ImportError as exc:  # pragma: no cover - import guard
            raise UserError(
                "MCP HTTP support requires the optional 'mcp' package.",
                hint=_MCP_INSTALL_HINT,
            ) from exc
        url, headers = self.url, self.headers
        # The SDK's HTTP library: httpx on 1.x, httpx2 on 2.x. Its own
        # client factory takes no proxy or TLS options, and building one
        # reads the ambient proxy (which may need a missing SOCKS package),
        # so its client is built here, with its defaults and lovia's options.
        lib: Any = getattr(sdk_http, "httpx2", None) or getattr(sdk_http, "httpx")
        options = client_options(self.trust_env, lib=lib)
        # 1.x has the client follow redirects; 2.x follows them itself,
        # within the endpoint's origin.
        follow_redirects = not hasattr(sdk_http, "httpx2")

        def http_client(
            headers: dict[str, str] | None = None,
            timeout: Any = None,
            auth: Any = None,
        ) -> Any:
            if timeout is None:
                # The SDK's defaults; mcp < 1.2x names no constants for them.
                timeout = lib.Timeout(
                    getattr(sdk_http, "MCP_DEFAULT_TIMEOUT", 30.0),
                    read=getattr(sdk_http, "MCP_DEFAULT_SSE_READ_TIMEOUT", 300.0),
                )
            return lib.AsyncClient(
                headers=headers,
                timeout=timeout,
                auth=auth,
                follow_redirects=follow_redirects,
                **options,
            )

        modern_client = getattr(module, "streamable_http_client", None)
        if modern_client is not None:
            # The newer API takes a configured HTTP client, not headers.
            @asynccontextmanager
            async def transport() -> AsyncIterator[Any]:
                async with http_client(headers=headers) as client:
                    async with modern_client(url, http_client=client) as streams:
                        yield streams

            return transport
        legacy_client = getattr(module, "streamablehttp_client", None)
        if legacy_client is None:  # pragma: no cover - very old mcp
            raise UserError(
                "Installed 'mcp' has no streamable-HTTP client.",
                hint="Upgrade with: pip install -U mcp",
            )
        return lambda: legacy_client(
            url, headers=headers, httpx_client_factory=http_client
        )


# --------------------------------------------------------------------------- #
# Deferred tools: keyword search + generic invoker
# --------------------------------------------------------------------------- #
def _deferred_instructions(by_server: list[tuple[str | None, list[str]]]) -> str:
    """System-prompt fragment: name every deferred tool, and nothing more.

    Names alone are enough for the model to know a capability exists (and to
    search for the exact one); the costly part — descriptions and parameter
    schemas — stays behind ``search_mcp_tools``.
    """
    lines = [
        "## Deferred MCP tools",
        "The MCP tools listed below exist but are not in your tool list. To "
        "use one: look it up with search_mcp_tools (keywords or its exact "
        "name) to get its description and parameters schema, then invoke it "
        "with call_mcp_tool. Search before concluding a capability is "
        "missing.",
    ]
    for prefix, names in by_server:
        label = prefix or "unnamed server"
        # Sorted: servers may list tools in varying order across runs, and an
        # unstable fragment would churn the provider's prompt cache for nothing.
        lines.append(f"- {label} ({len(names)} tools): {', '.join(sorted(names))}")
    return "\n".join(lines)


def server_instructions(conns: Iterable[MCPConnection]) -> str | None:
    """System-prompt fragment: each server's own ``instructions``, under its
    name, in the order given — keep that order fixed (the servers' own), so
    the cached prompt prefix stays the same from run to run. ``None`` when
    no server has any. :class:`MCP` and the web app's Settings MCP use it
    (not in ``__all__``)."""
    blocks = [
        (
            f'Instructions from MCP server "{conn.prefix}":'
            if conn.prefix
            else "Instructions from an unnamed MCP server:"
        )
        + f"\n{conn.instructions}"
        for conn in conns
        if conn.instructions
    ]
    return "\n\n".join(blocks) or None


def _make_search_tool(catalog: dict[str, Tool]) -> Tool:
    @tool(
        name="search_mcp_tools",
        idempotent=True,
        description=(
            "Find deferred MCP tools and return their full definitions "
            "(name, description, parameters JSON schema).\n"
            "- Matches keywords against tool names and descriptions; an "
            "exact tool name ranks first.\n"
            "- Always fetch a tool's definition here before invoking it "
            "with call_mcp_tool, so the arguments match its schema."
        ),
    )
    async def search_mcp_tools(
        query: Annotated[
            str,
            Field(
                min_length=1,
                description="Keywords (or an exact tool name) to search for.",
            ),
        ],
        max_results: Annotated[
            int,
            Field(default=5, ge=1, le=20, description="Maximum matches returned."),
        ] = 5,
    ) -> str:
        tokens = query.lower().split()
        scored: list[tuple[int, str, Tool]] = []
        for name, target in catalog.items():
            name_l, desc_l = name.lower(), (target.description or "").lower()
            score = 0
            for tok in tokens:
                if tok == name_l:
                    score += 3
                elif tok in name_l:
                    score += 2
                if tok in desc_l:
                    score += 1
            if score:
                scored.append((-score, name, target))
        scored.sort(key=lambda item: (item[0], item[1]))
        if not scored:
            return (
                f"No deferred MCP tool matched {query!r} ({len(catalog)} "
                "available — the full name list is in your instructions; "
                "try other keywords)."
            )
        shown = scored[:max_results]
        text = json.dumps(
            [
                {
                    "name": name,
                    "description": target.description,
                    "parameters": target.parameters,
                }
                for _, name, target in shown
            ],
            ensure_ascii=False,
        )
        if len(scored) > len(shown):
            text += (
                f"\n({len(scored) - len(shown)} more matches not shown; "
                "refine the query or raise max_results.)"
            )
        return text

    return search_mcp_tools


def _make_call_tool(catalog: dict[str, Tool]) -> Tool:
    def _target(args: dict[str, Any]) -> tuple[Tool, dict[str, Any]] | None:
        """The deferred tool a call names, and the arguments it is given."""
        target = catalog.get(str(args.get("tool", "")))
        if target is None:
            return None
        # These are *raw* args — a model may send a non-object ``arguments``.
        # Read that as {} rather than crash: the call itself still fails
        # argument validation with a correctable error.
        raw = args.get("arguments")
        return target, dict(raw) if isinstance(raw, dict) else {}

    def _permission(
        args: dict[str, Any], ctx: RunContext[Any]
    ) -> "Verdict | Awaitable[Verdict]":
        found = _target(args)
        if found is None:
            return Verdict("allow")  # the call fails with unknown-tool before running
        target, arguments = found
        return target.decide(arguments, ctx)

    def _forwards(args: dict[str, Any]) -> tuple[str, dict[str, Any]] | None:
        # What ``_permission`` judges is what a tool guardrail is asked about.
        found = _target(args)
        return None if found is None else (found[0].name, found[1])

    @tool(
        name="call_mcp_tool",
        description=(
            "Invoke a deferred MCP tool by its exact name.\n"
            "- arguments must match the parameters schema that "
            "search_mcp_tools returned for the tool.\n"
            "- Only deferred MCP tools are reachable here; regular tools "
            "are called directly."
        ),
        permission=_permission,
        # Retries happen once, inside, by the target's own rule: retrying the
        # wrapper too would multiply them — and replay a call the target
        # chose never to repeat (``retries=0``) after a single approval.
        retries=0,
    )
    async def call_mcp_tool(
        ctx: RunContext[Any],
        tool: Annotated[str, "Exact tool name, as returned by search_mcp_tools."],
        arguments: Annotated[
            dict[str, Any] | None,
            Field(
                default=None,
                description="Arguments matching the tool's parameters schema.",
            ),
        ] = None,
    ) -> str | list[ContentPart]:
        target = catalog.get(tool)
        if target is None:
            near = difflib.get_close_matches(tool, list(catalog), n=3, cutoff=0.4)
            raise ToolError(
                f"unknown deferred MCP tool: {tool!r}",
                hint=(
                    f"Did you mean: {', '.join(near)}?"
                    if near
                    else "Use search_mcp_tools to discover tools."
                ),
                tool_name="call_mcp_tool",
            )
        # Full delegation: run_tool honors the underlying tool's retries and
        # timeout, falling back to the agent's defaults as the runner would;
        # rendering + truncation below honor its renderer and output cap, so
        # a deferred tool behaves like its exposed self. (Approval is the
        # runner's job and is delegated via ``_permission``.) The agent-level
        # default renderer is passed for exact parity with the runner's own
        # render call. One deliberate difference: the runner then also caps
        # this tool's (string) result by the agent's max_tool_output_chars, so
        # a deferred result is bounded by min(server cap, agent cap) — never
        # looser than either.
        raw = await run_tool(
            target,
            dict(arguments or {}),
            ctx,
            default_retries=getattr(ctx.agent, "default_tool_retries", 0),
            default_timeout=getattr(ctx.agent, "default_tool_timeout", None),
        )
        # An image result passes through as parts, as it would from the
        # exposed tool; one whose text trips the cap degrades to that text,
        # the runner's own rule for an over-long parts result.
        parts = coerce_parts(raw)
        if parts is not None:
            rendered = project_parts(parts)
        else:
            rendered = await render_tool_result(
                target,
                raw,
                ctx,
                default=getattr(ctx.agent, "tool_result_renderer", None),
            )
        cap = target.max_output_chars
        if cap is not None and len(rendered) > cap:
            return truncate_tool_output(rendered, cap)
        return rendered if parts is None else parts

    return replace(call_mcp_tool, _forwards=_forwards)


def deferred_tools(
    groups: Sequence[tuple[str | None, Sequence[Tool]]],
) -> tuple[list[Tool], str | None]:
    """Defer ``groups`` — one ``(server prefix, its tools)`` per server.

    Returns ``search_mcp_tools`` + ``call_mcp_tool`` over one catalog of
    every tool, and the system-prompt fragment naming them; ``([], None)``
    when no group has a tool, so the model never sees a search over nothing.
    :class:`MCP` uses it for servers with ``defer=True``, the web app's
    Settings MCP for its own (not in ``__all__``: two callers, both in
    lovia). Raises :class:`UserError` when two groups
    name the same tool — so call it where a failure still closes what the
    plugin opened.
    """
    catalog: dict[str, Tool] = {}
    named: list[tuple[str | None, list[str]]] = []
    for prefix, tools in groups:
        if not tools:
            continue
        for t in tools:
            if t.name in catalog:
                raise UserError(
                    f"deferred MCP tool name clash: {t.name!r} is provided by "
                    "two servers.",
                    hint="Set MCPServer(name=...) to prefix one server's tools.",
                )
            catalog[t.name] = t
        named.append((prefix, [t.name for t in tools]))
    if not catalog:
        return [], None
    return (
        [_make_search_tool(catalog), _make_call_tool(catalog)],
        _deferred_instructions(named),
    )


# --------------------------------------------------------------------------- #
# Plugin factory
# --------------------------------------------------------------------------- #
class MCP:
    """Mount one or more MCP servers' tools on an agent, as a plugin.

    Each ``server`` is opened once per run; a config :class:`MCPServer` is closed
    when the run ends, while a live :class:`MCPConnection` (from
    ``async with server.session()``) is left open for its owner. Disambiguate
    overlapping tool names with ``MCPServer.name`` (which prefixes ``name__tool``).
    Each server's own ``instructions`` join the system prompt, under its name.

    Example::

        from lovia.plugins.mcp import MCP, MCPServerStdio

        agent = Agent(
            ...,
            plugins=[MCP(MCPServerStdio(command="uvx", args=["mcp-server-fetch"]))],
        )

    A server with ``defer=True`` contributes **no** tools directly: the agent
    instead gets ``search_mcp_tools`` + ``call_mcp_tool`` (one pair, shared by
    all deferred servers of this plugin) and a system-prompt line naming the
    deferred tools. Use it for large servers whose schemas would crowd the
    context; deferred and regular servers mix freely::

        plugins=[MCP(
            MCPServerStdio(command="...", name="github", defer=True),  # 60 tools
            MCPServerStdio(command="..."),                             # 3 tools
        )]
    """

    name: str

    def __init__(self, *servers: MCPServerLike, name: str = "mcp") -> None:
        self.servers = tuple(servers)
        self.name = name

    async def setup(self, ctx: RunContext[Any]) -> PluginInstance:
        exposed: list[Tool] = []
        deferred: list[tuple[str | None, list[Tool]]] = []
        conns: list[MCPConnection] = []
        closers: list[Callable[[], Awaitable[None]]] = []

        async def aclose() -> None:
            for close in reversed(closers):
                try:
                    await close()
                except Exception:  # noqa: BLE001 - best-effort teardown
                    logger.debug("mcp.close failed during teardown", exc_info=True)

        try:
            for server in self.servers:
                conn = await server.open()
                if server.close_after_run:
                    closers.append(conn.close)
                conns.append(conn)
                if server.defer:
                    deferred.append((conn.prefix, conn.tools()))
                else:
                    exposed.extend(conn.tools())
            # The catalog and the tool list form one namespace in the model's
            # eyes — a name on both sides would make call_mcp_tool and the
            # direct call subtly diverge, so refuse it outright.
            overlap = sorted(
                {t.name for _, tools in deferred for t in tools}
                & {t.name for t in exposed}
            )
            if overlap:
                raise UserError(
                    f"deferred MCP tool name clash with exposed tools: "
                    f"{', '.join(overlap)}.",
                    hint="Set MCPServer(name=...) to prefix one server's tools.",
                )
            pair, listed = deferred_tools(deferred)
        except BaseException:
            # A later server failed to open (or validation failed): the runner
            # never receives the instance, so close the connections opened so
            # far here — otherwise their transports (stdio subprocesses) would
            # leak.
            await aclose()
            raise
        parts = (server_instructions(conns), listed)
        instructions = "\n\n".join(p for p in parts if p) or None
        return PluginInstance(
            tools=[*exposed, *pair], instructions=instructions, aclose=aclose
        )


__all__ = [
    "Elicitation",
    "ElicitationAnswer",
    "ElicitationHandler",
    "MCP",
    "MCPConnection",
    "MCPError",
    "MCPServerStdio",
    "MCPServerStreamableHTTP",
    "MCPToolResult",
]
