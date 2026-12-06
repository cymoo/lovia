"""Unit tests for the pluggable result-store backends."""

from __future__ import annotations

import pytest

from lovia.context import FileResultStore


# --------------------------------------------------------- FileResultStore ---


async def test_file_store_round_trip(tmp_path):
    store = FileResultStore(tmp_path / "results")  # dir does not exist yet
    assert await store.get("k") is None
    await store.put("k", "hello\nworld")
    assert await store.get("k") == "hello\nworld"


async def test_file_store_keys_are_injective(tmp_path):
    store = FileResultStore(tmp_path)
    # call_ids with path-unsafe chars must round-trip AND never collide: a lossy
    # sanitizer would map "a/b" and "a:b" to the same file, making recall return
    # the wrong output (recall prefers the store over the transcript).
    await store.put("a/b", "slash")
    await store.put("a:b", "colon")
    assert await store.get("a/b") == "slash"
    assert await store.get("a:b") == "colon"
    # Two distinct keys -> two distinct files, all under the store directory.
    files = [p.name for p in tmp_path.iterdir()]
    assert len(files) == 2


async def test_file_store_edge_keys_round_trip_without_oserror(tmp_path):
    store = FileResultStore(tmp_path)
    # Long, multibyte, empty, and "_" must all round-trip (no ENAMETOOLONG, no
    # collision between "" and "_") and never raise on get.
    cases = {"x" * 1000: "long", "中" * 200: "cjk", "": "empty", "_": "underscore"}
    for k, v in cases.items():
        await store.put(k, v)
    for k, v in cases.items():
        assert await store.get(k) == v
    # Every distinct key got its own file (injective).
    assert len(list(tmp_path.iterdir())) == len(cases)


async def test_file_store_put_is_atomic_and_leaves_no_temp_files(tmp_path):
    """put writes via temp+rename: an overwrite never exposes a truncated
    file to a concurrent get, and no ``.tmp`` litter survives."""
    store = FileResultStore(tmp_path)
    await store.put("k", "first version")
    await store.put("k", "second version, longer than the first one")
    assert await store.get("k") == "second version, longer than the first one"
    leftovers = [p for p in tmp_path.iterdir() if p.suffix == ".tmp"]
    assert leftovers == []
    # Exactly one payload file for the key.
    assert len(list(tmp_path.iterdir())) == 1


async def test_file_store_failed_put_cleans_up_its_temp_file(tmp_path):
    store = FileResultStore(tmp_path)
    # Make the rename target un-replaceable: a directory where the file goes.
    store._path("k").mkdir(parents=True)
    with pytest.raises(OSError):
        await store.put("k", "content")
    assert [p for p in tmp_path.iterdir() if p.suffix == ".tmp"] == []
