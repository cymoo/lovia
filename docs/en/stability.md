# Stability

What lovia 1.0 promises to keep working across releases, what it doesn't, and
which stored data a newer lovia still reads.

## The policy

- **Before 1.0**, breaking changes ship in patch releases.
- **From 1.0 on**, renaming or removing anything covered below keeps a
  deprecation shim for at least one minor release.

[Upgrading](upgrading.md) lists the breaking changes release by release.

## Covered

**Python API** — the names in `__all__` of these modules:

| Module | Notes |
| --- | --- |
| `lovia` | |
| `lovia.events` | The event classes a stream yields, and their category bases |
| `lovia.tools` | |
| `lovia.plugins` and `lovia.plugins.mcp` | |
| `lovia.workspace` | |
| `lovia.providers` | Plus the `lovia.providers` entry-point group for [third-party providers](providers.md#custom-providers) |
| `lovia.transcript` | The entry and delta types providers and plugins work with |
| `lovia.stores` | |
| `lovia.tracing` | |
| `lovia.testing` | |
| `lovia.context` | |
| `lovia.web` | The Python API only |

A covered class keeps the constructor arguments, methods and fields the docs
name; its other public members are not covered. A new field on a dataclass,
in an HTTP response or in an SSE frame is not a breaking change. Three
classes have many more members than are promised:

- `ChatStore`: `sqlite()`, `in_memory()`, the constructor, `get`, `list`,
  `search`, `delete`, `upsert`, `list_schedules` and `get_ui_data`.
- `ChatMeta`: `id`, `title`, `agent`, `created_at`, `updated_at`, `pinned`,
  `archived` and `parent_id`.
- `ctx.workspace`: `read_text`, `write_text`, `edit_text`, `list_files`,
  `grep`, `run`, `decide_path`, `decide_command`, and the result fields the
  docs name. Its process methods and the names of the result classes are not
  covered.

Of `client_options()`, what [Networking](providers.md#networking-timeouts-proxies-tls)
shows is covered — splatted into an `httpx.AsyncClient`, and its `trust_env`;
its other parameters are lovia's own.

`ApprovalRequired.review()` keeps the contract
[Tool approval](tools.md#tool-approval) gives it: advice only — `"allow"` or
`"ask"`, settling nothing; `"allow"` for an explicit yes alone; the
`approval_handler` asked once per request, and a request reviewed and left
unresolved denied. `"ask"` decides nothing: a person does. A reviewer's yes
in `lovia web` is `approval_resolved`'s `cause: "reviewer"`.

**HTTP API** — the routes, request and response shapes, error codes and SSE
frames in [HTTP API](http-api.md), except the routes it marks **UI-internal**
([listed below](#not-covered)).

**The web page** — these surfaces from
[Customizing the page](web-customizing.md):

- The template blocks, the `--lv-` design tokens, the
  [form controls'](web-extensions.md#form-controls) class names and all of
  `window.lovia`.
- The structural `data-part` names: `sidebar`, `sidebar-header`,
  `sidebar-nav`, `topbar`, `topbar-actions`, `transcript`, `turn`, `tool`,
  `composer`, `welcome`, `view`, `sessions`, `new-chat` and `language`. The
  page's other parts may change.
- How wording is replaced: `ChatUI(messages=)`, the `data-i18n`,
  `data-i18n-title`, `data-i18n-aria` and `data-i18n-placeholder` attributes,
  `lovia.t`, and the fallback to English. The page's own key names may
  change.

`lovia web contract` prints the names as JSON, read from the installed page:
the version, `blocks`, `tokens`, `parts`, `messages` (the i18n keys) and `api`
(`window.lovia`'s members and events) — every part and key, the ones that may
change too — and `extensions`, an extension's names (below). A rename there would otherwise resolve to nothing, silently —
snapshot it in your tests and diff on upgrade. Every key the page writes to
`localStorage` and `sessionStorage` starts with `lovia-`; the individual key
names are internal.

**Web extensions** — what an extension's author uses.
[Installable extensions](web-writing-extensions.md) and
[chat bridges](web-bridges.md) are in beta: before 1.0 they change as the
rest does, and these are the names 1.0 keeps:

| Surface | Covered |
| --- | --- |
| `lovia.web.extensions` | `Extension` and `ExtensionContext`, with the fields and methods the docs name |
| The `lovia.web.extensions` entry point group | The id rule (the entry point's name: lowercase letters, digits and `-`), the function's signature (an `ExtensionContext` in, an `Extension` out), one entry point per package |
| `ctx.events()` | lovia's lifecycle events as they are sent, between its own `("open", {})` at each (re)connection and `("close", {})` when a connected stream ends |
| `ctx.data` | Kept across updates, deleted on removal |
| `/ext/<id>/` | The route prefix, behind the API's authentication; `static/` under it served without |
| `lovia.web.bridge` | `Bridge`, `File`, `Folder`, `Text`, `Ask`, `Notice`, `Typing` and `Send`, with the members [Chat bridges](web-bridges.md) names; `Bridge.folders()` is how an extension lists the folders to pick from |
| `lovia.web.testing` | `serve_extension` and `ServedExtension`, with the arguments and fields [Testing one](web-writing-extensions.md#testing-one) names |
| `lovia web contract` | Its `extensions` key: `entry_point`, `fields`, `context`, `bridge`, `testing` and `connection_events` |

**Built-in tool names** — `read_file`, `shell`, `todo_write`, `recall_tool_result`
and the rest. A name is stored in every transcript that called it, and tool
cards, approval rules and evals match on it, so renaming one is a breaking
change.

**Commands and environment variables** — the `lovia` and `lovia web`
commands, their subcommands and flags (`lovia web --help`), and the
environment variables the docs name: the CLI's in
[CLI options](web-ui.md#cli-options), the providers' in
[Model strings](providers.md#model-strings) and
[Networking](providers.md#networking-timeouts-proxies-tls), plus
`LOVIA_EMBEDDING_BASE_URL` / `LOVIA_EMBEDDING_API_KEY`. The exceptions are
[listed below](#not-covered).

## Not covered

These may change in any release:

- `lovia.runtime`.
- A name outside the `__all__` of the modules in the table, such as one you
  can import only from a submodule.
- The experimental seams, whichever module exports their names:
    - a custom `ContextPolicy` or `Summarizer`, and the Stage API (`Stage`,
      the stage classes, `Compaction(stages=...)`, the summary prompt
      constants);
    - Memory's `index=` and `notes=`;
    - Skills' sources (`SkillSource`, `SkillCatalog`);
    - Subagents' `run_child` and `ChildSpec`;
    - a tool's `policies=`;
    - a custom `Checkpointer` (`RunHead`, `RunSnapshot`);
    - a custom workspace backend, and the `ShellExecutor` seam.
- What the rule packs hold — `READ_ONLY`, `DEV_TOOLS`, `IRREVERSIBLE`,
  `DEFAULT_BASELINE`. The names are covered; the commands and paths inside
  them are not.
- `lovia.web`'s other submodules — `lovia.web.api`, `lovia.web.config` (the
  CLI's model configuration), `lovia.web.builder` and the rest. Only what
  `lovia.web` itself exports, and the extension modules above, are covered.
- Any name starting with `_`.
- The page's DOM structure, CSS class names (but the form controls'),
  element ids and JavaScript modules, `api.js` among them.
- The page's `data-part` names outside the structural set above, and its
  i18n key names.
- The routes that serve the built-in page alone (**UI-internal** in
  [HTTP API](http-api.md)): `/api/config*`, `/api/originals*`,
  `/api/workspace*`, `/api/workspaces*`, `/api/sessions/associate`,
  `/api/sessions/{id}/processes*`, `/api/sessions/{id}/summary`,
  `/api/sessions/{id}/grants*`, `/api/skills`, `/api/memory`,
  `/api/schedules/preview`, `/api/chat/send_now` and `/api/chat/uninject`;
  the `per_workspace=` parameter of `GET /api/sessions`; and the
  `background_cleared` field of `PATCH /api/sessions/{id}`.
- Voice input, while it is experimental: `POST /api/transcribe`,
  `create_app(transcribe=)` and `lovia.web.transcribe`.
- Of extensions: the `/api/extensions` routes; the `<home>/extensions/` and
  `<home>/dev-extensions/` layouts (the `site-…` directories,
  `extension.json`, `.removed`) and the `bridge.json` a bridge keeps; how the
  test server is built; loading one
  [in an app of your own](web-writing-extensions.md#in-an-app-of-your-own) (`Extensions`,
  `api_base_url`), while it is experimental; and `window.lovia.preact`, which
  follows the page's Preact major.
- Opening a chat at a message, while it is in beta: the `entry` option of
  `lovia.openChat`, the `entry` of a search hit and the `at` of a message in
  `GET /api/sessions/{id}`.
- Of the CLI: `--dev-extension` (beta, with extensions), `--reload` and
  `--reload-dir`, what `--check` prints, the files
  `lovia web init` scaffolds, and the `LOVIA_MAX_UPLOAD_MB`,
  `LOVIA_UPLOAD_ALLOWED_EXT` and `LOVIA_MAX_PROCESS_LOGS_MB` variables.
- Text written for the model or for people: built-in prompts, tool
  descriptions, compaction markers, log messages, and the text of
  `SURFACE_NOTE` and `FENCE_NOTE`.

## Stored data

A newer lovia reads what an older one wrote:

| Data | Compatibility |
| --- | --- |
| `TranscriptEntry` JSON (`entry_to_dict` / `entry_from_dict`) | Unknown fields are ignored; an unknown `type` raises `ValueError` |
| SQLite stores (sessions, checkpoints, the web chat store, the memory indexes) | Each store's schema version is kept in a `lovia_schema` table and migrations are append-only. A database a newer lovia migrated is refused, not misread |
| `Segment.meta["context_state"]` | Carries its own `version`; state from another version is dropped and recomputed |
| `Segment.meta["timing"]` | `{"started_at", "finished_at"}` in epoch seconds; absent on older segments |
| `Segment.meta["calibration"]` | `{"input_tokens", "view_id"}`: the run's final real input count and the view it measured; absent or malformed means one skipped calibration sample |
| `Segment.meta["context_notice"]` | A list of `CompactionNotice` dicts, each with its `position`; an older segment's single dict (no position) is read as placed at its run's end |
| The `lovia_ui` envelope in tool output | `{"lovia_ui": {"kind", "props" or "from_args", "data"?}}` (see [UI components](web-extensions.md#ui-components)) |
| Message refs | `"<run_id>:<n>"` |
| Built-in tool names | As above |
| `MEMORY.md` | One `- fact` per line; other lines are ignored, so people can edit it |
| `FileResultStore` | One `<key>.txt` file per stored value |
| `config.json` in the `lovia web` home (`~/.lovia` by default) or a `create_app(settings_dir=)` directory | Unknown fields are ignored. A file an older lovia wrote is read; when its `version` goes up, older files are still read |
