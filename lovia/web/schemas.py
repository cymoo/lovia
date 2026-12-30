"""Pydantic request/response schemas for the web API."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from ..messages import Role
from ..plugins.todo import TodoStatus
from ..workspace.types import WorkspaceMode
from .run_deps import MAX_CLIENT_CONTEXT_BYTES, client_context_size

#: How a run's record reads (``GET /api/runs/history``): ``skipped`` is a
#: schedule's fire that started nothing, ``waiting`` a run suspended on an
#: approval nobody answered in time.
RunRecordStatus = Literal[
    "running",
    "completed",
    "failed",
    "cancelled",
    "interrupted",
    "skipped",
    "waiting",
]
TriggerKind = Literal["cron", "every", "at"]


def _bounded_context(value: dict[str, Any] | None) -> dict[str, Any] | None:
    if value is not None and client_context_size(value) > MAX_CLIENT_CONTEXT_BYTES:
        raise ValueError(f"context is over {MAX_CLIENT_CONTEXT_BYTES // 1024} KB")
    return value


class AgentInfo(BaseModel):
    # The registry key: what requests name and chats store.
    name: str
    # The permission mode a new chat with this agent starts in; None: the
    # server's default (``ServerInfo.workspace_modes``).
    mode: str | None = None
    instructions: str | None = None
    tools: list[str] = Field(default_factory=list)
    # True when the agent has a browsable workspace (the Files panel
    # shows itself only for such agents).
    workspace: bool = False
    # True when that workspace is on another host: no desktop actions there.
    remote: bool = False
    # True when the agent's model sees images: without a workspace, images
    # are the only attachments it takes (inline, there being no file tools).
    vision: bool = False
    # True when the agent carries a Memory plugin (Settings shows its Memory
    # page only when some agent does).
    memory: bool = False
    # True when that Memory is split by the chat's project
    # (``Memory(scope=chat_project)``): the page offers a project scope.
    memory_projects: bool = False
    # True when the agent carries a Goal plugin (the page offers ``/goal``).
    goal: bool = False
    # True when the agent can start chats of its own — it carries the
    # Scheduling plugin's ``start_session`` (the page offers ``/worktree``).
    start_session: bool = False
    # The model's context window in tokens (server override > agent policy >
    # provider-advertised), or None when unknown — the UI's context ring
    # shows itself only when this is set.
    context_window: int | None = None
    # The model id the agent runs on (a plain string, or the provider's own
    # ``model`` attribute) — shown in the context ring's detail view.
    model: str | None = None


class SkillInfo(BaseModel):
    """``GET /api/skills``: one skill a run of the chat sees, as its prompt
    index lists it — what the composer's ``/`` menu offers."""

    name: str
    description: str


class MemoryNotes(BaseModel):
    """An agent's hot-tier Notes, as shown in the memory editor.

    ``content`` is the canonical ``- fact`` per line markdown body; ``used`` is
    its length in chars against the plugin's ``budget`` (the meter the agent
    itself sees in its prompt). ``layer`` is which Notes these are: the
    user's, or a project's — ``scope_key`` names it (the chat's workspace
    key; ``None`` for the user's).
    """

    content: str
    used: int
    budget: int
    layer: Literal["user", "project"] = "user"
    scope_key: str | None = None


class MemoryUpdate(BaseModel):
    """Replace the Notes wholesale with an edited body (see ``MemoryNotes``)."""

    content: str = Field(max_length=1_000_000)


class WorkspaceInfo(BaseModel):
    """The browsable workspace of one agent: its display name.

    Deliberately NOT the absolute root path: the UI doesn't need it and a
    served page shouldn't advertise server filesystem layout.
    """

    name: str


class WorkspaceEntry(BaseModel):
    """One file/directory in a listing (mirrors ``lovia.workspace.types.DirEntry``)."""

    path: str
    is_dir: bool
    size: int | None = None
    mtime: float | None = None
    symlink_target: str | None = None


class WorkspaceListing(BaseModel):
    """``GET /api/workspace/files``: one directory level, dirs first.
    ``truncated``: the workspace's listing cap left entries out — which ones
    is arbitrary (the cap applies before sorting)."""

    files: list[WorkspaceEntry]
    truncated: bool = False


class WorkspacePaths(BaseModel):
    """``GET /api/workspace/paths``: every file under the root, as
    root-relative paths, sorted. ``truncated``: the cap left files out."""

    paths: list[str]
    truncated: bool = False


class DesktopRequest(BaseModel):
    """``POST /api/workspace/reveal`` and ``/edit``: which entry (``.`` is
    the workspace root)."""

    path: str = Field(".", max_length=4096)


class ChangesRequest(BaseModel):
    """``POST /api/workspace/changes``: the paths this chat wrote."""

    paths: list[Annotated[str, Field(max_length=4096)]] = Field(
        default_factory=list, max_length=500
    )


class ChangedFile(BaseModel):
    """One row of the Files panel's change list.

    ``touched`` rows are the chat's own writes, stat-ed (``size`` /
    ``mtime``); the rest come from ``git status`` alone. ``status`` is
    ``None`` for a file with no change known.
    """

    path: str
    is_dir: bool = False
    touched: bool = False
    status: Literal["modified", "added", "untracked", "deleted", "renamed"] | None = (
        None
    )
    old_path: str | None = None
    added: int | None = None
    removed: int | None = None
    size: int | None = None
    mtime: float | None = None
    base: Literal["version", "head"] | None = None
    """What ``status`` and the counts compare the file with: the version
    kept before this chat first changed it, or git's ``HEAD``."""


class WorkspaceChanges(BaseModel):
    """``POST /api/workspace/changes``: touched files first, newest first,
    then the work tree's other uncommitted changes (``git`` only)."""

    git: bool
    truncated: bool = False
    files: list[ChangedFile]
    uncounted: bool = False
    """Counting stopped at the request's byte budget: some of the chat's
    files have no counts, so their sum says nothing."""
    head: bool = False
    """The work tree has a commit to compare with (``git`` only)."""


class WorkspaceDiff(BaseModel):
    """``GET /api/workspace/diff``: one file against ``HEAD``, unified."""

    path: str
    diff: str
    binary: bool = False
    truncated: bool = False


class WorkspaceFile(BaseModel):
    """File content for the viewer (mirrors ``FileContent`` + a binary flag)."""

    path: str
    content: str
    start: int = 1
    end: int = 0
    total_lines: int = 0
    truncated: bool = False
    binary: bool = False


class ProcessInfo(BaseModel):
    """One background process of a chat: live in its workspace session, or
    the record of one that is over.

    Passive: listing consumes no output and flips no state — the model's own
    ``read_process_output`` cursor is unaffected by the panel looking.
    """

    process_id: str
    command: str
    # What it does, as the model said starting it (shell's `description`);
    # "" when it said nothing.
    title: str = ""
    status: Literal["running", "exited", "killed"]
    exit_code: int | None = None
    cwd: str = ""
    # Unix seconds by this server's clock.
    started_at: float = 0.0
    ended_at: float | None = None
    # What ended it: itself, the user (the kill route), the model, the end of
    # its subagent task, a rewind past the call that started it, the server
    # going down, its workspace session closing, or a lost connection.
    ended_by: (
        Literal[
            "exit", "user", "model", "task_end", "rewind", "shutdown", "closed", "lost"
        ]
        | None
    ) = None
    output_chars: int = 0
    last_line: str = ""


class ProcessOutputPage(BaseModel):
    """One page of a background process's output. Offsets count characters
    from the start of the process."""

    text: str
    # The oldest offset still kept; past the one asked for, what lies between
    # is gone and ``text`` starts here.
    base: int
    next: int
    # Nothing more will follow ``text``.
    eof: bool


class UploadedFile(BaseModel):
    """Result of an upload (``POST /api/sessions/{id}/attachments``).

    The ``name`` it was saved under in the chat's attachment folder — what the
    composer sends back, and what ``GET …/attachments/{name}`` serves — plus
    enough metadata to preview it. No path: the page never sees where the
    server keeps files. ``kind`` is ``image`` for previewable image types,
    else ``file``.
    """

    name: str
    mime: str
    kind: Literal["image", "file"]
    size: int


class WorkspaceModesInfo(BaseModel):
    """What a chat may pick (``create_app(workspaces=)``), narrowest first."""

    modes: list[WorkspaceMode]
    # Preselected for a new chat; None runs it on the agent's own workspace.
    default: WorkspaceMode | None = None
    # The mode a chat with none stored runs in (the agent's own workspace),
    # where it has a name; None when that workspace is a custom policy.
    own: WorkspaceMode | None = None


class WorkspaceItem(BaseModel):
    """One directory new chats may work in (``GET /api/workspaces``)."""

    # None for the entries always listed (they can't be removed).
    id: str | None = None
    # Absolute and resolved; or a remote location's key (ssh://box/srv/app).
    root: str
    name: str
    # The host a remote location is on ("ssh:box", "docker:api", a declared
    # name); None for a directory on this machine.
    host: str | None = None
    # "default": the agent's own directory, where a new tab starts;
    # "general": the catch-all for chats of no project; "added": the rest.
    kind: Literal["default", "general", "added"] = "added"
    last_used_at: float | None = None


class WorkspaceList(BaseModel):
    """The workspace list, and what this server lets a chat open."""

    workspaces: list[WorkspaceItem] = Field(default_factory=list)
    # Where a new tab starts: the agent's own directory.
    default: str | None = None
    # Whether directories beyond the listed fixed ones may be added.
    can_add: bool = False
    # When only some trees are allowed: their roots; None when any is.
    roots: list[str] | None = None
    # Remote locations a chat may open: None (none), "any" (any SSH
    # destination or running container), or the declared hosts' names.
    remotes: Literal["any"] | list[str] | None = None


class WorkspaceAdd(BaseModel):
    path: str = Field(min_length=1, max_length=4096)


class WorkspaceRename(BaseModel):
    """A listed directory's display name; empty goes back to the folder's own."""

    root: str = Field(min_length=1, max_length=4096)
    name: str = Field(max_length=80)


class AssociateRequest(BaseModel):
    """Bind chats from before chats had a directory to one."""

    session_ids: list[str] = Field(min_length=1, max_length=1000)
    root: str = Field(min_length=1, max_length=4096)


class AssociateResponse(BaseModel):
    # The chats now bound (those already bound, or gone, are left out).
    associated: list[str] = Field(default_factory=list)
    root: str


class DesktopInfo(BaseModel):
    """``POST /api/workspace/reveal`` / ``edit``, as this machine does them."""

    # Selects it in Finder / in Explorer; "folder": opens the folder (Linux).
    reveal: Literal["finder", "explorer", "folder"]
    edit: bool


class UpdateInfo(BaseModel):
    """A newer lovia on PyPI, and the command that installs it here."""

    latest: str
    command: str


class Features(BaseModel):
    """What this server can do (``ServerInfo.features``). Every key is always
    present; what every server has (schedules, ``/api/events``) has no key."""

    # The store has a checkpointer: an interrupted run can be resumed.
    checkpointing: bool
    # New chats get a generated title.
    titles: bool
    # Voice input, as configured at this moment (Settings can turn it on and
    # off while the server runs).
    transcription: bool
    # Some agent has a workspace / the Memory plugin.
    workspace: bool
    memory: bool
    # Edit-and-resend / regenerate need the store's off-protocol rewind (both
    # bundled stores have it; custom ones may not).
    rewind: bool
    # /api/config exists: the server is configured from the UI
    # (``default_app`` only — never an app from ``create_app``).
    settings: bool
    # A chat may pick its own model (a request's ``model``, a session PATCH):
    # where there are models to pick from.
    chat_model: bool
    # create_app(workspaces=): chats pick a mode, and a directory from
    # GET /api/workspaces (whose can_add says if any beyond the agent's own
    # may be added).
    workspace_switch: bool
    # /api/originals: the earlier versions of the files a chat's file tools
    # wrote, with a diff and a restore.
    originals: bool
    # /api/extensions: extensions can be installed and managed.
    extensions: bool
    # POST /api/extensions/restart: the server starts itself again
    # (``lovia web`` only).
    restart: bool


class ServerInfo(BaseModel):
    """Server-level capabilities, for a custom UI to introspect on load."""

    title: str
    agents: list[str] = Field(default_factory=list)
    default_agent: str | None = None
    version: str | None = None
    # False only when the CLI serves its not-yet-configured state (no agents
    # to chat with until /api/config receives a model).
    configured: bool = True
    features: Features
    # The longest take voice input's service accepts, in seconds, where it
    # is known: the page stops recording just short of it. None: the page's
    # own cap.
    take_seconds: int | None = None
    # Per-chat permission modes; None when chats can't pick one.
    workspace_modes: WorkspaceModesInfo | None = None
    # The desktop actions on this machine; None when the server offers none.
    desktop: DesktopInfo | None = None
    # A newer lovia, where the server checks (``lovia web`` only); None when
    # it is up to date, doesn't know yet, or doesn't check.
    update: UpdateInfo | None = None


class Attachment(BaseModel):
    """One file a message carries: an upload, or a workspace file.

    * An upload names what ``POST /api/sessions/{id}/attachments`` returned
      (``name``, no ``path``); it is looked up in the chat's attachment
      folder, and only a plain file name is accepted.
    * A workspace file (the Files panel's "attach") gives its ``path``, which
      the server re-validates against the chat's workspace root before
      reading it — never trusting the client's path, so a traversal attempt
      is dropped. ``name`` is then only a label.
    """

    path: str | None = Field(default=None, max_length=1024)
    mime: str = Field(max_length=255)
    kind: Literal["image", "file"]
    name: str | None = Field(default=None, max_length=255)

    @model_validator(mode="after")
    def _names_its_file(self) -> "Attachment":
        if self.path is None and not self.name:
            raise ValueError("an attachment needs a name (an upload) or a path")
        return self


class ChatRequest(BaseModel):
    # Sanity bound on message size, deliberately generous: this server is driven
    # with very large prompts (up to ~1M-token contexts), so a small cap would
    # reject legitimate input. Not a fast-fail DoS guard — Starlette buffers the
    # body before validation — so true body-size limits belong at the ASGI layer
    # (behind a reverse proxy).
    message: str = Field(max_length=10_000_000)
    session_id: str | None = None
    # Applies to new sessions only: an existing session always continues with
    # the agent it was created with (so a stale tab can't switch a chat's brain
    # mid-conversation), falling back to this when that agent is gone.
    agent: str | None = None
    # Composer attachments for this turn (images/files already uploaded to the
    # workspace). Empty/None is the plain text-only path. Capped to keep one
    # turn's payload bounded.
    attachments: list[Attachment] | None = Field(default=None, max_length=20)
    # The page's context for a run this message starts (window.lovia's
    # provideContext): handed to create_app(run_deps=...) as trigger.client.
    # Ignored when the message joins a live run, which keeps its own.
    context: dict[str, Any] | None = None
    # A stream request for a chat with a live run: "inject" steers the message
    # into that run (its next turn); "reject" answers 409 run_active and never
    # injects — for a message meant to start a run of its own (a follow-up).
    busy: Literal["inject", "reject"] = "inject"
    # A new chat's permission mode, on a server with create_app(workspaces=);
    # like ``agent``, an existing chat keeps its own (PATCH the session to
    # change it).
    workspace_mode: Literal["readonly", "coding", "trusted"] | None = None
    # A new chat's directory (an absolute path; ``~`` expands), on a server
    # with create_app(workspaces=); None: the agent's own. Fixed for the
    # chat's life — an existing chat ignores it.
    workspace_root: str | None = Field(default=None, max_length=4096)
    # The run's model, on a server whose chats pick one
    # (``features.chat_model``); an explicit null: the server's default. A new
    # chat keeps it as its own; for an existing one it is this message's run's
    # alone (PATCH the session to change the chat's), and left out, the
    # chat's own applies.
    model: str | None = Field(default=None, max_length=64)

    _bounded = field_validator("context")(lambda value: _bounded_context(value))


class InjectRequest(BaseModel):
    session_id: str
    message: str = Field(max_length=10_000_000)
    # As ChatRequest.attachments: they ride the steer into the run.
    attachments: list[Attachment] | None = Field(default=None, max_length=20)
    # A unique id of the sender's own for this message: what the answer, the
    # run's ``input_injected`` / ``input_rejected`` frame and ``/uninject``
    # name it by. One is made when left out.
    id: str | None = Field(default=None, min_length=1, max_length=64)


class InjectCancelRequest(BaseModel):
    session_id: str
    id: str = Field(max_length=64)


class SendNowRequest(BaseModel):
    """Have the run read its waiting messages now (``Mailbox.interrupt``)."""

    session_id: str
    # The run the page shows: a click meant for an earlier run does nothing.
    run_id: str = Field(max_length=64)
    # A waiting message of that run: the request lasts while it waits.
    id: str = Field(max_length=64)


class ChatResponse(BaseModel):
    output: Any
    # ``output`` is the run's last tool result, from a ``return_direct`` tool.
    direct: bool = False
    session_id: str | None
    usage: dict[str, int]


class ApprovalRequest(BaseModel):
    session_id: str
    call_id: str
    decision: Literal["approve", "deny"]
    # Approve only: also remember this approval for the chat, under the
    # request's own ``scopes`` (the server takes them from the pending
    # request — a client cannot widen them). Ignored when it offers none.
    remember: bool = False
    # With ``remember``: only these of the request's scopes (the user's pick
    # on the card); omitted = all of them. One the request does not offer is
    # a 400.
    scopes: list[str] | None = None
    # Deny only: why — passed to the model with the denial so it can change
    # course instead of retrying.
    reason: str = ""


class ApprovalResponse(BaseModel):
    ok: bool
    # Whether the approval was remembered. False when not asked, when the
    # request had no scopes, or when saving failed (the call still went ahead).
    remembered: bool = False
    # True when the answer resumed a run suspended on this request: it runs
    # again now, and a page attaches to it with POST /api/chat/reconnect.
    resumed: bool = False


class GrantInfo(BaseModel):
    """One remembered approval of a chat."""

    scope: str
    # Agent name + workspace root the approval was given under (opaque key).
    context: str
    created_at: float
    # Whether it applies to the chat as served now (same agent and root). A
    # grant from another binding stays listed but inert until revoked.
    active: bool


class AnswerRequest(BaseModel):
    """Answer the session's pending ``ask_human`` question.

    Session-scoped on purpose: ``ask_human`` is an execution barrier and a
    session has one live run, so "the pending question" is unambiguous —
    no question/call id needed.
    """

    session_id: str
    answer: str


class ElicitRequest(BaseModel):
    """Answer request ``id`` of the session, which an MCP server asked in the
    middle of a tool call (the ``elicitation`` frame)."""

    session_id: str
    id: str
    action: Literal["accept", "decline"]
    # The form's values, for ``accept``; a link has none.
    content: dict[str, str | int | float | bool | list[str] | None] | None = None


class EntryAt(BaseModel):
    """An entry of a chat's record: its run's id and its place in that run's
    entries (``Segment.entries``). It never names another entry: runs are
    only appended, and a rewind cuts a run's tail. ``openChat(id, { entry })``
    on the page takes one."""

    run: str
    index: int


class MessageAt(BaseModel):
    """The entries of its run a message is made of, ``first`` to ``last``
    inclusive (an answer holds its reasoning, text and calls)."""

    run: str
    first: int
    last: int


class ToolImageOut(BaseModel):
    """Stub for one image carried by a tool result.

    ``index`` counts the *image* parts of that result (0-based); the client
    fetches the bytes from
    ``/api/sessions/{sid}/tool-images/{call_id}/{index}`` — transcript-served,
    never inlined, so session payloads stay light.
    """

    index: int
    mime_type: str | None = None


class MessageOut(BaseModel):
    role: Role | Literal["context_compacted"]
    content: Any
    # A user message's stable id (see api/serialization.py user_turn_refs);
    # None until its run has finished.
    ref: str | None = None
    # The entries it is made of, so an EntryAt finds its message; None until
    # its run has finished, and on a compaction card.
    at: MessageAt | None = None
    # Who produced a user message (InputEntry.origin): "subagent" for a
    # task's report, say. None when its record names none.
    origin: str | None = None
    reasoning: str | None = None
    tool_call_id: str | None = None
    name: str | None = None
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    timestamp: float | None = None
    # Seconds its run took, on a run's last answer — set when the run's segment
    # recorded its timing (``Segment.meta["timing"]``), else None.
    duration: float | None = None
    # True for a ``tool`` message whose stored result was an error, so replayed
    # sessions keep the red error styling the live SSE stream applies.
    is_error: bool = False
    # Image stubs for a ``tool`` message whose result carried image parts.
    images: list[ToolImageOut] = Field(default_factory=list)
    # For a ``tool`` message whose call started a leg of a subagent task: the
    # task's spawn id, as the live ``tool_call_completed`` frame carried it.
    task: str | None = None
    # True for the ``tool`` message that is its run's answer: a
    # ``return_direct`` tool ended the run (``Segment.meta["direct"]``).
    direct: bool = False
    # True on the last message (bar tool results) of a run whose answer was cut
    # at the output limit (``Segment.meta["cut"]``): the answer itself, or, when
    # nothing of it was kept, what came before it.
    cut: bool = False
    # Populated only for a synthetic ``role="context_compacted"`` entry: the
    # persisted compaction notice ({reason, reactive, summary, tokens_before,
    # tokens_after, detail}) that ``renderHistory`` replays. ``None`` for every
    # real message.
    compaction: dict[str, Any] | None = None


class SessionOrigin(BaseModel):
    """Where a chat came from. Provenance only: deleting the source leaves
    the chat alone (unlike ``parent_id``, which deletes with its chat)."""

    # "fork": copied from the source. "spawn": started by the source's agent
    # (the start_session tool), with none of its history. "schedule": created
    # by a schedule's fire — the source is ``schedule_id``, not a chat.
    kind: Literal["fork", "spawn", "schedule"]
    session_id: str | None = None
    schedule_id: str | None = None
    # The source's user message a fork was cut before; None for a whole copy.
    ref: str | None = None
    # The source as it is now: its title (a schedule's name), and whether it
    # still exists.
    title: str | None = None
    exists: bool = True


class RunErrorOut(BaseModel):
    """Why a run did not complete — the one shape of it, on a chat, a chat's
    summary, a run record, a schedule and the ``run_finished`` event."""

    message: str
    # A RunErrorCode (lovia/web/errors.py), always.
    code: str

    @classmethod
    def recorded(
        cls, message: str | None, code: str | None, status: str
    ) -> RunErrorOut | None:
        """A run record's ``error`` / ``error_code`` / ``status`` as the API
        tells them; None when it holds no error.

        A record keeps a code only when an exception ended the run. A stop
        keeps none — the user's and a shutdown's both read ``cancelled`` —
        nor does a schedule's fire that started no run, nor a record from
        before codes were kept: those read ``internal``, "anything else".
        """
        if not message:
            return None
        if not code:
            stopped = status == "cancelled" or message == "cancelled"
            code = "cancelled" if stopped else "internal"
        return cls(message=message, code=code)


class ApprovalOut(BaseModel):
    """How a call that asked for approval was settled — what its live
    ``approval_resolved`` frame (or remembered approvals' note) said, for a
    page drawing the chat afterwards."""

    # The call's tool and its arguments (JSON text; null when too long to
    # keep): a provider may reuse a call id for another call.
    name: str
    arguments: str | None = None
    # ``auto``: answered by remembered approvals before anyone saw it;
    # ``superseded``: denied by send now (cause ``cancel``), a new message
    # came first.
    outcome: Literal["approve", "deny", "cancel", "superseded", "auto"]
    # The frame's ``cause``; null for ``auto``. ``reviewer``: the agent's
    # approval_handler approved it before anyone was asked.
    cause: Literal["user", "cancel", "policy", "reviewer"] | None = None
    # A person's reason for a denial; empty otherwise.
    reason: str = ""
    # What the request asked to be allowed (``["shell:git push"]``).
    scopes: list[str] = Field(default_factory=list)
    decided_at: float


class SessionDetail(BaseModel):
    id: str
    title: str | None = None
    agent: str | None = None
    created_at: float
    updated_at: float
    entries: list[MessageOut] = Field(default_factory=list)
    active_run_id: str | None = None
    # What a suspended run waits on, with ``active_run_id`` null: show it;
    # answering it resumes the run. ``kind`` "approval": an approval card (its
    # approval_required frame); "question": an ask_human question, as
    # ``{id, name, arguments, question}``, answered with POST /api/chat/answer;
    # "call": another tool that put its answer off, as ``{id, name,
    # arguments}`` — a message to the chat resumes it; "message": a run cut
    # off by a limit or a failure, as ``{reason, error}`` (``reason``
    # "max_turns", "budget" or "error") — the next message continues it.
    waiting: dict[str, Any] | None = None
    # The chat's last run, when it failed for good and nothing ran since: its
    # error — what the run's ``run_failed`` frame said, for a page opened
    # afterwards.
    last_error: RunErrorOut | None = None
    pinned: bool = False
    # Put away by the user: left out of GET /api/sessions unless asked for.
    archived: bool = False
    # Set on a subagent task session: the chat that spawned it — the UI's
    # "back to parent chat" affordance.
    parent_id: str | None = None
    # Set on a fork, a spawn or a schedule's chat: where it came from — the
    # UI's link back.
    origin: SessionOrigin | None = None
    # The chat's permission mode as stored (None: the agent's own workspace);
    # a server that offers fewer modes runs a wider one capped down.
    workspace_mode: str | None = None
    # Bumped by each switch: of two reports of one chat's mode, the higher
    # revision is the newer, whatever order they arrive in.
    workspace_mode_rev: int = 0
    # The directory the chat works in (resolved, absolute); None: the agent
    # has no local workspace, or the chat predates directories (unassociated).
    workspace_root: str | None = None
    # The model the chat picked, where the server lets chats pick one
    # (``ServerInfo.features.chat_model``); None: the server's default.
    model: str | None = None
    # Clear finished: the marks of the chat's ended tasks and commands the
    # Background tab hides; see SessionPatch.background_cleared.
    background_cleared: list[str] = Field(default_factory=list)
    # How the chat's calls that asked for approval were settled, by call id.
    approvals: dict[str, ApprovalOut] = Field(default_factory=dict)
    # False: the store has no such chat (an id from another database, or one
    # deleted) — the rest is a placeholder; a first message starts it anew.
    exists: bool = True


class ChatSessionInfo(BaseModel):
    id: str
    title: str | None = None
    agent: str | None = None
    created_at: float
    updated_at: float
    pinned: bool = False
    archived: bool = False
    # Set on a subagent task session: the chat that spawned it. The UI groups
    # such sessions under a Tasks section instead of the chat list.
    parent_id: str | None = None
    # Task sessions only: the spawn the ``spawn_subagent`` result names (None
    # for one from before 0.9.285), and how the latest run stands — its status
    # ("completed", "failed", "cancelled", …) and, once over, how long it took
    # and when it ended.
    spawn_id: str | None = None
    last_run_status: RunRecordStatus | None = None
    last_run_seconds: float | None = None
    last_run_ended_at: float | None = None
    # Where the chat came from (see SessionDetail.origin). The sidebar marks
    # a "fork", since a branch starts with its source's title, and a
    # "schedule"'s chat.
    origin_kind: Literal["fork", "spawn", "schedule"] | None = None
    # See SessionDetail.workspace_mode / workspace_mode_rev / workspace_root.
    workspace_mode: str | None = None
    workspace_mode_rev: int = 0
    workspace_root: str | None = None
    # See SessionDetail.model.
    model: str | None = None
    # Background commands running in the chat's workspace session.
    processes_running: int = 0
    # A search result only: set when what was said in the chat matched, not
    # its title — a piece of that text around the match.
    snippet: str | None = None
    # With a snippet: the entry it is in, where opening the chat lands.
    entry: EntryAt | None = None


class WaitsOn(BaseModel):
    """The call a run waits on a person for (see ``RunInfo.waits_on``)."""

    kind: Literal["approval", "question", "call", "elicitation"]
    id: str
    # The call's tool and its arguments (JSON text; null when too long, as in
    # ApprovalOut): what a page says the run waits on, without the chat.
    # An "elicitation" is an MCP server's own question, asked in the middle
    # of a call it does not name: ``id`` is the request's and ``name`` the
    # server's.
    name: str
    arguments: str | None = None


class StepInfo(BaseModel):
    """A tool call as one line needs it: its short, plain arguments only."""

    name: str
    args: dict[str, Any] = Field(default_factory=dict)


class SessionSummary(BaseModel):
    """A chat's run in short (``GET /api/sessions/{id}/summary``): what a
    subagent task was asked, what it is doing, and what it answered."""

    prompt: str
    # The tool call under way; None between calls and once over.
    step: StepInfo | None = None
    # The last answer, once no run is live or waiting.
    report: str | None = None
    # Why the latest run failed.
    error: RunErrorOut | None = None


class RunInfo(BaseModel):
    """A live supervised (background) run, or one suspended on an approval
    (``waiting``), for ``GET /api/runs``."""

    session_id: str
    # The run's id, stable across its auto-chained legs and a resume: the
    # one run_started / run_finished and GET /api/runs/history carry.
    run_id: str
    agent: str
    # "waiting": suspended on ``pending_approval``, holding no slot; answering
    # it resumes the run.
    status: Literal["running", "blocked_on_approval", "waiting"]
    turns: int
    # What started the run: "user" | "schedule:<id>" | "subagent:<session>"
    # (":fork" after it for a fork's) | "subagent-report:<task>" |
    # "subagent-message:<task>" | "spawn:<session>" — lets a UI tie a live
    # run back to what fired it.
    source: str = "user"
    # Epoch seconds when the run began — the sidebar's elapsed ticker.
    started_at: float | None = None
    # The approval it waits on (status "blocked_on_approval" or "waiting"), as
    # the run's own approval_required frame carries it — so a page can offer the card
    # outside that run's chat (a task's, in the chat that spawned it).
    pending_approval: dict[str, Any] | None = None
    # The tool call under way, None between calls.
    step: StepInfo | None = None
    # What the run waits on from a person, if anything: an approval card
    # ("blocked_on_approval", or "waiting" on one), an ask_human question or
    # another tool's wait ("waiting"), with the call's id — what a page tells
    # the user about, once per call.
    waits_on: WaitsOn | None = None


class RunRecordInfo(BaseModel):
    """A persisted run record, for ``GET /api/runs/history`` and per-schedule
    history — the durable "did that run succeed?" that outlives the process."""

    run_id: str
    # None for a schedule's fire that started no run, and for a run whose
    # chat was deleted: that record keeps its usage, times and model only.
    session_id: str | None = None
    agent: str | None = None
    # What started the run: "user" | "schedule:<id>".
    source: str
    # "skipped": ``error`` says why.
    status: RunRecordStatus
    # Why it did not complete; None for one that did, or still runs or waits.
    error: RunErrorOut | None = None
    started_at: float
    finished_at: float | None = None
    # Token spend, when known — the ``sse.usage_dict`` shape: input_tokens,
    # output_tokens, cache_read_tokens, cache_write_tokens, total_tokens and,
    # when known, last_input_tokens and context_window.
    usage: dict[str, int] | None = None
    # The name of the model the run's latest leg ran on (``AgentInfo.model``'s
    # value); None when it can't be named, and for a run from before.
    model: str | None = None
    # The name Settings → Models gives that model now; None when no profile
    # is on it, or the server has no model settings.
    model_label: str | None = None


class ScheduleSpec(BaseModel):
    """Create a scheduled background run.

    ``trigger_expr`` is the cron string (``cron``), interval seconds (``every``),
    or epoch timestamp (``at``). With ``session_id`` the fire continues that
    conversation; without it, a fresh session is created per fire.
    """

    input: str = Field(max_length=10_000_000)
    # Shown in place of the input's first line; None or blank: no name.
    name: str | None = Field(default=None, max_length=200)
    agent: str | None = None
    session_id: str | None = None
    # Where a fire's fresh chat works, as for a new chat (ChatRequest's
    # ``workspace_root`` / ``workspace_mode``); a continued chat keeps its own.
    workspace_root: str | None = Field(default=None, max_length=4096)
    workspace_mode: Literal["readonly", "coding", "trusted"] | None = None
    trigger_kind: TriggerKind
    trigger_expr: str = Field(max_length=200)
    # Stop condition: natural language, evaluated by each fired run itself
    # (the scheduler appends a cancel-yourself protocol to the fire's input).
    until: str | None = Field(default=None, max_length=2000)
    # Safety nets, enforced deterministically by the scheduler loop.
    max_fires: int | None = Field(default=None, ge=1)
    expires_at: float | None = None  # epoch seconds
    # The client context its fires run with — the page's, as for a message.
    context: dict[str, Any] | None = None

    _bounded = field_validator("context")(lambda value: _bounded_context(value))


class SchedulePatch(BaseModel):
    """Partial update for a schedule — any subset of fields.

    Changing the trigger revalidates it and recomputes ``next_fire``; resuming
    (``active: true``) also recomputes it so stale slots don't fire, and
    clears ``finished_reason`` (the schedule is live again, not "done").
    Passing ``session_id: null`` explicitly detaches the schedule (fresh
    session per fire); the same explicit-null-clears rule applies to
    ``name``, ``until``, ``max_fires`` and ``expires_at``; omitting a field
    keeps it. A new ``agent``, ``workspace_root`` or ``workspace_mode`` is
    checked as for a new chat.
    """

    input: str | None = Field(default=None, max_length=10_000_000)
    name: str | None = Field(default=None, max_length=200)
    agent: str | None = None
    session_id: str | None = None
    workspace_root: str | None = Field(default=None, max_length=4096)
    workspace_mode: Literal["readonly", "coding", "trusted"] | None = None
    trigger_kind: TriggerKind | None = None
    trigger_expr: str | None = Field(default=None, max_length=200)
    active: bool | None = None
    until: str | None = Field(default=None, max_length=2000)
    max_fires: int | None = Field(default=None, ge=1)
    expires_at: float | None = None


class ScheduleInfo(BaseModel):
    id: str
    name: str | None = None
    agent: str | None = None
    input: str
    session_id: str | None = None
    # The continued chat's title (None: untitled, or not stored yet).
    session_title: str | None = None
    # Where a fire's fresh chat works (None: the agent's own directory /
    # policy). A continued chat works where it always has.
    workspace_root: str | None = None
    workspace_mode: str | None = None
    trigger_kind: TriggerKind
    trigger_expr: str
    next_fire: float
    active: bool
    # Session of the most recent fire — lets a UI link to the run's results.
    last_session_id: str | None = None
    # Outcome of the schedule's most recent run, derived from its run records:
    # "ok" | "error" | None (never fired or still running); ``last_error``
    # is what is behind an "error".
    last_status: Literal["ok", "error"] | None = None
    last_error: RunErrorOut | None = None
    created_at: float
    updated_at: float
    # Stop condition + safety nets (see ScheduleSpec). ``fire_count`` counts
    # fire attempts; ``finished_reason`` is set when the schedule deactivated
    # itself (condition met / expired / max fires) — NULL on a plain pause.
    until: str | None = None
    max_fires: int | None = None
    expires_at: float | None = None
    fire_count: int = 0
    finished_reason: str | None = None


class SchedulePreviewRequest(BaseModel):
    trigger_kind: TriggerKind
    trigger_expr: str = Field(max_length=200)


class SchedulePreview(BaseModel):
    """A trigger's next fires if it were saved now, so a form shows them
    before saving."""

    # Epoch seconds, soonest first; one for an ``at``.
    next_fires: list[float]
    # The server's offset from UTC now, in seconds east: cron fields match
    # the server's wall clock, which a page in another zone should say.
    utc_offset: int


class RewindRequest(BaseModel):
    # The user message to rewind to: everything from it onward is dropped
    # (edit-and-resend / regenerate then send a fresh message). Give one of:
    # `ref` (MessageOut.ref) — preferred, since it can't land on another
    # message when the chat changed elsewhere since the client rendered it —
    # or `user_turn`, its 0-based place among the transcript's user messages
    # (the order a UI renders its user bubbles), for a turn with no ref yet.
    ref: str | None = None
    user_turn: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _one_target(self) -> RewindRequest:
        if (self.ref is None) == (self.user_turn is None):
            raise ValueError("give exactly one of ref, user_turn")
        return self


class ForkRequest(BaseModel):
    # A user message's ref (MessageOut.ref): the fork keeps everything before
    # it. Omitted: copy the whole chat.
    ref: str | None = Field(default=None, max_length=200)


class ForkResponse(BaseModel):
    session_id: str  # the new chat


class RewindResponse(BaseModel):
    removed: int  # flat transcript entries dropped
    # The authoritative post-rewind view (same shape as SessionDetail.entries)
    # so the client re-renders without a second fetch.
    entries: list[MessageOut] = Field(default_factory=list)


class SessionPatch(BaseModel):
    """Partial update for a session — rename, (un)pin, (un)archive, switch its
    permission mode or model, clear its finished background work; applies
    whichever fields are set. ``model`` tells an explicit ``null`` from a
    field left out."""

    # "" (or only spaces) clears the title; no generated title replaces it.
    title: str | None = Field(default=None, max_length=120)
    pinned: bool | None = None
    # Archiving unpins; pinning (or a message from the user) brings back.
    archived: bool | None = None
    # Applies at once, to the chat and its tasks: a live run's next tool call
    # is judged by it (its tools stay those it began with).
    workspace_mode: Literal["readonly", "coding", "trusted"] | None = None
    # Only for a chat with no directory yet (from before chats had one):
    # bind it, once — see POST /api/sessions/associate.
    workspace_root: str | None = Field(default=None, min_length=1, max_length=4096)
    # Applies from the chat's next run; a live run keeps the model it began on.
    model: str | None = Field(default=None, max_length=64)
    # Clear finished: the whole list of what the Background tab hides — the
    # web UI's marks of ended items (`cmd:<process id>`, `task:<id>@<end>`);
    # [] hides nothing. Opaque to the server; repeats are dropped.
    background_cleared: (
        list[Annotated[str, Field(min_length=1, max_length=200)]] | None
    ) = Field(default=None, max_length=1000)

    @field_validator("background_cleared")
    @classmethod
    def _once_each(cls, marks: list[str] | None) -> list[str] | None:
        return None if marks is None else list(dict.fromkeys(marks))


class TodoItemOut(BaseModel):
    content: str
    status: TodoStatus
    active_form: str | None = None


class TodosResponse(BaseModel):
    todos: list[TodoItemOut] = Field(default_factory=list)


class Transcription(BaseModel):
    """A take's text; empty when nothing was recognised."""

    text: str
