# Using lovia web

`lovia web` is a local assistant that works in your project folders: it edits
files, runs commands, searches the web and keeps a memory, in a chat page in
your browser. This page covers using it; [Files and changes](web-files.md)
covers attachments, the Changes and Files tabs and undo, and
[Settings and CLI](web-settings.md) covers models, skills, MCP servers,
extensions and the command line.

## Start in one command

```bash
pip install "lovia[web]"
lovia web
```

Open `http://127.0.0.1:5683` and configure one model on first launch. Later,
`lovia web --check` validates the configuration and probes the endpoint without
starting the server.

The default Agent includes Todo, Memory, time and HTTP Tools, web search,
scheduling, and a coding-mode Workspace rooted at the current directory. From
the directory each chat works in, on every run, it reads:

- `AGENTS.md` as Agent instructions — see [below](#project-instructions);
- `.agents/skills` as the project's own skills, ahead of the global skill
  directories (`~/.agents/skills` by default; Settings → Skills).

So a chat in another project follows that project's `AGENTS.md` and skills.

Default features can make model calls outside the main Run. Titles use a
separate call, and so does a `recall` into past conversations (Memory calls a
model nowhere else). Turn memory off in **Settings → Assistant**, and assign
auxiliary work to a cheaper model or turn it **Off** in **Settings → Models**
(a chat then keeps its first message as its title). See
[Memory](memory.md#sharp-edges) for the full cost boundary.

!!! danger "Local use by default"

    Loopback `127.0.0.1` requires no credentials: any browser and any program
    on this machine reaches it, the agent's own shell included; on a machine
    others use, set `LOVIA_WEB_TOKEN`
    ([details](web-security.md#lovia-web-on-this-machine)). Binding another address
    requires `--token` or `LOVIA_WEB_TOKEN`; the server generates one when none
    is supplied. A client holding that token can use every Agent capability,
    including file edits, shell execution, other directories and remote
    workspaces — the bind address changes nothing else. Treat it as a password
    and narrow the server with `--readonly`, `--lock-workspace` or
    `--no-workspace` when allowing other devices. For multi-user operation,
    see [Deployment](deployment.md).

### Project instructions

In a Git repository a chat loads every `AGENTS.md` from the repository's
root (the first directory up that holds a `.git`, a worktree's or
submodule's `.git` file included) down to its own directory, outermost
first. Outside a repository it loads the directory's own `AGENTS.md`. The
files follow the assistant's own prompt, under a short note that a deeper
file wins a conflict and the user's requests override them all, each
wrapped in a `<project_instructions path="…">` tag. The log names every
file loaded.

- **Size.** 256 KB in all, filled from the chat's directory outwards: a file
  that does not fit is left out whole, and the log says which.
- **Permissions.** These files are the project's instructions, not something
  the agent explores, so the permission mode's default for reads outside the
  folder does not apply: Read-only still loads the repository's rules above
  the chat. Explicit rules do — the built-in credential stores, the server's
  own `config.json`, a deployment's denied paths — judged where a file's
  links lead, so an `AGENTS.md` pointing at a secret is left out.

## Workspaces

Each chat works in a folder of its own. The sidebar groups chats by folder:
the one `lovia web` was launched in first, then the rest by recent activity,
with **Chats** (`<home>/workspace`, for chats that belong to no project,
marked by a chat bubble rather than a folder) always listed. A folder's **+**
starts a new chat there; its **⋯** removes it from the list — files and chats
stay, and adding the folder again brings its chats back. The folder button
beside **Workspaces** adds one, completing the path as you type; the view button next to it switches
between a group per folder and one list by date, and between the chats in
use and the archived ones. Drag the sidebar's right edge to resize it
(double-click resets).

**Archive** in a chat's **⋯** menu puts it away without deleting anything:
it leaves the list (a search still finds it) until you unarchive it, pin
it, or send it a message.

**Delete** deletes all of the chat's content. Each run's token counts, times
and model stay, for usage statistics; deleting every chat deletes them too.

A new chat starts in the folder this tab last used — the folder chip in the
composer shows which, with the full path on hover; pick another there before
sending. A chat keeps its folder for good: to work elsewhere, start a new
chat. Attachments are saved into the draft's folder, so the chip locks while
the draft holds some. The Files panel shows the open chat's folder, and the
agent reads that folder's [`AGENTS.md`](#project-instructions) and
`.agents/skills`.

**A folder on another machine.** Unless the server was started with
`--lock-workspace` (or `--no-workspace`), the add dialog has three tabs:
**Local**, **SSH** and **Container**. On the last two, name the host — an alias
from `~/.ssh/config` or `user@host`, with `:port` after it when SSH is not on
22 (`user@host:2222`, from v1.5.1); a running container, or
`user@container` to be someone other than its default user — and the list
shows *its* folders. A container runs on this machine's Docker unless the box
after it names an SSH host: then it is that host's Docker, reached over SSH,
and this machine needs no Docker at all. Chats in that folder run there: the agent's file and
shell tools work on the host, under the chat's permission mode, and the
sidebar marks the folder with a server icon. The host needs `python3` 3.10
or newer and nothing installed, and SSH must work without a password prompt
(keys or an agent). The Files panel shows the host's folder, and a sent
attachment is copied to the host, outside that folder
([Attachments](web-files.md#attachments)); a large file takes
as long as the link to the host does. The agent reads the
folder's [`AGENTS.md` files](#project-instructions) on the host, by the same
rules, once per run. The folder's own skills are
not loaded yet: only the global skill directories apply. If the
connection drops, the run in progress fails and says so; the next message
reconnects. See [Remote workspaces](workspace.md#remote-workspaces).

Chats from before folders existed gather under **Not linked**. Reading them
needs nothing; the first message to one asks which folder it works in
(folders where its approvals were given come first), and **Link…** on the
group links several at once. A link can't be changed later.

A server started with `--lock-workspace` keeps every chat in its launch
folder: there is nothing to pick, and the sidebar lists chats by date as
before.

## Permission mode per chat

Each chat has its own permission mode — **View only**, **Edit in
workspace** or **Full access** (`readonly`, `coding` and `trusted` in
`config.json` and the API; see [modes](workspace.md#modes)) — on the chip
beside the folder
chip in the composer. A new chat starts in the mode Settings → Assistant names; pick another
before sending to start it there. Switching a chat applies at once: a reply
already streaming judges its next tool call by the new mode, the chat's
background subagent tasks switch with it, and its background processes (a
dev server, say) keep running. An approval card already waiting is judged
again: what the new mode allows runs, what it refuses is refused with its
reason, and what it still asks about keeps its card. A reply that began in
View only has no tools that edit files or run commands, so those start with
the next reply. The
chats a run creates — background subagent tasks, chats started with
`start_session`, the fresh chats of a schedule set up from it — take the
mode that run is in.

The chip offers what the server allows (see the limits below). A chat set to
a mode the server no longer offers — it was restarted with `--readonly`, say
— runs in the widest offered mode below it, and the chip says so; it is never
run wider.

## Approvals

A Tool whose [permission](tools.md#tool-approval) verdict is `ask` pauses
the run on a card that asks in the Tool's own words ("Run command?"), adds
the verdict's *reason* underneath when something stands out ("Pushes commits
to a remote."), shows the call as the model made it, and offers **Approve**
and **Deny** — with an optional, multi-line reason for denying that the model
sees, so it can change course instead of retrying (⌘/Ctrl+Enter denies with
it). The card takes keyboard focus on arrival, but not its Approve button: a
stray Enter never approves anything.

When the verdict names *scopes* (`shell:git push`, `read:~/notes`), the card
also offers **Always allow in this chat** for exactly those — a chained
command such as `echo a; uname -a | head -1` lists each command it would
remember (`echo` `uname` `head`), and none at all when one of its parts cannot
be granted (`sudo`, a `$VAR` the shell expands). The checkbox picks them all;
click a chip to leave it out (or, before ticking anything, to pick just that
one) — so `pwd` and `uname` can be remembered without `python`. The call
itself still runs whole; the pick only decides what later calls skip asking.
The
grants are kept on the server, per chat, and tied to the agent and workspace
root they were given under: a later call they fully cover is approved before
anyone sees it, with no card; a chat rebound to another
workspace does not reuse them. Grants never apply to a `deny`, and new chats
inherit none. A chat's subagent tasks share its grants: an "always allow"
given in a task is remembered for the chat, and one given in the chat covers
its tasks.

The card is there only while the decision is open. Once decided — by you,
another tab, the timeout or a stop — it goes, and the call's own tool row
carries the outcome as a badge: **Approved** (hover: what was remembered),
**Denied** (hover: your reason), **Stopped**, or
**Auto-approved** for a call grants answered — click it to list the chat's
grants and revoke one (revoking affects later calls only). A refused call
gets its row at once, filled by its error result, as a reloaded chat shows
it. The badge stays when the chat is reloaded or reopened — the server keeps
how each call was settled — though what was remembered shows only on the page
that approved it.

An Agent with an `approval_handler` (one an [extension](web-writing-extensions.md#reviewing-approvals)
adds with `customize`, say) is asked before the card goes out
([`review()`](tools.md#tool-approval)): when it says yes, that one call runs
with no card, and its row reads **Approved** (hover: "The reviewer approved
this call"); nothing is remembered. Any other answer, or none within 10
seconds, puts the card up as usual, its own countdown starting then. A stop
or Send now during the review takes effect at once; a permission mode
switched meanwhile drops the review's advice and judges the call again. A
sync (not `async def`) handler runs inline, so the 10 seconds don't hold for
it. A blocking `POST /api/chat` has no one to ask and keeps the runner's own
order: the handler last, else a denial.

An approval nobody answers within a minute pauses its run in `lovia web`:
the run stops at the call and frees its slot, and the card stays, marked
**Paused · approve to continue**. Answer it whenever — after a reload, after
a server restart — and the run picks up from that call; a message sent to
the chat resumes it too (the card is asked again and the message is read once
it is answered). The sidebar marks a chat that waits like this, a scheduled
fire into it is skipped, and a subagent report that arrives meanwhile waits
with the run. So a scheduled or background run never holds a run slot
indefinitely, and nothing is denied for want of an answer.
`create_app(suspend_after=...)` sets the delay for your own app (`None`: wait
live for an answer).

A run that waits on you — a card or a question in a chat you're not looking
at, or a run that paused on one — tells you once, the way a finished run does:
a toast with **Open**, or while the tab is in the background the title's
count and (when turned on in Settings) a desktop notification that opens the
chat when clicked.

## Questions from the Agent

The default Agent includes the [`ask_human`](built-in-tools.md#ask-a-human)
Tool. A pending question is stored on the server, so refreshes and reconnects
do not lose it. Like an approval card, a question nobody answers within a
minute pauses its run (it frees its slot; the card stays): answer it whenever,
after a reload or a restart, and the run picks up with your answer. So
scheduled and background work never occupies a run slot indefinitely.

## Questions from an MCP server

An MCP server can [ask you something](mcp.md#servers-that-ask-the-user) in
the middle of a tool call: which version to test, a path, a yes or no. The
question is a card in the chat, headed by the server's name:

- **A form.** One field per thing asked, filled in with what the server
  suggests. Enter sends it, **Decline** says no. The browser checks what is
  required before anything is sent; the server checks the rest. A form the
  page cannot show whole can only be declined.
- **A link.** The whole address, its host in bold, and a button that opens it
  in a new tab. Nothing is opened until you press it, and the address is
  never given to the model. A host in punycode (`xn--…`) carries a warning:
  it may be imitating another site.

What you fill in goes to the server only: it is in no transcript, and the
card keeps it just in the tab that sent it. The card is answered from any
tab and survives a reload while its run lives.

A question waits **10 minutes**; its last minute says so. Then, or when the
run is stopped, the server is told nobody answered and its tool goes on as it
sees fit; the card says it expired. Ask the assistant to try again and a new
card comes. Background subagent tasks are never asked.

## Slash commands

The composer's `/` menu lists **commands** ahead of the
[skills](web-settings.md#skills). A command is the
page's to run — it is never sent to the model. The built-in ones are few:
what a control beside the composer does in one click (the model, the
permission mode) has no command.

| Command | Does |
| --- | --- |
| `/branch` | Branches a new chat off this one |
| `/goal <goal>` | Sets a goal the assistant keeps working on until it is met. `/goal clear` drops it; `/goal` alone asks where it stands |
| `/worktree <task>` | Has the assistant make a git worktree of the repository and start a new chat on the task there, so it and this chat don't edit the same files |

A command shows only where it applies (`/branch` in a chat that can be
branched, `/worktree` in a folder on this machine where chats may open other
folders). Picking one runs it.
A command wins over a skill of the same name. Your own page can
[add commands](web-extensions.md#commands).

### Worktrees

Two chats in one folder edit the same files. `/worktree fix the login
redirect` gives the task a checkout of its own: the assistant runs
`git worktree add` — a new branch `lovia/<name>` from the current `HEAD`, in
`<repository>.worktrees/<name>` beside the repository — and starts a new chat
there. The folder joins the sidebar like any other: open more chats in it,
point a scheduled run at it.

- **You approve what it does.** The git command asks like any shell command,
  and starting a chat in another folder asks once ("always allow in this
  chat" is offered). In Full access neither asks.
- **Only committed files come along.** Uncommitted changes, ignored files
  such as `.env`, and installed dependencies stay in the original folder; the
  new chat is told so. Ask it to copy or install what it needs.
- **Getting the work back, and cleaning up, is git.** Ask the assistant to
  merge the branch or open a pull request, and to remove the worktree when
  you are done (`git worktree remove`) — lovia keeps no record of worktrees
  and deletes none. "Remove" on the sidebar folder only takes it off the list.
- Memory, approvals and project MCP switches are kept per folder, so a
  worktree starts with none of the original folder's.

The command is a prompt, so the assistant can also be asked in your own
words, and a remote folder or a read-only chat gets an explanation instead of
a worktree.

### Goals

`/goal every test under tests/ passes` asks the assistant to record the goal
and work until it holds. From then on, each time it tries to finish with the
goal still open, its answer is sent back to it — you see the reminder in the
chat — until it marks the goal **complete** (saying on what evidence),
**blocked** (saying what it needs from you) or **cancelled**.

- **Write a goal that can be checked**: "the build is green and `ruff check`
  is clean", not "tidy things up". The assistant judges completion itself.
- **The goal belongs to the chat.** It holds across your later messages, a
  run you continue after a stop or a limit, a restart, and a branch of the
  chat. A side question gets its answer, then the work goes on.
- **It waits for background work.** To wait for a background command or task
  that wakes the chat when it ends, the assistant marks the goal **waiting**:
  its answer then stands instead of being sent back again and again. When the
  work ends, or you write, the goal is active again. A waiting goal with
  nothing running in the background is sent back like an active one.
- **It is bounded.** An answer is sent back at most 15 times a run; after
  that it stands and the goal waits for your next message. The turn limit
  ([`assistant.max_turns`](web-settings.md#the-assistant)) and your Stop button apply as ever.
- **Only your messages drive it.** A scheduled run in the chat, and a
  background task the chat forks, are not held to the goal.

## Branching a chat

**Branch in new chat**, on any finished reply, starts a new chat with
everything up to and including that reply, so you can take the conversation in
another direction from there. Branching from the last reply copies the whole
chat. A reply followed by a Run still in progress gets the action once that Run
has finished. A branch copies what the server holds at that moment. The original
is left untouched, the new chat links back to it, and deleting one leaves the
other.

A branch copies the conversation, not the workspace: files written since the
branch point stay as they are now.

Ask the agent to do something "in a new chat" and it can start one itself
(`start_session`). Its card opens the new chat, which starts with none of
this conversation and links back to the chat that started it. Ask for it "in
`~/projects/api`" and the new chat works in that folder, which joins the
sidebar; outside Full access you approve that once.

The assistant can also answer questions about the app itself — which
workspaces you have, what an earlier chat settled, which model or mode this
chat runs on — by looking them up with read-only tools
([Introspection](web-server.md#introspection)).

## Scheduled runs

**Scheduled runs** in the sidebar opens a page of the schedules
(`?view=lovia-schedules`): active, paused, and ended (folded away), each with
its name, when it runs next, its last outcome, and a pause switch. A schedule
opens its own page with the instruction, its settings, and the run history —
each run links to its chat; a fire skipped because the previous run was still
going is listed too, with why.

**New schedule** (or one of the examples on an empty page) opens a form: a
name, the instruction, and when — **Once**, **Daily** (weekdays and a time),
**Interval**, or a raw **Cron** expression — with the next three times shown
before you save. Where a chat may pick a folder and permission mode, so may a
schedule; its fires run unattended, so anything that needs approval is denied
after the approval timeout. A stop condition and limits sit under the fold.
Cron times follow the server's clock; the form says so when yours differs.

A chat can also set one up: ask "every weekday at 9, summarize…" and approve
the `schedule_run` call. Its runs then continue that chat (unless you ask for
a new chat each time), which shows its schedules in the top bar. A chat a schedule's run created carries a clock in the sidebar and links
back to its schedule.

## Background subagents

`lovia web` enables [background subagents](multi-agent.md#background-subagents)
by default; turn them off in **Settings → Assistant**. A default child keeps Skills,
Todo, Tools, and Workspace, but omits Scheduling, Introspection, Memory, and
Subagents, so it cannot spawn recursively.

The assistant can also **fork** itself: a spawn with `context="fork"` starts
the assistant on the chat's conversation as it stood before the spawning turn,
then the task. The task's chat holds a copy of that conversation, shown as
ordinary messages (charts and tables included), with the task below it. A
fork runs on the model of the run that spawned it and keeps every tool, but is
refused the Subagents tools, the Scheduling tools (`start_session`
too), memory writes, `ask_human` and `show_chart` / `show_table` /
`show_html` — on every leg of the task, follow-ups and resumes included.
Its runs are recorded under source `subagent:<session>:fork`. The fork's Files
panel lists what the parent chat changed too, and a task card it inherited
finds no task there.

With more than one model configured, a spawn can also pick the task's model
(fresh or fork) from those in **Settings → Models**. The assistant sees each
by its ID, with its model string, which is the default, and its note, and
which one its own run is on. Its
display name is not sent, but mind the ID: Settings makes a new model's ID
from its name. The choice follows as models are added, edited
or removed. The pick is recorded on the task's chat, like a
model you pick for a chat: every leg of the task, follow-ups and resumes
included, runs on it, whatever the parent chat or the default switches to.

A custom Agent must attach the `Subagents` Plugin. `create_app()` wires a
Plugin using its default execution mode into Web supervision; disable that with
`create_app(..., wire_subagents=False)`.

Each background task has an independent Session. When it completes, its report
enters the parent's next Turn if the parent Run is active; otherwise the server
starts a Run to process the report. The browser does not need to remain online.
If the parent chat's last Run was stopped, the report is only kept in the chat
and starts nothing — you said stop; the model reads it with your next message.
A report shows as a collapsed card, not as a message of yours: ↑/↓ recall skips
it and it has no edit button. A running task's `send_to_parent` message reaches
the chat the same way (a run it starts is recorded under
`subagent-message:<task>`) and shows as a card headed *Task message*,
with the task's title and *View task*; it marks no outcome, since the task goes on.

A task is not owned by the parent Run, so stopping the parent does not stop the
task — the stop notice says which tasks still run and offers **Stop them too**
(a stopped task sends no report). Editing a message or regenerating a reply
stops the tasks the replaced turns spawned, with no report, and leaves their
chats to read; tasks from earlier turns go on;
deleting the parent chat stops its tasks and deletes them with it. A task's approval pauses it like any other run: the chat that spawned it keeps waiting on it, and answering the card (in the task's chat or the parent's tray) lets it finish. A task cut off by a limit or a failure reports that to the parent; its chat keeps what it did, and the assistant can continue it from there with a follow-up. A server shutdown stops tasks rather than pausing them, and unfinished tasks are not
resumed after a server restart: their chats keep what was done.

A task's approval card shows in the chat that spawned it too, above the
composer, under the task's name with a link to open it; answering either copy
settles both. Tasks run in the chat's permission mode and share its "always
allow" grants.

## Follow-up suggestions

The assistant may end an answer with a few questions you might ask next,
drawn as chips: click one to send it as your next message. They are part of
the answer itself, written by the same model in the same call. Turn them off
in **Settings → Assistant**; it takes effect from the next message. They are
opt-in for a custom Agent served through `create_app()`; see
[Web server](web-server.md#follow-up-suggestions).

## Voice input

Dictate a message instead of typing it. Off until you choose a transcription
service in **Settings → Voice input**; then a microphone appears in the
composer.

| Action | Result |
| --- | --- |
| Click the microphone, or press Ctrl+M | Start recording; Ctrl+M again finishes |
| Hold the microphone or Ctrl+M | Talk, then let go to finish |
| ✓, or the send key | Transcribe and put the text at the caret, to review |
| ↑ | Transcribe and send |
| ✕, or Esc | Cancel; **Restore** brings the take back for 5 seconds |

While a take records, the composer's own send key means ✓, never "send": text
in the composer can be undone, a sent message cannot. The composer stays
typeable throughout, and Stop stays where it is during a run.

A take runs up to five minutes — less where the service's own limit is
shorter, like DeepSeek's two — and is transcribed as a whole when it ends.
Switching to another chat ends it; its text is added to the draft of the chat
it began in. If the microphone goes away mid-take, what was recorded is
transcribed.

In Settings, **Connection** borrows the endpoint and key of a model you
already configured (OpenAI-compatible ones are listed), or takes an address
and key of its own. The address is an API root (`https://api.openai.com/v1`)
or the transcription endpoint's full address
(`https://api.deepseek.com/v1/tools/asr`): one with no path, or a path ending
in a version or `/openai`, is a root, and anything else is used as it is. Then name a
transcription model — `gpt-transcribe`, `whisper-large-v3-turbo` — and, if you
mix languages in one sentence, the main language. DeepSeek is the shortest
setup: borrow its chat connection and leave the model empty. **Try a sentence** checks the microphone, key, model and language
together.

Good to know:

- Recordings go to the service you chose and may be billed. lovia keeps none:
  not on disk, not in the chat.
- Browsers allow the microphone only on HTTPS or `localhost`. On a plain-HTTP
  LAN address the button says so when clicked.
- Behind a reverse proxy, a long take needs room: see
  [Deployment](deployment.md#serving-safely).
- An unsent take is lost on reload; the page asks before leaving.

Voice input is experimental: the HTTP route and Python names behind it may
still change (see [Web server](web-server.md#voice-input)).

## Run and connection boundaries

Runs are managed by the server. Refreshing or closing the page does not cancel
a Run, and reconnecting resumes from server state. Explicitly stopping a Run
still preserves completed Turns in the Session. Stop ends a reply the model is
still writing at once: the chat keeps what was on screen, and the request to
the model is closed. It also ends a tool call that is still running (a
command's process is killed); its card says Stopped, and the Agent is told its
outcome is unknown.

A graceful server shutdown retains the main Run's Checkpoint so it can resume
after restart. Process-local approval and SSE subscription state is not
restored, nor are Shell background processes or background subagents.

A Run stopped by the turn limit, a budget, or a model or network failure stays
the chat's Run: the chat says why it stopped, and your next message — "go on",
or anything else — continues it where it stopped, with its plan and its work,
and with the limits counted afresh. Opening the chat doesn't restart it on its
own. A background task's report continues a Run that a failure stopped; one
stopped by the turn limit or a budget is yours to continue, so the report waits
and is read with your next message. A scheduled fire into the chat is skipped
(its history says why) rather than starting over it.

A message sent while a Run is active does one of two things, decided per message:

- **Steer** (the send key or button): the message joins the Run at its next
  Turn — after the tool call under way, or once the reply being written ends.
  It shows muted in the chat until the Run reads it, and can be withdrawn
  until then. **Send now**, under the last steer still waiting, has the Run
  read them at once: the tool calls under way are cut — a command is stopped,
  and its card says so, since part of it may have run — and one waiting for
  approval is not run. If the Run finishes first, it starts the next Run, in order. A
  steer that gets no answer (e.g. the network dropped) may have landed, so it
  is never resent on its own: it waits at the head of the queue, paused, for
  you to check the chat. A steer the Run never read because you stopped it, or
  it failed, leaves the chat for the head of the queue too, paused, to send,
  edit or withdraw.
- **Send when done** (⌥/Alt+Enter): the message waits above the composer and
  is sent as its own Run once the active Run has *completed*. Several go one at
  a time, each after the previous one's Run completes. A Run that fails or is
  stopped holds them; **Send** or withdrawing the message moves on. **Steer**
  on one sends it into the active Run instead; if the Run finishes first, it
  returns to the head of the queue. These messages are held by the browser
  tab: they go only while their chat is open there, and a reload drops them.

Attachments can be added while a Run is active: they go with the message,
steered or sent when done. Send waits for any upload still in progress. A
message waiting above the composer can also go back to it for editing — text
and attachments, when the composer and its tray are empty — or be withdrawn.

## Charts, tables and pages

The assistant can answer with an interactive chart (`show_chart`, any Apache
ECharts series type), a sortable table (`show_table`) or a small sandboxed page
(`show_html`), each with a toolbar to download it or open it full screen.
[Built-in components](web-extensions.md#charts) covers what each draws, and how
your own tools produce them.

## See also

- [Files and changes](web-files.md) — attachments, the Changes and Files tabs, undo
- [Settings and CLI](web-settings.md) — models, skills, MCP, extensions, CLI options
- [Web server](web-server.md) — Python API, lifecycle, and scheduling
- [HTTP API](http-api.md) — build a different front end
- [Tools: approval](tools.md#tool-approval) — approval flow and fail-closed behavior
- Example: [`26_web_serve.py`](../../examples/26_web_serve.py)
