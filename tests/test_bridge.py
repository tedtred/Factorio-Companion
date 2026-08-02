import json
import unittest

from factorio_companion.bridge import FactorioBridge, _extract_json_object
from factorio_companion.copilot_models import (
    CatalogProfile,
    GoalSpec,
    MissionEnvelope,
    MissionSpec,
    MissionStage,
    MissionState,
    ModuleTemplate,
    PlanAction,
    PlanRevision,
)


class FakeRcon:
    def __init__(self):
        self.commands = []

    def execute(self, command: str) -> str:
        self.commands.append(command)
        return '{"ok":true,"events":[]}'


class BridgeTests(unittest.TestCase):
    def test_extracts_json_from_noisy_output(self):
        self.assertEqual(
            _extract_json_object('log line\n{"ok":true,"value":3}\n'),
            {"ok": True, "value": 3},
        )

    def test_bridge_includes_secret_and_compact_json(self):
        rcon = FakeRcon()
        bridge = FactorioBridge(rcon, secret="secret")
        self.assertEqual(bridge.poll(), [])
        self.assertTrue(rcon.commands[0].startswith("/fcbridge "))
        payload = json.loads(rcon.commands[0].removeprefix("/fcbridge "))
        self.assertEqual(payload["secret"], "secret")
        self.assertEqual(payload["action"], "poll")
        self.assertEqual(payload["version"], 2)
        self.assertTrue(payload["request_id"].startswith("py-"))

        metrics = bridge.metrics()
        self.assertEqual(metrics.requests, 1)
        self.assertEqual(metrics.operations, (("poll", 1),))
        self.assertEqual(
            metrics.request_body_bytes,
            len(rcon.commands[0].encode("utf-8")),
        )
        self.assertEqual(
            metrics.response_body_bytes,
            len(b'{"ok":true,"events":[]}'),
        )
        self.assertEqual(metrics.errors, 0)

    def test_executions_are_a_read_only_work_queue_projection(self):
        class ExecutionRcon(FakeRcon):
            def execute(self, command: str) -> str:
                self.commands.append(command)
                return (
                    '{"ok":true,"work":[{"id":"execution-1",'
                    '"plan_id":"plan-1","revision_hash":"hash-1",'
                    '"owner_player":1,"force":"player","surface":"nauvis",'
                    '"phase":"inspect","status":"active",'
                    '"work_packages":[]}]}'
                )

        rcon = ExecutionRcon()
        bridge = FactorioBridge(rcon)
        self.assertEqual(bridge.executions()[0].id, "execution-1")
        payload = json.loads(rcon.commands[0].removeprefix("/fcbridge "))
        self.assertEqual(payload["action"], "work_queue")
        self.assertTrue(payload["include_terminal"])

    def test_acknowledges_events_with_an_idempotency_key(self):
        class AckRcon(FakeRcon):
            def execute(self, command):
                self.commands.append(command)
                return '{"ok":true,"acked":2}'

        rcon = AckRcon()
        response = FactorioBridge(rcon).ack_events([3, 2, 3])
        self.assertEqual(response["acked"], 2)
        payload = json.loads(rcon.commands[0].removeprefix("/fcbridge "))
        self.assertEqual(payload["event_ids"], [2, 3])
        self.assertEqual(payload["idempotency_key"], "ack:2,3")

    def test_registers_sources_through_an_idempotent_v2_operation(self):
        rcon = FakeRcon()
        registration = {
            "force": "player",
            "surface": "nauvis",
            "inputs": [
                {
                    "endpoint_id": "iron-source",
                    "item": "iron-plate",
                    "rate_per_minute": 120,
                    "unit_number": 42,
                }
            ],
        }

        FactorioBridge(rcon).register_sources(registration)

        payload = json.loads(rcon.commands[0].removeprefix("/fcbridge "))
        self.assertEqual(payload["action"], "register_sources")
        self.assertEqual(payload["inputs"], registration["inputs"])
        self.assertTrue(
            payload["idempotency_key"].startswith("register-sources:")
        )

    def test_collects_paginated_catalog(self):
        class CatalogRcon(FakeRcon):
            def execute(self, command):
                self.commands.append(command)
                payload = json.loads(command.removeprefix("/fcbridge "))
                if payload["catalog_type"] == "recipes":
                    if "cursor" not in payload:
                        return '{"ok":true,"recipes":[{"name":"a"}],"next_cursor":1}'
                    return '{"ok":true,"recipes":[{"name":"b"}]}'
                return '{"ok":true,"machines":[{"name":"assembler"}]}'

        catalog = FactorioBridge(CatalogRcon()).prototype_catalog()
        self.assertEqual([item["name"] for item in catalog["recipes"]], ["a", "b"])
        self.assertEqual(catalog["machines"][0]["name"], "assembler")

    def test_stage_plan_sends_revision_bound_execution(self):
        class StageRcon(FakeRcon):
            def execute(self, command):
                self.commands.append(command)
                return '{"ok":true,"status":"pending_approval"}'

        goal = GoalSpec("goal-1", "power", "Power", 1, "player", "nauvis", 4)
        plan = PlanRevision(
            "plan-1",
            1,
            goal,
            "Power",
            "summary",
            (
                PlanAction(
                    "build-1",
                    "build",
                    "Build a chest.",
                    {
                        "entity": "wooden-chest",
                        "item": "wooden-chest",
                        "position": {"x": 0, "y": 0},
                        "direction": 0,
                    },
                    idempotency_key="plan-1:build-1",
                ),
            ),
        )
        rcon = StageRcon()
        FactorioBridge(rcon).stage_plan(plan)
        payload = json.loads(rcon.commands[0].removeprefix("/fcbridge "))
        self.assertEqual(payload["action"], "stage_plan")
        self.assertEqual(
            payload["plan"]["revision_hash"],
            payload["execution"]["revision_hash"],
        )
        self.assertEqual(payload["execution"]["phase"], "inspect")
        self.assertNotIn("steps", payload["execution"])
        self.assertIn(payload["plan"]["revision_hash"], payload["idempotency_key"])

    def test_reads_inputs_and_advances_packages_without_request_cache(self):
        class EndpointRcon(FakeRcon):
            def execute(self, command):
                self.commands.append(command)
                payload = json.loads(command.removeprefix("/fcbridge "))
                if payload["action"] == "inputs":
                    return (
                        '{"ok":true,"inputs":[{"id":"iron","item":"iron-plate",'
                        '"rate_per_minute":120,"unit_number":4,"position":{"x":1,"y":2},'
                        '"force":"player","surface":"nauvis"}]}'
                    )
                if payload["action"] == "fluid_inputs":
                    return (
                        '{"ok":true,"fluid_inputs":[{"id":"lubricant",'
                        '"fluid":"lubricant","rate_per_minute":900,'
                        '"unit_number":5,"position":{"x":3,"y":4},'
                        '"connection_position":{"x":5,"y":4},'
                        '"force":"player","surface":"nauvis"}]}'
                    )
                return '{"ok":true,"status":"working"}'

        rcon = EndpointRcon()
        bridge = FactorioBridge(rcon)
        self.assertEqual(bridge.inputs("player", "nauvis")[0].item, "iron-plate")
        fluid = bridge.fluid_inputs("player", "nauvis")[0]
        self.assertEqual(fluid.fluid, "lubricant")
        self.assertEqual(fluid.connection_position.x, 5)
        bridge.work_package_step("execution-1", "package-1")
        payload = json.loads(rcon.commands[-1].removeprefix("/fcbridge "))
        self.assertEqual(payload["action"], "work_package_step")
        self.assertNotIn("idempotency_key", payload)
        self.assertNotIn("compact", payload)

        bridge.work_package_step("execution-1", "package-1", compact=True)
        payload = json.loads(rcon.commands[-1].removeprefix("/fcbridge "))
        self.assertTrue(payload["compact"])

        bridge.work_package_step(
            "execution-1",
            "package-1",
            compact=True,
            max_actions=16,
        )
        payload = json.loads(rcon.commands[-1].removeprefix("/fcbridge "))
        self.assertEqual(payload["max_actions"], 16)

    def test_site_context_requests_the_full_bounded_resource_sample_budget(self):
        class SiteRcon(FakeRcon):
            def execute(self, command):
                self.commands.append(command)
                return '{"ok":true,"site_context":{"resource_samples":[]}}'

        rcon = SiteRcon()
        FactorioBridge(rcon).site_context(
            "nauvis",
            "player",
            {"x": 0, "y": 0},
        )

        payload = json.loads(rcon.commands[0].removeprefix("/fcbridge "))
        self.assertEqual(payload["resource_sample_limit"], 512)

    def test_reads_world_profile_and_records_bounded_survey(self):
        class WorldRcon(FakeRcon):
            def execute(self, command):
                self.commands.append(command)
                payload = json.loads(command.removeprefix("/fcbridge "))
                if payload["action"] == "world_profile":
                    return json.dumps(
                        {
                            "ok": True,
                            "world_profile": {
                                "surface": "nauvis",
                                "force": "player",
                                "seed": 424242,
                                "game_version": "2.0.77",
                                "base_version": "2.0.77",
                                "enemy_bases_enabled": False,
                                "peaceful_mode": False,
                                "profile_fingerprint": "world-1",
                            },
                        }
                    )
                return json.dumps(
                    {
                        "ok": True,
                        "survey_sector": {
                            "id": "spawn",
                            "surface": "nauvis",
                            "force": "player",
                            "center": {"x": 0, "y": 0},
                            "radius": 512,
                            "bounds": {
                                "left_top_x": -512,
                                "left_top_y": -512,
                                "right_bottom_x": 512,
                                "right_bottom_y": 512,
                            },
                            "patch_ids": ["patch-1"],
                            "surveyed_tick": 10,
                            "observer_worker_id": "worker-1",
                        },
                        "resource_patches": [
                            {
                                "id": "patch-1",
                                "resource": "iron-ore",
                                "surface": "nauvis",
                                "force": "player",
                                "center": {"x": 10, "y": 20},
                                "bounding_box": {},
                                "observed_amount": 1000,
                                "observed_entities": 12,
                                "first_seen_tick": 10,
                                "last_seen_tick": 10,
                            }
                        ],
                    }
                )

        rcon = WorldRcon()
        bridge = FactorioBridge(rcon)
        profile = bridge.world_profile()
        sector, patches = bridge.record_world_survey(
            "nauvis",
            "player",
            {"x": 0, "y": 0},
            900,
            sector_id="spawn",
            observer_worker_id="worker-1",
        )

        self.assertEqual(profile.seed, 424242)
        self.assertFalse(profile.enemy_bases_enabled)
        self.assertEqual(sector.id, "spawn")
        self.assertEqual(patches[0].resource, "iron-ore")
        survey_payload = json.loads(rcon.commands[-1].removeprefix("/fcbridge "))
        self.assertEqual(survey_payload["radius"], 384)
        self.assertEqual(
            survey_payload["observer_worker_id"],
            "worker-1",
        )

    def test_paginates_world_state_and_begins_revision_safe_bootstrap(self):
        class WorldStateRcon(FakeRcon):
            def execute(self, command):
                self.commands.append(command)
                payload = json.loads(command.removeprefix("/fcbridge "))
                action = payload["action"]
                if action == "survey_sectors":
                    suffix = "2" if "cursor" in payload else "1"
                    result = {
                        "ok": True,
                        "survey_sectors": [
                            {
                                "id": f"sector-{suffix}",
                                "surface": "nauvis",
                                "force": "player",
                                "center": {"x": 0, "y": 0},
                                "radius": 64,
                                "bounds": {},
                                "patch_ids": [],
                                "surveyed_tick": 1,
                            }
                        ],
                    }
                    if suffix == "1":
                        result["next_cursor"] = 1
                    return json.dumps(result)
                if action == "resource_patches":
                    return json.dumps(
                        {
                            "ok": True,
                            "resource_patches": [
                                {
                                    "id": "patch-1",
                                    "resource": "copper-ore",
                                    "surface": "nauvis",
                                    "force": "player",
                                    "center": {"x": 1, "y": 2},
                                    "bounding_box": {},
                                    "observed_amount": 20,
                                    "observed_entities": 2,
                                    "first_seen_tick": 1,
                                    "last_seen_tick": 1,
                                }
                            ],
                        }
                    )
                bootstrap = {
                    "id": "bootstrap-1",
                    "owner_player": 1,
                    "force": "player",
                    "surface": "nauvis",
                    "origin": {"x": 0, "y": 0},
                    "world_profile_fingerprint": "world-1",
                    "initial_inventory": {
                        "burner-mining-drill": 1,
                    },
                    "synthetic_start": True,
                }
                return json.dumps({"ok": True, "bootstrap_state": bootstrap})

        rcon = WorldStateRcon()
        bridge = FactorioBridge(rcon)
        self.assertEqual(
            [sector.id for sector in bridge.survey_sectors()],
            ["sector-1", "sector-2"],
        )
        bounded_rcon = WorldStateRcon()
        bounded = FactorioBridge(bounded_rcon).survey_sectors(max_items=1)
        self.assertEqual([sector.id for sector in bounded], ["sector-1"])
        self.assertEqual(len(bounded_rcon.commands), 1)
        self.assertEqual(
            bridge.resource_patches(resource="copper-ore")[0].resource,
            "copper-ore",
        )
        state = bridge.begin_bootstrap(
            1,
            "nauvis",
            "player",
            origin={"x": 0, "y": 0},
            initial_inventory={"burner-mining-drill": 1},
            synthetic_start=True,
        )
        self.assertTrue(state.synthetic_start)
        bootstrap_payload = json.loads(rcon.commands[-1].removeprefix("/fcbridge "))
        self.assertEqual(
            bootstrap_payload["idempotency_key"],
            "bootstrap:1:player:nauvis",
        )

    def test_schema_nine_bootstrap_protocol_uses_authoritative_inventory(self):
        class BootstrapRcon(FakeRcon):
            def execute(self, command):
                self.commands.append(command)
                payload = json.loads(command.removeprefix("/fcbridge "))
                if payload["action"] == "template_catalog":
                    return json.dumps(
                        {
                            "ok": True,
                            "manifest_hash": "templates-1",
                            "templates": [{"id": "starter-depot-v1"}],
                        }
                    )
                if payload["action"] == "layout_quote":
                    return json.dumps(
                        {
                            "ok": True,
                            "layout_quote": {
                                "planner_version": "fresh-bootstrap-v1",
                                "route_count": 2,
                            },
                        }
                    )
                bootstrap = {
                    "id": "bootstrap-1",
                    "owner_player": 1,
                    "force": "player",
                    "surface": "nauvis",
                    "origin": {"x": 0, "y": 0},
                    "world_profile_fingerprint": "world-1",
                    "mission_id": "mission-1",
                    "mission_envelope_hash": "envelope-1",
                    "inventory_manifest_hash": "inventory-1",
                    "worker_ids": ["worker-1"],
                }
                return json.dumps(
                    {
                        "ok": True,
                        "bootstrap_state": bootstrap,
                        "status": "working",
                    }
                )

        rcon = BootstrapRcon()
        bridge = FactorioBridge(rcon)
        state = bridge.bootstrap_start(
            1,
            "nauvis",
            "player",
            "mission-1",
            "envelope-1",
        )
        self.assertEqual(state.mission_envelope_hash, "envelope-1")
        start = json.loads(rcon.commands[-1].removeprefix("/fcbridge "))
        self.assertEqual(start["action"], "bootstrap_start")
        self.assertNotIn("initial_inventory", start)
        self.assertNotIn("synthetic_start", start)
        self.assertEqual(
            start["idempotency_key"],
            "bootstrap-start:mission-1:envelope-1",
        )

        bridge.bootstrap_start(
            1,
            "nauvis",
            "player",
            "mission-1",
            "envelope-1",
            clear_wrecks=True,
        )
        start = json.loads(rcon.commands[-1].removeprefix("/fcbridge "))
        self.assertTrue(start["clear_wrecks"])
        self.assertEqual(
            start["idempotency_key"],
            "bootstrap-start:mission-1:envelope-1:clear-wrecks",
        )

        bridge.bootstrap_status(1, "nauvis", "player")
        status = json.loads(rcon.commands[-1].removeprefix("/fcbridge "))
        self.assertNotIn("idempotency_key", status)

        bridge.bootstrap_step(
            1,
            "nauvis",
            "player",
            execution_id="execution-1",
            package_id="package-1",
            max_actions=64,
        )
        step = json.loads(rcon.commands[-1].removeprefix("/fcbridge "))
        self.assertEqual(step["max_actions"], 32)
        self.assertEqual(step["execution_id"], "execution-1")
        self.assertNotIn("idempotency_key", step)

        bridge.bootstrap_step(
            1,
            "nauvis",
            "player",
            finalize=True,
            bootstrap_id="bootstrap-1",
            mission_id="mission-1",
            envelope_hash="envelope-1",
        )
        finalize = json.loads(rcon.commands[-1].removeprefix("/fcbridge "))
        self.assertTrue(finalize["finalize"])
        self.assertEqual(finalize["bootstrap_id"], "bootstrap-1")
        self.assertEqual(finalize["mission_id"], "mission-1")
        self.assertEqual(finalize["envelope_hash"], "envelope-1")

        bridge.bootstrap_cancel(
            1,
            "nauvis",
            "player",
            "bootstrap-1",
        )
        cancel = json.loads(rcon.commands[-1].removeprefix("/fcbridge "))
        self.assertEqual(
            cancel["idempotency_key"],
            "bootstrap-cancel:bootstrap-1",
        )

        catalog = bridge.template_catalog()
        self.assertEqual(catalog["manifest_hash"], "templates-1")
        quote = bridge.layout_quote(
            layout_contract={"planner_version": "fresh-bootstrap-v1"}
        )
        self.assertEqual(quote["route_count"], 2)

    def test_reads_paginated_authoritative_rail_services(self):
        class RailRcon(FakeRcon):
            def execute(self, command):
                self.commands.append(command)
                payload = json.loads(command.removeprefix("/fcbridge "))
                if "cursor" not in payload:
                    return (
                        '{"ok":true,"rail_services":[{"id":"iron-shuttle",'
                        '"item":"iron-ore","delivery_count":2}],'
                        '"next_cursor":1}'
                    )
                return (
                    '{"ok":true,"rail_services":[{"id":"copper-shuttle",'
                    '"item":"copper-ore","delivery_count":3}]}'
                )

        rcon = RailRcon()
        services = FactorioBridge(rcon).rail_services(
            force="player",
            surface="nauvis",
            mission_id="mission-1",
        )
        self.assertEqual(
            [service["id"] for service in services],
            ["iron-shuttle", "copper-shuttle"],
        )
        for command in rcon.commands:
            payload = json.loads(command.removeprefix("/fcbridge "))
            self.assertEqual(payload["action"], "rail_services")
            self.assertEqual(payload["force"], "player")
            self.assertEqual(payload["surface"], "nauvis")
            self.assertEqual(payload["mission_id"], "mission-1")

    def test_stages_revision_bound_mission_envelope(self):
        class MissionRcon(FakeRcon):
            def execute(self, command):
                self.commands.append(command)
                return '{"ok":true,"status":"awaiting_approval"}'

        spec = MissionSpec(
            "mission-1",
            "Launch a rocket.",
            "Rocket",
            1,
            "player",
        )
        envelope = MissionEnvelope(
            "mission-1",
            1,
            "player",
            ("nauvis",),
            (
                {
                    "id": "zone-1",
                    "surface": "nauvis",
                    "left_top_x": -100,
                    "left_top_y": -100,
                    "right_bottom_x": 100,
                    "right_bottom_y": 100,
                },
            ),
            material_budget={"transport-belt": 1000},
            power_budget_kw=10000,
            area_budget_tiles=40000,
        )
        mission = MissionState(
            spec,
            envelope,
            (
                MissionStage(
                    "stage-1",
                    "mission-1",
                    1,
                    "construction",
                    "Build starter science.",
                ),
            ),
        )
        rcon = MissionRcon()
        FactorioBridge(rcon).stage_mission(mission)
        payload = json.loads(rcon.commands[0].removeprefix("/fcbridge "))
        self.assertEqual(payload["action"], "stage_mission")
        self.assertEqual(
            payload["mission"]["envelope"]["envelope_hash"],
            envelope.envelope_hash,
        )
        self.assertIn(envelope.envelope_hash, payload["idempotency_key"])

    def test_stages_campaign_assets_with_the_mission_revision(self):
        class MissionRcon(FakeRcon):
            def execute(self, command):
                self.commands.append(command)
                return '{"ok":true,"status":"awaiting_approval"}'

        profile = CatalogProfile(
            "base-1.0-normal",
            "1.0.0",
            "2.0.77",
            "normal",
            (),
        )
        template = ModuleTemplate(
            "module-production-32-v1",
            1,
            "production",
            32,
            32,
            2,
            (),
            (),
        )
        mission = MissionState(
            MissionSpec(
                "campaign",
                "Build everything.",
                "Campaign",
                1,
                "player",
            ),
            MissionEnvelope(
                "campaign",
                1,
                "player",
                ("nauvis",),
                (),
            ),
        )
        rcon = MissionRcon()
        FactorioBridge(rcon).stage_mission(
            mission,
            catalog_profile=profile,
            module_templates=(template,),
        )
        payload = json.loads(rcon.commands[0].removeprefix("/fcbridge "))
        self.assertEqual(
            payload["catalog_profile"]["manifest_hash"],
            profile.manifest_hash,
        )
        self.assertEqual(
            payload["module_templates"][0]["id"],
            template.id,
        )


if __name__ == "__main__":
    unittest.main()
