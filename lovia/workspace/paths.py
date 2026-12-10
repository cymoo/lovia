"""Path resolution and classification for workspace file operations.

The old model rejected everything that escaped the workspace root; this one
*classifies* instead: any input path — workspace-relative, absolute, or
``~``-prefixed — is resolved (symlinks followed) and tagged as inside or
outside the root. What a resolved path may be used for is then a policy
question (:meth:`WorkspacePolicy.decide_path`), not a path-syntax one.
"""

from __future__ import annotations

import errno
import os
import stat
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "FOLD_CASE",
    "ResolvedPath",
    "complete_dirs",
    "is_pseudo_device",
    "private_temp_base",
    "private_temp_dir",
    "resolve_path",
]

# Shell-plumbing pseudo-devices, not data: `2>/dev/null`, `< /dev/stdin` or
# `curl -o /dev/null` touch no file worth a question. Other /dev paths still
# count — a redirect onto /dev/disk0 *should* trip the ACL.
_PSEUDO_DEVICES = frozenset(
    {
        "/dev/null",
        "/dev/zero",
        "/dev/stdin",
        "/dev/stdout",
        "/dev/stderr",
        "/dev/tty",
        "/dev/random",
        "/dev/urandom",
    }
)
# cmd.exe's `2>nul` / `>CON`, in any case, with or without the colon. Only on
# Windows: elsewhere `nul` is an ordinary file name.
_WINDOWS_STREAMS = frozenset({"nul", "con"})


def is_pseudo_device(path: str) -> bool:
    """Whether ``path``, as spelled, is a stream rather than a file. Spelled
    plainly only: ``/dev/fd/../../x`` is ``/x``."""
    if path in _PSEUDO_DEVICES:
        return True
    if os.name == "nt" and path.lower().removesuffix(":") in _WINDOWS_STREAMS:
        return True
    fd = path.removeprefix("/dev/fd/")
    return fd != path and fd.isdigit()


def private_temp_base() -> Path:
    """This account's own folder under this host's temp directory — named
    only: :func:`private_temp_dir` makes it and vouches for it."""
    tmp = Path(tempfile.gettempdir()).resolve()
    return tmp / ("lovia" if os.name != "posix" else f"lovia-{os.getuid()}")


def private_temp_dir() -> Path:
    """:func:`private_temp_base`, made: where this host keeps what lovia
    leaves to the system's temp cleaning (attachment copies, scratch files).

    POSIX ``/tmp`` is shared: the folder is made ``0700`` and, if it was
    already there, must be a real directory this account owns and no one
    else may enter — or another account that made it first (or planted a
    link) would be handed the files. Windows' ``%TEMP%`` is the account's
    own. Raises :class:`PermissionError` for a folder it won't vouch for.
    """
    base = private_temp_base()
    if os.name != "posix":
        base.mkdir(exist_ok=True)
        return base
    try:
        base.mkdir(mode=0o700)
    except FileExistsError:
        pass
    st = os.lstat(base)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise PermissionError(
            errno.EACCES,
            "not a private directory of this account; nothing is put in it",
            str(base),
        )
    return base


# macOS volumes ignore case by default while ``Path.resolve`` keeps a name
# as typed: ``~/.SSH/config`` opens ``~/.ssh/config`` and still reads
# ``.SSH``. Paths and rule patterns are therefore compared case-folded
# there, or respelling a name would step around every rule. (Windows needs
# nothing: ``pathlib`` and ``fnmatch`` already ignore case on it.) On a
# case-sensitive macOS volume a rule then also covers its other spellings.
FOLD_CASE = sys.platform == "darwin"

# A completion lists this many directories at most, from at most this many
# entries read (a huge directory must not stall the request).
_MAX_SUGGESTIONS = 50
_MAX_SCANNED = 5000


def complete_dirs(raw: str, roots: tuple[Path, ...] | None = None) -> list[str]:
    """Subdirectories completing ``raw`` (a path being typed), as typed.

    For a folder picker, not for the agent: nothing here consults a policy.
    ``raw`` ending in a separator lists that directory; otherwise its parent,
    filtered by the last segment (case-insensitively). Hidden directories
    show only once a dot is typed. ``roots`` limits the tree: a suggestion
    must lie under one of them or on the way to one.
    """
    expanded = os.path.expanduser(raw)
    if not os.path.isabs(expanded):
        return []
    # Split on the last separator by hand: Path would normalize a trailing
    # "." (a hidden name being typed) away.
    cut = max(expanded.rfind("/"), expanded.rfind(os.sep)) + 1
    parent, prefix = expanded[:cut], expanded[cut:]
    head = raw[: len(raw) - len(prefix)]
    found: list[str] = []
    try:
        with os.scandir(parent) as it:
            for n, entry in enumerate(it):
                if n >= _MAX_SCANNED:
                    break
                name = entry.name
                if name.startswith(".") and not prefix.startswith("."):
                    continue
                if not name.lower().startswith(prefix.lower()):
                    continue
                if not entry.is_dir():
                    continue
                if roots is not None:
                    path = Path(entry.path).resolve()
                    if not any(
                        path.is_relative_to(r) or r.is_relative_to(path) for r in roots
                    ):
                        continue
                found.append(name)
    except OSError:
        return []
    found.sort(key=str.lower)
    return [head + name for name in found[:_MAX_SUGGESTIONS]]


@dataclass(frozen=True)
class ResolvedPath:
    """A fully resolved path plus its relation to the workspace root."""

    raw: str
    """The original input string (as the model supplied it)."""

    abs: Path
    """The resolved absolute path. Symlinks in existing components are
    followed; a missing tail is appended lexically (non-strict resolution),
    so write targets that don't exist yet still resolve."""

    rel: str | None
    """The workspace-relative POSIX path when ``abs`` is inside the root
    (``"."`` for the root itself); ``None`` when outside."""

    @property
    def inside(self) -> bool:
        return self.rel is not None

    @property
    def abs_posix(self) -> str:
        return self.abs.as_posix()

    def display(self) -> str:
        """Workspace-relative form when inside the root, absolute otherwise."""
        return self.rel if self.rel is not None else self.abs.as_posix()


def resolve_path(root: Path, path: str, *, base: Path | None = None) -> ResolvedPath:
    """Resolve ``path`` against the workspace and classify it.

    ``path`` may be workspace-relative (resolved against ``base``, which
    defaults to ``root``), absolute, or start with ``~``. ``..`` segments and
    symlinks are not rejected — they are resolved, and the resulting target
    is what the policy judges. ``root`` must already be resolved (the session
    resolves it once at construction).
    """
    raw = path
    if not path:
        path = "."
    p = Path(path)
    if path.startswith("~"):
        try:
            p = p.expanduser()
        except RuntimeError:
            # No resolvable home directory — leave the path literal; the
            # operation will fail later with a clear "not a file" error.
            pass
    if not p.is_absolute():
        p = (base if base is not None else root) / p
    resolved = p.resolve()
    rel: str | None
    try:
        rel = resolved.relative_to(root).as_posix()
    except ValueError:
        rel = _folded_rel(resolved, root) if FOLD_CASE else None
    return ResolvedPath(raw=raw, abs=resolved, rel=rel)


def _folded_rel(resolved: Path, root: Path) -> str | None:
    """``resolved`` relative to ``root`` when only the case of the root's
    part differs (see :data:`FOLD_CASE`), else ``None``."""
    parts, base = resolved.parts, root.parts
    if [p.lower() for p in parts[: len(base)]] != [p.lower() for p in base]:
        return None
    return "/".join(parts[len(base) :]) or "."
