"""Shared isolation for the web test suite.

The providers fall back to the credential env vars, so a developer's real
configuration must never leak into (or be touched by) tests. ``~`` is
redirected for every test below, since the CLI reads and writes lovia's
default home, ``~/.lovia``.
"""

from __future__ import annotations

import json
import logging
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

_LEAKY_VARS = (
    "OPENAI_API_KEY",
    "OPENAI_BASE_URL",
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_BASE_URL",
    "LOVIA_MODEL",
    "OPENAI_DEFAULT_MODEL",
    "ANTHROPIC_DEFAULT_MODEL",
    "LOVIA_CONTEXT_WINDOW",
    "LOVIA_WEB_TOKEN",
    "LOVIA_MAX_UPLOAD_MB",
    "LOVIA_UPLOAD_ALLOWED_EXT",
)


@pytest.fixture(autouse=True)
def _isolate_user_config(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in _LEAKY_VARS:
        monkeypatch.delenv(var, raising=False)
    # A start that pairs would open the developer's browser.
    monkeypatch.setenv("LOVIA_WEB_NO_OPEN", "1")


@pytest.fixture(autouse=True)
def fake_home(monkeypatch: pytest.MonkeyPatch, tmp_path_factory) -> Path:
    """Point ``~`` at a fresh per-test dir — never the developer's real one.

    Deliberately *outside* ``tmp_path`` (many tests chdir there and use it as
    a workspace root), so lovia's home (``~/.lovia``) and workspace listings
    never bleed into each other.
    """
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))  # Windows expanduser
    return home


@pytest.fixture
def write_config(fake_home: Path):
    """Write a ``config.json`` the CLI will pick up (the default home's, or
    ``home=``'s for a ``--home`` launch).

    The single-profile shortcut covers most tests; pass ``models=``/``roles=``
    for multi-profile shapes.
    """

    def _write(
        model: str = "openai:gpt-x",
        *,
        api_key: str | None = "sk-abcdefghijkl9876",
        base_url: str | None = None,
        context_window: int | None = None,
        vision: str = "auto",
        home: Path | None = None,
        models: list[dict] | None = None,
        roles: dict | None = None,
        search: dict | None = None,
        **sections: dict,
    ) -> Path:
        if models is None:
            profile: dict = {"id": "default", "model": model, "vision": vision}
            if api_key:
                profile["api_key"] = api_key
            if base_url:
                profile["base_url"] = base_url
            if context_window:
                profile["context_window"] = context_window
            models = [profile]
        doc: dict = {"version": 3, "models": models}
        if roles is not None:
            doc["roles"] = roles
        if search is not None:
            doc["search"] = search
        doc.update(sections)  # assistant= / skills= / mcp=
        target = (home or fake_home / ".lovia") / "config.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(doc), encoding="utf-8")
        return target

    return _write


@pytest.fixture
def own_imports() -> Iterator[None]:
    """An extension's ``site/`` or project source joins ``sys.path`` for
    good, and its package ``sys.modules``: neither past the test.

    Only what the original ``sys.path`` could not import goes. A library
    imported lazily meanwhile (httpcore, at httpx's first request) stays:
    imported again, its classes would no longer match the references
    already taken (httpx's exception map)."""
    path, modules = list(sys.path), set(sys.modules)
    roots = {Path(p or ".").resolve() for p in path}
    yield
    sys.path[:] = path
    for name in set(sys.modules) - modules:
        if not _importable_from(roots, name, sys.modules[name]):
            del sys.modules[name]


def _importable_from(roots: set[Path], name: str, module: object) -> bool:
    where = getattr(module, "__file__", None)
    if where is not None:
        file = Path(where).resolve()
        bases = [file.parent if file.name.startswith("__init__.") else file]
    else:  # a namespace package's parts; none for a builtin
        bases = [Path(p).resolve() for p in getattr(module, "__path__", ())]
    depth = name.count(".")
    return all(depth < len(b.parents) and b.parents[depth] in roots for b in bases)


@pytest.fixture(autouse=True)
def _restore_lovia_logger() -> Iterator[None]:
    """Undo enable_logging() side effects from main() tests.

    It sets propagate=False on the "lovia" logger, which would silently
    break caplog for every later test in the session.
    """
    logger = logging.getLogger("lovia")
    level, propagate, handlers = logger.level, logger.propagate, list(logger.handlers)
    yield
    logger.setLevel(level)
    logger.propagate = propagate
    logger.handlers[:] = handlers
