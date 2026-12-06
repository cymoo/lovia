"""docs/en/web-tutorial.md, "Build your own harness", kept true.

The tutorial builds on what ``lovia web init`` writes, so this replays it on a
fresh project: the page's two complete files (``# app.py``, ``# test_app.py``)
over the generated ones, its template block and scripts added where it says,
and the project's own tests run. Not covered: a real model's answers, and what
the browser draws (the scripts are checked against ``window.lovia``'s members,
not run).
"""

from __future__ import annotations

import ast
import importlib.util
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from lovia.web.__main__ import main as web_main  # noqa: E402
from lovia.web.scaffold import contract  # noqa: E402

_ROOT = Path(__file__).parents[2]
_FENCE = re.compile(r"^```([\w+-]*)\n(.*?)^```", re.M | re.S)


def _fences(lang: str) -> list[tuple[str, str]]:
    page = _ROOT / "docs" / lang / "web-tutorial.md"
    return _FENCE.findall(page.read_text(encoding="utf-8"))


def _complete(name: str) -> str:
    [body] = [b for kind, b in _fences("en") if b.startswith(f"# {name}\n")]
    return body


def test_every_python_block_compiles() -> None:
    blocks = [body for kind, body in _fences("en") if kind == "python"]
    assert len(blocks) >= 6
    for body in blocks:
        ast.parse(body)
    # Step 7's code is what the final app.py holds.
    [step7] = [b for b in blocks if "def run_deps" in b and "# app.py" not in b]
    assert step7 in _complete("app.py")


def test_the_page_carries_the_same_code_in_both_languages() -> None:
    assert _fences("en") == _fences("zh")


def test_the_scripts_use_public_members_and_a_built_in_icon() -> None:
    js = "\n".join(body for kind, body in _fences("en") if kind == "js")
    members = set(contract()["api"]["members"])
    used = set(re.findall(r"\blovia\.(\w+)", js))
    assert used and used <= members, used - members
    icons = (_ROOT / "lovia/web/static/js/ui/icons.js").read_text(encoding="utf-8")
    for icon in re.findall(r"icon: '([\w-]+)'", js):
        assert re.search(rf"^\s*'?{icon}'?:", icons, re.M), icon


def test_the_final_app_builds_on_a_fresh_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "myapp"
    assert web_main(["init", str(project)]) == 0
    ui = project / "ui"

    # Step 1's tree names every file init writes.
    tree = next(b for kind, b in _fences("en") if kind == "text")
    for path in project.rglob("*"):
        assert path.name in tree, path.name
    # Step 4 quotes the generated theme's accent lines.
    theme = (ui / "theme.css").read_text(encoding="utf-8")
    light, dark = theme.split('[data-theme="dark"]')
    assert "/* --lv-accent: #2d8a6e; */" in light.split('[data-theme="light"]')[1]
    assert "/* --lv-accent: #3ecb8f; */" in dark

    # The tutorial's files and additions, where it puts them.
    for name in ("app.py", "test_app.py"):
        (project / name).write_text(_complete(name), encoding="utf-8")
    [block] = [b for kind, b in _fences("en") if kind == "html+jinja"]
    index = ui / "index.html"
    index.write_text(index.read_text(encoding="utf-8") + "\n" + block)
    extension = ui / "extension.js"
    scripts = [b for kind, b in _fences("en") if kind == "js"]
    extension.write_text(
        "\n".join([extension.read_text(encoding="utf-8"), *scripts]), encoding="utf-8"
    )

    # The app serves the page with the shop picker and guards its route.
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LOVIA_MODEL", "openai:unused")
    monkeypatch.setenv("MYAPP_TOKEN", "t0ken")
    spec = importlib.util.spec_from_file_location("tutorial_app", project / "app.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    client = TestClient(module.app)
    page = client.get("/").text
    assert 'id="shop"' in page and "/ui/extension.js" in page
    assert "registerView('orders'" in client.get("/ui/extension.js").text
    assert client.get("/orders").status_code == 401

    # Step 9: the project's own tests pass with plain pytest.
    env = {**os.environ, "PYTHONPATH": str(_ROOT)}
    for name in ("LOVIA_MODEL", "MYAPP_TOKEN"):
        env.pop(name, None)
    run = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"],
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    assert "3 passed" in run.stdout
