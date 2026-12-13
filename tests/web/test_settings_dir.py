"""``create_app(agent, settings_dir=)``: your own agent, on the models its
end users configure in Settings → Models, each chat on the one it picked."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Iterator

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from lovia import Agent, Subagents, Todo, UserError, tool  # noqa: E402
from lovia.context import Compaction  # noqa: E402
from lovia.workspace import Workspace  # noqa: E402
from lovia.web import create_app  # noqa: E402
from lovia.web.config import (  # noqa: E402
    ConfigRuntime,
    LoadedConfig,
    ModelProfile,
    WebConfig,
    storage,
)
from lovia.web.config import models as models_module  # noqa: E402
from lovia.web.store import ChatStore  # noqa: E402

from ..scripted_provider import call, text  # noqa: E402
from .test_chat_model import Model, _runs, _send  # noqa: E402
from .test_subagent_fork import _Model, _settled  # noqa: E402


@tool
def lookup(key: str) -> str:
    """Look a key up."""
    return key


def _template(**kw: Any) -> Agent[Any]:
    return Agent(
        **{
            "name": "analyst",
            "instructions": "You analyse data.",
            "tools": [lookup],
            "plugins": [Todo()],
            **kw,
        }
    )


@pytest.fixture
def made(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, list[Any]]:
    """Every provider made, by model name. One a test put in ``made`` first
    is handed back as it is."""
    monkeypatch.chdir(tmp_path)
    built: dict[str, list[Any]] = {}

    def make(model: str, **kw: Any) -> Any:
        if model.startswith("bad"):
            raise ValueError("no such vendor")
        if model in built:
            return built[model][0]
        provider = Model(model, vision=bool(kw.get("supports_vision")))
        built.setdefault(model, []).append(provider)
        return provider

    monkeypatch.setattr(models_module, "provider_from_string", make)
    return built


@pytest.fixture
def serve(
    made: dict[str, list[Any]], tmp_path: Path
) -> Iterator[Callable[..., TestClient]]:
    clients: list[TestClient] = []

    def start(agent: Agent[Any] | None = None, **kw: Any) -> TestClient:
        app = create_app(
            agent or _template(),
            settings_dir=tmp_path / "settings",
            store=ChatStore.in_memory(),
            titles=False,
            **kw,
        )
        client = TestClient(app, base_url="http://localhost").__enter__()
        clients.append(client)
        return client

    yield start
    for client in clients:
        client.__exit__(None, None, None)


def _add(client: TestClient, name: str, **extra: Any) -> None:
    res = client.post(
        "/api/config/models",
        json={
            "name": name,
            "model": f"{name}-model",
            "base_url": "https://gw.example/v1",
            "api_key": "k",
            **extra,
        },
    )
    assert res.status_code == 201, res.text


def test_unconfigured_it_shows_the_first_run_setup(serve) -> None:
    client = serve()
    info = client.get("/api/info").json()
    assert info["configured"] is False and info["agents"] == []
    assert info["features"]["chat_model"] is True
    assert info["features"]["settings"] is False
    body = client.get("/api/config").json()
    assert list(body) == [
        "configured",
        "missing",
        "writable",
        "scope",
        "defaults",
        "models",
        "roles",
    ]
    assert body["configured"] is False


def test_a_configured_model_serves_the_agent_as_built(serve, made) -> None:
    template = _template()
    client = serve(template)
    _add(client, "main")
    assert client.get("/api/info").json()["configured"] is True
    served = client.app.state.deps.agents["analyst"]  # type: ignore[attr-defined]
    assert served.model is made["main-model"][0]
    assert served.instructions == template.instructions
    assert served.tools == template.tools
    assert served.plugins == template.plugins
    assert template.model is None  # the template itself is left alone
    _send(client)
    assert _runs(made) == {"main-model": 1}


def test_a_chat_picks_another_model(serve, made) -> None:
    client = serve()
    _add(client, "main")
    _add(client, "fast")
    sid = _send(client, model="fast")
    _send(client, session_id=sid)
    _send(client)
    _send(client, model="main")
    assert _runs(made) == {"main-model": 2, "fast-model": 2}
    # A pick of the default runs on the provider the agent is served on.
    assert len(made["main-model"]) == 1


def test_run_history_names_each_runs_model_as_settings_does(serve) -> None:
    client = serve()
    _add(client, "main")
    _add(client, "fast")
    _send(client, model="fast")
    _send(client)

    def labels() -> list[tuple[str, str | None]]:
        history = client.get("/api/runs/history").json()
        return [(r["model"], r["model_label"]) for r in history]

    assert labels() == [("main-model", "main"), ("fast-model", "fast")]
    # Read at request time: a model no profile is on any more has no label.
    assert client.delete("/api/config/models/fast").status_code == 200
    assert labels() == [("main-model", "main"), ("fast-model", None)]


def test_the_assistants_settings_are_not_there(serve) -> None:
    client = serve()
    _add(client, "main")
    res = client.put("/api/config/assistant", json={"memory": False})
    assert res.status_code == 404
    assert "assistant" not in client.get("/api/config").json()


def test_a_profiles_window_reaches_the_compaction(serve) -> None:
    client = serve()
    _add(client, "main", context_window=64_000)
    _add(client, "fast", context_window=32_000)
    deps = client.app.state.deps  # type: ignore[attr-defined]
    served = deps.agents["analyst"]
    assert isinstance(served.context_policy, Compaction)
    assert served.context_policy.context_window == 64_000
    fast = deps.models.on_model(served, "fast")
    assert fast.context_policy.context_window == 32_000


def test_a_config_already_there_is_served_at_start(made, tmp_path: Path, serve) -> None:
    config = WebConfig(
        models=[
            ModelProfile(
                id="main", model="main-model", base_url="https://gw/v1", api_key="k"
            )
        ]
    )
    storage.protect_home(tmp_path / "settings")
    storage.save_config(config, storage.config_path(tmp_path / "settings"))
    client = serve()
    assert client.get("/api/info").json()["agents"] == ["analyst"]
    _send(client)
    assert _runs(made) == {"main-model": 1}


def test_a_template_with_a_model_is_refused(tmp_path: Path) -> None:
    with pytest.raises(UserError) as caught:
        create_app(_template(model=Model("own")), settings_dir=tmp_path / "s")
    assert caught.value.hint is not None and "model=None" in caught.value.hint


def test_an_aux_model_in_code_is_refused(tmp_path: Path) -> None:
    with pytest.raises(UserError, match="title_model") as caught:
        create_app(_template(), settings_dir=tmp_path / "s", title_model=Model("aux"))
    assert caught.value.hint is not None


def test_a_config_runtime_with_it_is_refused(tmp_path: Path) -> None:
    path = storage.config_path(tmp_path / "home")
    loaded = LoadedConfig(WebConfig(), path, storage.display_path(path), exists=False)
    runtime = ConfigRuntime(loaded=loaded, store=ChatStore.in_memory())
    with pytest.raises(UserError, match="config_runtime") as caught:
        create_app(_template(), settings_dir=tmp_path / "s", config_runtime=runtime)
    assert caught.value.hint is not None


def test_a_settings_dir_inside_a_workspace_is_refused(tmp_path: Path) -> None:
    agent = _template(plugins=[Workspace.local(str(tmp_path))])
    inside = tmp_path / "keys"
    with pytest.raises(UserError, match="workspace") as caught:
        create_app(agent, settings_dir=inside)
    assert caught.value.hint is not None
    assert not inside.exists()  # refused before anything was written


def test_a_settings_dir_beside_a_workspace_is_fine(serve, tmp_path: Path) -> None:
    (tmp_path / "sett").mkdir()
    # "settings" starts like the workspace's "sett", but is not inside it.
    agent = _template(plugins=[Workspace.local(str(tmp_path / "sett"))])
    client = serve(agent)
    assert client.get("/api/info").json()["configured"] is False


def test_a_subagent_task_runs_on_the_chats_model(serve, made) -> None:
    made["main-model"] = [_Model("main-model", [], [])]
    made["fast-model"] = [
        _Model(
            "fast-model",
            [call("spawn_subagent", {"prompt": "dig"}), text("ok"), text("noted")],
            [text("dug")],
        )
    ]
    helper = Agent(name="helper", instructions="Dig into things.")
    client = serve(_template(plugins=[Subagents(helper)]))
    _add(client, "main")
    _add(client, "fast")
    res = client.post("/api/chat", json={"message": "look into X", "model": "fast"})
    assert res.status_code == 200, res.text
    task = _settled(client, res.json()["session_id"], 1)
    assert task.model == "fast"
    assert len(made["fast-model"][0].views[True]) == 1
    assert made["main-model"][0].views[True] == []
