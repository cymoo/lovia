"""Settings → MCP: the pasted JSON, masked secrets, the API, and a run that
starts without a server it could not reach."""

from __future__ import annotations

import json
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any, Iterator

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("mcp")

from fastapi.testclient import TestClient  # noqa: E402

from lovia.testing import ScriptedProvider, text  # noqa: E402
from lovia.web import create_app  # noqa: E402
from lovia.web.builder import Deployment  # noqa: E402
from lovia.web.config import (
    AssistantConfig,
    ConfigRuntime,
    LoadedConfig,
    WebConfig,
    storage,
)  # noqa: E402
from lovia.web.config import models as models_module  # noqa: E402
from lovia.web.config.models import ModelRuntime  # noqa: E402
from lovia.web.config.mcp import (  # noqa: E402
    fill_server,
    mask,
    parse_servers,
    restore_secrets,
    spec_of,
)
from lovia.web.config.schema import MCPServerConfig  # noqa: E402
from lovia.web.mcp import SettingsMCP, describe, server_for  # noqa: E402
from lovia.web.store import ChatStore  # noqa: E402

STUB = str(Path(__file__).parents[1] / "plugins" / "mcp_stub_server.py")
TOKEN = "ghp_0123456789abcdef"


def _stub(name: str = "stub") -> dict[str, Any]:
    return {"command": sys.executable, "args": [STUB], "env": {"TOKEN": TOKEN}}


# ----------------------------------------------------------- the JSON in -


def test_takes_the_document_or_its_inside_in_the_shapes_clients_write() -> None:
    doc = {
        "mcpServers": {
            "fs": {"command": "npx", "args": ["-y", "server-fs", "/tmp"]},
            "web": {
                "type": "http",
                "url": "https://mcp.example/mcp",
                "headers": {"A": "b"},
            },
            "gem": {"httpUrl": "https://g.example/mcp"},
            "off": {
                "command": "uvx",
                "args": ["x"],
                "disabled": True,
                "env": {"PORT": 3000},
            },
        }
    }
    servers = {s.name: s for s in parse_servers(doc)}
    assert servers["fs"].transport == "stdio" and servers["fs"].args == [
        "-y",
        "server-fs",
        "/tmp",
    ]
    assert (servers["web"].transport, servers["web"].headers) == ("http", {"A": "b"})
    assert servers["gem"].url == "https://g.example/mcp"
    assert servers["off"].enabled is False and servers["off"].env == {"PORT": "3000"}
    assert [s.name for s in parse_servers(doc["mcpServers"])] == [
        "fs",
        "web",
        "gem",
        "off",
    ]


@pytest.mark.parametrize(
    ("doc", "says"),
    [
        ({"command": "npx"}, "name the server"),
        (
            {"x": {"type": "sse", "url": "https://a/sse"}},
            "SSE transport is not supported",
        ),
        ({"x": {"command": "a", "url": "https://a"}}, "either a command or a url"),
        ({"x": {}}, "either a command or a url"),
        ({"x": {"url": "ftp://a"}}, "http(s)"),
        ({"x": {"url": "https://a", "env": {"K": "v"}}}, "go with a command"),
        ({"x y": {"command": "a"}}, "letters, digits"),
        ({"x": {"command": "a", "args": "-y"}}, "list of strings"),
        ({"x": {"command": "a", "trustEnv": True}}, "trustEnv goes with a url"),
        ({"x": {"url": "https://a", "trustEnv": "yes"}}, "true or false"),
        ({}, "no servers"),
        ([], "expected an object"),
    ],
)
def test_says_what_is_wrong_with_a_document(doc: Any, says: str) -> None:
    with pytest.raises(ValueError, match=says.replace("(", r"\(").replace(")", r"\)")):
        parse_servers(doc)


def test_trust_env_is_kept_per_server_and_reaches_the_connection() -> None:
    doc = {
        "out": {"url": "https://mcp.public.example/mcp", "trustEnv": True},
        "in": {"url": "https://mcp.corp.example/mcp"},
    }
    servers = {s.name: s for s in parse_servers(doc)}
    assert servers["out"].trust_env is True and servers["in"].trust_env is None
    # Written back only where it was said, so the default stays the default.
    assert spec_of(servers["out"])["trustEnv"] is True
    assert "trustEnv" not in spec_of(servers["in"])
    assert server_for(servers["out"]).trust_env is True


def test_defer_is_kept_per_server_and_written_back_only_when_on() -> None:
    servers = {
        s.name: s
        for s in parse_servers({"big": {**_stub(), "defer": True}, "small": _stub()})
    }
    assert servers["big"].defer is True and servers["small"].defer is False
    assert spec_of(servers["big"])["defer"] is True
    assert "defer" not in spec_of(servers["small"])
    with pytest.raises(ValueError, match="defer must be true or false"):
        parse_servers({"x": {**_stub(), "defer": "yes"}})


def test_a_failed_connection_says_whether_a_proxy_was_in_the_way(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.corp:8080")
    monkeypatch.setenv("NO_PROXY", "")
    monkeypatch.delenv("LOVIA_HTTP_TRUST_ENV", raising=False)
    # Unset, it goes through the proxy, as Settings → General does by default.
    on = MCPServerConfig(name="gw", url="https://mcp.corp.example/mcp")
    off = on.model_copy(update={"trust_env": False})
    assert "skipped the proxy proxy.corp:8080" in describe(TimeoutError(), 5, off)
    said = describe(RuntimeError("Server returned an error response"), 5, on)
    assert said.startswith("RuntimeError: Server returned an error response.")
    assert "turn the System proxy setting off" in said


def test_a_redirect_to_another_host_is_a_filtering_proxy() -> None:
    cfg = MCPServerConfig(name="search", url="https://mcp.parallel.ai/mcp")
    # mcp 2.x, behind a TLS-inspecting proxy that sends blocked sites to its
    # own warning page.
    warned = RuntimeError(
        "Redirect to http://10.0.0.5:8080/proxycontrolwarn/x.html not followed: "
        "it would downgrade this HTTPS endpoint to plain HTTP."
    )
    said = describe(warned, 5, cfg)
    assert said.startswith(
        "The request to mcp.parallel.ai was redirected to 10.0.0.5, and not followed."
    )
    assert "filters sites" in said
    assert "downgrade" not in said
    # A redirect within the server's own host keeps the SDK's words.
    own = RuntimeError("Redirect to http://mcp.parallel.ai/mcp/ not followed: …")
    assert describe(own, 5, cfg).startswith("RuntimeError: Redirect to")


def test_secrets_go_out_masked_and_come_back_as_they_were() -> None:
    stored = MCPServerConfig(
        name="gh", command="npx", env={"TOKEN": TOKEN, "SHORT": "abc", "GONE": "x" * 20}
    )
    out = spec_of(stored)
    assert out["env"] == {"TOKEN": mask(TOKEN), "SHORT": "…", "GONE": mask("x" * 20)}
    assert TOKEN not in json.dumps(out)
    # Untouched masks keep what is stored; "" removes; new text replaces.
    edited = parse_servers(
        {"gh": {**out, "env": {"TOKEN": mask(TOKEN), "SHORT": "new", "GONE": ""}}}
    )[0]
    assert restore_secrets(edited, stored).env == {"TOKEN": TOKEN, "SHORT": "new"}
    # A mask with nothing behind it — moved to another key, or a new server —
    # is refused, never saved as the placeholder.
    moved = parse_servers({"gh": {"command": "npx", "env": {"OTHER": mask(TOKEN)}}})[0]
    with pytest.raises(ValueError, match="env.OTHER is still a masked value"):
        restore_secrets(moved, stored)
    with pytest.raises(ValueError, match="masked"):
        restore_secrets(parse_servers({"gh": out})[0], None)


def test_variables_are_filled_in_and_shown_as_written() -> None:
    (server,) = parse_servers(
        {
            "web": {
                "type": "http",
                "url": "https://${HOST:-mcp.example}/mcp",
                "headers": {"x-auth-token": "${MY_TOKEN}", "Plain": TOKEN},
            }
        }
    )
    filled = fill_server(server, {"MY_TOKEN": "t0k"})
    assert filled.url == "https://mcp.example/mcp"
    assert filled.headers == {"x-auth-token": "t0k", "Plain": TOKEN}
    # What is kept and shown is the reference; a value is still masked.
    assert server.headers["x-auth-token"] == "${MY_TOKEN}"
    out = spec_of(server)
    assert out["headers"] == {"x-auth-token": "${MY_TOKEN}", "Plain": mask(TOKEN)}
    edited = parse_servers({"web": out})[0]
    assert restore_secrets(edited, server).headers == server.headers
    with pytest.raises(ValueError, match="the variable MY_TOKEN is not set"):
        fill_server(server, {})
    stdio = MCPServerConfig(
        name="s", command="${PY}", args=["${A}"], env={"K": "${A}"}, cwd="${D}"
    )
    filled = fill_server(stdio, {"PY": "python", "A": "a", "D": "/d"})
    assert (filled.command, filled.args, filled.env, filled.cwd) == (
        "python",
        ["a"],
        {"K": "a"},
        "/d",
    )


# ---------------------------------------------------------------- the API -


class RecordingProvider(ScriptedProvider):
    """Answers like ScriptedProvider and remembers the tools each call got."""

    def __init__(self) -> None:
        super().__init__([text("ok") for _ in range(20)])
        self.tools_seen: list[list[str]] = []

    def stream(self, entries: Any, *, tools: Any = None, **kw: Any) -> Any:
        self.tools_seen.append(
            [
                t["function"]["name"] if "function" in t else t["name"]
                for t in tools or []
            ]
        )
        return super().stream(entries, tools=tools, **kw)


@pytest.fixture
def served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Iterator[tuple[TestClient, ConfigRuntime, RecordingProvider]]:
    monkeypatch.chdir(tmp_path)
    provider = RecordingProvider()
    monkeypatch.setattr(models_module, "provider_from_string", lambda *a, **k: provider)
    path = storage.config_path(tmp_path / "home")
    config = WebConfig(
        assistant=AssistantConfig(memory=False, subagents=False, followups=False)
    )
    loaded = LoadedConfig(config, path, storage.display_path(path), exists=False)
    runtime = ConfigRuntime(
        deployment=Deployment(), loaded=loaded, store=ChatStore.in_memory()
    )
    app = create_app({}, store=runtime.store, config_runtime=runtime, titles=False)
    with TestClient(app, base_url="http://localhost") as client:
        res = client.post(
            "/api/config/models",
            json={"model": "m", "base_url": "https://gw.example/v1", "api_key": "k"},
        )
        assert res.status_code == 201, res.text
        yield client, runtime, provider


def _servers(client: TestClient) -> dict[str, dict[str, Any]]:
    return {s["name"]: s for s in client.get("/api/config").json()["mcp"]["servers"]}


def test_add_edit_toggle_delete_keep_secrets_out_of_the_page(served, tmp_path) -> None:
    client, runtime, _ = served
    res = client.post(
        "/api/config/mcp", json={"document": {"mcpServers": {"stub": _stub()}}}
    )
    assert res.status_code == 201, res.text
    shown = _servers(client)["stub"]
    assert shown["spec"]["env"] == {"TOKEN": mask(TOKEN)} and shown["status"] is None
    assert TOKEN not in client.get("/api/config").text
    saved = json.loads((tmp_path / "home" / "config.json").read_text())
    assert saved["mcp"][0]["env"] == {"TOKEN": TOKEN}  # the real value, on disk only

    again = client.post("/api/config/mcp", json={"document": {"stub": _stub()}})
    assert (again.status_code, again.json()["detail"]["code"]) == (
        409,
        "mcp_server_exists",
    )

    # An edit sent back with the mask keeps the token; a rename moves it along.
    spec = {**shown["spec"], "args": [STUB, "--x"]}
    res = client.put(
        "/api/config/mcp/stub", json={"document": {"mcpServers": {"tools": spec}}}
    )
    assert res.status_code == 200, res.text
    (server,) = runtime.config.mcp
    assert (server.name, server.args, server.env) == (
        "tools",
        [STUB, "--x"],
        {"TOKEN": TOKEN},
    )

    res = client.put("/api/config/mcp/tools/enabled", json={"enabled": False})
    assert _servers(client)["tools"]["enabled"] is False
    assert client.delete("/api/config/mcp/tools").status_code == 200
    assert runtime.config.mcp == []
    missing = client.delete("/api/config/mcp/tools")
    assert (missing.status_code, missing.json()["detail"]["code"]) == (
        404,
        "mcp_server_not_found",
    )


@pytest.mark.parametrize(
    "lock", [{"readonly": True}, {"workspace": None}], ids=["readonly", "no-workspace"]
)
def test_a_locked_server_adds_no_command_and_keeps_its_own(
    served, monkeypatch: pytest.MonkeyPatch, lock: dict[str, Any]
) -> None:
    client, runtime, _ = served
    res = client.post("/api/config/mcp", json={"document": {"stub": _stub()}})
    assert res.status_code == 201, res.text
    monkeypatch.setattr(runtime, "deployment", replace(runtime.deployment, **lock))
    flag = "--readonly" if "readonly" in lock else "--no-workspace"
    spec = _servers(client)["stub"]["spec"]
    for res in (
        client.post("/api/config/mcp", json={"document": {"new": _stub()}}),
        # A test starts the command without saving it.
        client.post("/api/config/mcp/test", json={"document": {"new": _stub()}}),
        client.put(
            "/api/config/mcp/stub",
            json={"document": {"stub": {**spec, "args": [STUB, "--x"]}}},
        ),
    ):
        detail = res.json()["detail"]
        assert (res.status_code, detail["code"], detail["hint"]) == (
            403,
            "workspace_locked",
            f"started with {flag}",
        )
    # What the operator configured stays theirs; a URL runs nothing here.
    renamed = client.put("/api/config/mcp/stub", json={"document": {"tools": spec}})
    assert renamed.status_code == 200, renamed.text
    off = client.put("/api/config/mcp/tools/enabled", json={"enabled": False})
    assert off.status_code == 200
    web = {"url": "https://mcp.example/mcp", "enabled": False}
    assert (
        client.post("/api/config/mcp", json={"document": {"web": web}}).status_code
        == 201
    )
    assert client.delete("/api/config/mcp/tools").status_code == 200
    assert [s.name for s in runtime.config.mcp] == ["web"]


def test_secrets_are_shown_only_when_asked_and_only_to_a_local_origin(served) -> None:
    client, _, _ = served
    doc = {
        "mcpServers": {
            "stub": _stub(),
            "web": {
                "url": "https://a/mcp",
                "headers": {"Authorization": "Bearer " + TOKEN},
            },
        }
    }
    assert client.post("/api/config/mcp", json={"document": doc}).status_code == 201

    assert client.get("/api/config/mcp/stub/secrets").json() == {
        "env": {"TOKEN": TOKEN},
        "headers": {},
    }
    assert client.get("/api/config/mcp/web/secrets").json()["headers"] == {
        "Authorization": "Bearer " + TOKEN
    }
    # A page rebound to this server's address must not read them.
    rebound = client.get(
        "/api/config/mcp/stub/secrets", headers={"host": "evil.example"}
    )
    assert (rebound.status_code, rebound.json()["detail"]["code"]) == (
        403,
        "local_origin_required",
    )
    missing = client.get("/api/config/mcp/nope/secrets")
    assert missing.status_code == 404


def test_a_bad_document_is_refused_with_why(served) -> None:
    client, runtime, _ = served
    res = client.post(
        "/api/config/mcp", json={"document": {"x": {"type": "sse", "url": "https://a"}}}
    )
    assert res.status_code == 400 and "SSE" in res.json()["detail"]["message"]
    assert runtime.config.mcp == []


def test_writes_need_a_local_origin(served) -> None:
    client, _, _ = served
    res = client.post(
        "/api/config/mcp/test",
        json={"document": {"x": {"command": "echo"}}},
        headers={"host": "evil.example"},
    )
    assert (res.status_code, res.json()["detail"]["code"]) == (
        403,
        "local_origin_required",
    )


def test_testing_a_saved_server_records_its_last_connection(served) -> None:
    client, _, _ = served
    client.post(
        "/api/config/mcp",
        json={"document": {"stub": _stub(), "nope": {"command": "no-such-cmd-xyz"}}},
    )
    ok = client.post("/api/config/mcp/test", json={"name": "stub"}).json()["results"]
    assert ok[0]["ok"] is True and ok[0]["tools"] == ["add", "fail", "pic"]
    bad = client.post("/api/config/mcp/test", json={"name": "nope"}).json()["results"]
    assert bad[0]["ok"] is False and "command not found" in bad[0]["error"]
    servers = _servers(client)
    assert servers["stub"]["status"]["tools"] == ["add", "fail", "pic"]
    assert servers["nope"]["status"]["ok"] is False
    # An unsaved edit tests with the saved secrets behind its masks, and is
    # not anyone's last connection.
    spec = servers["stub"]["spec"]
    res = client.post(
        "/api/config/mcp/test", json={"document": {"stub": spec}, "original": "stub"}
    )
    assert res.json()["results"][0]["ok"] is True


def test_a_saved_servers_variables_are_filled_in_as_it_connects(
    served, monkeypatch
) -> None:
    client, _, provider = served
    var = {**_stub(), "command": "${LOVIA_TEST_PY}"}
    client.post("/api/config/mcp", json={"document": {"var": var}})
    assert _servers(client)["var"]["spec"]["command"] == "${LOVIA_TEST_PY}"
    # Unset: it does not connect, and says which variable.
    monkeypatch.delenv("LOVIA_TEST_PY", raising=False)
    bad = client.post("/api/config/mcp/test", json={"name": "var"}).json()["results"]
    assert "the variable LOVIA_TEST_PY is not set" in bad[0]["error"]
    unsaved = {"document": {"var": {**_stub(), "command": "${LOVIA_TEST_PY}"}}}
    res = client.post("/api/config/mcp/test", json=unsaved).json()["results"]
    assert res[0]["ok"] is False
    # Set: the test and a run both connect with it filled in.
    monkeypatch.setenv("LOVIA_TEST_PY", sys.executable)
    ok = client.post("/api/config/mcp/test", json={"name": "var"}).json()["results"]
    assert ok[0]["ok"] is True
    assert client.post("/api/config/mcp/test", json=unsaved).json()["results"][0]["ok"]
    assert client.post("/api/chat", json={"message": "hi"}).status_code == 200
    assert "var__add" in provider.tools_seen[-1]


def test_a_run_goes_on_without_a_server_it_cannot_reach(served) -> None:
    client, runtime, provider = served
    client.post(
        "/api/config/mcp",
        json={"document": {"stub": _stub(), "nope": {"command": "no-such-cmd-xyz"}}},
    )
    with client.stream("POST", "/api/chat/stream", json={"message": "hi"}) as res:
        frames = _sse("".join(res.iter_text()))
    names = [e for e, _ in frames]
    assert names[-1] == "run_completed"
    (notice,) = [d for e, d in frames if e == "mcp_unavailable"]
    assert notice["servers"][0]["name"] == "nope"
    assert "command not found" in notice["servers"][0]["error"]
    # The reachable server's tools reached the model; the other's did not.
    assert {"stub__add", "stub__fail", "stub__pic"} <= set(provider.tools_seen[-1])
    assert not any(t.startswith("nope__") for t in provider.tools_seen[-1])
    servers = _servers(client)
    assert servers["stub"]["status"]["ok"] and servers["nope"]["status"]["ok"] is False


def test_a_server_turned_off_is_not_started(served) -> None:
    client, runtime, provider = served
    client.post("/api/config/mcp", json={"document": {"stub": _stub()}})

    def offered() -> bool:
        assert client.post("/api/chat", json={"message": "hi"}).status_code == 200
        return "stub__add" in provider.tools_seen[-1]

    assert offered()
    client.put("/api/config/mcp/stub/enabled", json={"enabled": False})
    assert not offered()
    # The plugin still knows it: a chat's project may have it on for itself.
    agents, _ = runtime.build()
    (plugin,) = [p for p in agents["lovia"].plugins if isinstance(p, SettingsMCP)]
    assert [s.name for s in plugin.servers] == ["stub"]


def test_a_status_counts_for_the_server_as_it_was_tested(served) -> None:
    # An edit makes the last connection someone else's; on/off does not.
    client, runtime, _ = served
    client.post("/api/config/mcp", json={"document": {"stub": _stub()}})
    client.post("/api/config/mcp/test", json={"name": "stub"})
    assert _servers(client)["stub"]["status"]["ok"] is True
    client.put("/api/config/mcp/stub/enabled", json={"enabled": False})
    assert _servers(client)["stub"]["status"]["ok"] is True
    # Nor does defer: it changes what reaches the prompt, not the connection.
    spec = {**_servers(client)["stub"]["spec"], "defer": True}
    client.put("/api/config/mcp/stub", json={"document": {"stub": spec}})
    assert _servers(client)["stub"]["spec"]["defer"] is True
    assert _servers(client)["stub"]["status"]["ok"] is True
    spec = {**_servers(client)["stub"]["spec"], "args": [STUB, "--edited"]}
    client.put("/api/config/mcp/stub", json={"document": {"stub": spec}})
    assert _servers(client)["stub"]["status"] is None
    # A run on the agents from before the edit reports late: not shown either.
    from lovia.web.mcp import MCPStatus

    old = MCPServerConfig(
        name="stub", command=sys.executable, args=[STUB], env={"TOKEN": TOKEN}
    )
    runtime.mcp.record(old, MCPStatus(ok=False, at=0.0, error="old"))
    assert _servers(client)["stub"]["status"] is None


def test_testing_needs_no_writable_config(served, monkeypatch) -> None:
    client, runtime, _ = served
    client.post("/api/config/mcp", json={"document": {"stub": _stub()}})
    monkeypatch.setattr(ModelRuntime, "writable", property(lambda self: False))
    assert client.post("/api/config/mcp/test", json={"name": "stub"}).json()["results"][
        0
    ]["ok"]
    refused = client.put("/api/config/mcp/stub/enabled", json={"enabled": False})
    assert (refused.status_code, refused.json()["detail"]["code"]) == (
        409,
        "config_read_only",
    )


async def test_the_model_hears_which_servers_failed_but_not_their_words() -> None:
    from lovia.run_context import RunContext
    from lovia.web.mcp import MCPBook

    told: list[list[tuple[str, str]]] = []
    book = MCPBook(unavailable=lambda _ctx, failed: told.append(failed))
    servers = [
        MCPServerConfig(name="a", command="no-such-cmd-a"),
        MCPServerConfig(name="b", command="no-such-cmd-b"),
    ]
    inst = await SettingsMCP(servers, book).setup(
        RunContext(deps=None, entries=[], agent=None)
    )  # type: ignore[arg-type]
    assert inst.tools == []
    assert "a, b" in (inst.instructions or "") and "no-such-cmd" not in (
        inst.instructions or ""
    )
    # Said one by one, as each fails.
    assert [[n for n, _ in f] for f in told] == [["a"], ["b"]]


async def test_tools_ask_with_a_grant_unless_the_shell_runs_unasked() -> None:
    from types import SimpleNamespace

    from lovia.run_context import RunContext
    from lovia.web.mcp import MCPBook
    from lovia.workspace import WorkspacePolicy

    cfg = MCPServerConfig(name="stub", command=sys.executable, args=[STUB])
    inst = await SettingsMCP([cfg], MCPBook()).setup(
        RunContext(deps=None, entries=[], agent=None)  # type: ignore[arg-type]
    )
    try:
        add = next(t for t in inst.tools if t.name == "stub__add")

        def verdict(policy: WorkspacePolicy | None) -> tuple[str, tuple[str, ...]]:
            ws = None if policy is None else SimpleNamespace(policy=policy)
            ctx = RunContext(deps=None, entries=[], agent=None, workspace=ws)  # type: ignore[arg-type]
            v = add.decide({}, ctx)
            return v.action, v.scopes  # type: ignore[union-attr]

        assert verdict(WorkspacePolicy.trusted()) == ("allow", ())
        asked = ("ask", ("mcp:stub__add",))
        assert verdict(WorkspacePolicy.coding()) == asked
        assert verdict(WorkspacePolicy.readonly()) == asked
        assert verdict(None) == asked
    finally:
        assert inst.aclose is not None
        await inst.aclose()


async def test_a_deferred_server_is_searched_and_asks_as_its_tools() -> None:
    from types import SimpleNamespace

    from lovia.run_context import RunContext
    from lovia.web.mcp import MCPBook
    from lovia.workspace import WorkspacePolicy

    book = MCPBook()
    servers = [
        MCPServerConfig(name="big", command=sys.executable, args=[STUB], defer=True),
        MCPServerConfig(name="small", command=sys.executable, args=[STUB]),
        MCPServerConfig(name="gone", command="no-such-cmd", defer=True),
    ]
    inst = await SettingsMCP(servers, book).setup(
        RunContext(deps=None, entries=[], agent=None)  # type: ignore[arg-type]
    )
    try:
        names = {t.name for t in inst.tools}
        assert {"search_mcp_tools", "call_mcp_tool", "small__add"} <= names
        assert not any(n.startswith("big__") for n in names)
        note = inst.instructions or ""
        assert "## Deferred MCP tools" in note and "big__add" in note
        assert "small__add" not in note
        assert "could not be reached" in note and "gone" in note
        # Settings still lists the deferred server's tools.
        assert "add" in book.get(servers[0]).tools  # type: ignore[union-attr]

        call_tool = next(t for t in inst.tools if t.name == "call_mcp_tool")

        def verdict(policy: WorkspacePolicy) -> tuple[str, tuple[str, ...]]:
            ctx = RunContext(
                deps=None,
                entries=[],
                agent=None,
                workspace=SimpleNamespace(policy=policy),
            )  # type: ignore[arg-type]
            v = call_tool.decide({"tool": "big__add", "arguments": {}}, ctx)
            return v.action, v.scopes  # type: ignore[union-attr]

        assert verdict(WorkspacePolicy.coding()) == ("ask", ("mcp:big__add",))
        assert verdict(WorkspacePolicy.trusted()) == ("allow", ())
    finally:
        assert inst.aclose is not None
        await inst.aclose()


async def test_a_deferred_server_that_fails_leaves_only_the_failure_note() -> None:
    from lovia.run_context import RunContext
    from lovia.web.mcp import MCPBook

    servers = [MCPServerConfig(name="gone", command="no-such-cmd", defer=True)]
    inst = await SettingsMCP(servers, MCPBook()).setup(
        RunContext(deps=None, entries=[], agent=None)  # type: ignore[arg-type]
    )
    assert inst.tools == []
    assert "Deferred" not in (inst.instructions or "")
    assert "gone" in (inst.instructions or "")


async def test_a_servers_own_instructions_lead_the_note_under_its_name() -> None:
    from lovia.run_context import RunContext
    from lovia.web.mcp import MCPBook

    def stub(name: str, says: str, **kw: Any) -> MCPServerConfig:
        args = [STUB, f"--instructions={says}"]
        return MCPServerConfig(name=name, command=sys.executable, args=args, **kw)

    servers = [
        stub("zed", "From zed.", defer=True),
        MCPServerConfig(name="gone", command="no-such-cmd"),
        stub("abc", "From abc."),
    ]
    inst = await SettingsMCP(servers, MCPBook()).setup(
        RunContext(deps=None, entries=[], agent=None)  # type: ignore[arg-type]
    )
    try:
        note = inst.instructions or ""
        assert note.startswith(
            'Instructions from MCP server "zed":\nFrom zed.\n\n'
            'Instructions from MCP server "abc":\nFrom abc.\n\n'
            "## Deferred MCP tools\n"
        )
        assert note.index("could not be reached") > note.index("zed__add")
    finally:
        assert inst.aclose is not None
        await inst.aclose()


def test_a_tool_whose_full_name_an_earlier_server_has_is_left_out() -> None:
    # Unique server names still meet: a + b__c and a__b + c.
    from dataclasses import replace

    from lovia.plugins.mcp import MCPConnection
    from lovia.tools import tool
    from lovia.web.mcp import _usable

    @tool
    async def t() -> str:
        """x"""
        return ""

    first = MCPConnection(transport=lambda: None, prefix="a")
    first._tools = [replace(t, name="a__b__c")]
    second = MCPConnection(transport=lambda: None, prefix="a__b")
    second._tools = [replace(t, name="a__b__c"), replace(t, name="a__b__d")]
    taken: dict[str, str] = {}
    assert [x.name for x in _usable(first, taken)] == ["a__b__c"]
    assert [x.name for x in _usable(second, taken)] == ["a__b__d"]


def test_a_tool_whose_name_a_provider_refuses_is_left_out() -> None:
    from dataclasses import replace

    from lovia.plugins.mcp import MCPConnection
    from lovia.tools import tool
    from lovia.web.mcp import _usable

    @tool
    async def t() -> str:
        """x"""
        return ""

    conn = MCPConnection(transport=lambda: None, prefix="srv")
    conn._tools = [replace(t, name="srv__ok"), replace(t, name="srv__" + "x" * 60)]
    assert [x.name for x in _usable(conn)] == ["srv__ok"]


async def test_a_server_that_never_answers_is_given_up_on(tmp_path) -> None:
    # Within the run's own task (asyncio.timeout, or the 3.10 stand-in), so
    # the transport is closed by the task that opened it, and nothing stays.
    import asyncio

    from lovia.web.mcp import probe

    hang = tmp_path / "hang.py"
    hang.write_text("import sys, time\nsys.stdin.readline()\ntime.sleep(60)\n")
    cfg = MCPServerConfig(name="hang", command=sys.executable, args=[str(hang)])
    status = await probe(cfg, timeout=0.5)
    assert (status.ok, status.error) == (False, "no answer within 0.5 s")
    await asyncio.sleep(0)
    assert [t for t in asyncio.all_tasks() if t is not asyncio.current_task()] == []


def _sse(raw: str) -> list[tuple[str, Any]]:
    out: list[tuple[str, Any]] = []
    event, data = "message", ""
    for line in [*raw.splitlines(), ""]:
        if line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            data += line[5:].strip()
        elif not line and data:
            out.append((event, json.loads(data)))
            event, data = "message", ""
    return out


# ------------------------------------------- opened at once, kept per chat -


def _ctx(chat: str | None = "c1") -> Any:
    from lovia.run_context import RunContext

    return RunContext(deps=None, entries=[], agent=None, session_id=chat)  # type: ignore[arg-type]


def _stub_cfg(name: str = "stub", **kw: Any) -> MCPServerConfig:
    return MCPServerConfig(name=name, command=sys.executable, args=[STUB], **kw)


def _open(conn: Any) -> bool:
    return conn._holder is not None and not conn._holder.done()


async def test_servers_open_at_once_and_count_in_their_own_order(monkeypatch) -> None:
    import asyncio

    from lovia.plugins.mcp import MCPConnection
    from lovia.tools import tool
    from lovia.web import mcp as web_mcp

    @tool
    async def t() -> str:
        """x"""
        return ""

    events: list[str] = []

    async def connect(
        cfg: MCPServerConfig, timeout: float, elicitation: Any = None, **_: Any
    ) -> MCPConnection:
        events.append(f"start {cfg.name}")
        if cfg.name == "a":  # the first is the last to answer
            await asyncio.sleep(0.2)
        if cfg.name == "bad":
            await asyncio.sleep(0.01)
            raise OSError("down")
        conn = MCPConnection(transport=lambda: None, prefix=cfg.name)
        conn._tools = [replace(t, name="a__b__c"), replace(t, name=f"{cfg.name}__x")]
        events.append(f"open {cfg.name}")
        return conn

    monkeypatch.setattr(web_mcp, "connect", connect)
    book = web_mcp.MCPBook(unavailable=lambda _c, f: events.append(f"told {f[0][0]}"))
    servers = [
        MCPServerConfig(name="a", command="x"),
        MCPServerConfig(name="bad", command="x"),
        MCPServerConfig(name="a__b", command="x"),
    ]
    inst = await SettingsMCP(servers, book).setup(_ctx(None))
    assert events == [
        "start a",
        "start bad",
        "start a__b",
        "open a__b",
        "told bad",  # as it failed, not after the slow one
        "open a",
    ]
    # ``a`` is first in the settings, so its tools are, and the name is its.
    assert [x.name for x in inst.tools] == ["a__b__c", "a__x", "a__b__x"]
    assert book.get(servers[0]).tools == ("b__c", "x")  # type: ignore[union-attr]
    assert book.get(servers[2]).tools == ("x",)  # type: ignore[union-attr]


async def test_a_chat_keeps_its_connections_between_runs() -> None:
    from lovia.web.mcp import MCPBook

    book = MCPBook(idle=60)
    plugin = SettingsMCP([_stub_cfg()], book)
    first = await plugin.setup(_ctx())
    conn = book._kept["c1"]["stub"][1]
    await first.aclose()
    assert _open(conn)
    try:
        # The plugin is built anew when settings change; the book is not.
        second = await SettingsMCP([_stub_cfg()], book).setup(_ctx())
        assert book._kept["c1"]["stub"][1] is conn
        add = next(t for t in second.tools if t.name == "stub__add")
        assert str(await add.invoke({"a": 1, "b": 2}, _ctx())) == "3"
        # Another chat has its own.
        other = await plugin.setup(_ctx("c2"))
        assert book._kept["c2"]["stub"][1] is not conn
        await second.aclose()
        await other.aclose()
        await book.close("c2")
        assert _open(conn) and "c2" not in book._kept
    finally:
        await book.close()
    assert not _open(conn) and not book._kept and not book._timers


async def test_a_kept_connection_closes_once_the_chat_is_idle() -> None:
    import asyncio

    from lovia.web.mcp import MCPBook

    book = MCPBook(idle=0.05)
    plugin = SettingsMCP([_stub_cfg()], book)
    inst = await plugin.setup(_ctx())
    conn = book._kept["c1"]["stub"][1]
    await asyncio.sleep(0.15)
    assert _open(conn)  # a run is on: however long it takes
    await inst.aclose()
    # A run that starts in time holds it again.
    again = await plugin.setup(_ctx())
    await asyncio.sleep(0.15)
    assert _open(conn)
    await again.aclose()
    await asyncio.sleep(0.3)
    assert not _open(conn) and not book._kept and not book._closing


async def test_a_kept_connection_is_for_the_server_as_it_was_connected() -> None:
    from lovia.web.mcp import MCPBook

    book = MCPBook(idle=60)
    try:
        cfg = _stub_cfg()
        await (await SettingsMCP([cfg], book).setup(_ctx())).aclose()
        conn = book._kept["c1"]["stub"][1]
        # How its tools are offered is not how it connects.
        deferred = cfg.model_copy(update={"defer": True})
        await (await SettingsMCP([deferred], book).setup(_ctx())).aclose()
        assert book._kept["c1"]["stub"][1] is conn
        # Edited: opened as it is now.
        edited = _stub_cfg(env={"X": "1"})
        await (await SettingsMCP([edited], book).setup(_ctx())).aclose()
        renewed = book._kept["c1"]["stub"][1]
        assert renewed is not conn and not _open(conn) and _open(renewed)
        # Turned off, or removed: closed at the chat's next run.
        off = edited.model_copy(update={"enabled": False})
        await (await SettingsMCP([off], book).setup(_ctx())).aclose()
        assert not _open(renewed) and not book._kept and not book._timers
    finally:
        await book.close()


async def test_a_kept_connection_found_dead_is_opened_again() -> None:
    from lovia.exceptions import LoviaError
    from lovia.web.mcp import MCPBook

    book = MCPBook(idle=60)
    plugin = SettingsMCP([_stub_cfg()], book)
    try:
        inst = await plugin.setup(_ctx())
        conn = book._kept["c1"]["stub"][1]
        add = next(t for t in inst.tools if t.name == "stub__add")
        with pytest.raises(LoviaError, match="may or may not"):
            await add.invoke({"a": 1, "b": 2, "die": True}, _ctx())
        await inst.aclose()
        inst = await plugin.setup(_ctx())
        renewed = book._kept["c1"]["stub"][1]
        assert renewed is not conn and not _open(conn)
        add = next(t for t in inst.tools if t.name == "stub__add")
        assert str(await add.invoke({"a": 1, "b": 2}, _ctx())) == "3"
        assert book.get(_stub_cfg()).ok  # type: ignore[union-attr]
        await inst.aclose()
    finally:
        await book.close()


async def test_a_stopped_run_leaves_the_chat_its_connections() -> None:
    import asyncio

    from lovia.web.mcp import MCPBook

    book = MCPBook(idle=60)
    plugin = SettingsMCP([_stub_cfg()], book)
    try:

        async def run() -> None:
            inst = await plugin.setup(_ctx())
            try:
                add = next(t for t in inst.tools if t.name == "stub__add")
                await add.invoke({"a": 1, "b": 2, "wait": 0.5}, _ctx())
            finally:
                await inst.aclose()

        # Stopped in the middle of a tool call.
        task = asyncio.ensure_future(run())
        while not book._kept.get("c1"):
            await asyncio.sleep(0.01)
        conn = book._kept["c1"]["stub"][1]
        await asyncio.sleep(0.1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert _open(conn)
        inst = await plugin.setup(_ctx())
        assert book._kept["c1"]["stub"][1] is conn
        add = next(t for t in inst.tools if t.name == "stub__add")
        assert str(await add.invoke({"a": 2, "b": 2}, _ctx())) == "4"
        await inst.aclose()

        # Stopped while its servers were being asked: nothing half-open.
        slow = SettingsMCP([_stub_cfg(), _stub_cfg("more")], book)
        task = asyncio.ensure_future(slow.setup(_ctx()))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        inst = await slow.setup(_ctx())
        assert {"stub__add", "more__add"} <= {t.name for t in inst.tools}
        assert all(_open(c) for _, c in book._kept["c1"].values())
        await inst.aclose()
    finally:
        await book.close()
    await asyncio.sleep(0)
    assert [t for t in asyncio.all_tasks() if t is not asyncio.current_task()] == []


async def test_a_task_or_a_run_outside_a_chat_keeps_no_connection() -> None:
    from lovia.web.mcp import MCPBook
    from lovia.web.run_deps import RUN_IN_TASK

    book = MCPBook(idle=60)
    plugin = SettingsMCP([_stub_cfg()], book)
    token = RUN_IN_TASK.set(True)
    try:
        inst = await plugin.setup(_ctx())
    finally:
        RUN_IN_TASK.reset(token)
    outside = await plugin.setup(_ctx(None))
    unkept = await SettingsMCP([_stub_cfg()], MCPBook()).setup(_ctx())
    assert not book._kept
    for one in (inst, outside, unkept):
        add = next(t for t in one.tools if t.name == "stub__add")
        await one.aclose()
        with pytest.raises(Exception, match="closed"):
            await add.invoke({"a": 1, "b": 2}, _ctx())
    assert not book._kept and not book._timers


def test_a_chat_served_keeps_its_connection_until_it_is_deleted(served) -> None:
    client, runtime, provider = served
    client.post("/api/config/mcp", json={"document": {"stub": _stub()}})
    sid = client.post("/api/chat", json={"message": "hi"}).json()["session_id"]
    conn = runtime.mcp._kept[sid]["stub"][1]
    res = client.post("/api/chat", json={"message": "again", "session_id": sid})
    assert res.status_code == 200 and "stub__add" in provider.tools_seen[-1]
    assert runtime.mcp._kept[sid]["stub"][1] is conn and _open(conn)
    other = client.post("/api/chat", json={"message": "hi"}).json()["session_id"]
    mine = runtime.mcp._kept[other]["stub"][1]
    assert client.delete(f"/api/sessions/{sid}").status_code == 200
    assert not _open(conn) and sid not in runtime.mcp._kept
    assert _open(mine)
    # The app's shutdown closes the rest.
    client.__exit__(None, None, None)
    assert not _open(mine) and not runtime.mcp._kept
