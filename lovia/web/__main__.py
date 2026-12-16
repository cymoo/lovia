"""``lovia web`` (or ``python -m lovia.web``) — launch the lovia chat UI.

Serves :func:`~lovia.web.default_app` — a ready-made agent (model, skills,
long-term memory, a todo checklist, scheduled runs, built-in tools and a
workspace) with the bundled web UI: this module is its command line.
``--app module:attribute`` serves your own ``Agent`` — or a whole app from
:func:`~lovia.web.create_app`, as built — instead.

The model connection is not a flag: it lives in ``config.json`` (see
:mod:`lovia.web.config`) and is managed in one place — the web UI's
Settings. An unconfigured launch serves the setup screen; ``--check`` is
the read-only diagnosis. The user-facing contract is the ``--help`` text:
:data:`DESCRIPTION`, :data:`EPILOG` and the option groups in
:func:`build_parser`.
"""

from __future__ import annotations

import argparse
import errno
import json
import logging
import os
import shutil
import signal
import subprocess
import sys
from collections.abc import Callable, Mapping
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn, cast

from .. import __version__
from .._fdlimit import raise_soft_limit
from ..agent import Agent
from ..exceptions import UserError
from ..http_config import DEFAULT_TIMEOUT
from ..log_config import enable_logging, supports_color
from ..workspace import workspace_of
from . import config as webconfig
from . import update
from .app import (
    DEFAULT_PORT,
    _admit,
    _display_host,
    _greet,
    _Serving,
    create_app,
)
from fastapi import FastAPI  # after .app: its import names a missing [web] extra

from .api import RouterDeps
from .auth import generate_token, is_loopback
from .builder import Deployment
from .default import SUSPEND_AFTER, default_app
from .pairing import Pairing

if TYPE_CHECKING:
    import uvicorn

    from .extensions import Extensions

log = logging.getLogger("lovia.web.cli")

LOG_LEVELS: tuple[str, ...] = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")

DESCRIPTION = """\
Launch the lovia chat UI in your browser.

Serves a ready-made assistant — skills, long-term memory, todos, web search,
scheduled runs, and a workspace rooted at DIR (default: the current
directory). Its models, custom instructions, permissions and switches are
set in the browser (Settings) and saved to config.json in lovia's home,
applying from the next run without a restart.
"""

EPILOG = """\
examples:
  lovia web                                # first run: configure in the browser
  lovia web ~/notes --port 9000
  lovia web ~/notes --readonly             # let it read, never write
  lovia web --home ~/lovia-test            # a separate config, history, memory
  lovia web --app myagents:assistant       # serve your own agent
  lovia web --app myserver:app             # ... or your own create_app() app
  lovia web --app myserver:app --reload    # ... restarted on code changes
  lovia web --dev-extension ./notes --reload   # an extension, from its source
  lovia web init myapp                     # start a project: app.py, test_app.py, ui/
  lovia web init-ui ui                     # scaffold a UI directory for ChatUI(assets=)
  lovia web contract                       # the page's and extensions' public names, as JSON
  lovia web init-extension notes           # start an extension project in notes/

configuration:
  Models, web search, global skill directories, MCP servers and the
  assistant's settings (custom instructions, the permission mode a new chat
  starts in, auto-allowed commands, switches) live in config.json in lovia's
  home (~/.lovia, or --home DIR), beside the chat history and memory. Managed
  in the web UI's Settings; inspect with --check. The turn and retry limits
  are set in the file alone (assistant.max_turns, assistant.max_retries). A
  project's own AGENTS.md and .agents/skills load in every chat working
  there. The flags above are the server's own, plus the workspace locks a
  deployment needs — the same on every --host.
"""


class _HelpFormatter(argparse.RawDescriptionHelpFormatter):
    """Verbatim description/epilog, aligned option column, capped line width."""

    def __init__(self, prog: str) -> None:
        width = min(shutil.get_terminal_size().columns - 2, 96)
        super().__init__(prog, max_help_position=28, width=max(width, 50))


class _Parser(argparse.ArgumentParser):
    """Argparse that points at ``--help`` — the usage line lists no options."""

    def error(self, message: str) -> NoReturn:
        self.exit(
            2,
            f"{self.format_usage()}{self.prog}: error: {message}\n"
            f"try '{self.prog} --help' for the option list\n",
        )


class CliError(UserError):
    """A user-facing CLI misconfiguration; rendered without a traceback."""


def _first(*values: str | None) -> str | None:
    """Return the first non-empty value (the precedence helper)."""
    for value in values:
        if value:
            return value
    return None


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise CliError(f"invalid integer for {name}: {raw!r}") from exc


def build_parser(prog: str | None = None) -> argparse.ArgumentParser:
    prog = prog or "python -m lovia.web"
    p = _Parser(
        prog=prog,
        usage=f"{prog} [options]",
        description=DESCRIPTION,
        epilog=EPILOG,
        formatter_class=_HelpFormatter,
    )
    p.add_argument("--version", action="version", version=f"lovia {__version__}")

    model = p.add_argument_group(
        "model", "the connection lives in config.json, managed in the web UI"
    )
    model.add_argument(
        "--check",
        action="store_true",
        help="print the configured connection, probe the endpoint, and exit "
        "(0 reachable, 2 not)",
    )

    p.add_argument(
        "dir",
        nargs="?",
        metavar="DIR",
        help="the directory new chats work in; the browser can open others "
        "(env LOVIA_WORKSPACE, default: the current directory — or "
        "~/.lovia/workspace when that is your home or the root directory)",
    )
    agent = p.add_argument_group(
        "agent", "the default agent; --app serves your own instead, ignoring the rest"
    )
    agent.add_argument(
        "--app",
        metavar="MODULE:ATTR",
        help="serve your own Agent, mapping, or create_app() app (or a factory "
        "of one) instead (env LOVIA_APP)",
    )
    agent.add_argument(
        "--workspace", metavar="DIR", help=argparse.SUPPRESS
    )  # the positional DIR's older spelling
    ws = agent.add_mutually_exclusive_group()
    ws.add_argument(
        "--readonly",
        action="store_true",
        help="lock every run read-only — no writes, no shell; Settings can't change it",
    )
    ws.add_argument(
        "--no-workspace", action="store_true", help="no filesystem/shell workspace"
    )
    agent.add_argument(
        "--lock-workspace",
        action="store_true",
        help="keep every chat in the launch directory: the browser can't open "
        "another, here or on another machine",
    )
    agent.add_argument(
        "--home",
        metavar="DIR",
        help="lovia's home: config.json, the chat history, memory and the "
        "general workspace (default ~/.lovia); one per setup kept apart",
    )
    agent.add_argument(
        "--no-extensions",
        action="store_true",
        help="load no installed extension, and offer none to install "
        "(beta: <home>/extensions)",
    )
    agent.add_argument(
        "--dev-extension",
        metavar="DIR",
        help="run the extension of the project DIR from its source, and no "
        "installed one: the home's config and models, chats of its own "
        "(<home>/dev-extensions/); with --reload, restarted on its changes",
    )

    server = p.add_argument_group("server")
    server.add_argument(
        "--host", help="bind address (env LOVIA_HOST, default 127.0.0.1)"
    )
    server.add_argument(
        "--port",
        type=int,
        help=f"port to listen on (env LOVIA_PORT, default {DEFAULT_PORT})",
    )
    server.add_argument(
        "--root-path",
        metavar="PATH",
        help="path prefix a reverse proxy serves the app under (and strips), "
        "e.g. /lovia (env LOVIA_ROOT_PATH)",
    )
    server.add_argument(
        "--token",
        metavar="TOKEN",
        help="API auth token, for scripts: without one, browsers on loopback "
        "pair (the first start opens a pairing link in your browser), and "
        "elsewhere one is generated and printed (env LOVIA_WEB_TOKEN — "
        "preferred: flags are visible in the process list)",
    )
    server.add_argument(
        "--no-open",
        action="store_true",
        help="don't open your browser to pair it at the first start: print "
        "the one-time link instead (env LOVIA_WEB_NO_OPEN=1)",
    )
    server.add_argument(
        "--allowed-host",
        action="append",
        default=[],
        metavar="NAME",
        help="a name or address a reverse proxy forwards under (repeatable); "
        "without a token the API otherwise answers this machine's own "
        "address only. Not authentication: the proxy signs people in",
    )
    server.add_argument(
        "--reload",
        action="store_true",
        help="with --app or --dev-extension: restart on code changes, for "
        "development (a restart cuts a streaming answer)",
    )
    server.add_argument(
        "--reload-dir",
        action="append",
        default=[],
        metavar="DIR",
        help="a directory --reload watches (repeatable; default: the current "
        "one, or the --dev-extension project)",
    )
    server.add_argument("--title", help="page title (env LOVIA_TITLE, default lovia)")
    server.add_argument(
        "--db",
        metavar="FILE",
        help="SQLite file for chat history (env LOVIA_DB, default <home>/lovia.db)",
    )

    advanced = p.add_argument_group("advanced")
    advanced.add_argument(
        "--provider-timeout",
        type=float,
        metavar="SECS",
        help="per-request model provider timeout "
        f"(env LOVIA_PROVIDER_TIMEOUT, default {DEFAULT_TIMEOUT:g})",
    )
    advanced.add_argument(
        "--log-level",
        metavar="LEVEL",
        help="debug, info, warning, error (env LOVIA_LOG_LEVEL, default warning)",
    )
    return p


def load_app_target(
    target: str,
) -> Agent[Any] | Mapping[str, Agent[Any]] | FastAPI:
    """Import ``module:attribute`` and return the Agent, mapping, or app it names.

    An app (from :func:`~lovia.web.create_app`, or any FastAPI app) is served
    as built. Any other callable is a factory, called with no arguments.
    """
    if ":" not in target:
        raise CliError(
            f"--app must be MODULE:ATTRIBUTE, got {target!r}",
            hint="e.g. --app myagents:assistant",
        )
    module_name, _, attr = target.partition(":")
    cwd = os.getcwd()
    if cwd not in sys.path:
        sys.path.insert(0, cwd)
    try:
        module = import_module(module_name)
    except ImportError as exc:
        raise CliError(f"could not import module {module_name!r}: {exc}") from exc
    try:
        obj = getattr(module, attr)
    except AttributeError as exc:
        raise CliError(f"module {module_name!r} has no attribute {attr!r}") from exc
    # An app is itself callable (ASGI) — it must not be mistaken for a factory.
    if callable(obj) and not isinstance(obj, (Agent, Mapping, FastAPI)):
        obj = obj()
    if not isinstance(obj, (Agent, Mapping, FastAPI)):
        raise CliError(
            f"--app target {target!r} is not an Agent, a mapping of agents, or "
            f"an app (got {type(obj).__name__})"
        )
    return cast("Agent[Any] | Mapping[str, Agent[Any]] | FastAPI", obj)


def _workspace_arg(args: argparse.Namespace) -> str | None:
    """The workspace root from ``DIR`` (or ``--workspace``), else the env."""
    if args.dir and args.workspace and args.dir != args.workspace:
        raise CliError(
            f"two workspace roots given: {args.dir!r} and --workspace "
            f"{args.workspace!r}",
            hint="pass DIR alone",
        )
    return _first(args.dir, args.workspace, os.getenv("LOVIA_WORKSPACE"))


def _warn_ignored_agent_flags(args: argparse.Namespace) -> None:
    flags = [
        ("DIR", args.dir is not None or args.workspace is not None),
        ("--readonly", args.readonly),
        ("--no-workspace", args.no_workspace),
        ("--lock-workspace", args.lock_workspace),
        ("--home", args.home is not None),
        ("--no-extensions", args.no_extensions),
    ]
    ignored = [name for name, given in flags if given]
    if ignored:
        log.warning("--app set; ignoring default-agent options: %s", ", ".join(ignored))


def _launch_dir(args: argparse.Namespace, general: Path) -> str:
    """The effective launch directory: ``DIR`` as given (the home directory
    too — that is the person's explicit choice), else the current one —
    unless that is the home or root directory, where the ``general``
    workspace stands in (created now: it is in use) so files never land
    loose there."""
    given = _workspace_arg(args)
    if given:
        return given
    cwd = Path.cwd().resolve()
    if cwd in (Path.home().resolve(), Path(cwd.anchor)):
        general.mkdir(parents=True, exist_ok=True)
        return str(general)
    return "."


def _home(args: argparse.Namespace) -> Path:
    """lovia's home, from ``--home`` (default ``~/.lovia``), expanded.

    Without ``--home``, a ``./.lovia/config.json`` or ``./.lovia/lovia.db``
    here is what older versions used; neither is read now, and silently
    ignoring them would leave the server on another configuration or an
    empty chat list, so say how to keep them.
    """
    if args.home:
        # Absolute, so the banner, the db path and memory name one place
        # whatever the working directory (and no "run/../home" in them).
        home = Path(os.path.abspath(Path(args.home).expanduser()))
        if home.exists() and not home.is_dir():
            raise CliError(f"--home is not a directory: {home}")
        return home
    home = webconfig.DEFAULT_HOME.expanduser()
    legacy = Path(".lovia")
    if legacy.is_dir() and legacy.resolve() != home.resolve():
        names = ["config.json"]
        if not _first(args.db, os.getenv("LOVIA_DB")):  # else that names the history
            names.append("lovia.db")
        unread = [f"./.lovia/{n}" for n in names if (legacy / n).is_file()]
        if unread:
            shown = webconfig.display_path(home)
            moving = (
                f" (or move ./.lovia/lovia.db and ./.lovia/memory/ into {shown} "
                "to keep its chats there)"
                if "./.lovia/lovia.db" in unread
                else ""
            )
            log.warning(
                "%s %s not read: lovia keeps its configuration, chat history "
                "and memory in %s — start with --home ./.lovia to use that "
                "directory instead%s",
                " and ".join(unread),
                "is" if len(unread) == 1 else "are",
                shown,
                moving,
            )
    return home


def _warn_ignored_app_flags(args: argparse.Namespace) -> None:
    """An ``--app`` that is already an app was configured by create_app()."""
    flags = [
        ("--token", args.token is not None),
        ("--title", args.title is not None),
        ("--db", args.db is not None),
    ]
    ignored = [name for name, given in flags if given]
    if ignored:
        log.warning(
            "--app is a built app; ignoring options it was built without: %s "
            "(pass them to create_app instead)",
            ", ".join(ignored),
        )


def _add_health_alias(app: FastAPI) -> None:
    """Answer ``/health`` too, the path many probes and monitors try first.

    Only on the apps the CLI builds: an app built in code may serve its own
    ``/health``, which a route added by ``create_app`` would shadow.
    """

    async def health() -> dict[str, str]:
        return {"status": "ok"}

    app.add_api_route("/health", health, name="health", include_in_schema=False)


def _warn_if_exposed(host: str, workspace: object) -> None:
    """Warn when a write/shell-capable workspace is reachable off-host.

    Non-loopback binds are always token-guarded (one is generated when none
    is given), but a leaked or shared token then grants file edits and
    shell — worth a heads-up whenever such a workspace leaves loopback.
    """
    policy = getattr(workspace, "policy", None)
    if policy is None or is_loopback(host):
        return
    write_capable = (
        getattr(policy, "write", "deny") != "deny"
        or getattr(policy, "write_outside", "deny") != "deny"
    )
    if getattr(policy, "allow_shell", False) or write_capable:
        log.warning(
            "binding to non-loopback host %r with a write/shell-capable workspace: "
            "anyone holding the API token can make the agent edit files or run "
            "shell commands. Use --readonly, --no-workspace, or bind to 127.0.0.1.",
            host,
        )


def _warn_if_remote_capable(host: str, deployment: Deployment) -> None:
    """The default agent's version of :func:`_warn_if_exposed`: judged by the
    widest mode the deployment allows, since Settings may switch to it."""
    if is_loopback(host) or "coding" not in deployment.modes():
        return
    log.warning(
        "binding to non-loopback host %r with a write/shell-capable workspace: "
        "anyone holding the API token can make the agent edit files or run "
        "shell commands, here or on hosts this machine can reach. Narrow it "
        "with --readonly, --lock-workspace or --no-workspace.",
        host,
    )


def _setup(args: argparse.Namespace) -> str:
    """Logging, the fd limit and the provider timeout; returns the log level."""
    # warning by default: run logs and uvicorn's access log come with info.
    level = (_first(args.log_level, os.getenv("LOVIA_LOG_LEVEL")) or "warning").upper()
    if level not in LOG_LEVELS:
        raise CliError(
            f"invalid log level: {level!r}",
            hint=f"choose one of: {', '.join(lv.lower() for lv in LOG_LEVELS)}",
        )
    # %(run_source)s tags every line emitted inside a run's task context
    # with what started it and who is running — [user/lovia],
    # [subagent:<session>/<agent>] — so parallel background
    # work stays legible.
    enable_logging(
        level,
        format="%(asctime)s %(levelname)-7s %(name)s: %(run_source)s%(message)s",
    )
    from .supervisor import run_source_log_filter

    for handler in logging.getLogger("lovia").handlers:
        handler.addFilter(run_source_log_filter())

    # Before anything opens a socket: agents running in parallel outrun a
    # default soft limit (256 on macOS) in a single burst of tool calls.
    raise_soft_limit()

    if args.provider_timeout is not None:
        if args.provider_timeout <= 0:
            raise CliError(
                f"--provider-timeout must be > 0, got {args.provider_timeout}"
            )
        # The providers read these when constructing their HTTP client.
        os.environ["LOVIA_PROVIDER_TIMEOUT"] = str(args.provider_timeout)
    return level


def _address(args: argparse.Namespace) -> tuple[str, int, str]:
    """``(host, port, root_path)`` from the flags, else the environment."""
    host = _first(args.host, os.getenv("LOVIA_HOST")) or "127.0.0.1"
    port = args.port if args.port is not None else _env_int("LOVIA_PORT", DEFAULT_PORT)
    root = (_first(args.root_path, os.getenv("LOVIA_ROOT_PATH")) or "").strip("/")
    return host, port, f"/{root}" if root else ""


def _build_custom(
    args: argparse.Namespace,
    app_target: str,
    *,
    host: str,
    token: str | None,
    announce: bool,
) -> FastAPI:
    """The app ``--app`` serves; ``announce`` warns about it."""
    if announce:
        _warn_ignored_agent_flags(args)
    loaded_target = load_app_target(app_target)
    if isinstance(loaded_target, FastAPI):
        # Already an app: served as built, no create_app here.
        if announce:
            _warn_ignored_app_flags(args)
        built_app = loaded_target
        deps = getattr(built_app.state, "deps", None)
        custom_agents = (
            list(deps.agents.values()) if isinstance(deps, RouterDeps) else []
        )
    else:
        custom_agents = (
            list(loaded_target.values())
            if isinstance(loaded_target, Mapping)
            else [loaded_target]
        )
        # A custom agent served with the CLI's own posture; anything
        # else is create_app()'s job in its own code.
        built_app = create_app(
            loaded_target,
            title=_first(args.title, os.getenv("LOVIA_TITLE")) or "lovia",
            db_path=_first(args.db, os.getenv("LOVIA_DB")),
            token=token,
            followups=True,
            suspend_after=SUSPEND_AFTER,
        )
        _add_health_alias(built_app)
    if announce:
        for custom_agent in custom_agents:
            _warn_if_exposed(host, workspace_of(custom_agent))
    return built_app


def _build_default(
    args: argparse.Namespace,
    home: Path,
    *,
    host: str,
    port: int,
    root_path: str,
    token: str | None,
    restart: _Restart | None = None,
    notes: list[str] | None = None,
) -> FastAPI:
    """The default agent's app, with the installed extensions, the
    ``--dev-extension`` project or none; ``notes`` gets what the banner says
    about it. ``restart`` is "Restart now"'s, where installed ones load."""
    from .extensions import Extensions, api_base_url

    notes = [] if notes is None else notes
    db_path: str | Path | None = _first(args.db, os.getenv("LOVIA_DB"))
    general = Deployment(home=home).general_workspace()
    # Loopback without a token: any local process — the agent's shell too —
    # reaches the port, so browsers pair first.
    pairing = (
        Pairing(home, host=host, port=port, prefix=root_path)
        if not token and is_loopback(host)
        else None
    )
    api_token = token or (pairing.extension_token if pairing else None)
    extensions = None
    # Before the app: their scripts, lifespans and customize hooks are
    # default_app's arguments.
    if args.dev_extension:
        extensions = Extensions(
            home, base_url=api_base_url(host, port), token=api_token, online=False
        )
        db_path = _dev_extension(args, home, extensions, notes)
    elif not args.no_extensions:
        extensions = Extensions(
            home, base_url=api_base_url(host, port), token=api_token, restart=restart
        ).load()
    built_app = default_app(
        **(extensions.app_options() if extensions else {}),
        home=home,
        workspace=None if args.no_workspace else _launch_dir(args, general),
        readonly=args.readonly,
        lock_workspace=args.lock_workspace,
        db_path=db_path,
        title=_first(args.title, os.getenv("LOVIA_TITLE")) or "lovia",
        token=token,
    )
    _add_health_alias(built_app)
    if pairing is not None:
        pairing.mount(built_app)
    if extensions is not None:
        extensions.mount(built_app)
        if (failed := extensions.failures()) and not args.dev_extension:
            notes.append(
                f"extensions failed to load: {', '.join(failed)} — see "
                "Settings → Extensions"
            )
    if not built_app.state.deps.config_runtime.configured:
        notes.append("no model yet — connect one on the page")
    if update.enabled():
        check = update.UpdateCheck(home)
        built_app.state.deps.update = check
        found = check.cached()  # what the last check found: no wait
        if found is not None:
            notes.append(f"update available: {found.latest} — {found.command}")
    return built_app


def _dev_extension(
    args: argparse.Namespace, home: Path, extensions: Extensions, notes: list[str]
) -> Path:
    """Load the ``--dev-extension`` project into ``extensions``; the chat
    history it gets. The home's config and models are shared, its chats
    never: a server starting on a history settles the runs left in it, which
    would be another server's still running."""
    from .extensions import _DEV

    # Not LOVIA_DB, which names the history of the servers this one is not.
    # Beside the history go its attachments/ and process-logs/: in a
    # directory no extension id (lowercase, digits, '-') can name.
    db_path = (
        Path(args.db).expanduser() if args.db else home / _DEV / "_chats" / "lovia.db"
    )
    normal = [home / "lovia.db"]
    if env_db := os.getenv("LOVIA_DB"):
        normal.append(Path(env_db).expanduser())
    if db_path.resolve() in {p.resolve() for p in normal}:
        raise CliError(
            f"--dev-extension can't keep its chats in {webconfig.display_path(db_path)}",
            hint="the dev server keeps its own chats so it can't interrupt the "
            "runs of the normal server: drop --db, or name another file",
        )
    # Its ctx.data is made in the home: owner-only before any of its code runs.
    webconfig.protect_home(home)
    item = extensions.load_project(Path(args.dev_extension))
    shown = webconfig.display_path
    notes.append(
        f"extension {item.id} {item.version}, from source: {shown(Path(item.source))}"
    )
    if problem := item.problem():
        notes.append(
            f"it failed to load: {problem.splitlines()[0]} — see Settings → Extensions"
        )
    notes.append(
        f"chats in {shown(db_path)}; Settings change "
        f"{shown(webconfig.config_path(home))}, as every lovia web on this home"
    )
    if args.reload:
        notes.append(
            "--reload runs each change saved there: whoever can write to it "
            "runs code in this server"
        )
    return db_path


def _served_token(app: FastAPI) -> str | None:
    serving = getattr(app.state, "lovia_serving", None)
    return serving.token if isinstance(serving, _Serving) else None


def _print_banner(banner: str) -> None:
    """stdout, not the logger: visible at every log level. ASCII where stdout
    can't encode it (a redirect on a cp1252 Windows)."""
    try:
        print(banner, flush=True)
    except UnicodeEncodeError:
        plain = banner.replace("◆", "*").replace("—", "-")
        print(plain.encode("ascii", "replace").decode("ascii"), flush=True)


class _BindFailure(logging.Filter):
    """Holds back the error uvicorn logs when it can't bind — logged as the
    ``OSError`` itself, just before it exits — so :func:`_listen` can say it
    in its own words."""

    exc: OSError | None = None

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, OSError):
            self.exc = record.msg
            return False
        return True


class _Restart:
    """Settings → Extensions' "Restart now". Calling it stops the server the
    way Ctrl+C does; :func:`main` then starts the same command line again."""

    def __init__(self) -> None:
        self.asked = False
        self.server: uvicorn.Server | None = None

    def __call__(self) -> None:
        self.asked = True
        if self.server is not None:
            self.server.should_exit = True  # the flag uvicorn's Ctrl+C sets


def _listen(
    app: FastAPI,
    *,
    host: str,
    port: int,
    root_path: str,
    log_level: str,
    banner: str,
    restart: _Restart | None = None,
    opener: Callable[[], None] | None = None,
) -> None:
    """Serve ``app`` until stopped; the banner is printed (and ``opener``
    run) once the port is bound, so a port in use never shows a link that
    doesn't work."""
    import uvicorn

    from . import _uvicorn

    def started() -> None:
        _print_banner(banner)
        if opener is not None:
            opener()

    server = _uvicorn.Server(
        uvicorn.Config(
            app, host=host, port=port, log_level=log_level, root_path=root_path
        ),
        on_start=started,
    )
    if restart is not None:
        restart.server = server
    uvicorn_log = logging.getLogger("uvicorn.error")
    failure = _BindFailure()
    uvicorn_log.addFilter(failure)
    try:
        server.run()
    except SystemExit:
        exc = failure.exc
        if exc is None:
            raise
        if exc.errno == errno.EADDRINUSE:
            raise CliError(
                f"port {port} is in use",
                hint="pass --port, or stop the server using it",
            ) from None
        raise CliError(f"can't listen on {host}:{port}: {exc}") from None
    finally:
        uvicorn_log.removeFilter(failure)
    if not server.started:  # the app's own startup failed, and said so
        raise SystemExit(3)


# What a --reload worker rebuilds its app from: the parent's argv and the
# token it settled on (a generated one must survive every restart).
_RELOAD_ENV = "LOVIA_WEB_RELOAD"


def _serve_reloading(
    app: FastAPI,
    app_target: str | None,
    argv: list[str],
    args: argparse.Namespace,
    *,
    host: str,
    port: int,
    root_path: str,
    log_level: str,
    banner: str,
) -> None:
    """Serve ``--app`` or ``--dev-extension`` under uvicorn's reloader. It
    restarts a worker from an import string, never a built app:
    :func:`_reload_app` rebuilds this one there, which this process built
    first to check and announce it once — so an extension's factory runs
    here too, and its lifespan in the workers alone. The workers bind, so the
    banner goes out before they start."""
    import uvicorn

    from . import _uvicorn

    dirs, includes = list(args.reload_dir), []
    if args.dev_extension:
        # Its source and its pyproject.toml, which uvicorn's *.py skips.
        dirs.append(str(Path(args.dev_extension).expanduser().resolve()))
        includes.append("pyproject.toml")
    _print_banner(banner)
    os.environ[_RELOAD_ENV] = json.dumps(
        {"argv": argv, "app": app_target, "token": _served_token(app)}
    )
    _uvicorn.run(
        uvicorn.Config(
            "lovia.web.__main__:_reload_app",
            factory=True,
            reload=True,
            reload_dirs=dirs or None,
            reload_includes=includes or None,
            host=host,
            port=port,
            log_level=log_level,
            root_path=root_path,
        )
    )


def _reload_app() -> FastAPI:
    """A ``--reload`` worker's app: what :func:`main` would serve, rebuilt
    from the argv and token the parent left in the environment."""
    # Popped: the agent's shell commands inherit this process's environment.
    handoff = json.loads(os.environ.pop(_RELOAD_ENV))
    args = build_parser().parse_args(handoff["argv"])
    _setup(args)
    host, port, root_path = _address(args)
    app = (
        _build_custom(
            args, handoff["app"], host=host, token=handoff["token"], announce=False
        )
        if handoff["app"]
        else _build_default(
            args,
            _home(args),
            host=host,
            port=port,
            root_path=root_path,
            token=handoff["token"],
        )
    )
    _admit(
        app, host=host, port=port, allowed_hosts=args.allowed_host, root_path=root_path
    )
    # A worker's codes are its own, kept in memory: it prints the link, and
    # opens none (each restart would open another tab).
    link, _ = _greet(
        app, host=host, port=port, root_path=root_path, notes=[], may_open=False
    )
    if link is not None:
        _print_banner(f"pair a browser (one-time, 5 min): {link}")
    return app


# What a restarted server takes over from the one it replaces: the token that
# one generated (the pages hold it), and on Windows that a parent waits.
_RESTART_ENV = "LOVIA_WEB_RESTART"
# A Windows child's exit code for "start me again".
_AGAIN = 75
_WINDOWS = sys.platform == "win32"


def _start_again(env: dict[str, str], token: str | None, *, child: bool) -> int:
    """Run this process's own command line again, in the environment it was
    launched with. Called where :func:`main` would return 0: everything is
    closed.

    POSIX replaces the process image, so the PID, the terminal and whatever
    supervises the process stay as they were. Windows has no such exec: the
    first process stays and waits on a child, and a child asked to restart
    exits with :data:`_AGAIN` for that parent to start the next one.
    """
    argv = [sys.executable, *sys.orig_argv[1:]]
    handoff: dict[str, Any] = {"token": token}
    if not _WINDOWS:
        sys.stdout.flush()  # exec drops Python's buffers
        sys.stderr.flush()
        os.execve(sys.executable, argv, {**env, _RESTART_ENV: json.dumps(handoff)})
    if child:
        return _AGAIN
    # Ctrl+C and Ctrl+Break reach the child too, which shuts down in its own
    # time: a KeyboardInterrupt here would have subprocess.call kill it.
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, signal.SIG_IGN)
    env = {**env, _RESTART_ENV: json.dumps({**handoff, "child": True})}
    while (code := subprocess.call(argv, env=env)) == _AGAIN:
        pass
    return code


def main(argv: list[str] | None = None, *, prog: str | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["init"]:
        from .scaffold import project_main

        return project_main(argv[1:], prog=f"{prog or 'python -m lovia.web'} init")
    if argv[:1] == ["init-ui"]:
        from .scaffold import main as init_ui

        return init_ui(argv[1:], prog=f"{prog or 'python -m lovia.web'} init-ui")
    if argv[:1] == ["contract"]:
        from .scaffold import contract_main

        return contract_main(argv[1:], prog=f"{prog or 'python -m lovia.web'} contract")
    if argv[:1] == ["init-extension"]:
        from .scaffold import extension_main

        serve = prog or "python -m lovia.web"
        return extension_main(argv[1:], prog=f"{serve} init-extension", serve=serve)
    args = build_parser(prog).parse_args(argv)
    # Popped: the agent's shell commands inherit this process's environment.
    handoff = json.loads(os.environ.pop(_RESTART_ENV, "null")) or {}
    # As launched: lovia sets variables of its own while it runs (the proxy
    # switch, the provider timeout), which a restart must not take as given.
    launch_env = dict(os.environ)
    restart: _Restart | None = None
    fresh: str | None = None
    try:
        app_target = _first(args.app, os.getenv("LOVIA_APP"))
        if args.dev_extension and app_target:
            raise CliError(
                "--dev-extension serves the default assistant, and "
                + ("--app" if args.app else "LOVIA_APP")
                + " your own",
                hint="drop one of them"
                if args.app
                else "unset LOVIA_APP for this command",
            )
        if args.dev_extension and args.no_extensions:
            raise CliError(
                "--dev-extension loads an extension, and --no-extensions none",
                hint="drop one of them: --dev-extension loads no installed one",
            )
        if args.reload_dir and not args.reload:
            raise CliError("--reload-dir works with --reload", hint="add --reload")
        if args.reload and not (app_target or args.dev_extension):
            raise CliError(
                "--reload works with --app MODULE:ATTR or --dev-extension DIR",
                hint="the default agent reloads its settings without a restart; "
                "--reload restarts on code changes",
            )
        level = _setup(args)
        host, port, root_path = _address(args)
        if args.dev_extension and not is_loopback(host):
            raise CliError(
                f"--dev-extension listens on this machine alone, not on {host}",
                hint="drop --host (and LOVIA_HOST) for 127.0.0.1: the code it "
                "runs is a preview, not for others to reach",
            )
        # A wildcard bind is not a browsable address: show one that is.
        url = f"http://{_display_host(host)}:{port}"
        if root_path:
            url += f" (proxied under {root_path})"
        token = _first(args.token, os.getenv("LOVIA_WEB_TOKEN"))
        # Off loopback the API needs one: without it, one for this run.
        if not token and not is_loopback(host):
            fresh = handoff.get("token") or generate_token()
        notes: list[str] = []

        built_app: FastAPI
        if app_target:
            if args.check:
                raise CliError(
                    "--check works on the default agent's model connection; "
                    "a custom --app brings its own"
                )
            built_app = _build_custom(
                args, app_target, host=host, token=token or fresh, announce=True
            )
        else:
            home = _home(args)
            if args.check:
                # Read-only diagnosis: report, probe, exit — never serves.
                loaded = webconfig.load_active(home)
                conn = _connection(loaded.config)
                if conn.trust_env is None:
                    # Routed as it is when served: by Settings → General.
                    conn.trust_env = loaded.config.trust_env
                return webconfig.run_check(conn, version=__version__, path=loaded.path)
            if not args.no_extensions and not args.dev_extension:
                restart = _Restart()
            built_app = _build_default(
                args,
                home,
                host=host,
                port=port,
                root_path=root_path,
                token=token or fresh,
                restart=restart,
                notes=notes,
            )
            _warn_if_remote_capable(
                host, built_app.state.deps.config_runtime.deployment
            )
        link = _admit(
            built_app,
            host=host,
            port=port,
            allowed_hosts=args.allowed_host,
            root_path=root_path,
        )
        if fresh is not None and _served_token(built_app) == fresh:
            notes.append(
                "token generated for this run — set LOVIA_WEB_TOKEN to keep one"
            )
        opener = None
        if not args.reload:  # else the workers serve, and greet: _reload_app
            pairing_link, opener = _greet(
                built_app,
                host=host,
                port=port,
                root_path=root_path,
                notes=notes,
                may_open=not args.no_open,
            )
            link = pairing_link or link
        banner = webconfig.format_banner(
            link or url,
            version=__version__,
            notes=notes,
            color=supports_color(sys.stdout),
        )
        if args.reload:
            _serve_reloading(
                built_app,
                app_target,
                argv,
                args,
                host=host,
                port=port,
                root_path=root_path,
                log_level=level.lower(),
                banner=banner,
            )
        else:
            _listen(
                built_app,
                host=host,
                port=port,
                root_path=root_path,
                log_level=level.lower(),
                banner=banner,
                restart=restart,
                opener=opener,
            )
    except UserError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:  # pragma: no cover - interactive only
        return 130
    if restart is not None and restart.asked:
        return _start_again(launch_env, fresh, child=bool(handoff.get("child")))
    return 0


def _connection(config: webconfig.WebConfig) -> webconfig.Connection:
    """The connection chats run on — what ``--check`` probes."""
    profile = config.default_profile()
    if profile is None:
        return webconfig.Connection()
    return webconfig.Connection.from_profile(profile)


if __name__ == "__main__":
    raise SystemExit(main())
