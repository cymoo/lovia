# AGENTS.md

Onboarding for AI coding assistants. Kept deliberately tight. The one-page map
of the internals is [docs/architecture.md](docs/architecture.md); the reasoning
behind a subsystem is in its `docs/design/*.md`. Read both for the part you are
about to change.

## What this is

**lovia** — a lightweight, provider-neutral agent framework for Python, and `lovia web`, the
local assistant built on it. Minimal hard-dep core (`httpx`, `pydantic`, `pyyaml`); every other
capability (MCP, web, PDF, …) is an opt-in extra.

## Setup & commands

```bash
pip install -e .[dev]      # core + dev tooling
pip install -e .[mcp]      # optional: MCP support
pip install -e .[web]      # optional: FastAPI + chat UI
```

Python 3.10+. Run every Python command through the repo virtualenv: `.venv/bin/python -m …`.

| Task | Command |
| --- | --- |
| Test (all) | `pytest` |
| Test (one) | `pytest tests/test_runner.py::test_plain_text_run` |
| Coverage | `pytest --cov=lovia --cov-report=term-missing` |
| Lint / format | `ruff check .` / `ruff format .` |
| Type-check | `mypy lovia` |
| Web JS (type-check / unit tests) | `npx -p typescript@7.0.2 tsc -p lovia/web/static/jsconfig.json` / `node --test tests/web/js/*.test.mjs` |
| `lovia.d.ts` in strict TS | `npx -p typescript@7.0.2 tsc -p tests/web/ts/tsconfig.json` |
| Web UI in a browser | `pytest tests/web/browser` (needs `playwright` + Chromium; skipped without) |

`asyncio_mode = auto` — async tests need no `@pytest.mark.asyncio`. Tests use `ScriptedProvider`
(`lovia.testing`): deterministic, no network. Live-endpoint tests are gated behind
`@pytest.mark.live_provider`; run with `LOVIA_LIVE_TESTS=1 pytest -m live_provider`.
Browser tests wait for `domcontentloaded`, never `networkidle` — the page's SSE stream never goes idle.

## Architecture (orientation — full map in docs/architecture.md)

- **Three layers, each strictly downstream**: core (everything outside `workspace/` + `web/`) →
  `workspace/` (fs + exec) → `web/` (HTTP/SSE/UI). Core never imports workspace or web.
- **`runner.py` is a thin, stateless facade.** Real orchestration is `runtime/loop.py`; `RunLoop`
  is the *only* module that owns mutable state. Trace a run from `RunLoop.stream()`, not `Runner.run()`.
- **Two transcript forms**: `TranscriptEntry` (`transcript.py`) is canonical; `Message` (`messages.py`)
  is a lossy chat-shaped view derived from it. Providers receive `list[TranscriptEntry]`, never `Message`.
- **`Plugin` (`plugins/base.py`) is the one extension axis** — MCP, Skills, Todo, Memory, and the
  Workspace are all plugins. A workspace sets `ctx.workspace` in its `setup`, so list it first.
- **Compaction is view-only**: it shapes the per-call view sent to the provider, never the transcript or Session.

## Web (`lovia/web/`)

- **No second loop.** `RunSupervisor` (`supervisor.py`) runs one `Runner.stream()` per chat and turns
  its events into SSE; stop, suspend and resume are the core's own mechanisms, driven from HTTP.
- **Two entry points, one app.** `lovia web` serves `default_app()` (`default.py`); embedders call
  `create_app(agent)` (`app.py`). A change to settings or behavior must work in both.
- **The page has no build step**: ES modules from `static/js/main.js`, Preact + hooks + htm vendored in
  `static/vendor/`. `chat/chat.js` and `render/` stay imperative; the rest is Preact components.
  `core/` (API client, store, i18n, `window.lovia`) and `ui/` (shared widgets) sit under the feature
  folders (`chat/`, `render/`, `files/`, `settings/`, `sidebar/`, …) and never import them; no static
  import cycles (`tests/web/js/layers.test.mjs`). `chat.js` is the hub: modules split out of it import
  nothing from it and get what they need through an `init…()`/`bind…()` call.
- **Public contracts**: `window.lovia` and `static/lovia.d.ts`, the HTTP API, and the extension `ctx` are
  covered by `docs/en/stability.md` — change them like the Python API.
- Every string goes through `t()` with both `core/i18n/en.js` and `zh.js`; classes are `lv-*`, tokens
  `--lv-*`, rules inside `@layer lovia`.
- API routers use `GuardedRoute` (`api/routing.py`) so auth runs before a body is read.
- `config.json` carries `CONFIG_VERSION` (`config/schema.py`); bumping it means writing the migration.
- Everything `lovia web` keeps lives in its home (`~/.lovia`), never in the user's project.
- The reasoning behind a web feature is in `docs/design/web-*.md`.

## Things that will bite you

- `Agent` is **immutable by convention** — use `clone(**overrides)`, never mutate in place.
- A compaction stage must never mutate `state.transcript`/the `Session`, nor *undo* a sticky decision —
  monotonic decisions are what keep the prompt prefix byte-stable and provider caches warm.
- `Session` is **append-only** and distinct from the checkpointer (session = *finished* runs — a
  run that completed, or one the caller finalized, e.g. the web UI on stop; checkpoint = the run
  that may still resume). The runner auto-appends only on success; finalizing an interrupted run
  into the session is a caller decision. Don't add a `replace`.
- The workspace **session engine is stdlib-only**: the files in `workspace/remote/bundle.py:ENGINE`
  (`approvals.py`, `exceptions.py`, `workspace/`'s `local`, `policy`, `paths`, `command_guard`, `rules`,
  `errors`, `types`, `remote/serve`, `remote/wire`) import nothing third-party, not even the rest of
  lovia — a remote workspace ships them to a host where lovia isn't installed.
  `tests/workspace/test_engine_stdlib.py` enforces it; its result types are dataclasses for that reason.
- Dropping middle transcript entries? Cut only where `pair_safe_cuts()` (`context/render.py`) says it is
  safe, or you'll orphan tool-call/result pairs. Which call a result answers is decided in one place:
  `unanswered_tool_calls()` (`transcript.py`).
- Public-behavior change → sync **both** READMEs (`README.md` + `README-zh.md`), the cheatsheet pair,
  and the guide in `docs/en` + `docs/zh` (`scripts/check_docs.py` checks the two stay paired).
  The READMEs, this file and `docs/architecture.md` are fixtures of `tests/web/js/stream_blocks.test.mjs`:
  no raw HTML in them.

## Conventions (non-standard only)

- **Async-only** public API; `run_sync()` only wraps `asyncio.run()` — never fork logic across sync/async paths.
- **Pydantic v2** data models (`model_fields`, `model_validate`, …), except in the stdlib-only
  workspace engine (above). Type-annotate every public function and class.
- **Errors carry `.hint`** — every `LoviaError` accepts `hint=`, rendered in `str(exc)`. Bury no context.
- Provider adapters live in `lovia/providers/` (translate lovia transcript ⇄ vendor API); register
  third-party ones via the `lovia.providers` entry-point group.
- `ruff` governs format + lint. No `# noqa` without an inline reason.

## Don't

- Don't import `workspace/` or `web/` from core (type-only imports excepted).
- Don't add a hard dependency beyond the current core set — every other capability is an opt-in extra.
- Don't rename or remove public API (what `docs/en/stability.md` covers) without a deprecation shim
  kept for ≥ 1 minor release and ≥ 30 days. What can't have a shim waits for 2.0.
- Don't build a framework abstraction for what fits in a ~10-line user-side recipe. **Decline before designing.**

## Commit convention

[Conventional Commits](https://www.conventionalcommits.org/): `type(scope): imperative summary`
(`feat` / `fix` / `docs` / `refactor` / `perf` / `test` / `chore`).

**Versions**: merging is not releasing. A PR leaves the version alone; if users will notice the change,
it adds a line under `## Unreleased`, the top section of `docs/{en,zh}/upgrading.md`. The docs site
follows main, so the docs of something new name the version it will arrive in.

**Releases** go out on demand: when a batch of related changes is worth an upgrade, or at once for a
serious bug or a security fix. A release is a PR of its own that names the Unreleased section and bumps
the version: the minor if it holds a feature, the patch if only fixes. The version lives in three places —
`pyproject.toml`, `lovia/__init__.py` and the editable `lovia` entry in `uv.lock` — and a merge to main
carrying a new one publishes all that main holds to PyPI.

## Design philosophy

Four words, in priority order — when in doubt, optimise for the earlier one:

1. **Concise** — every piece fits one screen of mental model; new features justify their line cost.
2. **Lightweight** — a minimal hard-dep core; everything else is opt-in and imported only on demand.
3. **Extensible** — public surfaces are dataclasses, Protocols, and `@decorator` hooks, never subclassing.
4. **General-purpose** — practical, framework-agnostic tools / plugins / workspace, batteries behind extras.
