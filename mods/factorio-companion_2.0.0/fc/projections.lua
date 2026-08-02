local _ENV = require("fc.runtime_environment")

function worker_summaries()
  local state = ensure_storage()
  local result = {}
  local worker_ids = sorted_keys(state.workers)
  local included = 0
  for _, key in ipairs(worker_ids) do
    if included >= 100 then
      break
    end
    local worker = state.workers[key]
    local entity = resolve_entity(worker, "character")
    if entity ~= nil and entity.valid then
      result[worker.id or key] = {
        id = worker.id or key,
        unit_number = entity.unit_number,
        owner_player = worker.owner_player or 0,
        force = worker.force or entity.force.name,
        surface = entity.surface.name,
        position = position_to_table(entity.position),
        inventory = inventory_to_table(entity.get_main_inventory()),
        status = worker.status,
        current_task = worker.current_task,
        current_package = worker.current_package,
        destination = worker.destination
      }
      included = included + 1
    end
  end
  return result
end

function execution_summaries()
  local state = ensure_storage()
  local result = {}
  for _, execution_id in ipairs(state_repository.active_execution_ids()) do
    local execution = state.executions[execution_id]
    if execution ~= nil then
      table.insert(result, execution_summary(execution))
    end
  end
  return result
end

function build_snapshot(payload)
  local radius = tonumber(payload.radius) or 96
  if radius < 16 then
    radius = 16
  end
  if radius > 256 then
    radius = 256
  end

  local players = {}
  local production = {}
  local fluids = {}
  local power = {}
  local logistics = {}
  local machine_status = {}
  for _, player in pairs(game.connected_players) do
    local force = player.force
    local surface = player.surface
    local position = position_to_table(player.position)
    table.insert(players, {
      index = player.index,
      name = player.name,
      force = force.name,
      surface = surface.name,
      position = position,
      inventory = inventory_counts(player),
      pollution = surface.get_pollution(player.position),
      nearby_entities = nearby_entity_summary(surface, force, player.position, radius),
      nearby_enemies = enemy_summary(surface, player.position, radius * 2)
    })
    if production[surface.name] == nil then
      local flow = production_summary(force, surface)
      production[surface.name] = flow.items
      fluids[surface.name] = flow.fluids
      local statuses, power_summary = machine_and_power_summary(force, surface, player.position, radius)
      machine_status[surface.name] = statuses
      power[surface.name] = power_summary
    end
    logistics[tostring(player.index)] = logistic_summary(player)
  end

  local forces = {}
  for name, force in pairs(game.forces) do
    forces[name] = {
      current_research = force.current_research and force.current_research.name or nil,
      researched_technologies = researched_technologies(force)
    }
  end

  return {
    tick = game.tick,
    version = MOD_VERSION,
    surfaces = surface_names(),
    planets = planet_names(),
    players = players,
    forces = forces,
    paused = ensure_storage().paused,
    executions = execution_summaries(),
    supply_chests = supply_summaries(),
    input_endpoints = input_endpoint_summaries(nil, nil, nil),
    fluid_endpoints =
      mission_api.fluid_endpoint_summaries(nil, nil, nil),
    workers = worker_summaries(),
    production = production,
    fluids = fluids,
    power = power,
    logistics = logistics,
    machine_status = machine_status,
    platforms = platform_summaries()
  }
end

sorted_keys = function(values)
  local keys = {}
  for key, _ in pairs(values or {}) do
    table.insert(keys, key)
  end
  table.sort(keys)
  return keys
end

page_bounds = function(payload, total)
  local cursor = math.max(0, tonumber(payload.cursor) or 0)
  local limit = math.min(200, math.max(1, tonumber(payload.limit) or 100))
  local first = cursor + 1
  local last = math.min(total, cursor + limit)
  local next_cursor = last < total and last or nil
  return first, last, next_cursor
end

