local _ENV = require("fc.runtime_environment")

mission_api.test_helper_enabled = function()
  return script.active_mods["factorio-companion-test-helper"] ~= nil
end

mission_api.test_approve_plan = function(plan_id)
  if not mission_api.test_helper_enabled() then
    return {ok = false, error = "synthetic approval is disabled without the test-helper mod"}
  end
  local state = ensure_storage()
  local plan = state.plans[tostring(plan_id or "")]
  if plan == nil then
    return {ok = false, error = "plan not found"}
  end
  if plan.status ~= "pending_approval" then
    return {ok = false, error = "plan is not pending approval"}
  end
  local task = state.executions[plan.execution_id]
  if task == nil or task.revision_hash ~= plan.revision_hash then
    return {ok = false, error = "matching task revision is missing"}
  end
  plan.status = "approved"
  plan.approved_by = "factorio-companion-test-helper"
  plan.approved_by_index = 0
  plan.approved_tick = game.tick
  plan.approved_revision_hash = plan.revision_hash
  task.status = "active"
  task.phase = task.phase or "inspect"
  task.approved_by = plan.approved_by
  task.approved_by_index = 0
  task.approved_tick = game.tick
  task.progress_note = "Synthetic fixture approval granted."
  state_repository.sync_execution(task)
  add_event("plan_approved", {
    plan_id = plan.id,
    execution_id = task.id,
    revision_hash = plan.revision_hash,
    protocol_version = 2,
    player_index = plan.target_player,
    synthetic = true
  })
  return {
    ok = true,
    plan = plan_summary(plan),
    execution = execution_summary(task)
  }
end

mission_api.test_approve_mission = function(mission_id)
  if not mission_api.test_helper_enabled() then
    return {
      ok = false,
      error = "synthetic mission approval is disabled without the test-helper mod"
    }
  end
  local state = ensure_storage()
  local mission = state.missions[tostring(mission_id or "")]
  if mission == nil then
    return {ok = false, error = "mission not found"}
  end
  if mission.status ~= "drafted" and mission.status ~= "awaiting_approval" then
    return {ok = false, error = "mission is not pending approval"}
  end
  local envelope_hash = mission_api.envelope_hash(mission)
  if envelope_hash == "" then
    return {ok = false, error = "mission envelope hash is missing"}
  end
  local grant = {
    mission_id = mission.id,
    envelope_hash = envelope_hash,
    owner_player = mission_api.owner(mission),
    approved_by = "factorio-companion-test-helper",
    approved_by_index = 0,
    tick = game.tick,
    status = "active",
    synthetic = true
  }
  state.mission_grants[mission.id] = grant
  mission.grant = grant
  mission.status = "active"
  mission.approved_tick = game.tick
  mission.approved_by = grant.approved_by
  if trim(mission.current_stage_id) == "" and (mission.stages or {})[1] ~= nil then
    mission.current_stage_id = tostring(mission.stages[1].id or "")
  end
  add_event("mission_approved", {
    mission_id = mission.id,
    envelope_hash = envelope_hash,
    player_index = mission_api.owner(mission),
    synthetic = true
  })
  return {ok = true, mission = mission_api.summary(mission), grant = grant}
end

mission_api.test_register_fixture = function(spec)
  if not mission_api.test_helper_enabled() then
    return {ok = false, error = "fixture registration is disabled without the test-helper mod"}
  end
  spec = spec or {}
  local state = ensure_storage()
  local force = get_force(spec.force)
  local surface = get_surface(spec.surface)
  local supply_specs = spec.supplies or {}
  if #supply_specs == 0 and (
    spec.supply_unit_number ~= nil or
    spec.supply_name ~= nil or
    spec.supply_position ~= nil
  ) then
    supply_specs = {{
      unit_number = spec.supply_unit_number,
      name = spec.supply_name,
      position = spec.supply_position
    }}
  end
  local force_key = supply_key(force.name)
  state.supply_chests[force_key] = state.supply_chests[force_key] or {}
  local registered_supplies = {}
  for _, supply_spec in ipairs(supply_specs) do
    local supply = resolve_entity({
      unit_number = supply_spec.unit_number,
      surface = spec.surface,
      force = spec.force,
      name = supply_spec.name,
      position = supply_spec.position
    }, "steel-chest")
    if supply == nil and table_to_position(supply_spec.position) ~= nil then
      supply = surface.find_entity(
        tostring(supply_spec.name or "steel-chest"),
        table_to_position(supply_spec.position)
      )
    end
    if supply == nil or not supply.valid then
      return {
        ok = false,
        error = "fixture supply depot #" .. tostring(supply_spec.unit_number) .. " was not found"
      }
    end
    if supply.force.name ~= force.name or supply.surface.name ~= surface.name then
      return {
        ok = false,
        error = "fixture supply depot is on " .. supply.force.name .. "/" .. supply.surface.name ..
          " instead of " .. force.name .. "/" .. surface.name
      }
    end
    state.supply_chests[force_key][tostring(supply.unit_number)] = {
      unit_number = supply.unit_number,
      surface = surface.name,
      position = position_to_table(supply.position),
      name = supply.name,
      force = force.name
    }
    table.insert(registered_supplies, supply.unit_number)
  end
  local registered = {}
  local registered_endpoints = {}
  for _, input in ipairs(spec.inputs or {}) do
    local entity = resolve_entity({
      unit_number = input.unit_number,
      surface = spec.surface,
      force = spec.force,
      name = input.entity_name,
      position = input.position
    }, "steel-chest")
    if entity == nil and table_to_position(input.position) ~= nil then
      entity = surface.find_entity(
        tostring(input.entity_name or "steel-chest"),
        table_to_position(input.position)
      )
    end
    local item = tostring(input.item or "")
    local rate = tonumber(input.rate_per_minute)
    if entity == nil or not entity.valid or entity.force.name ~= force.name or
      entity.surface.name ~= surface.name or
      prototypes.item[item] == nil or rate == nil or rate <= 0 then
      return {ok = false, error = "fixture input contract is invalid for " .. item}
    end
    local ok_endpoint, endpoint_or_error = mission_api.store_input_endpoint(
      entity,
      item,
      rate,
      tonumber(spec.player_index) or 1,
      tostring(input.endpoint_id or "")
    )
    if not ok_endpoint then
      return {ok = false, error = endpoint_or_error}
    end
    endpoint_or_error.fixture = true
    table.insert(registered, endpoint_or_error.id)
    table.insert(registered_endpoints, endpoint_or_error)
  end
  local registered_fluids = {}
  for _, input in ipairs(spec.fluid_inputs or {}) do
    local entity = resolve_entity({
      unit_number = input.unit_number,
      surface = spec.surface,
      force = spec.force,
      name = input.entity_name,
      position = input.position
    }, "storage-tank")
    if entity == nil and table_to_position(input.position) ~= nil then
      entity = surface.find_entity(
        tostring(input.entity_name or "storage-tank"),
        table_to_position(input.position)
      )
    end
    local fluid = tostring(input.fluid or "")
    local rate = tonumber(input.rate_per_minute)
    if entity == nil or not entity.valid or
      entity.force.name ~= force.name or entity.surface.name ~= surface.name or
      prototypes.fluid[fluid] == nil or rate == nil or rate <= 0 then
      return {ok = false, error = "fixture fluid contract is invalid for " .. fluid}
    end
    local ok_endpoint, endpoint_or_error = mission_api.store_fluid_endpoint(
      entity,
      fluid,
      rate,
      tonumber(spec.player_index) or 1,
      tostring(input.endpoint_id or "")
    )
    if not ok_endpoint then
      return {ok = false, error = endpoint_or_error}
    end
    endpoint_or_error.fixture = true
    table.insert(registered_fluids, endpoint_or_error)
  end
  return {
    ok = true,
    supply_unit_number = registered_supplies[1],
    supply_unit_numbers = registered_supplies,
    input_ids = registered,
    input_endpoints = registered_endpoints,
    fluid_endpoints = registered_fluids
  }
end

mission_api.test_fixture_report = function(task_id)
  if not mission_api.test_helper_enabled() then
    return {ok = false, error = "fixture reporting is disabled without the test-helper mod"}
  end
  local state = ensure_storage()
  local task = state.executions[tostring(task_id or "")]
  if task == nil then
    return {ok = false, error = "task not found"}
  end
  local plan = state.plans[task.plan_id]
  if plan == nil then
    return {ok = false, error = "plan not found"}
  end
  local surface = get_surface(task.surface)
  local force = get_force(task.force)
  local committed = 0
  local built = 0
  local planned_builds = 0
  local duplicate_entities = 0
  local committed_by_worker = {}
  local rocket_silos = {}
  local production_machines = {}
  for _, action in ipairs(plan.actions or {}) do
    local key = tostring(task.revision_hash) .. ":" .. tostring(action.id)
    local executed = state.executed_actions[key]
    if executed ~= nil then
      committed = committed + 1
      local worker_id = tostring(executed.worker_id or "")
      if worker_id ~= "" then
        committed_by_worker[worker_id] = (committed_by_worker[worker_id] or 0) + 1
      end
    end
    local payload = plan_action_payload(action)
    local position = table_to_position(payload.position)
    if action.type == "build" and position ~= nil and payload.entity ~= nil then
      planned_builds = planned_builds + 1
      local entities = surface.find_entities_filtered({
        position = position,
        radius = 0.1,
        name = payload.entity,
        force = force
      })
      local moving_rail_carriage = false
      if #entities == 0 and
        (payload.entity == "locomotive" or payload.entity == "cargo-wagon") then
        moving_rail_carriage =
          mission_api.rail_carriage_action_valid(surface, force, payload)
      end
      if #entities > 0 or moving_rail_carriage then
        built = built + 1
      end
      if #entities > 1 then
        duplicate_entities = duplicate_entities + (#entities - 1)
      end
      if payload.entity == "rocket-silo" and entities[1] ~= nil then
        local silo = entities[1]
        local ok_recipe, recipe = pcall(function()
          return silo.get_recipe()
        end)
        local ok_rocket, rocket = pcall(function()
          return silo.rocket
        end)
        table.insert(rocket_silos, {
          unit_number = silo.unit_number,
          position = position_to_table(silo.position),
          recipe = ok_recipe and recipe and recipe.name or nil,
          rocket_parts = tonumber(silo.rocket_parts) or 0,
          rocket_ready = ok_rocket and rocket ~= nil and rocket.valid,
          rocket_unit_number = ok_rocket and rocket and
            rocket.valid and rocket.unit_number or nil,
          rocket_silo_status = silo.rocket_silo_status,
          energy = tonumber(silo.energy) or 0,
          status = silo.status
        })
      end
      if payload.recipe ~= nil and entities[1] ~= nil and
        #production_machines < 128 then
        local machine = entities[1]
        local ok_recipe, recipe = pcall(function()
          return machine.get_recipe()
        end)
        local inventories = {}
        for name, inventory_index in pairs({
          source = defines.inventory.furnace_source,
          result = defines.inventory.furnace_result,
          fuel = defines.inventory.fuel
        }) do
          local ok_inventory, inventory = pcall(function()
            return machine.get_inventory(inventory_index)
          end)
          inventories[name] = (
            ok_inventory and inventory and inventory.valid
          ) and inventory.get_contents() or {}
        end
        table.insert(production_machines, {
          name = machine.name,
          unit_number = machine.unit_number,
          position = position_to_table(machine.position),
          approved_recipe = payload.recipe,
          recipe = ok_recipe and recipe and recipe.name or nil,
          status = machine.status,
          active = machine.active,
          energy = tonumber(machine.energy) or 0,
          crafting_progress = tonumber(machine.crafting_progress) or 0,
          products_finished = tonumber(machine.products_finished) or 0,
          inventories = inventories
        })
      end
    end
  end
  local statistics = force.get_item_production_statistics(surface)
  local produced = {}
  for _, item in ipairs({
    "automation-science-pack",
    "logistic-science-pack",
    "iron-plate",
    "copper-plate",
    "iron-gear-wheel",
    "copper-cable",
    "electronic-circuit",
    "transport-belt",
    "inserter",
    "plastic-bar",
    "sulfur",
    "processing-unit",
    "battery",
    "electric-engine-unit",
    "flying-robot-frame",
    "low-density-structure",
    "rocket-fuel",
    "concrete",
    "rocket-silo"
  }) do
    produced[item] = statistics.get_input_count(item)
  end
  local rail_services = {}
  for service_id, service in pairs(state.rail_services or {}) do
    if tostring(service.task_id or "") == tostring(task.id or "") then
      rail_services[service_id] = {
        id = service_id,
        train_id = service.train_id,
        item = service.item,
        target_rate_per_minute = service.target_rate_per_minute,
        minimum_rate_per_minute = service.minimum_rate_per_minute,
        loading_station = service.loading_station,
        unloading_station = service.unloading_station,
        expected_locomotives = service.expected_locomotives,
        expected_cargo_wagons = service.expected_cargo_wagons,
        delivery_count = #(state.rail_deliveries[service_id] or {}),
        delivered_items = service.delivered_items or 0,
        deliveries = state.rail_deliveries[service_id] or {}
      }
    end
  end
  return {
    ok = true,
    tick = game.tick,
    execution = execution_summary(task),
    plan = plan_summary(plan),
    planned_actions = #(plan.actions or {}),
    planned_build_actions = planned_builds,
    committed_actions = committed,
    built_actions = built,
    duplicate_entities = duplicate_entities,
    automation_science_produced = statistics.get_input_count("automation-science-pack"),
    logistic_science_produced = statistics.get_input_count("logistic-science-pack"),
    rockets_launched = tonumber(force.rockets_launched) or 0,
    produced = produced,
    committed_by_worker = committed_by_worker,
    measured_rates = (task.verification_state or {}).measured_rates or {},
    rail_verification =
      (task.verification_state or {}).rail_services or {},
    rail_services = rail_services,
    rocket_silos = rocket_silos,
    production_machines = production_machines,
    workers = worker_summaries(),
    supplies = supply_summaries(),
    reservation = task.reservation_id and state.reservations[task.reservation_id] or nil
  }
end

