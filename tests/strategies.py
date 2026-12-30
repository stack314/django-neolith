"""Hypothesis strategies shared by the generated-value tests."""

import base64
import math
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta, timezone
from typing import Any

from hypothesis import strategies as st

# A timestamp's instant falls in years 0001 to 9999 in UTC, and its text in
# those years too (CON-40, spec 01). The instant is drawn a day inside both
# ends, so every offset up to 23:59 keeps the UTC value and the local text in
# range. The bounds sit on the strategy; nothing is filtered.
_INSTANTS = st.datetimes(
    min_value=datetime(1, 1, 2),
    max_value=datetime(9999, 12, 30),
    timezones=st.just(UTC),
)
_OFFSETS = st.integers(-(24 * 60 - 1), 24 * 60 - 1)


@st.composite
def _timestamps(draw: st.DrawFn) -> str:
    instant = draw(_INSTANTS)
    minutes = draw(_OFFSETS)
    local = instant.astimezone(timezone(timedelta(minutes=minutes)))
    text = local.replace(microsecond=0).isoformat()
    # isoformat() writes six digits of a fraction or none; the pattern admits
    # any count between.
    digits = draw(st.integers(0, 6))
    if digits:
        fraction = draw(st.integers(0, 10**digits - 1))
        text = f"{text[:19]}.{fraction:0{digits}}{text[19:]}"
    if text.endswith("+00:00"):
        # The pattern admits all three spellings of a zero offset.
        text = text[:-6] + draw(st.sampled_from(("Z", "+00:00", "-00:00")))
    return text


TIMESTAMPS = _timestamps()


@st.composite
def _decimals(draw: st.DrawFn) -> str:
    """A decimal's text: 1 to 34 digits, every count as likely as another."""
    count = draw(st.integers(1, 34))
    digits = draw(st.text("0123456789", min_size=count, max_size=count))
    whole = draw(st.integers(1, count))
    text = digits[:whole].lstrip("0") or "0"
    if whole < count:
        text += f".{digits[whole:]}"
    # Zero is written without a sign.
    negative = digits.strip("0") != "" and draw(st.booleans())
    return f"-{text}" if negative else text


# The patterns of spec 01, written out here and not taken from neolith: a
# pattern that changes in the package is then one this module does not know,
# and fails every test that draws from it.
_DATE = (
    r"(000[1-9]|00[1-9][0-9]|0[1-9][0-9]{2}|[1-9][0-9]{3})"
    r"-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])"
)
_DURATION = (
    r"^(0|-?(0|[1-9][0-9]{0,10})\.([0-9]{3})?(00[1-9]|0[1-9][0-9]|[1-9][0-9]{2})"
    r"|-?[1-9][0-9]{0,10})s$"
)
# Each string form a pattern states: its whole description, and its values.
_FORMS: list[tuple[dict[str, Any], st.SearchStrategy[str]]] = [
    (
        {"type": "string", "format": "date", "pattern": f"^{_DATE}$"},
        # The pattern admits days that do not exist, which a receiver refuses
        # (CON-40).
        st.dates().map(date.isoformat),
    ),
    (
        {
            "type": "string",
            "format": "date-time",
            "pattern": f"^{_DATE}"
            r"T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9](\.[0-9]{1,6})?"
            r"(Z|[+\-]([01][0-9]|2[0-3]):[0-5][0-9])$",
        },
        TIMESTAMPS,
    ),
    (
        {"type": "string", "pattern": _DURATION},
        # A full match: Python's "$" alone also matches before a final newline,
        # which spec 01 refuses.
        st.from_regex(_DURATION, fullmatch=True),
    ),
    (
        {
            "type": "string",
            "pattern": r"^(0(\.[0-9]+)?|-?[1-9][0-9]*(\.[0-9]+)?|-?0\.0*[1-9][0-9]*)$",
            "allOf": [{"pattern": r"^-?[0-9](\.?[0-9]){0,33}$"}],
        },
        _decimals(),
    ),
    (
        {
            "type": "string",
            "contentEncoding": "base64url",
            "pattern": r"^([A-Za-z0-9_\-]{4})*"
            r"([A-Za-z0-9_\-][AQgw]==|[A-Za-z0-9_\-]{2}[AEIMQUYcgkosw048]=)?$",
        },
        st.binary().map(lambda data: base64.urlsafe_b64encode(data).decode("ascii")),
    ),
]

# What a field that the description does not name can hold: any JSON value.
_ANY_JSON: st.SearchStrategy[Any] = st.recursive(
    st.none()
    | st.booleans()
    | st.integers()
    | st.floats(allow_nan=False, allow_infinity=False)
    | st.text(),
    lambda inner: st.lists(inner) | st.dictionaries(st.text(), inner),
    max_leaves=5,
)
_UNKNOWN_FIELDS = st.dictionaries(st.text(), _ANY_JSON, max_size=3)

# How many times a record that refers to itself is entered before only the
# parts it must have are drawn.
_LEVELS = 3


class _Descriptions:
    """Strategies for the parts of one description, and what it refers to.

    ``entered`` holds the references followed on the way to a part. A record
    entered ``_LEVELS`` times on the way is drawn as small as it can be:
    without its optional fields, with the shortest lists and maps, and with
    null for each optional value. So a value of a record that refers to itself
    ends.
    """

    def __init__(self, root: Mapping[str, Any]) -> None:
        self.root = root

    def values(
        self, schema: Mapping[str, Any], entered: tuple[str, ...] = ()
    ) -> st.SearchStrategy[Any]:
        # A default is what a reader takes for a field left out. It constrains
        # nothing.
        schema = {key: part for key, part in schema.items() if key != "default"}
        if "$ref" in schema:
            _only(schema, "$ref")
            return self.referred(schema["$ref"], entered)
        if "anyOf" in schema:
            _only(schema, "anyOf")
            parts = schema["anyOf"]
            if len(parts) != 2 or parts[1] != {"type": "null"}:
                raise _unknown(schema)
            if _least(entered):
                return st.none()
            return st.none() | self.values(parts[0], entered)
        match schema.get("type"):
            case "boolean":
                _only(schema, "type")
                return st.booleans()
            case "integer":
                return _integers(schema)
            case "number":
                return _numbers(schema)
            case "string":
                return _strings(schema)
            case "array" if "items" in schema:
                _only(schema, "type", "items", "minItems", "maxItems")
                least, most = _sizes(schema, "minItems", "maxItems", entered)
                if most == 0:
                    return st.builds(list)
                items = self.values(schema["items"], entered)
                return st.lists(items, min_size=least, max_size=most)
            case "object" if "properties" in schema:
                return self.record(schema, entered)
            case "object" if "additionalProperties" in schema:
                return self.map(schema, entered)
        raise _unknown(schema)

    def referred(self, ref: str, entered: tuple[str, ...]) -> st.SearchStrategy[Any]:
        if entered.count(ref) > _LEVELS:
            raise ValueError(f"no value of {ref} ends")
        start, *steps = ref.split("/")
        if start != "#":
            raise _unknown({"$ref": ref})
        target: Any = self.root
        for step in steps:
            target = target[step]
        return self.values(target, (*entered, ref))

    def record(
        self, schema: Mapping[str, Any], entered: tuple[str, ...]
    ) -> st.SearchStrategy[dict[str, Any]]:
        _only(schema, "type", "properties", "required")
        properties = schema["properties"]
        required = schema.get("required", [])
        if not set(required) <= set(properties):
            raise _unknown(schema)
        fields = {name: self.values(properties[name], entered) for name in required}
        if _least(entered):
            return st.fixed_dictionaries(fields)
        optional = {
            name: self.values(part, entered)
            for name, part in properties.items()
            if name not in fields
        }
        # A record admits fields it does not name, so that adding one stays
        # compatible.
        return st.builds(
            lambda unknown, named: (
                {name: part for name, part in unknown.items() if name not in properties}
                | named
            ),
            _UNKNOWN_FIELDS,
            st.fixed_dictionaries(fields, optional=optional),
        )

    def map(
        self, schema: Mapping[str, Any], entered: tuple[str, ...]
    ) -> st.SearchStrategy[dict[str, Any]]:
        _only(
            schema,
            "type",
            "additionalProperties",
            "propertyNames",
            "minProperties",
            "maxProperties",
        )
        least, most = _sizes(schema, "minProperties", "maxProperties", entered)
        names = schema.get("propertyNames", {})
        _only(names, "enum", "minLength", "maxLength")
        if "enum" in names:
            if least > len(names["enum"]):
                raise ValueError(f"no map fits {dict(schema)!r}")
            most = len(names["enum"]) if most is None else min(most, len(names["enum"]))
        if most == 0:
            return st.builds(dict)
        return st.dictionaries(
            # propertyNames leaves out the type, which every name has.
            _strings({"type": "string", **names}),
            self.values(schema["additionalProperties"], entered),
            min_size=least,
            max_size=most,
        )


def _least(entered: tuple[str, ...]) -> bool:
    return any(entered.count(ref) >= _LEVELS for ref in entered)


def _sizes(
    schema: Mapping[str, Any], least: str, most: str, entered: tuple[str, ...]
) -> tuple[int, int | None]:
    size = schema.get(least, 0)
    return size, size if _least(entered) else schema.get(most)


def _strings(schema: Mapping[str, Any]) -> st.SearchStrategy[str]:
    if "enum" in schema:
        _only(schema, "type", "enum")
        return st.sampled_from(schema["enum"])
    if set(schema) <= {"type", "minLength", "maxLength"}:
        return st.text(
            min_size=schema.get("minLength", 0), max_size=schema.get("maxLength")
        )
    for form, values in _FORMS:
        if schema == form:
            return values
    raise _unknown(schema)


def _integers(schema: Mapping[str, Any]) -> st.SearchStrategy[int]:
    _only(
        schema,
        "type",
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "multipleOf",
    )
    # The form's own range is always stated (CON-34).
    if not {"minimum", "maximum"} <= set(schema):
        raise _unknown(schema)
    least, most = math.ceil(schema["minimum"]), math.floor(schema["maximum"])
    if "exclusiveMinimum" in schema:
        least = max(least, math.floor(schema["exclusiveMinimum"]) + 1)
    if "exclusiveMaximum" in schema:
        most = min(most, math.ceil(schema["exclusiveMaximum"]) - 1)
    step = schema.get("multipleOf", 1)
    # A whole step declared as a float is written as one: 2.0.
    if type(step) not in (int, float) or step < 1 or step % 1:
        raise _unknown(schema)
    step = int(step)
    return st.integers(-(-least // step), most // step).map(lambda n: n * step)


def _numbers(schema: Mapping[str, Any]) -> st.SearchStrategy[float]:
    _only(schema, "type", "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum")
    # The form's own range is always stated (CON-34).
    if not {"minimum", "maximum"} <= set(schema):
        raise _unknown(schema)
    least, most = float(schema["minimum"]), float(schema["maximum"])
    if "exclusiveMinimum" in schema:
        least = max(least, math.nextafter(schema["exclusiveMinimum"], math.inf))
    if "exclusiveMaximum" in schema:
        most = min(most, math.nextafter(schema["exclusiveMaximum"], -math.inf))
    # Among doubles the ends hardly ever turn up by chance, and they are where
    # an inclusive bound and an exclusive one differ.
    return st.floats(least, most) | st.sampled_from((least, most))


def _only(schema: Mapping[str, Any], *keywords: str) -> None:
    if not set(schema) <= set(keywords):
        raise _unknown(schema)


def _unknown(schema: Mapping[str, Any]) -> ValueError:
    return ValueError(
        f"tests/strategies.py draws no values for the description {dict(schema)!r}; "
        "teach it the new shape"
    )


def admitted_by(schema: dict[str, Any]) -> st.SearchStrategy[Any]:
    """Values that a description neolith writes admits, and spec 01 with it.

    The strategies read the subset of JSON Schema that a description uses
    (CON-16) and raise ``ValueError`` on anything else, so a construct the
    package starts to write fails here until it is drawn too. A value also
    keeps the rules a description cannot state (CON-40), such as a day that
    exists. Every value is built to fit; none is drawn and then discarded.
    """
    parts = _Descriptions(schema)
    # What the references lead to sits beside the description itself.
    return parts.values(
        {k: part for k, part in schema.items() if k not in ("$defs", "components")}
    )
