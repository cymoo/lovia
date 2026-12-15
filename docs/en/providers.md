# Providers & models

lovia includes adapters for OpenAI Chat Completions, Anthropic Messages, and
compatible endpoints. For another protocol, implement the `Provider` Protocol;
no base class is required.

```python
from lovia import Agent, ModelSettings

agent = Agent(
    name="assistant",
    model="anthropic:<model>",
    settings=ModelSettings(temperature=0.2, max_tokens=800),
)
```

Choose the integration from the endpoint protocol:

| Endpoint | `model` form | Main environment variables |
| --- | --- | --- |
| OpenAI or OpenAI-compatible | `"<model>"` | `OPENAI_API_KEY`, `OPENAI_BASE_URL` |
| Anthropic or Anthropic-compatible | `"anthropic:<model>"` | `ANTHROPIC_API_KEY`, `ANTHROPIC_BASE_URL` |
| Custom protocol | Pass a `Provider` instance | Defined by the implementation |

## Model strings

`Agent(model=...)` accepts a `"vendor:model"` string or a `Provider`
instance.

| Prefix | Provider | Aliases |
| --- | --- | --- |
| `openai:` | OpenAI Chat Completions | `oai:`, `openai-chat:` |
| `anthropic:` | Anthropic Messages | `claude:` |
| *(none)* | OpenAI Chat Completions | — |

A **bare name** (`"endpoint-model"`) routes to the OpenAI-compatible
provider — the intended spelling for `OPENAI_BASE_URL` services. One guard:
a bare name starting with `claude` logs a warning, since it is almost always
a missing `anthropic:` prefix. There is deliberately no default model:
running an agent without one raises `UserError`.

To avoid hard-coding models in scripts, `model_from_env()` reads `LOVIA_MODEL`
— the single knob — raising with a setup hint when it is not set
(`required=False` returns `None` instead).

## The OpenAI provider

`OpenAIChatProvider(model, *, api_key=None, base_url=None, client=None,
timeout=None, default_headers=None, supports_json_schema=None,
trust_env=None, replay_reasoning=None, official_dialect=None,
supports_vision=None, extra_body=None, max_tokens=None)`

`max_tokens=` is the endpoint's default output cap: sent when a request's
`ModelSettings.max_tokens` is unset, under the name the dialect wants
(`max_completion_tokens` on the official API). `provider_from_string` takes
it too.

Credentials and endpoint resolve from the environment when not passed:
`OPENAI_API_KEY`, `OPENAI_BASE_URL` (default
`https://api.openai.com/v1`).

**OpenAI-compatible endpoints** (DeepSeek, Ollama, vLLM, LM Studio, ...):
point `OPENAI_BASE_URL` at the service and use bare model names. The
adapter adjusts dialect by host: the official API gets
`max_completion_tokens` and native `response_format` JSON schema;
compatible endpoints get legacy `max_tokens`, and structured output falls
back to the [prompt path](structured-output.md#how-the-schema-reaches-the-model)
unless you pass `supports_json_schema=True`. A missing API key is an error
only on the official host — keyless local endpoints just work. When host
inference guesses wrong (a proxy in front of the official API, say),
`official_dialect=` overrides it; auth stays with the real host, so a
keyless gateway keeps working.

**Reasoning models** (DeepSeek-style `reasoning_content`, or the `reasoning`
field vLLM and OpenRouter use): thinking streams as
[`events.ReasoningDelta`](streaming.md#model-output) events and is stored as
reasoning entries. On the next request, some hosts *require* those entries
echoed back (DeepSeek's thinking models return 400 otherwise) while the
official API rejects the field — so replay defaults per host:
`api.deepseek.com` → on, official API → off, other compatible endpoints →
on. `replay_reasoning=` forces either way. Only entries produced by this
provider are replayed.

**Images**: `supports_vision=` declares whether the model accepts image
inputs. Models see unless told otherwise — neither the host nor the model's
name says which don't — so pass `False` for one that takes none. lovia reads
the provider's `supports_vision` attribute, and takes a provider without one
to see. For a model that takes no images the runner sends
`[image not shown: this model takes no image input]` in each image's place,
in user messages and tool results alike; the transcript keeps the images, so
a later model that sees gets them. A request that carried images and was
refused (HTTP 400, 413 or 422) fails with a hint saying so: nothing is
retried, and nothing is guessed from the provider's wording.

## The Anthropic provider

`AnthropicProvider(model, *, api_key=None, base_url=None, client=None,
timeout=None, anthropic_version="2023-06-01", max_tokens=16_384,
default_headers=None, trust_env=None, official_dialect=None,
supports_json_schema=None, supports_vision=None, extra_body=None)`

Credentials and endpoint resolve from the environment when not passed:
`ANTHROPIC_API_KEY`, `ANTHROPIC_BASE_URL` (default
`https://api.anthropic.com/v1`). The Messages API requires `max_tokens` on
every request, so when `settings.max_tokens` is unset the adapter sends the
provider's `max_tokens` (16,384 unless you pass another — matching the default
context policy's output reservation). `supports_vision=` works as [above](#the-openai-provider).

**Anthropic-compatible gateways** (`ANTHROPIC_BASE_URL` pointing anywhere but
`api.anthropic.com`): the adapter sends only what every such endpoint takes.
Two things are held back, because a gateway may reject them:

| | Official API | Gateway | To change it |
| --- | --- | --- | --- |
| Structured output | native `output_config.format` | [prompt path](structured-output.md#how-the-schema-reaches-the-model) | `supports_json_schema=` |
| [Prompt caching](#prompt-caching) | on | off | `cache_system` in `extra_body` or provider options |

`official_dialect=True` says a gateway forwards to the official API and flips
both, along with the thinking replay rule below.

**Extended thinking**: enable it per Anthropic's API via provider options —

```python
settings = ModelSettings(
    max_tokens=16_000,
    provider_options={
        "anthropic": {"thinking": {"type": "enabled", "budget_tokens": 8_000}}
    },
)
```

Thinking streams as `events.ReasoningDelta`; signatures and `redacted_thinking`
blocks round-trip intact. Replay is host-aware: the official API rejects
thinking blocks on requests that don't enable thinking, so stale blocks are
stripped there — while think-by-default compatible hosts (e.g. DeepSeek's
`/anthropic` flavor) always get them echoed back.

**Anthropic-flavored endpoints**: DeepSeek and others expose Anthropic
Messages dialects; point `ANTHROPIC_BASE_URL` at them and the leniencies
above apply automatically.

## Multi-vendor failover

One agent speaks to one provider; lovia deliberately has no in-process
fallback chain. Transient errors are the
[retry policy](retries.md)'s job. For vendor-level
failover, point `base_url` at a routing gateway (LiteLLM, OpenRouter, ...)
that fails over server-side — the run keeps a single endpoint, a single
context window, and a single capability set. And because sessions persist
across runs, an app can always re-run a failed request against the same
session with a different model.

## ModelSettings

Sampling parameters forwarded to the provider; `None` means "don't send",
so provider defaults apply.

| Field | Sent as |
| --- | --- |
| `temperature` | as-is |
| `top_p` | as-is |
| `max_tokens` | `max_completion_tokens` on official OpenAI; `max_tokens` elsewhere |
| `stop` | `stop` (OpenAI) / `stop_sequences` (Anthropic) |
| `parallel_tool_calls` | as-is (OpenAI); `disable_parallel_tool_use` tool-choice (Anthropic) — the *request-side* twin of [`Tool.parallel`](tools.md#parallel-execution-and-barriers) |
| `provider_options` | vendor-keyed extras, below |

**`provider_options`** is the escape hatch for vendor-specific parameters
without framework releases: a dict keyed by vendor whose entries merge into
the request payload verbatim.

```python
ModelSettings(provider_options={
    "openai": {"logprobs": True},
    "anthropic": {"thinking": {"type": "enabled", "budget_tokens": 4_000}},
})
```

Adapters read their own key(s) — `"openai"` then `"openai-chat"`, or
`"anthropic"` then `"claude"`, later keys overriding — and a `None` value
*removes* a field the adapter would have sent (e.g.
`{"stream_options": None}`).

### `extra_body`: connection-scoped fields

The same raw fields can be bound to the *provider* instead of the agent:

```python
from lovia.providers import OpenAIChatProvider

provider = OpenAIChatProvider(
    "qwen3.8-flash-next",
    base_url="http://l40:8000/v1",
    extra_body={"chat_template_kwargs": {"enable_thinking": False}},
)
```

`extra_body` (also a `provider_from_string` keyword, as is `supports_vision`) is for what the
*endpoint* always needs — a vLLM deployment's template switches, a reasoning
effort, a gateway's `service_tier` — and it reaches every call that goes
through the provider: each agent sharing it, and the compaction summarizer,
which builds its own settings. `provider_options` stays the per-agent knob.
Both carry the same raw semantics, and a request renders in a fixed order:

1. the typed `ModelSettings` fields,
2. `extra_body`,
3. `provider_options` for this adapter,

each layer overriding the one before, top-level keys only — a nested object
such as `chat_template_kwargs` replaces wholesale. So a raw `max_tokens`
beats the typed one, and an agent can turn off the thinking the connection
turned on. The one exception is the Anthropic adapter's `output_config`,
which holds both structured output's `format` and the user's `effort`: an
extras object joins ours instead of replacing it, while `None` still removes
the whole field. Fields are merged as written — nothing is translated to the
endpoint's dialect (the official OpenAI API wants `max_completion_tokens`
where compatible endpoints want `max_tokens`, and rejects the wrong one). At
`DEBUG`, the adapters log the raw field names and their scope, never values.

The `lovia web` UI exposes `extra_body` per model profile as *Extra request
fields*; see [Models and switching](web-ui.md#models-and-switching) for the
per-vendor reasoning shapes.

## Prompt caching

Provider caches make long agent loops affordable — the system prompt and
tool schemas are re-sent every turn, and lovia's
[compaction keeps the prompt prefix byte-stable](context.md) precisely so
they stay cached.

- **OpenAI**: caching is automatic server-side; the adapter surfaces
  `prompt_tokens_details.cached_tokens` as `usage.cache_read_tokens`.
- **Anthropic**: caching is explicit in the API, and the adapter does it
  for you. It places `cache_control: {"type": "ephemeral"}` breakpoints at
  three stability boundaries — the **last tool definition**, the **last
  system block**, and the **conversation's last stable block**, so each turn
  reads the whole prior history from cache instead of re-paying it.

  The `cache_system` option decides whether it does:

  | `cache_system` | Caching |
  | --- | --- |
  | unset | on for the official API (or `official_dialect=True`), off for a compatible gateway, which may reject `cache_control` |
  | `True` | on |
  | `False` | off |

  Set it for one agent through provider options, or for every request of a
  provider through `extra_body`:

  ```python
  settings = ModelSettings(provider_options={"anthropic": {"cache_system": True}})
  ```

  A cache write costs 1.25× base input and a read a fraction of it, so
  caching pays from the second call that shares a prefix; turn it off for
  one-shot calls with nothing to reuse.

  The history breakpoint sits on the last tool result or assistant block,
  never on the trailing user text: a new user message, and the reminders
  plugins inject for one call only (the todo list, running subagents), sit
  after it — so the prefix it marks is byte-identical in the next request.
  Cache reads/writes surface as `usage.cache_read_tokens` /
  `usage.cache_write_tokens`.

  Breakpoints default to the API's 5-minute TTL, and every read refreshes
  it — fine while turns follow each other quickly. A chat where the user
  pauses longer between messages re-pays the whole history on each return;
  `cache_ttl: "1h"` keeps it warm for an hour (and turns caching on where
  `cache_system` is unset):

  ```python
  settings = ModelSettings(provider_options={"anthropic": {"cache_ttl": "1h"}})
  ```

  A 1-hour write costs 2× base input instead of 1.25×, so it pays off only
  when turns sharing a prefix start 5–60 minutes apart. Compatible gateways
  may not accept the `ttl` field.

Either way, `usage.input_tokens` is the **full** prompt size, cached tokens
included — the cache fields break the total down; they don't add to it.
Keep the prefix stable to benefit: volatile
[dynamic instructions](agents.md#write-instructions) (timestamps, request ids)
bust the cache every turn.

## Context windows

A context window is a fact about an *(endpoint, model, deployment)* triple, not
about a model name: the same `qwen2.5` is 32K on one vLLM host and 4K on
another. So the default [`Compaction`](context.md) policy resolves it through a
chain, most trustworthy first:

| Source | When it answers |
| --- | --- |
| Explicit config | `Compaction(context_window=…)` — in `lovia web`, the model profile's context window. The **one** user-facing knob; everything below is automatic |
| **The endpoint's own rejection** | after one overflow: providers name the limit ("maximum context length is 65536 tokens") |
| **The endpoint's `/models` listing** | vLLM and SGLang publish `max_model_len`; the official Anthropic API publishes `max_input_tokens`; DeepSeek, Groq, Together and OpenRouter publish theirs |
| — | otherwise unknown: no proactive compaction, reactive overflow handling only |

Only the second source may *override* an explicit setting, and only downward —
it is the endpoint enforcing a limit, not a guess. Configure `100_000` on a 200K
model and you keep 100K.

There is no bundled name→window table. One goes stale with every model release,
and a name is not a deployment: the `gpt-4.1` a vLLM box re-exposes at
`--max-model-len 8192` is a different thing from OpenAI's.

The practical upshot: a model whose endpoint publishes no window — the official
OpenAI API is the main one — costs **one** overflow per session. The rebuilt
prompt is sized against the window the error names, so that one retry fits even
a long history. The window then travels into the policy's state and is
persisted with the session, so every later turn — and every later run on that
session — sizes itself correctly. Set `context_window` to skip even that one.

Two consequences worth knowing:

- **The `/models` probe is skipped whenever it cannot help**: when the policy
  already has a configured window, when the endpoint is known to publish none
  (`api.openai.com`), and when it was already asked. Answers — misses included
  — are memoized per `(endpoint, model)` for the life of the process, so an
  endpoint is asked at most once even though a `"vendor:model"` string is
  resolved into a fresh provider on every run. A probe that
  got no answer at all (unreachable, timed out, 429, 5xx) is retried after a
  few minutes instead. The probe runs before the first model call with its own
  short timeout; a slow endpoint costs a moment, never the run. A summarizer on
  its own provider is probed the same way, on its first fold.
- **Anthropic windows come from the endpoint.** The official Models API
  publishes `max_input_tokens` per model, so the probe reads the window as
  served to *your* org — 1M on the current generation, 200K on older models.
  It retrieves the one model (`GET /models/{model}`), so an alias resolves
  too.

## Custom providers

A provider is a `Protocol` (`lovia.providers.Provider`) — four members, no
base class:

```python
class Provider(Protocol):
    @property
    def name(self) -> str: ...
    @property
    def model(self) -> str | None: ...
    @property
    def supports_json_schema(self) -> bool: ...
    def stream(
        self, entries, *, tools=None, response_format=None, settings=None
    ) -> AsyncIterator[ModelDelta]: ...
```

`stream` receives the transcript view as `TranscriptEntry` values (richer
than chat messages — reasoning and metadata intact) and yields `ModelDelta`
values: `TextDelta`, `ReasoningDelta`, `ToolCallDelta`, `UsageDelta`,
`FinishDelta`, `EntryCompletedDelta`, all importable from `lovia.transcript`.
Two of these share a name with stream events but are different types: the
provider yields `lovia.transcript.TextDelta(text=...)`, and the runner turns it
into the `lovia.events.TextDelta(delta=...)` your stream consumer sees (likewise
`ReasoningDelta`). Three optional protocols make a custom
provider a first-class citizen of compaction:

```python
class ContextWindowProvider(Protocol):     # report the window locally, no I/O
    def context_window(self) -> int | None: ...

class ContextWindowDiscovery(Protocol):    # one async lookup against the endpoint
    async def discover_context_window(self) -> int | None: ...

class TokenEstimator(Protocol):            # better-than-heuristic counting
    def estimate_tokens(self, entries) -> int: ...
```

These are `runtime_checkable`, which only checks that the method *exists* — a
wrong signature fails at call time. A provider that wraps another (caching,
rate limiting, logging) must define each optional member it passes through,
`supports_vision` included: from Python 3.12 the check doesn't see members
reached through `__getattr__`, so such a wrapper silently loses them.
[`ScriptedProvider`](testing.md) in `lovia.testing` is a complete, readable
reference implementation.

Register a vendor prefix for string specs:

```python
from lovia.providers import register_provider

register_provider("mistral", lambda model: MistralProvider(model=model))
agent = Agent(name="x", model="mistral:large-3")
```

Or ship it in a package via the `lovia.providers` entry-point group — the
prefix resolves lazily on first use. Entry points cannot shadow the built-in
`openai:` / `anthropic:` prefixes (installing a package must never silently
reroute them); an explicit `register_provider` call can.

## Networking: timeouts, proxies, TLS

Both adapters share one HTTP configuration layer:

| Env var | Effect | Default |
| --- | --- | --- |
| `LOVIA_PROVIDER_TIMEOUT` | request timeout, seconds | `300` |
| `LOVIA_HTTP_TRUST_ENV` | go through the machine's proxy (`0` turns it off) | on |
| `LOVIA_HTTP_CA_BUNDLE` | custom PEM bundle for outbound TLS | — |
| `LOVIA_HTTP_INSECURE` | disable certificate verification | off |

Constructor arguments (`timeout=`, `trust_env=`) win over the environment.
(Before 0.9.290 the proxy switch was `LOVIA_PROVIDER_TRUST_ENV` and covered
the providers only; MCP and `web_fetch` honored ambient proxies on their own.)
TLS verification resolves in order: `LOVIA_HTTP_INSECURE` → the CA bundle →
the OS trust store when the optional `truststore` package is installed
(bundled with `lovia[web]`) → `certifi`.

The `LOVIA_HTTP_*` settings cover every HTTP client lovia builds — the
providers, [MCP over HTTP](mcp.md), the [fetching tools](built-in-tools.md#fetching-urls)
and embeddings — so one intranet-CA or proxy setting fixes every outbound
request. Your own code — a tool, a provider, a web extension — gets the same
options from `lovia.client_options()`, splatted into an async httpx client:

```python
import httpx
from lovia import client_options

async with httpx.AsyncClient(timeout=30, **client_options()) as client:
    ...
```

`client_options(trust_env=False)` goes direct whatever the machine's proxy;
left out, it follows `LOVIA_HTTP_TRUST_ENV`. Pass your other client
arguments (`timeout=`, `headers=`, …) beside it, not a `verify=`, `proxy=` or
`mounts=` of your own. Its other parameters are lovia's own.

Requests route the way a browser routes them: `HTTP(S)_PROXY` if set, else
the OS proxy (Windows registry, macOS settings), and a host in that proxy's
bypass list — `NO_PROXY`, the registry's `ProxyOverride`, macOS's exceptions —
or on loopback goes direct. So an intranet host and the internet both answer
on a network whose browser reaches both. A PAC file is not read: where the
machine is set up only by one, requests go direct; name the proxy instead
(`HTTPS_PROXY=http://proxy:8080 NO_PROXY=.corp.example`). Bypass decisions
are cached: a changed bypass list needs a restart.

When a request fails and a proxy is configured on the machine, the error's
hint says whether lovia used it — "skipped the proxy … since trust_env is
off", or "went through the proxy …" for a host the proxy cannot reach, which
belongs in its bypass list.

**Error classification** feeds the [retry machinery](retries.md):
HTTP 408/429/5xx and transport-level timeouts/disconnects are retryable
`ProviderError`s; context-length failures are detected per vendor
(status + message needles) and raised as `ContextOverflowError`, which
triggers reactive compaction instead of retries. That error also carries
`reported_window` — the limit the endpoint named, when it named one.

## Sharp edges

- **Ollama needs an explicit `context_window`.** It does not report an
  overflow at all: it silently truncates the prompt to `num_ctx` (default
  4096), dropping the *oldest* tokens first — your system prompt and tool
  definitions. Its OpenAI-compatible `/models` publishes no window either,
  so nothing in the resolution chain can reach it, and no error will ever
  tell you. Set `Compaction(context_window=…)` to match your `num_ctx`.
- **Anthropic prompt caching is off on a gateway** until you set
  `cache_system: True`. A long agent loop without it re-pays the full
  prompt — history included — every turn. The flag's name predates the
  history breakpoint; it now covers tools, system, and conversation alike.
- **A stale system proxy breaks every request.** A proxy app that quit
  but left the OS proxy set makes lovia's requests fail as it makes the
  browser's; the error names the proxy. Turn it off, or set
  `LOVIA_HTTP_TRUST_ENV=0` (or `trust_env=False` per client). Setting
  `NO_PROXY` alone turns the OS proxy off entirely — Python then reads only
  the environment.
- **Providers built from strings are run-owned; instances are yours.**
  A `Provider` you construct and pass in is never closed by the runner —
  reuse it across runs, close it yourself.
- **`supports_json_schema` inference follows the host**, for both
  providers. A compatible endpoint that *does* support native JSON schema
  needs the explicit constructor flag to get the native path.
- **Anthropic server tools can pause a turn.** Enabling a server tool (web
  search, code execution) through `provider_options` may end a long turn
  with `stop_reason: "pause_turn"` — the API's request to re-send the
  conversation and continue. lovia does not auto-continue yet: the turn
  ends with its partial content, and the raw `pause_turn` finish reason is
  passed through so callers can detect it.

## See also

- [Structured output](structured-output.md) — native vs prompt-path schemas
- [Provider retries](retries.md) — transient-failure handling
- [Context management](context.md) — how windows and caching interact
- Examples: [`09_model_settings.py`](../../examples/09_model_settings.py),
  [`10_custom_provider.py`](../../examples/10_custom_provider.py)
