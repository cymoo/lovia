"""Installable extensions for ``lovia web``.

An extension is a Python package that names itself in the
``lovia.web.extensions`` entry point group; the entry point is a function
taking an :class:`ExtensionContext` and returning an :class:`Extension`.
Each of its fields is a seam the app already has: ``static`` + ``scripts``
/ ``styles`` are ``ChatUI(scripts=, styles=)``, ``router`` is
``app.include_router``, ``lifespan``
and ``customize`` are ``default_app``'s, and ``skills`` are skill directories
after Settings' own.

One lives in ``<home>/extensions/<id>/`` — ``site-<n>/`` (``pip install
--target``: the package and its dependencies), ``data/`` (its own, kept
across updates) and ``extension.json`` (where it came from, and which
``site-<n>/`` is current). The directory is the registry. Installing,
updating and removing change the disk only: the running process keeps what
it loaded until it restarts.

The lovia an extension runs on is declared in its ``host`` extra (``host =
["lovia[web]>=X.Y.Z"]``), which no install asks for: an install checks what
it staged before anything is replaced (a source build has run by then), each
start and loading from source check it before import, and an install that
brings a lovia of its own is refused.

One can also be loaded from its project's source, uninstalled
(:meth:`Extensions.load_project`, which ``lovia.web.testing`` serves): the
same factory call, checks and mounting, its data in
``<home>/dev-extensions/<id>/``.

Design: ``docs/design/web-installable-extensions.md``.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import logging
import os
import re
import shutil
import sys
import tempfile
import time
from collections.abc import AsyncIterator, Callable, Coroutine, Iterable, Sequence
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from dataclasses import dataclass, field
from importlib.metadata import Distribution, EntryPoint, distributions
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import httpx

try:
    from fastapi import APIRouter, Depends, FastAPI
    from fastapi.staticfiles import StaticFiles
    from packaging.requirements import InvalidRequirement, Requirement
    from packaging.utils import canonicalize_name
    from packaging.version import Version
    from pydantic import BaseModel, Field, field_validator
except ImportError as exc:  # pragma: no cover - depends on optional env
    from ._deps import raise_missing_web_extra

    raise_missing_web_extra(exc)

from .. import __version__ as _lovia_version
from ..agent import Agent
from ..exceptions import UserError
from ..providers import Provider, provider_from_string
from ..workspace.local import _kill_process_group, _reap
from ._events import follow
from .api.routing import GuardedRoute, guard_first
from .app import Lifespan
from .builder import Customize, check_customized, own_lists
from .config.skills import BUILTIN_SKILLS, ExtensionSkills
from .errors import WebError, workspace_locked
from .ui import ChatUI

if TYPE_CHECKING:
    from .api.deps import RouterDeps

log = logging.getLogger("lovia.web.extensions")

GROUP = "lovia.web.extensions"
#: An extension's id: its entry point's name, and its directory's.
_ID = re.compile(r"[a-z0-9][a-z0-9-]*")
#: A package's name on PyPI (PEP 508), the other source a catalog may give.
_PACKAGE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?")
_META = "extension.json"
# A process imports an extension's code from its directory, maybe lazily,
# and on Windows holds a loaded native module's file for as long as it lives
# (the process waiting on a restarted one too). So no installed file is ever
# changed or replaced: each install and update is a ``site-<n>/`` of its own,
# and ``extension.json`` names the current one. A removed extension is
# marked. A start deletes what is marked or no longer named, as far as it
# can; a later one goes on.
_REMOVED = ".removed"
#: Marks one turned off: installed, updated and removed like any other, but
#: not loaded. Beside ``extension.json``, which an update replaces.
_DISABLED = ".disabled"
#: What each ``site-<n>/`` is named from.
_SITE = "site"
#: Beside ``extensions/`` in a home: the data of each loaded from source.
_DEV = "dev-extensions"
#: An entry point's value: ``package.module:function``.
_ENTRY = re.compile(r"\w+(?:\.\w+)*\s*:\s*\w+(?:\.\w+)*")
_TIMEOUT = 600.0
_GITHUB = re.compile(
    r"https://github\.com/(?P<repo>[\w.-]+/[\w.-]+?)(?:\.git)?"
    r"(?:/?@(?P<ref>[\w./-]+)|/tree/(?P<tree>[\w.-]+)(?:/(?P<sub>[\w./-]+?))?)?/?"
)
_ARCHIVES = (".zip", ".whl", ".tar.gz", ".tgz", ".tar.bz2", ".tar.xz", ".tar")

Status = Literal["running", "error", "pending", "removed", "disabled"]


@dataclass(frozen=True)
class Extension:
    """What an extension adds to ``lovia web``; every field is optional."""

    static: Path | None = None
    """A directory served, without authentication, at ``/ext/<id>/static/``."""
    scripts: Sequence[str] = ()
    """ES modules in ``static`` the page imports before it starts."""
    styles: Sequence[str] = ()
    """Stylesheets in ``static`` the page's head links, after lovia's own
    and in extension-id order."""
    router: APIRouter | None = None
    """Mounted at ``/ext/<id>/``, behind the guard lovia's own API has."""
    lifespan: Lifespan | None = None
    """``FastAPI(lifespan=)``'s shape: entered before the first run, left
    after the last one ended."""
    customize: Customize | None = None
    """``default_app(customize=)``'s: the assistant in, the one to serve out.
    Runs at start and after every save in Settings."""
    skills: Path | str | Sequence[Path | str] | None = None
    """Skill directories in the package (a relative one is taken from the
    package's directory), each holding ``<name>/SKILL.md`` subdirectories:
    the assistant's, after the project's and Settings' own."""
    needs_setup: Callable[[], bool] | None = None
    """Whether it can do nothing until the user sets it up on its page:
    Settings → Extensions then says so. Asked each time that list is read, on
    the event loop: a plain function that answers from memory, ``True`` or
    ``False``."""


@dataclass(frozen=True)
class ExtensionContext:
    """What lovia hands an extension's entry point."""

    data: Path
    """The extension's own directory; updates keep it, removing deletes it."""
    api: httpx.AsyncClient
    """This server's HTTP API over loopback, already authenticated. Streams
    (``/api/chat/stream``, ``/api/events``) read as they arrive. Closed when
    the server stops."""
    _deps: Callable[[], RouterDeps | None] = field(
        default=lambda: None, repr=False, compare=False
    )

    def events(
        self, *, retry: float = 2.0
    ) -> AsyncIterator[tuple[str, dict[str, Any]]]:
        """This server's lifecycle events (``GET /api/events``), followed for
        as long as it runs: ``async for name, data in ctx.events(): ...``.

        Nothing is replayed, so each (re)connection first yields
        ``("open", {})``: the moment to read what is (``/api/runs``,
        ``/api/sessions?ids=``) before trusting the events. ``("close", {})``
        comes when that stream ends. Both are this iterator's own;
        lovia's events are facts like ``run_started`` and ``session_rewound``,
        each ``data`` a dict. A dropped stream, a refused connection or an
        error status is tried again ``retry`` seconds later, never raised. It
        ends when the server stops (``api`` is closed).
        """
        return follow(self.api, retry)

    def model(self, role: Literal["chat", "aux"] = "aux") -> Provider:
        """A model this server is configured with, for the extension's own
        one-off calls: ``Agent(name=..., instructions=..., model=ctx.model())``.

        ``"aux"`` is the one chat titles use: Settings → Models' aux model,
        else the chat model. ``"chat"`` is the one the assistant runs on.
        Resolved at each call, so ask for it per job: a save in Settings
        puts the next call on the new model and closes the one it replaced.
        Like titles, a call made on it is recorded nowhere: no chat, no
        usage. :class:`UserError` in ``build`` (the server is not serving
        yet) and while no model is configured.
        """
        if role not in ("chat", "aux"):
            raise UserError(f"unknown model role {role!r}", hint='"chat" or "aux"')
        deps = self._deps()
        if deps is None:
            raise UserError(
                "ctx.model() was called before the server serves",
                hint="call it when a job runs (a route, a tool, the lifespan), "
                "not in build()",
            )
        model = deps.title_model if role == "aux" else None
        if model is None and (name := deps.default_agent) is not None:
            model = deps.agents[name].model
        if model is None:
            raise UserError(
                "no model is configured yet", hint="add one in Settings → Models"
            )
        return provider_from_string(model) if isinstance(model, str) else model


@dataclass
class _Loaded:
    """One extension as this process loaded it."""

    id: str
    version: str = ""
    description: str = ""
    source: str = ""
    installed_at: float | None = None
    extension: Extension | None = None
    api: httpx.AsyncClient | None = None
    error: str | None = None
    #: By agent name: the assistant and its child are customized apart.
    customize_errors: dict[str, str] = field(default_factory=dict)
    #: The exception behind the last failure, for a test to chain.
    cause: BaseException | None = None
    #: Its ``ctx.data``, once there is one.
    data: Path | None = None
    #: Loaded from a project directory's source, not from an install.
    from_source: bool = False
    #: ``extension.skills``, resolved.
    skills: tuple[Path, ...] = ()
    #: ``needs_setup`` raised, and that was logged.
    setup_failed: bool = False

    def needs_setup(self) -> bool:
        ask = self.extension.needs_setup if self.extension is not None else None
        if ask is None:
            return False
        try:
            answer: object = ask()
            if not isinstance(answer, bool):  # a coroutine, say: always true
                raise TypeError(f"returned {type(answer).__name__}, not a bool")
            return answer
        except Exception:  # an extension's code
            # A hint gone wrong is no failure of the extension's; said once,
            # for the list is read over and over.
            if not self.setup_failed:
                log.exception("extension %s: needs_setup", self.id)
            self.setup_failed = True
            return False

    def problem(self) -> str | None:
        if self.error is not None:
            return self.error
        return next(iter(self.customize_errors.values()), None)

    def fail(self, where: str, exc: BaseException) -> str:
        said = f"{where}: {type(exc).__name__}: {exc}"
        log.error("extension %s: %s", self.id, said, exc_info=exc)
        self.cause = exc
        return said


class ExtensionInfo(BaseModel):
    """A row of ``GET /api/extensions``."""

    id: str
    version: str
    description: str = ""
    """The package's own one line (``description`` in its pyproject)."""
    source: str
    status: Status
    """``pending``: installed, updated, turned on or turned off since the
    start. ``removed``: the next start deletes it."""
    enabled: bool = True
    """Turned off, it stays installed and is not loaded."""
    restart: bool = False
    """Whether a restart would change what runs."""
    error: str | None = None
    needs_setup: bool = False
    """Running, and waiting for the user to set it up on its page."""
    from_source: bool = False
    """Loaded from its project's source (``lovia web --dev-extension``):
    ``source`` is that directory. A server that runs one lists it alone and
    installs, updates and removes nothing."""


class SourceIn(BaseModel):
    source: str = Field(min_length=1, max_length=2000)


class SourceOut(BaseModel):
    source: str


class Job(BaseModel):
    """The install or update under way, or how the last one ended."""

    id: int
    action: Literal["install", "update"]
    target: str
    """The source installed from, or the id updated."""
    state: Literal["running", "done", "failed", "cancelled"] = "running"
    code: str | None = None
    """Why it failed, where it is one of the common reasons: ``auth``,
    ``network``, ``not_found``, ``timeout``, ``installed``, ``not_extension``;
    ``failed`` is any other the installer gave."""
    message: str = ""


class Listing(BaseModel):
    """``GET /api/extensions``."""

    boot: str
    """This process's own: another one means the server has restarted."""
    job: Job | None
    extensions: list[ExtensionInfo]


class Official(BaseModel):
    """An official extension, as lovia-extensions' ``catalog.json`` lists it."""

    id: str
    source: str
    name: dict[str, str] = {}
    """What to call it in each language; its id where there is none."""
    description: dict[str, str] = {}
    """A line in each language it has, by code (``en``, ``zh``)."""
    homepage: dict[str, str] = {}
    """Where to read more, by language; what is no ``https://`` address is
    left out."""

    @field_validator("homepage", mode="before")
    @classmethod
    def _links(cls, value: Any) -> dict[str, str]:
        return {
            lang: url
            for lang, url in (value.items() if isinstance(value, dict) else ())
            if isinstance(url, str) and url.startswith("https://")
        }


CATALOG_URL = (
    "https://raw.githubusercontent.com/cymoo/lovia-extensions/main/catalog.json"
)
CATALOG_EVERY = 24 * 3600.0
"""Seconds an answer from :data:`CATALOG_URL` is kept."""


def _catalog(data: Any) -> list[Official]:
    """The well-formed entries of a ``catalog.json``; the rest are skipped."""
    found: list[Official] = []
    entries = data.get("extensions") if isinstance(data, dict) else None
    for entry in entries if isinstance(entries, list) else []:
        try:
            item = Official.model_validate(entry)
        except ValueError:
            continue
        if _ID.fullmatch(item.id) and (
            item.source.startswith("https://") or _PACKAGE.fullmatch(item.source)
        ):
            found.append(item)
    return found


async def fetch_catalog() -> list[Official]:
    """The official extensions, through the proxy and TLS settings every
    client lovia builds follows. Raises when they can't be had."""
    from ..http_config import client_options

    async with httpx.AsyncClient(timeout=5.0, **client_options()) as client:
        response = await client.get(CATALOG_URL)
        response.raise_for_status()
        return _catalog(response.json())


# ------------------------------------------------------------------ sources -


def resolve_source(source: str) -> str:
    """``source`` as the installer receives it.

    A GitHub repository page (``https://github.com/owner/repo``, with
    ``@ref``, or a ``/tree/<ref>/<dir>`` address copied from the browser)
    becomes its archive's URL, so no git is needed. A path on this machine —
    a project directory, or a ``.zip`` / ``.tar.gz`` / ``.whl`` — is made
    absolute. Anything else is one requirement, passed on as it is. Already
    resolved, it comes back unchanged.
    """
    source = source.strip()
    if not source or source.startswith("-"):
        raise UserError(
            f"not an extension source: {source!r}",
            hint="give one GitHub repository URL, PyPI name or local path",
        )
    github = _GITHUB.fullmatch(source)
    if github is not None:
        ref = github["ref"] or github["tree"] or "HEAD"
        url = f"https://github.com/{github['repo']}/archive/{ref}.zip"
        return f"{url}#subdirectory={github['sub']}" if github["sub"] else url
    if "://" not in source and (
        source.startswith((".", "~"))
        or os.sep in source
        or "/" in source
        or source.lower().endswith(_ARCHIVES)
    ):
        path = Path(source).expanduser()
        if not path.exists():
            raise UserError(
                f"no such file or directory: {source}",
                hint="a local path is read on the machine lovia web runs on",
            )
        # A path may hold spaces: the installer gets it as one argument.
        return str(path.resolve())
    if any(c.isspace() for c in source):
        if Path(source).expanduser().is_dir():  # a bare "my notes" here
            return str(Path(source).expanduser().resolve())
        raise UserError(
            f"not an extension source: {source!r}",
            hint="give one GitHub repository URL, PyPI name or local path; "
            "a name or URL has no spaces",
        )
    return source


def _constraints(root: Path) -> str:
    """The running environment's packages, pinned: an extension that needs
    another version of one fails to install instead of loading the wrong one.
    The ``site/`` directories under ``root`` are not the environment."""
    paths = [p for p in sys.path if not Path(p).is_relative_to(root)]
    pins: dict[str, str] = {}
    for dist in distributions(path=paths):
        name, version = dist.metadata["Name"], dist.version
        # Only what a requirements file can hold: no odd legacy versions.
        if (
            name
            and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name)
            and re.fullmatch(r"[0-9][A-Za-z0-9.!+]*", version or "")
        ):
            pins.setdefault(name.lower(), f"{name}=={version}")
    return "".join(f"{pin}\n" for pin in sorted(pins.values()))


def install_command(target: Path, constraints: Path, source: str) -> list[str]:
    """The command that installs ``source`` and its dependencies into
    ``target``: this interpreter's pip, else uv (whose virtualenvs come
    without pip). ``source`` follows ``--``: never read as an option."""
    head: list[str]
    if importlib.util.find_spec("pip") is not None:
        head = [sys.executable, "-m", "pip", "install", "--no-input"]
        head.append("--disable-pip-version-check")
    elif uv := shutil.which("uv"):
        head = [uv, "pip", "install", "--python", sys.executable, *_pip_index()]
    else:
        raise UserError(
            "no installer: this environment has neither pip nor uv",
            hint=f"add pip with `{sys.executable} -m ensurepip`, or install uv",
        )
    return [*head, "--target", str(target), "--constraint", str(constraints)] + [
        "--",
        source,
    ]


def _pip_index() -> list[str]:
    """pip's index variables as uv flags, for a mirror set up for pip that uv
    would otherwise ignore — where none of uv's own is set."""
    env = os.environ
    if any(env.get(f"UV_{n}") for n in _UV_INDEX):
        return []
    flags = ["--default-index", url] if (url := env.get("PIP_INDEX_URL")) else []
    for extra in env.get("PIP_EXTRA_INDEX_URL", "").split():
        flags += ["--index", extra]
    return flags


_UV_INDEX = ("DEFAULT_INDEX", "INDEX", "INDEX_URL", "EXTRA_INDEX_URL")


def _installer_env() -> dict[str, str]:
    """The environment, with the git an installer runs told that nobody is
    there to answer it, and to give up on a server gone silent (its keepalive
    while it packs a large repository is already over 1 byte/s). What the
    user has set wins."""
    quiet = {
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_HTTP_LOW_SPEED_LIMIT": "1",
        "GIT_HTTP_LOW_SPEED_TIME": "60",
    }
    return {**quiet, **os.environ}


async def _run(command: list[str], *, cwd: Path | None = None) -> None:
    """Run the installer to its end. Timed out or cancelled, it is killed with
    everything it started: a git it left behind would go on, holding locks
    the next install waits for."""
    proc = await asyncio.create_subprocess_exec(
        *command,
        cwd=cwd,
        env=_installer_env(),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        # A group to kill as one; and no terminal, where ssh would ask for a
        # password or a host key and wait for ever.
        start_new_session=True,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), _TIMEOUT)
    except BaseException as exc:
        _kill_process_group(proc)
        await _reap(proc)
        if isinstance(exc, asyncio.TimeoutError):
            raise UserError(
                f"the install took over {_TIMEOUT / 60:.0f} minutes and was stopped",
                code="timeout",
            ) from None
        raise
    if proc.returncode:
        said = out.decode("utf-8", "replace").strip()
        raise UserError(
            "the install failed:\n" + "\n".join(said.splitlines()[-8:]),
            code=_why(said),
        )


# What pip, uv and the git they run print, by what it means to the user; the
# first that matches, so a login refused isn't taken for an unreachable host.
_WHY = {
    "auth": r"could not read (?:username|password)|authentication failed"
    r"|permission denied \(|host key verification failed"
    r"|(?:returned error: |http error |client error \()40[13]\b",
    "network": r"could not resolve|failed to connect|couldn't connect"
    r"|connection (?:refused|reset|timed out|broken)|error sending request"
    r"|max retries exceeded|unable to access|operation too slow|timed out",
    "not_found": r"not found in the package registry|no matching distribution"
    r"|repository .*not found|(?:http error |client error \()404\b",
}


def _why(output: str) -> str:
    """The code of a failed install: what the page says in its own words,
    with ``output``'s last lines for the rest."""
    text = re.sub(r"[\s│]+", " ", output)  # uv wraps its lines
    for code, pattern in _WHY.items():
        if re.search(pattern, text, re.IGNORECASE):
            return code
    return "failed"


# --------------------------------------------------------------- the disk -


def _entry_points(site: Path) -> list[tuple[EntryPoint, str, str, Distribution]]:
    """Each extension entry point installed in ``site``, with its package's
    version, one-line description (``description`` in its pyproject) and
    distribution."""
    return [
        (ep, dist.version, (dist.metadata.get_all("Summary") or [""])[0], dist)
        for dist in distributions(path=[str(site)])
        for ep in dist.entry_points
        if ep.group == GROUP
    ]


def _check_id(name: str) -> None:
    if not _ID.fullmatch(name) or name.startswith("lovia"):
        raise UserError(
            f"not an extension id: {name!r}",
            hint="the entry point's name is the id: lowercase letters, digits "
            "and '-', not starting with 'lovia'",
        )


#: The one marker of an extension's lovia requirement, once built: its
#: ``host`` extra's (``host = ["lovia[web]>=X"]``), never asked for at install.
_HOST = 'extra == "host"'


def _check_host(
    package: str, requirements: Iterable[str], *, built: bool, present: bool
) -> None:
    """Refuse ``package`` if the lovia its ``host`` extra declares is not
    this one. ``requirements`` are its wheel's ``Requires-Dist`` (``built``)
    or the extra's entries in its pyproject: the declaration is those marked
    exactly ``extra == "host"`` (unmarked, in the pyproject). ``present``:
    it has the extra (``Provides-Extra``, the pyproject's key), which then
    holds one lovia range, even if empty. An extension with neither is not
    checked."""
    declared: list[Requirement] = []
    for line in requirements:
        try:
            requirement = Requirement(line)
        except InvalidRequirement as exc:
            if built:  # the installer took it: not ours to judge
                continue
            raise UserError(f"{package}: not a requirement: {line!r}") from exc
        marker = str(requirement.marker) if requirement.marker else None
        if marker == (_HOST if built else None):
            declared.append(requirement)
    if not declared and not present:
        return
    need = declared[0] if declared else None
    if (
        need is None
        or len(declared) > 1
        or canonicalize_name(need.name) != "lovia"
        or need.url
        or not need.specifier
        or not {canonicalize_name(e) for e in need.extras} <= {"web"}
    ):
        raise UserError(
            f"{package}: its host extra is not one lovia version range: "
            + (", ".join(map(str, declared)) or "it is empty"),
            hint='write host = ["lovia[web]>=X.Y.Z"], X.Y.Z the lovia it was '
            "tested on; what else it needs goes in dependencies",
        )
    running = Version(_lovia_version)
    # As pip judges what is installed: a prerelease in the range is in it.
    if not need.specifier.contains(running, prereleases=True):
        raise UserError(
            f"{package} needs lovia{need.specifier}; this is lovia {running}",
            hint="install a lovia in that range, or a release of the extension "
            f"made for lovia {running}, then restart lovia web",
        )


def _check_dist(dist: Distribution) -> None:
    extras = dist.metadata.get_all("Provides-Extra") or []
    present = "host" in {canonicalize_name(e) for e in extras}
    label = f"{dist.name} {dist.version}"
    _check_host(label, dist.requires or (), built=True, present=present)


@dataclass(frozen=True)
class _Project:
    """An extension's project directory, as its ``pyproject.toml`` says,
    read without building or importing anything."""

    entry_point: EntryPoint
    version: str
    description: str
    #: What its package imports from: ``src/``, or the directory itself.
    source: Path

    @property
    def id(self) -> str:
        return self.entry_point.name

    @property
    def package(self) -> str:
        return self.entry_point.module.split(".")[0]


def _read_project(directory: Path) -> _Project:
    """The extension of the project at ``directory``: its static name,
    version and one entry point, and where its package is (``src/`` or flat).
    Raises :class:`UserError` for what it can't read without a build, and
    when its ``host`` extra declares another lovia."""
    if sys.version_info >= (3, 11):
        import tomllib
    else:  # pragma: no cover - Python 3.10
        import tomli as tomllib

    directory = Path(directory).expanduser().resolve()
    path = directory / "pyproject.toml"
    try:
        project = tomllib.loads(path.read_text("utf-8")).get("project")
    except FileNotFoundError:
        raise UserError(
            f"no pyproject.toml in {directory}",
            hint="give the extension's project directory, the one with its "
            "pyproject.toml",
        ) from None
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise UserError(f"cannot read {path}: {exc}") from exc
    project = project if isinstance(project, dict) else {}
    named = all(isinstance(project.get(key), str) for key in ("name", "version"))
    if not named or {"name", "version"} & set(project.get("dynamic") or ()):
        raise UserError(
            f"{path} has no static [project] name and version",
            hint="write both in [project]; a project whose metadata is built "
            "(dynamic) is tested from its wheel, installed",
        )
    groups = project.get("entry-points")
    group = groups.get(GROUP) if isinstance(groups, dict) else None
    found = list(group.items()) if isinstance(group, dict) else []
    if len(found) != 1 or not all(isinstance(v, str) for _, v in found):
        raise UserError(
            f"not a lovia extension: {path} "
            + ("declares several" if found else "declares none"),
            hint=f'an extension has one entry point, in [project.entry-points."{GROUP}"]',
        )
    name, value = found[0]
    _check_id(name)
    if not _ENTRY.fullmatch(value.strip()):
        raise UserError(
            f"not an entry point: {name} = {value!r} in {path}",
            hint='name the function as "package.module:function"',
        )
    entry_point = EntryPoint(name=name, value=value.strip(), group=GROUP)
    top = entry_point.module.split(".")[0]
    for source in (directory / "src", directory):
        if (source / top).is_dir() or (source / f"{top}.py").is_file():
            break
    else:
        raise UserError(
            f"{directory} has no {top!r} package, in src/ or beside pyproject.toml",
            hint=f"the entry point names {value!r}; a project laid out "
            "otherwise is tested from its wheel, installed",
        )
    extras = project.get("optional-dependencies")
    extras = extras if isinstance(extras, dict) else {}
    present, host = "host" in extras, extras.get("host", [])
    if not isinstance(host, list) or not all(isinstance(r, str) for r in host):
        raise UserError(f"{path}: the host extra is not a list of requirements")
    label = f"{project['name']} {project['version']}"
    _check_host(label, host, built=False, present=present)
    description = project.get("description")
    return _Project(
        entry_point=entry_point,
        version=project["version"],
        description=description if isinstance(description, str) else "",
        source=source.resolve(),
    )


def _from_source(project: _Project) -> None:
    """Make ``project``'s package importable from its source and nowhere
    else — checked before any of its code runs. Its directory goes last on
    ``sys.path``, like an install's: what lovia runs on wins."""
    added = str(project.source) not in sys.path
    if added:
        sys.path.append(str(project.source))
    importlib.invalidate_caches()
    top = project.package
    held = sys.modules.get(top)
    spec = held.__spec__ if held is not None else importlib.util.find_spec(top)
    places: list[str] = []
    if spec is not None:
        if spec.origin and Path(spec.origin).is_file():
            places = [spec.origin]
        else:  # a namespace package: every part of it
            places = list(spec.submodule_search_locations or ())
    elsewhere = [
        p for p in places if not Path(p).resolve().is_relative_to(project.source)
    ]
    if not places or elsewhere:
        if added:
            sys.path.remove(str(project.source))
        where = f"from {elsewhere[0]}" if elsewhere else "from elsewhere"
        raise UserError(
            f"{top} would be imported {where}, not from {project.source}",
            hint=f"another copy of {top} is installed or already imported: "
            "uninstall it (or install this project editable), or run in an "
            "environment without it",
        )


def _meta(directory: Path) -> dict[str, Any]:
    try:
        found = json.loads((directory / _META).read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def _site(directory: Path, meta: dict[str, Any]) -> Path | None:
    """The ``pip install --target`` directory ``directory`` loads from, as
    its ``extension.json`` names it."""
    site = meta.get("site")
    return directory / site if isinstance(site, str) and site else None


def _name_bare_site(directory: Path, meta: dict[str, Any]) -> Path:
    """An extension lovia before 0.9.465 installed: a bare ``site/`` its
    ``extension.json`` doesn't name. Name it there, once, so from now on it
    loads like any other; if the file can't be written, load it anyway."""
    staged = directory / f"{_META}.tmp"
    try:
        staged.write_text(json.dumps({**meta, "site": _SITE}), "utf-8")
        os.replace(staged, directory / _META)
    except OSError as exc:
        staged.unlink(missing_ok=True)
        log.warning("extension %s: could not name its site/: %s", directory.name, exc)
    return directory / _SITE


def _prune(directory: Path, keep: Path | None) -> None:
    """Delete the site directories an update left behind. One with a file
    still held open stays, maybe in part: nothing loads from it again."""
    if keep is None or not keep.is_dir():  # nothing to load: leave what there is
        return
    for entry in directory.iterdir():
        if entry.name.startswith(_SITE) and entry != keep:
            shutil.rmtree(entry, ignore_errors=True)


def _delete(directory: Path) -> None:
    """Delete a removed extension, its mark last: while one of its files is
    still held open it stays marked, for the next start to try again."""
    for entry in directory.iterdir():
        if entry.name == _REMOVED:
            continue
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry, ignore_errors=True)
        else:
            with suppress(OSError):
                entry.unlink()
    if all(entry.name == _REMOVED for entry in directory.iterdir()):
        shutil.rmtree(directory, ignore_errors=True)


def _installed(root: Path, *, removed: bool = False) -> dict[str, Path]:
    """The extensions on disk, by id, in load order; or the ``removed``
    ones, which the next start deletes."""
    if not root.is_dir():
        return {}
    return {
        d.name: d
        for d in sorted(root.iterdir())
        if d.is_dir()
        and _ID.fullmatch(d.name)
        and not d.name.startswith("lovia")
        and (d / _REMOVED).exists() is removed
    }


def api_base_url(host: str, port: int) -> str:
    """Where ``ctx.api`` reaches a server bound to ``host``: a wildcard bind
    over loopback, a named address as it is. No ``--root-path`` prefix: the
    proxy strips it, and the server routes without it."""
    target = {"0.0.0.0": "127.0.0.1", "::": "::1", "": "127.0.0.1"}.get(host, host)
    return f"http://[{target}]:{port}" if ":" in target else f"http://{target}:{port}"


class _Files(StaticFiles):
    """An extension's ``static``: revalidated on every load, so an update
    shows after the restart, not after the browser's cache lets go."""

    async def get_response(self, path: str, scope: Any) -> Any:
        response = await super().get_response(path, scope)
        if getattr(response, "status_code", None) in (200, 304):
            response.headers["Cache-Control"] = "no-cache"
        return response


def _routed(path: str, ids: set[str]) -> bool:
    """Whether ``path`` reaches an extension's router, not its public static."""
    if not path.startswith("/ext/"):
        return False
    name, _, rest = path[len("/ext/") :].partition("/")
    return name in ids and rest != "static" and not rest.startswith("static/")


class Extensions:
    """The extensions of one home: what this process loaded, and the
    directory behind it.

    ``lovia web`` builds one before the app (:meth:`load`), hands
    :meth:`app_options` to ``default_app`` and mounts the rest on the app it
    gets back (:meth:`mount`).
    """

    def __init__(
        self,
        home: Path,
        *,
        base_url: str,
        token: str | None = None,
        restart: Callable[[], None] | None = None,
        online: bool = True,
    ) -> None:
        self.root = Path(home).expanduser().absolute() / "extensions"
        self._base_url = base_url
        self._token = token
        # Stops the server for whoever started it to start it again; None
        # where nobody would (no ``POST /api/extensions/restart`` then).
        self._restart = restart
        # Whether the official catalog and PyPI are asked anything.
        self._online = online
        # Serving a project from source (load_project): the install tree is
        # neither listed nor changed.
        self._from_source = False
        self.loaded: dict[str, _Loaded] = {}
        # The app's, once mounted: where ``ctx.model()`` finds the models.
        self._deps: RouterDeps | None = None
        # Deployment.workspace_lock() of the server: none is installed or
        # updated under --readonly or --no-workspace.
        self.lock: str | None = None
        self._boot = os.urandom(6).hex()
        # The ids removed by this process.
        self._gone: set[str] = set()
        # One install or update at a time: the last begun, and its task.
        self._job: Job | None = None
        self._work: asyncio.Task[str] | None = None
        # The last catalog fetched, and when (time.monotonic()).
        self._official: tuple[float, list[Official]] | None = None
        # PyPI's latest release of each package asked about, and when.
        self._latest: tuple[float, dict[str, str]] = (float("-inf"), {})

    # --------------------------------------------------------------- loading -

    def load(self) -> Extensions:
        """Load every installed extension that is turned on; one that fails
        is recorded and skipped. Around that, deletes what was removed, what
        an update replaced and what an interrupted install left."""
        if self.root.is_dir():
            for entry in self.root.iterdir():
                if entry.name.startswith("."):
                    shutil.rmtree(entry, ignore_errors=True)
                elif (entry / _REMOVED).exists():
                    _delete(entry)
        for name, directory in _installed(self.root).items():
            if not (directory / _DISABLED).exists():
                self.loaded[name] = self._load(name, directory)
            _prune(directory, _site(directory, _meta(directory)))
        return self

    def _load(self, name: str, directory: Path) -> _Loaded:
        meta = _meta(directory)
        item = _Loaded(
            id=name,
            source=str(meta.get("source") or ""),
            installed_at=meta.get("installed_at"),
        )
        try:
            site = _site(directory, meta)
            if site is None and (directory / _SITE).is_dir():
                site = _name_bare_site(directory, meta)
            if site is None:
                raise UserError(
                    f"{directory} holds no site directory to load",
                    hint="update it in Settings → Extensions, which installs it "
                    "again from its source and keeps its data/"
                    if item.source
                    else "remove it and install it again from its package "
                    "(removing deletes its data/)",
                )
            found = [e for e in _entry_points(site) if e[0].name == name]
            if not found:
                raise UserError(f"no {GROUP} entry point named {name!r} in {site}")
            entry_point, item.version, item.description, dist = found[0]
            # Before any of its code runs: lovia may have changed under it.
            _check_dist(dist)
            # Last: what lovia itself runs on wins over an extension's copy.
            if str(site) not in sys.path:
                sys.path.append(str(site))
            item.data = directory / "data"
            self._start(item, entry_point)
        except Exception as exc:  # an extension's code: anything can leave it
            item.error = item.fail("load", exc)
        return item

    def load_project(
        self, directory: Path, *, prepare: Callable[[Path], None] | None = None
    ) -> _Loaded:
        """Load the extension of the project at ``directory`` from its
        source, as an install would be loaded: its ``ctx.data`` is
        ``<home>/dev-extensions/<id>/``, which ``prepare`` is handed before
        the factory runs. What can't be read, or would be imported from
        another copy, raises before any of its code runs; what its code
        raises is recorded like an installed one's. From then on this
        manager lists what it loaded alone, and installs nothing."""
        project = _read_project(directory)
        _from_source(project)
        self._from_source = True
        item = _Loaded(
            id=project.id,
            version=project.version,
            description=project.description,
            source=str(Path(directory).expanduser().resolve()),
            from_source=True,
            data=self.root.parent / _DEV / project.id,
        )
        assert item.data is not None
        item.data.mkdir(parents=True, exist_ok=True)
        if prepare is not None:
            prepare(item.data)
        try:
            self._start(item, project.entry_point)
        except ModuleNotFoundError as exc:
            # Nothing installs a source project's dependencies but its author.
            # A dotted name is a module missing from a package that is there.
            missing = exc.name or ""
            if not missing or "." in missing or missing == project.package:
                item.error = item.fail("load", exc)
            else:
                said = UserError(
                    f"{project.package} imports {missing!r}, which is not installed "
                    "where lovia runs",
                    hint=f"install it there, e.g. `{sys.executable} -m pip install "
                    f"{missing}` (its package may be named otherwise): a project "
                    "loaded from source gets no dependencies installed",
                )
                said.__cause__ = exc
                item.error = item.fail("load", said)
        except Exception as exc:  # an extension's code
            item.error = item.fail("load", exc)
        self.loaded[item.id] = item
        return item

    def _start(self, item: _Loaded, entry_point: EntryPoint) -> None:
        """Import ``entry_point`` and call its factory: ``item``'s extension,
        or the error why there is none."""
        assert item.data is not None
        factory = entry_point.load()
        item.data.mkdir(exist_ok=True)
        item.api = self._client()
        ctx = ExtensionContext(data=item.data, api=item.api, _deps=lambda: self._deps)
        extension = factory(ctx)
        item.skills = _checked(extension, entry_point)
        item.extension = extension

    def _client(self) -> httpx.AsyncClient:
        headers = {"Authorization": f"Bearer {self._token}"} if self._token else None
        return httpx.AsyncClient(
            base_url=self._base_url,
            headers=headers,
            # A turn or an event stream is quiet for as long as it takes.
            timeout=httpx.Timeout(None, connect=10.0),
            # Loopback is never the system proxy's to carry.
            trust_env=False,
            # The lifespan runs before the socket listens: a background
            # task's first requests retry the connection, backing off.
            transport=httpx.AsyncHTTPTransport(retries=5),
        )

    def _running(self) -> list[tuple[_Loaded, Extension]]:
        return [
            (item, item.extension)
            for item in self.loaded.values()
            if item.extension is not None and item.error is None
        ]

    def failures(self) -> list[str]:
        """The ids that did not load, for the start banner."""
        return [item.id for item in self.loaded.values() if item.problem()]

    # ----------------------------------------------------- default_app's -

    def app_options(self) -> dict[str, Any]:
        """``default_app``'s ``ui``, ``lifespan``, ``customize`` and
        ``extension_skills``: lovia's own skills (how to write an extension),
        then the running extensions'."""

        def files(field: str) -> list[str]:
            return [
                f"/ext/{item.id}/static/{name}"
                for item, extension in self._running()
                for name in getattr(extension, field)
            ]

        return {
            "ui": ChatUI(scripts=files("scripts"), styles=files("styles")),
            "lifespan": self._lifespan,
            "customize": self._customize(),
            "extension_skills": [
                ExtensionSkills("lovia", BUILTIN_SKILLS, "builtin"),
                *(
                    ExtensionSkills(item.id, root)
                    for item, _ in self._running()
                    for root in item.skills
                ),
            ],
        }

    @asynccontextmanager
    async def _lifespan(self, app: FastAPI) -> AsyncIterator[None]:
        async with AsyncExitStack() as stack:
            for item in self.loaded.values():
                if item.api is not None:
                    stack.push_async_callback(item.api.aclose)
            for item, extension in self._running():
                if extension.lifespan is not None:
                    await stack.enter_async_context(_contained(item, extension, app))
            stack.push_async_callback(self._cancel)  # first to go
            yield

    def _customize(self) -> Customize | None:
        """Every extension's ``customize``, in load order. One that raises or
        returns an agent that cannot serve (:func:`_check_agent`) is skipped
        and marked, the agent before it kept: a save in Settings never fails
        because of an extension."""
        if not any(extension.customize for _, extension in self._running()):
            return None

        def customize(agent: Agent[Any]) -> Agent[Any]:
            handler_by: str | None = None
            for item, extension in self._running():
                if extension.customize is None:
                    continue
                try:
                    # Lists of its own: one that appends and then fails
                    # leaves ``agent`` as it was.
                    out = extension.customize(own_lists(agent))
                    _check_agent(agent, out, handler_by)
                except Exception as exc:  # an extension's code
                    item.customize_errors[agent.name] = item.fail("customize", exc)
                    continue
                if out.approval_handler is not agent.approval_handler:
                    handler_by = item.id
                item.customize_errors.pop(agent.name, None)
                agent = out
            return agent

        return customize

    # ------------------------------------------------------------ mounting -

    def mount(self, app: FastAPI) -> None:
        """Serve each extension's ``static`` (public, like ``/static``) and
        ``router`` (behind the API's guard, before the body), and the
        management routes."""
        check = app.state.lovia_serving.guard
        guard = [Depends(check)]
        self._deps = deps = app.state.deps
        deps.restart = self._restart is not None
        deps.extensions = True
        if deps.config_runtime is not None:
            self.lock = deps.config_runtime.deployment.workspace_lock()
        routed: set[str] = set()
        for item, extension in self._running():
            try:
                if extension.static is not None:
                    app.mount(
                        f"/ext/{item.id}/static",
                        _Files(directory=str(extension.static)),
                        name=f"ext-{item.id}",
                    )
                if extension.router is not None:
                    routed.add(item.id)
                    app.include_router(
                        extension.router, prefix=f"/ext/{item.id}", dependencies=guard
                    )
            except Exception as exc:  # an extension's router
                item.error = item.fail("mount", exc)
        if routed:
            guard_first(app, check, lambda path: _routed(path, routed))
        app.include_router(self._router(), dependencies=guard)

    def _router(self) -> APIRouter:
        router = APIRouter(prefix="/api/extensions", route_class=GuardedRoute)

        @router.get("", response_model=Listing)
        async def list_extensions() -> Listing:
            return Listing(boot=self._boot, job=self._job, extensions=self.list())

        @router.get("/official", response_model=list[Official])
        async def official() -> list[Official]:
            return await self.official()

        @router.get("/updates", response_model=dict[str, str])
        async def updates() -> dict[str, str]:
            return await self.updates()

        @router.post("/resolve", response_model=SourceOut)
        async def resolve(body: SourceIn) -> SourceOut:
            # What the confirmation shows, before anything is downloaded.
            try:
                return SourceOut(source=resolve_source(body.source))
            except UserError as exc:
                raise WebError.from_exc(400, "invalid_request", exc) from exc

        @router.post("", response_model=Job, status_code=202)
        async def install(body: SourceIn) -> Job:
            self._managed()
            self._unlocked()
            return self._begin("install", body.source, self.install)

        @router.post("/{name}/update", response_model=Job, status_code=202)
        async def update(name: str) -> Job:
            self._managed()
            self._known(name)
            self._unlocked()
            return self._begin("update", name, self.update)

        @router.post("/cancel", status_code=204)
        async def cancel(job: int) -> None:
            # By id: a page may still show one that has since ended.
            if self._job is not None and self._job.id == job:
                await self._cancel()

        # These only mark the directory: no turn to wait for.
        @router.post("/{name}/enable", response_model=ExtensionInfo)
        async def enable(name: str) -> ExtensionInfo:
            self._managed()
            self._known(name)
            return self._mark(name, _DISABLED, False)

        @router.post("/{name}/disable", response_model=ExtensionInfo)
        async def disable(name: str) -> ExtensionInfo:
            self._managed()
            self._known(name)
            return self._mark(name, _DISABLED, True)

        @router.delete("/{name}", response_model=ExtensionInfo)
        async def remove(name: str) -> ExtensionInfo:
            self._managed()
            self._known(name)
            return self.remove(name)

        @router.post("/{name}/restore", response_model=ExtensionInfo)
        async def restore(name: str) -> ExtensionInfo:
            self._managed()
            self._known(name, removed=True)
            return self._mark(name, _REMOVED, False)

        if (restart := self._restart) is not None:

            @router.post("/restart", status_code=202)
            async def restart_server() -> None:
                # Not while pip writes. Nothing else is checked: a restart
                # is also how a fixed extension gets loaded again.
                self._idle()
                restart()

        return router

    def _managed(self) -> None:
        if self._from_source:
            raise WebError(
                403,
                "extensions_from_source",
                "this server runs an extension from its source: it installs, "
                "updates and removes none",
                hint="manage extensions in a lovia web started without --dev-extension",
            )

    def _unlocked(self) -> None:
        # New code is a new command: refused as Settings → MCP refuses one.
        if self.lock is not None:
            raise workspace_locked(
                self.lock, "this server installs and updates no extension"
            )

    def _known(self, name: str, *, removed: bool = False) -> None:
        if name not in (self._removed() if removed else _installed(self.root)):
            raise WebError(
                404, "extension_not_found", f"no extension {name!r} is installed"
            )

    def _idle(self) -> None:
        if self._work is not None and not self._work.done():
            raise WebError(
                409,
                "extension_busy",
                "another extension is being installed",
                hint="wait for it to finish, or cancel it",
            )

    def _begin(
        self,
        action: Literal["install", "update"],
        target: str,
        change: Callable[[str], Coroutine[Any, Any, str]],
    ) -> Job:
        """Start ``change(target)`` in the background: no request, nor the
        server's stop, waits for a download. What becomes of it is the job's
        ``state``, kept until the next one begins."""
        self._idle()
        job = Job(id=self._job.id + 1 if self._job else 1, action=action, target=target)

        def settle(work: asyncio.Task[str]) -> None:
            if work.cancelled():
                job.state = "cancelled"
            elif (exc := work.exception()) is None:
                job.state = "done"
            else:
                if not isinstance(exc, UserError):
                    log.error("extension %s failed: %s", action, target, exc_info=exc)
                job.state = "failed"
                job.code = getattr(exc, "code", None)
                job.message = str(exc)

        self._job = job
        self._work = asyncio.create_task(change(target))
        self._work.add_done_callback(settle)
        return job

    async def _cancel(self) -> None:
        """Stop the install or update under way, if any; nothing of it is kept."""
        if self._work is not None:
            self._work.cancel()
            await asyncio.wait([self._work])

    def _mark(self, name: str, mark: str, on: bool) -> ExtensionInfo:
        """Put a mark on an extension's directory, or take it off."""
        path = self.root / name / mark
        if on:
            path.touch()
        else:
            path.unlink(missing_ok=True)
        return self._info(name)

    # ------------------------------------------------------------- listing -

    async def official(self) -> list[Official]:
        """The official extensions (:data:`CATALOG_URL`), asked for at most
        once per :data:`CATALOG_EVERY`. ``[]`` while it can't be reached —
        nor could an install from there; a failure is not kept."""
        if not self._online:
            return []
        now = time.monotonic()
        if self._official is not None and now - self._official[0] < CATALOG_EVERY:
            return self._official[1]
        try:
            found = await fetch_catalog()
        except Exception as exc:  # offline, a proxy, a changed answer
            log.debug("extension catalog not fetched: %s", exc)
            return self._official[1] if self._official is not None else []
        self._official = (now, found)
        return found

    async def updates(self) -> dict[str, str]:
        """The newer release PyPI has, by id, of each extension installed
        from there by name (a URL or a file has no version to ask about).
        PyPI is asked at most once per ``CHECK_EVERY``, and not at all
        under ``LOVIA_UPDATE_CHECK=0``; an answer it didn't give isn't kept."""
        from . import update

        rows = [row for row in self.list() if _PACKAGE.fullmatch(row.source)]
        if not self._online or update.opted_out() or not rows:
            return {}
        if time.monotonic() - self._latest[0] >= update.CHECK_EVERY:
            names = sorted({row.source for row in rows})
            found = await asyncio.gather(*map(update.fetch_latest, names))
            latest = {name: v for name, v in zip(names, found) if v}
            if latest:
                self._latest = (time.monotonic(), latest)
        return {
            row.id: v
            for row in rows
            if (v := self._latest[1].get(row.source)) and update.newer(v, row.version)
        }

    def list(self) -> list[ExtensionInfo]:
        """Every extension on disk or still running, by id; serving one from
        source, that one alone."""
        on_disk = self._disk()
        return [self._info(name, on_disk) for name in sorted({*on_disk, *self.loaded})]

    def _disk(self) -> dict[str, Path]:
        if self._from_source:
            return {}
        return {**_installed(self.root), **self._removed()}

    def _removed(self) -> dict[str, Path]:
        """The ones removed since the start, whole until the next. Any other
        with the mark is what a start could not delete all of."""
        marked = _installed(self.root, removed=True)
        return {name: d for name, d in marked.items() if name in self._gone}

    def _info(self, name: str, on_disk: dict[str, Path] | None = None) -> ExtensionInfo:
        directory = (self._disk() if on_disk is None else on_disk).get(name)
        item = self.loaded.get(name)
        if item is not None and item.from_source:
            removed, enabled, meta = False, True, {}
        else:
            removed = directory is None or (directory / _REMOVED).exists()
            enabled = directory is None or not (directory / _DISABLED).exists()
            meta = _meta(directory) if directory is not None else {}
        if item is not None and (
            item.from_source
            or removed
            or (enabled and meta.get("installed_at") == item.installed_at)
        ):
            problem = None if removed else item.problem()
            return ExtensionInfo(
                id=name,
                version=item.version,
                description=item.description,
                source=item.source,
                status="removed" if removed else "error" if problem else "running",
                enabled=enabled,
                restart=removed,
                error=problem,
                needs_setup=not removed and not problem and item.needs_setup(),
                from_source=item.from_source,
            )
        # What is on disk isn't what runs: installed, updated, turned on or
        # off since the start — or off (or never loaded and removed) already,
        # with nothing to restart for.
        assert directory is not None
        site = _site(directory, meta)
        found = _entry_points(site) if site is not None else []
        pending = not removed and (enabled or item is not None)
        return ExtensionInfo(
            id=name,
            version=found[0][1] if found else "",
            description=found[0][2] if found else "",
            source=str(meta.get("source") or ""),
            status="removed" if removed else "pending" if pending else "disabled",
            enabled=enabled,
            restart=pending,
        )

    # ---------------------------------------------- install, update, remove -

    async def _staged(self, source: str) -> tuple[Path, str, str]:
        """Install ``source`` into a staging directory: its path, the id of
        the extension found there, and the name of the site directory it is
        in, which the ``extension.json`` beside it records. The caller
        removes the staging directory."""
        self.root.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=".staging-", dir=self.root))
        try:
            constraints = staging / "constraints.txt"
            constraints.write_text(_constraints(self.root), "utf-8")
            # A name no earlier install of it has; the time is for whoever
            # looks into the directory.
            now = time.time()
            site = f"{_SITE}-{int(now)}-{os.urandom(3).hex()}"
            pins, cwd = constraints, None
            if any(c.isspace() for c in str(constraints)):
                # uv splits a --constraint at its spaces: named from beside
                # it instead. The one corner where the installer doesn't run
                # from the launch directory, so a uv.toml or pyproject index
                # found from there is missed.
                pins, cwd = Path(constraints.name), staging
            await _run(install_command(staging / site, pins, source), cwd=cwd)
            constraints.unlink()
            found = _entry_points(staging / site)
            names = [ep.name for ep, *_ in found]
            if len(names) != 1:
                raise UserError(
                    "not a lovia extension: "
                    + ("it declares several" if names else "it declares none"),
                    hint=f'an extension has one entry point in the "{GROUP}" group',
                    code="not_extension",
                )
            _check_id(names[0])
            _check_dist(found[0][3])
            # A dependency on lovia, direct or not, installs one more copy.
            if any(
                canonicalize_name(dist.name) == "lovia"
                for dist in distributions(path=[str(staging / site)])
            ):
                raise UserError(
                    f"{names[0]} brings a lovia of its own",
                    hint="it runs on the lovia web that loads it: declare lovia "
                    'in its host extra (host = ["lovia[web]>=X.Y.Z"]), and '
                    "depend on no package that requires lovia",
                )
            (staging / _META).write_text(
                json.dumps({"source": source, "installed_at": now, "site": site}),
                "utf-8",
            )
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        return staging, names[0], site

    async def install(self, source: str) -> str:
        """Install the extension at ``source``; its id. Loaded at the next
        start."""
        staging, name, _ = await self._staged(resolve_source(source))
        try:
            target = self.root / name
            if (target / _REMOVED).exists():
                if name in self.loaded:
                    raise UserError(
                        f"{name} was removed but still runs until lovia web restarts",
                        hint="undo the removal, or restart lovia web and install "
                        "it again",
                    )
                _delete(target)
            if target.exists():
                raise UserError(
                    f"{name} is already installed",
                    hint="update it, or remove it first",
                    code="installed",
                )
            (staging / "data").mkdir()
            os.replace(staging, target)
        finally:
            shutil.rmtree(staging, ignore_errors=True)
        return name

    async def update(self, name: str) -> str:
        """Install ``name`` again from where it came: a new site directory,
        loaded at the next start, and the same ``data/``."""
        target = self.root / name
        source = _meta(target).get("source")
        if not source:
            raise UserError(
                f"{name} has no recorded source",
                hint="remove it and install it again",
            )
        staging, found, site = await self._staged(str(source))
        try:
            if found != name:
                raise UserError(f"{source} now holds the extension {found!r}")
            # The directory first: the one extension.json names is there.
            os.replace(staging / site, target / site)
            os.replace(staging / _META, target / _META)
        finally:
            shutil.rmtree(staging, ignore_errors=True)
        return name

    def remove(self, name: str) -> ExtensionInfo:
        """Mark ``name`` removed: the next start deletes it, its data
        included, and until then the mark can be taken off."""
        self._gone.add(name)
        return self._mark(name, _REMOVED, True)


@asynccontextmanager
async def _contained(
    item: _Loaded, extension: Extension, app: FastAPI
) -> AsyncIterator[None]:
    """``extension``'s lifespan, kept to itself: a failure entering or
    leaving it is recorded, and the server and the other extensions go on."""
    assert extension.lifespan is not None
    try:
        context = extension.lifespan(app)
        await context.__aenter__()
    except Exception as exc:  # an extension's code
        item.error = item.fail("lifespan", exc)
        yield
        return
    try:
        yield
    finally:
        try:
            await context.__aexit__(None, None, None)
        except Exception as exc:  # an extension's code
            item.fail("lifespan exit", exc)


def _checked(extension: Any, entry_point: EntryPoint) -> tuple[Path, ...]:
    """Refuse what ``entry_point``'s factory returned unless it is an
    :class:`Extension` whose files are where it says; its skill roots."""
    if not isinstance(extension, Extension):
        raise UserError(
            f"{entry_point.value} returned {type(extension).__name__}, not an Extension"
        )
    if (extension.scripts or extension.styles) and extension.static is None:
        raise UserError("scripts and styles are files in static, and static is not set")
    if extension.static is not None:
        static = Path(extension.static)
        if not static.is_dir():
            raise UserError(f"static is not a directory: {static}")
        top = static.resolve()
        for kind in ("scripts", "styles"):
            for name in getattr(extension, kind):
                # A name is a URL path under /ext/<id>/static/ too: never
                # absolute. One rule then for a ``..``, a link and a directory.
                path = (top / name).resolve()
                if (
                    name.startswith(("/", "\\"))
                    or Path(name).is_absolute()
                    or not (path.is_relative_to(top) and path.is_file())
                ):
                    raise UserError(
                        f"{kind} names {name!r}, which is no file in static ({top})",
                        hint="name a file by its path inside static; one an "
                        "install lacks is package data the build left out — see "
                        "what pyproject.toml ships",
                    )
    return _skill_roots(extension.skills, entry_point)


def _skill_roots(
    skills: Path | str | Sequence[Path | str] | None, entry_point: EntryPoint
) -> tuple[Path, ...]:
    """``Extension.skills``, resolved: directories in the package the entry
    point's function is in — not its data, nor the rest of its install,
    which the assistant may not read."""
    if skills is None:
        return ()
    given = [skills] if isinstance(skills, (str, os.PathLike)) else list(skills)
    if not given:
        return ()
    packages = _package_dirs(entry_point)
    roots: list[Path] = []
    for raw in given:
        root = (packages[0] / Path(raw).expanduser()).resolve()
        if not root.is_dir():
            raise UserError(
                f"skills is not a directory: {raw}",
                hint="ship it in the package, as package data, and give "
                'Path(__file__).parent / "skills"',
            )
        if not any(root.is_relative_to(p) for p in packages):
            raise UserError(
                f"skills directory {root} is outside the package {packages[0]}",
                hint="an extension's skills are directories in its package; "
                "its data and the rest of its install stay out of the "
                "assistant's reach",
            )
        roots.append(root)
    return tuple(dict.fromkeys(roots))


def _package_dirs(entry_point: EntryPoint) -> list[Path]:
    """The directories of the top-level package ``entry_point``'s module
    (already imported) is in. A lone module has none to ship skills in: the
    directory it sits in holds its dependencies too."""
    top = entry_point.module.split(".")[0]
    module = sys.modules.get(top)
    spec = module.__spec__ if module is not None else importlib.util.find_spec(top)
    if spec is not None and spec.submodule_search_locations:
        return [Path(p).resolve() for p in spec.submodule_search_locations]
    raise UserError(
        f"skills are directories in a package, and {top!r} is a single module",
        hint=f"make {top} a package (a {top}/ directory with __init__.py) and "
        "ship the skills in it",
    )


def _check_agent(given: Agent[Any], out: Any, handler_by: str | None = None) -> None:
    """Refuse a customized agent no run could start on, or one that changed
    what lovia web owns (:func:`check_customized`) or what an earlier
    extension, ``handler_by``, already set: ``approval_handler``."""
    check_customized(given, out)
    for kind, names in (
        ("tool", [t.name for t in out.tools]),
        ("plugin", [p.name for p in out.plugins]),
    ):
        twice = sorted({n for n in names if names.count(n) > 1})
        if twice:
            hint = "prefix the name with the extension's id, or reuse the one there"
            if kind == "plugin" and "mcp" in twice:
                hint = (
                    "Settings' MCP servers are the plugin 'mcp' already: give "
                    "your MCP(...) a name= of its own"
                )
            raise UserError(
                f"{kind} name already taken: {', '.join(twice)}, "
                f"on the agent {given.name!r}",
                hint=hint,
            )
    held = given.approval_handler
    if held is not None and out.approval_handler is not held:
        by = f" by the extension {handler_by!r}" if handler_by else ""
        raise UserError(
            f"approval_handler is set already{by}: {getattr(held, '__qualname__', held)!r}",
            hint="an agent has one approval handler; leave it in place",
        )


# An author's names only: ``Extensions`` and ``api_base_url`` are an
# embedder's, still experimental (stability.md).
__all__ = ["Extension", "ExtensionContext"]
