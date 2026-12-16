"""Assembly of the CLI's default agent: tools, plugins, workspace, models.

Everything arrives resolved: a provider, the Settings-managed
:class:`~lovia.web.config.WebConfig`, and the :class:`Deployment` — the few
launch flags that constrain what the browser may change. Shared by the CLI
boot and runtime reconfiguration, so both build agents through one path.
"""

from __future__ import annotations

import glob
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, cast, get_args

from ..agent import Agent, InstructionsFn
from ..exceptions import UserError
from ..http_config import proxy_env, resolve_trust_env
from ..plugins import Memory, Plugin, Skills, Subagents, Todo
from ..plugins.skills import DEFAULT_USAGE_RULES
from ..providers import Provider, provider_from_string
from ..providers.base import supports_vision
from ..reliability import RetryPolicy
from ..run_context import RunContext
from ..tools import (
    HumanChannel,
    Tool,
    ask_human,
    current_date,
    now,
    web_fetch,
)
from ..workspace import (
    DEV_TOOLS,
    READ_ONLY,
    LocalWorkspace,
    Workspace,
    WorkspaceError,
    workspace_of,
)
from ..workspace.local import LocalWorkspaceSession, instruction_files
from ..workspace.policy import CommandRule, WorkspacePolicy
from ..workspace.types import WorkspaceMode
from ..workspace.protocol import WorkspaceSession
from ..workspace.remote.session import RemoteWorkspaceSession
from ..workspace.types import InstructionFile
from .charts import show_chart
from ..context import Compaction
from .config import (
    DEFAULT_AGENT_ID,
    DEFAULT_HOME,
    AssistantConfig,
    Connection,
    ModelProfile,
    SearchConfig,
    WebConfig,
    config_path,
    resolve_skills_dirs,
)
from .config.models import ProviderFactory
from .config.skills import ExtensionSkills, skill_source
from .config.storage import protected_trees
from .html import show_html
from .goal import GOAL_ROUNDS, Goal
from .introspection import Introspection
from .mcp import MCPBook, SettingsMCP
from .search import search_tool
from .processes import EXIT_WAKE_NOTE
from .pairing import PAIRINGS_PREFIX
from .project_mcp import DECISIONS_FILE, ProjectMCP
from .run_deps import chat_project
from .scheduling import Scheduling
from .store import ChatStore
from .tables import show_table
from .ui import SURFACE_NOTE
from .vision import DESCRIBE_IMAGE, make_describe_image_tool

log = logging.getLogger("lovia.web.builder")

WORKSPACE_MODES: tuple[str, ...] = get_args(WorkspaceMode)
# The served agent's background child is ``lovia.sub``.
SUBAGENT_SUFFIX = ".sub"
# ``default_app(customize=)``: the built agent in, the one to serve out.
Customize = Callable[[Agent[Any]], Agent[Any]]
# The command bundles a ``coding`` workspace runs without asking, by name
# (Settings → Assistant; ``assistant.auto_allow`` in config.json). Core opts
# into none; `lovia web` is a coding agent the person running it launched, so
# inspection that prints no file contents and the project's own
# test/lint/build tools need no card — a prompt for `ls` or `pytest` is noise
# that trains people to click Approve. An empty list restores the core
# default. The baseline (dangerous commands, credential stores, protected
# config) applies either way.
AUTO_ALLOW_BUNDLES: dict[str, tuple[CommandRule, ...]] = {
    "read-only": READ_ONLY,
    "dev-tools": DEV_TOOLS,
}
GENERIC_INSTRUCTIONS = (
    "You are a helpful assistant running in the lovia web UI. "
    "Be concise and accurate, and use your tools and skills when they help."
)


@dataclass(frozen=True)
class Deployment:
    """The launch flags that bound what Settings can change.

    Everything else about the default agent lives in ``config.json``; these
    stay flags because they protect the deployment *from* the browser. They
    are the only bounds: the address the server binds changes nothing (it
    says nothing about who sits at the browser — a container must bind
    ``0.0.0.0`` for its own deployer), so tightening is always explicit.

    * ``workspace`` — the root (``None`` for ``--no-workspace``).
    * ``readonly`` — ``--readonly``: every run is read-only, whatever the
      configured default mode says.
    * ``lock_workspace`` — ``--lock-workspace``: every chat works in
      ``workspace``, on this machine.
    * ``home`` — ``--home``: lovia's home, holding memory and the general
      workspace (and ``config.json`` and the chat history, which the CLI
      opens itself).
    * ``originals`` — where the files' earlier versions are kept
      (:mod:`lovia.web.originals`); ``None`` keeps none.
    """

    workspace: str | None = "."
    readonly: bool = False
    lock_workspace: bool = False
    home: Path = DEFAULT_HOME
    originals: Path | None = None

    def general_workspace(self) -> Path:
        """Where chats that belong to no project work (and where ``lovia
        web`` works when launched from the home or root directory, so its
        files never land loose in either). Created on first use."""
        return self.home.expanduser() / "workspace"

    def roots(self) -> Literal["any"] | None:
        """Which directories a chat may open: ``"any"`` (plus the general
        workspace), or ``None`` — only ``workspace``."""
        if self.workspace is None or self.lock_workspace:
            return None
        return "any"

    def remotes(self) -> Literal["any"] | None:
        """Whether a chat may open a workspace on another machine — an SSH
        destination, a running container: wherever chats may pick a
        directory at all. It adds no reach: an agent that can run a shell
        here can already run ``ssh``."""
        return "any" if self.roots() == "any" else None

    def modes(self) -> tuple[str, ...]:
        """The workspace modes this deployment allows, narrowest first."""
        if self.workspace is None:
            return ()
        if self.readonly:
            return ("readonly",)
        return WORKSPACE_MODES

    def effective_mode(self, configured: str) -> str | None:
        """The mode a run gets for the configured default (``None``: no
        workspace). An unavailable mode caps to the widest allowed one —
        modes are ordered, so the allowed set is always a prefix."""
        allowed = self.modes()
        if not allowed:
            return None
        return configured if configured in allowed else allowed[-1]

    def workspace_lock(self) -> str | None:
        """Why the browser can't edit the workspace settings, or ``None``:
        ``"no_workspace"`` / ``"readonly"``, naming the flag."""
        if self.workspace is None:
            return "no_workspace"
        if self.readonly:
            return "readonly"
        return None


def resolve_memory(enabled: bool, root: str | Path) -> Memory | None:
    """The default :class:`Memory` plugin, rooted at ``root``, unless disabled.

    The directory need not exist yet — the notes file and archive db are
    created under it on first write.
    """
    if not enabled:
        return None
    path = Path(root).expanduser()
    if path.exists() and not path.is_dir():
        raise UserError(f"memory path is not a directory: {path}")
    log.debug("memory enabled at %s", path)
    # Split by project: notes about the user everywhere, the rest per chat
    # directory (the Memory page's two scopes).
    return Memory(str(path), scope=chat_project, scope_name="project")


def resolve_tools(
    search: SearchConfig | None = None, *, web_search: bool = True
) -> list[Tool]:
    """The built-in tools every configured agent gets: ``now``,
    ``web_fetch``, and — unless the agent turned it off
    (``web_search=False``) or Settings did — ``web_search`` over the picked
    service (:mod:`lovia.web.search`)."""
    tools: list[Tool] = [now, web_fetch()]
    if web_search and (searching := search_tool(search or SearchConfig())):
        tools.append(searching)
    return tools


def resolve_vision_tool(
    provider: Provider,
    workspace: LocalWorkspace | None,
    profile: ModelProfile | None,
    make: ProviderFactory | None = None,
) -> Tool | None:
    """The ``describe_image`` tool, when a distinct vision model is configured.

    Wired only when all three hold: the config assigns a vision role; the
    agent has a local workspace to read images from; and the *main* model
    can't see images itself. A vision-capable main gets the core
    ``view_image`` tool from the workspace bundle instead (real pixels), so
    the two are mutually exclusive by construction — a delegation tool there
    would just be a redundant, slower second path.
    """
    if profile is None:
        return None
    if workspace is None:
        log.debug(
            "a vision model is configured but there is no workspace; "
            "describe_image disabled."
        )
        return None
    if supports_vision(provider):
        log.debug(
            "main model is vision-capable; ignoring the vision role "
            "(it gets view_image / inline ImageParts instead)."
        )
        return None
    try:
        vision_provider = (
            make(profile)
            if make is not None
            else provider_from_string(
                profile.spec(),
                api_key=profile.api_key,
                base_url=profile.base_url,
                supports_vision=profile.vision_override(),
                extra_body=profile.extra_body,
                trust_env=profile.trust_env,
                max_tokens=profile.max_tokens,
            )
        )
    except (UserError, ValueError) as exc:
        log.warning(
            "vision model %r unusable; describe_image disabled: %s",
            profile.model,
            exc,
        )
        return None
    log.debug("describe_image enabled via vision model %r", profile.model)
    return make_describe_image_tool(vision_provider)


def resolve_aux_model(
    profile: ModelProfile | None, make: ProviderFactory | None = None
) -> Provider | None:
    """The aux-role model for titles, if assigned.

    ``None`` falls back to the agent's own model. An unusable profile must
    not take the whole server down — it logs and falls back instead.
    """
    if profile is None:
        return None
    if missing := Connection.from_profile(profile).missing():
        log.warning(
            "aux model %r has no %s; falling back to the agent's own model",
            profile.model,
            " or ".join(missing),
        )
        return None
    if make is not None:
        return make(profile)
    try:
        return provider_from_string(
            profile.spec(),
            api_key=profile.api_key,
            base_url=profile.base_url,
            extra_body=profile.extra_body,
            trust_env=profile.trust_env,
            max_tokens=profile.max_tokens,
        )
    except (UserError, ValueError) as exc:
        log.warning(
            "aux model %r unusable; falling back to the agent's own model: %s",
            profile.model,
            exc,
        )
        return None


def resolve_retry(max_retries: int) -> RetryPolicy:
    """The retry policy: ``max_retries`` attempts after the first."""
    return RetryPolicy(max_attempts=max_retries + 1)


def resolve_instructions(
    custom: str = "",
    root: str | Path = ".",
    policy: WorkspacePolicy | None = None,
) -> str:
    """An agent's system prompt for a chat working in ``root``.

    ``custom`` (from Settings → Assistant), or a generic prompt without
    one, comes first; the project's ``AGENTS.md`` files (the cross-agent
    convention) follow it, from the Git root down to ``root``
    (:func:`instruction_files`, whose explicit rules come from ``policy``;
    default: the baseline). Read on
    every build — and, with chats in several directories, on every run — so
    an edited ``AGENTS.md`` applies without a restart.
    """
    files = instruction_files(Path(root), policy or WorkspacePolicy())
    return _compose(custom, _project_text(files))


def instructions_policy(deployment: Deployment) -> WorkspacePolicy:
    """The rules a project's ``AGENTS.md`` loads under on this machine: what
    every chat's workspace holds whatever its mode (:func:`resolve_workspace`)."""
    return WorkspacePolicy(denied_paths=_home_secrets(deployment))


PROJECT_INSTRUCTIONS_LEAD = (
    "## Project instructions\n"
    "From the project's AGENTS.md files, outermost first: where they "
    "conflict the deeper file wins, and the user's own requests override "
    "them all. Before changing files further down, check each directory on "
    "the way there for an AGENTS.md of its own."
)


def _project_text(files: list[InstructionFile]) -> str:
    """``files`` as one prompt section, each fenced in a tag naming its
    path — so a file's own headings never read as the prompt's."""
    for f in files:
        if f.skipped:
            log.warning("not using %s: %s", f.path, f.skipped)
    used = [f for f in files if not f.skipped]
    if not used:
        return ""
    log.debug("instructions from %s", ", ".join(f.path for f in used))
    tagged = (
        f'<project_instructions path="{f.path}">\n{f.text.strip()}\n'
        "</project_instructions>"
        for f in used
    )
    return "\n\n".join([PROJECT_INSTRUCTIONS_LEAD, *tagged])


def _compose(custom: str, project: str) -> str:
    """The configured prompt — else the generic one — then the project's."""
    head = custom.strip() or GENERIC_INSTRUCTIONS
    return f"{head}\n\n{project}" if project else head


def remote_instructions(custom: str = "") -> InstructionsFn:
    """:func:`resolve_instructions` for a chat on a remote host: the same
    composition, with the project's ``AGENTS.md`` files found and read where
    the project is, under the chat's own policy's rules.

    Once per run — the caller builds one of these per run. Every later
    render in that run returns the same text, which keeps the prompt prefix
    stable. Instructions that cannot be read are treated as absent: the run
    then says what is wrong with the host far better than a prompt could.
    """
    rendered: str | None = None

    async def instructions(ctx: RunContext[Any]) -> str:
        nonlocal rendered
        if rendered is None:
            rendered = _compose(custom, await _remote_project_text(ctx.workspace))
        return rendered

    return instructions


async def _remote_project_text(session: WorkspaceSession | None) -> str:
    if not isinstance(session, (LocalWorkspaceSession, RemoteWorkspaceSession)):
        return ""
    try:
        files = await session.read_instructions()
    except (OSError, UserError, WorkspaceError) as exc:
        log.warning("not using the remote project's instructions: %s", exc)
        return ""
    return _project_text(files)


def project_agent(
    agent: Agent[Any],
    root: Path,
    config: WebConfig,
    deployment: Deployment | None = None,
    extensions: Sequence[ExtensionSkills] = (),
) -> Agent[Any]:
    """``agent`` for a chat working in ``root`` — ``WorkspaceSwitch.agent_for``
    for the CLI: that project's ``AGENTS.md`` files (read under
    ``deployment``'s rules, :func:`instructions_policy`) and the directory's
    ``.agents/skills`` (ahead of the global skill directories, and those of
    ``extensions``) in place of the launch directory's. Read on every run;
    nothing is cached."""
    deployment = deployment or Deployment()
    policy = instructions_policy(deployment)
    home = deployment.home
    dirs = resolve_skills_dirs(
        config.skills, root, home=home, quiet=True, extensions=extensions
    )
    return agent.clone(
        instructions=resolve_instructions(config.assistant.instructions, root, policy),
        plugins=_with_skills(agent, _skills(dirs, home, extensions)),
    )


def _skills(
    dirs: list[Path],
    home: Path,
    extensions: Sequence[ExtensionSkills] = (),
    usage_rules: str | None = None,
) -> Skills | None:
    """The one ``Skills`` plugin, reading ``dirs`` (from
    :func:`resolve_skills_dirs`); ``None`` without any. Where one of
    ``extensions``' directories is among them and no ``usage_rules`` are
    given, the rules say how to use what is out of the tools' reach."""
    if not dirs:
        return None
    used = {d.resolve() for d in dirs}
    if usage_rules is None and any(
        e.kind == "extension" and e.root in used for e in extensions
    ):
        usage_rules = DEFAULT_USAGE_RULES + EXTENSION_SKILL_RULES.format(
            tree=protected_trees(home)[0]
        )
    return Skills(skill_source(dirs, home, extensions), usage_rules=usage_rules)


def _with_skills(agent: Agent[Any], skills: Skills | None) -> list[Plugin]:
    """``agent``'s plugins with ``skills`` in place of its own: ahead of the
    others, after the workspace (which stays first)."""
    plugins: list[Plugin] = [p for p in agent.plugins if not isinstance(p, Skills)]
    if skills is not None:
        first = bool(plugins) and plugins[0] is workspace_of(agent)
        plugins.insert(1 if first else 0, skills)
    return plugins


# An extension's skills sit in its install, which the workspace tools can't
# read (the protected trees): only the skill tools reach their files.
EXTENSION_SKILL_RULES = (
    "\n- A skill whose `path` is under `{tree}` came with an extension, and"
    " your file and shell tools can't read there. Read its files with"
    " `read_skill_file`. To run a bundled script, read it and write it into"
    " the workspace with your file tools first; only text files within that"
    " tool's size limit can be copied this way."
)

REMOTE_SKILL_RULES = (
    DEFAULT_USAGE_RULES
    + "\n- Skills are stored on the machine lovia runs on, not on the host"
    " your tools run on: a skill's `path` is not reachable from your tools."
    " Read skill files with `read_skill_file`. To run a bundled script, copy"
    " it and the files it uses onto the host with your file tools first; a"
    " script that needs programs the host lacks will not run there."
)


def remote_agent(
    agent: Agent[Any],
    config: WebConfig,
    home: Path = DEFAULT_HOME,
    extensions: Sequence[ExtensionSkills] = (),
) -> Agent[Any]:
    """``agent`` for a chat on a remote host — ``WorkspaceSwitch.agent_for_remote``
    for the CLI. The served agent was built for the launch directory; a
    project on another machine gets neither that directory's ``AGENTS.md``
    nor its skills. It gets the configured prompt with its own ``AGENTS.md``
    files (:func:`remote_instructions`), and the global skill directories
    and ``extensions``', with :data:`REMOTE_SKILL_RULES`: the skills plugin
    reads this machine's disk, so the host's tools can't reach a skill's
    files, and the project's own skills stay unloaded (#824). None from
    ``home``'s protected trees, but for an extension's own directory."""
    dirs = resolve_skills_dirs(
        config.skills, home=home, quiet=True, extensions=extensions
    )
    return agent.clone(
        instructions=remote_instructions(config.assistant.instructions),
        plugins=_with_skills(
            agent, _skills(dirs, home, extensions, REMOTE_SKILL_RULES)
        ),
    )


def resolve_workspace(
    deployment: Deployment,
    spec: AssistantConfig | None = None,
    *,
    root: str | Path | None = None,
    mode: str | None = None,
) -> LocalWorkspace | None:
    """The assistant's workspace: in ``root`` (default: the deployment's)
    and ``mode`` (default: ``spec``'s), as the deployment allows it, with
    ``spec``'s auto-allowed commands when that mode is ``coding``."""
    spec = spec or AssistantConfig()
    mode = deployment.effective_mode(mode or spec.mode)
    if mode is None or deployment.workspace is None:
        return None
    path = Path(root if root is not None else deployment.workspace)
    if not path.is_dir():
        raise UserError(f"workspace directory not found: {path}")
    denied = _home_secrets(deployment)
    # Commands follow Settings → System proxy as lovia's own requests do:
    # the scrubbed shell environment would otherwise drop the proxy.
    env = proxy_env() if resolve_trust_env(None) else None
    if mode != "coding":
        return Workspace.local(
            str(path), mode=cast(WorkspaceMode, mode), denied_paths=denied, env=env
        )
    rules = tuple(rule for name in spec.auto_allow for rule in AUTO_ALLOW_BUNDLES[name])
    return Workspace.local(
        str(path), mode="coding", command_rules=rules, denied_paths=denied, env=env
    )


def _literal(path: Path) -> str:
    """``path`` as a rule pattern that matches itself: resolved, with a
    ``[``, ``*`` or ``?`` in it escaped."""
    return glob.escape(path.resolve().as_posix())


def _home_secrets(deployment: Deployment) -> tuple[str, ...]:
    """What in lovia's home no agent tool may open, whatever the mode.

    ``config.json`` holds the model API keys, and the extension trees
    (:func:`protected_trees`) code lovia runs as itself and data holding the
    extensions' tokens: the workspace baseline names them in the default
    home, and a ``--home`` elsewhere — inside the workspace, even — is named
    here. The record of which project MCP
    servers are on is the person's decision to make: an agent that could
    write it would turn its own server on; one that could write the paired
    browsers' record would pair a browser of its own. The files' earlier
    versions are what a restore writes back: an agent that could write them
    would choose what a restore puts there — wherever the database is, since
    full access writes outside the workspace.
    """
    home = deployment.home.expanduser()
    own = [
        _literal(home / DECISIONS_FILE),
        # Every listener's paired browsers, and the files a save writes
        # before the rename.
        _literal(home / PAIRINGS_PREFIX) + "*",
    ]
    if deployment.originals is not None:
        own.append(_literal(deployment.originals))
    if home == DEFAULT_HOME.expanduser():
        # The baseline names these here, with a reason the model is told.
        return tuple(own)
    config = config_path(home).resolve().with_suffix("")
    trees = [glob.escape(p.as_posix()) for p in protected_trees(home)]
    return (glob.escape(config.as_posix()) + ".*", *trees, *own)


def build_agent(
    deployment: Deployment,
    store: ChatStore,
    provider: Provider,
    question_channel: HumanChannel | None = None,
    *,
    config: WebConfig | None = None,
    memory: Memory | None = None,
    mcp: MCPBook | None = None,
    project_mcp: ProjectMCP | None = None,
    customize: Customize | None = None,
    originals: Plugin | None = None,
    make_provider: ProviderFactory | None = None,
    extension_skills: Sequence[ExtensionSkills] = (),
) -> Agent[Any]:
    """The agent ``lovia web`` serves, from ``config`` on ``provider``.

    ``deployment`` bounds the workspace and names the home memory lives
    in. ``memory`` is the plugin to use when the assistant keeps memory —
    one per server, it owns the notes file's lock — and ``None`` builds
    one. ``mcp`` records how each MCP server's connections go and where a
    run reports one it started without (``ConfigRuntime`` passes its own);
    ``project_mcp`` is which of a project's own servers are turned on.
    ``originals`` (:class:`~lovia.web.originals.FileOriginals`) goes on the
    agent and its background child alike.
    ``customize`` (``default_app``'s) has the last word on the agent and on
    its background child, each under the name it was built with.
    ``make_provider`` builds the vision model, if one is configured.
    ``extension_skills`` are skill directories read after every other.
    The core ``Agent.name`` is :data:`DEFAULT_AGENT_ID`: what chats store.
    """
    config = config or WebConfig()
    spec = config.assistant
    profile = config.default_profile()
    # Compaction sizes itself to the window the profile states, else the
    # provider's advertised one.
    policy = Compaction(context_window=profile.context_window if profile else None)
    retry = resolve_retry(spec.max_retries)
    root = Path(deployment.workspace or ".")
    instructions = resolve_instructions(
        spec.instructions, root, instructions_policy(deployment)
    )
    skills_dirs = resolve_skills_dirs(
        config.skills, root, home=deployment.home, extensions=extension_skills
    )
    workspace = resolve_workspace(deployment, spec)
    # The workspace first: a plugin's setup may read the session it opens.
    plugins: list[Plugin] = [] if workspace is None else [workspace]
    skills = _skills(skills_dirs, deployment.home, extension_skills)
    if skills is not None:
        plugins.append(skills)
        log.debug("loaded skills from %s", ", ".join(str(d) for d in skills_dirs))
    plugins.append(Todo())
    # Let the model create Scheduled runs from chat (gated by approval). Closes
    # over the app's store so it writes the rows the scheduler polls.
    plugins.append(Scheduling(store))
    plugins.append(Introspection())
    plugins.append(Goal())
    if originals is not None:
        plugins.append(originals)
    if spec.memory:
        if memory is None:
            memory = resolve_memory(True, deployment.home / "memory")
        plugins.append(cast(Memory, memory))
    # Every server, on or off: a run takes those that are on, and a chat's
    # project may have one on for itself. With ``project_mcp`` the plugin
    # is there even with none configured: a project may name its own.
    if config.mcp or project_mcp is not None:
        book = mcp if mcp is not None else MCPBook()
        plugins.append(SettingsMCP(config.mcp, book, project=project_mcp))
    tools = resolve_tools(config.search, web_search=spec.search)
    vision_tool = resolve_vision_tool(
        provider, workspace, config.vision_profile(), make_provider
    )
    if vision_tool is not None:
        tools.append(vision_tool)
    if spec.subagents:
        # Background subagents, on by default. The child is the same
        # assistant minus the plugins that must not ride along: Subagents
        # itself (no recursive spawning), Scheduling (a child schedules
        # nothing), and Memory (a task transcript is not user memory) —
        # Skills and Todo are basic capabilities a delegated task needs, and
        # a task's writes keep their originals as the chat's own do.
        # ask_human is likewise parent-only (added below): a delegated
        # background task has no operator watching to answer it. A fork is
        # this assistant itself, refused those same tools by name
        # (web/subagents.py: _FORK_DENIED).
        child: Agent[Any] = Agent(
            name=f"{DEFAULT_AGENT_ID}{SUBAGENT_SUFFIX}",
            instructions=instructions,
            model=provider,
            retry=retry,
            context_policy=policy,
            plugins=[
                p
                for p in plugins
                if isinstance(p, (Skills, Todo)) or p is originals or p is workspace
            ],
            tools=tools,
        )
        child.instruction(current_date())
        # Cap below max_background_runs (8): parent + children + scheduler
        # fires must all fit without starving each other. Any configured
        # model a spawn may pick, by profile id as a chat picks one: the
        # task runner puts it on (web/subagents.py). A Settings change
        # rebuilds this agent, and the list with it.
        plugins.append(
            Subagents(
                [_customized(child, customize)],
                max_concurrent=3,
                allow_fork=True,
                models=_model_notes(config) if len(config.models) > 1 else (),
            )
        )
    if question_channel is not None:
        tools = [*tools, ask_human(question_channel)]
    # Parent-only too: a background child's transcript has no one watching.
    tools = [*tools, show_chart, show_table, show_html]
    agent: Agent[Any] = Agent(
        name=DEFAULT_AGENT_ID,
        instructions=instructions,
        model=provider,
        retry=retry,
        context_policy=policy,
        plugins=plugins,
        tools=tools,
        output_continue_limit=GOAL_ROUNDS,
    )
    # This agent only ever runs in the bundled UI, so declare what it renders —
    # untold, models assume plain text and refuse to embed images. Static, so
    # it precedes the fragment that changes daily.
    agent.instruction(lambda _ctx: SURFACE_NOTE)
    agent.instruction(lambda _ctx: EXIT_WAKE_NOTE)
    # Tell the model today's date up front so it searches the current year and
    # skips the now->web_search round-trip. Date only (server-local tz): stable
    # within a prompt-cache window; precise time stays the `now` tool's job.
    agent.instruction(current_date())
    return _customized(agent, customize)


def _model_notes(config: WebConfig) -> dict[str, str]:
    """What the assistant is told of each model a spawn may pick, by profile
    id: its model string, whether it is the default, and the profile's own
    note. Not its display name: Settings says that one is for show only."""
    notes: dict[str, str] = {}
    for p in config.models:
        parts = [p.model]
        if p.id == config.roles.chat:
            parts.append("the default")
        if p.note:
            parts.append(p.note)
        notes[p.id] = "; ".join(parts)
    return notes


def on_model(
    agent: Agent[Any],
    provider: Provider | str,
    profile: ModelProfile,
    vision_tool: Tool | None,
) -> Agent[Any]:
    """``agent`` run on another configured model — a chat's own pick: the
    model, and what :func:`build_agent` sizes to it (the compaction window,
    which vision tool it needs; the output cap rides on ``provider``). A
    context policy the agent's builder or a ``customize`` hook put in place
    stays, unless it is a ``Compaction`` sized to another window; an agent
    with none gets one sized to this window."""
    tools = [t for t in agent.tools if t.name != DESCRIBE_IMAGE]
    if vision_tool is not None:
        tools.append(vision_tool)
    policy = agent.context_policy
    if policy is None or (
        isinstance(policy, Compaction)
        and policy.context_window != profile.context_window
    ):
        policy = Compaction(context_window=profile.context_window)
    return agent.clone(
        model=provider,
        context_policy=policy,
        tools=tools,
    )


def _customized(agent: Agent[Any], customize: Customize | None) -> Agent[Any]:
    if customize is None:
        return agent
    # Checked against ``agent`` as built, whatever the hook did to its input.
    out = customize(own_lists(agent))
    check_customized(agent, out)
    return out


def own_lists(agent: Agent[Any]) -> Agent[Any]:
    """A clone of ``agent`` with lists of its own, for code that may set a
    field on it or append to one: ``agent`` stays as it was."""
    return agent.clone(
        tools=list(agent.tools),
        plugins=list(agent.plugins),
        input_guardrails=list(agent.input_guardrails),
        output_guardrails=list(agent.output_guardrails),
        tool_guardrails=list(agent.tool_guardrails),
    )


def check_customized(given: Agent[Any], out: Any) -> None:
    """Refuse what a ``customize`` hook returned for ``given`` where it
    changed what lovia web rebuilds for every chat — a change that would
    silently not stick — or where it is no agent to serve under that name."""
    # Chats, schedules and the turn limits all find the agent by this name.
    if not isinstance(out, Agent) or out.name != given.name:
        raise UserError(
            f"customize must return the agent it was given, as {given.name!r}",
            hint="return agent.clone(...) with the changes, keeping its name",
        )
    if out.instructions != given.instructions:
        raise UserError(
            "customize replaced the agent's instructions, which each chat "
            "rebuilds from Settings and the project's AGENTS.md",
            hint="add to them instead: agent.with_instructions(fn)",
        )
    if workspace_of(out) is not workspace_of(given):
        raise UserError(
            "customize replaced, added or removed the agent's workspace, which "
            "each chat rebuilds where it works",
            hint="keep the workspace plugin it was given; an app with a "
            "workspace of its own serves its agent with create_app()",
        )
    if [id(p) for p in out.plugins if isinstance(p, Skills)] != [
        id(p) for p in given.plugins if isinstance(p, Skills)
    ]:
        raise UserError(
            "customize changed the agent's Skills plugin, which each chat "
            "rebuilds from the skill directories",
            hint="an extension ships its skills with Extension(skills=...); "
            "any other directory is added in Settings → Skills",
        )
