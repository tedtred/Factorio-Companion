local _ENV = require("fc.runtime_environment")

-- Read model of a factory the player already built. Everything here is derived
-- from live entities and prototypes, so modded content needs no extra code.

local MAX_MODEL_RADIUS = 256
local MAX_MODEL_ENTITIES = 30000
local MAX_BELT_SAMPLES = 4000
local MAX_DISCOVERY_RADIUS = 512
local MAX_UPGRADE_CHAIN = 8
local MAX_REPLACEMENTS = 16
local CONTAINER_TYPES = {"container", "logistic-container"}
local BELT_TYPES = {
  ["transport-belt"] = true,
  ["underground-belt"] = true,
  ["splitter"] = true
}
local CRAFTER_TYPES = {
  ["assembling-machine"] = true,
  ["furnace"] = true,
  ["rocket-silo"] = true
}

local function clamp(value, minimum, maximum)
  return math.max(minimum, math.min(maximum, value))
end

local function model_scope(payload, default_radius, maximum_radius)
  local surface = get_surface(payload.surface)
  local force = get_force(payload.force)
  local center = table_to_position(payload.center) or {x = 0, y = 0}
  local radius = clamp(
    tonumber(payload.radius) or default_radius,
    1,
    maximum_radius
  )
  local area = {
    {center.x - radius, center.y - radius},
    {center.x + radius, center.y + radius}
  }
  return surface, force, center, radius, area
end

local function string_list(value)
  local result = {}
  for _, item in ipairs(value or {}) do
    local text = trim(item)
    if text ~= "" then
      table.insert(result, text)
    end
  end
  return result
end

local function contents_to_counts(contents)
  local counts = {}
  for name, count in pairs(contents or {}) do
    if type(count) == "table" and count.name ~= nil then
      counts[count.name] = (counts[count.name] or 0) + (count.count or 0)
    else
      counts[name] = (counts[name] or 0) + (tonumber(count) or 0)
    end
  end
  return counts
end

local function chest_inventory_of(entity)
  local ok, inventory = pcall(function()
    return entity.get_inventory(defines.inventory.chest)
  end)
  if ok and inventory ~= nil and inventory.valid then
    return inventory
  end
  return nil
end

local function placing_item(prototype)
  local ok, items = pcall(function()
    return prototype.items_to_place_this
  end)
  if ok and items ~= nil and items[1] ~= nil then
    return tostring(items[1].name or items[1])
  end
  return ""
end

-- Companion-owned entities must never be removed or rebuilt by site work.
mission_api.companion_unit_index = function()
  local state = ensure_storage()
  local index = {}
  for _, worker in pairs(state.workers or {}) do
    if worker.unit_number ~= nil then
      index[tonumber(worker.unit_number)] = "worker"
    end
  end
  for _, chests in pairs(state.supply_chests or {}) do
    for _, chest in pairs(chests) do
      if chest.unit_number ~= nil then
        index[tonumber(chest.unit_number)] = "supply"
      end
    end
  end
  for _, endpoint in pairs(state.input_endpoints or {}) do
    if endpoint.unit_number ~= nil then
      index[tonumber(endpoint.unit_number)] = "input"
    end
  end
  for _, endpoint in pairs(state.fluid_endpoints or {}) do
    if endpoint.unit_number ~= nil then
      index[tonumber(endpoint.unit_number)] = "fluid-input"
    end
  end
  return index
end

mission_api.upgrade_chain = function(prototype)
  local chain = {}
  local seen = {[prototype.name] = true}
  local current = prototype
  while #chain < MAX_UPGRADE_CHAIN do
    local ok, next_prototype = pcall(function()
      return current.next_upgrade
    end)
    if not ok or next_prototype == nil or seen[next_prototype.name] then
      break
    end
    seen[next_prototype.name] = true
    table.insert(chain, {
      name = next_prototype.name,
      item = placing_item(next_prototype)
    })
    current = next_prototype
  end
  return chain
end

local function box_size(prototype)
  local ok, width, height = pcall(function()
    local box = prototype.collision_box
    return box.right_bottom.x - box.left_top.x,
      box.right_bottom.y - box.left_top.y
  end)
  if not ok then
    return nil, nil
  end
  return width, height
end

-- Every placeable entity by fast-replace group. Built once for a scan.
local function replacement_groups()
  local groups = {}
  for name, prototype in pairs(prototypes.entity) do
    local ok, group, hidden = pcall(function()
      return prototype.fast_replaceable_group, prototype.hidden
    end)
    if ok and group ~= nil and group ~= "" and not hidden then
      local item = placing_item(prototype)
      if item ~= "" then
        groups[group] = groups[group] or {}
        table.insert(groups[group], {name = name, item = item})
      end
    end
  end
  return groups
end

-- Entities that can be swapped in place for this one although the game
-- names no upgrade for it, such as an inserter for a burner inserter.
mission_api.replacement_candidates = function(prototype, groups)
  local candidates = {}
  local ok, group = pcall(function()
    return prototype.fast_replaceable_group
  end)
  if not ok or group == nil or groups[group] == nil then
    return candidates
  end
  local width, height = box_size(prototype)
  for _, candidate in ipairs(groups[group]) do
    if candidate.name ~= prototype.name and #candidates < MAX_REPLACEMENTS then
      local other_width, other_height =
        box_size(prototypes.entity[candidate.name])
      if width ~= nil and other_width ~= nil and
        math.abs(width - other_width) < 0.01 and
        math.abs(height - other_height) < 0.01 then
        table.insert(candidates, {name = candidate.name, item = candidate.item})
      end
    end
  end
  table.sort(candidates, function(left, right)
    return left.name < right.name
  end)
  return candidates
end

local function health_of(entity)
  local ok, health, maximum = pcall(function()
    return entity.health, entity.max_health
  end)
  if not ok or health == nil or maximum == nil or maximum <= 0 then
    return nil, nil
  end
  return health, maximum
end

-- A prototype reference as its name: the API hands out some of them as plain
-- strings and others as prototype objects, and that has changed between
-- game versions.
local function prototype_name(value)
  if type(value) == "string" then
    return value
  end
  if value == nil or type(value) == "boolean" or type(value) == "number" then
    return nil
  end
  local ok, name = pcall(function()
    return value.name
  end)
  if ok and type(name) == "string" then
    return name
  end
  return nil
end

-- The burner of a vehicle, or nil for anything that does not drive on fuel.
local VEHICLE_TYPES = {
  ["car"] = true,
  ["spider-vehicle"] = true,
  ["locomotive"] = true
}

local function vehicle_burner(entity)
  if not VEHICLE_TYPES[entity.type] then
    return nil
  end
  local ok, burner = pcall(function()
    return entity.burner
  end)
  if not ok or burner == nil then
    return nil
  end
  local ok_inventory, inventory = pcall(function()
    return burner.inventory
  end)
  if not ok_inventory or inventory == nil or not inventory.valid then
    return nil
  end
  return burner, inventory
end

local function entity_record(entity, companion_index)
  local record = {
    unit_number = entity.unit_number,
    name = entity.name,
    type = entity.type,
    position = position_to_table(entity.position),
    direction = entity.direction or 0
  }
  local health, maximum = health_of(entity)
  if health ~= nil then
    record.health = health
    record.max_health = maximum
  end
  local role = companion_index[entity.unit_number]
  if role ~= nil then
    record.companion_role = role
  end
  local ok_minable, minable = pcall(function()
    return entity.minable
  end)
  record["minable"] = ok_minable and minable == true
  local inventory = chest_inventory_of(entity)
  if inventory ~= nil then
    record.item_count = inventory.get_item_count()
  end
  if entity.type == "ammo-turret" then
    record.ammo_categories =
      mission_api.entity_ammo_categories(entity.prototype)
    record.ammo_count = 0
    local ammo = mission_api.turret_ammo_inventory(entity)
    if ammo ~= nil then
      record.ammo_count = ammo.get_item_count()
      for index = 1, #ammo do
        local stack = ammo[index]
        if stack.valid_for_read then
          record.ammo_name = stack.name
          break
        end
      end
    end
  end
  local burner, fuel = vehicle_burner(entity)
  if burner ~= nil then
    local categories = {}
    local ok_categories, accepted = pcall(function()
      return burner.fuel_categories
    end)
    if ok_categories and type(accepted) == "table" then
      -- Keyed by category name in 2.x; a list of names or of category
      -- prototypes is read as well, so a changed API does not hide them.
      for key, value in pairs(accepted) do
        local name = nil
        if type(key) == "string" then
          if value then
            name = key
          end
        else
          name = prototype_name(value)
        end
        if name ~= nil and name ~= "" then
          table.insert(categories, name)
        end
      end
    end
    table.sort(categories)
    record.fuel_categories = categories
    record.fuel_count = fuel.get_item_count()
    for index = 1, #fuel do
      local stack = fuel[index]
      if stack.valid_for_read then
        record.fuel_name = stack.name
        break
      end
    end
  end
  return record
end

-- Every fuel item in this game with its fuel category and how many the
-- force's registered depots on this surface hold.
local function fuel_items_in_depots(force, surface)
  local stock = total_supply_items(force.name, surface.name)
  local items = {}
  for name, prototype in pairs(prototypes.item) do
    -- 2.1 names several categories per item (fuel_categories); 2.0 had one.
    local categories = item_fuel_categories(prototype)
    if #categories == 0 then
      local ok, raw = pcall(function()
        return prototype.fuel_category
      end)
      local single = ok and prototype_name(raw) or nil
      if single ~= nil and single ~= "" then
        categories = {single}
      end
    end
    local ok_value, value = pcall(function()
      return prototype.fuel_value
    end)
    local burns = not ok_value or value == nil or (tonumber(value) or 0) > 0
    if #categories > 0 and burns then
      table.insert(items, {
        name = name,
        category = categories[1],
        categories = categories,
        stock = tonumber(stock[name]) or 0
      })
    end
  end
  table.sort(items, function(left, right)
    return left.name < right.name
  end)
  return items
end

-- Every ammunition item in this game with its category and how many the
-- force's registered depots on this surface hold.
local function ammo_items_in_depots(force, surface)
  local stock = total_supply_items(force.name, surface.name)
  local items = {}
  for name, prototype in pairs(prototypes.item) do
    local category = mission_api.item_ammo_category(prototype)
    if category ~= nil then
      table.insert(items, {
        name = name,
        category = category,
        stock = tonumber(stock[name]) or 0
      })
    end
  end
  table.sort(items, function(left, right)
    return left.name < right.name
  end)
  return items
end

mission_api.bridge_factory_entities = function(payload)
  local surface, force, center, radius, area =
    model_scope(payload, 32, MAX_MODEL_RADIUS)
  local mode = trim(payload.mode)
  if mode == "" then
    mode = "all"
  end
  if mode ~= "all" and mode ~= "damaged" and mode ~= "upgradeable" and
    mode ~= "turrets" and mode ~= "vehicles" then
    return {ok = false, error = "unsupported factory entity mode: " .. mode}
  end
  local filter = {area = area, force = force}
  local names = string_list(payload.names)
  local types = string_list(payload.types)
  if #names > 0 then
    filter.name = names
  end
  if #types > 0 then
    filter.type = types
  end
  local found = surface.find_entities_filtered(filter)
  local selected = {}
  local chains = {}
  local replacements = {}
  local groups = mode == "upgradeable" and replacement_groups() or {}
  for _, entity in pairs(found) do
    if entity.valid and entity.unit_number ~= nil and
      entity.type ~= "character" and entity.type ~= "entity-ghost" and
      entity.type ~= "tile-ghost" then
      local keep = mode == "all"
      if mode == "damaged" then
        local health, maximum = health_of(entity)
        keep = health ~= nil and health < maximum
      elseif mode == "upgradeable" then
        local ok_next, next_prototype = pcall(function()
          return entity.prototype.next_upgrade
        end)
        keep = ok_next and next_prototype ~= nil
        if replacements[entity.name] == nil then
          replacements[entity.name] =
            mission_api.replacement_candidates(entity.prototype, groups)
        end
        keep = keep or #replacements[entity.name] > 0
      elseif mode == "turrets" then
        keep = entity.type == "ammo-turret"
      elseif mode == "vehicles" then
        keep = vehicle_burner(entity) ~= nil
      end
      if keep then
        table.insert(selected, entity)
      end
    end
  end
  table.sort(selected, function(left, right)
    return left.unit_number < right.unit_number
  end)
  local cursor = tonumber(payload.cursor) or 0
  local limit = clamp(tonumber(payload.limit) or 200, 1, 500)
  local companion_index = mission_api.companion_unit_index()
  local records = {}
  local next_cursor = nil
  for _, entity in ipairs(selected) do
    if entity.unit_number > cursor then
      if #records >= limit then
        next_cursor = records[#records].unit_number
        break
      end
      table.insert(records, entity_record(entity, companion_index))
      if mode == "upgradeable" and chains[entity.name] == nil then
        chains[entity.name] = mission_api.upgrade_chain(entity.prototype)
      end
    end
  end
  -- Only the names on this page, and never an empty list: an empty Lua table
  -- reaches the service as an object, not a list.
  local sent_replacements = {}
  for _, record in ipairs(records) do
    local candidates = replacements[record.name]
    if candidates ~= nil and #candidates > 0 then
      sent_replacements[record.name] = candidates
    end
  end
  local repair_tools = {}
  if mode == "damaged" then
    for name, prototype in pairs(prototypes.item) do
      if prototype.type == "repair-tool" then
        local ok_durability, durability = pcall(function()
          return prototype.get_durability()
        end)
        if not ok_durability then
          ok_durability, durability = pcall(function()
            return prototype.durability
          end)
        end
        table.insert(repair_tools, {
          name = name,
          durability = ok_durability and tonumber(durability) or 0
        })
      end
    end
    table.sort(repair_tools, function(left, right)
      return left.name < right.name
    end)
  end
  return {
    ok = true,
    entities = records,
    next_cursor = next_cursor,
    total = #selected,
    upgrade_chains = chains,
    replacements = sent_replacements,
    repair_tools = repair_tools,
    ammo_items = mode == "turrets" and
      ammo_items_in_depots(force, surface) or {},
    fuel_items = mode == "vehicles" and
      fuel_items_in_depots(force, surface) or {},
    surface = surface.name,
    force = force.name,
    center = position_to_table(center),
    radius = radius,
    tick = game.tick
  }
end

local function belt_contents(entity, counts)
  local carried = false
  local ok_lines, line_count = pcall(function()
    return entity.get_max_transport_line_index()
  end)
  if not ok_lines then
    return false
  end
  for index = 1, line_count do
    local ok_line, contents = pcall(function()
      return entity.get_transport_line(index).get_contents()
    end)
    if ok_line then
      for name, count in pairs(contents_to_counts(contents)) do
        if count > 0 then
          counts[name] = (counts[name] or 0) + count
          carried = true
        end
      end
    end
  end
  return carried
end

mission_api.bridge_factory_model = function(payload)
  local surface, force, center, radius, area =
    model_scope(payload, 96, MAX_MODEL_RADIUS)
  local found = surface.find_entities_filtered({area = area, force = force})
  local companion_index = mission_api.companion_unit_index()
  local entity_counts = {}
  local type_counts = {}
  local belt_items = {}
  local belt_tiles = 0
  local belt_tiles_carrying = 0
  local belt_samples = 0
  local networks = {}
  local machine_status = {}
  local recipes = {}
  local containers = {}
  local tanks = {}
  local roboports = {}
  local chunks = {}
  local damaged_count = 0
  local upgradeable = {}
  local processed = 0
  local status_names = {}
  for name, value in pairs(defines.entity_status) do
    status_names[value] = name
  end
  for _, entity in pairs(found) do
    if processed >= MAX_MODEL_ENTITIES then
      break
    end
    if entity.valid and entity.type ~= "character" and
      entity.type ~= "entity-ghost" and entity.type ~= "tile-ghost" then
      processed = processed + 1
      entity_counts[entity.name] = (entity_counts[entity.name] or 0) + 1
      type_counts[entity.type] = (type_counts[entity.type] or 0) + 1
      local chunk_key = tostring(math.floor(entity.position.x / 32)) .. ":" ..
        tostring(math.floor(entity.position.y / 32))
      chunks[chunk_key] = (chunks[chunk_key] or 0) + 1
      local health, maximum = health_of(entity)
      if health ~= nil and health < maximum then
        damaged_count = damaged_count + 1
      end
      local ok_next, next_prototype = pcall(function()
        return entity.prototype.next_upgrade
      end)
      if ok_next and next_prototype ~= nil then
        upgradeable[entity.name] = upgradeable[entity.name] or {
          count = 0,
          next_upgrade = next_prototype.name
        }
        upgradeable[entity.name].count = upgradeable[entity.name].count + 1
      end
      if BELT_TYPES[entity.type] then
        belt_tiles = belt_tiles + 1
        if belt_samples < MAX_BELT_SAMPLES then
          belt_samples = belt_samples + 1
          if belt_contents(entity, belt_items) then
            belt_tiles_carrying = belt_tiles_carrying + 1
          end
        end
      elseif entity.type == "electric-pole" then
        local ok_network, network_id = pcall(function()
          return entity.electric_network_id
        end)
        if ok_network and network_id ~= nil then
          local key = tostring(network_id)
          networks[key] = networks[key] or {id = network_id, poles = 0}
          networks[key].poles = networks[key].poles + 1
        end
      elseif CRAFTER_TYPES[entity.type] then
        local status = status_names[entity.status] or "unknown"
        machine_status[status] = (machine_status[status] or 0) + 1
        local ok_recipe, recipe = pcall(function()
          return entity.get_recipe()
        end)
        if ok_recipe and recipe ~= nil then
          recipes[recipe.name] = (recipes[recipe.name] or 0) + 1
        end
      elseif entity.type == "container" or
        entity.type == "logistic-container" then
        local inventory = chest_inventory_of(entity)
        if inventory ~= nil and inventory.get_item_count() > 0 then
          table.insert(containers, {
            unit_number = entity.unit_number,
            name = entity.name,
            position = position_to_table(entity.position),
            contents = inventory_to_table(inventory),
            item_count = inventory.get_item_count(),
            companion_role = companion_index[entity.unit_number]
          })
        end
      elseif entity.type == "storage-tank" then
        local ok_fluids, fluids = pcall(function()
          return entity.get_fluid_contents()
        end)
        if ok_fluids and fluids ~= nil and next(fluids) ~= nil then
          table.insert(tanks, {
            unit_number = entity.unit_number,
            name = entity.name,
            position = position_to_table(entity.position),
            contents = fluids,
            companion_role = companion_index[entity.unit_number]
          })
        end
      elseif entity.type == "roboport" then
        local construction_radius = 0
        local logistic_radius = 0
        pcall(function()
          construction_radius = entity.logistic_cell.construction_radius
          logistic_radius = entity.logistic_cell.logistic_radius
        end)
        table.insert(roboports, {
          unit_number = entity.unit_number,
          name = entity.name,
          position = position_to_table(entity.position),
          construction_radius = construction_radius,
          logistic_radius = logistic_radius
        })
      end
    end
  end
  table.sort(containers, function(left, right)
    if left.item_count ~= right.item_count then
      return left.item_count > right.item_count
    end
    return left.unit_number < right.unit_number
  end)
  local container_total = #containers
  while #containers > 60 do
    table.remove(containers)
  end
  while #tanks > 40 do
    table.remove(tanks)
  end
  while #roboports > 40 do
    table.remove(roboports)
  end
  local network_list = {}
  for _, key in ipairs(sorted_keys(networks)) do
    table.insert(network_list, networks[key])
  end
  local occupied_chunks = {}
  for _, key in ipairs(sorted_keys(chunks)) do
    local chunk_x, chunk_y = key:match("^(-?%d+):(-?%d+)$")
    table.insert(occupied_chunks, {
      x = tonumber(chunk_x),
      y = tonumber(chunk_y),
      entities = chunks[key]
    })
  end
  local depots = {}
  for _, chest in pairs(ensure_storage().supply_chests[supply_key(force.name)] or {}) do
    if chest.surface == surface.name then
      table.insert(depots, {
        unit_number = chest.unit_number,
        name = chest.name,
        position = chest.position
      })
    end
  end
  table.sort(depots, function(left, right)
    return (tonumber(left.unit_number) or 0) < (tonumber(right.unit_number) or 0)
  end)
  return {
    ok = true,
    factory_model = {
      surface = surface.name,
      force = force.name,
      center = position_to_table(center),
      radius = radius,
      tick = game.tick,
      truncated = processed >= MAX_MODEL_ENTITIES,
      entity_total = processed,
      entity_counts = entity_counts,
      type_counts = type_counts,
      belts = {
        tiles = belt_tiles,
        tiles_carrying = belt_tiles_carrying,
        sampled = belt_samples,
        items = belt_items
      },
      power_networks = network_list,
      machine_status = machine_status,
      recipes = recipes,
      containers = containers,
      container_total = container_total,
      tanks = tanks,
      roboports = roboports,
      occupied_chunks = occupied_chunks,
      damaged_count = damaged_count,
      upgradeable = upgradeable,
      supply_depots = depots
    }
  }
end

local function inserter_swings_per_minute(inserter)
  local rotation = nil
  pcall(function()
    rotation = inserter.prototype.get_inserter_rotation_speed(inserter.quality)
  end)
  if rotation == nil then
    pcall(function()
      rotation = inserter.prototype.inserter_rotation_speed
    end)
  end
  local hand = 1
  pcall(function()
    local bonus = inserter.force.inserter_stack_size_bonus or 0
    if inserter.prototype.bulk then
      bonus = inserter.force.bulk_inserter_capacity_bonus or bonus
    end
    hand = 1 + bonus
  end)
  return (tonumber(rotation) or 0.014) * 3600 * hand
end

local function crafter_rate_per_minute(machine, item)
  local rate = nil
  pcall(function()
    local recipe = machine.get_recipe()
    if recipe == nil then
      return
    end
    for _, product in pairs(recipe.products or {}) do
      if product.type == "item" and product.name == item then
        local amount = product.amount or
          (((product.amount_min or 0) + (product.amount_max or 0)) / 2)
        -- 2.1 names this independent_probability; 2.0 used probability.
        local probability = product.independent_probability or
          product["probability"] or 1
        rate = amount * probability *
          machine.crafting_speed / recipe.energy * 60
      end
    end
  end)
  return rate
end

-- Conservative sustained-rate estimate for a chest that already holds `item`.
local function chest_supply_estimate(surface, chest, item, count)
  local total = 0
  local feeders = 0
  local basis = "stock"
  local reach = 4
  local nearby = {
    {chest.position.x - reach, chest.position.y - reach},
    {chest.position.x + reach, chest.position.y + reach}
  }
  for _, inserter in pairs(surface.find_entities_filtered({
    area = nearby,
    type = "inserter",
    force = chest.force
  })) do
    local ok_target, target = pcall(function()
      return inserter.drop_target
    end)
    if ok_target and target ~= nil and target.valid and
      target.unit_number == chest.unit_number then
      local capacity = inserter_swings_per_minute(inserter)
      local source = nil
      pcall(function()
        source = inserter.pickup_target
      end)
      local contribution = capacity * 0.5
      if source ~= nil and source.valid and CRAFTER_TYPES[source.type] then
        local machine_rate = crafter_rate_per_minute(source, item)
        if machine_rate ~= nil then
          contribution = math.min(capacity, machine_rate)
        else
          contribution = 0
        end
      end
      if contribution > 0 then
        total = total + contribution
        feeders = feeders + 1
        basis = "inserter-fed"
      end
    end
  end
  for _, drill in pairs(surface.find_entities_filtered({
    area = nearby,
    type = "mining-drill",
    force = chest.force
  })) do
    local ok_target, target = pcall(function()
      return drill.drop_target
    end)
    if ok_target and target ~= nil and target.valid and
      target.unit_number == chest.unit_number then
      local speed = 0.25
      pcall(function()
        speed = drill.prototype.mining_speed
      end)
      total = total + speed * 60
      feeders = feeders + 1
      basis = "drill-fed"
    end
  end
  if feeders == 0 then
    -- A stock-only chest is treated as a ten-minute reserve.
    total = count / 10
  end
  return math.floor(clamp(total, 0, 120)), basis, feeders
end

mission_api.discover_sources = function(payload)
  local surface, force, center, radius, area =
    model_scope(payload, 128, MAX_DISCOVERY_RADIUS)
  local wanted = {}
  local filtered = false
  for _, name in ipairs(string_list(payload.items)) do
    wanted[name] = true
    filtered = true
  end
  local minimum_stock = math.max(1, tonumber(payload.minimum_stock) or 50)
  local companion_index = mission_api.companion_unit_index()
  local inputs = {}
  for _, chest in pairs(surface.find_entities_filtered({
    area = area,
    type = CONTAINER_TYPES,
    force = force
  })) do
    local inventory = chest.valid and chest.unit_number ~= nil and
      companion_index[chest.unit_number] == nil and
      chest_inventory_of(chest) or nil
    if inventory ~= nil then
      local counts = inventory_to_table(inventory)
      local total = 0
      local dominant = nil
      for _, name in ipairs(sorted_keys(counts)) do
        total = total + counts[name]
        if dominant == nil or counts[name] > counts[dominant] then
          dominant = name
        end
      end
      if dominant ~= nil and counts[dominant] >= total * 0.9 and
        (not filtered or wanted[dominant]) then
        local rate, basis, feeders = chest_supply_estimate(
          surface,
          chest,
          dominant,
          counts[dominant]
        )
        if rate >= 1 and (feeders > 0 or counts[dominant] >= minimum_stock) then
          table.insert(inputs, {
            unit_number = chest.unit_number,
            entity_name = chest.name,
            position = position_to_table(chest.position),
            item = dominant,
            count = counts[dominant],
            rate_per_minute = rate,
            basis = basis,
            sustained = feeders > 0,
            feeders = feeders,
            distance = distance(chest.position, center)
          })
        end
      end
    end
  end
  table.sort(inputs, function(left, right)
    if left.sustained ~= right.sustained then
      return left.sustained
    end
    if left.rate_per_minute ~= right.rate_per_minute then
      return left.rate_per_minute > right.rate_per_minute
    end
    return left.unit_number < right.unit_number
  end)
  local fluids = {}
  for _, tank in pairs(surface.find_entities_filtered({
    area = area,
    type = "storage-tank",
    force = force
  })) do
    if tank.valid and tank.unit_number ~= nil and
      companion_index[tank.unit_number] == nil then
      local ok_fluids, contents = pcall(function()
        return tank.get_fluid_contents()
      end)
      local names = ok_fluids and sorted_keys(contents or {}) or {}
      if #names == 1 and (not filtered or wanted[names[1]]) and
        (tonumber(contents[names[1]]) or 0) >= 1000 then
        local amount = tonumber(contents[names[1]]) or 0
        table.insert(fluids, {
          unit_number = tank.unit_number,
          entity_name = tank.name,
          position = position_to_table(tank.position),
          fluid = names[1],
          amount = amount,
          rate_per_minute = math.floor(clamp(amount / 10, 1, 1200)),
          fluidbox_index = 1,
          basis = "stock",
          sustained = false,
          distance = distance(tank.position, center)
        })
      end
    end
  end
  table.sort(fluids, function(left, right)
    if left.amount ~= right.amount then
      return left.amount > right.amount
    end
    return left.unit_number < right.unit_number
  end)
  local limit = clamp(tonumber(payload.limit) or 60, 1, 200)
  while #inputs > limit do
    table.remove(inputs)
  end
  while #fluids > limit do
    table.remove(fluids)
  end
  return {
    surface = surface.name,
    force = force.name,
    center = position_to_table(center),
    radius = radius,
    inputs = inputs,
    fluid_inputs = fluids
  }
end

mission_api.bridge_discover_sources = function(payload)
  local result = mission_api.discover_sources(payload)
  result.ok = true
  return result
end

-- Registers discovered sources as normal input contracts. The contract only
-- records where material may be taken from; building against it still needs an
-- approved plan revision. `/fc input remove` undoes it.
mission_api.adopt_sources = function(payload)
  local state = ensure_storage()
  local force = get_force(payload.force)
  local surface = get_surface(payload.surface)
  local owner = tonumber(payload.player_index) or 0
  local adopted = {}
  local skipped = {}
  for _, candidate in ipairs(payload.inputs or {}) do
    local entity = resolve_entity({
      unit_number = candidate.unit_number,
      name = candidate.entity_name,
      position = candidate.position,
      surface = surface.name
    })
    local item = trim(candidate.item)
    local rate = math.floor(tonumber(candidate.rate_per_minute) or 0)
    local inventory = entity ~= nil and entity.valid and
      entity.force.name == force.name and
      entity.surface.name == surface.name and
      chest_inventory_of(entity) or nil
    if inventory == nil or prototypes.item[item] == nil or rate < 1 or
      inventory.get_item_count(item) < 1 then
      table.insert(skipped, {
        unit_number = candidate.unit_number,
        item = item,
        reason = "source no longer holds this item"
      })
    else
      local ok_endpoint, endpoint_or_error, duplicate =
        mission_api.store_input_endpoint(entity, item, rate, owner, nil)
      if ok_endpoint then
        if not duplicate then
          endpoint_or_error.discovered = true
          endpoint_or_error.discovery_basis = trim(candidate.basis)
        end
        table.insert(adopted, endpoint_or_error)
      else
        table.insert(skipped, {
          unit_number = candidate.unit_number,
          item = item,
          reason = tostring(endpoint_or_error)
        })
      end
    end
  end
  local adopted_fluids = {}
  for _, candidate in ipairs(payload.fluid_inputs or {}) do
    local entity = resolve_entity({
      unit_number = candidate.unit_number,
      name = candidate.entity_name,
      position = candidate.position,
      surface = surface.name
    })
    local fluid = trim(candidate.fluid)
    local rate = math.floor(tonumber(candidate.rate_per_minute) or 0)
    if entity == nil or not entity.valid or
      entity.force.name ~= force.name or
      entity.surface.name ~= surface.name or
      prototypes.fluid[fluid] == nil or rate < 1 then
      table.insert(skipped, {
        unit_number = candidate.unit_number,
        fluid = fluid,
        reason = "fluid source is unavailable"
      })
    else
      local ok_endpoint, endpoint_or_error, duplicate =
        mission_api.store_fluid_endpoint(entity, fluid, rate, owner, "")
      if ok_endpoint then
        if not duplicate then
          endpoint_or_error.discovered = true
        end
        table.insert(adopted_fluids, endpoint_or_error)
      else
        table.insert(skipped, {
          unit_number = candidate.unit_number,
          fluid = fluid,
          reason = tostring(endpoint_or_error)
        })
      end
    end
  end
  if #adopted > 0 or #adopted_fluids > 0 then
    add_event("sources_discovered", {
      force = force.name,
      surface = surface.name,
      player_index = owner,
      input_count = #adopted,
      fluid_count = #adopted_fluids
    })
  end
  return {
    ok = true,
    input_endpoints = adopted,
    fluid_endpoints = adopted_fluids,
    skipped = skipped,
    registered_inputs = state.input_endpoints ~= nil and #adopted or 0
  }
end

mission_api.bridge_adopt_sources = mission_api.adopt_sources

-- `/fc sources` lists what the companion found near the player;
-- `/fc sources adopt` registers every sustained candidate.
mission_api.sources_command = function(player, parameters)
  local found = mission_api.discover_sources({
    surface = player.surface.name,
    force = player.force.name,
    center = position_to_table(player.position),
    radius = 128
  })
  if #found.inputs == 0 and #found.fluid_inputs == 0 then
    print_to_player(
      player,
      "No unregistered chests or tanks with usable stock within 128 tiles."
    )
    return
  end
  if string.lower(trim(parameters)) == "adopt" then
    local response = mission_api.adopt_sources({
      surface = player.surface.name,
      force = player.force.name,
      player_index = player.index,
      inputs = found.inputs,
      fluid_inputs = found.fluid_inputs
    })
    print_to_player(
      player,
      "Registered " .. tostring(#response.input_endpoints) ..
        " item sources and " .. tostring(#response.fluid_endpoints) ..
        " fluid sources. Use /fc input list to review them."
    )
    return
  end
  local lines = {}
  for index, candidate in ipairs(found.inputs) do
    if index > 12 then
      break
    end
    table.insert(
      lines,
      candidate.item .. " ~" .. tostring(candidate.rate_per_minute) ..
        "/min (" .. candidate.basis .. ", " .. candidate.entity_name ..
        " at " .. string.format(
          "%.0f,%.0f",
          candidate.position.x,
          candidate.position.y
        ) .. ")"
    )
  end
  for index, candidate in ipairs(found.fluid_inputs) do
    if index > 6 then
      break
    end
    table.insert(
      lines,
      candidate.fluid .. " ~" .. tostring(candidate.rate_per_minute) ..
        "/min (tank at " .. string.format(
          "%.0f,%.0f",
          candidate.position.x,
          candidate.position.y
        ) .. ")"
    )
  end
  print_to_player(
    player,
    "Sources found: " .. table.concat(lines, "; ") ..
      ". Run /fc sources adopt to register them."
  )
end
