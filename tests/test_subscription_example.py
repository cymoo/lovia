"""Run the README examples in CI without calling a model service."""

import runpy
import sys
from pathlib import Path

import pytest

from lovia.testing import ScriptedProvider, call, text

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "subscription_analysis"


@pytest.mark.parametrize("script", ["churn.py", "async_run.py", "stream.py"])
def test_subscription_example(
    script: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    provider = ScriptedProvider(
        [
            call("cancellations", {"plan": "Basic"}, call_id="basic"),
            call("cancellations", {"plan": "Pro"}, call_id="pro"),
            text("75%"),
        ]
    )
    monkeypatch.setattr("lovia.model_from_env", lambda **kwargs: provider)
    monkeypatch.syspath_prepend(str(EXAMPLE))
    monkeypatch.delitem(sys.modules, "churn", raising=False)
    try:
        runpy.run_path(str(EXAMPLE / script), run_name="__main__")
    finally:
        sys.modules.pop("churn", None)
    assert capsys.readouterr().out.strip() == "75%"
    assert [turn[-1].content for turn in provider.calls[1:]] == ["108", "36"]
