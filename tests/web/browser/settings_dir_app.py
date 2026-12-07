"""The app ``test_settings_dir_page.py`` drives: an embedder's own agent,
with no model of its own, served on the models Settings configures in
``SETTINGS_DIR``.

    python settings_dir_app.py PORT DB SETTINGS_DIR
"""

from __future__ import annotations

import sys

from lovia import Agent
from lovia.web import create_app, serve
from lovia.web.store import ChatStore


def main(port: str, db: str, settings_dir: str) -> None:
    agent = Agent(name="analyst", instructions="You analyse data.")
    app = create_app(
        agent, store=ChatStore.sqlite(db), settings_dir=settings_dir, titles=False
    )
    serve(app, host="127.0.0.1", port=int(port))


if __name__ == "__main__":
    main(*sys.argv[1:4])
