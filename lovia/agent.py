"""Agent definition.

An :class:`Agent` is a **declarative** specification of an LLM-driven actor.
It contains no runtime state: every call to :func:`Runner.run` reads from it
but never mutates it. This makes agents safe to share across requests and
trivial to clone for per-request tweaks.

The one exception to "no runtime state" is the ``_fragments`` tuple populated
by the :meth:`instruction` decorator — but it's still configuration, not
session data, and clone operations copy it immutably.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import (
    TYPE_CHECKING,
    Any,
    Awaitable,
    Callable,
    Generic,
    TypeVar,
    Union,
)

from .approvals import Approval, Decision
from .context.compaction import Compaction
from .exceptions import UserError
from .agent_tool import agent_as_tool
from .providers import ModelSettings, Provider, provider_from_string
from .reliability import DEFAULT_MAX_TURNS, RetryPolicy
from .run_context import RunContext
from .tools import Tool

if TYPE_CHECKING:
    from .context.policy import ContextPolicy
    from .events import ApprovalRequired
    from .guardrails import InputGuardrail, OutputGuardrail, ToolGuardrail
    from .hooks import AgentHooks
    from .messages import Message
    from .reliability import RunBudget
    from .output import OutputRepairStrategy
    from .plugins import Plugin
    from .runtime.result import RunHandle, RunResult
    from .tools.base import ToolResultRenderer


TDeps = TypeVar("TDeps")


# An instructions callable receives the run's ``RunContext`` (the same handle
# tools, hooks, and guardrails get — reach the user deps via ``ctx.deps``) and
# returns a system-prompt fragment. May be sync or async.
InstructionsFn = Callable[["RunContext[Any]"], "str | Awaitable[str]"]

# A programmatic approval decision: ``True``/``"allow"`` permits the call,
# ``False``/``"deny"`` blocks it, ``Approval(False, reason)`` blocks it and
# tells the model why, and ``"ask"`` makes no decision: whoever asked goes on
# with its own approval flow, and with no other approver the call is denied
# (fail closed).
ApprovalDecision = Union[bool, Decision, Approval]

# A programmatic approval handler consulted for tools whose permission
# verdict is ``ask``. Receives the pending ``ApprovalRequired`` event (the
# call plus the verdict's ``reason`` / ``scopes``) and the live run context,
# like hooks and guardrails. May be sync or async (the runner awaits the
# result either way). A consumer may ask it first, for advice only
# (``ApprovalRequired.review``), on a copy of the request that settles
# nothing.
ApprovalHandler = Callable[
    ["ApprovalRequired", "RunContext[Any]"],
    "ApprovalDecision | Awaitable[ApprovalDecision]",
]


@dataclass
class Agent(Generic[TDeps]):
    """Declarative description of an agent.

    The generic parameter ``TDeps`` is the type of the optional dependency
    object passed to :meth:`Runner.run` as ``deps=...``. Tools annotated
    with ``RunContext[TDeps]`` read it, typed, as ``ctx.deps``.

    Two conventions hold across every field (each field documents its own
    specifics — hover it in your editor):

    * **Posture vs limits.** Posture — how the agent behaves when
      infrastructure hiccups (``retry``, ``default_tool_retries`` /
      ``default_tool_timeout``, ``context_policy``) — lives here and is
      inherited by every run. Limits —
      how much one request may spend (``max_turns``, ``budget``,
      cancellation) — are :meth:`Runner.run` arguments.
    * **Defaults are literal.** ``None`` never hides a constant: it means
      off, inherit, or auto-created, per the field's doc. Concrete defaults
      appear in the field definition itself.
    """

    name: str
    """Human-readable agent name; also used to derive the :meth:`as_tool`
    tool name."""

    instructions: "str | InstructionsFn" = ""
    """The base system prompt: a static string, or a callable receiving the
    run's :class:`RunContext` (reach user deps via ``ctx.deps``) and returning
    one, sync or async. Additional dynamic fragments can be registered with
    the :meth:`instruction` decorator and are appended at render time."""

    model: "str | Provider | None" = None
    """A ``"vendor:model"`` string (e.g. ``"openai:gpt-5.5"``) or a pre-built
    :class:`Provider` instance. Required before the agent can run: there is
    deliberately no default vendor, so an unconfigured agent raises
    :class:`UserError` instead of silently calling one. For multi-vendor
    failover point ``base_url`` at a routing gateway (LiteLLM, OpenRouter);
    transient errors are handled by ``retry``. See also
    :func:`lovia.model_from_env`."""

    tools: list[Tool] = field(default_factory=list)
    """Tools the agent may call."""

    output_type: Any = str
    """Pydantic model, dataclass, TypedDict, or builtin type describing the
    structured final output. ``str`` (the default) means free-form text.
    :meth:`Runner.run` may override this per call."""

    output_repair: "bool | OutputRepairStrategy" = True
    """When ``True`` (default), a failed structured-output parse triggers one
    repair prompt before giving up. ``False`` fails fast with
    :class:`OutputValidationError`; an
    :class:`~lovia.output.OutputRepairStrategy` instance customizes the retry
    policy (multi-attempt, localised prompts, ...)."""

    settings: ModelSettings = field(default_factory=ModelSettings)
    """Sampling parameters forwarded to the provider."""

    retry: "RetryPolicy | None" = field(default_factory=RetryPolicy)
    """Provider retry posture applied to every run of this agent. The default
    :class:`~lovia.RetryPolicy` retries transient errors (4 retries, jittered
    backoff); ``None`` disables provider retries. :meth:`Runner.run` may
    override it per call."""

    context_policy: "ContextPolicy" = field(default_factory=Compaction)
    """How this agent's context is shaped for each model call. The default
    :class:`~lovia.Compaction` sizes itself to the provider's advertised
    context window at call time and falls back to reactive overflow handling
    when the window is unknown. Per-call override via :meth:`Runner.run`
    wins; pass ``NoopContextPolicy()`` to disable compaction."""

    plugins: list["Plugin"] = field(default_factory=list)
    """Declarative features bundling tools, per-turn view injectors, static
    system-prompt text, hooks, and guardrails. Each is activated once per
    run, in list order. See :mod:`lovia.plugins`.

    A :class:`~lovia.workspace.Workspace` is one of them — list it first:
    its file/shell tools are scoped to a directory and permission policy,
    and it fills ``RunContext.workspace``, which a later plugin's ``setup``
    may read."""

    hooks: "AgentHooks | None" = None
    """Optional :class:`AgentHooks` whose handlers receive every run event.
    ``None`` = no observers."""

    approval_handler: ApprovalHandler | None = None
    """Programmatic answer to a tool's ``ask`` verdict, called as
    ``handler(request, ctx)`` with the pending ``ApprovalRequired`` event:
    return ``True``/``"allow"`` to permit, ``False``/``"deny"`` or
    ``Approval(False, reason)`` to block, ``"ask"`` to make no decision (the
    asker goes on with its own approval flow; with no other approver the call
    is denied). Called once per request: after the streaming consumer left it
    undecided, or by the consumer itself through
    :meth:`~lovia.events.ApprovalRequired.review`. With ``None``, the
    streaming consumer decides — and an unresolved request is denied, so runs
    never hang."""

    input_guardrails: list["InputGuardrail"] = field(default_factory=list)
    """Checks called as ``fn(message, ctx)`` for each ``user`` message before
    it enters the transcript — the opening input and what a mailbox delivers
    later. Returning a reason string (or ``True``) rejects it: an opening
    message aborts the run with :class:`GuardrailTripped`, a later one is
    dropped and the run goes on. See :mod:`lovia.guardrails`."""

    output_guardrails: list["OutputGuardrail"] = field(default_factory=list)
    """Checks called as ``fn(output, ctx)`` on the final output before the
    run completes. A reason string (or ``True``) aborts with
    :class:`GuardrailTripped`; :class:`~lovia.Continue` sends the run back to
    the model with feedback instead."""

    default_tool_retries: int = 0
    """Retries applied to every tool whose own ``retries`` is ``None``.
    Per-tool ``@tool(retries=...)`` overrides."""

    default_tool_timeout: float | None = None
    """Per-attempt timeout (seconds) for every tool whose own ``timeout`` is
    ``None``. ``None`` = no timeout. Per-tool ``@tool(timeout=...)``
    overrides."""

    max_tool_output_chars: int | None = 200_000
    """Cap on the rendered tool-output string stored in the transcript, in
    characters. Anything longer is truncated (head + tail kept, with a
    marker) before it enters the transcript, and the raw return value is
    dropped — bounding memory, checkpoint, and session cost. Lossy: the cut
    middle is gone (``recall_tool_result`` sees the truncated version too);
    tools needing full-fidelity recovery should write to the workspace. The
    default (200 000 chars ≈ 50K tokens) is a tripwire, not a policy — far
    above any legitimate single result, it only catches runaway payloads.
    Per-tool ``max_output_chars`` overrides it; ``None`` stores outputs in
    full."""

    tool_result_renderer: "ToolResultRenderer | None" = None
    """Agent-wide renderer applied to any tool whose own ``result_renderer``
    is ``None`` (e.g. always JSON-serialize via a custom encoder). Successful
    results only: runner-produced ``"Tool error: ..."`` strings bypass
    renderers. ``None`` = the default rendering."""

    output_continue_limit: int = 3
    """How many times a run's :attr:`output_guardrails` may send it back with
    :class:`~lovia.Continue`. An answer still refused after that many rounds
    aborts with :class:`GuardrailTripped`; ``0`` allows none. The rounds are
    counted across a run's resumes, and still spend its ``max_turns`` and
    budget."""

    tool_guardrails: list["ToolGuardrail"] = field(default_factory=list)
    """Checks called as ``fn(call, args, ctx)`` for every tool call the model
    asks for — its own tools', a plugin's, an MCP server's — before the call
    is approved or run. Each answers as a tool's ``permission`` does
    (``"deny"``, ``"ask"``, a :class:`~lovia.Verdict`), or ``None`` for no
    opinion; the strictest of them and the tool's own stands. See
    :mod:`lovia.guardrails`."""

    # Dynamic instruction fragments registered via @agent.instruction.
    # Rendered in registration order and appended after ``instructions``.
    # Not a public field — use the decorator or ``with_instructions`` instead.
    _fragments: tuple[InstructionsFn, ...] = field(
        default_factory=tuple, repr=False, compare=False
    )

    def resolve_provider(self) -> Provider:
        """Resolve ``model`` into a :class:`Provider` instance."""
        if self.model is None:
            raise UserError(
                f"Agent {self.name!r} has no model configured",
                hint='pass model="vendor:model" (e.g. "openai:gpt-5.5") '
                "or a Provider instance",
            )
        if isinstance(self.model, list):
            raise UserError(
                f"Agent {self.name!r}: model takes one model, not a list",
                hint="pass a single model; for multi-vendor failover point "
                "base_url at a routing gateway (LiteLLM, OpenRouter), and rely "
                "on retry=RetryPolicy(...) for transient errors",
            )
        if isinstance(self.model, str):
            return provider_from_string(self.model)
        return self.model

    # ------------------------------------------------------------------ #
    # Dynamic system-prompt fragments
    # ------------------------------------------------------------------ #

    def instruction(self, fn: InstructionsFn) -> InstructionsFn:
        """Register a dynamic instructions fragment.

        Registration mutates this agent in place — the one deliberate
        exception to the "immutable by convention" rule, kept for decorator
        ergonomics. The boundary with :meth:`clone` is copy-on-register:
        fragments registered *before* a clone are carried into it; fragments
        registered *after* affect only the agent they were registered on.
        Register fragments at definition time (right after constructing the
        agent), or use :meth:`with_instructions` for a purely functional
        variant.

        The decorated callable receives the run context and returns (or
        awaits) a string. All fragments are concatenated to ``instructions``
        at render time, in registration order, separated by blank lines —
        together they make up the rendered system prompt the model sees
        (observable afterwards as :attr:`RunContext.system_prompt`). Returning
        an empty string skips the fragment.

        Example::

            agent = Agent(name="x", instructions="You are helpful.")

            @agent.instruction
            async def add_user_tier(ctx) -> str:
                return f"User tier: {ctx.deps.tier}"
        """
        self._fragments = (*self._fragments, fn)
        return fn

    def with_instructions(self, fn: InstructionsFn) -> "Agent[TDeps]":
        """Return a clone with one additional dynamic instructions fragment."""
        return self.clone(_fragments=(*self._fragments, fn))

    async def render_system_prompt(
        self, ctx: "RunContext[Any]", *, extra: "str | InstructionsFn | None" = None
    ) -> str:
        """Materialize the system prompt for a given run.

        Concatenates: the base ``instructions`` (str or callable), every
        fragment registered via :meth:`instruction`, and finally ``extra``
        (a per-call addendum supplied by the runner). Every callable receives
        ``ctx`` (a :class:`RunContext` — read user deps via ``ctx.deps``), the
        same handle tools and hooks get. Empty results are skipped so users can
        return ``""`` to opt out conditionally. The returned string is what
        surfaces as :attr:`RunContext.system_prompt`.
        """
        parts: list[str] = []

        async def render(fragment: "str | InstructionsFn | None") -> str:
            if fragment is None:
                return ""
            if callable(fragment):
                result = fragment(ctx)
                if hasattr(result, "__await__"):
                    return str(await result)
                return str(result)
            return str(fragment)

        base = await render(self.instructions)
        if base:
            parts.append(base)
        for frag in self._fragments:
            text = await render(frag)
            if text:
                parts.append(text)
        if extra is not None:
            extra_text = await render(extra)
            if extra_text:
                parts.append(extra_text)
        return "\n\n".join(parts)

    def as_tool(
        self,
        *,
        name: str | None = None,
        description: str | None = None,
        max_turns: int = DEFAULT_MAX_TURNS,
        budget: "RunBudget | None" = None,
        retry: "RetryPolicy | None" = None,
        context_policy: "ContextPolicy | None" = None,
        return_direct: bool = False,
    ) -> Tool:
        """Expose this agent as a :class:`Tool` callable by other agents.

        The execution-policy keywords are forwarded to the sub-run; see
        :func:`~lovia.agent_tool.agent_as_tool`.
        """
        return agent_as_tool(
            self,
            name=name,
            description=description,
            max_turns=max_turns,
            budget=budget,
            retry=retry,
            context_policy=context_policy,
            return_direct=return_direct,
        )

    def clone(self, **overrides: Any) -> "Agent[TDeps]":
        """Return a copy of this agent with selected fields overridden.

        Dynamic system-prompt fragments registered on the source agent are
        carried over as an immutable tuple, so the clone inherits them without
        sharing mutable prompt state.
        """
        return replace(self, **overrides)

    # ------------------------------------------------------------------ #
    # Convenience instance methods — thin wrappers over Runner
    # ------------------------------------------------------------------ #

    async def run(
        self,
        input: "str | list[Message]",
        **kwargs: Any,
    ) -> "RunResult":
        """Shortcut for ``Runner.run(self, input, **kwargs)``."""
        from .runner import Runner

        return await Runner.run(self, input, **kwargs)

    def run_sync(
        self,
        input: "str | list[Message]",
        **kwargs: Any,
    ) -> "RunResult":
        """Synchronous shortcut for ``Runner.run_sync(self, input, **kwargs)``."""
        from .runner import Runner

        return Runner.run_sync(self, input, **kwargs)

    def stream(
        self,
        input: "str | list[Message]",
        **kwargs: Any,
    ) -> "RunHandle":
        """Shortcut for ``Runner.stream(self, input, **kwargs)``."""
        from .runner import Runner

        return Runner.stream(self, input, **kwargs)
