"""Type -> JSON Schema conversion.

The framework accepts four flavours of "schema" from users:

* a :class:`pydantic.BaseModel` subclass,
* a :func:`dataclasses.dataclass`,
* a :class:`typing.TypedDict`,
* a plain function whose parameters carry type hints.

This module normalizes all of them into a JSON Schema dict suitable for OpenAI
Chat Completions ``tools`` and ``response_format`` payloads. We rely on
pydantic for the heavy lifting (it already handles dataclasses, TypedDicts,
and primitive type adapters), which keeps this file short while staying
correct on tricky cases (``Optional``, ``Literal``, ``Union``, nested models).

Parameter annotations may be wrapped in :data:`typing.Annotated` to carry
extra metadata. Two forms are recognised:

* ``Annotated[T, pydantic.Field(description=..., ge=..., ...)]`` — pydantic
  handles the JSON Schema enrichment automatically.
* ``Annotated[T, "free-text description"]`` — bare strings are converted to
  ``Field(description=...)`` so users don't need to import pydantic.
"""

from __future__ import annotations

import copy
import inspect
import json
import types
from typing import (
    Annotated,
    Any,
    Callable,
    Mapping,
    Optional,
    Union,
    cast,
    get_args,
    get_origin,
    get_type_hints,
)

from pydantic import BaseModel, Field, TypeAdapter, create_model

from .exceptions import UserError
from .types import JsonObject, JsonSchema


def _is_context_annotation(annotation: object) -> bool:
    """True if ``annotation`` is ``RunContext`` or ``RunContext[X]``.

    Imported lazily to avoid a circular import (``run_context`` does not
    depend on this module, but conceptually it lives "above" schema).
    """
    from .run_context import RunContext

    # Unwrap Annotated[T, ...] for the context check; the marker matters,
    # not the metadata.
    if get_origin(annotation) is Annotated:
        annotation = get_args(annotation)[0]
    origin = get_origin(annotation) or annotation
    return origin is RunContext


def _hoist_optional(annotation: object) -> object:
    """Rewrite ``Optional[Annotated[T, meta]]`` as ``Annotated[T | None, meta]``.

    Python 3.10's ``get_type_hints`` wraps a ``ann = None`` parameter in
    ``Optional[...]`` (removed in 3.11), burying ``Annotated`` metadata inside
    a union member — where pydantic ignores it, silently dropping the Field's
    description and constraints from the schema. Hoisting the metadata back
    out is semantically identical and keeps schemas byte-identical across
    Python versions (``Optional`` flattens an already-optional ``T``).
    """
    origin = get_origin(annotation)
    if origin is not Union and origin is not types.UnionType:
        return annotation
    args = get_args(annotation)
    if len(args) != 2 or type(None) not in args:
        return annotation
    inner = args[0] if args[1] is type(None) else args[1]
    if get_origin(inner) is not Annotated:
        return annotation
    base, *meta = get_args(inner)
    # Bound to a name, not inlined as ``Annotated[(x, *meta)]``: recent mypy
    # can't tell that 3.10-valid form from 3.11's ``X[a, *b]`` and rejects it.
    params = (Optional[base], *meta)
    return Annotated[params]


def _normalize_annotation(annotation: object) -> object:
    """Convert ``Annotated[T, "desc"]`` to ``Annotated[T, Field(description=...)]``.

    Bare string metadata is treated as a description so users can write
    ``query: Annotated[str, "the search query"]`` without importing pydantic.
    Existing ``Field(...)`` metadata is left intact.
    """
    annotation = _hoist_optional(annotation)
    if get_origin(annotation) is not Annotated:
        return annotation
    base, *meta = get_args(annotation)
    new_meta: list[object] = []
    for item in meta:
        if isinstance(item, str):
            new_meta.append(Field(description=item))
        else:
            new_meta.append(item)
    params = (base, *new_meta)  # bound to a name for mypy, see _hoist_optional
    return Annotated[params]


def _iter_arg_params(
    fn: Callable[..., object],
) -> list[tuple[str, inspect.Parameter, object]]:
    """Yield ``(name, param, annotation)`` for each LLM-visible parameter.

    Skips ``self``/``cls``, underscore-prefixed names, var-args, and any
    parameter annotated as :class:`RunContext` (those are runner-injected).
    """
    sig = inspect.signature(fn)
    hints = get_type_hints(fn, include_extras=True)
    out: list[tuple[str, inspect.Parameter, object]] = []
    for name, param in sig.parameters.items():
        if name.startswith("_") or name in ("self", "cls"):
            continue
        if param.kind in (
            inspect.Parameter.VAR_POSITIONAL,
            inspect.Parameter.VAR_KEYWORD,
        ):
            continue
        annotation = hints.get(name, _unannotated(param))
        if _is_context_annotation(annotation):
            continue
        out.append((name, param, _normalize_annotation(annotation)))
    return out


def _unannotated(param: inspect.Parameter) -> object:
    """The type of a parameter that has no annotation: its default's when
    that is a plain scalar (``n=3`` takes an integer), a string when it has
    no default, and anything otherwise (``items=None``)."""
    if param.default is inspect.Parameter.empty:
        return str
    if type(param.default) in (bool, int, float, str):
        return type(param.default)
    return Any


def _args_model(fn: Callable[..., object], fields: dict[str, object]) -> Any:
    """The one-off pydantic model of ``fn``'s arguments."""
    try:
        return create_model(f"{fn.__name__.title()}Args", **fields)  # type: ignore[call-overload]
    except Exception as exc:
        raise UserError(
            f"Cannot build an argument schema for {fn.__name__!r}: {exc}",
            hint="A parameter name pydantic reserves (model_config, a "
            "model_* name) or an annotation it cannot read is the usual "
            "cause: rename the parameter, or annotate it with a supported type.",
        ) from exc


def model_json_schema(tp: object) -> JsonSchema:
    """Return a JSON Schema for an arbitrary supported type ``tp``."""
    # Pydantic BaseModel subclass - use its built-in schema.
    if isinstance(tp, type) and issubclass(tp, BaseModel):
        return _strip_titles(tp.model_json_schema())

    # Everything else goes through TypeAdapter, which handles dataclasses,
    # TypedDicts, primitives, generics, unions, etc.
    return _strip_titles(TypeAdapter(tp).json_schema())


# Keywords both official strict modes take as written.
_STRICT_KEPT = frozenset(
    {
        "type",
        "properties",
        "required",
        "additionalProperties",
        "items",
        "anyOf",
        "enum",
        "const",
        "description",
        "pattern",
        "format",
    }
)
# Value keywords one strict mode or the other rejects. They move into the
# description, so the model still reads them.
_STRICT_NOTED = frozenset(
    {
        "default",
        "examples",
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "multipleOf",
        "minLength",
        "maxLength",
        "minItems",
        "maxItems",
        "uniqueItems",
    }
)
_STRICT_FORMATS = frozenset(
    {
        "date-time",
        "time",
        "date",
        "duration",
        "email",
        "hostname",
        "ipv4",
        "ipv6",
        "uuid",
    }
)


class _NotStrict(Exception):
    """The schema has no strict form."""


def strictify(schema: JsonSchema) -> JsonSchema | None:
    """A copy of ``schema`` that strict mode accepts, or ``None`` when it has
    no strict form.

    Strict mode is the provider enforcing a schema while it samples: OpenAI's
    ``strict: true`` (``response_format`` and function tools) and Anthropic's
    ``output_config.format`` and ``strict`` tools. The result meets the rules
    the two share, so one schema serves both:

    * every object lists its keys: ``additionalProperties: false`` and every
      property in ``required`` (a field with a default is supplied by the
      model);
    * ``$ref`` is inlined and ``$defs`` dropped;
    * ``default``, ``examples``, the numeric, length and item-count limits
      and a ``format`` outside the common set are removed and appended to the
      ``description``. The reply is still validated against the original
      type, so nothing is lost but the provider-side guarantee.

    ``None`` when:

    * the root is not an object (a list, a scalar, a union);
    * an object has free-form keys — no ``properties``, or
      ``additionalProperties`` that is ``true`` or a schema (``dict[str, X]``);
    * a model is recursive (Anthropic rejects it), or a ``$ref`` points
      outside ``$defs``;
    * a schema says nothing of its type (``Any``);
    * any other keyword appears: ``oneOf`` (a discriminated union),
      ``allOf``, ``not``, ``prefixItems`` (a tuple), ``patternProperties``, …
    """
    defs = schema.get("$defs")
    root = {key: value for key, value in schema.items() if key != "$defs"}
    try:
        strict = _strict(root, defs if isinstance(defs, dict) else {}, frozenset())
    except _NotStrict:
        return None
    return strict if strict.get("type") == "object" else None


def _strict(node: object, defs: Mapping[str, Any], seen: frozenset[str]) -> JsonSchema:
    if not isinstance(node, dict):
        raise _NotStrict
    while "$ref" in node:
        ref = node["$ref"]
        name = ref.removeprefix("#/$defs/") if isinstance(ref, str) else ""
        target = defs.get(name)
        if not isinstance(target, dict) or name in seen:
            raise _NotStrict  # external, dangling or recursive
        seen = seen | {name}
        # The keys beside a ``$ref`` (a field's own description) win.
        node = {**target, **{k: v for k, v in node.items() if k != "$ref"}}
    if not node.keys() & {"type", "anyOf", "enum", "const"}:
        raise _NotStrict
    out: JsonSchema = {}
    notes: list[str] = []
    for key, value in node.items():
        if key in _STRICT_NOTED or (key == "format" and value not in _STRICT_FORMATS):
            notes.append(f"{key}: {json.dumps(value, ensure_ascii=False)}")
        elif key not in _STRICT_KEPT:
            raise _NotStrict
        elif key == "properties" and isinstance(value, dict):
            out[key] = {name: _strict(sub, defs, seen) for name, sub in value.items()}
        elif key == "anyOf" and isinstance(value, list):
            out[key] = [_strict(sub, defs, seen) for sub in value]
        elif key == "items":
            out[key] = _strict(value, defs, seen)
        else:
            out[key] = copy.deepcopy(value)
    kind = node.get("type")
    if kind == "object" or (isinstance(kind, list) and "object" in kind):
        properties = out.get("properties")
        free_form = node.get("additionalProperties") not in (None, False)
        if not isinstance(properties, dict) or free_form:
            raise _NotStrict
        out["additionalProperties"] = False
        out["required"] = list(properties)
    if notes:
        described = out.get("description")
        joined = ", ".join(notes)
        out["description"] = f"{described} ({joined})" if described else joined
    return out


def function_args_schema(
    fn: Callable[..., object],
) -> tuple[JsonSchema, list[str]]:
    """Build a JSON Schema for a function's keyword arguments.

    Returns ``(schema, param_names)`` so the runner can validate inputs and
    map them back to call arguments.

    Parameters whose name starts with an underscore, or that are annotated as
    :class:`RunContext` (which the runner injects), are excluded from the
    schema.
    """
    fields: dict[str, object] = {}
    param_names: list[str] = []
    for name, param, annotation in _iter_arg_params(fn):
        default = param.default if param.default is not inspect.Parameter.empty else ...
        fields[name] = (annotation, default)
        param_names.append(name)

    if not fields:
        # OpenAI requires an object schema even when the function takes no args.
        return {"type": "object", "properties": {}, "additionalProperties": False}, []

    # ``create_model`` gives us a one-off pydantic model whose JSON Schema is
    # exactly what we want for the tool's ``parameters`` field.
    Model = _args_model(fn, fields)
    schema = _strip_titles(Model.model_json_schema())
    schema.setdefault("additionalProperties", False)
    return schema, param_names


def build_args_validator(
    fn: Callable[..., object],
) -> Callable[[JsonObject], dict[str, object]]:
    """Build a reusable argument validator for ``fn``.

    The signature is resolved and the pydantic model constructed once, so
    callers on a hot path (every tool invocation) don't pay for
    ``get_type_hints`` + ``create_model`` per call. The returned callable
    validates a parsed-JSON dict and returns coerced kwargs (e.g. ``"3"``
    becomes ``3`` for an ``int`` annotation). Values are read back as
    attributes (not ``model_dump``) so parameters annotated with a pydantic
    model or dataclass receive the validated instance, not a plain dict.
    """
    fields: dict[str, object] = {}
    for name, param, annotation in _iter_arg_params(fn):
        default = param.default if param.default is not inspect.Parameter.empty else ...
        fields[name] = (annotation, default)
    if not fields:
        return lambda data: {}
    Model = _args_model(fn, fields)
    names = list(fields)

    def validate(data: JsonObject) -> dict[str, object]:
        validated = Model(**data)
        return {name: getattr(validated, name) for name in names}

    return validate


def coerce_output(tp: object, data: object) -> object:
    """Coerce ``data`` (usually parsed JSON) into ``tp`` via pydantic."""
    if tp is str:
        return data if isinstance(data, str) else str(data)
    if isinstance(tp, type) and issubclass(tp, BaseModel):
        if isinstance(data, str):
            return tp.model_validate_json(data)
        return tp.model_validate(data)
    if isinstance(data, str):
        return TypeAdapter(tp).validate_json(data)
    return TypeAdapter(tp).validate_python(data)


def _strip_titles(schema: JsonSchema) -> JsonSchema:
    """Remove pydantic's auto-generated ``title`` fields.

    They are valid JSON Schema but add noise to the system prompt and tool
    payloads. Strip them recursively for a cleaner wire format.

    Only string values are removed: inside a ``properties`` dict the key
    ``title`` is a *field name* whose value is a schema dict, and stripping
    it would silently drop the user's field.
    """
    if isinstance(schema, dict):
        if isinstance(schema.get("title"), str):
            del schema["title"]
        for value in schema.values():
            if isinstance(value, dict):
                _strip_titles(cast(JsonObject, value))
            elif isinstance(value, list):
                for item in value:
                    if isinstance(item, dict):
                        _strip_titles(cast(JsonObject, item))
    return schema
