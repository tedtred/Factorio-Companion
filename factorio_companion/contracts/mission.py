"""Protocol-v2 codecs for the canonical mission aggregate."""

from __future__ import annotations

from collections.abc import Mapping

from factorio_companion.domain.mission import Mission


def encode_mission(mission: Mission) -> dict[str, object]:
    return mission.to_dict()


def decode_mission(value: Mapping[str, object]) -> Mission:
    return Mission.from_dict(dict(value))


__all__ = ["decode_mission", "encode_mission"]
