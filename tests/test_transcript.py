"""Round-trip tests for the TranscriptEntry type family and ModelDelta streaming types."""

from __future__ import annotations

from typing import cast

import pytest

from lovia import (
    FilePart,
    ImagePart,
    TextPart,
    Usage,
)
from lovia.messages import user
from lovia.transcript import (
    as_new_input,
    input_to_entries,
    messages_to_entries,
    FinishDelta,
    InputEntry,
    AssistantTextEntry,
    ReasoningDelta,
    ReasoningEntry,
    TextDelta,
    ToolCallDelta,
    ToolCallEntry,
    ToolResultEntry,
    UsageDelta,
    entries_to_messages,
    entry_from_dict,
    entry_to_dict,
    drop_dangling_tool_calls,
)


@pytest.mark.parametrize(
    "entry",
    [
        InputEntry(role="system", content="be helpful"),
        InputEntry(role="user", content="hello"),
        InputEntry(
            role="user",
            content=[
                TextPart(text="caption:"),
                ImagePart(url="https://x/i.png"),
                FilePart.from_url("https://x/doc.pdf", filename="doc.pdf"),
            ],
        ),
        AssistantTextEntry(content="hi there"),
        AssistantTextEntry(content="with id", id="msg_123"),
        ReasoningEntry(content="thinking..."),
        ReasoningEntry(content="opaque", id="r_42"),
        ToolCallEntry(call_id="c1", name="add", arguments='{"a":1,"b":2}'),
        ToolResultEntry(call_id="c1", output="3"),
        ToolResultEntry(call_id="c2", output="boom", is_error=True),
        ToolResultEntry(
            call_id="c3",
            # ``output`` is project_parts(parts), as the runner derives it.
            output="shot.png\n[image: image/png, 5 B]",
            parts=[
                TextPart(text="shot.png"),
                ImagePart(data="aGVsbG8=", mime_type="image/png"),
            ],
        ),
    ],
)
def test_entry_roundtrip(entry: object) -> None:
    """Every TranscriptEntry kind survives a dict round-trip unchanged."""
    payload = entry_to_dict(entry)  # type: ignore[arg-type]
    restored = entry_from_dict(payload)
    assert restored == entry


def test_input_entry_origin_roundtrips_and_old_records_have_none() -> None:
    report = InputEntry(role="user", content="done", origin="subagent")
    payload = entry_to_dict(report)
    assert payload["origin"] == "subagent"
    assert entry_from_dict(payload) == report
    # A record written before origins has no key, and reads back as unknown —
    # never as "the user typed it".
    old = entry_to_dict(InputEntry(role="user", content="hello"))
    assert "origin" not in old
    assert cast(InputEntry, entry_from_dict(old)).origin is None


def test_origin_survives_the_message_view_and_back() -> None:
    entries = [
        InputEntry(role="user", content="go", origin="user"),
        InputEntry(role="user", content="[subagent t1: done]", origin="subagent"),
        InputEntry(role="user", content="from an old record"),
    ]
    messages = entries_to_messages(entries)
    assert [m.origin for m in messages] == ["user", "subagent", None]
    assert messages_to_entries(messages) == entries
    assert input_to_entries(messages) == entries


def test_as_new_input_defaults_user_entries_to_the_user() -> None:
    entries = as_new_input(
        [
            InputEntry(role="system", content="be brief"),
            InputEntry(role="user", content="hi"),
            InputEntry(role="user", content="do x", origin="agent"),
        ]
    )
    assert [cast(InputEntry, e).origin for e in entries] == [None, "user", "agent"]
    assert user("hi").origin is None  # the default is given where input enters
    assert user("do x", origin="agent").origin == "agent"


def test_plain_tool_result_serialization_has_no_parts_key() -> None:
    """Only parts-carrying results pay for the key — the historical shape of
    plain results stays byte-identical."""
    assert "parts" not in entry_to_dict(ToolResultEntry(call_id="c1", output="3"))


def test_tool_result_parts_roundtrip_types() -> None:
    entry = ToolResultEntry(
        call_id="c1",
        output="[image: image/png, 5 B]",
        parts=[ImagePart(data="aGVsbG8=", mime_type="image/png", detail="low")],
    )
    restored = entry_from_dict(entry_to_dict(entry))
    assert isinstance(restored, ToolResultEntry)
    assert restored.parts is not None
    part = restored.parts[0]
    assert isinstance(part, ImagePart)
    assert part.data == "aGVsbG8="
    assert part.detail == "low"


def test_input_entry_image_part_roundtrip() -> None:
    """Image parts inside InputEntry keep their fields after a round trip."""
    entry = InputEntry(
        role="user",
        content=[ImagePart(data="aGVsbG8=", mime_type="image/png", detail="high")],
    )
    restored = entry_from_dict(entry_to_dict(entry))
    assert isinstance(restored, InputEntry)
    assert isinstance(restored.content, list)
    part = restored.content[0]
    assert isinstance(part, ImagePart)
    assert part.data == "aGVsbG8="
    assert part.mime_type == "image/png"
    assert part.detail == "high"


def test_input_entry_file_part_roundtrip() -> None:
    entry = InputEntry(
        role="user",
        content=[
            FilePart(
                data="cGRm",
                mime_type="application/pdf",
                filename="doc.pdf",
            )
        ],
    )
    restored = entry_from_dict(entry_to_dict(entry))
    assert isinstance(restored, InputEntry)
    assert isinstance(restored.content, list)
    part = restored.content[0]
    assert isinstance(part, FilePart)
    assert part.data == "cGRm"
    assert part.mime_type == "application/pdf"
    assert part.filename == "doc.pdf"


def test_entry_from_dict_rejects_unknown_type() -> None:
    with pytest.raises(ValueError, match="Unknown entry type"):
        entry_from_dict({"type": "nope"})


@pytest.mark.parametrize(
    "entry",
    [
        InputEntry(role="user", content="hi"),
        AssistantTextEntry(content="hi", id="a1"),
        ReasoningEntry(content="hmm", provider="anthropic", metadata={"sig": "s"}),
        ToolCallEntry(call_id="c1", name="add", arguments="{}"),
        ToolResultEntry(call_id="c1", output="3"),
    ],
)
def test_entry_from_dict_ignores_unknown_fields(entry) -> None:
    """A field a newer lovia added never stops this one reading the entry."""
    data = {**entry_to_dict(entry), "added_later": {"x": 1}}
    assert entry_from_dict(data) == entry


def test_entry_to_dict_preserves_type_discriminator() -> None:
    """The ``type`` discriminator is what makes the union round-trip — keep it."""
    payload = entry_to_dict(AssistantTextEntry(content="x"))
    assert payload["type"] == "assistant_text"


def test_delta_types_construct() -> None:
    """Delta dataclasses exist and accept their documented fields."""
    assert TextDelta(text="hi").text == "hi"
    assert ReasoningDelta(text="why").text == "why"
    td = ToolCallDelta(index=0, call_id="c1", name="add", arguments='{"a":')
    assert td.index == 0 and td.call_id == "c1" and td.name == "add"
    assert UsageDelta(usage=Usage(input_tokens=10)).usage.input_tokens == 10
    assert FinishDelta(reason="stop").reason == "stop"


def _call_ids(entries) -> list[str]:
    return [e.call_id for e in entries if isinstance(e, ToolCallEntry)]


def test_drop_dangling_tool_calls_keeps_matched_pairs() -> None:
    """A whole turn whose call has a result is returned untouched."""
    entries = [
        InputEntry(role="user", content="q"),
        AssistantTextEntry(content="calling"),
        ToolCallEntry(call_id="c1", name="t", arguments="{}"),
        ToolResultEntry(call_id="c1", output="ok"),
    ]
    assert drop_dangling_tool_calls(entries) == entries


def test_drop_dangling_tool_calls_drops_trailing_unmatched_call() -> None:
    """A tool call with no result (e.g. a resumed run stopped before draining it)
    is removed; the surrounding entries — including the assistant's text — stay,
    so the result renders no unmatched ``tool_use``."""
    entries = [
        InputEntry(role="user", content="q"),
        AssistantTextEntry(content="working"),
        ToolCallEntry(call_id="c1", name="t", arguments="{}"),
    ]
    assert drop_dangling_tool_calls(entries) == [
        InputEntry(role="user", content="q"),
        AssistantTextEntry(content="working"),
    ]


def test_drop_dangling_tool_calls_partial_turn_keeps_resolved_only() -> None:
    """With one resolved and one pending call, only the pending one is dropped —
    and the surviving result keeps its own call, so no orphan result is created."""
    entries = [
        InputEntry(role="user", content="q"),
        ToolCallEntry(call_id="c1", name="t", arguments="{}"),
        ToolCallEntry(call_id="c2", name="t", arguments="{}"),
        ToolResultEntry(call_id="c1", output="ok"),
    ]
    trimmed = drop_dangling_tool_calls(entries)
    assert _call_ids(trimmed) == ["c1"]  # c2 (no result) dropped, c1 kept
    assert ToolResultEntry(call_id="c1", output="ok") in trimmed
    # Every call surviving into the rendered messages has a matching tool result.
    msgs = entries_to_messages(trimmed)
    call_ids = {tc.id for m in msgs for tc in m.tool_calls}
    result_ids = {m.tool_call_id for m in msgs if m.role == "tool"}
    assert call_ids <= result_ids


def test_drop_dangling_tool_calls_pairs_a_reused_id_by_occurrence() -> None:
    """A provider that reuses ``call_0`` each turn: the earlier call's result
    must not make the later, unanswered call look settled."""
    first = ToolCallEntry(call_id="call_0", name="t", arguments='{"n": 1}')
    second = ToolCallEntry(call_id="call_0", name="t", arguments='{"n": 2}')
    entries = [
        InputEntry(role="user", content="q"),
        first,
        ToolResultEntry(call_id="call_0", output="ok"),
        second,
    ]
    trimmed = drop_dangling_tool_calls(entries)
    assert trimmed == entries[:3]


def test_drop_dangling_tool_calls_noop_without_tool_entries() -> None:
    entries = [
        InputEntry(role="user", content="q"),
        AssistantTextEntry(content="hi"),
    ]
    assert drop_dangling_tool_calls(entries) == entries
