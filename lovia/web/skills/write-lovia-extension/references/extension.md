# The Python side

Exact field and member names: `lovia web contract`, key `extensions`.

## Entry point

```toml
[project.entry-points."lovia.web.extensions"]
notes = "lovia_notes:extension"   # the name is the extension's id
```

```python
from lovia.web.extensions import Extension, ExtensionContext


def extension(ctx: ExtensionContext) -> Extension:
    return Extension()  # every field optional
```

One entry point per package. The function may run more than once (each
start; `--reload` calls it again): only build the `Extension` there. Open
nothing, start nothing, migrate nothing — that goes in `lifespan`, an async
context manager taking the FastAPI app, entered only by the serving process.

## Fields

- `static`, `scripts`, `styles`: a directory served at `/ext/<id>/static/`,
  the ES modules the page loads, the stylesheets it links. Each name must be
  a file in `static`.
- `router`: a FastAPI `APIRouter` mounted at `/ext/<id>/`, behind lovia's
  sign-in.
- `customize`: `Agent -> Agent`, for the assistant and its background child;
  runs at start and after every save in Settings.
- `skills`: `Path(__file__).parent / "skills"`, holding `<name>/SKILL.md`.
- `lifespan`: what keeps running while the server does.
- `needs_setup`: `() -> bool`, true while the extension can do nothing until
  the user sets it up on its page (a token, an account): Settings then says
  so. A plain function that answers from memory. Only with a `host` extra of
  `lovia[web]>=1.5.0` or later.

Package data: a non-Python file the wheel leaves out fails the load. The
scaffold's `pyproject.toml` lists `static/*` and `skills/**/*`; keep it so.

## Tools via `customize`

```python
from lovia import Agent, tool
from lovia.web import is_task_run


@tool(name="notes_add_note")  # prefix with the id ("-" becomes "_")
def add_note(text: str) -> str:
    """Add a note to the user's notes page."""
    ...


def customize(agent: Agent) -> Agent:
    agent = agent.clone(tools=[*agent.tools, add_note])
    return agent.with_instructions(lambda ctx: "Use notes_add_note to ...")
```

`is_task_run()` is true inside a background task's run. Refused (the
extension's row says why): replacing the base `instructions`, adding or
removing the workspace or `Skills` plugin, two tools or plugins with one
name (an `MCP(...)` of your own needs `name=`), replacing an earlier
extension's `approval_handler`.

## `ctx`

- `ctx.data`: the extension's own directory, kept across updates, deleted on
  removal. Keep state there; SQLite with one transaction per write survives
  concurrent runs and requests. Secrets never go in `static` or in logs.
- `ctx.api`: an `httpx.AsyncClient` signed in to this server, for this
  server only.
- `ctx.model()`: the aux model (else the chat model); `ctx.model("chat")` the
  chat one. Call it per job, inside a small `Agent` of your own; it raises
  `UserError` while no model is configured.
- `ctx.events()`: lifecycle events as `(name, data)`, from a task the
  `lifespan` starts. Each connection first yields `("open", {})`: read state
  again then, nothing is replayed.

Keep `ctx` in a closure for tools, routes and the lifespan.

## Skills it ships

Lowest precedence: project, global and lovia's own skills win a name clash.
They sit in the install, out of the file tools' reach, so the assistant reads
their files with `read_skill_file` and copies a script into the workspace
before running it. Bundle text files within that tool's size limit.

## Approval reviewer

`customize` can set `agent.clone(approval_handler=review)`, an `async def
review(request, run) -> str` returning `"allow"` (run this one call) or
`"ask"` (the card goes up as usual). Allow only calls you know are safe;
everything else, and any error or slow answer, is `"ask"`. A model reviewer
calls `ctx.model()` in a tool-less agent and sees the call and the user's
own words, never tool results.

## Chat bridges

`lovia.web.bridge` handles a chat app (one chat per peer, replies,
approvals, files). Its documentation is in the installed module:
`python -m pydoc lovia.web.bridge`. Admit peers explicitly; test against a
fake service, never real accounts.

## Outbound HTTP

`ctx.api` is for this server. Other services:
`httpx.AsyncClient(timeout=15, **client_options())` with
`from lovia import client_options`, which follows lovia's proxy and TLS.
