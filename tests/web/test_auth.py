"""Token auth for the web API (``lovia.web.auth``)."""

from __future__ import annotations

import asyncio
import inspect
import re
from collections.abc import AsyncIterator
from pathlib import Path as FilePath

import pytest

pytest.importorskip("fastapi")

from fastapi import (  # noqa: E402
    BackgroundTasks,
    Depends,
    FastAPI,
    Header,
    HTTPException,
    Path,
    Request,
    Response,
)
from fastapi.security import HTTPBearer  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from lovia import Agent  # noqa: E402
from lovia.exceptions import UserError  # noqa: E402
from lovia.web import create_app  # noqa: E402
from lovia.web.api import RouterDeps, build_api_router  # noqa: E402
from lovia.web.default import default_app  # noqa: E402
from lovia.web.auth import TOKEN_COOKIE, generate_token, is_loopback  # noqa: E402
from lovia.web.store import ChatStore  # noqa: E402

from ..scripted_provider import ScriptedProvider, text  # noqa: E402

TOKEN = "sesame-open"


def _client(**kw) -> TestClient:
    agent = Agent(name="bot", model=ScriptedProvider([text("hi")]))
    kw.setdefault("store", ChatStore.in_memory())
    kw.setdefault("titles", False)
    return TestClient(create_app(agent, **kw))


# ------------------------------------------------------------ token mode -


def test_api_requires_token() -> None:
    c = _client(token=TOKEN)
    r = c.get("/api/agents")
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == "Bearer"
    # Its own code, so clients tell it apart from a model-provider auth failure.
    detail = r.json()["detail"]
    assert detail["code"] == "server_token"
    assert "server token" in detail["message"]
    assert "Authorization: Bearer" in detail["hint"]


def test_bearer_header_accepted() -> None:
    c = _client(token=TOKEN)
    r = c.get("/api/agents", headers={"authorization": f"Bearer {TOKEN}"})
    assert r.status_code == 200


def test_cookie_accepted() -> None:
    # <img> previews and download links can't set headers — the UI stores the
    # token in a cookie for those.
    c = _client(token=TOKEN)
    c.cookies.set(TOKEN_COOKIE, TOKEN)
    assert c.get("/api/agents").status_code == 200


def test_wrong_or_malformed_credentials_rejected() -> None:
    c = _client(token=TOKEN)
    assert (
        c.get("/api/agents", headers={"authorization": "Bearer nope"}).status_code
        == 401
    )
    # Wrong scheme, valid token: not accepted as a bearer credential.
    assert (
        c.get("/api/agents", headers={"authorization": f"Basic {TOKEN}"}).status_code
        == 401
    )
    c.cookies.set(TOKEN_COOKIE, "nope")
    assert c.get("/api/agents").status_code == 401


def test_chat_post_and_stream_honor_token() -> None:
    c = _client(token=TOKEN)
    assert c.post("/api/chat", json={"message": "hi"}).status_code == 401
    ok = c.post(
        "/api/chat",
        json={"message": "hi"},
        headers={"authorization": f"Bearer {TOKEN}"},
    )
    assert ok.status_code == 200


async def _deny_all(request: Request) -> None:
    raise HTTPException(status_code=401, detail="login required")


@pytest.mark.parametrize("guard", [{"token": TOKEN}, {"auth": _deny_all}])
def test_healthz_and_ui_shell_stay_open(guard: dict) -> None:
    c = _client(**guard)
    assert c.get("/api/agents").status_code == 401
    # Probes must not need credentials, whatever the guard is.
    assert c.get("/healthz").status_code == 200
    # The UI shell is public — it carries no data and must be able to load so
    # it can collect the token client-side.
    assert c.get("/").status_code == 200


def test_no_token_no_auth() -> None:
    c = _client()
    assert c.get("/api/agents").status_code == 200


def test_custom_auth_dependency() -> None:
    async def deny_unless_header(request: Request) -> None:
        if request.headers.get("x-magic") != "yes":
            raise HTTPException(status_code=401, detail="no magic")

    c = _client(auth=deny_unless_header)
    assert c.get("/api/agents").status_code == 401
    assert c.get("/api/agents", headers={"x-magic": "yes"}).status_code == 200


# ------------------------------------------------- guard before the body -


async def _statuses_unread(
    app: FastAPI, headers: dict[str, str] | None = None
) -> dict[str, int]:
    """Each API route's answer to a request whose body must not be read."""
    extra = [(k.encode(), v.encode()) for k, v in (headers or {}).items()]

    async def receive() -> dict[str, object]:
        raise AssertionError("the body was read")

    async def status(method: str, route: str) -> int:
        sent: list[dict] = []

        async def send(message: dict) -> None:
            sent.append(message)

        path = re.sub(r"{[^}]+}", "x", route)
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "root_path": "",
            "query_string": b"",
            "headers": [(b"content-type", b"application/json"), *extra],
            "client": ("127.0.0.1", 1),
            "server": ("127.0.0.1", 80),
        }
        await app(scope, receive, send)  # type: ignore[arg-type]
        return sent[0]["status"]

    # The schema, not app.routes: from FastAPI 0.137 an included router is
    # one entry there, its routes unflattened.
    routes = [
        (method.upper(), path)
        for path, operations in app.openapi()["paths"].items()
        for method, operation in operations.items()
        if path.startswith("/api/") and "requestBody" in operation
    ]
    return {f"{m} {p}": await status(m, p) for m, p in routes}


async def _raises() -> None:
    raise HTTPException(401)


async def _validates(x_key: str = Header()) -> None:
    pass


@pytest.mark.parametrize(
    "guard, refusal",
    [({"token": TOKEN}, 401), ({"auth": _raises}, 401), ({"auth": _validates}, 422)],
)
async def test_a_refused_requests_body_is_not_read(
    tmp_path: FilePath, guard: dict, refusal: int
) -> None:
    (tmp_path / "ws").mkdir()
    app = default_app(home=tmp_path / "home", workspace=tmp_path / "ws", **guard)
    statuses = await _statuses_unread(app)
    assert len(statuses) > 10 and set(statuses.values()) == {refusal}, statuses


async def test_the_guard_comes_first_on_an_app_the_router_is_mounted_into() -> None:
    agent = Agent(name="bot", model=ScriptedProvider([]))
    deps = RouterDeps(agents={"bot": agent}, store=ChatStore.in_memory())
    app = FastAPI(dependencies=[Depends(_raises)])
    app.include_router(build_api_router(deps))
    assert set((await _statuses_unread(app)).values()) == {401}


def test_a_guarded_route_keeps_what_the_including_app_set() -> None:
    if "strict_content_type" not in inspect.signature(FastAPI).parameters:
        pytest.skip("FastAPI before strict_content_type")
    store = ChatStore.in_memory()
    agent = Agent(name="bot", model=ScriptedProvider([]))
    app = FastAPI(strict_content_type=False, dependencies=[Depends(lambda: None)])
    app.include_router(build_api_router(RouterDeps(agents={"bot": agent}, store=store)))
    asyncio.run(store.upsert("s1", agent="bot"))
    # JSON with no Content-Type: refused only under strict content types.
    r = TestClient(app).patch("/api/sessions/s1", content=b'{"pinned": true}')
    assert r.status_code == 200, r.text


def test_a_custom_auth_is_still_a_whole_dependency() -> None:
    """Running ahead of the body costs a custom auth nothing FastAPI gives a
    dependency — and it runs once."""
    events: list[str] = []

    async def user() -> str:
        raise AssertionError("overridden")

    async def auth(
        request: Request,
        response: Response,
        background: BackgroundTasks,
        session_id: str = Path(),
        name: str = Depends(user),
    ) -> AsyncIterator[None]:
        events.append(f"{name} {session_id} {(await request.json())['pinned']}")
        response.set_cookie("sliding", "1")
        response.status_code = 202
        background.add_task(events.append, "background")
        yield
        events.append("exit")

    store = ChatStore.in_memory()
    agent = Agent(name="bot", model=ScriptedProvider([]))
    app = create_app(agent, store=store, titles=False, auth=auth)
    app.dependency_overrides[user] = lambda: "ada"
    asyncio.run(store.upsert("s1", agent="bot"))
    r = TestClient(app).patch("/api/sessions/s1", json={"pinned": True})
    assert r.status_code == 202, r.text
    assert r.cookies["sliding"] == "1"
    assert sorted(events) == ["ada s1 True", "background", "exit"]
    # A body that doesn't validate is the endpoint's own 422, as ever.
    bad = TestClient(app).patch("/api/sessions/s1", json={"pinned": "maybe"})
    assert bad.status_code == 422
    assert bad.json()["detail"][0]["loc"] == ["body", "pinned"]


def test_the_schema_still_names_the_auth() -> None:
    app = _client(auth=HTTPBearer()).app
    post = app.openapi()["paths"]["/api/chat"]["post"]  # type: ignore[attr-defined]
    assert post["security"] == [{"HTTPBearer": []}] and post["requestBody"]


def test_token_and_auth_are_mutually_exclusive() -> None:
    with pytest.raises(UserError, match="not both") as exc:
        _client(token=TOKEN, auth=lambda: None)
    assert exc.value.hint


def test_blank_token_fails_fast_instead_of_disabling_auth() -> None:
    for blank in ("", "   "):
        with pytest.raises(UserError, match="non-empty"):
            _client(token=blank)


def test_token_is_stripped() -> None:
    c = _client(token=f"  {TOKEN}  ")
    r = c.get("/api/agents", headers={"authorization": f"Bearer {TOKEN}"})
    assert r.status_code == 200


# ------------------------------------------------------------- serve() -


def _fake_uvicorn(monkeypatch: pytest.MonkeyPatch) -> dict:
    from lovia.web import _uvicorn

    captured: dict = {}
    monkeypatch.setattr(
        _uvicorn,
        "run",
        lambda config: captured.update(app=config.app, root_path=config.root_path),
    )
    return captured


def _agent() -> Agent:
    return Agent(name="bot", model=ScriptedProvider([text("hi")]))


def _app(**kw) -> object:
    kw.setdefault("store", ChatStore.in_memory())
    kw.setdefault("titles", False)
    return create_app(_agent(), **kw)


def test_serve_generates_token_off_loopback(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path
) -> None:
    from lovia.web import serve

    monkeypatch.chdir(tmp_path)  # a bare agent gets create_app's default db
    captured = _fake_uvicorn(monkeypatch)
    serve(_agent(), host="0.0.0.0", port=1234)
    out = capsys.readouterr().out
    assert "web API token (generated):" in out
    # Wildcard binds aren't browsable — the printed link uses loopback.
    assert "http://127.0.0.1:1234/?token=" in out
    assert "0.0.0.0" not in out
    token = out.split("web API token (generated):", 1)[1].split()[0]

    c = TestClient(captured["app"])
    assert c.get("/api/agents").status_code == 401
    ok = c.get("/api/agents", headers={"authorization": f"Bearer {token}"})
    assert ok.status_code == 200


def test_serve_token_link_brackets_an_ipv6_bind(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Unbracketed, the port would read as part of the address."""
    from lovia.web import serve

    _fake_uvicorn(monkeypatch)
    serve(_app(token=TOKEN), host="fd00::1", port=1234)
    assert "http://[fd00::1]:1234/?token=" in capsys.readouterr().out


def test_serve_token_link_under_a_root_path(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Under a root_path only the stripping proxy reaches the page."""
    from lovia.web import serve

    captured = _fake_uvicorn(monkeypatch)
    serve(_app(token=TOKEN), host="0.0.0.0", port=1234, root_path="/lovia")
    assert f"UI: <your proxy>/lovia/?token={TOKEN}" in capsys.readouterr().out
    assert captured["root_path"] == "/lovia"


def test_blank_token_fails_fast() -> None:
    # `token=""` must not thread the needle between "auth on" and "no guard
    # installed" — it fails fast instead.
    with pytest.raises(UserError, match="non-empty"):
        _app(token="   ")


def test_serve_loopback_stays_open(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from lovia.web import serve

    captured = _fake_uvicorn(monkeypatch)
    serve(_app())
    assert "web API token" not in capsys.readouterr().out
    local = TestClient(captured["app"], base_url="http://127.0.0.1:8000")
    assert local.get("/api/agents").status_code == 200


def test_serve_loopback_answers_this_machines_address_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With no token, the Host is what tells this machine's browser from a
    page whose domain was pointed at 127.0.0.1 (DNS rebinding)."""
    from lovia.web import serve

    captured = _fake_uvicorn(monkeypatch)
    serve(_app())
    app = captured["app"]
    client = TestClient(app)
    # Every loopback address serve() binds without a token, as a literal.
    local = "localhost:8000", "127.0.0.1:8000", "127.1.2.3", "[::1]:8000", "x.localhost"
    for name in local:
        res = client.get("/api/agents", headers={"host": name})
        assert res.status_code == 200, name
    # A name that only looks like one is a name.
    for name in ("127.evil.example", "localhost.evil.example", ""):
        res = client.get("/api/agents", headers={"host": name})
        assert res.status_code == 403, name
    rebound = TestClient(app, base_url="http://evil.example:8000")
    # Every API route, reads and writes alike, before any body is read.
    for method, path in (("GET", "/api/agents"), ("POST", "/api/chat")):
        res = rebound.request(method, path, json={})
        assert res.status_code == 403, path
        assert res.json()["detail"]["code"] == "local_origin_required"
    # The shell and the probe carry no data: still served.
    assert rebound.get("/healthz").status_code == 200


def test_serve_answers_the_names_a_proxy_forwards_under(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """``allowed_hosts``: a name or an address, with or without a port —
    for the API and for Settings writes alike."""
    from lovia.web import serve

    captured = _fake_uvicorn(monkeypatch)
    app = default_app(home=tmp_path / "home", workspace=None)
    # serve()'s own, not uvicorn's: uvicorn.Config would refuse it.
    serve(app, allowed_hosts=["Chat.Example.com", "10.0.0.5:8443"])
    client = TestClient(captured["app"])
    for name in ("chat.example.com", "chat.example.com:443", "10.0.0.5"):
        headers = {"host": name}
        assert client.get("/api/agents", headers=headers).status_code == 200, name
        res = client.put("/api/config/proxy", json={"trust_env": True}, headers=headers)
        assert res.status_code == 200, (name, res.text)
    for name in ("evil.example", "sub.chat.example.com"):
        headers = {"host": name}
        assert client.get("/api/agents", headers=headers).status_code == 403, name
        res = client.put("/api/config/proxy", json={"trust_env": True}, headers=headers)
        assert res.status_code == 403, name


def test_serve_loopback_answers_its_own_pages_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A page of another site, or of another port here, can send what no
    preflight stops (a bodiless POST, a form upload); the browser names it
    in Origin. Scripts send none."""
    from lovia.web import serve

    captured = _fake_uvicorn(monkeypatch)
    serve(_app())
    client = TestClient(captured["app"], base_url="http://127.0.0.1:8000")
    assert client.get("/api/agents").status_code == 200  # curl, ctx.api
    own = {
        "127.0.0.1:8000": "http://127.0.0.1:8000",
        "localhost": "http://localhost",
        "localhost:443": "https://localhost",
        "[::1]:8000": "http://[::1]:8000",
    }
    for host, origin in own.items():
        headers = {"host": host, "origin": origin}
        assert client.get("/api/agents", headers=headers).status_code == 200, origin
    for origin in (
        "http://evil.example",
        "http://127.0.0.1:3000",  # another server on this machine
        "http://localhost:8000",  # another origin, though the same port
        "null",  # a sandboxed frame, a file:// page
        "http://127.0.0.1:bad",
    ):
        for method, path in (("GET", "/api/agents"), ("POST", "/api/schedules/x/run")):
            res = client.request(method, path, headers={"origin": origin})
            assert res.status_code == 403, (origin, path)
            detail = res.json()["detail"]
            assert detail["code"] == "local_origin_required" and detail["hint"]


def test_serve_lets_in_the_pages_a_proxy_and_cors_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lovia.web import serve

    captured = _fake_uvicorn(monkeypatch)
    serve(_app(cors_origins=["http://localhost:5173/"]), allowed_hosts=["chat.example"])
    # nginx by default forwards its own upstream's Host, not the public one.
    client = TestClient(captured["app"], base_url="http://127.0.0.1:8000")
    for origin in ("https://chat.example", "http://localhost:5173"):
        res = client.get("/api/agents", headers={"origin": origin})
        assert res.status_code == 200, origin
    for origin in ("https://evil.example", "http://localhost:5174"):
        res = client.get("/api/agents", headers={"origin": origin})
        assert res.status_code == 403, origin
    # The browser can read what it is let in to: CORS names the same origin.
    res = client.get("/api/agents", headers={"origin": "http://localhost:5173"})
    assert res.headers["access-control-allow-origin"] == "http://localhost:5173"


def test_a_page_with_no_credentials_is_not_framed_by_another_site(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Another site could frame it and steer clicks onto its approve buttons."""
    from lovia.web import serve

    captured = _fake_uvicorn(monkeypatch)
    serve(_app())
    page = TestClient(captured["app"], base_url="http://127.0.0.1:8000").get("/")
    assert page.headers["content-security-policy"] == "frame-ancestors 'self'"
    serve(_app(token=TOKEN))  # its own: an embedder may frame it
    page = TestClient(captured["app"], base_url="http://127.0.0.1:8000").get("/")
    assert "content-security-policy" not in page.headers
    assert "content-security-policy" not in TestClient(_app()).get("/").headers


async def test_a_foreign_pages_request_body_is_not_read(
    monkeypatch: pytest.MonkeyPatch, tmp_path: FilePath
) -> None:
    from lovia.web import serve

    captured = _fake_uvicorn(monkeypatch)
    (tmp_path / "ws").mkdir()
    serve(default_app(home=tmp_path / "home", workspace=tmp_path / "ws"))
    headers = {"host": "127.0.0.1:8000", "origin": "http://evil.example"}
    statuses = await _statuses_unread(captured["app"], headers)
    assert len(statuses) > 10 and set(statuses.values()) == {403}, statuses


def test_the_host_check_is_serves_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    """An unguarded app run or mounted by other code keeps its own front
    door, and a guarded one is told apart by its token or auth."""
    from lovia.web import serve

    foreign = "http://chat.example"
    evil = {"origin": "http://evil.example"}
    loose = TestClient(_app(), base_url=foreign)
    assert loose.get("/api/agents", headers=evil).status_code == 200
    captured = _fake_uvicorn(monkeypatch)
    serve(_app(token=TOKEN))
    proxied = TestClient(captured["app"], base_url=foreign)
    headers = {"Authorization": f"Bearer {TOKEN}", **evil}
    assert proxied.get("/api/agents", headers=headers).status_code == 200
    serve(_app(auth=lambda: None))
    custom = TestClient(captured["app"], base_url=foreign)
    assert custom.get("/api/agents", headers=evil).status_code == 200


def test_serve_refuses_an_unauthenticated_app_off_loopback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lovia.exceptions import UserError
    from lovia.web import serve

    _fake_uvicorn(monkeypatch)
    with pytest.raises(UserError, match="without authentication") as exc:
        serve(_app(), host="0.0.0.0")
    assert "create_app(..., token=...)" in str(exc.value)


def test_serve_trusts_a_foreign_apps_own_auth(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # An app not built by create_app (e.g. build_api_router behind the host
    # app's own middleware) is run as is — even when its state happens to use
    # the same names, its credential is never printed.
    from fastapi import FastAPI

    from lovia.web import serve

    captured = _fake_uvicorn(monkeypatch)
    app = FastAPI()
    app.state.token = "host-app-secret"
    app.state.auth_guarded = False
    serve(app, host="0.0.0.0")
    assert captured["app"] is app
    assert "host-app-secret" not in capsys.readouterr().out


def test_serve_points_create_app_options_to_create_app(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lovia.web import serve

    _fake_uvicorn(monkeypatch)
    with pytest.raises(TypeError, match=r"create_app\(\) options \['db_path'\]"):
        serve(_agent(), db_path="x.db", log_level="info")


def test_serve_explicit_token_wins_and_is_printed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from lovia.web import serve

    captured = _fake_uvicorn(monkeypatch)
    serve(_app(token=TOKEN), host="0.0.0.0")
    out = capsys.readouterr().out
    assert "generated" not in out
    assert f"?token={TOKEN}" in out
    c = TestClient(captured["app"])
    assert (
        c.get("/api/agents", headers={"authorization": f"Bearer {TOKEN}"}).status_code
        == 200
    )


def test_serve_custom_auth_suppresses_generation(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from lovia.web import serve

    async def always_deny() -> None:
        raise HTTPException(status_code=401, detail="nope")

    captured = _fake_uvicorn(monkeypatch)
    serve(_app(auth=always_deny), host="0.0.0.0")
    assert "web API token" not in capsys.readouterr().out
    assert TestClient(captured["app"]).get("/api/agents").status_code == 401


# ------------------------------------------------------------- helpers -


def test_is_loopback() -> None:
    for host in ("127.0.0.1", "127.1.2.3", "localhost", "::1", "[::1]"):
        assert is_loopback(host)
    # A name starting "127." may resolve anywhere.
    for host in ("0.0.0.0", "::", "192.168.1.10", "example.com", "127.example.com"):
        assert not is_loopback(host)


def test_require_token_guards_a_route_of_your_own() -> None:
    """The public ``require_token`` puts lovia's own check on a deployer's
    route: both carriers pass, and the 401 is the one the page prompts on."""
    from fastapi import Depends

    from lovia.web import require_token

    agent = Agent(name="bot", model=ScriptedProvider([text("hi")]))
    app = create_app(agent, store=ChatStore.in_memory(), titles=False, token=TOKEN)

    @app.get("/orders", dependencies=[Depends(require_token(TOKEN))])
    def orders() -> dict[str, str]:
        return {"A-1": "shipped"}

    c = TestClient(app)
    refused = c.get("/orders")
    assert refused.status_code == 401
    assert refused.json()["detail"]["code"] == "server_token"
    bearer = {"Authorization": f"Bearer {TOKEN}"}
    assert c.get("/orders", headers=bearer).status_code == 200
    c.cookies.set(TOKEN_COOKIE, TOKEN)
    assert c.get("/orders").status_code == 200


def test_generate_token_is_urlsafe_and_unique() -> None:
    a, b = generate_token(), generate_token()
    assert a != b
    assert len(a) >= 24
    assert all(ch.isalnum() or ch in "-_" for ch in a)
