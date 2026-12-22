"""Await the complete answer in an async application."""

import asyncio

from churn import agent, question


async def main() -> None:
    result = await agent.run(question)
    print(result.output)


if __name__ == "__main__":
    asyncio.run(main())
