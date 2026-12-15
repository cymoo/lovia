"""Tests for the ``python -m lovia.web`` command-line launcher."""

from __future__ import annotations

import os
import socket
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Callable, cast

import pytest

pytest.importorskip("fastapi")

from lovia import Agent, Memory, RetryPolicy, __version__  # noqa: E402
from lovia.context import Compaction  # noqa: E402
from lovia.exceptions import UserError  # noqa: E402
from lovia.web import ChatStore  # noqa: E402
from lovia.web import __main__ as cli  # noqa: E402
from lovia.web import builder, default  # noqa: E402
from lovia.workspace import Workspace, workspace_of  # noqa: E402
from lovia.web.config import (  # noqa: E402
    AssistantConfig,
    ModelProfile,
    SearchConfig,
    SkillsConfig,
    WebConfig,
    resolve_skills_dirs,
)


# ---------------------------------------------------------------- skills -


def test_resolve_skills_project_before_global(tmp_path: Path, fake_home: Path) -> None:
    project = tmp_path / ".agents" / "skills"
    project.mkdir(parents=True)
    user = fake_home / ".agents" / "skills"
    user.mkdir(parents=True)
    # The project's own first — on duplicate skill names it wins.
    assert resolve_skills_dirs(SkillsConfig(), tmp_path) == [project, user]
    # No project, no project skills.
    assert resolve_skills_dirs(SkillsConfig()) == [user]


def test_resolve_skills_reads_no_launch_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".agents" / "skills").mkdir(parents=True)
    assert resolve_skills_dirs(SkillsConfig()) == []
    assert resolve_skills_dirs(None) == []


def test_resolve_skills_removed_default_not_loaded(fake_home: Path) -> None:
    # Removing the global default from the list is how it gets disabled.
    (fake_home / ".agents" / "skills").mkdir(parents=True)
    assert resolve_skills_dirs(SkillsConfig(dirs=[])) == []


def test_skills_dirs_refuse_relative_entries() -> None:
    with pytest.raises(ValueError, match="not a global path"):
        SkillsConfig(dirs=["team-skills"])


def test_skills_dirs_drop_the_old_project_default() -> None:
    # Saved files carry the pre-0.9.179 default; it loads by itself now.
    cfg = SkillsConfig(dirs=[".agents/skills", "./.agents/skills", "~/.agents/skills"])
    assert cfg.dirs == ["~/.agents/skills"]


def test_resolve_skills_custom_dir_expands_user(fake_home: Path) -> None:
    target = fake_home / "team"
    target.mkdir()
    assert resolve_skills_dirs(SkillsConfig(dirs=["~/team"])) == [target]


def test_resolve_skills_missing_dir_skipped_never_raises(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # A stale path in config.json must never make the server unbootable.
    monkeypatch.chdir(tmp_path)
    with caplog.at_level("DEBUG", logger="lovia.web.config"):
        assert resolve_skills_dirs(SkillsConfig(dirs=["~/definitely-nope"])) == []
    assert "skipped" in caplog.text


def test_resolve_skills_dedupes_by_identity(tmp_path: Path) -> None:
    (tmp_path / "x").mkdir()
    dirs = [str(tmp_path / "x"), f"{tmp_path}{os.sep}.{os.sep}x"]
    assert resolve_skills_dirs(SkillsConfig(dirs=dirs)) == [tmp_path / "x"]
    # The project's own directory listed globally too: loaded once.
    (tmp_path / ".agents" / "skills").mkdir(parents=True)
    listed = SkillsConfig(dirs=[str(tmp_path / ".agents" / "skills")])
    assert resolve_skills_dirs(listed, tmp_path) == [tmp_path / ".agents" / "skills"]


# ----------------------------------------------------------------- memory -


def test_resolve_memory_disabled() -> None:
    assert builder.resolve_memory(False, "./anywhere") is None


def test_default_agent_memory_lives_in_the_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fake_home: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    home = tmp_path / "home"
    agent = builder.build_agent(
        builder.Deployment(workspace=str(tmp_path), home=home),
        ChatStore.in_memory(),
        _provider(),
    )
    (mem,) = [p for p in agent.plugins if isinstance(p, Memory)]
    assert mem.index is not None  # default builds both the notes and archive tiers
    assert (home / "memory").is_dir()
    # Nothing under the launch directory, nor the default home.
    assert not (tmp_path / ".lovia").exists()
    assert not (fake_home / ".lovia" / "memory").exists()


def test_resolve_memory_explicit_dir(tmp_path: Path) -> None:
    target = tmp_path / "mem"
    mem = builder.resolve_memory(True, str(target))
    assert isinstance(mem, Memory)
    assert target.is_dir()


def test_resolve_memory_path_is_file(tmp_path: Path) -> None:
    f = tmp_path / "notadir"
    f.write_text("x", encoding="utf-8")
    with pytest.raises(UserError, match="not a directory"):
        builder.resolve_memory(True, str(f))


# ------------------------------------------------------------ built-in tools -


def test_resolve_tools_includes_builtins() -> None:
    names = {t.name for t in builder.resolve_tools()}
    assert {"now", "web_fetch"} <= names


def test_resolve_tools_searches_by_default_and_not_when_off() -> None:
    # Built without a connection: one opens only when the model searches.
    assert "web_search" in {t.name for t in builder.resolve_tools()}
    names = {t.name for t in builder.resolve_tools(SearchConfig(provider="off"))}
    assert names == {"now", "web_fetch"}
    names = {t.name for t in builder.resolve_tools(web_search=False)}
    assert names == {"now", "web_fetch"}


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ({"backend": "off", "tavily_api_key": "k"}, ("off", {"tavily": "k"})),
        ({"backend": "auto", "tavily_api_key": "k"}, ("tavily", {"tavily": "k"})),
        ({"backend": "tavily", "tavily_api_key": "k"}, ("tavily", {"tavily": "k"})),
        ({"tavily_api_key": "k"}, ("tavily", {"tavily": "k"})),
        ({"backend": "auto"}, ("auto", {})),
        ({"backend": "ddg"}, ("auto", {})),
        ({"backend": "ddg", "tavily_api_key": "k"}, ("auto", {"tavily": "k"})),
    ],
)
def test_a_saved_search_backend_carries_over(
    before: dict[str, str], after: tuple[str, dict[str, str]]
) -> None:
    # Off stays off: a search turned off is never quietly turned back on.
    # A Tavily key is kept whatever was picked, for a way back to it.
    search = SearchConfig.model_validate(before)
    assert (search.provider, search.keys) == after


# ---------------------------------------------------------- instructions -


def test_resolve_instructions_custom_alone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    assert builder.resolve_instructions("  be terse \n") == "be terse"


def _project(*files: tuple[Path, str]) -> str:
    """The project section ``resolve_instructions`` renders for ``files``."""
    tagged = [
        f'<project_instructions path="{p.as_posix()}">\n{text}\n</project_instructions>'
        for p, text in files
    ]
    return "\n\n".join([builder.PROJECT_INSTRUCTIONS_LEAD, *tagged])


def test_resolve_instructions_convention_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "AGENTS.md").write_text("conventional prompt", encoding="utf-8")
    # The project's file never displaces the assistant's own prompt.
    assert builder.resolve_instructions() == (
        builder.GENERIC_INSTRUCTIONS
        + "\n\n"
        + _project((tmp_path.resolve() / "AGENTS.md", "conventional prompt"))
    )


def test_resolve_instructions_custom_then_agents_md(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "AGENTS.md").write_text("project rules", encoding="utf-8")
    assert builder.resolve_instructions("be terse") == (
        "be terse\n\n" + _project((tmp_path.resolve() / "AGENTS.md", "project rules"))
    )


def test_resolve_instructions_generic_fallback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    assert builder.resolve_instructions() == builder.GENERIC_INSTRUCTIONS


def test_resolve_instructions_layers_a_repositorys_agents_md_files(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    repo = tmp_path.resolve() / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "pkg").mkdir()
    (repo / "AGENTS.md").write_text("repo rules\n", encoding="utf-8")
    # At the Git root and below it alike, each file tagged with its path.
    assert builder.resolve_instructions("be terse", repo) == (
        "be terse\n\n" + _project((repo / "AGENTS.md", "repo rules"))
    )

    caplog.set_level("DEBUG", logger="lovia.web.builder")
    assert builder.resolve_instructions("be terse", repo / "pkg") == (
        "be terse\n\n" + _project((repo / "AGENTS.md", "repo rules"))
    )
    # Outermost first.
    (repo / "pkg" / "AGENTS.md").write_text("pkg rules", encoding="utf-8")
    assert builder.resolve_instructions("", repo / "pkg") == (
        builder.GENERIC_INSTRUCTIONS
        + "\n\n"
        + _project(
            (repo / "AGENTS.md", "repo rules"),
            (repo / "pkg" / "AGENTS.md", "pkg rules"),
        )
    )
    assert (
        f"instructions from {repo.as_posix()}/AGENTS.md, "
        f"{repo.as_posix()}/pkg/AGENTS.md" in caplog.text
    )

    # A file the rules hide is left out, and the log says so.
    denied = builder.WorkspacePolicy(denied_paths=(f"{repo.as_posix()}/AGENTS.md",))
    assert builder.resolve_instructions("", repo / "pkg", denied).endswith(
        _project((repo / "pkg" / "AGENTS.md", "pkg rules"))
    )
    assert f"not using {repo.as_posix()}/AGENTS.md: a workspace rule" in caplog.text


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges")
def test_an_agents_md_linking_to_this_servers_config_is_not_loaded(
    tmp_path: Path,
) -> None:
    # `--home` elsewhere: its config.json holds the model keys. The rule that
    # keeps the agent's tools off it keeps it out of the prompt too.
    home = tmp_path.resolve() / "home"
    home.mkdir()
    (home / "config.json").write_text('{"key": "sk-SECRET"}', encoding="utf-8")
    proj = tmp_path.resolve() / "proj"
    proj.mkdir()
    (proj / "AGENTS.md").symlink_to(home / "config.json")
    deployment = builder.Deployment(workspace=str(proj), home=home)
    policy = builder.instructions_policy(deployment)
    assert (
        builder.resolve_instructions("", proj, policy) == builder.GENERIC_INSTRUCTIONS
    )
    config = _agent_config(memory=False)
    agent = builder.build_agent(
        deployment, ChatStore.in_memory(), _provider(), config=config
    )
    assert "SECRET" not in str(agent.instructions)


# ------------------------------------------------------------- workspace -


def _ws_config(**fields: object) -> AssistantConfig:
    return AssistantConfig.model_validate(fields)


def test_resolve_workspace_disabled() -> None:
    assert builder.resolve_workspace(builder.Deployment(workspace=None)) is None


def test_resolve_workspace_default_mode_is_coding(tmp_path: Path) -> None:
    ws = builder.resolve_workspace(builder.Deployment(workspace=str(tmp_path)))
    assert ws is not None
    # Matches the core ``Workspace.local`` default: writes allowed inside the
    # root, reads anywhere, but shell goes through approval — no unprompted
    # shell (that posture is ``trusted``, now opt-in).
    assert ws.policy.shell_default == "ask"
    assert ws.policy.read_outside == "allow"
    assert ws.policy.write == "allow"


@pytest.mark.parametrize("mode", ["readonly", "coding"])
def test_resolve_workspace_commands_follow_the_system_proxy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    # Settings → System proxy covers the shell too: on, commands get the
    # machine's proxy the scrubbed environment would drop; off, none.
    monkeypatch.setattr(
        "urllib.request.getproxies", lambda: {"https": "http://127.0.0.1:7890"}
    )
    deployment = builder.Deployment(workspace=str(tmp_path))
    monkeypatch.setenv("LOVIA_HTTP_TRUST_ENV", "1")
    ws = builder.resolve_workspace(deployment, _ws_config(mode=mode))
    assert ws is not None and ws.env is not None
    assert ws.env["HTTPS_PROXY"] == "http://127.0.0.1:7890"
    monkeypatch.setenv("LOVIA_HTTP_TRUST_ENV", "0")
    ws = builder.resolve_workspace(deployment, _ws_config(mode=mode))
    assert ws is not None and ws.env is None


async def test_no_mode_reads_the_api_keys_of_a_home_inside_the_workspace(
    tmp_path: Path,
) -> None:
    # `lovia web --home ./.lovia`: config.json sits inside the root, where
    # reads are otherwise always allowed.
    deployment = builder.Deployment(workspace=str(tmp_path), home=tmp_path / ".lovia")
    for mode in ("readonly", "coding", "trusted"):
        ws = builder.resolve_workspace(deployment, _ws_config(mode=mode))
        assert ws is not None
        session = await ws.open()
        assert session.decide_path(".lovia/config.json").action == "deny", mode
        # Which project MCP servers are on is the person's to decide: an
        # agent that could write the record would turn its own server on.
        assert session.decide_path(".lovia/mcp-projects.json").action == "deny", mode
        # Nor the paired browsers, or the file a save renames into place:
        # one written by the agent would pair a browser of its own.
        for name in (
            "web-pairings-127.0.0.1-5683.json",
            "web-pairings-__1-5683.json.x1.tmp",
        ):
            assert session.decide_path(f".lovia/{name}").action == "deny", mode
        assert session.decide_path(".lovia/workspace/a.md").action == "allow", mode
        await session.close()
    # In the default home config.json and the extension trees are the
    # workspace baseline's to name; the records are named here either way.
    decisions, pairings = builder._home_secrets(builder.Deployment())
    assert decisions.endswith("/.lovia/mcp-projects.json")
    assert pairings.endswith("/.lovia/web-pairings*")


def test_resolve_workspace_mode_from_config(tmp_path: Path) -> None:
    ws = builder.resolve_workspace(
        builder.Deployment(workspace=str(tmp_path)),
        _ws_config(mode="readonly"),
    )
    assert ws is not None
    assert ws.policy.write == "deny"
    assert ws.policy.allow_shell is False


def test_coding_auto_allows_inspection_and_dev_tools_by_default(
    tmp_path: Path,
) -> None:
    ws = builder.resolve_workspace(builder.Deployment(workspace=str(tmp_path)))
    assert ws is not None
    for cmd in ("ls", "pwd", "echo hi", "git status", "pytest -q", "ruff check ."):
        assert ws.policy.decide_command(cmd).action == "allow", cmd
    # Everything else still asks, and the baseline still bites.
    assert ws.policy.decide_command("python app.py").action == "ask"
    assert ws.policy.decide_command("git push origin main").action == "ask"
    assert ws.policy.decide_command("git push --force").action == "deny"


def test_auto_allow_bundles_from_config(tmp_path: Path) -> None:
    deployment = builder.Deployment(workspace=str(tmp_path))
    none = builder.resolve_workspace(deployment, _ws_config(auto_allow=[]))
    assert none is not None and none.policy.decide_command("ls").action == "ask"
    only = builder.resolve_workspace(deployment, _ws_config(auto_allow=["read-only"]))
    assert only is not None
    assert only.policy.decide_command("ls").action == "allow"
    assert only.policy.decide_command("pytest").action == "ask"


@pytest.mark.parametrize("bad", ["bogus", "cat"])
def test_auto_allow_rejects_unknown_bundles(bad: str) -> None:
    with pytest.raises(ValueError, match="auto_allow"):
        _ws_config(auto_allow=["read-only", bad])


def test_resolve_workspace_invalid_mode() -> None:
    with pytest.raises(ValueError, match="mode"):
        _ws_config(mode="bogus")


def test_resolve_workspace_missing_dir(tmp_path: Path) -> None:
    with pytest.raises(UserError, match="workspace directory not found"):
        builder.resolve_workspace(builder.Deployment(workspace=str(tmp_path / "no")))


def test_readonly_flag_beats_the_configured_mode(tmp_path: Path) -> None:
    deployment = builder.Deployment(workspace=str(tmp_path), readonly=True)
    ws = builder.resolve_workspace(deployment, _ws_config(mode="trusted"))
    assert ws is not None
    assert ws.policy.write == "deny"
    assert ws.policy.allow_shell is False


@pytest.mark.parametrize(
    ("deployment", "modes", "trusted_runs_as", "lock"),
    [
        (builder.Deployment(), ("readonly", "coding", "trusted"), "trusted", None),
        (builder.Deployment(readonly=True), ("readonly",), "readonly", "readonly"),
        (builder.Deployment(workspace=None), (), None, "no_workspace"),
    ],
)
def test_deployment_bounds_modes_and_edits(
    deployment: builder.Deployment,
    modes: tuple[str, ...],
    trusted_runs_as: str | None,
    lock: str | None,
) -> None:
    assert deployment.modes() == modes
    assert deployment.effective_mode("trusted") == trusted_runs_as
    assert deployment.workspace_lock() == lock


@pytest.mark.parametrize(
    ("deployment", "roots"),
    [
        (builder.Deployment(), "any"),
        (builder.Deployment(lock_workspace=True), None),
        (builder.Deployment(workspace=None), None),
    ],
)
def test_deployment_bounds_the_directories_a_chat_opens(
    deployment: builder.Deployment, roots: str | None
) -> None:
    assert deployment.roots() == roots
    assert deployment.remotes() == roots


@pytest.mark.parametrize(
    ("argv", "roots", "modes"),
    [
        ([], "any", ("readonly", "coding", "trusted")),
        (["--lock-workspace"], None, ("readonly", "coding", "trusted")),
        (["--readonly"], "any", ("readonly",)),
        # The bind address changes nothing: tightening is explicit.
        (["--host", "0.0.0.0"], "any", ("readonly", "coding", "trusted")),
        (
            ["--host", "0.0.0.0", "--lock-workspace"],
            None,
            ("readonly", "coding", "trusted"),
        ),
    ],
)
def test_main_wires_the_switch_by_the_flags_alone(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fake_home: Path,
    write_config: Callable[..., Path],
    argv: list[str],
    roots: str | None,
    modes: tuple[str, ...],
) -> None:
    monkeypatch.chdir(tmp_path)
    write_config()
    seen = _capture_serving(monkeypatch)
    assert cli.main(argv) == 0
    switch = seen["workspaces"]
    assert switch.roots == roots  # type: ignore[attr-defined]
    assert switch.remotes == roots  # type: ignore[attr-defined]
    assert switch.modes == modes  # type: ignore[attr-defined]
    general = fake_home / ".lovia" / "workspace"
    expected = general.resolve() if roots else None
    assert switch.general == expected  # type: ignore[attr-defined]
    assert switch.agent_for is not None  # type: ignore[attr-defined]
    # Listed, not made: only a chat there creates it.
    assert not general.exists()


@pytest.mark.parametrize("where", ["home", "dir"])
def test_main_launched_from_home_works_in_the_general_workspace(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fake_home: Path,
    write_config: Callable[..., Path],
    where: str,
) -> None:
    monkeypatch.chdir(fake_home)
    write_config()
    seen = _capture_serving(monkeypatch)
    # DIR given — even the home directory itself — is taken as it is.
    assert cli.main([] if where == "home" else [str(fake_home)]) == 0
    agent = seen["agent"]["lovia"]  # type: ignore[index]
    root = Path(workspace_of(agent).root).resolve()
    general = fake_home / ".lovia" / "workspace"
    if where == "home":
        assert root == general.resolve() and general.is_dir()
    else:
        assert root == fake_home.resolve() and not general.exists()


def test_project_agent_reads_the_chat_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from lovia import Skills

    launch, proj = tmp_path / "launch", tmp_path / "proj"
    launch.mkdir()
    (launch / "AGENTS.md").write_text("launch rules", encoding="utf-8")
    skill = proj / ".agents" / "skills" / "demo"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: demo\ndescription: a demo\n---\nbody\n", encoding="utf-8"
    )
    (proj / "AGENTS.md").write_text("proj rules", encoding="utf-8")
    monkeypatch.chdir(launch)
    config = _agent_config(memory=False, instructions="custom")
    agent = builder.build_agent(
        builder.Deployment(workspace=str(launch)),
        ChatStore.in_memory(),
        _provider(),
        config=config,
    )
    assert "launch rules" in str(agent.instructions)
    assert not any(isinstance(p, Skills) for p in agent.plugins)
    moved = builder.project_agent(agent, proj, config)
    assert moved.instructions == "custom\n\n" + _project(
        (proj.resolve() / "AGENTS.md", "proj rules")
    )
    (skills,) = [p for p in moved.plugins if isinstance(p, Skills)]
    # Ahead of the others, after the workspace (which stays first).
    assert moved.plugins[0] is workspace_of(moved) and moved.plugins[1] is skills
    # Back in a directory with no skills: none.
    back = builder.project_agent(moved, launch, config)
    assert not any(isinstance(p, Skills) for p in back.plugins)
    assert back.instructions == "custom\n\n" + _project(
        (launch.resolve() / "AGENTS.md", "launch rules")
    )


# -------------------------------------------------------------- --app -


def _write_module(tmp_path: Path, name: str, body: str) -> None:
    (tmp_path / f"{name}.py").write_text(body, encoding="utf-8")


def _capture_serving(monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    """Stub ``create_app``, ``_admit`` and ``_listen``: the dict collects the
    served agent(s) under ``"agent"`` plus the calls' keyword arguments."""
    captured: dict[str, object] = {}

    def fake_create_app(agent_or_agents: object, **kwargs: object) -> object:
        captured["agent"] = agent_or_agents
        captured.update(kwargs)
        # What main() reads back off a built app: its runtime, for the banner.
        deps = SimpleNamespace(config_runtime=kwargs.get("config_runtime"))
        routes = cast("list[str]", captured.setdefault("routes", []))
        return SimpleNamespace(
            state=SimpleNamespace(deps=deps),
            add_api_route=lambda path, *a, **k: routes.append(path),
        )

    monkeypatch.setattr(cli, "create_app", fake_create_app)  # --app
    monkeypatch.setattr(default, "create_app", fake_create_app)  # default_app
    # The stand-in app has no routes to mount an extension's beside.
    monkeypatch.setattr("lovia.web.extensions.Extensions.mount", lambda self, app: None)
    monkeypatch.setattr(
        "lovia.web.pairing.Pairing.mount",
        lambda self, app: setattr(
            app.state, "lovia_serving", SimpleNamespace(pairing=self)
        ),
    )
    monkeypatch.setattr(cli, "_admit", lambda app, **kwargs: captured.update(kwargs))
    monkeypatch.setattr(cli, "_listen", lambda app, **kwargs: captured.update(kwargs))
    return captured


def test_load_app_requires_colon() -> None:
    with pytest.raises(UserError, match="MODULE:ATTRIBUTE"):
        cli.load_app_target("noColonHere")


def test_load_app_returns_agent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    _write_module(
        tmp_path,
        "agentmod_a",
        "from lovia import Agent\nagent = Agent(name='custom', model='m')\n",
    )
    obj = cli.load_app_target("agentmod_a:agent")
    assert isinstance(obj, Agent)
    assert obj.name == "custom"


def test_load_app_calls_factory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    _write_module(
        tmp_path,
        "agentmod_b",
        "from lovia import Agent\n"
        "def make():\n    return Agent(name='made', model='m')\n",
    )
    obj = cli.load_app_target("agentmod_b:make")
    assert isinstance(obj, Agent)
    assert obj.name == "made"


_BUILT_APP_MODULE = (
    "from lovia import Agent\n"
    "from lovia.testing import ScriptedProvider\n"
    "from lovia.web import create_app\n"
    "from lovia.web.store import ChatStore\n"
    "agent = Agent(name='built', model=ScriptedProvider([]))\n"
    "app = create_app(agent, store=ChatStore.in_memory(), title='Mine')\n"
    "def make():\n    return app\n"
)


def test_load_app_returns_a_built_app_uncalled(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # A FastAPI app is callable (ASGI); it must not be taken for a factory.
    monkeypatch.chdir(tmp_path)
    _write_module(tmp_path, "appmod_a", _BUILT_APP_MODULE)
    app = cli.load_app_target("appmod_a:app")
    assert app is sys.modules["appmod_a"].app
    assert cli.load_app_target("appmod_a:make") is app  # an app factory


def test_main_serves_a_built_app_as_is(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    _write_module(tmp_path, "appmod_b", _BUILT_APP_MODULE)
    served: dict[str, object] = {}
    monkeypatch.setattr(cli, "create_app", _unexpected_create_app)
    monkeypatch.setattr(cli, "_listen", lambda app, **k: served.update(app=app, **k))
    rc = cli.main(["--app", "appmod_b:app", "--title", "Other", "--port", "9124"])
    assert rc == 0
    assert served["app"] is sys.modules["appmod_b"].app
    assert served["port"] == 9124
    # Served as built: no /health of ours over one the app may define.
    from fastapi.testclient import TestClient

    assert TestClient(served["app"]).get("/health").status_code == 404  # type: ignore[arg-type]
    err = capsys.readouterr().err
    assert "ignoring options it was built without: --title" in err


def test_health_alias_answers_beside_healthz() -> None:
    from fastapi.testclient import TestClient

    from ..scripted_provider import ScriptedProvider, text

    app = cli.create_app(
        Agent(name="bot", model=ScriptedProvider([text("hi")])),
        store=ChatStore.in_memory(),
        token="s3cret",
    )
    cli._add_health_alias(app)
    c = TestClient(app)
    assert c.get("/health").json() == {"status": "ok"}  # open, like /healthz
    assert app.url_path_for("healthz") == "/healthz"  # its own name kept


def _unexpected_create_app(*a: object, **k: object) -> None:
    raise AssertionError("a built --app must not be rebuilt")


def test_main_serves_under_a_root_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    _write_module(tmp_path, "appmod_c", _BUILT_APP_MODULE)
    served: dict[str, object] = {}
    monkeypatch.setattr(cli, "_listen", lambda app, **k: served.update(k))
    # Normalized to one leading slash, none trailing.
    assert cli.main(["--app", "appmod_c:app", "--root-path", "lovia/"]) == 0
    assert served["root_path"] == "/lovia"
    assert "(proxied under /lovia)" in cast(str, served["banner"])

    monkeypatch.setenv("LOVIA_ROOT_PATH", "/chat")
    assert cli.main(["--app", "appmod_c:app"]) == 0
    assert served["root_path"] == "/chat"


def test_main_refuses_a_built_app_without_auth_off_loopback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    _write_module(tmp_path, "appmod_c", _BUILT_APP_MODULE)
    monkeypatch.setattr(cli, "_listen", _unexpected_create_app)
    rc = cli.main(["--app", "appmod_c:app", "--host", "0.0.0.0"])
    assert rc == 2
    assert "without authentication" in capsys.readouterr().err


async def _no_main_loop(self: object) -> None:
    """``uvicorn.Server.main_loop`` stand-in: stop as soon as started."""


def test_main_prints_the_banner_once_bound_and_keeps_uvicorn_quiet(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import logging

    import uvicorn

    monkeypatch.chdir(tmp_path)
    # One app each: an app's lifespan runs once.
    _write_module(tmp_path, "appmod_loud", _BUILT_APP_MODULE)
    _write_module(tmp_path, "appmod_quiet", _BUILT_APP_MODULE)
    monkeypatch.setattr(uvicorn.Server, "main_loop", _no_main_loop)
    access = logging.getLogger("uvicorn.access")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    argv = ["--port", str(port), "--app"]

    # --log-level info: the full output, the access log with it.
    assert cli.main([*argv, "appmod_loud:app", "--log-level", "info"]) == 0
    assert access.isEnabledFor(logging.INFO)
    assert "Uvicorn running" in capsys.readouterr().err

    assert cli.main([*argv, "appmod_quiet:app"]) == 0
    out, err = capsys.readouterr()
    assert out == (
        f"  ◆ lovia {__version__} is running at http://127.0.0.1:{port}\n"
        "    to pair a browser, start this in a terminal\n"
    )
    # The default level: no start/stop lines, no line per request.
    assert err == ""
    assert not access.isEnabledFor(logging.INFO)


def test_main_port_in_use_is_an_error_without_a_banner(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    _write_module(tmp_path, "appmod_busy", _BUILT_APP_MODULE)
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        port = taken.getsockname()[1]
        rc = cli.main(["--app", "appmod_busy:app", "--port", str(port)])
    assert rc == 2
    out, err = capsys.readouterr()
    assert out == ""
    assert err == (
        f"error: port {port} is in use\n"
        "  hint: pass --port, or stop the server using it\n"
    )


def test_listen_stops_past_a_connection_asyncio_never_let_go(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # What Windows' proactor loop leaves when a reset connection's cleanup
    # raises (python/cpython#160429): a client that never detaches, so
    # asyncio's Server.wait_closed() waits for ever.
    import threading

    import uvicorn
    from fastapi import FastAPI

    class Leaked:
        pass

    leaked = Leaked()  # held here: the server keeps its clients weakly

    async def leak_then_stop(self: uvicorn.Server) -> None:
        self.servers[0]._clients.add(leaked)  # type: ignore[attr-defined]

    monkeypatch.setattr(uvicorn.Server, "main_loop", leak_then_stop)
    monkeypatch.setitem(sys.modules, "uvloop", None)  # asyncio's loop, as on Windows
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    served = threading.Thread(
        target=cli._listen,
        args=(FastAPI(),),
        kwargs=dict(
            host="127.0.0.1", port=port, root_path="", log_level="warning", banner=""
        ),
        daemon=True,
    )
    served.start()
    served.join(10)
    assert not served.is_alive()


def test_reload_needs_app(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("LOVIA_APP", raising=False)
    assert cli.main(["--reload"]) == 2
    assert "--reload works with --app" in capsys.readouterr().err
    assert cli.main(["--app", "x:y", "--reload-dir", "src"]) == 2
    assert "--reload-dir works with --reload" in capsys.readouterr().err


def test_reload_hands_the_worker_what_it_rebuilds_the_app_from(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import json

    import uvicorn
    from fastapi.testclient import TestClient

    monkeypatch.chdir(tmp_path)
    _write_module(
        tmp_path,
        "agentmod_reload",
        "from lovia import Agent\n"
        "from lovia.testing import ScriptedProvider\n"
        "agent = Agent(name='r', model=ScriptedProvider([]))\n",
    )
    from lovia.web import _uvicorn

    run: list[uvicorn.Config] = []
    monkeypatch.setattr(_uvicorn, "run", run.append)
    monkeypatch.setenv(cli._RELOAD_ENV, "")  # restored after the test
    (tmp_path / "src").mkdir()  # uvicorn drops a --reload-dir that isn't there
    argv = ["--app", "agentmod_reload:agent", "--host", "0.0.0.0", "--port", "9200"]
    argv += ["--title", "Dev", "--db", "chats.db", "--reload", "--reload-dir", "src"]
    assert cli.main(argv) == 0
    [config] = run
    assert config.app == "lovia.web.__main__:_reload_app"
    assert config.factory is True and config.should_reload
    assert config.reload_dirs == [(tmp_path / "src").resolve()]
    assert (config.host, config.port) == ("0.0.0.0", 9200)
    out = capsys.readouterr().out
    # Generated, announced and linked once, in the parent, before the workers
    # bind; the app's module is not printed.
    handoff = json.loads(os.environ[cli._RELOAD_ENV])
    assert handoff["argv"] == argv
    assert out.count(handoff["token"]) == 1
    assert f"http://127.0.0.1:9200/?token={handoff['token']}" in out
    assert out.count("token generated for this run") == 1
    assert "agentmod_reload" not in out

    # The worker: the same app, on the same token, and silent.
    app = cli._reload_app()
    assert cli._RELOAD_ENV not in os.environ
    assert app.title == "Dev"
    assert app.state.lovia_serving.token == handoff["token"]
    assert (tmp_path / "chats.db").is_file()
    assert TestClient(app).get("/health").status_code == 200
    assert capsys.readouterr().out == ""


def test_the_reload_worker_keeps_serves_rules(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import json

    monkeypatch.chdir(tmp_path)
    _write_module(tmp_path, "appmod_reload", _BUILT_APP_MODULE)

    def handoff(*extra: str) -> None:
        argv = ["--app", "appmod_reload:app", "--reload", *extra]
        payload = {"argv": argv, "app": "appmod_reload:app", "token": None}
        monkeypatch.setenv(cli._RELOAD_ENV, json.dumps(payload))

    handoff("--allowed-host", "proxy.example")
    app = cli._reload_app()
    # An unguarded app on loopback answers local names, plus the proxy's.
    assert app.state.lovia_serving.local_hosts == frozenset({"proxy.example"})
    handoff("--host", "0.0.0.0")
    with pytest.raises(UserError, match="without authentication"):
        cli._reload_app()


def test_load_app_bad_module() -> None:
    with pytest.raises(UserError, match="could not import module"):
        cli.load_app_target("definitely_not_a_module_xyz:agent")


def test_load_app_bad_attr(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    _write_module(tmp_path, "agentmod_c", "x = 1\n")
    with pytest.raises(UserError, match="has no attribute"):
        cli.load_app_target("agentmod_c:agent")


def test_load_app_wrong_type(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    _write_module(tmp_path, "agentmod_d", "agent = 123\n")
    with pytest.raises(UserError, match="not an Agent"):
        cli.load_app_target("agentmod_d:agent")


# --------------------------------------------------------------- parser -


def test_parser_rejects_the_removed_skills_dir_flag() -> None:
    # Skill directories live in config.json (Settings → Skills) now.
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["--skills-dir", "x"])


def test_parser_workspace_flags_are_mutually_exclusive() -> None:
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["--readonly", "--no-workspace"])


def test_parser_defaults_are_none() -> None:
    args = cli.build_parser().parse_args([])
    assert args.host is None and args.port is None
    assert args.dir is None and args.workspace is None
    assert args.no_workspace is False and args.readonly is False
    assert args.home is None


def test_parser_has_no_bind_dependent_workspace_flag() -> None:
    # The bind address changes nothing, so there is nothing to opt out of.
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["--allow-workspace-switch"])


def test_parser_takes_the_workspace_as_dir() -> None:
    assert cli.build_parser().parse_args(["~/notes"]).dir == "~/notes"
    # The older spelling still parses (hidden from --help).
    assert cli.build_parser().parse_args(["--workspace", "x"]).workspace == "x"


def test_parser_has_no_model_connection_flags() -> None:
    """The connection lives in config.json — flags for it are gone (0.9.37)."""
    for flag in (
        "--model",
        "--base-url",
        "--api-key",
        "--context-window",
        "--env-file",
    ):
        with pytest.raises(SystemExit):
            cli.build_parser().parse_args([flag, "x"])


def test_parser_prog_override() -> None:
    assert cli.build_parser("lovia web").prog == "lovia web"
    assert cli.build_parser().prog == "python -m lovia.web"


def test_help_defaults_render_from_core_constants() -> None:
    # The numbers in --help are f-string-rendered from the core defaults, so
    # they can never drift from what the library actually does.
    help_text = cli.build_parser().format_help()
    assert f"default {cli.DEFAULT_TIMEOUT:g}" in help_text


def test_main_rejects_two_workspace_roots(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "_listen", _unexpected_create_app)
    assert cli.main(["a", "--workspace", "b"]) == 2
    assert "two workspace roots" in capsys.readouterr().err


def test_help_is_grouped_and_plain_text() -> None:
    """The help is the CLI's front door: grouped, and free of docstring markup."""
    help_text = cli.build_parser("lovia web").format_help()
    assert help_text.startswith("usage: lovia web [options]")
    for group in ("model:", "agent:", "server:", "advanced:"):
        assert f"\n{group}\n" in help_text
    assert "``" not in help_text and "::" not in help_text
    # The examples and the configuration story live in the epilog.
    assert "examples:" in help_text
    assert "config.json" in help_text


def test_parser_error_points_at_help(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.build_parser("lovia web").parse_args(["--nope"])
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "usage: lovia web [options]" in err
    assert "try 'lovia web --help'" in err


# --------------------------------------------------- build_agent -


def _provider(model: str = "test-model") -> object:
    from lovia.providers import provider_from_string

    return provider_from_string(model)


_DEPLOY = builder.Deployment()


def _agent_config(**agent: object) -> WebConfig:
    return WebConfig(assistant=AssistantConfig.model_validate(agent))


def test_build_agent(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".agents" / "skills").mkdir(parents=True)
    provider = _provider()
    agent = builder.build_agent(_DEPLOY, ChatStore.in_memory(), provider)
    assert agent.name == "lovia"
    assert agent.model is provider
    assert agent.instructions == builder.GENERIC_INSTRUCTIONS
    # The workspace, ./.agents/skills -> Skills, plus the on-by-default Todo +
    # Scheduling + Introspection + Goal + Memory + Subagents plugins.
    assert {type(p).__name__ for p in agent.plugins} == {
        "LocalWorkspace",
        "Skills",
        "Todo",
        "Scheduling",
        "Introspection",
        "Goal",
        "Memory",
        "Subagents",
    }
    # Always-on built-in tools (web_search only when its backend is installed).
    assert {"now", "web_fetch"} <= {t.name for t in agent.tools}
    # The workspace first: a later plugin's setup may read its session.
    assert agent.plugins[0] is workspace_of(agent) is not None


def test_build_agent_no_memory(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    agent = builder.build_agent(
        _DEPLOY, ChatStore.in_memory(), _provider(), config=_agent_config(memory=False)
    )
    assert all(not isinstance(p, Memory) for p in agent.plugins)


def test_build_agent_subagents_child_composition(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from lovia import Subagents

    monkeypatch.chdir(tmp_path)
    (tmp_path / ".agents" / "skills").mkdir(parents=True)
    agent = builder.build_agent(_DEPLOY, ChatStore.in_memory(), _provider())
    (plugin,) = [p for p in agent.plugins if isinstance(p, Subagents)]
    (child,) = plugin._catalog.values()
    # The child keeps the basic capabilities (Skills, Todo) and sheds the
    # ones that must not ride along (Subagents, Scheduling, Introspection,
    # Memory).
    assert [type(p).__name__ for p in child.plugins] == [
        "LocalWorkspace",
        "Skills",
        "Todo",
    ]
    assert workspace_of(child) is workspace_of(agent)
    parent_only = {"show_chart", "show_table", "show_html"}  # no one watches a child
    assert child.tools == [t for t in agent.tools if t.name not in parent_only]


def test_build_agent_no_subagents(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from lovia import Subagents

    monkeypatch.chdir(tmp_path)
    agent = builder.build_agent(
        _DEPLOY,
        ChatStore.in_memory(),
        _provider(),
        config=_agent_config(subagents=False),
    )
    assert all(not isinstance(p, Subagents) for p in agent.plugins)


def test_build_agent_shows_ui_components_parent_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from lovia import Subagents

    monkeypatch.chdir(tmp_path)
    agent = builder.build_agent(
        _DEPLOY, ChatStore.in_memory(), _provider(), config=_agent_config(memory=False)
    )
    ui_tools = {"show_chart", "show_table", "show_html"}
    assert ui_tools <= {t.name for t in agent.tools}
    (plugin,) = [p for p in agent.plugins if isinstance(p, Subagents)]
    (child,) = plugin._catalog.values()
    assert not ui_tools & {t.name for t in child.tools}


def test_build_agent_wires_the_vision_role(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    config = WebConfig.model_validate(
        {
            "agent": {"memory": False},
            "models": [
                {"id": "chat", "model": "text-model"},
                {"id": "eyes", "model": "glm-4.6v", "api_key": "sk-v"},
            ],
            "roles": {"chat": "chat", "vision": "eyes"},
        }
    )
    from lovia.providers import provider_from_string

    # The main model must be text-only, or images would go inline instead.
    blind = provider_from_string("text-model", supports_vision=False)
    agent = builder.build_agent(_DEPLOY, ChatStore.in_memory(), blind, config=config)
    assert "describe_image" in {t.name for t in agent.tools}


def test_build_agent_injects_current_date(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # The default agent should know today's date — rendered into its system
    # prompt — so it searches the current year without a `now` round-trip.
    import asyncio
    from datetime import datetime

    from lovia.run_context import RunContext

    monkeypatch.chdir(tmp_path)
    agent = builder.build_agent(_DEPLOY, ChatStore.in_memory(), _provider())

    ctx = RunContext(deps=None, entries=[], agent=agent)
    system_prompt = asyncio.run(agent.render_system_prompt(ctx))
    assert datetime.now().astimezone().strftime("%Y-%m-%d") in system_prompt


def test_build_agent_declares_render_surface(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # The default agent only ever runs in the bundled UI — its system prompt
    # says so, or the model assumes plain text and refuses to embed images.
    import asyncio

    from lovia.run_context import RunContext
    from lovia.web import SURFACE_NOTE
    from lovia.web.processes import EXIT_WAKE_NOTE

    monkeypatch.chdir(tmp_path)
    agent = builder.build_agent(_DEPLOY, ChatStore.in_memory(), _provider())

    ctx = RunContext(deps=None, entries=[], agent=agent)
    system_prompt = asyncio.run(agent.render_system_prompt(ctx))
    assert SURFACE_NOTE in system_prompt
    # A command's exit wakes the chat (web/processes.py): no sleeping on it.
    assert EXIT_WAKE_NOTE in system_prompt


def test_a_fork_is_told_its_chat_is_not_woken_by_a_command(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # A fork runs on the parent's very system prompt (prompt cache), and a
    # task's commands are stopped once it has answered: the note says so.
    import asyncio

    from lovia.run_context import RunContext
    from lovia.web.processes import EXIT_WAKE_NOTE
    from lovia.web.subagents import as_fork

    monkeypatch.chdir(tmp_path)
    agent = builder.build_agent(_DEPLOY, ChatStore.in_memory(), _provider())
    fork = as_fork(agent)

    def prompt(a: Agent) -> str:
        return asyncio.run(
            a.render_system_prompt(RunContext(deps=None, entries=[], agent=a))
        )

    assert prompt(fork) == prompt(agent)
    assert EXIT_WAKE_NOTE in prompt(fork)
    assert "unless another agent started you" in EXIT_WAKE_NOTE
    assert "commands are stopped when you finish" in EXIT_WAKE_NOTE
    assert "before your final message" in EXIT_WAKE_NOTE


def test_a_profiles_max_tokens_rides_on_its_provider() -> None:
    # On the provider, not the agent: titles, follow-ups and image
    # descriptions run on the same profile with agents of their own.
    config = WebConfig.model_validate(
        {
            "models": [
                {
                    "id": "m",
                    "model": "test-model",
                    "api_key": "sk-m",
                    "max_tokens": 1234,
                },
                {"id": "plain", "model": "test-model", "api_key": "sk-plain"},
            ],
            "roles": {"aux": "m"},
        }
    )
    aux = builder.resolve_aux_model(config.aux_profile())
    assert aux is not None and aux._max_tokens == 1234
    plain = builder.resolve_aux_model(config.models[1])
    assert plain is not None and plain._max_tokens is None


# ----------------------------------------------------------------- main -


def test_main_serves_custom_app(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    _write_module(
        tmp_path,
        "agentmod_main",
        "from lovia import Agent\nagent = Agent(name='served', model='m')\n",
    )
    captured = _capture_serving(monkeypatch)
    rc = cli.main(
        ["--app", "agentmod_main:agent", "--host", "0.0.0.0", "--port", "9123"]
    )
    assert rc == 0
    assert isinstance(captured["agent"], Agent)
    assert captured["host"] == "0.0.0.0"
    assert captured["port"] == 9123
    # Off loopback with no --token: the CLI generated one for the app.
    assert isinstance(captured["token"], str) and captured["token"]


def test_main_missing_model_serves_the_setup_ui(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Nothing configured: serve the setup UI — even on a TTY (single entry)."""
    import sys

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "stdin", _FakeTty())  # a TTY changes nothing
    captured = _capture_serving(monkeypatch)
    rc = cli.main([])
    assert rc == 0
    assert captured["agent"] == {}  # nothing to chat with yet
    assert captured["routes"] == ["/health"]  # the probe alias the CLI adds
    runtime = captured["config_runtime"]
    assert runtime is not None and not runtime.configured  # type: ignore[union-attr]
    assert captured["banner"] == (
        f"  ◆ lovia {__version__} is running at http://127.0.0.1:5683\n"
        "    to pair a browser, start this in a terminal\n"
        "    no model yet — connect one on the page"
    )
    assert capsys.readouterr().out == ""  # printed by _listen, once bound


def test_main_banner_names_an_update_the_last_check_found(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Read from the cache the last check left: the banner never waits on PyPI."""
    from lovia.web import update

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(update, "enabled", lambda: True)
    monkeypatch.setattr(update, "upgrade_command", lambda: "pip install -U x")
    home = tmp_path / "home"
    home.mkdir()
    (home / "update.json").write_text('{"checked": 0, "latest": "999.0.0"}')
    captured = _capture_serving(monkeypatch)
    assert cli.main(["--home", str(home)]) == 0
    assert str(captured["banner"]).splitlines()[-1] == (
        "    update available: 999.0.0 — pip install -U x"
    )


def test_main_port_from_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    _write_module(
        tmp_path,
        "agentmod_port",
        "from lovia import Agent\nagent = Agent(name='p', model='m')\n",
    )
    monkeypatch.setenv("LOVIA_PORT", "7777")
    captured = _capture_serving(monkeypatch)
    rc = cli.main(
        ["--app", "agentmod_port:agent", "--allowed-host", "a.example"]
        + ["--allowed-host", "10.0.0.5"]
    )
    assert rc == 0
    assert captured["port"] == 7777
    assert captured["allowed_hosts"] == ["a.example", "10.0.0.5"]


def test_main_token_flag_env_precedence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    _write_module(
        tmp_path,
        "agentmod_token",
        "from lovia import Agent\nagent = Agent(name='t', model='m')\n",
    )
    captured = _capture_serving(monkeypatch)

    # Default: no token — serve() decides (loopback = open, else generated).
    assert cli.main(["--app", "agentmod_token:agent"]) == 0
    assert captured["token"] is None

    monkeypatch.setenv("LOVIA_WEB_TOKEN", "from-env")
    assert cli.main(["--app", "agentmod_token:agent"]) == 0
    assert captured["token"] == "from-env"

    # The flag beats the env.
    assert cli.main(["--app", "agentmod_token:agent", "--token", "from-flag"]) == 0
    assert captured["token"] == "from-flag"


def test_main_help_exits_zero() -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["--help"])
    assert exc.value.code == 0


def test_main_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["--version"])
    assert exc.value.code == 0
    assert "lovia" in capsys.readouterr().out


def test_main_invalid_log_level(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    # The level is validated before anything else, so no model/app is needed.
    rc = cli.main(["--log-level", "bogus"])
    assert rc == 2
    assert "invalid log level" in capsys.readouterr().err


def test_main_passes_db_path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    _write_module(
        tmp_path,
        "agentmod_db",
        "from lovia import Agent\nagent = Agent(name='d', model='m')\n",
    )
    captured = _capture_serving(monkeypatch)
    rc = cli.main(["--app", "agentmod_db:agent", "--db", "chats.sqlite"])
    assert rc == 0
    assert captured["db_path"] == "chats.sqlite"


# ----------------------------------------------------- exposure warning -
# (is_loopback itself moved to lovia.web.auth; covered in test_auth.py.)


def test_warn_when_trusted_workspace_exposed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ws = Workspace.local(str(tmp_path), mode="trusted")
    calls: list[tuple[object, ...]] = []
    monkeypatch.setattr(cli.log, "warning", lambda *a, **k: calls.append(a))
    cli._warn_if_exposed("0.0.0.0", ws)
    assert calls  # warned


def test_no_warn_on_loopback(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    ws = Workspace.local(str(tmp_path), mode="trusted")
    calls: list[tuple[object, ...]] = []
    monkeypatch.setattr(cli.log, "warning", lambda *a, **k: calls.append(a))
    cli._warn_if_exposed("127.0.0.1", ws)
    assert not calls


def test_no_warn_on_readonly_workspace(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ws = Workspace.local(str(tmp_path), mode="readonly")
    calls: list[tuple[object, ...]] = []
    monkeypatch.setattr(cli.log, "warning", lambda *a, **k: calls.append(a))
    cli._warn_if_exposed("0.0.0.0", ws)
    assert not calls


@pytest.mark.parametrize(
    ("host", "deployment", "warns"),
    [
        ("0.0.0.0", builder.Deployment(), True),
        ("0.0.0.0", builder.Deployment(readonly=True), False),
        ("0.0.0.0", builder.Deployment(workspace=None), False),
        ("127.0.0.1", builder.Deployment(), False),
    ],
)
def test_default_agent_warns_by_the_widest_allowed_mode(
    monkeypatch: pytest.MonkeyPatch,
    host: str,
    deployment: builder.Deployment,
    warns: bool,
) -> None:
    calls: list[tuple[object, ...]] = []
    monkeypatch.setattr(cli.log, "warning", lambda *a, **k: calls.append(a))
    cli._warn_if_remote_capable(host, deployment)
    assert bool(calls) is warns


def test_no_warn_without_workspace(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[object, ...]] = []
    monkeypatch.setattr(cli.log, "warning", lambda *a, **k: calls.append(a))
    cli._warn_if_exposed("0.0.0.0", None)
    assert not calls


# ------------------------------------------ reliability / model knobs -


def test_resolve_retry() -> None:
    assert builder.resolve_retry(5).max_attempts == 6
    assert builder.resolve_retry(0).max_attempts == 1  # 0 disables retries


def test_run_settings_reject_out_of_range() -> None:
    with pytest.raises(ValueError):
        AssistantConfig(max_turns=0)
    with pytest.raises(ValueError):
        AssistantConfig(max_retries=-1)


def test_the_agent_carries_its_run_posture(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    config = WebConfig.model_validate(
        {
            "models": [{"id": "m", "model": "test-model", "context_window": 12_345}],
            "assistant": {"memory": False, "max_retries": 1},
        }
    )
    agent = builder.build_agent(
        _DEPLOY, ChatStore.in_memory(), _provider(), config=config
    )
    assert agent.name == "lovia"
    assert agent.retry.max_attempts == 2
    # Compaction is the agent's own, sized to the model it runs on.
    assert isinstance(agent.context_policy, Compaction)
    assert agent.context_policy.context_window == 12_345


def test_parser_reliability_flags() -> None:
    args = cli.build_parser().parse_args(["--provider-timeout", "90"])
    assert args.provider_timeout == 90.0


# ------------------------------------------------- config-driven launch -


class _FakeTty:
    def isatty(self) -> bool:
        return True

    def readline(self) -> str:  # pragma: no cover - never called in tests
        return "\n"


def test_app_warns_about_agent_flags(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    warned: list[str] = []
    monkeypatch.setattr(
        cli.log, "warning", lambda msg, *a: warned.append(msg % a if a else msg)
    )
    args = cli.build_parser().parse_args(["--app", "m:a", "--readonly", "."])
    cli._warn_ignored_agent_flags(args)
    assert warned and "DIR" in warned[0] and "--readonly" in warned[0]


def test_main_missing_api_key_serves_the_setup_ui(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    write_config: Callable[..., Path],
) -> None:
    """A partial config (key missing on an official host) also defers to the UI."""
    import io
    import sys

    monkeypatch.chdir(tmp_path)
    write_config(model="openai:gpt-5.5", api_key=None)
    monkeypatch.setattr(sys, "stdin", io.StringIO())
    captured = _capture_serving(monkeypatch)
    rc = cli.main([])
    assert rc == 0
    assert captured["agent"] == {}


def test_main_configured_run_passes_the_runtime(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, write_config: Callable[..., Path]
) -> None:
    monkeypatch.chdir(tmp_path)
    write_config()
    captured = _capture_serving(monkeypatch)
    assert cli.main([]) == 0
    runtime = captured["config_runtime"]
    assert runtime is not None and runtime.configured  # type: ignore[union-attr]


def test_main_check_rejects_custom_app(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    # Guarded before the app target is even imported: the bogus module is fine.
    rc = cli.main(["--app", "nosuchmod:agent", "--check"])
    assert rc == 2
    assert "--check" in capsys.readouterr().err


def test_main_check_reports_and_exits_without_serving(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    write_config: Callable[..., Path],
) -> None:
    from lovia.web.config import ValidationOutcome

    monkeypatch.chdir(tmp_path)
    write_config()
    monkeypatch.setattr(
        "lovia.web.config.check.validate_connection",
        lambda conn, transport=None: (ValidationOutcome.OK, "HTTP 200"),
    )

    def _no_serve(*a: object, **k: object) -> None:
        raise AssertionError("--check must exit before serving")

    monkeypatch.setattr(cli, "_listen", _no_serve)
    rc = cli.main(["--check"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "configuration check" in out
    assert "openai:gpt-x" in out
    assert "✓ endpoint reachable" in out
    # The home's one config file, with its presence.
    assert "~/.lovia/config.json (present)" in out
    assert "./.lovia" not in out


def test_main_check_missing_config_is_exit_2_without_serving(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)

    def _no_serve(*a: object, **k: object) -> None:
        raise AssertionError("--check must exit before serving")

    monkeypatch.setattr(cli, "_listen", _no_serve)
    rc = cli.main(["--check"])
    assert rc == 2
    assert "missing: model" in capsys.readouterr().out


def test_main_raises_the_open_file_limit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    raised: list[int] = []
    monkeypatch.setattr(cli, "raise_soft_limit", lambda: raised.append(1))
    monkeypatch.setattr(cli, "_listen", lambda *a, **k: None)
    cli.main(["--check"])
    capsys.readouterr()
    assert raised == [1]


def _capture_banner(monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    served: dict[str, object] = {}
    monkeypatch.setattr(cli, "_listen", lambda app, **k: served.update(k))
    return served


def test_main_configured_run_prints_the_short_banner_and_skips_wizard(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    write_config: Callable[..., Path],
) -> None:
    monkeypatch.chdir(tmp_path)
    write_config()

    def _boom(*a: object, **k: object) -> object:
        raise AssertionError("configured launches must not prompt or validate")

    monkeypatch.setattr("lovia.web.config.check.validate_connection", _boom)
    served = _capture_banner(monkeypatch)
    assert cli.main([]) == 0
    # The model, workspace and home are on the page's Settings, not here.
    # Not a terminal (captured): the address, and no pairing code.
    assert served["banner"] == (
        f"  ◆ lovia {__version__} is running at http://127.0.0.1:5683\n"
        "    to pair a browser, start this in a terminal"
    )
    assert served["log_level"] == "warning"


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        # 0.0.0.0 is a bind, not an address you can open — print one you can.
        ("0.0.0.0", "http://127.0.0.1:9000"),
        ("::", "http://127.0.0.1:9000"),
        # An IPv6 literal without brackets would swallow the port.
        ("::1", "http://[::1]:9000"),
        ("127.0.0.1", "http://127.0.0.1:9000"),
    ],
)
def test_main_summary_prints_a_browsable_url(
    host: str,
    expected: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    write_config: Callable[..., Path],
) -> None:
    monkeypatch.chdir(tmp_path)
    write_config()
    served = _capture_banner(monkeypatch)
    assert cli.main(["--host", host, "--port", "9000"]) == 0
    assert f"is running at {expected}" in cast(str, served["banner"])


def test_main_off_loopback_links_the_generated_token_once(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    write_config: Callable[..., Path],
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("LOVIA_WEB_TOKEN", raising=False)
    write_config()
    served = _capture_banner(monkeypatch)
    assert cli.main(["--host", "0.0.0.0", "--port", "9000"]) == 0
    first, note = cast(str, served["banner"]).splitlines()
    token = first.split("?token=", 1)[1]
    assert first == (
        f"  ◆ lovia {__version__} is running at http://127.0.0.1:9000/?token={token}"
    )
    assert note == (
        "    token generated for this run — set LOVIA_WEB_TOKEN to keep one"
    )

    # A token of one's own: linked, but nothing to keep.
    monkeypatch.setenv("LOVIA_WEB_TOKEN", "mine")
    assert cli.main(["--host", "0.0.0.0", "--port", "9000"]) == 0
    assert served["banner"] == (
        f"  ◆ lovia {__version__} is running at http://127.0.0.1:9000/?token=mine"
    )


def test_main_app_warns_when_workspace_exposed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    _write_module(
        tmp_path,
        "agentmod_exposed",
        "from lovia import Agent\n"
        "from lovia.workspace import Workspace\n"
        "agent = Agent(name='x', model='m',"
        " plugins=[Workspace.local('.', mode='trusted')])\n",
    )
    warned: list[object] = []
    monkeypatch.setattr(cli.log, "warning", lambda *a, **k: warned.append(a))
    monkeypatch.setattr(cli, "_listen", lambda *a, **k: None)
    rc = cli.main(["--app", "agentmod_exposed:agent", "--host", "0.0.0.0"])
    assert rc == 0
    assert any("non-loopback" in str(a[0]) for a in warned)


def test_main_app_prints_the_same_banner(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    _write_module(
        tmp_path,
        "agentmod_sum",
        "from lovia import Agent\nagent = Agent(name='s', model='m')\n",
    )
    served = _capture_banner(monkeypatch)
    assert cli.main(["--app", "agentmod_sum:agent"]) == 0
    # Paired as `lovia web`'s own agent is.
    assert served["banner"] == (
        f"  ◆ lovia {__version__} is running at http://127.0.0.1:5683\n"
        "    to pair a browser, start this in a terminal"
    )


def test_main_injects_profile_endpoint_into_the_provider(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, write_config: Callable[..., Path]
) -> None:
    from lovia.providers import OpenAIChatProvider

    monkeypatch.chdir(tmp_path)
    write_config(
        model="deepseek-v4-pro",
        base_url="https://api.deepseek.com/",
        api_key="sk-deep",
    )
    captured = _capture_serving(monkeypatch)
    rc = cli.main([])
    assert rc == 0
    agent = captured["agent"]["lovia"]  # type: ignore[index]
    assert isinstance(agent, Agent)
    provider = agent.model
    assert isinstance(provider, OpenAIChatProvider)
    assert provider.base_url == "https://api.deepseek.com"
    assert provider._api_key == "sk-deep"


def test_main_injects_anthropic_profile_endpoint(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, write_config: Callable[..., Path]
) -> None:
    from lovia.providers import AnthropicProvider

    monkeypatch.chdir(tmp_path)
    write_config(
        model="anthropic:claude-x",
        base_url="https://gw.example/anthropic",
        api_key="sk-anth",
    )
    captured = _capture_serving(monkeypatch)
    rc = cli.main([])
    assert rc == 0
    agent = captured["agent"]["lovia"]  # type: ignore[index]
    assert isinstance(agent, Agent)
    provider = agent.model
    assert isinstance(provider, AnthropicProvider)
    assert provider.base_url == "https://gw.example/anthropic"
    assert provider._api_key == "sk-anth"


def test_main_reports_unknown_vendor_at_startup(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    write_config: Callable[..., Path],
) -> None:
    monkeypatch.chdir(tmp_path)
    write_config(model="nosuchvendor:m", api_key="sk-x")
    monkeypatch.setattr(cli, "_listen", lambda *a, **k: None)
    rc = cli.main([])
    assert rc == 2
    assert "Unknown model spec" in capsys.readouterr().err


def test_main_gives_the_agent_its_retry_and_context_policy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, write_config: Callable[..., Path]
) -> None:
    monkeypatch.chdir(tmp_path)
    write_config(
        context_window=111_111,
        assistant={"max_retries": 1, "max_turns": 7},
    )
    captured = _capture_serving(monkeypatch)
    rc = cli.main([])
    assert rc == 0
    # On the agent, not a server-wide override.
    assert "retry" not in captured and "context_policy" not in captured
    agent = captured["agent"]["lovia"]  # type: ignore[index]
    assert isinstance(agent.retry, RetryPolicy)
    assert agent.retry.max_attempts == 2  # first attempt + 1 retry
    assert isinstance(agent.context_policy, Compaction)
    assert agent.context_policy.context_window == 111_111
    # Its background child runs under its own name, on the same limit.
    assert captured["max_turns"] == 7


def test_main_provider_timeout_sets_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, write_config: Callable[..., Path]
) -> None:
    monkeypatch.chdir(tmp_path)
    write_config()
    # setenv (not delenv) so monkeypatch restores/removes them on teardown even
    # though main() mutates os.environ directly.
    monkeypatch.setenv("LOVIA_PROVIDER_TIMEOUT", "60")
    monkeypatch.setattr(cli, "_listen", lambda *a, **k: None)
    rc = cli.main(["--provider-timeout", "150"])
    assert rc == 0
    assert os.environ["LOVIA_PROVIDER_TIMEOUT"] == "150.0"


def test_main_rejects_bad_provider_timeout(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    write_config: Callable[..., Path],
) -> None:
    monkeypatch.chdir(tmp_path)
    write_config()
    monkeypatch.setattr(cli, "_listen", lambda *a, **k: None)
    rc = cli.main(["--provider-timeout", "0"])
    assert rc == 2
    assert "must be > 0" in capsys.readouterr().err


def test_main_default_db_lands_in_the_home(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fake_home: Path,
    write_config: Callable[..., Path],
) -> None:
    monkeypatch.chdir(tmp_path)
    write_config()
    monkeypatch.setattr(cli, "_listen", lambda *a, **k: None)
    rc = cli.main([])
    assert rc == 0
    assert (fake_home / ".lovia" / "lovia.db").is_file()
    assert not (tmp_path / ".lovia" / "lovia.db").exists()


def test_main_ignores_a_launch_dir_db(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fake_home: Path,
    write_config: Callable[..., Path],
) -> None:
    monkeypatch.chdir(tmp_path)
    write_config()
    ChatStore.sqlite(tmp_path / ".lovia" / "lovia.db")  # from before 0.9.148
    assert (tmp_path / ".lovia" / "lovia.db").is_file()
    warned: list[str] = []
    monkeypatch.setattr(cli.log, "warning", lambda msg, *a, **k: warned.append(msg % a))
    monkeypatch.setattr(cli, "_listen", lambda *a, **k: None)
    assert cli.main([]) == 0
    assert (fake_home / ".lovia" / "lovia.db").is_file()
    # No ./.lovia/config.json here — the old chats are still named.
    (line,) = [w for w in warned if "--home ./.lovia" in w]
    assert line.startswith("./.lovia/lovia.db is not read")
    assert "move ./.lovia/lovia.db and ./.lovia/memory/" in line
    # A --db of its own: that history is the one served, no line.
    warned.clear()
    assert cli.main(["--db", str(tmp_path / "other.db")]) == 0
    assert not any("--home ./.lovia" in w for w in warned)


def test_main_home_holds_config_history_memory_and_general_workspace(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fake_home: Path,
    write_config: Callable[..., Path],
) -> None:
    home = tmp_path / "home"
    write_config("openai:in-home", home=home)
    write_config("openai:in-default-home")  # never read with --home
    monkeypatch.chdir(tmp_path)
    seen = _capture_serving(monkeypatch)
    assert cli.main(["--home", str(home)]) == 0
    agent = seen["agent"]["lovia"]  # type: ignore[index]
    assert getattr(agent.model, "model", None) == "in-home"
    assert (home / "lovia.db").is_file()
    assert (home / ".gitignore").is_file()
    (mem,) = [p for p in agent.plugins if isinstance(p, Memory)]
    assert Path(mem.root).resolve() == (home / "memory").resolve()  # type: ignore[attr-defined]
    switch = seen["workspaces"]
    assert switch.general == (home / "workspace").resolve()  # type: ignore[attr-defined]
    assert not (fake_home / ".lovia" / "lovia.db").exists()


def test_main_home_must_be_a_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "file").write_text("x", encoding="utf-8")
    monkeypatch.setattr(cli, "_listen", _unexpected_create_app)
    assert cli.main(["--home", "file"]) == 2
    assert "--home is not a directory" in capsys.readouterr().err


def test_main_refuses_a_project_directory_as_home(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    write_config: Callable[..., Path],
) -> None:
    # `--home .` in a project whose .gitignore says something else: the key
    # and the history would be committable, so nothing is served or written.
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".gitignore").write_text(".venv/\n", encoding="utf-8")
    write_config(home=tmp_path)
    monkeypatch.setattr(cli, "_listen", _unexpected_create_app)
    assert cli.main(["--home", "."]) == 2
    assert "doesn't ignore everything" in capsys.readouterr().err
    assert not (tmp_path / "lovia.db").exists()


def test_main_keeps_serving_an_old_launch_dir_home(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    write_config: Callable[..., Path],
) -> None:
    # The migration path: a ./.lovia that older versions wrote, `*` and all.
    monkeypatch.chdir(tmp_path)
    old = tmp_path / ".lovia"
    write_config(home=old)
    (old / ".gitignore").write_text(
        "# lovia data — secrets and chat history; never commit.\n*\n",
        encoding="utf-8",
    )
    _capture_serving(monkeypatch)
    assert cli.main(["--home", "./.lovia"]) == 0
    assert (old / "lovia.db").is_file()


def test_main_names_an_unread_launch_dir_config(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    write_config: Callable[..., Path],
) -> None:
    monkeypatch.chdir(tmp_path)
    write_config()
    write_config("openai:old-project", home=tmp_path / ".lovia")
    warned: list[str] = []
    monkeypatch.setattr(cli.log, "warning", lambda msg, *a, **k: warned.append(msg % a))
    seen = _capture_serving(monkeypatch)
    assert cli.main([]) == 0
    assert getattr(seen["agent"]["lovia"].model, "model", None) == "gpt-x"  # type: ignore[index]
    assert any("--home ./.lovia" in w for w in warned)
    # Asked for it by name: no line.
    warned.clear()
    assert cli.main(["--home", ".lovia"]) == 0
    assert getattr(seen["agent"]["lovia"].model, "model", None) == "old-project"  # type: ignore[index]
    assert not any("--home ./.lovia" in w for w in warned)


def test_main_launched_in_the_home_directory_names_no_legacy_config(
    monkeypatch: pytest.MonkeyPatch,
    fake_home: Path,
    write_config: Callable[..., Path],
) -> None:
    # From ~, ./.lovia *is* the default home.
    monkeypatch.chdir(fake_home)
    write_config()
    warned: list[str] = []
    monkeypatch.setattr(cli.log, "warning", lambda msg, *a, **k: warned.append(msg % a))
    _capture_serving(monkeypatch)
    assert cli.main([]) == 0
    assert not any("--home ./.lovia" in w for w in warned)


def test_main_wires_the_aux_role_into_titles(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, write_config: Callable[..., Path]
) -> None:
    monkeypatch.chdir(tmp_path)
    write_config(
        models=[
            {"id": "chat", "model": "openai:gpt-x", "api_key": "sk-x"},
            {"id": "small", "model": "openai:gpt-small", "api_key": "sk-small"},
        ],
        roles={"chat": "chat", "aux": "small"},
    )
    seen = _capture_serving(monkeypatch)
    assert cli.main([]) == 0
    aux = seen["title_model"]
    assert aux is not None
    assert getattr(aux, "model", None) == "gpt-small"


def test_main_boots_with_the_saved_extra_body(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, write_config: Callable[..., Path]
) -> None:
    """Boot builds through the same path as hot-reload, so a saved profile
    field reaches the served provider on restart, not only after Settings."""
    monkeypatch.chdir(tmp_path)
    write_config(
        models=[
            {
                "id": "chat",
                "model": "openai:gpt-x",
                "api_key": "sk-x",
                "extra_body": {"reasoning_effort": "medium"},
            }
        ]
    )
    seen = _capture_serving(monkeypatch)
    assert cli.main([]) == 0
    assert seen["agent"]["lovia"].model._extra_body == {"reasoning_effort": "medium"}  # type: ignore[index]


# ------------------------------------------------------------- aux model -


def test_resolve_aux_model_unassigned() -> None:
    assert builder.resolve_aux_model(None) is None


def test_resolve_aux_model_builds_a_provider_with_the_profile_extras() -> None:
    profile = ModelProfile(
        id="s",
        model="openai:gpt-small",
        api_key="sk-small",
        extra_body={"reasoning_effort": "low"},
    )
    provider = builder.resolve_aux_model(profile)
    assert provider is not None
    assert provider.model == "gpt-small"
    assert provider._extra_body == {"reasoning_effort": "low"}


def test_resolve_aux_model_bad_spec_falls_back(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An unusable profile must not take the whole server down with it."""
    profile = ModelProfile(id="s", model="no-such-vendor:whatever")
    with caplog.at_level("WARNING", logger="lovia.web.builder"):
        assert builder.resolve_aux_model(profile) is None
    assert "falling back" in caplog.text


def test_resolve_aux_model_without_its_key_falls_back(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An official endpoint with no key would fail every call made on it."""
    profile = ModelProfile(id="s", model="openai:gpt-small")
    with caplog.at_level("WARNING", logger="lovia.web.builder"):
        assert builder.resolve_aux_model(profile) is None
    assert "no API key" in caplog.text


def test_main_passes_the_turn_limit_to_serve(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, write_config: Callable[..., Path]
) -> None:
    monkeypatch.chdir(tmp_path)
    write_config()
    seen = _capture_serving(monkeypatch)
    assert cli.main([]) == 0
    # Follow-ups are the Settings switch's (RouterDeps.chat_agent), not a kwarg.
    assert "followups" not in seen
    assert seen["max_turns"] == 500

    seen.clear()
    write_config(assistant={"max_turns": 7})
    assert cli.main([]) == 0
    assert seen["max_turns"] == 7
    assert list(seen["agent"]) == ["lovia"]  # type: ignore[call-overload]


# ------------------------------------------------- per-chat modes (CLI) -


def test_main_lets_chats_pick_a_mode(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, write_config: Callable[..., Path]
) -> None:
    monkeypatch.chdir(tmp_path)
    write_config(assistant={"mode": "coding", "auto_allow": []})
    captured = _capture_serving(monkeypatch)
    assert cli.main([]) == 0
    switch = captured["workspaces"]
    agent = captured["agent"]["lovia"]  # type: ignore[index]
    assert switch.modes == ("readonly", "coding", "trusted")  # type: ignore[attr-defined]
    # Built from the live configuration: coding with its auto-allow bundles.
    ws = switch.build(agent, tmp_path, "coding")  # type: ignore[attr-defined]
    assert ws.policy.decide_command("ls").action == "ask"
    assert switch.build(agent, tmp_path, "readonly").policy.write == "deny"  # type: ignore[attr-defined]

    captured.clear()
    assert cli.main(["--no-workspace"]) == 0
    assert captured["workspaces"] is None


def test_main_check_probes_on_the_saved_system_proxy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, write_config: Callable[..., Path]
) -> None:
    from lovia.web.config import ValidationOutcome

    monkeypatch.chdir(tmp_path)
    # Settings → General saved Direct; the model leaves its own unset.
    write_config(trust_env=False)  # type: ignore[arg-type]
    seen: list[object] = []

    def probe(conn: object, transport: object = None) -> tuple[object, str]:
        seen.append(getattr(conn, "trust_env"))
        return ValidationOutcome.OK, "HTTP 200"

    monkeypatch.setattr("lovia.web.config.check.validate_connection", probe)
    monkeypatch.setattr(cli, "_listen", lambda *a, **k: None)
    assert cli.main(["--check"]) == 0
    assert seen == [False]  # routed as it is when served


def test_the_banner_falls_back_to_ascii_where_stdout_cannot_encode_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import io

    raw = io.BytesIO()
    out = io.TextIOWrapper(raw, encoding="cp1252")
    monkeypatch.setattr(sys, "stdout", out)
    cli._print_banner(
        "  ◆ lovia 1.0 is running at http://127.0.0.1:5683\n"
        "    no model yet — connect one on the page"
    )
    out.flush()
    assert raw.getvalue().decode("cp1252") == (
        "  * lovia 1.0 is running at http://127.0.0.1:5683\n"
        "    no model yet - connect one on the page\n"
    )
