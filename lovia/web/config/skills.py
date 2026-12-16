"""Skill-directory resolution and discovery for the web UI.

Skills load, in precedence order, from the project's own
``.agents/skills`` (a fixed convention, in the root of the chat's
workspace), ``SkillsConfig.dirs``, the global directories, and the
directories shipped with the code (:class:`ExtensionSkills`): lovia's own,
then installed extensions'. This
module turns them into filesystem roots (:func:`resolve_skills_dirs`, used
by the agent builder), and all but the project's into a per-directory
discovery report (:func:`scan_skills_status`, served by
``GET /api/config/skills`` so the Settings pane can show what each
directory contributes).

Neither reads from the protected trees (:func:`_protected`), judged where
links lead: a root in one or holding one is refused, and so is a skill
whose directory is in one or holds one, or whose ``SKILL.md`` is in one —
else a link would put an extension's private data into the prompt (or
within ``read_skill_file``'s reach), past the rule that keeps the
workspace tools off it. An extension's own skill directory is the one
subtree of them admitted: it lies in its install by nature.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

from ...plugins.skills import DirectorySkillSource, SkillMetadata, SkillsError
from ...workspace.paths import FOLD_CASE
from .schema import PROJECT_SKILLS_DIR, USER_SKILLS_DIR, SkillsConfig
from .storage import DEFAULT_HOME, protected_trees

log = logging.getLogger("lovia.web.config")

REFUSED = (
    "holds or leads into lovia's extension directories, which the assistant "
    "may not read"
)
OUTSIDE = "leads out of the extension's skill directory"


class ExtensionSkills(NamedTuple):
    """A skill directory an extension ships (``Extension(skills=)``), or
    lovia's own (:data:`BUILTIN_SKILLS`, kind ``"builtin"``, first), as
    ``Extensions.app_options()`` hands it to ``default_app``."""

    id: str  # the extension's; "lovia" for lovia's own
    root: Path  # resolved, inside its package
    kind: str = "extension"  # | "builtin"


# The skills lovia ships (write-lovia-extension): read from the installed
# package, so an upgrade brings its own, and offered where extensions load.
BUILTIN_SKILLS = Path(__file__).resolve().parents[1] / "skills"


def _protected(home: Path) -> tuple[Path, ...]:
    """``home``'s protected trees, and the default home's: the workspace
    baseline denies those whichever home the server runs from."""
    trees = protected_trees(home) + protected_trees(DEFAULT_HOME)
    return tuple(dict.fromkeys(trees))


def _key(path: Path) -> str:
    text = os.path.normcase(str(path))
    return text.lower() if FOLD_CASE else text


def _inside(path: Path, trees: Sequence[Path]) -> bool:
    """Whether resolved ``path`` is one of ``trees`` or beneath one."""
    text = _key(path)
    for tree in trees:
        top = _key(tree)
        if text == top or text.startswith(top.rstrip(os.sep) + os.sep):
            return True
    return False


def _overlaps(path: Path, trees: Sequence[Path]) -> bool:
    """Whether resolved directory ``path`` is in one of ``trees`` or holds one."""
    return _inside(path, trees) or any(_inside(tree, (path,)) for tree in trees)


def _holds(path: Path, trees: Sequence[Path]) -> bool:
    """Whether resolved directory ``path`` holds one of ``trees``."""
    return any(_inside(tree, (path,)) for tree in trees)


def _refusal(entry: Path, trees: Sequence[Path], own: Path | None) -> str | None:
    """Why skill directory ``entry`` is not read, or ``None``. One in an
    extension's skill root (``own``, resolved) must stay in it, directory
    and ``SKILL.md``, and hold no protected tree; one in any other root may
    not be in ``trees``, hold one, or have its ``SKILL.md`` in one. A path
    that won't resolve (a link loop) is left to the reader, which can't
    open it either."""
    try:
        directory, manifest = entry.resolve(), (entry / "SKILL.md").resolve()
    except (OSError, RuntimeError):
        return None
    if own is not None:
        if not (_inside(directory, (own,)) and _inside(manifest, (own,))):
            return OUTSIDE
        return REFUSED if _holds(directory, trees) else None
    if _overlaps(directory, trees) or _inside(manifest, trees):
        return REFUSED
    return None


class _GuardedSource(DirectorySkillSource):
    """A :class:`DirectorySkillSource` that passes over a skill
    :func:`_refusal` refuses when it scans; ``admitted`` are the roots that
    are extensions' own. A link made after the scan that found the skill is
    not caught when the skill loads: like one the assistant makes in a
    shell, it is outside what this guards."""

    def __init__(
        self, *roots: Path, protected: Sequence[Path], admitted: Sequence[Path] = ()
    ) -> None:
        super().__init__(*roots)
        self._protected = tuple(protected)
        self._admitted = {_key(p): p for p in admitted}

    def _read_metadata(self, entry: Path) -> SkillMetadata | None:
        # The roots are resolved, so an entry's parent is the one it is in.
        own = self._admitted.get(_key(entry.parent))
        if _refusal(entry, self._protected, own) is not None:
            return None
        return super()._read_metadata(entry)


def skill_source(
    dirs: Sequence[Path],
    home: Path = DEFAULT_HOME,
    extensions: Sequence[ExtensionSkills] = (),
) -> DirectorySkillSource:
    """The source the agent's ``Skills`` reads ``dirs`` (from
    :func:`resolve_skills_dirs`) through, kept out of the protected trees
    but for ``extensions``' own directories."""
    return _GuardedSource(
        *dirs, protected=_protected(home), admitted=[e.root for e in extensions]
    )


@dataclass(frozen=True)
class SkillRoot:
    """One configured skill directory, expanded but not required to exist."""

    kind: str  # "default" | "custom"
    path: str  # as configured (display form, e.g. "~/.agents/skills")
    resolved: Path  # expanduser'd
    exists: bool


def skill_roots(skills: SkillsConfig) -> list[SkillRoot]:
    """Every configured entry in precedence order — one row per string.

    Deliberately no identity folding: entries that resolve to the same
    directory each keep their own row, so the Settings pane can remove any
    of them; :func:`resolve_skills_dirs` dedupes when building the actual
    plugin roots.
    """
    roots: list[SkillRoot] = []
    for raw in skills.dirs:
        expanded = Path(raw).expanduser()
        roots.append(
            SkillRoot(
                kind="default" if raw == USER_SKILLS_DIR else "custom",
                path=raw,
                resolved=expanded,
                exists=expanded.is_dir(),
            )
        )
    return roots


def resolve_skills_dirs(
    skills: SkillsConfig | None,
    project: Path | None = None,
    *,
    home: Path = DEFAULT_HOME,
    quiet: bool = False,
    extensions: Sequence[ExtensionSkills] = (),
) -> list[Path]:
    """The existing skill roots, in precedence order (first root wins): the
    ``project``'s own ``.agents/skills``, then the global directories, then
    ``extensions``' — none in a protected tree or holding one
    (:func:`_protected`), but for an extension's own directory in one.

    Never raises: a listed directory that doesn't exist is skipped with an
    info log (the default is commonly absent; the Settings pane reports
    per-directory status), so a stale ``config.json`` can never make the
    server unbootable. ``quiet`` skips the logging, for a per-run call.
    """
    skills = skills or SkillsConfig()
    protected = _protected(home)
    candidates: list[tuple[Path, bool]] = []
    if project is not None and (project / PROJECT_SKILLS_DIR).is_dir():
        candidates.append((project / PROJECT_SKILLS_DIR, False))
    for root in skill_roots(skills):
        if root.exists:
            candidates.append((root.resolved, False))
        elif not quiet:
            log.debug("skills directory not found, skipped: %s", root.path)
    candidates += [(e.root, True) for e in extensions if e.root.is_dir()]
    dirs: list[Path] = []
    seen: set[Path] = set()
    for path, admitted in candidates:
        key = path.resolve()
        if _holds(key, protected) if admitted else _overlaps(key, protected):
            if not quiet:
                log.warning("skills directory %s not used: %s", path, REFUSED)
            continue
        if key not in seen:
            seen.add(key)
            dirs.append(path)
    return dirs


@dataclass
class SkillEntry:
    name: str
    description: str
    shadowed: bool = False  # an earlier existing root already claims this name


@dataclass
class SkillProblem:
    dir: str  # subdirectory name inside the root
    error: str  # human-readable parse/validation failure


@dataclass
class RootStatus:
    """What one configured directory contributes, for the Settings pane."""

    kind: str  # "default" | "custom" | "builtin" | "extension"
    path: str
    resolved: str
    exists: bool
    # In a protected tree or holding one: not read, and not used.
    refused: bool = False
    skills: list[SkillEntry] = field(default_factory=list)
    problems: list[SkillProblem] = field(default_factory=list)
    # The extension that ships it, for kind "extension".
    extension_id: str | None = None


def scan_skills_status(
    skills: SkillsConfig,
    home: Path = DEFAULT_HOME,
    extensions: Sequence[ExtensionSkills] = (),
) -> list[RootStatus]:
    """Discover skills per global root, then per shipped one of ``extensions``
    — lovia's own, then extensions' (sync; call via ``asyncio.to_thread``).

    A project's own skills are not listed: they belong to wherever a chat
    works, not to the server. Reuses ``DirectorySkillSource._read_metadata``
    on a throwaway instance so frontmatter parsing and name/description
    validation can never drift from what the served plugin accepts
    (private-member reuse within the project, in lieu of duplicating the
    logic here). The protected trees (:func:`_protected`) are not read: a
    root in or holding one is ``refused``, a skill leading there a problem —
    but in an extension's own directory, where a skill leading out of it is.
    """
    protected = _protected(home)
    statuses: list[RootStatus] = []
    for root in skill_roots(skills):
        statuses.append(
            RootStatus(
                kind=root.kind,
                path=root.path,
                resolved=str(root.resolved),
                exists=root.exists,
                refused=root.exists and _overlaps(root.resolved.resolve(), protected),
            )
        )
    for found in extensions:
        exists = found.root.is_dir()
        statuses.append(
            RootStatus(
                kind=found.kind,
                path=str(found.root),
                resolved=str(found.root),
                exists=exists,
                refused=exists and _holds(found.root.resolve(), protected),
                extension_id=found.id if found.kind == "extension" else None,
            )
        )
    claimed: set[str] = set()
    for status in statuses:
        if status.exists and not status.refused:
            _scan_root(status, protected, claimed)
    return statuses


def _scan_root(
    status: RootStatus, protected: Sequence[Path], claimed: set[str]
) -> None:
    """Fill in what ``status``'s directory holds; a name in ``claimed`` (an
    earlier root's) is shadowed. Adds this root's names to ``claimed``."""
    root = Path(status.resolved)
    own = root.resolve() if status.kind in ("builtin", "extension") else None
    source = DirectorySkillSource(root)
    try:
        entries = sorted(root.iterdir())
    except OSError as exc:
        status.problems.append(SkillProblem(dir=".", error=str(exc)))
        return
    for entry in entries:
        if (refusal := _refusal(entry, protected, own)) is not None:
            status.problems.append(SkillProblem(dir=entry.name, error=refusal))
            continue
        try:
            meta = source._read_metadata(entry)
        except (OSError, UnicodeDecodeError, SkillsError) as exc:
            status.problems.append(SkillProblem(dir=entry.name, error=str(exc)))
            continue
        if meta is None:
            continue
        status.skills.append(
            SkillEntry(
                name=meta.name,
                description=meta.description,
                shadowed=meta.name in claimed,
            )
        )
    # Claim after the whole root: duplicates *within* a root are a
    # DirectorySkillSource concern; across roots the earlier root wins.
    claimed.update(s.name for s in status.skills if not s.shadowed)
