"""Tests for ``--check`` and the startup banner (``lovia.web.config``)."""

from __future__ import annotations

import io
import re
from pathlib import Path

import httpx
import pytest

pytest.importorskip("fastapi")

from lovia.web.config import (  # noqa: E402
    Connection,
    ModelProfile,
    format_banner,
    mask_key,
    run_check,
)


def _conn(model: str = "openai:gpt-5.5", **overrides: object) -> Connection:
    conn = Connection.from_profile(ModelProfile(id="c", model=model))
    for key, value in overrides.items():
        setattr(conn, key, value)
    return conn


def _listing_transport(*ids: str) -> httpx.MockTransport:
    return httpx.MockTransport(
        lambda request: httpx.Response(200, json={"data": [{"id": i} for i in ids]})
    )


# ------------------------------------------------------------- run_check -


def test_run_check_ok(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    out = io.StringIO()
    rc = run_check(
        _conn(api_key="sk-abcdefghijkl1234"),
        version="1.0",
        out=out,
        transport=_listing_transport("gpt-5.5"),
    )
    assert rc == 0
    text = out.getvalue()
    assert "configuration check" in text
    assert "✓ endpoint reachable" in text
    assert "~/.lovia/config.json (absent)" in text
    assert "./.lovia" not in text


def test_run_check_auth_failure_is_exit_2(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    out = io.StringIO()
    rc = run_check(
        _conn(api_key="sk-bad"),
        version="1.0",
        out=out,
        transport=httpx.MockTransport(lambda request: httpx.Response(401)),
    )
    assert rc == 2
    assert "✗ authentication failed" in out.getvalue()


def test_run_check_missing_config_is_exit_2_without_probing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    out = io.StringIO()
    rc = run_check(Connection(), version="1.0", out=out)
    assert rc == 2
    text = out.getvalue()
    assert "missing: model" in text
    # The recovery hint points at the one configuration surface: the web UI.
    assert "Settings" in text


def test_run_check_warns_about_unlisted_models(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    out = io.StringIO()
    rc = run_check(
        _conn(model="openai:gpt-5.6", api_key="sk-abcdefghijkl1234"),
        version="1.0",
        out=out,
        transport=_listing_transport("gpt-5.5", "gpt-5.5-mini"),
    )
    assert rc == 0  # warn-only: partial gateway listings never block
    text = out.getvalue()
    assert "does not list 'gpt-5.6'" in text
    assert "close: gpt-5.5" in text


# ------------------------------------------------------------ check rows -


def test_mask_key() -> None:
    assert mask_key(None) == "(none)"
    assert mask_key("short") == "…"
    assert mask_key("sk-abcdefghijkl1234") == "sk-…1234"


def _check_text(conn: Connection) -> str:
    out = io.StringIO()
    run_check(conn, version="1.0", out=out, transport=_listing_transport())
    return out.getvalue()


def test_check_shows_the_connection_values(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    text = _check_text(_conn(api_key="sk-abcdefghijkl1234"))
    assert "openai:gpt-5.5" in text
    assert "sk-…1234" in text
    # api.openai.com publishes no window: it is learned from the first overflow.
    assert "auto (reactive overflow handling)" in text


def test_check_keyless_gateway(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    conn = Connection.from_profile(
        ModelProfile(id="g", model="mystery", base_url="http://gw/v1")
    )
    assert "(none — endpoint does not require one)" in _check_text(conn)


def test_check_names_the_env_key_fallback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A key left out of the config but present in the provider env is said."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-from-env")
    text = _check_text(_conn())  # no api_key stored
    assert "OPENAI_API_KEY from the environment applies" in text


# ----------------------------------------------------------------- banner -


def test_banner_plain() -> None:
    text = format_banner("http://127.0.0.1:8000", version="0.9.0")
    assert text == "  ◆ lovia  http://127.0.0.1:8000\n    0.9.0 · Ctrl+C to stop"
    assert "\033" not in text


def test_banner_notes_follow_the_version_line() -> None:
    text = format_banner("http://x:1", version="0.9.0", notes=["no model yet"])
    assert text.splitlines()[2] == "    no model yet"


def test_banner_colored_keeps_the_same_characters() -> None:
    text = format_banner("http://127.0.0.1:8000", version="0.9.0", color=True)
    first, second = text.splitlines()
    assert first == "  \033[36m◆\033[0m lovia  \033[1mhttp://127.0.0.1:8000\033[0m"
    assert second == "    \033[2m0.9.0 · Ctrl+C to stop\033[0m"
    plain = format_banner("http://127.0.0.1:8000", version="0.9.0")
    assert re.sub(r"\033\[\d+m", "", text) == plain
