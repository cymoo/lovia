"""The update check behind ``lovia web``'s "new version" notice (update.py)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from lovia import Agent  # noqa: E402
from lovia.web import create_app  # noqa: E402
from lovia.web import update  # noqa: E402
from lovia.web.store import ChatStore  # noqa: E402
from lovia.web.update import CHECK_EVERY, Update, UpdateCheck  # noqa: E402

from ..scripted_provider import ScriptedProvider  # noqa: E402


def _fetching(*answers: str | None) -> tuple[list[int], update.Fetch]:
    calls: list[int] = []

    async def fetch() -> str | None:
        calls.append(1)
        return answers[min(len(calls), len(answers)) - 1]

    return calls, fetch


def _check(home: Path, fetch: update.Fetch, now: list[float]) -> UpdateCheck:
    return UpdateCheck(
        home, current="0.9.440", fetch=fetch, command="pip x", clock=lambda: now[0]
    )


# ---------------------------------------------------------- versions -


@pytest.mark.parametrize(
    ("latest", "current", "expected"),
    [
        ("0.9.452", "0.9.440", True),
        ("1.0.0", "0.9.440", True),
        ("0.10.0", "0.9.440", True),  # by number, not by text
        ("0.9.440", "0.9.440", False),
        ("0.9.439", "0.9.440", False),
        ("1.0.0rc1", "0.9.440", False),  # a pre-release is never offered
        ("0.9.452", "0.9.440.dev1", False),
        ("garbage", "0.9.440", False),
        ("0.9.²", "0.9.440", False),  # a digit to isdigit(), not to int()
    ],
)
def test_newer_compares_final_releases(
    latest: str, current: str, expected: bool
) -> None:
    assert update.newer(latest, current) is expected


def test_upgrade_command_follows_the_installer(tmp_path: Path) -> None:
    def command(python: str = "/venv/bin/python") -> str:
        return update.upgrade_command(tmp_path, python)

    # The server's own interpreter: a terminal without the venv active
    # still upgrades this installation.
    assert command() == '/venv/bin/python -m pip install -U "lovia[web]"'
    assert command("C:\\Program Files\\py.exe").startswith(
        '"C:\\Program Files\\py.exe" -m'
    )
    (tmp_path / "pyvenv.cfg").write_text("home = /usr/bin\nuv = 0.9.0\n")
    assert command() == 'uv pip install --python /venv/bin/python -U "lovia[web]"'
    (tmp_path / "pipx_metadata.json").write_text("{}")
    assert command() == "pipx upgrade lovia"
    (tmp_path / "uv-receipt.toml").write_text("")
    assert command() == "uv tool upgrade lovia"


def test_opt_out_and_checkouts_never_check(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(update, "_editable", lambda: False)
    monkeypatch.setattr(update, "__version__", "0.9.440")
    assert update.enabled()
    monkeypatch.setenv("LOVIA_UPDATE_CHECK", "0")
    assert not update.enabled()
    monkeypatch.delenv("LOVIA_UPDATE_CHECK")
    monkeypatch.setattr(update, "__version__", "1.0.0rc1")
    assert not update.enabled()
    monkeypatch.setattr(update, "__version__", "0.9.440")
    monkeypatch.setattr(update, "_editable", lambda: True)
    assert not update.enabled()


# ------------------------------------------------------------- cache -


async def test_refresh_caches_the_answer_for_eight_hours(tmp_path: Path) -> None:
    now = [1000.0]
    calls, fetch = _fetching("0.9.452", "0.9.460")
    check = _check(tmp_path, fetch, now)
    assert check.cached() is None and check.stale()
    await check.refresh()
    assert check.cached() == Update(latest="0.9.452", command="pip x")
    # Another process (the next start's banner) reads the same file.
    assert _check(tmp_path, fetch, now).cached() == Update("0.9.452", "pip x")
    now[0] += CHECK_EVERY - 1
    check.refresh_soon()
    assert calls == [1]  # still fresh: PyPI isn't asked
    now[0] += 1
    check.refresh_soon()
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert len(calls) == 2
    assert check.cached() == Update(latest="0.9.460", command="pip x")


async def test_a_failed_check_keeps_the_last_answer_and_waits(tmp_path: Path) -> None:
    now = [1000.0]
    calls, fetch = _fetching("0.9.452", None)
    check = _check(tmp_path, fetch, now)
    await check.refresh()
    now[0] += CHECK_EVERY
    await check.refresh()  # offline
    assert check.cached() == Update(latest="0.9.452", command="pip x")
    assert not check.stale()  # not asked again on every page load


async def test_up_to_date_or_garbled_cache_says_nothing(tmp_path: Path) -> None:
    now = [1000.0]
    _calls, fetch = _fetching("0.9.440")
    check = _check(tmp_path, fetch, now)
    await check.refresh()
    assert check.cached() is None
    # What the next start reads (a fresh process, nothing in memory):
    check.path.write_text("not json")
    later = _check(tmp_path, fetch, now)
    assert later.cached() is None and later.stale()
    check.path.write_text(json.dumps({"checked": now[0] + 99999, "latest": "9.9.9"}))
    assert later.stale()  # a check from the future: the clock was set back


async def test_a_home_it_cannot_write_keeps_the_answer_in_memory(
    tmp_path: Path,
) -> None:
    now = [1000.0]
    calls, fetch = _fetching("0.9.452")
    blocked = tmp_path / "file"
    blocked.write_text("")  # a file where the home directory should be
    check = _check(blocked, fetch, now)
    await check.refresh()
    assert check.cached() == Update(latest="0.9.452", command="pip x")
    check.refresh_soon()
    assert calls == [1]  # fresh in memory: PyPI isn't asked on every read


async def test_overlapping_page_loads_ask_once(tmp_path: Path) -> None:
    gate = asyncio.Event()
    calls: list[int] = []

    async def fetch() -> str | None:
        calls.append(1)
        await gate.wait()
        return "0.9.452"

    check = _check(tmp_path, fetch, [1000.0])
    check.refresh_soon()
    check.refresh_soon()
    await asyncio.sleep(0)
    gate.set()
    await asyncio.sleep(0)
    assert calls == [1]


# --------------------------------------------------------- /api/info -


def test_info_reports_an_update_only_where_the_server_checks(tmp_path: Path) -> None:
    app = create_app(
        Agent(name="bot", model=ScriptedProvider([])), store=ChatStore.in_memory()
    )
    with TestClient(app, base_url="http://localhost") as client:
        assert client.get("/api/info").json()["update"] is None  # an embedder's
        now = [1000.0]
        _calls, fetch = _fetching("0.9.452")
        app.state.deps.update = _check(tmp_path, fetch, now)
        # The first read starts the check; a later one has its answer.
        client.get("/api/info")
        assert client.get("/api/info").json()["update"] == {
            "latest": "0.9.452",
            "command": "pip x",
        }
