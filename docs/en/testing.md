# Testing

`ScriptedProvider` replays prepared model turns so real Tools and the real
RunLoop can be tested offline.

```python
from lovia import Agent, tool
from lovia.testing import ScriptedProvider, call, text


@tool
def add(a: int, b: int) -> int:
    """Add two numbers."""
    return a + b


def make_agent() -> Agent:
    return Agent(
        name="calc",
        model=ScriptedProvider([
            call("add", {"a": 2, "b": 3}, call_id="c1"),   # turn 1: request the tool
            text("The answer is 5."),                       # turn 2: final answer
        ]),
        tools=[add],
    )


async def test_calc_uses_the_tool():
    result = await make_agent().run("What is 2 + 3?")
    assert result.output == "The answer is 5."
    assert result.turns == 2
```

The script is the model's side of the conversation: each entry answers one
model call, in order. Real tools run for real — only the LLM is scripted —
so this exercises the *actual loop*: schema validation, parallel execution,
approval gates, structured-output parsing, session persistence.

## Building scripts

| Helper | Produces |
| --- | --- |
| `text("Done.")` | a plain-text turn (streams character by character) |
| `text("Done.", reasoning="hmm...")` | text preceded by reasoning deltas — for testing `ReasoningDelta` consumers |
| `call("search", {"q": "tides"})` | a turn requesting one tool call (`call_id` defaults to `call_<name>`) |
| `batch(("a", {...}), ("b", {...}))` | a turn requesting several calls at once — for testing [parallel execution](tools.md#parallel-execution-and-barriers) |
| an exception, e.g. `ProviderError("Overloaded", retryable=True)` | a call that fails with it — for testing [retries](retries.md), an overflow (`ContextOverflowError`), or what your app does when the model is down |

A script that runs dry raises
`AssertionError("ScriptedProvider ran out of canned responses")` — a wrong
turn count fails loudly instead of hanging. `provider.extend([...])` adds
turns to its end: what a test that is already running (a server, a long
chat) answers next.

## Asserting on what the agent saw

The provider records every prompt it received:

```python
provider = ScriptedProvider([text("ok")])
agent = Agent(name="bot", model=provider, instructions="Be terse.")
await agent.run("hello")

first_prompt = provider.calls[0]              # list[Message] for turn 1
assert first_prompt[0].role == "system"
assert "Be terse." in first_prompt[0].content
```

`provider.calls[i]` is the chat-format view of turn *i*'s input — the
sharpest tool for testing [dynamic instructions](agents.md#write-instructions),
[view injectors](plugins.md#view-injectors-the-per-turn-seam), and
[compaction](context.md) behavior ("did the cleared result really leave
the view?"). `provider.entries[i]` is the same input unflattened: the
`TranscriptEntry` list of [the view](concepts.md#transcript-vs-view) a
provider receives, each input's `origin`, content parts and tool results as
they are.

## What to test, and with what

- **Tool business logic** — keep the implementation as a separate callable
  and test it with pytest; use `ScriptedProvider` for Tool schema and wiring.
- **Loop behavior** (routing, tool choice, repair, guardrails) —
  `ScriptedProvider`, as above.
  [Agent-as-tool](multi-agent.md) sub-runs consume from their *own*
  agent's provider, so give each agent its own script.
- **Event consumers / UIs** — script a run and iterate
  `Runner.stream(...)`; deltas stream character-by-character so consumers
  see realistic fragmentation.
- **A `lovia web` extension** — `lovia.web.testing.serve_extension()` runs
  it from its project on a real server with your script; see
  [Testing one](web-writing-extensions.md#testing-one).
- **Behavioral quality** ("does it *answer well*?") — canned replies cannot
  show it. Sample the real model several times and score each `RunResult`
  with plain assertions, or with another Agent as the judge.
- **Live smoke tests** — mark them, skip by default, run on demand (this
  repo uses `pytest -m live_provider` gated behind `LOVIA_LIVE_TESTS=1`).

## Testing a web app

A [`lovia web`](web-server.md) app is tested the same way: a
`ScriptedProvider` plays the model, and FastAPI's `TestClient` drives the
HTTP API. Here, a tool that shows a table and keeps the full rows with the
chat ([`put_ui_data`](web-extensions.md#bulk-data)):

```python
import json

from fastapi.testclient import TestClient

from lovia import Agent, Runner, tool
from lovia.testing import ScriptedProvider, call, text
from lovia.transcript import ToolResultEntry
from lovia.web import ChatStore, create_app, keep_ui_data, put_ui_data, ui_result

ROWS = [["A-1", 40], ["B-2", 25], ["C-3", 10]]


@tool
async def top_products(n: int = 3) -> str:
    """Best sellers, shown to the user as a table."""
    ref = await put_ui_data({"columns": ["sku", "units"], "rows": ROWS})
    preview = {"columns": ["sku", "units"], "rows": ROWS[:n], "row_count": len(ROWS)}
    return ui_result("table", preview, data=ref)


def client_for(*turns) -> TestClient:
    """A client of an app whose model plays ``turns``: one app, one client."""
    agent = Agent(
        name="shop", model=ScriptedProvider(list(turns)), tools=[top_products]
    )
    return TestClient(create_app(agent, store=ChatStore.in_memory(), titles=False))
```

`POST /api/chat` runs one turn and answers when it is done:

```python
def test_a_turn_answers():
    with client_for(call("top_products", {"n": 1}), text("A-1 sells best.")) as client:
        r = client.post("/api/chat", json={"message": "Best sellers?"})
        assert r.status_code == 200, r.text
        assert r.json()["output"] == "A-1 sells best."
```

`POST /api/chat/stream` is what the page uses. `TestClient` returns the
whole stream once the run ends, so read it as a list of
[frames](http-api.md#chat-sse-streams):

```python
def sse(body: str) -> list[tuple[str, dict]]:
    """``[(event, data)]`` of a whole ``text/event-stream`` body."""
    frames = []
    for block in body.replace("\r\n", "\n").split("\n\n"):
        fields = dict(
            line.split(": ", 1) for line in block.splitlines() if ": " in line
        )
        if "event" in fields:
            frames.append((fields["event"], json.loads(fields.get("data", "null"))))
    return frames


def test_the_stream_carries_the_table():
    with client_for(call("top_products", {"n": 1}), text("Here.")) as client:
        r = client.post("/api/chat/stream", json={"message": "Best sellers?"})
        frames = sse(r.text)
        assert frames[-1][0] == "run_completed"
        sid = frames[0][1]["session_id"]
        [result] = [data for event, data in frames if event == "tool_call_completed"]
        envelope = json.loads(result["output"])["lovia_ui"]
        assert envelope["props"]["row_count"] == 3  # what the model read
        stored = client.get(f"/api/sessions/{sid}/ui-data/{envelope['data']}")
        assert stored.json()["rows"] == ROWS  # what the page draws
```

To test the tool without HTTP, run the agent under `keep_ui_data(store,
session_id)`. Outside a `lovia web` run `put_ui_data` keeps nothing and
returns `None`; inside the block it keeps the data with that chat, as the
server does:

```python
async def test_the_tool_keeps_every_row():
    store = ChatStore.in_memory()
    await store.upsert("chat-1")
    agent = Agent(
        name="shop",
        model=ScriptedProvider([call("top_products", {"n": 1}), text("Done.")]),
        tools=[top_products],
    )
    with keep_ui_data(store, "chat-1"):
        result = await Runner.run(agent, "Best sellers?")
    [entry] = [e for e in result.entries if isinstance(e, ToolResultEntry)]
    ref = json.loads(entry.output)["lovia_ui"]["data"]
    assert json.loads(await store.get_ui_data("chat-1", ref))["rows"] == ROWS
```

These examples run as this repo's `tests/web/test_testing_doc.py`.

- **Pass `titles=False`.** A new chat's title is one more model call, and
  it would take a turn from your script.
- **Open the client with `with`.** That runs the app's lifespan, which starts
  the scheduler and stops live runs at the end, and keeps one event loop for
  every request. Without `with`, each request runs on an event loop of its
  own, and work that outlives the request, such as a background subagent
  task, ends with it.
- **One app, one client.** The app's state belongs to the event loop of the
  first client that opened it. A second client open at the same time runs on
  another loop, and the app's background tasks fail with "bound to a
  different event loop". An app whose client has closed is shut down: it
  answers 503 `shutting_down`. Build a fresh app per test.
- **Testing schedules?** Pass `scheduler_poll=0.05`. The scheduler checks for
  due schedules once a second by default.
- **The default host works.** `TestClient` sends `Host: testserver`, and an
  app from `create_app` answers it: the loopback-Host check starts only when
  `serve()` runs the app. Without a token, `default_app`'s settings writes
  check the Host themselves: use `TestClient(app, base_url="http://localhost")`
  there.

## Sharp edges

- **A `ScriptedProvider` is single-use.** It pops a shared queue — neither
  repeat- nor concurrency-safe. Build a fresh provider (and agent) per run.
- **`supports_json_schema` is `False`**, so
  [structured output](structured-output.md) takes the prompt path: your
  scripted final turn must be the JSON document itself
  (`text('{"title": "..."}')`), and the schema instructions land in
  `provider.calls[0][0]` where you can assert on them.
- **Async tests need an async runner** — the repo uses `pytest-asyncio`;
  `Runner.run_sync` works in plain tests when no loop is running.

## See also

- [Providers](providers.md#custom-providers) — `ScriptedProvider` doubles
  as the reference `Provider` implementation
- Example: [`10_custom_provider.py`](../../examples/10_custom_provider.py)
  (offline), plus this repo's `tests/` directory
