local _ENV = require("fc.runtime_environment")

function serialize_ingredient(ingredient)
  return {
    name = ingredient.name,
    type = ingredient.type or "item",
    amount = ingredient.amount or ingredient.amount_min or 1,
    fluidbox_index = ingredient.fluidbox_index,
    minimum_temperature = ingredient.minimum_temperature,
    maximum_temperature = ingredient.maximum_temperature,
    catalyst_amount = ingredient.catalyst_amount,
    ignored_by_productivity = ingredient.ignored_by_productivity
  }
end

-- Factorio 2.1 replaced product.probability with independent_probability and
-- a shared_probability {min, max} window. The expected yield per craft is the
-- product of the two, which is what the planners consume as "probability".
function product_probability(product)
  local independent = tonumber(product.independent_probability)
  local shared = product.shared_probability
  local window = 1
  if type(shared) == "table" then
    window = (tonumber(shared.max) or 1) - (tonumber(shared.min) or 0)
  end
  return math.max(0, (independent or 1) * window)
end

function recipe_categories(recipe)
  local result = {}
  local ok_categories, categories = pcall(function()
    return recipe.categories
  end)
  if ok_categories and categories ~= nil then
    for category, value in pairs(categories) do
      if type(category) == "number" then
        table.insert(result, tostring(value))
      elseif value then
        table.insert(result, tostring(category))
      end
    end
  end
  if #result == 0 then
    table.insert(result, "crafting")
  end
  table.sort(result)
  return result
end

function entity_crafting_speed(prototype)
  local ok_speed, speed = pcall(function()
    return prototype.crafting_speed
  end)
  if ok_speed and speed ~= nil then
    return speed
  end
  local ok_method, method_speed = pcall(function()
    return prototype.get_crafting_speed()
  end)
  if ok_method then
    return method_speed
  end
  return nil
end

function placement_item_name(prototype)
  local ok_items, place_items = pcall(function()
    return prototype.items_to_place_this
  end)
  if ok_items and place_items ~= nil and place_items[1] ~= nil then
    return place_items[1].name
  end
  return prototype.name
end

function item_is_available(force, item_name)
  local recipe = force.recipes[item_name]
  return recipe == nil or recipe.enabled
end

function serialize_fluidboxes(prototype)
  local ok_boxes, raw_boxes = pcall(function()
    return prototype.fluidbox_prototypes
  end)
  if not ok_boxes or raw_boxes == nil then
    return {}
  end
  local result = {}

  local function append_fluidbox(fluidbox)
    local ok_type, production_type = pcall(function()
      return fluidbox.production_type
    end)
    if not ok_type or production_type == nil then
      return false
    end
    local connections = {}
    local ok_connections, raw_connections = pcall(function()
      return fluidbox.pipe_connections
    end)
    if ok_connections and raw_connections ~= nil then
      for _, connection in pairs(raw_connections) do
        local positions = {}
        local ok_positions, raw_positions = pcall(function()
          return connection.positions
        end)
        if ok_positions and raw_positions ~= nil then
          for _, position in pairs(raw_positions) do
            table.insert(positions, position_to_table(position))
          end
        else
          local ok_position, position = pcall(function()
            return connection.position
          end)
          if ok_position and position ~= nil then
            table.insert(positions, position_to_table(position))
          end
        end
        local ok_connection_type, connection_type = pcall(function()
          return connection.connection_type
        end)
        local ok_flow, flow_direction = pcall(function()
          return connection.flow_direction
        end)
        local ok_direction, direction = pcall(function()
          return connection.direction
        end)
        table.insert(connections, {
          positions = positions,
          connection_type = ok_connection_type and connection_type or "normal",
          flow_direction = ok_flow and flow_direction or "input-output",
          direction = ok_direction and direction or defines.direction.north
        })
      end
    end
    local ok_filter, filter = pcall(function()
      return fluidbox.filter
    end)
    local ok_index, index = pcall(function()
      return fluidbox.index
    end)
    table.insert(result, {
      index = ok_index and index or (#result + 1),
      production_type = production_type,
      filter = ok_filter and filter and filter.name or nil,
      pipe_connections = connections
    })
    return true
  end

  for _, fluidbox in pairs(raw_boxes) do
    if not append_fluidbox(fluidbox) and type(fluidbox) == "table" then
      for _, variant in pairs(fluidbox) do
        append_fluidbox(variant)
      end
    end
  end
  table.sort(result, function(left, right)
    if tonumber(left.index) ~= tonumber(right.index) then
      return tonumber(left.index) < tonumber(right.index)
    end
    return tostring(left.production_type) < tostring(right.production_type)
  end)
  return result
end

function prototype_energy_source(prototype)
  if mission_api.safe_property(prototype, "burner_prototype", nil) ~= nil then
    return "burner"
  end
  if mission_api.safe_property(prototype, "electric_energy_source_prototype", nil) ~= nil then
    return "electric"
  end
  if mission_api.safe_property(prototype, "fluid_energy_source_prototype", nil) ~= nil then
    return "fluid"
  end
  if mission_api.safe_property(prototype, "heat_energy_source_prototype", nil) ~= nil then
    return "heat"
  end
  if mission_api.safe_property(prototype, "void_energy_source_prototype", nil) ~= nil then
    return "void"
  end
  return nil
end

function prototype_fuel_categories(prototype)
  local burner = mission_api.safe_property(prototype, "burner_prototype", nil)
  local result = {}
  if burner ~= nil then
    for category, enabled in pairs(mission_api.safe_property(burner, "fuel_categories", {}) or {}) do
      if type(category) == "number" then
        table.insert(result, tostring(enabled))
      elseif enabled then
        table.insert(result, tostring(category))
      end
    end
  end
  table.sort(result)
  return result
end

function item_fuel_categories(prototype)
  -- Factorio 2.1 lets one item burn in several fuel categories.
  local result = {}
  for key, value in pairs(mission_api.safe_property(prototype, "fuel_categories", {}) or {}) do
    if type(key) == "number" then
      table.insert(result, tostring(value))
    elseif value then
      table.insert(result, tostring(key))
    end
  end
  table.sort(result)
  return result
end

function prototype_name_of(value)
  if value == nil then
    return nil
  end
  if type(value) == "string" then
    return value
  end
  return mission_api.safe_property(value, "name", nil)
end

function inserter_reach(prototype)
  local pickup = mission_api.safe_property(prototype, "inserter_pickup_position", nil)
  if pickup == nil then
    return nil
  end
  local x = tonumber(pickup.x or pickup[1]) or 0
  local y = tonumber(pickup.y or pickup[2]) or 0
  return math.max(math.abs(x), math.abs(y))
end

function container_inventory_size(prototype)
  local ok, size = pcall(function()
    return prototype.get_inventory_size(defines.inventory.chest)
  end)
  if ok and size ~= nil then
    return size
  end
  return nil
end

function bridge_catalog(payload)
  local catalog_type = tostring(payload.catalog_type or "recipes")
  local force = get_force(payload.force)
  if catalog_type == "recipes" then
    local keys = sorted_keys(force.recipes)
    local first, last, next_cursor = page_bounds(payload, #keys)
    local result = {}
    for index = first, last do
      local recipe = force.recipes[keys[index]]
      if recipe ~= nil and recipe.valid and not recipe.hidden then
        local ingredients = {}
        for _, ingredient in pairs(recipe.ingredients or {}) do
          table.insert(ingredients, serialize_ingredient(ingredient))
        end
        local products = {}
        for _, product in pairs(recipe.products or {}) do
          table.insert(products, {
            name = product.name,
            type = product.type or "item",
            amount = product.amount or product.amount_min or 1,
            amount_min = product.amount_min,
            amount_max = product.amount_max,
            extra_count_fraction = product.extra_count_fraction,
            probability = product_probability(product),
            fluidbox_index = product.fluidbox_index,
            temperature = product.temperature,
            catalyst_amount = product.catalyst_amount,
            ignored_by_productivity = product.ignored_by_productivity
          })
        end
        local surface_conditions = {}
        local ok_conditions, conditions = pcall(function()
          return recipe.prototype.surface_conditions
        end)
        if ok_conditions and conditions ~= nil then
          for _, condition in pairs(conditions) do
            table.insert(surface_conditions, {
              property = condition.property,
              min = condition.min,
              max = condition.max
            })
          end
        end
        table.insert(result, {
          name = recipe.name,
          energy = recipe.energy,
          enabled = recipe.enabled,
          hidden = recipe.hidden,
          categories = recipe_categories(recipe),
          ingredients = ingredients,
          products = products,
          surface_conditions = surface_conditions
        })
      end
    end
    return {ok = true, recipes = result, next_cursor = next_cursor}
  end

  if catalog_type == "machines" then
    local candidates = {}
    for name, prototype in pairs(prototypes.entity or {}) do
      local speed = entity_crafting_speed(prototype)
      local ok_categories, categories = pcall(function()
        return prototype.crafting_categories
      end)
      local supported_type = prototype.type == "assembling-machine" or
        prototype.type == "furnace" or prototype.type == "rocket-silo"
      if supported_type and speed ~= nil and speed > 0 and ok_categories and categories ~= nil then
        candidates[name] = prototype
      end
    end
    local keys = sorted_keys(candidates)
    local first, last, next_cursor = page_bounds(payload, #keys)
    local result = {}
    for index = first, last do
      local prototype = candidates[keys[index]]
      local categories = {}
      for category, value in pairs(prototype.crafting_categories or {}) do
        if type(category) == "number" then
          table.insert(categories, tostring(value))
        else
          table.insert(categories, tostring(category))
        end
      end
      table.sort(categories)
      local item_name = prototype.name
      local place_items = prototype.items_to_place_this or {}
      if place_items[1] ~= nil and place_items[1].name ~= nil then
        item_name = place_items[1].name
      end
      local collision_box = prototype.collision_box
      table.insert(result, {
        name = prototype.name,
        item = item_name,
        entity_type = prototype.type,
        crafting_speed = entity_crafting_speed(prototype),
        categories = categories,
        available = item_is_available(force, item_name),
         collision_box = {
           left_top = position_to_table(collision_box.left_top or collision_box[1]),
           right_bottom = position_to_table(collision_box.right_bottom or collision_box[2])
         },
         fluidboxes = serialize_fluidboxes(prototype),
          energy_usage_kw = (prototype.energy_usage or 0) * 60 / 1000,
          energy_source = prototype_energy_source(prototype),
          fuel_categories = prototype_fuel_categories(prototype),
          fixed_recipe = prototype_name_of(
            mission_api.safe_property(prototype, "fixed_recipe", nil)
          ),
          hidden = mission_api.safe_property(prototype, "hidden", false),
          rocket_parts_required = tonumber(mission_api.safe_property(
            prototype,
            "rocket_parts_required",
            0
          )) or 0
       })
    end
    return {ok = true, machines = result, next_cursor = next_cursor}
  end

  if catalog_type == "items" then
    local keys = sorted_keys(prototypes.item or {})
    local first, last, next_cursor = page_bounds(payload, #keys)
    local result = {}
    for index = first, last do
      local prototype = prototypes.item[keys[index]]
      table.insert(result, {
        name = prototype.name,
        stack_size = prototype.stack_size,
        available = item_is_available(force, prototype.name),
        hidden = mission_api.safe_property(prototype, "hidden", false),
        fuel_value_kj = (tonumber(mission_api.safe_property(
          prototype,
          "fuel_value",
          0
        )) or 0) / 1000,
        fuel_categories = item_fuel_categories(prototype),
        ammo_category = mission_api.item_ammo_category(prototype),
        burnt_result = prototype_name_of(
          mission_api.safe_property(prototype, "burnt_result", nil)
        ),
        spoil_ticks = tonumber(mission_api.safe_property(
          prototype,
          "spoil_ticks",
          0
        )) or 0,
        spoil_result = mission_api.safe_property(
          mission_api.safe_property(prototype, "spoil_result", nil),
          "name",
          nil
        )
      })
    end
    return {ok = true, items = result, next_cursor = next_cursor}
  end

  if catalog_type == "entities" then
    local candidates = {}
    for name, prototype in pairs(prototypes.entity or {}) do
      local ok_items, place_items = pcall(function()
        return prototype.items_to_place_this
      end)
      if ok_items and place_items ~= nil and place_items[1] ~= nil then
        candidates[name] = prototype
      end
    end
    local keys = sorted_keys(candidates)
    local first, last, next_cursor = page_bounds(payload, #keys)
    local result = {}
    for index = first, last do
      local prototype = candidates[keys[index]]
      local item_name = placement_item_name(prototype)
      local collision_box = prototype.collision_box
      local ok_supply, supply = pcall(function()
        return prototype.get_supply_area_distance()
      end)
      if not ok_supply or supply == nil then
        ok_supply, supply = pcall(function()
          return prototype.supply_area_distance
        end)
      end
      local ok_wire, wire = pcall(function()
        return prototype.get_max_wire_distance()
      end)
      if not ok_wire or wire == nil then
        ok_wire, wire = pcall(function()
          return prototype.max_wire_distance
        end)
      end
      local ok_belt, belt_speed = pcall(function()
        return prototype.belt_speed
      end)
      local ok_rotation, rotation_speed = pcall(function()
        return prototype.get_inserter_rotation_speed()
      end)
      if not ok_rotation or rotation_speed == nil then
        ok_rotation, rotation_speed = pcall(function()
          return prototype.inserter_rotation_speed
        end)
      end
      local ok_extension, extension_speed = pcall(function()
        return prototype.get_inserter_extension_speed()
      end)
      if not ok_extension or extension_speed == nil then
        ok_extension, extension_speed = pcall(function()
          return prototype.inserter_extension_speed
        end)
      end
      local ok_mining, mining_speed = pcall(function()
        return prototype.mining_speed
      end)
      if not ok_mining or mining_speed == nil then
        ok_mining, mining_speed = pcall(function()
          return prototype.mining_drill_speed
        end)
      end
      table.insert(result, {
        name = prototype.name,
        type = prototype.type,
        item = item_name,
        available = item_is_available(force, item_name),
        supply_area_distance = ok_supply and supply or 0,
        max_wire_distance = ok_wire and wire or 0,
        belt_speed = ok_belt and belt_speed or 0,
        inserter_rotation_speed = ok_rotation and rotation_speed or 0,
        inserter_extension_speed = ok_extension and extension_speed or 0,
         mining_speed = ok_mining and mining_speed or 0,
         max_underground_distance = mission_api.safe_property(
           prototype,
           "max_underground_distance",
           nil
         ),
         related_underground_belt = prototype_name_of(
           mission_api.safe_property(prototype, "related_underground_belt", nil)
         ),
         inserter_reach = inserter_reach(prototype),
         inserter_bulk = mission_api.safe_property(prototype, "bulk", nil),
         inventory_size = container_inventory_size(prototype),
         logistic_mode = prototype.type == "logistic-container" and
           mission_api.safe_property(prototype, "logistic_mode", nil) or nil,
         energy_source = prototype_energy_source(prototype),
         hidden = mission_api.safe_property(prototype, "hidden", false),
         fluid_capacity = mission_api.safe_property(prototype, "fluid_capacity", nil),
         fluidboxes = serialize_fluidboxes(prototype),
         ammo_categories = prototype.type == "ammo-turret" and
           mission_api.entity_ammo_categories(prototype) or nil,
         collision_box = {
          left_top = position_to_table(collision_box.left_top or collision_box[1]),
          right_bottom = position_to_table(collision_box.right_bottom or collision_box[2])
        }
      })
    end
    return {ok = true, entities = result, next_cursor = next_cursor}
  end

  if catalog_type == "resources" then
    local candidates = {}
    for name, prototype in pairs(prototypes.entity or {}) do
      if prototype.type == "resource" then
        candidates[name] = prototype
      end
    end
    local keys = sorted_keys(candidates)
    local first, last, next_cursor = page_bounds(payload, #keys)
    local result = {}
    for index = first, last do
      local prototype = candidates[keys[index]]
      local ok_mineable, mineable = pcall(function()
        return prototype.mineable_properties
      end)
      mineable = ok_mineable and mineable or {}
      local products = {}
      for _, product in pairs(mineable.products or {}) do
        table.insert(products, {
          name = product.name,
          type = product.type or "item",
          amount = product.amount or product.amount_min or 1,
          probability = product_probability(product)
        })
      end
      table.sort(products, function(left, right)
        return tostring(left.type) .. ":" .. tostring(left.name) <
          tostring(right.type) .. ":" .. tostring(right.name)
      end)
      local ok_category, category = pcall(function()
        return prototype.resource_category
      end)
      table.insert(result, {
        name = prototype.name,
        category = ok_category and category or "basic-solid",
        mining_time = tonumber(mineable.mining_time) or 1,
        products = products,
        required_fluid = mineable.required_fluid,
        fluid_amount = tonumber(mineable.fluid_amount) or 0
      })
    end
    return {ok = true, resources = result, next_cursor = next_cursor}
  end

  if catalog_type == "fluids" then
    local keys = sorted_keys(prototypes.fluid or {})
    local first, last, next_cursor = page_bounds(payload, #keys)
    local result = {}
    for index = first, last do
      local prototype = prototypes.fluid[keys[index]]
      table.insert(result, {
        name = prototype.name,
        default_temperature = prototype.default_temperature,
        max_temperature = prototype.max_temperature,
        hidden = mission_api.safe_property(prototype, "hidden", false)
      })
    end
    return {ok = true, fluids = result, next_cursor = next_cursor}
  end

  if catalog_type == "mods" then
    local keys = sorted_keys(script.active_mods or {})
    local first, last, next_cursor = page_bounds(payload, #keys)
    local result = {}
    for index = first, last do
      table.insert(result, {
        name = keys[index],
        version = tostring(script.active_mods[keys[index]])
      })
    end
    return {ok = true, mods = result, next_cursor = next_cursor}
  end

  return {ok = false, error = "unknown catalog type: " .. catalog_type}
end

mission_api.safe_property = function(value, key, default)
  local ok, result = pcall(function()
    return value[key]
  end)
  if ok and result ~= nil then
    return result
  end
  return default
end

mission_api.technology_prerequisites = function(technology)
  local names = {}
  local seen = {}
  local prerequisites = mission_api.safe_property(technology, "prerequisites", nil)
  if prerequisites == nil then
    prerequisites = mission_api.safe_property(technology.prototype, "prerequisites", {})
  end
  for key, prerequisite in pairs(prerequisites or {}) do
    local name
    if type(prerequisite) == "string" then
      name = prerequisite
    elseif prerequisite ~= nil then
      name = mission_api.safe_property(prerequisite, "name", nil)
    end
    if name == nil and type(key) == "string" then
      name = key
    end
    if name ~= nil and not seen[tostring(name)] then
      seen[tostring(name)] = true
      table.insert(names, tostring(name))
    end
  end
  table.sort(names)
  return names
end

mission_api.technology_effects = function(technology)
  local result = {}
  local effects = mission_api.safe_property(technology, "effects", nil)
  if effects == nil then
    effects = mission_api.safe_property(technology.prototype, "effects", {})
  end
  for _, effect in pairs(effects or {}) do
    local serialized = {}
    for _, key in ipairs({
      "type",
      "recipe",
      "modifier",
      "ammo_category",
      "turret_id",
      "laboratory_productivity",
      "quality",
      "change"
    }) do
      local value = mission_api.safe_property(effect, key, nil)
      if value ~= nil then
        local value_type = type(value)
        if value_type == "string" or value_type == "number" or value_type == "boolean" then
          serialized[key] = value
        else
          local name = mission_api.safe_property(value, "name", nil)
          if name ~= nil then
            serialized[key] = tostring(name)
          end
        end
      end
    end
    if next(serialized) ~= nil then
      table.insert(result, serialized)
    end
  end
  table.sort(result, function(left, right)
    return tostring(left.type or "") .. ":" .. tostring(left.recipe or "") <
      tostring(right.type or "") .. ":" .. tostring(right.recipe or "")
  end)
  return result
end

mission_api.technology_science_ingredients = function(technology)
  local result = {}
  local ingredients = mission_api.safe_property(technology, "research_unit_ingredients", nil)
  if ingredients == nil then
    ingredients = mission_api.safe_property(technology.prototype, "research_unit_ingredients", {})
  end
  for _, ingredient in pairs(ingredients or {}) do
    local name = mission_api.safe_property(ingredient, "name", nil)
    local amount = tonumber(mission_api.safe_property(ingredient, "amount", 1)) or 1
    if name ~= nil then
      result[tostring(name)] = amount
    end
  end
  return result
end

mission_api.serialize_research_trigger = function(technology)
  local trigger = mission_api.safe_property(technology.prototype, "research_trigger", nil)
  if trigger == nil then
    return {}
  end
  local result = {}
  for _, key in ipairs({
    "type",
    "item",
    "count",
    "entity",
    "entities",
    "craft_item",
    "capture_spawner",
    "send_item_to_orbit"
  }) do
    local value = mission_api.safe_property(trigger, key, nil)
    if value ~= nil then
      if type(value) == "string" or type(value) == "number" or type(value) == "boolean" then
        result[key] = value
      elseif key == "entities" then
        -- Factorio 2.1 lists the entities a mine-entity trigger accepts.
        local names = {}
        for _, entry in ipairs(value) do
          local name = type(entry) == "string" and entry or
            mission_api.safe_property(entry, "name", nil)
          if name ~= nil then
            table.insert(names, tostring(name))
          end
        end
        if #names > 0 then
          result.entities = names
          result.entity = result.entity or names[1]
        end
      else
        local name = mission_api.safe_property(value, "name", nil)
        if name ~= nil then
          result[key] = tostring(name)
        end
      end
    end
  end
  return result
end

mission_api.technology_is_military = function(name, effects)
  local lowered = string.lower(tostring(name or ""))
  if string.find(lowered, "military", 1, true) or
    string.find(lowered, "weapon", 1, true) or
    string.find(lowered, "artillery", 1, true) or
    string.find(lowered, "shooting%-speed") or
    string.find(lowered, "physical%-projectile%-damage") then
    return true
  end
  for _, effect in ipairs(effects or {}) do
    if effect.ammo_category ~= nil or effect.turret_id ~= nil then
      return true
    end
  end
  return false
end

mission_api.serialize_technology = function(technology)
  local prototype = technology.prototype
  local effects = mission_api.technology_effects(technology)
  local count = mission_api.safe_property(technology, "research_unit_count", nil)
  if count == nil then
    count = mission_api.safe_property(prototype, "research_unit_count", 0)
  end
  local time = mission_api.safe_property(technology, "research_unit_energy", nil)
  if time == nil then
    time = mission_api.safe_property(prototype, "research_unit_energy", 0)
  end
  local max_level = tonumber(mission_api.safe_property(prototype, "max_level", 0)) or 0
  return {
    name = technology.name,
    researched = technology.researched,
    enabled = technology.enabled,
    level = tonumber(technology.level) or 0,
    max_level = max_level,
    prerequisites = mission_api.technology_prerequisites(technology),
    effects = effects,
    science_ingredients = mission_api.technology_science_ingredients(technology),
    unit_count = tonumber(count) or 0,
    unit_time = tonumber(time) or 0,
    research_trigger = mission_api.serialize_research_trigger(technology),
    military = mission_api.technology_is_military(technology.name, effects)
  }
end

mission_api.bridge_technologies = function(payload)
  local force = get_force(payload.force)
  local keys = sorted_keys(force.technologies)
  local first, last, next_cursor = page_bounds(payload, #keys)
  local result = {}
  for index = first, last do
    local technology = force.technologies[keys[index]]
    if technology ~= nil and technology.valid then
      table.insert(result, mission_api.serialize_technology(technology))
    end
  end
  return {
    ok = true,
    force = force.name,
    technologies = result,
    next_cursor = next_cursor
  }
end

mission_api.simple_digest = function(value)
  local hash = 5381
  for index = 1, #value do
    hash = (hash * 33 + string.byte(value, index)) % 4294967296
  end
  return string.format("fc-cap-v1-%08x", hash)
end

mission_api.capability_snapshot = function(force)
  local recipes = {}
  for name, recipe in pairs(force.recipes) do
    if recipe.valid and recipe.enabled and not recipe.hidden then
      table.insert(recipes, name)
    end
  end
  table.sort(recipes)

  local machines = {}
  local entities = {}
  for name, prototype in pairs(prototypes.entity or {}) do
    local place_items = mission_api.safe_property(prototype, "items_to_place_this", {})
    if place_items ~= nil and place_items[1] ~= nil then
      local item_name = placement_item_name(prototype)
      if item_is_available(force, item_name) then
        table.insert(entities, name)
        local speed = entity_crafting_speed(prototype)
        if speed ~= nil and speed > 0 and (
          prototype.type == "assembling-machine" or
          prototype.type == "furnace" or
          prototype.type == "rocket-silo"
        ) then
          table.insert(machines, name)
        end
      end
    end
  end
  table.sort(machines)
  table.sort(entities)

  local surfaces = surface_names()
  table.sort(surfaces)
  local technologies = researched_technologies(force)
  table.sort(technologies)
  local modifiers = {}
  for _, key in ipairs({
    "bulk_inserter_capacity_bonus",
    "inserter_stack_size_bonus",
    "laboratory_productivity_bonus",
    "laboratory_speed_modifier",
    "mining_drill_productivity_bonus",
    "worker_robots_speed_modifier",
    "worker_robots_storage_bonus"
  }) do
    local value = mission_api.safe_property(force, key, nil)
    if type(value) == "number" then
      modifiers[key] = value
    end
  end
  local canonical = {
    "force=" .. force.name,
    "recipes=" .. table.concat(recipes, ","),
    "machines=" .. table.concat(machines, ","),
    "entities=" .. table.concat(entities, ","),
    "surfaces=" .. table.concat(surfaces, ","),
    "technologies=" .. table.concat(technologies, ",")
  }
  for _, key in ipairs(sorted_keys(modifiers)) do
    table.insert(canonical, key .. "=" .. tostring(modifiers[key]))
  end
  local fingerprint = mission_api.simple_digest(table.concat(canonical, "|"))
  ensure_storage().capability_fingerprints[force.name] = {
    fingerprint = fingerprint,
    tick = game.tick
  }
  return {
    force = force.name,
    tick = game.tick,
    fingerprint = fingerprint,
    recipes = recipes,
    machines = machines,
    entities = entities,
    surfaces = surfaces,
    technologies = technologies,
    modifiers = modifiers,
    current_research = force.current_research and force.current_research.name or nil,
    research_queue = (function()
      local queue = {}
      for _, technology in pairs(force.research_queue or {}) do
        table.insert(queue, technology.name)
      end
      return queue
    end)()
  }
end

mission_api.bridge_capabilities = function(payload)
  return {ok = true, capabilities = mission_api.capability_snapshot(get_force(payload.force))}
end

function bridge_observe(payload)
  local category = tostring(payload.category or "overview")
  local player = find_player(payload.player_index)
  if player == nil then
    player = game.connected_players[1]
  end
  local force = player and player.force or get_force(payload.force)
  local surface = player and player.surface or get_surface(payload.surface)
  local player_index = player and player.index or tonumber(payload.player_index) or 0
  local data
  if category == "overview" then
    data = build_snapshot(payload)
  elseif category == "production" then
    data = production_summary(force, surface)
  elseif category == "power" then
    local center = player and player.position or
      table_to_position(payload.center) or {x = 0, y = 0}
    local radius = tonumber(payload.radius) or 128
    local machines, power = machine_and_power_summary(
      force,
      surface,
      center,
      radius
    )
    local groups = machine_groups_summary(force, surface, center, radius)
    -- generated_watts only counts generators; an energy interface or an
    -- idle network still is a source poles can connect machines to.
    power.sources = groups.power_sources
    power.live_networks = groups.live_power_networks
    power.electric_poles = groups.electric_poles
    data = {power = power, machine_status = machines}
  elseif category == "machines" then
    local center = player and player.position or
      table_to_position(payload.center) or {x = 0, y = 0}
    data = machine_groups_summary(
      force,
      surface,
      center,
      tonumber(payload.radius) or 128
    )
  elseif category == "logistics" then
    data = {
      supply_chests = supply_summaries(),
      logistics = player and logistic_summary(player) or {available = false, items = {}}
    }
  elseif category == "workers" then
    data = {workers = worker_summaries(), tasks = task_summaries()}
  elseif category == "threats" then
    local center = player and player.position or {x = 0, y = 0}
    data = {
      pollution = surface.get_pollution(center),
      enemies = enemy_summary(surface, center, tonumber(payload.radius) or 256)
    }
  else
    return {ok = false, error = "unknown observation category: " .. category}
  end
  return {
    ok = true,
    observation = {
      category = category,
      tick = game.tick,
      force = force.name,
      surface = surface.name,
      player_index = player_index,
      data = data
    }
  }
end

