"""Small immutable collection values shared by domain contexts."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import Generic, TypeVar

K = TypeVar("K")
V = TypeVar("V")


@dataclass(frozen=True, slots=True, eq=False)
class FrozenMap(Mapping[K, V], Generic[K, V]):
    items_tuple: tuple[tuple[K, V], ...] = ()

    def __init__(
        self,
        values: Mapping[K, V] | Iterable[tuple[K, V]] = (),
    ) -> None:
        items = tuple(values.items()) if isinstance(values, Mapping) else tuple(values)
        keys = tuple(key for key, _ in items)
        if len(keys) != len(set(keys)):
            raise ValueError("immutable mapping keys must be unique")
        object.__setattr__(self, "items_tuple", items)

    def __getitem__(self, key: K) -> V:
        for candidate, value in self.items_tuple:
            if candidate == key:
                return value
        raise KeyError(key)

    def __iter__(self) -> Iterator[K]:
        return (key for key, _ in self.items_tuple)

    def __len__(self) -> int:
        return len(self.items_tuple)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Mapping) and dict(self.items()) == dict(other.items())

    def __hash__(self) -> int:
        return hash(self.items_tuple)
