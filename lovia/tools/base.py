"""Tool infrastructure: the :class:`Tool` type and the ``@tool`` decorator.

A :class:`Tool` is a thin wrapper around an async callable. The runner is the
only thing that invokes it, so the surface area stays small:

* ``name``, ``description``, ``parameters`` form the JSON Schema the model sees.
* ``invoke`` runs the underlying callable with already-validated kwargs.
* Simple policy kwargs (``permission``, ``retries``, ``timeout``,
  ``result_renderer``, ``parallel``) cover the common cases.
* Advanced callers can pass composable ``policies``.
"""

from __future__ import annotations

import asyncio
import dataclasses
import enum
import inspect
import json
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import (
    Any,
    Awaitable,
    Callable,
    Protocol,
    Union,
    cast,
    get_origin,
    get_type_hints,
    overload,
)
from uuid import UUID

from pydantic import BaseModel, ValidationError

from ..approvals import Decision, Verdict, as_verdict
from ..types import JsonObject, JsonSchema
from ..exceptions import (
    BudgetExceeded,
    InvalidToolArguments,
    RunCancelled,
    RunSuspended,
    UserError,
)
from ..run_context import RunContext
from ..schema import build_args_validator, function_args_schema, strictify

# Argument contract for the callables below. ``PermissionFn``,
# ``ToolInvoker``, and ``ToolPolicy`` all receive the *raw* arguments parsed
# from the model's tool call (``json.loads(call.arguments or "{}")``). Pydantic
# coercion, defaults, and validation happen only at the function boundary, inside
# the generated ``invoke`` (via the validator prebuilt by
# :func:`lovia.schema.build_args_validator`). This is deliberate:
# validation is bound to the target function's signature, which only the innermost
# ``invoke`` knows, so the surrounding wrappers stay schema-agnostic. A predicate
# or policy that needs coerced/defaulted values should apply its own validation.
#
# A permission predicate judges one call from its parsed arguments and the
# run context: ``"allow"`` runs it, ``"ask"`` routes it through the approval
# channel, ``"deny"`` refuses it; a ``Verdict`` adds the reason (and, for
# ``ask``, the scopes an "always allow" would cover). Never ``bool`` — see
# :func:`lovia.approvals.as_verdict`. A predicate whose verdict needs I/O may
# be ``async`` (or return any awaitable); the runner awaits it before the call.
PermissionFn = Callable[
    [dict[str, Any], "RunContext[Any]"],
    "Decision | Verdict | Awaitable[Decision | Verdict]",
]
# What ``Tool.permission`` accepts: a constant decision/verdict or a predicate.
Permission = Union[Decision, Verdict, PermissionFn]

# A ``wrap`` callable receives the underlying ``invoke``, the raw (unvalidated)
# args, and the run context. It must return (or await) the tool result. Use it to
# insert custom behavior around a single attempt (caching, mocking, custom
# auth, redaction). Retries and timeout, when configured, are applied *around*
# wrap — i.e. wrap sees one attempt at a time.
ToolInvoker = Callable[[dict[str, Any], "RunContext[Any]"], Awaitable[Any]]


class ToolPolicy(Protocol):
    """Composable behavior around one tool attempt.

    Policies receive the next callable in the chain plus the raw (unvalidated)
    arguments and context. They can mutate arguments, short-circuit, retry
    internally, redact results, cache, rate-limit, etc. Runner-level
    retries/timeouts are still applied around the composed attempt.
    """

    def __call__(
        self,
        invoke: ToolInvoker,
        args: dict[str, Any],
        ctx: "RunContext[Any]",
    ) -> Awaitable[Any]: ...


# Render the raw return value as the string the model receives. ``None`` uses
# the default renderer (str for strings, json.dumps for everything else).
# Renderers see *successful* results only: when a tool raises, the runner's
# own "Tool error: ..." string is final and bypasses both the per-tool and
# the agent-wide renderer.
ToolResultRenderer = Callable[[Any, "RunContext[Any]"], "str | Awaitable[str]"]


@dataclass
class Tool:
    """An executable capability the model can request."""

    name: str
    description: str
    parameters: JsonSchema
    # The underlying callable. The runner always awaits the result, so sync
    # callables are wrapped during construction.
    invoke: ToolInvoker
    # ---- flat policies ----
    # Whether a call may run: a constant ``"allow"`` / ``"ask"`` / ``"deny"``
    # (or ``Verdict`` with a reason), or a predicate over the raw arguments.
    permission: Permission = "allow"
    # Number of retries after the first attempt (0 = no retry). ``None`` means
    # "use the agent's default_tool_retries".
    retries: int | None = None
    # Per-attempt timeout in seconds. ``None`` means no timeout (or the
    # agent's default_tool_timeout if set).
    timeout: float | None = None
    # Cap (in characters) on the rendered output stored in the transcript;
    # longer outputs are truncated head+tail with a marker.
    # ``None`` means "use the agent's
    # ``max_tool_output_chars``" (which itself defaults to 200K).
    max_output_chars: int | None = None
    # Optional custom renderer for the result string the model sees.
    result_renderer: ToolResultRenderer | None = None
    # Advanced per-attempt policy chain. Policies compose in list order.
    policies: tuple[ToolPolicy, ...] = ()
    # Whether this call may execute concurrently with other tool calls of the
    # same assistant turn. ``False`` makes the call an execution barrier: the
    # runner first waits for every in-flight call of the turn to finish, then
    # runs this tool alone, then resumes spawning. Set it on tools with
    # non-reentrant side effects (shared mutable deps, ordered writes). Note
    # that a sync tool runs on a thread, and cancelling its call cannot
    # interrupt the thread. Distinct from ``ModelSettings.parallel_tool_calls``,
    # the request-side knob for whether the model may *emit* several calls in
    # one turn.
    parallel: bool = True
    # Output-side interface metadata, the dual of ``parameters``: results may
    # carry :class:`~lovia.parts.ImagePart` content. The runner uses it to
    # skip *ambient* registration (workspace/plugin bundles) for providers
    # that cannot see images; explicitly wired tools are never filtered —
    # the runner withholds their images from such a model
    # (``transcript.without_images``) — so the flag is a UX hint, never
    # load-bearing for correctness.
    returns_images: bool = False
    # Calling it again with the same arguments changes nothing more and
    # returns something as useful (a read). The runner relies on it in one
    # place: after an interruption, a call that may already have been
    # running is run again only when this is true; otherwise its result says
    # the outcome is unknown. False, as the MCP ``idempotentHint`` defaults.
    idempotent: bool = False
    # Ask the provider to enforce ``parameters`` while it samples the call
    # (OpenAI ``function.strict``, Anthropic ``strict``). ``parameters`` is
    # then held in its strict form (:func:`lovia.schema.strictify`).
    strict: bool = False
    # The result is the run's answer: when this tool is the turn's only call
    # and succeeds, the run ends with its output, with no further model call.
    return_direct: bool = False
    # Set by a tool that only forwards to another (the MCP plugin's
    # ``call_mcp_tool``): given this call's arguments, the name and arguments
    # of the call it will make, or ``None`` when it names no such tool. Tool
    # guardrails are put that call, so a rule written for a tool holds
    # however the tool is reached.
    _forwards: "Callable[[dict[str, Any]], tuple[str, dict[str, Any]] | None] | None" = field(
        default=None, repr=False
    )

    def __post_init__(self) -> None:
        if not self.strict:
            return
        strict = strictify(self.parameters)
        if strict is None:
            raise UserError(
                f"Tool {self.name!r} cannot be strict: its parameters have "
                "no strict JSON Schema form",
                hint="Strict mode needs every object to list its keys and "
                "every type to be spelled out: replace a dict[str, X] "
                "parameter with a list of key/value models, and avoid Any, "
                "tuples, recursive models and discriminated unions — or "
                "drop strict=True.",
            )
        self.parameters = strict

    def decide(
        self, args: dict[str, Any], ctx: "RunContext[Any]"
    ) -> "Verdict | Awaitable[Verdict]":
        """The permission verdict for one call — or, for an async predicate,
        an awaitable of it (``await`` the result when ``inspect.isawaitable``
        says so). Raises ``TypeError`` on an invalid ``permission`` value,
        from the call or from the await (the runner fails closed on that)."""
        value = (
            self.permission(args, ctx) if callable(self.permission) else self.permission
        )
        if inspect.isawaitable(value):
            return _awaited_verdict(value)
        return as_verdict(value)

    def openai_schema(self) -> JsonObject:
        function: JsonObject = {
            "name": self.name,
            "description": self.description,
            "parameters": self.parameters,
        }
        if self.strict:
            function["strict"] = True
        return {"type": "function", "function": function}


def truncate_tool_output(text: str, limit: int) -> str:
    """Truncate ``text`` to roughly ``limit`` chars, keeping head and tail.

    The head carries most of the budget (structure, status lines); a short
    tail survives because many tools put totals/errors last. A marker in the
    middle states how much was cut so the model knows the output is partial.
    """
    if len(text) <= limit:
        return text
    limit = max(1, limit)
    head = max(1, int(limit * 0.8))
    tail = max(0, limit - head)
    marker = (
        f"\n\n[... tool output truncated: kept {head + tail:,} "
        f"of {len(text):,} chars ...]\n\n"
    )
    return text[:head] + marker + (text[-tail:] if tail else "")


_output_limit: ContextVar[int | None] = ContextVar("lovia_output_limit", default=None)


def output_limit() -> int | None:
    """The cap, in chars of the rendered output, on the tool call now running.

    The tool's own ``max_output_chars``, else the agent's
    ``max_tool_output_chars``; ``None`` outside a tool call or when nothing
    caps it. A tool returning structured text can check its room and fail
    with a useful error instead of being cut mid-structure.
    """
    return _output_limit.get()


async def _awaited_verdict(value: "Awaitable[Decision | Verdict]") -> Verdict:
    return as_verdict(await value)


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


def _to_jsonable(value: Any, *, _depth: int = 0) -> Any:
    """Recursively convert Pydantic models and dataclasses to JSON-safe types."""
    if _depth > 50:
        return str(value)
    if isinstance(value, BaseModel):
        return _to_jsonable(value.model_dump(mode="json"), _depth=_depth + 1)
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return _to_jsonable(dataclasses.asdict(value), _depth=_depth + 1)
    if isinstance(value, enum.Enum):
        return _to_jsonable(value.value, _depth=_depth + 1)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, (Decimal, Path, UUID)):
        return str(value)
    if isinstance(value, bytes):
        try:
            return value.decode()
        except UnicodeDecodeError:
            return value.hex()
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_to_jsonable(v, _depth=_depth + 1) for v in value]
    if isinstance(value, dict):
        return {
            _jsonable_key(k, _depth=_depth + 1): _to_jsonable(v, _depth=_depth + 1)
            for k, v in value.items()
        }
    return value


def _jsonable_key(value: Any, *, _depth: int) -> str | int | float | bool | None:
    key = _to_jsonable(value, _depth=_depth)
    if isinstance(key, (str, int, float, bool)) or key is None:
        return key
    return str(key)


def result_to_text(result: Any) -> str:
    """Turn a tool result into the string the model sees: ``str`` as-is,
    anything else as JSON.

    The fallback when no :data:`ToolResultRenderer` applies — and a helper
    for renderers, but not one itself: it takes no ``ctx``.
    """
    if isinstance(result, str):
        return result
    result = _to_jsonable(result)
    try:
        return json.dumps(result, ensure_ascii=False)
    except TypeError:
        return str(result)


async def run_tool(
    tool: "Tool",
    args: dict[str, Any],
    ctx: "RunContext[Any]",
    *,
    # Passed explicitly rather than read from ``ctx.agent`` so this stays a pure,
    # agent-agnostic helper — easy to test and not coupled to Agent's field
    # names. The runner supplies them from ``state.agent``.
    default_retries: int = 0,
    default_timeout: float | None = None,
) -> Any:
    """Invoke ``tool`` honoring policy chain / retries / timeout.

    Retries and timeout are applied *around* the per-attempt policy chain so
    each policy sees a single attempt unless it intentionally loops itself.
    """
    num_retries = tool.retries if tool.retries is not None else default_retries
    attempts = 1 + max(0, num_retries)
    timeout = tool.timeout if tool.timeout is not None else default_timeout

    policies = tool.policies

    async def one_attempt(a: dict[str, Any], c: "RunContext[Any]") -> Any:
        return await apply_tool_policies(tool.invoke, policies, a, c)

    last_exc: BaseException | None = None
    for attempt in range(1, attempts + 1):
        attempt_args = dict(args)
        try:
            if timeout is not None:
                return await asyncio.wait_for(
                    one_attempt(attempt_args, ctx), timeout=timeout
                )
            return await one_attempt(attempt_args, ctx)
        except (RunCancelled, RunSuspended, BudgetExceeded, InvalidToolArguments):
            # Not retried: none of these can clear on its own, so retrying only
            # burns attempts and backoff sleeps. RunSuspended is the tool
            # putting its answer off (the runner stops the run at the call).
            # RunCancelled and BudgetExceeded
            # part ways upstream — the runner re-raises RunCancelled (run-global
            # signal) but turns BudgetExceeded into a tool-error result (budgets
            # are scoped: a sub-run's exhausted budget is a recoverable
            # delegation failure, and the run's own budget is re-checked at the
            # next safe point). InvalidToolArguments is deterministic for the
            # given args; it becomes a tool-error result carrying the validation
            # message the model needs to correct the call.
            raise
        except Exception as exc:  # noqa: BLE001 — we want to retry any tool error
            last_exc = exc
            if attempt >= attempts:
                raise
            # Exponential backoff for transient failures.
            await asyncio.sleep(min(5.0, 0.1 * (2 ** (attempt - 1))))
    # Unreachable, but keeps type-checkers happy.
    assert last_exc is not None
    raise last_exc


async def apply_tool_policies(
    invoke: ToolInvoker,
    policies: tuple[ToolPolicy, ...],
    args: dict[str, Any],
    ctx: "RunContext[Any]",
) -> Any:
    """Apply ``policies`` in order around ``invoke``."""

    next_in_chain = invoke
    for policy in reversed(policies):
        inner = next_in_chain

        async def wrapped(
            a: dict[str, Any],
            c: "RunContext[Any]",
            *,
            _policy: ToolPolicy = policy,
            _inner: ToolInvoker = inner,
        ) -> Any:
            return await _policy(_inner, a, c)

        next_in_chain = wrapped
    return await next_in_chain(args, ctx)


async def render_tool_result(
    tool: "Tool",
    result: Any,
    ctx: "RunContext[Any]",
    *,
    # Passed explicitly rather than read from ``ctx.agent.tool_result_renderer``,
    # keeping this helper agent-agnostic and consistent with ``run_tool`` above.
    # The runner supplies it from ``state.agent``.
    default: ToolResultRenderer | None = None,
) -> str:
    """Convert a raw tool result into the string the model receives.

    Resolution order:

    1. The tool's own ``result_renderer`` if set.
    2. ``default`` (typically ``agent.tool_result_renderer``) if provided.
    3. :func:`result_to_text` (``str`` / ``json.dumps``).
    """
    renderer = tool.result_renderer or default
    if renderer is None:
        return result_to_text(result)
    rendered = await _maybe_await(renderer(result, ctx))
    return result_to_text(rendered)


@overload
def tool(
    fn: Callable[..., Any],
    *,
    name: str | None = None,
    description: str | None = None,
    permission: Permission = "allow",
    retries: int | None = None,
    timeout: float | None = None,
    max_output_chars: int | None = None,
    result_renderer: ToolResultRenderer | None = None,
    policies: list[ToolPolicy] | tuple[ToolPolicy, ...] = (),
    parallel: bool = True,
    returns_images: bool = False,
    idempotent: bool = False,
    return_direct: bool = False,
    strict: bool = False,
) -> Tool: ...


@overload
def tool(
    fn: None = None,
    *,
    name: str | None = None,
    description: str | None = None,
    permission: Permission = "allow",
    retries: int | None = None,
    timeout: float | None = None,
    max_output_chars: int | None = None,
    result_renderer: ToolResultRenderer | None = None,
    policies: list[ToolPolicy] | tuple[ToolPolicy, ...] = (),
    parallel: bool = True,
    returns_images: bool = False,
    idempotent: bool = False,
    return_direct: bool = False,
    strict: bool = False,
) -> Callable[[Callable[..., Any]], Tool]: ...


def tool(
    fn: Callable[..., Any] | None = None,
    *,
    name: str | None = None,
    description: str | None = None,
    permission: Permission = "allow",
    retries: int | None = None,
    timeout: float | None = None,
    max_output_chars: int | None = None,
    result_renderer: ToolResultRenderer | None = None,
    policies: list[ToolPolicy] | tuple[ToolPolicy, ...] = (),
    parallel: bool = True,
    returns_images: bool = False,
    idempotent: bool = False,
    return_direct: bool = False,
    strict: bool = False,
) -> Tool | Callable[[Callable[..., Any]], Tool]:
    """Decorate a function to turn it into a :class:`Tool`.

    The function may be sync or async; sync functions are run on a thread so
    they don't block the event loop. Tools opt in to receiving the
    :class:`RunContext` by annotating their first parameter as
    ``RunContext`` or ``RunContext[Deps]``. The parameter name does not
    matter — only the annotation does.

    Parameter metadata may be carried via :data:`typing.Annotated`. Both
    ``Annotated[str, "the query"]`` (bare string description) and
    ``Annotated[int, Field(ge=0)]`` (full pydantic ``Field``) are recognised.

    ``strict=True`` asks the provider to enforce the schema while it samples
    the call. The schema is sent in its strict form
    (:func:`lovia.schema.strictify`): every argument required — one with a
    default is supplied by the model — and no extra keys at any depth. A
    signature with no strict form (a ``dict[str, X]`` parameter, say) raises
    :class:`UserError` here. Arguments are still validated against the
    signature.

    ``max_output_chars`` caps the rendered output stored in the transcript:
    longer results are truncated (head + tail, with a marker) before they
    enter the transcript and their raw return value is dropped, bounding
    memory and storage for tools that can return huge payloads. ``None``
    falls back to the agent's ``max_tool_output_chars`` (default: 200,000).

    ``parallel=False`` opts the tool out of concurrent execution: calls of
    one assistant turn normally run in parallel, but this tool becomes an
    execution barrier — every in-flight call finishes first, the tool runs
    alone, then the rest of the turn's calls proceed. Use it for tools with
    non-reentrant side effects. Cancelling a batch cannot interrupt a sync
    tool's thread (it finishes in the background).

    ``idempotent=True`` declares that calling the tool again with the same
    arguments changes nothing more and returns something as useful — a read,
    say. A resumed run then reruns a call that may have been running when
    the run stopped; otherwise that call is not repeated and the model is
    told its outcome is unknown.

    ``return_direct=True`` makes the result the run's answer: when this tool
    is the only call of its turn and its result is not an error, the run ends
    with that result's text verbatim (``RunResult.direct`` is true) instead of
    asking the model again. Output guardrails still judge it. Not combinable
    with structured output.
    """

    def make(func: Callable[..., Any]) -> Tool:
        tool_name = name or func.__name__
        tool_desc = (
            description
            if description is not None
            else (inspect.getdoc(func) or "").strip()
        )
        parameters, _ = function_args_schema(func)
        # Built once here: per-call validation must not pay for
        # get_type_hints + create_model on every invocation.
        validate = build_args_validator(func)
        properties = parameters.get("properties")
        arg_names = [str(k) for k in properties] if isinstance(properties, dict) else []

        context_param = _find_context_param(func)
        is_async = inspect.iscoroutinefunction(func)

        async def invoke(args: dict[str, Any], ctx: "RunContext[Any]") -> Any:
            try:
                kwargs = validate(args)
            except ValidationError as exc:
                # Distinguish bad arguments from failures of the tool body: the
                # former are deterministic, so run_tool skips retries, and the
                # compact message (no pydantic doc URLs) is what the model
                # needs to correct the call.
                details = "; ".join(
                    f"{'.'.join(str(p) for p in err['loc']) or 'arguments'}: "
                    f"{err['msg']}"
                    for err in exc.errors(include_url=False)
                )
                # Validation drops unknown keys silently, so a misnamed
                # argument (old_text for old) reads as merely "missing" and
                # the model resends the same call. Name the strays.
                unexpected = [k for k in args if k not in arg_names]
                if unexpected:
                    details += (
                        f"; unexpected arguments: {', '.join(unexpected)} "
                        f"(parameters: {', '.join(arg_names)})"
                    )
                raise InvalidToolArguments(
                    f"Invalid arguments for tool {tool_name!r}: {details}"
                ) from exc
            if context_param is not None:
                kwargs[context_param] = ctx
            if is_async:
                return await cast(Awaitable[Any], func(**kwargs))
            # Offload sync work so we don't block the event loop.
            return await asyncio.to_thread(func, **kwargs)

        return Tool(
            name=tool_name,
            description=tool_desc,
            parameters=parameters,
            invoke=invoke,
            permission=permission,
            retries=retries,
            timeout=timeout,
            max_output_chars=max_output_chars,
            result_renderer=result_renderer,
            policies=tuple(policies),
            parallel=parallel,
            returns_images=returns_images,
            idempotent=idempotent,
            return_direct=return_direct,
            strict=strict,
        )

    if fn is None:
        return make
    return make(fn)


def _find_context_param(func: Callable[..., Any]) -> str | None:
    """Return the name of the parameter annotated as ``RunContext`` (or ``None``).

    Annotations are resolved lazily via ``get_type_hints`` so ``from __future__
    import annotations`` (string-form annotations) keeps working.
    """
    try:
        sig = inspect.signature(func)
        hints = get_type_hints(func, include_extras=False)
    except Exception:
        # Unresolvable forward refs etc. fall through to "no context"; this
        # matches how the rest of the framework treats schema introspection.
        return None
    matches: list[str] = []
    for pname in sig.parameters:
        annotation = hints.get(pname)
        if annotation is None:
            continue
        origin = get_origin(annotation) or annotation
        if origin is RunContext:
            matches.append(pname)
    if len(matches) > 1:
        raise UserError(
            "Tool functions can have at most one RunContext parameter.",
            hint="Remove the extra RunContext annotation or pass that value through ctx.deps.",
        )
    return matches[0] if matches else None
