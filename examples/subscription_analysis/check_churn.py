"""Optional offline check of the tool results sent back to the model."""

from churn import agent, question

from lovia.testing import ScriptedProvider, call, text


def main() -> None:
    provider = ScriptedProvider(
        [
            call("cancellations", {"plan": "Basic"}, call_id="basic"),
            call("cancellations", {"plan": "Pro"}, call_id="pro"),
            text("Basic accounted for 75% of June cancellations."),
        ]
    )
    agent.clone(model=provider).run_sync(question)
    for turn, plan, expected in [(1, "Basic", "108"), (2, "Pro", "36")]:
        result = provider.calls[turn][-1]
        assert result.role == "tool" and result.content == expected, result
        print(f"{plan}: {result.content} cancellations")


if __name__ == "__main__":
    main()
