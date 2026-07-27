from pathlib import Path
import json
import re
import unittest


CONTROL = Path("mods/factorio-companion_1.0.0/control.lua").read_text(encoding="utf-8")
PRODUCTION_MOD_LIST = json.loads(Path("mods/mod-list.json").read_text(encoding="utf-8"))


class LuaStaticTests(unittest.TestCase):
    def test_control_chunk_keeps_headroom_below_lua_local_limit(self):
        local_bindings = 0
        for line in CONTROL.splitlines():
            if re.match(r"^local function\s+[A-Za-z_][A-Za-z0-9_]*", line):
                local_bindings += 1
                continue
            declaration = re.match(r"^local\s+([^=]+?)(?:\s*=|$)", line)
            if declaration is None:
                continue
            names = [
                name.strip()
                for name in declaration.group(1).split(",")
            ]
            if names and all(
                re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name)
                for name in names
            ):
                local_bindings += len(names)
        self.assertLessEqual(local_bindings, 190)

    def test_registers_player_and_bridge_commands(self):
        self.assertIn('COMMAND_NAME = "fc"', CONTROL)
        self.assertIn('BRIDGE_COMMAND_NAME = "fcbridge"', CONTROL)
        self.assertIn("commands.add_command", CONTROL)

    def test_bridge_is_rcon_only(self):
        self.assertIn("command.player_index ~= nil", CONTROL)
        self.assertIn("only available through RCON", CONTROL)

    def test_legacy_preview_executor_creates_ghosts_and_tags(self):
        self.assertIn('name = "entity-ghost"', CONTROL)
        self.assertIn('name = "tile-ghost"', CONTROL)
        self.assertIn("add_chart_tag", CONTROL)
        self.assertNotIn('name = "assembling-machine-1"', CONTROL)

    def test_task_and_worker_actions_are_exposed(self):
        self.assertIn('"upsert_task"', CONTROL)
        self.assertIn('"worker_step"', CONTROL)
        self.assertIn('action == "tasks"', CONTROL)
        self.assertIn("worker_build_entity", CONTROL)

    def test_worker_requires_approval_and_materials(self):
        self.assertIn('task.status ~= "active" and task.status ~= "working"', CONTROL)
        self.assertIn("worker is missing", CONTROL)
        self.assertIn("companion supply chests", CONTROL)

    def test_crafting_is_time_gated(self):
        self.assertIn("record.crafting", CONTROL)
        self.assertIn("finish_tick", CONTROL)

    def test_supply_chest_registration_requires_selection(self):
        self.assertIn("Select a chest first", CONTROL)
        self.assertIn("defines.inventory.chest", CONTROL)

    def test_protocol_v2_is_durable_and_idempotent(self):
        self.assertIn('action == "ack"', CONTROL)
        self.assertIn("state.executed_actions", CONTROL)
        self.assertIn("idempotency_key", CONTROL)
        self.assertIn("revision_hash", CONTROL)
        self.assertIn("approved_revision_hash", CONTROL)

    def test_private_render_previews_and_panel_are_present(self):
        self.assertIn("rendering.draw_sprite", CONTROL)
        self.assertIn("players = {player}", CONTROL)
        self.assertIn('GUI_FRAME = "fc_companion_frame"', CONTROL)
        self.assertIn("on_gui_click", CONTROL)

    def test_plan_validation_checks_mutual_planned_collisions(self):
        self.assertIn("mission_api.planned_collision_box", CONTROL)
        self.assertIn("mission_api.planned_collision_layers", CONTROL)
        self.assertIn("mission_api.planned_entities_collide", CONTROL)
        self.assertIn("mission_api.planned_collision_record", CONTROL)
        self.assertIn("local bucket_size = 8", CONTROL)
        self.assertIn("planned collision between", CONTROL)

    def test_worker_withdrawal_preflights_capacity_and_rolls_back(self):
        self.assertIn("get_insertable_count", CONTROL)
        self.assertIn("entry.inventory.insert", CONTROL)
        self.assertIn("release_task_reservation", CONTROL)
        self.assertIn(
            "total_supply_items(task.force, task.surface, nil)",
            CONTROL,
        )

    def test_worker_reaches_supply_aggregation_origin_before_withdrawal(self):
        start = CONTROL.index("if not package.batch_supplied then")
        end = CONTROL.index("local ok_supply, supply_error", start)
        supply_trip = CONTROL[start:end]
        self.assertIn(
            "distance(worker.position, origin) > WORKER_SUPPLY_ARRIVAL_DISTANCE",
            supply_trip,
        )
        self.assertNotIn(
            "distance(worker.position, origin) > WORKER_REACH_DISTANCE",
            supply_trip,
        )
        self.assertIn("WORKER_REACH_DISTANCE - 2", CONTROL)
        self.assertIn("local WORKER_SUPPLY_ARRIVAL_DISTANCE = 2.5", CONTROL)
        self.assertIn("mission_api.finish_worker_movement", supply_trip)
        self.assertIn("source_positions[first].x + source_positions[second].x", CONTROL)

    def test_richer_observations_and_catalog_are_exposed(self):
        self.assertIn('action == "observe"', CONTROL)
        self.assertIn('action == "catalog"', CONTROL)
        self.assertIn("get_item_production_statistics", CONTROL)
        self.assertIn("crafting_categories", CONTROL)
        self.assertIn("offshore_pump_placements", CONTROL)
        self.assertIn('name = "offshore-pump"', CONTROL)
        self.assertIn('action == "create_resources"', CONTROL)
        self.assertIn("#positions > 64", CONTROL)
        self.assertIn("water_rows = water_rows", CONTROL)
        self.assertIn("water_coverage_complete", CONTROL)

    def test_fluid_routes_are_authoritatively_verified(self):
        self.assertIn('"fluid-chemistry-outputs"', CONTROL)
        self.assertIn("contracts.fluid_routes", CONTROL)
        self.assertIn("approved fluid routes mix", CONTROL)
        self.assertIn("pipe networks touch", CONTROL)
        self.assertIn('previous_entity_name == "pipe-to-ground"', CONTROL)
        self.assertIn("has disconnected pipe actions", CONTROL)
        self.assertIn("local pipe_closed", CONTROL)
        self.assertIn("local other_closed", CONTROL)

    def test_underground_belts_preserve_endpoint_type_and_flow_continuity(self):
        self.assertGreaterEqual(
            CONTROL.count("type = action.belt_to_ground_type"),
            2,
        )
        self.assertIn("type = payload.belt_to_ground_type", CONTROL)
        self.assertIn("type = ghost.belt_to_ground_type", CONTROL)
        self.assertIn(
            'current.belt_to_ground_type == "input"',
            CONTROL,
        )
        self.assertIn(
            'following.belt_to_ground_type == "output"',
            CONTROL,
        )
        self.assertIn("has an invalid underground-belt pair", CONTROL)
        self.assertIn(
            "planned_belt_to_ground_type = payload.belt_to_ground_type",
            CONTROL,
        )

    def test_rocket_launch_is_identity_bound_and_verified(self):
        self.assertIn("mission_api.worker_launch_rocket", CONTROL)
        self.assertIn("approved rocket silo identity changed", CONTROL)
        self.assertIn('domain == "rocket-launch"', CONTROL)
        self.assertIn("force.rockets_launched", CONTROL)
        self.assertIn('register_rocket_event("on_rocket_launched"', CONTROL)

    def test_rocket_construction_tracks_authoritative_parts_and_blockers(self):
        self.assertIn('domain == "rocket-construction"', CONTROL)
        self.assertIn("verification.rocket_silo_unit_number", CONTROL)
        self.assertIn("verification.rocket_parts_completed", CONTROL)
        self.assertIn("verification.rocket_ready", CONTROL)
        self.assertIn("return silo.rocket", CONTROL)
        self.assertIn("silo is starved for ingredients", CONTROL)
        self.assertIn("depleted endpoints=", CONTROL)

    def test_rail_services_are_identity_bound_and_delivery_verified(self):
        self.assertIn("mission_api.worker_fuel_train", CONTROL)
        self.assertIn("mission_api.worker_configure_train", CONTROL)
        self.assertIn("mission_api.rail_carriage_action_valid", CONTROL)
        self.assertIn('domain == "rail-deliveries"', CONTROL)
        self.assertIn('action == "rail_services"', CONTROL)
        self.assertIn("state.rail_services", CONTROL)
        self.assertIn("state.rail_deliveries", CONTROL)
        self.assertIn("on_train_changed_state", CONTROL)
        self.assertIn("approved rail schedule changed", CONTROL)
        self.assertIn("service.expected_cargo_wagons", CONTROL)
        self.assertIn("approved rail service composition changed", CONTROL)
        self.assertIn("verified two deliveries per rail service", CONTROL)

    def test_schema_six_missions_endpoints_and_package_execution_are_present(self):
        self.assertIn("local SCHEMA_VERSION = 6", CONTROL)
        self.assertIn("local MAX_SITE_CONTEXT_ENTITIES = 20000", CONTROL)
        self.assertIn("local MAX_PLAN_GHOSTS = 5000", CONTROL)
        self.assertIn("local function validate_input_egress", CONTROL)
        self.assertIn(
            '"input endpoint inserter egress is blocked"',
            CONTROL,
        )
        self.assertIn(
            '"input endpoint belt egress is blocked"',
            CONTROL,
        )
        self.assertIn(
            "local MAX_SITE_CONTEXT_RESOURCE_SAMPLES_PER_NAME = 256",
            CONTROL,
        )
        self.assertIn("blockers_truncated = blocker_total > #blockers", CONTROL)
        self.assertIn("resource_samples_truncated_by_name", CONTROL)
        self.assertIn("force.set_cease_fire(enemy, true)", CONTROL)
        self.assertIn("enemy.set_cease_fire(force, true)", CONTROL)
        self.assertIn('action == "inputs"', CONTROL)
        self.assertIn('action == "fluid_inputs"', CONTROL)
        self.assertIn("state.fluid_endpoints", CONTROL)
        self.assertIn("state.fluid_rate_allocations", CONTROL)
        self.assertIn("mission_api.store_fluid_endpoint", CONTROL)
        self.assertIn('if action == "fluid" then', CONTROL)
        self.assertIn('action == "site_context"', CONTROL)
        self.assertIn('action == "work_package_step"', CONTROL)
        self.assertIn("surface.request_path", CONTROL)
        self.assertIn("on_script_path_request_finished", CONTROL)
        self.assertIn("verification deadline:", CONTROL)
        self.assertIn("state.executed_actions[action_key]", CONTROL)
        self.assertIn("waiting_dependency", CONTROL)
        self.assertIn("samples_by_item", CONTROL)
        self.assertIn('return "continue", "verified powered mining cells', CONTROL)
        self.assertIn("local cutoff_tick = game.tick - window_ticks", CONTROL)
        self.assertIn("worker_id = record.id", CONTROL)
        self.assertIn("queued behind overlapping reservation", CONTROL)
        self.assertIn('action == "technologies"', CONTROL)
        self.assertIn('action == "capabilities"', CONTROL)
        self.assertIn('action == "stage_mission"', CONTROL)
        self.assertIn('action == "mission_step"', CONTROL)
        self.assertIn('action == "queue_research"', CONTROL)
        self.assertIn("state.mission_grants", CONTROL)
        self.assertIn("state.input_rate_allocations", CONTROL)
        self.assertIn("mission input capacity exceeded", CONTROL)
        self.assertIn("release_input_allocations", CONTROL)
        self.assertIn("release_unstarted_input_allocations", CONTROL)
        self.assertIn("pause_completed_batch_production", CONTROL)
        self.assertIn("pause_and_release_inputs_on_complete", CONTROL)
        self.assertIn("entity.active = false", CONTROL)
        self.assertIn("force.add_research", CONTROL)
        self.assertGreaterEqual(CONTROL.count("validate_execution_preconditions("), 3)

    def test_synthetic_approval_is_fixture_gated(self):
        self.assertIn('script.active_mods["factorio-companion-test-helper"]', CONTROL)
        self.assertIn("synthetic approval is disabled without the test-helper mod", CONTROL)
        self.assertIn("fixture mutation is disabled without the test-helper mod", CONTROL)
        self.assertIn("fixture cancellation is disabled without the test-helper mod", CONTROL)
        self.assertIn('action == "prepare_campaign_area"', CONTROL)
        self.assertIn('action == "instant_complete"', CONTROL)
        self.assertIn('action == "instant_verify"', CONTROL)
        self.assertIn("verification.fixture_fast_forward = true", CONTROL)
        self.assertIn('action == "complete_mission_research"', CONTROL)
        enabled = {
            mod["name"]
            for mod in PRODUCTION_MOD_LIST["mods"]
            if mod.get("enabled")
        }
        self.assertNotIn("factorio-companion-test-helper", enabled)


if __name__ == "__main__":
    unittest.main()
