from __future__ import annotations

import hashlib
import json
import math
from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from factorio_companion.domain.factory import (
    GeometryTemplateInstance,
    GeometryTemplateSpec,
    LayoutContract,
    LayoutScore,
)
from factorio_companion.domain.gameplay import (
    FluidEndpoint,
    GoalSpec,
    InputEndpoint,
    RiskAssessment,
)
from factorio_companion.domain.planning import (
    FluidAllocation,
    InputAllocation,
    MaterialFlow,
    PlanAction,
    PlanRevision,
    ProductionBlock,
    VerificationSpec,
)

from .blueprint_ir import (
    BlueprintEntity,
    BlueprintIR,
    BlueprintIRError,
    BlueprintPort,
    BlueprintTemplate,
    BlueprintTile,
    NativeBlueprintCodec,
    SparseSpatialIndex,
)
from .models import Position
from .planning.catalog import PrototypeCatalog
from .planning.packages import make_work_packages as _make_work_packages

TEMPLATE_MANIFEST_SCHEMA = 1
BLUEPRINT_MODULAR_PLANNER_VERSION = "blueprint-modular-v1"
POWER_CONSTRUCTION_ACCESS_RADIUS = 12.0
DEFAULT_TEMPLATE_MANIFEST = (
    Path(__file__).resolve().parent
    / "data"
    / "blueprints"
    / "manifest.json"
)


class GeometryTemplateError(ValueError):
    pass


class GeometryTemplateRegistry:
    def __init__(
        self,
        specs: Iterable[GeometryTemplateSpec],
        *,
        manifest_schema: int = TEMPLATE_MANIFEST_SCHEMA,
        manifest_hash: str = "",
    ):
        if int(manifest_schema) != TEMPLATE_MANIFEST_SCHEMA:
            raise GeometryTemplateError(
                f"unsupported geometry-template manifest schema "
                f"{manifest_schema}"
            )
        ordered = tuple(sorted(specs, key=lambda value: value.id))
        if not ordered:
            raise GeometryTemplateError(
                "at least one geometry template is required"
            )
        self.specs = {spec.id: spec for spec in ordered}
        if len(self.specs) != len(ordered):
            raise GeometryTemplateError(
                "geometry-template IDs must be unique"
            )
        self.manifest_schema = int(manifest_schema)
        computed = self.computed_manifest_hash
        if manifest_hash and manifest_hash != computed:
            raise GeometryTemplateError(
                "geometry-template manifest hash does not match its content"
            )
        self.manifest_hash = manifest_hash or computed
        self._validate()

    @classmethod
    def from_dict(
        cls,
        data: dict[str, Any],
    ) -> GeometryTemplateRegistry:
        return cls(
            (
                GeometryTemplateSpec.from_dict(value)
                for value in data.get("templates", [])
            ),
            manifest_schema=int(
                data.get(
                    "manifest_schema",
                    TEMPLATE_MANIFEST_SCHEMA,
                )
            ),
            manifest_hash=str(data.get("manifest_hash", "")),
        )

    @classmethod
    def load_default(cls) -> GeometryTemplateRegistry:
        return cls.from_dict(
            json.loads(
                DEFAULT_TEMPLATE_MANIFEST.read_text(
                    encoding="utf-8"
                )
            )
        )

    @property
    def computed_manifest_hash(self) -> str:
        encoded = json.dumps(
            {
                "manifest_schema": self.manifest_schema,
                "templates": [
                    spec.to_dict()
                    for spec in sorted(
                        self.specs.values(),
                        key=lambda value: value.id,
                    )
                ],
            },
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def to_dict(self) -> dict[str, Any]:
        return {
            "manifest_schema": self.manifest_schema,
            "manifest_hash": self.manifest_hash,
            "templates": [
                spec.to_dict()
                for spec in sorted(
                    self.specs.values(),
                    key=lambda value: value.id,
                )
            ],
        }

    def get(self, template_id: str) -> GeometryTemplateSpec:
        try:
            return self.specs[template_id]
        except KeyError as exc:
            raise GeometryTemplateError(
                f"unknown geometry template {template_id}"
            ) from exc

    def select(
        self,
        capability: str,
        variant: str = "",
    ) -> GeometryTemplateSpec:
        candidates = [
            spec
            for spec in self.specs.values()
            if spec.capability == capability
            and (not variant or spec.variant == variant)
        ]
        if not candidates:
            suffix = f"/{variant}" if variant else ""
            raise GeometryTemplateError(
                f"no geometry template supports {capability}{suffix}"
            )
        return min(candidates, key=lambda value: (value.version, value.id))

    def instantiate(
        self,
        template_id: str,
        instance_id: str,
        position: Position,
        catalog: PrototypeCatalog,
        *,
        rotation: int = 0,
        block_id: str = "",
        recipe: str = "",
        machine_name: str = "",
        substitutions: dict[str, str] | None = None,
        port_bindings: dict[str, str] | None = None,
        capability_fingerprint: str = "",
    ) -> tuple[GeometryTemplateInstance, BlueprintIR]:
        spec = self.get(template_id)
        turns = int(rotation) % 4
        if turns not in spec.rotations:
            raise GeometryTemplateError(
                f"template {template_id} does not permit rotation {turns}"
            )
        decoded = NativeBlueprintCodec().decode(spec.blueprint_string)
        blueprint = dict(decoded.get("blueprint") or {})
        replacements = dict(substitutions or {})
        bindings = dict(port_bindings or {})
        if recipe:
            recipe_spec = catalog.recipes.get(recipe)
            if recipe_spec is None or not recipe_spec.enabled:
                raise GeometryTemplateError(
                    f"template {template_id} cannot use unavailable "
                    f"recipe {recipe}"
                )
        entities: list[BlueprintEntity] = []
        for raw in sorted(
            blueprint.get("entities", []),
            key=lambda value: int(value.get("entity_number", 0)),
        ):
            number = int(raw.get("entity_number", 0))
            role = spec.entity_roles.get(str(number), "")
            name = str(raw.get("name", ""))
            replacement = replacements.get(role)
            if role == "machine" and machine_name:
                replacement = machine_name
            if replacement:
                name = replacement
            width, height, entity_type = _entity_dimensions(
                catalog,
                name,
            )
            raw_direction = int(raw.get("direction", 0))
            if (raw_direction // 4) % 2 == 1:
                width, height = height, width
            metadata: dict[str, Any] = {
                "template_id": spec.id,
                "template_version": spec.version,
                "template_role": role,
            }
            if block_id:
                metadata["block_id"] = block_id
            role_port_id = _port_id_for_template_role(role)
            bound_material = bindings.get(role_port_id, "")
            if bound_material:
                metadata["material_item"] = bound_material
                metadata["port_id"] = role_port_id
            item = _placement_item(catalog, name)
            if item:
                metadata["item"] = item
            entity_recipe = (
                recipe
                if role == "machine" and recipe
                else str(raw.get("recipe", ""))
            )
            entities.append(
                BlueprintEntity(
                    id=f"entity-{number:04d}",
                    name=name,
                    position=Position.from_dict(raw.get("position")),
                    direction=raw_direction,
                    recipe=entity_recipe,
                    belt_to_ground_type=str(raw.get("type", "")),
                    entity_type=entity_type,
                    width=width,
                    height=height,
                    metadata=metadata,
                )
            )
        tiles = tuple(
            BlueprintTile(
                id=f"tile-{index:04d}",
                name=str(raw.get("name", "")),
                position=Position.from_dict(raw.get("position")),
            )
            for index, raw in enumerate(blueprint.get("tiles", []), 1)
        )
        ports = tuple(
            BlueprintPort(
                id=str(raw.get("id", "")),
                material_kind=str(
                    raw.get("material_kind", "item")
                ),
                direction=str(raw.get("direction", "input")),
                position=Position.from_dict(raw.get("position")),
                facing=int(raw.get("facing", 0)),
                capacity_per_minute=float(
                    raw.get("capacity_per_minute", 0)
                ),
                material_name=bindings.get(
                    str(raw.get("id", "")),
                    str(raw.get("material_name", "")),
                ),
            )
            for raw in spec.ports
        )
        local_ir = BlueprintIR(
            label=spec.id,
            description=f"{spec.capability}/{spec.variant}",
            entities=tuple(entities),
            tiles=tiles,
            ports=ports,
            capability_fingerprint=capability_fingerprint,
        )
        transformed = BlueprintTemplate(
            spec.id,
            spec.version,
            local_ir,
        ).instantiate(
            instance_id,
            position,
            quarter_turns=turns,
        )
        if spec.capability == "solid-machine-cell":
            transformed = BlueprintIR(
                label=transformed.label,
                description=transformed.description,
                entities=tuple(
                    (
                        entity
                        if entity.metadata.get("template_role") != "machine"
                        else BlueprintEntity(
                            id=entity.id,
                            name=entity.name,
                            position=entity.position,
                            direction=0,
                            recipe=entity.recipe,
                            belt_to_ground_type=(
                                entity.belt_to_ground_type
                            ),
                            entity_type=entity.entity_type,
                            width=entity.width,
                            height=entity.height,
                            metadata=dict(entity.metadata),
                        )
                    )
                    for entity in transformed.entities
                ),
                tiles=transformed.tiles,
                wires=transformed.wires,
                ports=transformed.ports,
                capability_fingerprint=(
                    transformed.capability_fingerprint
                ),
                source_plan_hash=transformed.source_plan_hash,
            )
        transformed.validate(catalog).require()
        bounds = transformed.bounds
        if bounds is None:
            raise GeometryTemplateError(
                f"template {template_id} has no geometry"
            )
        instance = GeometryTemplateInstance(
            id=instance_id,
            template_id=spec.id,
            template_version=spec.version,
            template_fingerprint=spec.fingerprint,
            block_id=block_id,
            position=position,
            rotation=turns,
            port_bindings=bindings,
            bounds=bounds.to_dict(),
        )
        return instance, transformed

    def _validate(self) -> None:
        codec = NativeBlueprintCodec()
        for spec in self.specs.values():
            if not spec.id or spec.version <= 0:
                raise GeometryTemplateError(
                    "geometry templates require stable IDs and versions"
                )
            if not spec.capability or not spec.variant:
                raise GeometryTemplateError(
                    f"template {spec.id} lacks capability or variant"
                )
            if not spec.blueprint_string:
                raise GeometryTemplateError(
                    f"template {spec.id} lacks a blueprint string"
                )
            codec.decode(spec.blueprint_string)
            if not spec.rotations or any(
                value not in {0, 1, 2, 3}
                for value in spec.rotations
            ):
                raise GeometryTemplateError(
                    f"template {spec.id} has invalid rotations"
                )
            seen_ports: set[str] = set()
            for port in spec.ports:
                port_id = str(port.get("id", ""))
                if not port_id or port_id in seen_ports:
                    raise GeometryTemplateError(
                        f"template {spec.id} has invalid port IDs"
                    )
                seen_ports.add(port_id)
                if float(port.get("capacity_per_minute", 0)) <= 0:
                    raise GeometryTemplateError(
                        f"template {spec.id} has a non-positive port"
                    )


def combine_template_instances(
    label: str,
    values: Iterable[BlueprintIR],
    *,
    capability_fingerprint: str = "",
) -> BlueprintIR:
    entities: list[BlueprintEntity] = []
    tiles: list[BlueprintTile] = []
    ports: list[BlueprintPort] = []
    wires = []
    index: SparseSpatialIndex[BlueprintEntity] = SparseSpatialIndex()
    for value in values:
        for entity in value.entities:
            overlaps = index.query(entity.bounds)
            if overlaps:
                raise GeometryTemplateError(
                    f"template entity {entity.id} overlaps "
                    f"{overlaps[0][0]}"
                )
            index.add(entity.id, entity.bounds, entity)
            entities.append(entity)
        tiles.extend(value.tiles)
        ports.extend(value.ports)
        wires.extend(value.wires)
    result = BlueprintIR(
        label=label,
        entities=tuple(entities),
        tiles=tuple(tiles),
        ports=tuple(ports),
        wires=tuple(wires),
        capability_fingerprint=capability_fingerprint,
    )
    result.validate().require()
    return result


def layout_score(
    ir: BlueprintIR,
    catalog: PrototypeCatalog | None = None,
) -> LayoutScore:
    bounds = ir.bounds
    area = 0.0 if bounds is None else bounds.width * bounds.height
    route_tiles = sum(
        entity.entity_type in {
            "transport-belt",
            "underground-belt",
            "pipe",
            "pipe-to-ground",
        }
        or entity.name in {
            "transport-belt",
            "underground-belt",
            "pipe",
            "pipe-to-ground",
        }
        for entity in ir.entities
    )
    underground_pairs = math.ceil(
        sum(
            entity.name in {
                "underground-belt",
                "pipe-to-ground",
            }
            for entity in ir.entities
        )
        / 2
    )
    pole_count = sum(
        "electric-pole" in entity.entity_type
        or entity.name.endswith("-electric-pole")
        or entity.name == "substation"
        for entity in ir.entities
    )
    materials = Counter(
        _placement_item(catalog, entity.name)
        if catalog is not None
        else entity.name
        for entity in ir.entities
    )
    materials.pop("", None)
    return LayoutScore(
        area,
        int(route_tiles),
        int(underground_pairs),
        int(pole_count),
        sum(materials.values()),
        ir.fingerprint,
    )


class BlueprintActionCompiler:
    def compile(
        self,
        ir: BlueprintIR,
        goal: GoalSpec,
        catalog: PrototypeCatalog,
        layout_contract: LayoutContract,
        *,
        revision: int = 1,
        title: str = "",
        summary: str = "",
        production_blocks: tuple[ProductionBlock, ...] = (),
        material_flows: tuple[MaterialFlow, ...] = (),
        verification: VerificationSpec | None = None,
        risk: RiskAssessment | None = None,
        package_count: int = 2,
        input_endpoints: tuple[InputEndpoint, ...] = (),
        input_allocations: tuple[InputAllocation, ...] = (),
        fluid_endpoints: tuple[FluidEndpoint, ...] = (),
        fluid_allocations: tuple[FluidAllocation, ...] = (),
        planner_version: str = BLUEPRINT_MODULAR_PLANNER_VERSION,
        expected_metrics: dict[str, float] | None = None,
    ) -> PlanRevision:
        ir.validate(catalog).require()
        actions: list[PlanAction] = []
        previews: list[dict[str, Any]] = []
        required: Counter[str] = Counter()
        ordered_entities = tuple(
            sorted(ir.entities, key=lambda value: value.id)
        )
        action_id_by_entity = {
            entity.id: f"layout-build-{index:05d}"
            for index, entity in enumerate(ordered_entities, 1)
        }
        power_access_dependencies = _power_access_dependencies(
            ordered_entities
        )
        underground_pair_dependencies = (
            _underground_pair_dependencies(ordered_entities)
        )
        for entity in ordered_entities:
            action_id = action_id_by_entity[entity.id]
            item = str(
                entity.metadata.get("item")
                or _placement_item(catalog, entity.name)
                or entity.name
            )
            required[item] += 1
            payload: dict[str, Any] = {
                "entity": entity.name,
                "item": item,
                "position": entity.position.to_dict(),
                "direction": entity.direction,
            }
            if entity.recipe:
                payload["recipe"] = entity.recipe
            if entity.belt_to_ground_type:
                payload["belt_to_ground_type"] = (
                    entity.belt_to_ground_type
                )
            for key in (
                "block_id",
                "flow_id",
                "port_id",
                "template_id",
                "template_version",
                "template_role",
                "role",
                "material_item",
                "material_name",
                "filter_item",
                "source_endpoint_id",
                "power_parent_position",
                "power_parent_entity",
            ):
                value = entity.metadata.get(key)
                if value is not None and value != "":
                    payload[key] = value
            if (
                entity.name in {"transport-belt", "underground-belt"}
                and "material_item" not in payload
                and entity.metadata.get("material_name")
            ):
                payload["material_item"] = entity.metadata[
                    "material_name"
                ]
            if (
                entity.name in {"pipe", "pipe-to-ground"}
                and entity.metadata.get("material_kind") == "fluid"
                and entity.metadata.get("material_name")
            ):
                payload["material_kind"] = "fluid"
                payload["fluid"] = entity.metadata["material_name"]
            dependency_entities = tuple(
                dict.fromkeys(
                    (
                        *(
                            str(value)
                            for value in entity.metadata.get(
                                "depends_on",
                                [],
                            )
                        ),
                        *power_access_dependencies.get(entity.id, ()),
                        *underground_pair_dependencies.get(
                            entity.id,
                            (),
                        ),
                    )
                )
            )
            missing_dependencies = tuple(
                value
                for value in dependency_entities
                if value not in action_id_by_entity
            )
            if missing_dependencies:
                raise GeometryTemplateError(
                    f"blueprint entity {entity.id} depends on unknown "
                    f"entities: {', '.join(missing_dependencies)}"
                )
            dependencies = tuple(
                action_id_by_entity[value]
                for value in dependency_entities
            )
            power_parent_entity_id = str(
                entity.metadata.get("power_parent_entity_id", "")
            )
            if power_parent_entity_id:
                if power_parent_entity_id not in action_id_by_entity:
                    raise GeometryTemplateError(
                        f"blueprint entity {entity.id} has unknown power "
                        f"parent {power_parent_entity_id}"
                    )
                payload["power_parent_action_id"] = (
                    action_id_by_entity[power_parent_entity_id]
                )
            actions.append(
                PlanAction(
                    action_id,
                    "build",
                    f"Build {entity.name}.",
                    payload,
                    depends_on=dependencies,
                    idempotency_key=(
                        f"{goal.id}:r{revision}:"
                        f"{layout_contract.fingerprint}:"
                        f"{entity.id}"
                    ),
                )
            )
            previews.append(
                {
                    "name": entity.name,
                    "position": entity.position.to_dict(),
                    "direction": entity.direction,
                    "recipe": entity.recipe,
                    "block_id": str(
                        entity.metadata.get("block_id", "")
                    ),
                    "role": str(
                        entity.metadata.get(
                            "template_role",
                            entity.metadata.get("role", ""),
                        )
                    ),
                }
            )
        anchor = _ir_anchor(ir)
        packages = _make_work_packages(
            actions,
            catalog,
            anchor,
            package_count=max(1, int(package_count)),
        )
        return PlanRevision(
            plan_id=f"fc-plan-{goal.created_event_id or goal.id}",
            revision=revision,
            goal=goal,
            title=title or goal.title or "Compact modular factory",
            summary=summary or (
                f"Blueprint-first compact plan using "
                f"{len(layout_contract.instances)} geometry templates."
            ),
            actions=tuple(actions),
            entity_previews=tuple(previews),
            required_items=dict(required),
            acceptance_criteria=(
                "Every approved template entity exists.",
                "Every approved recipe and material flow validates.",
                "The measured production contract is satisfied.",
            ),
            risk=risk or RiskAssessment(),
            anchor=anchor,
            expected_metrics=dict(expected_metrics or {}),
            planner_version=planner_version,
            input_endpoints=input_endpoints,
            work_packages=tuple(packages),
            verification=verification,
            revision_schema=6,
            production_blocks=production_blocks,
            material_flows=material_flows,
            input_allocations=input_allocations,
            fluid_endpoints=fluid_endpoints,
            fluid_allocations=fluid_allocations,
            layout_contract=layout_contract,
        )


def _power_access_dependencies(
    entities: Iterable[BlueprintEntity],
) -> dict[str, tuple[str, ...]]:
    values = tuple(entities)
    poles = tuple(
        entity
        for entity in values
        if (
            "electric-pole" in entity.entity_type
            or entity.name.endswith("-electric-pole")
            or entity.name == "substation"
        )
    )
    pole_ids = {pole.id for pole in poles}
    return {
        entity.id: tuple(
            pole.id
            for pole in sorted(
                poles,
                key=lambda value: (
                    math.hypot(
                        entity.position.x - value.position.x,
                        entity.position.y - value.position.y,
                    ),
                    value.id,
                ),
            )
            if math.hypot(
                entity.position.x - pole.position.x,
                entity.position.y - pole.position.y,
            )
            <= POWER_CONSTRUCTION_ACCESS_RADIUS
        )
        for entity in values
        if entity.id not in pole_ids
    }


def _underground_pair_dependencies(
    entities: Iterable[BlueprintEntity],
) -> dict[str, tuple[str, ...]]:
    routes: dict[str, list[BlueprintEntity]] = {}
    for entity in entities:
        route_id = str(entity.metadata.get("flow_id", ""))
        if entity.name != "underground-belt" or not route_id:
            continue
        routes.setdefault(route_id, []).append(entity)
    dependencies: dict[str, tuple[str, ...]] = {}
    for route in routes.values():
        ordered = sorted(
            route,
            key=lambda value: (
                int(value.metadata.get("route_index", 0)),
                value.id,
            ),
        )
        for entrance, exit_entity in zip(ordered, ordered[1:], strict=False):
            if (
                entrance.belt_to_ground_type == "input"
                and exit_entity.belt_to_ground_type == "output"
            ):
                dependencies[exit_entity.id] = (entrance.id,)
    return dependencies


def make_layout_contract(
    ir: BlueprintIR,
    registry: GeometryTemplateRegistry,
    instances: Iterable[GeometryTemplateInstance],
    *,
    capability_fingerprint: str = "",
    world_profile_fingerprint: str = "",
    site_context: dict[str, Any] | None = None,
    seed: int = 0,
    routes: Iterable[dict[str, Any]] = (),
    production_core_bounds: dict[str, float] | None = None,
    catalog: PrototypeCatalog | None = None,
    compiler_version: str = BLUEPRINT_MODULAR_PLANNER_VERSION,
) -> LayoutContract:
    bounds = ir.bounds
    site_context_hash = hashlib.sha256(
        json.dumps(
            site_context or {},
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()
    return LayoutContract(
        compiler_version=compiler_version,
        template_manifest_hash=registry.manifest_hash,
        blueprint_ir_fingerprint=ir.fingerprint,
        capability_fingerprint=capability_fingerprint,
        world_profile_fingerprint=world_profile_fingerprint,
        site_context_hash=site_context_hash,
        seed=int(seed),
        instances=tuple(
            sorted(instances, key=lambda value: value.id)
        ),
        routes=tuple(dict(value) for value in routes),
        bounds=bounds.to_dict() if bounds is not None else {},
        production_core_bounds=dict(
            production_core_bounds
            or (bounds.to_dict() if bounds is not None else {})
        ),
        score=layout_score(ir, catalog),
    )


def _entity_dimensions(
    catalog: PrototypeCatalog,
    name: str,
) -> tuple[int, int, str]:
    prototype = catalog.entities.get(name)
    if prototype is None:
        prototype = catalog.machines.get(name)
    if prototype is None:
        if catalog.strict_entities:
            raise BlueprintIRError(
                f"template uses unknown entity {name}"
            )
        return 1, 1, ""
    return (
        max(1, int(getattr(prototype, "width", 1))),
        max(1, int(getattr(prototype, "height", 1))),
        str(
            getattr(
                prototype,
                "type",
                getattr(prototype, "entity_type", ""),
            )
        ),
    )


def _placement_item(
    catalog: PrototypeCatalog | None,
    name: str,
) -> str:
    if catalog is None:
        return name
    prototype = catalog.entities.get(name)
    if prototype is None:
        prototype = catalog.machines.get(name)
    return str(getattr(prototype, "item", "") or name)


def _ir_anchor(ir: BlueprintIR) -> Position:
    bounds = ir.bounds
    if bounds is None:
        return Position(0, 0)
    return Position(
        (bounds.left + bounds.right) / 2,
        (bounds.top + bounds.bottom) / 2,
    )


def _port_id_for_template_role(role: str) -> str:
    if role.startswith("input-belt-"):
        return "input-" + role.rsplit("-", 1)[-1]
    if role.startswith("input-inserter-"):
        return "input-" + role.rsplit("-", 1)[-1]
    if role == "output-belt" or role == "output-inserter":
        return "output"
    if role == "fluid-output":
        return "output"
    if role.startswith("fluid-input-"):
        return role
    return ""


entity_dimensions = _entity_dimensions
placement_item = _placement_item
