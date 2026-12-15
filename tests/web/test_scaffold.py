"""``lovia web init`` / ``init-ui``: a starter project, a starter UI directory."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from lovia import Agent, __version__  # noqa: E402
from lovia.web import ChatUI, create_app  # noqa: E402
from lovia.web.__main__ import main as web_main  # noqa: E402
from lovia.web.scaffold import FILES, _TYPES, _parts, contract, init_ui  # noqa: E402
from lovia.web.store import ChatStore  # noqa: E402

from ..scripted_provider import ScriptedProvider  # noqa: E402

_ROOT = Path(__file__).parents[2]


def test_writes_files_that_mirror_the_bundled_page(tmp_path: Path) -> None:
    written = init_ui(tmp_path / "ui")
    assert [p.name for p in written] == [
        "index.html",
        "theme.css",
        "extension.js",
        "lovia.d.ts",
    ]

    page = (tmp_path / "ui" / "index.html").read_text()
    assert page.startswith('{% extends "lovia/index.html" %}')
    for block in ("head", "sidebar_footer", "welcome", "body_end"):
        assert f"{{% block {block} %}}" in page

    theme = (tmp_path / "ui" / "theme.css").read_text()
    # Every token commented out, so the scaffold alone changes nothing.
    assert not re.search(r"^\s*--", theme, re.M)
    # Colors per theme, shared tokens on :root.
    root, light, dark = re.findall(r"\{([^{}]*)\}", theme)
    assert "--lv-radius:" in root and "--lv-accent:" not in root
    assert "/* --lv-accent: #2d8a6e; */" in light
    assert "/* --lv-accent: #3ecb8f; */" in dark
    # Syntax colours are per-theme tokens too.
    for kind in ("keyword", "string", "number", "title", "attr", "builtin", "comment"):
        assert f"--lv-code-{kind}:" in light and f"--lv-code-{kind}:" in dark
    assert "/* --lv-code-keyword: #7b3fa3; */" in light
    assert "/* --lv-code-keyword: #b7a4f0; */" in dark

    # The types ride along, referenced relatively: the directory works from
    # any checkout, not just this machine's site-packages.
    extension = (tmp_path / "ui" / "extension.js").read_text()
    assert '/// <reference path="./lovia.d.ts" />' in extension
    assert (tmp_path / "ui" / "lovia.d.ts").read_text() == _TYPES.read_text()


def test_types_refreshes_only_the_types(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ui = tmp_path / "ui"
    init_ui(ui)
    (ui / "lovia.d.ts").write_text("// stale")
    (ui / "theme.css").write_text("mine")
    assert web_main(["init-ui", str(ui), "--types"]) == 0
    assert capsys.readouterr().out.strip() == f"wrote {ui / 'lovia.d.ts'}"
    assert (ui / "lovia.d.ts").read_text() == _TYPES.read_text()
    assert (ui / "theme.css").read_text() == "mine"


def test_refuses_to_overwrite(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "ui").mkdir()
    (tmp_path / "ui" / "theme.css").write_text("mine")
    assert web_main(["init-ui", str(tmp_path / "ui")]) == 1
    assert "refusing to overwrite" in capsys.readouterr().err
    assert (tmp_path / "ui" / "theme.css").read_text() == "mine"
    assert not (tmp_path / "ui" / "index.html").exists()


def test_the_scaffold_serves_as_is(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert web_main(["init-ui", str(tmp_path / "ui")]) == 0
    assert "ChatUI(assets=" in capsys.readouterr().out
    ui = ChatUI(assets=tmp_path / "ui", scripts=["extension.js"], styles=["theme.css"])
    agent = Agent(name="bot", model=ScriptedProvider([]))
    app = create_app(agent, ui=ui, titles=False, store=ChatStore.in_memory())
    client = TestClient(app)
    page = client.get("/")
    assert page.status_code == 200
    assert "/ui/theme.css" in page.text and "/ui/extension.js" in page.text
    assert client.get("/ui/theme.css").status_code == 200
    assert client.get("/ui/extension.js").status_code == 200
    assert client.get("/ui/lovia.d.ts").status_code == 200


def test_init_writes_a_project_that_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "myapp"
    assert web_main(["init", str(project)]) == 0
    assert sorted(p.relative_to(project).as_posix() for p in project.rglob("*")) == [
        "app.py",
        "test_app.py",
        "ui",
        *(f"ui/{name}" for name in sorted(FILES)),
    ]

    # app.py imports from anywhere and serves its ui/.
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LOVIA_MODEL", "openai:unused")
    spec = importlib.util.spec_from_file_location("app", project / "app.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    client = TestClient(module.app)
    assert "/ui/theme.css" in client.get("/").text
    assert client.get("/ui/extension.js").status_code == 200

    # Its tests pass with plain pytest, from the project directory.
    env = {**os.environ, "PYTHONPATH": str(_ROOT)}
    env.pop("LOVIA_MODEL", None)
    run = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"],
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    assert "1 passed" in run.stdout


def test_init_refuses_to_overwrite(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "ui").mkdir()
    (tmp_path / "ui" / "theme.css").write_text("mine")
    assert web_main(["init", str(tmp_path)]) == 1
    assert "refusing to overwrite" in capsys.readouterr().err
    assert [p.name for p in tmp_path.rglob("*")] == ["ui", "theme.css"]


_COVERED_PARTS = {
    "sidebar", "sidebar-header", "sidebar-nav", "topbar", "topbar-actions",
    "transcript", "turn", "tool", "composer", "welcome", "view", "sessions",
    "new-chat", "language",
}  # fmt: skip


def _doc_names(page: str, heading: str, table_head: str, column: int) -> set[str]:
    """The backticked names in one column of a table in docs/en/``page``."""
    doc = (_ROOT / "docs" / "en" / page).read_text()
    section = doc[doc.index(heading) :]
    table = section[section.index(table_head) :].split("\n\n")[0]
    names: set[str] = set()
    for row in table.splitlines()[2:]:
        cell = row.split(" | ")[column].strip("| ")
        while (bare := re.sub(r"\([^()]*\)", "", cell)) != cell:
            cell = bare  # parentheses qualify a name: data-role="user", …
        names.update(re.findall(r"`([\w-]+)", cell))
    return names


def test_the_contract_holds_what_the_docs_document(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert web_main(["contract"]) == 0
    out = capsys.readouterr().out
    data = json.loads(out)
    assert out == json.dumps(data, indent=2, sort_keys=True) + "\n"
    assert data == contract() and data["version"] == __version__

    page, ext = "web-customizing.md", "web-extensions.md"
    blocks = _doc_names(page, "## Template blocks", "| Block |", 0)
    assert blocks == set(data["blocks"])
    members = _doc_names(ext, "## Extension scripts", "| `window.lovia` |", 0)
    assert members == set(data["api"]["members"])
    assert {"chat", "run-start", "run-end"} <= set(data["api"]["events"])
    assert "agent" not in data["api"]["events"]  # removed: `state` carries it
    # Every part and token the page has is documented; stability.md covers
    # the structural parts, the rest may change.
    covered = _doc_names(page, "## Styling", "| Region |", 1)
    assert covered == _COVERED_PARTS
    may_change = _doc_names(page, "## Styling", "| Region |", 2)
    assert not covered & may_change
    assert covered | may_change == set(data["parts"])
    tokens = _doc_names(page, "## Styling", "| Tokens |", 0)
    assert tokens == set(data["tokens"])
    assert {"nav.newChat", "composer.placeholder"} <= set(data["messages"])


def test_the_contract_names_an_extensions_surface_as_documented() -> None:
    from lovia.web import extensions

    ext = contract()["extensions"]
    assert ext == {
        "entry_point": "lovia.web.extensions",
        "fields": [
            "customize", "lifespan", "router", "scripts", "skills", "static", "styles",
        ],
        "context": ["api", "data", "events", "model"],
        "bridge": [
            "Ask", "Bridge", "File", "Folder", "Notice", "Send", "Text", "Typing",
        ],
        "testing": ["ServedExtension", "serve_extension"],
        "connection_events": ["open", "close"],
    }  # fmt: skip
    assert extensions.__all__ == ["Extension", "ExtensionContext"]

    doc = (_ROOT / "docs" / "en" / "web-ui.md").read_text()
    section = doc[doc.index("## Extensions (beta)") :].split("\n## ")[0]
    fields = _doc_names("web-ui.md", "## Extensions (beta)", "| Field |", 0)
    assert fields == set(ext["fields"])
    told = section[section.index("receives an `ExtensionContext`") :]
    told = told.split("\n\n")[0]
    assert all(re.search(rf"`{n}(\(\))?`", told) for n in ext["context"])
    assert all(f'`("{n}", {{}})`' in section for n in ext["connection_events"])
    rows = (_ROOT / "docs" / "en" / "stability.md").read_text().splitlines()
    row = next(r for r in rows if r.startswith("| `lovia.web.bridge`"))
    assert set(re.findall(r"`(\w+)`", row.split(" | ")[1])) >= set(ext["bridge"])


def test_the_documented_form_controls_are_styled() -> None:
    """web-extensions.md#form-controls: each class it names has a rule."""
    doc = (_ROOT / "docs" / "en" / "web-extensions.md").read_text()
    section = doc[doc.index("## Form controls") :].split("\n## ")[0]
    classes = set(re.findall(r"\blv-[\w-]+", section))
    assert {"lv-btn-primary", "lv-input", "lv-switch-knob"} <= classes
    css = (_ROOT / "lovia" / "web" / "static" / "styles.css").read_text()
    assert sorted(c for c in classes if not re.search(rf"\.{c}(?![\w-])", css)) == []


def test_every_storage_key_starts_with_lovia() -> None:
    """stability.md: a host's sign-out clears the page's keys by that prefix."""
    web = _ROOT / "lovia" / "web"
    keys: set[str] = set()
    for path in [
        web / "templates" / "index.html",
        *(web / "static" / "js").rglob("*.js"),
    ]:
        src = path.read_text(encoding="utf-8")
        if "Storage" not in src:
            continue
        # A key written in the call, or held in a `…KEY` / `…PREFIX` constant.
        keys.update(re.findall(r"Storage\??\.\w+Item\(\s*['\"]([^'\"]+)", src))
        keys.update(re.findall(r"\b\w*(?:KEY|PREFIX) = ['\"]([^'\"]+)", src))
    assert {"lovia-theme", "lovia-plan-open", "lovia-draft:"} <= keys
    assert sorted(k for k in keys if not k.startswith("lovia-")) == []


def test_a_part_named_at_run_time_fails_the_contract() -> None:
    assert _parts(
        [
            '<a data-part="one">',
            "el.dataset.part = 'two'; if (el.dataset.part === x) {}",
            "box.setAttribute('data-part', 'three'); q('[data-part=\"${p}\"]');",
            "html`<div data-part=${view.part}>`; chip({ part: 'four' });",
        ]
    ) == ["four", "one", "three", "two"]
    for dynamic in (
        "el.dataset.part = name;",
        "el.setAttribute('data-part', name);",
        "html`<div data-part=${kind}>`",
    ):
        with pytest.raises(ValueError, match="data-part set from a variable"):
            _parts([dynamic])
