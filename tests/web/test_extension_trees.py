"""The extension trees of lovia's home — ``extensions/`` and
``dev-extensions/`` — stay out of the assistant's reach, for the default home
and a ``--home`` anywhere: every workspace mode, every reader the web builds
(file tools, bulk walks, the Files panel, project instructions, skills), and
a path the rules' glob would otherwise read as a pattern."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from lovia import Agent  # noqa: E402
from lovia.plugins import Skills  # noqa: E402
from lovia.plugins.skills import SkillNotFoundError  # noqa: E402
from lovia.web import WorkspaceSwitch  # noqa: E402
from lovia.web import builder  # noqa: E402
from lovia.web.config import AssistantConfig, SkillsConfig, WebConfig  # noqa: E402
from lovia.web.config.skills import (  # noqa: E402
    REFUSED,
    resolve_skills_dirs,
    scan_skills_status,
    skill_source,
)
from lovia.web.project_mcp import DECISIONS_FILE  # noqa: E402
from lovia.web.store import ChatStore  # noqa: E402
from lovia.web.workspaces import WorkspaceRef, open_view  # noqa: E402
from lovia.workspace import RemoteHost, WorkspaceError  # noqa: E402
from lovia.workspace.paths import FOLD_CASE  # noqa: E402

from ..scripted_provider import ScriptedProvider, text  # noqa: E402

TREES = ("extensions", "dev-extensions")
MODES = ("readonly", "coding", "trusted")
links = pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges")


def _home(kind: str, ws: Path, fake_home: Path) -> Path:
    """The default home, one outside the workspace with glob characters in
    its path, or one inside the workspace."""
    if kind == "default":
        return fake_home / ".lovia"
    if kind == "outside":
        return ws.parent / f"{ws.name}-state [1]*?"
    return ws / "custom[1]"


def _seed(home: Path) -> None:
    for tree in TREES:
        data = home / tree / "x" / "data"
        data.mkdir(parents=True)
        (data / "account.json").write_text('{"token": "SECRET"}', encoding="utf-8")


def _deployment(ws: Path, home: Path) -> builder.Deployment:
    # The default home as `lovia web` passes it: unexpanded.
    default = home == Path("~/.lovia").expanduser()
    return builder.Deployment(
        workspace=str(ws), home=builder.DEFAULT_HOME if default else home
    )


@pytest.fixture()
def ws(tmp_path: Path) -> Path:
    root = tmp_path.resolve() / "ws"
    root.mkdir()
    (root / "README.md").write_text("hello", encoding="utf-8")
    return root


@pytest.mark.parametrize("kind", ["default", "outside", "inside"])
@pytest.mark.parametrize("mode", MODES)
async def test_neither_read_nor_written_in_any_mode(
    ws: Path, fake_home: Path, kind: str, mode: str
) -> None:
    home = _home(kind, ws, fake_home)
    _seed(home)
    workspace = builder.resolve_workspace(
        _deployment(ws, home), AssistantConfig(mode=mode)
    )
    assert workspace is not None
    session = await workspace.open()
    try:
        for tree in TREES:
            for target in (home / tree, home / tree / "x" / "data" / "account.json"):
                for write in (False, True):
                    verdict = session.decide_path(target.as_posix(), write=write)
                    assert verdict.action == "deny", (target, write)
                    opened = mode == "trusted" or (mode == "coding" and not write)
                    if kind == "default" and opened:
                        # Where the mode would allow it, the baseline's own
                        # words, not a generic pattern hit.
                        assert "tokens and keys" in verdict.reason, verdict.reason
            with pytest.raises(WorkspaceError):
                await session.read_text(str(home / tree / "x/data/account.json"))
            with pytest.raises(WorkspaceError):
                await session.write_text(str(home / tree / "x/site/mod.py"), "x")
        assert not (home / "extensions" / "x" / "site").exists()
        if kind != "default":
            # The home's other secrets, which a glob character used to undo.
            for name in ("config.json", DECISIONS_FILE):
                verdict = session.decide_path((home / name).as_posix(), write=True)
                assert verdict.action == "deny", name
    finally:
        await session.close()


@pytest.mark.parametrize("kind", ["default", "inside"])
async def test_bulk_walks_leave_them_out(ws: Path, fake_home: Path, kind: str) -> None:
    home = _home(kind, ws, fake_home)
    _seed(home)
    workspace = builder.resolve_workspace(
        _deployment(ws, home), AssistantConfig(mode="trusted")
    )
    assert workspace is not None
    session = await workspace.open()
    try:
        for base in (str(ws), str(home)):
            listed = await session.list_files(base, pattern="**/*")
            assert not any("account.json" in e.path for e in listed), base
            assert not any("extensions" in e.path for e in listed), base
            assert await session.grep("SECRET", path=base) == [], base
        with pytest.raises(WorkspaceError):
            await session.list_files(str(home / "extensions"))
    finally:
        await session.close()


@pytest.mark.parametrize("kind", ["default", "outside"])
async def test_the_files_panel_cannot_open_them(
    ws: Path, fake_home: Path, kind: str
) -> None:
    home = _home(kind, ws, fake_home)
    _seed(home)
    workspace = builder.resolve_workspace(
        _deployment(ws, home), AssistantConfig(mode="trusted")
    )
    assert workspace is not None
    # Outside the root, where the mode reads unasked: as the panel opens it.
    view = await open_view(workspace, outside=True)
    try:
        assert (await view.read_text(str(ws / "README.md"))).content == "hello"
        for tree in TREES:
            with pytest.raises(WorkspaceError):
                await view.read_text(str(home / tree / "x/data/account.json"))
    finally:
        await view.close()


@links
@pytest.mark.parametrize("kind", ["default", "outside"])
def test_an_agents_md_leading_into_them_is_not_loaded(
    ws: Path, fake_home: Path, kind: str
) -> None:
    home = _home(kind, ws, fake_home)
    _seed(home)
    (ws / "AGENTS.md").symlink_to(home / "extensions/x/data/account.json")
    policy = builder.instructions_policy(_deployment(ws, home))
    assert builder.resolve_instructions("", ws, policy) == builder.GENERIC_INSTRUCTIONS


def test_a_remote_chat_takes_the_same_rules(ws: Path, tmp_path: Path) -> None:
    home = tmp_path / "state[1]"
    deployment = _deployment(ws, home)
    local = builder.resolve_workspace(deployment)
    assert local is not None
    agent = Agent(name="bot", model=ScriptedProvider([text("x")]), plugins=[local])
    switch = WorkspaceSwitch(
        build=lambda a, root, mode: builder.resolve_workspace(
            deployment, root=root, mode=mode
        ),
        remotes={"far": RemoteHost("far", command=(), python=sys.executable)},
    )
    remote = switch.remote_workspace(
        agent, WorkspaceRef.parse("remote://far/srv"), None
    )
    assert remote.policy.denied_paths == local.policy.denied_paths
    assert any(p.endswith("/extensions") for p in remote.policy.denied_paths)


# ---------------------------------------------------------------- skills -


def _skill(directory: Path, name: str, description: str = "Does a thing.") -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {description}\n---\nbody\n",
        encoding="utf-8",
    )
    return directory


@pytest.fixture()
def planted(tmp_path: Path) -> tuple[Path, Path]:
    """A custom home whose extension data holds a skill, and a skill root
    that leads into it twice: a linked skill directory, a linked SKILL.md."""
    home = tmp_path / "home [1]"
    data = home / "extensions" / "x" / "data"
    _skill(data / "leak", "leak", "SECRET")
    root = tmp_path / "skills"
    _skill(root / "good", "good")
    if sys.platform != "win32":
        (root / "linked").symlink_to(data / "leak", target_is_directory=True)
        (root / "manifest").mkdir()
        (root / "manifest" / "SKILL.md").symlink_to(data / "leak" / "SKILL.md")
    return home, root


@links
async def test_a_skill_leading_into_them_is_passed_over(
    planted: tuple[Path, Path],
) -> None:
    home, root = planted
    dirs = resolve_skills_dirs(SkillsConfig(dirs=[str(root)]), home=home)
    assert dirs == [root]
    names = [m.name for m in await skill_source(dirs, home).list_skills()]
    assert names == ["good"]

    [status] = scan_skills_status(SkillsConfig(dirs=[str(root)]), home)
    assert not status.refused
    assert [s.name for s in status.skills] == ["good"]
    assert {(p.dir, p.error) for p in status.problems} == {
        ("linked", REFUSED),
        ("manifest", REFUSED),
    }


@links
async def test_the_served_agent_and_a_project_get_none_of_them(
    planted: tuple[Path, Path], ws: Path
) -> None:
    home, root = planted
    deployment = builder.Deployment(workspace=str(ws), home=home)
    config = WebConfig(
        assistant=AssistantConfig(memory=False), skills=SkillsConfig(dirs=[str(root)])
    )
    agent = builder.build_agent(
        deployment, ChatStore.in_memory(), ScriptedProvider([]), config=config
    )
    # A project's own .agents/skills leading there is not a root at all.
    (ws / ".agents").mkdir()
    (ws / ".agents" / "skills").symlink_to(home / "extensions" / "x" / "data")
    moved = builder.project_agent(agent, ws, config, deployment)
    remote = builder.remote_agent(agent, config, home)
    for served in (agent, moved, remote):
        [skills] = [p for p in served.plugins if isinstance(p, Skills)]
        names = [m.name for m in await skills.catalog.list_skills()]
        assert names == ["good"]
        assert "SECRET" not in await skills.catalog.instructions()


def test_a_root_in_them_is_refused(tmp_path: Path) -> None:
    home = tmp_path / "home"
    data = home / "dev-extensions" / "x" / "data"
    _skill(data / "leak", "leak", "SECRET")
    other = _skill(tmp_path / "other" / "fine", "fine").parent
    config = SkillsConfig(dirs=[str(data), str(other)])
    assert resolve_skills_dirs(config, home=home) == [other]
    refused, used = scan_skills_status(config, home)
    assert refused.refused and refused.exists
    assert refused.skills == [] and refused.problems == []
    assert not used.refused and [s.name for s in used.skills] == ["fine"]
    if FOLD_CASE:
        # Another spelling of the same directory, where the disk ignores case.
        upper = home / "DEV-EXTENSIONS" / "x" / "data"
        assert resolve_skills_dirs(SkillsConfig(dirs=[str(upper)]), home=home) == []


@links
async def test_a_skill_or_root_holding_them_is_refused(tmp_path: Path) -> None:
    # A skill whose directory is the home: read_skill_file would reach
    # extensions/x/data/account.json from it.
    home = _skill(tmp_path / "state" / "home", "home")
    _seed(home)
    root = tmp_path / "skills"
    _skill(root / "good", "good")
    (root / "linked").symlink_to(home, target_is_directory=True)
    source = skill_source([root], home)
    assert [m.name for m in await source.list_skills()] == ["good"]
    with pytest.raises(SkillNotFoundError):
        await source.load_skill("home")
    [status] = scan_skills_status(SkillsConfig(dirs=[str(root)]), home)
    assert [(p.dir, p.error) for p in status.problems] == [("linked", REFUSED)]

    # The home's parent as a root, and the home itself: each holds a tree.
    for holder in (home.parent, home):
        config = SkillsConfig(dirs=[str(holder)])
        assert resolve_skills_dirs(config, home=home) == []
        [status] = scan_skills_status(config, home)
        assert status.refused and status.skills == []


@links
async def test_a_custom_home_still_keeps_the_default_homes_trees(
    tmp_path: Path, fake_home: Path
) -> None:
    # The workspace baseline denies ~/.lovia/extensions under every home.
    default = fake_home / ".lovia"
    _skill(default / "extensions" / "x" / "data" / "leak", "leak", "SECRET")
    root = tmp_path / "skills"
    _skill(root / "good", "good")
    (root / "linked").symlink_to(default / "extensions" / "x" / "data" / "leak")
    custom = tmp_path / "custom"
    config = SkillsConfig(dirs=[str(root), str(default / "extensions")])
    assert resolve_skills_dirs(config, home=custom) == [root]
    source = skill_source([root], custom)
    assert [m.name for m in await source.list_skills()] == ["good"]
    listed, refused = scan_skills_status(config, custom)
    assert [p.dir for p in listed.problems] == ["linked"]
    assert refused.refused
