"""The skill lovia ships (``lovia/web/skills``): what it names exists in
this lovia, and a built wheel carries it where extensions find it."""

from __future__ import annotations

import importlib
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any

import pytest

from lovia.web.config.skills import BUILTIN_SKILLS
from lovia.web.scaffold import contract

REPO = Path(__file__).parents[2]
SKILL = BUILTIN_SKILLS / "write-lovia-extension"
FILES = sorted(p for p in SKILL.rglob("*") if p.is_file())
TEXT = {p.relative_to(SKILL).as_posix(): p.read_text("utf-8") for p in FILES}
ALL = "\n".join(TEXT.values())
SPANS = re.findall(r"`([^`\n]+)`", ALL)


def test_the_skill_parses_and_every_file_it_names_is_there() -> None:
    from lovia.plugins.skills import DirectorySkillSource

    meta = DirectorySkillSource(BUILTIN_SKILLS)._read_metadata(SKILL)
    assert meta is not None and meta.name == "write-lovia-extension"
    named = set(re.findall(r"references/[\w.-]+\.md", ALL))
    assert named == {n for n in TEXT if n.startswith("references/")}


def test_every_contract_name_it_uses_is_in_this_lovia() -> None:
    names = contract()
    ext = names["extensions"]
    assert set(re.findall(r"\bctx\.(\w+)", ALL)) <= set(ext["context"])
    assert set(re.findall(r"--lv-[\w-]+", ALL)) <= set(names["tokens"])
    assert ext["entry_point"] in ALL
    members = set(names["api"]["members"])
    for dotted in re.findall(r"\blovia(?:\.\w+)+", ALL):
        head = dotted.split(".")[1]
        if head in members or dotted == "lovia.d.ts":  # the page's, or its types
            continue
        _resolve(dotted)  # a Python module or a name in one
    assert {
        m for m in re.findall(r"\blovia\.([a-z]\w*)\(", TEXT["references/page.md"])
    } <= (members)
    # The reference lists Extension's fields, all of them and no others.
    fields = TEXT["references/extension.md"].split("## Fields", 1)[1].split("\n## ")[0]
    listed = {
        name
        for line in fields.splitlines()
        if line.startswith("- `")
        for name in re.findall(r"`(\w+)`", line.split(":", 1)[0])
    }
    assert listed == set(ext["fields"])


def _resolve(dotted: str) -> None:
    parts = dotted.split(".")
    for cut in range(len(parts), 0, -1):
        try:
            found: Any = importlib.import_module(".".join(parts[:cut]))
        except ImportError:
            continue
        for attr in parts[cut:]:
            found = getattr(found, attr)
        return
    raise AssertionError(f"{dotted} is not in lovia")


def test_every_python_import_it_shows_works() -> None:
    imports = re.findall(r"^from (lovia[\w.]*) import ([\w, ]+)$", ALL, re.M)
    assert imports
    for module, names in imports:
        loaded = importlib.import_module(module)
        for name in names.split(","):
            assert hasattr(loaded, name.strip()), f"{module}.{name.strip()}"


def test_every_tool_and_command_it_names_exists(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from lovia.plugins.skills import DirectorySkillSource, SkillCatalog
    from lovia.web import __main__ as cli
    from lovia.web.introspection import lovia_status

    skill_tools = SkillCatalog(DirectorySkillSource(BUILTIN_SKILLS)).tools()
    tools = {lovia_status.name, *(t.name for t in skill_tools)}
    assert {"lovia_status", "read_skill_file"} <= tools
    for name in ("lovia_status", "read_skill_file"):
        assert f"`{name}`" in ALL

    def flags(*argv: str) -> str:
        with pytest.raises(SystemExit):
            cli.main([*argv, "--help"])
        return capsys.readouterr().out

    commands = [s for s in SPANS if s.startswith(("lovia web ", "init-extension "))]
    assert commands
    for span in commands:
        words = span.removeprefix("lovia web ").split()
        sub = [] if words[0].startswith("-") else words[:1]
        assert not sub or sub[0] in {"init", "init-ui", "contract", "init-extension"}
        helped = flags(*sub)
        for flag in re.findall(r"(?<!\w)--[a-z][\w-]*", span):
            assert flag in helped, f"{span}: {flag}"


# Read before the suite points ``~`` elsewhere: uv's cache is under the real one.
_HOME = os.path.expanduser("~")


def _build_wheel(to: Path) -> Path:
    """lovia's wheel, built from this checkout; skips without uv, or where
    it can reach neither its cache nor the index for the build backend."""
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv is not installed")
    try:
        done = subprocess.run(
            [uv, "build", "--wheel", "--quiet", "-o", str(to), str(REPO)],
            capture_output=True,
            text=True,
            timeout=300,
            env={**os.environ, "HOME": _HOME},
        )
    except subprocess.TimeoutExpired:
        pytest.skip("uv build timed out")
    if done.returncode != 0:
        pytest.skip(f"uv could not build the wheel: {done.stderr[-500:]}")
    (wheel,) = to.glob("lovia-*.whl")
    return wheel


_INSTALLED = """
import asyncio, json, sys, tempfile
from pathlib import Path

import lovia
from lovia.plugins import Skills
from lovia.web.config.skills import skill_source
from lovia.web.extensions import Extensions

async def main():
    home = Path(tempfile.mkdtemp())
    options = Extensions(home, base_url="http://127.0.0.1:9", online=False).load().app_options()
    (shipped,) = [s for s in options["extension_skills"] if s.kind == "builtin"]
    catalog = Skills(skill_source([shipped.root], home, [shipped])).catalog
    names = [m.name for m in await catalog.list_skills()]
    skill = await catalog.load_skill("write-lovia-extension")
    files = {name: skill.read_file(name) for name in sys.argv[1:]}
    print(json.dumps({"lovia": lovia.__file__, "root": str(shipped.root),
                      "names": names, "body": skill.body, "files": files}))

asyncio.run(main())
"""


def test_a_built_wheel_ships_the_skill_and_extensions_offer_it(tmp_path: Path) -> None:
    wheel = _build_wheel(tmp_path / "dist")
    with zipfile.ZipFile(wheel) as archive:
        shipped = {n for n in archive.namelist() if "/web/skills/" in n}
        assert {f"lovia/web/skills/write-lovia-extension/{n}" for n in TEXT} <= shipped
        site = tmp_path / "site"
        archive.extractall(site)  # a pure wheel's install is its contents
    references = [n for n in TEXT if n != "SKILL.md"]
    done = subprocess.run(
        [sys.executable, "-c", _INSTALLED, *references],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(site), "HOME": str(tmp_path)},
        timeout=120,
    )
    assert done.returncode == 0, done.stderr
    found = json.loads(done.stdout)
    assert Path(found["lovia"]).is_relative_to(site)
    assert Path(found["root"]).is_relative_to(site.resolve())
    assert found["names"] == ["write-lovia-extension"]
    assert found["body"].strip() == TEXT["SKILL.md"].split("---", 2)[2].strip()
    assert found["files"] == {n: TEXT[n] for n in references}
