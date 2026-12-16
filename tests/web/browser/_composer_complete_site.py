"""What the ``test_composer_complete_*.py`` tests share: ``lovia web`` on the
model stub of ``_chat_widgets_site.py``, in a folder holding a few files and
project skills (``.agents/skills``), and how a test reads the composer's
``/`` and ``@`` menus (``chat/composer/composer-complete.js``).
"""

from __future__ import annotations

import contextlib
import re
from pathlib import Path
from typing import Any, Iterator

from ._chat_widgets_site import Site, config, serving_site
from ._harness import expect

PROMPT = "#prompt"

# The workspace's files; `.agents/` is a dotfile folder, so not one of them.
FILES = (
    "README.md",
    "docs/guide.md",
    "src/app.py",
    "src/util/helpers.py",
    "notes/my file.txt",
)

# The files of the other folder lovia web knows (``site.other``).
OTHER_FILES = ("other-notes.md",)

# The project's skills, in the order the catalog lists them (by name).
# `goal` is hidden by the built-in command of that name.
SKILLS = (
    ("code-deploy", "Deploy from a branch"),
    ("debug-log", "Read the server logs"),
    ("deploy", "Ship the build"),
    ("goal", "A skill the command hides"),
    ("summarize", "Sum up a document"),
)


@contextlib.contextmanager
def serving_complete(root: Path, model_url: str) -> Iterator[Site]:
    """``lovia web`` in ``root/ws`` on the model stub at ``model_url``, its
    folders holding :data:`FILES`, :data:`OTHER_FILES` and :data:`SKILLS`."""
    # No extensions: lovia's own skill, which comes with them, would join the
    # skills the menus are drawn from.
    with serving_site(root, config(model_url), ("--no-extensions",)) as s:
        ws = Path(s.ws)
        for rel in FILES:
            (ws / rel).parent.mkdir(parents=True, exist_ok=True)
            (ws / rel).write_text("x\n")
        for rel in OTHER_FILES:
            (Path(s.other) / rel).write_text("x\n")
        for name, description in SKILLS:
            write_skill(ws, name, description)
        yield s


def write_skill(ws: Path, name: str, description: str) -> Path:
    """A project skill in ``ws``; its folder."""
    d = ws / ".agents" / "skills" / name
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {description}\n---\nDo it.\n"
    )
    return d


def slash_menu(page: Any) -> Any:
    return page.get_by_role("listbox", name="Commands and skills")


def file_menu(page: Any) -> Any:
    return page.get_by_role("listbox", name="Files")


def options(menu: Any) -> Any:
    return menu.get_by_role("option")


def labels(menu: Any) -> Any:
    """The options' names (a command's argument placeholder included)."""
    return menu.locator(".lv-popup-menu-label")


RECAP = "Sum up this chat in three lines."


def add_recap(page: Any) -> None:
    """Give the page `/recap`: a command taking nothing, that sends ``RECAP``."""
    page.evaluate(
        "text => void window.lovia.registerCommand('recap', {"
        " description: 'Sum up this chat', run: () => void window.lovia.send(text) })",
        RECAP,
    )


def no_menu(page: Any) -> None:
    """Expect no completion menu on the page, and the composer to say so."""
    expect(page.get_by_role("listbox")).to_have_count(0)
    expect(page.locator(PROMPT)).not_to_have_attribute("aria-controls", re.compile("."))
    expect(page.locator(PROMPT)).not_to_have_attribute(
        "aria-activedescendant", re.compile(".")
    )


def chat_row(page: Any, title: str) -> Any:
    return page.locator("#sessions-list .lv-session-item", has_text=title)


def type_in(page: Any, text: str) -> None:
    """Type ``text`` into the composer, a key at a time, as a user does."""
    page.locator(PROMPT).focus()
    page.keyboard.type(text)


def caret(page: Any) -> list:
    """The composer's selection: [start, end]."""
    return page.evaluate(
        "() => { const p = document.getElementById('prompt');"
        " return [p.selectionStart, p.selectionEnd]; }"
    )


def focused(page: Any) -> str:
    return page.evaluate("() => document.activeElement?.id ?? ''")


def asked(page: Any, path: str) -> list:
    """Every request to ``path`` (an ``/api/…`` route) the page sends from
    now on, as the list fills."""
    sent: list = []
    page.on(
        "request",
        lambda r: sent.append(r.url) if path in r.url.split("?")[0] else None,
    )
    return sent
