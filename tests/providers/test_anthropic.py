"""Tests for the Anthropic provider adapter."""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from pydantic import BaseModel

from lovia import FilePart, ImagePart, TextPart, tool
from lovia.exceptions import ContextOverflowError, ProviderError, UserError
from lovia.output import resolve_structured_output, response_format_for
from lovia.transcript import (
    IMAGE_NOT_SHOWN,
    TranscriptEntry,
    without_images,
    FinishDelta,
    EntryCompletedDelta,
    InputEntry,
    ModelDelta,
    AssistantTextEntry,
    ReasoningDelta,
    ReasoningEntry,
    TextDelta,
    ToolCallDelta,
    ToolCallEntry,
    ToolResultEntry,
    UsageDelta,
)
from lovia.providers._windows import window_from_error
from lovia.providers.anthropic import (
    AnthropicProvider,
    _is_context_overflow,
    _normalize_stop_reason,
    _openai_tool_to_anthropic,
    _to_anthropic_messages,
)
from lovia.providers.base import ModelSettings


def _sse(events: list[dict[str, Any]]) -> bytes:
    lines: list[str] = []
    for evt in events:
        lines.append(f"event: {evt['type']}")
        lines.append(f"data: {json.dumps(evt)}")
        lines.append("")
    return ("\n".join(lines) + "\n").encode()


async def _collect(stream: Any) -> list[ModelDelta]:
    out: list[ModelDelta] = []
    async for delta in stream:
        out.append(delta)
    return out


def _deltas(deltas: list[ModelDelta], cls: type[Any]) -> Iterator[Any]:
    return (delta for delta in deltas if isinstance(delta, cls))


def test_message_translation_extracts_system_and_tool_blocks() -> None:
    entries = [
        InputEntry(role="system", content="be terse"),
        InputEntry(role="system", content=[TextPart("second")]),
        InputEntry(role="user", content="hi"),
        ReasoningEntry(
            content="thinking",
            provider="anthropic",
            metadata={"signature": "sig"},
        ),
        AssistantTextEntry(content="working"),
        ToolCallEntry(call_id="c1", name="add", arguments='{"a":1,"b":2}'),
        ToolResultEntry(call_id="c1", output="3"),
        InputEntry(role="user", content=""),
    ]

    system, out = _to_anthropic_messages(entries)

    assert system == [{"type": "text", "text": "be terse\n\nsecond"}]
    assert out[0] == {"role": "user", "content": [{"type": "text", "text": "hi"}]}
    assistant_blocks = out[1]["content"]
    assert assistant_blocks[0] == {
        "type": "thinking",
        "thinking": "thinking",
        "signature": "sig",
    }
    assert assistant_blocks[1] == {"type": "text", "text": "working"}
    assert assistant_blocks[2]["type"] == "tool_use"
    assert assistant_blocks[2]["input"] == {"a": 1, "b": 2}
    # The trailing empty user entry contributes nothing (the API rejects
    # empty text blocks), leaving only the tool_result.
    assert out[2]["content"] == [
        {"type": "tool_result", "tool_use_id": "c1", "content": "3"}
    ]


def test_message_translation_forwards_tool_result_is_error() -> None:
    _, out = _to_anthropic_messages(
        [
            ToolCallEntry(call_id="c1", name="add", arguments="{}"),
            ToolResultEntry(call_id="c1", output="boom", is_error=True),
        ]
    )

    assert out[1]["content"][0] == {
        "type": "tool_result",
        "tool_use_id": "c1",
        "content": "boom",
        "is_error": True,
    }


def test_tool_result_parts_encode_as_blocks_when_images_included() -> None:
    entries = [
        ToolCallEntry(call_id="c1", name="view_image", arguments="{}"),
        ToolResultEntry(
            call_id="c1",
            output="shot.png\n[image: image/png, 5 B]",
            parts=[
                TextPart("shot.png"),
                ImagePart(data="aGVsbG8=", mime_type="image/png"),
            ],
        ),
    ]

    _, out = _to_anthropic_messages(entries)

    assert out[1]["content"][0] == {
        "type": "tool_result",
        "tool_use_id": "c1",
        "content": [
            {"type": "text", "text": "shot.png"},
            {
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": "image/png",
                    "data": "aGVsbG8=",
                },
            },
        ],
    }


def test_tool_result_image_withheld_for_a_model_that_takes_none() -> None:
    """What the runner hands a text-only model (``without_images``): the
    result's other parts, and a line of text where the image was."""
    entries: list[TranscriptEntry] = [
        ToolCallEntry(call_id="c1", name="view_image", arguments="{}"),
        ToolResultEntry(
            call_id="c1",
            output="shot.png\n[image: image/png, 5 B]",
            parts=[
                TextPart("shot.png"),
                ImagePart(data="aGVsbG8=", mime_type="image/png"),
            ],
        ),
    ]

    _, out = _to_anthropic_messages(without_images(entries))

    assert out[1]["content"][0] == {
        "type": "tool_result",
        "tool_use_id": "c1",
        "content": [
            {"type": "text", "text": "shot.png"},
            {"type": "text", "text": IMAGE_NOT_SHOWN},
        ],
    }


def test_tool_result_file_part_degrades_to_text_marker() -> None:
    """tool_result content takes text/image blocks only; a FilePart must not
    become a document block. The marker is the part's ``project_parts`` text,
    so vision and text-only endpoints see the same wording."""
    entries = [
        ToolCallEntry(call_id="c1", name="export", arguments="{}"),
        ToolResultEntry(
            call_id="c1",
            output="[file doc.pdf: application/pdf, 3 B]",
            parts=[
                FilePart(data="cGRm", mime_type="application/pdf", filename="doc.pdf")
            ],
        ),
    ]

    _, out = _to_anthropic_messages(entries)

    assert out[1]["content"][0]["content"] == [
        {"type": "text", "text": "[file doc.pdf: application/pdf, 3 B]"}
    ]


def test_message_translation_skips_empty_content() -> None:
    _, out = _to_anthropic_messages(
        [
            InputEntry(role="system", content=[TextPart("")]),
            InputEntry(role="user", content=""),
            InputEntry(role="user", content=[TextPart(""), TextPart("hi")]),
            AssistantTextEntry(content=""),
            ToolCallEntry(call_id="c1", name="add", arguments="{}"),
        ]
    )

    system, _ = _to_anthropic_messages([InputEntry(role="system", content="")])
    assert system is None
    assert out[0] == {"role": "user", "content": [{"type": "text", "text": "hi"}]}
    assert [block["type"] for block in out[1]["content"]] == ["tool_use"]


def test_message_translation_empty_user_between_assistant_turns() -> None:
    """An all-empty user entry must not split the surrounding assistant blocks."""
    _, out = _to_anthropic_messages(
        [
            InputEntry(role="user", content="go"),
            AssistantTextEntry(content="first"),
            InputEntry(role="user", content=""),
            AssistantTextEntry(content="second"),
        ]
    )

    assert [msg["role"] for msg in out] == ["user", "assistant"]
    assert [block["text"] for block in out[1]["content"]] == ["first", "second"]


def test_message_translation_keeps_non_text_parts_of_empty_text_message() -> None:
    _, out = _to_anthropic_messages(
        [
            InputEntry(
                role="user",
                content=[TextPart(""), ImagePart(url="https://x/y.png")],
            )
        ]
    )

    assert [block["type"] for block in out[0]["content"]] == ["image"]


def test_message_translation_drops_orphan_thinking() -> None:
    _, out = _to_anthropic_messages(
        [
            InputEntry(role="user", content="before"),
            ReasoningEntry(content="stale", provider="anthropic"),
            InputEntry(role="user", content="after"),
        ]
    )

    assert out == [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "before"},
                {"type": "text", "text": "\n\n"},
                {"type": "text", "text": "after"},
            ],
        }
    ]


def test_message_translation_replays_redacted_thinking_with_tool_use() -> None:
    _, out = _to_anthropic_messages(
        [
            ReasoningEntry(
                content="", provider="anthropic", metadata={"redacted": "blob=="}
            ),
            ToolCallEntry(call_id="c1", name="add", arguments='{"a":1}'),
        ]
    )

    assert out[0]["content"][0] == {"type": "redacted_thinking", "data": "blob=="}
    assert out[0]["content"][1]["type"] == "tool_use"


def test_message_translation_drops_orphan_redacted_thinking() -> None:
    _, out = _to_anthropic_messages(
        [
            InputEntry(role="user", content="before"),
            ReasoningEntry(
                content="", provider="anthropic", metadata={"redacted": "blob=="}
            ),
            ReasoningEntry(content="stale", provider="anthropic"),
            InputEntry(role="user", content="after"),
        ]
    )

    assert all(block["type"] == "text" for msg in out for block in msg["content"])


def test_message_translation_honors_reasoning_provider_param() -> None:
    entries: list[Any] = [
        ReasoningEntry(content="think", provider="my-anthropic"),
        ToolCallEntry(call_id="c1", name="add", arguments="{}"),
    ]

    _, default_out = _to_anthropic_messages(entries)
    _, custom_out = _to_anthropic_messages(entries, reasoning_provider="my-anthropic")

    assert default_out[0]["content"][0]["type"] == "tool_use"
    assert custom_out[0]["content"][0] == {"type": "thinking", "thinking": "think"}


def test_message_translation_replay_thinking_off_drops_reasoning() -> None:
    _, out = _to_anthropic_messages(
        [
            ReasoningEntry(content="think", provider="anthropic"),
            ReasoningEntry(
                content="", provider="anthropic", metadata={"redacted": "blob=="}
            ),
            ToolCallEntry(call_id="c1", name="add", arguments="{}"),
        ],
        replay_thinking=False,
    )

    assert [block["type"] for block in out[0]["content"]] == ["tool_use"]


@pytest.mark.parametrize("metadata", [{}, {"signature": "sig"}])
def test_a_reply_cut_while_thinking_leaves_a_valid_next_request(
    metadata: dict[str, Any],
) -> None:
    # What the runner sends after such a reply: the cut thinking (signed or
    # not), then its own prompt. The thinking cannot stand alone, and the
    # prompt joins the tool result's user message.
    cut = ReasoningEntry(
        content="cut mid-thought", provider="anthropic", metadata=metadata
    )
    _, out = _to_anthropic_messages(
        [
            InputEntry(role="user", content="go"),
            ToolCallEntry(call_id="c1", name="add", arguments="{}"),
            ToolResultEntry(call_id="c1", output="3"),
            cut,
            InputEntry(role="user", content="cut, act now", origin="runtime"),
            cut,
            InputEntry(role="user", content="cut, act now", origin="runtime"),
        ]
    )

    assert [m["role"] for m in out] == ["user", "assistant", "user"]
    assert [b["type"] for b in out[1]["content"]] == ["tool_use"]
    assert "cut mid-thought" not in json.dumps(out)
    assert out[2]["content"][0]["type"] == "tool_result"
    assert out[2]["content"][-1] == {"type": "text", "text": "cut, act now"}


def test_message_translation_keeps_thinking_with_tool_use() -> None:
    _, out = _to_anthropic_messages(
        [
            ReasoningEntry(content="think", provider="anthropic"),
            ToolCallEntry(call_id="c1", name="add", arguments='{"a":1}'),
        ]
    )

    assert out[0]["role"] == "assistant"
    assert out[0]["content"][0] == {"type": "thinking", "thinking": "think"}
    assert out[0]["content"][1]["type"] == "tool_use"


def test_tool_schema_translation() -> None:
    schema = {
        "type": "function",
        "function": {
            "name": "add",
            "description": "sum",
            "parameters": {"type": "object", "properties": {"a": {"type": "integer"}}},
        },
    }

    out = _openai_tool_to_anthropic(schema)

    assert out["name"] == "add"
    assert out["description"] == "sum"
    assert out["input_schema"]["properties"]["a"]["type"] == "integer"
    assert "strict" not in out

    schema["function"]["strict"] = True
    assert _openai_tool_to_anthropic(schema)["strict"] is True


def test_translates_image_blocks_with_url_and_base64() -> None:
    msgs = [
        InputEntry(
            role="user",
            content=[
                TextPart("describe"),
                ImagePart(url="https://x/y.png"),
                ImagePart(data="ZmFrZQ==", mime_type="image/png"),
            ],
        )
    ]

    _, out = _to_anthropic_messages(msgs)

    parts = out[0]["content"]
    assert parts[0] == {"type": "text", "text": "describe"}
    assert parts[1] == {
        "type": "image",
        "source": {"type": "url", "url": "https://x/y.png"},
    }
    assert parts[2]["type"] == "image"
    assert parts[2]["source"]["type"] == "base64"
    assert parts[2]["source"]["media_type"] == "image/png"


def test_translates_file_blocks_with_url_and_base64() -> None:
    msgs = [
        InputEntry(
            role="user",
            content=[
                FilePart.from_url("https://x/doc.pdf", filename="remote.pdf"),
                FilePart(data="cGRm", mime_type="application/pdf", filename="doc.pdf"),
            ],
        )
    ]

    _, out = _to_anthropic_messages(msgs)

    assert out[0]["content"] == [
        {
            "type": "document",
            "source": {"type": "url", "url": "https://x/doc.pdf"},
            "title": "remote.pdf",
        },
        {
            "type": "document",
            "source": {
                "type": "base64",
                "media_type": "application/pdf",
                "data": "cGRm",
            },
            "title": "doc.pdf",
        },
    ]


def test_translates_file_url_without_mime_type() -> None:
    msgs = [
        InputEntry(
            role="user",
            content=[FilePart.from_url("https://x/doc.pdf")],
        )
    ]

    _, out = _to_anthropic_messages(msgs)

    assert out[0]["content"] == [
        {
            "type": "document",
            "source": {"type": "url", "url": "https://x/doc.pdf"},
        }
    ]


def test_translates_text_file_block_as_plain_text_document() -> None:
    msgs = [
        InputEntry(
            role="user",
            content=[FilePart.from_bytes(b"hello", mime_type="text/plain")],
        )
    ]

    _, out = _to_anthropic_messages(msgs)

    assert out[0]["content"] == [
        {
            "type": "document",
            "source": {
                "type": "text",
                "media_type": "text/plain",
                "data": "hello",
            },
        }
    ]


def test_rejects_unsupported_anthropic_file_mime_type() -> None:
    msgs = [
        InputEntry(
            role="user",
            content=[FilePart(data="eA==", mime_type="application/octet-stream")],
        )
    ]

    with pytest.raises(UserError, match="support application/pdf or text/plain"):
        _to_anthropic_messages(msgs)


def test_rejects_text_file_block_with_invalid_utf8() -> None:
    msgs = [
        InputEntry(
            role="user",
            content=[FilePart.from_base64("//4=", mime_type="text/plain")],
        )
    ]

    with pytest.raises(UserError, match="valid UTF-8"):
        _to_anthropic_messages(msgs)


def test_rejects_non_pdf_anthropic_file_urls() -> None:
    msgs = [
        InputEntry(
            role="user",
            content=[FilePart.from_url("https://x/doc.txt", mime_type="text/plain")],
        )
    ]

    with pytest.raises(UserError, match="document URLs require application/pdf"):
        _to_anthropic_messages(msgs)


_CACHE = ModelSettings(provider_options={"anthropic": {"cache_system": True}})
_REMINDER = "<system-reminder>todo: 1 open</system-reminder>"


def _cached_payload(entries: list[Any], settings: ModelSettings = _CACHE) -> Any:
    provider = AnthropicProvider(model="claude-haiku-4-5", api_key="x")
    return provider._build_payload(
        entries=entries,
        tools=None,
        response_format=None,
        settings=settings,
        stream=False,
    )


def _marked(payload: Any) -> list[tuple[int, int, str]]:
    """(message index, block index, block type) of every message breakpoint."""
    return [
        (m, b, block["type"])
        for m, message in enumerate(payload["messages"])
        for b, block in enumerate(message["content"])
        if "cache_control" in block
    ]


def _loop_turn(n: int) -> list[Any]:
    return [
        AssistantTextEntry(content=f"step {n}"),
        ToolCallEntry(call_id=f"c{n}", name="f", arguments="{}"),
        ToolResultEntry(call_id=f"c{n}", output=f"result {n}"),
    ]


def test_cache_marks_last_tool_result_not_the_injected_reminder() -> None:
    # The reminder merges into the tool-result user message as a text block;
    # it vanishes next call, so the breakpoint must sit before it.
    entries = [
        InputEntry(role="system", content="sys"),
        InputEntry(role="user", content="go"),
        *_loop_turn(1),
        InputEntry(role="user", content=_REMINDER),
    ]
    payload = _cached_payload(entries)
    last = payload["messages"][-1]["content"]
    assert [b["type"] for b in last] == ["tool_result", "text"]
    assert _marked(payload) == [(len(payload["messages"]) - 1, 0, "tool_result")]


def test_cache_marks_assistant_tail_before_a_new_user_message() -> None:
    entries = [
        InputEntry(role="user", content="hi"),
        ReasoningEntry(
            content="hmm", provider="anthropic", metadata={"signature": "s"}
        ),
        AssistantTextEntry(content="hello"),
        InputEntry(role="user", content="and now?"),
    ]
    thinking_on = ModelSettings(
        provider_options={
            "anthropic": {"cache_system": True, "thinking": {"type": "adaptive"}}
        }
    )
    payload = _cached_payload(entries, thinking_on)
    # thinking can't carry a marker; the text after it does.
    assert [b["type"] for b in payload["messages"][1]["content"]] == [
        "thinking",
        "text",
    ]
    assert _marked(payload) == [(1, 1, "text")]


def test_cache_has_no_history_breakpoint_on_the_first_turn() -> None:
    payload = _cached_payload([InputEntry(role="user", content="hi")])
    assert _marked(payload) == []


def test_cache_off_marks_nothing_in_history() -> None:
    entries = [InputEntry(role="user", content="go"), *_loop_turn(1)]
    off = ModelSettings(provider_options={"anthropic": {"cache_system": False}})
    assert _marked(_cached_payload(entries, off)) == []


def _default_cache_payload(options: dict[str, Any], **provider: Any) -> Any:
    return AnthropicProvider(
        model="claude-haiku-4-5", api_key="x", **provider
    )._build_payload(
        entries=[
            InputEntry(role="system", content="sys"),
            InputEntry(role="user", content="go"),
            *_loop_turn(1),
        ],
        tools=[{"type": "function", "function": {"name": "f", "parameters": {}}}],
        response_format=None,
        settings=ModelSettings(provider_options={"anthropic": options}),
        stream=False,
    )


def _breakpoints(payload: Any) -> int:
    return json.dumps(payload).count('"cache_control"')


def test_cache_defaults_on_for_the_official_dialect_only() -> None:
    gateway = {"base_url": "https://gateway.example/anthropic"}
    # Unset: the official API caches at all three boundaries, a gateway
    # (which may reject cache_control) gets none.
    official = _default_cache_payload({})
    assert official["tools"][-1]["cache_control"] == {"type": "ephemeral"}
    assert official["system"][-1]["cache_control"] == {"type": "ephemeral"}
    assert _marked(official) == [(2, 0, "tool_result")]
    assert _breakpoints(_default_cache_payload({}, **gateway)) == 0
    # official_dialect decides, not the host.
    assert _breakpoints(_default_cache_payload({}, **gateway, official_dialect=True))
    assert _breakpoints(_default_cache_payload({}, official_dialect=False)) == 0


def test_explicit_cache_system_wins_over_dialect_and_ttl() -> None:
    gateway = {"base_url": "https://gateway.example/anthropic"}
    assert _breakpoints(_default_cache_payload({"cache_system": True}, **gateway)) == 3
    assert _breakpoints(_default_cache_payload({"cache_system": False})) == 0
    # A TTL alone still opts a gateway in; an explicit False beats it.
    assert _breakpoints(_default_cache_payload({"cache_ttl": "1h"}, **gateway)) == 3
    off = _default_cache_payload({"cache_system": False, "cache_ttl": "1h"})
    assert _breakpoints(off) == 0
    assert "cache_system" not in off and "cache_ttl" not in off


def test_strict_schemas_reach_output_config_and_the_tool() -> None:
    class Answer(BaseModel):
        text: str
        score: float = 0.0

    @tool(strict=True)
    def lookup(order_id: str, verbose: bool = False) -> str:
        """Look up an order."""
        return order_id

    spec = resolve_structured_output(Answer, True)
    assert spec is not None
    payload = AnthropicProvider(model="claude-haiku-4-5", api_key="x")._build_payload(
        entries=[InputEntry(role="user", content="hi")],
        tools=[lookup.openai_schema()],
        response_format=response_format_for(spec),
        settings=ModelSettings(provider_options={"anthropic": {"cache_system": False}}),
        stream=False,
    )

    assert payload["output_config"] == {
        "format": {
            "type": "json_schema",
            "schema": {
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "score": {"type": "number", "description": "default: 0.0"},
                },
                "required": ["text", "score"],
                "additionalProperties": False,
            },
        }
    }
    assert payload["tools"] == [
        {
            "name": "lookup",
            "description": "Look up an order.",
            "strict": True,
            "input_schema": {
                "type": "object",
                "properties": {
                    "order_id": {"type": "string"},
                    "verbose": {"type": "boolean", "description": "default: false"},
                },
                "required": ["order_id", "verbose"],
                "additionalProperties": False,
            },
        }
    ]


def test_supports_json_schema_follows_the_official_dialect() -> None:
    gateway = "https://gateway.example/anthropic"
    assert AnthropicProvider(model="m", api_key="x").supports_json_schema is True
    assert AnthropicProvider(model="m", base_url=gateway).supports_json_schema is False
    assert (
        AnthropicProvider(
            model="m", base_url=gateway, official_dialect=True
        ).supports_json_schema
        is True
    )
    # The narrower flag wins in both directions.
    assert (
        AnthropicProvider(
            model="m", base_url=gateway, supports_json_schema=True
        ).supports_json_schema
        is True
    )
    assert (
        AnthropicProvider(
            model="m", api_key="x", supports_json_schema=False
        ).supports_json_schema
        is False
    )


def test_cached_prefix_reappears_verbatim_in_the_next_request() -> None:
    # The property caching rests on: everything up to request N's breakpoint
    # is byte-identical at the head of request N+1, even though N's reminder
    # is gone from N+1.
    head = [
        InputEntry(role="system", content="sys"),
        InputEntry(role="user", content="go"),
    ]
    first = _cached_payload(
        [*head, *_loop_turn(1), InputEntry(role="user", content=_REMINDER)]
    )
    second = _cached_payload(
        [
            *head,
            *_loop_turn(1),
            *_loop_turn(2),
            InputEntry(role="user", content=_REMINDER),
        ]
    )
    [(m, b, _)] = _marked(first)
    assert _prefix_through(first, m, b) == _prefix_through(second, m, b)
    # …and the second request's own breakpoint moved forward to its last result.
    [(m2, _, kind)] = _marked(second)
    assert m2 > m and kind == "tool_result"


def _prefix_through(payload: Any, m: int, b: int) -> str:
    """The messages up to block ``b`` of message ``m``, markers stripped."""
    out = []
    for i, message in enumerate(payload["messages"][: m + 1]):
        blocks = message["content"] if i < m else message["content"][: b + 1]
        out.append(
            {
                "role": message["role"],
                "content": [
                    {k: v for k, v in block.items() if k != "cache_control"}
                    for block in blocks
                ],
            }
        )
    return json.dumps(out)


def _ttl_payload(options: dict[str, Any]) -> Any:
    provider = AnthropicProvider(model="claude-haiku-4-5", api_key="x")
    return provider._build_payload(
        entries=[
            InputEntry(role="system", content="sys"),
            InputEntry(role="user", content="go"),
            *_loop_turn(1),
        ],
        tools=[{"type": "function", "function": {"name": "f", "parameters": {}}}],
        response_format=None,
        settings=ModelSettings(provider_options={"anthropic": options}),
        stream=False,
    )


def test_cache_ttl_applies_one_ttl_to_every_breakpoint() -> None:
    # One TTL everywhere: the API rejects a 1h breakpoint after a 5m one.
    payload = _ttl_payload({"cache_ttl": "1h"})
    one_hour = {"type": "ephemeral", "ttl": "1h"}
    assert payload["tools"][-1]["cache_control"] == one_hour
    assert payload["system"][-1]["cache_control"] == one_hour
    [(m, b, _)] = _marked(payload)
    assert payload["messages"][m]["content"][b]["cache_control"] == one_hour
    # A TTL alone opts in; neither knob reaches the wire.
    assert "cache_ttl" not in payload and "cache_system" not in payload


def test_cache_ttl_5m_is_the_default_marker() -> None:
    assert _ttl_payload({"cache_system": True, "cache_ttl": "5m"}) == _ttl_payload(
        {"cache_system": True}
    )


def test_cache_ttl_rejects_unknown_values() -> None:
    with pytest.raises(UserError, match="cache_ttl"):
        _ttl_payload({"cache_ttl": "2h"})


def test_build_payload_maps_settings_cache_and_structured_output() -> None:
    provider = AnthropicProvider(model="claude-haiku-4-5", api_key="x")

    payload = provider._build_payload(
        entries=[
            InputEntry(role="system", content="be terse"),
            InputEntry(role="user", content="hi"),
        ],
        tools=[
            {
                "type": "function",
                "function": {"name": "f", "parameters": {"type": "object"}},
            }
        ],
        response_format={
            "type": "json_schema",
            "json_schema": {"name": "Answer", "schema": {"type": "object"}},
        },
        settings=ModelSettings(
            temperature=0,
            top_p=0.8,
            max_tokens=0,
            stop=["END"],
            parallel_tool_calls=False,
            provider_options={"anthropic": {"cache_system": True}},
        ),
        stream=False,
    )

    assert payload["max_tokens"] == 0
    assert payload["temperature"] == 0
    assert payload["top_p"] == 0.8
    assert payload["stop_sequences"] == ["END"]
    assert payload["system"][-1]["cache_control"] == {"type": "ephemeral"}
    assert payload["tools"][-1]["cache_control"] == {"type": "ephemeral"}
    assert payload["output_config"] == {
        "format": {"type": "json_schema", "schema": {"type": "object"}}
    }
    assert payload["tool_choice"] == {
        "type": "auto",
        "disable_parallel_tool_use": True,
    }


def test_build_payload_extra_overrides_adapter_defaults() -> None:
    provider = AnthropicProvider(model="claude-haiku-4-5", api_key="x")

    payload = provider._build_payload(
        entries=[InputEntry(role="user", content="hi")],
        tools=[
            {
                "type": "function",
                "function": {"name": "f", "parameters": {"type": "object"}},
            }
        ],
        response_format={
            "type": "json_schema",
            "json_schema": {"name": "Answer", "schema": {"type": "object"}},
        },
        settings=ModelSettings(
            parallel_tool_calls=False,
            provider_options={
                "anthropic": {
                    "output_config": {"format": {"type": "json_schema", "schema": {}}},
                    "tool_choice": {"type": "none"},
                }
            },
        ),
        stream=True,
    )

    assert payload["output_config"] == {"format": {"type": "json_schema", "schema": {}}}
    assert payload["tool_choice"] == {"type": "none"}
    assert payload["stream"] is True


def test_build_payload_gates_thinking_replay_by_endpoint_and_option() -> None:
    entries = [
        InputEntry(role="user", content="hi"),
        ReasoningEntry(
            content="think", provider="anthropic", metadata={"signature": "sig"}
        ),
        ToolCallEntry(call_id="c1", name="add", arguments="{}"),
        ToolResultEntry(call_id="c1", output="3"),
    ]

    def block_types(payload: dict) -> list[str]:
        return [
            block["type"]
            for message in payload["messages"]
            if message["role"] == "assistant"
            for block in message["content"]
        ]

    official = AnthropicProvider(
        model="claude-haiku-4-5",
        api_key="x",
        base_url="https://api.anthropic.com/v1",
    )
    compatible = AnthropicProvider(
        model="deepseek-v4-pro",
        api_key="x",
        base_url="https://api.deepseek.com/anthropic",
    )
    thinking_on = ModelSettings(
        provider_options={
            "anthropic": {"thinking": {"type": "enabled", "budget_tokens": 1024}}
        }
    )
    thinking_disabled = ModelSettings(
        provider_options={"anthropic": {"thinking": {"type": "disabled"}}}
    )

    def build(provider: AnthropicProvider, settings: ModelSettings | None) -> dict:
        return provider._build_payload(
            entries, tools=None, response_format=None, settings=settings, stream=True
        )

    # Official endpoint: thinking blocks are rejected unless thinking is on.
    assert block_types(build(official, None)) == ["tool_use"]
    assert block_types(build(official, thinking_disabled)) == ["tool_use"]
    assert block_types(build(official, thinking_on)) == ["thinking", "tool_use"]
    # Default-on endpoints replay regardless of the option.
    assert block_types(build(compatible, None)) == ["thinking", "tool_use"]

    # official_dialect overrides the host inference in both directions:
    # gateways forwarding to the official API get the strict gate, and the
    # official host can be forced lenient.
    strict_gateway = AnthropicProvider(
        model="claude-haiku-4-5",
        api_key="x",
        base_url="https://gateway.example.test/anthropic",
        official_dialect=True,
    )
    lenient_official = AnthropicProvider(
        model="claude-haiku-4-5",
        api_key="x",
        base_url="https://api.anthropic.com/v1",
        official_dialect=False,
    )
    assert block_types(build(strict_gateway, None)) == ["tool_use"]
    assert block_types(build(lenient_official, None)) == ["thinking", "tool_use"]


def test_build_payload_none_valued_option_removes_adapter_default() -> None:
    provider = AnthropicProvider(model="claude-haiku-4-5", api_key="x")

    payload = provider._build_payload(
        entries=[InputEntry(role="user", content="hi")],
        tools=[
            {
                "type": "function",
                "function": {"name": "f", "parameters": {"type": "object"}},
            }
        ],
        response_format=None,
        settings=ModelSettings(
            parallel_tool_calls=False,
            provider_options={"anthropic": {"tool_choice": None}},
        ),
        stream=True,
    )

    # parallel_tool_calls=False would set tool_choice; None strips it.
    assert "tool_choice" not in payload


def test_response_format_ignores_unsupported_openai_shapes() -> None:
    provider = AnthropicProvider(model="claude-haiku-4-5", api_key="x")

    payload = provider._build_payload(
        entries=[InputEntry(role="user", content="hi")],
        tools=None,
        response_format={"type": "json_object"},
        settings=ModelSettings(),
        stream=False,
    )

    assert "output_config" not in payload


def test_provider_options_canonical_key_beats_alias() -> None:
    provider = AnthropicProvider(model="claude-haiku-4-5", api_key="x")

    payload = provider._build_payload(
        entries=[InputEntry(role="user", content="hi")],
        tools=None,
        response_format=None,
        settings=ModelSettings(
            provider_options={"claude": {"top_k": 2}, "anthropic": {"top_k": 1}}
        ),
        stream=True,
    )

    assert payload["top_k"] == 1


def _structured_payload(provider: AnthropicProvider, settings: ModelSettings | None):
    return provider._build_payload(
        entries=[InputEntry(role="user", content="hi")],
        tools=None,
        response_format={
            "type": "json_schema",
            "json_schema": {"name": "Answer", "schema": {"type": "object"}},
        },
        settings=settings,
        stream=True,
    )


def test_extra_body_output_config_joins_structured_output_format() -> None:
    """``output_config`` carries both structured output's ``format`` and the
    user's ``effort``: absent leaves ours, an object joins it, None removes
    the whole field (the raw-removal contract must survive the join)."""
    plain = AnthropicProvider(model="claude-opus-5", api_key="x")
    assert _structured_payload(plain, None)["output_config"] == {
        "format": {"type": "json_schema", "schema": {"type": "object"}}
    }

    effort = AnthropicProvider(
        model="claude-opus-5",
        api_key="x",
        extra_body={"output_config": {"effort": "medium"}},
    )
    assert _structured_payload(effort, None)["output_config"] == {
        "format": {"type": "json_schema", "schema": {"type": "object"}},
        "effort": "medium",
    }

    stripped = AnthropicProvider(
        model="claude-opus-5", api_key="x", extra_body={"output_config": None}
    )
    assert "output_config" not in _structured_payload(stripped, None)


def test_extra_body_is_overridden_by_agent_options_and_gates_thinking() -> None:
    provider = AnthropicProvider(
        model="claude-opus-5",
        api_key="x",
        extra_body={
            "thinking": {"type": "adaptive"},
            "output_config": {"effort": "low"},
            "cache_system": True,
        },
    )
    entries = [
        InputEntry(role="user", content="hi"),
        ReasoningEntry(
            content="hmm", provider="anthropic", metadata={"signature": "s"}
        ),
        AssistantTextEntry(content="ok"),
        InputEntry(role="user", content="more"),
    ]

    def build(settings: ModelSettings | None) -> dict:
        return provider._build_payload(
            entries, tools=None, response_format=None, settings=settings, stream=True
        )

    # The connection enables thinking, so the earlier thinking block replays;
    # cache_system is consumed (not sent) and marks the system prompt.
    payload = build(None)
    assert payload["thinking"] == {"type": "adaptive"}
    assert payload["output_config"] == {"effort": "low"}
    assert "cache_system" not in payload
    assert any(
        block.get("type") == "thinking"
        for message in payload["messages"]
        if message["role"] == "assistant"
        for block in message["content"]
    )

    # An agent turning thinking off wins over the connection, and the strict
    # official host then drops the stale thinking block.
    payload = build(
        ModelSettings(
            provider_options={"anthropic": {"thinking": {"type": "disabled"}}}
        )
    )
    assert payload["thinking"] == {"type": "disabled"}
    assert not any(
        block.get("type") == "thinking"
        for message in payload["messages"]
        if message["role"] == "assistant"
        for block in message["content"]
    )


@pytest.mark.asyncio
async def test_aclose_closes_owned_client_and_allows_reuse() -> None:
    provider = AnthropicProvider(model="claude-haiku-4-5", api_key="x")

    first = provider._http()
    await provider.aclose()

    assert first.is_closed
    second = provider._http()
    assert second is not first
    assert not second.is_closed
    await provider.aclose()


@pytest.mark.asyncio
async def test_aclose_leaves_injected_client_open() -> None:
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200))
    )
    provider = AnthropicProvider(model="claude-haiku-4-5", api_key="x", client=client)

    await provider.aclose()

    assert not client.is_closed
    await client.aclose()


def test_headers_include_extra_headers_without_overriding_explicit_api_key() -> None:
    provider = AnthropicProvider(
        model="claude-haiku-4-5",
        api_key="real-key",
        default_headers={
            "anthropic-beta": "fine-grained-tool-streaming-2025-05-14",
            "x-api-key": "wrong-key",
        },
    )

    headers = provider._headers()

    assert headers["x-api-key"] == "real-key"
    assert headers["anthropic-beta"] == "fine-grained-tool-streaming-2025-05-14"


@pytest.mark.asyncio
async def test_created_client_ignores_ambient_socks_proxy(monkeypatch: Any) -> None:
    monkeypatch.setenv("ALL_PROXY", "socks5://127.0.0.1:7897")
    provider = AnthropicProvider(model="claude-haiku-4-5", api_key="x")

    provider._http()
    await provider.aclose()


@pytest.mark.asyncio
async def test_stream_parses_text_reasoning_tool_usage_and_finish() -> None:
    body = _sse(
        [
            {
                "type": "message_start",
                "message": {
                    "usage": {
                        "input_tokens": 10,
                        "output_tokens": 0,
                        "cache_creation_input_tokens": 2,
                        "cache_read_input_tokens": 3,
                    }
                },
            },
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text"},
            },
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": "hi"},
            },
            {"type": "content_block_stop", "index": 0},
            {
                "type": "content_block_start",
                "index": 1,
                "content_block": {"type": "thinking"},
            },
            {
                "type": "content_block_delta",
                "index": 1,
                "delta": {"type": "thinking_delta", "thinking": "think"},
            },
            {
                "type": "content_block_delta",
                "index": 1,
                "delta": {"type": "signature_delta", "signature": "sig"},
            },
            {"type": "content_block_stop", "index": 1},
            {
                "type": "content_block_start",
                "index": 2,
                "content_block": {"type": "tool_use", "id": "c1", "name": "lookup"},
            },
            {
                "type": "content_block_delta",
                "index": 2,
                "delta": {"type": "input_json_delta", "partial_json": '{"q":'},
            },
            {
                "type": "content_block_delta",
                "index": 2,
                "delta": {"type": "input_json_delta", "partial_json": '"x"}'},
            },
            {"type": "content_block_stop", "index": 2},
            {
                "type": "message_delta",
                "delta": {"stop_reason": "tool_use"},
                "usage": {
                    "output_tokens": 8,
                    "cache_creation_input_tokens": 4,
                    "cache_read_input_tokens": 5,
                },
            },
            {"type": "message_stop"},
        ]
    )
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, content=body))
    )
    provider = AnthropicProvider(model="claude-haiku-4-5", api_key="x", client=client)

    deltas = await _collect(provider.stream([InputEntry(role="user", content="hi")]))

    assert "".join(delta.text for delta in _deltas(deltas, TextDelta)) == "hi"
    assert "".join(delta.text for delta in _deltas(deltas, ReasoningDelta)) == "think"
    tool_deltas = list(_deltas(deltas, ToolCallDelta))
    assert [delta.arguments for delta in tool_deltas] == ["", '{"q":', '"x"}']
    assert all(
        delta.call_id == "c1" and delta.name == "lookup" for delta in tool_deltas
    )
    usage = next(_deltas(deltas, UsageDelta)).usage
    # ``input_tokens`` is normalized to the full prompt: Anthropic's raw
    # ``input_tokens`` (10, uncached slice only) plus the final cache
    # write/read counts from message_delta (4 + 5).
    assert usage.input_tokens == 19
    assert usage.output_tokens == 8
    assert usage.cache_write_tokens == 4
    assert usage.cache_read_tokens == 5
    completed_entries = [delta.entry for delta in _deltas(deltas, EntryCompletedDelta)]
    assert completed_entries[0] == AssistantTextEntry(content="hi")
    assert completed_entries[1] == ReasoningEntry(
        content="think",
        provider="anthropic",
        metadata={"signature": "sig"},
    )
    assert completed_entries[2] == ToolCallEntry(
        call_id="c1",
        name="lookup",
        arguments='{"q":"x"}',
    )
    assert next(_deltas(deltas, FinishDelta)).reason == "tool_calls"


@pytest.mark.asyncio
async def test_stream_tool_use_with_prefilled_input_block() -> None:
    """Some gateways deliver the full tool input in content_block_start."""
    body = _sse(
        [
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {
                    "type": "tool_use",
                    "id": "c1",
                    "name": "add",
                    "input": {"a": 1},
                },
            },
            {"type": "content_block_stop", "index": 0},
            {"type": "message_stop"},
        ]
    )
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, content=body))
    )
    provider = AnthropicProvider(model="claude-haiku-4-5", api_key="x", client=client)

    deltas = await _collect(provider.stream([InputEntry(role="user", content="hi")]))

    tool_delta = next(_deltas(deltas, ToolCallDelta))
    assert json.loads(tool_delta.arguments) == {"a": 1}
    entry = next(_deltas(deltas, EntryCompletedDelta)).entry
    assert isinstance(entry, ToolCallEntry)
    assert json.loads(entry.arguments) == {"a": 1}


@pytest.mark.asyncio
async def test_stream_without_usage_or_stop_reason_reports_defaults() -> None:
    body = _sse([{"type": "message_stop"}])
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, content=body))
    )
    provider = AnthropicProvider(model="claude-haiku-4-5", api_key="x", client=client)

    deltas = await _collect(provider.stream([InputEntry(role="user", content="hi")]))

    usage = next(_deltas(deltas, UsageDelta)).usage
    assert (usage.input_tokens, usage.output_tokens) == (0, 0)
    assert next(_deltas(deltas, FinishDelta)).reason is None


@pytest.mark.asyncio
async def test_stream_truncated_without_stop_reason_or_message_stop_is_retryable() -> (
    None
):
    """A stream cut mid-tool-call (no stop_reason, no message_stop) raises retryably.

    Symmetric with the OpenAI adapter: the transport closes cleanly at a frame
    boundary, so nothing else fires; the guard turns the truncation into a
    retryable error rather than letting a half-formed tool call be assembled.
    """
    body = _sse(
        [
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "tool_use", "id": "c1", "name": "write_file"},
            },
            {
                "type": "content_block_delta",
                "index": 0,
                # cut off mid-arguments — no content_block_stop, message_delta,
                # or message_stop follows
                "delta": {"type": "input_json_delta", "partial_json": '{"path":'},
            },
        ]
    )
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, content=body))
    )
    provider = AnthropicProvider(model="claude-haiku-4-5", api_key="x", client=client)

    with pytest.raises(ProviderError) as exc_info:
        await _collect(provider.stream([InputEntry(role="user", content="hi")]))
    assert exc_info.value.retryable is True
    assert "truncated" in str(exc_info.value)


@pytest.mark.asyncio
async def test_stream_captures_redacted_thinking() -> None:
    body = _sse(
        [
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "redacted_thinking", "data": "blob=="},
            },
            {"type": "content_block_stop", "index": 0},
            {
                "type": "content_block_start",
                "index": 1,
                "content_block": {"type": "text"},
            },
            {
                "type": "content_block_delta",
                "index": 1,
                "delta": {"type": "text_delta", "text": "hi"},
            },
            {"type": "content_block_stop", "index": 1},
            {"type": "message_stop"},
        ]
    )
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, content=body))
    )
    provider = AnthropicProvider(model="claude-haiku-4-5", api_key="x", client=client)

    deltas = await _collect(provider.stream([InputEntry(role="user", content="hi")]))

    # Redacted content is encrypted: preserved for replay, never displayed.
    assert not list(_deltas(deltas, ReasoningDelta))
    completed = [delta.entry for delta in _deltas(deltas, EntryCompletedDelta)]
    assert completed[0] == ReasoningEntry(
        content="", provider="anthropic", metadata={"redacted": "blob=="}
    )
    assert completed[1] == AssistantTextEntry(content="hi")


@pytest.mark.asyncio
async def test_stream_error_raises_provider_error() -> None:
    body = _sse(
        [
            {
                "type": "error",
                "error": {"type": "overloaded_error", "message": "try later"},
            }
        ]
    )
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, content=body))
    )
    provider = AnthropicProvider(model="claude-haiku-4-5", api_key="x", client=client)

    with pytest.raises(ProviderError) as exc_info:
        await _collect(provider.stream([InputEntry(role="user", content="hi")]))

    assert exc_info.value.vendor == "anthropic"
    assert exc_info.value.retryable is True


@pytest.mark.asyncio
async def test_missing_official_api_key_raises_user_error(monkeypatch: Any) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    provider = AnthropicProvider(
        model="claude-haiku-4-5", base_url="https://api.anthropic.com/v1"
    )

    with pytest.raises(UserError, match="requires an API key"):
        await _collect(provider.stream([InputEntry(role="user", content="hi")]))


@pytest.mark.asyncio
async def test_transport_errors_are_classified() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom", request=request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = AnthropicProvider(model="claude-haiku-4-5", api_key="x", client=client)

    with pytest.raises(ProviderError) as exc_info:
        await _collect(provider.stream([InputEntry(role="user", content="hi")]))

    assert exc_info.value.vendor == "anthropic"
    assert exc_info.value.retryable is True


@pytest.mark.asyncio
async def test_http_context_overflow_is_classified() -> None:
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(400, content=b"prompt is too long")
        )
    )
    provider = AnthropicProvider(model="claude-haiku-4-5", api_key="x", client=client)

    with pytest.raises(ContextOverflowError):
        await _collect(provider.stream([InputEntry(role="user", content="hi")]))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "message",
    [
        # Both Anthropic forms put the *requested* count before the limit.
        "prompt is too long: 208310 tokens > 200000 maximum",
        "input length and max_tokens exceed context limit: 188240 + 21333 > 200000,"
        " decrease input length or max_tokens and try again",
    ],
)
async def test_http_context_overflow_reports_the_stated_window(message: str) -> None:
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(400, content=message.encode())
        )
    )
    provider = AnthropicProvider(model="claude-haiku-4-5", api_key="x", client=client)

    with pytest.raises(ContextOverflowError) as exc_info:
        await _collect(provider.stream([InputEntry(role="user", content="hi")]))

    assert exc_info.value.reported_window == 200_000


def test_stop_reason_and_context_overflow_helpers() -> None:
    assert _normalize_stop_reason("end_turn") == "stop"
    assert _normalize_stop_reason("max_tokens") == "length"
    assert _normalize_stop_reason("unknown") == "unknown"
    assert _is_context_overflow(400, "input is too long")
    assert _is_context_overflow(413, "context window exceeded")
    assert not _is_context_overflow(500, "prompt is too long")
    assert not _is_context_overflow(400, "invalid api key")


def test_context_overflow_recognizes_openai_phrasing_from_compat_gateways() -> None:
    """Anthropic-dialect gateways answer in OpenAI's words, not Anthropic's.

    Verbatim from DeepSeek's ``/anthropic`` endpoint. Missing it meant the run
    died on a plain ``ProviderError`` instead of compacting and retrying.
    """
    body = (
        '{"error":{"message":"This model\'s maximum context length is 1048565 tokens. '
        "However, you requested 2046802 tokens (1982802 in the messages, 64000 in the "
        'completion). Please reduce the length of the messages or completion.",'
        '"type":"invalid_request_error"}}'
    )
    assert _is_context_overflow(400, body)
    assert window_from_error(body) == 1_048_565


# --------------------------------------------------- endpoint self-report -


@pytest.mark.asyncio
async def test_discover_reads_the_official_models_api() -> None:
    """api.anthropic.com publishes ``max_input_tokens`` per model (2026-03+).

    The Models API describes the deployment as served to *this* org. The probe
    retrieves the one model rather than paging the listing, so an alias
    resolves too.
    """
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "type": "model",
                "id": "claude-opus-4-8-20260601",
                "display_name": "Claude Opus 4.8",
                "max_input_tokens": 500_000,
                "max_tokens": 128_000,
            },
        )

    provider = AnthropicProvider(
        model="claude-opus-4-8",
        api_key="x",
        base_url="https://api.anthropic.com/v1",
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    assert provider.context_window() is None  # nothing guessed before the probe
    assert await provider.discover_context_window() == 500_000
    assert provider.context_window() == 500_000
    assert seen[0].url.path == "/v1/models/claude-opus-4-8"
    assert seen[0].headers["x-api-key"] == "x"


@pytest.mark.asyncio
async def test_discover_reads_a_window_from_a_compatible_gateway() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200, json={"data": [{"id": "glm-4", "context_length": 128_000}]}
        )

    provider = AnthropicProvider(
        model="glm-4",
        api_key="x",
        base_url="https://gw.test/anthropic",
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    assert provider.context_window() is None  # not a Claude name
    assert await provider.discover_context_window() == 128_000
    assert provider.context_window() == 128_000
    assert seen[0].url.host == "gw.test"
    assert seen[0].url.path == "/anthropic/models"
    assert seen[0].headers["x-api-key"] == "x"


@pytest.mark.asyncio
async def test_overflow_does_not_mutate_the_providers_own_window() -> None:
    """An enforced limit travels on the error; the policy learns and persists
    it per session. The provider keeps reporting only what the endpoint
    advertises (here: nothing)."""
    body = b"prompt is too long: 208310 tokens > 200000 maximum"
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(400, content=body))
    )
    provider = AnthropicProvider(
        model="glm-4", api_key="x", base_url="https://gw.test/anthropic", client=client
    )
    assert provider.context_window() is None

    with pytest.raises(ContextOverflowError) as exc_info:
        await _collect(provider.stream([InputEntry(role="user", content="hi")]))

    assert exc_info.value.reported_window == 200_000
    assert provider.context_window() is None


def test_message_translation_wraps_non_object_tool_arguments() -> None:
    """The wire requires ``input`` to be an object. Entries that never passed
    this run's preflight (pre-fix sessions, hand-seeded history) may carry
    valid-JSON non-objects; they wrap exactly like _normalize_call_args."""
    entries = [
        InputEntry(role="user", content="go"),
        ToolCallEntry(call_id="c1", name="f", arguments="[1,2]"),
        ToolResultEntry(call_id="c1", output="err", is_error=True),
        ToolCallEntry(call_id="c2", name="f", arguments='{"a": 1}'),
        ToolResultEntry(call_id="c2", output="ok"),
    ]
    _, msgs = _to_anthropic_messages(entries)
    tool_uses = [
        block
        for msg in msgs
        for block in msg["content"]
        if isinstance(block, dict) and block.get("type") == "tool_use"
    ]
    assert tool_uses[0]["input"] == {"_raw": "[1,2]"}  # non-object: wrapped
    assert tool_uses[1]["input"] == {"a": 1}  # object: untouched


async def test_stream_accepts_gateway_style_complete_blocks() -> None:
    """Some gateways put complete content in ``content_block_start`` (full
    text / thinking+signature / tool input) instead of streaming deltas."""
    body = _sse(
        [
            {"type": "message_start", "message": {"usage": {"input_tokens": 5}}},
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {
                    "type": "thinking",
                    "thinking": "hmm",
                    "signature": "sig0",
                },
            },
            {"type": "content_block_stop", "index": 0},
            {
                "type": "content_block_start",
                "index": 1,
                "content_block": {"type": "redacted_thinking", "data": "opaque"},
            },
            {"type": "content_block_stop", "index": 1},
            {
                "type": "content_block_start",
                "index": 2,
                "content_block": {"type": "text", "text": "full answer"},
            },
            {"type": "content_block_stop", "index": 2},
            {
                "type": "content_block_start",
                "index": 3,
                "content_block": {
                    "type": "tool_use",
                    "id": "c9",
                    "name": "lookup",
                    "input": {"q": "x"},
                },
            },
            {"type": "content_block_stop", "index": 3},
            {"type": "message_delta", "delta": {"stop_reason": "tool_use"}},
            {"type": "message_stop"},
        ]
    )
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, content=body))
    )
    provider = AnthropicProvider(model="claude-haiku-4-5", api_key="x", client=client)
    deltas = await _collect(provider.stream([InputEntry(role="user", content="hi")]))

    assert "".join(d.text for d in _deltas(deltas, TextDelta)) == "full answer"
    assert "".join(d.text for d in _deltas(deltas, ReasoningDelta)) == "hmm"
    tool = next(_deltas(deltas, ToolCallDelta))
    assert tool.call_id == "c9" and tool.arguments == '{"q": "x"}'
    completed = [d.entry for d in _deltas(deltas, EntryCompletedDelta)]
    assert completed[0] == ReasoningEntry(
        content="hmm", provider="anthropic", metadata={"signature": "sig0"}
    )
    assert completed[1] == ReasoningEntry(
        content="", provider="anthropic", metadata={"redacted": "opaque"}
    )
    assert completed[2] == AssistantTextEntry(content="full answer")
    assert completed[3] == ToolCallEntry(
        call_id="c9", name="lookup", arguments='{"q": "x"}'
    )


def test_headers_merge_is_case_insensitive() -> None:
    provider = AnthropicProvider(
        model="m",
        api_key="secret",
        default_headers={"X-Api-Key": "spoof", "Anthropic-Version": "2099-01-01"},
    )
    headers = provider._headers()
    # No duplicate keys under different casings; the api key stays ours and
    # the version override lands on the one canonical key.
    assert headers["x-api-key"] == "secret"
    assert headers["anthropic-version"] == "2099-01-01"
    assert len([k for k in headers if k.lower() == "anthropic-version"]) == 1
