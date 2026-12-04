"""The app ``test_ring_without_popover.py`` drives: a deployer's
``index.html`` that keeps the context ring but leaves out its details
popover, on a scripted model whose one answer reports 1,200 prompt tokens.

    python ring_only_app.py PORT DB ASSETS
"""

from __future__ import annotations

import sys
from pathlib import Path

from lovia import Agent
from lovia.messages import AssistantTurn, Usage
from lovia.testing import ScriptedProvider
from lovia.web import ChatUI, create_app, serve
from lovia.web.store import ChatStore

PAGE = Path(__file__).resolve().parents[3] / "lovia/web/templates/index.html"
POPOVER = (
    '<div id="context-popover" class="lv-context-popover" role="dialog"'
    ' aria-label="Context details" hidden>\n'
    '            <div class="lv-context-popover-rows"></div>\n'
    "          </div>\n"
)


def main(port: str, db: str, assets: str) -> None:
    page = PAGE.read_text()
    assert POPOVER in page, "the bundled page's popover moved: update POPOVER"
    (Path(assets) / "index.html").write_text(page.replace(POPOVER, ""))
    usage = Usage(input_tokens=1200, output_tokens=30)
    answer = AssistantTurn(content="Done.", usage=usage)
    agent = Agent(name="bot", model=ScriptedProvider([answer]))
    app = create_app(
        agent, store=ChatStore.sqlite(db), ui=ChatUI(assets=assets), titles=False
    )
    serve(app, host="127.0.0.1", port=int(port))


if __name__ == "__main__":
    main(*sys.argv[1:4])
