# Chat bridges

A chat bridge lets a person talk to the assistant from a chat app — Telegram,
WeChat, Slack, Feishu, e-mail. It is an [installable
extension](web-writing-extensions.md): it receives the app's messages in its
`lifespan` or on a route, and talks to lovia over the [HTTP API](http-api.md).

Two halves of that job differ for every app: receiving a message, and drawing
what goes back. Everything between is the same, and `lovia.web.bridge` does it:

- each peer talks in one lovia chat at a time; a message starts a run, or
  steers the one that is live;
- the assistant's turns, its approval requests and its `ask_human` questions
  go back, once each, whatever the connection did meanwhile;
- `/new` opens another chat, with the permission mode of the one before;
  `/stop` stops the run;
- new chats work in the bridge's folder, one the page lists: the server's
  own until you set another;
- files become attachments, and a voice note becomes text when the server
  [transcribes](web-ui.md#voice-input);
- runs lovia starts by itself in the chat — a schedule, a background task's
  report — are relayed too;
- the peer's chat and the requests still open survive a restart.

The names this page uses are part of the [stable API](stability.md#covered).

## A whole bridge

An app that POSTs each message to a webhook and takes replies on a REST call,
with no buttons and no message editing:

```python
from contextlib import asynccontextmanager

import httpx
from fastapi import APIRouter, Request
from lovia.web.bridge import Ask, Bridge, File, Notice, Text
from lovia.web.extensions import Extension, ExtensionContext

ALLOWED = {"alice"}


def extension(ctx: ExtensionContext) -> Extension:
    acme = httpx.AsyncClient(base_url="https://api.acme.example")

    async def say(peer: str, words: str) -> None:
        (await acme.post("/messages", json={"to": peer, "text": words})).raise_for_status()

    async def send(peer: str, out: object) -> None:
        match out:
            case Text(text=words) | Notice(text=words):
                await say(peer, words)
            case Ask(outcome=None):
                await say(peer, out.text)

    bridge = Bridge(ctx.api, ctx.data, send, typed=True, interim=False)
    router = APIRouter()

    async def fetch(url: str) -> bytes:
        return (await acme.get(url)).content

    @router.post("/hook")
    async def hook(request: Request) -> dict[str, bool]:
        event = await request.json()
        if event["from"] not in ALLOWED:
            return {"ok": False}
        files = [File(f["name"], lambda u=f["url"]: fetch(u)) for f in event.get("files") or []]
        bridge.receive(str(event["from"]), str(event.get("text") or ""), files)
        return {"ok": True}

    @asynccontextmanager
    async def lifespan(app):
        async with bridge, acme:
            yield

    return Extension(router=router, lifespan=lifespan)
```

That is all of it: steering, `/new`, `/stop`, approvals and questions answered
by a typed number, attachments, and a schedule's report arriving on its own.

## What is yours

- **Who may talk.** The bridge serves every peer it is given. Pair an owner,
  keep an allow-list, drop group chats — before `receive`.
- **The peer.** Any string that names one conversation in the app: a user id,
  a chat id, `channel:thread`. One peer has one lovia chat at a time.
- **Turning a message into text and files**, and joining what the app splits
  (an album that arrives as several messages) into one `receive`.
- **Drawing** what `send` is given: markup, message length limits, buttons.
- **The app's own state**: its token, its cursor. `Bridge` keeps only its own
  file, `bridge.json`, in the directory it is given.

## `Bridge`

```text
Bridge(api, data, send, *, partials=False, interim=True, typed=False)
```

| Argument | |
| --- | --- |
| `api` | An `httpx.AsyncClient` of the server: an extension's `ctx.api`. Outside an extension, any client with the server's `base_url` and token |
| `data` | A directory of the bridge's own: `ctx.data` |
| `send` | `async def send(peer, out)`: everything that goes to a peer, below |
| `partials` | Also send a turn while it is being written, for an app that edits its messages |
| `interim` | Send the turns that go on to call tools ("Let me look…"); `False` sends only answers |
| `typed` | The app has no buttons: a typed number answers an open request |

| Member | |
| --- | --- |
| `async with bridge:` | Runs it: enter in the extension's `lifespan`. Leaving stops every task |
| `receive(peer, text="", files=())` | Take one message in; returns at once. A peer's messages are handled in order |
| `await decide(ask_id, approve)` | Answer an approval: a button's tap. `False` when it no longer waits |
| `await answer(ask_id, text)` | Answer a question: an option's button |
| `asks(peer)` | The peer's open requests, oldest first — a chat left by `/new` may still wait on one |
| `await post(peer, out)` | Send something of your own through `send`, in order with the rest; returns what `send` returned, raises what it raised |
| `peer_of(session_id)` · `chat_of(peer)` | The peer of a lovia chat, and the chat of a peer; `None` when there is none |
| `await forget(peer=None)` | Drop a peer, or all of them: a logout. The chats stay in lovia |
| `await folders()` | The folders a chat may work in, as the page lists them: `Folder(root, name, kind)`, `kind` one of `"default"` (the server's own), `"general"` (the page's folder for chats of no project) and `"added"` (a project added on the page). Empty on a server whose chats don't pick one |
| `folder` · `await set_folder(root)` | Where the peers' next chats (their first, or after `/new`) work: a `Folder.root`, or `None` for the server's own. A chat keeps the folder it started in; another root raises `UserError` |
| `watching` | Whether the server's lifecycle events are being read |

`receive` reads `/new` and `/stop` as commands when they are the whole text;
strip the app's own suffix (`/stop@my_bot`) first. An app with real slash
commands calls `receive(peer, "/new")`. A `/help` is yours to answer.

## What `send` is given

`send(peer, out)` is called one at a time per peer and in order, from the
bridge's own task: a slow app never holds up a run. An error it raises is
logged, and the chat goes on. `out` is one of these; ignore a kind you do not
draw, since more may come.

| `out` | |
| --- | --- |
| `Text(text, markdown, final, ref)` | One turn of the assistant's. `markdown=False` is a tool's own output, to show as it is |
| `Ask(id, kind, title, detail, reason, options, typed, outcome, answer, ref)` | An approval (`kind="approval"`: `title` the tool, `detail` its arguments, `reason` why it asks) or a question (`title` the question, empty when the assistant wrote none; `options` its choices). Sent when it opens, `outcome=None`, and again when it closes: `approved`, `denied`, `answered`, `stopped`, or `gone` when it ended elsewhere |
| `Notice(code, text, detail)` | The bridge's own words. `text` is an English sentence; map `code` for your own |
| `Typing(on)` | The assistant is working (repeated every few seconds), or no longer is. Sent outside the order |
| anything else | What you gave `post` |

What `send` returns matters twice: for an opening `Ask` and for a partial
`Text`. It comes back as the `ref` of the next `out` about the same thing —
the place to keep a message id. An ask's `ref` is saved to disk, so it must be
JSON.

`Notice.code` is one of:

| Code | Said when |
| --- | --- |
| `new_chat` | `/new` opened another chat |
| `stopped` · `idle` | `/stop` stopped a run · found none to stop |
| `empty` | A message had neither text nor files |
| `error` | A run failed, or a message could not be handled; `detail` says why |
| `file_unread` | `File.read` raised; `detail` is the file's name, as for the three below |
| `file_too_large` · `file_unsupported` · `file_failed` | The server did not take the file |

### Streaming

With `partials=True`, a turn arrives as a growing `Text` with `final=False`,
then once with `final=True`:

```python
async def send(peer: str, out: object) -> object:
    match out:
        case Text(ref=None):
            return await app.send_message(peer, out.text)      # its id
        case Text(ref=message_id):
            await app.edit_message(peer, message_id, out.text)
            return message_id
```

While a `send` is in flight, newer text replaces what waits: an app that
sleeps in `send` to keep to a rate limit gets fewer, larger edits, and the
final one always arrives. A final `Text` with empty text and a `ref` means
the turn was taken back: delete the message.

### Approvals and questions

With buttons, put `ask.id` in each button's payload (it is eight hex
characters), return the card's message id from `send`, and call `decide` or
`answer` on a tap. When the `Ask` comes back with an `outcome`, its `ref` is
that message id: take the buttons away.

```python
async def on_tap(peer: str, ask_id: str, choice: str) -> None:
    ask = next((a for a in bridge.asks(peer) if a.id == ask_id), None)
    if ask is None:
        return await app.toast(peer, "This request is over.")
    if ask.kind == "approval":
        await bridge.decide(ask_id, choice == "yes")
    else:
        await bridge.answer(ask_id, ask.options[int(choice)])
```

A reply typed while a question is open answers it, with or without buttons.

Without buttons, pass `typed=True`. Then `receive` also reads a number: `1`
approves and `2` denies the oldest open approval, and a number picks that
option of the oldest open question, counted from 1. `Ask.hint` says so in
English ("Reply 1 to approve, 2 to deny."), and `Ask.text` is the whole
request as plain text, options numbered. Write your own words from `kind`,
`options` and `typed` if English will not do; the rule stays the bridge's. A
reply to a request that no longer waits is sent to the chat as a message.

Open requests are kept on disk: a button still works after a restart, and
answering a run that [suspended](http-api.md#chat-sse-streams) meanwhile
resumes it.

### Files and voice

```text
File(name, read, mime="", voice=None)
```

`read` is an `async` function returning the bytes; it is called once, when
the message's turn comes, so a slow download holds up no other peer. `voice`
marks a voice note and gives its length in seconds: where the server has
voice input configured, the note is transcribed and its words join the
message; otherwise it is attached like any other file. An app that
transcribes voice itself passes the words as `text`.

## Sending a file back

The assistant has no tool for the app's files; add one with the extension's
`customize`. The plugin shows the note and the tool only in chats that come
from the app, and `post` keeps the file in order with the text around it:

```python
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any

from lovia import Agent, RunContext, ToolError, tool
from lovia.plugins import PluginInstance
from lovia.workspace import path_permission

NOTE = """\
## This chat is on Acme
The user reads your answers in the Acme app, often on a phone: keep them \
short. They cannot open files on this machine: to give them a file, send it \
with `send_acme_file`."""


@dataclass(frozen=True)
class Upload:
    name: str
    data: bytes
    caption: str


@tool(
    description="Send a file to the user on Acme, with an optional caption.",
    permission=path_permission("read"),
)
async def send_acme_file(
    ctx: RunContext[Any],
    path: Annotated[str, "Workspace-relative or absolute path of the file."],
    caption: Annotated[str, "A line of text shown with the file."] = "",
) -> str:
    peer = bridge.peer_of(ctx.session_id)
    if peer is None:
        raise ToolError(
            "this chat did not come from Acme, so there is nobody to send the file to",
            hint="tell the user where the file is instead",
        )
    if ctx.workspace is None:
        raise ToolError("this run has no workspace to read the file with")
    file = await ctx.workspace.read_bytes(path, max_bytes=20 * 1024 * 1024)
    name = Path(file.path).name or "file"
    try:
        await bridge.post(peer, Upload(name, file.data, caption))
    except Exception as exc:
        raise ToolError(f"Acme did not take the file: {type(exc).__name__}") from exc
    return f"Sent {name} to the user on Acme."


@dataclass(frozen=True)
class OnAcme:
    name: str = "acme"

    async def setup(self, ctx: RunContext[Any]) -> PluginInstance:
        if bridge.peer_of(ctx.session_id) is None:
            return PluginInstance()
        return PluginInstance(tools=[send_acme_file], instructions=NOTE)


def customize(agent: Agent[Any]) -> Agent[Any]:
    return agent.clone(plugins=[*agent.plugins, OnAcme()])
```

`send` then draws it — `case Upload(): await app.upload(peer, out.name,
out.data, out.caption)` — and `Extension(customize=customize, ...)` installs
it. The file is read with the run's own file permissions.

## See also

- [Writing an extension](web-writing-extensions.md) — the package a bridge ships in
- [HTTP API](http-api.md) — what the bridge calls
- [lovia-extensions](https://github.com/cymoo/lovia-extensions) — the Telegram and WeChat bridges
