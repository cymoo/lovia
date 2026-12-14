"""Whether a newer lovia is on PyPI — for ``lovia web``'s own users.

Only the CLI wires an :class:`UpdateCheck` in (``RouterDeps.update``): an app
built with ``create_app`` / ``default_app`` belongs to its embedder, whose
lock file decides the version, so it never asks. Nothing here upgrades
anything; it says which version is out and the command that installs it.

PyPI is asked at most once per :data:`CHECK_EVERY`, in the background, and
the answer kept in ``<home>/update.json`` — so the startup banner reads it
without going online. ``LOVIA_UPDATE_CHECK=0`` turns it all off.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

from .. import __version__

logger = logging.getLogger(__name__)

CHECK_EVERY = 8 * 3600.0
"""Seconds between two questions to PyPI."""
PYPI_URL = "https://pypi.org/pypi/{package}/json"
OPT_OUT_ENV = "LOVIA_UPDATE_CHECK"
_CACHE = "update.json"

Fetch = Callable[[], Awaitable[str | None]]
"""Returns the latest version PyPI lists, or ``None`` when it can't say."""


@dataclass(frozen=True)
class Update:
    """A newer release, and the command that installs it here."""

    latest: str
    command: str


def _release(version: str) -> tuple[int, ...] | None:
    """``"0.9.440"`` as ``(0, 9, 440)``; ``None`` for anything else
    (a pre-release, a local build), which is never compared."""
    parts = version.strip().split(".")
    # isascii: "²".isdigit() holds, and int() would raise on it.
    if not all(part.isascii() and part.isdigit() for part in parts):
        return None
    return tuple(int(part) for part in parts)


def _checked(data: dict[str, object]) -> float:
    checked = data.get("checked")
    return float(checked) if isinstance(checked, (int, float)) else float("-inf")


def newer(latest: str, current: str) -> bool:
    """Whether ``latest`` is a later final release than ``current``."""
    a, b = _release(latest), _release(current)
    return a is not None and b is not None and a > b


def upgrade_command(prefix: str | Path | None = None, python: str | None = None) -> str:
    """The command that upgrades lovia in the environment at ``prefix``
    running ``python`` (default: this one), by what installed it. It names
    the interpreter, so a terminal without the environment active still
    upgrades the right one."""
    env = Path(prefix if prefix is not None else sys.prefix)
    if (env / "uv-receipt.toml").exists():
        return "uv tool upgrade lovia"
    if (env / "pipx_metadata.json").exists():
        return "pipx upgrade lovia"
    exe = python if python is not None else sys.executable
    exe = f'"{exe}"' if " " in exe else exe
    try:
        made_by_uv = "\nuv = " in "\n" + (env / "pyvenv.cfg").read_text("utf-8")
    except OSError:
        made_by_uv = False
    if made_by_uv:  # uv's virtualenvs come without pip
        return f'uv pip install --python {exe} -U "lovia[web]"'
    return f'{exe} -m pip install -U "lovia[web]"'


def _editable() -> bool:
    """Whether lovia runs from a source checkout (``pip install -e``)."""
    from importlib.metadata import PackageNotFoundError, distribution

    try:
        text = distribution("lovia").read_text("direct_url.json")
    except PackageNotFoundError:
        return True  # not installed at all: a checkout on sys.path
    if not text:
        return False
    try:
        return bool(json.loads(text).get("dir_info", {}).get("editable"))
    except (ValueError, AttributeError):
        return False


def opted_out() -> bool:
    """Whether :data:`OPT_OUT_ENV` says to ask PyPI nothing."""
    return os.environ.get(OPT_OUT_ENV, "").strip().lower() in {
        "0",
        "false",
        "no",
        "off",
    }


def enabled() -> bool:
    """Whether this process should check: not opted out, not a checkout,
    not a pre-release (whose user follows the repository instead)."""
    return not opted_out() and _release(__version__) is not None and not _editable()


async def fetch_latest(package: str = "lovia") -> str | None:
    """PyPI's latest release of ``package``, through the proxy and TLS
    settings every client lovia builds follows."""
    import httpx

    from ..http_config import client_options

    try:
        async with httpx.AsyncClient(timeout=10.0, **client_options()) as client:
            response = await client.get(PYPI_URL.format(package=package))
            response.raise_for_status()
            version = response.json()["info"]["version"]
    except Exception as exc:  # offline, a proxy, a changed answer: try later
        logger.debug("update check failed: %s", exc)
        return None
    return version if isinstance(version, str) else None


class UpdateCheck:
    """The cached answer, and the background refresh that keeps it fresh."""

    def __init__(
        self,
        home: str | Path,
        *,
        current: str = __version__,
        fetch: Fetch = fetch_latest,
        command: str | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.path = Path(home) / _CACHE
        self.current = current
        self._fetch = fetch
        self._command = command
        self._clock = clock
        self._task: asyncio.Task[None] | None = None
        # This process's last answer, for a home it could not write to.
        self._kept: dict[str, object] = {}

    def _read(self) -> dict[str, object]:
        """The latest answer: the file's (another process may have written
        it), or this process's own where that is newer."""
        try:
            data = json.loads(self.path.read_text("utf-8"))
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        return self._kept if _checked(self._kept) > _checked(data) else data

    def cached(self) -> Update | None:
        """The newer release last seen, if any — read from disk, never online."""
        latest = self._read().get("latest")
        if not isinstance(latest, str) or not newer(latest, self.current):
            return None
        if self._command is None:
            self._command = upgrade_command()
        return Update(latest=latest, command=self._command)

    def stale(self) -> bool:
        age = self._clock() - _checked(self._read())
        return not 0 <= age < CHECK_EVERY  # a clock set back counts as stale

    def refresh_soon(self) -> None:
        """Ask PyPI in the background if the answer is stale; returns at once.
        Must run on the event loop."""
        if self._task is not None and not self._task.done():
            return
        if not self.stale():
            return
        self._task = asyncio.get_running_loop().create_task(self.refresh())

    async def refresh(self) -> None:
        latest = await self._fetch()
        # A failed check is recorded too: it waits its turn, not every page load.
        data: dict[str, object] = {"checked": self._clock()}
        if latest is not None:
            data["latest"] = latest
        else:
            previous = self._read().get("latest")
            if isinstance(previous, str):
                data["latest"] = previous
        self._kept = data
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(f".{_CACHE}.tmp")
            tmp.write_text(json.dumps(data), "utf-8")
            os.replace(tmp, self.path)
        except OSError as exc:
            logger.debug("update check not saved: %s", exc)
