local mutations = {}

local MAX_AREA_TILES = 300000
local MAX_POSITIONS = 64

local function fresh_world_mode()
  return script.active_mods[
    "factorio-companion-fresh-test-marker"
  ] ~= nil
end

local function position(value)
  if type(value) ~= "table" then
    return nil
  end
  local x = tonumber(value.x or value[1])
  local y = tonumber(value.y or value[2])
  if x == nil or y == nil then
    return nil
  end
  return {x = x, y = y}
end

local function wire_position(value)
  return {x = value.x, y = value.y}
end

local function surface_for(name)
  return game.surfaces[tostring(name or "nauvis")] or game.surfaces[1]
end

local function force_for(name)
  return game.forces[tostring(name or "player")] or game.forces.player
end

local function register(call_companion, spec)
  return {
    source_registration = spec,
    input_endpoints = spec.inputs or {},
    fluid_endpoints = spec.fluid_inputs or {}
  }, nil
end

local function prepare_campaign_area(spec)
  local surface = surface_for(spec.surface)
  local force = force_for(spec.force)
  local left = position(spec.left_top)
  local right = position(spec.right_bottom)
  if left == nil or right == nil then
    return {
      ok = false,
      error = "prepare_campaign_area requires left_top and right_bottom"
    }
  end
  local minimum_x = math.floor(math.min(left.x, right.x))
  local maximum_x = math.ceil(math.max(left.x, right.x))
  local minimum_y = math.floor(math.min(left.y, right.y))
  local maximum_y = math.ceil(math.max(left.y, right.y))
  local tile_count =
    (maximum_x - minimum_x + 1) * (maximum_y - minimum_y + 1)
  if tile_count <= 0 or tile_count > MAX_AREA_TILES then
    return {
      ok = false,
      error = "campaign fixture area must contain 1 to 300000 tiles"
    }
  end
  if spec.peaceful == true then
    local enemy = game.forces.enemy
    if enemy ~= nil then
      force.set_cease_fire(enemy, true)
      enemy.set_cease_fire(force, true)
      enemy.kill_all_units()
    end
    game.map_settings.enemy_expansion.enabled = false
  end
  surface.request_to_generate_chunks({
    x = (minimum_x + maximum_x) / 2,
    y = (minimum_y + maximum_y) / 2
  }, math.ceil(math.max(
    maximum_x - minimum_x,
    maximum_y - minimum_y
  ) / 64))
  surface.force_generate_chunk_requests()
  local removed = 0
  for _, entity in ipairs(surface.find_entities_filtered({
    area = {{minimum_x, minimum_y}, {maximum_x, maximum_y}}
  })) do
    if entity.valid and entity.type ~= "character" and
      entity.type ~= "electric-energy-interface" and
      entity.type ~= "electric-pole" then
      entity.destroy({raise_destroy = false})
      removed = removed + 1
    end
  end
  local tiles = {}
  for x = minimum_x, maximum_x do
    for y = minimum_y, maximum_y do
      table.insert(tiles, {
        name = "refined-concrete",
        position = {x = x, y = y}
      })
    end
  end
  surface.set_tiles(tiles, true, false, false, false)
  game.speed = math.max(1, math.min(64, tonumber(spec.game_speed) or 64))
  force.character_running_speed_modifier = math.max(
    force.character_running_speed_modifier,
    10
  )
  return {
    ok = true,
    removed = removed,
    tiles = tile_count,
    game_speed = game.speed,
    peaceful = spec.peaceful == true
  }
end

local function set_water(spec)
  local surface = surface_for(spec.surface)
  local left = position(spec.left_top)
  local right = position(spec.right_bottom)
  if left == nil or right == nil then
    return {ok = false, error = "set_water requires left_top and right_bottom"}
  end
  local minimum_x = math.floor(math.min(left.x, right.x))
  local maximum_x = math.floor(math.max(left.x, right.x))
  local minimum_y = math.floor(math.min(left.y, right.y))
  local maximum_y = math.floor(math.max(left.y, right.y))
  local count = (maximum_x - minimum_x + 1) *
    (maximum_y - minimum_y + 1)
  if count <= 0 or count > 4096 then
    return {
      ok = false,
      error = "set_water fixture area must contain 1 to 4096 tiles"
    }
  end
  local tiles = {}
  for x = minimum_x, maximum_x do
    for y = minimum_y, maximum_y do
      table.insert(tiles, {name = "water", position = {x = x, y = y}})
    end
  end
  surface.set_tiles(tiles, true, false, false, false)
  return {ok = true, tiles = count}
end

local function create_fish(spec)
  local surface = surface_for(spec.surface)
  local positions = spec.positions or {}
  if type(positions) ~= "table" or #positions == 0 or
    #positions > MAX_POSITIONS then
    return {ok = false, error = "create_fish requires between 1 and 64 positions"}
  end
  local created = {}
  for _, raw_position in ipairs(positions) do
    local target = position(raw_position)
    if target == nil then
      return {ok = false, error = "create_fish contains an invalid position"}
    end
    local entity = surface.create_entity({name = "fish", position = target})
    if entity == nil or not entity.valid then
      return {ok = false, error = "fixture could not create fish"}
    end
    table.insert(created, {
      unit_number = entity.unit_number,
      position = wire_position(entity.position)
    })
  end
  return {ok = true, fish = created}
end

local function research_technologies(spec)
  local force = force_for(spec.force)
  local names = spec.technologies or {}
  if type(names) ~= "table" or #names > MAX_POSITIONS then
    return {
      ok = false,
      error = "research_technologies accepts at most 64 names"
    }
  end
  local changed = {}
  for _, raw_name in ipairs(names) do
    local technology = force.technologies[tostring(raw_name)]
    if technology == nil then
      return {
        ok = false,
        error = "unknown fixture technology " .. tostring(raw_name)
      }
    end
    technology.researched = true
    table.insert(changed, technology.name)
  end
  return {ok = true, technologies = changed}
end

local function register_supply(call_companion, surface, force, chest, player_index)
  return register(call_companion, {
    surface = surface.name,
    force = force.name,
    player_index = tonumber(player_index) or 1,
    supplies = {{
      unit_number = chest.unit_number,
      name = chest.name,
      position = wire_position(chest.position)
    }}
  })
end

local function add_supply_items(spec, call_companion)
  local surface = surface_for(spec.surface)
  local force = force_for(spec.force)
  local target = position(spec.position)
  local entity_name = tostring(spec.entity or "steel-chest")
  local items = spec.items or {}
  if target == nil or type(items) ~= "table" then
    return {
      ok = false,
      error = "add_supply_items requires a chest position and items"
    }
  end
  local chest = surface.find_entity(entity_name, target)
  if chest == nil or not chest.valid or chest.force.name ~= force.name then
    return {ok = false, error = "fixture supply chest was not found"}
  end
  local inventory = chest.get_inventory(defines.inventory.chest)
  if inventory == nil or not inventory.valid then
    return {ok = false, error = "fixture supply entity is not a chest"}
  end
  local inserted = {}
  for name, raw_count in pairs(items) do
    local count = math.max(0, math.floor(tonumber(raw_count) or 0))
    if prototypes.item[tostring(name)] == nil or count <= 0 or
      not inventory.can_insert({name = tostring(name), count = count}) then
      return {ok = false, error = "invalid fixture supply item " .. tostring(name)}
    end
  end
  for name, raw_count in pairs(items) do
    local count = math.floor(tonumber(raw_count) or 0)
    local amount = inventory.insert({name = tostring(name), count = count})
    if amount ~= count then
      return {ok = false, error = "fixture supply insertion was partial"}
    end
    inserted[tostring(name)] = amount
  end
  local registration, registration_error = register_supply(
    call_companion,
    surface,
    force,
    chest,
    spec.player_index
  )
  if registration_error ~= nil then
    return {ok = false, error = registration_error}
  end
  return {
    ok = true,
    inserted = inserted,
    source_registration = registration.source_registration
  }
end

local function create_resources(spec)
  local surface = surface_for(spec.surface)
  local resource_name = tostring(spec.name or "")
  local prototype = prototypes.entity[resource_name]
  local positions = spec.positions or {}
  if prototype == nil or prototype.type ~= "resource" then
    return {ok = false, error = "create_resources requires a resource prototype"}
  end
  if type(positions) ~= "table" or #positions == 0 or
    #positions > MAX_POSITIONS then
    return {
      ok = false,
      error = "create_resources requires between 1 and 64 positions"
    }
  end
  local amount = math.max(1, math.floor(tonumber(spec.amount) or 100000))
  local created = {}
  for _, raw_position in ipairs(positions) do
    local target = position(raw_position)
    if target == nil then
      return {
        ok = false,
        error = "create_resources contains an invalid position"
      }
    end
    local entity = surface.create_entity({
      name = resource_name,
      position = target,
      amount = amount,
      raise_built = false
    })
    if entity == nil or not entity.valid then
      return {ok = false, error = "fixture could not create " .. resource_name}
    end
    table.insert(created, wire_position(entity.position))
  end
  return {ok = true, name = resource_name, positions = created}
end

-- Puts trees and rocks on the site, owned by nobody, the way a generated map
-- has them. A position that is already taken is skipped, not an error.
local function create_nature(spec)
  local surface = surface_for(spec.surface)
  local name = tostring(spec.name or "")
  local prototype = prototypes.entity[name]
  local positions = spec.positions or {}
  if prototype == nil or
    (prototype.type ~= "tree" and prototype.type ~= "simple-entity") then
    return {ok = false, error = "create_nature requires a tree or rock prototype"}
  end
  if type(positions) ~= "table" or #positions == 0 or
    #positions > MAX_POSITIONS then
    return {
      ok = false,
      error = "create_nature requires between 1 and 64 positions"
    }
  end
  local created = 0
  local skipped = 0
  for _, raw_position in ipairs(positions) do
    local target = position(raw_position)
    if target == nil then
      return {ok = false, error = "create_nature contains an invalid position"}
    end
    local entity = nil
    if surface.can_place_entity({name = name, position = target}) then
      entity = surface.create_entity({
        name = name,
        position = target,
        force = "neutral",
        raise_built = false
      })
    end
    if entity ~= nil and entity.valid then
      created = created + 1
    else
      skipped = skipped + 1
    end
  end
  return {ok = true, name = name, created = created, skipped = skipped}
end

local function create_powered_depot(spec, call_companion)
  local surface = surface_for(spec.surface)
  local force = force_for(spec.force)
  local origin = position(spec.position)
  if origin == nil then
    return {ok = false, error = "create_powered_depot requires a position"}
  end
  local names = {}
  for name, _ in pairs(spec.supplies or {}) do
    table.insert(names, tostring(name))
  end
  table.sort(names)
  if #names == 0 or #names > 128 then
    return {ok = false, error = "powered depot requires 1 to 128 item kinds"}
  end
  local supplies = {}
  local inserted = {}
  for index, name in ipairs(names) do
    if prototypes.item[name] == nil then
      return {ok = false, error = "unknown powered depot item " .. name}
    end
    local target = {
      x = origin.x + ((index - 1) % 8) * 2,
      y = origin.y + math.floor((index - 1) / 8) * 2
    }
    local chest = surface.find_entity("steel-chest", target) or
      surface.create_entity({
        name = "steel-chest",
        position = target,
        force = force,
        raise_built = false
      })
    if chest == nil or not chest.valid then
      return {ok = false, error = "fixture could not create powered depot chest"}
    end
    local inventory = chest.get_inventory(defines.inventory.chest)
    local amount = inventory.insert({
      name = name,
      count = math.max(0, math.floor(tonumber(spec.supplies[name]) or 0))
    })
    inserted[name] = amount
    table.insert(supplies, {
      unit_number = chest.unit_number,
      name = chest.name,
      position = wire_position(chest.position)
    })
  end
  local source_position = {x = origin.x - 6, y = origin.y}
  local source = surface.find_entity("electric-energy-interface", source_position) or
    surface.create_entity({
      name = "electric-energy-interface",
      position = source_position,
      force = force,
      raise_built = false
    })
  if source ~= nil and source.valid then
    source.power_production = 100000000
    source.electric_buffer_size = 100000000
  end
  local pole_position = {x = origin.x - 3, y = origin.y}
  local pole = surface.find_entity("medium-electric-pole", pole_position) or
    surface.create_entity({
      name = "medium-electric-pole",
      position = pole_position,
      force = force,
      raise_built = false
    })
  local registered, registration_error = register(call_companion, {
    surface = surface.name,
    force = force.name,
    player_index = tonumber(spec.player_index) or 1,
    supplies = supplies
  })
  if registered == nil then
    return {ok = false, error = registration_error}
  end
  return {
    ok = true,
    depots = supplies,
    inserted = inserted,
    source_registration = registered.source_registration,
    power_source = source ~= nil and source.valid,
    power_pole = pole and pole.valid and {
      unit_number = pole.unit_number,
      position = wire_position(pole.position)
    } or nil
  }
end

local function create_power_poles(spec)
  local surface = surface_for(spec.surface)
  local force = force_for(spec.force)
  local entity_name = tostring(spec.entity or "medium-electric-pole")
  local prototype = prototypes.entity[entity_name]
  local positions = spec.positions or {}
  if prototype == nil or prototype.type ~= "electric-pole" or
    type(positions) ~= "table" or #positions == 0 or
    #positions > MAX_POSITIONS then
    return {ok = false, error = "invalid electric-pole fixture request"}
  end
  local created = {}
  for _, raw_position in ipairs(positions) do
    local target = position(raw_position)
    if target == nil then
      return {ok = false, error = "invalid electric-pole position"}
    end
    local pole = surface.find_entity(entity_name, target) or
      surface.create_entity({
        name = entity_name,
        position = target,
        force = force,
        raise_built = false
      })
    if pole == nil or not pole.valid then
      return {ok = false, error = "fixture could not create " .. entity_name}
    end
    table.insert(created, {
      unit_number = pole.unit_number,
      position = wire_position(pole.position)
    })
  end
  return {ok = true, poles = created}
end

-- Builds existing-factory fixtures for the task benchmark. Each entry places
-- one entity, or a straight line of them when it has both "from" and "to".
local function create_entities(spec)
  local surface = surface_for(spec.surface)
  local force = force_for(spec.force)
  local entries = spec.entities or {}
  if type(entries) ~= "table" or #entries == 0 or #entries > MAX_POSITIONS then
    return {ok = false, error = "create_entities accepts 1 to 64 entries"}
  end
  local created = 0
  for _, entry in ipairs(entries) do
    local name = tostring(entry.name or "")
    if prototypes.entity[name] == nil then
      return {ok = false, error = "unknown fixture entity " .. name}
    end
    local first = position(entry.from or entry.position)
    local last = position(entry.to or entry.from or entry.position)
    if first == nil or last == nil then
      return {ok = false, error = "invalid fixture entity position for " .. name}
    end
    local step = math.max(1, math.floor(tonumber(entry.step) or 1))
    local count = math.floor(math.max(
      math.abs(last.x - first.x),
      math.abs(last.y - first.y)
    ) / step)
    if count > 256 then
      return {ok = false, error = "fixture entity line is too long"}
    end
    local dx = last.x > first.x and step or last.x < first.x and -step or 0
    local dy = last.y > first.y and step or last.y < first.y and -step or 0
    for index = 0, count do
      local entity = surface.create_entity({
        name = name,
        position = {x = first.x + dx * index, y = first.y + dy * index},
        direction = defines.direction[tostring(entry.direction or "north")],
        force = force,
        recipe = entry.recipe,
        raise_built = true
      })
      if entity == nil or not entity.valid then
        return {ok = false, error = "fixture could not create " .. name}
      end
      local ratio = tonumber(entry.health_ratio)
      if ratio ~= nil and entity.health ~= nil then
        entity.health = math.max(1, entity.max_health * ratio)
      end
      for item, raw_count in pairs(entry.items or {}) do
        entity.insert({
          name = tostring(item),
          count = math.max(1, math.floor(tonumber(raw_count) or 1))
        })
      end
      created = created + 1
    end
  end
  return {ok = true, created = created}
end

local function create_input(spec, call_companion)
  local surface = surface_for(spec.surface)
  local force = force_for(spec.force)
  local target = position(spec.position)
  local item = tostring(spec.item or "")
  local rate = tonumber(spec.rate_per_minute)
  if target == nil or prototypes.item[item] == nil or rate == nil or rate <= 0 then
    return {ok = false, error = "create_input requires position, item, and rate"}
  end
  local chest_name = tostring(spec.entity or "steel-chest")
  local chest = surface.find_entity(chest_name, target) or
    surface.create_entity({
      name = chest_name,
      position = target,
      force = force,
      raise_built = false
    })
  if chest == nil or not chest.valid then
    return {ok = false, error = "fixture could not create input chest"}
  end
  local inventory = chest.get_inventory(defines.inventory.chest)
  if inventory == nil or not inventory.valid then
    return {ok = false, error = "fixture input entity has no chest inventory"}
  end
  inventory.insert({
    name = item,
    count = math.max(1, math.floor(tonumber(spec.count) or 1000))
  })
  local registration, registration_error = register(call_companion, {
    surface = surface.name,
    force = force.name,
    player_index = tonumber(spec.owner_player) or 1,
    supplies = spec.register_supply and {{
      unit_number = chest.unit_number,
      name = chest.name,
      position = wire_position(chest.position)
    }} or {},
    inputs = {{
      unit_number = chest.unit_number,
      entity_name = chest.name,
      position = wire_position(chest.position),
      item = item,
      rate_per_minute = rate,
      endpoint_id = tostring(spec.endpoint_id or "")
    }}
  })
  if registration == nil then
    return {ok = false, error = registration_error}
  end
  return {
    ok = true,
    endpoint = registration.input_endpoints[1],
    source_registration = registration.source_registration
  }
end

local function create_fluid_input(spec, call_companion)
  local surface = surface_for(spec.surface)
  local force = force_for(spec.force)
  local target = position(spec.position)
  local fluid = tostring(spec.fluid or "")
  local rate = tonumber(spec.rate_per_minute)
  if target == nil or prototypes.fluid[fluid] == nil or rate == nil or rate <= 0 then
    return {
      ok = false,
      error = "create_fluid_input requires position, fluid, and rate"
    }
  end
  local entity_name = tostring(spec.entity or "storage-tank")
  local entity = surface.find_entity(entity_name, target) or
    surface.create_entity({
      name = entity_name,
      position = target,
      force = force,
      raise_built = false
    })
  if entity == nil or not entity.valid or entity.fluids_count == 0 then
    return {ok = false, error = "fixture fluid input has no fluidbox"}
  end
  entity.set_fluid(1, {
    name = fluid,
    amount = math.max(1, tonumber(spec.amount) or 25000),
    temperature = tonumber(spec.temperature) or 25
  })
  local registration, registration_error = register(call_companion, {
    surface = surface.name,
    force = force.name,
    player_index = tonumber(spec.owner_player) or 1,
    fluid_inputs = {{
      unit_number = entity.unit_number,
      entity_name = entity.name,
      position = wire_position(entity.position),
      fluid = fluid,
      rate_per_minute = rate,
      endpoint_id = tostring(spec.endpoint_id or "")
    }}
  })
  if registration == nil then
    return {ok = false, error = registration_error}
  end
  return {
    ok = true,
    endpoint = registration.fluid_endpoints[1],
    source_registration = registration.source_registration
  }
end

local function create_ready_silo(spec)
  local surface = surface_for(spec.surface)
  local force = force_for(spec.force)
  local target = position(spec.position)
  if target == nil or prototypes.entity["rocket-silo"] == nil then
    return {ok = false, error = "create_ready_silo requires a valid position"}
  end
  local silo = surface.find_entity("rocket-silo", target) or
    surface.create_entity({
      name = "rocket-silo",
      position = target,
      force = force,
      raise_built = false
    })
  if silo == nil or not silo.valid then
    return {ok = false, error = "fixture could not create the rocket silo"}
  end
  local required = prototypes.entity["rocket-silo"].rocket_parts_required or 100
  local parts = math.max(required, math.floor(tonumber(spec.parts) or required))
  local ok_parts, parts_error = pcall(function()
    silo.rocket_parts = parts
    silo.send_to_orbit_automatically = false
  end)
  if not ok_parts then
    return {ok = false, error = tostring(parts_error)}
  end
  local source = surface.create_entity({
    name = "electric-energy-interface",
    position = {x = silo.position.x - 8, y = silo.position.y - 10},
    force = force,
    raise_built = false
  })
  if source ~= nil and source.valid then
    source.power_production = 10000000
    source.electric_buffer_size = 10000000
  end
  for _, offset in ipairs({-8, 0}) do
    surface.create_entity({
      name = "medium-electric-pole",
      position = {x = silo.position.x + offset, y = silo.position.y - 6},
      force = force,
      raise_built = false
    })
  end
  pcall(function()
    silo.energy = 10000000
  end)
  return {
    ok = true,
    silo = {
      unit_number = silo.unit_number,
      position = wire_position(silo.position),
      rocket_parts = tonumber(silo.rocket_parts) or 0
    }
  }
end

local function obstruct(spec)
  local surface = surface_for(spec.surface)
  local force = force_for(spec.force)
  local candidates = spec.candidates or {}
  if type(candidates) ~= "table" or #candidates == 0 or
    #candidates > MAX_POSITIONS then
    return {ok = false, error = "obstruct requires 1 to 64 plan candidates"}
  end
  for _, candidate in ipairs(candidates) do
    local target = position(candidate.position)
    if target ~= nil and surface.can_place_entity({
      name = "stone-wall",
      position = target,
      force = force
    }) then
      local entity = surface.create_entity({
        name = "stone-wall",
        position = target,
        force = force,
        raise_built = false
      })
      if entity ~= nil and entity.valid then
        storage.test_obstructions = storage.test_obstructions or {}
        table.insert(storage.test_obstructions, {
          unit_number = entity.unit_number,
          surface = entity.surface.name,
          position = wire_position(entity.position)
        })
        return {
          ok = true,
          action_id = tostring(candidate.action_id or ""),
          affected_item = tostring(candidate.item or candidate.entity or ""),
          position = wire_position(entity.position)
        }
      end
    end
  end
  return {ok = false, error = "no approved candidate accepted an obstruction"}
end

local function clear_obstructions()
  local removed = 0
  for _, record in ipairs(storage.test_obstructions or {}) do
    local entity = game.get_entity_by_unit_number(
      tonumber(record.unit_number)
    )
    if entity == nil or not entity.valid then
      local surface = surface_for(record.surface)
      entity = surface.find_entity("stone-wall", position(record.position))
    end
    if entity ~= nil and entity.valid and entity.name == "stone-wall" then
      entity.destroy({raise_destroy = false})
      removed = removed + 1
    end
  end
  storage.test_obstructions = {}
  return {ok = true, removed = removed}
end

local function mutate_worker_inventory(spec, call_companion)
  local task_id = tostring(spec.task_id or "")
  local report = call_companion("test_report", task_id)
  if report == nil or report.ok ~= true then
    return {ok = false, error = "fixture task report is unavailable"}
  end
  local record = nil
  for _, candidate in pairs(report.workers or {}) do
    if tostring(candidate.current_task or "") == task_id then
      record = candidate
      break
    end
  end
  if record == nil then
    return {ok = false, error = "task has no assigned package worker"}
  end
  local worker = game.get_entity_by_unit_number(tonumber(record.unit_number))
  if worker == nil or not worker.valid or worker.type ~= "character" then
    return {ok = false, error = "assigned package worker is unavailable"}
  end
  local inventory = worker.get_main_inventory()
  if inventory == nil or not inventory.valid then
    return {ok = false, error = "assigned package worker has no inventory"}
  end
  if tostring(spec.action or "") == "clear_worker" then
    inventory.clear()
    return {ok = true, worker_id = record.id, inventory = {}}
  end
  local wood = prototypes.item.wood
  if wood == nil then
    return {ok = false, error = "wood prototype is unavailable"}
  end
  local filled = 0
  for index = 1, #inventory do
    if inventory[index].set_stack({name = "wood", count = wood.stack_size}) then
      filled = filled + 1
    end
  end
  return {
    ok = filled > 0,
    error = filled > 0 and nil or "worker inventory could not be filled",
    worker_id = record.id,
    filled_slots = filled
  }
end

local handlers = {
  prepare_campaign_area = prepare_campaign_area,
  set_water = set_water,
  create_fish = create_fish,
  research_technologies = research_technologies,
  create_resources = create_resources,
  create_nature = create_nature,
  create_power_poles = create_power_poles,
  create_entities = create_entities,
  create_ready_silo = create_ready_silo,
  obstruct = obstruct,
  clear_obstructions = clear_obstructions
}

local companion_handlers = {
  add_supply_items = add_supply_items,
  create_powered_depot = create_powered_depot,
  create_input = create_input,
  create_fluid_input = create_fluid_input,
  fill_worker = mutate_worker_inventory,
  clear_worker = mutate_worker_inventory
}

function mutations.dispatch(spec, call_companion)
  if fresh_world_mode() then
    return {
      ok = false,
      error = "fixture mutation is disabled in fresh-world mode"
    }
  end
  spec = spec or {}
  local action = tostring(spec.action or "")
  local handler = handlers[action]
  if handler ~= nil then
    return handler(spec)
  end
  handler = companion_handlers[action]
  if handler ~= nil then
    return handler(spec, call_companion)
  end
  return {
    ok = false,
    error = "fixture action is not available in 2.0: " .. action
  }
end

return mutations
