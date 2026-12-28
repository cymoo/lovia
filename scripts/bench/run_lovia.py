"""Run one benchmark task with lovia, inside the task's container.

Started by ``harbor_agent.py``. Usage is written after every model call, so a
run killed at its time limit still reports what it spent.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

from lovia import Agent, Compaction, Runner, events
from lovia.plugins import Todo
from lovia.workspace import Workspace

LOGS = Path(os.environ.get("LOVIA_BENCH_LOGS", "/logs/agent"))
INSTRUCTIONS = (
    "Complete the user's task in this environment. Nobody can answer "
    "questions: decide yourself, and check the result before you finish."
)


def build_agent(model: str) -> Agent[Any]:
    return Agent(
        name="bench",
        instructions=INSTRUCTIONS,
        model=model,
        context_policy=Compaction(
            context_window=int(os.environ.get("LOVIA_BENCH_WINDOW", "1000000"))
        ),
        plugins=[
            # The container is the sandbox, and nobody is there to approve:
            # what the baseline would ask about would only be refused.
            Workspace.local(".", mode="trusted", baseline=()),
            *([] if os.environ.get("LOVIA_BENCH_NO_TODO") else [Todo()]),
        ],
    )


async def main(model: str, task: str) -> None:
    usage: dict[str, Any] = {
        "status": "running",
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
        build_agent(model),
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
