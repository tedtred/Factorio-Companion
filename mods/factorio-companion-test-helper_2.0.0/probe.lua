-- Read-only world probe for the task benchmark. It never changes the world.
local probe = {}

local MAX_NAMES = 64

local function area_for(spec)
  local area = spec.area
  if type(area) ~= "table" then
    return nil
  end
  local left_top = area.left_top or {}
  local right_bottom = area.right_bottom or {}
  return {
    {tonumber(left_top.x) or -512, tonumber(left_top.y) or -512},
    {tonumber(right_bottom.x) or 512, tonumber(right_bottom.y) or 512}
  }
end

local function names(value)
  local result = {}
  if type(value) == "table" then
    for index, name in ipairs(value) do
      if index > MAX_NAMES then
        break
      end
      table.insert(result, tostring(name))
    end
  end
  return result
end

function probe.run(spec)
  spec = spec or {}
  local surface = game.surfaces[tostring(spec.surface or "nauvis")]
  local force = game.forces[tostring(spec.force or "player")]
  if surface == nil or force == nil then
    return {ok = false, error = "unknown probe surface or force"}
  end
  local entities = {}
  local entity_types = {}
  local total = 0
  local ghosts = 0
  local damaged = 0
  local marked = 0
  local capacity_watts = 0
  local turrets_without_ammo = 0
  local vehicles_without_fuel = 0
  local stock = {}
  local stock_names = {}
  for _, name in ipairs(names(spec.stock)) do
    stock_names[name] = true
    stock[name] = 0
  end
  for _, entity in pairs(surface.find_entities_filtered({
    area = area_for(spec),
    force = force
  })) do
    if entity.valid and entity.type ~= "character" then
      if entity.type == "entity-ghost" or entity.type == "tile-ghost" then
        ghosts = ghosts + 1
      else
        total = total + 1
        entities[entity.name] = (entities[entity.name] or 0) + 1
        entity_types[entity.type] = (entity_types[entity.type] or 0) + 1
        if entity.to_be_deconstructed() then
          marked = marked + 1
        end
        local ratio_ok, ratio = pcall(entity.get_health_ratio)
        if ratio_ok and ratio ~= nil and ratio < 1 then
          damaged = damaged + 1
        end
        if entity.type == "ammo-turret" then
          local ammo = entity.get_inventory(defines.inventory.turret_ammo)
          if ammo == nil or ammo.is_empty() then
            turrets_without_ammo = turrets_without_ammo + 1
          end
        end
        if entity.type == "car" then
          local fuel = entity.get_fuel_inventory()
          if fuel ~= nil and fuel.is_empty() then
            vehicles_without_fuel = vehicles_without_fuel + 1
          end
        end
        local power_ok, watts = pcall(function()
          return entity.prototype.get_max_energy_production(entity.quality) * 60
        end)
        if power_ok and type(watts) == "number" then
          capacity_watts = capacity_watts + watts
        end
        if next(stock_names) ~= nil and (
          entity.type == "container" or entity.type == "logistic-container"
        ) then
          local inventory = entity.get_inventory(defines.inventory.chest)
          if inventory ~= nil then
            for name in pairs(stock_names) do
              stock[name] = stock[name] + inventory.get_item_count(name)
            end
          end
        end
      end
    end
  end

  local produced = {}
  local item_statistics = force.get_item_production_statistics(surface)
  for _, name in ipairs(names(spec.items)) do
    if prototypes.item[name] ~= nil then
      produced[name] = item_statistics.get_input_count(name)
    end
  end
  local fluid_statistics = force.get_fluid_production_statistics(surface)
  for _, name in ipairs(names(spec.fluids)) do
    if prototypes.fluid[name] ~= nil then
      produced[name] = fluid_statistics.get_input_count(name)
    end
  end

  local researched = {}
  for _, name in ipairs(names(spec.technologies)) do
    local technology = force.technologies[name]
    researched[name] = technology ~= nil and technology.researched or false
  end
  local research_queue = {}
  for _, technology in pairs(force.research_queue or {}) do
    table.insert(research_queue, technology.name)
  end

  return {
    ok = true,
    tick = game.tick,
    speed = game.speed,
    entity_total = total,
    entities = entities,
    entity_types = entity_types,
    ghosts = ghosts,
    damaged = damaged,
    marked_for_deconstruction = marked,
    turrets_without_ammo = turrets_without_ammo,
    vehicles_without_fuel = vehicles_without_fuel,
    power_capacity_kw = capacity_watts / 1000,
    stock = stock,
    produced = produced,
    researched = researched,
    research_queue = research_queue
  }
end

return probe
