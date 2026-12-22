"""Stream the same answer and surface terminal errors."""

import asyncio

from churn import agent, question

from lovia import events


async def main() -> None:
    run = agent.stream(question)
    async for event in run:
        if isinstance(event, events.TextDelta):
            print(event.delta, end="", flush=True)
        elif isinstance(event, events.OutputDiscarded):
            print("\n[Retrying. Discard the previous partial answer.]")
    await run.result()
    print()


if __name__ == "__main__":
    asyncio.run(main())
