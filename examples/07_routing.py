"""Route each message to a specialist, in application code.

A small classifier agent with a structured output picks the specialist; the
chosen agent then runs on the same Session, so the conversation carries on
from one message to the next whichever specialist answers it.

Run::

    python examples/07_routing.py
"""

from __future__ import annotations

import asyncio
from typing import Literal

from dotenv import load_dotenv
from pydantic import BaseModel

from lovia import Agent, Runner, model_from_env
from lovia.stores import InMemorySession

load_dotenv()
MODEL = model_from_env()  # LOVIA_MODEL etc.; raises with a hint if unset


class Route(BaseModel):
    specialist: Literal["billing", "support"]


classifier = Agent(
    name="Classifier",
    instructions=(
        "Pick the specialist for the user's message: billing for invoices, "
        "refunds and subscriptions; support for bugs, crashes and errors."
    ),
    model=MODEL,
    output_type=Route,
)

specialists = {
    "billing": Agent(
        name="Billing",
        instructions="You handle invoices, refunds, and subscription questions.",
        model=MODEL,
    ),
    "support": Agent(
        name="Support",
        instructions="You debug product issues; ask for reproduction steps.",
        model=MODEL,
    ),
}


async def main() -> None:
    session = InMemorySession()
    for message in (
        "I was charged twice this month.",
        "Also, the app crashed when I opened the invoice.",
    ):
        route = (await Runner.run(classifier, message)).output
        result = await Runner.run(
            specialists[route.specialist],
            message,
            session=session,
            session_id="customer-1",
        )
        print(f"Q: {message}")
        print(f"[{route.specialist}] {result.output}\n")


if __name__ == "__main__":
    asyncio.run(main())
