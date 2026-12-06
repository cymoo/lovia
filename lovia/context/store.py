"""Pluggable storage for offloaded tool results.

When a context policy offloads a large tool result it keeps only a short marker
in the per-call view and, when a store is configured, writes the full output to
a :class:`ResultStore` that the policy's recall tool reads back by the marker's
reference — a **content digest**, because the store is shared across sessions
while call_ids are session-local (see
:class:`~lovia.context.state.OffloadRecord.digest`).
The store is owned by the *policy*, not the runner, so the context layer never
depends on the workspace (or any runner-provided capability) just to archive a
result.

Today the full output also stays in the transcript, so recall can fall back to
it: a store miss degrades gracefully rather than erroring. That fallback is not a guarantee,
though: a clearing policy may later evict outputs from the transcript, and a
durable store is what keeps them recoverable. So the store is a cache *while*
the transcript retains everything and a durability backstop *once it does not*.
There is deliberately **no** ``delete``/eviction on the protocol — a backend
that wants a bound enforces one internally — and selective/partial reads are likewise left out until a concrete need lands;
both are non-breaking to add later.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import tempfile
from pathlib import Path
from typing import Protocol
from urllib.parse import quote


class ResultStore(Protocol):
    """A minimal ``key -> text`` blob store for offloaded tool results."""

    async def put(self, key: str, content: str) -> None:
        """Store ``content`` under ``key`` (overwriting any prior value)."""
        ...

    async def get(self, key: str) -> str | None:
        """Return the content stored under ``key``, or ``None`` if absent."""
        ...


class FileResultStore:
    """A :class:`ResultStore` that writes each value to a file under ``dir``.

    Durable across restarts. It does
    **not** evict — recall falls back to the transcript if a file is gone, but
    operators should apply their own retention/cleanup to ``dir`` since it grows
    with every offloaded result. Keys are mapped to injective, length-bounded
    file names; file I/O runs on a thread so it never blocks the event loop.
    """

    def __init__(self, dir: str | Path) -> None:
        self._dir = Path(dir)

    def _path(self, key: str) -> Path:
        return self._dir / f"{_safe_key(key)}.txt"

    async def put(self, key: str, content: str) -> None:
        def _write() -> None:
            self._dir.mkdir(parents=True, exist_ok=True)
            # Write-then-rename so a crash mid-write (or a concurrent get)
            # never observes a truncated file — recall would return the
            # partial content as if it were complete, with no error signal.
            fd, tmp = tempfile.mkstemp(dir=self._dir, suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(content)
                os.replace(tmp, self._path(key))
            except BaseException:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise

        await asyncio.to_thread(_write)

    async def get(self, key: str) -> str | None:
        def _read() -> str | None:
            try:
                return self._path(key).read_text(encoding="utf-8")
            except OSError:
                # Missing/unreadable file is a cache miss — recall then falls
                # back to the transcript rather than erroring.
                return None

        return await asyncio.to_thread(_read)


def _safe_key(key: str) -> str:
    # Injective, filesystem-safe, and length-bounded. A lossy or unbounded
    # sanitizer could (a) collide distinct keys onto one file — and since recall
    # prefers the store, return the *wrong* output — or (b) overflow the ~255-char
    # filename limit on long/multibyte ids. The sha1 suffix guarantees a unique,
    # non-empty name; the readable prefix is just for debugging.
    digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]
    return f"{quote(key, safe='')[:80]}-{digest}"


__all__ = ["FileResultStore", "ResultStore"]
