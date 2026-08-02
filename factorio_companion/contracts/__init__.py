"""Stable protocol contracts at the Factorio process boundary."""

from .compiled_execution import encode_compiled_execution, execution_id_for_plan
from .errors import (
    MissionEngineError,
    MissionStrategyRequired,
    TopologyValidationError,
)
from .mission import decode_mission, encode_mission
from .plan_revision import (
    decode_execution,
    encode_execution,
    encode_plan_revision,
)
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
    "MissionEngineError",
    "MissionStrategyRequired",
    "TopologyValidationError",
    "decode_action",
    "decode_execution",
    "decode_mission",
    "encode_action",
    "encode_compiled_execution",
    "encode_execution",
    "encode_mission",
    "encode_plan_revision",
    "execution_id_for_plan",
]
