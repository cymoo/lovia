# Settings and CLI

Where `lovia web` keeps its data, and everything you set in Settings or on the
command line.

## The home directory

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
[background subagent's](web-ui.md#background-subagents) model; it has no other effect.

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

## Web search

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

## The assistant

`lovia web` serves one agent, `lovia`. **Settings → Assistant** says how it
behaves in every chat: custom instructions, the permission mode a new chat
starts in and the commands it runs without asking, and four switches (web
search, memory, background subagents, follow-ups). What differs between
projects comes from the project — its [`AGENTS.md`](web-ui.md#project-instructions)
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

## Skills

Skills load from these places, in this order; each skill is a subdirectory
with a `SKILL.md` (see [Skills](skills.md)):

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
- **lovia's own**, read from the installed package, so an upgrade brings
  its own: `write-lovia-extension`, how to write, test and hand over an
  [extension](web-writing-extensions.md) — ask the assistant for one and it
  follows it, stopping at the project or wheel for you to install. It comes
  with extensions (not with `--no-extensions`, nor in an app of your own
  that loads none); a skill of the same name in a directory above wins.
- **The installed [extensions'](#extensions)** own directories, last,
  in extension-id order: on a duplicate name the project's and the global
  directories' win.

A chat on a remote workspace loads the global skills from the server's disk,
while its tools run on the host, so a skill's files are out of their reach:
the chat's skill rules tell the model to read them with `read_skill_file`, and
to copy a bundled script onto the host before running it (#824).

The pane lists the global directories, with what each contributes —
discovered skills, parse problems, shadowed duplicates — then lovia's own
(**Comes with lovia**), then each extension's, under its name; neither has
**Remove** (an extension's goes with it, in Settings → Extensions). A
directory that does not exist is simply skipped, so a stale entry never
prevents the server from starting.
Changing the list applies immediately; adding a skill inside an
already-listed directory needs no action at all. Nothing else loads from
lovia's [extension directories](#extensions), judged where links lead: a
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
- **A server's instructions reach the model.** What a server says about
  using it when it connects goes into the prompt [under its
  name](mcp.md#how-mcp-tools-behave).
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
- **Or keep the secret out of `config.json`.** `${VAR}` and
  `${VAR:-default}` in `command`, `args`, `env`, `cwd`, `url` and `headers`
  are filled from lovia web's environment each time the server connects —
  a run or **Test** — as in a [project's `.mcp.json`](#a-projects-own-servers).
  What is saved and shown is the reference as written (unmasked: the secret
  is not in it). A server naming a variable that is not set (and has no
  default) does not connect, and its row says which.
- **A server can ask you something mid-call.** A form to fill in or a link
  to open shows as a [card in the chat](web-ui.md#questions-from-an-mcp-server),
  and waits 10 minutes for an answer.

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
  another machine (a [remote workspace](web-ui.md#workspaces)) does not read the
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

## Extensions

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
| A repository on any other git server, or a private one | `git+https://git.example.com/team/notes.git`, `git+ssh://git@github.com/owner/private.git` |
| Anything else pip takes as one requirement | `https://example.com/notes-0.1.0-py3-none-any.whl` |

Below the installed ones, **Official extensions** lists those from
[lovia-extensions](https://github.com/cymoo/lovia-extensions) not installed
yet — to-dos, bookmarks, usage, phone notifications, themes, WeChat, Telegram,
a game — each with **Install**, which takes the same steps as a source typed
in. The list is that repository's `catalog.json`, which the server fetches
when the tab opens (through lovia's proxy settings) and keeps for a day;
where GitHub can't be reached, the section is left out. Each entry installs
from PyPI, by its package's name. An installed row says what it is — an official one in the
catalog's words, in the page's language; any other in its package's one-line
`description` — and where it came from on hover. **Learn more**, on an
official one, opens its README (installed, it is in the row's menu). One
marked **needs setup** does nothing yet: **Set up** opens its page.

Installs and updates run in the background, one after another, each with
**Cancel**: you can close Settings meanwhile. Reloading the page keeps the
one at work, not the ones waiting their turn. One that fails says why on its
row, with the installer's own output under **Details** and **Retry** beside
it. A git server that asks for a password isn't answered — sign in to it with
git on that machine first (a credential helper, or an SSH key) — and an http
one that stops sending for a minute is given up on.

- **It runs as lovia itself.** An extension can read your files, API keys
  and chats; there is no sandbox. The confirmation before the download shows
  exactly what will be installed — install only from sources you trust.
- **The switch turns one off.** It stays installed, with its data, and isn't
  loaded. **Remove** deletes it with its data, at the next start: until then
  the row offers **Undo**.
- **Restart to apply.** Installing, updating, turning on or off and removing
  change the disk only; the next start of `lovia web` loads, swaps in or
  drops it. A **Restart** tag beside Settings says one is due. **Restart
  now**, in the tab, has the server start again from the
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
- **One that fails to load is skipped.** Its row says why, with **Restart to
  retry**; the rest of the server, and the other extensions, start as usual.
  Turn it off to leave it out. `lovia web --no-extensions` loads
  none and offers none to install.
- Anyone who can change Settings can install one: on loopback with no token,
  this machine's own pages; otherwise whoever holds the token. A server
  started with `--readonly` or `--no-workspace` installs and updates none;
  the ones already there still run, and can be turned off, on or removed.

**Writing one** — from `lovia web init-extension` to a wheel, with its
tests: [Writing an extension](web-writing-extensions.md).

## Settings that apply without a restart

The assistant's settings live in `config.json` in the home and are
edited in Settings: a switch or a pick is saved as it is made, typed text with
its own Save. A change applies from the next run; a reply already streaming
finishes with what it started with.

| Settings pane | `config.json` | Default |
| --- | --- | --- |
| **Models** → a model's advanced fields | `models[].max_tokens` | 16,384 for the Anthropic format; the OpenAI-compatible format sends none, so the provider decides |
| **Assistant** → Custom instructions | `assistant.instructions` | Empty: a generic prompt; set, they take its place. The chat's [project instructions](web-ui.md#project-instructions) follow either way |
| **Assistant** → Permission mode for new chats | `assistant.mode` | `coding` — see [modes](workspace.md#modes) and [Permission mode per chat](web-ui.md#permission-mode-per-chat) |
| **Assistant** → Commands that run without asking (shown for Edit in workspace) | `assistant.auto_allow` | `read-only`, `dev-tools`: the [command bundles](workspace.md#modes) coding mode runs without asking (`ls`, `git status`, …; `pytest`, `ruff`, …); an empty list asks for every command no rule allows |
| **Assistant** → Web search | `assistant.search` | On; off leaves out `web_search` (`web_fetch` stays) |
| **Assistant** → Long-term memory | `assistant.memory` | On, kept in `<home>/memory` |
| **Assistant** → Background tasks | `assistant.subagents` | On |
| **Assistant** → Suggest follow-up questions | `assistant.followups` | On |
| **Voice input** | `voice` (`connection` or `base_url` + `api_key`, `model`, `language`) | Off — see [Voice input](web-ui.md#voice-input) |
| **General** → System proxy | `trust_env` | As lovia was started: through the machine's proxy, its bypass list and this machine direct, unless `LOVIA_HTTP_TRUST_ENV=0`. Covers every request whose own setting (a model's, an MCP server's, web search's) is Default — `web_fetch` included |
| **General** → Keep awake while working (macOS, Windows) | `keep_awake` | Off. On: the computer won't sleep on its own while a task is running, except one waiting on you; closing the lid still puts it to sleep |
| — (the file only; restart to apply) | `assistant.max_turns` / `assistant.max_retries` | `500` / `5` |

When `config.json` isn't writable (a read-only mount, say), the server still
starts and Settings shows these as view-only.

**General**'s language, Enter key, notifications and sound, and **Appearance**
(theme, accent, background tone, message text size and font, chat width)
belong to the browser: they are kept in its local storage, not in
`config.json`.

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
| `--token` | `LOVIA_WEB_TOKEN` | Not needed on loopback ([details](web-security.md#lovia-web-on-this-machine)); generated otherwise. Prefer the variable: a flag shows in the process list |
| `--allowed-host` | — | None; a name or address a reverse proxy forwards under, repeatable ([details](web-security.md#authentication)) |
| `--db` | `LOVIA_DB` | `<home>/lovia.db` |
| `--app MODULE:ATTR` | `LOVIA_APP` | Build the default Agent (or: an Agent, mapping, or app of your own) |
| `--dev-extension DIR` | — | Off. On, serve the extension of the project `DIR` from its source and no installed one, with the home's settings and chats of its own ([details](web-writing-extensions.md#run-from-source)) |
| `--reload` / `--reload-dir DIR` | — | Off / the current directory. With `--app` or `--dev-extension` (which watches its project too): restart the server when code in the watched directories (`--reload-dir` is repeatable) changes, rebuilding the app with the same options and token. For development: a restart cuts off an answer that is streaming |
| `--title` | `LOVIA_TITLE` | `lovia` |
| `--provider-timeout SECS` | `LOVIA_PROVIDER_TIMEOUT` | `300`; how long one model request may take |
| — | `LOVIA_HTTP_TRUST_ENV` | On: outbound requests — models, MCP, web fetch — go through `HTTP(S)_PROXY` or the OS proxy, its bypass list kept; `0` sends them direct. Settings → General → System proxy overrides it ([details](providers.md#networking-timeouts-proxies-tls)) |
| `--log-level` | `LOVIA_LOG_LEVEL` | `warning`; `info` also shows each run's steps and every HTTP request |
| — | `LOVIA_UPDATE_CHECK` | On: at most every 8 hours, in the background, ask PyPI whether a newer lovia is out, and say so in Settings → About, beside Settings in the sidebar and in the startup banner, with the command that upgrades it. Nothing is installed. `0` turns it off, along with the check for newer [extensions](#extensions); an editable install or a pre-release never checks for lovia itself |
| `--check` | — | Check model configuration and exit |

The bind address decides only whether a token is required: a server on
`0.0.0.0` (in a container, say) offers every mode, folder and remote
workspace that one on `127.0.0.1` does. A deployment narrows it with the
three flags above.

A custom `--app`
Agent runs with the CLI defaults; set its limits with `create_app(max_turns=…,
retry=…, followups=…)` in code. Use `lovia web --help` for the complete list.

The flags and variables in this table are [covered](stability.md#covered) by
the 1.0 contract, except `--dev-extension`,
`--reload` / `--reload-dir` and the text `--check`
prints. The upload and process-log limits (`LOVIA_MAX_UPLOAD_MB`,
`LOVIA_UPLOAD_ALLOWED_EXT`, `LOVIA_MAX_PROCESS_LOGS_MB`) are not covered
either.

## See also

- [Using lovia web](web-ui.md)
- [Web server](web-server.md)
- [Authentication and security](web-security.md)
- [Deployment](deployment.md)
