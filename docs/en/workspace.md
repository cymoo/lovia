# Workspace

`Workspace` adds file and Shell tools under one `allow` / `ask` / `deny` policy
for paths and commands. Define the root and permission boundary before exposing
these capabilities to an Agent.

```python
from lovia import Agent
from lovia.workspace import CommandRule, Workspace

agent = Agent(
    name="coder",
    instructions="Make small, targeted code changes.",
    model="<model>",
    plugins=[
        Workspace.local(
            ".",
            mode="coding",
            readable=("~/reference-docs",),  # extra read scope outside the root
            denied_paths=(".env*",),
            command_rules=(
                CommandRule("pytest", "allow"),
                CommandRule("rm -rf", "deny"),
            ),
        ),
    ],
)
```

A workspace is a [plugin](plugins.md). It contributes its tool bundle at run
time, injects a generated
`## Workspace` section into the system prompt (derived from the policy, so
the prompt never promises more than the session enforces), and exposes its
live session to custom tools as `ctx.workspace`. List it first in
`plugins`: plugins are set up in order, and one that reads `ctx.workspace`
in its own `setup` finds it only when the workspace comes before it. An
agent has one workspace; a second is a `UserError`. `mode` takes
`"readonly"`, `"coding"` or `"trusted"`; denials raise
`PermissionDeniedError` and closed-session use raises
`WorkspaceClosedError` (both `WorkspaceError`, itself a `ToolError` — the
model sees them and adapts).

## Modes

`mode` picks a preset policy; every mode allows reads inside the root:

| Mode | Writes inside | Reads outside | Writes outside | Shell |
| --- | --- | --- | --- | --- |
| `readonly` | deny | deny | deny | none |
| `coding` (default) | allow | allow | deny | the irreversible asks with a reason, the rest **asks** (rememberable per chat) |
| `trusted` | allow | allow | allow | allow |

Under every mode the **baseline** holds: dangerous commands are denied
(`git push --force`, `rm -rf /`, `mkfs`, …), credential stores are off-limits
(`~/.ssh`, `~/.aws`, `*.pem`, lovia's own `~/.lovia/config.*`,
`/proc/*/environ`, …), so are `lovia web`'s extension trees
(`~/.lovia/extensions`, `~/.lovia/dev-extensions`: code lovia runs as itself,
and data holding the extensions' tokens) and the common browsers' profiles
(Chrome, Edge, Firefox, Safari, …: your sign-ins), and writes to `.git`, `.github/workflows`,
`.vscode`, `.husky`, `.lovia` ask every time, and `.env*` files, inside the
workspace or out, ask before being read. Every *protection* is baseline — it only
ever tightens, so nothing in the user layer can undo one by accident; inside
it every matching rule counts and the strictest wins, so bundles compose in
any order without shadowing each other.

Refine any preset with `readable=` / `writable=` (grants), `denied_paths=`
(hard blocks), full `path_rules=` / `command_rules=` (yours come before the
preset's), `shell_default=` (`"allow"` on `coding` is the "only the dangerous
is stopped" posture), `baseline=` (`DEFAULT_BASELINE`, or `()` for none),
or replace the whole thing with `policy=WorkspacePolicy(...)` (mutually
exclusive with the shorthand knobs).

`coding` vouches for **no command** itself: the path guard is lexical and
cannot audit a program's options, so which commands run unprompted is a
choice — the deployer's, by opting in a bundle (`lovia web` opts into
`READ_ONLY` + `DEV_TOOLS`; Settings → Assistant changes that), or the user's, per chat, on
the approval card ("always allow `ls`"; the scope offered for an unlisted
command is its command word, and a chained command offers one per command). The bundles import from `lovia.workspace`:
`READ_ONLY` (`ls`, `du`, `stat`, `tree`, `git status`,
`git log`, … ; `dir`, `where`, … on Windows — inspection that prints **no
file contents**: every content reader has its own way to reach a file it
never names, `grep -r`, `sort --files0-from`, `git diff --no-index`, a glob,
so `cat` & co. stay gray and `read_file` / `grep_files`, which judge every
file they open, are the readers; git's own commands print *tracked* content,
and a secret committed to the repository is repository hygiene, not the
baseline's hand — except `git diff`, which outside a repository diffs any two
paths as if `--no-index` were spelled, so it is gray too), `DEV_TOOLS` (`pytest`, `ruff`, `mypy`, `npm test`,
`cargo test`, …), `IRREVERSIBLE` (`git push`, `git reset --hard`, `rm -r`,
`sudo`, `docker`, … — asked), and `DEFAULT_BASELINE`, the baseline above. What
each bundle lists may grow between releases. Allowing `DEV_TOOLS` is
trusting the project's own code to run on the host — the premise of a coding
agent; such tools write wherever their job takes them, and the baseline is
about the model's own hand, not a sandbox.

## The ACL

Three values, two enforcement points:

- **`deny` is enforced in the session** — the single choke point every file
  operation and command passes through, whether called by the built-in
  tools, your custom tools, or your own code. Denials raise
  `PermissionDeniedError` (a `ToolError` — the model sees it and adapts).
- **`ask` is resolved at the tool layer** — the built-in tools carry
  `permission` predicates that consult the policy, so `ask` verdicts
  surface through the standard
  [approval channel](tools.md#tool-approval), same as any gated
  tool, carrying the policy's reason (`Outside the workspace root
  (~/notes).`; none for a command no rule names — being asked says it all)
  and its grant scopes (`read:~/notes`). A `deny`
  is refused before the call with its reason, so the model learns why
  without anything running.

**Path rules.** `PathRule(pattern, action, ops={"read","write"})`; patterns
are globs with three addressing forms — absolute/`~` (including `C:/data` or
`C:\data` on Windows; matches the resolved path and its subtree), containing
`/` (workspace-relative; `**/.env*` names a file at any depth inside the
root, the root itself included), or bare
(`.env*`: gitignore-style, matches a basename or any ancestor segment,
inside or outside the root). Precedence: `denied_paths` first, then the
first matching path rule, then the mode defaults: inside the root reads are
allowed and writes follow `WorkspacePolicy.write`; outside it,
`read_outside` and `write_outside` decide (`coding`: allow and deny).

**Command rules.** `CommandRule(pattern, action)` matches on
**word-boundary prefix**: `"git push"` matches `git push origin`, never
`git pushx`. `flags=` names words that must *also* appear anywhere in the
segment — `CommandRule("git push", "deny", flags=("--force",))` stops `git
push origin main --force` too; a one-letter `-f` is satisfied by `-fu`,
anything longer must appear as that word, and words after a bare `--` never
count. Compound commands are split on `&&`, `||`, `;`, `|`, `&`; each segment
is judged and the **most restrictive** decision wins. What the shell keeps
for itself (a redirection and its target, parentheses, `!` / `if` / `while` /
`do` before the command) is not the program's: `(ls)` is `ls`, and `! git
push --force` or `git > /dev/null push --force` meets the deny. That is the
whole of it — a rule stops the spellings it names after this; a model bent
on hiding a command has `bash -c`, and under `coding` every spelling the
rules miss still asks, with the spelling on the card. An allow rule covers
**literal arguments only** — what the path guard can judge one by one — so
three things cap a segment at `ask` whatever rule it matched: a leading
`VAR=value` or thin wrapper (`command`, `exec`, `env`, `nice`, `nohup`,
`time`, `timeout N` — `PATH=…` changes which program runs); an argument that looks like an output
option (`-o …`, `-oPATH`, `-ro`, `-sLo …`, `--output=…`, `--log-file`,
`--junitxml` — any single-dash word with an `o`, since where option letters
end and a glued file name starts is not lexical (`-foid_rsa`); the command
may write wherever it points; not one aimed at `/dev/null`); and
an argument the shell expands (`cat *`, `cat $F`, `$(…)` — the guard never
sees the paths it becomes). An allow becomes an ask, a deny still bites
(`env git push --force`); the ask is not grantable. A command that asks
anyway just loses its "always allow" offer. Neither shows a reason on the
card — the guard's bookkeeping is not something to weigh. An assignment or
redirection standing alone (`f="$dir/x"`, `> $F`) runs no program but asks
the same way when the shell expands something in it. A word quoted
against the shell (`find . -name '*.py'`, `echo "done?"`) is a literal
argument like any other, for allow rules and grants alike: the shell expands
nothing there. The same
reading decides where a command ends: a quoted or escaped `|`, `;` or `&` is
text (`jq '.[] | .name'`, `git commit -m "a; b"`), so every grant on offer
names a program at a real command's start. Only plain quoting is read that
way: a command holding an unquoted here-document (`<<`), a comment (a `#`
starting a word) or a nested context (`$(`, a backtick, `${`) is judged as
spelled and can be approved once, with no grant on offer. Whatever the cut as
spelled refuses — a deny rule, the baseline — stays refused either way. The
body of a here-document with a quoted delimiter (`cat > notes.md <<'EOF'`) is
data: its lines are not judged as commands and its words claim no paths —
unless it is fed to a shell (`bash <<'EOF'`). The mode default `shell_default="allow"`
is not a rule vouching for anything, so `trusted` runs `cat *` unprompted —
which is its point.

The baseline also looks through a leading `sudo` / `doas` (its own options
skipped), so `sudo rm -rf /` is denied wherever `rm -rf /` is.

**The baseline** (`WorkspacePolicy.baseline`) is judged on its own — every
matching rule, strictest wins — and merged most-restrictive with everything
above, so no user rule, `command_decider` or remembered approval loosens it,
and no baseline rule shadows another. A rule's `reason` is what the approval
card shows (and the model reads on a denial); `grant=False` withholds the
"always allow" option where the prefix is a whole world (`sudo`, `ssh`).

**Bulk walks** (`list_files`, `grep_files`) skip anything short of `allow`
— an `ask` cannot be answered mid-walk — so a `.env` never surfaces in a
search; reading it by name asks. Listing an *outside* directory you approved
shows its entries (that approval covered the subtree), but a rule-gated file
inside it is still skipped.

**Searches follow git's ignore rules.** In a git work tree, `grep_files` and
`list_files` with a `pattern` cover what git sees: tracked files plus
untracked ones no ignore rule excludes, submodules and nested repositories
included — so `node_modules/` and `dist/` stay out of the results. Naming an
ignored directory as `path` searches it; to search everything, ignored files
included, use the shell. Outside a work tree, or when `git` is missing or
fails, the tree is walked. Git tracks no directories, so a pattern listing
shows no empty ones. Plain `list_files` (no `pattern`) and the web Files
panel are unfiltered.

**Symlinks have no special case**: every path is resolved first (symlinks
followed, `~` expanded, relative anchored at the root) and judged by where
it *lands* — so a `.venv/bin/python` pointing at the system interpreter
just works when the policy allows that target, and a symlink escaping the
root is treated as the outside path it is. Where the file system ignores
case (macOS, Windows) so do the rules: `~/.SSH/config` is `~/.ssh/config`.

**`ask` is answered by whoever is chatting.** That is the point on your own
machine, and no protection at all where the person chatting is not the one
the files belong to — a hosted, multi-user service. And `coding` reads
outside the root without asking: on your own machine the baseline guards
what matters there, on a shared host it is everyone's files. There, make
the boundary a `deny` and keep secrets off the agent's file system (or run it in a
container):

```python
from dataclasses import replace

policy = replace(WorkspacePolicy.coding(), read_outside="deny", allow_shell=False)
```

## The tools

The bundle adapts to the policy (no write tools on a read-only workspace;
no `shell` when disabled):

| Tool | Notes | Parallel? |
| --- | --- | --- |
| `read_file` | 1-based `start`/`end` line paging; refuses binary / non-UTF-8 files | yes |
| `list_files` | glob filter, hidden-file toggle | yes |
| `grep_files` | regex, per-file and match caps | yes |
| `write_file` | `create_only=True` refuses overwrite | **barrier** |
| `edit_file` | exact-substring replace; fails on 0 or >1 matches unless `replace_all`; CRLF-tolerant | **barrier** |
| `shell` | `cwd` and per-call `timeout` (default 300s; a command still running then moves to the background); `background=true` starts a background process instead; optional `description` — a user-facing one-liner the UI shows, ignored by policy | **barrier** |
| `read_process_output` | incremental output + status of a background process | yes |
| `kill_process` | kill a background process's whole group | **barrier** |

Mutators default to `parallel=False`
([execution barriers](tools.md#parallel-execution-and-barriers)) so file
and process side effects never race within a turn; read-only tools stay
parallel.

`write_file` and `edit_file` refuse to change a file that changed on disk
since the session last read or wrote it — the user edited it, a formatter
ran through `shell`, someone deleted it — and say to read it again; a
deleted file is not written back even as a create until a read has seen it
gone. A file the session never read is written freely, so a restarted
server or a resumed run raises no false alarm. The check compares
modification time and size, so it is best-effort, and it lives in the
session (`write_text` / `write_bytes` / `edit_text`): custom tools and
remote workspaces get it too. It covers what one session saw — it detects
earlier changes, it does not lock a file against other chats.

Outputs are bounded at the tool layer by `WorkspaceLimits` (pass
`limits=WorkspaceLimits(...)`). All truncation is announced in the output.

| Field | Default | Caps |
| --- | --- | --- |
| `max_file_read_chars` | `50_000` | Characters one read returns (page with `start`/`end`) |
| `max_file_read_bytes` | `10_000_000` | Bytes loaded from one file; a bigger one is read only up to this prefix |
| `max_shell_output_chars` | `30_000` | Characters kept from each of a command's stdout and stderr (head + tail); also what one read of a background process returns |
| `max_process_buffer_chars` | `1_000_000` | Characters of output held per background process, until a minute after it has ended and closed its output |
| `max_grep_file_bytes` | `5_000_000` | Files bigger than this are skipped by grep |
| `max_grep_line_chars` | `400` | Characters of each matched line |
| `max_grep_matches` | `100` | Matches one grep returns |
| `max_list_results` | `500` | Entries one listing returns |

Shell execution details worth knowing: commands run via the system shell
with a **minimal environment** by default (`PATH`, `HOME`, locale — secrets
are not passed through; `inherit_env=True` opts into the full environment,
`env=` adds specific variables). A command may run for `shell_timeout`
seconds (`Workspace.local(shell_timeout=300)`; `None` sets no limit), unless
the call passes its own `timeout`. A timeout reports `timed_out=True` and kills
the command with its descendants: the fresh process group on POSIX, the
process tree (`taskkill /T`) on Windows. The `shell` tool asks for the other
outcome, `run(..., on_timeout="background")`: a command still running at its
timeout goes on as a [background process](#background-processes), the same
process with all its output, and the result names it (`process_id`) and
carries what it wrote so far (stdout and stderr together, counted as read).
While a command runs, `run(..., on_output=fn)` hands `fn` its output as it
arrives — stdout and stderr together, in read order, on the event loop —
until `run` returns or the command moves to the background. It is for
display: batched (from a remote host at most every quarter second, the
newest 16,384 characters of a burst) and best effort. The `shell` tool
reports the last 16,384 characters as the call's
[progress](tools.md#reporting-progress), which the web UI draws as the
running command's last lines. A custom session implements both parameters
(they are part of `WorkspaceSession.run`); a custom `ShellExecutor` keeps
killing at the timeout and does not stream. A foreground command also ends
when its shell exits: if something it started (`server &`, a daemon) still
holds the output open two seconds later, the call stops reading, kills what
is left of the command, and notes it in `stderr` — run long-lived processes
with `background=true`. A leftover that redirected its output
(`nohup x >log 2>&1 &`) is not tracked: it keeps running, past `close()` too.

On Windows, the minimal environment also keeps these variables when present
in the host environment: system paths (`SYSTEMROOT`, `WINDIR`, `SYSTEMDRIVE`),
the shell (`COMSPEC`, `PATHEXT`), temp directories (`TEMP`, `TMP`), the user
profile (`USERPROFILE`, `USERNAME`, `HOMEDRIVE`, `HOMEPATH`, `APPDATA`,
`LOCALAPPDATA`), and standard install folders (`PROGRAMDATA`, `PROGRAMFILES`,
`PROGRAMFILES(X86)`) — the counterparts of `HOME`/`USER` on POSIX.
In particular, Winsock needs `SYSTEMROOT` to load its provider DLLs; removing
it can cause `WinError 10106` even when creating a socket. Foreground and
background commands use the same environment rules. API keys, proxy settings,
and custom CA variables still require explicit `env=` configuration
(`lovia.http_config.proxy_env()` spells the machine's proxy as those
variables). `lovia web` passes it for you: while Settings → General → System
proxy is on, its commands get `HTTP(S)_PROXY` and `NO_PROXY` — the variables
as set, or the OS's system proxy — and go the way its own requests do. The
workspace prompt tells the model its commands run in this minimal environment.

## Background processes

`shell(command, background=true)` starts the command as a **session-owned
background process** and returns a process id immediately — the way to run
dev servers, watchers, and long builds or test runs, then verify them with
follow-up commands (`curl` against the server, `read_process_output` for the
test tail). The start is judged by the **same policy and approval
gate** as a foreground command; backgrounding never softens the verdict.

Semantics:

- stdout and stderr are **merged** and kept in a bounded per-process
  buffer; `read_process_output(process_id)` returns what arrived since the
  last read, plus status (`running` / `exited` with code / `killed`).
  One read returns the newest `max_shell_output_chars` of it — older
  unread output is dropped and the drop is announced.
- The buffer holds the newest `max_process_buffer_chars`. A minute after
  the process has ended and closed its output it shrinks to what the model
  has not read, so memory follows the processes that run, not the ones that
  ran.
- Reads never turn into errors: polling an exited process reports its exit
  code and drains the remainder. An *unknown* id raises with the live ids
  listed in the message (there is no separate list tool).
- `kill_process(process_id)` kills the whole process group (children
  included) and returns the final tail. No timeout applies to background
  processes; they die with the session (`close()` reaps every group).
- A foreground `shell` command that outlives its timeout becomes one of
  these (see above): its result reads
  `moved to background as process <id> (pid …) after 300s: still running…`,
  followed by the output so far, and it is read, killed and announced like
  any other.
- Every turn, a transient **status reminder** (same view-injection
  mechanism as the todo re-show — never persisted, never accumulating)
  keeps running processes in the model's view and announces an exit until
  a `read_process_output`/`kill_process` delivers it. So a crashed dev
  server is noticed on the next turn without polling.
- Processes are **ephemeral**: a checkpoint resume does not restore them.
  After a restart, `read_process_output` says so and the fix is to re-run
  the start command from the transcript.
- `spawn` refuses to run under a custom `ShellExecutor` rather than
  silently bypassing its sandbox (background support for executors is not
  wired yet).

The same surface is available on the session for library use and custom
tools: `spawn` / `read_process_output` / `kill_process`, plus three calls that
consume nothing, for a UI next to the model:

- `background_processes()` — a passive status list (times, directory, last
  line of output), which also feeds the reminder;
- `peek_process_output(process_id, after=0, limit=…)` — one page of the
  buffer by character offset: `text`, the `next` offset, `base` (the oldest
  still held) and `eof`;
- `stop_process(process_id)` — kills the group but leaves the unread output
  and the exit for the model to read.

**Session lifetime is the serving layer's dial.** By default the workspace
opens a session per run and closes it at the run's end — fine for one-shot
`Runner.run` scripts, where the run *is* the conversation. A serving layer
that holds conversations open should scope the session wider by binding a
caller-owned one via `LocalWorkspace.bind(session)` (or the
`.session()` context manager): `lovia web` binds one session per **chat**
(for a custom backend too),
so a dev server started in one turn is still up when the next message
arrives, and dies when the chat is deleted or the server shuts down
(Ctrl+C; a hard `kill -9` skips teardown and orphans processes). A custom
backend's session binds the same way:
`WorkspaceSessionBinding(config, session)` (in
`lovia.workspace.workspace`). Between runs,
`session.set_policy(policy)` changes what a held session allows without
closing it.

A custom backend (a `WorkspaceLike` from `lovia.workspace.protocol`;
experimental: may change in any release) is a plugin like the built-in ones:
give it `name = "workspace"` and a `setup` that returns
`await setup_workspace(self, ctx)` (`lovia.workspace.workspace.setup_workspace`), which
opens the session, sets `ctx.workspace` and contributes the backend's tools,
instructions and reminders. `workspace_of(agent)` returns an agent's
workspace, or `None`.

A virtualenv at the workspace root (`.venv` preferred, `venv` accepted) is
**auto-activated** for every command: its bin dir is prepended to `PATH`
and `VIRTUAL_ENV` is set, so `python`/`pip` resolve to the workspace's own
environment rather than the one lovia runs in. Detection is per command —
a venv the agent just created takes effect immediately — and only bites
when a real interpreter is inside (a directory merely *named* `venv`
doesn't). An explicit `env={"PATH": ...}` still wins. The workspace's
system-prompt fragment tells the model to create `.venv` before installing
Python packages rather than installing globally.

For writable workspaces, the automatic instructions keep temporary work out of
the project: scratch files go in a folder of the root's own under the host's
temp directory (`/tmp/lovia-<uid>/scratch/<hash of the root>/`; on macOS under
`$TMPDIR`, on Windows `%TEMP%\lovia\scratch\…`). It is readable, and writable as the root
is: a workspace whose writes ask asks there too, and a read-only one has none.
lovia never deletes it; the system's temp cleaning does (Windows only when
Storage Sense is on). Deliverables follow the existing repository layout.

## The command guard

Static command rules can't see paths, so the session also **lexically**
extracts path claims from each command — redirect targets count as writes,
every other argument (bare names like `id_rsa` included; the command word
itself only when spelled as a path) as a read — and merges their path-ACL
verdicts with the static rule verdict, most-restrictive-wins. A command that
names a denied path (redirects included) is denied even when its binary is
allowed: `cat id_rsa` meets the same credential rule as
`read_file("id_rsa")`. The guard does not know which *option* a program
writes through; the policy covers that from the other side by never
allowing a segment that names an output-looking option outright (above).
On Windows a backslash is a path separator, not an escape, so `C:\data\a.txt`
is judged as written.

The guard is **advisory and one-sided**: it cannot see `python -c` payloads
or `$(...)` substitutions, and a missed path falls back to the static
rules — it can add restrictions, never loosen them. The local shell still
runs as the host user. For *hard* isolation, the `ShellExecutor` seam
(`lovia.workspace.protocol`; experimental: may change in any release)
exists precisely to plug in an OS sandbox:

```python
class ShellExecutor(Protocol):
    async def run(self, command, *, cwd, env, timeout, policy, root) -> CommandResult: ...
```

An executor runs **after** the policy and approval gates (it decides *how*,
never *whether*) and can derive Seatbelt/bubblewrap/Landlock scopes from
the policy it receives. `Workspace.local(..., executor=my_sandbox)`.

## As a library, and from custom tools

The workspace is usable without an agent — the same session the tools use:

```python
async with Workspace.local("./project", mode="trusted").session() as ws:
    session = await ws.open()
    content = await session.read_text("hello.txt")
    matches = await session.grep("TODO", glob="*.py")
    result = await session.run("pytest -q")
```

Custom tools reach the active run's session as `ctx.workspace` and get the
same gate: `read_text` / `read_bytes` (whole, or a piece with `offset=` /
`length=`) / `stat` / `write_text` / `write_bytes` / `edit_text` /
`list_files` /
`grep` / `run` / `spawn` / `read_process_output` / `peek_process_output` /
`kill_process` / `stop_process`, plus
`decide_path(path, write=...)` and
`decide_command(command)` for tools that want to *check* before acting.
Both return a `Verdict` (`action`, `reason`, `scopes`); the file and shell
methods raise on `deny`, and your tool's own `permission` predicate can
return the verdict as is. (`Workspace.local(...)` returns a `LocalWorkspace`
whose `open()` yields the session; the calls return typed
results, plain frozen dataclasses from `lovia.workspace.types` — read their
fields, their class names may change — and
`PathRule.ops` takes `"read"`/`"write"`.)

A custom tool that takes a `path` gets the built-in file tools' gate with
`path_permission`: the policy's verdict on that path, before the tool runs.
`ask` reaches the human with the policy's reason, `deny` reaches the model
and nothing runs. Your tool can then no more send out `~/.ssh/...` than
`read_file` can read it:

```python
from lovia import RunContext, tool
from lovia.workspace import path_permission


@tool(permission=path_permission("read"))
async def send_file(ctx: RunContext, path: str) -> str:
    """Send a workspace file to the user."""
    file = await ctx.workspace.read_bytes(path)
    ...
```

Pass `"write"` for a tool that writes its path, or both: the most restrictive
verdict wins. The argument must be named `path`.

By default each run opens a fresh session and closes it at run end; the
`.session()` context manager above holds one open across runs
(`close_after_run=False`) when startup cost matters — put what it yields
in `plugins` in place of the workspace: `Agent(plugins=[ws])`.

## Remote workspaces

A workspace can live somewhere other than this machine: in a running
container, or on a host you reach over SSH.

```python
from lovia.workspace import RemoteHost, Workspace

box = RemoteHost.ssh("box")                    # a Host from ~/.ssh/config, or user@host
api = RemoteHost.docker("my-api", user="dev")  # a running container

agent = Agent(
    name="coder",
    model="<model>",
    plugins=[Workspace.remote(box, "/srv/project", mode="coding")],
)
...
await box.aclose()
```

`Workspace.remote` takes the same policy arguments as `Workspace.local`, the
agent gets the same tools, and the same rules decide what they may do. What
changes is where: the session — policy, path resolution, commands — runs on
the host, next to the files, and this side forwards each call to it. So a
`~` or an absolute path in a rule is the host's, a symlink is followed over
there, and `env=` / `inherit_env=` concern the host's environment. The
system prompt names the host too, so the agent works on it directly instead
of trying to `ssh` there.

**The host needs `python3` 3.10 or newer, and nothing else.** No lovia, no
`pip install`, nothing written to its disk: the engine is sent down the
connection each time it opens, so both ends always run the same code. Point
at another interpreter with `RemoteHost.ssh("box", python="/opt/py/bin/python3")`.

- **SSH** is always non-interactive (`BatchMode`): set up key or agent
  authentication first — a password prompt could only hang. A port may follow
  the host (`RemoteHost.ssh("user@host:2222")`, from v1.5.1; an IPv6 address
  then takes brackets, `[::1]:2222`); key and jump host belong in
  `~/.ssh/config`.
- **Containers** are entered as the image's default user, often root; pass
  `user=` so files the agent writes are owned by someone sensible. A container
  on another machine's Docker takes `ssh=`: `RemoteHost.docker("my-api",
  ssh="box")` runs `docker exec` on `box` over SSH, so this machine needs no
  Docker.
- **Anything else** that can run a command with stdio piped is a host too:
  `RemoteHost("pod", command=("kubectl", "exec", "-i", "pod", "--"))`. Set
  `quote=True` when the command hands its arguments to a shell (as `ssh` does).

One `RemoteHost` holds one connection and any number of sessions on it;
opening the connection costs a moment, a session after that does not. Each
tool call costs a network round trip.

**When the connection drops**, whatever was in flight fails with
`WorkspaceDisconnectedError` — its outcome is unknown, and it is never
retried for you. The host closes its sessions as soon as it notices, which
ends their background processes; the next run reconnects and starts a fresh
session. Cancelling a run kills the command it was waiting on, as it does
locally.

Two things a remote policy cannot carry, because they are Python callables
and the policy is judged on the host: a `command_decider` (use
`command_rules`) and a shell `executor`. Custom tools that call
`ctx.workspace.decide_path(...)`, `decide_command(...)` or
`background_processes()` get an awaitable from a remote session — `await`
the result when `inspect.isawaitable` says so.

`lovia web` keeps a remote workspace's session for the whole chat, like a
local one, and lists its background processes. The Files panel and
attachments work there too: the page reads the host's files through a
read-only session of its own on the same connection, and copies a chat's
attachments to the host — outside the root, into a temp folder only the
host's account may enter — with `RemoteHost.attachments_list` /
`attachments_put`.

## Sharp edges

- **The command guard is not a sandbox.** It is an honest, lexical gate;
  interpreters and substitutions walk past it. Anything security-critical
  needs the `ShellExecutor` seam or an isolated host — the docs and the
  generated system prompt say the same thing on purpose.
- **`denied_paths` beats everything, including your own `readable=`
  grants** — check precedence before debugging "why can't it read that".
- **A cancelled `shell` call may leave work half-done.** Its process group
  is killed (its timeout moves it to the background instead), but a run-level cancel between approval and
  completion behaves like any [sync-tool cancellation](tools.md#sharp-edges):
  effects may land anyway. A resume doesn't run it again: the model is told
  its outcome is unknown ([interrupted calls](tools.md#interrupted-calls-and-idempotent)).
- **Background processes are session-scoped.** They die on `close()` and
  are not restored by a checkpoint resume — treat a dev server started with
  `background=true` as something to re-start, not something that survives.
  How long the session itself lives is the serving layer's choice: per run
  by default, per chat in `lovia web` (see above).
- **[Skills](skills.md#sharp-edges) file IO bypasses this ACL** — skill
  directories are read with the plugin's own IO, not the workspace's.

## See also

- [Tool approval](tools.md#tool-approval) — where `ask` decisions land
- [Tools](tools.md) — barriers, truncation, error semantics
- Examples: [`19_workspace.py`](../../examples/19_workspace.py) (library),
  [`20_workspace_agent.py`](../../examples/20_workspace_agent.py) (coding agent)
