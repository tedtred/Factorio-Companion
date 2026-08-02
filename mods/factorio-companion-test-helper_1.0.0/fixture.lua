local fixture = {}

local function create_chest(surface, force, name, position, contents)
  local chest = surface.create_entity({
    name = name,
    position = position,
    force = force,
    raise_built = true
  })
  assert(chest ~= nil, "could not create fixture chest")
  local inventory = chest.get_inventory(defines.inventory.chest)
  for item, count in pairs(contents or {}) do
    inventory.insert({name = item, count = count})
  end
  return chest
end

local function prepare_force(force)
  local technologies = {
    "automation",
    "automation-2",
    "electronics",
    "fast-inserter",
    "logistic-science-pack",
    "logistics",
    "logistics-2",
    "steel-processing",
    "electric-energy-distribution-1"
  }
  for _, name in ipairs(technologies) do
    if force.technologies[name] ~= nil then
      force.technologies[name].researched = true
    end
  end
  for _, name in ipairs({
    "iron-gear-wheel",
    "automation-science-pack",
    "logistic-science-pack",
    "fast-inserter",
    "long-handed-inserter"
  }) do
    if force.recipes[name] ~= nil then
      force.recipes[name].enabled = true
    end
  end
end

local function clear_fixture_area(surface)
  surface.request_to_generate_chunks({x = 80, y = 0}, 12)
  surface.force_generate_chunk_requests()
  local area = {{-160, -160}, {320, 160}}
  for _, entity in pairs(surface.find_entities_filtered({area = area})) do
    if entity.valid and entity.type ~= "character" then
      entity.destroy()
    end
  end
  local tiles = {}
  for x = -160, 320 do
    for y = -160, 160 do
      table.insert(tiles, {name = "refined-concrete", position = {x = x, y = y}})
    end
  end
  surface.set_tiles(tiles, true, false, false, false)
end

function fixture.on_init()
  local surface = game.surfaces.nauvis
  local force = game.forces.player
  local enemy = game.forces.enemy
  game.speed = 10
  force.character_running_speed_modifier = 5
  -- Production fixtures exercise planning and throughput, not base defense.
  game.map_settings.pollution.enabled = false
  if enemy ~= nil then
    force.set_cease_fire(enemy, true)
    enemy.set_cease_fire(force, true)
  end
  surface.freeze_daytime = true
  surface.daytime = 0
  clear_fixture_area(surface)
  prepare_force(force)

  local iron_one = create_chest(surface, force, "steel-chest", {-48, -24}, {
    ["iron-plate"] = 24000
  })
  local iron_two = create_chest(surface, force, "steel-chest", {-48, 0}, {
    ["iron-plate"] = 24000
  })
  local iron_three = create_chest(surface, force, "steel-chest", {-48, 24}, {
    ["iron-plate"] = 24000
  })
  local copper = create_chest(surface, force, "steel-chest", {-48, 48}, {
    ["copper-plate"] = 12000
  })
  local depot = create_chest(surface, force, "steel-chest", {-8, -18}, {
    ["assembling-machine-1"] = 20,
    ["assembling-machine-2"] = 20,
    ["transport-belt"] = 2000,
    ["inserter"] = 300,
    ["fast-inserter"] = 300,
    ["long-handed-inserter"] = 100,
    ["steel-chest"] = 60
  })
  local fluid_depot = create_chest(surface, force, "steel-chest", {-4, -18}, {
    ["pumpjack"] = 20,
    ["oil-refinery"] = 10,
    ["chemical-plant"] = 10,
    ["offshore-pump"] = 5,
    ["pipe"] = 2000,
    ["pipe-to-ground"] = 500
  })
  local routing_depot =
    create_chest(surface, force, "steel-chest", {0, -18}, {
      ["underground-belt"] = 1000
    })
  local pole_depot_one =
    create_chest(surface, force, "steel-chest", {4, -18}, {
      ["medium-electric-pole"] = 1700
    })
  local pole_depot_two =
    create_chest(surface, force, "steel-chest", {8, -18}, {
      ["medium-electric-pole"] = 1700
    })
  local pole_depot_three =
    create_chest(surface, force, "steel-chest", {12, -18}, {
      ["medium-electric-pole"] = 1600
    })
  local source = surface.create_entity({
    name = "electric-energy-interface",
    position = {-8, -6},
    force = force,
    raise_built = true
  })
  assert(source ~= nil, "could not create fixture power source")
  source.power_production = 10000000
  source.electric_buffer_size = 10000000
  local pole = surface.create_entity({
    name = "medium-electric-pole",
    position = {-6, -6},
    force = force,
    raise_built = true
  })
  assert(pole ~= nil, "could not create fixture power pole")

  storage.fixture = {
    player_index = 1,
    force = force.name,
    surface = surface.name,
    supply_unit_number = depot.unit_number,
    supply_name = depot.name,
    supply_position = {x = depot.position.x, y = depot.position.y},
    supplies = {
      {
        unit_number = depot.unit_number,
        name = depot.name,
        position = {x = depot.position.x, y = depot.position.y}
      },
      {
        unit_number = fluid_depot.unit_number,
        name = fluid_depot.name,
        position = {x = fluid_depot.position.x, y = fluid_depot.position.y}
      },
      {
        unit_number = routing_depot.unit_number,
        name = routing_depot.name,
        position = {
          x = routing_depot.position.x,
          y = routing_depot.position.y
        }
      },
      {
        unit_number = pole_depot_one.unit_number,
        name = pole_depot_one.name,
        position = {
          x = pole_depot_one.position.x,
          y = pole_depot_one.position.y
        }
      },
      {
        unit_number = pole_depot_two.unit_number,
        name = pole_depot_two.name,
        position = {
          x = pole_depot_two.position.x,
          y = pole_depot_two.position.y
        }
      },
      {
        unit_number = pole_depot_three.unit_number,
        name = pole_depot_three.name,
        position = {
          x = pole_depot_three.position.x,
          y = pole_depot_three.position.y
        }
      }
    },
    power_unit_number = pole.unit_number,
    inputs = {
      {
        item = "iron-plate",
        rate_per_minute = 120,
        unit_number = iron_one.unit_number,
        entity_name = iron_one.name,
        position = {x = iron_one.position.x, y = iron_one.position.y}
      },
      {
        item = "iron-plate",
        rate_per_minute = 120,
        unit_number = iron_two.unit_number,
        entity_name = iron_two.name,
        position = {x = iron_two.position.x, y = iron_two.position.y}
      },
      {
        item = "iron-plate",
        rate_per_minute = 120,
        unit_number = iron_three.unit_number,
        entity_name = iron_three.name,
        position = {x = iron_three.position.x, y = iron_three.position.y}
      },
      {
        item = "copper-plate",
        rate_per_minute = 90,
        unit_number = copper.unit_number,
        entity_name = copper.name,
        position = {x = copper.position.x, y = copper.position.y}
      }
    }
  }
  storage.fixture_registered = false
end

function fixture.on_tick()
  if storage.fixture_registered then
    return
  end
  local result = remote.call(
    "factorio_companion_test_helper",
    "register_fixture",
    storage.fixture
  )
  assert(result.ok, result.error or "fixture registration failed")
  storage.fixture_registered = true
end

return fixture
