# Web UI

The bundled Web UI is a local chat application for using a lovia Agent or
validating one before building a custom front end.

## Start in one command

```bash
pip install "lovia[web]"
lovia web
```

The first start opens your browser, paired, and you configure one model. From
then on `http://127.0.0.1:5683` is enough, a bookmark too; later starts open
nothing. Another browser pairs through a link from Settings → General. Later,
`lovia web --check` validates the configuration and probes the endpoint without
starting the server.

Everything the server keeps lives in one directory, lovia's **home** —
`~/.lovia` unless `--home DIR` names another. Nothing is read from the
directory the server was started in, which only decides where new chats work:

| In the home | What |
| --- | --- |
| `config.json` | Models, web search, global skill directories, MCP servers, and the [assistant's settings](#the-assistant) |
| `lovia.db` | Chat history (`--db FILE` puts it elsewhere) |
| `lovia.db.originals/` | Beside the chat history: what each file held before the assistant first wrote it in a message — copies, files outside the workspace included. A chat's go after 30 days without activity; no agent tool may open them |
| `memory/` | Long-term memory: notes about you, and per-project notes and history under `scopes/` |
| `workspace/` | Where chats that belong to no project work |

Separate setups — a test instance, unrelated clients — each take their own
`--home`. The home is owner-only on platforms with Unix permissions and holds
a `*` `.gitignore`, so a home inside a repository is never committed. It must
be lovia's own directory: a repository's root, or a directory whose
`.gitignore` doesn't ignore everything, is refused before anything is written.

Before 0.9.179 a `./.lovia/config.json` in the launch directory replaced the
user's file, a `./.lovia/lovia.db` there was kept in use, and memory defaulted
to `./.lovia/memory`. None of that is read now; `lovia web --home ./.lovia`
runs exactly as such a launch did, and the server logs this when it finds a
`./.lovia/config.json` or `./.lovia/lovia.db` without `--home` (the latter
also with how to move those chats into the home instead).

The default Agent includes Todo, Memory, time and HTTP Tools, web search,
scheduling, and a coding-mode Workspace rooted at the current directory. From
the directory each chat works in, on every run, it reads:

- `AGENTS.md` as Agent instructions — see [below](#project-instructions);
- `.agents/skills` as the project's own skills, ahead of the global skill
  directories (`~/.agents/skills` by default; Settings → Skills).

So a chat in another project follows that project's `AGENTS.md` and skills.

Web search asks a hosted search service over MCP, picked in **Settings → Web
search**: Auto (the default), Parallel, Exa or Tavily — each answers without
an API key within a free allowance; with a key (under Advanced), searches run on
your account with that service and may be billed by it — or Off. Auto asks
Parallel, and Exa then Tavily only when the one before can't be reached (a
network that blocks it, say); an answer, a spent allowance included, is never
passed on to another service, and the one that answered goes first for the next
ten minutes. Search's proxy route follows Settings → General → System proxy
unless Advanced sets its own.
A pick is saved as it is made and tested at once, spending no search; the page
says where your searches go and, under Auto, which service answers. The tool
keeps one shape whichever service answers, and connects only when the model
searches, so a message that doesn't search pays nothing for it. Some proxy
exits are refused Exa's keyless allowance; go direct or give it a key. Any other
search server can be added in Settings → MCP (and this one set to Off).

Default features can make model calls outside the main Run. Titles use a
separate call, and so does a `recall` into past conversations (Memory calls a
model nowhere else). Turn memory off in **Settings → Assistant**, and assign
auxiliary work to a cheaper model or turn it **Off** in **Settings → Models**
(a chat then keeps its first message as its title). See
[Memory](memory.md#sharp-edges) for the full cost boundary.

!!! danger "Local use by default"

    On loopback `127.0.0.1` each browser pairs once, the first through the
    link the first start opens, and a script uses a token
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

## Models and switching

Model profiles are stored in `config.json` and edited in **Settings →
Models**; the web-search service has its own page, **Settings → Web search**. Connection testing makes a real
request to check reachability, authentication, the model list, and the reported
context window. A model ID can still be entered when the endpoint does not
advertise it.

API keys are write-only: the server returns only whether a key is set and a
masked hint, never the complete value. Configuration updates are validated as
a whole, written atomically, and applied without a restart.

Each chat runs on its own model. The model chip in the composer picks it — for
a new chat before the first message, for an open chat from its **next
message**; a reply in progress finishes on the model it started with. Switching
mid-chat is allowed because the transcript is provider-neutral, but the
provider's prompt cache starts over. Settings → Models (**Make default**) sets
the model a chat uses until it picks one: new chats, chats that never picked,
and chats whose model has since been deleted. Chats a schedule opens run on the
default, and so does a background subagent unless its spawn picked a model; a
fork runs on the model of the run that spawned it, or the one its spawn
picked. Vision and auxiliary
work (titles) can be assigned to separate profiles.

**Note for the assistant** (optional, one line, at most 200 characters) says
what a model is good for: "fast and cheap; good for searches and summaries".
With more than one model configured, the assistant reads it where it picks a
[background subagent's](#background-subagents) model; it has no other effect.

**System proxy** (Advanced) decides whether requests to that model go
through the proxy configured on the machine: **Default** follows Settings →
General → System proxy, **Direct** ignores it, **Use proxy** goes through it —
`HTTP(S)_PROXY`, else the OS proxy — with hosts in its bypass list and this
machine direct, as a browser routes them.
**Test** uses the setting as the form has it, and a failed test or chat says
when a proxy was skipped or in the way.

**Extra request fields** (Advanced) is a JSON object merged verbatim into every
request to that endpoint — the provider's
[`extra_body`](providers.md#extra_body-connection-scoped-fields). It is how
reasoning gets configured, in the endpoint's own dialect, since one
OpenAI-compatible flavor hides many: `{"reasoning_effort": "medium"}` for
OpenAI, DeepSeek, Qwen 3.8 and vLLM; `{"chat_template_kwargs":
{"enable_thinking": false}}` for a vLLM/SGLang-served Qwen or GLM;
`{"thinking": {"type": "disabled"}}` for the DeepSeek and Z.ai APIs;
`{"output_config": {"effort": "medium"}}` for Anthropic. A `null` value removes
a field the adapter would send (`{"stream_options": null}` for gateways that
reject it). Nothing is translated, and the endpoint decides what it accepts —
an official API rejects unknown fields on the next message, while vLLM may
ignore them silently; the thinking trace in the chat is the real check. The
chips under the editor insert these shapes; they claim nothing about the model.

Every call through the profile carries the fields — the main reply, background
subagents, compaction summaries, and, for a profile assigned the vision or aux
role, image descriptions or titles. A second parameter set on the
same endpoint is a second profile: **Duplicate** copies one server-side (key
included, since the page never holds it), so "thinking off for titles" is a
copy with `enable_thinking: false` assigned to the aux role. Thinking models
need output room: set **Max output tokens** under the profile's advanced
fields (a `max_tokens` in the extra fields wins over it). It caps every
reply the profile's model writes — chat, background subagents, history
summaries, titles and image descriptions — so keep it roomy; the
context policy's output reserve does not follow it.

The search service, its keys, and skill directories also live in
`config.json`. Model connections, additional profiles, role assignments,
search, and skills have no CLI flags; use Settings or maintain the file
directly.

## Skills

Skills load from three places; each skill is a subdirectory with a `SKILL.md`
(see [Skills](skills.md)):

- **The project's own** `.agents/skills`, in the root of the directory a chat
  works in. It is a convention, like `AGENTS.md`, not a setting: it loads in
  every chat there, and wins on a duplicate skill name. A chat on a remote
  workspace does not get its project's skills yet.
- **The global directories**, managed in Settings → Skills — an ordered list
  of absolute or `~` paths, the same for every chat; on duplicate names the
  earlier one wins. It defaults to `~/.agents/skills`; remove it to disable
  it, or add any other directory. A relative entry is refused, since it
  would name a different directory in every chat (an old `.agents/skills`
  entry in a saved file is dropped: it loads anyway).
- **The installed [extensions'](#extensions-beta)** own directories, last,
  in extension-id order: on a duplicate name the project's and the global
  directories' win.

A chat on a remote workspace loads the global skills from the server's disk,
while its tools run on the host, so a skill's files are out of their reach:
the chat's skill rules tell the model to read them with `read_skill_file`, and
to copy a bundled script onto the host before running it (#824).

The pane lists the global directories, with what each contributes —
discovered skills, parse problems, shadowed duplicates — and then each
extension's, under its name and without **Remove** (it goes with the
extension, in Settings → Extensions). A directory that does not exist is
simply skipped, so a stale entry never prevents the server from starting.
Changing the list applies immediately; adding a skill inside an
already-listed directory needs no action at all. Nothing else loads from
lovia's [extension directories](#extensions-beta), judged where links lead: a
directory there is marked as not used, and a skill that links there —
including one in an extension's own directory that links out of it — is
listed as a problem.

Type `/` at the very start of the composer and it lists the skills this chat
can use, filtered as you type; ↑/↓ move, Enter or Tab inserts `/name `, Esc
closes. The list is exactly what the chat's run loads — the project's skills
and duplicate-name precedence included; a remote
chat lists only the global directories'. The message goes out as typed, and
the model loads the skill by the [`/name` rule](skills.md#calling-a-skill-by-name).
A `/` later in the message or on a later line opens nothing, since the model
only honours the one that starts it.

### Slash commands

The same menu lists **commands** ahead of the skills. A command is the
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

#### Worktrees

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

#### Goals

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
  ([`assistant.max_turns`](#the-assistant)) and your Stop button apply as ever.
- **Only your messages drive it.** A scheduled run in the chat, and a
  background task the chat forks, are not held to the goal.

## The assistant

`lovia web` serves one agent, `lovia`. **Settings → Assistant** says how it
behaves in every chat: custom instructions, the permission mode a new chat
starts in and the commands it runs without asking, and four switches (web
search, memory, background subagents, follow-ups). What differs between
projects comes from the project — its [`AGENTS.md`](#project-instructions)
and `.agents/skills` — and what differs between chats is picked in the
composer (the folder and the permission mode).

- The turn and retry limits are not in Settings: set `assistant.max_turns`
  (500) and `assistant.max_retries` (5) in `config.json` and restart. The
  Assistant page shows the current values and the file's path. An edit made
  while the server runs is safe from Settings: the next save there takes the
  file in first and keeps it (a file that no longer parses refuses the save). A save
  writes a limit only where it differs from the default, so a file that
  names none follows the default as it changes. Before 0.9.353 every save
  wrote the default of its day: in such a file (`"version": 3` or lower) a
  `max_turns` of `150` or `200` reads as unset. To keep one of those two,
  set it again once the file says `"version": 4`.
- Memory is split by project (see
  [Memory scopes](memory.md#scopes)): notes about you are one list, carried
  into chats in every project; notes about a project, and recall over its
  past chats, are kept per chat directory. A chat in the **Chats** folder
  (no project) has only the first. **Settings → Memory** edits either scope, "About me" or a
  project picked from the list — starting at the open chat's folder.
  **Clear project memory** there deletes that
  project's notes and recall for good; deleting chats never clears memory. A project is its
  directory, so renaming or moving it starts a fresh one. Notes saved by
  earlier versions all stay under "About me"; move project facts by hand.
  Recall over chats from earlier versions stays at the top level, searched
  only from chats in **Chats**.

In `config.json` a missing field takes its default ([below](#settings-that-apply-without-a-restart)):

```json
{
  "version": 4,
  "assistant": {
    "instructions": "Lead with the answer.",
    "mode": "coding",
    "max_turns": 1000
  }
}
```

!!! note "Upgrading from 0.9.207 or earlier"

    Earlier versions kept these settings elsewhere: version 1 in `agent`,
    `run` and `workspace` sections, version 2 in an `agents` list (several
    agents, each with its own). Neither is converted: the assistant starts
    from the defaults, and the next save writes version 4. Models, roles,
    search, skills and MCP servers carry over. A chat stored under another
    agent carries on with `lovia`; a schedule stored under another fails,
    naming it, until it is recreated.

## MCP servers

**Settings → MCP** lists the [MCP](mcp.md) servers whose tools chats can
use. Add servers
by pasting the `mcpServers` JSON other clients use; several at once is fine:

```json
{
  "mcpServers": {
    "filesystem": {
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-filesystem", "/path/to/dir"],
      "env": { "SOME_TOKEN": "…" }
    },
    "docs": {
      "type": "http",
      "url": "https://example.com/mcp",
      "headers": { "Authorization": "Bearer …" }
    }
  }
}
```

A server is a `command` run on the lovia web host (stdio) — for a remote
chat too — or a `url` (streamable HTTP; SSE is not supported). Its name
prefixes its tools (`docs__search`), so it is letters, digits, `-` and `_`.
When two servers spell the same tool name (`a`'s `b__c` and `a__b`'s `c`),
the later one's tool is left out. A command may name the directory it
starts in (`cwd`). `"disabled": true` saves it switched off. Other keys are
ignored.

With one server in the editor, two **options** sit under it; picking one
rewrites its key in the JSON, and writing the key by hand works the same:

- **Tool definitions**: "Load all" (the default) sends every tool's
  definition to the model each time; "On demand" (`"defer": true`) lists
  only the tool names in the prompt, and the model looks a definition up
  with `search_mcp_tools` before calling it through `call_mcp_tool`. For
  servers with many tools: each run still lists them — what it
  saves is the definitions of the tools it doesn't use. Approvals and
  "always allow" count per tool, as for a direct call.
- **System proxy** (a url only): "Use proxy" / "Direct" (`"trustEnv": true`
  / `false`) sends it through the system proxy or not, whatever Settings →
  General says for the rest; "Default" leaves the key out. A failed
  connection says when a proxy was skipped or in the way.

- **A chat keeps its connections.** A chat's first message starts the
  servers, all at once, and they stay running for its next ones — so a
  browser server keeps its pages and logins through the chat, and only the
  first message waits for an `npx` server to start. Each chat has its own;
  nothing is shared between chats. They close 10 minutes after the chat's
  last run, when the chat is deleted, and when lovia web stops; a server
  edited, removed or turned off closes at the chat's next message, and one
  that stopped answering is started again then. A background task closes
  its own as it ends.
- **Every tool call asks first**, except in **Full access**: View only and
  Edit in workspace govern files and the shell, not what an MCP tool does to an
  outside system, while a Full access shell already reaches those systems
  unasked (`curl`, `gh`), so a prompt there would protect nothing. The card
  offers **Always allow in this chat** for that tool, as for a command.
- **No replays.** A call whose connection drops fails; the server may still
  have done it, and the error says so instead of trying again.
- **An image a tool returns is shown.** A browser server's screenshot appears
  on its tool card and [reaches the model as an image](mcp.md#how-mcp-tools-behave).
- **A server that can't be reached is skipped.** It has 30 seconds to start
  and list its tools; past that, or on any error, the run goes on without
  it, the chat shows which server did not connect and why, and the model is
  told.
- **Each row shows the last connection** — from a run or the **Test**
  button: its outcome, when, and the tools it listed. Testing runs the
  server's command now; saving tests the servers just saved. This is kept
  in memory, so a restart starts every row at "not connected yet".
- **Secrets stay hidden until asked for.** `env` and `headers` values come
  back masked (`ghp…a1b2`). In the editor, a masked value left as it is
  keeps what is saved, an emptied one is removed, a new one replaces it; a
  masked value that matches nothing saved is refused. **Show secrets** puts
  the saved values in the editor to read or copy (fetched only then, from a
  local origin or with the token), and **Hide secrets** masks them again.
  `command`, `args` and `url` are shown as written, so a token belongs in
  `env` or `headers`, not in an argument or the URL's query.

MCP support comes with the `web` extra. Servers are saved in `config.json` as `mcp`.
Background subagent tasks don't get MCP tools: no one is there to approve
their calls.

### A project's own servers

A chat also reads `.mcp.json` in the root of the directory it works in — the
file other clients read, checked in with the project:

```json
{
  "mcpServers": {
    "db": {
      "command": "npx",
      "args": ["-y", "@example/db-mcp"],
      "env": { "DSN": "${APP_DSN}" }
    }
  }
}
```

It is a convention, like `AGENTS.md` and `.agents/skills`, not a setting:
lovia reads the file and never writes it. But it names commands to run and
it arrives with the repository, so **a server in it stays off until you turn
it on**:

- Settings → MCP has two scopes. **One project** lists that project's
  servers: the ones its `.mcp.json` names under **Came with the project**,
  each as written with a switch, then the ones you added.
- While any is undecided, a line over the composer says so, and **Review**
  opens that page. The chat runs meanwhile, without those servers — nothing
  waits on the answer.
- The decision is kept in lovia's home (`mcp-projects.json`), per project
  directory, never in the project: a repository can't approve itself.
- It holds for the entry as it was written. An edited entry — after a pull,
  or because the agent changed the file — is undecided again.
- `${VAR}` and `${VAR:-default}` in `command`, `args`, `env`, `url` and
  `headers` are filled from the server's environment when a run starts, so
  secrets stay out of the file. An entry naming a variable that is not set
  (and has no default) is not started, and the page says which.
- A command starts in the project directory, or in the entry's `cwd` taken
  relative to it. A server with the same name as one in Settings is used
  instead of it. An entry with `"disabled": true` is listed but can't be
  turned on.
- The decision is yours: the agent's file tools can't open
  `mcp-projects.json`, and a shell command that names it is refused, in
  every permission mode — the same guard as for `config.json`. (Full access
  still runs any program unasked; that mode trusts the agent with the
  machine.)
- Scheduled runs use what is turned on, like any other run. A chat on
  another machine (a [remote workspace](#workspaces)) does not read the
  file.

Once on, its tools behave like any MCP tool's: they ask before each call
except in Full access.

### Servers for one project

In the **One project** scope the servers you added are listed too, each with
a switch for *this project*:

- A server that is off for all projects can be on here, and one that is on
  can be off here. Other projects, and the **All projects** scope, stay as
  they are.
- **Add to this project** adds a server for this project alone: saved with
  the others in `config.json`, switched off, and turned on here — nothing
  is written into the project. Under **All projects** it reads "In 1 project
  only".
- A project that says nothing follows the server's own switch, including
  later changes to it.
- These are your own entries, so there is nothing to approve; the record is
  the same `mcp-projects.json`.
- A chat on another machine has these switches too: the servers still run on
  the lovia web host. A chat in **Chats** (no project) follows **All projects**.
- Fewer servers on means fewer tools in every request of the project's
  chats — each server's tools are sent to the model whether or not they are
  used.

## Extensions (beta)

!!! warning "Beta"

    How extensions are written, installed and run may still change before
    1.0; [Stability](stability.md#covered) lists the names 1.0 keeps.

An extension is a Python package that adds to `lovia web`: pages in the
sidebar, tools for the assistant, or a connection to a chat app (Telegram,
Slack, Feishu…) so you can talk to the assistant from there. **Settings →
Extensions** installs one from any of these:

| Source | Example |
| --- | --- |
| A GitHub repository, its default branch or a ref | `https://github.com/owner/repo`, `…/repo@v1.0` |
| A folder of one, as the browser shows it | `https://github.com/owner/repo/tree/main/extensions/notes` |
| A PyPI name | `lovia-telegram` |
| A path on the machine `lovia web` runs on | a project folder, a `.zip` / `.tar.gz`, a `.whl` |
| Anything else pip takes as one requirement | `git+ssh://git@github.com/owner/private.git` |

Below the installed ones, **Official extensions** lists those from
[lovia-extensions](https://github.com/cymoo/lovia-extensions) not installed
yet — to-dos, bookmarks, usage, phone notifications, themes, WeChat, Telegram,
a game — each with **Install**, which takes the same steps as a source typed
in. The list is that repository's `catalog.json`, which the server fetches
when the tab opens (through lovia's proxy settings) and keeps for a day;
where GitHub can't be reached, the section is left out. Each entry installs
from PyPI, by its package's name. An installed row says what it is — an official one in the
catalog's words, in the page's language; any other in its package's one-line
`description` — and where it came from on hover. Installs, updates and
removals asked for together run one after another: the row at work shows a
spinner, the ones waiting their turn say so, and the rest of the tab stays in
use.

- **It runs as lovia itself.** An extension can read your files, API keys
  and chats; there is no sandbox. The confirmation before the download shows
  exactly what will be installed — install only from sources you trust.
- **Restart to apply.** Installing, updating and removing change the disk
  only; the next start of `lovia web` loads, swaps in or drops it. **Restart
  now**, on the note that says so, has the server start again from the
  command it was started with (the same process on macOS and Linux) and
  reloads the page when it is back; chats that are running pause and continue
  after, background tasks stop. A server that doesn't come back says why in
  its terminal. Each extension's packages go in `~/.lovia/extensions/<id>/`, never in lovia's own
  environment, and its own data in `data/` there, kept across updates.
- **The assistant can't reach the extensions' directory.** Whatever the
  permission mode, and in a `--home` of your own too, its tools neither read
  nor write `<home>/extensions/` (the code lovia runs at its next start, and
  data that holds tokens and keys), nor do project instructions or skills
  that lead there load. To work on an extension's code, open its source
  project instead. The rule judges the paths the agent's tools name; it is
  not a sandbox: a program a command runs, or an installed extension, still
  runs with your account's access.
- **A newer release shows on the row.** For an extension installed from PyPI
  by name, the row reads `0.2.3 → 0.2.4` with an **Update** button. PyPI is
  asked when the tab opens, at most every 8 hours; `LOVIA_UPDATE_CHECK=0`
  turns it off. One installed from a URL or a file has no release to ask
  about: **Update** in its menu installs it again from there.
- **A mirror.** Packages come from wherever the installer is set to fetch
  them: pip where lovia's environment has it, else uv (as in an environment
  `uv tool install` made). Each reads its own settings, and the variables
  `lovia web` was started with reach it. uv ignores pip's, so
  `PIP_INDEX_URL` and `PIP_EXTRA_INDEX_URL` are passed on to it, unless a
  `UV_*` index variable is set; a mirror set only in `pip.conf` isn't.
- **One that fails is skipped.** A row says why; the rest of the server, and
  the other extensions, start as usual. `lovia web --no-extensions` loads
  none and offers none to install.
- Anyone who can change Settings can install one: on loopback with no token,
  this machine's own pages; otherwise whoever holds the token. A server
  started with `--readonly` or `--no-workspace` installs and updates none;
  the ones already there still run, and can be removed.

**Writing one.** A package names a function in the `lovia.web.extensions`
entry point group — the entry point's name is the extension's id:

```toml
[project.entry-points."lovia.web.extensions"]
reading-list = "lovia_reading_list:extension"
```

The function receives an `ExtensionContext` (`data`: the extension's own
directory; `api`: an `httpx.AsyncClient` already signed in to this server's
[HTTP API](http-api.md), streams included; `model()`: a model this server is
configured with, and `events()`: what happens on it, both below) and returns an `Extension`, every field optional:

| Field | What it adds |
| --- | --- |
| `static`, `scripts` | A directory served at `/ext/<id>/static/`, and the ES modules in it the page loads — where a page calls [`lovia.registerView`](web-extensions.md#views). A view registered under the extension's own id gets **Open** in Settings → Extensions, so a page opened once in a while (a setup page) can do without a sidebar link (`nav`), or start under the sidebar's More with `nav: { pinned: false }` |
| `styles` | Stylesheets in `static`, linked in the page's head after lovia's own (extensions in id order), so a view never draws unstyled |
| `router` | A FastAPI `APIRouter` at `/ext/<id>/`, behind the same check as the API, which refuses a request before its body is read |
| `lifespan` | Runs while the server does: a chat app's connection lives here ([Chat bridges](web-bridges.md)) |
| `customize` | The agent in, the one to serve out, as [`default_app(customize=)`](web-server.md#three-ways-in): tools for the assistant and its background child alike; [`is_task_run()`](web-server.md#three-ways-in) tells a task's run. What it can't do is refused, below |
| `skills` | Skill directories in the package — a package directory, not a single-module extension — (`Path(__file__).parent / "skills"`, or `"skills"`, taken from the package's directory), each holding `<name>/SKILL.md` subdirectories: the assistant's [skills](#skills), after every other directory's |

The page's files must be in the wheel: each name in `scripts` and `styles`
is a file in `static`, and a `skills` directory is in the package, or the
extension fails to load and its row says which. A file the source has and an
install lacks is package data the build left out; see what `pyproject.toml`
ships.

`customize` adds to the agent; what lovia web rebuilds for every chat it
leaves alone. Each extension's gets lists of its own, so one that raises
half-way changes nothing, and what it returns is refused — the extension's
row says why, and the others go on — when it:

- replaces the base `instructions`, which come from Settings and the
  project's `AGENTS.md`: add a fragment with `agent.with_instructions(fn)`;
- replaces, adds or removes the workspace plugin;
- adds, removes or replaces the `Skills` plugin: ship skills with `skills`;
- gives two tools or two plugins one name: prefix yours with the
  extension's id. Settings' MCP servers are the plugin `mcp` already, so an
  `MCP(...)` of your own takes a `name=`;
- replaces an `approval_handler` an earlier extension set: an agent has one.

An extension's skills sit in its install, which the assistant's file and
shell tools can't read, so the chat's skill rules tell it to read their files
with `read_skill_file`, and to copy a bundled script into the workspace with
its file tools before running it. Only text files within that tool's size
limit copy that way, so keep what a skill bundles to those.

For a model call of the extension's own (translate, summarize, classify),
`ctx.model()` hands over the model chat titles use (Settings → Models' aux
model, else the chat model); `ctx.model("chat")` the one the assistant runs
on. It goes into a small agent of the extension's own, so no chat appears in
the sidebar, and, like titles, the call is recorded nowhere:

```python
async def summarize(text: str) -> str:
    agent = Agent(name="summary", instructions="One line.", model=ctx.model())
    return (await agent.run(text)).output
```

Call it per job, not in the function itself: it follows a model changed in
Settings without a restart, and raises `UserError` while no model is
configured.

To act on what happens on the server — a run started or finished, a chat
created, retitled or rewound — read `ctx.events()` from a task the
`lifespan` starts: the [lifecycle events](http-api.md#lifecycle-events) as
`(name, data)`, reconnecting by itself after a drop. What happened while it
was away is not sent again, so each (re)connection first yields
`("open", {})`, the moment to read what you show; a drop yields
`("close", {})`. It ends when the server stops:

```python
async def follow() -> None:
    async for name, data in ctx.events():
        if name == "open":
            await refresh()  # nothing is replayed: read what is
        elif name == "run_finished":
            await announce(data["session_id"], data["status"])
```

To look at a call before its [approval card](#approvals) goes out, give the
assistant an `approval_handler` with `customize`. `"allow"` runs that one
call, `"ask"` puts the card up as usual; it only ever approves — it never
denies, and remembers nothing:

```python
async def review(request: ApprovalRequired, run: RunContext[Any]) -> str:
    if request.call.name == "reports_preview":  # a tool you know has no side effects
        return "allow"
    return "ask"


def extension(ctx: ExtensionContext) -> Extension:
    return Extension(customize=lambda agent: agent.clone(approval_handler=review))
```

A model as the reviewer: keep the factory's `ctx` in a closure and call
`ctx.model()` on each review (the handler's `RunContext` has no `model()`),
in an agent of its own with no tools. Show it the call, why it asks and what
the user said themselves — not tool results or the assistant's words, which
are where injected text argues its own case. Write it `async def`: the 10
seconds hold only for one; it only judges — no side effects — and sets its
own timeouts on network calls.

[`examples/extensions/reading-list`](https://github.com/cymoo/lovia/tree/main/examples/extensions/reading-list)
is a whole one: the assistant saves links with a tool, a page lists them.

### Start a project

```bash
lovia web init-extension notes          # writes notes/; the id is its name
lovia web init-extension . --id notes   # or into this empty directory
```

It writes a project of its own, which needs nothing but the environment
`lovia[web]` is in: a tool (`notes_add_note`), a route (`/ext/notes/notes`)
and a page in the sidebar (`view.js`, `view.css`), its notes kept in SQLite
in `ctx.data`; a test that runs it on a real `lovia web` with a scripted
model (below); `lovia.d.ts`, which types the page's `window.lovia`; and a
README on testing, previewing and handing it over. It prints the command that
runs the tests with this very Python — the one with lovia, which a bare
`python` beside a `uv tool` or pipx install often isn't.

```text
notes/
├── pyproject.toml      the package lovia-notes, its entry point, its host extra
├── README.md
├── lovia.d.ts
├── src/lovia_notes/
│   ├── __init__.py
│   └── static/view.js, view.css
└── tests/test_extension.py
```

The id is lowercase letters and digits, words joined by single `-`, and
doesn't start with `lovia`: the package is `lovia-<id>`, the module
`lovia_<id>`, and the tool, the URLs, the view and the CSS classes all take
the id (the classes after `ext-` when it starts with a digit). A directory with anything in it is refused. After upgrading lovia,
`lovia web init-ui notes --types` refreshes `lovia.d.ts`.

### Run from source

```bash
lovia web --dev-extension ./notes --reload
```

serves the extension of a project directory (the one with its
`pyproject.toml`) straight from its source, beside the assistant you use
every day, to try it by hand. Nothing is installed.

- **The project, from source.** Read as the [test server](#testing-one)
  reads it: the package from `src/` or from beside `pyproject.toml`, its
  name, version and one entry point written there. Another copy of the
  package that would be imported instead stops the start before any of its
  code runs. Its dependencies are not installed: a missing one is named on
  its row, with how to add it to the environment lovia runs in.
- **Your settings, its own chats.** The models and Settings are the home's
  (`~/.lovia`, or `--home`): a save in Settings changes that `config.json`.
  Chats, run records and schedules go to
  `<home>/dev-extensions/_chats/lovia.db` (`--db` names another, but never
  `<home>/lovia.db` nor the file `LOVIA_DB` names, which is not read), so a
  `lovia web` already running on the home is never cut off, nor its
  schedules run twice — and its chats aren't listed here. `ctx.data` is
  `<home>/dev-extensions/<id>/`, not
  the data of an installed extension with the same id; two projects with the
  same id share it.
- **That extension alone.** No installed extension is loaded, and nothing
  of them is cleaned up. Settings → Extensions lists the project, its
  version and why it failed, if it did; it installs, updates and removes
  none, and has no Restart now. It listens on its own port, as any `lovia
  web`: give `--port` while your usual one holds the default. It listens on
  loopback only: a `--host` (or `LOVIA_HOST`) other machines reach is
  refused.
- **`--reload` restarts it** when a `.py` file or the `pyproject.toml` in the
  project changes (`--reload-dir` watches more), reading the project again;
  a restart cuts off an answer that is streaming. For JS and CSS, reload the
  page. Until a browser is paired, each restart prints a new one-time
  [pairing link](web-security.md#lovia-web-on-this-machine) (it opens
  none); a browser paired once stays paired. **It runs whatever is saved there:** whoever can write to the
  directory — a person, or an assistant working in it — can run code in
  lovia's process.
- **The function may run more than once.** Under `--reload`, the first
  process builds the app to check it and print where it runs, then each
  restart builds it again. Have the function build the `Extension` and no
  more: background work, connections and data migrations go in `lifespan`,
  which only the process that serves enters.
- Not with `--app` (or `LOVIA_APP`), nor with `--no-extensions`.

### Testing one

`lovia.web.testing.serve_extension()` serves an extension straight from its
project directory (the one with its `pyproject.toml`) on a real `lovia web`,
listening on `127.0.0.1`, with a [scripted model](testing.md) behind it.
Nothing needs installing, and it needs no pytest:

```python
from pathlib import Path

from lovia.testing import ScriptedProvider, call, text
from lovia.web.testing import serve_extension

PROJECT = Path(__file__).parents[1]  # the directory with pyproject.toml


async def test_a_note_is_kept(tmp_path: Path) -> None:
    model = ScriptedProvider([call("notes_add", {"text": "buy milk"}), text("Noted.")])
    async with serve_extension(PROJECT, model=model, root=tmp_path) as web:
        res = await web.client.post("/api/chat", json={"message": "Note: buy milk"})
        assert res.json()["output"] == "Noted."
        notes = await web.client.get("/ext/notes/notes")
        assert notes.json() == ["buy milk"]
```

- **What you get.** `web.client` is an `httpx.AsyncClient` signed in to the
  server: the [HTTP API](http-api.md) and the extension's `/ext/<id>/`,
  streams included. `web.url` is its address, for a browser; pass your own
  `token=` to sign a page in with `?token=`. `web.workspace` is where the
  assistant works, `web.data` the extension's `ctx.data`.
- **The project, from source.** The package is imported from `src/` or from
  beside `pyproject.toml`, which names it, its version and its one entry
  point. Another copy of it that would be imported instead (an earlier
  install, say) stops the test before any of its code runs. So does a
  namespace package (no `__init__.py`) when another part of it is installed
  elsewhere.
- **One model for every call.** `model` answers the assistant, a chat that
  picks another model, and `ctx.model()`. Chats get no generated title, so
  every turn of the script is the chat's. Without `model`, a run fails at its
  first model call: enough to test pages and routes.
- **Its own home, offline.** The server reads nothing of this machine's
  lovia: not its home, its installed extensions, its global skills or its
  models, and it asks nothing online. Outbound calls of the extension's own
  are yours to replace.
- **A restart.** `root` (a temporary directory by default, removed at the
  end) holds the home and the workspace; enter again with the same `root`
  and the server starts again with what the last one left. `prepare(data)`
  runs before the extension's function, to put in place what it reads at
  start (an account, say).
- **Failures raise.** An extension that doesn't load, mount, customize the
  assistant or enter its lifespan raises `UserError` on entry, naming the
  stage, with the cause chained.
- One such server per process at a time: entering a second while one runs
  raises `UserError`. `unittest.IsolatedAsyncioTestCase`
  runs it as well as pytest does.

### Declare the lovia version

An extension names the lovia it runs on in an extra called `host`, one
requirement on `lovia` (or `lovia[web]`) with a version range:

```toml
[project]
dependencies = []  # what lovia lacks, and only that

[project.optional-dependencies]
host = ["lovia[web]>=0.9.491"]
```

- **Checked before it is kept and before it is imported.** An install or
  update checks what the installer staged before anything is replaced; each
  start, and a test or preview from source, check before importing it. One
  outside the range is refused, saying the range, this lovia and what to do.
  Installing a project directory or an sdist builds it first, so its build
  backend has run by the time of the check. A
  failed update leaves the installed release and its `data/` as they were; a
  start after lovia changed shows the row as an error and starts the rest. A
  prerelease of lovia counts as in a range it falls in.
- **Never installed with it.** No install asks for the extra, so it never
  brings a lovia of its own: lovia, and what it brings (`fastapi`, `httpx`,
  `pydantic`…), come from the `lovia web` that loads it. Put in
  `dependencies` only what lovia lacks. An install that puts a lovia beside
  the extension anyway — one in `dependencies`, or a dependency's — is
  refused. In a development environment of the extension's own,
  `pip install -e ".[host]"` gets that lovia.
- **A lower bound.** `init-extension` writes the lovia it was made with;
  lower it once the tests pass on an older one. An upper bound such as `<1`
  turns the extension off on that release's first day: add one only for a
  release you know it breaks on.
- **Only this shape.** A `host` extra holds one entry, `lovia` or
  `lovia[web]` with a range: an empty one, a URL, no range, or another
  package beside it is refused, and an entry with a marker (`; python_version
  …`) doesn't count as that one. An extension without a `host` extra is not
  checked. Nor is any by a lovia from before the convention, which doesn't
  know it.

### In an app of your own

[`default_app()`](web-server.md#three-ways-in) loads no extension by
itself; `lovia web` loads them around it. An app of your own that serves it
takes the same three steps:

```python
from lovia.web import default_app
from lovia.web.extensions import Extensions, api_base_url

HOME = "~/.lovia"
extensions = Extensions(HOME, base_url=api_base_url("127.0.0.1", 8000)).load()
app = default_app(**extensions.app_options(), home=HOME)
extensions.mount(app)  # then serve app on 127.0.0.1:8000
```

- `base_url` is where the server listens: `ctx.api` calls it. With a token,
  give both the same one: `Extensions(…, token=TOKEN)`, `default_app(…,
  token=TOKEN)`.
- `app_options()` is `default_app`'s `ui`, `lifespan`, `customize` and
  `extension_skills` (the skill directories they ship). To pass your own
  `ui`, `lifespan` or `customize` as well, combine yours with those.
- Settings → Extensions works as in `lovia web`, without **Restart now**:
  after an install, update or removal, restart the server yourself.
  `readonly=True` or `workspace=None` installs and updates none, as
  `--readonly` and `--no-workspace` do. The home is the one `lovia web` uses
  by default, so what it installed there loads here too.

## Serve your own Agent

Create `app.py`:

```python
from lovia import Agent

assistant = Agent(
    name="assistant",
    instructions="Answer clearly and use tools when they improve accuracy.",
    model="<model>",
)
```

Then run:

```bash
lovia web --app app:assistant
```

`--app MODULE:ATTR` accepts one Agent, a `{name: agent}` mapping, or an app
built with `create_app()` (or a zero-argument factory returning any of them).
An app is served as built — your own auth, storage, and UI options — with the
CLI still handling host, port, logging, and the startup banner; options it
would otherwise pass to `create_app()` (`--token`, `--db`, `--title`, …) are
ignored with a warning. For Python deployment and ASGI integration, see
[Web server](web-server.md).

To keep everything on this page and add to it — a tool, a plugin, your own
auth — build the same app in code with
[`default_app()`](web-server.md#three-ways-in) and serve that. To serve your
own Agent but let the people using it pick and configure the models here,
build it with no model and pass
[`create_app(agent, settings_dir=...)`](web-server.md#models-from-settings).

The interface renders GitHub-flavored Markdown, highlighted code, Mermaid, and
inline images. The default Agent is told about these capabilities; a custom
Agent is not. Add `SURFACE_NOTE` when you want the model to use them deliberately:

```python
from lovia.web import SURFACE_NOTE

assistant = Agent(
    name="assistant",
    instructions="Answer clearly.\n\n" + SURFACE_NOTE,
    model="<model>",
)
```

## Images and files

An attachment belongs to its chat, not to the project: it is saved in the
chat's own folder beside the chat history — `attachments/<id>/` next to the
database, so `~/.lovia/attachments/` for `lovia web` — and never in the
Workspace, so a Git repository stays clean. The message names each file by its
absolute path, which the chat's runs may read; the Agent therefore opens a
file with Workspace Tools even when the model cannot consume it directly, and
copies one into the Workspace when you ask it to. Writing there is denied in
every permission mode — to the file tools and to a shell redirection (`>`).
Like every path rule it is a guard, not a sandbox: a shell command that
rewrites a file itself (`sed -i`, `rm`) is judged by its words, which read as
reads; only a sandboxed executor makes the folder truly read-only. A chat
working on a remote host reads a copy the host keeps outside the workspace
too — under its temp directory, in a folder only that account may enter
(`/tmp/lovia-<uid>/attachments/` on Linux) — with the same rules. The copies
are a cache: each run and each message puts back whatever the host lost, and
the system's temp cleaning removes them; deleting the chat removes only the
original here.
Without a workspace (`--no-workspace`, or an agent built without one) there
are no file tools to read with, so an agent takes images only — PNG, JPEG,
GIF or WebP — and only when its model can see them: they go to the model
inline, and the composer offers nothing else.

Forks and a chat's tasks share its folder, so a fork still shows the
attachments its history mentions after the source is deleted. The folder goes
when the last chat using it is deleted; a draft's uploads that were never sent
are removed after a day. Databases side by side (`create_app`'s
`.lovia/<agent>.db`) share `attachments/`, and each removes only the folders
its own chats use or it made: a `.lovia-owner` file inside says which. An
unused folder from before 0.9.287 has none, and stays.

A Markdown image whose path is workspace-relative — `![chart](charts/q3.png)`
— displays the Workspace file itself, in a reply and in the Files panel's
Markdown preview alike. Paths resolve against the document's own directory and
then the Workspace root, and are served read-only through the same endpoint as
the preview. SVG renders too, through the endpoint's attachment form: browsers
ignore `Content-Disposition` for an image, where an SVG's scripts are disabled,
and honor it for navigation, where they would run — so the picture shows and
the URL only ever downloads.

A link — `[report](report.md)` — points at the same endpoint. Clicked in a
reply, it opens the file in the Files panel, as a tool row's button does; a
click with ⌘/Ctrl or another modifier is the browser's (a new tab when it can
display the file — images, PDF — a download otherwise), as is any click where
there is no Files panel. Inside the Files panel the same link opens in the
viewer. External links in a reply also
open in a new tab.

In an empty composer, ↑ brings back this chat's earlier messages, newest
first, to send again or edit; ↓ goes the other way, back to empty.

To point the Agent at a file without attaching it, type `@` at the start of the
message or after a space: the composer lists the chat folder's files, matched
as you type — file names first, then folders, then the letters in order. ↑/↓
move, Enter or Tab inserts `@path `, Esc closes. A path with a space goes in
quoted, `@"docs/my notes.md"`; a path holding a double quote, a line break or
another control character is not offered (type it out instead). Only the path
is sent, as typed — the model opens the file itself with `read_file`, so nothing
changes about permissions or context size.

The list is what the Agent's own `list_files` sees: in a Git repository it
follows the repository's ignore rules, dotfiles are left out, and so is anything the Workspace's `denied_paths` hide; a remote chat
lists the host's files. The browser keeps one chat's list and fetches it again
after each run, so files the Agent made show up. The list stops at about 20,000
entries; past that the menu says how many files it has, and the rest can be
typed by path.

An attached image is kept in the chat and sent to the model:

- Every model is taken to see. For one that takes no images, set the
  profile's vision capability to not supported (`"vision": "off"` in
  `config.json`): it then gets a line of text in each image's place, and a
  chat switched to a model that sees shows it the images. A model that
  refuses an image fails the reply with a hint pointing at this setting.
- A main model set to not supported can have the vision role assigned to
  another profile, and then gets descriptions through the `describe_image`
  Tool.

Uploads default to 25 MiB per file (`LOVIA_MAX_UPLOAD_MB`). Named extensions
must match the built-in allowlist — images, documents, code, archives, and
common audio and video (mp3, m4a, wav, ogg, mp4, mov, webm, …), which the
model can't hear or watch but its tools can work on; override it with
`LOVIA_UPLOAD_ALLOWED_EXT`, separated by commas or spaces, or use `*` for any.

The right panel has three tabs: **Changes**, **Files** and **Background**. The
topbar's folder button opens whichever of the first two was last on (Changes at
first); the line about background work over the composer opens Background. Each tab keeps what it has open — a
diff, a file, a log — for when you come back to it. The Changes tab carries the
lines this chat's files gained and lost (`+12 −3`, left out on a panel too
narrow for it), the Background tab how many things run.

A reply that wrote files ends with a card naming them — what its
`write_file` and `edit_file` calls changed, in order (a change made by a shell
command isn't counted). Each row carries the lines this reply changed in the
file (up to the next reply that changed it, if one did; a binary or too-large
file has none) and opens the file here, on its change from before this reply;
**View changes** opens the Changes tab, with the card's sum. **Undo** in the
header of the chat's latest card puts each of its files back to what it held
before this reply, undoing any edits made since. Older cards don't offer it:
later changes sit on top of theirs. The notice's **Redo** brings the edits
back. Editing your last message offers the same: when the turns it replaces
changed files that can be put back, the edit box has **Also undo its changes
to N files**, which puts them back before resending (with **Redo** in the
notice); if any of them can't go back, the message isn't resent. Without kept versions (file originals off), the rows count the whole
chat's change, as Changes does, and there is no Undo.

**Changes** lists the files this chat wrote (with its file tools, or a shell
command or a task whose change was kept, below), plus the Workspace files
attached to its messages, the last written first. A file outside the folder
(`~/.bashrc`, a scratch file) is among them by its full path when the chat's
mode reads there without asking — Edit in workspace and Full access do, View
only doesn't: the panel never shows more than the assistant could read unasked.
Each sits under the
message that last changed it — its words, and when its changes began —
newest first, with a line for each day; the newest message is open, older
ones fold to "3 files · 14:20" until clicked, and a filter opens them all. In a
git work tree a folded second group lists the other uncommitted changes
`git status` sees under the folder. A row carries its line counts (`+12 −3`),
a *new* mark, *no changes*, or — deleted — its name struck through: for a file this chat
changed, against what it held before the chat first changed it (below), in
git or not; else, in git, against the last commit. From Changes a changed file
opens on its change, with its counts beside its name; **Show the whole
file** in the header's "⋯" menu switches (the menu also holds line wrap,
attach, copy and download); from Files it opens whole. A change against the
last commit says so beside its counts. A new file opens as itself; a deleted
one has only its change. Git runs on the
host that holds the files, limited to `git rev-parse`, `git status` and
`git diff`, and a path the agent could not read unasked never shows.

**Earlier versions.** Before a message's first `write_file`, `edit_file` or
shell command (below) of a file — the chat's own or one of its tasks' — lovia web keeps what the file
held. The first of these is the change the list counts and the viewer shows,
and **Undo** in the header puts the file back as it was before the chat first
changed it, in git too (a deleted file comes back), edits made since included
— at once: what it held is kept first, so the notice's **Redo** brings it back
(the notice stays until dismissed). Past 1 MB, 20,000 lines
or for a binary file there are no counts from it (in git, the last commit's
stand in), and a list reads at most a few MB to count: rows past that, and the
tab, go without counts. The clock icon in the viewer's header is the **version
history**: the original version, the file before each message, before the
last restore, and in git the **last commit** (its diff, to look at only). Pick
a version and a bar under the header names it: it shows as the file itself
would show, or, switched in "⋯", its diff against the file now; the bar offers
**Restore** (undoable from its notice) and × to go back to now, and "⋯" its
download.
Only a file kept for another folder of the chat asks before it
is written back. A file only a task wrote is listed under Changes with a
*Task* mark. A shell command keeps, before it runs, the existing files
its text names (`python fix.py report.docx`, `sed -i … notes.md`, `> out.txt`;
up to 8 files and 20 MB a command), and once it has ended drops the copies of
those it left unchanged; a
file a command reaches by a name it doesn't spell out (a path inside the
script, a glob, a `cd` before it, a background process) has no version. A
file the assistant created says so but isn't deleted by a restore. Copies — of files outside the workspace too — are kept
gzipped beside the chat database, in `<db>.originals/` (by default
`~/.lovia/lovia.db.originals/`): 20 versions a file, 100 MB a chat (the oldest
emptied first), nothing over 10 MB, and a chat's are deleted after 30 days
without activity or within the hour after the chat is. A restore is refused
while a run in the chat or its tasks is going. You can also just ask the
assistant to put a file back: its `restore_file` tool writes the stored
version back instead of rewriting the file from memory, and keeps what it
overwrites as a version too. `default_app(originals=False)`
turns this off; an in-memory database (`--db :memory:`) keeps none.

**Files** is the folder tree: a folder opens in place, a folder holding
nothing but another folder shows the chain as one row (`src/app/core`), and an
open folder's row stays at the top while its contents scroll. The arrow keys
move through it. An open file's "⋯" menu shows it in the tree. A folder too
large for the workspace's listing cap (`max_list_results`) lists that many
entries and says so.

**Go to file.** Typing in the Files tab's filter searches every file in the
workspace, open folders or not, and lists the matches in place of the tree —
the composer's `@` menu's list (above) plus the dotfiles the tree shows, in the
same order: file names first, then folders, then the letters in order. A file
git ignores is in the tree but not in the search. ↑/↓ move, Enter or a click opens the
file, Esc clears the filter and brings the tree back. **⌘P** (Ctrl+P on
Windows and Linux) goes there from anywhere, opening the panel if it is
closed. The list is fetched each time the search opens, and again when a run
ends while it is open;
past about 20,000 entries only the first are searched, and the footer says so.
The Changes tab's filter only narrows its own list.

When the browser is on the machine lovia web runs on (a loopback server with
no token), a row's right-click menu, an open file's "⋯" menu and a project's
sidebar menu also **show it in Finder** (Explorer; on Linux, open its folder),
and a file's **open it in an editor**: the app its type opens with when that is
a code or text editor (VS Code, Cursor, Zed, JetBrains IDEs, Sublime Text, …),
else the system's plain-text editor — a `.sh` or `.py` that would run goes to
the text editor instead. Editing is macOS and Windows only, and neither shows
for a chat on a remote host. `create_app(desktop=False)` turns both off.

The panel is read-only: it has no upload. To put a file in the project, copy it
into the folder yourself, or attach it and ask the Agent to save it. The
Agent's scratch files live outside the project, under the host's temp
directory, so they don't show here. Chats from before 0.9.239
kept their attachments in the Workspace's `uploads/`; those messages still
show them, and nothing moves or deletes that directory.

### Background work

The panel's **Background** tab lists what runs behind the chat, and what ran:
its [subagent tasks](#background-subagents) and the commands the Agent started
with `shell(background=true)` — a dev server, a test run — each named by what
the Agent said it does, or by the command when it said nothing. What waits on you
comes first; what is over is folded below, failures first, and its header says
how many failed (`Ended 69 · 5 failed`). The trash button beside it, *Clear
finished*, puts everything that ended out of the list, with an Undo. It only
hides: task chats and command logs stay, and their cards in the chat still open
them; what runs is never hidden, and what ends later — a task that ran again
too — shows again. The clear is kept on the chat, so a reload or another device
sees the same list.

While a chat has background work, a line of text over the composer says the
one thing that matters most: how many tasks wait on your approval (or answer),
a failure you haven't seen, how many run (the words shimmer while a task
works), or that they all ended. Click it to open or close the tab. A task's
own chat is view-only: where the message box would be, a line says so and
leads back to the main chat (so does *← Back to main chat* in the top bar).
You watch it there, answer its approval and question cards, and stop it;
what it should do next you tell the assistant in the main chat, which passes
it on. A chat with commands running
has a hollow dot in the sidebar. An agent without a Workspace has this tab
alone.

Click a command, or *View output* on its tool card, for its log: it follows the
output while the command runs, in the panel or the larger reader. The panel
shows the newest 5,000 lines; the download has everything kept. Reading it
takes nothing from the Agent, which still reads the output itself, and after
you stop a command it is told so and reads the rest. Stopping a task asks once
more: it ends where it is, and no report comes. Click a task, or *View task* on
its `spawn_subagent` card, for what it was asked, its current step and its
report; *Open full chat* shows the rest.

Background processes belong to the chat rather than one Run. Finishing a Run
does not stop them; deleting the chat or stopping the Web server reaps them,
and a server restart does not restore them. A task's commands are the
exception: they are stopped when the task's Run ends (finished, failed, cut
off or stopped — not while it waits on a card), since nobody is left to read
them; the list shows them as *Ended with its task*, logs kept. Editing a
message or regenerating a reply stops the commands the replaced turns started
(*Ended with a rewind*); those from earlier turns go on. See
[Workspace](workspace.md#background-processes) for the full lifecycle.

A command that ends on its own tells the chat: a card says it ended and with
what exit code, and the Agent picks the work up again — in the reply under way,
or in a new one when the chat is idle. A command the Agent or you stopped, or
one the server stopped on its way down, tells nothing; nor does one whose end
the Agent has already read. After you stop a reply, the notice waits in the
chat for your next message instead.

What a process wrote outlives it: its record goes to `process-logs/` next to
the chat database, one file per process, the newest 30 per chat, deleted with
the chat. All of a database's together are held to 300 MB
(`LOVIA_MAX_PROCESS_LOGS_MB`), oldest first. They are a cache: delete the
folder whenever you like, and the chats just show no history.

### Attachments at a glance

Using `lovia web`:

- **Your project stays clean.** Attachments live in `~/.lovia/attachments/`
  (beside the chat history), never in the folder a chat works in. An
  `uploads/` left by a version before 0.9.239 is yours to delete or ignore.
- **They go with the chat.** Deleting a chat deletes its attachments once no
  fork or task of it still uses them; unsent drafts go after a day.
- **The Agent reads them and doesn't change them.** To keep one in the
  project, ask the Agent to save it there. `@path` points at a file already in
  the project without uploading it.
- **Remote chats keep a copy on the host**, outside the project, in a folder
  only your account there may enter. Deleting the chat does not delete that
  copy; the host's temp cleaning does — keep it in mind for sensitive files.
- **Without a workspace**, images only (PNG, JPEG, GIF, WebP, up to 10 MB),
  and only with a model that sees them; the attach button follows the model
  the chat picked.

Building on `lovia web` (`create_app`, a multi-user app):

- **Storage follows the `ChatStore`**: `attachments/` next to its database,
  so a store per user isolates their attachments, and removing a user's
  directory removes them. `ChatStore(..., attachments_dir=...)` puts them
  elsewhere.
- **The routes**: `POST /api/sessions/{id}/attachments` and
  `GET /api/sessions/{id}/attachments/{name}` (see
  [HTTP API](http-api.md)). A new chat's page mints its 32-hex id before
  the first upload and sends with it; the page only ever sees file names.
- **Give the agent a workspace config, not a bound session.** A
  `LocalWorkspace` or `RemoteWorkspace` takes any file. An agent bound to a
  session you opened yourself takes no uploads: that one session serves
  every chat. An agent without a workspace takes images, inline, when its
  model sees them — `/api/agents` reports `vision`, and a `"vendor:model"`
  string is resolved for it.
- **Every run gets the folder's two rules** — readable, never writable.
  Your `denied_paths` still win: deny the data
  directory and the tools can't read attachments (images still go inline).
  A custom workspace backend has no policy for them to join.
- **Limits are process-wide** (`LOVIA_MAX_UPLOAD_MB`,
  `LOVIA_UPLOAD_ALLOWED_EXT`): one server can't set them per user yet.

## Charts

The `show_chart` tool draws interactive charts in the chat — line, bar, pie,
scatter, heatmap, candlestick, sankey and the other
[Apache ECharts](https://echarts.apache.org/) series types. The model writes an
ECharts option as the call's argument, and the card renders it, live and when
the chat is reopened. The default agent of `lovia web` has the tool; for your
own agent, add it: `tools=[show_chart]` (from `lovia.web`).
Any tool can produce a chart too: `return ui_result("chart", option)`, which
draws from real data without the model copying numbers (see
[UI components](web-extensions.md#ui-components)). A tool that takes the option
from the model — say one that runs a query and puts the rows into the option's
`dataset` — checks it with `validate_chart_option(option)` first: it raises the
same tool errors as `show_chart`, so the model can fix the option and retry.

The chart's title is shown as the card's heading, above the chart, so it
never collides with the legend. A toolbar beside it (shown on hover)
downloads the chart as PNG or SVG (title included), downloads its data as CSV
(JSON for trees, sankeys and graphs, which have no table shape), and opens the
chart full screen.

Good to know:

- ECharts (about 1 MB, bundled) loads with the first chart, so chats without
  charts never fetch it.
- The chat's HTML export includes each chart as an SVG image.
- The option is sanitized before it is drawn. Images, links, the `graphic`
  and `toolbox` components, and HTML tooltips are removed, and so are series
  types that need code or map data (`custom`, `map`).
- For house conventions — preferred chart types, units, titles — write them
  into the instructions or a Skill. No code is needed.
- The palette and inks are CSS variables (`--lv-chart-1` … `--lv-chart-8`,
  `--lv-chart-text`, `--lv-chart-title`, `--lv-chart-axis`, `--lv-chart-grid`). Override
  them in the `head` block of
  [your own template](web-customizing.md) to match a brand.

## Tables

The `show_table` tool shows the user an interactive table instead of a
Markdown one: click a heading to sort (again to reverse, a third time to
restore the order), type to filter longer tables, and page through 20 rows at
a time. Numbers align right and sort as numbers. A toolbar copies the table
(tab-separated, ready to paste into a spreadsheet), downloads it as CSV, or
opens it full screen; both exports take the current view, filtered and sorted.
The chat's HTML export includes it as a plain table with every row.

The default agent of `lovia web` has the tool; for your own agent, add it:
`tools=[show_table]` (from `lovia.web`). The
more useful path is often a tool of your own that returns
`ui_result("table", {"title": ..., "columns": [...], "rows": [[...], ...]})`:
the rows come from your data — a query, an API — and the model never writes
the numbers out, which is faster, cheaper, and exact. Cells are strings,
numbers, booleans, or null, and values are shown as given. Keys the table
doesn't know are ignored, so the same props can carry extras meant for the
model, such as a total row count or the SQL that produced them. For a large
result, keep the rows out of the model's context with `put_ui_data`: the
model reads a preview, and the table shows every row (see
[Bulk data](web-extensions.md#bulk-data)).

**Number formats.** A column given as `{"name": ..., "format": {...}}` shows
its numbers with `format`, the browser's `Intl.NumberFormat` options: `{}`
groups digits, `{"style": "percent"}` shows 0.25 as 25%, `{"style":
"currency", "currency": "USD"}`, `{"notation": "compact"}`,
`{"maximumFractionDigits": 1}` and so on. Only number cells change; options
the browser refuses leave them as given. Sorting, copying and CSV use the
numbers themselves, the filter matches either form, and the HTML export
shows the formatted one. The model can write columns this way in
`show_table` too.

**Row clicks.** A table a page script draws with
`lovia.getRenderer('table').render(el, props)` may carry `onRow(row, index)`
in its props: clicking a row, or Enter or Space on one reached with Tab,
calls it with the row's values and its position in `rows` (whatever the
sort or filter). A function can only come from a page script, so a table from
the model or a tool has none.

```js
lovia.getRenderer('table').render(el, {
  columns: ['city', { name: 'population', format: {} }],
  rows,
  onRow: (row) => lovia.openView(`cities/${row[0]}`),
});
```

## Pages

The `show_html` tool shows an interactive page inline: a calculator, a
simulation, a custom visualisation, anything a chart or table can't do. The
model writes a self-contained page, with inline CSS and JavaScript, and the
card runs it in a sandbox. The default agent of `lovia web` has the tool; for
your own agent, add it: `tools=[show_html]` (from `lovia.web`). A tool of your
own can return `ui_result("html", {"html": page, "title": ...})`.

What the page can and can't do:

- It can't reach the app or the network. It runs in an opaque origin (no
  cookies, storage, or access to the chat), and its policy blocks every
  request: no `fetch`, CDN scripts, web fonts, or remote images. Links don't
  navigate.
- It matches the chat's look through CSS variables: `var(--lv-ink)`,
  `var(--lv-surface)`, `var(--lv-border)`, `var(--lv-accent)`, `var(--lv-chart-1)` …
  `var(--lv-chart-8)`, in light and dark themes.
- A button can ask a follow-up as the user: `lovia.send("Break it down by
  region")`. This works only from a real click inside the page.
- The card grows with the page, up to most of the screen, and has full screen
  and an HTML download.
- When you reopen a chat, its pages wait for a click on **Run**, so a page
  stuck in a loop can't freeze the chat each time it opens. A theme switch
  reloads a page.
- The chat's HTML export has no scripts, so it shows the page's source
  instead.

## Settings that apply without a restart

The assistant's settings live in `config.json` in the home and are
edited in Settings: a switch or a pick is saved as it is made, typed text with
its own Save. A change applies from the next run; a reply already streaming
finishes with what it started with.

| Settings pane | `config.json` | Default |
| --- | --- | --- |
| **Models** → a model's advanced fields | `models[].max_tokens` | 16,384 for the Anthropic format; the OpenAI-compatible format sends none, so the provider decides |
| **Assistant** → Custom instructions | `assistant.instructions` | Empty: a generic prompt; set, they take its place. The chat's [project instructions](#project-instructions) follow either way |
| **Assistant** → Permission mode for new chats | `assistant.mode` | `coding` — see [modes](workspace.md#modes) and [below](#permission-mode-per-chat) |
| **Assistant** → Commands that run without asking (shown for Edit in workspace) | `assistant.auto_allow` | `read-only`, `dev-tools`: the [command bundles](workspace.md#modes) coding mode runs without asking (`ls`, `git status`, …; `pytest`, `ruff`, …); an empty list asks for every command no rule allows |
| **Assistant** → Web search | `assistant.search` | On; off leaves out `web_search` (`web_fetch` stays) |
| **Assistant** → Long-term memory | `assistant.memory` | On, kept in `<home>/memory` |
| **Assistant** → Background tasks | `assistant.subagents` | On |
| **Assistant** → Suggest follow-up questions | `assistant.followups` | On |
| **Voice input** | `voice` (`connection` or `base_url` + `api_key`, `model`, `language`) | Off — see [Voice input](#voice-input) |
| **General** → System proxy | `trust_env` | As lovia was started: through the machine's proxy, its bypass list and this machine direct, unless `LOVIA_HTTP_TRUST_ENV=0`. Covers every request whose own setting (a model's, an MCP server's, web search's) is Default — `web_fetch` included |
| **General** → Keep awake while working (macOS, Windows) | `keep_awake` | Off. On: the computer won't sleep on its own while a task is running, except one waiting on you; closing the lid still puts it to sleep |
| — (the file only; restart to apply) | `assistant.max_turns` / `assistant.max_retries` | `500` / `5` |

When `config.json` isn't writable (a read-only mount, say), the server still
starts and Settings shows these as view-only.

**General**'s language, Enter key, notifications and sound, and **Appearance**
(theme, accent, background tone, message text size and font, chat width)
belong to the browser: they are kept in its local storage, not in
`config.json`.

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
from `~/.ssh/config` or `user@host`; a running container, or
`user@container` to be someone other than its default user — and the list
shows *its* folders. A container runs on this machine's Docker unless the box
after it names an SSH host: then it is that host's Docker, reached over SSH,
and this machine needs no Docker at all. Chats in that folder run there: the agent's file and
shell tools work on the host, under the chat's permission mode, and the
sidebar marks the folder with a server icon. The host needs `python3` 3.10
or newer and nothing installed, and SSH must work without a password prompt
(keys or an agent). The Files panel shows the host's folder, and a sent
attachment is copied to the host, outside that folder
([Images and files](#images-and-files)); a large file takes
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

## CLI options

The flags are the server's own, plus the workspace limits a deployment sets.
Each resolves as flag, environment variable, then default.

| Flag | Environment | Default |
| --- | --- | --- |
| `DIR` (positional) | `LOVIA_WORKSPACE` | `.`: where new chats work — or `<home>/workspace`, the general workspace, when launched from your home or the root directory |
| `--home` | — | `~/.lovia`: config, chat history, memory and the general workspace |
| `--readonly` | — | Off. On, every run is read-only and Settings can't change it — nor start a new command: no stdio MCP server added, edited, tested or turned on from a project's `.mcp.json`, no extension installed or updated. What was set up before keeps running |
| `--no-workspace` | — | Off. On, no file or shell tools, and Settings starts no new command, as with `--readonly` |
| `--lock-workspace` | — | Off. On, every chat works in `DIR`: the browser can't open another, on this machine or a remote one |
| `--host` / `--port` | `LOVIA_HOST` / `LOVIA_PORT` | `127.0.0.1` / `5683` |
| `--root-path` | `LOVIA_ROOT_PATH` | None; the prefix a proxy serves the app under ([details](web-security.md#serving-under-a-path-prefix)) |
| `--token` | `LOVIA_WEB_TOKEN` | None: on loopback browsers pair instead ([details](web-security.md#lovia-web-on-this-machine)); generated otherwise. Set one for scripts that call the API |
| `--no-open` | `LOVIA_WEB_NO_OPEN` | Off: a start with no browser paired yet opens one on a one-time pairing link. On, it prints the link instead (also over SSH or without a display) |
| `--allowed-host` | — | None; a name or address a reverse proxy forwards under, repeatable ([details](web-security.md#authentication)) |
| `--db` | `LOVIA_DB` | `<home>/lovia.db` |
| `--app MODULE:ATTR` | `LOVIA_APP` | Build the default Agent (or: an Agent, mapping, or app of your own) |
| `--dev-extension DIR` | — | Off. On, serve the extension of the project `DIR` from its source and no installed one, with the home's settings and chats of its own ([details](#run-from-source)) |
| `--reload` / `--reload-dir DIR` | — | Off / the current directory. With `--app` or `--dev-extension` (which watches its project too): restart the server when code in the watched directories (`--reload-dir` is repeatable) changes, rebuilding the app with the same options and token. For development: a restart cuts off an answer that is streaming |
| `--title` | `LOVIA_TITLE` | `lovia` |
| `--provider-timeout SECS` | `LOVIA_PROVIDER_TIMEOUT` | `300`; how long one model request may take |
| — | `LOVIA_HTTP_TRUST_ENV` | On: outbound requests — models, MCP, web fetch — go through `HTTP(S)_PROXY` or the OS proxy, its bypass list kept; `0` sends them direct. Settings → General → System proxy overrides it ([details](providers.md#networking-timeouts-proxies-tls)) |
| `--log-level` | `LOVIA_LOG_LEVEL` | `warning`; `info` also shows each run's steps and every HTTP request |
| — | `LOVIA_UPDATE_CHECK` | On: at most every 8 hours, in the background, ask PyPI whether a newer lovia is out, and say so in Settings → About, beside Settings in the sidebar and in the startup banner, with the command that upgrades it. Nothing is installed. `0` turns it off, along with the check for newer [extensions](#extensions-beta); an editable install or a pre-release never checks for lovia itself |
| `--check` | — | Check model configuration and exit |

The bind address decides only whether a token is required: a server on
`0.0.0.0` (in a container, say) offers every mode, folder and remote
workspace that one on `127.0.0.1` does. A deployment narrows it with the
three flags above. Before 0.9.179 a non-loopback `--host` capped modes at
`coding` and kept chats in `DIR` unless `--allow-workspace-switch` was given;
that flag is gone.

A custom `--app`
Agent runs with the CLI defaults; set its limits with `create_app(max_turns=…,
retry=…, followups=…)` in code. Use `lovia web --help` for the complete list.

The flags and variables in this table are [covered](stability.md#covered) by
the 1.0 contract, except `--dev-extension` (beta, with extensions),
`--reload` / `--reload-dir` and the text `--check`
prints. The upload and process-log limits (`LOVIA_MAX_UPLOAD_MB`,
`LOVIA_UPLOAD_ALLOWED_EXT`, `LOVIA_MAX_PROCESS_LOGS_MB`) are not covered
either.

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

An Agent with an `approval_handler` (one an [extension](#extensions-beta)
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

A custom Agent must share one `HumanChannel` between the Tool and the Web app:

```python
from lovia import Agent
from lovia.tools import HumanChannel, ask_human
from lovia.web import create_app, serve

channel = HumanChannel()
agent = Agent(name="bot", model="<model>", tools=[ask_human(channel)])
serve(create_app(agent, question_channel=channel, suspend_after=60))
```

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
still preserves completed Turns in the Session. Stop ends a tool call that is
still running at once (a command's process is killed); its card says Stopped,
and the Agent is told its outcome is unknown.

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

## See also

- [Web server](web-server.md) — Python API, lifecycle, and scheduling
- [HTTP API](http-api.md) — build a different front end
- [Tools: approval](tools.md#tool-approval) — approval flow and fail-closed behavior
- Example: [`26_web_serve.py`](../../examples/26_web_serve.py)
