from __future__ import annotations

import asyncio
import base64
import importlib
import json
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

# The plugin reads the SDK's own types and HTTP client factory, so these tests
# need the optional extra (`pip install -e '.[mcp]'`); CI always installs it.
pytest.importorskip("mcp")

from mcp.shared._httpx_utils import create_mcp_http_client

from lovia.exceptions import MCPError, ToolError, UserError
from lovia.plugins.mcp import (
    MCP,
    Elicitation,
    ElicitationHandler,
    MCPConnection,
    MCPServer,
    MCPServerStdio,
    MCPServerStreamableHTTP,
    MCPToolResult,
    deferred_tools,
    normalize_schema,
    render_mcp_content,
)
from lovia.parts import ImagePart, TextPart, coerce_parts
from lovia.run_context import RunContext
from lovia.tools import Tool
from lovia.tools.base import render_tool_result, run_tool


@pytest.mark.parametrize("headers", [None, {"User-Agent": "lovia-parallel-mcp"}])
@pytest.mark.parametrize("failure", [None, RuntimeError, asyncio.CancelledError])
async def test_streamable_http_modern_client(
    monkeypatch: pytest.MonkeyPatch,
    headers: dict[str, str] | None,
    failure: type[BaseException] | None,
) -> None:
    # The client comes from the installed SDK's own factory (httpx on 1.x,
    # httpx2 on 2.x), so only the API both libraries share is asserted.
    clients: list[Any] = []
    streams = object()

    @asynccontextmanager
    async def modern(url: str, *, http_client: Any):
        clients.append(http_client)
        request = http_client.build_request("POST", url)
        assert str(request.url) == "https://search.parallel.ai/mcp"
        if headers:
            assert request.headers["User-Agent"] == headers["User-Agent"]
        assert not http_client.is_closed
        # Proxy settings are lovia's (off by default), the rest the SDK's.
        assert http_client.trust_env is False
        sdk = create_mcp_http_client()
        assert http_client.timeout == sdk.timeout
        assert http_client.follow_redirects == sdk.follow_redirects
        yield streams

    def legacy(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("Prefer the modern API when both names exist")

    module = SimpleNamespace(
        streamable_http_client=modern, streamablehttp_client=legacy
    )
    real_import = importlib.import_module
    with monkeypatch.context() as patch:
        patch.setattr(
            importlib,
            "import_module",
            lambda name, *a: (
                module
                if name == "mcp.client.streamable_http"
                else real_import(name, *a)
            ),
        )
        factory = MCPServerStreamableHTTP(
            url="https://search.parallel.ai/mcp", headers=headers
        )._make_transport()

    async def use_transport() -> None:
        async with factory() as result:
            assert result is streams
            if failure:
                raise failure()

    if failure:
        with pytest.raises(failure):
            await use_transport()
    else:
        await use_transport()
    assert len(clients) == 1
    assert clients[0].is_closed


def _routed(client: Any) -> bool:
    """Whether ``client`` sends through the machine's proxy (lovia's route)."""
    return any(type(t).__name__ == "AsyncRoute" for t in client._mounts.values())


async def test_streamable_http_legacy_client(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.corp:8080")
    calls: list[tuple[str, dict[str, str] | None]] = []
    clients: list[Any] = []
    headers = {"Authorization": "Bearer example", "User-Agent": "lovia-example"}
    streams = object()

    @asynccontextmanager
    async def legacy(
        url: str,
        headers: dict[str, str] | None = None,
        httpx_client_factory: Any = None,
    ):
        calls.append((url, headers))
        # The SDK calls the factory with the headers it was given.
        clients.append(httpx_client_factory(headers=headers))
        yield streams

    with monkeypatch.context() as patch:
        patch.setattr(
            importlib,
            "import_module",
            lambda _: SimpleNamespace(streamablehttp_client=legacy),
        )
        factory = MCPServerStreamableHTTP(
            url="https://mcp.example.com/mcp", headers=headers, trust_env=True
        )._make_transport()
    async with factory() as result:
        assert result is streams
    assert calls == [("https://mcp.example.com/mcp", headers)]
    assert _routed(clients[0])
    assert clients[0].headers["Authorization"] == "Bearer example"
    await clients[0].aclose()


def test_streamable_http_never_builds_a_client_on_ambient_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The SDK's factory reads the ambient proxy as it builds a client, which
    # fails outright for a SOCKS proxy without socksio: it must not be called.
    from mcp.shared import _httpx_utils

    def ambient(*args: Any, **kwargs: Any) -> None:
        raise ImportError(
            "Using SOCKS proxy, but the 'socksio' package is not installed"
        )

    monkeypatch.setattr(_httpx_utils, "create_mcp_http_client", ambient)
    built: list[Any] = []

    def legacy(url: str, **kwargs: Any) -> None:
        built.append(kwargs["httpx_client_factory"](headers={"A": "b"}))

    with monkeypatch.context() as patch:
        patch.setattr(
            importlib,
            "import_module",
            lambda _: SimpleNamespace(streamablehttp_client=legacy),
        )
        factory = MCPServerStreamableHTTP(url="https://x.example/mcp")._make_transport()
    factory()
    assert built[0].trust_env is False and built[0].headers["A"] == "b"


def test_streamable_http_trust_env_follows_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # On unless turned off: through the machine's proxy, where it has one.
    monkeypatch.delenv("LOVIA_HTTP_TRUST_ENV", raising=False)
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.corp:8080")
    built: list[Any] = []

    def legacy(url: str, **kwargs: Any) -> None:
        built.append(kwargs["httpx_client_factory"]())

    with monkeypatch.context() as patch:
        patch.setattr(
            importlib,
            "import_module",
            lambda _: SimpleNamespace(streamablehttp_client=legacy),
        )
        on = MCPServerStreamableHTTP(url="https://x.example/mcp")._make_transport()
        off = MCPServerStreamableHTTP(
            url="https://x.example/mcp", trust_env=False
        )._make_transport()
    on()
    off()
    assert [_routed(c) for c in built] == [True, False]


# --------------------------------------------------------------------------- #
# Fakes (mcp 1.x-shaped, camelCase; the implementation only reads attributes)
# --------------------------------------------------------------------------- #
def _tool(
    name: str, *, description: Any = "", input_schema: Any = None
) -> SimpleNamespace:
    return SimpleNamespace(name=name, description=description, inputSchema=input_schema)


def _page(tools: list[SimpleNamespace], next_cursor: str | None) -> SimpleNamespace:
    return SimpleNamespace(tools=tools, nextCursor=next_cursor)


def _text(text: str) -> SimpleNamespace:
    return SimpleNamespace(type="text", text=text)


def _image(mime: str, data: str) -> SimpleNamespace:
    return SimpleNamespace(type="image", mimeType=mime, data=data)


# Base64 of a PNG's and a JPEG's first bytes: what the image sniffing reads.
PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n\0\0\0\0").decode()  # 12 B
BIG_PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\0" * 16).decode()  # 24 B
JPEG = base64.b64encode(b"\xff\xd8\xff\xe0\0\0\0\0\0\0\0\0").decode()


def _embedded_text(text: str, uri: str = "file://x") -> SimpleNamespace:
    return SimpleNamespace(
        type="resource", resource=SimpleNamespace(text=text, uri=uri)
    )


def _result(
    content: list[SimpleNamespace], *, is_error: bool = False
) -> SimpleNamespace:
    return SimpleNamespace(content=content, isError=is_error)


class FakeSession:
    def __init__(
        self,
        pages: list[SimpleNamespace] | None = None,
        *,
        results: dict[str, Any] | None = None,
        error: BaseException | None = None,
    ) -> None:
        self._pages = pages or [_page([], None)]
        self._results = results or {}
        self._error = error
        self.list_calls = 0
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.progress_callbacks: list[Any] = []

    async def list_tools(self, *, params: Any = None) -> SimpleNamespace:
        self.list_calls += 1
        idx = 0 if params is None else int(params.cursor)
        return self._pages[idx]

    async def call_tool(
        self, name: str, args: dict[str, Any], progress_callback: Any = None
    ) -> SimpleNamespace:
        self.calls.append((name, args))
        self.progress_callbacks.append(progress_callback)
        if self._error is not None:
            raise self._error
        out = self._results.get(name, _result([_text(f"{name}-ok")]))
        return out(args) if callable(out) else out


def _ctx() -> RunContext[Any]:
    return RunContext(deps=None, entries=[], agent=None)  # type: ignore[arg-type]


async def _loaded(session: FakeSession, **kwargs: Any) -> MCPConnection:
    conn = MCPConnection(transport=lambda: None, **kwargs)
    conn._session = session
    await conn._load_tools()
    return conn


# --------------------------------------------------------------------------- #
# Listing: pagination, naming, filtering, schema normalization
# --------------------------------------------------------------------------- #
async def test_pagination_and_prefix() -> None:
    session = FakeSession(
        pages=[
            _page([_tool("a"), _tool("b")], "1"),
            _page([_tool("c")], None),
        ]
    )
    conn = await _loaded(session, prefix="srv")
    assert [t.name for t in conn.tools()] == ["srv__a", "srv__b", "srv__c"]
    assert session.list_calls == 2


async def test_tools_come_out_in_name_order_whatever_the_server_order() -> None:
    session = FakeSession(pages=[_page([_tool("c"), _tool("a"), _tool("b")], None)])
    conn = await _loaded(session)
    assert [t.name for t in conn.tools()] == ["a", "b", "c"]


async def test_include_exclude_filter_on_raw_names() -> None:
    pages = [_page([_tool("a"), _tool("b"), _tool("c")], None)]
    inc = await _loaded(FakeSession(pages=pages), include_tools={"a", "c"})
    assert [t.name for t in inc.tools()] == ["a", "c"]

    exc = await _loaded(FakeSession(pages=pages), exclude_tools={"b"})
    assert [t.name for t in exc.tools()] == ["a", "c"]


async def test_schema_normalization() -> None:
    session = FakeSession(
        pages=[
            _page(
                [
                    _tool("x", input_schema=None),
                    _tool("y", input_schema={"type": "object"}),
                    _tool("z", input_schema={"properties": {"q": {"type": "string"}}}),
                ],
                None,
            )
        ]
    )
    conn = await _loaded(session)
    params = {t.name: t.parameters for t in conn.tools()}
    assert params["x"] == {"type": "object", "properties": {}}
    assert params["y"] == {"type": "object", "properties": {}}
    assert params["z"] == {"properties": {"q": {"type": "string"}}, "type": "object"}


def test_normalize_schema_unit() -> None:
    assert normalize_schema(None) == {"type": "object", "properties": {}}
    assert normalize_schema({}) == {"type": "object", "properties": {}}
    assert normalize_schema({"type": "object"}) == {"type": "object", "properties": {}}


async def test_reads_mcp_2_snake_case_fields() -> None:
    # The fakes above mirror mcp 1.x (camelCase); 2.x renamed the attributes.
    schema = {"type": "object", "properties": {"q": {"type": "string"}}}
    session = FakeSession(
        pages=[
            SimpleNamespace(
                tools=[SimpleNamespace(name="a", description="", input_schema=schema)],
                next_cursor="1",
            ),
            SimpleNamespace(tools=[SimpleNamespace(name="b")], next_cursor=None),
        ],
        results={
            "a": lambda args: SimpleNamespace(content=[_text("no")], is_error=True)
        },
    )
    conn = await _loaded(session)
    assert [t.name for t in conn.tools()] == ["a", "b"]
    tool = conn.tools()[0]
    assert tool.parameters == schema
    result = await tool.invoke({}, _ctx())
    assert result.is_error is True
    image = SimpleNamespace(type="image", mime_type="image/png", data="AAAA")
    assert render_mcp_content([image]) == "[image: image/png, 3 B]"


# --------------------------------------------------------------------------- #
# Invocation + result rendering
# --------------------------------------------------------------------------- #
async def test_text_result_passthrough() -> None:
    session = FakeSession(
        pages=[_page([_tool("echo")], None)],
        results={"echo": lambda a: _result([_text("hello")])},
    )
    conn = await _loaded(session)
    tool = conn.tools()[0]
    ctx = _ctx()
    result = await tool.invoke({"x": 1}, ctx)
    assert isinstance(result, MCPToolResult) and result.is_error is False
    assert await render_tool_result(tool, result, ctx) == "hello"
    assert session.calls == [("echo", {"x": 1})]


async def test_iserror_marker() -> None:
    session = FakeSession(
        pages=[_page([_tool("boom")], None)],
        results={"boom": lambda a: _result([_text("nope")], is_error=True)},
    )
    conn = await _loaded(session)
    tool = conn.tools()[0]
    ctx = _ctx()
    result = await tool.invoke({}, ctx)
    assert result.is_error is True
    assert await render_tool_result(tool, result, ctx) == "[tool error] nope"


async def test_image_placeholder_never_base64() -> None:
    big = "A" * 10_000
    text = render_mcp_content([_image("image/png", big)])
    assert text.startswith("[image: image/png,")
    assert big not in text


async def _invoke_pic(content: list[SimpleNamespace], **kwargs: Any) -> Any:
    session = FakeSession(
        pages=[_page([_tool("pic")], None)],
        results={"pic": _result(content, is_error=kwargs.pop("is_error", False))},
    )
    conn = await _loaded(session, **kwargs)
    return await conn.tools()[0].invoke({}, _ctx())


async def test_image_result_reaches_the_model_as_parts() -> None:
    result = await _invoke_pic(
        [_text("before"), _image("image/png", PNG), _embedded_text("after")]
    )
    # Block order survives, and the runner takes this shape as content parts.
    assert coerce_parts(result) == [
        TextPart("before"),
        ImagePart(data=PNG, mime_type="image/png"),
        TextPart("after"),
    ]


async def test_an_image_goes_out_as_the_type_its_bytes_are() -> None:
    # A JPEG labelled image/png would be refused by the provider.
    mislabeled = await _invoke_pic([_image("image/png", JPEG)])
    assert mislabeled == [ImagePart(data=JPEG, mime_type="image/jpeg")]
    # Bytes that are no image a provider takes stay a placeholder.
    assert isinstance(await _invoke_pic([_image("image/png", "AAAA")]), MCPToolResult)


async def test_a_stored_result_keeps_no_base64() -> None:
    from lovia.transcript import to_json_safe

    svg = base64.b64encode(b'<svg xmlns="http://www.w3.org/2000/svg"/>').decode()
    result = await _invoke_pic([_text("shot"), _image("image/svg+xml", svg)])
    assert isinstance(result, MCPToolResult)
    stored = json.dumps(to_json_safe(result))
    assert svg not in stored and "[image: image/svg+xml, 41 B]" in stored
    # The object itself, as hooks and renderers see it, is untouched.
    assert result.content[1].data == svg


async def test_image_the_model_cannot_take_stays_a_placeholder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    svg = await _invoke_pic([_image("image/svg+xml", "AAAA")])
    assert str(svg) == "[image: image/svg+xml, 3 B]"
    # Data a provider would refuse: line-wrapped base64, a data: URL.
    for bad in ("AAAA\nAAAA", "data:image/png;base64,AAAA"):
        assert isinstance(await _invoke_pic([_image("image/png", bad)]), MCPToolResult)
    # The cap counts the base64 string, as providers do.
    monkeypatch.setattr("lovia.plugins.mcp._MAX_IMAGE_BASE64", len(PNG))
    assert str(await _invoke_pic([_image("image/png", BIG_PNG)])) == (
        "[image: image/png, 24 B]"
    )
    # Beside one that qualifies, it keeps its place as text.
    mixed = await _invoke_pic([_image("image/png", BIG_PNG), _image("image/png", PNG)])
    assert mixed == [
        TextPart("[image: image/png, 24 B]"),
        ImagePart(data=PNG, mime_type="image/png"),
    ]


async def test_image_result_stays_raw_for_a_custom_renderer_or_an_error() -> None:
    image = [_image("image/png", PNG)]
    custom = await _invoke_pic(image, result_renderer=lambda result, ctx: "mine")
    assert isinstance(custom, MCPToolResult)
    failed = await _invoke_pic(image, is_error=True)
    assert str(failed) == "[tool error] [image: image/png, 12 B]"


async def test_embedded_text_resource_inlined() -> None:
    assert render_mcp_content([_embedded_text("doc body")]) == "doc body"


async def test_custom_result_renderer_receives_raw_result() -> None:
    def renderer(result: Any, ctx: RunContext[Any]) -> str:
        return f"custom:{len(result.content)}:{result.is_error}"

    session = FakeSession(
        pages=[_page([_tool("echo")], None)],
        results={"echo": lambda a: _result([_text("x"), _text("y")])},
    )
    conn = await _loaded(session, result_renderer=renderer)
    tool = conn.tools()[0]
    assert tool.result_renderer is renderer
    ctx = _ctx()
    result = await tool.invoke({}, ctx)
    assert await render_tool_result(tool, result, ctx) == "custom:2:False"


def test_mcp_tool_result_str_fallback() -> None:
    assert str(MCPToolResult(content=[_text("hi")])) == "hi"
    assert (
        str(MCPToolResult(content=[_text("bad")], is_error=True)) == "[tool error] bad"
    )


# --------------------------------------------------------------------------- #
# Error handling
# --------------------------------------------------------------------------- #
async def test_a_lost_connection_is_not_reopened_and_the_call_not_sent_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opens = {"n": 0}

    async def fake_open(self: MCPConnection) -> None:
        opens["n"] += 1

    monkeypatch.setattr(MCPConnection, "_open_session", fake_open)
    conn = MCPConnection(transport=lambda: None)
    conn._session = session = FakeSession(error=ConnectionError("dead"))

    # The error says the call may have run regardless.
    with pytest.raises(MCPError, match="may or may not have taken effect") as caught:
        await conn._call("x", {})
    assert caught.value.hint and "before repeating" in caught.value.hint
    assert opens["n"] == 0
    assert session.calls == [("x", {})]


async def test_a_request_cut_by_the_stream_ending_is_a_lost_connection() -> None:
    # The SDK's own error for it: an McpError carrying CONNECTION_CLOSED.
    closed = Exception("Connection closed")
    closed.error = SimpleNamespace(code=-32000)  # type: ignore[attr-defined]
    conn = MCPConnection(transport=lambda: None)
    conn._session = FakeSession(error=closed)

    with pytest.raises(MCPError, match="may or may not have taken effect"):
        await conn._call("x", {})


async def test_an_application_error_is_not_reported_as_a_lost_connection() -> None:
    conn = MCPConnection(transport=lambda: None)
    conn._session = FakeSession(error=ValueError("invalid params"))

    with pytest.raises(MCPError, match="invalid params") as caught:
        await conn._call("x", {})
    assert "may or may not" not in str(caught.value)


async def test_invoke_after_close_raises_mcp_error() -> None:
    conn = MCPConnection(transport=lambda: None)
    conn._session = FakeSession()
    await conn.close()
    assert conn._session is None
    with pytest.raises(MCPError):
        await conn._call("x", {})


async def test_tools_are_listed_once() -> None:
    session = FakeSession(pages=[_page([_tool("a")], None)])
    conn = await _loaded(session)
    assert [t.name for t in conn.tools()] == ["a"]
    conn.tools()  # cached read: no extra list call
    assert session.list_calls == 1


# --------------------------------------------------------------------------- #
# Config construction
# --------------------------------------------------------------------------- #
def test_server_configs_are_keyword_only() -> None:
    # Positionally the first slot would be the parent's ``name`` field, so
    # MCPServerStdio("npx") would silently set a prefix instead of a command.
    with pytest.raises(TypeError):
        MCPServerStdio("npx")  # type: ignore[misc, call-arg]
    with pytest.raises(TypeError):
        MCPServerStreamableHTTP("http://localhost:8000/mcp")  # type: ignore[misc, call-arg]


def test_server_configs_require_transport_field() -> None:
    with pytest.raises(TypeError):
        MCPServerStdio()  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        MCPServerStreamableHTTP()  # type: ignore[call-arg]
    assert MCPServerStdio(command="uvx").command == "uvx"
    assert MCPServerStreamableHTTP(url="http://x/mcp").url == "http://x/mcp"


# --------------------------------------------------------------------------- #
# Lifecycle ownership (config vs persistent connection)
# --------------------------------------------------------------------------- #
class _FakeServer(MCPServer):
    def _make_transport(self):  # type: ignore[override]
        return lambda: None


async def test_config_open_is_owned_per_run(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_open(self: MCPConnection) -> None:
        self._session = FakeSession(pages=[_page([_tool("echo")], None)])

    monkeypatch.setattr(MCPConnection, "_open_session", fake_open)

    server = _FakeServer(name="srv")
    assert server.close_after_run is True
    conn = await server.open()
    assert conn.close_after_run is True
    assert [t.name for t in conn.tools()] == ["srv__echo"]
    # A live connection "opens" to itself (so it can be passed to MCP()).
    assert await conn.open() is conn
    await conn.close()


async def test_policy_fields_reach_built_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_open(self: MCPConnection) -> None:
        self._session = FakeSession(pages=[_page([_tool("echo")], None)])

    monkeypatch.setattr(MCPConnection, "_open_session", fake_open)

    server = _FakeServer(
        permission="ask", retries=2, timeout=1.5, max_output_chars=4096
    )
    conn = await server.open()
    (tool,) = conn.tools()
    assert tool.permission == "ask"
    assert tool.retries == 2
    assert tool.timeout == 1.5
    assert tool.max_output_chars == 4096


async def test_setup_failure_closes_owned_connections_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Server 1 (config → owned) opens fine, the persistent connection is
    # user-owned, server 3 fails: setup must close only the owned connection
    # before re-raising, so nothing leaks and the caller keeps theirs.
    async def fake_open(self: MCPConnection) -> None:
        self._session = FakeSession(pages=[_page([_tool("echo")], None)])

    monkeypatch.setattr(MCPConnection, "_open_session", fake_open)

    opened: list[MCPConnection] = []
    orig_open = _FakeServer.open

    async def tracking_open(self: _FakeServer) -> MCPConnection:
        conn = await orig_open(self)
        opened.append(conn)
        return conn

    monkeypatch.setattr(_FakeServer, "open", tracking_open)

    class _BoomServer(MCPServer):
        def _make_transport(self):  # type: ignore[override]
            return lambda: None

        async def open(self) -> MCPConnection:
            raise ConnectionError("boom")

    persistent = await _loaded(FakeSession(pages=[_page([_tool("keep")], None)]))
    plugin = MCP(_FakeServer(name="ok"), persistent, _BoomServer())

    with pytest.raises(ConnectionError, match="boom"):
        await plugin.setup(_ctx())

    assert len(opened) == 1
    assert opened[0]._session is None  # owned connection closed, no leak
    assert persistent._session is not None  # user-owned connection untouched


async def test_persistent_session_not_owned(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_open(self: MCPConnection) -> None:
        self._session = FakeSession(pages=[_page([_tool("echo")], None)])

    monkeypatch.setattr(MCPConnection, "_open_session", fake_open)

    server = _FakeServer()
    async with server.session() as conn:
        assert conn.close_after_run is False
        assert conn._session is not None
        assert [t.name for t in conn.tools()] == ["echo"]
    assert conn._session is None  # closed on context exit


# --------------------------------------------------------------------------- #
# Deferred servers: search_mcp_tools + call_mcp_tool
# --------------------------------------------------------------------------- #
def _issue_pages() -> list[SimpleNamespace]:
    return [
        _page(
            [
                _tool("create_issue", description="Create a new issue"),
                _tool("list_issues", description="List open issues"),
                _tool("get_pr", description="Get one pull request"),
            ],
            None,
        )
    ]


async def _deferred_plugin(**kwargs: Any) -> tuple[dict[str, Tool], str | None]:
    """One deferred server -> {tool name: tool} of the instance + instructions."""
    conn = await _loaded(FakeSession(pages=_issue_pages()), defer=True, **kwargs)
    inst = await MCP(conn).setup(_ctx())
    return {t.name: t for t in inst.tools}, inst.instructions


async def test_defer_swaps_tools_for_search_and_call() -> None:
    tools, instructions = await _deferred_plugin(prefix="gh")
    assert sorted(tools) == ["call_mcp_tool", "search_mcp_tools"]
    assert instructions is not None
    assert "## Deferred MCP tools" in instructions
    # Names are listed sorted, whatever order the server returned them in —
    # an order-unstable fragment would churn the provider's prompt cache.
    assert "gh (3 tools): gh__create_issue, gh__get_pr, gh__list_issues" in instructions


async def test_defer_mixes_with_regular_servers() -> None:
    big = await _loaded(FakeSession(pages=_issue_pages()), prefix="big", defer=True)
    small = await _loaded(FakeSession(pages=[_page([_tool("echo")], None)]))
    inst = await MCP(big, small).setup(_ctx())
    assert sorted(t.name for t in inst.tools) == [
        "call_mcp_tool",
        "echo",
        "search_mcp_tools",
    ]
    assert inst.instructions is not None
    assert "echo" not in inst.instructions  # only deferred tools are listed


async def test_regular_only_plugin_contributes_no_search_pair() -> None:
    small = await _loaded(FakeSession(pages=[_page([_tool("echo")], None)]))
    inst = await MCP(small).setup(_ctx())
    assert [t.name for t in inst.tools] == ["echo"]
    assert inst.instructions is None


async def test_search_ranks_exact_name_first_and_returns_schemas() -> None:
    tools, _ = await _deferred_plugin()
    out = await run_tool(tools["search_mcp_tools"], {"query": "create_issue"}, _ctx())
    hits = json.loads(out)
    assert hits[0]["name"] == "create_issue"
    assert hits[0]["description"] == "Create a new issue"
    assert hits[0]["parameters"] == {"type": "object", "properties": {}}


async def test_search_caps_results_and_reports_more() -> None:
    tools, _ = await _deferred_plugin()
    out = await run_tool(
        tools["search_mcp_tools"], {"query": "issue", "max_results": 1}, _ctx()
    )
    first_line, _, suffix = out.partition("\n")
    assert len(json.loads(first_line)) == 1
    assert "1 more match" in suffix


async def test_search_no_match_is_a_helpful_message() -> None:
    tools, _ = await _deferred_plugin()
    out = await run_tool(tools["search_mcp_tools"], {"query": "zzz"}, _ctx())
    assert "No deferred MCP tool matched" in out
    assert "3 available" in out


async def test_call_dispatches_arguments_and_renders_text() -> None:
    session = FakeSession(pages=_issue_pages())
    conn = await _loaded(session, defer=True)
    inst = await MCP(conn).setup(_ctx())
    call_tool = next(t for t in inst.tools if t.name == "call_mcp_tool")
    out = await run_tool(
        call_tool, {"tool": "create_issue", "arguments": {"title": "x"}}, _ctx()
    )
    assert session.calls == [("create_issue", {"title": "x"})]
    assert out == "create_issue-ok"


async def test_call_unknown_tool_suggests_near_matches() -> None:
    tools, _ = await _deferred_plugin()
    with pytest.raises(ToolError, match="unknown deferred MCP tool"):
        await run_tool(tools["call_mcp_tool"], {"tool": "create_issu"}, _ctx())


async def test_call_delegates_permission_to_the_underlying_tool() -> None:
    tools, _ = await _deferred_plugin(
        permission=lambda args, ctx: "ask" if args.get("danger") else "allow"
    )
    call_tool = tools["call_mcp_tool"]
    ctx = _ctx()
    safe = {"tool": "create_issue", "arguments": {}}
    hot = {"tool": "create_issue", "arguments": {"danger": True}}
    assert call_tool.decide(safe, ctx).action == "allow"
    assert call_tool.decide(hot, ctx).action == "ask"
    # Unknown target: no approval prompt; the call itself will error instead.
    assert call_tool.decide({"tool": "nope"}, ctx).action == "allow"
    # Raw args may be malformed (predicates run before validation): a
    # non-object ``arguments`` is judged as {} instead of crashing.
    bad = {"tool": "create_issue", "arguments": ["not", "a", "dict"]}
    assert call_tool.decide(bad, ctx).action == "allow"


async def test_a_tool_guardrail_judges_the_tool_a_deferred_call_reaches() -> None:
    # A rule is written for a tool by its name; a deferred tool is reached
    # through call_mcp_tool. The guardrail is asked once, about the target.
    from lovia import Agent, Runner, Verdict
    from lovia.testing import ScriptedProvider, call, text

    session = FakeSession(pages=_issue_pages())
    inst = await MCP(await _loaded(session, defer=True)).setup(_ctx())
    asked: list[tuple[str, str, dict[str, Any]]] = []

    def no_new_issues(c: Any, args: dict[str, Any], ctx: Any) -> Verdict | None:
        asked.append((c.name, c.id, args))
        return Verdict("deny", "Read-only.") if c.name == "create_issue" else None

    def through(tool_name: str, call_id: str, **arguments: Any) -> Any:
        return call(
            "call_mcp_tool",
            {"tool": tool_name, "arguments": arguments},
            call_id=call_id,
        )

    provider = ScriptedProvider(
        [
            through("create_issue", "c1", title="x"),
            through("list_issues", "c2"),
            through("no_such_tool", "c3"),
            text("done"),
        ]
    )
    agent = Agent(
        name="a",
        model=provider,
        tools=list(inst.tools),
        tool_guardrails=[no_new_issues],
    )
    result = await Runner.run(agent, "go")
    outputs = {e.call_id: e.output for e in result.entries if hasattr(e, "output")}
    assert asked[:2] == [
        ("create_issue", "c1", {"title": "x"}),  # the outer call's id
        ("list_issues", "c2", {}),
    ]
    assert session.calls == [("list_issues", {})]  # the denied one never ran
    assert "Read-only." in outputs["c1"]
    # A name no deferred tool has: judged as the call it is, and it fails as
    # it did, with the correctable error.
    assert asked[2][0] == "call_mcp_tool"
    assert "unknown deferred MCP tool" in outputs["c3"]


async def test_call_delegates_an_async_permission_too() -> None:
    async def judge(args: dict[str, Any], ctx: RunContext[Any]) -> str:
        return "ask" if args.get("danger") else "allow"

    tools, _ = await _deferred_plugin(permission=judge)
    hot = {"tool": "create_issue", "arguments": {"danger": True}}
    assert (await tools["call_mcp_tool"].decide(hot, _ctx())).action == "ask"


async def test_call_honors_underlying_renderer_and_output_cap() -> None:
    def upper(result: Any, ctx: RunContext[Any]) -> str:
        return render_mcp_content(result.content).upper() * 20

    tools, _ = await _deferred_plugin(result_renderer=upper, max_output_chars=40)
    out = await run_tool(tools["call_mcp_tool"], {"tool": "get_pr"}, _ctx())
    assert out.startswith("GET_PR-OK")
    assert "truncated" in out  # the per-server cap applied, not the agent's


async def test_call_passes_an_image_result_through_as_parts() -> None:
    def shot(args: dict[str, Any]) -> SimpleNamespace:
        return _result([_text("x" * 50), _image("image/png", PNG)])

    async def call(**kwargs: Any) -> Any:
        session = FakeSession(pages=_issue_pages(), results={"get_pr": shot})
        conn = await _loaded(session, defer=True, **kwargs)
        inst = await MCP(conn).setup(_ctx())
        call_tool = next(t for t in inst.tools if t.name == "call_mcp_tool")
        return await run_tool(call_tool, {"tool": "get_pr"}, _ctx())

    assert await call() == [
        TextPart("x" * 50),
        ImagePart(data=PNG, mime_type="image/png"),
    ]
    # Text over the server's cap: the result degrades to the truncated text.
    capped = await call(max_output_chars=40)
    assert isinstance(capped, str) and "truncated" in capped


async def test_deferred_name_clash_between_servers_raises() -> None:
    a = await _loaded(FakeSession(pages=[_page([_tool("echo")], None)]), defer=True)
    b = await _loaded(FakeSession(pages=[_page([_tool("echo")], None)]), defer=True)
    with pytest.raises(UserError, match="name clash"):
        await MCP(a, b).setup(_ctx())


async def test_deferred_name_clash_with_exposed_raises() -> None:
    deferred = await _loaded(
        FakeSession(pages=[_page([_tool("echo")], None)]), defer=True
    )
    exposed = await _loaded(FakeSession(pages=[_page([_tool("echo")], None)]))
    with pytest.raises(UserError, match="clash with exposed"):
        await MCP(deferred, exposed).setup(_ctx())


def test_deferred_tools_over_nothing_is_nothing() -> None:
    assert deferred_tools([]) == ([], None)
    assert deferred_tools([("gh", []), (None, [])]) == ([], None)


async def test_deferred_tools_lists_only_servers_with_tools() -> None:
    conn = await _loaded(FakeSession(pages=_issue_pages()), prefix="gh")
    pair, note = deferred_tools([("empty", []), ("gh", conn.tools())])
    assert [t.name for t in pair] == ["search_mcp_tools", "call_mcp_tool"]
    assert note is not None and "gh (3 tools)" in note and "empty" not in note


def _flaky(retries: int | None) -> tuple[Tool, list[int]]:
    attempts: list[int] = []

    async def invoke(args: dict[str, Any], ctx: RunContext[Any]) -> str:
        attempts.append(1)
        raise RuntimeError("connection lost")

    target = Tool(
        name="push",
        description="",
        parameters={"type": "object", "properties": {}},
        invoke=invoke,
        retries=retries,
    )
    return target, attempts


@pytest.mark.parametrize(
    ("target_retries", "expected"),
    [(0, 1), (2, 3), (None, 2)],  # None: the agent's default (1) applies, once
)
async def test_call_retries_once_by_the_targets_rule(
    target_retries: int | None, expected: int
) -> None:
    target, attempts = _flaky(target_retries)
    (_, call_tool), _ = deferred_tools([(None, [target])])
    agent = SimpleNamespace(default_tool_retries=1, default_tool_timeout=None)
    ctx = RunContext(deps=None, entries=[], agent=agent)  # type: ignore[arg-type]
    with pytest.raises(RuntimeError):
        # As the runner calls it: with the agent's default retries.
        await run_tool(call_tool, {"tool": "push"}, ctx, default_retries=1)
    assert len(attempts) == expected


async def test_defer_flag_flows_from_server_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_open(self: MCPConnection) -> None:
        self._session = FakeSession(pages=[_page([_tool("echo")], None)])

    monkeypatch.setattr(MCPConnection, "_open_session", fake_open)
    conn = await _FakeServer(defer=True).open()
    assert conn.defer is True


# --------------------------------------------------------------------------- #
# Server instructions
# --------------------------------------------------------------------------- #
async def _told(text: str | None, **kwargs: Any) -> MCPConnection:
    conn = await _loaded(FakeSession(pages=[_page([_tool("t")], None)]), **kwargs)
    conn.instructions = text
    return conn


async def test_each_servers_instructions_join_the_prompt_in_server_order() -> None:
    plugin = MCP(
        await _told("Zebra first.", prefix="zoo"),
        await _told(None, prefix="quiet"),
        await _told("Call me plainly.", prefix="gh", defer=True),
        await _told("No name, still heard."),
    )
    inst = await plugin.setup(_ctx())
    assert inst.instructions is not None
    told, listed = inst.instructions.split("\n\n## Deferred MCP tools\n")
    # The servers' own order, not their names': the prefix stays the same
    # from run to run, and so does the provider's cache of it.
    assert told == (
        'Instructions from MCP server "zoo":\nZebra first.\n\n'
        'Instructions from MCP server "gh":\nCall me plainly.\n\n'
        "Instructions from an unnamed MCP server:\nNo name, still heard."
    )
    assert "gh (1 tools): gh__t" in listed


async def test_a_server_without_instructions_adds_nothing() -> None:
    inst = await MCP(await _told(None)).setup(_ctx())
    assert inst.instructions is None


# --------------------------------------------------------------------------- #
# Real SDK round trip (CI runs this file on both mcp 1.x and 2.x)
# --------------------------------------------------------------------------- #
async def test_stdio_round_trip_through_the_installed_sdk() -> None:
    script = Path(__file__).with_name("mcp_stub_server.py")
    server = MCPServerStdio(command=sys.executable, args=[str(script)], name="stub")
    async with server.session() as conn:
        tools = {t.name: t for t in conn.tools()}
        assert list(tools) == ["stub__add", "stub__fail", "stub__pic"]
        assert tools["stub__add"].parameters["required"] == ["a", "b"]
        ctx = _ctx()

        async def call(name: str, args: dict[str, Any]) -> str:
            tool = tools[name]
            return await render_tool_result(tool, await run_tool(tool, args, ctx), ctx)

        assert await call("stub__add", {"a": 2, "b": 3}) == "5"
        assert await call("stub__fail", {}) == "[tool error] boom"
        assert await run_tool(tools["stub__pic"], {}, ctx) == [
            ImagePart(data=PNG, mime_type="image/png")
        ]


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ([], None),
        (["--instructions=  Add with add.\n"], "Add with add."),
        (["--instructions= \n "], None),
    ],
)
async def test_the_handshakes_instructions_are_kept(
    args: list[str], expected: str | None
) -> None:
    script = Path(__file__).with_name("mcp_stub_server.py")
    server = MCPServerStdio(command=sys.executable, args=[str(script), *args])
    async with server.session() as conn:
        assert conn.instructions == expected


async def test_a_run_outlives_a_stdio_server_that_dies_mid_call() -> None:
    """The dead call and the ones after it are tool errors the model reads.
    The run is not cancelled: nothing closes the transport from a tool's task."""
    from lovia import Agent, Runner
    from lovia.testing import ScriptedProvider, call, text
    from lovia.transcript import ToolResultEntry

    script = Path(__file__).with_name("mcp_stub_server.py")
    server = MCPServerStdio(command=sys.executable, args=[str(script)])
    provider = ScriptedProvider(
        [
            call("add", {"a": 2, "b": 3}, call_id="c1"),
            call("fail", {"die": True}, call_id="c2"),
            call("add", {"a": 1, "b": 1}, call_id="c3"),
            text("done"),
        ]
    )
    agent = Agent(name="a", model=provider, plugins=[MCP(server)])

    result = await asyncio.wait_for(Runner.run(agent, "go"), timeout=30)

    assert result.output == "done"
    outputs = {
        e.call_id: (e.output, e.is_error)
        for e in result.entries
        if isinstance(e, ToolResultEntry)
    }
    assert outputs["c1"] == ("5", False)
    assert outputs["c2"][1]
    # The server stays gone for the rest of the run.
    assert outputs["c3"][1] and "may or may not have taken effect" in outputs["c3"][0]


async def test_a_servers_progress_notifications_become_progress_events() -> None:
    from lovia import Agent, Runner, events
    from lovia.testing import ScriptedProvider, call, text

    script = Path(__file__).with_name("mcp_stub_server.py")
    server = MCPServerStdio(command=sys.executable, args=[str(script)])
    provider = ScriptedProvider(
        [call("add", {"a": 2, "b": 3, "progress": True}, call_id="c1"), text("done")]
    )
    agent = Agent(name="a", model=provider, plugins=[MCP(server)])

    async def run() -> list[events.Event]:
        return [ev async for ev in Runner.stream(agent, "go")]

    seen = await asyncio.wait_for(run(), timeout=30)

    progress = [ev for ev in seen if isinstance(ev, events.ToolCallProgress)]
    assert [(p.call.id, p.message, p.progress, p.total) for p in progress] == [
        ("c1", "halfway", 1, 2)
    ]
    kinds = [type(ev).__name__ for ev in seen if isinstance(ev, events.ToolEvent)]
    assert kinds == ["ToolCallStarted", "ToolCallProgress", "ToolCallCompleted"]


async def test_no_progress_is_asked_for_outside_a_run() -> None:
    session = FakeSession(pages=[_page([_tool("echo")], None)])
    conn = await _loaded(session)
    tool = conn.tools()[0]
    await run_tool(tool, {}, _ctx())  # a tool call made by hand, not by a run
    await conn.call("echo", {})
    assert session.progress_callbacks == [None, None]


async def test_a_stdio_server_starts_in_its_cwd() -> None:
    script = Path(__file__).with_name("mcp_stub_server.py")
    # Named relative to the directory it is told to start in.
    server = MCPServerStdio(
        command=sys.executable, args=[script.name], cwd=str(script.parent), name="stub"
    )
    async with server.session() as conn:
        assert [t.name for t in conn.tools()][0] == "stub__add"


async def test_a_connection_closes_from_any_task() -> None:
    # The SDK's task scopes are left by the task that entered them, whichever
    # task asks for the close: the one that opened it is not cancelled for it.
    script = Path(__file__).with_name("mcp_stub_server.py")
    conn = await MCPServerStdio(command=sys.executable, args=[str(script)]).open()
    await asyncio.wait_for(asyncio.create_task(conn.close()), timeout=10)
    await asyncio.sleep(0.2)  # a cancel aimed at this task would land here
    with pytest.raises(MCPError, match="closed"):
        await conn.call("add", {"a": 1, "b": 2})
    await conn.close()  # again: waits on the same, finished teardown


async def test_a_close_cut_short_still_lets_the_next_one_wait() -> None:
    script = Path(__file__).with_name("mcp_stub_server.py")
    conn = await MCPServerStdio(command=sys.executable, args=[str(script)]).open()
    first = asyncio.create_task(conn.close())
    await asyncio.sleep(0)
    first.cancel()  # its caller gives up; the teardown goes on
    await asyncio.gather(first, return_exceptions=True)
    await asyncio.wait_for(conn.close(), timeout=10)
    assert conn._holder is not None and conn._holder.done()


async def test_a_failed_handshake_reaches_the_opener_as_raised() -> None:
    # Unwound without it: not wrapped by the SDK's task groups on the way out.
    class Refused(Exception):
        pass

    from mcp import ClientSession

    async def refuse(self: Any) -> Any:
        raise Refused("handshake refused")

    script = Path(__file__).with_name("mcp_stub_server.py")
    server = MCPServerStdio(command=sys.executable, args=[str(script)])
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(ClientSession, "initialize", refuse)
        with pytest.raises(Refused):
            await server.open()


async def test_a_run_dropped_mid_call_leaves_its_caller_running() -> None:
    # A bare break, then the handle is dropped: the run is torn down from a
    # finalizer's task (#804). Neither its MCP connection nor its tracer may
    # cancel or fail the task that was reading it.
    import gc
    import logging
    from dataclasses import replace

    from lovia import Agent, Runner, events, tool
    from lovia.testing import ScriptedProvider, call, text
    from lovia.tools import progress_reporter
    from lovia.tracing import ConsoleTracer

    stopped = asyncio.Event()

    @tool
    async def slow() -> str:
        progress_reporter()("working")
        try:
            await asyncio.sleep(60)
        finally:
            stopped.set()
        return "never"

    script = Path(__file__).with_name("mcp_stub_server.py")
    agent = Agent(
        name="a",
        model=ScriptedProvider([call("slow", {}), text("done")]),
        tools=[replace(slow, parallel=False)],
        plugins=[MCP(MCPServerStdio(command=sys.executable, args=[str(script)]))],
    )
    errors: list[object] = []
    loop = asyncio.get_running_loop()
    loop.set_exception_handler(lambda _loop, context: errors.append(context))
    try:
        tracer = ConsoleTracer(logger=logging.getLogger("lovia.test.dropped"))
        handle = Runner.stream(agent, "go", tracer=tracer)
        async for ev in handle:
            if isinstance(ev, events.ToolCallProgress):
                break
        del handle
        gc.collect()
        await asyncio.wait_for(stopped.wait(), timeout=10)  # torn down all the same
        for _ in range(100):  # the rest of the teardown, the transport's included
            if len(asyncio.all_tasks()) == 1:
                break
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.2)  # a cancel aimed at this task would land here
        left = [
            t.get_name() for t in asyncio.all_tasks() if t is not asyncio.current_task()
        ]
    finally:
        loop.set_exception_handler(None)
    assert left == []  # the server's holder too: the connection was closed
    assert errors == []


# --------------------------------------------------------------------------- #
# Elicitation: the server asks the user in the middle of a call
# --------------------------------------------------------------------------- #
FORM: dict[str, Any] = {
    "mode": "form",
    "message": "Which version?",
    "requestedSchema": {
        "type": "object",
        "properties": {"version": {"type": "string"}},
        "required": ["version"],
    },
}
LINK: dict[str, Any] = {
    "mode": "url",
    "message": "Sign in first.",
    "url": "https://example.com/connect",
    "elicitationId": "7",
}


def _asking(handler: ElicitationHandler | None, **kwargs: Any) -> MCPServerStdio:
    script = Path(__file__).with_name("mcp_stub_server.py")
    return MCPServerStdio(
        command=sys.executable,
        args=[str(script)],
        name="stub",
        elicitation=handler,
        **kwargs,
    )


def _run_ctx(run_id: str) -> RunContext[Any]:
    return RunContext(deps=None, entries=[], agent=None, run_id=run_id)  # type: ignore[arg-type]


async def _said(
    conn: MCPConnection, args: dict[str, Any], ctx: RunContext[Any] | None = None
) -> Any:
    """What the stub answered a call with, which it gives as JSON."""
    result = await asyncio.wait_for(conn._call("add", args, ctx), timeout=20)
    return json.loads(result.content[0].text)


async def test_the_server_is_told_it_may_ask_only_with_a_handler() -> None:
    async def ask(request: Elicitation, ctx: RunContext[Any] | None) -> str:
        return "decline"

    async with _asking(None).session() as conn:
        assert await _said(conn, {"caps": True}) is None
    async with _asking(ask).session() as conn:
        assert await _said(conn, {"caps": True}) is not None


@pytest.mark.parametrize(
    ("answer", "told"),
    [
        ({"version": "1.2"}, {"action": "accept", "content": {"version": "1.2"}}),
        ("decline", {"action": "decline"}),
        ("cancel", {"action": "cancel"}),
    ],
)
async def test_the_handlers_answer_reaches_the_server(
    answer: Any, told: dict[str, Any]
) -> None:
    asked: list[tuple[Elicitation, Any]] = []

    async def ask(request: Elicitation, ctx: RunContext[Any] | None) -> Any:
        asked.append((request, ctx))
        return answer

    async with _asking(ask).session() as conn:
        assert await _said(conn, {"elicit": FORM}) == told
    # A call made by hand has no run.
    assert asked == [
        (Elicitation("stub", "Which version?", FORM["requestedSchema"]), None)
    ]


async def test_a_link_reaches_the_handler_and_agreeing_sends_no_form() -> None:
    asked: list[Elicitation] = []

    async def ask(request: Elicitation, ctx: RunContext[Any] | None) -> dict[str, str]:
        asked.append(request)
        return {"ignored": "a link has no fields"}

    async with _asking(ask).session() as conn:
        assert await _said(conn, {"elicit": LINK}) == {"action": "accept"}
    assert asked == [
        Elicitation("stub", "Sign in first.", url="https://example.com/connect")
    ]


@pytest.mark.parametrize("defer", [False, True])
async def test_the_handler_gets_the_run_whose_call_asked(defer: bool) -> None:
    from lovia import Agent, Runner, tool
    from lovia.testing import ScriptedProvider, call, text
    from lovia.transcript import ToolResultEntry

    runs: list[str | None] = []

    async def ask(request: Elicitation, ctx: RunContext[Any] | None) -> dict[str, str]:
        runs.append(ctx.run_id if ctx is not None else None)
        return {"version": "2"}

    @tool
    async def whoami(ctx: RunContext[Any]) -> str:
        return ctx.run_id or ""

    args = {"a": 1, "b": 1, "elicit": FORM}
    asks = (
        call("call_mcp_tool", {"tool": "stub__add", "arguments": args}, call_id="c1")
        if defer
        else call("stub__add", args, call_id="c1")
    )
    agent = Agent(
        name="a",
        model=ScriptedProvider([asks, call("whoami", {}, call_id="c2"), text("done")]),
        tools=[whoami],
        plugins=[MCP(_asking(ask, defer=defer))],
    )

    result = await asyncio.wait_for(Runner.run(agent, "go"), timeout=30)

    outputs = {
        e.call_id: e.output for e in result.entries if isinstance(e, ToolResultEntry)
    }
    assert json.loads(str(outputs["c1"])) == {
        "action": "accept",
        "content": {"version": "2"},
    }
    assert runs == [outputs["c2"]] and runs[0]


@pytest.mark.parametrize(
    "broken", ["raises", "returns something else", "returns values out of shape"]
)
async def test_a_broken_handler_answers_cancel(
    broken: str, caplog: pytest.LogCaptureFixture
) -> None:
    async def ask(request: Elicitation, ctx: RunContext[Any] | None) -> Any:
        if broken == "raises":
            raise RuntimeError("no terminal")
        if broken == "returns values out of shape":
            return {"version": {"major": 1}}
        return ["1.2"]

    with caplog.at_level("WARNING", logger="lovia.plugins.mcp"):
        async with _asking(ask).session() as conn:
            assert await _said(conn, {"elicit": FORM}) == {"action": "cancel"}
    assert "answered 'cancel'" in caplog.text


async def test_a_call_that_ends_takes_its_question_with_it() -> None:
    started, cancelled = asyncio.Event(), asyncio.Event()

    async def never(request: Elicitation, ctx: RunContext[Any] | None) -> str:
        started.set()
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return "decline"

    async with _asking(never).session() as conn:
        asking = asyncio.create_task(conn.call("add", {"elicit": FORM}))
        await asyncio.wait_for(started.wait(), timeout=20)
        asking.cancel()  # a stop, or the tool's timeout
        with pytest.raises(asyncio.CancelledError):
            await asking
        await asyncio.wait_for(cancelled.wait(), timeout=5)
        # The connection is not left waiting for an answer nobody will give.
        assert await _said(conn, {"last": True}) is None
        assert conn._in_flight == []


async def test_a_question_outside_any_call_is_not_put_to_the_user(
    caplog: pytest.LogCaptureFixture,
) -> None:
    asked: list[Elicitation] = []

    async def ask(request: Elicitation, ctx: RunContext[Any] | None) -> str:
        asked.append(request)
        return "decline"

    with caplog.at_level("INFO", logger="lovia.plugins.mcp"):
        async with _asking(ask).session() as conn:
            await conn.call("add", {"a": 1, "b": 1, "elicit_after": FORM})
            # The stub asks once that call is answered, with none under way.
            for _ in range(200):
                if "outside a tool call" in caplog.text:
                    break
                await asyncio.sleep(0.05)
            assert await _said(conn, {"last": True}) == {"action": "cancel"}
    assert asked == []


@pytest.mark.parametrize(
    ("other", "told"),
    [
        ("r1", {"action": "accept", "content": {"version": "3"}}),
        ("r2", {"action": "cancel"}),
    ],
)
async def test_calls_of_one_run_may_be_asked_for_but_not_of_several(
    other: str, told: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    runs: list[str | None] = []

    async def ask(request: Elicitation, ctx: RunContext[Any] | None) -> dict[str, str]:
        runs.append(ctx.run_id if ctx is not None else None)
        return {"version": "3"}

    with caplog.at_level("WARNING", logger="lovia.plugins.mcp"):
        async with _asking(ask).session() as conn:
            # The stub asks half a second in: the second call is under way by
            # then, on the same connection.
            first = asyncio.create_task(
                _said(conn, {"wait": 0.5, "elicit": FORM}, _run_ctx("r1"))
            )
            await asyncio.sleep(0.1)
            second = asyncio.create_task(
                conn._call("add", {"a": 1, "b": 1}, _run_ctx(other))
            )
            assert await first == told
            await asyncio.wait_for(second, timeout=20)
    assert runs == (["r1"] if other == "r1" else [])
    assert ("several runs" in caplog.text) == (other == "r2")


async def test_a_call_refused_for_a_link_says_so_without_a_handler() -> None:
    async with _asking(None).session() as conn:
        with pytest.raises(MCPError) as failed:
            await conn.call("add", {"link": LINK["url"]})
    assert "needs the user to open a link" in str(failed.value)
    assert "elicitation=" in (failed.value.hint or "")
    assert LINK["url"] not in str(failed.value)


@pytest.mark.parametrize(
    ("answer", "expected", "hint"),
    [
        ({}, "waiting for the user to finish", "Call the tool again"),
        ("decline", "they did not", None),
    ],
)
async def test_a_call_refused_for_a_link_shows_it_and_tells_the_model_what_came(
    answer: Any, expected: str, hint: str | None
) -> None:
    asked: list[tuple[Elicitation, Any]] = []

    async def ask(request: Elicitation, ctx: RunContext[Any] | None) -> Any:
        asked.append((request, ctx))
        return answer

    ctx = _run_ctx("r1")
    async with _asking(ask).session() as conn:
        with pytest.raises(MCPError) as failed:
            await conn._call("add", {"link": LINK["url"]}, ctx)
    assert asked == [(Elicitation("stub", "Sign in first.", url=LINK["url"]), ctx)]
    assert expected in str(failed.value)
    assert (hint or "") in (failed.value.hint or "")
    assert (failed.value.hint is None) == (hint is None)
    # The link is the user's to open: the model is told only what to do next.
    assert LINK["url"] not in str(failed.value)
