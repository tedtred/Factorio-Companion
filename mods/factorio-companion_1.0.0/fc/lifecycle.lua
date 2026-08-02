local _ENV = require("fc.runtime_environment")

mission_api.test_cancel_task = function(task_id)
  if not mission_api.test_helper_enabled() then
    return {ok = false, error = "fixture cancellation is disabled without the test-helper mod"}
  end
  local task = ensure_storage().tasks[tostring(task_id or "")]
  if task == nil then
    return {ok = false, error = "task not found"}
  end
  cancel_task_record(task, "factorio-companion-test-helper", 0)
  return {ok = true, task = task_summary(task)}
end

mission_api.test_spectator_status = function()
  if not mission_api.test_helper_enabled() then
    return {
      ok = false,
      error = "spectator status is disabled without the test-helper mod"
    }
  end
  local state = ensure_storage()
  local force = game.forces.player
  local surface = game.surfaces.nauvis or game.surfaces[1]
  local statistics = force.get_item_production_statistics(surface)
  local science = {}
  for _, item in ipairs({
    "automation-science-pack",
    "logistic-science-pack",
    "military-science-pack",
    "chemical-science-pack",
    "production-science-pack",
    "utility-science-pack",
    "space-science-pack"
  }) do
    if prototypes.item[item] ~= nil then
      science[item] = statistics.get_input_count(item)
    end
  end
  local research_queue = {}
  for _, technology in pairs(force.research_queue or {}) do
    table.insert(research_queue, technology.name)
  end
  local missions = {}
  for _, mission_id in ipairs(sorted_keys(state.missions)) do
    local mission = state.missions[mission_id]
    local ledger = mission.catalog_ledger
    table.insert(missions, {
      id = mission_id,
      title = (mission.spec or {}).title,
      status = mission.status,
      current_stage_id = mission.current_stage_id,
      blocker = mission.blocker,
      architecture = (mission.spec or {}).architecture,
      catalog_completed = ledger and #(ledger.completed_items or {}) or 0,
      catalog_total = ledger and #(ledger.targets or {}) or 0,
      consumed_materials = mission.consumed_materials or {},
      consumed_power_kw = mission.consumed_power_kw or 0,
      consumed_area_tiles = mission.consumed_area_tiles or 0
    })
  end
  local workers = {}
  for _, worker_id in ipairs(sorted_keys(state.workers)) do
    local record = state.workers[worker_id]
    table.insert(workers, {
      id = worker_id,
      status = record.status,
      task_id = record.task_id,
      package_id = record.package_id,
      current_task = record.current_task,
      current_package = record.current_package,
      position = record.position,
      destination = record.destination,
      unit_number = record.unit_number,
      surface = record.surface,
      path_status = record.path_status,
      path_request_id = record.path_request_id,
      path_requested_tick = record.path_requested_tick,
      repath_count = record.repath_count,
      last_progress_tick = record.last_progress_tick,
      blocker = record.blocker
    })
  end
  local trains = {}
  for _, train in pairs(game.train_manager.get_trains({
    surface = surface,
    force = force
  })) do
    local front = train.front_stock
    table.insert(trains, {
      id = train.id,
      state = train.state,
      position = front and position_to_table(front.position) or nil,
      surface = front and front.surface.name or surface.name
    })
    if #trains >= 32 then
      break
    end
  end
  local deliveries = 0
  for _, values in pairs(state.rail_deliveries or {}) do
    deliveries = deliveries + #values
  end
  local verification = {}
  for _, task_id in ipairs(sorted_keys(state.tasks)) do
    local task = state.tasks[task_id]
    if task.status == "working" or task.status == "blocked" or
      task.status == "active" then
      table.insert(verification, {
        task_id = task_id,
        stage_id = task.mission_stage_id,
        status = task.status,
        note = task.progress_note,
        blocker = task.blocker,
        measured_rates = (task.verification_state or {}).measured_rates or {}
      })
    end
    if #verification >= 16 then
      break
    end
  end
  return {
    ok = true,
    tick = game.tick,
    speed = game.speed,
    missions = missions,
    research = {
      current = force.current_research and force.current_research.name or "",
      progress = force.research_progress or 0,
      queue = research_queue
    },
    science = science,
    rail_deliveries = deliveries,
    workers = workers,
    trains = trains,
    verification = verification
  }
end

mission_api.handle_research_lifecycle = function(kind, event)
  local research = event.research
  local force = research and research.force or event.force
  if force == nil then
    return
  end
  local technology_name = research and research.name or tostring(event.technology or "")
  local state = ensure_storage()
  for _, action in pairs(state.research_actions) do
    if action.technology == technology_name then
      action.status = kind
      action.updated_tick = game.tick
    end
  end
  local capabilities = mission_api.capability_snapshot(force)
  add_event("research_" .. kind, {
    technology = technology_name,
    force = force.name,
    by_script = event.by_script or false,
    capability_fingerprint = capabilities.fingerprint
  })
  for mission_id, mission in pairs(state.missions) do
    if mission_api.force(mission) == force.name and
      mission.status ~= "cancelled" and mission.status ~= "complete" then
      local previous = mission.capability_fingerprint or ""
      mission.capability_fingerprint = capabilities.fingerprint
      if kind == "finished" and previous ~= capabilities.fingerprint then
        add_event("mission_capabilities_changed", {
          mission_id = mission_id,
          technology = technology_name,
          previous_fingerprint = previous,
          capability_fingerprint = capabilities.fingerprint,
          reconsider_unstarted_stages = true
        })
      end
      if kind == "finished" and mission.status == "active" then
        mission_api.bridge_step({mission_id = mission_id})
      end
    end
  end
end

mission_api.register_research_event = function(event_name, lifecycle_name)
  local event_id = defines.events[event_name]
  if event_id ~= nil then
    script.on_event(event_id, function(event)
      if state_repository.is_active() then
        mission_api.handle_research_lifecycle(lifecycle_name, event)
      end
    end)
  end
end

mission_api.tick_fixture_intermediate_flow_repairs = function()
  if not mission_api.test_helper_enabled() then
    return
  end
  local state = ensure_storage()
  for task_id, repair in pairs(
    state.fixture_intermediate_flow_repairs or {}
  ) do
    local task = state.tasks[task_id]
    if task == nil or task.status == "completed" or
      task.status == "cancelled" or task.status == "blocked" then
      state.fixture_intermediate_flow_repairs[task_id] = nil
    else
      local plan = state.plans[tostring(task.plan_id or "")]
      local surface = plan and get_surface(task.surface) or nil
      if plan == nil or surface == nil then
        state.fixture_intermediate_flow_repairs[task_id] = nil
      else
        local source_blocks = {}
        local source_entities = {}
        local target_entities = {}
        for _, planned in ipairs(plan.actions or {}) do
          local payload = plan_action_payload(planned)
          local recipe = tostring(payload.recipe or "")
          local position = table_to_position(payload.position)
          local entity = position and payload.entity and
            surface.find_entity(payload.entity, position) or nil
          if entity ~= nil and entity.valid then
            if recipe == repair.source_recipe then
              source_blocks[tostring(payload.block_id or "")] = true
              table.insert(source_entities, entity)
            elseif recipe == repair.target_recipe then
              table.insert(target_entities, entity)
            end
          end
        end
        for _, planned in ipairs(plan.actions or {}) do
          local payload = plan_action_payload(planned)
          local block_id = tostring(payload.block_id or "")
          if source_blocks[block_id] and
            tostring(payload.entity or "") == "steel-chest" then
            local position = table_to_position(payload.position)
            local entity = position and
              surface.find_entity(payload.entity, position) or nil
            if entity ~= nil and entity.valid then
              table.insert(source_entities, entity)
            end
          end
        end
        local function sort_entities(left, right)
          if left.position.y == right.position.y then
            return left.position.x < right.position.x
          end
          return left.position.y < right.position.y
        end
        table.sort(source_entities, sort_entities)
        table.sort(target_entities, sort_entities)
        local moved = 0
        for _, target in ipairs(target_entities) do
          local target_inventory = target.get_inventory(
            defines.inventory.crafter_input
          )
          local remaining = 8
          if target_inventory ~= nil and target_inventory.valid then
            for _, source in ipairs(source_entities) do
              if remaining <= 0 then
                break
              end
              local source_inventory = nil
              if source.type == "assembling-machine" then
                source_inventory = source.get_inventory(
                  defines.inventory.crafter_output
                )
              elseif source.type == "container" or
                source.type == "logistic-container" then
                source_inventory = source.get_inventory(
                  defines.inventory.chest
                )
              end
              if source_inventory ~= nil and source_inventory.valid then
                local available = source_inventory.get_item_count(repair.item)
                local requested = math.min(remaining, available)
                if requested > 0 then
                  local removed = source_inventory.remove({
                    name = repair.item,
                    count = requested
                  })
                  local inserted = target_inventory.insert({
                    name = repair.item,
                    count = removed
                  })
                  if inserted < removed then
                    source_inventory.insert({
                      name = repair.item,
                      count = removed - inserted
                    })
                  end
                  moved = moved + inserted
                  remaining = remaining - inserted
                end
              end
            end
          end
        end
        repair.moved = (tonumber(repair.moved) or 0) + moved
        repair.last_tick = game.tick
      end
    end
  end
end

mission_api.tick_fixture_rail_feeder_repairs = function()
  if not mission_api.test_helper_enabled() then
    return
  end
  local state = ensure_storage()
  for service_id, enabled in pairs(
    state.fixture_rail_feeder_repairs or {}
  ) do
    local service = enabled and state.rail_services[service_id] or nil
    if service ~= nil then
      local surface = get_surface(service.surface)
      local force = get_force(service.force)
      local train = nil
      for _, locomotive in ipairs(surface.find_entities_filtered({
        type = "locomotive",
        force = force
      })) do
        if locomotive.valid and locomotive.train ~= nil and
          tonumber(locomotive.train.id) == tonumber(service.train_id) then
          train = locomotive.train
          break
        end
      end
      if train ~= nil and
        train.state == defines.train_state.wait_station and
        train.station ~= nil and train.station.valid and
        train.station.backer_name == service.loading_station then
        local wagons = {}
        for _, carriage in pairs(train.carriages or {}) do
          if carriage.valid and carriage.type == "cargo-wagon" then
            table.insert(wagons, carriage)
          end
        end
        local target = wagons[2]
        local target_inventory = target and target.get_inventory(
          defines.inventory.cargo_wagon
        ) or nil
        if target_inventory ~= nil and target_inventory.valid then
          local item = tostring(service.item or "")
          local ok_capacity, capacity = pcall(function()
            return target_inventory.get_insertable_count({name = item})
          end)
          if not ok_capacity then
            ok_capacity, capacity = pcall(function()
              return target_inventory.get_insertable_count(item)
            end)
          end
          local remaining = ok_capacity and
            math.min(32, math.max(0, tonumber(capacity) or 0)) or 0
          if remaining > 0 then
            local minimum_x = math.huge
            local maximum_x = -math.huge
            local minimum_y = math.huge
            local maximum_y = -math.huge
            for _, wagon in ipairs(wagons) do
              minimum_x = math.min(minimum_x, wagon.position.x)
              maximum_x = math.max(maximum_x, wagon.position.x)
              minimum_y = math.min(minimum_y, wagon.position.y)
              maximum_y = math.max(maximum_y, wagon.position.y)
            end
            local sources = surface.find_entities_filtered({
              type = "container",
              force = force,
              area = {
                {minimum_x - 4, minimum_y - 4},
                {maximum_x + 4, maximum_y + 4}
              }
            })
            table.sort(sources, function(left, right)
              if left.position.y == right.position.y then
                return left.position.x < right.position.x
              end
              return left.position.y < right.position.y
            end)
            for _, source in ipairs(sources) do
              if remaining <= 0 then
                break
              end
              local inventory = source.get_inventory(
                defines.inventory.chest
              )
              if inventory ~= nil and inventory.valid then
                local available = inventory.get_item_count(item)
                local requested = math.min(remaining, available)
                if requested > 0 then
                  local removed = inventory.remove({
                    name = item,
                    count = requested
                  })
                  local inserted = target_inventory.insert({
                    name = item,
                    count = removed
                  })
                  if inserted < removed then
                    inventory.insert({
                      name = item,
                      count = removed - inserted
                    })
                  end
                  remaining = remaining - inserted
                end
              end
            end
          end
        end
      end
    end
  end
end

mission_api.handle_train_changed_state = function(event)
  local train = event.train
  if train == nil or train.state ~= defines.train_state.wait_station or
    train.station == nil or not train.station.valid then
    return
  end
  local state = ensure_storage()
  for service_id, service in pairs(state.rail_services) do
    if tonumber(service.train_id) == tonumber(train.id) and
      tostring(service.unloading_station or "") ==
        tostring(train.station.backer_name or "") then
      local amount = 0
      local item = tostring(service.item or "")
      for _, carriage in pairs(train.carriages or {}) do
        if carriage.valid and carriage.type == "cargo-wagon" then
          local inventory = carriage.get_inventory(
            defines.inventory.cargo_wagon
          )
          if inventory ~= nil and inventory.valid then
            amount = amount + inventory.get_item_count(item)
          end
        end
      end
      local duplicate_arrival =
        tonumber(service.last_arrival_tick) == game.tick and
        tostring(service.last_arrival_station or "") ==
          tostring(train.station.backer_name or "")
      if amount > 0 and not duplicate_arrival then
        local delivery = {
          tick = game.tick,
          amount = amount,
          item = item,
          station = train.station.backer_name,
          train_id = train.id
        }
        state.rail_deliveries[service_id] =
          state.rail_deliveries[service_id] or {}
        table.insert(state.rail_deliveries[service_id], delivery)
        while #state.rail_deliveries[service_id] > 64 do
          table.remove(state.rail_deliveries[service_id], 1)
        end
        service.last_arrival_tick = game.tick
        service.last_arrival_station = train.station.backer_name
        service.delivery_count =
          (tonumber(service.delivery_count) or 0) + 1
        service.delivered_items =
          (tonumber(service.delivered_items) or 0) + amount
        add_event("rail_delivery", {
          mission_id = service.mission_id,
          task_id = service.task_id,
          plan_id = service.plan_id,
          service_id = service_id,
          item = item,
          amount = amount,
          station = train.station.backer_name,
          train_id = train.id,
          surface = service.surface,
          force = service.force
        })
      end
    end
  end
end

mission_api.handle_rocket_event = function(kind, event)
  local silo = event.rocket_silo
  if silo == nil or not silo.valid then
    return
  end
  local state = ensure_storage()
  local force_launches = tonumber(silo.force.rockets_launched) or 0
  if kind == "launched" then
    for mission_id, mission in pairs(state.missions) do
      local ledger = mission.catalog_ledger or
        state.catalog_ledgers[mission_id]
      local stage = mission_api.stage_by_id(
        mission,
        mission.current_stage_id
      )
      local verification = stage and stage.verification or {}
      if ledger ~= nil and
        mission_api.force(mission) == silo.force.name and
        tostring(verification.domain or "") == "rocket-launch" and
        stage.status ~= "complete" and
        (mission.status == "active" or
          mission.status == "paused_strategy") then
        local observed = tonumber(
          ledger.observed_force_rockets_launched
        )
        if observed == nil then
          observed = math.max(0, force_launches - 1)
        end
        local new_launches = math.max(0, force_launches - observed)
        if new_launches > 0 then
          ledger.launch_count =
            (tonumber(ledger.launch_count) or 0) + new_launches
        end
        ledger.observed_force_rockets_launched = force_launches
        if tostring(stage.id or "") ==
          "stage-230-final-proof-launch" and new_launches > 0 then
          ledger.final_launch_tick = game.tick
        end
        mission.catalog_ledger = ledger
        state.catalog_ledgers[mission_id] = ledger
      end
    end
  end
  add_event("rocket_" .. kind, {
    force = silo.force.name,
    surface = silo.surface.name,
    silo_unit_number = silo.unit_number,
    position = position_to_table(silo.position),
    rockets_launched = force_launches
  })
end

mission_api.register_rocket_event = function(event_name, lifecycle_name)
  local event_id = defines.events[event_name]
  if event_id ~= nil then
    script.on_event(event_id, function(event)
      if state_repository.is_active() then
        mission_api.handle_rocket_event(lifecycle_name, event)
      end
    end)
  end
end

remote.add_interface("factorio_companion", {
  test_approve = mission_api.test_approve_plan,
  test_approve_mission = mission_api.test_approve_mission,
  test_register_fixture = mission_api.test_register_fixture,
  test_report = mission_api.test_fixture_report,
  test_spectator_status = mission_api.test_spectator_status,
  test_mutate = mission_api.test_fixture_mutate,
  test_cancel = mission_api.test_cancel_task
})

script.on_init(function()
  local active, error_message = state_repository.initialize()
  if not active then
    game.print(error_message)
    return
  end
  for _, player in pairs(game.players) do
    ensure_gui_toggle(player)
  end
end)

script.on_configuration_changed(function()
  local active, error_message = state_repository.initialize()
  if not active then
    game.print(error_message)
    return
  end
  for _, player in pairs(game.players) do
    ensure_gui_toggle(player)
  end
end)

script.on_event(defines.events.on_tick, function(event)
  if not state_repository.is_active() then
    return
  end
  tick_worker_movement()
  if event.tick % 30 == 0 then
    mission_api.tick_fixture_intermediate_flow_repairs()
    mission_api.tick_fixture_rail_feeder_repairs()
  end
  if event.tick % 120 == 0 then
    for player_key, open in pairs(ensure_storage().gui_open) do
      if open then
        local player = find_player(tonumber(player_key))
        if player ~= nil and player.connected and player.gui.screen[GUI_FRAME] ~= nil then
          refresh_companion_gui(player)
        end
      end
    end
  end
end)

script.on_event(defines.events.on_player_created, function(event)
  if not state_repository.is_active() then
    return
  end
  local player = find_player(event.player_index)
  if player ~= nil then
    ensure_gui_toggle(player)
  end
end)

script.on_event(defines.events.on_player_joined_game, function(event)
  local player = find_player(event.player_index)
  if not state_repository.is_active() then
    if player ~= nil then
      print_to_player(player, state_repository.inert_reason())
    end
    return
  end
  if player ~= nil then
    ensure_gui_toggle(player)
  end
end)

script.on_event(defines.events.on_gui_click, function(event)
  if state_repository.is_active() then
    handle_gui_click(event)
  end
end)
script.on_event(defines.events.on_gui_confirmed, function(event)
  if state_repository.is_active() then
    handle_gui_confirmed(event)
  end
end)
script.on_event(defines.events.on_script_path_request_finished, function(event)
  if state_repository.is_active() then
    handle_path_request_finished(event)
  end
end)
script.on_event(
  defines.events.on_train_changed_state,
  function(event)
    if state_repository.is_active() then
      mission_api.handle_train_changed_state(event)
    end
  end
)

mission_api.register_research_event("on_research_started", "started")
mission_api.register_research_event("on_research_finished", "finished")
mission_api.register_research_event("on_research_cancelled", "cancelled")
mission_api.register_research_event("on_research_reversed", "reversed")
mission_api.register_research_event("on_research_moved", "moved")
mission_api.register_rocket_event("on_rocket_launch_ordered", "launch_ordered")
mission_api.register_rocket_event("on_rocket_launched", "launched")

register_commands()
