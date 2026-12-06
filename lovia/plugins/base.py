"""Plugin protocol: declarative, additive capability bundles for an Agent.

A :class:`Plugin` is a **declarative** feature attached to an :class:`Agent`.
The runner activates it **once per run** (via the async :meth:`Plugin.setup`,
which receives the run's :class:`~lovia.run_context.RunContext`), so a plugin
that needs run-scoped state simply builds a fresh store in ``setup`` and closes
its tools/injectors over it — concurrency-safe by construction, the same way
a ``Workspace`` (itself a plugin) opens a fresh session per run. Keep run state inside
``setup``, not on the plugin object, or concurrent runs of one agent would
share it.

A plugin contributes capabilities across the agent's existing extension axes via
:class:`PluginInstance`:

* ``tools`` — merged into the agent's tool set (one namespace; name clashes are
  reported like any other tool source).
* ``view_injectors`` — callables evaluated **every turn** that append transient
  entries to the tail of the per-call model view. The injected entries are used
  for that one call only: never written to the transcript or the session, so
  they neither accumulate as turns grow nor bust the cached system-prompt
  prefix. This is the mechanism behind "always re-show the current todos".
* ``instructions`` — a static string appended to the system prompt (rendered
  once at run start, like the agent's own instructions; plugins' texts
  follow in list order).
* ``hooks`` — an :class:`~lovia.hooks.AgentHooks` whose handlers receive every
  run event, dispatched alongside the agent's own hooks. Lets a plugin observe
  the run (metrics, audit, notifications) without a second mechanism.
* ``input_guardrails`` / ``output_guardrails`` / ``tool_guardrails`` —
  guardrail callables the runner runs at its input, output and tool-call
  checkpoints, merged with the agent's own.
  The runner — never the plugin — owns the abort, so a self-contained feature
  (e.g. PII redaction) can ship its checks alongside its tools and instructions.

The instance also carries an ``aclose`` coroutine the runner invokes (LIFO, best
effort) when the run ends, so a plugin that opens a resource in ``setup`` (an MCP
connection, an HTTP client) tears it down cleanly.

See :class:`lovia.plugins.Todo` for the first concrete plugin.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Protocol

if TYPE_CHECKING:
    from ..guardrails import InputGuardrail, OutputGuardrail, ToolGuardrail
    from ..hooks import AgentHooks
    from ..run_context import RunContext
    from ..tools import Tool
    from ..transcript import TranscriptEntry


# A view injector is evaluated once per turn with the live run context. It
# returns transient entries to append to the tail of that turn's model view, or
# ``None`` to inject nothing. May be sync or async. A raising injector is
# logged and skipped — the model call still proceeds.
ViewInjector = Callable[
    ["RunContext[Any]"],
    "list[TranscriptEntry] | None | Awaitable[list[TranscriptEntry] | None]",
]


async def _noop_aclose() -> None:
    """Default teardown for plugins that hold no run-scoped resources."""
    return None


@dataclass
class PluginInstance:
    """The per-run contributions produced by :meth:`Plugin.setup`.

    Every field is optional: a plugin contributes any subset. Stateful plugins
    build their store in ``setup`` and close ``tools``/``view_injectors`` over
    it so all contributions share the same instance.
    """

    tools: list[Tool] = field(default_factory=list)
    """Merged into the agent's tool set (one namespace; clashes are reported
    like any other tool source)."""

    view_injectors: list[ViewInjector] = field(default_factory=list)
    """Callables evaluated every turn that append transient entries to the
    tail of that turn's model view — never written to the transcript or the
    session, so they neither accumulate nor bust the cached prompt prefix."""

    instructions: str | None = None
    """Static text appended to the system prompt, rendered once at run
    start."""

    hooks: AgentHooks | None = None
    """An :class:`~lovia.hooks.AgentHooks` receiving every run event,
    dispatched alongside the agent's own hooks."""

    input_guardrails: list[InputGuardrail] = field(default_factory=list)
    """Guardrails merged with the agent's own, asked about each new ``user``
    message; the runner — never the plugin — owns the abort."""

    output_guardrails: list[OutputGuardrail] = field(default_factory=list)
    """Guardrails merged with the agent's own at the output checkpoint."""

    aclose: Callable[[], Awaitable[None]] = _noop_aclose
    """Coroutine awaited (LIFO, best effort) when the run ends — release
    resources opened during ``setup`` here."""

    tool_guardrails: list[ToolGuardrail] = field(default_factory=list)
    """Guardrails merged with the agent's own, asked about every tool call
    of the run — other plugins' tools included."""


class Plugin(Protocol):
    """A declarative feature that contributes capabilities to an agent run.

    ``setup`` is awaited once per run and must return a fresh :class:`PluginInstance`; the runner never shares one across
    runs, so run-scoped state created inside ``setup`` stays isolated per run.
    It is ``async`` so a plugin may open resources (e.g. an MCP connection)
    during activation; pair that with :attr:`PluginInstance.aclose` for
    teardown.

    ``ctx`` is the run's live :class:`~lovia.run_context.RunContext` — the
    same handle tools, hooks, and view injectors receive. At setup time its
    identity fields (``session_id``, ``run_id``, ``deps``) are final and
    ``agent`` is the run's; ``entries`` is still empty at run start, so
    derive nothing from it here.

    Plugins are set up in the order ``Agent.plugins`` lists them. A workspace
    is a plugin whose ``setup`` opens the run's session and sets
    ``ctx.workspace``, so list it first: a plugin that reads ``ctx.workspace``
    in its own ``setup`` finds ``None`` when it comes before the workspace.

    ``name`` is the plugin's identity: it must be **unique** among an agent's
    plugins (the runner rejects an agent carrying two plugins of the same name)
    and **stable** — treat it as set at construction and never reassign it, the
    way the built-in plugins do. The runner reads it once, when activating the
    agent's plugins.
    """

    # Read-only, so a frozen dataclass or a class-level name satisfies it.
    @property
    def name(self) -> str: ...

    async def setup(self, ctx: RunContext[Any]) -> PluginInstance: ...


__all__ = ["Plugin", "PluginInstance", "ViewInjector"]
