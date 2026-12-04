"""What the Files viewer's browser tests share (``test_files_viewer_render.py``,
``test_files_viewer_versions.py``): a plain folder holding a file of every
kind the viewer draws, a git repository beside it, chats on both, and a
server on them. No model is ever called.

``ws`` is not a git work tree: CHAT kept a version of ``notes.md`` (``OLD``,
the file now ``NEW``), and of ``log.txt``. ``repo`` is: its ``app.py`` is
changed since HEAD and ``gone.txt`` deleted, with no version kept.
"""

from __future__ import annotations

import base64
import contextlib
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Iterator

# 32 hex, as the page mints them: any other id keeps no versions.
CHAT, OTHER, REPO_CHAT = "a" * 32, "b" * 32, "c" * 32
OLD, NEW = "# Notes\n\nold line\n", "# Notes\n\nnew line\n"
LOG_OLD, LOG_NEW = "log before\n", "log after\n"

DOC = """# Title

See [the guide](docs/guide.md), [the picture](pic.png),
[the site](https://example.com/page) and [a section](#title).

![a dot](pic.png)

```python
def f():
    return 1
```
"""
# 1x1, opaque.
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)
LONG = "".join(f"line {i}\n" for i in range(1, 601))  # past a 500-line page

FILES: dict[str, str | bytes] = {
    "notes.md": NEW,
    "log.txt": LOG_NEW,
    "doc.md": DOC,
    "docs/guide.md": "# Guide\n\nBack to [the doc](../doc.md).\n",
    # No docs/README.md: the link reads from the root instead.
    "docs/link.md": "Read [the readme](README.md).\n",
    "README.md": "# Readme\n\nroot readme\n",
    "code.py": "def f():\n    return 1\n",
    "plain.txt": "plain text\n",
    "table.csv": "name,n\nb,10\na,9\nc,100\n",
    "tabs.tsv": "x\ty\n1\t2\n",
    "one.csv": "only,a,header\n",
    "long.txt": LONG,
    "long.csv": "n\n" + "".join(f"{i}\n" for i in range(600)),
    "blob.bin": b"\x00\x01\x02binary",
    "pic.png": PNG,
    "shape.svg": '<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8"/>',
    "doc.pdf": b"%PDF-1.1\n%\xe2\xe3\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n",
    "page.html": "<!doctype html><p>a page</p>",
}


def seed(home: str, ws: str, repo: str) -> None:
    """Three chats (CHAT and OTHER on ``ws``, REPO_CHAT on ``repo``), and the
    versions CHAT kept. Runs under the server's interpreter."""
    import asyncio

    from lovia.transcript import AssistantTextEntry, InputEntry
    from lovia.web.originals import Originals, Version, originals_root
    from lovia.web.store import ChatStore

    async def write() -> None:
        store = ChatStore.sqlite(str(Path(home) / "lovia.db"))
        for sid, root in ((CHAT, ws), (OTHER, ws), (REPO_CHAT, repo)):
            entries = [
                InputEntry(role="user", content=f"Edit the notes ({sid})"),
                AssistantTextEntry(content="Done."),
            ]
            await store.session.append(sid, entries, run_id=f"run-{sid}")
            await store.upsert(sid, agent="lovia", title=sid, workspace_root=root)
        root = originals_root(store)
        assert root is not None
        kept = Originals(root)
        where = Path(ws).resolve().as_posix()
        for path, before in (("notes.md", OLD), ("log.txt", LOG_OLD)):
            version = Version(turn=f"run-{CHAT}:0", label="Edit the notes")
            assert await kept.add(CHAT, where, path, version, before.encode())

    asyncio.run(write())


if __name__ == "__main__":  # the seeding half, under the server's interpreter
    seed(*sys.argv[2:5])
    sys.exit(0)


import pytest  # noqa: E402  (not needed by the seeding half)

from ._harness import expect, load, new_page, server_python, serving  # noqa: E402


def _git(repo: Path, *args: str) -> None:
    ident = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run(["git", "-C", str(repo), *ident, *args], check=True)


def _write(root: Path, rel: str, data: str | bytes) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, bytes):
        path.write_bytes(data)
    else:
        path.write_text(data)


class Site:
    def __init__(self, url: str, ws: Path, repo: Path) -> None:
        self.url, self.ws, self.repo = url, ws, repo

    def reset(self) -> None:
        """Every file of ``ws`` as the chats left it."""
        for rel, data in FILES.items():
            _write(self.ws, rel, data)


@contextlib.contextmanager
def serving_site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Site]:
    """The folders, the chats and a server on them (a module's ``site``)."""
    root = tmp_path_factory.mktemp("files-viewer")
    home, ws, repo = root / "home", root / "ws", root / "repo"
    for d in (home, ws, repo):
        d.mkdir()
    for rel, data in FILES.items():
        _write(ws, rel, data)
    _write(repo, "app.py", "x = 1\ny = 1\n")
    _write(repo, "gone.txt", "was here\n")
    _git(repo, "init", "-q")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "first")
    _write(repo, "app.py", "x = 2\ny = 1\n")
    (repo / "gone.txt").unlink()
    model = {
        "id": "stub",
        "name": "stub",
        "model": "stub",
        "flavor": "openai",
        "base_url": "http://127.0.0.1:9/v1",
        "api_key": "x",
        "context_window": 128000,
        "vision": "off",
    }
    config = {
        "version": 3,
        "models": [model],
        "roles": {"chat": "stub", "aux": "stub"},
        "skills": {"dirs": []},
    }
    (home / "config.json").write_text(json.dumps(config))
    subprocess.run(
        [server_python(), __file__, "--seed", str(home), str(ws), str(repo)],
        check=True,
    )

    def command(port: int) -> list[str]:
        return ["-m", "lovia.web", "--port", str(port), "--home", str(home), str(ws)]

    with serving(command, root) as url:
        yield Site(url, ws, repo)


@contextlib.contextmanager
def fresh_page(browser: Any, site: Site) -> Iterator[Any]:
    """A page of its own, the clipboard readable, ``ws`` put back."""
    site.reset()
    with new_page(browser) as page:
        page.context.grant_permissions(["clipboard-read", "clipboard-write"])
        yield page


BODY, NAME = "#files-viewer-body", "#files-viewer-name"
ROWS = "#files-list .lv-file-row"
HIDDEN = r"\blv-hidden\b"


def row(page: Any, path: str) -> Any:
    return page.locator(f'{ROWS}[data-path="{path}"]')


def open_chat(page: Any, site: Site, chat: str, tab: str = "browse") -> None:
    """The chat, its panel open on ``tab``."""
    load(page, f"{site.url}?session={chat}")
    if page.get_attribute("#files-btn", "aria-expanded") != "true":
        page.click("#files-btn")  # the panel stays open across loads
    page.click(f"#files-tab-{tab}")
    expect(page.locator("#files-list")).not_to_have_text(re.compile(r"^(Loading…)?$"))


def open_file(page: Any, path: str) -> None:
    """Open ``path`` from the list (a folder's file: the folder opens first)."""
    if page.locator("#files-viewer-back").is_visible():
        page.click("#files-viewer-back")  # the open file covers the list
    if "/" in path and not row(page, path).is_visible():
        row(page, path.rsplit("/", 1)[0]).click()
    row(page, path).click()
    expect(page.locator(NAME)).to_have_text(path.rsplit("/", 1)[-1])


def header_action(page: Any, button: str, item: str) -> None:
    """Press a header button, or its item in "⋯" where the panel folded it."""
    if page.locator(button).is_visible():
        page.click(button)
        return
    page.click("#files-more")
    page.locator(".lv-popup-menu [role^=menuitem]").filter(has_text=item).click()


def expect_clipboard(page: Any, text: str) -> None:
    """The clipboard comes to hold ``text`` (a copy is written async)."""
    poll = """want => {
        navigator.clipboard.readText().then((t) => { window.__clip = t; });
        return window.__clip === want;
    }"""
    try:
        page.wait_for_function(poll, arg=text)
    except Exception:  # noqa: BLE001 — say what it holds instead
        holds = page.evaluate("() => navigator.clipboard.readText()")
        assert holds == text, f"the clipboard holds {holds!r}"
        raise


def settle(page: Any) -> None:
    """Give the page's handlers their turn."""
    page.evaluate(
        "() => new Promise(r => requestAnimationFrame(() => setTimeout(r, 50)))"
    )
