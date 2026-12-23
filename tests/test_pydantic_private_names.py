"""What Pydantic does not document that neolith relies on, one test for each:
the texts of its JSON reader's messages, and the names neolith reads.

A Pydantic release may reword or rename any of them without notice, and neolith
admits every 2.x from 2.12. When one goes, the test here that fails says which
it was, which module of neolith uses it and what to read again.

``__pydantic_core_schema__``, ``__private_attributes__``, ``__reduce__`` of a
serializer or validator, and all but one of the functions of
``pydantic_core.core_schema`` that neolith calls have no test here: without
one of them a contract of the test host cannot be declared, so the host does
not boot and no test runs. The same happens if Pydantic's classes lose
``__pydantic_complete__`` or ``__pydantic_serializer__``: the tests for these
two report only that the first holds another value, or that pydantic-core no
longer reads one of them.
"""

from __future__ import annotations

import inspect
import logging
from collections.abc import Iterator
from typing import Any, Protocol

import pydantic
import pydantic.plugin._loader
import pydantic_core
import pytest
from pydantic import BaseModel, ConfigDict, PrivateAttr
from pydantic_core import (
    SchemaSerializer,
    SchemaValidator,
    ValidationError,
    core_schema,
)

from neolith import ContractError, _context, _portable, action, contract
from neolith._connector import Connector, InProcess

MAIN = "pydantic/main.py"
CONSTRUCTION = "pydantic/_internal/_model_construction.py"
SERIES = tuple(int(part) for part in pydantic.VERSION.split(".")[:2])


def _gone(name: str, module: str, read: str) -> str:
    """What a test says when Pydantic no longer has ``name`` as neolith uses it."""
    return (
        f"Pydantic {pydantic.VERSION} (pydantic-core {pydantic_core.__version__}) "
        f"no longer has {name} as neolith/{module} relies on it: read {read} "
        f"again, then {module}"
    )


# The JSON reader's messages


class Read(BaseModel):
    number: int = 0
    inner: list[Read] = []


@contract("reader.v1")
class Reader(Protocol):
    @action
    def read(self, request: Read) -> Read: ...


class Replies:
    """A provider that replies with the value it was made with."""

    def __init__(self, reply: Read) -> None:
        self._reply = reply

    def read(self, request: Read) -> Read:
        return self._reply


def _nested() -> Read:
    # Each level is two of JSON's: deeper than the reader goes, and not deeper
    # than the serializer does.
    value = Read()
    for _ in range(150):
        value = Read(inner=[value])
    return value


@pytest.fixture
def _call_scope() -> Iterator[None]:
    with _context.root("tests", requires=("reader.v1",)):
        yield


@pytest.mark.usefixtures("_call_scope")
@pytest.mark.parametrize(
    ("value", "text", "said"),
    [
        pytest.param(
            _nested(),
            "recursion limit",
            "is nested too deeply to be read as JSON text",
            id="recursion-limit",
        ),
        pytest.param(
            Read(number=10**5000),
            "number out of range",
            "holds a number too long to be read as JSON text",
            id="number-out-of-range",
        ),
    ],
)
def test_reader_message(
    value: Read, text: str, said: str, caplog: pytest.LogCaptureFixture
) -> None:
    # As a request, the caller gets a ValueError that names the limit.
    connector: Any = Connector(Reader, InProcess(Reader, Replies(Read())))
    with pytest.raises(ValueError, match="the request") as refused:
        connector.read(value)
    cause = refused.value.__cause__
    assert isinstance(cause, ValidationError)
    (problem,) = cause.errors(include_url=False, include_input=False)
    assert problem["type"] == "json_invalid"
    assert text in problem["msg"], (
        f"pydantic-core {pydantic_core.__version__} no longer says {text!r} for "
        f"this limit of its JSON reader, but {problem['msg']!r}: change the text "
        "_reader_limit in neolith/_crossing.py looks for"
    )
    assert said in str(refused.value)

    # As a reply, the caller gets "internal", and the log names the limit.
    connector = Connector(Reader, InProcess(Reader, Replies(value)))
    with (
        caplog.at_level(logging.ERROR, logger="neolith"),
        pytest.raises(ContractError) as failed,
    ):
        connector.read(Read())
    assert failed.value.kind == "internal"
    assert said in caplog.text


def test_key_error_location() -> None:
    keys = core_schema.dict_schema(core_schema.str_schema(max_length=1))
    with pytest.raises(ValidationError) as raised:
        SchemaValidator(keys).validate_json(b'{"ab": 1}')
    assert raised.value.errors()[0]["loc"] == ("ab", "[key]"), _gone(
        "'[key]' at the end of the location of an error in a map's key",
        "_crossing.py",
        "src/validators/dict.rs of pydantic-core",
    )


# What a record class holds


class Record(BaseModel):
    model_config = ConfigDict(extra="allow")

    n: int = 0
    _p: int = PrivateAttr(1)


class Unbuilt(BaseModel):
    model_config = ConfigDict(defer_build=True)

    n: int = 0


def test_complete() -> None:
    name = "__pydantic_complete__"
    told = _gone(name, "_crossing.py and _portable.py", MAIN)
    assert vars(Record).get(name) is True, told
    assert vars(Unbuilt).get(name) is False, told


def test_validator() -> None:
    name = "__pydantic_validator__"
    assert type(vars(Record).get(name)) is SchemaValidator, _gone(
        name, "_crossing.py", MAIN
    )


@pytest.mark.parametrize("name", ["__pydantic_serializer__", "__pydantic_validator__"])
def test_stored_part_is_reused(name: str) -> None:
    # pydantic-core builds a record into another from what these names hold.
    class Inner(BaseModel):
        n: int = 0

    held = core_schema.list_schema(Inner.__pydantic_core_schema__)
    if name == "__pydantic_serializer__":
        words = core_schema.to_string_ser_schema(when_used="always")
        stored: Any = SchemaSerializer(core_schema.any_schema(serialization=words))
        setattr(Inner, name, stored)
        reused = SchemaSerializer(held).to_python([Inner()]) == ["n=0"]
    else:
        setattr(Inner, name, SchemaValidator(core_schema.any_schema()))
        reused = SchemaValidator(held).validate_python(["any"]) == ["any"]
    assert reused, _gone(
        f"the reuse of a class's {name}",
        "_crossing.py (_check_reused)",
        "src/common/prebuilt.rs of pydantic-core",
    )


@pytest.mark.skipif(SERIES < (2, 14), reason="Pydantic has this name from 2.14")
def test_schema_validator_of_a_plugin(monkeypatch: pytest.MonkeyPatch) -> None:
    class Plugin:
        def new_schema_validator(self, *args: object) -> tuple[None, None, None]:
            return None, None, None

    monkeypatch.setattr(pydantic.plugin._loader, "_plugins", {"probe": Plugin()})

    class Watched(BaseModel):
        n: int = 0

    wrapper = vars(Watched)["__pydantic_validator__"]
    assert type(wrapper) is not SchemaValidator
    name = "__pydantic_schema_validator__"
    assert type(getattr(wrapper, name, None)) is SchemaValidator, _gone(
        name, "_crossing.py", "pydantic/plugin/_schema_validator.py"
    )


def test_fields() -> None:
    name = "__pydantic_fields__"
    assert set(getattr(Record, name, ())) == {"n"}, _gone(name, "_portable.py", MAIN)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("__dict__", {"n": 2}),
        ("__pydantic_extra__", {"more": 3}),
        ("__pydantic_fields_set__", {"n", "more"}),
        ("__pydantic_private__", {"_p": 1}),
    ],
)
def test_instance_slot(name: str, expected: object) -> None:
    value = Record.model_validate({"n": 2, "more": 3})
    read = getattr(vars(BaseModel).get(name), "__get__", None)
    module = "_portable.py" + (" and _crossing.py" if name == "__dict__" else "")
    told = _gone(f"the slot {name} of BaseModel", module, MAIN)
    assert callable(read), told
    assert read(value) == expected, told


def test_rebuild_types_namespace() -> None:
    told = _gone("the _types_namespace argument of model_rebuild", "_portable.py", MAIN)
    taken = inspect.signature(BaseModel.model_rebuild).parameters
    assert "_types_namespace" in taken, told

    class Late(BaseModel):
        n: Here

    class Here(BaseModel): ...

    # Given a namespace, Pydantic does not look in the caller's frame, where
    # it finds the name otherwise.
    built = Late.model_rebuild(force=True, raise_errors=False, _types_namespace={})
    assert built is False, told
    assert Late.model_rebuild(force=True) is True


# Private attributes


def test_private_attribute_default_factory() -> None:
    held: Any = PrivateAttr(default_factory=list)
    assert getattr(held, "default_factory", None) is list, _gone(
        "ModelPrivateAttr.default_factory", "_portable.py", "pydantic/fields.py"
    )


@pytest.mark.skipif(SERIES < (2, 13), reason="Pydantic has this name from 2.13")
def test_private_attribute_takes_validated_data() -> None:
    def takes(data: dict[str, Any]) -> int:
        return len(data)

    name = "default_factory_takes_validated_data"
    made: list[Any] = [PrivateAttr(default_factory=f) for f in (takes, list)]
    assert [getattr(held, name, None) for held in made] == [True, False], _gone(
        f"ModelPrivateAttr.{name}", "_portable.py", "pydantic/fields.py"
    )


def test_post_init_of_private_attributes() -> None:
    told = _gone(
        "one model_post_init for every record with private attributes",
        "_portable.py",
        f"ModelMetaclass.__new__ in {CONSTRUCTION}",
    )
    own = vars(Record).get("model_post_init")
    assert own is not None, told
    assert own is _portable._INIT_PRIVATE_ATTRIBUTES, told
    assert vars(Record)["__pydantic_core_schema__"].get("post_init") == (
        "model_post_init"
    ), told


def test_post_init_wrapper() -> None:
    def own(self: BaseModel, context: object, /) -> None: ...

    class Wrapped(BaseModel):
        _p: int = PrivateAttr(1)
        model_post_init = own

    told = _gone(
        "the wrapper of a model_post_init, which holds it in a closure cell,",
        "_portable.py",
        f"ModelMetaclass.__new__ in {CONSTRUCTION}",
    )
    wrapper: Any = vars(Wrapped).get("model_post_init")
    assert wrapper is not own, told
    assert wrapper.__code__ is _portable._WRAPPER_CODE, told
    assert _portable._WRAPPED_CELL is not None, told
    assert wrapper.__closure__[_portable._WRAPPED_CELL].cell_contents is own, told


def test_before_validator_function() -> None:
    name = "no_info_before_validator_function"
    assert callable(getattr(core_schema, name, None)), _gone(
        f"core_schema.{name}", "_checker.py", "pydantic_core/core_schema.py"
    )
