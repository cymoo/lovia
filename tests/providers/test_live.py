"""Opt-in live integration tests for configured provider endpoints."""

from __future__ import annotations

import base64
import os
from pathlib import Path
from urllib.parse import urlparse

import pytest
from pydantic import BaseModel

from lovia import (
    Agent,
    Message,
    FilePart,
    ImagePart,
    ModelSettings,
    RunResult,
    Runner,
    TextPart,
    user,
)
from lovia import events
from lovia.tools import tool

from ..live_model import live_model

pytestmark = pytest.mark.live_provider

LiveInput = str | list[Message]

_ONE_PIXEL_PNG = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO"
    "+/p9sAAAAASUVORK5CYII="
)

# A 64×64 solid pure-red PNG: a vision model that actually receives the
# pixels can name the color; one that only sees the textual projection
# cannot — which is exactly what the tool-result image tests discriminate.
_RED_PNG = (
    "iVBORw0KGgoAAAANSUhEUgAAAEAAAABACAIAAAAlC+aJAAAAb0lEQVR4nO3PAQkAAAyE"
    "wO9feoshgnABdLep8QUNyPEFDcjxBQ3I8QUNyPEFDcjxBQ3I8QUNyPEFDcjxBQ3I8QUN"
    "yPEFDcjxBQ3I8QUNyPEFDcjxBQ3I8QUNyPEFDcjxBQ3I8QUNyPEFDcjxBQ3IPanc8OLD"
    "QitxAAAAAElFTkSuQmCC"
)


class TinyAnswer(BaseModel):
    answer: str


def _load_env_file() -> None:
    env_path = Path(__file__).resolve().parents[2] / ".env"
    if not env_path.exists():
        return
    for line in env_path.read_text().splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip("'\""))


def _require_live() -> None:
    # Gate before loading: a normal run must not pull real .env keys into
    # os.environ (and the opt-in itself must come from the shell, not .env).
    if os.getenv("LOVIA_LIVE_TESTS") != "1":
        pytest.skip("opt-in: set LOVIA_LIVE_TESTS=1 to run live provider tests")
    _load_env_file()


def _openai_chat_model() -> str:
    _require_live()
    if not os.getenv("OPENAI_API_KEY"):
        pytest.skip("OPENAI_API_KEY is not configured")
    return live_model("openai", "gpt-5.5")


def _anthropic_model() -> str:
    _require_live()
    if not os.getenv("ANTHROPIC_API_KEY"):
        pytest.skip("ANTHROPIC_API_KEY is not configured")
    return live_model("anthropic", "claude-haiku-4-5")


def _env_host(name: str, default: str) -> str | None:
    return urlparse(os.getenv(name) or default).hostname


def _require_openai_content_parts() -> None:
    if os.getenv("LOVIA_LIVE_OPENAI_CONTENT_TESTS") == "1":
        return
    if _env_host("OPENAI_BASE_URL", "https://api.openai.com") != "api.openai.com":
        pytest.skip(
            "OpenAI content-part live tests require the official endpoint or "
            "LOVIA_LIVE_OPENAI_CONTENT_TESTS=1"
        )


def _require_anthropic_content_blocks() -> None:
    if os.getenv("LOVIA_LIVE_ANTHROPIC_CONTENT_TESTS") == "1":
        return
    if _env_host("ANTHROPIC_BASE_URL", "https://api.anthropic.com") != (
        "api.anthropic.com"
    ):
        pytest.skip(
            "Anthropic content-block live tests require the official endpoint or "
            "LOVIA_LIVE_ANTHROPIC_CONTENT_TESTS=1"
        )


@tool
def live_add(a: int, b: int) -> int:
    """Add two integers."""

    return a + b


@tool
def snap_red() -> list:
    """Take a screenshot and return it as an image."""

    return [
        TextPart("screenshot.png"),
        ImagePart(data=_RED_PNG, mime_type="image/png"),
    ]


def _vision_openai_provider():
    """An OpenAI-flavor provider for the configured vision endpoint (qwen &c)."""
    _require_live()
    model = os.getenv("LOVIA_VISION_MODEL")
    if not model or not os.getenv("LOVIA_VISION_API_KEY"):
        pytest.skip("LOVIA_VISION_* is not configured")
    from lovia.providers import OpenAIChatProvider

    return OpenAIChatProvider(
        model=model,
        api_key=os.getenv("LOVIA_VISION_API_KEY"),
        base_url=os.getenv("LOVIA_VISION_BASE_URL"),
        supports_vision=True,
    )


async def _collect_stream(
    agent: Agent, input_data: LiveInput
) -> tuple[RunResult, str, list[events.Event]]:
    handle = Runner.stream(agent, input_data)
    chunks: list[str] = []
    seen: list[events.Event] = []
    async for event in handle:
        seen.append(event)
        if isinstance(event, events.TextDelta):
            chunks.append(event.delta)
    return await handle.result(), "".join(chunks), seen


def _event_types(seen: list[events.Event]) -> set[type[events.Event]]:
    return {type(event) for event in seen}


def _assert_text_result(result: RunResult) -> str:
    assert isinstance(result.output, str)
    text = result.output.strip()
    assert text
    assert result.usage.output_tokens > 0
    return text


def _image_input(prompt: str) -> list[Message]:
    return [
        user(
            [
                TextPart(prompt),
                ImagePart(data=_ONE_PIXEL_PNG, mime_type="image/png", detail="low"),
            ]
        )
    ]


def _file_input(prompt: str, file: FilePart) -> list[Message]:
    return [user([TextPart(prompt), file])]


def _minimal_pdf_bytes(marker: str) -> bytes:
    escaped = marker.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    page_text = f"BT /F1 12 Tf 36 120 Td ({escaped}) Tj ET".encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] "
        b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        b"<< /Length "
        + str(len(page_text)).encode("ascii")
        + b" >>\nstream\n"
        + page_text
        + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    pdf = b"%PDF-1.4\n"
    offsets: list[int] = []
    for index, obj in enumerate(objects, start=1):
        offsets.append(len(pdf))
        pdf += f"{index} 0 obj\n".encode("ascii") + obj + b"\nendobj\n"
    xref_offset = len(pdf)
    pdf += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("ascii")
    for offset in offsets:
        pdf += f"{offset:010d} 00000 n \n".encode("ascii")
    pdf += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref_offset}\n%%EOF\n"
    ).encode("ascii")
    return pdf


@pytest.mark.asyncio
async def test_openai_chat_live_round_trip() -> None:
    model_name = _openai_chat_model()
    agent = Agent(
        name="probe",
        model=f"openai:{model_name}",
        instructions="Answer in one short sentence.",
    )
    result = await Runner.run(agent, "Say hi.")

    _assert_text_result(result)


@pytest.mark.asyncio
async def test_openai_chat_live_streaming_contract() -> None:
    model_name = _openai_chat_model()
    agent = Agent(
        name="probe",
        model=f"openai:{model_name}",
        instructions="Answer with exactly the word pong.",
    )

    result, streamed_text, seen = await _collect_stream(agent, "ping")

    assert streamed_text.strip()
    assert streamed_text.strip() in _assert_text_result(result)
    assert events.TextDelta in _event_types(seen)
    assert events.ModelCallCompleted in _event_types(seen)
    assert events.RunCompleted in _event_types(seen)


@pytest.mark.asyncio
async def test_openai_chat_live_structured_output() -> None:
    model_name = _openai_chat_model()
    agent = Agent(
        name="probe",
        model=f"openai:{model_name}",
        instructions="Return the requested structured answer.",
        output_type=TinyAnswer,
    )

    result = await Runner.run(agent, "Set answer to ok.")

    assert isinstance(result.output, TinyAnswer)
    assert result.output.answer


@pytest.mark.asyncio
async def test_openai_chat_live_provider_options() -> None:
    model_name = _openai_chat_model()
    agent = Agent(
        name="probe",
        model=f"openai:{model_name}",
        instructions="Answer with exactly the word ok.",
        settings=ModelSettings(provider_options={"openai": {"n": 1}}),
    )

    result = await Runner.run(agent, "Reply ok.")

    assert "ok" in _assert_text_result(result).lower()


@pytest.mark.asyncio
async def test_openai_chat_live_tool_call() -> None:
    model_name = _openai_chat_model()
    agent = Agent(
        name="probe",
        model=f"openai:{model_name}",
        instructions=(
            "When arithmetic is requested, call live_add exactly once and then "
            "answer with only the numeric result."
        ),
        tools=[live_add],
        settings=ModelSettings(parallel_tool_calls=False),
    )

    result, _, seen = await _collect_stream(
        agent, "Use the tool to add a=2 and b=3, then answer."
    )

    assert "5" in str(result.output)
    completions = [
        event for event in seen if isinstance(event, events.ToolCallCompleted)
    ]
    assert any(
        event.call.name == "live_add"
        and str(event.result) == "5"
        and not event.is_error
        for event in completions
    )


@pytest.mark.asyncio
async def test_openai_chat_live_image_input() -> None:
    model_name = _openai_chat_model()
    _require_openai_content_parts()
    agent = Agent(
        name="probe",
        model=f"openai:{model_name}",
        instructions="Answer in one short sentence.",
    )

    result = await Runner.run(
        agent,
        _image_input("Inspect the attached PNG and reply with exactly ok."),
    )

    assert "ok" in _assert_text_result(result).lower()


@pytest.mark.asyncio
async def test_openai_chat_live_inline_file_input() -> None:
    model_name = _openai_chat_model()
    _require_openai_content_parts()
    marker = "LOVIA_OPENAI_FILE_OK"
    agent = Agent(
        name="probe",
        model=f"openai:{model_name}",
        instructions="Read attached files before answering.",
    )

    result = await Runner.run(
        agent,
        _file_input(
            "Answer with only the exact marker token in the attached text file.",
            FilePart.from_bytes(
                f"marker: {marker}\n".encode(),
                mime_type="text/plain",
                filename="marker.txt",
            ),
        ),
    )

    assert marker in _assert_text_result(result)


@pytest.mark.asyncio
async def test_anthropic_live_round_trip() -> None:
    model_name = _anthropic_model()
    agent = Agent(
        name="probe",
        model=f"anthropic:{model_name}",
        instructions="Answer in one short sentence.",
    )

    result = await Runner.run(agent, "Say hi.")

    _assert_text_result(result)


@pytest.mark.asyncio
async def test_anthropic_live_streaming_contract() -> None:
    model_name = _anthropic_model()
    agent = Agent(
        name="probe",
        model=f"anthropic:{model_name}",
        instructions="Answer with exactly the word pong.",
    )

    result, streamed_text, seen = await _collect_stream(agent, "ping")

    assert streamed_text.strip()
    assert streamed_text.strip() in _assert_text_result(result)
    assert events.TextDelta in _event_types(seen)
    assert events.ModelCallCompleted in _event_types(seen)
    assert events.RunCompleted in _event_types(seen)


@pytest.mark.asyncio
async def test_anthropic_live_structured_output() -> None:
    model_name = _anthropic_model()
    agent = Agent(
        name="probe",
        model=f"anthropic:{model_name}",
        instructions="Return the requested structured answer.",
        output_type=TinyAnswer,
    )

    result = await Runner.run(agent, "Set answer to ok.")

    assert isinstance(result.output, TinyAnswer)
    assert result.output.answer


@pytest.mark.asyncio
async def test_anthropic_live_model_settings() -> None:
    model_name = _anthropic_model()
    agent = Agent(
        name="probe",
        model=f"anthropic:{model_name}",
        instructions="Answer with exactly the word ok.",
        settings=ModelSettings(max_tokens=64, temperature=0),
    )

    result = await Runner.run(agent, "Reply ok.")

    assert "ok" in _assert_text_result(result).lower()


@pytest.mark.asyncio
async def test_anthropic_live_tool_call() -> None:
    model_name = _anthropic_model()
    agent = Agent(
        name="probe",
        model=f"anthropic:{model_name}",
        instructions=(
            "When arithmetic is requested, call live_add exactly once and then "
            "answer with only the numeric result."
        ),
        tools=[live_add],
        settings=ModelSettings(max_tokens=128, parallel_tool_calls=False),
    )

    result, _, seen = await _collect_stream(
        agent, "Use the tool to add a=2 and b=3, then answer."
    )

    assert "5" in str(result.output)
    completions = [
        event for event in seen if isinstance(event, events.ToolCallCompleted)
    ]
    assert any(
        event.call.name == "live_add"
        and str(event.result) == "5"
        and not event.is_error
        for event in completions
    )


@pytest.mark.asyncio
async def test_anthropic_live_image_input() -> None:
    model_name = _anthropic_model()
    _require_anthropic_content_blocks()
    agent = Agent(
        name="probe",
        model=f"anthropic:{model_name}",
        instructions="Answer in one short sentence.",
    )

    result = await Runner.run(
        agent,
        _image_input("Inspect the attached PNG and reply with exactly ok."),
    )

    assert "ok" in _assert_text_result(result).lower()


@pytest.mark.asyncio
async def test_anthropic_live_text_file_input() -> None:
    model_name = _anthropic_model()
    _require_anthropic_content_blocks()
    marker = "LOVIA_ANTHROPIC_TEXT_FILE_OK"
    agent = Agent(
        name="probe",
        model=f"anthropic:{model_name}",
        instructions="Read attached files before answering.",
    )

    result = await Runner.run(
        agent,
        _file_input(
            "Answer with only the exact marker token in the attached text file.",
            FilePart.from_bytes(
                f"marker: {marker}\n".encode(),
                mime_type="text/plain",
                filename="marker.txt",
            ),
        ),
    )

    assert marker in _assert_text_result(result)


@pytest.mark.asyncio
async def test_anthropic_live_pdf_file_input() -> None:
    model_name = _anthropic_model()
    _require_anthropic_content_blocks()
    marker = "LOVIA_ANTHROPIC_PDF_OK"
    agent = Agent(
        name="probe",
        model=f"anthropic:{model_name}",
        instructions="Read attached files before answering.",
    )

    result = await Runner.run(
        agent,
        _file_input(
            "Answer with only the exact marker token in the attached PDF.",
            FilePart.from_bytes(
                _minimal_pdf_bytes(marker),
                mime_type="application/pdf",
                filename="marker.pdf",
            ),
        ),
    )

    assert marker in _assert_text_result(result)


@pytest.mark.asyncio
async def test_openai_chat_live_tool_result_image_reaches_vision_model() -> None:
    """End-to-end proof of the synthetic-user-message degrade: the tool role
    is text-only on this API, so the model can only name the color if the
    image actually arrived via the appended user message."""
    provider = _vision_openai_provider()
    agent = Agent(
        name="probe",
        model=provider,
        instructions=(
            "Call snap_red exactly once, look at the image it returns, and "
            "answer with only the dominant color name in English."
        ),
        tools=[snap_red],
        settings=ModelSettings(parallel_tool_calls=False),
    )
    try:
        result = await Runner.run(agent, "What color is the screenshot? Use the tool.")
    finally:
        await provider.aclose()

    assert "red" in _assert_text_result(result).lower()


@pytest.mark.asyncio
async def test_openai_chat_live_tool_result_image_degrades_on_text_endpoint() -> None:
    """A text-only endpoint (DeepSeek et al.) receives the textual projection
    and no synthetic image message — the run must complete and the model must
    have seen the projection's file name."""
    from lovia.providers import OpenAIChatProvider
    from lovia.providers.base import supports_vision

    model_name = _openai_chat_model()
    provider = OpenAIChatProvider(model=model_name)
    if supports_vision(provider):
        await provider.aclose()
        pytest.skip("endpoint is vision-capable; the degrade path is not hit")
    agent = Agent(
        name="probe",
        model=provider,
        instructions=(
            "Call snap_red exactly once. Its result is an image you cannot "
            "see; answer with only the file name mentioned in the result."
        ),
        tools=[snap_red],
        settings=ModelSettings(max_tokens=128, parallel_tool_calls=False),
    )
    try:
        result = await Runner.run(agent, "Take the screenshot, then answer.")
    finally:
        await provider.aclose()

    assert "screenshot.png" in _assert_text_result(result)


@pytest.mark.asyncio
async def test_anthropic_live_tool_result_image_degrades_on_text_endpoint() -> None:
    """A text-only Anthropic-flavor endpoint (DeepSeek /anthropic) receives
    the textual projection instead of image blocks — the run must complete
    and the model must have seen the projection's file name."""
    from lovia.providers import AnthropicProvider
    from lovia.providers.base import supports_vision

    model_name = _anthropic_model()
    provider = AnthropicProvider(model=model_name)
    if supports_vision(provider):
        await provider.aclose()
        pytest.skip("endpoint is vision-capable; the degrade path is not hit")
    agent = Agent(
        name="probe",
        model=provider,
        instructions=(
            "Call snap_red exactly once. Its result is an image you cannot "
            "see; answer with only the file name mentioned in the result."
        ),
        tools=[snap_red],
        settings=ModelSettings(max_tokens=128, parallel_tool_calls=False),
    )
    try:
        result = await Runner.run(agent, "Take the screenshot, then answer.")
    finally:
        await provider.aclose()

    assert "screenshot.png" in _assert_text_result(result)


@pytest.mark.asyncio
async def test_anthropic_live_tool_result_image_native_blocks() -> None:
    model_name = _anthropic_model()
    _require_anthropic_content_blocks()
    agent = Agent(
        name="probe",
        model=f"anthropic:{model_name}",
        instructions=(
            "Call snap_red exactly once, look at the image it returns, and "
            "answer with only the dominant color name in English."
        ),
        tools=[snap_red],
        settings=ModelSettings(max_tokens=128, parallel_tool_calls=False),
    )

    result = await Runner.run(agent, "What color is the screenshot? Use the tool.")

    assert "red" in _assert_text_result(result).lower()


@pytest.mark.asyncio
async def test_live_view_image_workspace_tool_end_to_end(tmp_path) -> None:
    """The full loop: the built-in view_image reads a workspace file, its
    image part rides the wire, and the vision model names what it saw."""
    from lovia.workspace import Workspace

    provider = _vision_openai_provider()
    (tmp_path / "shot.png").write_bytes(base64.b64decode(_RED_PNG))
    agent = Agent(
        name="probe",
        model=provider,
        instructions=(
            "Use view_image on 'shot.png', look at it, and answer with only "
            "the dominant color name in English."
        ),
        plugins=[Workspace.local(str(tmp_path), mode="readonly")],
        settings=ModelSettings(parallel_tool_calls=False),
    )
    try:
        result = await Runner.run(agent, "What color is shot.png?")
    finally:
        await provider.aclose()

    assert "red" in _assert_text_result(result).lower()


async def test_anthropic_live_usage_normalization_across_cache_states() -> None:
    """Lock the ``input_tokens`` convention end-to-end: the adapter reports
    the FULL prompt regardless of cache state. Anthropic-dialect endpoints
    report ``input_tokens`` *excluding* cache reads (verified live against
    DeepSeek's /anthropic: cold 813 = warm 45 + cache_read 768); the adapter
    adds the cache counts back. If an endpoint ever switches to inclusive
    accounting, the warm number here doubles and this test catches it."""
    from lovia.providers import AnthropicProvider
    from lovia.transcript import InputEntry, UsageDelta

    model = _anthropic_model()
    provider = AnthropicProvider(model=model)
    entries = [
        InputEntry(
            role="system",
            content="You are terse. " + ("Background context sentence. " * 200),
        ),
        InputEntry(role="user", content="Say OK."),
    ]
    settings = ModelSettings(max_tokens=8, temperature=0)

    async def normalized_input_tokens() -> tuple[int, int]:
        usage = None
        async for delta in provider.stream(entries, settings=settings):
            if isinstance(delta, UsageDelta):
                usage = delta.usage
        assert usage is not None
        return usage.input_tokens, usage.cache_read_tokens

    try:
        cold, _ = await normalized_input_tokens()
        warm, warm_cache_read = await normalized_input_tokens()
    finally:
        await provider.aclose()

    # Same prompt → same normalized total, cache state notwithstanding. The
    # tolerance absorbs provider-side prompt framing jitter, not accounting
    # drift: an inclusive-reporting endpoint would inflate warm by the whole
    # cached slice (~90% of the prompt here).
    assert abs(warm - cold) <= max(8, cold // 20), (cold, warm)
    if warm_cache_read == 0:
        pytest.skip("endpoint reported no cache hit on the immediate re-send")
