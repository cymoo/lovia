# Testing, building, handing over

## A test on a real server, offline

`serve_extension` serves the project from its source (the directory with
`pyproject.toml`) on `127.0.0.1`, with a scripted model. Nothing is
installed; it reads nothing of this machine's lovia (home, extensions,
global skills, models) and goes nowhere online. It needs no pytest.

```python
from pathlib import Path

from lovia.testing import ScriptedProvider, call, text
from lovia.web.testing import serve_extension

PROJECT = Path(__file__).parents[1]


async def test_a_note_is_kept(tmp_path: Path) -> None:
    model = ScriptedProvider([call("notes_add_note", {"text": "milk"}), text("Noted.")])
    async with serve_extension(PROJECT, model=model, root=tmp_path) as web:
        res = await web.client.post("/api/chat", json={"message": "Note: milk"})
        assert res.json()["output"] == "Noted."
        assert (await web.client.get("/ext/notes/notes")).json() == ["milk"]
```

- `web.client` is signed in (API, `/ext/<id>/`, streams); `web.url` the
  address; `web.data` is `ctx.data`; `web.workspace` where the assistant
  works.
- The same `root` again is a restart: check that state survived.
- `prepare=` gets `ctx.data` before the extension's function runs.
- One model answers every call, `ctx.model()` included. Without `model`, a
  run fails at its first model call: enough for routes and pages.
- A failure to load, mount, customize or enter the lifespan raises
  `UserError` naming the stage. One server per process at a time.
- Run the tests with the command `init-extension` printed (the Python that
  has lovia), e.g. `python -m unittest discover -s tests`, or pytest.

## Approvals

A tool declared `@tool(permission="ask")` asks. Stream the turn with
`web.client.stream("POST", "/api/chat/stream", json={...})`: frames are
`event:` / `data:` (JSON) pairs. The `session` frame carries `session_id`;
`approval_required` carries the call's `id`. Answer with
`POST /api/chat/approve` and `{"session_id", "call_id", "decision":
"approve"}` (or `"deny"`). A reviewer that allows sends `approval_resolved`
with `cause: "reviewer"` and no `approval_required`. Cover both: the call it
allows, and one it leaves to the person.

## A page in a browser (when Playwright and Chromium are there)

Give `serve_extension(..., token="t")`, open
`f"{web.url}/?token=t&view=<id>"` with `wait_until="domcontentloaded"`, then
wait for what you look for. Never wait for `networkidle`: the page holds an
event stream open. Use Playwright's async API inside an async test. Check a
narrow window too. Without a browser, at least assert each file in `scripts`
and `styles` answers 200 at `/ext/<id>/static/<name>`.

## The wheel

```bash
python -m pip wheel --no-deps -w dist .   # or: uv build
```

List it (`python -m zipfile -l dist/*.whl`): the package, `static/` files,
`skills/` files, and `entry_points.txt` naming the `lovia.web.extensions`
entry. Its `METADATA` has `Requires-Dist: lovia[web]>=… ; extra == "host"`.
Never install the wheel or the project to check it, not even in a venv of
lovia's.

## The `host` extra

```toml
[project]
dependencies = []                      # only what lovia lacks

[project.optional-dependencies]
host = ["lovia[web]>=X.Y.Z"]           # the lovia it runs on
```

Never list `lovia`, `fastapi`, `httpx` or `pydantic` in `dependencies`: an
install that brings a second lovia is refused. `init-extension` writes the
lovia it was made with as the lower bound; lower it only once tests pass on
an older one, and add an upper bound only for a release known to break it.
