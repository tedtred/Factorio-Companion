local function call_companion(method, payload)
  if remote.interfaces.factorio_companion == nil or
    remote.interfaces.factorio_companion[method] == nil then
    return {ok = false, error = "factorio-companion remote interface is unavailable"}
  end
  return remote.call("factorio_companion", method, payload)
end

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
    return call_companion("test_mutate", spec)
  end,
  cancel = function(task_id)
    return call_companion("test_cancel", task_id)
  end,
  register_fixture = function(spec)
    storage.fixture = spec
    return call_companion("test_register_fixture", spec)
  end,
  fixture = function()
    return storage.fixture or {}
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
    mutate = "test_mutate",
    cancel = "test_cancel",
    probe_inserters = "probe_inserter_directions",
    probe_miners = "probe_mining_directions",
    probe_assembler_inserters = "probe_assembler_inserter_connections"
  }
  if allowed[method] == nil then
    rcon.print(helpers.table_to_json({ok = false, error = "unknown fixture action"}))
    return
  end
  local payload = argument
  if method == "mutate" then
    local ok, decoded = pcall(helpers.json_to_table, argument)
    if not ok then
      rcon.print(helpers.table_to_json({ok = false, error = "invalid fixture JSON"}))
      return
    end
    payload = decoded
  end
  local result
  if method == "probe_inserters" then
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
script.on_init(fixture.on_init)
script.on_event(defines.events.on_tick, fixture.on_tick)
