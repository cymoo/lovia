from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Any, Literal, Optional, Union

import pytest
from pydantic import BaseModel, Field
from typing_extensions import TypedDict

from lovia import RunContext, UserError
from lovia.schema import (
    build_args_validator,
    coerce_output,
    function_args_schema,
    model_json_schema,
    strictify,
)


class Point(BaseModel):
    x: int
    y: int


@dataclass
class Range:
    lo: int
    hi: int


class CityWeather(TypedDict):
    city: str
    temp_c: float


def test_pydantic_schema() -> None:
    s = model_json_schema(Point)
    assert s["type"] == "object"
    assert set(s["required"]) == {"x", "y"}


def test_dataclass_schema() -> None:
    s = model_json_schema(Range)
    assert s["type"] == "object"
    assert "lo" in s["properties"] and "hi" in s["properties"]


def test_typeddict_schema() -> None:
    s = model_json_schema(CityWeather)
    assert s["type"] == "object"
    assert s["properties"]["temp_c"]["type"] == "number"


def test_function_args_schema_ignores_run_context() -> None:
    def fn(ctx: RunContext, query: str, limit: int = 10) -> str:
        return ""

    schema, names = function_args_schema(fn)
    assert names == ["query", "limit"]
    assert "ctx" not in (schema.get("properties") or {})

    # The exclusion is annotation-based: a param named "ctx" but NOT typed
    # as RunContext is treated as a normal LLM-supplied arg.
    def fn2(query: str, ctx: str = "") -> str:
        return ""

    schema2, names2 = function_args_schema(fn2)
    assert names2 == ["query", "ctx"]


def test_optional_annotated_keeps_field_metadata() -> None:
    # Python 3.10's get_type_hints wraps an `ann = None` param in Optional[...],
    # burying the Annotated Field inside a union member — which used to drop
    # its description and constraints from the schema (silently, and on 3.10
    # only). The schema must come out identical on every supported version.
    def fn(
        x: Annotated[int | None, Field(default=None, ge=1, description="the x")] = None,
    ) -> None:
        return None

    schema, _ = function_args_schema(fn)
    assert schema["properties"]["x"] == {
        "anyOf": [{"minimum": 1, "type": "integer"}, {"type": "null"}],
        "default": None,
        "description": "the x",
    }


def test_user_written_optional_around_annotated() -> None:
    # The hoist also normalizes an explicit Optional[Annotated[...]]: the
    # metadata applies to the whole optional value, on every version.
    def fn(name: Optional[Annotated[str, Field(description="who")]] = None) -> None:
        return None

    schema, _ = function_args_schema(fn)
    prop = schema["properties"]["name"]
    assert prop["description"] == "who"
    assert {"type": "null"} in prop["anyOf"]


def test_validate_args_coerces() -> None:
    def fn(a: int, b: float = 1.5) -> float:
        return a + b

    out = build_args_validator(fn)({"a": "3"})
    assert out == {"a": 3, "b": 1.5}


def test_coerce_output_to_pydantic() -> None:
    p = coerce_output(Point, {"x": 1, "y": 2})
    assert isinstance(p, Point)
    assert (p.x, p.y) == (1, 2)


def test_schema_preserves_user_field_named_title() -> None:
    # Pydantic's auto-generated ``title`` annotations are stripped, but a
    # *field* named ``title`` (a dict under ``properties``) must survive.
    class Doc(BaseModel):
        title: str
        body: str

    s = model_json_schema(Doc)
    assert s["properties"]["title"] == {"type": "string"}
    assert set(s["required"]) == {"title", "body"}
    assert "title" not in s  # the schema-level annotation is still stripped


def test_unannotated_parameter_takes_the_type_of_its_default() -> None:
    def fn(x, n=3, ratio=0.5, flag=False, items=None):  # type: ignore[no-untyped-def]
        return ""

    schema, _ = function_args_schema(fn)
    props = schema["properties"]
    assert props["x"] == {"type": "string"}
    assert props["n"] == {"default": 3, "type": "integer"}
    assert props["ratio"] == {"default": 0.5, "type": "number"}
    assert props["flag"] == {"default": False, "type": "boolean"}
    assert "type" not in props["items"]  # None says nothing about the type
    out = build_args_validator(fn)({"x": "a", "n": 5, "items": [1, 2]})
    assert out["n"] == 5 and out["items"] == [1, 2]


def test_parameter_name_pydantic_reserves_is_a_user_error() -> None:
    def fn(model_config: str) -> str:
        return ""

    with pytest.raises(UserError, match="model_config"):
        function_args_schema(fn)


def test_validate_args_keeps_nested_model_instances() -> None:
    def fn(point: Point, scale: int = 1) -> str:
        return ""

    out = build_args_validator(fn)({"point": {"x": 1, "y": 2}, "scale": "3"})
    assert isinstance(out["point"], Point)
    assert (out["point"].x, out["point"].y) == (1, 2)
    assert out["scale"] == 3


# ------------------------------------------------------------------ strictify


class Line(BaseModel):
    start: Point
    end: Annotated[Point, Field(description="where it stops")]
    label: Optional[str] = None
    width: Annotated[int, Field(ge=1, le=9, description="pixels")] = 1
    tags: list[str] = []


def test_strictify_closes_every_object_and_requires_every_property() -> None:
    source = model_json_schema(Line)
    before = repr(source)
    strict = strictify(source)

    assert repr(source) == before  # a copy: the type's own schema is untouched
    point = {
        "properties": {"x": {"type": "integer"}, "y": {"type": "integer"}},
        "required": ["x", "y"],
        "type": "object",
        "additionalProperties": False,
    }
    assert strict == {
        "properties": {
            # $ref inlined, $defs gone; a field's own description wins.
            "start": point,
            "end": {**point, "description": "where it stops"},
            "label": {
                "anyOf": [{"type": "string"}, {"type": "null"}],
                "description": "default: null",
            },
            # Limits and defaults move into the description.
            "width": {
                "description": "pixels (default: 1, maximum: 9, minimum: 1)",
                "type": "integer",
            },
            "tags": {
                "items": {"type": "string"},
                "type": "array",
                "description": "default: []",
            },
        },
        "required": ["start", "end", "label", "width", "tags"],
        "type": "object",
        "additionalProperties": False,
    }
    assert strictify(strict) == strict


def test_strictify_keeps_a_property_named_like_a_keyword() -> None:
    class Odd(BaseModel):
        default: int
        title: str
        oneOf: str

    strict = strictify(model_json_schema(Odd))
    assert strict is not None
    assert strict["required"] == ["default", "title", "oneOf"]


def test_strictify_drops_only_the_formats_strict_mode_lacks() -> None:
    schema = {
        "type": "object",
        "properties": {
            "when": {"type": "string", "format": "date-time"},
            "url": {"type": "string", "format": "uri", "minLength": 1},
        },
    }
    strict = strictify(schema)
    assert strict is not None
    assert strict["properties"] == {
        "when": {"type": "string", "format": "date-time"},
        "url": {"type": "string", "description": 'format: "uri", minLength: 1'},
    }


class Tree(BaseModel):
    value: int
    children: list["Tree"] = []


class Cat(BaseModel):
    kind: Literal["cat"]


class Dog(BaseModel):
    kind: Literal["dog"]


class Pet(BaseModel):
    pet: Annotated[Union[Cat, Dog], Field(discriminator="kind")]


class Bag(BaseModel):
    items: dict[str, int]


class Loose(BaseModel):
    anything: Any


class Pair(BaseModel):
    pair: tuple[int, str]


@pytest.mark.parametrize(
    "tp",
    [
        Bag,  # free-form keys
        dict[str, int],
        Loose,  # no type at all
        Tree,  # recursive
        Pet,  # oneOf
        Pair,  # prefixItems
        list[Point],  # the root must be an object
        Union[Point, Range],
        int,
    ],
)
def test_strictify_returns_none_for_what_strict_mode_cannot_say(tp: Any) -> None:
    assert strictify(model_json_schema(tp)) is None


def test_strictify_rejects_bare_and_externally_referenced_objects() -> None:
    assert strictify({"type": "object"}) is None
    assert strictify({"type": "object", "properties": {}}) == {
        "type": "object",
        "properties": {},
        "additionalProperties": False,
        "required": [],
    }
    for ref in ("#", "https://example.com/schema.json", "#/$defs/Missing"):
        outer = {"type": "object", "properties": {"x": {"$ref": ref}}}
        assert strictify(outer) is None
    open_schema = {"type": "object", "properties": {}, "additionalProperties": {}}
    assert strictify(open_schema) is None


def test_strictify_accepts_a_plain_union_of_models_in_a_field() -> None:
    class Shape(BaseModel):
        shape: Union[Point, Range]

    strict = strictify(model_json_schema(Shape))
    assert strict is not None
    assert [
        sorted(o["properties"]) for o in strict["properties"]["shape"]["anyOf"]
    ] == [
        ["x", "y"],
        ["hi", "lo"],
    ]
    assert all(
        o["additionalProperties"] is False
        for o in strict["properties"]["shape"]["anyOf"]
    )
