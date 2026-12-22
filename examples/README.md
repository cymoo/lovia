# lovia examples

[中文文档](./README-zh.md)

Each numbered example is a small, self-contained, runnable script for one feature.
Read them in order and you have a tour of the framework; copy any one of
them and you have a starting point. Each feature's full guide lives in
[docs/en](../docs/en/README.md).

Start with the [subscription analysis walkthrough](subscription_analysis/README.md) to run the README agent as a script, stream its reply or serve it in a browser.

## Setup

For the numbered examples, run these commands from the repository root.

```bash
pip install -e ".[examples,web]"     # from the repo root
cp .env.example .env                 # then set LOVIA_MODEL + your API key
python examples/01_hello.py
```

`LOVIA_MODEL` picks the model for the numbered examples: use the bare model name from
an OpenAI-compatible service, or `anthropic:<model>` for an
Anthropic-compatible service. Point `OPENAI_BASE_URL` at any OpenAI-compatible
service (DeepSeek, Ollama, vLLM, ...) and use the bare model name it provides.
Scripts that write anything write into `tmp/` (gitignored).

Two numbered examples run fully offline, no key needed: `10_custom_provider.py` and
`19_workspace.py`.

## Learning path

### Fundamentals

| File | What it shows |
| --- | --- |
| `01_hello.py` | minimal agent, one model call |
| `02_tools.py` | `@tool` functions: typed schemas, sync/async, error semantics |
| `03_streaming.py` | consume the typed event stream |
| `04_structured_output.py` | validated output, per-call `output_type` override |
| `05_sessions.py` | persisted multi-turn chat with `SQLiteSession` |
| `06_multimodal.py` | image input via `ImagePart` |

### Multi-agent

| File | What it shows |
| --- | --- |
| `07_routing.py` | route each message to a specialist in application code, on one Session |
| `08_agent_as_tool.py` | delegate a bounded subtask to a sub-agent |
| `28_subagents.py` | background subagents that work while the parent keeps going (`Subagents` plugin) |

### Models & providers

| File | What it shows |
| --- | --- |
| `09_model_settings.py` | `ModelSettings`, `provider_options`, OpenAI-compatible endpoints |
| `10_custom_provider.py` | implement the `Provider` protocol (offline) |

### Control & production

| File | What it shows |
| --- | --- |
| `11_hooks.py` | observe every run event with `AgentHooks` |
| `12_approval.py` | human-in-the-loop approval, predicate gating |
| `13_guardrails.py` | input/output guardrails |
| `14_reliability.py` | budgets, provider+tool retries, timeouts, cancel, fallback |
| `15_resume.py` | checkpoint a run, kill it mid-flight, resume it |
| `16_steering.py` | inject user messages into a live run (`Mailbox`) |
| `17_context_compaction.py` | long chats that survive the context window |
| `18_dependencies.py` | per-run deps in instructions and tools (`RunContext`) |

### Workspace & plugins

| File | What it shows |
| --- | --- |
| `19_workspace.py` | the workspace as a plain library (no agent) |
| `20_workspace_agent.py` | coding agent with file/shell tools + command policy |
| `21_todos.py` | `Todo` plugin: externalized plan, reminders when it goes stale |
| `22_skills.py` | reusable skill bundles with progressive disclosure |
| `23_memory.py` | long-term memory across runs (`Memory` plugin) |
| `24_mcp.py` | tools from an MCP server |
| `25_custom_plugin.py` | write your own plugin (tools + injector + teardown) |

### Serving & apps

| File | What it shows |
| --- | --- |
| `26_web_serve.py` | built-in chat UI over HTTP (`pip install "lovia[web]"`) |
| `27_web_api.py` | JSON + SSE API only; bring your own front-end |
| `29_data_analysis.py` | data-analysis agent over SQLite + chart report |
| `30_support_bot.py` | capstone: interactive terminal support bot |
| `31_web_components.py` | a tool result rendered as a table in the chat UI, with a custom renderer replacing the built-in one (`ui_result` + `ChatUI(scripts=...)`) |
| `32_web_branding.py` | brand the chat UI: logo, theme tokens, template blocks, hidden parts, reworded strings and an added language (`ChatUI(assets=...)`; files in `web_branding/`) |
| `33_web_extensions.py` | extend the chat UI's behavior with `window.lovia`: friendly tool summaries, a custom search-results view, run events driving a status pill and token counter, buttons that send or draft messages, a page in place of the chat drawn with Preact + htm and no build step (files in `web_extensions/`) |
| `34_web_run_deps.py` | give a served agent's tools the user's identity (`auth=`) and what they picked on the page (`provideContext`) through `create_app(run_deps=...)` (files in `web_run_deps/`) |
| `35_web_feedback.py` | 👍 / 👎 on answers, stored by your own routes under each message's stable `ref`, plus a Quote action (`registerMessageAction`; files in `web_feedback/`) |

## Subdirectories

- [`tools/`](tools/) — one script per built-in tool family (HTTP, time,
  search, ask-a-human).
- [`workflows/`](workflows/) — the patterns from Anthropic's *Building
  effective agents* (chaining, routing, parallelization, orchestrator,
  evaluator loop, autonomous agent) in plain Python.
- [`skills/`](skills/) — the sample skill directory used by `22_skills.py`.
