"""Run one benchmark task with lovia, inside the task's container.

Started by ``harbor_agent.py``. Usage is written after every model call, so a
run killed at its time limit still reports what it spent.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

import certifi
from lovia import Agent, Compaction, Runner, events
from lovia.plugins import Todo
from lovia.workspace import Workspace

LOGS = Path(os.environ.get("LOVIA_BENCH_LOGS", "/logs/agent"))
# Many task images have no system certificates, which lovia would look for since
# the ``web`` extra brings ``truststore``: use the bundle's own.
os.environ.setdefault("LOVIA_HTTP_CA_BUNDLE", certifi.where())
WINDOW = int(os.environ.get("LOVIA_BENCH_WINDOW", "1000000"))
WEB = bool(os.environ.get("LOVIA_BENCH_WEB"))
INSTRUCTIONS = os.environ.get("LOVIA_BENCH_INSTRUCTIONS", "").replace(
    "{cwd}", os.getcwd()
)
if not INSTRUCTIONS and not WEB:  # lovia web has its own
    INSTRUCTIONS = (
        "Complete the user's task in this environment. Nobody can answer "
        "questions: decide yourself, and check the result before you finish."
    )
# The container is the sandbox, and nobody is there to approve: what the
# baseline would ask about would only be refused.
WORKSPACE = Workspace.local(".", mode="trusted", baseline=())


def build_agent(model: str) -> Agent[Any]:
    return Agent(
        name="bench",
        instructions=INSTRUCTIONS,
        model=model,
        context_policy=Compaction(context_window=WINDOW),
        plugins=[
            WORKSPACE,
            *([] if os.environ.get("LOVIA_BENCH_NO_TODO") else [Todo()]),
        ],
    )


def build_web_agent(model: str) -> Agent[Any]:
    """``lovia web``'s own assistant with its defaults, except what a benchmark
    rules out: the workspace asks nobody, web search (it could look the task
    up) is off, and there is no ``ask_human``. Needs the ``web`` extra."""
    from lovia.providers import provider_from_string
    from lovia.web.builder import Deployment, build_agent as build
    from lovia.web.config.schema import AssistantConfig, WebConfig
    from lovia.web.store import ChatStore

    home = Path(tempfile.mkdtemp(prefix="lovia-home-"))
    agent = build(
        Deployment(workspace=".", home=home),
        ChatStore.sqlite(str(home / "lovia.db")),
        provider_from_string(model),
        config=WebConfig(
            assistant=AssistantConfig(
                mode="trusted", search=False, instructions=INSTRUCTIONS
            )
        ),
    )
    return agent.clone(
        plugins=[WORKSPACE, *agent.plugins[1:]],
        context_policy=Compaction(context_window=WINDOW),
    )


async def main(model: str, task: str) -> None:
    usage: dict[str, Any] = {
        "status": "running",
        "agent": "web" if WEB else "bench",
        "instructions": INSTRUCTIONS or None,
        "calls": 0,
        "input_tokens": 0,
        "cache_read_tokens": 0,
        "output_tokens": 0,
        "tool_calls": 0,
        "tool_errors": 0,
    }

    def save(**changes: Any) -> None:
        usage.update(changes)
        # Replaced whole: a kill mid-write must not leave half a file.
        partial = LOGS / "usage.json.partial"
        partial.write_text(json.dumps(usage))
        partial.replace(LOGS / "usage.json")

    save()
    handle = Runner.stream(
        build_web_agent(model) if WEB else build_agent(model),
        task,
        # The task's own time limit is the only one, as for the control.
        max_turns=sys.maxsize,
    )
    try:
        with (LOGS / "events.jsonl").open("w") as log:
            async for ev in handle:
                if isinstance(ev, events.ModelCallCompleted):
                    save(
                        calls=usage["calls"] + 1,
                        input_tokens=usage["input_tokens"] + ev.usage.input_tokens,
                        cache_read_tokens=usage["cache_read_tokens"]
                        + ev.usage.cache_read_tokens,
                        output_tokens=usage["output_tokens"] + ev.usage.output_tokens,
                    )
                elif isinstance(ev, events.ToolCallCompleted):
                    save(
                        tool_calls=usage["tool_calls"] + 1,
                        tool_errors=usage["tool_errors"] + int(ev.is_error),
                    )
                else:
                    continue
                line = {"type": type(ev).__name__, "event": repr(ev)}
                log.write(json.dumps(line, ensure_ascii=False) + "\n")
                log.flush()
        result = await handle.result()
        save(status="completed")
        print(result.output)
    except Exception as exc:
        save(status=f"{type(exc).__name__}: {exc}")
        raise


if __name__ == "__main__":
    asyncio.run(main(os.environ["LOVIA_MODEL"], sys.argv[1]))
