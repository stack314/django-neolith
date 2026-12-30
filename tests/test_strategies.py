"""The strategies that draw values from a contract's description.

``admitted_by`` (tests/strategies.py) stands between a description and every
test over generated values, so these tests hold it to three things: each value
it draws fits the description, it draws every shape the description admits, and
it refuses a description it does not read.
"""

import json
import math
import re
from collections.abc import Callable
from datetime import date
from decimal import Decimal
from typing import Annotated, Any, Literal

import pytest
from hypothesis import HealthCheck, given, settings
from pydantic import AwareDatetime, BaseModel, Field

from neolith import Binary, Decimal128, Duration
from neolith._portable import DOUBLE_MAX, SAFE_INTEGER_MAX
from tests.strategies import admitted_by
from tests.test_contract_round_trip import Reference, Tree, _declare, _round_trip
from tests.test_send_side_check import _fits

# Deterministic, as every test is (CONTRIBUTING T3). No health check on
# filtering is suppressed: the strategies build values and discard none.
_HYPOTHESIS = settings(
    derandomize=True,
    database=None,
    max_examples=200,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)


def _drawn(schema: dict[str, Any]) -> list[Any]:
    """200 values of a description, the same ones on each run."""
    values: list[Any] = []

    @_HYPOTHESIS
    @given(admitted_by(schema))
    def collect(value: object) -> None:
        values.append(value)

    collect()
    return values


class Bounded(BaseModel):
    """Every keyword a description writes that ``Reference`` does not use."""

    whole: Annotated[int, Field(ge=-7, lt=20, multiple_of=3)]
    between: Annotated[int, Field(gt=1, le=4)]
    part: Annotated[float, Field(gt=0, le=1.5)]
    below: Annotated[float, Field(ge=-1.5, lt=0)]
    text: Annotated[str, Field(min_length=1, max_length=2)]
    few: Annotated[list[bool], Field(min_length=1, max_length=2)]
    named: Annotated[
        dict[Annotated[str, Field(min_length=1, max_length=2)], int],
        Field(min_length=1, max_length=2),
    ]
    sized: dict[Literal["s", "m"], Duration | None] = {}


@pytest.mark.parametrize("record", [Reference, Bounded, Tree])
def test_each_drawn_value_fits_the_description_and_is_read(
    record: type[BaseModel],
) -> None:
    schema = _declare(record)
    for value in _drawn(schema):
        assert _fits(schema, value)
        _round_trip(record, schema, value)


def _field(annotation: object) -> dict[str, Any]:
    made: dict[str, Any] = {"__annotations__": {"x": annotation}}
    schema = _declare(type("Holder", (BaseModel,), {"__module__": __name__, **made}))
    described: dict[str, Any] = schema["$defs"]["Holder"]["properties"]["x"]
    return described


def _digits(text: str) -> int:
    return sum(map(str.isdigit, text))


# Each form with what must turn up among its values: both sides of a choice,
# and each end of a range that a wrong bound would move.
_REACHED: dict[str, tuple[object, list[Callable[[Any], bool]]]] = {
    "boolean": (bool, [lambda v: v is True, lambda v: v is False]),
    "integer": (
        int,
        [
            lambda v: v == SAFE_INTEGER_MAX,
            lambda v: v == -SAFE_INTEGER_MAX,
            lambda v: v == 0,
        ],
    ),
    "integer, inclusive": (
        Annotated[int, Field(ge=-2, le=2)],
        [lambda v: v == -2, lambda v: v == 2],
    ),
    "integer, exclusive": (
        Annotated[int, Field(gt=-2, lt=2)],
        [lambda v: v == -1, lambda v: v == 1],
    ),
    "integer, bounds side by side": (
        Annotated[int, Field(gt=-2, ge=-5, lt=2, le=5)],
        [lambda v: v == -1, lambda v: v == 1],
    ),
    "integer, inclusive bounds the tighter": (
        Annotated[int, Field(gt=-5, ge=-2, lt=5, le=2)],
        [lambda v: v == -2, lambda v: v == 2],
    ),
    "integer, multiples": (
        Annotated[int, Field(ge=-7, le=7, multiple_of=3)],
        [lambda v: v == -6, lambda v: v == 6],
    ),
    "integer, multiples of a whole float": (
        Annotated[int, Field(ge=-7, le=7, multiple_of=2.0)],
        [lambda v: v == -6, lambda v: v == 6],
    ),
    "number": (float, [lambda v: v > 2**53, lambda v: v < -(2**53), lambda v: v == 0]),
    "number, inclusive": (
        Annotated[float, Field(ge=-1.5, le=1.5)],
        [lambda v: v == -1.5, lambda v: v == 1.5, lambda v: v != int(v)],
    ),
    "number, exclusive": (
        Annotated[float, Field(gt=-1.5, lt=1.5)],
        [
            lambda v: v == math.nextafter(-1.5, 0),
            lambda v: v == math.nextafter(1.5, 0),
        ],
    ),
    "number, inclusive bounds the tighter": (
        Annotated[float, Field(gt=-2, ge=-1.5, lt=2, le=1.5)],
        [lambda v: v == -1.5, lambda v: v == 1.5],
    ),
    "date": (
        date,
        [
            lambda v: v < "1000",
            lambda v: v >= "2000",
            lambda v: v[5:7] == "01",
            lambda v: v[5:7] > "01",
        ],
    ),
    "text": (str, [lambda v: v == "", lambda v: len(v) > 3, lambda v: not v.isascii()]),
    "text with lengths": (
        Annotated[str, Field(min_length=1, max_length=3)],
        [lambda v: len(v) == 1, lambda v: len(v) == 3],
    ),
    "literal": (Literal["s", "m"], [lambda v: v == "s", lambda v: v == "m"]),
    "optional": (bool | None, [lambda v: v is None, lambda v: v is not None]),
    "list": (list[bool], [lambda v: v == [], lambda v: len(v) > 2]),
    "list with lengths": (
        Annotated[list[bool], Field(min_length=1, max_length=3)],
        [lambda v: len(v) == 1, lambda v: len(v) == 3],
    ),
    "map": (dict[str, bool], [lambda v: v == {}, lambda v: len(v) > 2]),
    "map with lengths": (
        Annotated[dict[str, bool], Field(min_length=1, max_length=3)],
        [lambda v: len(v) == 1, lambda v: len(v) == 3],
    ),
    "map of names with lengths": (
        dict[Annotated[str, Field(min_length=1, max_length=2)], bool],
        [lambda v: any(len(k) == 1 for k in v), lambda v: any(len(k) == 2 for k in v)],
    ),
    "map of literals": (
        dict[Literal["s", "m"], bool],
        [lambda v: v == {}, lambda v: set(v) == {"s", "m"}],
    ),
    "map of literals with lengths": (
        Annotated[dict[Literal["s", "m", "l"], bool], Field(max_length=2)],
        [lambda v: v == {}, lambda v: len(v) == 2],
    ),
    "decimal": (
        Decimal128,
        [
            lambda v: _digits(v) == 34,
            lambda v: _digits(v) == 1,
            lambda v: v.startswith("-"),
            lambda v: "." in v and v.endswith("0"),
            lambda v: Decimal(v) == 0,
            lambda v: "." not in v and _digits(v) > 1,
        ],
    ),
    "duration": (
        Duration,
        [
            lambda v: v == "0s",
            lambda v: v.startswith("-"),
            lambda v: "." not in v and v != "0s",
            lambda v: len(v.partition(".")[2]) == 4,
            lambda v: len(v.partition(".")[2]) == 7,
        ],
    ),
    "bytes": (
        Binary,
        [
            lambda v: v == "",
            lambda v: v.endswith("=="),
            lambda v: v.endswith("=") and not v.endswith("=="),
            lambda v: v != "" and not v.endswith("="),
            lambda v: "-" in v or "_" in v,
        ],
    ),
    "timestamp": (
        AwareDatetime,
        [
            lambda v: v.endswith("Z"),
            lambda v: v[-6] == "+",
            lambda v: v[-6] == "-",
            lambda v: "." in v,
            lambda v: "." not in v,
            # A fraction of each length, one digit to six.
            *(
                lambda v, n=n: re.search(rf"\.[0-9]{{{n}}}(?![0-9])", v) is not None
                for n in range(1, 7)
            ),
        ],
    ),
}


@pytest.mark.parametrize("form", list(_REACHED))
def test_each_shape_of_a_form_is_drawn(form: str) -> None:
    annotation, shapes = _REACHED[form]
    schema = _field(annotation)
    values = _drawn(schema)
    assert all(_fits(schema, value) for value in values)
    for index, shape in enumerate(shapes):
        assert any(map(shape, values)), f"shape {index} of {form} is never drawn"


def test_a_record_is_drawn_with_and_without_its_optional_and_unknown_fields() -> None:
    schema = _declare(Reference)
    described = schema["$defs"]["Reference"]
    values = _drawn(schema)
    for name in described["properties"]:
        assert any(name in value for value in values)
        assert all(name in value for value in values) == (name in described["required"])
    assert any(set(value) - set(described["properties"]) for value in values)


def test_a_record_that_refers_to_itself_is_drawn_at_more_than_one_depth() -> None:
    def depth(tree: dict[str, Any]) -> int:
        return 1 + max(map(depth, tree.get("children", [])), default=0)

    depths = {depth(value) for value in _drawn(_declare(Tree))}
    assert {1, 2, 3} <= depths


_BOOLEAN = {"type": "boolean"}
_WHOLE = {
    "type": "integer",
    "minimum": -SAFE_INTEGER_MAX,
    "maximum": SAFE_INTEGER_MAX,
}
_PART = {"type": "number", "minimum": -DOUBLE_MAX, "maximum": DOUBLE_MAX}


@pytest.mark.parametrize(
    "described",
    [
        {},
        {"type": "null"},
        {"type": ["string", "null"]},
        {"const": 1},
        {"oneOf": [_BOOLEAN]},
        {**_BOOLEAN, "title": "Flag"},
        {"type": "integer"},
        {"type": "number"},
        {**_WHOLE, "format": "int64"},
        {**_WHOLE, "multipleOf": 0.5},
        {**_PART, "multipleOf": 2},
        {"type": "string", "format": "uri"},
        {"type": "string", "pattern": "^a$"},
        {"type": "string", "enum": ["a"], "minLength": 1},
        {**_field(Duration), "minLength": 1},
        {**_field(Duration), "pattern": _field(Duration)["pattern"] + "?"},
        {k: v for k, v in _field(Decimal128).items() if k != "allOf"},
        {**_field(Binary), "contentEncoding": "base64"},
        {k: v for k, v in _field(AwareDatetime).items() if k != "format"},
        {"type": "array"},
        {"type": "array", "items": _BOOLEAN, "uniqueItems": True},
        {"type": "object"},
        {"type": "object", "additionalProperties": _BOOLEAN, "patternProperties": {}},
        {
            "type": "object",
            "additionalProperties": _BOOLEAN,
            "propertyNames": {"type": "integer"},
        },
        {"type": "object", "properties": {}, "additionalProperties": _BOOLEAN},
        {"type": "object", "properties": {"a": _BOOLEAN}, "required": ["b"]},
        {"anyOf": [_BOOLEAN]},
        {"anyOf": [{"type": "null"}, _BOOLEAN]},
        {"anyOf": [_BOOLEAN, {"type": "null"}], "type": "boolean"},
        {"$ref": "#/$defs/R", "type": "object"},
        {"$ref": "other.json"},
    ],
    ids=json.dumps,
)
def test_a_description_with_an_unknown_part_is_refused(
    described: dict[str, Any],
) -> None:
    # Alone, and as a field of a record: nothing on the way hides it.
    with pytest.raises(ValueError, match="draws no values for the description"):
        admitted_by(described)
    holder = {"type": "object", "properties": {"x": described}}
    with pytest.raises(ValueError, match="draws no values for the description"):
        admitted_by({"$defs": {"R": holder}, "$ref": "#/$defs/R"})


@pytest.mark.parametrize(
    "described",
    [
        {
            "type": "object",
            "additionalProperties": _BOOLEAN,
            "propertyNames": {"enum": ["a"]},
            "minProperties": 2,
        },
        {
            "$ref": "#/$defs/R",
            "$defs": {
                "R": {
                    "type": "object",
                    "properties": {"x": {"$ref": "#/$defs/R"}},
                    "required": ["x"],
                }
            },
        },
    ],
    ids=["more entries than names", "a record that never ends"],
)
def test_a_description_that_no_value_fits_is_refused(
    described: dict[str, Any],
) -> None:
    with pytest.raises(ValueError, match=r"no map fits|no value of .* ends"):
        admitted_by(described)
