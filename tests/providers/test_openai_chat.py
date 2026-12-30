"""Tests for the OpenAI Chat Completions provider adapter."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from pydantic import BaseModel

from lovia import Agent, FilePart, ImagePart, Runner, TextPart, events, tool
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
    ToolCallEntry,
    ToolCallDelta,
    ToolResultEntry,
    UsageDelta,
)
from lovia.messages import Message, ToolCall
from lovia.providers.base import ModelSettings
from lovia.providers.openai_chat import (
    OpenAIChatProvider,
    _is_context_overflow,
    entries_to_openai_messages,
    message_to_openai,
)

from tests.scripted_provider import ScriptedProvider, text


def _sse(events: list[dict[str, Any]]) -> bytes:
    lines: list[str] = []
    for evt in events:
        lines.append("event: chat.completion.chunk")
        lines.append(f"data: {json.dumps(evt)}")
        lines.append("")
    lines.append("data: [DONE]")
    lines.append("")
    return "\n".join(lines).encode()


def _sse_truncated(events: list[dict[str, Any]]) -> bytes:
    """Like :func:`_sse` but with no ``[DONE]`` terminator — a cut-off stream."""
    lines: list[str] = []
    for evt in events:
        lines.append("event: chat.completion.chunk")
        lines.append(f"data: {json.dumps(evt)}")
        lines.append("")
    return "\n".join(lines).encode()


async def _collect(stream: Any) -> list[ModelDelta]:
    out: list[ModelDelta] = []
    async for delta in stream:
        out.append(delta)
    return out


def _deltas(deltas: list[ModelDelta], cls: type[Any]) -> Iterator[Any]:
    return (delta for delta in deltas if isinstance(delta, cls))


def test_message_to_openai_serializes_multimodal_and_tool_fields() -> None:
    msg = Message(
        role="assistant",
        content=[
            TextPart("look"),
            ImagePart(url="https://example.test/img.png", detail="low"),
        ],
        tool_calls=[ToolCall(id="c1", name="lookup", arguments='{"q":"x"}')],
        name="agent",
    )

    out = message_to_openai(msg)

    assert out == {
        "role": "assistant",
        "content": [
            {"type": "text", "text": "look"},
            {
                "type": "image_url",
                "image_url": {"url": "https://example.test/img.png", "detail": "low"},
            },
        ],
        "tool_calls": [
            {
                "id": "c1",
                "type": "function",
                "function": {"name": "lookup", "arguments": '{"q":"x"}'},
            }
        ],
        "name": "agent",
    }


def test_message_to_openai_serializes_inline_file_blocks() -> None:
    msg = Message(
        role="user",
        content=[
            TextPart("summarize"),
            FilePart(data="cGRm", mime_type="application/pdf", filename="doc.pdf"),
        ],
    )

    out = message_to_openai(msg)

    assert out["content"] == [
        {"type": "text", "text": "summarize"},
        {
            "type": "file",
            "file": {
                "file_data": "data:application/pdf;base64,cGRm",
                "filename": "doc.pdf",
            },
        },
    ]


def test_message_to_openai_serializes_tool_result_messages() -> None:
    msg = Message(role="tool", content="42", tool_call_id="call_1", name="ignored")

    assert message_to_openai(msg) == {
        "role": "tool",
        "content": "42",
        "tool_call_id": "call_1",
    }


def test_message_to_openai_rejects_file_url_blocks() -> None:
    msg = Message(
        role="user",
        content=[FilePart.from_url("https://example.test/doc.pdf")],
    )

    with pytest.raises(UserError, match="does not support FilePart URL"):
        message_to_openai(msg)


def test_entries_to_openai_messages_flushes_assistant_entries_in_order() -> None:
    out = entries_to_openai_messages(
        [
            InputEntry(role="user", content="first"),
            ReasoningEntry(content="ignored", provider="other-provider"),
            ReasoningEntry(content="think", provider="openai-chat"),
            AssistantTextEntry(content="hel"),
            AssistantTextEntry(content="lo"),
            ToolCallEntry(call_id="call_1", name="add", arguments='{"a":1}'),
            ToolResultEntry(call_id="call_1", output="1"),
            AssistantTextEntry(content="done"),
            InputEntry(role="user", content="next"),
        ]
    )

    assert out == [
        {"role": "user", "content": "first"},
        {
            "role": "assistant",
            "content": "hello",
            "reasoning_content": "think",
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "add", "arguments": '{"a":1}'},
                }
            ],
        },
        {"role": "tool", "content": "1", "tool_call_id": "call_1"},
        {"role": "assistant", "content": "done"},
        {"role": "user", "content": "next"},
    ]


def test_tool_result_images_ride_one_synthetic_user_message_per_turn() -> None:
    """The tool role is text-only: a turn's result images flush as ONE user
    message after all of that turn's tool messages, each labeled by call —
    parallel-call-safe, and nothing interleaves the tool-reply run."""
    image_a = ImagePart(data="YQ==", mime_type="image/png")
    image_b = ImagePart(data="Yg==", mime_type="image/jpeg")
    out = entries_to_openai_messages(
        [
            ToolCallEntry(call_id="c1", name="view_image", arguments="{}"),
            ToolCallEntry(call_id="c2", name="view_image", arguments="{}"),
            ToolResultEntry(call_id="c1", output="a.png", parts=[image_a]),
            ToolResultEntry(call_id="c2", output="b.jpg", parts=[image_b]),
            AssistantTextEntry(content="looked"),
        ],
    )

    roles = [m["role"] for m in out]
    assert roles == ["assistant", "tool", "tool", "user", "assistant"]
    for tool_msg in (out[1], out[2]):
        assert "attached in the user message" in tool_msg["content"]
    synthetic = out[3]["content"]
    assert [p["type"] for p in synthetic] == [
        "text",
        "image_url",
        "text",
        "image_url",
    ]
    assert "c1" in synthetic[0]["text"]
    assert synthetic[1]["image_url"]["url"] == "data:image/png;base64,YQ=="
    assert "c2" in synthetic[2]["text"]


def test_tool_result_images_flush_before_following_user_input() -> None:
    """The synthetic message lands before the next input; adjacent user
    messages then merge (the standard ``_append_input_message`` behavior),
    keeping images ahead of the user's own text."""
    image = ImagePart(data="YQ==", mime_type="image/png")
    out = entries_to_openai_messages(
        [
            ToolCallEntry(call_id="c1", name="view_image", arguments="{}"),
            ToolResultEntry(call_id="c1", output="a.png", parts=[image]),
            InputEntry(role="user", content="next question"),
        ],
    )

    assert [m["role"] for m in out] == ["assistant", "tool", "user"]
    merged = out[2]["content"]
    assert [p["type"] for p in merged] == ["text", "image_url", "text", "text"]
    assert merged[-1] == {"type": "text", "text": "next question"}


def test_images_withheld_for_a_model_that_takes_none() -> None:
    """What the runner hands a text-only model (``without_images``): a line
    of text where each image was — in a tool result and in a user message —
    and no synthetic image message."""
    image = ImagePart(data="YQ==", mime_type="image/png")
    entries: list[TranscriptEntry] = [
        InputEntry(role="user", content=[TextPart("what is this?"), image]),
        ToolCallEntry(call_id="c1", name="view_image", arguments="{}"),
        ToolResultEntry(
            call_id="c1",
            output="a.png\n[image: image/png, 1 B]",
            parts=[TextPart("a.png"), image],
        ),
    ]

    sent = without_images(entries)
    out = entries_to_openai_messages(sent)

    assert [m["role"] for m in out] == ["user", "assistant", "tool"]
    assert out[0]["content"] == [
        {"type": "text", "text": "what is this?"},
        {"type": "text", "text": IMAGE_NOT_SHOWN},
    ]
    assert out[2]["content"] == f"a.png\n{IMAGE_NOT_SHOWN}"
    # View-only: the transcript keeps its images, for a model that sees.
    assert entries[0].content[1] is image  # type: ignore[union-attr,index]
    assert without_images(sent) is sent


def test_entries_to_openai_messages_drops_orphan_reasoning() -> None:
    out = entries_to_openai_messages(
        [
            InputEntry(role="user", content="before"),
            ReasoningEntry(content="stale", provider="openai-chat"),
            InputEntry(role="user", content="after"),
        ]
    )

    assert out == [{"role": "user", "content": "before\n\nafter"}]


def test_entries_to_openai_messages_keeps_reasoning_with_tool_call() -> None:
    out = entries_to_openai_messages(
        [
            ReasoningEntry(content="think", provider="openai-chat"),
            ToolCallEntry(call_id="call_1", name="add", arguments='{"a":1}'),
        ]
    )

    assert out == [
        {
            "role": "assistant",
            "reasoning_content": "think",
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "add", "arguments": '{"a":1}'},
                }
            ],
        }
    ]


def test_entries_to_openai_messages_can_exclude_reasoning() -> None:
    out = entries_to_openai_messages(
        [
            ReasoningEntry(content="think", provider="openai-chat"),
            ToolCallEntry(call_id="call_1", name="add", arguments='{"a":1}'),
        ],
        include_reasoning=False,
    )

    assert out == [
        {
            "role": "assistant",
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "add", "arguments": '{"a":1}'},
                }
            ],
        }
    ]


def _reasoning_replayed(provider: OpenAIChatProvider) -> bool:
    payload = provider._build_payload(
        [
            InputEntry(role="user", content="hi"),
            ReasoningEntry(content="think", provider="openai-chat"),
            AssistantTextEntry(content="ok"),
            InputEntry(role="user", content="next"),
        ],
        tools=None,
        response_format=None,
        settings=None,
        stream=True,
    )
    assistant = next(m for m in payload["messages"] if m["role"] == "assistant")
    return "reasoning_content" in assistant


@pytest.mark.parametrize("base_url", ["https://api.deepseek.com", None])
def test_a_reply_cut_while_reasoning_leaves_a_valid_next_request(
    base_url: str | None,
) -> None:
    # What the runner sends after such a reply: the cut reasoning, then its
    # own prompt. No assistant message may hold reasoning alone, whether or
    # not the endpoint has reasoning replayed.
    provider = OpenAIChatProvider(model="m", api_key="k", base_url=base_url)
    cut = ReasoningEntry(content="cut mid-thought", provider=provider.name)
    payload = provider._build_payload(
        [
            InputEntry(role="user", content="go"),
            ToolCallEntry(call_id="c1", name="add", arguments="{}"),
            ToolResultEntry(call_id="c1", output="3"),
            cut,
            InputEntry(role="user", content="cut, act now", origin="runtime"),
            cut,
            InputEntry(role="user", content="cut, act now", origin="runtime"),
        ],
        tools=None,
        response_format=None,
        settings=ModelSettings(),
        stream=True,
    )

    assert [m["role"] for m in payload["messages"]] == [
        "user",
        "assistant",
        "tool",
        "user",
    ]
    assert "cut mid-thought" not in json.dumps(payload)
    assert payload["messages"][-1]["content"] == "cut, act now\n\ncut, act now"


def test_reasoning_replay_defaults_per_endpoint_host() -> None:
    # DeepSeek requires the echo; the official API rejects the field;
    # unknown compatible endpoints default to replaying.
    assert _reasoning_replayed(
        OpenAIChatProvider(model="m", api_key="k", base_url="https://api.deepseek.com")
    )
    assert not _reasoning_replayed(
        OpenAIChatProvider(model="m", api_key="k", base_url="https://api.openai.com/v1")
    )
    assert _reasoning_replayed(
        OpenAIChatProvider(model="m", api_key="k", base_url="https://example.test/v1")
    )


def test_reasoning_replay_explicit_override_beats_host_default() -> None:
    assert not _reasoning_replayed(
        OpenAIChatProvider(
            model="m",
            api_key="k",
            base_url="https://api.deepseek.com",
            replay_reasoning=False,
        )
    )
    assert _reasoning_replayed(
        OpenAIChatProvider(
            model="m",
            api_key="k",
            base_url="https://api.openai.com/v1",
            replay_reasoning=True,
        )
    )


def test_entries_to_openai_messages_coalesces_adjacent_user_entries() -> None:
    out = entries_to_openai_messages(
        [
            InputEntry(role="user", content="one"),
            InputEntry(role="user", content="two"),
        ]
    )

    assert out == [{"role": "user", "content": "one\n\ntwo"}]


def test_build_payload_skips_compacted_reasoning_only_turn() -> None:
    provider = OpenAIChatProvider(model="gpt-5", api_key="sk-test")

    payload = provider._build_payload(
        [
            InputEntry(role="user", content="[Context summary]\n\nold state"),
            ReasoningEntry(content="orphaned replay state", provider="openai-chat"),
            InputEntry(role="user", content="continue"),
        ],
        tools=None,
        response_format=None,
        settings=ModelSettings(),
        stream=True,
    )

    assert payload["messages"] == [
        {
            "role": "user",
            "content": "[Context summary]\n\nold state\n\ncontinue",
        }
    ]


def test_build_payload_maps_settings_and_stream_options() -> None:
    provider = OpenAIChatProvider(
        model="gpt-5", api_key="sk-test", base_url="https://example.test/v1"
    )

    payload = provider._build_payload(
        [InputEntry(role="user", content="hi")],
        tools=[{"type": "function", "function": {"name": "f"}}],
        response_format={"type": "json_object"},
        settings=ModelSettings(
            temperature=0,
            top_p=0.5,
            max_tokens=50,
            stop=["END"],
            parallel_tool_calls=False,
            provider_options={"openai-chat": {"seed": 1}},
        ),
        stream=True,
    )

    assert payload["model"] == "gpt-5"
    assert payload["stream"] is True
    assert payload["stream_options"] == {"include_usage": True}
    assert payload["tools"] == [{"type": "function", "function": {"name": "f"}}]
    assert payload["response_format"] == {"type": "json_object"}
    assert payload["temperature"] == 0
    assert payload["top_p"] == 0.5
    assert payload["max_tokens"] == 50
    assert payload["stop"] == ["END"]
    assert payload["parallel_tool_calls"] is False
    assert payload["seed"] == 1


def test_build_payload_uses_max_completion_tokens_on_official_endpoint() -> None:
    def payload_for(base_url: str) -> dict[str, Any]:
        provider = OpenAIChatProvider(
            model="gpt-5", api_key="sk-test", base_url=base_url
        )
        return provider._build_payload(
            [InputEntry(role="user", content="hi")],
            tools=None,
            response_format=None,
            settings=ModelSettings(max_tokens=50),
            stream=True,
        )

    official = payload_for("https://api.openai.com/v1")
    assert official["max_completion_tokens"] == 50
    assert "max_tokens" not in official

    compatible = payload_for("https://api.deepseek.com")
    assert compatible["max_tokens"] == 50
    assert "max_completion_tokens" not in compatible


def test_provider_options_canonical_key_beats_alias() -> None:
    provider = OpenAIChatProvider(
        model="gpt-5", api_key="sk-test", base_url="https://example.test/v1"
    )

    payload = provider._build_payload(
        [InputEntry(role="user", content="hi")],
        tools=None,
        response_format=None,
        settings=ModelSettings(
            provider_options={"openai": {"seed": 2}, "openai-chat": {"seed": 1}}
        ),
        stream=True,
    )

    assert payload["seed"] == 1


def test_extra_body_renders_after_typed_settings_and_before_agent_options() -> None:
    provider = OpenAIChatProvider(
        model="qwen",
        base_url="http://localhost:8000/v1",
        extra_body={
            "chat_template_kwargs": {"enable_thinking": True},
            "reasoning_effort": "medium",
            "max_tokens": 65536,
            "stream_options": None,
        },
    )

    payload = provider._build_payload(
        [InputEntry(role="user", content="hi")],
        tools=None,
        response_format=None,
        settings=ModelSettings(
            max_tokens=10,
            provider_options={
                "openai": {"chat_template_kwargs": {"enable_thinking": False}}
            },
        ),
        stream=True,
    )

    # Connection field kept; raw beats the typed max_tokens; agent scope
    # replaces the nested object wholesale; None strips the adapter default.
    assert payload["reasoning_effort"] == "medium"
    assert payload["max_tokens"] == 65536
    assert payload["chat_template_kwargs"] == {"enable_thinking": False}
    assert "stream_options" not in payload


def test_extra_body_applies_without_settings() -> None:
    provider = OpenAIChatProvider(
        model="qwen",
        base_url="http://localhost:8000/v1",
        extra_body={"reasoning_effort": "low"},
    )

    payload = provider._build_payload(
        [InputEntry(role="user", content="hi")],
        tools=None,
        response_format=None,
        settings=None,
        stream=False,
    )

    assert payload["reasoning_effort"] == "low"


def test_entries_to_openai_messages_merges_adjacent_multimodal_user_entries() -> None:
    out = entries_to_openai_messages(
        [
            InputEntry(
                role="user",
                content=[TextPart("look"), ImagePart(url="https://x/y.png")],
            ),
            InputEntry(role="user", content="more"),
        ]
    )

    assert out == [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "look"},
                {"type": "image_url", "image_url": {"url": "https://x/y.png"}},
                {"type": "text", "text": "\n\n"},
                {"type": "text", "text": "more"},
            ],
        }
    ]


@pytest.mark.asyncio
async def test_aclose_closes_owned_client_and_allows_reuse() -> None:
    provider = OpenAIChatProvider(model="gpt-5", api_key="sk-test")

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
    provider = OpenAIChatProvider(model="gpt-5", api_key="sk-test", client=client)

    await provider.aclose()

    assert not client.is_closed
    await client.aclose()


def test_headers_keep_explicit_api_key_when_extra_headers_overlap() -> None:
    provider = OpenAIChatProvider(
        model="gpt-5",
        api_key="real-key",
        default_headers={"Authorization": "Bearer wrong-key", "X-Test": "1"},
    )

    headers = provider._headers()

    assert headers["authorization"] == "Bearer real-key"  # canonical lowercase
    assert headers["x-test"] == "1"


@pytest.mark.asyncio
async def test_created_client_ignores_ambient_socks_proxy(monkeypatch: Any) -> None:
    monkeypatch.setenv("ALL_PROXY", "socks5://127.0.0.1:7897")
    provider = OpenAIChatProvider(model="gpt-5", api_key="sk-test")

    provider._http()
    await provider.aclose()


@pytest.mark.parametrize(
    "reasoning_fields",
    [
        {"reasoning_content": "think"},
        {"reasoning": "think"},
        {"reasoning_content": None, "reasoning": "think"},
        {"reasoning_content": "", "reasoning": "think"},
        {"reasoning_content": "think", "reasoning": "duplicate"},
    ],
)
@pytest.mark.asyncio
async def test_chat_stream_parses_text_reasoning_tool_usage_and_finish(
    reasoning_fields: dict[str, str | None],
) -> None:
    captured: dict[str, Any] = {}
    body = _sse(
        [
            {
                "choices": [
                    {
                        "delta": {
                            "content": "hel",
                            **reasoning_fields,
                        }
                    }
                ]
            },
            {
                "choices": [
                    {
                        "delta": {
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": "c1",
                                    "function": {
                                        "name": "lookup",
                                        "arguments": '{"q":',
                                    },
                                }
                            ]
                        }
                    }
                ]
            },
            {
                "choices": [
                    {
                        "delta": {
                            "content": "lo",
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "function": {"arguments": '"x"}'},
                                }
                            ],
                        },
                        "finish_reason": "tool_calls",
                    }
                ]
            },
            {
                "usage": {
                    "prompt_tokens": 9,
                    "completion_tokens": 4,
                    "prompt_tokens_details": {"cached_tokens": 2},
                },
                "choices": [],
            },
        ]
    )

    def handler(request: httpx.Request) -> httpx.Response:
        captured["json"] = json.loads(request.content)
        return httpx.Response(200, content=body)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = OpenAIChatProvider(model="gpt-5", api_key="sk-test", client=client)

    deltas = await _collect(
        provider.stream(
            [InputEntry(role="user", content="hi")],
            settings=ModelSettings(max_tokens=10),
        )
    )

    assert captured["json"]["messages"] == [{"role": "user", "content": "hi"}]
    assert "".join(delta.text for delta in _deltas(deltas, TextDelta)) == "hello"
    assert "".join(delta.text for delta in _deltas(deltas, ReasoningDelta)) == "think"
    tool_deltas = list(_deltas(deltas, ToolCallDelta))
    assert [delta.arguments for delta in tool_deltas] == ['{"q":', '"x"}']
    assert all(
        delta.call_id == "c1" and delta.name == "lookup" for delta in tool_deltas
    )
    usage = next(_deltas(deltas, UsageDelta)).usage
    assert usage.input_tokens == 9
    assert usage.output_tokens == 4
    assert usage.cache_read_tokens == 2
    entry = next(_deltas(deltas, EntryCompletedDelta)).entry
    assert isinstance(entry, ReasoningEntry)
    assert entry.content == "think"
    assert entry.provider == "openai-chat"
    assert next(_deltas(deltas, FinishDelta)).reason == "tool_calls"


@pytest.mark.asyncio
async def test_chat_stream_reads_reasoning_under_vllm_field_name() -> None:
    # vLLM's chat completions carry thinking in ``reasoning`` and keep the
    # ``reasoning_content`` key beside it as null (OpenRouter also uses
    # ``reasoning``). Shape captured from vLLM v0.28.
    body = _sse(
        [
            {"choices": [{"delta": {"reasoning_content": None, "reasoning": "thi"}}]},
            {"choices": [{"delta": {"reasoning_content": None, "reasoning": "nk"}}]},
            {"choices": [{"delta": {"content": "2"}, "finish_reason": "stop"}]},
        ]
    )
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, content=body))
    )
    provider = OpenAIChatProvider(
        model="qwen", base_url="http://localhost:8000/v1", client=client
    )

    deltas = await _collect(provider.stream([InputEntry(role="user", content="1+1=?")]))

    assert "".join(delta.text for delta in _deltas(deltas, ReasoningDelta)) == "think"
    assert "".join(delta.text for delta in _deltas(deltas, TextDelta)) == "2"
    entry = next(_deltas(deltas, EntryCompletedDelta)).entry
    assert isinstance(entry, ReasoningEntry)
    assert entry.content == "think"


@pytest.mark.asyncio
async def test_chat_http_errors_are_classified() -> None:
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(429, content=b"rate limited")
        )
    )
    provider = OpenAIChatProvider(model="gpt-5", api_key="sk-test", client=client)

    with pytest.raises(ProviderError) as exc_info:
        await _collect(provider.stream([InputEntry(role="user", content="hi")]))

    assert exc_info.value.vendor == "openai"
    assert exc_info.value.retryable is True


@pytest.mark.asyncio
async def test_chat_missing_official_api_key_raises_user_error(
    monkeypatch: Any,
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    provider = OpenAIChatProvider(model="gpt-5", base_url="https://api.openai.com/v1")

    with pytest.raises(UserError, match="requires an API key"):
        await _collect(provider.stream([InputEntry(role="user", content="hi")]))


@pytest.mark.asyncio
async def test_chat_transport_errors_are_classified() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom", request=request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = OpenAIChatProvider(model="gpt-5", api_key="sk-test", client=client)

    with pytest.raises(ProviderError) as exc_info:
        await _collect(provider.stream([InputEntry(role="user", content="hi")]))

    assert exc_info.value.vendor == "openai"
    assert exc_info.value.retryable is True


@pytest.mark.asyncio
async def test_chat_context_overflow_is_classified() -> None:
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                400,
                content=b'{"error":{"code":"context_length_exceeded"}}',
            )
        )
    )
    provider = OpenAIChatProvider(model="gpt-5", api_key="sk-test", client=client)

    with pytest.raises(ContextOverflowError) as exc_info:
        await _collect(provider.stream([InputEntry(role="user", content="hi")]))

    # Nothing to learn: the body states no limit.
    assert exc_info.value.reported_window is None


@pytest.mark.asyncio
async def test_chat_context_overflow_reports_the_stated_window() -> None:
    body = (
        b'{"error":{"code":"context_length_exceeded","message":"This model\'s '
        b"maximum context length is 65536 tokens. However, you requested 190402 "
        b'tokens (182402 in the messages, 8000 in the completion)."}}'
    )
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(400, content=body))
    )
    provider = OpenAIChatProvider(
        model="deepseek-chat", api_key="sk-test", client=client
    )

    with pytest.raises(ContextOverflowError) as exc_info:
        await _collect(provider.stream([InputEntry(role="user", content="hi")]))

    assert exc_info.value.reported_window == 65_536


@pytest.mark.asyncio
async def test_non_overflow_error_leaves_reported_window_unset() -> None:
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(400, content=b'{"error":"invalid api key"}')
        )
    )
    provider = OpenAIChatProvider(model="gpt-5", api_key="sk-test", client=client)

    with pytest.raises(ProviderError) as exc_info:
        await _collect(provider.stream([InputEntry(role="user", content="hi")]))

    assert not isinstance(exc_info.value, ContextOverflowError)
    assert getattr(exc_info.value, "reported_window", None) is None


def test_build_payload_none_valued_option_removes_adapter_default() -> None:
    provider = OpenAIChatProvider(
        model="gpt-5", api_key="sk-test", base_url="https://example.test/v1"
    )

    payload = provider._build_payload(
        [InputEntry(role="user", content="hi")],
        tools=None,
        response_format=None,
        settings=ModelSettings(
            provider_options={"openai-chat": {"stream_options": None}}
        ),
        stream=True,
    )

    # Endpoints that reject stream_options need a way to strip the default.
    assert "stream_options" not in payload


@pytest.mark.asyncio
async def test_chat_stream_handles_null_arguments_and_missing_index() -> None:
    body = _sse(
        [
            {
                "choices": [
                    {
                        "delta": {
                            "tool_calls": [
                                # Gateway style: complete calls, a null index,
                                # a missing index, and a null arguments field.
                                {
                                    "id": "c1",
                                    "index": None,
                                    "function": {"name": "one", "arguments": None},
                                },
                                {
                                    "id": "c2",
                                    "function": {
                                        "name": "two",
                                        "arguments": '{"b":2}',
                                    },
                                },
                            ]
                        }
                    }
                ]
            }
        ]
    )
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, content=body))
    )
    provider = OpenAIChatProvider(model="gpt-5", api_key="sk-test", client=client)

    deltas = await _collect(provider.stream([InputEntry(role="user", content="hi")]))

    tool_deltas = list(_deltas(deltas, ToolCallDelta))
    assert [(d.index, d.call_id, d.name, d.arguments) for d in tool_deltas] == [
        (0, "c1", "one", ""),
        (1, "c2", "two", '{"b":2}'),
    ]


@pytest.mark.asyncio
async def test_chat_stream_assembles_interleaved_parallel_tool_calls() -> None:
    body = _sse(
        [
            {
                "choices": [
                    {
                        "delta": {
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": "c1",
                                    "function": {"name": "one", "arguments": '{"a":'},
                                },
                                {
                                    "index": 1,
                                    "id": "c2",
                                    "function": {"name": "two", "arguments": '{"b":'},
                                },
                            ]
                        }
                    }
                ]
            },
            {
                "choices": [
                    {
                        "delta": {
                            "tool_calls": [
                                {"index": 1, "function": {"arguments": "2}"}},
                                {"index": 0, "function": {"arguments": "1}"}},
                            ]
                        }
                    }
                ]
            },
        ]
    )
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, content=body))
    )
    provider = OpenAIChatProvider(model="gpt-5", api_key="sk-test", client=client)

    deltas = await _collect(provider.stream([InputEntry(role="user", content="hi")]))

    by_index: dict[int, list[str]] = {}
    for delta in _deltas(deltas, ToolCallDelta):
        by_index.setdefault(delta.index, []).append(delta.arguments)
        assert delta.call_id == ("c1" if delta.index == 0 else "c2")
        assert delta.name == ("one" if delta.index == 0 else "two")
    assert "".join(by_index[0]) == '{"a":1}'
    assert "".join(by_index[1]) == '{"b":2}'


@pytest.mark.asyncio
async def test_chat_stream_without_usage_or_finish_reports_defaults() -> None:
    """Compatible endpoints may omit usage and finish_reason entirely."""
    body = _sse([{"choices": [{"delta": {"content": "hi"}}]}])
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, content=body))
    )
    provider = OpenAIChatProvider(model="gpt-5", api_key="sk-test", client=client)

    deltas = await _collect(provider.stream([InputEntry(role="user", content="hi")]))

    usage = next(_deltas(deltas, UsageDelta)).usage
    assert (usage.input_tokens, usage.output_tokens) == (0, 0)
    assert next(_deltas(deltas, FinishDelta)).reason is None


@pytest.mark.parametrize(
    ("error", "retryable", "status"),
    [
        ({"message": "upstream went away", "code": 502}, True, 502),
        ({"message": "no such model", "code": 404}, False, 404),
        ({"message": "The server had an error", "type": "server_error"}, True, None),
        ("upstream went away", True, None),
    ],
)
@pytest.mark.asyncio
async def test_chat_stream_raises_an_error_sent_inside_the_stream(
    error: Any, retryable: bool, status: int | None
) -> None:
    """An ``error`` event on a 200 stream is the failure, with its own words:
    not a truncated stream, and not an empty answer when ``[DONE]`` follows."""
    body = _sse([{"choices": [{"delta": {"content": "par"}}]}, {"error": error}])
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, content=body))
    )
    provider = OpenAIChatProvider(model="gpt-5", api_key="sk-test", client=client)

    with pytest.raises(ProviderError) as exc_info:
        await _collect(provider.stream([InputEntry(role="user", content="hi")]))
    said = error["message"] if isinstance(error, dict) else error
    assert said in str(exc_info.value)
    assert exc_info.value.retryable is retryable
    assert exc_info.value.status_code == status


@pytest.mark.asyncio
async def test_chat_stream_error_naming_the_context_window_is_an_overflow() -> None:
    body = _sse(
        [{"error": {"message": "maximum context length is 8192 tokens", "code": 400}}]
    )
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, content=body))
    )
    provider = OpenAIChatProvider(model="gpt-5", api_key="sk-test", client=client)

    with pytest.raises(ContextOverflowError):
        await _collect(provider.stream([InputEntry(role="user", content="hi")]))


@pytest.mark.asyncio
async def test_chat_stream_truncated_without_finish_or_done_is_retryable() -> None:
    """A stream cut mid-tool-call (no finish_reason, no [DONE]) raises retryably.

    The transport closes cleanly at a frame boundary, so nothing else fires;
    without this guard the half-formed ``write_file`` call would be assembled
    and later 400 the next request when echoed back in history. Retryable so
    the run's RetryPolicy re-streams the turn.
    """
    body = _sse_truncated(
        [
            {
                "choices": [
                    {
                        "delta": {
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": "c1",
                                    "function": {
                                        "name": "write_file",
                                        # cut off mid-arguments, as in the incident
                                        "arguments": '{"path": "report.md"',
                                    },
                                }
                            ]
                        }
                    }
                ]
            }
        ]
    )
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, content=body))
    )
    provider = OpenAIChatProvider(model="gpt-5", api_key="sk-test", client=client)

    with pytest.raises(ProviderError) as exc_info:
        await _collect(provider.stream([InputEntry(role="user", content="hi")]))
    assert exc_info.value.retryable is True
    assert "truncated" in str(exc_info.value)


@pytest.mark.asyncio
async def test_chat_stream_with_done_but_no_finish_is_not_truncated() -> None:
    """[DONE] alone (finish_reason omitted) is a complete stream, not a cut one."""
    body = _sse([{"choices": [{"delta": {"content": "hi"}}]}])
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, content=body))
    )
    provider = OpenAIChatProvider(model="gpt-5", api_key="sk-test", client=client)

    deltas = await _collect(provider.stream([InputEntry(role="user", content="hi")]))
    assert "".join(d.text for d in _deltas(deltas, TextDelta)) == "hi"
    assert next(_deltas(deltas, FinishDelta)).reason is None


def test_tool_call_arguments_pass_through_byte_for_byte() -> None:
    # The serializer trusts the transcript invariant (args are valid JSON,
    # normalized at detection time) and forwards them unchanged.
    msg = Message(
        role="assistant",
        tool_calls=[ToolCall(id="c1", name="lookup", arguments='{"q":"x"}')],
    )

    out = message_to_openai(msg)

    assert out["tool_calls"][0]["function"]["arguments"] == '{"q":"x"}'


def test_supports_json_schema_defaults_to_official_openai_only() -> None:
    assert OpenAIChatProvider(
        model="gpt-5", base_url="https://api.openai.com/v1"
    ).supports_json_schema
    assert not OpenAIChatProvider(
        model="gpt-5", base_url="https://example.test/v1"
    ).supports_json_schema
    assert OpenAIChatProvider(
        model="gpt-5",
        base_url="https://example.test/v1",
        supports_json_schema=True,
    ).supports_json_schema


def test_strict_tool_and_response_format_reach_the_wire_as_built() -> None:
    @tool(strict=True)
    def lookup(order_id: str, verbose: bool = False) -> str:
        """Look up an order."""
        return order_id

    class Answer(BaseModel):
        text: str
        score: float = 0.0

    spec = resolve_structured_output(Answer, True)
    assert spec is not None and spec.use_native
    payload = OpenAIChatProvider(model="gpt-5", api_key="sk-test")._build_payload(
        [InputEntry(role="user", content="hi")],
        tools=[lookup.openai_schema()],
        response_format=response_format_for(spec),
        settings=None,
        stream=True,
    )

    function = payload["tools"][0]["function"]
    assert function["strict"] is True
    assert function["parameters"]["required"] == ["order_id", "verbose"]
    assert function["parameters"]["additionalProperties"] is False
    json_schema = payload["response_format"]["json_schema"]
    assert json_schema["strict"] is True
    assert json_schema["schema"]["required"] == ["text", "score"]
    assert json_schema["schema"]["additionalProperties"] is False
    assert "default" not in json_schema["schema"]["properties"]["score"]


def test_regional_official_host_follows_official_dialect() -> None:
    provider = OpenAIChatProvider(
        model="gpt-5", api_key="sk-test", base_url="https://eu.api.openai.com/v1"
    )

    payload = provider._build_payload(
        [InputEntry(role="user", content="hi")],
        tools=None,
        response_format=None,
        settings=ModelSettings(max_tokens=50),
        stream=True,
    )

    assert payload["max_completion_tokens"] == 50
    assert "max_tokens" not in payload
    assert provider.supports_json_schema
    assert not provider._should_replay_reasoning()


def test_official_dialect_flag_opts_gateway_into_official_dialect() -> None:
    provider = OpenAIChatProvider(
        model="gpt-5",
        base_url="https://gateway.example.test/openai",
        official_dialect=True,
    )

    payload = provider._build_payload(
        [InputEntry(role="user", content="hi")],
        tools=None,
        response_format=None,
        settings=ModelSettings(max_tokens=50),
        stream=True,
    )

    assert payload["max_completion_tokens"] == 50
    assert provider.supports_json_schema
    assert not provider._should_replay_reasoning()
    # Dialect does not imply auth: a keyless gateway must stay usable.
    provider._check_ready()


def test_official_dialect_flag_can_force_compatible_dialect(monkeypatch: Any) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    provider = OpenAIChatProvider(
        model="gpt-5",
        base_url="https://api.openai.com/v1",
        official_dialect=False,
    )

    payload = provider._build_payload(
        [InputEntry(role="user", content="hi")],
        tools=None,
        response_format=None,
        settings=ModelSettings(max_tokens=50),
        stream=True,
    )

    assert payload["max_tokens"] == 50
    assert not provider.supports_json_schema
    # The real host still requires a key regardless of the dialect claim.
    with pytest.raises(UserError, match="requires an API key"):
        provider._check_ready()


def test_reasoning_delta_event_emitted_by_runner() -> None:
    provider = ScriptedProvider([text("done.", reasoning="thinking...")])
    agent = Agent(name="a", model=provider)

    async def go() -> tuple[str, str]:
        handle = Runner.stream(agent, "hi")
        text_d: list[str] = []
        reasoning_d: list[str] = []
        async for ev in handle:
            if isinstance(ev, events.TextDelta):
                text_d.append(ev.delta)
            elif isinstance(ev, events.ReasoningDelta):
                reasoning_d.append(ev.delta)
        return "".join(text_d), "".join(reasoning_d)

    text_out, reasoning_out = asyncio.run(go())
    assert text_out == "done."
    assert reasoning_out == "thinking..."


def test_is_context_overflow_classic_openai_code() -> None:
    body = '{"error":{"code":"context_length_exceeded","message":"..."}}'
    assert _is_context_overflow(400, body)


def test_is_context_overflow_modal_style_input_tokens_400() -> None:
    body = (
        '{"error":{"message":"You passed 131073 input tokens and requested '
        "0 output tokens. However, the model's context length is only "
        "131072 tokens, resulting in a maximum input length of 131072 "
        "tokens. Please reduce the length of the input prompt. "
        '(parameter=input_tokens, value=131073)","type":"BadRequestError",'
        '"param":"input_tokens","code":400}}'
    )
    assert _is_context_overflow(400, body)


def test_is_context_overflow_anthropic_style_413() -> None:
    assert _is_context_overflow(413, "request too large for the model")


def test_is_context_overflow_ignores_other_errors() -> None:
    assert not _is_context_overflow(400, "invalid api key")
    assert not _is_context_overflow(500, "context_length_exceeded")


def test_is_context_overflow_string_too_long_only_with_context() -> None:
    assert _is_context_overflow(400, "string too long; max context exceeded")
    assert not _is_context_overflow(400, "string too long: tool argument")


# --------------------------------------------------- endpoint self-report -


def _models_client(*, seen: list[httpx.Request], **response: Any) -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(**response)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


@pytest.mark.asyncio
async def test_discover_reads_max_model_len_and_asks_only_once() -> None:
    seen: list[httpx.Request] = []
    client = _models_client(
        seen=seen,
        status_code=200,
        json={"data": [{"id": "qwen2.5", "max_model_len": 32_768}]},
    )
    provider = OpenAIChatProvider(
        model="qwen2.5", base_url="http://localhost:8000/v1", client=client
    )

    assert provider.context_window() is None  # table knows nothing
    assert await provider.discover_context_window() == 32_768
    assert provider.context_window() == 32_768  # cached, no I/O
    assert await provider.discover_context_window() == 32_768

    assert len(seen) == 1
    assert str(seen[0].url) == "http://localhost:8000/v1/models"


@pytest.mark.asyncio
async def test_discover_caches_a_miss_and_never_retries() -> None:
    seen: list[httpx.Request] = []
    # A listing with no window anywhere, for a model no table knows.
    client = _models_client(
        seen=seen, status_code=200, json={"data": [{"id": "qwen2.5"}]}
    )
    provider = OpenAIChatProvider(
        model="qwen2.5", base_url="http://gw/v1", client=client
    )

    assert await provider.discover_context_window() is None
    assert await provider.discover_context_window() is None
    assert len(seen) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "response",
    [
        {"status_code": 500},
        {"status_code": 401},
        {"status_code": 200, "content": b"<html>not json</html>"},
    ],
)
async def test_discover_fails_open(response: dict) -> None:
    seen: list[httpx.Request] = []
    provider = OpenAIChatProvider(
        model="m",
        base_url="http://gw/v1",
        client=_models_client(seen=seen, **response),
    )
    assert await provider.discover_context_window() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("status_code", [401, 403, 429, 503])
async def test_discover_asks_again_after_a_passing_failure(
    status_code: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lovia.providers import _windows

    monkeypatch.setattr(_windows, "_RETRY_AFTER", 0.0)
    responses = [
        httpx.Response(status_code),
        httpx.Response(200, json={"data": [{"id": "m", "max_model_len": 32_768}]}),
    ]
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: responses.pop(0))
    )
    provider = OpenAIChatProvider(model="m", base_url="http://gw/v1", client=client)
    assert await provider.discover_context_window() is None
    assert await provider.discover_context_window() == 32_768


@pytest.mark.asyncio
async def test_discover_survives_an_unreachable_endpoint() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("dns boom")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = OpenAIChatProvider(model="m", base_url="http://gw/v1", client=client)
    assert await provider.discover_context_window() is None


@pytest.mark.asyncio
async def test_discover_never_asks_the_official_api() -> None:
    """api.openai.com publishes no window; asking would be a wasted request."""
    seen: list[httpx.Request] = []
    client = _models_client(seen=seen, status_code=200, json={"data": []})
    # Pin the host: an ambient OPENAI_BASE_URL would otherwise decide this test.
    provider = OpenAIChatProvider(
        model="gpt-5.5",
        api_key="sk-test",
        base_url="https://api.openai.com/v1",
        client=client,
    )

    # Unknown until the first overflow names the limit.
    assert await provider.discover_context_window() is None
    assert seen == []  # api.openai.com publishes no window; asking is pure waste


@pytest.mark.asyncio
async def test_overflow_carries_the_window_without_mutating_the_provider() -> None:
    """An enforced limit travels on the error for the context policy to learn
    and persist per session; the provider keeps reporting only what the
    endpoint advertises (here: nothing)."""
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                400,
                content=b"This model's maximum context length is 65536 tokens. "
                b"However, you requested 190402 tokens.",
            )
        )
    )
    provider = OpenAIChatProvider(
        model="deepseek-chat", base_url="https://api.deepseek.com", client=client
    )
    assert provider.context_window() is None

    with pytest.raises(ContextOverflowError) as exc_info:
        await _collect(provider.stream([InputEntry(role="user", content="hi")]))

    assert exc_info.value.reported_window == 65_536
    assert provider.context_window() is None


@pytest.mark.asyncio
async def test_overflow_without_a_stated_window_teaches_nothing() -> None:
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(400, content=b"context_length_exceeded")
        )
    )
    provider = OpenAIChatProvider(model="m", base_url="http://gw/v1", client=client)

    with pytest.raises(ContextOverflowError):
        await _collect(provider.stream([InputEntry(role="user", content="hi")]))

    assert provider.context_window() is None


@pytest.mark.asyncio
async def test_two_providers_for_one_endpoint_probe_it_once() -> None:
    """A string model spec is rebuilt into a fresh provider on every run.
    Without a per-endpoint memo each one would re-probe."""
    seen: list[httpx.Request] = []
    payload = {"data": [{"id": "qwen2.5", "max_model_len": 32_768}]}

    def build() -> OpenAIChatProvider:
        return OpenAIChatProvider(
            model="qwen2.5",
            base_url="http://localhost:8000/v1",
            client=_models_client(seen=seen, status_code=200, json=payload),
        )

    assert await build().discover_context_window() == 32_768
    second = build()
    assert await second.discover_context_window() == 32_768
    assert second.context_window() == 32_768  # knows without asking
    assert len(seen) == 1


@pytest.mark.asyncio
async def test_probe_follows_redirects_and_bounds_its_own_timeout() -> None:
    """It runs before the first model call, so it must not inherit the 60s
    generation timeout, and a gateway that redirects /models must still work."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.host == "gw":
            return httpx.Response(301, headers={"location": "http://gw2/v1/models"})
        return httpx.Response(200, json={"data": [{"id": "m", "max_model_len": 8192}]})

    # A client configured the way the provider configures its own: 60s, for
    # generation. The probe must override that, not inherit it.
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=60.0)
    provider = OpenAIChatProvider(model="m", base_url="http://gw/v1", client=client)

    assert await provider.discover_context_window() == 8192
    assert seen[0].extensions["timeout"] == {
        "connect": 10.0,
        "read": 10.0,
        "write": 10.0,
        "pool": 10.0,
    }


def test_tool_call_arguments_pass_through_verbatim() -> None:
    """OpenAI's wire carries ``arguments`` as an opaque string, so even a
    non-object payload replays byte-identically — the asymmetry that makes
    the Anthropic adapter (which must unpack to an object) wrap instead."""
    messages = entries_to_openai_messages(
        [
            ToolCallEntry(call_id="c1", name="f", arguments="[1,2]"),
            ToolResultEntry(call_id="c1", output="err", is_error=True),
        ]
    )
    assert messages[0]["tool_calls"][0]["function"]["arguments"] == "[1,2]"


def test_headers_merge_is_case_insensitive() -> None:
    provider = OpenAIChatProvider(
        model="m",
        api_key="secret",
        default_headers={"Authorization": "Bearer spoof", "X-Trace": "1"},
    )
    headers = provider._headers()
    assert headers["authorization"] == "Bearer secret"
    assert headers["x-trace"] == "1"
    assert len([k for k in headers if k.lower() == "authorization"]) == 1
