"""Deeply immutable JSON values used inside the domain model."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from enum import Enum
from types import MappingProxyType
from typing import TypeAlias, cast

JsonScalar: TypeAlias = None | bool | int | float | str
JsonValue: TypeAlias = "JsonScalar | tuple[JsonValue, ...] | FrozenJsonObject"


class _FrozenLookup:
    """Constant-time lookup storage with no mutation surface."""

    __slots__ = ("_values",)

    def __init__(self, items: tuple[tuple[str, JsonValue], ...]) -> None:
        self._values = MappingProxyType(dict(items))

    def __getitem__(self, key: str) -> JsonValue:
        return self._values[key]


@dataclass(frozen=True, slots=True, eq=False)
class FrozenJsonObject(Mapping[str, JsonValue]):
    """An ordered, hashable JSON object with recursively frozen values."""

    items_tuple: tuple[tuple[str, JsonValue], ...] = ()
    _lookup: _FrozenLookup = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        names = tuple(name for name, _ in self.items_tuple)
        if len(names) != len(set(names)):
            raise ValueError("JSON object keys must be unique")
        if names != tuple(sorted(names)):
            object.__setattr__(self, "items_tuple", tuple(sorted(self.items_tuple)))
        object.__setattr__(self, "_lookup", _FrozenLookup(self.items_tuple))

    def __getitem__(self, key: str) -> JsonValue:
        if not isinstance(key, str):
            raise KeyError(key)
        return self._lookup[key]

    def __iter__(self) -> Iterator[str]:
        return (name for name, _ in self.items_tuple)

    def __len__(self) -> int:
        return len(self.items_tuple)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Mapping) and dict(self.items()) == dict(other.items())

    def __hash__(self) -> int:
        return hash(self.items_tuple)

    def to_dict(self) -> dict[str, object]:
        return {name: thaw_json(value) for name, value in self.items_tuple}


def freeze_json(value: object) -> JsonValue:
    if isinstance(value, FrozenJsonObject):
        return value
    if isinstance(value, Enum):
        return freeze_json(value.value)
    if isinstance(value, Mapping):
        return FrozenJsonObject(
            tuple(
                sorted(
                    (str(name), freeze_json(item))
                    for name, item in value.items()
                )
            )
        )
    if isinstance(value, list | tuple):
        return tuple(freeze_json(item) for item in value)
    if value is None or isinstance(value, bool | int | float | str):
        return value
    raise TypeError(f"unsupported JSON value: {type(value).__name__}")


def freeze_json_object(value: Mapping[str, object] | None) -> FrozenJsonObject:
    frozen = freeze_json(value or {})
    if not isinstance(frozen, FrozenJsonObject):
        raise TypeError("JSON object must be a mapping")
    return frozen


def thaw_json(value: JsonValue) -> object:
    if isinstance(value, FrozenJsonObject):
        return value.to_dict()
    if isinstance(value, tuple):
        return [thaw_json(item) for item in value]
    return value


def json_object(value: object) -> FrozenJsonObject:
    if not isinstance(value, Mapping):
        raise TypeError("JSON object must be a mapping")
    return freeze_json_object(cast(Mapping[str, object], value))
