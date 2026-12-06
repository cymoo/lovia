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

import inspect
import types
from typing import (
    Annotated,
    Any,
    Callable,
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
    return Annotated[(Optional[base], *meta)]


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
    return Annotated[(base, *new_meta)]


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


def function_args_schema(
    fn: Callable[..., object],
    *,
    strict: bool = False,
) -> tuple[JsonSchema, list[str]]:
    """Build a JSON Schema for a function's keyword arguments.

    Returns ``(schema, param_names)`` so the runner can validate inputs and
    map them back to call arguments.

    Parameters whose name starts with an underscore, or that are annotated as
    :class:`RunContext` (which the runner injects), are excluded from the
    schema. When ``strict=True`` the resulting object enforces
    ``additionalProperties: False`` and marks every field as required
    (matching OpenAI's strict-mode requirements).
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
    if strict:
        schema["additionalProperties"] = False
        schema["required"] = list(param_names)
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


def validate_args(fn: Callable[..., object], data: JsonObject) -> dict[str, object]:
    """Validate ``data`` against ``fn``'s signature and coerce types.

    One-shot convenience around :func:`build_args_validator`; prefer the
    builder when validating repeatedly for the same function.
    """
    return build_args_validator(fn)(data)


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
