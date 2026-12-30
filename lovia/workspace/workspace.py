"""User-facing workspace configuration.

:class:`Workspace` is a thin **factory facade**: it does not hold state
itself, it builds a backend-specific configuration that implements
:class:`~lovia.workspace.protocol.WorkspaceLike`::

    from lovia.workspace import Workspace

    agent = Agent(
        name="coder",
        plugins=[Workspace.local(".", mode="coding")],
    )

``Workspace.local(...)`` returns a :class:`LocalWorkspace` (the local-FS
backend); ``Workspace.remote(host, ...)`` a ``RemoteWorkspace`` for a
directory in a running container or on an SSH machine. Each is its own
``WorkspaceLike`` config and a :class:`~lovia.plugins.Plugin`: the runner
knows no workspace, only plugins.

Its ``setup`` opens a session per run, puts it in ``RunContext.workspace``
(where the built-in tools and later plugins find it — list the workspace
first), and closes a session it owns when the run ends. Use
:meth:`LocalWorkspace.session` to keep one session alive across runs.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, AsyncIterator, ClassVar, Mapping, cast

from ..exceptions import UserError
from ..plugins.base import PluginInstance
from .local import LocalWorkspaceSession, root_facts
from .policy import CommandRule, Decision, PathRule, WorkspacePolicy
from .protocol import ShellExecutor, WorkspaceLike, WorkspaceSession
from .types import RootFacts, WorkspaceLimits, WorkspaceMode

if TYPE_CHECKING:
    from ..agent import Agent
    from ..plugins.base import ViewInjector
    from ..run_context import RunContext
    from ..tools import Tool
    from .remote import RemoteHost, RemoteWorkspace

__all__ = [
    "LocalWorkspace",
    "Workspace",
    "setup_workspace",
    "with_workspace",
    "workspace_of",
]

# Every backend's plugin name: an agent has one workspace at most.
_NAME = "workspace"


async def setup_workspace(
    workspace: WorkspaceLike, ctx: "RunContext[Any]"
) -> PluginInstance:
    """What every backend's ``setup`` does: open the run's session, put it
    in ``ctx.workspace``, and contribute the backend's tools, instructions
    and view injectors. The session is closed with the run when
    ``close_after_run``."""
    if ctx.workspace is not None:
        raise UserError(
            f"Agent {ctx.agent.name!r} has two workspaces.",
            hint="A run has one workspace session (RunContext.workspace); "
            "keep one workspace in Agent.plugins.",
        )
    session = await workspace.open()

    async def aclose() -> None:
        if workspace.close_after_run:
            await session.close()

    try:
        # After the open: a remote backend learns about its root from it.
        instance = PluginInstance(
            tools=workspace.tools(),
            instructions=workspace.instructions(),
            view_injectors=workspace.view_injectors(),
            aclose=aclose,
        )
    except BaseException:
        await aclose()
        raise
    ctx.workspace = session
    return instance


def workspace_of(agent: "Agent[Any]") -> WorkspaceLike | None:
    """The workspace among ``agent``'s plugins, or ``None``."""
    found = next((p for p in agent.plugins if p.name == _NAME), None)
    return cast("WorkspaceLike | None", found)


def with_workspace(
    agent: "Agent[Any]", workspace: WorkspaceLike | None
) -> "Agent[Any]":
    """A clone of ``agent`` with ``workspace`` in place of its own: where
    that one was, else first. ``None`` removes it."""
    plugins: list[Any] = list(agent.plugins)
    at = next((i for i, p in enumerate(plugins) if p.name == _NAME), None)
    if at is not None:
        plugins[at : at + 1] = [] if workspace is None else [workspace]
    elif workspace is not None:
        plugins.insert(0, workspace)
    return agent.clone(plugins=plugins)


def policy_tools(policy: WorkspacePolicy) -> list["Tool"]:
    """The built-in tool bundle ``policy`` permits — the same for every
    backend, since the tools only ever talk to the session."""
    from .tools import (
        edit_file,
        grep_files,
        kill_process,
        list_files,
        read_file,
        read_process_output,
        shell,
        view_image,
        write_file,
    )

    # view_image travels with the read tools; the runner drops it for
    # providers that cannot see images (``Tool.returns_images``).
    bundle: list["Tool"] = [read_file, view_image, list_files, grep_files]
    if policy.write != "deny" or policy.write_outside != "deny":
        bundle += [write_file, edit_file]
    if policy.allow_shell:
        # Background processes travel with the shell: they are the same
        # capability (spawn goes through the same command gate), and
        # read/kill are useless without a way to start one.
        bundle += [shell, read_process_output, kill_process]
    return bundle


def policy_view_injectors(policy: WorkspacePolicy) -> list["ViewInjector"]:
    """Per-turn reminders for a workspace under ``policy``.

    Just the background-process status line — and only when the policy
    has a shell at all (no shell means nothing can ever spawn, so no
    point evaluating the injector every turn).
    """
    from .tools import background_process_reminder

    return [background_process_reminder] if policy.allow_shell else []


@dataclass(frozen=True)
class LocalWorkspace:
    """A local directory the agent's file/shell tools operate in.

    A lightweight backend config implementing ``WorkspaceLike``, and so a
    plugin: each run opens a session and closes the one it owns. The policy
    gates what the tools may do; it is honest scoping, not OS-level isolation
    — see :mod:`lovia.workspace.policy`. Build one via :meth:`Workspace.local`.
    """

    name: ClassVar[str] = _NAME

    root: str
    policy: WorkspacePolicy = field(default_factory=WorkspacePolicy.coding)
    env: Mapping[str, str] | None = None
    shell_timeout: float | None = 300.0
    limits: WorkspaceLimits = field(default_factory=WorkspaceLimits)
    inherit_env: bool = False
    executor: ShellExecutor | None = None
    close_after_run: bool = True

    async def setup(self, ctx: "RunContext[Any]") -> PluginInstance:
        return await setup_workspace(self, ctx)

    async def open(self) -> LocalWorkspaceSession:
        """Open a live workspace session."""
        return LocalWorkspaceSession(
            root=self.root,
            policy=self.policy,
            env=self.env,
            shell_timeout=self.shell_timeout,
            limits=self.limits,
            inherit_env=self.inherit_env,
            executor=self.executor,
        )

    @asynccontextmanager
    async def session(self) -> AsyncIterator["WorkspaceSessionBinding"]:
        """Open a user-owned session that survives across multiple runs.

        The yielded binding goes in ``Agent.plugins`` like any workspace; a
        run uses the live session instead of opening a fresh one.
        """
        session = await self.open()
        try:
            yield self.bind(session)
        finally:
            await session.close()

    def bind(self, session: WorkspaceSession) -> "WorkspaceSessionBinding":
        """Bind a caller-owned live session for reuse across runs.

        The returned binding goes in ``Agent.plugins`` like any workspace: a
        run uses ``session`` instead of opening a fresh one, and never closes it
        (``close_after_run=False``) — its lifetime is the caller's to manage.
        This is the seam for serving layers that scope one session to a
        conversation (background processes then survive individual runs);
        prefer :meth:`session` when a context manager fits the lifetime.
        """
        return WorkspaceSessionBinding(workspace=self, _session=session)

    def tools(self) -> list["Tool"]:
        """Return the built-in tool bundle permitted by this policy."""
        return policy_tools(self.policy)

    def view_injectors(self) -> list["ViewInjector"]:
        """Per-turn reminders for this workspace."""
        return policy_view_injectors(self.policy)

    def instructions(self) -> str:
        """Render the workspace fragment appended to the system prompt."""
        root = Path(self.root).expanduser().resolve()
        writes = self.policy.write != "deny"
        return render_instructions(
            self.policy,
            root_facts(root, writes=writes),
            minimal_env=not self.inherit_env,
        )


def render_instructions(
    policy: WorkspacePolicy,
    facts: RootFacts,
    *,
    host: str | None = None,
    minimal_env: bool = False,
) -> str:
    """The workspace fragment of the system prompt.

    Derived from the policy so the prompt states what is actually enforced —
    it must never promise more than the session delivers — plus the few
    ``facts`` about the root that come from its filesystem. ``host`` names
    the remote machine the workspace lives on, if any; ``minimal_env``: its
    shell commands get the scrubbed environment (no ``inherit_env``).
    """
    # Unsaid, a model spends a step on `pwd`; unknown (a remote root nothing
    # has opened yet), it stays unsaid.
    where = f", '.', is '{facts.path}'" if facts.path else " is '.'"
    lines = [
        "## Workspace",
        # The name is a label, never a path: presenting it path-like makes
        # models call list_files('<name>') and miss ('.' is the root).
        f"You work in a workspace named {facts.name!r}. Its root directory"
        f"{where} — address files with workspace-relative paths ('.', "
        "'notes/plan.md'; preferred) or absolute ones, never with the "
        "workspace name. Symlinks resolve to their targets and are judged "
        "by where they lead.",
    ]
    if host is not None:
        # Unsaid, a model asked about "the server" reaches for ssh.
        lines.append(
            f"The workspace is on the remote host {host!r}: every tool — file "
            "tools and the shell alike — already runs there, so you are on "
            "that machine. Never ssh, docker exec or copy files to reach it; "
            "absolute paths ('/etc', '/var/log') and commands (uptime, df, "
            "systemctl) are that host's."
        )
    # How to use each tool lives in its description; this fragment states
    # only what this policy and root make true.
    if policy.write == "deny":
        lines.append(
            "The workspace is read-only: you can read and search it, not change it."
        )
    elif policy.write == "ask":
        lines.append(
            "Writes inside the workspace require user approval; batch "
            "related edits rather than asking one line at a time."
        )
    if policy.write != "deny":
        # Layout, not just permission: intermediates never go in the user's
        # tree (no name in it is ours to claim — a project's own `tmp/` is
        # theirs), while deliverable placement follows what the root is — a
        # git repo brings its own conventions.
        scratch = (
            f"scratch and intermediate files go in '{facts.scratch}' (outside "
            "the workspace; other chats here use it too, so pick names of "
            "your own), and "
            if facts.scratch
            else "delete scratch files once done, "
        )
        lines.append(
            f"Keep the workspace tidy: {scratch}never write files nobody "
            "asked for — put the answer in your reply unless a file is the "
            "actual deliverable."
        )
        if facts.git:
            lines.append(
                "The workspace is a git repository: follow its layout "
                "and conventions and keep the tree clean. Commit only when "
                "the user asks, and never revert changes you did not make."
            )
        else:
            lines.append(
                "Follow the existing directory structure when placing "
                "new files; when a task produces several related files, "
                "group them in a topical subdirectory rather than "
                "scattering the workspace root."
            )
    outside = _describe_outside_access(policy.read_outside, policy.write_outside)
    if outside:
        if facts.scratch and policy.write != "deny" and policy.write_outside != "allow":
            outside = (
                f"Except for the scratch folder: {outside[0].lower()}{outside[1:]}"
            )
        lines.append(outside)
    if policy.denied_paths:
        denied = ", ".join(repr(p) for p in policy.denied_paths)
        lines.append(f"Paths matching {denied} are off-limits: {_refused(policy)}")
    lines.extend(_describe_rules(policy))
    if policy.allow_shell:
        if policy.shell_default == "allow":
            lines.append(
                "The shell runs commands without approval by default; a "
                "command a rule covers may still ask first."
            )
        elif policy.shell_default == "ask":
            lines.append(
                "The shell is gated: a command no rule allows waits for the "
                "user's approval, and some are denied by policy."
            )
        else:
            lines.append(
                "The shell runs only what its rules allow or ask about; a "
                "command no rule covers is refused."
            )
        if facts.system == "Windows":
            # Unsaid, models write POSIX shell — a multi-line `python -c "…"`
            # that cmd.exe cuts at its first line break.
            cmd = (
                "Shell commands run under Windows cmd.exe, not a POSIX shell: "
                "a command is one line (nothing after a line break runs), "
                "only double quotes quote, and grep, head, tail and sed are "
                "not there — use the file tools or findstr."
            )
            if policy.write != "deny":
                where = f" in '{facts.scratch}'" if facts.scratch else ""
                cmd += (
                    f" For a multi-line script, write it to a file{where} and "
                    "run that; change other files with the file tools, not "
                    "from a script."
                )
            lines.append(cmd)
        elif facts.system:
            lines.append(
                f"Shell commands run under /bin/sh on "
                f"{_SYSTEM_NAMES.get(facts.system, facts.system)}."
            )
        if minimal_env:
            # Unsaid, a model reads a missing JAVA_HOME or token as a broken
            # install and goes looking for one.
            inline = (
                ""
                if facts.system == "Windows"
                else " ('JAVA_HOME=... ./gradlew build')"
            )
            lines.append(
                "Shell commands get a minimal environment (PATH, HOME, locale "
                "and the like): variables the user exports in their shell "
                "profile are not set. When a tool needs one, set it in the "
                f"command itself{inline}, or ask the user for a value only "
                "they have."
            )
        # True whether or not a venv exists yet: the shell re-detects it on
        # every command (LocalWorkspaceSession's env).
        lines.append(
            "Python work stays in the workspace's own virtualenv: a '.venv' "
            "(or 'venv') at the root with this host's interpreter inside is "
            "on PATH for every shell command — one you just created included "
            "— so 'python' runs in it with no activation. Never install into "
            "the global environment."
        )
        if facts.python == "uv":
            lines.append(
                "This project is uv-managed: install packages with "
                "'uv pip install <pkg>' (straight into the active venv) or "
                "'uv sync' to materialize the lockfile, and create the venv "
                "with 'uv venv' when none exists. uv venvs deliberately omit "
                "pip, so 'pip' and 'python -m pip' will fail — don't reach "
                "for them."
            )
        elif facts.python == "poetry":
            lines.append(
                "This project is poetry-managed: install with "
                "'poetry install' (from the lockfile) or 'poetry add <pkg>', "
                "and run code via 'poetry run ...' unless poetry's virtualenv "
                "is already active on PATH. Let poetry manage its virtualenv "
                "rather than building one by hand."
            )
        else:
            lines.append(
                "To install packages when no venv exists, create one first "
                "('python -m venv .venv')."
            )
    lines.append(
        "A denied or unapproved call comes back with its reason: respect "
        "it and choose a different approach that the policy allows — "
        "never retry the same forbidden operation under another spelling; "
        "if the task needs more access, ask the user to widen the workspace."
    )
    lines.append(
        "Report what actually happened: say so when a command or check "
        "fails, or when you skip a step."
    )
    return "\n".join(lines)


_SYSTEM_NAMES = {"Darwin": "macOS"}
"""``platform.system()`` names a model would not read as the OS people say."""


def _refused(policy: WorkspacePolicy) -> str:
    """Who refuses an off-limits path. The shell judges the paths a command
    names, not what the process it starts goes on to open."""
    if policy.allow_shell:
        return "the tools refuse them, and so does the shell for a command that names them."
    return "the tools refuse them."


def _describe_rules(policy: WorkspacePolicy) -> list[str]:
    """What the baseline and the preset's path rules refuse or ask about —
    derived, so the prompt never claims a protection the policy lacks."""
    lines: list[str] = []
    denied = [
        r
        for r in policy.baseline or ()
        if isinstance(r, PathRule) and r.action == "deny"
    ]
    off_limits = [r.pattern for r in denied if "read" in r.ops]
    if off_limits:
        lines.append(
            f"Credential stores ({', '.join(repr(p) for p in off_limits)}) are "
            f"off-limits: {_refused(policy)}"
        )
    # Where nothing can be written, rules about writes only confuse (the same
    # test that leaves out the write tools, policy_tools).
    writable = policy.write != "deny" or policy.write_outside != "deny"
    # A write-only deny (a chat's attachments) is no credential store: called
    # one, a model won't even read what it was sent.
    for r in denied:
        if "read" not in r.ops and writable:
            lines.append(f"Writes to {r.pattern!r} are refused. {r.reason}".rstrip())
    guarded_writes = [
        r.pattern
        for r in policy.baseline or ()
        if isinstance(r, PathRule) and r.action == "ask" and "write" in r.ops
    ]
    if guarded_writes and writable:
        lines.append(
            f"Writes to {', '.join(repr(p) for p in guarded_writes)} ask the "
            "user first: they change how tools behave."
        )
    # Baseline only: it merges rather than orders, so what it says is what
    # holds. The user's own path rules are theirs to describe.
    asked_reads = [
        r.pattern
        for r in policy.baseline or ()
        if isinstance(r, PathRule) and r.action == "ask" and "read" in r.ops
    ]
    if asked_reads:
        lines.append(
            f"Files matching {', '.join(repr(p) for p in asked_reads)} ask the "
            "user before being read, and bulk listing and search skip them."
        )
    return lines


def _describe_outside_access(read: Decision, write: Decision) -> str:
    """One honest sentence about access beyond the workspace root."""
    if read == "deny" and write == "deny":
        return (
            "Access outside the workspace root is not permitted; work within "
            "the workspace."
        )
    phrases = {
        "allow": "is allowed",
        "ask": "requires user approval",
        "deny": "is not permitted",
    }
    if read == write:
        joint = phrases[read].replace("is ", "are ").replace("requires", "require")
        return f"Outside the workspace root, reading and writing {joint}."
    return (
        f"Outside the workspace root, reading {phrases[read]} and writing "
        f"{phrases[write]}."
    )


class Workspace:
    """Factory facade for workspace backends.

    Not instantiated directly — use a backend factory such as
    :meth:`local`. Each factory returns a config object implementing
    :class:`~lovia.workspace.protocol.WorkspaceLike`, a plugin: list it
    first in ``Agent.plugins``.
    """

    def __init__(self) -> None:  # pragma: no cover - guard against misuse
        raise UserError(
            "Workspace is a factory, not a backend.",
            hint="Use Workspace.local(...) (or another backend factory).",
        )

    @classmethod
    def local(
        cls,
        root: str = ".",
        *,
        mode: WorkspaceMode = "coding",
        policy: WorkspacePolicy | None = None,
        readable: tuple[str, ...] = (),
        writable: tuple[str, ...] = (),
        denied_paths: tuple[str, ...] = (),
        path_rules: tuple[PathRule, ...] = (),
        command_rules: tuple[CommandRule, ...] = (),
        baseline: tuple[PathRule | CommandRule, ...] | None = None,
        shell_default: Decision | None = None,
        env: Mapping[str, str] | None = None,
        shell_timeout: float | None = 300.0,
        inherit_env: bool = False,
        limits: WorkspaceLimits | None = None,
        executor: ShellExecutor | None = None,
    ) -> LocalWorkspace:
        """Create a local-filesystem workspace rooted at ``root``.

        ``mode`` selects a policy preset, optionally refined with:

        * ``readable=`` / ``writable=`` — grant access to paths *outside* the
          root (absolute or ``~`` patterns; ``writable`` implies readable),
          e.g. ``readable=("~/docs",)`` for a reference folder.
        * ``denied_paths=`` — patterns no tool may touch (``"secrets/**"``, ...).
        * ``path_rules=`` — full ACL control when the shorthands don't fit;
          yours come before the preset's.
        * ``command_rules=`` — shell prefix rules (allow/ask/deny), before the
          preset's bundles (see :mod:`lovia.workspace.rules`).
        * ``shell_default=`` — what a command no rule names gets: ``coding``
          asks, ``trusted`` allows; ``"allow"`` on ``coding`` is the
          "only the dangerous is stopped" posture.
        * ``baseline=`` — the rules in force whatever else is configured
          (dangerous commands denied, credential stores denied, writes to
          ``.git``-like configuration and reads of ``.env`` files asked).
          They only ever tighten; compose your own from the bundles to drop
          a group (``DANGEROUS_COMMANDS + CREDENTIAL_PATHS + PROTECTED_CONFIG``
          lets the agent read ``.env``), ``()`` turns them off.

        Pass an explicit ``policy`` to take full control instead of using a
        preset (mutually exclusive with the rule shorthands above).

        ``inherit_env`` controls the shell environment. By default (``False``)
        only a minimal, non-secret allowlist is passed to commands so
        credentials in the host environment (API keys, tokens) don't leak; pass
        ``inherit_env=True`` to hand the full host env to commands — opt-in for
        every mode, ``trusted`` included. Add specific variables with ``env=``
        regardless.

        .. warning::
           ``inherit_env=True`` exposes **every** host environment variable —
           including ``OPENAI_API_KEY``, cloud credentials, and tokens — to any
           command the model runs. Prefer the default and pass only what a
           command needs via ``env={...}``; reserve ``inherit_env=True`` for
           trusted code in a sandboxed/throwaway environment.

        ``executor`` plugs in an OS-sandboxing command runner (see
        :class:`~lovia.workspace.protocol.ShellExecutor`); ``limits`` tunes
        the tool size/count caps. Omit both for sensible defaults.
        """
        return LocalWorkspace(
            root=str(root),
            policy=_resolve_policy(
                mode,
                policy,
                readable=readable,
                writable=writable,
                denied_paths=denied_paths,
                path_rules=path_rules,
                command_rules=command_rules,
                baseline=baseline,
                shell_default=shell_default,
            ),
            env=dict(env) if env is not None else None,
            shell_timeout=shell_timeout,
            limits=limits if limits is not None else WorkspaceLimits(),
            inherit_env=inherit_env,
            executor=executor,
        )

    @classmethod
    def remote(
        cls,
        host: "RemoteHost",
        root: str,
        *,
        mode: WorkspaceMode = "coding",
        policy: WorkspacePolicy | None = None,
        readable: tuple[str, ...] = (),
        writable: tuple[str, ...] = (),
        denied_paths: tuple[str, ...] = (),
        path_rules: tuple[PathRule, ...] = (),
        command_rules: tuple[CommandRule, ...] = (),
        baseline: tuple[PathRule | CommandRule, ...] | None = None,
        shell_default: Decision | None = None,
        env: Mapping[str, str] | None = None,
        shell_timeout: float | None = 300.0,
        inherit_env: bool = False,
        limits: WorkspaceLimits | None = None,
    ) -> "RemoteWorkspace":
        """Create a workspace rooted at ``root`` on ``host`` — a running
        container or an SSH machine (see
        :class:`~lovia.workspace.remote.RemoteHost`)::

            box = RemoteHost.ssh("box")
            agent = Agent(..., plugins=[Workspace.remote(box, "/srv/project")])

        The policy arguments are :meth:`local`'s and mean the same; the
        policy is enforced on the host, where the files are, so its patterns
        (``~``, absolute paths) are the host's. ``root`` must exist there.
        ``env`` and ``inherit_env`` concern the far side's environment.

        Two things a remote policy cannot carry, both Python callables: a
        ``command_decider`` (use ``command_rules``) and a shell ``executor``.

        The host needs ``python3`` >= 3.10 and nothing else. A lost
        connection fails what was in flight with
        :class:`~lovia.workspace.WorkspaceDisconnectedError` and ends the
        session's background processes; the next run reconnects.
        """
        from .remote import RemoteWorkspace

        return RemoteWorkspace(
            host=host,
            root=str(root),
            policy=_resolve_policy(
                mode,
                policy,
                readable=readable,
                writable=writable,
                denied_paths=denied_paths,
                path_rules=path_rules,
                command_rules=command_rules,
                baseline=baseline,
                shell_default=shell_default,
            ),
            env=dict(env) if env is not None else None,
            shell_timeout=shell_timeout,
            limits=limits if limits is not None else WorkspaceLimits(),
            inherit_env=inherit_env,
        )


def _resolve_policy(
    mode: WorkspaceMode,
    policy: WorkspacePolicy | None,
    *,
    readable: tuple[str, ...],
    writable: tuple[str, ...],
    denied_paths: tuple[str, ...],
    path_rules: tuple[PathRule, ...],
    command_rules: tuple[CommandRule, ...],
    baseline: tuple[PathRule | CommandRule, ...] | None,
    shell_default: Decision | None,
) -> WorkspacePolicy:
    """The policy a workspace factory was asked for: an explicit one, or the
    ``mode`` preset refined by the rule shorthands (never both)."""
    rules = _combine_rules(path_rules, readable=readable, writable=writable)
    if policy is not None:
        if (
            denied_paths
            or command_rules
            or rules
            or baseline is not None
            or shell_default is not None
        ):
            raise UserError(
                "Pass either policy= or rule shorthands "
                "(readable/writable/denied_paths/path_rules/command_rules/"
                "baseline/shell_default), not both.",
                hint="Put the rules inside your WorkspacePolicy.",
            )
        return policy
    if mode == "readonly":
        if command_rules or shell_default is not None:
            raise UserError(
                "mode='readonly' has no shell; command_rules and "
                "shell_default are unused."
            )
        return WorkspacePolicy.readonly(
            denied_paths=denied_paths, path_rules=rules, baseline=baseline
        )
    if mode == "coding":
        return WorkspacePolicy.coding(
            denied_paths=denied_paths,
            path_rules=rules,
            command_rules=command_rules,
            baseline=baseline,
            shell_default=shell_default or "ask",
        )
    if mode == "trusted":
        return WorkspacePolicy.trusted(
            denied_paths=denied_paths,
            path_rules=rules,
            command_rules=command_rules,
            baseline=baseline,
            shell_default=shell_default or "allow",
        )
    raise UserError(f"Unknown workspace mode: {mode!r}")


def _combine_rules(
    path_rules: tuple[PathRule, ...],
    *,
    readable: tuple[str, ...],
    writable: tuple[str, ...],
) -> tuple[PathRule, ...]:
    """Expand the readable/writable shorthands into ACL rules.

    Explicit ``path_rules`` come first so they can override the shorthands;
    ``denied_paths`` always wins regardless (checked before any rule).
    """
    grants = [PathRule(pat, "allow") for pat in writable]
    grants += [PathRule(pat, "allow", ops=frozenset({"read"})) for pat in readable]
    return tuple(path_rules) + tuple(grants)


@dataclass(frozen=True)
class WorkspaceSessionBinding:
    """A caller-owned live session, as a workspace for ``Agent.plugins``.

    Built by :meth:`LocalWorkspace.bind` / :meth:`LocalWorkspace.session`,
    or directly — ``WorkspaceSessionBinding(config, session)`` — around any
    other backend's config and a session it opened. Delegates
    tools/instructions/injectors to the underlying config and hands the held
    session to every run without ever closing it.
    """

    name: ClassVar[str] = _NAME

    workspace: WorkspaceLike
    _session: WorkspaceSession
    close_after_run: bool = False

    async def setup(self, ctx: "RunContext[Any]") -> PluginInstance:
        return await setup_workspace(self, ctx)

    async def open(self) -> WorkspaceSession:
        return self._session

    def tools(self) -> list["Tool"]:
        return self.workspace.tools()

    def instructions(self) -> str:
        return self.workspace.instructions()

    def view_injectors(self) -> list["ViewInjector"]:
        return self.workspace.view_injectors()
