"""``open_view``: the page's readonly session never reads more than the
chat's own policy would without asking — outside the root only where that
policy reads there unasked, under its own denials."""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from lovia.workspace import LocalWorkspace, PathRule, WorkspacePolicy  # noqa: E402
from lovia.web.workspaces import open_view  # noqa: E402


async def _reads(cfg: LocalWorkspace, path: str, *, outside: bool = True) -> bool:
    session = await open_view(cfg, outside=outside)
    try:
        verdict = session.decide_path(path)
        assert not hasattr(verdict, "__await__")  # a local session answers at once
        return verdict.action == "allow"  # type: ignore[union-attr]
    finally:
        await session.close()


@pytest.fixture()
def places(tmp_path: Path) -> tuple[Path, Path]:
    root, out = tmp_path / "proj", tmp_path / "out"
    (root / "priv").mkdir(parents=True)
    (out / "pub").mkdir(parents=True)
    return root, out


async def test_outside_the_root_only_where_the_policy_reads_unasked(places) -> None:
    root, out = places
    target = str(out / "a.txt")
    coding = LocalWorkspace(root=str(root), policy=WorkspacePolicy.coding())
    assert await _reads(coding, target)
    assert not await _reads(coding, target, outside=False)  # the attachments' view
    readonly = LocalWorkspace(root=str(root), policy=WorkspacePolicy.readonly())
    assert not await _reads(readonly, target)


async def test_the_policys_denials_hold_and_its_grants_never_widen(places) -> None:
    root, out = places
    allow_then_deny = (
        PathRule((out / "pub").as_posix(), "allow"),
        PathRule(out.as_posix(), "deny"),
    )
    cfg = LocalWorkspace(
        root=str(root), policy=WorkspacePolicy.coding(path_rules=allow_then_deny)
    )
    assert not await _reads(cfg, str(out / "a.txt"))
    # The run reads pub/ by its allow; the view, which drops allows, doesn't.
    assert not await _reads(cfg, str(out / "pub" / "p.txt"))


async def test_a_readonly_policys_own_rules_and_baseline_carry_over(places) -> None:
    root, _ = places
    rules = (PathRule("priv", "deny"),)
    cfg = LocalWorkspace(
        root=str(root), policy=WorkspacePolicy.readonly(path_rules=rules)
    )
    assert not await _reads(cfg, "priv/k.txt")
    assert await _reads(cfg, "notes.md")
    baseline = (PathRule("priv", "deny"),)
    cfg = LocalWorkspace(
        root=str(root), policy=WorkspacePolicy.readonly(baseline=baseline)
    )
    assert not await _reads(cfg, "priv/k.txt")
    # Switching the baseline off never switches off the default one here.
    off = LocalWorkspace(root=str(root), policy=WorkspacePolicy.coding(baseline=()))
    assert not await _reads(off, str(Path.home() / ".ssh" / "id_rsa"))
