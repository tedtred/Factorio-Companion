local _ENV = require("fc.runtime_environment")

function inventory_counts(player)
  local counts = {}
  local inventory = player.get_main_inventory and player.get_main_inventory()
  if inventory == nil or not inventory.valid then
    return counts
  end

  local contents = inventory.get_contents()
  for name, count in pairs(contents) do
    if type(count) == "table" and count.name ~= nil then
      counts[count.name] = (counts[count.name] or 0) + (count.count or 0)
    else
      counts[name] = count
    end
  end
  return counts
end

function researched_technologies(force)
  local technologies = {}
  for name, technology in pairs(force.technologies) do
    if technology.researched then
      table.insert(technologies, name)
    end
  end
  table.sort(technologies)
  return technologies
end

function nearby_entity_summary(surface, force, position, radius)
  local area = {
    {position.x - radius, position.y - radius},
    {position.x + radius, position.y + radius}
  }
  local entities = surface.find_entities_filtered({area = area, force = force})
  local by_name = {}
  local by_type = {}
  local limit = math.min(#entities, MAX_SNAPSHOT_ENTITIES)
  for index = 1, limit do
    local entity = entities[index]
    by_name[entity.name] = (by_name[entity.name] or 0) + 1
    by_type[entity.type] = (by_type[entity.type] or 0) + 1
  end
  return {
    radius = radius,
    sampled = limit,
    total = #entities,
    by_name = by_name,
    by_type = by_type
  }
end

function enemy_summary(surface, position, radius)
  local area = {
    {position.x - radius, position.y - radius},
    {position.x + radius, position.y + radius}
  }
  return {
    radius = radius,
    enemy_units = surface.count_entities_filtered({area = area, force = "enemy", type = {"unit", "unit-spawner", "turret"}})
  }
end

function surface_names()
  local names = {}
  for _, surface in pairs(game.surfaces) do
    table.insert(names, surface.name)
  end
  return names
end

function planet_names()
  local names = {}
  if game.planets == nil then
    return names
  end
  for name, _ in pairs(game.planets) do
    table.insert(names, name)
  end
  return names
end

function top_flow_rates(statistics, prototype_table, limit)
  local values = {}
  local precision = defines.flow_precision_index.one_minute or 1
  for name, _ in pairs(prototype_table or {}) do
    local ok_input, input = pcall(function()
      return statistics.get_flow_count({
        name = name,
        category = "input",
        precision_index = precision
      })
    end)
    local ok_output, output = pcall(function()
      return statistics.get_flow_count({
        name = name,
        category = "output",
        precision_index = precision
      })
    end)
    input = ok_input and input or 0
    output = ok_output and output or 0
    if math.abs(input) > 0.001 or math.abs(output) > 0.001 then
      table.insert(values, {name = name, input_per_minute = input, output_per_minute = output})
    end
  end
  table.sort(values, function(a, b)
    return math.max(math.abs(a.input_per_minute), math.abs(a.output_per_minute)) >
      math.max(math.abs(b.input_per_minute), math.abs(b.output_per_minute))
  end)
  local result = {}
  for index = 1, math.min(limit or 50, #values) do
    result[values[index].name] = {
      input_per_minute = values[index].input_per_minute,
      output_per_minute = values[index].output_per_minute
    }
  end
  return result
end

function production_summary(force, surface)
  local result = {items = {}, fluids = {}}
  local ok_items, item_statistics = pcall(function()
    return force.get_item_production_statistics(surface)
  end)
  if ok_items and item_statistics ~= nil then
    result.items = top_flow_rates(item_statistics, prototypes.item, 60)
  end
  local ok_fluids, fluid_statistics = pcall(function()
    return force.get_fluid_production_statistics(surface)
  end)
  if ok_fluids and fluid_statistics ~= nil then
    result.fluids = top_flow_rates(fluid_statistics, prototypes.fluid, 40)
  end
  return result
end

function machine_and_power_summary(force, surface, center, radius)
  local area = {
    {center.x - radius, center.y - radius},
    {center.x + radius, center.y + radius}
  }
  local entities = surface.find_entities_filtered({
    area = area,
    force = force,
    type = {
      "assembling-machine",
      "furnace",
      "mining-drill",
      "lab",
      "agricultural-tower",
      "rocket-silo",
      "generator",
      "reactor",
      "solar-panel",
      "accumulator"
    }
  })
  local status = {
    total = 0,
    working = 0,
    no_power = 0,
    low_power = 0,
    no_input = 0,
    full_output = 0,
    other = 0
  }
  local generated_joules_per_tick = 0
  for index = 1, math.min(#entities, MAX_SNAPSHOT_ENTITIES) do
    local entity = entities[index]
    status.total = status.total + 1
    local entity_status = entity.status
    if entity_status == defines.entity_status.working or entity_status == defines.entity_status.normal then
      status.working = status.working + 1
    elseif entity_status == defines.entity_status.no_power then
      status.no_power = status.no_power + 1
    elseif entity_status == defines.entity_status.low_power then
      status.low_power = status.low_power + 1
    elseif entity_status == defines.entity_status.no_ingredients or
      entity_status == defines.entity_status.no_input_fluid or
      entity_status == defines.entity_status.item_ingredient_shortage then
      status.no_input = status.no_input + 1
    elseif entity_status == defines.entity_status.full_output then
      status.full_output = status.full_output + 1
    else
      status.other = status.other + 1
    end
    local ok_energy, generated = pcall(function()
      return entity.energy_generated_last_tick
    end)
    if ok_energy and generated ~= nil then
      generated_joules_per_tick = generated_joules_per_tick + generated
    end
  end
  local powered = status.total - status.no_power - status.low_power
  local satisfaction = status.total > 0 and powered / status.total or 1
  return status, {
    satisfaction = satisfaction,
    sampled_entities = status.total,
    generated_watts = generated_joules_per_tick * 60
  }
end

local POWER_SOURCE_TYPES = {
  "electric-energy-interface",
  "generator",
  "solar-panel",
  "burner-generator",
  "fusion-generator"
}

local entity_status_names = nil

function entity_status_name(status)
  if status == nil then
    return "none"
  end
  if entity_status_names == nil then
    entity_status_names = {}
    for name, value in pairs(defines.entity_status) do
      entity_status_names[value] = name
    end
  end
  return entity_status_names[status] or "other"
end

function crafting_recipe(entity)
  local recipe = nil
  pcall(function()
    recipe = entity.get_recipe()
  end)
  return recipe
end

-- Machines grouped by what they make, with the status the player sees on
-- each and what one machine makes at full speed. This is what lets a request
-- about existing machines ("double my gears", "why is it idle") be answered
-- from the world instead of guessed.
function machine_groups_summary(force, surface, center, radius)
  local area = {
    {center.x - radius, center.y - radius},
    {center.x + radius, center.y + radius}
  }
  local sources = {}
  local live_networks = {}
  local live_network_count = 0
  for _, entity in ipairs(surface.find_entities_filtered({
    area = area,
    force = force,
    type = POWER_SOURCE_TYPES
  })) do
    sources[entity.name] = (sources[entity.name] or 0) + 1
    local network = mission_api.safe_property(entity, "electric_network_id", nil)
    if network ~= nil and not live_networks[network] then
      live_networks[network] = true
      live_network_count = live_network_count + 1
    end
  end
  local entities = surface.find_entities_filtered({
    area = area,
    force = force,
    type = {
      "assembling-machine",
      "furnace",
      "mining-drill",
      "lab",
      "rocket-silo",
      "agricultural-tower"
    }
  })
  local groups = {}
  local by_key = {}
  local without_power = 0
  local sampled = math.min(#entities, MAX_SNAPSHOT_ENTITIES)
  local function rounded(value)
    return math.floor(value * 100 + 0.5) / 100
  end
  for index = 1, sampled do
    local entity = entities[index]
    local recipe = crafting_recipe(entity)
    local recipe_name = recipe and recipe.name or ""
    local key = entity.name .. "|" .. recipe_name
    local group = by_key[key]
    if group == nil then
      group = {
        entity = entity.name,
        type = entity.type,
        recipe = recipe_name,
        count = 0,
        status = {},
        without_power = 0,
        sum_x = 0,
        sum_y = 0
      }
      local speed = tonumber(
        mission_api.safe_property(entity, "crafting_speed", 0)
      ) or 0
      local energy = recipe and tonumber(recipe.energy) or 0
      if speed > 0 and energy > 0 then
        local crafts_per_minute = 60 * speed / energy
        local makes = {}
        for _, product in ipairs(recipe.products or {}) do
          local amount = tonumber(product.amount)
          if amount == nil then
            amount = ((tonumber(product.amount_min) or 0) +
              (tonumber(product.amount_max) or 0)) / 2
          end
          makes[tostring(product.name)] = rounded(
            (makes[tostring(product.name)] or 0) +
              amount * product_probability(product) * crafts_per_minute
          )
        end
        local needs = {}
        for _, ingredient in ipairs(recipe.ingredients or {}) do
          needs[tostring(ingredient.name)] = rounded(
            (tonumber(ingredient.amount) or 0) * crafts_per_minute
          )
        end
        group.each_makes_per_minute_at_full_speed = makes
        group.each_needs_per_minute_at_full_speed = needs
      end
      by_key[key] = group
      table.insert(groups, group)
    end
    group.count = group.count + 1
    group.sum_x = group.sum_x + entity.position.x
    group.sum_y = group.sum_y + entity.position.y
    local status = entity_status_name(entity.status)
    group.status[status] = (group.status[status] or 0) + 1
    if entity.status == defines.entity_status.no_power then
      group.without_power = group.without_power + 1
      without_power = without_power + 1
    end
  end
  for _, group in ipairs(groups) do
    group.around = {
      x = math.floor(group.sum_x / group.count + 0.5),
      y = math.floor(group.sum_y / group.count + 0.5)
    }
    group.sum_x = nil
    group.sum_y = nil
  end
  table.sort(groups, function(left, right)
    if left.recipe ~= right.recipe then
      return left.recipe < right.recipe
    end
    return left.entity < right.entity
  end)
  return {
    center = position_to_table(center),
    radius = radius,
    machine_groups = groups,
    machines_sampled = sampled,
    machines_total = #entities,
    machines_without_power = without_power,
    power_sources = sources,
    live_power_networks = live_network_count,
    electric_poles = surface.count_entities_filtered({
      area = area,
      force = force,
      type = "electric-pole"
    })
  }
end

function logistic_summary(player)
  local result = {available = false, items = {}}
  local ok, network = pcall(function()
    return player.surface.find_logistic_network_by_position(player.position, player.force)
  end)
  if not ok or network == nil then
    return result
  end
  result.available = true
  local ok_contents, contents = pcall(function()
    return network.get_contents()
  end)
  if ok_contents and contents ~= nil then
    result.items = inventory_to_table(contents)
    if next(result.items) == nil then
      for key, value in pairs(contents) do
        if type(value) == "table" and value.name ~= nil then
          result.items[value.name] = (result.items[value.name] or 0) + (value.count or 0)
        elseif type(value) == "number" then
          result.items[tostring(key)] = value
        end
      end
    end
  end
  return result
end

function platform_summaries()
  local result = {}
  for force_name, force in pairs(game.forces) do
    local ok, platforms = pcall(function()
      return force.platforms
    end)
    if ok and platforms ~= nil then
      for _, platform in pairs(platforms) do
        table.insert(result, {
          name = platform.name,
          force = force_name,
          surface = platform.surface and platform.surface.name or nil,
          space_location = platform.space_location and platform.space_location.name or nil,
          destination = platform.destination and platform.destination.name or nil,
          paused = platform.paused or false
        })
      end
    end
  end
  return result
end

function supply_summaries()
  local state = ensure_storage()
  local result = {}
  for force_name, chests in pairs(state.supply_chests) do
    result[force_name] = {}
    for unit_number, chest in pairs(chests) do
      local entity = resolve_entity(chest)
      if entity ~= nil and entity.valid then
        local inventory = entity.get_inventory(defines.inventory.chest)
        table.insert(result[force_name], {
          unit_number = entity.unit_number,
          name = entity.name,
          surface = entity.surface.name,
          position = position_to_table(entity.position),
          inventory = inventory_to_table(inventory)
        })
      end
    end
  end
  return result
end

function input_endpoint_summaries(force_name, surface_name, player_index)
  local result = {}
  local state = ensure_storage()
  local endpoints = state.input_endpoints
  for _, id in ipairs(sorted_keys(endpoints)) do
    local endpoint = endpoints[id]
    local entity = resolve_entity(endpoint)
    if entity ~= nil and entity.valid and
      (force_name == nil or force_name == "" or endpoint.force == force_name) and
      (surface_name == nil or surface_name == "" or endpoint.surface == surface_name) and
      (player_index == nil or player_index == 0 or
        endpoint.owner_player == player_index or endpoint.force == force_name) then
      endpoint.position = position_to_table(entity.position)
      endpoint.direction = entity.direction or endpoint.direction
      local summary = {}
      for key, value in pairs(endpoint) do
        summary[key] = value
      end
      local allocated = 0
      for _, rate in pairs(state.input_rate_allocations[id] or {}) do
        allocated = allocated + (tonumber(rate) or 0)
      end
      local capacity = math.min(
        120,
        math.max(0, tonumber(endpoint.rate_per_minute) or 0)
      )
      local egress_available = true
      local egress_inserter_position =
        table_to_position(endpoint.egress_inserter_position)
      local egress_belt_position =
        table_to_position(endpoint.egress_belt_position)
      if egress_inserter_position ~= nil or egress_belt_position ~= nil then
        if egress_inserter_position == nil or egress_belt_position == nil then
          egress_available = false
        else
          egress_available = entity.surface.can_place_entity({
            name = "inserter",
            position = egress_inserter_position,
            direction = tonumber(endpoint.egress_direction) or
              defines.direction.east,
            force = entity.force
          }) and entity.surface.can_place_entity({
            name = "transport-belt",
            position = egress_belt_position,
            direction = tonumber(endpoint.egress_direction) or
              defines.direction.east,
            force = entity.force
          })
          local offset = ({
            [defines.direction.north] = {x = 0, y = -1},
            [defines.direction.east] = {x = 1, y = 0},
            [defines.direction.south] = {x = 0, y = 1},
            [defines.direction.west] = {x = -1, y = 0}
          })[
            tonumber(endpoint.egress_direction) or defines.direction.east
          ]
          if egress_available and offset ~= nil then
            for distance = 3, 6 do
              if not entity.surface.can_place_entity({
                name = "transport-belt",
                position = {
                  x = entity.position.x + offset.x * distance,
                  y = entity.position.y + offset.y * distance
                },
                direction = tonumber(endpoint.egress_direction) or
                  defines.direction.east,
                force = entity.force
              }) then
                egress_available = false
                break
              end
            end
          end
        end
      end
      summary.allocated_rate_per_minute = allocated
      summary.egress_available = egress_available
      summary.available_rate_per_minute =
        egress_available and math.max(0, capacity - allocated) or 0
      table.insert(result, summary)
    end
  end
  return result
end

mission_api.fluid_endpoint_summaries = function(
  force_name,
  surface_name,
  player_index
)
  local result = {}
  local state = ensure_storage()
  local endpoints = state.fluid_endpoints
  for _, id in ipairs(sorted_keys(endpoints)) do
    local endpoint = endpoints[id]
    local entity = resolve_entity(endpoint)
    if entity ~= nil and entity.valid and
      (force_name == nil or force_name == "" or
        endpoint.force == force_name) and
      (surface_name == nil or surface_name == "" or
        endpoint.surface == surface_name) and
      (player_index == nil or player_index == 0 or
        endpoint.owner_player == player_index or
        endpoint.force == force_name) then
      endpoint.position = position_to_table(entity.position)
      endpoint.direction = entity.direction or endpoint.direction
      local connection_position, connection_direction =
        mission_api.fluid_connection_for_entity(
          entity,
          tonumber(endpoint.fluidbox_index) or 1
        )
      endpoint.connection_position =
        connection_position or endpoint.connection_position
      endpoint.connection_direction =
        connection_direction or endpoint.connection_direction
      local summary = {}
      for key, value in pairs(endpoint) do
        summary[key] = value
      end
      local allocated = 0
      for _, rate in pairs(state.fluid_rate_allocations[id] or {}) do
        allocated = allocated + (tonumber(rate) or 0)
      end
      local capacity = math.max(
        0,
        tonumber(endpoint.rate_per_minute) or 0
      )
      summary.allocated_rate_per_minute = allocated
      summary.available_rate_per_minute =
        math.max(0, capacity - allocated)
      local ok_contents, contents = pcall(function()
        return entity.get_fluid_contents()
      end)
      summary.contents =
        ok_contents and type(contents) == "table" and contents or {}
      table.insert(result, summary)
    end
  end
  return result
end

function site_context_summary(
  force,
  surface,
  center,
  radius,
  resource_sample_limit
)
  radius = math.max(16, math.min(384, tonumber(radius) or 96))
  resource_sample_limit = math.max(
    16,
    math.min(
      MAX_SITE_CONTEXT_RESOURCE_SAMPLES_PER_NAME,
      math.floor(tonumber(resource_sample_limit) or 256)
    )
  )
  local area = {
    {center.x - radius, center.y - radius},
    {center.x + radius, center.y + radius}
  }
  local blockers = {}
  local blocker_total = 0
  local power_poles = {}
  local power_producers = {}
  local resource_totals = {}
  local resource_samples = {}
  local resource_samples_by_name = {}
  local gatherables = {}
  local water_samples = {}
  local water_rows = {}
  local water_coverage_complete = true
  local offshore_pump_placements = {}
  local rail_infrastructure = {
    rails = {},
    signals = {},
    stops = {},
    rolling_stock = {}
  }
  local function mineable_products(prototype)
    local result = {}
    local properties = prototype and prototype.mineable_properties or nil
    for _, product in ipairs(properties and properties.products or {}) do
      table.insert(result, {
        type = tostring(product.type or "item"),
        name = tostring(product.name or ""),
        amount = tonumber(product.amount),
        amount_min = tonumber(product.amount_min),
        amount_max = tonumber(product.amount_max),
        probability = product_probability(product)
      })
    end
    return result
  end
  local entities = surface.find_entities_filtered({area = area})
  table.sort(entities, function(left, right)
    local left_dx = left.position.x - center.x
    local left_dy = left.position.y - center.y
    local right_dx = right.position.x - center.x
    local right_dy = right.position.y - center.y
    local left_distance = left_dx * left_dx + left_dy * left_dy
    local right_distance = right_dx * right_dx + right_dy * right_dy
    if left_distance ~= right_distance then
      return left_distance < right_distance
    end
    if left.position.y ~= right.position.y then
      return left.position.y < right.position.y
    end
    if left.position.x ~= right.position.x then
      return left.position.x < right.position.x
    end
    if left.name ~= right.name then
      return left.name < right.name
    end
    return tostring(left.unit_number or "") < tostring(right.unit_number or "")
  end)
  local function fish_shore_candidates(entity)
    local candidates = {}
    local offsets = {}
    for dx = -10, 10 do
      for dy = -10, 10 do
        local distance_squared = dx * dx + dy * dy
        if distance_squared > 0 and distance_squared <= 100 then
          table.insert(offsets, {
            dx = dx,
            dy = dy,
            distance_squared = distance_squared
          })
        end
      end
    end
    table.sort(offsets, function(left, right)
      if left.distance_squared ~= right.distance_squared then
        return left.distance_squared < right.distance_squared
      end
      if left.dy ~= right.dy then
        return left.dy < right.dy
      end
      return left.dx < right.dx
    end)
    local chest_names = {}
    for _, name in ipairs({"steel-chest", "iron-chest", "wooden-chest"}) do
      if prototypes.entity[name] ~= nil then
        table.insert(chest_names, name)
      end
    end
    local egress_vectors = {
      {dx = 0, dy = -1, direction = defines.direction.north},
      {dx = 1, dy = 0, direction = defines.direction.east},
      {dx = 0, dy = 1, direction = defines.direction.south},
      {dx = -1, dy = 0, direction = defines.direction.west}
    }
    for _, offset in ipairs(offsets) do
      local chest_position = {
        x = math.floor(entity.position.x) + offset.dx + 0.5,
        y = math.floor(entity.position.y) + offset.dy + 0.5
      }
      for _, chest_name in ipairs(chest_names) do
        if surface.can_place_entity({
          name = chest_name,
          position = chest_position,
          force = force,
          build_check_type = defines.build_check_type.manual
        }) then
          for _, vector in ipairs(egress_vectors) do
            local inserter_position = {
              x = chest_position.x + vector.dx,
              y = chest_position.y + vector.dy
            }
            local belt_position = {
              x = chest_position.x + vector.dx * 2,
              y = chest_position.y + vector.dy * 2
            }
            local corridor_clear = surface.can_place_entity({
              name = "inserter",
              position = inserter_position,
              direction = vector.direction,
              force = force,
              build_check_type = defines.build_check_type.manual
            }) and surface.can_place_entity({
              name = "transport-belt",
              position = belt_position,
              direction = vector.direction,
              force = force,
              build_check_type = defines.build_check_type.manual
            })
            for distance_index = 3, 6 do
              local corridor_position = {
                x = chest_position.x + vector.dx * distance_index,
                y = chest_position.y + vector.dy * distance_index
              }
              corridor_clear = corridor_clear and surface.can_place_entity({
                name = "transport-belt",
                position = corridor_position,
                direction = vector.direction,
                force = force,
                build_check_type = defines.build_check_type.manual
              })
            end
            if corridor_clear then
              table.insert(candidates, {
                chest_name = chest_name,
                position = position_to_table(chest_position),
                egress_direction = vector.direction,
                egress_inserter_position =
                  position_to_table(inserter_position),
                egress_belt_position = position_to_table(belt_position),
                gather_distance = math.sqrt(offset.distance_squared)
              })
              if #candidates >= 8 then
                return candidates
              end
            end
          end
        end
      end
    end
    return candidates
  end
  for _, entity in ipairs(surface.find_entities_filtered({
    area = area,
    type = "electric-pole",
    force = force
  })) do
    if #power_poles >= MAX_SITE_CONTEXT_ENTITIES then
      break
    end
    if entity.valid then
      local copper_connection_count = 0
      pcall(function()
        local connector = entity.get_wire_connector(
          defines.wire_connector_id.pole_copper,
          false
        )
        copper_connection_count = connector and
          tonumber(connector.connection_count) or 0
      end)
      table.insert(power_poles, {
        name = entity.name,
        unit_number = entity.unit_number,
        position = position_to_table(entity.position),
        bounding_box = bounding_box_to_table(entity.bounding_box),
        electric_network_id = mission_api.safe_property(
          entity,
          "electric_network_id",
          nil
        ),
        copper_connection_count = copper_connection_count
      })
    end
  end
  for _, entity_type in ipairs({
    "electric-energy-interface",
    "generator",
    "solar-panel",
    "burner-generator",
    "fusion-generator"
  }) do
    for _, entity in ipairs(surface.find_entities_filtered({
      area = area,
      type = entity_type,
      force = force
    })) do
      if entity.valid and #power_producers < MAX_SITE_CONTEXT_ENTITIES then
        table.insert(power_producers, {
          name = entity.name,
          type = entity.type,
          unit_number = entity.unit_number,
          position = position_to_table(entity.position),
          electric_network_id = mission_api.safe_property(
            entity,
            "electric_network_id",
            nil
          ),
          energy = tonumber(mission_api.safe_property(entity, "energy", 0)) or 0
        })
      end
    end
  end
  for _, entity in ipairs(entities) do
    if entity.valid and entity.type == "fish" and
      #gatherables < MAX_SITE_CONTEXT_ENTITIES then
      table.insert(gatherables, {
        id = string.format(
          "%s:%.3f:%.3f",
          entity.name,
          entity.position.x,
          entity.position.y
        ),
        name = entity.name,
        type = entity.type,
        unit_number = entity.unit_number,
        position = position_to_table(entity.position),
        item = "raw-fish",
        amount = 1,
        shore_candidates = fish_shore_candidates(entity)
      })
    end
    if entity.valid and entity.force == force then
      if entity.type == "straight-rail" or
        entity.type == "curved-rail-a" or
        entity.type == "curved-rail-b" or
        entity.type == "half-diagonal-rail" or
        entity.type == "elevated-straight-rail" or
        entity.type == "elevated-curved-rail-a" or
        entity.type == "elevated-curved-rail-b" or
        entity.type == "elevated-half-diagonal-rail" then
        if #rail_infrastructure.rails < MAX_SITE_CONTEXT_ENTITIES then
          local ok_length, segment_length = pcall(function()
            return entity.get_rail_segment_length()
          end)
          table.insert(rail_infrastructure.rails, {
            name = entity.name,
            type = entity.type,
            unit_number = entity.unit_number,
            position = position_to_table(entity.position),
            direction = entity.direction,
            segment_length =
              ok_length and tonumber(segment_length) or nil,
            trains_in_block = tonumber(
              mission_api.safe_property(
                entity,
                "trains_in_block",
                0
              )
            ) or 0
          })
        end
      elseif entity.type == "rail-signal" or
        entity.type == "rail-chain-signal" then
        if #rail_infrastructure.signals < MAX_SITE_CONTEXT_ENTITIES then
          local ok_rails, connected_rails = pcall(function()
            return entity.get_connected_rails()
          end)
          table.insert(rail_infrastructure.signals, {
            name = entity.name,
            type = entity.type,
            unit_number = entity.unit_number,
            position = position_to_table(entity.position),
            direction = entity.direction,
            connected_rail_count =
              ok_rails and #(connected_rails or {}) or 0,
            signal_state = mission_api.safe_property(
              entity,
              "signal_state",
              nil
            )
          })
        end
      elseif entity.type == "train-stop" then
        if #rail_infrastructure.stops < MAX_SITE_CONTEXT_ENTITIES then
          local connected = mission_api.safe_property(
            entity,
            "connected_rail",
            nil
          )
          table.insert(rail_infrastructure.stops, {
            name = entity.name,
            type = entity.type,
            unit_number = entity.unit_number,
            position = position_to_table(entity.position),
            direction = entity.direction,
            station_name = mission_api.safe_property(
              entity,
              "backer_name",
              ""
            ),
            connected_rail_unit_number =
              connected and connected.unit_number or nil,
            connected_rail_position =
              connected and position_to_table(connected.position) or nil
          })
        end
      elseif entity.type == "locomotive" or
        entity.type == "cargo-wagon" or
        entity.type == "fluid-wagon" or
        entity.type == "artillery-wagon" then
        if #rail_infrastructure.rolling_stock <
          MAX_SITE_CONTEXT_ENTITIES then
          local train = mission_api.safe_property(
            entity,
            "train",
            nil
          )
          table.insert(rail_infrastructure.rolling_stock, {
            name = entity.name,
            type = entity.type,
            unit_number = entity.unit_number,
            position = position_to_table(entity.position),
            direction = entity.direction,
            train_id = train and train.id or nil,
            train_state = train and train.state or nil,
            manual_mode = train and train.manual_mode or nil,
            has_path = train and train.has_path or nil,
            station_name = train and train.station and
              train.station.backer_name or nil
          })
        end
      end
    end
    if entity.valid and entity.type ~= "electric-pole" and
      entity.type ~= "character" and entity.type ~= "resource" and
      entity.type ~= "item-entity" and entity.type ~= "corpse" and
      entity.type ~= "fish" then
      blocker_total = blocker_total + 1
      if #blockers < MAX_SITE_CONTEXT_ENTITIES then
        table.insert(blockers, {
          name = entity.name,
          type = entity.type,
          unit_number = entity.unit_number,
          force = entity.force and entity.force.name or nil,
          position = position_to_table(entity.position),
          bounding_box = bounding_box_to_table(entity.bounding_box),
          direction = entity.direction,
          recipe = (entity.type == "assembling-machine" or
            entity.type == "furnace") and
            (crafting_recipe(entity) or {}).name or nil,
          no_power = entity.force == force and
            entity.status == defines.entity_status.no_power or nil,
          mineable_products = mineable_products(entity.prototype),
          belt_to_ground_type = entity.type == "underground-belt" and
            mission_api.safe_property(entity, "belt_to_ground_type", nil) or nil
        })
      end
    end
  end
  local resources = surface.find_entities_filtered({
    area = area,
    type = "resource"
  })
  table.sort(resources, function(left, right)
    if left.name ~= right.name then
      return left.name < right.name
    end
    local left_dx = left.position.x - center.x
    local left_dy = left.position.y - center.y
    local right_dx = right.position.x - center.x
    local right_dy = right.position.y - center.y
    local left_distance = left_dx * left_dx + left_dy * left_dy
    local right_distance = right_dx * right_dx + right_dy * right_dy
    if left_distance ~= right_distance then
      return left_distance < right_distance
    end
    if left.position.y ~= right.position.y then
      return left.position.y < right.position.y
    end
    if left.position.x ~= right.position.x then
      return left.position.x < right.position.x
    end
    return tostring(left.unit_number or "") < tostring(right.unit_number or "")
  end)
  for _, entity in ipairs(resources) do
    if entity.valid then
      local name = tostring(entity.name)
      local placeable_entities = {}
      if prototypes.entity["electric-mining-drill"] ~= nil then
        placeable_entities["electric-mining-drill"] =
          surface.can_place_entity({
            name = "electric-mining-drill",
            position = entity.position,
            force = force,
            build_check_type = defines.build_check_type.manual
          })
      end
      local aggregate = resource_totals[name]
      if aggregate == nil then
        aggregate = {
          name = name,
          entity_count = 0,
          amount = 0,
          minimum_x = entity.position.x,
          minimum_y = entity.position.y,
          maximum_x = entity.position.x,
          maximum_y = entity.position.y
        }
        resource_totals[name] = aggregate
      end
      aggregate.entity_count = aggregate.entity_count + 1
      aggregate.amount = aggregate.amount + (tonumber(entity.amount) or 0)
      aggregate.minimum_x = math.min(aggregate.minimum_x, entity.position.x)
      aggregate.minimum_y = math.min(aggregate.minimum_y, entity.position.y)
      aggregate.maximum_x = math.max(aggregate.maximum_x, entity.position.x)
      aggregate.maximum_y = math.max(aggregate.maximum_y, entity.position.y)
      if #resource_samples < MAX_SITE_CONTEXT_RESOURCE_SAMPLES then
        table.insert(resource_samples, {
          name = name,
          amount = tonumber(entity.amount) or 0,
          position = position_to_table(entity.position),
          placeable_entities = placeable_entities
        })
      end
      resource_samples_by_name[name] = resource_samples_by_name[name] or {}
      if #resource_samples_by_name[name] < resource_sample_limit then
        table.insert(resource_samples_by_name[name], {
          amount = tonumber(entity.amount) or 0,
          position = position_to_table(entity.position),
          placeable_entities = placeable_entities
        })
      end
    end
  end
  local resource_sample_count = 0
  local resource_samples_truncated_by_name = {}
  for name, aggregate in pairs(resource_totals) do
    resource_sample_count = resource_sample_count + aggregate.entity_count
    resource_samples_truncated_by_name[name] =
      aggregate.entity_count > #(resource_samples_by_name[name] or {})
  end
  local resource_patches = {}
  for _, name in ipairs(sorted_keys(resource_totals)) do
    local aggregate = resource_totals[name]
    aggregate.center = {
      x = (aggregate.minimum_x + aggregate.maximum_x) / 2,
      y = (aggregate.minimum_y + aggregate.maximum_y) / 2
    }
    aggregate.bounding_box = {
      left_top_x = aggregate.minimum_x,
      left_top_y = aggregate.minimum_y,
      right_bottom_x = aggregate.maximum_x,
      right_bottom_y = aggregate.maximum_y
    }
    table.insert(resource_patches, aggregate)
  end
  local resource_patch_clusters = {}
  for _, name in ipairs(sorted_keys(resource_samples_by_name)) do
    local samples = resource_samples_by_name[name] or {}
    local visited = {}
    for start_index = 1, #samples do
      if not visited[start_index] then
        local queue = {start_index}
        local queue_index = 1
        visited[start_index] = true
        local cluster = {
          name = name,
          entity_count = 0,
          amount = 0,
          minimum_x = nil,
          minimum_y = nil,
          maximum_x = nil,
          maximum_y = nil
        }
        while queue_index <= #queue do
          local sample_index = queue[queue_index]
          queue_index = queue_index + 1
          local sample = samples[sample_index]
          local position = table_to_position(sample.position)
          if position ~= nil then
            cluster.entity_count = cluster.entity_count + 1
            cluster.amount = cluster.amount +
              (tonumber(sample.amount) or 0)
            cluster.minimum_x = math.min(
              cluster.minimum_x or position.x,
              position.x
            )
            cluster.minimum_y = math.min(
              cluster.minimum_y or position.y,
              position.y
            )
            cluster.maximum_x = math.max(
              cluster.maximum_x or position.x,
              position.x
            )
            cluster.maximum_y = math.max(
              cluster.maximum_y or position.y,
              position.y
            )
            for candidate_index = 1, #samples do
              if not visited[candidate_index] then
                local candidate = table_to_position(
                  samples[candidate_index].position
                )
                if candidate ~= nil and
                  math.abs(candidate.x - position.x) <=
                    12 and
                  math.abs(candidate.y - position.y) <=
                    12 then
                  visited[candidate_index] = true
                  table.insert(queue, candidate_index)
                end
              end
            end
          end
        end
        if cluster.entity_count > 0 then
          cluster.center = {
            x = (cluster.minimum_x + cluster.maximum_x) / 2,
            y = (cluster.minimum_y + cluster.maximum_y) / 2
          }
          cluster.bounding_box = {
            left_top_x = cluster.minimum_x,
            left_top_y = cluster.minimum_y,
            right_bottom_x = cluster.maximum_x,
            right_bottom_y = cluster.maximum_y
          }
          table.insert(resource_patch_clusters, cluster)
        end
      end
    end
  end
  table.sort(resource_patch_clusters, function(left, right)
    if left.name ~= right.name then
      return left.name < right.name
    end
    if left.center.y ~= right.center.y then
      return left.center.y < right.center.y
    end
    return left.center.x < right.center.x
  end)
  local patch_counts = {}
  for _, patch in ipairs(resource_patch_clusters) do
    patch_counts[patch.name] = (patch_counts[patch.name] or 0) + 1
    patch.id = patch.name .. "-patch-" ..
      string.format("%03d", patch_counts[patch.name])
  end
  local tile_step = math.max(4, math.floor(radius / 32))
  for x = math.floor(center.x - radius), math.ceil(center.x + radius), tile_step do
    for y = math.floor(center.y - radius), math.ceil(center.y + radius), tile_step do
      if #water_samples >= 128 then
        break
      end
      local tile = surface.get_tile(x, y)
      if tile ~= nil and tile.valid and
        string.find(string.lower(tile.name), "water", 1, true) ~= nil then
        table.insert(water_samples, {x = x, y = y, tile = tile.name})
      end
    end
    if #water_samples >= 128 then
      break
    end
  end
  local water_left = math.floor(center.x - radius)
  local water_right = math.ceil(center.x + radius)
  local water_top = math.floor(center.y - radius)
  local water_bottom = math.ceil(center.y + radius)
  for y = water_top, water_bottom do
    local run_start = nil
    for x = water_left, water_right do
      local tile = surface.get_tile(x, y)
      local is_water = tile ~= nil and tile.valid and
        string.find(string.lower(tile.name), "water", 1, true) ~= nil
      if is_water and run_start == nil then
        run_start = x
      elseif not is_water and run_start ~= nil then
        if #water_rows >= MAX_WATER_ROW_RUNS then
          water_coverage_complete = false
          break
        end
        table.insert(water_rows, {
          y = y,
          start_x = run_start,
          end_x = x - 1
        })
        run_start = nil
      end
    end
    if not water_coverage_complete then
      break
    end
    if run_start ~= nil then
      if #water_rows >= MAX_WATER_ROW_RUNS then
        water_coverage_complete = false
        break
      end
      table.insert(water_rows, {
        y = y,
        start_x = run_start,
        end_x = water_right
      })
    end
  end
  if prototypes.entity["offshore-pump"] ~= nil then
    local seen_placements = {}
    local offshore_candidates = {}
    for _, sample in ipairs(water_samples) do
      for dx = -2, 2 do
        for dy = -2, 2 do
          local position = {x = sample.x + dx + 0.5, y = sample.y + dy + 0.5}
          for _, direction in ipairs({
            defines.direction.north,
            defines.direction.east,
            defines.direction.south,
            defines.direction.west
          }) do
            local key = tostring(position.x) .. ":" .. tostring(position.y) ..
              ":" .. tostring(direction)
            if not seen_placements[key] and surface.can_place_entity({
              name = "offshore-pump",
              position = position,
              direction = direction,
              force = force,
              build_check_type = defines.build_check_type.manual
            }) then
              seen_placements[key] = true
              table.insert(offshore_candidates, {
                name = "offshore-pump",
                position = position_to_table(position),
                direction = direction,
                water_tile = sample.tile
              })
            end
          end
        end
      end
    end
    table.sort(offshore_candidates, function(left, right)
      local left_dx = left.position.x - center.x
      local left_dy = left.position.y - center.y
      local right_dx = right.position.x - center.x
      local right_dy = right.position.y - center.y
      local left_distance = left_dx * left_dx + left_dy * left_dy
      local right_distance = right_dx * right_dx + right_dy * right_dy
      if left_distance ~= right_distance then
        return left_distance < right_distance
      end
      if left.position.y ~= right.position.y then
        return left.position.y < right.position.y
      end
      if left.position.x ~= right.position.x then
        return left.position.x < right.position.x
      end
      return left.direction < right.direction
    end)
    for index = 1, math.min(16, #offshore_candidates) do
      table.insert(offshore_pump_placements, offshore_candidates[index])
    end
    -- The nearest placements usually sit on one stretch of shore. Also report
    -- the nearest placement of every other 16-tile cell, so the planner can
    -- choose a site beside a different shoreline.
    local seen_cells = {}
    for index = 1, math.min(16, #offshore_candidates) do
      local position = offshore_candidates[index].position
      seen_cells[math.floor(position.x / 16) .. ":" ..
        math.floor(position.y / 16)] = true
    end
    for index = 17, #offshore_candidates do
      if #offshore_pump_placements >= 96 then
        break
      end
      local position = offshore_candidates[index].position
      local cell = math.floor(position.x / 16) .. ":" ..
        math.floor(position.y / 16)
      if not seen_cells[cell] then
        seen_cells[cell] = true
        table.insert(offshore_pump_placements, offshore_candidates[index])
      end
    end
  end
  return {
    force = force.name,
    surface = surface.name,
    center = position_to_table(center),
    radius = radius,
    blockers = blockers,
    blockers_total = blocker_total,
    blockers_truncated = blocker_total > #blockers,
    power_poles = power_poles,
    power_producers = power_producers,
    resource_patches = resource_patches,
    resource_patch_clusters = resource_patch_clusters,
    resource_samples = resource_samples,
    resource_samples_by_name = resource_samples_by_name,
    resource_sample_limit = resource_sample_limit,
    resource_samples_truncated =
      resource_sample_count > #resource_samples,
    resource_samples_truncated_by_name =
      resource_samples_truncated_by_name,
    gatherables = gatherables,
    water_samples = water_samples,
    water_sample_step = tile_step,
    water_rows = water_rows,
    water_coverage_complete = water_coverage_complete,
    water_bounds = {
      left_top_x = water_left,
      left_top_y = water_top,
      right_bottom_x = water_right,
      right_bottom_y = water_bottom
    },
    offshore_pump_placements = offshore_pump_placements,
    rail_infrastructure = rail_infrastructure,
    input_endpoints = input_endpoint_summaries(force.name, surface.name, nil),
    fluid_endpoints =
      mission_api.fluid_endpoint_summaries(
        force.name,
        surface.name,
        nil
      )
  }
end

function bridge_inputs(payload)
  local endpoints = input_endpoint_summaries(
    trim(payload.force),
    trim(payload.surface),
    tonumber(payload.player_index)
  )
  local first, last, next_cursor = page_bounds(payload, #endpoints)
  local result = {}
  for index = first, last do
    table.insert(result, endpoints[index])
  end
  return {ok = true, inputs = result, next_cursor = next_cursor}
end

function bridge_fluid_inputs(payload)
  local endpoints = mission_api.fluid_endpoint_summaries(
    trim(payload.force),
    trim(payload.surface),
    tonumber(payload.player_index)
  )
  local first, last, next_cursor = page_bounds(payload, #endpoints)
  local result = {}
  for index = first, last do
    table.insert(result, endpoints[index])
  end
  return {
    ok = true,
    fluid_inputs = result,
    next_cursor = next_cursor
  }
end

function bridge_site_context(payload)
  local force = get_force(payload.force)
  local surface = get_surface(payload.surface)
  local center = table_to_position(payload.center) or {x = 0, y = 0}
  return {
    ok = true,
    site_context = site_context_summary(
      force,
      surface,
      center,
      payload.radius,
      payload.resource_sample_limit
    )
  }
end

