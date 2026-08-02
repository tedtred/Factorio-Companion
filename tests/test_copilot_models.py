import unittest
from dataclasses import replace

from factorio_companion.contracts import encode_compiled_execution
from factorio_companion.copilot_models import (
    CapabilityCoverage,
    FluidEndpoint,
    GoalSpec,
    InputAllocation,
    InputEndpoint,
    MaterialFlow,
    PlanAction,
    PlanRevision,
    ProductionBlock,
    RiskAssessment,
    RiskLevel,
    TopologyBlock,
    TopologyFlow,
    ValidationIssue,
    VerificationSpec,
    VerificationTarget,
    WorkPackage,
)
from factorio_companion.models import Position


class CopilotModelTests(unittest.TestCase):
    def goal(self):
        return GoalSpec(
            id="goal-1",
            text="make green science",
            title="Green science",
            player_index=2,
            force="player",
            surface="nauvis",
            created_event_id=7,
            target_item="logistic-science-pack",
            target_rate=60,
        )

    def test_input_endpoint_round_trips_reserved_egress(self):
        endpoint = InputEndpoint(
            "iron-bank-1",
            "iron-plate",
            45,
            42,
            Position(10.5, 20.5),
            4,
            "player",
            "nauvis",
            2,
            egress_direction=4,
            egress_inserter_position=Position(11.5, 20.5),
            egress_belt_position=Position(12.5, 20.5),
        )

        restored = InputEndpoint.from_dict(endpoint.to_dict())

        self.assertEqual(restored, endpoint)

    def test_input_endpoint_round_trips_local_producer_contract(self):
        endpoint = InputEndpoint(
            "iron-mine-1",
            "iron-ore",
            30,
            43,
            Position(10.5, 20.5),
            0,
            "player",
            "nauvis",
            2,
            source_mode="local_output_buffer",
            source_entity="electric-mining-drill",
            source_position=Position(10.5, 22.5),
            source_direction=0,
        )

        restored = InputEndpoint.from_dict(endpoint.to_dict())

        self.assertEqual(restored, endpoint)

    def test_fluid_endpoint_round_trips_connection_and_temperature(self):
        endpoint = FluidEndpoint(
            "lubricant-tank",
            "lubricant",
            900,
            84,
            Position(4.5, 8.5),
            4,
            "player",
            "nauvis",
            2,
            fluidbox_index=1,
            connection_position=Position(6.5, 8.5),
            connection_direction=4,
            minimum_temperature=15,
            maximum_temperature=100,
        )

        restored = FluidEndpoint.from_dict(endpoint.to_dict())

        self.assertEqual(restored, endpoint)
        self.assertEqual(restored.available_rate, 900)

    def test_schema_two_topology_types_round_trip(self):
        block = TopologyBlock(
            "electric-engines",
            "generic-production",
            "Produce electric engine units.",
            recipe="electric-engine-unit",
            target_item="electric-engine-unit",
            target_rate_per_minute=30,
            zone_id="east-yard",
            inputs=(
                {
                    "material_kind": "fluid",
                    "material_name": "lubricant",
                },
            ),
        )
        flow = TopologyFlow(
            "lubricant-flow",
            "fluid",
            "lubricant",
            "lubricant-tank",
            block.id,
            450,
            ("pipe",),
            "lubricant",
        )
        issue = ValidationIssue(
            "missing_source",
            "No lubricant source is registered.",
            block.id,
            "blocks[0].inputs[0]",
            ("register_source",),
        )
        coverage = CapabilityCoverage(
            "electric-engine-unit",
            "recipe",
            "generic-production",
            "supported",
            ("lubricant",),
            capability_id="generic-production-v1",
        )

        self.assertEqual(TopologyBlock.from_dict(block.to_dict()), block)
        self.assertEqual(TopologyFlow.from_dict(flow.to_dict()), flow)
        self.assertEqual(ValidationIssue.from_dict(issue.to_dict()), issue)
        self.assertEqual(
            CapabilityCoverage.from_dict(coverage.to_dict()),
            coverage,
        )

    def test_revision_hash_is_stable_and_binds_material_changes(self):
        action = PlanAction(
            id="build-1",
            type="build",
            description="Build assembler.",
            payload={"entity": "assembling-machine-2", "position": {"x": 10, "y": 20}},
        )
        plan = PlanRevision(
            plan_id="plan-1",
            revision=1,
            goal=self.goal(),
            title="Green science",
            summary="Plan",
            actions=(action,),
            entity_previews=(
                {"name": "assembling-machine-2", "position": {"x": 10, "y": 20}, "direction": 0},
            ),
            anchor=Position(10, 20),
        )
        self.assertEqual(plan.revision_hash, PlanRevision.from_dict(plan.to_dict()).revision_hash)

        changed = replace(
            plan,
            risk=RiskAssessment(RiskLevel.HIGH, ("deconstruction",), True),
        )
        self.assertNotEqual(plan.revision_hash, changed.revision_hash)

    def test_plan_compiles_to_revision_bound_execution(self):
        plan = PlanRevision(
            plan_id="plan-1",
            revision=1,
            goal=self.goal(),
            title="Green science",
            summary="Plan",
            actions=(
                PlanAction(
                    id="build-1",
                    type="build",
                    description="Build assembler.",
                    payload={
                        "entity": "assembling-machine-2",
                        "item": "assembling-machine-2",
                        "position": {"x": 10, "y": 20},
                    },
                ),
            ),
            required_items={"assembling-machine-2": 1},
            anchor=Position(10, 20),
        )
        execution = encode_compiled_execution(plan.to_dict())
        self.assertEqual(execution["plan_id"], "plan-1")
        self.assertEqual(execution["revision_hash"], plan.revision_hash)
        self.assertEqual(execution["owner_player"], 2)
        self.assertEqual(execution["phase"], "inspect")
        self.assertNotIn("steps", execution)
        self.assertEqual(
            execution["work_packages"][0]["action_ids"],
            ["build-1"],
        )

    def test_fluid_registration_is_covered_by_an_execution_package(self):
        plan = PlanRevision(
            plan_id="plan-fluid",
            revision=1,
            goal=self.goal(),
            title="Register lubricant",
            summary="Plan",
            actions=(
                PlanAction(
                    id="register-lubricant",
                    type="register_fluid",
                    description="Register lubricant output.",
                    payload={
                        "endpoint_id": "fluid-lubricant",
                        "entity": "storage-tank",
                        "fluid": "lubricant",
                        "rate_per_minute": 300,
                        "position": {"x": 10, "y": 20},
                    },
                ),
            ),
            anchor=Position(10, 20),
        )

        execution = encode_compiled_execution(plan.to_dict())

        self.assertEqual(
            execution["work_packages"][0]["action_ids"],
            ["register-lubricant"],
        )
        self.assertEqual(plan.actions[0].type, "register_fluid")

    def test_package_plan_hash_and_lifecycle_bind_execution_contracts(self):
        endpoint = InputEndpoint(
            "input-iron",
            "iron-plate",
            120,
            42,
            Position(-10, 0),
            2,
            "player",
            "nauvis",
            2,
        )
        action = PlanAction(
            "build-1",
            "build",
            "Build a belt.",
            {"entity": "transport-belt", "item": "transport-belt", "position": {"x": 1, "y": 2}},
            depends_on=(),
        )
        package = WorkPackage(
            "package-1",
            ("build-1",),
            {"transport-belt": 1},
            (("build-1",),),
        )
        verification = VerificationSpec("automation-science-pack", 60, 54)
        plan = PlanRevision(
            "plan-packaged",
            1,
            self.goal(),
            "Packaged",
            "Plan",
            (action,),
            required_items={"transport-belt": 1},
            input_endpoints=(endpoint,),
            work_packages=(package,),
            verification=verification,
        )
        execution = encode_compiled_execution(plan.to_dict())
        self.assertEqual(execution["phase"], "inspect")
        self.assertEqual(
            execution["work_packages"][0]["id"],
            "package-1",
        )
        self.assertEqual(
            execution["verification"]["target_item"],
            "automation-science-pack",
        )
        changed = replace(
            plan,
            verification=VerificationSpec("automation-science-pack", 60, 55),
        )
        self.assertNotEqual(plan.revision_hash, changed.revision_hash)

    def test_schema_six_hash_binds_blocks_flows_allocations_and_targets(self):
        block = ProductionBlock(
            "block-1",
            "iron-gear-wheel",
            "assembling-machine-2",
            1,
            0,
            Position(0, 0),
            {"iron-plate": 120},
            {"iron-gear-wheel": 60},
            ({"id": "port-1", "item": "iron-plate"},),
            ("build-1",),
            {
                "left_top_x": -2,
                "left_top_y": -2,
                "right_bottom_x": 2,
                "right_bottom_y": 2,
            },
        )
        flow = MaterialFlow(
            "flow-1",
            "iron-plate",
            120,
            source_endpoint_id="input-1",
            target_block_id="block-1",
            ingredient_port_id="port-1",
            action_ids=("build-1",),
        )
        allocation = InputAllocation("input-1", "iron-plate", 200, 120, 120)
        plan = PlanRevision(
            "plan-schema-6",
            1,
            self.goal(),
            "Schema 6",
            "Plan",
            (
                PlanAction(
                    "build-1",
                    "build",
                    "Build.",
                    {
                        "entity": "transport-belt",
                        "item": "transport-belt",
                        "position": {"x": 0, "y": 0},
                    },
                ),
            ),
            revision_schema=6,
            production_blocks=(block,),
            material_flows=(flow,),
            input_allocations=(allocation,),
            verification=VerificationSpec(
                "logistic-science-pack",
                60,
                54,
                targets=(
                    VerificationTarget(
                        "logistic-science-pack",
                        60,
                        54,
                        "final",
                    ),
                ),
            ),
        )
        self.assertEqual(
            plan.revision_hash,
            PlanRevision.from_dict(plan.to_dict()).revision_hash,
        )
        changed = replace(
            plan,
            input_allocations=(
                InputAllocation("input-1", "iron-plate", 200, 120, 119),
            ),
        )
        self.assertNotEqual(plan.revision_hash, changed.revision_hash)

    def test_legacy_revision_schemas_are_rejected(self):
        for revision_schema in range(1, 6):
            with self.subTest(revision_schema=revision_schema):
                with self.assertRaisesRegex(ValueError, "revision schema 6"):
                    PlanRevision(
                        "legacy",
                        1,
                        self.goal(),
                        "Legacy",
                        "Plan",
                        (),
                        revision_schema=revision_schema,
                    )

    def test_schema_six_hash_binds_mission_envelope_and_quote(self):
        plan = PlanRevision(
            "mission-plan",
            1,
            self.goal(),
            "Mission stage",
            "Plan",
            (),
            revision_schema=6,
            mission_id="mission-1",
            mission_stage_id="stage-1",
            mission_envelope_hash="envelope-hash",
            mission_quote={
                "materials": {"transport-belt": 10},
                "power_kw": 100,
                "area_tiles": 200,
            },
        )
        self.assertEqual(
            plan.revision_hash,
            PlanRevision.from_dict(plan.to_dict()).revision_hash,
        )
        changed = replace(
            plan,
            mission_quote={
                **plan.mission_quote,
                "area_tiles": 201,
            },
        )
        self.assertNotEqual(plan.revision_hash, changed.revision_hash)

    def test_schema_six_rejects_mutation_after_hashing(self):
        plan = PlanRevision(
            "immutable-plan",
            1,
            self.goal(),
            "Immutable plan",
            "Plan",
            (),
            required_items={"transport-belt": 1},
            mission_quote={"materials": {"transport-belt": 1}},
        )
        original_hash = plan.revision_hash

        with self.assertRaises(TypeError):
            plan.required_items["transport-belt"] = 2

        self.assertEqual(plan.revision_hash, original_hash)
        self.assertEqual(plan.to_dict()["required_items"], {"transport-belt": 1})

    def test_schema_six_rejects_noncanonical_supplied_hash(self):
        plan = PlanRevision(
            "canonical-plan",
            1,
            self.goal(),
            "Canonical plan",
            "Plan",
            (),
        )
        wire = plan.to_dict()
        wire["revision_hash"] = "not-the-canonical-hash"

        with self.assertRaisesRegex(ValueError, "not canonical"):
            PlanRevision.from_dict(wire)


if __name__ == "__main__":
    unittest.main()
