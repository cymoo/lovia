"""What the workspace tests share (``test_workspaces_*.py``): the sidebar
tests' server and chats (``test_sidebar.py``), a few more folders to browse
in the Add dialog, the folder list put back before every test, a page that
records its toasts, and the helpers that reach the composer's workspace chip
and the dialogs.

Folders, as the server names them (resolved): ``ws`` (where ``lovia web``
was launched: always listed, first), ``other`` (added), ``Chats`` (the
general one, always listed), and under ``extra`` some to add: ``alpha`` (with
``inner``), ``beta`` and ``empty``. ``ws`` holds a ``notes.md``, ``other``
a ``plan.md``.
"""

from __future__ import annotations

import contextlib
import json
from pathlib import Path
from typing import Any, Iterator

from ._harness import expect, new_page
from .test_models_pane import record_toasts
from .test_sidebar import EVENTS_OPEN, Site, serving_site

CHIP = "#workspace-chip"
EXTRA = ("extra/alpha/inner", "extra/beta", "extra/empty")


@contextlib.contextmanager
def serving_folders(root: Path) -> Iterator[Site]:
    # The model is never called: a message sent is answered in the browser.
    with serving_site(root, "http://127.0.0.1:9/v1") as s:
        for d in EXTRA:
            (root / d).mkdir(parents=True)
        (root / "ws" / "notes.md").write_text("notes\n")
        (root / "other" / "plan.md").write_text("plan\n")
        s.folders["extra"] = str((root / "extra").resolve())
        yield s


def reset(site: Site) -> None:
    """The folder list as the server started: ``ws``, ``other`` and Chats,
    under their own names."""
    for w in site.api("GET", "/api/workspaces")["workspaces"]:
        if w["id"]:
            site.api("DELETE", f"/api/workspaces/{w['id']}")
    site.api("PATCH", "/api/workspaces", {"root": site.folders["ws"], "name": ""})
    site.api("POST", "/api/workspaces", {"path": site.folders["other"]})


@contextlib.contextmanager
def fresh_page(browser: Any, site: Site) -> Iterator[Any]:
    reset(site)
    with new_page(browser) as page:
        page.add_init_script(EVENTS_OPEN)
        record_toasts(page)
        yield page


def chip(page: Any) -> Any:
    return page.locator(CHIP)


def menu(page: Any) -> Any:
    return page.get_by_role("menu")


def menu_entries(page: Any) -> Any:
    """An open menu's items, of either kind (a choice or an action)."""
    return menu(page).locator("[role=menuitem], [role=menuitemradio]")


def heading(page: Any) -> Any:
    """The open dialog's title."""
    return page.locator("dialog[open] h3")


def stream_bodies(page: Any) -> list[dict[str, Any]]:
    """Answer every message sent with nothing (the run never starts) and
    keep what each one asked for."""
    sent: list[dict[str, Any]] = []

    def answer(route: Any) -> None:
        sent.append(json.loads(route.request.post_data or "{}"))
        route.fulfill(status=503, body="{}", content_type="application/json")

    page.route("**/api/chat/stream", answer)
    return sent


def fulfil_json(route: Any, body: Any, status: int = 200) -> None:
    route.fulfill(status=status, body=json.dumps(body), content_type="application/json")


def web_error(code: str, message: str, hint: str = "") -> dict[str, Any]:
    """A body as the server words its errors."""
    detail = {"code": code, "message": message, **({"hint": hint} if hint else {})}
    return {"detail": detail}


def no_dialog(page: Any) -> None:
    expect(page.locator("dialog[open]")).to_have_count(0)
