local function fresh_world_mode()
  return script.active_mods[
    "factorio-companion-fresh-test-marker"
  ] ~= nil
end

local function call_companion(method, payload)
  if remote.interfaces.factorio_companion == nil or
    remote.interfaces.factorio_companion[method] == nil then
    return {ok = false, error = "factorio-companion remote interface is unavailable"}
  end
  return remote.call("factorio_companion", method, payload)
end

local mutations = require("mutations")
local benchmark_probe = require("probe")

local function probe_inserter_directions()
  local surface = game.surfaces.nauvis or game.surfaces[1]
  local force = game.forces.player
  local origin = {x = 384, y = 384}
  surface.request_to_generate_chunks(origin, 1)
  surface.force_generate_chunk_requests()
  local result = {}
  for index, direction in ipairs({
    defines.direction.north,
    defines.direction.east,
    defines.direction.south,
    defines.direction.west
  }) do
    local position = {x = origin.x + index * 4 + 0.5, y = origin.y + 0.5}
    local entity = surface.create_entity({
      name = "fast-inserter",
      position = position,
      direction = direction,
      force = force,
      raise_built = false
    })
    if entity ~= nil and entity.valid then
      table.insert(result, {
        direction = direction,
        position = {x = entity.position.x, y = entity.position.y},
        pickup = {x = entity.pickup_position.x, y = entity.pickup_position.y},
        drop = {x = entity.drop_position.x, y = entity.drop_position.y}
      })
      entity.destroy({raise_destroy = false})
    end
  end
  return {ok = true, inserters = result}
end

local function probe_mining_directions()
  local surface = game.surfaces.nauvis or game.surfaces[1]
  local force = game.forces.player
  local origin = {x = 448, y = 448}
  surface.request_to_generate_chunks(origin, 2)
  surface.force_generate_chunk_requests()
  local result = {}
  for index, direction in ipairs({
    defines.direction.north,
    defines.direction.east,
    defines.direction.south,
    defines.direction.west
  }) do
    local position = {x = origin.x + index * 8 + 0.5, y = origin.y + 0.5}
    local resource = surface.create_entity({
      name = "iron-ore",
      position = position,
      amount = 100000
    })
    local entity = surface.create_entity({
      name = "electric-mining-drill",
      position = position,
      direction = direction,
      force = force,
      raise_built = false
    })
    if entity ~= nil and entity.valid then
      table.insert(result, {
        direction = direction,
        position = {x = entity.position.x, y = entity.position.y},
        drop = entity.drop_position and {
          x = entity.drop_position.x,
          y = entity.drop_position.y
        } or nil
      })
      entity.destroy({raise_destroy = false})
    end
    if resource ~= nil and resource.valid then
      resource.destroy({raise_destroy = false})
    end
  end
  return {ok = true, drills = result}
end

local function probe_assembler_inserter_connections()
  local surface = game.surfaces.nauvis or game.surfaces[1]
  local force = game.forces.player
  local origin = {x = 512.5, y = 512.5}
  surface.request_to_generate_chunks(origin, 2)
  surface.force_generate_chunk_requests()
  local result = {}
  for index, offset in ipairs({-1, 0, 1}) do
    local center = {x = origin.x + (index - 1) * 8, y = origin.y}
    local machine = surface.create_entity({
      name = "assembling-machine-2",
      position = center,
      force = force,
      raise_built = false
    })
    local belt = surface.create_entity({
      name = "transport-belt",
      position = {x = center.x + offset, y = center.y - 3},
      direction = defines.direction.east,
      force = force,
      raise_built = false
    })
    local inserter = surface.create_entity({
      name = "fast-inserter",
      position = {x = center.x + offset, y = center.y - 2},
      direction = defines.direction.north,
      force = force,
      raise_built = false
    })
    local pickup_entities = {}
    local drop_entities = {}
    if inserter and inserter.valid then
      for _, entity in ipairs(surface.find_entities_filtered({
        position = inserter.pickup_position,
        force = force
      })) do
        if entity.valid and entity ~= inserter then
          table.insert(pickup_entities, entity.name)
        end
      end
      for _, entity in ipairs(surface.find_entities_filtered({
        position = inserter.drop_position,
        force = force
      })) do
        if entity.valid and entity ~= inserter then
          table.insert(drop_entities, entity.name)
        end
      end
    end
    table.insert(result, {
      offset = offset,
      machine = machine and machine.valid,
      belt = belt and belt.valid,
      inserter = inserter and inserter.valid,
      pickup = inserter and inserter.valid and inserter.pickup_target and
        inserter.pickup_target.name or nil,
      drop = inserter and inserter.valid and inserter.drop_target and
        inserter.drop_target.name or nil,
      geometric_pickup = pickup_entities,
      geometric_drop = drop_entities,
      pickup_position = inserter and inserter.valid and {
        x = inserter.pickup_position.x,
        y = inserter.pickup_position.y
      } or nil,
      drop_position = inserter and inserter.valid and {
        x = inserter.drop_position.x,
        y = inserter.drop_position.y
      } or nil
    })
    if inserter and inserter.valid then
      inserter.destroy({raise_destroy = false})
    end
    if belt and belt.valid then
      belt.destroy({raise_destroy = false})
    end
    if machine and machine.valid then
      machine.destroy({raise_destroy = false})
    end
  end
  return {ok = true, connections = result}
end

local SPECTATOR_FRAME = "fc_fixture_spectator_frame"
local SPECTATOR_FREE = "fc_fixture_spectator_free"
local SPECTATOR_WORKER = "fc_fixture_spectator_worker"
local SPECTATOR_TRAIN = "fc_fixture_spectator_train"

local function spectator_status()
  local ok, result = pcall(function()
    return call_companion("test_report", "")
  end)
  if not ok then
    return {ok = false, error = tostring(result)}
  end
  return result
end

local function spectator_permission_group()
  local group = game.permissions.get_group("fc-fixture-spectator")
  if group == nil then
    group = game.permissions.create_group("fc-fixture-spectator")
  end
  for _, action in pairs(defines.input_action) do
    group.set_allows_action(action, false)
  end
  for _, name in ipairs({
    "start_walking",
    "stop_walking",
    "open_gui",
    "close_gui",
    "gui_click",
    "gui_selection_state_changed",
    "gui_checked_state_changed",
    "gui_value_changed",
    "gui_switch_state_changed",
    "toggle_map",
    "zoom_in",
    "zoom_out",
    "zoom_in_alternative",
    "zoom_out_alternative",
    "drag_map"
  }) do
    local action = defines.input_action[name]
    if action ~= nil then
      group.set_allows_action(action, true)
    end
  end
  return group
end

local function spectator_frame(player)
  local frame = player.gui.left[SPECTATOR_FRAME]
  if frame ~= nil then
    return frame
  end
  frame = player.gui.left.add({
    type = "frame",
    name = SPECTATOR_FRAME,
    direction = "vertical",
    caption = "Factorio Companion Campaign"
  })
  frame.style.minimal_width = 360
  frame.add({type = "label", name = "mission"})
  frame.add({type = "label", name = "research"})
  frame.add({type = "label", name = "catalog"})
  frame.add({type = "label", name = "science"})
  frame.add({type = "label", name = "rail"})
  frame.add({type = "label", name = "workers"})
  frame.add({type = "label", name = "budget"})
  frame.add({type = "label", name = "verification"})
  local controls = frame.add({type = "flow", direction = "horizontal"})
  controls.add({
    type = "button",
    name = SPECTATOR_FREE,
    caption = "Free camera"
  })
  controls.add({
    type = "button",
    name = SPECTATOR_WORKER,
    caption = "Follow worker"
  })
  controls.add({
    type = "button",
    name = SPECTATOR_TRAIN,
    caption = "Follow train"
  })
  return frame
end

local function first_active_mission(status)
  for _, mission in ipairs(status.missions or {}) do
    if not tostring(mission.id or ""):find("%-military$") then
      return mission
    end
  end
  return (status.missions or {})[1]
end

local function update_spectator_overlay(player, status)
  local frame = spectator_frame(player)
  local mission = first_active_mission(status) or {}
  frame.mission.caption =
    "Stage: " .. tostring(mission.current_stage_id or "not staged") ..
    " [" .. tostring(mission.status or "idle") .. "]"
  frame.research.caption =
    "Research: " .. tostring((status.research or {}).current or "none") ..
    " (" .. string.format(
      "%.1f%%",
      100 * (tonumber((status.research or {}).progress) or 0)
    ) .. ")"
  frame.catalog.caption =
    "Catalog: " .. tostring(mission.catalog_completed or 0) .. "/" ..
    tostring(mission.catalog_total or 0) .. " | " ..
    tostring(mission.architecture or "unselected")
  local science_parts = {}
  for _, item in ipairs({
    "automation-science-pack",
    "logistic-science-pack",
    "military-science-pack",
    "chemical-science-pack",
    "production-science-pack",
    "utility-science-pack"
  }) do
    if (status.science or {})[item] ~= nil then
      table.insert(
        science_parts,
        item:gsub("%-science%-pack", "") .. "=" ..
        tostring((status.science or {})[item])
      )
    end
  end
  frame.science.caption = "Science totals: " .. table.concat(science_parts, " ")
  frame.rail.caption =
    "Rail deliveries: " .. tostring(status.rail_deliveries or 0) ..
    " | trains " .. tostring(#(status.trains or {}))
  frame.workers.caption =
    "Workers: " .. tostring(#(status.workers or {})) ..
    " | tick " .. tostring(status.tick or 0) ..
    " | speed " .. tostring(status.speed or 1)
  frame.budget.caption =
    "Budget used: power " .. string.format(
      "%.0f kW",
      tonumber(mission.consumed_power_kw) or 0
    ) .. ", area " .. string.format(
      "%.0f tiles",
      tonumber(mission.consumed_area_tiles) or 0
    )
  local verification = (status.verification or {})[1] or {}
  frame.verification.caption =
    "Verification: " .. tostring(verification.status or "idle") ..
    " " .. tostring(verification.note or mission.blocker or "")
end

local function configure_spectator(player)
  local group = spectator_permission_group()
  group.add_player(player)
  player.set_controller({type = defines.controllers.spectator})
  player.cheat_mode = false
  storage.spectator_follow = storage.spectator_follow or {}
  storage.spectator_follow[player.index] = {kind = "free", index = 0}
  update_spectator_overlay(player, spectator_status())
end

local function enable_spectator_mode(spec)
  spec = spec or {}
  local speed = tonumber(spec.speed) or 4
  if speed ~= 1 and speed ~= 4 and speed ~= 10 and speed ~= 64 then
    return {ok = false, error = "watch speed must be 1, 4, 10, or 64"}
  end
  storage.spectator_mode = true
  storage.spectator_speed = speed
  storage.spectator_follow = storage.spectator_follow or {}
  game.speed = speed
  for _, player in pairs(game.connected_players) do
    configure_spectator(player)
  end
  return {
    ok = true,
    speed = game.speed,
    address = "127.0.0.1:34197",
    permission_group = "fc-fixture-spectator"
  }
end

local function spectator_follow_target(player, status)
  local follow = (storage.spectator_follow or {})[player.index]
  if follow == nil or follow.kind == "free" then
    return
  end
  local values = follow.kind == "worker" and
    (status.workers or {}) or (status.trains or {})
  if #values == 0 then
    follow.kind = "free"
    return
  end
  follow.index = math.max(1, math.min(#values, tonumber(follow.index) or 1))
  local target = values[follow.index]
  local position = target and target.position
  local surface = target and target.surface
  if position ~= nil and surface ~= nil and game.surfaces[surface] ~= nil then
    player.teleport(position, game.surfaces[surface])
  end
end

local function spectator_tick(event)
  if not storage.spectator_mode or event.tick % 30 ~= 0 then
    return
  end
  local status = spectator_status()
  if not status.ok then
    return
  end
  for _, player in pairs(game.connected_players) do
    update_spectator_overlay(player, status)
    spectator_follow_target(player, status)
  end
end

local function spectator_gui_click(event)
  if not storage.spectator_mode or event.element == nil or
    not event.element.valid then
    return
  end
  local player = game.get_player(event.player_index)
  if player == nil then
    return
  end
  storage.spectator_follow = storage.spectator_follow or {}
  local follow = storage.spectator_follow[player.index] or {
    kind = "free",
    index = 0
  }
  if event.element.name == SPECTATOR_FREE then
    follow = {kind = "free", index = 0}
  elseif event.element.name == SPECTATOR_WORKER then
    follow = {
      kind = "worker",
      index = follow.kind == "worker" and follow.index + 1 or 1
    }
  elseif event.element.name == SPECTATOR_TRAIN then
    follow = {
      kind = "train",
      index = follow.kind == "train" and follow.index + 1 or 1
    }
  end
  storage.spectator_follow[player.index] = follow
end

local function fresh_world_status()
  local surface = game.surfaces.nauvis or game.surfaces[1]
  local force = game.forces.player
  local researched = {}
  for name, technology in pairs(force.technologies) do
    if technology.researched then
      table.insert(researched, name)
    end
  end
  table.sort(researched)
  local fixture_tiles = surface.find_tiles_filtered({
    area = {{-64, -64}, {64, 64}},
    name = "refined-concrete",
    limit = 1
  })
  return {
    ok = true,
    marker_enabled = fresh_world_mode(),
    fixture_initialized = storage.fixture ~= nil,
    refined_concrete_near_spawn = #fixture_tiles,
    researched_technologies = researched,
    game_speed = game.speed
  }
end

remote.add_interface("factorio_companion_test_helper", {
  approve = function(plan_id)
    return call_companion("test_approve", plan_id)
  end,
  approve_mission = function(mission_id)
    return call_companion("test_approve_mission", mission_id)
  end,
  report = function(task_id)
    return call_companion("test_report", task_id)
  end,
  mutate = function(spec)
    return mutations.dispatch(spec, call_companion)
  end,
  cancel = function(task_id)
    return call_companion("test_cancel", task_id)
  end,
  register_fixture = function(spec)
    storage.fixture = spec
    return {ok = true, source_registration = spec}
  end,
  fixture = function()
    return {
      ok = true,
      source_registration = storage.fixture or {}
    }
  end,
  watch = function(spec)
    return enable_spectator_mode(spec)
  end,
  spectator_status = function()
    return spectator_status()
  end,
  fresh_status = function()
    return fresh_world_status()
  end,
  probe_inserter_directions = function()
    return probe_inserter_directions()
  end,
  probe_mining_directions = function()
    return probe_mining_directions()
  end,
  probe_assembler_inserter_connections = function()
    return probe_assembler_inserter_connections()
  end
})

commands.add_command("fctest", "Fixture-only RCON bridge.", function(command)
  if command.player_index ~= nil then
    return
  end
  local method, argument = (command.parameter or ""):match("^(%S+)%s+(.+)$")
  local allowed = {
    approve = "test_approve",
    approve_mission = "test_approve_mission",
    report = "test_report",
    cancel = "test_cancel",
    watch = "watch",
    spectator_status = "spectator_status",
    fresh_status = "fresh_status",
    fixture = "fixture",
    probe_inserters = "probe_inserter_directions",
    probe_miners = "probe_mining_directions",
    probe_assembler_inserters = "probe_assembler_inserter_connections"
  }
  if allowed[method] == nil and method ~= "mutate" and method ~= "probe" then
    rcon.print(helpers.table_to_json({ok = false, error = "unknown fixture action"}))
    return
  end
  local payload = argument
  if method == "mutate" or method == "watch" or method == "probe" then
    local ok, decoded = pcall(helpers.json_to_table, argument)
    if not ok then
      rcon.print(helpers.table_to_json({ok = false, error = "invalid fixture JSON"}))
      return
    end
    payload = decoded
  end
  local result
  if method == "mutate" then
    result = mutations.dispatch(payload, call_companion)
  elseif method == "probe" then
    result = benchmark_probe.run(payload)
  elseif method == "watch" then
    result = enable_spectator_mode(payload)
  elseif method == "spectator_status" then
    result = spectator_status()
  elseif method == "fresh_status" then
    result = fresh_world_status()
  elseif method == "fixture" then
    result = {
      ok = true,
      source_registration = storage.fixture or {}
    }
  elseif method == "probe_inserters" then
    result = probe_inserter_directions()
  elseif method == "probe_miners" then
    result = probe_mining_directions()
  elseif method == "probe_assembler_inserters" then
    result = probe_assembler_inserter_connections()
  else
    result = call_companion(allowed[method], payload)
  end
  rcon.print(helpers.table_to_json(result))
end)

local fixture = require("fixture")
script.on_init(function()
  if not fresh_world_mode() then
    fixture.on_init()
  end
  storage.fresh_world_mode = fresh_world_mode()
  storage.spectator_mode = storage.spectator_mode or false
  storage.spectator_follow = storage.spectator_follow or {}
end)
script.on_event(defines.events.on_tick, function(event)
  if not fresh_world_mode() then
    fixture.on_tick(event)
  end
  spectator_tick(event)
end)
script.on_event(defines.events.on_player_joined_game, function(event)
  if storage.spectator_mode then
    local player = game.get_player(event.player_index)
    if player ~= nil then
      configure_spectator(player)
    end
  end
end)
script.on_event(defines.events.on_gui_click, spectator_gui_click)
