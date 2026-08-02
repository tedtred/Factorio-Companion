"""Stable protocol contracts at the Factorio process boundary."""

from .protocol_v2 import (
    ACTION_CODECS,
    PROTOCOL_VERSION,
    ActionCodecError,
    decode_action,
    encode_action,
)

__all__ = [
    "ACTION_CODECS",
    "PROTOCOL_VERSION",
    "ActionCodecError",
    "decode_action",
    "encode_action",
]
