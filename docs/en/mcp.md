# MCP

[Model Context Protocol](https://modelcontextprotocol.io) (MCP) lets an Agent
use tools supplied by servers, such as filesystems, browsers, and databases.
The `MCP` plugin connects to a server and converts those capabilities into
ordinary [`Tool`](tools.md)s.

```bash
pip install "lovia[mcp]"
```

The plugin supports the MCP Python SDK 1.18+ and 2.x.

```python
from lovia import Agent
from lovia.plugins.mcp import MCP, MCPServerStdio

agent = Agent(
    name="assistant",
    model="<model>",
    plugins=[
        MCP(MCPServerStdio(name="web", command="uvx", args=["mcp-server-fetch"]))
    ],
)
```

The `mcp` dependency is imported only when a connection is actually made,
so `lovia.plugins.mcp` is always safe to import; a missing package raises
`UserError` with the install hint at open time.

## Servers

Two transports, both frozen keyword-only configs:

```python
MCPServerStdio(command="uvx", args=["mcp-server-fetch"], env=None, cwd=None, name="web")
MCPServerStreamableHTTP(url="https://mcp.example.com/mcp", headers=None, trust_env=None, name="api")
```

The older HTTP+SSE transport is deprecated by the MCP spec and not offered:
point `MCPServerStreamableHTTP` at the server's Streamable HTTP endpoint
(often `/mcp`, not `/sse`).

An HTTP server's client takes lovia's [proxy and TLS settings](providers.md#networking-timeouts-proxies-tls):
through the machine's proxy, its bypass list kept (`LOVIA_HTTP_TRUST_ENV=0`
turns it off), and `trust_env=True` / `False` decides for one server — say,
an intranet server the office proxy cannot reach and its bypass list
doesn't name.

Shared options (on either config):

| Option | Default | Effect |
| --- | --- | --- |
| `name` | `None` | prefixes the server's tools: `name="web"` → `web__fetch` |
| `include_tools` / `exclude_tools` | `None` | allowlist / denylist of raw tool names |
| `permission` | `"allow"` | `"ask"` / `"deny"` / `Verdict` or a predicate — judges every tool from this server through the normal [approval flow](tools.md#tool-approval) |
| `retries` / `timeout` / `max_output_chars` / `result_renderer` | `None` | per-tool policies, applied to each converted tool ([Tools](tools.md)) |
| `close_after_run` | `True` | close the connection when the run ends |
| `elicitation` | `None` | who answers when the server [asks the user](#servers-that-ask-the-user) mid-call; `None` tells the server nobody can be asked |

`MCP(a, b, ...)` takes any number of servers; prefixes keep their tool
names from colliding (a clash is reported at run start like any other
duplicate tool name).

## Web research with Parallel

[Parallel Search MCP](https://docs.parallel.ai/integrations/mcp/search-mcp)
provides web search and page fetching over Streamable HTTP, with no account or
API key required for its free tier. Anonymous search uses Fast mode; free usage
has rate limits. Install `lovia[mcp]` as above and configure your
[model environment variables](providers.md), then run this
as a Python script:

```python
from lovia import Agent, model_from_env
from lovia.plugins.mcp import MCP, MCPServerStreamableHTTP

server = MCPServerStreamableHTTP(
    name="parallel",
    url="https://search.parallel.ai/mcp",
    headers={"User-Agent": "lovia-parallel-mcp"},
)
agent = Agent(
    name="researcher",
    model=model_from_env(),
    instructions="Search for sources, fetch relevant pages, and cite their URLs.",
    plugins=[MCP(server)],
)
result = agent.run_sync(
    "Find the latest stable Python release and summarize its official release notes."
)
print(result.output)
```

The plugin exposes `parallel__web_search` and `parallel__web_fetch`. Search finds
candidate sources; fetch reads selected URLs. Only agents given this plugin use
the server. From async code, use `await Runner.run(agent, ...)` instead of
`run_sync()`.

## A browser for a coding agent

An agent that edits a web app can look at the page it just changed.
[Playwright MCP](https://github.com/microsoft/playwright-mcp) drives the
browser; lovia needs nothing beyond the server entry:

```python
browser = MCPServerStdio(
    name="browser",
    command="npx",
    args=["-y", "@playwright/mcp@latest", "--headless", "--isolated"],
)
agent = Agent(name="coder", model="<model>", plugins=[MCP(browser)])
```

In `lovia web` the same entry goes into
[Settings → MCP](web-settings.md#mcp-servers) or the project's `.mcp.json`:

```json
{
  "mcpServers": {
    "browser": {
      "command": "npx",
      "args": ["-y", "@playwright/mcp@latest", "--headless", "--isolated"]
    }
  }
}
```

With a [workspace](workspace.md), the agent starts the dev server with
`shell(background=true)`, opens it with `browser__browser_navigate`, and then
has two ways to look:

- `browser__browser_snapshot` returns the page as text: an accessibility tree
  whose element refs are what `browser__browser_click` takes. It costs far
  fewer tokens than a picture, so it is the one to act on.
- `browser__browser_take_screenshot` returns the rendered page as an image the
  model sees (below), for layout and styling.

`browser__browser_console_messages` and `browser__browser_network_requests`
report what broke. A page is outside content: what it says is data for the
agent. Which calls ask first is the server's `permission`; `lovia web`
[asks before each one](web-settings.md#mcp-servers) outside Full access.

The browser lives as long as the connection. A per-run connection starts a
new browser for every run, so the agent opens the page again each time; keep
one open (below) to stay on the page. `lovia web` does that
[for each chat](web-settings.md#mcp-servers).

## Connection lifecycle

**Per-run (default).** Passing a server *config* means each run opens the
connection in plugin `setup()` and closes it at run end — stateless and
robust, at the cost of a subprocess/handshake per run.

**Persistent.** For many runs against one server, open a session yourself
and pass the live connection — `MCP(...)` takes configs and connections
alike:

```python
server = MCPServerStdio(name="web", command="uvx", args=["mcp-server-fetch"])

async with server.session() as conn:      # opened once
    agent = Agent(name="assistant", model="<model>", plugins=[MCP(conn)])
    await Runner.run(agent, "Fetch https://example.com and summarize it.")
    await Runner.run(agent, "Now fetch the RFC index.")   # same connection
```

The run never closes a connection you opened (`close_after_run` is `False`
on a live `MCPConnection`); its lifetime is the `async with` block. One
persistent connection serves *sequential* runs — concurrent runs over a
single MCP session are unsupported; give each concurrent worker its own.
Its tools are those listed when it opened: `await conn.refresh()` lists them
again, and raises when the server no longer answers.

## How MCP tools behave

- Tool schemas are normalized into ordinary lovia `Tool`s
  (loose ones are repaired) — they validate, render,
  truncate, and appear in [streaming events](streaming.md) exactly like
  native tools. A custom `result_renderer` on the server receives the raw
  `MCPToolResult`; the default flattens its content blocks into text.
- **Tools are listed in name order** within each server, whatever order the
  server sends, so the tool list — part of the cached prompt prefix — stays
  the same from run to run.
- **Failures split in two.** A protocol-level tool failure (the server
  answered with `isError`) is rendered back to the model as
  `[tool error] ...` so it can self-correct — not raised. A
  transport/connection failure raises `lovia.plugins.mcp.MCPError` (carrying `tool_name`),
  which ends the call like any tool exception.
- Tool *results* may carry resources: text is inlined; audio and binary
  resources become size-stamped placeholders (never raw base64); resource
  links become `[resource link: uri]` lines.
- **Images reach the model as images.** A block whose base64 is valid, at
  most 5 MB (about 3.7 MB of image), and whose bytes are a jpeg, png, gif or
  webp is handed over as an [`ImagePart`](tools.md#returning-images) — under
  the type its bytes are, whatever the server labelled it — in order with
  the result's text. Any other image is a size-stamped placeholder, and so is
  what the session stores of it: no base64. Such a result is content
  parts, which no renderer formats. A server with a custom `result_renderer`
  is the exception: its renderer still gets the raw `MCPToolResult` and
  returns text. A result flagged `isError` is text too.
- **Progress notifications show.** Within a run, a call asks the server for
  progress; what it sends (`progress`, `total`, `message`) becomes the call's
  [`ToolCallProgress`](tools.md#reporting-progress) — in the web UI, a line
  on its card.
- **A resumed run reruns a call cut off mid-flight only if the server
  annotates the tool `readOnlyHint` or `idempotentHint`** — both default to
  false, as [`idempotent=`](tools.md#interrupted-calls-and-idempotent)
  does. A deferred tool reached through `call_mcp_tool` is never rerun.
- **A server's `instructions` reach the system prompt.** What a server says
  about using it when it connects (the handshake's optional `instructions`)
  goes in under its name — `Instructions from MCP server "web":` — in the
  order the servers were given, deferred ones included; a server that says
  nothing adds nothing. A live connection holds them as `conn.instructions`.
- **Scope is deliberately tools-only** — and the instructions that go with
  them. MCP prompts, resource browsing, sampling, roots, logging, OAuth, and
  subscriptions are non-goals; the plugin does one thing. (The spec's 2026-07-28 revision deprecates
  sampling, roots, and logging.)

## Servers that ask the user

A tool can stop in the middle of a call and ask the person something — which
version to test, where the resources are — before it goes on. MCP calls this
*elicitation*. On the server it is one call; with the SDK's FastMCP:

```python
from mcp.server.fastmcp import Context, FastMCP
from pydantic import BaseModel, Field

server = FastMCP("tests")


class Target(BaseModel):
    version: str = Field(default="1.4.2", title="Version to test")
    resources: str = Field(default="./assets", title="Resource path")


@server.tool()
async def run_tests(ctx: Context) -> str:
    asked = await ctx.elicit("Confirm what to test.", Target)
    if asked.action != "accept":
        return "Not run: the user did not confirm."
    return f"Testing {asked.data.version} with {asked.data.resources}…"
```

On the lovia side, the server's config names who answers. The handler gets
the request and the [`RunContext`](tools.md) of the run whose call the server
is in, and returns the answer:

```python
from lovia.plugins.mcp import MCP, Elicitation, MCPServerStdio


async def ask(request: Elicitation, ctx):
    if request.url:  # the server wants a link opened, not a form filled
        print(f"[{request.server}] {request.message}\n  {request.url}")
        return {} if input("Open it? [y/N] ") == "y" else "decline"
    fields = (request.schema or {}).get("properties", {})
    print(f"[{request.server}] {request.message}")
    return {name: input(f"  {field.get('title', name)}: ") for name, field in fields.items()}


plugin = MCP(MCPServerStdio(command="python", args=["tests_server.py"], elicitation=ask))
```

That is a terminal's version; a chat app sends the request to its own UI and
awaits the reply. An `Elicitation` is a form — `schema` is the flat JSON
Schema of the fields the server wants, with their `title`, `description`,
`default` and `enum` — or, when `url` is set, a link the user opens in their
browser (`schema` is then `None`). `server` is the config's `name`, and
`message` the server's own words.

What the handler returns, and what the server is told:

| The handler | The server hears |
| --- | --- |
| returns a mapping — the form's values, `{}` for agreeing to open a link | `accept`, with the values |
| returns `"decline"` | `decline`: the user said no |
| returns `"cancel"`, raises, or returns anything else | `cancel`: no answer (a warning is logged for the last two) |
| is still waiting when the call ends — a stop, a timeout | `cancel`; the handler is cancelled |
| — the server asks while none of its calls is under way | `cancel`; the handler is not called |
| — no `elicitation=` was given | nothing: the server is told at connection that nobody can be asked |

A server should check that last one and fall back, say to a tool argument.
The answer goes to the server only: neither the question nor the answer
enters the transcript, and the model sees what the tool returns.

- **The tool's `timeout` covers the person's thinking time**, and `retries`
  sends the call — and the question — again. Leave both unset for a server
  that asks.
- **One question holds its connection.** While the person answers, other
  calls to the same server get no result back; calls to other servers go on.
- **A connection shared by runs under way at once cannot ask**: nothing says
  which run the question is for, so it is answered `cancel` and a warning is
  logged. Per-run connections (the default) have no such problem, and neither
  has a `server.session()` used by one run at a time.
- **A call refused until a link is opened** (the server's
  `URLElicitationRequiredError`, `-32042`) shows the link through the same
  handler. The call still ends as a tool error, which tells the model to call
  again once the user is done, or that the user declined; the link itself
  never reaches the model. Without a handler the error's hint says to set one.

`lovia web` has its handler set: the question is a
[card in the chat](web-ui.md#questions-from-an-mcp-server). An app of your
own gets the same card from
[`create_app(agent, elicitations=...)`](web-server.md#questions-from-an-mcp-server).

## Deferring large servers

A server with dozens of tools costs its full schema catalog in every prompt,
even when the model uses none of them. Set `defer=True` and the server's
tools stay out of the tool list; the agent instead gets one shared pair —
`search_mcp_tools` (keyword lookup returning name, description, and
parameters schema) and `call_mcp_tool` (invoke by exact name) — plus one
system-prompt line naming the deferred tools, so the model knows they exist
without paying for their schemas:

```python
plugins=[MCP(
    MCPServerStdio(command="...", name="github", defer=True),  # 60 tools
    MCPServerStdio(command="..."),                             # 3 tools, direct
)]
```

Deferral changes *when schemas enter the context*, not how tools run: a
deferred call is fully delegated, so the server's `permission`,
`retries`, `timeout`, `result_renderer`, and `max_output_chars` apply
exactly as if the tool were exposed directly. Names must stay unambiguous —
a deferred name colliding with another deferred or exposed tool in the same
plugin raises `UserError` at setup (give servers a `name=` prefix).

## Sharp edges

- **A dropped connection is not reopened.** The call it cut is not sent
  again either: the server may have finished the work (`create_ticket`)
  before the answer could come back, and the tool error says so. The server
  stays unavailable for the rest of that run; the next run opens a fresh
  connection. A persistent one (`server.session()`) is yours to reopen.
- **MCP tools run in parallel by default**, like every tool. A server
  whose tools mutate shared state has no barrier protection — wrap the
  risky ones via `include_tools` split across two server entries, or gate
  them with `permission="ask"`.
- **`permission` is per *server*, not per tool.** Splitting one server
  into two server entries (same command, different
  `include_tools`) is the idiom for "read tools free, write tools gated".
- **stdio servers inherit your process environment** unless you pass
  `env=`, and start in the current directory unless you pass `cwd=`.

## See also

- [Plugins](plugins.md) — the mechanism underneath
- [Tools](tools.md) — everything a converted MCP tool inherits
- [Tool approval](tools.md#tool-approval) — gating server tools
- [Settings and CLI → MCP servers](web-settings.md#mcp-servers) — the same servers from
  `lovia web`'s Settings, no code
- Example: [`24_mcp.py`](../../examples/24_mcp.py)
