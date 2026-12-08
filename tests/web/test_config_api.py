"""Tests for /api/config and runtime reconfiguration (``ConfigRuntime``)."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any, Iterator

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from lovia import Skills  # noqa: E402
from lovia.exceptions import UserError  # noqa: E402
from lovia.web import create_app  # noqa: E402
from lovia.web.builder import Deployment  # noqa: E402
from lovia.web.config import (  # noqa: E402
    AssistantConfig,
    ConfigRuntime,
    LoadedConfig,
    ModelProfile,
    Roles,
    ValidationOutcome,
    WebConfig,
    storage,
)
from lovia.web.mcp import MCPStatus  # noqa: E402
from lovia.web.store import ChatStore  # noqa: E402
from lovia.workspace import workspace_of  # noqa: E402


def _lean() -> WebConfig:
    """A fresh document with memory and subagents off (no disk, fewer parts)."""
    return WebConfig(assistant=AssistantConfig(memory=False, subagents=False))


def _loaded(tmp_path: Path) -> LoadedConfig:
    """``_lean()``, not saved yet, in a home under ``tmp_path``."""
    path = storage.config_path(tmp_path / "home")
    return LoadedConfig(_lean(), path, storage.display_path(path), exists=False)


@pytest.fixture
def served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Iterator[tuple[TestClient, ConfigRuntime, Any]]:
    """An unconfigured app serving the config API, cwd-isolated to tmp."""
    monkeypatch.chdir(tmp_path)
    loaded = _loaded(tmp_path)
    runtime = ConfigRuntime(
        deployment=Deployment(), loaded=loaded, store=ChatStore.in_memory()
    )
    # The file's limit, as default_app passes it.
    app = create_app(
        {},
        store=runtime.store,
        config_runtime=runtime,
        max_turns=runtime.max_turns(),
        titles=False,
    )
    # base_url localhost => a loopback Host header, passing the rebinding guard.
    with TestClient(app, base_url="http://localhost") as client:
        yield client, runtime, app


def _add_model(client: TestClient, **fields: object) -> dict:
    payload: dict[str, object] = {
        "model": "deepseek-v4-pro",
        "base_url": "https://gw.example/v1",
        "api_key": "sk-secret-1234567890",
    }
    payload.update(fields)
    res = client.post("/api/config/models", json=payload)
    assert res.status_code == 201, res.text
    return res.json()


# ------------------------------------------------------------ lifecycle -


def test_unconfigured_boot_reports_and_blocks_chat(served) -> None:
    client, runtime, _app = served
    info = client.get("/api/info").json()
    assert info["configured"] is False
    assert info["agents"] == []
    assert info["features"]["settings"] is True
    cfg = client.get("/api/config").json()
    assert cfg["configured"] is False
    assert cfg["missing"] == ["model"]
    # No agent to chat with yet.
    res = client.post("/api/chat", json={"session_id": "s", "message": "hi"})
    assert res.status_code in (400, 404, 422)


def test_each_model_says_whether_it_sees_images(served) -> None:
    # Resolved for the composer's attach button: a model sees unless its
    # ``vision`` is ``off`` — whatever its host (``auto`` is what a config
    # written before there were two answers holds).
    client, _runtime, _app = served
    _add_model(client, name="Gateway")
    _add_model(client, name="Eyes", vision="on")
    _add_model(client, name="Blind", vision="off")
    seen = {
        m["name"]: m["sees_images"] for m in client.get("/api/config").json()["models"]
    }
    assert seen == {"Gateway": True, "Eyes": True, "Blind": False}


def test_first_model_brings_the_agent_up(served, tmp_path: Path) -> None:
    client, runtime, app = served
    out = _add_model(client, name="DeepSeek")
    assert out["id"] == "deepseek"
    info = client.get("/api/info").json()
    assert info["configured"] is True
    assert info["agents"] == ["lovia"]
    assert runtime.configured
    # The document was persisted to the runtime's target scope.
    saved = json.loads((tmp_path / "home" / "config.json").read_text())
    assert saved["roles"]["chat"] == "deepseek"
    assert saved["models"][0]["api_key"] == "sk-secret-1234567890"


def test_get_config_masks_secrets_and_never_caches(served) -> None:
    client, _runtime, _app = served
    _add_model(client)
    res = client.get("/api/config")
    assert res.headers["cache-control"] == "no-store"
    profile = res.json()["models"][0]
    assert profile["api_key"] == {"set": True, "hint": "sk-…7890"}
    assert "sk-secret" not in res.text


def test_create_app_rejects_empty_agents_without_a_runtime() -> None:
    """An empty mapping without /api/config could never gain an agent."""
    with pytest.raises(UserError, match="agent_or_agents is empty"):
        create_app({}, store=ChatStore.in_memory())


def test_embedder_apps_have_no_config_api() -> None:
    from lovia.agent import Agent

    from ..scripted_provider import ScriptedProvider, text

    app = create_app(
        Agent(name="bot", model=ScriptedProvider([text("hi")])),
        session=None,
        store=ChatStore.in_memory(),
        titles=False,
    )
    with TestClient(app) as client:
        info = client.get("/api/info").json()
        assert info["configured"] is True
        assert info["features"]["settings"] is False
        assert client.get("/api/config").status_code == 404


# ----------------------------------------------------------------- CRUD -


def test_create_rejects_duplicate_and_bad_vendor(served, tmp_path: Path) -> None:
    client, _runtime, _app = served
    _add_model(client, id="one")
    assert (
        client.post("/api/config/models", json={"id": "one", "model": "x"}).status_code
        == 409
    )
    # An unknown vendor prefix fails the pre-persist build: 400, nothing saved.
    before = (tmp_path / "home" / "config.json").read_text()
    res = client.put("/api/config/models/one", json={"model": "nosuchvendor:m"})
    assert res.status_code == 400
    assert res.json()["detail"]["code"] == "invalid_request"
    assert "Unknown model spec" in res.json()["detail"]["message"]
    assert (tmp_path / "home" / "config.json").read_text() == before


def test_update_key_keep_replace_clear(served) -> None:
    client, runtime, _app = served
    _add_model(client, id="m")

    def stored_key() -> str | None:
        return runtime.config.profile("m").api_key  # type: ignore[union-attr]

    base = {"model": "deepseek-v4-pro", "base_url": "https://gw.example/v1"}
    # api_key absent/None -> keep
    assert client.put("/api/config/models/m", json=base).status_code == 200
    assert stored_key() == "sk-secret-1234567890"
    # replace
    client.put("/api/config/models/m", json={**base, "api_key": "sk-new-key-000011"})
    assert stored_key() == "sk-new-key-000011"
    # "" -> clear (a keyless gateway)
    client.put("/api/config/models/m", json={**base, "api_key": ""})
    assert stored_key() is None
    assert client.put("/api/config/models/nope", json=base).status_code == 404


def test_extra_body_round_trips_and_reaches_the_served_provider(served) -> None:
    client, runtime, app = served
    extras = {"reasoning_effort": "medium", "stream_options": None}
    _add_model(client, id="m", extra_body=extras)

    # Stored and echoed as written — a null value is a removal, not absence.
    assert client.get("/api/config").json()["models"][0]["extra_body"] == extras
    assert runtime.config.profile("m").extra_body == extras  # type: ignore[union-attr]
    assert app.state.deps.agents["lovia"].model._extra_body == extras

    # An update replaces the whole object; omitting the field clears it.
    base = {"model": "deepseek-v4-pro", "base_url": "https://gw.example/v1"}
    client.put("/api/config/models/m", json={**base, "extra_body": {"top_k": 1}})
    assert app.state.deps.agents["lovia"].model._extra_body == {"top_k": 1}
    client.put("/api/config/models/m", json=base)
    assert app.state.deps.agents["lovia"].model._extra_body == {}


def test_extra_body_rejects_runtime_owned_fields_and_non_objects(served) -> None:
    client, _runtime, _app = served
    res = client.post(
        "/api/config/models",
        json={"model": "m", "extra_body": {"messages": [], "reasoning_effort": "low"}},
    )
    assert res.status_code == 400
    assert "messages" in res.text
    res = client.post("/api/config/models", json={"model": "m", "extra_body": []})
    assert res.status_code == 422


async def test_a_save_that_failed_to_write_is_applied_on_retry(
    served, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lovia.web.config import models as models_module

    client, runtime, app = served
    _add_model(client, id="chat")
    _add_model(client, id="quiet", model="openai:gpt-small", api_key="sk-q-12345678")
    roles = runtime.config.roles.model_copy(update={"aux": "quiet"})
    wanted = runtime.config.model_copy(update={"roles": roles})

    def full_disk(*args: Any, **kwargs: Any) -> None:
        raise OSError("disk full")

    save = models_module.save_config
    monkeypatch.setattr(models_module, "save_config", full_disk)
    with pytest.raises(OSError):
        await runtime.models.apply(wanted)
    assert runtime.config.roles.aux is None  # not adopted
    monkeypatch.setattr(models_module, "save_config", save)
    await runtime.models.apply(wanted)
    assert getattr(app.state.deps.title_model, "model", None) == "gpt-small"


def test_aux_role_serves_titles_with_its_extras(served) -> None:
    client, _runtime, app = served
    _add_model(client, id="chat")
    _add_model(
        client,
        id="quiet",
        model="openai:gpt-small",
        api_key="sk-quiet-abcdefgh",
        extra_body={"chat_template_kwargs": {"enable_thinking": False}},
    )
    client.put("/api/config/roles", json={"aux": "quiet"})
    deps = app.state.deps
    assert getattr(deps.title_model, "model", None) == "gpt-small"
    assert deps.title_model._extra_body == {
        "chat_template_kwargs": {"enable_thinking": False}
    }
    retired = deps.title_model
    closed = threading.Event()

    async def aclose() -> None:
        closed.set()

    retired.aclose = aclose  # type: ignore[method-assign]
    client.put("/api/config/roles", json={"aux": None})
    assert deps.title_model is None
    # The replaced aux provider is retired like the main one (after the
    # grace period for a title call caught mid-swap).
    assert closed.wait(timeout=5.0)


def test_duplicate_copies_the_profile_with_its_key(served) -> None:
    client, runtime, _app = served
    _add_model(client, id="m", name="Main", extra_body={"reasoning_effort": "high"})
    res = client.post("/api/config/models/m/duplicate")
    assert res.status_code == 201, res.text
    assert res.json()["id"] == "m-copy"
    copy = runtime.config.profile("m-copy")
    assert copy is not None
    assert copy.name == "Main copy"
    assert copy.api_key == "sk-secret-1234567890"  # never left the server
    assert copy.extra_body == {"reasoning_effort": "high"}
    assert runtime.config.roles.chat == "m"  # roles untouched
    # A second copy gets a unique id; unknown ids 404.
    assert client.post("/api/config/models/m/duplicate").json()["id"] == "m-copy-2"
    assert client.post("/api/config/models/nope/duplicate").status_code == 404


def test_delete_guards_the_default_and_nulls_role_refs(served) -> None:
    client, runtime, _app = served
    _add_model(client, id="chat-m")
    _add_model(client, id="eyes", model="glm-4.6v", vision="on")
    client.put("/api/config/roles", json={"vision": "eyes"})
    assert client.delete("/api/config/models/chat-m").status_code == 409
    assert client.delete("/api/config/models/nope").status_code == 404
    res = client.delete("/api/config/models/eyes")
    assert res.status_code == 200
    assert runtime.config.roles.vision is None
    assert [p.id for p in runtime.config.models] == ["chat-m"]


# ---------------------------------------------------------------- roles -


def test_role_switch_hot_swaps_the_served_agent(served) -> None:
    client, _runtime, app = served
    _add_model(client, id="a")
    _add_model(client, id="b", model="openai:gpt-5.5", api_key="sk-b-abcdefgh")
    deps = app.state.deps
    old = deps.agents["lovia"]
    events: list[tuple[str, dict]] = []
    deps.emit = lambda event, data: events.append((event, dict(data)))  # type: ignore[method-assign]
    assert client.put("/api/config/roles", json={"chat": "b"}).status_code == 200
    new = deps.agents["lovia"]
    assert new is not old  # atomically replaced, old runs keep their copy
    assert getattr(new.model, "model", None) == "gpt-5.5"
    assert (
        "config_changed",
        {
            "configured": True,
            "model": "openai:gpt-5.5",
            "profile_id": "b",
            "name": "openai:gpt-5.5",
        },
    ) in events


def test_roles_reject_unknown_ref_and_cleared_chat(served) -> None:
    client, _runtime, _app = served
    _add_model(client, id="a")
    assert client.put("/api/config/roles", json={"chat": "nope"}).status_code == 400
    assert client.put("/api/config/roles", json={"chat": None}).status_code == 400
    # Absent fields stay untouched; explicit null clears an aux role.
    client.put("/api/config/roles", json={"aux": "a"})
    assert _config_roles(client)["aux"] == "a"
    client.put("/api/config/roles", json={"aux": None})
    assert _config_roles(client)["aux"] is None


async def test_aux_role_off_makes_no_titles(
    served, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _runtime, app = served
    deps = app.state.deps
    deps.titles = True  # the fixture's app makes none of its own accord
    asked: list[str] = []

    async def run_title(session_id: str, *_args: Any) -> None:
        asked.append(session_id)

    monkeypatch.setattr(deps, "_run_title", run_title)
    _add_model(client, id="a")
    assert client.put("/api/config/roles", json={"aux": False}).status_code == 200
    assert _config_roles(client)["aux"] is False
    deps.schedule_title("off", "hi", None, "lovia")
    client.put("/api/config/roles", json={"aux": None})
    deps.schedule_title("on", "hi", None, "lovia")
    for task in list(deps._bg_tasks):
        await task
    assert asked == ["on"]


def _config_roles(client: TestClient) -> dict:
    return client.get("/api/config").json()["roles"]


def test_vision_role_wires_describe_image(served) -> None:
    client, _runtime, app = served
    # A text-only chat model (vision "off") plus an assigned vision profile.
    _add_model(client, id="blind", vision="off")
    _add_model(client, id="eyes", model="glm-4.6v", vision="on")
    client.put("/api/config/roles", json={"vision": "eyes"})
    agent = app.state.deps.agents["lovia"]
    assert "describe_image" in {t.name for t in agent.tools}


# --------------------------------------------------------------- search -


def test_search_settings_rebuild_tools_and_keep_keys_per_service(served) -> None:
    client, runtime, app = served
    _add_model(client)
    assert client.put("/api/config/search", json={"provider": "off"}).status_code == 200
    agent = app.state.deps.agents["lovia"]
    assert "web_search" not in {t.name for t in agent.tools}
    client.put(
        "/api/config/search",
        json={"provider": "tavily", "api_key": "tvly-secret-99", "trust_env": True},
    )
    agent = app.state.deps.agents["lovia"]
    assert "web_search" in {t.name for t in agent.tools}
    # Another service's key is its own; the first one stays for a way back.
    client.put(
        "/api/config/search", json={"provider": "exa", "api_key": "exa-key-12345"}
    )
    out = client.get("/api/config").json()["search"]
    assert out == {
        "provider": "exa",
        "keys": {
            "tavily": {"set": True, "hint": "tvl…t-99"},
            "exa": {"set": True, "hint": "exa…2345"},
        },
        "trust_env": True,  # left out: kept
    }
    # "" clears the picked service's key; trust_env null is the default.
    client.put("/api/config/search", json={"api_key": "", "trust_env": None})
    assert runtime.config.search.keys == {"tavily": "tvly-secret-99"}
    assert runtime.config.search.trust_env is None


def test_search_saves_before_a_model_is_configured(served) -> None:
    client, runtime, _app = served
    # Names no chat model: a first run can pick search before one.
    res = client.put("/api/config/search", json={"provider": "exa"})
    assert res.status_code == 200, res.text
    assert runtime.config.search.provider == "exa"


def test_testing_a_search_service_uses_the_form_s_settings(
    served, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, runtime, _app = served
    _add_model(client)
    # A pasted key's newline is not kept: in a header, httpx refuses it.
    res = client.put(
        "/api/config/search", json={"provider": "exa", "api_key": "exa-saved\n"}
    )
    assert res.status_code == 200, res.text
    assert runtime.config.search.keys == {"exa": "exa-saved"}
    # One a header cannot carry at all is refused, not saved.
    res = client.put("/api/config/search", json={"api_key": "exa\tkey"})
    assert res.status_code == 400 and "header" in res.text
    assert runtime.config.search.keys == {"exa": "exa-saved"}
    tried: list[object] = []
    answers: list[MCPStatus] = []

    async def fake_probe(cfg, timeout):
        tried.append((cfg.url, cfg.headers, cfg.trust_env))
        return answers.pop(0)

    monkeypatch.setattr("lovia.web.api.config.probe", fake_probe)
    answers.append(MCPStatus(ok=False, at=0, error="no answer within 30 s"))
    res = client.post(
        "/api/config/search/test", json={"provider": "tavily", "trust_env": True}
    )
    assert res.json() == {
        "ok": False,
        "service": None,
        "skipped": [{"service": "Tavily", "error": "no answer within 30 s"}],
    }
    # Tavily has no saved key: it goes keyless, through the proxy as asked.
    url, headers, trust_env = tried[-1]
    assert "tavily" in url and headers == {"X-Tavily-Access-Mode": "keyless"}
    assert trust_env is True
    # The saved: Exa, with its key — which never comes back in an error.
    answers.append(MCPStatus(ok=False, at=0, error="bad header: exa-saved"))
    res = client.post("/api/config/search/test", json={})
    assert tried[-1][1] == {"x-api-key": "exa-saved"}
    assert res.json()["skipped"][0]["error"] == "bad header: ***"
    # Listing tools is not enough: the one the search calls must be there.
    answers.append(MCPStatus(ok=True, at=0, tools=("web_fetch_exa",)))
    res = client.post("/api/config/search/test", json={})
    assert res.json()["skipped"] == [
        {"service": "Exa", "error": "the service no longer offers web_search_exa"}
    ]
    answers.append(MCPStatus(ok=True, at=0, tools=("web_search_exa", "web_fetch_exa")))
    assert client.post("/api/config/search/test", json={}).json() == {
        "ok": True,
        "service": "Exa",
        "skipped": [],
    }
    # Off: nothing to reach, nothing tried.
    assert client.post("/api/config/search/test", json={"provider": "off"}).json()["ok"]
    assert len(tried) == 4
    # Auto: in a search's order, saying which answers and why those before
    # it did not — through the proxy unless set to direct.
    answers.append(MCPStatus(ok=False, at=0, error="blocked"))
    answers.append(MCPStatus(ok=True, at=0, tools=("web_search_exa",)))
    res = client.post("/api/config/search/test", json={"provider": "auto"})
    assert res.json() == {
        "ok": True,
        "service": "Exa",
        "skipped": [{"service": "Parallel", "error": "blocked"}],
    }
    assert [t[0] for t in tried[-2:]] == [
        "https://mcp.parallel.ai/mcp",
        "https://mcp.exa.ai/mcp",
    ]
    assert tried[-1][2] is None  # as Settings → General says


# --------------------------------------------------------------- skills -


def _write_skill(
    root: Path, name: str, description: str = "Does a useful thing."
) -> None:
    d = root / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {description}\n---\nBody.\n",
        encoding="utf-8",
    )


def test_skills_block_in_get_config(served) -> None:
    client, _runtime, _app = served
    out = client.get("/api/config").json()["skills"]
    assert out == {"dirs": ["~/.agents/skills"]}


def test_skills_update_rebuilds_the_agent(
    served, tmp_path: Path, fake_home: Path
) -> None:
    client, runtime, app = served
    _write_skill(fake_home / ".agents" / "skills", "greet")
    _add_model(client)
    agent = app.state.deps.agents["lovia"]
    assert any(isinstance(p, Skills) for p in agent.plugins)
    res = client.put("/api/config/skills", json={"dirs": []})
    assert res.status_code == 200
    assert res.json()["config"]["skills"] == {"dirs": []}
    agent = app.state.deps.agents["lovia"]
    assert not any(isinstance(p, Skills) for p in agent.plugins)
    saved = json.loads((tmp_path / "home" / "config.json").read_text())
    assert saved["skills"] == {"dirs": []}
    assert runtime.config.skills.dirs == []


def test_skills_missing_dir_still_applies(served) -> None:
    # A nonexistent path is a warn-and-skip at build time, never a 400 —
    # otherwise a stale config.json could brick the hot-swap and the boot.
    client, runtime, _app = served
    _add_model(client)
    res = client.put("/api/config/skills", json={"dirs": ["~/definitely-nope"]})
    assert res.status_code == 200
    assert runtime.config.skills.dirs == ["~/definitely-nope"]


def test_skills_blank_entry_is_rejected(served) -> None:
    client, _runtime, _app = served
    _add_model(client)
    res = client.put("/api/config/skills", json={"dirs": ["  "]})
    assert res.status_code == 400
    message = res.json()["detail"]["message"]
    assert "skills" in message
    assert "non-empty" in message


def test_skills_scan_reports_each_root(served, tmp_path: Path) -> None:
    client, _runtime, _app = served
    project = tmp_path / ".agents" / "skills"
    _write_skill(project, "greet")
    broken = project / "broken"
    broken.mkdir(parents=True)
    (broken / "SKILL.md").write_text(
        "---\nname: broken\n---\nBody.\n", encoding="utf-8"
    )
    team = tmp_path / "team-skills"
    _write_skill(team, "greet", "A shadowed duplicate.")
    _add_model(client)
    dirs = [str(project), "~/.agents/skills", str(team)]
    assert client.put("/api/config/skills", json={"dirs": dirs}).status_code == 200

    res = client.get("/api/config/skills")
    assert res.status_code == 200
    assert res.headers["cache-control"] == "no-store"
    out = res.json()
    assert out["defaults"] == ["~/.agents/skills"]
    roots = {r["path"]: r for r in out["roots"]}
    assert set(roots) == set(dirs)

    first = roots[str(project)]
    assert first["kind"] == "custom"
    assert first["exists"] is True
    assert [s["name"] for s in first["skills"]] == ["greet"]
    assert first["skills"][0]["shadowed"] is False
    assert first["skills"][0]["description"] == "Does a useful thing."
    assert first["problems"][0]["dir"] == "broken"
    assert "description" in first["problems"][0]["error"]

    user_root = roots["~/.agents/skills"]
    assert user_root["kind"] == "default"
    assert user_root["exists"] is False
    assert user_root["skills"] == []

    team_root = roots[str(team)]
    assert team_root["kind"] == "custom"
    assert [(s["name"], s["shadowed"]) for s in team_root["skills"]] == [
        ("greet", True)
    ]


def test_skills_scan_keeps_identity_duplicates_visible(served, tmp_path: Path) -> None:
    # Two spellings of one directory stay two removable rows; only the
    # plugin roots are deduplicated.
    client, _runtime, _app = served
    _write_skill(tmp_path / "x", "greet")
    _add_model(client)
    dirs = [str(tmp_path / "x"), f"{tmp_path}{os.sep}.{os.sep}x"]
    assert client.put("/api/config/skills", json={"dirs": dirs}).status_code == 200
    roots = client.get("/api/config/skills").json()["roots"]
    assert [r["path"] for r in roots] == dirs
    assert [s["shadowed"] for s in roots[1]["skills"]] == [True]


def test_skills_refuse_a_relative_directory(served) -> None:
    client, runtime, _app = served
    _add_model(client)
    for entry in ("team-skills", ".agents/skills"):
        res = client.put("/api/config/skills", json={"dirs": [entry]})
        assert res.status_code == 400, res.text
        assert "loads by itself" in res.json()["detail"]["hint"]
    assert runtime.config.skills.dirs == ["~/.agents/skills"]


def test_skills_scan_lists_no_project_skills(served, tmp_path: Path) -> None:
    # The launch directory's own skills belong to its chats, not Settings.
    client, _runtime, _app = served
    _write_skill(tmp_path / ".agents" / "skills", "greet")
    _add_model(client)
    roots = client.get("/api/config/skills").json()["roots"]
    assert [r["path"] for r in roots] == ["~/.agents/skills"]


def test_skills_scan_works_unconfigured(served, fake_home: Path) -> None:
    # The pane must render (read-only) before any model exists.
    client, _runtime, _app = served
    _write_skill(fake_home / ".agents" / "skills", "greet")
    res = client.get("/api/config/skills")
    assert res.status_code == 200
    (root,) = res.json()["roots"]
    assert [s["name"] for s in root["skills"]] == ["greet"]


def test_skills_write_refuses_foreign_hosts(served) -> None:
    client, _runtime, _app = served
    res = client.put(
        "/api/config/skills",
        json={"dirs": []},
        headers={"host": "evil.example"},
    )
    assert res.status_code == 403


# ----------------------------------------------------------------- test -


def test_probe_endpoint_free_form(served, monkeypatch: pytest.MonkeyPatch) -> None:
    client, _runtime, _app = served
    seen: dict[str, object] = {}

    def fake_validate(conn, **kwargs):
        seen.update(model=conn.model, base_url=conn.base_url, key=conn.api_key)
        conn.context_window = 131_072
        conn.window_from_endpoint = True
        conn.available_models = ["deepseek-v4-pro", "deepseek-v4"]
        return ValidationOutcome.OK, "HTTP 200"

    monkeypatch.setattr("lovia.web.api.config.validate_connection", fake_validate)
    res = client.post(
        "/api/config/test",
        json={
            "model": "deepseek-v4",
            "base_url": "https://gw.example/v1",
            "api_key": "sk-t-123456",
        },
    )
    assert res.status_code == 200
    out = res.json()
    assert out["outcome"] == "ok"
    assert out["context_window"] == 131_072
    assert out["window_from_endpoint"] is True
    assert out["models"] == ["deepseek-v4-pro", "deepseek-v4"]
    assert out["note"] is None
    assert seen == {
        "model": "deepseek-v4",
        "base_url": "https://gw.example/v1",
        "key": "sk-t-123456",
    }


def test_a_model_keeps_its_proxy_setting_and_tests_with_the_form_s(
    served, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, runtime, _app = served
    monkeypatch.delenv("LOVIA_HTTP_TRUST_ENV", raising=False)
    _add_model(client, id="out", trust_env=False)
    _add_model(client, id="in")
    listed = {m["id"]: m for m in client.get("/api/config").json()["models"]}
    assert (listed["out"]["trust_env"], listed["in"]["trust_env"]) == (False, None)
    # A chat on it gets a provider routed as it says; unset, through the
    # proxy, as Settings → General does by default.
    lovia = client.app.state.deps.agents["lovia"]
    assert runtime.models.on_model(lovia, "in").model._trust_env is True
    assert runtime.models.on_model(lovia, "out").model._trust_env is False

    seen: list[object] = []

    def fake_validate(conn, **kwargs):
        seen.append(conn.trust_env)
        return ValidationOutcome.UNREACHABLE, "ConnectError"

    monkeypatch.setattr("lovia.web.api.config.validate_connection", fake_validate)
    # The form's choice, its "Default" (null) included; left out, the stored one.
    for sent in ({"trust_env": True}, {"trust_env": None}, {}):
        client.post("/api/config/test", json={"profile_id": "out", **sent})
    assert seen == [True, None, False]


def test_the_system_proxy_setting_routes_every_client_left_to_it(
    served, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, runtime, app = served
    # setenv/delenv first: monkeypatch then undoes what the runtime writes.
    monkeypatch.delenv("LOVIA_HTTP_TRUST_ENV", raising=False)
    _add_model(client)  # its own proxy setting left unset
    assert client.get("/api/config").json()["proxy"] == {
        "trust_env": None,
        "launch": runtime.launch_trust_env,
    }
    res = client.put("/api/config/proxy", json={"trust_env": False})
    assert res.status_code == 200, res.text
    assert res.json()["config"]["proxy"]["trust_env"] is False
    # Read by every client as it is built: the served model is rebuilt on it.
    assert os.environ["LOVIA_HTTP_TRUST_ENV"] == "0"
    assert app.state.deps.agents["lovia"].model._trust_env is False
    client.put("/api/config/proxy", json={"trust_env": True})
    assert app.state.deps.agents["lovia"].model._trust_env is True
    # A separate aux model follows it too: rebuilt on the new route.
    _add_model(client, id="aux")
    assert client.put("/api/config/roles", json={"aux": "aux"}).status_code == 200
    assert app.state.deps.title_model._trust_env is True
    client.put("/api/config/proxy", json={"trust_env": False})
    assert app.state.deps.title_model._trust_env is False
    # Null: back to how lovia was started.
    client.put("/api/config/proxy", json={"trust_env": None})
    assert runtime.config.trust_env is None
    assert os.environ.get("LOVIA_HTTP_TRUST_ENV") == runtime._launch_trust_env


def test_the_system_proxy_saves_before_a_model_is_configured(
    served, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, runtime, _app = served
    monkeypatch.delenv("LOVIA_HTTP_TRUST_ENV", raising=False)
    res = client.put("/api/config/proxy", json={"trust_env": False})
    assert res.status_code == 200, res.text
    assert runtime.config.trust_env is False
    assert os.environ["LOVIA_HTTP_TRUST_ENV"] == "0"


def test_voice_on_a_borrowed_model_takes_its_proxy_route(
    served, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, runtime, _app = served
    _add_model(client, id="out", trust_env=True)
    res = client.put("/api/config/voice", json={"connection": "out", "model": "asr"})
    assert res.status_code == 200, res.text
    built: dict[str, object] = {}
    monkeypatch.setattr(
        "lovia.web.config.runtime.openai_transcriber",
        lambda **kwargs: built.update(kwargs) or (lambda *a: None),
    )
    assert runtime.transcriber() is not None
    assert built["trust_env"] is True


def test_probe_endpoint_reuses_the_stored_key(
    served, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The UI can test a saved profile without ever holding its secret."""
    client, _runtime, _app = served
    _add_model(client, id="m")
    seen: dict[str, object] = {}

    def fake_validate(conn, **kwargs):
        seen.update(key=conn.api_key)
        conn.available_models = ["other-model"]
        return ValidationOutcome.OK, "HTTP 200"

    monkeypatch.setattr("lovia.web.api.config.validate_connection", fake_validate)
    res = client.post("/api/config/test", json={"profile_id": "m"})
    assert res.status_code == 200
    assert seen["key"] == "sk-secret-1234567890"  # stored, not round-tripped
    assert "does not list" in (res.json()["note"] or "")
    # An explicit "" means "probe keyless" — it must never silently
    # substitute the stored secret (the base URL is caller-chosen).
    client.post(
        "/api/config/test",
        json={"profile_id": "m", "api_key": "", "base_url": "https://elsewhere/v1"},
    )
    assert seen["key"] is None
    assert (
        client.post("/api/config/test", json={"profile_id": "nope"}).status_code == 404
    )
    assert client.post("/api/config/test", json={}).status_code == 400


# ------------------------------------------------------------- security -


def test_writes_refuse_foreign_hosts_without_auth(served) -> None:
    client, _runtime, _app = served
    res = client.post(
        "/api/config/models",
        json={"model": "x"},
        headers={"host": "evil.example"},
    )
    assert res.status_code == 403
    # Reads stay host-agnostic (they leak nothing beyond masked hints).
    assert (
        client.get("/api/config", headers={"host": "evil.example"}).status_code == 200
    )


def test_token_auth_lifts_the_host_restriction(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    loaded = _loaded(tmp_path)
    runtime = ConfigRuntime(
        deployment=Deployment(), loaded=loaded, store=ChatStore.in_memory()
    )
    app = create_app(
        {},
        store=runtime.store,
        config_runtime=runtime,
        titles=False,
        token="sesame",
    )
    assert runtime.models.require_local_host is False
    with TestClient(app, base_url="http://proxy.example") as client:
        headers = {"Authorization": "Bearer sesame"}
        assert (
            client.post(
                "/api/config/models",
                json={"model": "deepseek-v4-pro", "base_url": "https://gw/v1"},
                headers=headers,
            ).status_code
            == 201
        )
        # ...but the token itself is still required.
        assert client.get("/api/config").status_code == 401


# ------------------------------------------------------------ assistant -

ASSISTANT = "/api/config/assistant"


def _served_with(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, deployment: Deployment
) -> tuple[TestClient, ConfigRuntime]:
    monkeypatch.chdir(tmp_path)
    loaded = _loaded(tmp_path)
    runtime = ConfigRuntime(
        deployment=deployment, loaded=loaded, store=ChatStore.in_memory()
    )
    app = create_app(
        {},
        store=runtime.store,
        config_runtime=runtime,
        max_turns=runtime.max_turns(),
        titles=False,
    )
    return TestClient(app, base_url="http://localhost"), runtime


async def test_run_settings_apply_to_the_next_run(served) -> None:
    from lovia.web.followups import ASK_LINKS

    client, runtime, app = served
    _add_model(client)
    deps = app.state.deps
    # The web's turn limit and retries, where the file sets none.
    assert deps.max_turns_for("lovia") == 500
    assert deps.agents["lovia"].retry.max_attempts == 6
    told = deps.chat_agent(deps.agents["lovia"], None)
    assert told._fragments[-1](None) == ASK_LINKS
    res = client.put(ASSISTANT, json={"followups": False})
    assert res.status_code == 200, res.text
    assert res.json()["config"]["assistant"]["followups"] is False
    agent = deps.agents["lovia"]
    assert deps.chat_agent(agent, None) is agent


async def test_the_limits_are_the_files_to_set(served) -> None:
    client, runtime, app = served
    _add_model(client)
    # Settings never writes them: naming one in a save is refused.
    assert client.put(ASSISTANT, json={"max_turns": 5}).status_code == 422
    assert runtime.config.assistant.max_turns == 500
    assistant = runtime.config.assistant.model_copy(
        update={"max_turns": 7, "max_retries": 2}
    )
    await runtime.models.apply(
        runtime.config.model_copy(update={"assistant": assistant})
    )
    deps = app.state.deps
    assert deps.max_turns_for("lovia") == 7
    assert deps.agents["lovia"].retry.max_attempts == 3
    # ...and a later save from Settings keeps them.
    client.put(ASSISTANT, json={"search": False})
    assert json.loads(runtime.loaded.path.read_text())["assistant"]["max_turns"] == 7


def test_a_save_keeps_what_create_app_was_given_and_it_left_alone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from ..scripted_provider import ScriptedProvider

    class Renamed(ConfigRuntime):
        """Serves the assistant under a key of its own."""

        def build(self, config: WebConfig | None = None) -> Any:
            agents, aux = super().build(config)
            return {"mine": agent for agent in agents.values()}, aux

    monkeypatch.chdir(tmp_path)
    runtime = Renamed(
        deployment=Deployment(), loaded=_loaded(tmp_path), store=ChatStore.in_memory()
    )
    titler = ScriptedProvider([])
    app = create_app(
        {},
        store=runtime.store,
        config_runtime=runtime,
        max_turns=200,
        title_model=titler,
        titles=False,
    )
    with TestClient(app, base_url="http://localhost") as client:
        _add_model(client)
        deps = app.state.deps
        assert list(deps.agents) == ["mine"]
        # Neither the model's save nor a settings save swaps in a limit of
        # the file's, keyed by names this registry doesn't use.
        assert deps.max_turns_for("mine") == 200
        assert client.put(ASSISTANT, json={"search": False}).status_code == 200
        assert deps.max_turns_for("mine") == 200
        assert deps.title_model is titler
        # A save that changes one replaces it.
        _add_model(
            client, id="quiet", model="openai:gpt-small", api_key="sk-q-12345678"
        )
        client.put("/api/config/roles", json={"aux": "quiet"})
        assert getattr(deps.title_model, "model", None) == "gpt-small"


def test_transcribe_and_config_runtime_do_not_go_together(tmp_path: Path) -> None:
    runtime = ConfigRuntime(loaded=_loaded(tmp_path), store=ChatStore.in_memory())

    async def transcribe(request: Any) -> str:
        return ""

    with pytest.raises(UserError, match="transcribe= or config_runtime="):
        create_app({}, config_runtime=runtime, transcribe=transcribe)


async def test_the_first_save_that_serves_brings_the_aux_model_up(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.chdir(tmp_path)
    quiet = {"id": "quiet", "model": "gpt-small", "base_url": "https://gw.example/v1"}
    config = _lean().model_copy(
        update={
            "models": [
                ModelProfile(id="chat", model="openai:gpt-big"),  # no key yet
                ModelProfile(**quiet, api_key="sk-quiet-12345678"),
            ],
            "roles": Roles(chat="chat", aux="quiet"),
        }
    )
    loaded = _loaded(tmp_path)
    loaded.config = config
    runtime = ConfigRuntime(loaded=loaded, store=ChatStore.in_memory())
    assert not runtime.configured
    # As default_app boots unconfigured: no agents, no aux model built.
    app = create_app({}, store=runtime.store, config_runtime=runtime, titles=False)
    keyed = config.model_copy(
        update={
            "models": [
                ModelProfile(
                    id="chat", model="openai:gpt-big", api_key="sk-big-123456"
                ),
                config.models[1],
            ]
        }
    )
    await runtime.models.apply(keyed, persist=False)
    # The aux role is unchanged, but nothing served it until now.
    assert getattr(app.state.deps.title_model, "model", None) == "gpt-small"


def test_the_page_learns_the_mode_an_unset_chat_runs_in(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from lovia.web import WorkspaceSwitch

    client, runtime = _served_with(monkeypatch, tmp_path, Deployment(readonly=True))
    client.app.state.deps.workspace_switch = WorkspaceSwitch(modes=("readonly",))
    with client:
        # A chat with no mode stored runs the CLI agent's own workspace —
        # built in the default mode as this server runs it: name it.
        modes = client.get("/api/info").json()["workspace_modes"]
        assert modes["own"] == modes["default"] == "readonly"


def test_settings_reject_nulls(served) -> None:
    client, *_ = served
    assert client.put(ASSISTANT, json={"memory": None}).status_code == 400
    assert client.put(ASSISTANT, json={"mode": "nope"}).status_code == 422


def test_mode_change_rebuilds_the_agent_and_spares_a_held_copy(served) -> None:
    client, runtime, app = served
    _add_model(client)
    deps = app.state.deps
    held = deps.agents["lovia"]  # what an in-flight run would be holding
    assert workspace_of(held).policy.write == "allow"  # coding by default
    res = client.put(ASSISTANT, json={"mode": "readonly"})
    assert res.status_code == 200, res.text
    assistant = res.json()["config"]["assistant"]
    assert assistant["mode"] == assistant["effective_mode"] == "readonly"
    assert workspace_of(deps.agents["lovia"]).policy.write == "deny"
    assert workspace_of(held).policy.write == "allow"  # untouched
    saved = json.loads(runtime.loaded.path.read_text())
    assert saved["assistant"]["mode"] == "readonly"
    # What a new chat starts in.
    assert client.get("/api/agents/lovia").json()["mode"] == "readonly"


def test_auto_allow_change_reaches_the_command_policy(served) -> None:
    client, _runtime, app = served
    _add_model(client)
    deps = app.state.deps
    policy = workspace_of(deps.agents["lovia"]).policy
    assert policy.decide_command("ls").action == "allow"
    res = client.put(ASSISTANT, json={"auto_allow": []})
    assert res.status_code == 200, res.text
    policy = workspace_of(deps.agents["lovia"]).policy
    assert policy.decide_command("ls").action == "ask"


def test_assistant_settings_apply(served, tmp_path: Path) -> None:
    client, _runtime, app = served
    _add_model(client)
    res = client.put(
        ASSISTANT,
        json={"instructions": "Answer in haiku.", "subagents": True, "search": False},
    )
    assert res.status_code == 200, res.text
    agent = app.state.deps.agents["lovia"]
    assert agent.instructions.startswith("Answer in haiku.")
    assert any(type(p).__name__ == "Subagents" for p in agent.plugins)
    tools = {t.name for t in agent.tools}
    assert "web_search" not in tools and "web_fetch" in tools


def test_a_save_keeps_a_hand_edit_made_while_the_server_ran(served) -> None:
    client, runtime, app = served
    _add_model(client)
    path = runtime.loaded.path
    doc = json.loads(path.read_text())
    doc["assistant"]["max_turns"] = 77  # file-only: Settings never sends it
    doc["assistant"]["followups"] = False
    path.write_text(json.dumps(doc))

    res = client.put(ASSISTANT, json={"instructions": "Answer in haiku."})

    assert res.status_code == 200, res.text
    saved = json.loads(path.read_text())["assistant"]
    assert saved["max_turns"] == 77 and saved["followups"] is False
    assert saved["instructions"] == "Answer in haiku."
    # Taken in like a save of its own: the next run gets the edited limit.
    assert runtime.config.assistant.max_turns == 77
    assert app.state.deps.max_turns == 77
    # Its own writes are not mistaken for an edit.
    assert client.put(ASSISTANT, json={"search": False}).status_code == 200
    assert json.loads(path.read_text())["assistant"]["max_turns"] == 77


def test_a_save_never_overwrites_a_file_that_no_longer_loads(served) -> None:
    client, runtime, _app = served
    _add_model(client)
    path = runtime.loaded.path
    path.write_text('{"version": 3, "assistant": {')  # mid-edit

    res = client.put(ASSISTANT, json={"instructions": "Answer in haiku."})

    assert res.status_code == 400
    assert "invalid JSON" in res.json()["detail"]["message"]
    assert path.read_text() == '{"version": 3, "assistant": {'
    assert runtime.config.assistant.instructions == ""


@pytest.mark.skipif(
    os.name == "nt" or getattr(os, "geteuid", lambda: 1)() == 0,
    reason="needs POSIX permission bits that bind the test user",
)
def test_a_save_never_replaces_a_file_it_cannot_read(served) -> None:
    client, runtime, _app = served
    _add_model(client)
    path = runtime.loaded.path
    before = path.read_text()
    path.chmod(0o200)  # writable, so the write guard passes; not readable
    try:
        res = client.put(ASSISTANT, json={"instructions": "Answer in haiku."})
    finally:
        path.chmod(0o600)
    assert res.status_code == 400
    assert "cannot read" in res.json()["detail"]["message"]
    assert path.read_text() == before


def test_one_agent_is_served_and_keeps_one_memory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from lovia.plugins import Memory
    from lovia.web.store import ChatMeta

    deployment = Deployment(workspace=str(tmp_path), home=tmp_path / "home")
    client, runtime = _served_with(monkeypatch, tmp_path, deployment)
    with client:
        _add_model(client)
        client.put(ASSISTANT, json={"memory": True})
        deps = client.app.state.deps
        assert list(deps.agents) == ["lovia"]
        (first,) = [p for p in deps.agents["lovia"].plugins if isinstance(p, Memory)]
        # The same plugin across applies: a run still on the old agent and
        # the editor on the new one share its locks.
        client.put(ASSISTANT, json={"search": False})
        (again,) = [p for p in deps.agents["lovia"].plugins if isinstance(p, Memory)]
        assert again is first
        (info,) = client.get("/api/agents").json()
        assert info["memory_projects"] is True and info["mode"] == "coding"
        # A chat stored under another agent (from when there were several)
        # runs on this one.
        orphan = ChatMeta(id="s", title=None, agent="old", created_at=0, updated_at=0)
        assert deps.agent_of(orphan) == "lovia"


def test_a_background_child_runs_on_the_same_turn_limit(served) -> None:
    from lovia.plugins import Subagents

    client, _runtime, app = served
    _add_model(client)
    assert client.put(ASSISTANT, json={"subagents": True}).status_code == 200
    deps = app.state.deps
    (plugin,) = [p for p in deps.agents["lovia"].plugins if isinstance(p, Subagents)]
    (child,) = plugin.agents
    # The plugin sets no limit of its own, so a child run gets the server's,
    # whatever its name (deps.name_of finds no registry key for it).
    assert plugin.max_turns is None and plugin.budget is None
    assert deps.name_of(child) == child.name == "lovia.sub"
    assert deps.max_turns_for(child.name) == 500


def test_the_build_hooks_use_the_current_settings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    deployment = Deployment(workspace=str(tmp_path), home=tmp_path / "home")
    client, runtime = _served_with(monkeypatch, tmp_path, deployment)
    with client:
        _add_model(client)
        lovia = client.app.state.deps.agents["lovia"]
        built = runtime.workspace_for(lovia, tmp_path, "coding")
        assert built.policy.decide_command("ls").action == "allow"
        client.put(ASSISTANT, json={"auto_allow": [], "instructions": "Be strict."})
        # Read on every run: a copy from before the save gets them too.
        built = runtime.workspace_for(lovia, tmp_path, "coding")
        assert built.policy.decide_command("ls").action == "ask"
        assert runtime.agent_for(lovia, tmp_path).instructions.startswith("Be strict.")


def test_max_tokens_round_trips_through_a_profile(served) -> None:
    client, _runtime, app = served
    out = _add_model(client, max_tokens=4096)
    model = out["config"]["models"][0]
    assert model["max_tokens"] == 4096
    assert app.state.deps.agents["lovia"].model._max_tokens == 4096


def test_a_note_round_trips_on_one_line_and_is_capped(served) -> None:
    client, runtime, _app = served
    out = _add_model(client, note="  fast and cheap;\n good for summaries ")
    (model,) = out["config"]["models"]
    assert model["note"] == "fast and cheap; good for summaries"
    assert runtime.config.models[0].note == model["note"]
    # Blank: no note.
    url = f"/api/config/models/{model['id']}"
    res = client.put(url, json={"model": "deepseek-v4-pro", "note": " "})
    assert res.status_code == 200, res.text
    assert res.json()["config"]["models"][0]["note"] is None
    res = client.put(url, json={"model": "deepseek-v4-pro", "note": "x" * 201})
    assert res.status_code == 422
    assert runtime.config.models[0].note is None
    res = client.put(url, json={"model": "deepseek-v4-pro", "note": "x" * 200})
    assert res.json()["config"]["models"][0]["note"] == "x" * 200


@pytest.mark.parametrize(
    ("deployment", "lock"),
    [
        (Deployment(readonly=True), "readonly"),
        (Deployment(workspace=None), "no_workspace"),
    ],
)
def test_locked_workspace_settings_refuse_server_side(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, deployment: Deployment, lock: str
) -> None:
    client, runtime = _served_with(monkeypatch, tmp_path, deployment)
    with client:
        assert client.get("/api/config").json()["permissions"]["lock"] == lock
        res = client.put(ASSISTANT, json={"mode": "readonly"})
        assert res.status_code == 403
        assert res.json()["detail"]["code"] == "workspace_locked"
        res = client.put(ASSISTANT, json={"auto_allow": []})
        assert res.status_code == 403
        # Other settings stay editable from the browser, the unchanged
        # permissions a whole-form save sends back included.
        res = client.put(ASSISTANT, json={"search": False, "mode": "coding"})
        assert res.status_code == 200, res.text
    assert runtime.config.assistant.mode == "coding"
    assert runtime.config.assistant.search is False


def test_readonly_flag_shows_the_effective_mode(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    client, _runtime = _served_with(monkeypatch, tmp_path, Deployment(readonly=True))
    with client:
        cfg = client.get("/api/config").json()
    # The file keeps the user's choice; runs get what the flag allows.
    assistant = cfg["assistant"]
    assert assistant["mode"] == "coding"
    assert assistant["effective_mode"] == "readonly"
    assert cfg["permissions"]["modes"] == ["readonly"]


def test_settings_offer_every_mode_without_a_flag(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    client, _runtime = _served_with(monkeypatch, tmp_path, Deployment())
    with client:
        permissions = client.get("/api/config").json()["permissions"]
        assert permissions["modes"] == ["readonly", "coding", "trusted"]
        assert permissions["lock"] is None
        res = client.put(ASSISTANT, json={"mode": "trusted"})
        assert res.status_code == 200, res.text


def test_read_only_config_boots_and_refuses_every_write(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    client, runtime = _served_with(monkeypatch, tmp_path, Deployment())
    monkeypatch.setattr(storage, "config_writable", lambda path: False)
    monkeypatch.setattr("lovia.web.config.models.config_writable", lambda path: False)
    with client:
        cfg = client.get("/api/config").json()
        assert cfg["writable"] is False
        for method, url, body in (
            ("post", "/api/config/models", {"model": "m"}),
            ("put", ASSISTANT, {"memory": False}),
            ("put", "/api/config/search", {"provider": "off"}),
            ("put", "/api/config/skills", {"dirs": []}),
        ):
            res = client.request(method.upper(), url, json=body)
            assert res.status_code == 409, url
            assert res.json()["detail"]["code"] == "config_read_only"
    assert not runtime.loaded.path.exists()


def test_config_writable_follows_file_and_directory(tmp_path: Path) -> None:
    import os
    import stat

    target = tmp_path / "a" / "b" / "config.json"
    assert storage.config_writable(target)  # nearest existing dir is writable
    target.parent.mkdir(parents=True)
    target.write_text("{}")
    assert storage.config_writable(target)
    target.chmod(stat.S_IRUSR)
    try:
        if os.access(target, os.W_OK):  # pragma: no cover - running as root
            pytest.skip("permission bits are not enforced for this user")
        assert not storage.config_writable(target)
    finally:
        target.chmod(stat.S_IRUSR | stat.S_IWUSR)


def test_settings_save_before_any_model_and_apply_when_one_arrives(served) -> None:
    client, runtime, app = served
    res = client.put(ASSISTANT, json={"mode": "readonly"})
    assert res.status_code == 200, res.text
    saved = json.loads(runtime.loaded.path.read_text())
    assert saved["version"] == 4
    assert saved["assistant"]["mode"] == "readonly"
    _add_model(client)
    assert workspace_of(app.state.deps.agents["lovia"]).policy.write == "deny"
