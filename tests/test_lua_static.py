from pathlib import Path
import json
import re
import unittest


MOD_ROOT = Path("mods/factorio-companion_1.0.0")
CONTROL_ROOT = (MOD_ROOT / "control.lua").read_text(encoding="utf-8")
CONTROL = CONTROL_ROOT + "\n" + "\n".join(
    (MOD_ROOT / (module.replace(".", "/") + ".lua")).read_text(
        encoding="utf-8"
    )
    for module in re.findall(r'require\("([^"]+)"\)', CONTROL_ROOT)
)
CONTROL += "\n" + (MOD_ROOT / "fc" / "state_repository.lua").read_text(
    encoding="utf-8"
)
PRODUCTION_FIXTURE = Path(
    "mods/factorio-companion-test-helper_1.0.0/fixture.lua"
).read_text(encoding="utf-8")
PRODUCTION_MOD_LIST = json.loads(Path("mods/mod-list.json").read_text(encoding="utf-8"))


class LuaStaticTests(unittest.TestCase):
    def assert_bridge_operation(self, name):
        self.assertRegex(
            CONTROL,
            rf'register_bridge_operation\(\s*"{re.escape(name)}"',
        )

    def test_production_fixture_cannot_be_interrupted_by_enemy_attacks(self):
        self.assertIn(
            "game.map_settings.pollution.enabled = false",
            PRODUCTION_FIXTURE,
        )
        self.assertIn(
            "force.set_cease_fire(enemy, true)",
            PRODUCTION_FIXTURE,
        )
        self.assertIn(
            "enemy.set_cease_fire(force, true)",
            PRODUCTION_FIXTURE,
        )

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
        self.assert_bridge_operation("tasks")
        self.assertIn("worker_build_entity", CONTROL)

    def test_worker_requires_approval_and_materials(self):
        self.assertIn('task.status ~= "active" and task.status ~= "working"', CONTROL)
        self.assertIn("worker is missing", CONTROL)
        self.assertIn("companion supply chests", CONTROL)
        self.assertIn(
            "mission_api.entity_direction_matches",
            CONTROL,
        )
        self.assertIn('"generator"', CONTROL)
        self.assertIn("entity.direction % 8 == expected % 8", CONTROL)
        self.assertIn("mission_api.apply_approved_inserter_filter", CONTROL)
        self.assertIn('entity.inserter_filter_mode = "whitelist"', CONTROL)
        self.assertIn("entity.set_filter(1, filter_item)", CONTROL)
        self.assertIn("entity.use_filters = true", CONTROL)
        self.assertIn("has an inactive or incorrect item filter", CONTROL)
        self.assertIn("carries off-contract", CONTROL)
        self.assertIn("expected_item", CONTROL)
        self.assertIn("contaminated_items", CONTROL)
        self.assertIn("science_delivery_started_tick", CONTROL)
        self.assertIn("science delivery deadline:", CONTROL)

    def test_fluid_flows_require_connected_isolated_pipe_graphs(self):
        self.assertIn(
            "mission_api.validate_planned_fluid_flow",
            CONTROL,
        )
        self.assertIn(
            "mission_api.planned_pipe_nodes_connected",
            CONTROL,
        )
        self.assertIn(
            "has disconnected pipe action",
            CONTROL,
        )
        self.assertIn(
            "pipe networks touch",
            CONTROL,
        )

    def test_crafting_is_time_gated(self):
        self.assertIn("record.crafting", CONTROL)
        self.assertIn("finish_tick", CONTROL)

    def test_completed_bootstrap_state_is_monotonic(self):
        start = CONTROL.index(
            "local bootstrap_phase = trim(action_payload.bootstrap_phase)"
        )
        end = CONTROL.index("state.executed_actions[action_key]", start)
        update = CONTROL[start:end]
        for phase in ("survey", "starter", "power", "plates"):
            self.assertIn(f'bootstrap_phase == "{phase}"', update)
        self.assertIn(
            'if is_bootstrap_phase and bootstrap.status ~= "complete" then',
            update,
        )
        self.assertIn(
            'if bootstrap.status ~= "complete" then',
            update,
        )

    def test_supply_chest_registration_requires_selection(self):
        self.assertIn("Select a chest first", CONTROL)
        self.assertIn("defines.inventory.chest", CONTROL)

    def test_protocol_v2_is_durable_and_idempotent(self):
        self.assertIn(
            'register_bridge_operation("ack", "mutation", "read", bridge_ack)',
            CONTROL,
        )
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
        self.assertIn(
            "WORKER_REACH_DISTANCE - WORKER_SUPPLY_ARRIVAL_DISTANCE - 0.5",
            CONTROL,
        )
        supply_origin = CONTROL[
            CONTROL.index("function worker_supply_origin") :
            CONTROL.index("function worker_logistic_network")
        ]
        self.assertIn(
            "WORKER_REACH_DISTANCE - WORKER_SUPPLY_ARRIVAL_DISTANCE - 0.5",
            supply_origin,
        )
        self.assertIn("WORKER_SUPPLY_ARRIVAL_DISTANCE = 2.5", CONTROL)
        self.assertIn("mission_api.finish_worker_movement", supply_trip)
        self.assertIn("source_positions[first].x + source_positions[second].x", CONTROL)
        self.assertIn(
            "worker_supply_origin(task, surface, needed_items, worker)",
            supply_trip,
        )
        self.assertIn(
            "distance(candidate, worker.position) <= 0.1",
            CONTROL,
        )
        self.assertIn(
            "mission_api.worker_position_is_stable",
            CONTROL[
                CONTROL.index("function worker_supply_origin") :
                CONTROL.index("function worker_logistic_network")
            ],
        )

    def test_worker_keeps_walking_while_a_physical_path_is_pending(self):
        request_start = CONTROL.index("function request_worker_path")
        request_end = CONTROL.index(
            "function worker_retry_destination",
            request_start,
        )
        request_path = CONTROL[request_start:request_end]
        self.assertIn("surface.request_path", request_path)
        self.assertIn('record.path_status = "pending"', request_path)
        self.assertIn("walking = true", request_path)
        self.assertIn(
            "direction_toward(entity.position, destination)",
            request_path,
        )
        self.assertIn("radius = 0.25", request_path)
        self.assertIn("path_resolution_modifier = 1", request_path)
        self.assertIn("max_gap_size = 0", request_path)

        pending_start = CONTROL.index(
            'if record.path_status == "pending" then',
        )
        pending_end = CONTROL.index(
            'elseif record.path_status == "ready"',
            pending_start,
        )
        pending_path = CONTROL[pending_start:pending_end]
        self.assertIn("walking = true", pending_path)
        self.assertIn(
            "direction_toward(entity.position, destination)",
            pending_path,
        )
        self.assertIn(
            "300 * math.max(1, tonumber(game.speed) or 1)",
            pending_path,
        )
        self.assertIn('"path request timed out twice"', pending_path)

    def test_worker_approaches_from_its_current_side_first(self):
        start = CONTROL.index(
            "mission_api.worker_approach_positions = function"
        )
        end = CONTROL.index(
            "mission_api.worker_blocks_build_site = function",
            start,
        )
        approaches = CONTROL[start:end]
        sorter = approaches[approaches.index("table.sort(candidates") :]
        self.assertLess(
            sorter.index("distance(worker.position, left)"),
            sorter.index("distance(reference, left)"),
        )
        self.assertIn(
            "minimum_separation = math.max(2, outer_radius / 2)",
            approaches,
        )
        self.assertIn("if #result >= 12 then", approaches)

    def test_distinct_worker_approaches_do_not_spend_the_repath_retry(self):
        start = CONTROL.index("function set_worker_destination")
        end = CONTROL.index(
            "mission_api.finish_worker_movement = function",
            start,
        )
        destination = CONTROL[start:end]
        alternate = destination.index(
            "if record.path_uses_approach_alternates then"
        )
        repath = destination.index(
            "if (record.repath_count or 0) < 1 then"
        )
        self.assertLess(alternate, repath)
        self.assertIn(
            "return request_worker_path(record, entity, alternate)",
            destination,
        )

    def test_fixture_can_retry_only_a_stale_worker_path(self):
        self.assertIn('action == "repair_stale_worker_path"', CONTROL)
        self.assertIn(
            'error = "task is not blocked by a stale worker path"',
            CONTROL,
        )
        self.assertIn('record.path_status = "complete"', CONTROL)

    def test_fixture_can_relocate_only_a_sealed_diagnostic_worker(self):
        self.assertIn(
            'action == "repair_sealed_worker_access"',
            CONTROL,
        )
        self.assertIn(
            'error = "task is not blocked by sealed worker access"',
            CONTROL,
        )
        self.assertIn("blocked_worker.teleport(approach, surface)", CONTROL)
        self.assertIn(
            'task.progress_note = "fixture relocated worker across obsolete sealed infrastructure"',
            CONTROL,
        )

    def test_fixture_can_migrate_only_legacy_sealed_input_endpoints(self):
        self.assertIn(
            'action == "repair_sealed_input_endpoints"',
            CONTROL,
        )
        self.assertIn(
            "sealed-input repair refuses an endpoint with an egress contract",
            CONTROL,
        )
        self.assertIn(
            "replacement chest could not preserve all endpoint items",
            CONTROL,
        )
        self.assertIn(
            "record.endpoint.unit_number = replacement.unit_number",
            CONTROL,
        )

    def test_fixture_expansion_can_preserve_authoritative_inputs(self):
        self.assertIn("if spec.preserve_inputs ~= true then", CONTROL)
        self.assertIn(
            "preserved_inputs = spec.preserve_inputs == true",
            CONTROL,
        )

    def test_input_availability_includes_the_physical_egress_contract(self):
        self.assertIn("summary.egress_available = egress_available", CONTROL)
        self.assertIn(
            "egress_available and math.max(0, capacity - allocated) or 0",
            CONTROL,
        )

    def test_build_can_defer_recipe_until_commissioning(self):
        self.assertIn("action.defer_recipe ~= true", CONTROL)
        self.assertIn('elseif action_type == "set_recipe" then', CONTROL)

    def test_fixture_can_drain_only_a_stale_intermediate_flow(self):
        self.assertIn(
            'action == "repair_stale_intermediate_flow"',
            CONTROL,
        )
        self.assertIn(
            "state.fixture_intermediate_flow_repairs",
            CONTROL,
        )
        self.assertIn(
            "mission_api.tick_fixture_intermediate_flow_repairs",
            CONTROL,
        )
        tick_start = CONTROL.index(
            "mission_api.tick_fixture_intermediate_flow_repairs = function"
        )
        tick_end = CONTROL.index(
            "mission_api.tick_fixture_rail_feeder_repairs = function",
            tick_start,
        )
        self.assertIn(
            "mission_api.test_helper_enabled()",
            CONTROL[tick_start:tick_end],
        )

    def test_worker_reaches_the_safe_tile_before_stopping_on_belts(self):
        movement_start = CONTROL.index("function tick_worker_movement")
        movement_end = CONTROL.index(
            "function handle_path_request_finished",
            movement_start,
        )
        movement = CONTROL[movement_start:movement_end]
        self.assertIn(
            "math.max(\n"
            "            0.2,\n"
            "            running_speed * speed_multiplier * 1.1\n"
            "          )",
            movement,
        )

    def test_worker_revalidates_cached_positions_during_concurrent_builds(self):
        stable_start = CONTROL.index(
            "mission_api.worker_position_is_stable = function"
        )
        stable_end = CONTROL.index(
            "mission_api.worker_stand_position = function",
            stable_start,
        )
        stable_position = CONTROL[stable_start:stable_end]
        self.assertIn("radius = 1", stable_position)
        package_start = CONTROL.index("function bridge_work_package_step")
        package_end = CONTROL.index("function bridge_secret", package_start)
        package_step = CONTROL[package_start:package_end]
        self.assertGreaterEqual(
            package_step.count(
                "not mission_api.worker_position_is_stable("
            ),
            2,
        )
        self.assertIn("record.approach_action_key == approach_key", package_step)
        self.assertIn("record.stand_action_key == stand_key", package_step)

    def test_completed_package_worker_is_physically_redirected_from_builds(self):
        start = CONTROL.index("function worker_build_entity")
        end = CONTROL.index(
            "mission_api.worker_position_is_stable = function",
            start,
        )
        build = CONTROL[start:end]
        self.assertIn(
            'candidate_package.status == "complete"',
            build,
        )
        self.assertIn(
            "mission_api.worker_approach_positions(",
            build,
        )
        self.assertIn(
            "set_worker_destination(",
            build,
        )
        self.assertIn(
            '"redirecting a completed package worker clear of "',
            build,
        )
        self.assertNotIn(".teleport(", build)

    def test_belt_builds_and_transfers_may_use_walkable_belt_approaches(self):
        stable_start = CONTROL.index(
            "mission_api.worker_position_is_stable = function"
        )
        stable_end = CONTROL.index(
            "mission_api.worker_stand_position = function",
            stable_start,
        )
        stable_position = CONTROL[stable_start:stable_end]
        self.assertIn("if allow_belts == true then", stable_position)

        package_start = CONTROL.index("function bridge_work_package_step")
        package_end = CONTROL.index("function bridge_secret", package_start)
        package_step = CONTROL[package_start:package_end]
        self.assertIn("local allow_belt_approach =", package_step)
        self.assertIn(
            'action_type == "transfer_inventory"',
            package_step,
        )
        self.assertIn(
            "worker_origin(task, surface),\n"
            "        allow_belt_approach",
            package_step,
        )

    def test_worker_standoff_stays_outside_the_build_footprint(self):
        start = CONTROL.index("mission_api.worker_stand_position = function")
        end = CONTROL.index(
            "mission_api.worker_approach_positions = function",
            start,
        )
        standoff = CONTROL[start:end]
        self.assertIn("offset_distance >= stand_distance", standoff)
        self.assertIn(
            "distance(fallback, build_position) >= stand_distance",
            standoff,
        )
        package_start = CONTROL.index("function bridge_work_package_step")
        package_end = CONTROL.index("function bridge_secret", package_start)
        package_step = CONTROL[package_start:package_end]
        self.assertIn(
            "distance(worker.position, stand_position) > 0.5",
            package_step,
        )

    def test_plan_validation_ignores_movable_workers_but_not_obstructions(self):
        start = CONTROL.index("function can_place_entity_ghost")
        end = CONTROL.index("clear_plan_preview = function", start)
        validation = CONTROL[start:end]
        self.assertIn(
            "build_check_type = defines.build_check_type.manual_ghost",
            validation,
        )

    def test_richer_observations_and_catalog_are_exposed(self):
        self.assert_bridge_operation("observe")
        self.assert_bridge_operation("catalog")
        self.assertIn("get_item_production_statistics", CONTROL)
        self.assertIn("crafting_categories", CONTROL)
        self.assertIn("offshore_pump_placements", CONTROL)
        self.assertIn('name = "offshore-pump"', CONTROL)
        self.assertIn('action == "create_resources"', CONTROL)
        self.assertIn("#positions > 64", CONTROL)
        self.assertIn("water_rows = water_rows", CONTROL)
        self.assertIn("water_coverage_complete", CONTROL)
        self.assertIn("prototype.get_supply_area_distance()", CONTROL)
        self.assertIn("prototype.get_max_wire_distance()", CONTROL)
        self.assertIn("prototype.get_inserter_rotation_speed()", CONTROL)
        self.assertIn("prototype.get_inserter_extension_speed()", CONTROL)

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
        self.assertIn("ledger.observed_force_rockets_launched", CONTROL)
        self.assertIn("ledger.final_launch_tick = game.tick", CONTROL)

    def test_rocket_construction_tracks_authoritative_parts_and_blockers(self):
        self.assertIn('domain == "rocket-construction"', CONTROL)
        self.assertIn("verification.rocket_silo_unit_number", CONTROL)
        self.assertIn("verification.rocket_parts_completed", CONTROL)
        self.assertIn("verification.rocket_ready", CONTROL)
        self.assertIn("return silo.rocket", CONTROL)
        self.assertIn("silo is starved for ingredients", CONTROL)
        self.assertIn("depleted endpoints=", CONTROL)

    def test_verification_counts_no_fuel_as_starvation(self):
        self.assertIn(
            "entity.status == defines.entity_status.no_fuel or",
            CONTROL,
        )

    def test_fixture_material_diagnostics_include_filterable_belts(self):
        self.assertIn("local belts = {}", CONTROL)
        self.assertIn("spec.belt_block_id == nil", CONTROL)
        self.assertIn('entity.type == "underground-belt" and', CONTROL)
        self.assertIn("entity.belt_to_ground_type or nil", CONTROL)
        self.assertIn("belts = belts", CONTROL)

    def test_rail_services_are_identity_bound_and_delivery_verified(self):
        self.assertIn("mission_api.worker_fuel_train", CONTROL)
        self.assertIn("mission_api.worker_configure_train", CONTROL)
        self.assertIn("mission_api.rail_carriage_action_valid", CONTROL)
        self.assertIn('domain == "rail-deliveries"', CONTROL)
        self.assert_bridge_operation("rail_services")
        self.assertIn("state.rail_services", CONTROL)
        self.assertIn("state.rail_deliveries", CONTROL)
        self.assertIn(
            "previous_train = mission_api.train_by_id(",
            CONTROL,
        )
        self.assertIn(
            'action == "repair_stale_rail_service_binding"',
            CONTROL,
        )
        self.assertIn(
            'task.progress_note = "fixture cleared rolled-back rail service bindings"',
            CONTROL,
        )
        self.assertIn("on_train_changed_state", CONTROL)
        self.assertIn("approved rail schedule changed", CONTROL)
        self.assertIn("service.expected_cargo_wagons", CONTROL)
        self.assertIn("approved rail service composition changed", CONTROL)
        self.assertIn("verified two deliveries per rail service", CONTROL)
        self.assertIn('loading_wait_condition ~= "item_count"', CONTROL)
        self.assertIn("mission_api.make_rail_wait_condition", CONTROL)
        self.assertIn('comparator = ">="', CONTROL)
        self.assertIn(
            '(signal_type == "" or signal_type == "item")',
            CONTROL,
        )
        self.assertIn("service.loading_item_count", CONTROL)
        self.assertIn("mission_api.rail_wait_condition_matches", CONTROL)
        self.assertIn('action == "repair_rail_wait_conditions"', CONTROL)
        self.assertIn(
            'local loading_wait_condition = "item_count"',
            CONTROL,
        )
        self.assertIn(
            "(tonumber(service.target_rate_per_minute) or 0) * 2",
            CONTROL,
        )
        self.assertIn(
            "mission_api.tick_fixture_rail_feeder_repairs",
            CONTROL,
        )

    def test_power_poles_use_approved_explicit_copper_connections(self):
        self.assertIn("copper_connection_count = copper_connection_count", CONTROL)
        self.assertIn("mission_api.connect_approved_power_parent", CONTROL)
        self.assertIn("payload.power_parent_position", CONTROL)
        self.assertIn("payload.power_parent_action_id", CONTROL)
        self.assertIn("child_connector.disconnect_from", CONTROL)
        self.assertIn("child_connector.connect_to", CONTROL)
        self.assertIn(
            "is missing its approved electric-pole connection",
            CONTROL,
        )
        self.assertIn('action == "repair_stale_power_networks"', CONTROL)
        self.assertIn('action == "repair_stale_output_buffers"', CONTROL)
        self.assertIn(
            'action == "retry_stale_verification_window"',
            CONTROL,
        )
        self.assertIn('action == "repair_stale_batch_supplies"', CONTROL)
        self.assertIn('action == "repair_inactive_flow_filters"', CONTROL)
        self.assertIn("fixture flow-filter repair requires a blocked task", CONTROL)
        self.assertIn('action == "rollback_started_fixture_stage"', CONTROL)
        self.assertIn("reset.rolled_back_actions = committed_count", CONTROL)
        self.assertIn("state.rail_services[service_id] = nil", CONTROL)
        self.assertIn("state.rail_deliveries[service_id] = nil", CONTROL)
        self.assertIn("rollback_destroy_priority", CONTROL)
        self.assertIn(
            'tostring(planned.type or "") == "fuel_train"',
            CONTROL,
        )
        self.assertIn(
            "refund_counts[item] = (refund_counts[item] or 0) + count",
            CONTROL,
        )
        self.assertIn("rail_carriages_by_service", CONTROL)
        self.assertIn(
            "mission_api.train_by_id(\n          surface,\n          force,\n"
            "          service.train_id",
            CONTROL,
        )
        self.assertIn('action == "remove_orphan_fixture_rails"', CONTROL)
        self.assertIn(
            "fixture orphan-rail cleanup refuses occupied track",
            CONTROL,
        )
        self.assertIn(
            'action == "rewind_unproductive_fixture_research"',
            CONTROL,
        )
        self.assertIn(
            "fixture research rewind refuses productive research",
            CONTROL,
        )
        self.assertIn("force.research_queue = {}", CONTROL)
        self.assertIn('action == "clear_fixture_research_cache"', CONTROL)
        self.assertIn(
            "fixture research cache cleanup refuses a live research queue",
            CONTROL,
        )
        self.assertIn('action == "expand_fixture_material_budget"', CONTROL)
        self.assertIn(
            "fixture budget expansion requires a canonical envelope hash",
            CONTROL,
        )
        self.assertIn('action == "clear_fixture_plan_cache"', CONTROL)
        self.assertIn("state.idempotency[plan_cache_key] = nil", CONTROL)
        self.assertIn('action == "reset_unstarted_blocked_stage"', CONTROL)
        self.assertIn("state.idempotency[reset_plan_cache_key] = nil", CONTROL)
        self.assertIn("response.burst_committed = committed_actions", CONTROL)
        self.assertIn('domain ~= "supply-stock"', CONTROL)
        self.assertIn('if domain == "supply-stock" then', CONTROL)

    def test_schema_one_context_state_and_package_execution_are_present(self):
        self.assertIn("repository.SCHEMA_VERSION = 1", CONTROL)
        self.assertIn('root_key = "factorio_companion"', CONTROL)
        self.assertIn('missions = "mission"', CONTROL)
        self.assertIn('plans = "planning"', CONTROL)
        self.assertIn('executions = "execution"', CONTROL)
        self.assertIn('input_endpoints = "world"', CONTROL)
        self.assertIn("repository.FRESH_SAVE_ERROR", CONTROL)
        self.assertIn("state.catalog_profiles", CONTROL)
        self.assertIn("state.catalog_ledgers", CONTROL)
        self.assertIn("state.architecture_quotes", CONTROL)
        self.assertIn("state.module_templates", CONTROL)
        self.assertIn("state.module_instances", CONTROL)
        self.assertIn("state.rail_networks", CONTROL)
        self.assertIn("mission_api.record_catalog_batch", CONTROL)
        self.assertIn("mission_api.record_prestock_catalog", CONTROL)
        self.assertIn("mission_api.stock_in_managed_buffers", CONTROL)
        self.assertIn('domain == "uranium-processing-stock"', CONTROL)
        self.assertIn("verification.uranium_stock_started_tick", CONTROL)
        self.assertIn("verification.stock_counts", CONTROL)
        self.assertIn("uranium stock deadline", CONTROL)
        self.assertIn("mission_api.catalog_behavior_verified", CONTROL)
        self.assertIn("mission_api.catalog_output_stock", CONTROL)
        self.assertIn(
            "catalog plan has no authoritative managed output buffers",
            CONTROL,
        )
        self.assertIn(
            "catalog managed stock for ",
            CONTROL,
        )
        self.assertIn("production_machines = production_machines", CONTROL)
        self.assertIn("approved_recipe = payload.recipe", CONTROL)
        self.assertIn("products_finished = tonumber(machine.products_finished)", CONTROL)
        self.assertIn("path_status = record.path_status", CONTROL)
        self.assertIn("path_requested_tick = record.path_requested_tick", CONTROL)
        self.assertIn("last_progress_tick = record.last_progress_tick", CONTROL)
        self.assertIn('tostring(stage.kind or "") == "linked_mission"', CONTROL)
        self.assertIn("MAX_SITE_CONTEXT_ENTITIES = 30000", CONTROL)
        self.assertIn("MAX_PLAN_GHOSTS = 16384", CONTROL)
        self.assertIn("function validate_input_egress", CONTROL)
        self.assertIn(
            '"input endpoint inserter egress is blocked"',
            CONTROL,
        )
        self.assertIn(
            '"input endpoint belt egress is blocked"',
            CONTROL,
        )
        self.assertIn(
            'source_mode == "local_output_buffer"',
            CONTROL,
        )
        self.assertIn(
            'source_mode == "managed_output_buffer"',
            CONTROL,
        )
        self.assertIn(
            '"local input mining drill does not feed the approved chest"',
            CONTROL,
        )
        self.assertIn(
            '"managed output inserter does not feed the approved chest"',
            CONTROL,
        )
        self.assertIn("action.destination_target_counts == true", CONTROL)
        self.assertIn(
            "target_count - destination.get_item_count(name)",
            CONTROL,
        )
        self.assertIn(
            'if unit_number == nil and entity_name == "" then',
            CONTROL,
        )
        self.assertIn('if entity_name ~= "" then', CONTROL)
        self.assertIn(
            "MAX_SITE_CONTEXT_RESOURCE_SAMPLES_PER_NAME = 512",
            CONTROL,
        )
        self.assertIn("blockers_truncated = blocker_total > #blockers", CONTROL)
        self.assertIn("resource_samples_truncated_by_name", CONTROL)
        self.assertIn("resource_patch_clusters", CONTROL)
        self.assertIn("gatherables = gatherables", CONTROL)
        self.assertIn("mission_api.worker_gather_resource", CONTROL)
        self.assertIn('action_type == "gather_resource"', CONTROL)
        self.assertIn('domain == "fish-gathering"', CONTROL)
        self.assertIn('action == "create_fish"', CONTROL)
        self.assertIn("gathering = true", CONTROL)
        self.assertIn("game.get_entity_by_unit_number", CONTROL)
        self.assertIn("force.set_cease_fire(enemy, true)", CONTROL)
        self.assertIn("enemy.set_cease_fire(force, true)", CONTROL)
        self.assert_bridge_operation("inputs")
        self.assert_bridge_operation("fluid_inputs")
        self.assertIn("state.fluid_endpoints", CONTROL)
        self.assertIn("state.fluid_rate_allocations", CONTROL)
        self.assertIn("mission_api.store_fluid_endpoint", CONTROL)
        self.assertIn("mission_api.worker_register_fluid", CONTROL)
        self.assertIn('action_type == "register_fluid"', CONTROL)
        self.assertIn('if action == "fluid" then', CONTROL)
        self.assert_bridge_operation("site_context")
        self.assertIn("prototype.mineable_properties", CONTROL)
        self.assertIn("mineable_products = mineable_products", CONTROL)
        self.assert_bridge_operation("work_package_step")
        self.assertIn("runtime_work_package_summary", CONTROL)
        self.assertIn("payload.runtime_summary == true", CONTROL)
        self.assertIn("payload.compact == true", CONTROL)
        self.assertIn("surface.request_path", CONTROL)
        self.assertIn("on_script_path_request_finished", CONTROL)
        self.assertIn("verification deadline:", CONTROL)
        self.assertIn("state.executed_actions[action_key]", CONTROL)
        self.assertIn("waiting_dependency", CONTROL)
        self.assertIn("samples_by_item", CONTROL)
        self.assertIn("package.worker_history = history", CONTROL)
        self.assertIn(
            "worker_history = package.worker_history or {}",
            CONTROL,
        )
        self.assertIn('return "continue", "verified powered mining cells', CONTROL)
        self.assertIn("local cutoff_tick = game.tick - window_ticks", CONTROL)
        self.assertIn("worker_id = record.id", CONTROL)
        self.assertIn("queued behind overlapping reservation", CONTROL)
        self.assert_bridge_operation("technologies")
        self.assert_bridge_operation("capabilities")
        self.assert_bridge_operation("stage_mission")
        self.assert_bridge_operation("mission_step")
        self.assert_bridge_operation("queue_research")
        self.assertIn("state.mission_grants", CONTROL)
        self.assertIn("state.input_rate_allocations", CONTROL)
        self.assertIn("mission input capacity exceeded", CONTROL)
        self.assertIn("release_input_allocations", CONTROL)
        self.assertIn("release_unstarted_input_allocations", CONTROL)
        self.assertIn("pause_completed_batch_production", CONTROL)
        self.assertIn("pause_and_release_inputs_on_complete", CONTROL)
        self.assertIn("entity.active = false", CONTROL)
        self.assertIn("force.add_research", CONTROL)
        self.assertIn('world_profiles = "world"', CONTROL)
        self.assertIn("state.survey_sectors", CONTROL)
        self.assertIn("state.resource_patches", CONTROL)
        self.assertIn("state.bootstrap_states", CONTROL)
        self.assert_bridge_operation("world_profile")
        self.assert_bridge_operation("world_survey")
        self.assert_bridge_operation("survey_sectors")
        self.assert_bridge_operation("resource_patches")
        self.assert_bridge_operation("begin_bootstrap")
        self.assert_bridge_operation("bootstrap_state")
        self.assert_bridge_operation("bootstrap_start")
        self.assert_bridge_operation("bootstrap_status")
        self.assert_bridge_operation("bootstrap_step")
        self.assertIn("mission_api.bridge_bootstrap_finalize", CONTROL)
        self.assertIn(
            "bootstrap requires construction commits from two workers",
            CONTROL,
        )
        self.assertIn('"bootstrap_complete"', CONTROL)
        self.assert_bridge_operation("bootstrap_cancel")
        self.assert_bridge_operation("template_catalog")
        self.assert_bridge_operation("layout_quote")
        self.assertIn('geometry_template_catalog = "planning"', CONTROL)
        self.assertIn("bootstrap.inventory_manifest_hash", CONTROL)
        self.assertIn("bootstrap.inventory_ledger", CONTROL)
        self.assertIn("bootstrap.action_progress", CONTROL)
        self.assertIn("bootstrap.phase_checkpoints", CONTROL)
        self.assertIn("bootstrap.verification_state", CONTROL)
        self.assertIn("mission_api.freeplay_created_items", CONTROL)
        self.assertIn(
            'remote.call("freeplay", "get_created_items")',
            CONTROL,
        )
        self.assertIn("mission_api.fresh_test_marker_enabled()", CONTROL)
        self.assertIn("mission_api.atomic_control_transfer", CONTROL)
        self.assertIn("mission_api.worker_survey_sector", CONTROL)
        self.assertIn("mission_api.worker_mine_entity", CONTROL)
        self.assertIn(
            "mission_api.planned_natural_clearance_valid",
            CONTROL,
        )
        self.assertIn(
            'if entity.type == "assembling-machine" then',
            CONTROL,
        )
        self.assertIn(
            "for _, ingredient in ipairs(recipe.ingredients or {})",
            CONTROL,
        )
        self.assertIn(
            "for _, product in ipairs(recipe.products or {})",
            CONTROL,
        )
        self.assertIn(
            "mission_api.plan_allows_natural_clearance",
            CONTROL,
        )
        self.assertIn(
            "validate_plan_placements(plan, true)",
            CONTROL,
        )
        self.assertIn(
            "local placement_errors = validate_plan_placements(plan)",
            CONTROL,
        )
        self.assertIn(
            "mission_api.bootstrap_character_mining_ticks",
            CONTROL,
        )
        self.assertIn("worker.mine_entity(target)", CONTROL)
        self.assertIn('"paced-character-fallback"', CONTROL)
        self.assertIn(
            "physical character mining made no progress",
            CONTROL,
        )
        self.assertIn("bootstrap.clear_wrecks", CONTROL)
        self.assertIn("action.remove_only == true", CONTROL)
        self.assertIn(
            "crash-site-spaceship-wreck-small-",
            CONTROL,
        )
        self.assertIn("resource_patch_bounds", CONTROL)
        self.assertIn("patch_transitions", CONTROL)
        self.assertIn("natural_targets", CONTROL)
        self.assertIn("natural_transitions", CONTROL)
        self.assertIn(
            "surveyed natural resource patch was exhausted",
            CONTROL,
        )
        self.assertIn(
            "mission_api.next_bootstrap_resource_target",
            CONTROL,
        )
        self.assertIn(
            "mission_api.bootstrap_resource_target_is_clear",
            CONTROL,
        )
        self.assertIn(
            'blocker.type ~= "character"',
            CONTROL,
        )
        worker_mining = CONTROL[
            CONTROL.index("mission_api.worker_mine_entity = function") :
            CONTROL.index("mission_api.credit_physical_craft_trigger")
        ]
        self.assertIn(
            'worker.mining_state = {mining = false}',
            worker_mining,
        )
        missing_resource_fallback = worker_mining.index(
            "if (target == nil or not target.valid) and\n"
            '    trim(action.resource) ~= "" then'
        )
        initial_target_validation = worker_mining.index(
            "if progress.started_tick == 0 then"
        )
        self.assertLess(
            missing_resource_fallback,
            initial_target_validation,
        )
        self.assertIn("worker.update_selected_entity(target.position)", CONTROL)
        self.assertIn("worker.selected = target", CONTROL)
        action_dispatch = CONTROL[
            CONTROL.index('local action_id = tostring(batch[package.current_action + 1])') :
            CONTROL.index("local ok_action", CONTROL.index(
                'local action_id = tostring(batch[package.current_action + 1])'
            ))
        ]
        self.assertIn(
            'mission_api.finish_worker_movement(record, worker, "working")',
            action_dispatch,
        )
        self.assertIn(
            'string.format("%.3f:%.3f", destination.x, destination.y)',
            action_dispatch,
        )
        self.assertIn(
            "mission_api.credit_physical_craft_trigger",
            CONTROL,
        )
        self.assertIn(
            'tostring(trigger.type or "") == "craft-item"',
            CONTROL,
        )
        self.assertIn("mission_api.worker_hand_craft", CONTROL)
        self.assertIn("mission_api.worker_transfer_inventory", CONTROL)
        self.assertIn('elseif action_type == "move_to" then', CONTROL)
        self.assertIn(
            'action_type == "move_to" then\n    required_reach = 1',
            CONTROL,
        )
        self.assertIn("mission_api.worker_set_direction", CONTROL)
        self.assertIn(
            'elseif action_type == "set_direction" then',
            CONTROL,
        )
        self.assertIn(
            "entity.direction ~= expected_direction",
            CONTROL,
        )
        self.assertIn('["hand-crafting"] = true', CONTROL)
        self.assertIn(
            "mission_api.task_uses_bootstrap_supply",
            CONTROL,
        )
        self.assertIn('"furnace-source"', CONTROL)
        self.assertIn('"furnace-result"', CONTROL)
        self.assertIn('"lab-input"', CONTROL)
        self.assertIn("action.wait_for_items == true", CONTROL)
        self.assertIn(
            'tostring(package.supply_mode or "depot") == "bootstrap"',
            CONTROL,
        )
        self.assertIn(
            '"bootstrap_cancel ID does not match"',
            CONTROL,
        )
        self.assertIn(
            "survey observer worker has not reached the sector center",
            CONTROL,
        )
        self.assertIn(
            "a connected owner is required to begin fresh-world bootstrap",
            CONTROL,
        )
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
