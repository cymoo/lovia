# Files and changes

What you attach, what the assistant changes, and how to look at, compare and
undo it.

## Attachments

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

## Images and links in replies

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

## In the composer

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

## The right panel

The right panel has three tabs: **Changes**, **Files** and **Background**. The
topbar's folder button opens whichever of the first two was last on (Changes at
first); the line about background work over the composer opens Background. Each tab keeps what it has open — a
diff, a file, a log — for when you come back to it. The Changes tab carries the
lines this chat's files gained and lost (`+12 −3`, left out on a panel too
narrow for it), the Background tab how many things run.

### The reply's file card and Undo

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

### Changes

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

### Earlier versions

Before a message's first `write_file`, `edit_file` or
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

### Files and Go to file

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
directory, so they don't show here.

## Background work

The panel's **Background** tab lists what runs behind the chat, and what ran:
its [subagent tasks](web-ui.md#background-subagents) and the commands the Agent started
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

## Attachments at a glance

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

## See also

- [Using lovia web](web-ui.md)
- [Workspace](workspace.md)
- [HTTP API](http-api.md)
