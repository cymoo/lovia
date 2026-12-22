"""Compare June cancellations using the two sample counts from the README."""

from typing import Literal

from lovia import Agent, model_from_env, tool


@tool
def cancellations(plan: Literal["Basic", "Pro"]) -> int:
    """Return the number of subscribers who canceled this plan in June."""
    return {"Basic": 108, "Pro": 36}[plan]


agent = Agent(
    name="analyst",
    model=model_from_env(required=False),  # Allow importing the tool without a model.
    instructions="Look up both plans before calculating shares. Show your calculation.",
    tools=[cancellations],
)
question = "What share of June cancellations came from Basic?"

if __name__ == "__main__":
    print(agent.run_sync(question).output)
