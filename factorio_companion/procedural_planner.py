from __future__ import annotations

from factorio_companion.geometry.fluid_routing import (
    FluidRouteRequest,
    compile_fluid_pipe_routes,
    fluid_connection_points,
    fluid_connection_positions,
)
from factorio_companion.geometry.routing import (
    BeltRouteStep,
    UndergroundRoute,
    belt_direction_offset,
    bounded_path,
    bounded_path_to_any,
    bounded_path_via,
    bounded_path_with_underground,
    bounded_path_with_underground_to_any,
    bounded_wire_path,
    direction_between,
    emit_belt_route_steps,
    maximum_route_tiles,
    position_distance,
    position_tile,
    site_belt_exit_tiles,
    site_blocker_tiles,
    straight_pole_chain,
    underground_tunnel_occupancy,
)
from factorio_companion.models import Direction, Position
from factorio_companion.planning.catalog import (
    EntitySpec,
    FluidBoxSpec,
    FluidConnectionSpec,
    ItemSpec,
    MachineSpec,
    PrototypeCatalog,
    RecipeIngredient,
    RecipeProduct,
    RecipeSpec,
    ResourceSpec,
)
from factorio_companion.planning.kernel import ProceduralPlanner
from factorio_companion.planning.packages import (
    make_work_packages,
    validate_action_dependencies,
)
from factorio_companion.planning.types import (
    LayoutTopologyError,
    MissingInputError,
    ProductionNode,
)
from factorio_companion.planning.validation import (
    material_flow_verification_timing,
    measured_rate_per_minute,
    validate_dedicated_belt_connections,
    validate_material_flows,
)

_belt_direction_offset = belt_direction_offset
_bounded_path = bounded_path
_bounded_path_to_any = bounded_path_to_any
_bounded_path_via = bounded_path_via
_bounded_path_with_underground = bounded_path_with_underground
_bounded_path_with_underground_to_any = bounded_path_with_underground_to_any
_bounded_wire_path = bounded_wire_path
_direction_between = direction_between
_distance = position_distance
_make_work_packages = make_work_packages
_material_flow_verification_timing = material_flow_verification_timing
_maximum_route_tiles = maximum_route_tiles
_site_belt_exit_tiles = site_belt_exit_tiles
_site_blocker_tiles = site_blocker_tiles
_straight_pole_chain = straight_pole_chain
_tile = position_tile
_underground_tunnel_occupancy = underground_tunnel_occupancy
_validate_action_dependencies = validate_action_dependencies
_validate_dedicated_belt_connections = validate_dedicated_belt_connections
_validate_material_flows = validate_material_flows

__all__ = [
    "BeltRouteStep",
    "Direction",
    "EntitySpec",
    "FluidBoxSpec",
    "FluidConnectionSpec",
    "FluidRouteRequest",
    "ItemSpec",
    "LayoutTopologyError",
    "MachineSpec",
    "MissingInputError",
    "Position",
    "ProceduralPlanner",
    "ProductionNode",
    "PrototypeCatalog",
    "RecipeIngredient",
    "RecipeProduct",
    "RecipeSpec",
    "ResourceSpec",
    "UndergroundRoute",
    "_belt_direction_offset",
    "_bounded_path",
    "_bounded_path_to_any",
    "_bounded_path_via",
    "_bounded_path_with_underground",
    "_bounded_path_with_underground_to_any",
    "_bounded_wire_path",
    "_direction_between",
    "_distance",
    "_make_work_packages",
    "_material_flow_verification_timing",
    "_maximum_route_tiles",
    "_site_belt_exit_tiles",
    "_site_blocker_tiles",
    "_straight_pole_chain",
    "_tile",
    "_underground_tunnel_occupancy",
    "_validate_action_dependencies",
    "_validate_dedicated_belt_connections",
    "_validate_material_flows",
    "compile_fluid_pipe_routes",
    "emit_belt_route_steps",
    "fluid_connection_points",
    "fluid_connection_positions",
    "measured_rate_per_minute",
]
