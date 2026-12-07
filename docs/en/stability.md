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
| `lovia` | Including `lovia.events`: the event classes a stream yields |
| `lovia.tools` | |
| `lovia.plugins` and `lovia.plugins.mcp` | |
| `lovia.workspace` | |
| `lovia.providers` | Plus the `lovia.providers` entry-point group for [third-party providers](providers.md#custom-providers) |
| `lovia.transcript` | The entry and delta types providers and plugins work with |
| `lovia.stores` | |
| `lovia.tracing` | |
| `lovia.testing` | |
| `lovia.context` | Except the Stage API (see below) |
| `lovia.web` | The Python API only |

**HTTP API** — the routes, request and response shapes, error codes and SSE
frames in [HTTP API](http-api.md), except `/api/config`, `/api/config/*` and
`/api/originals*`.

**The web page** — the public surfaces listed under
[Customizing the page](web-customizing.md): template blocks,
design tokens, `data-part` attributes, `data-i18n` keys and `window.lovia`.
`lovia web contract` prints their names as JSON, read from the installed page:
the version, `blocks`, `tokens`, `parts`, `messages` (the i18n keys) and `api`
(`window.lovia`'s members and events). A rename there would otherwise resolve
to nothing, silently — snapshot it in your tests and diff on upgrade. Every
key the page writes to `localStorage` and `sessionStorage` starts with
`lovia-`; the individual key names are internal.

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
`LOVIA_EMBEDDING_BASE_URL` / `LOVIA_EMBEDDING_API_KEY`.

## Not covered

These may change in any release:

- `lovia.runtime`.
- `lovia.context`'s Stage API: `Stage`, `StageContext`, the stage classes
  (`OffloadToolResults`, `ClearToolResults`, `SummarizeHistory`) and
  `Compaction(stages=...)`, and the prompt constants
  (`SUMMARY_SYSTEM_PROMPT`, `SUMMARY_WRAPPER`, `REQUIRED_SECTIONS`).
- `lovia.web`'s submodules — `lovia.web.api`, `lovia.web.config` (the CLI's
  model configuration), `lovia.web.builder` and the rest. Only what
  `lovia.web` itself exports is covered.
- Any name starting with `_`.
- The page's DOM structure, CSS class names, element ids and JavaScript
  modules, `api.js` among them.
- The `/api/config`, `/api/config/*` and `/api/originals*` routes: they serve
  the CLI's built-in settings UI and Files panel.
- Voice input, while it is experimental: `POST /api/transcribe`,
  `create_app(transcribe=)` and `lovia.web.transcribe`.
- Text written for the model or for people: built-in prompts, tool
  descriptions, compaction markers and log messages.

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
