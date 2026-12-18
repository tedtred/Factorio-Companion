local _ENV = require("fc.runtime_environment")

function validate_task_approval(state, task, action)
  if task.revision_hash == nil or task.revision_hash == "" then
    return true, nil
  end
  local plan = state.plans[task.plan_id]
  if plan == nil then
    return false, "approved plan is missing"
  end
  if plan.status ~= "approved" and plan.status ~= "working" then
    return false, "plan is not approved: " .. tostring(plan.status)
  end
  if plan.approved_revision_hash ~= task.revision_hash then
    return false, "task revision is not the approved plan revision"
  end
  if action.revision_hash ~= nil and action.revision_hash ~= task.revision_hash then
    return false, "action revision does not match the approved plan revision"
  end
  return true, nil
end

function validate_input_contracts(state, task, plan)
  for _, expected in ipairs(plan.input_endpoints or {}) do
    local current = state.input_endpoints[tostring(expected.id or "")]
    if current == nil then
      return false, "input endpoint " .. tostring(expected.id) .. " is no longer registered; create a new revision"
    end
    local entity = resolve_entity(current)
    if entity == nil or not entity.valid then
      return false, "input endpoint " .. tostring(expected.id) .. " no longer exists; create a new revision"
    end
    local expected_position = table_to_position(expected.position)
    if current.unit_number ~= expected.unit_number or current.item ~= expected.item or
      tonumber(current.rate_per_minute) ~= tonumber(expected.rate_per_minute) or
      current.force ~= task.force or current.surface ~= task.surface or
      expected_position == nil or distance(entity.position, expected_position) > 0.1 then
      return false, "input endpoint " .. tostring(expected.id) .. " changed after approval; create a new revision"
    end
    if entity.force.name ~= task.force or entity.surface.name ~= task.surface then
      return false, "input endpoint " .. tostring(expected.id) .. " moved outside the approved force or surface"
    end
  end
  for _, expected in ipairs(plan.fluid_endpoints or {}) do
    local endpoint_id = tostring(expected.id or "")
    local current = state.fluid_endpoints[endpoint_id]
    if current == nil then
      return false,
        "fluid endpoint " .. endpoint_id ..
        " is no longer registered; create a new revision"
    end
    local entity = resolve_entity(current)
    if entity == nil or not entity.valid then
      return false,
        "fluid endpoint " .. endpoint_id ..
        " no longer exists; create a new revision"
    end
    local expected_position = table_to_position(expected.position)
    if current.unit_number ~= expected.unit_number or
      current.fluid ~= expected.fluid or
      tostring(current.name or current.entity_name or "") ~=
        tostring(expected.entity_name or expected.name or "") or
      tonumber(current.rate_per_minute) ~=
        tonumber(expected.rate_per_minute) or
      current.force ~= task.force or current.surface ~= task.surface or
      tonumber(current.fluidbox_index or 1) ~=
        tonumber(expected.fluidbox_index or 1) or
      expected_position == nil or
      distance(entity.position, expected_position) > 0.1 then
      return false,
        "fluid endpoint " .. endpoint_id ..
        " changed after approval; create a new revision"
    end
    if entity.force.name ~= task.force or
      entity.surface.name ~= task.surface then
      return false,
        "fluid endpoint " .. endpoint_id ..
        " moved outside the approved force or surface"
    end
    local ok_contents, contents = pcall(function()
      return entity.get_fluid_contents()
    end)
    if ok_contents and type(contents) == "table" then
      for fluid, amount in pairs(contents) do
        if fluid ~= expected.fluid and (tonumber(amount) or 0) > 0 then
          return false,
            "fluid endpoint " .. endpoint_id .. " now contains " ..
            tostring(fluid) .. "; create a new revision"
        end
      end
    end
  end
  return true, nil
end

function has_power_anchor(task, plan, surface, force)
  for _, action in ipairs(plan.actions or {}) do
    local payload = action.payload or action.action or action
    local parent_position = table_to_position(payload.power_parent_position)
    if parent_position ~= nil and
      (payload.power_parent_action_id == nil or
        tostring(payload.power_parent_action_id) == "") then
      local parent_poles = surface.find_entities_filtered({
        position = parent_position,
        radius = 0.2,
        force = force,
        type = "electric-pole"
      })
      for _, pole in ipairs(parent_poles) do
        if tostring(payload.power_parent_entity or "") == "" or
          pole.name == tostring(payload.power_parent_entity) then
          local ok_network, network_id = pcall(function()
            return pole.electric_network_id
          end)
          if not ok_network or network_id ~= nil then
            return true
          end
        end
      end
    end
  end
  local anchor = table_to_position(task.anchor) or {x = 0, y = 0}
  local area = {{anchor.x - 160, anchor.y - 160}, {anchor.x + 160, anchor.y + 160}}
  local poles = surface.find_entities_filtered({area = area, force = force, type = "electric-pole"})
  if #poles == 0 then
    return false
  end
  local planned_positions = {}
  for _, preview in ipairs(plan.entity_ghosts or {}) do
    if preview.name == "small-electric-pole" or preview.name == "medium-electric-pole" or
      preview.name == "big-electric-pole" or preview.name == "substation" then
      local position = table_to_position(preview.position)
      if position ~= nil then
        planned_positions[string.format("%.2f:%.2f", position.x, position.y)] = true
      end
    end
  end
  for _, pole in ipairs(poles) do
    local key = string.format("%.2f:%.2f", pole.position.x, pole.position.y)
    if not planned_positions[key] then
      local ok_network, network_id = pcall(function()
        return pole.electric_network_id
      end)
      if not ok_network or network_id ~= nil then
        return true
      end
    end
  end
  return false
end

function validate_execution_preconditions(state, task, surface, force)
  local plan = state.plans[task.plan_id]
  if plan == nil then
    return false, "approved plan is missing"
  end
  local ok_inputs, input_error = validate_input_contracts(state, task, plan)
  if not ok_inputs then
    return false, input_error
  end
  if not mission_api.task_uses_bootstrap_supply(task) and
    not mission_api.is_site_work_plan(plan) and
    not has_power_anchor(task, plan, surface, force) then
    return false, "no reachable existing electric-pole anchor remains near the approved footprint"
  end
  local placement_errors = validate_plan_placements(plan, true)
  if #placement_errors > 0 then
    return false, placement_errors[1] .. "; create a new plan revision"
  end
  return true, "input contracts, footprint, approval, and power anchor are valid"
end

function plan_action_payload(action)
  if action == nil then
    return {}
  end
  return action.payload or action.action or action
end

function planned_action_map(plan)
  local result = {}
  for _, action in ipairs(plan.actions or {}) do
    result[tostring(action.id)] = action
  end
  return result
end

function production_input_count(force, surface, item_name)
  local ok_stats, statistics = pcall(function()
    return force.get_item_production_statistics(surface)
  end)
  if not ok_stats or statistics == nil then
    return nil
  end
  local ok_count, count = pcall(function()
    return statistics.get_input_count(item_name)
  end)
  if not ok_count then
    ok_count, count = pcall(function()
      return statistics.get_input_count({name = item_name})
    end)
  end
  if ok_count then
    return tonumber(count) or 0
  end
  return nil
end

function verification_diagnostics(plan, surface, force)
  local diagnostics = {no_power = 0, starvation = 0, output_blockage = 0}
  for _, action in ipairs(plan.actions or {}) do
    local payload = plan_action_payload(action)
    if payload.recipe ~= nil and payload.position ~= nil then
      local entity = surface.find_entity(payload.entity, table_to_position(payload.position))
      if entity ~= nil and entity.valid and entity.force.name == force.name then
        if entity.status == defines.entity_status.no_power or
          entity.status == defines.entity_status.low_power then
          diagnostics.no_power = diagnostics.no_power + 1
        elseif entity.status == defines.entity_status.no_fuel or
          entity.status == defines.entity_status.no_ingredients or
          entity.status == defines.entity_status.no_input_fluid or
          entity.status == defines.entity_status.item_ingredient_shortage then
          diagnostics.starvation = diagnostics.starvation + 1
        elseif entity.status == defines.entity_status.full_output then
          diagnostics.output_blockage = diagnostics.output_blockage + 1
        end
      end
    end
  end
  return diagnostics
end

function connected_entity_at(surface, force, inserter, position)
  if position == nil then
    return nil
  end
  for _, candidate in ipairs(surface.find_entities_filtered({
    position = position,
    force = force
  })) do
    if candidate.valid and candidate ~= inserter and
      candidate.type ~= "electric-pole" and candidate.type ~= "character" and
      candidate.type ~= "unit" and candidate.type ~= "corpse" then
      return candidate
    end
  end
  return nil
end

mission_api.direction_between_tiles = function(left, right)
  if right.x > left.x then
    return defines.direction.east
  elseif right.x < left.x then
    return defines.direction.west
  elseif right.y > left.y then
    return defines.direction.south
  end
  return defines.direction.north
end

mission_api.planned_pipe_nodes_connected = function(left, right)
  local delta_x = right.position.x - left.position.x
  local delta_y = right.position.y - left.position.y
  local distance_tiles = math.abs(delta_x) + math.abs(delta_y)
  if distance_tiles == 1 then
    local toward_right = mission_api.direction_between_tiles(
      left.position,
      right.position
    )
    local toward_left = mission_api.direction_between_tiles(
      right.position,
      left.position
    )
    local left_open = left.entity ~= "pipe-to-ground" or
      left.direction == toward_right
    local right_open = right.entity ~= "pipe-to-ground" or
      right.direction == toward_left
    return left_open and right_open
  end
  if distance_tiles < 2 or distance_tiles > 10 or
    left.entity ~= "pipe-to-ground" or
    right.entity ~= "pipe-to-ground" or
    (delta_x ~= 0 and delta_y ~= 0) then
    return false
  end
  local left_direction = mission_api.direction_between_tiles(
    right.position,
    left.position
  )
  local right_direction = mission_api.direction_between_tiles(
    left.position,
    right.position
  )
  return left.direction == left_direction and
    right.direction == right_direction
end

mission_api.validate_planned_fluid_flow = function(flow, actions)
  local expected_fluid = tostring(flow.item or "")
  local nodes = {}
  local node_by_action = {}
  for _, action_id in ipairs(flow.action_ids or {}) do
    local key = tostring(action_id)
    local action = actions[key]
    local payload = action and plan_action_payload(action) or {}
    if payload.entity == "pipe" or
      payload.entity == "pipe-to-ground" then
      local position = table_to_position(payload.position)
      if position == nil or tostring(payload.fluid or "") ~= expected_fluid then
        return false,
          "fluid flow " .. tostring(flow.id) ..
          " has an invalid pipe action " .. key,
          {}
      end
      if node_by_action[key] == nil then
        local node = {
          action_id = key,
          entity = tostring(payload.entity),
          direction = tonumber(payload.direction) or defines.direction.north,
          position = position,
          fluid = expected_fluid
        }
        node_by_action[key] = node
        table.insert(nodes, node)
      end
    end
  end
  if #nodes == 0 then
    return false,
      "material flow " .. tostring(flow.id) .. " has no pipe actions",
      {}
  end
  local connected = {[nodes[1].action_id] = true}
  local pending = {nodes[1]}
  while #pending > 0 do
    local current = table.remove(pending)
    for _, candidate in ipairs(nodes) do
      if connected[candidate.action_id] == nil and
        mission_api.planned_pipe_nodes_connected(current, candidate) then
        connected[candidate.action_id] = true
        table.insert(pending, candidate)
      end
    end
  end
  for _, node in ipairs(nodes) do
    if connected[node.action_id] == nil then
      return false,
        "fluid flow " .. tostring(flow.id) ..
        " has disconnected pipe action " .. node.action_id,
        nodes
    end
  end
  return true, nil, nodes
end

function verify_structure(plan, surface, force)
  local missing = {}
  local unpowered = {}
  for _, action in ipairs(plan.actions or {}) do
    local payload = plan_action_payload(action)
    if action.type == "build" and payload.entity ~= nil and payload.position ~= nil then
      local position = table_to_position(payload.position)
      local entity = position and surface.find_entity(payload.entity, position) or nil
      local rail_carriage =
        (payload.entity == "locomotive" or
          payload.entity == "cargo-wagon") and
        trim(payload.rail_service_id) ~= ""
      local moving_rail_carriage = rail_carriage and
        mission_api.rail_carriage_action_valid(
          surface,
          force,
          payload
        ) or false
      if (entity == nil or not entity.valid or entity.force.name ~= force.name) and
        not moving_rail_carriage then
        table.insert(missing, tostring(payload.entity) .. "@" .. tostring(position and position.x or "?") ..
          "," .. tostring(position and position.y or "?"))
      elseif not moving_rail_carriage then
        if payload.direction ~= nil and
          not mission_api.entity_direction_matches(
            entity,
            payload.direction
          ) then
          table.insert(
            missing,
            tostring(action.id) .. " " .. tostring(payload.entity) ..
              "@" .. tostring(position.x) .. "," .. tostring(position.y) ..
              " has direction " .. tostring(entity.direction) ..
              " instead of " .. tostring(payload.direction)
          )
        end
        if payload.entity == "underground-belt" and
          payload.belt_to_ground_type ~= nil and
          entity.belt_to_ground_type ~= payload.belt_to_ground_type then
          table.insert(
            missing,
            tostring(action.id) .. " " .. tostring(payload.entity) ..
              "@" .. tostring(position.x) .. "," .. tostring(position.y) ..
              " has underground endpoint type " ..
              tostring(entity.belt_to_ground_type) .. " instead of " ..
              tostring(payload.belt_to_ground_type)
          )
        end
        if (entity.type == "transport-belt" or
          entity.type == "underground-belt") and
          trim(payload.material_item) ~= "" then
          local expected_item = tostring(payload.material_item)
          local contaminated_items = {}
          for line_index = 1, 2 do
            local ok_line, line = pcall(function()
              return entity.get_transport_line(line_index)
            end)
            if ok_line and line ~= nil and line.valid then
              for name, count in pairs(line.get_contents() or {}) do
                local item_name = tostring(name)
                local item_count = tonumber(count) or 0
                if type(count) == "table" then
                  item_name = tostring(count.name or "")
                  item_count = tonumber(count.count) or 0
                end
                if item_name ~= "" and item_name ~= expected_item and
                  item_count > 0 then
                  contaminated_items[item_name] =
                    (contaminated_items[item_name] or 0) + item_count
                end
              end
            end
          end
          if next(contaminated_items) ~= nil then
            local observed = {}
            for _, item_name in ipairs(sorted_keys(contaminated_items)) do
              table.insert(
                observed,
                item_name .. "=" ..
                  tostring(contaminated_items[item_name])
              )
            end
            table.insert(
              missing,
              tostring(action.id) .. " " .. tostring(payload.entity) ..
                "@" .. tostring(position.x) .. "," ..
                tostring(position.y) .. " expected " .. expected_item ..
                " carries off-contract " .. table.concat(observed, ",")
            )
          end
        end
        if entity.type == "electric-pole" and
          payload.power_parent_position ~= nil then
          local parent = mission_api.approved_power_parent(
            surface,
            force,
            payload
          )
          local connected = false
          if parent ~= nil and parent.valid then
            pcall(function()
              local connector = entity.get_wire_connector(
                defines.wire_connector_id.pole_copper,
                false
              )
              local parent_connector = parent.get_wire_connector(
                defines.wire_connector_id.pole_copper,
                false
              )
              connected = connector ~= nil and parent_connector ~= nil and
                connector.is_connected_to(parent_connector)
            end)
          end
          if not connected then
            table.insert(
              missing,
              tostring(action.id) ..
                " is missing its approved electric-pole connection"
            )
          end
        end
        if entity.type == "inserter" then
          if trim(payload.filter_item) ~= "" then
            local configured = nil
            local ok_filter = pcall(function()
              configured = entity.get_filter(1)
            end)
            local configured_name = type(configured) == "table" and
              tostring(configured.name or "") or tostring(configured or "")
            if not ok_filter or
              configured_name ~= tostring(payload.filter_item) or
              entity.inserter_filter_mode ~= "whitelist" or
              entity.use_filters ~= true then
              table.insert(
                missing,
                tostring(payload.entity) ..
                  " has an inactive or incorrect item filter"
              )
            end
          end
          if entity.status == defines.entity_status.no_power or
            entity.status == defines.entity_status.low_power then
            table.insert(unpowered, tostring(payload.entity) .. " has no usable power")
          end
          local pickup_position = entity.pickup_position
          local drop_position = entity.drop_position
          local pickup_entity = connected_entity_at(
            surface,
            force,
            entity,
            pickup_position
          )
          local drop_entity = connected_entity_at(
            surface,
            force,
            entity,
            drop_position
          )
          local rail_transfer =
            payload.rail_station_transfer == true
          if (
            not rail_transfer and
            (pickup_entity == nil or drop_entity == nil)
          ) or (
            rail_transfer and
            pickup_entity == nil and drop_entity == nil
          ) then
            table.insert(
              missing,
              tostring(action.id) .. " " .. tostring(payload.entity) ..
              "@" .. tostring(position.x) .. "," .. tostring(position.y) ..
              " does not connect its approved pickup and drop entities" ..
              " (pickup=" .. tostring(pickup_position and pickup_position.x or "?") ..
              "," .. tostring(pickup_position and pickup_position.y or "?") ..
              ":" .. tostring(pickup_entity and pickup_entity.name or "nil") ..
              " drop=" .. tostring(drop_position and drop_position.x or "?") ..
              "," .. tostring(drop_position and drop_position.y or "?") ..
              ":" .. tostring(drop_entity and drop_entity.name or "nil") .. ")"
            )
          end
        end
        if payload.requires_power == true and
          entity.status == defines.entity_status.no_power then
          table.insert(unpowered, tostring(payload.entity) .. " has no usable power")
        end
        if type(payload.must_power) == "table" then
          for _, target in ipairs(payload.must_power) do
            local target_position = table_to_position(target.position)
            local target_entity = target_position and
              surface.find_entity(tostring(target.name), target_position) or nil
            if target_entity ~= nil and target_entity.valid and
              target_entity.status == defines.entity_status.no_power then
              table.insert(unpowered, tostring(target.name) .. " has no usable power")
            end
          end
        end
        if payload.recipe ~= nil then
          local ok_recipe, recipe = pcall(function()
            return entity.get_recipe()
          end)
          local recipe_name = ok_recipe and recipe and recipe.name or nil
          if recipe_name ~= payload.recipe and not (
            entity.type == "furnace" and recipe_name == nil
          ) then
            table.insert(
              missing,
              tostring(action.id) .. " " .. tostring(payload.entity) ..
              "@" .. tostring(position.x) .. "," .. tostring(position.y) ..
              " has recipe " .. tostring(recipe_name or "nil") ..
              " instead of " .. tostring(payload.recipe)
            )
          end
        end
      end
      if #missing >= 10 then
        break
      end
    end
  end
  if #missing > 0 then
    return false, "structural verification failed: " .. table.concat(missing, ", "), false
  end
  if #unpowered > 0 then
    return false, "structural verification waiting for power: " ..
      table.concat(unpowered, ", "), true
  end
    local actions = planned_action_map(plan)
    local fluid_pipe_by_position = {}
    for _, flow in ipairs(plan.material_flows or {}) do
      if tostring(flow.material_kind or "item") == "fluid" then
        local valid, flow_error, nodes =
          mission_api.validate_planned_fluid_flow(flow, actions)
        if not valid then
          return false, flow_error, false
        end
        for _, node in ipairs(nodes) do
          local key = tostring(math.floor(node.position.x)) .. ":" ..
            tostring(math.floor(node.position.y))
          local existing = fluid_pipe_by_position[key]
          if existing ~= nil and existing.fluid ~= node.fluid then
            return false, "approved fluid routes mix " ..
              existing.fluid .. " with " .. node.fluid, false
          end
          fluid_pipe_by_position[key] = node
        end
      else
      local belt_steps = {}
      for _, action_id in ipairs(flow.action_ids or {}) do
        local action = actions[tostring(action_id)]
        local payload = action and plan_action_payload(action) or {}
        if (payload.entity == "transport-belt" or
          payload.entity == "underground-belt") and payload.position ~= nil then
          table.insert(belt_steps, {
            position = table_to_position(payload.position),
            direction = tonumber(payload.direction),
            entity = payload.entity,
            belt_to_ground_type = payload.belt_to_ground_type
          })
        end
      end
      if #belt_steps == 0 then
        return false, "material flow " .. tostring(flow.id) ..
          " has no transport belt actions", false
      end
      for index = 1, #belt_steps - 1 do
        local current = belt_steps[index]
        local following = belt_steps[index + 1]
        local current_position = current.position
        local following_position = following.position
        local distance_tiles = math.abs(current_position.x - following_position.x) +
          math.abs(current_position.y - following_position.y)
        local underground_pair = current.entity == "underground-belt" and
          following.entity == "underground-belt" and
          current.belt_to_ground_type == "input" and
          following.belt_to_ground_type == "output"
        if underground_pair then
          local aligned = current_position.x == following_position.x or
            current_position.y == following_position.y
          local expected_direction = defines.direction.north
          if following_position.x > current_position.x then
            expected_direction = defines.direction.east
          elseif following_position.x < current_position.x then
            expected_direction = defines.direction.west
          elseif following_position.y > current_position.y then
            expected_direction = defines.direction.south
          end
          if not aligned or distance_tiles < 2 or distance_tiles > 5 or
            current.direction ~= expected_direction or
            following.direction ~= expected_direction then
            return false, "material flow " .. tostring(flow.id) ..
              " has an invalid underground-belt pair", false
          end
        else
          if distance_tiles ~= 1 then
            return false, "material flow " .. tostring(flow.id) ..
              " has a missing or non-adjacent belt segment", false
          end
          local expected_direction = defines.direction.north
          if following_position.x > current_position.x then
            expected_direction = defines.direction.east
          elseif following_position.x < current_position.x then
            expected_direction = defines.direction.west
          elseif following_position.y > current_position.y then
            expected_direction = defines.direction.south
          end
          if current.direction ~= expected_direction then
            return false, "material flow " .. tostring(flow.id) ..
              " has a belt pointing away from its next segment", false
          end
        end
      end
      end
    end
    for key, pipe in pairs(fluid_pipe_by_position) do
      local separator = string.find(key, ":", 1, true)
      local x = tonumber(string.sub(key, 1, separator - 1))
      local y = tonumber(string.sub(key, separator + 1))
      for _, offset in ipairs({
        {x = 1, y = 0},
        {x = 0, y = 1}
      }) do
        local other = fluid_pipe_by_position[
          tostring(x + offset.x) .. ":" .. tostring(y + offset.y)
        ]
        if other ~= nil and other.fluid ~= pipe.fluid and
          mission_api.planned_pipe_nodes_connected(pipe, other) then
          return false, "approved " .. pipe.fluid .. " and " ..
            other.fluid .. " pipe networks touch", false
        end
      end
    end
  return true, nil, false
end

mission_api.verify_observation_contract = function(state, task, spec, surface, force)
  local domain = tostring(spec.domain or "")
  if domain ~= "resource-discovery" and domain ~= "power" and
    domain ~= "supply-stock" and
    domain ~= "fish-gathering" and
    domain ~= "mining-outputs" and domain ~= "smelting-outputs" and
    domain ~= "production-outputs" and domain ~= "fluid-chemistry-outputs" and
    domain ~= "sulfuric-electronics-outputs" and
    domain ~= "water-fed-assembly-outputs" and
    domain ~= "advanced-oil-components-outputs" and
    domain ~= "uranium-processing-stock" and
    domain ~= "rocket-propellant-outputs" and
    domain ~= "rocket-construction" and
    domain ~= "science-labs" and domain ~= "research-trigger" and
    domain ~= "rocket-launch" and domain ~= "rail-deliveries" then
    return nil, nil
  end
  local mission = state.missions[tostring(task.mission_id or "")]
  if mission == nil then
    return "blocked", "mission observation contract has no authoritative mission"
  end
  local zone
  for _, candidate in ipairs((mission.envelope or {}).expansion_zones or {}) do
    if tostring(candidate.surface or "") == surface.name then
      zone = candidate
      break
    end
  end
  if zone == nil then
    return "blocked", "mission observation contract has no approved surface zone"
  end
  local bounds = zone.area or zone
  local area = {
    {
      tonumber(bounds.left_top_x),
      tonumber(bounds.left_top_y)
    },
    {
      tonumber(bounds.right_bottom_x),
      tonumber(bounds.right_bottom_y)
    }
  }
  if area[1][1] == nil or area[1][2] == nil or
    area[2][1] == nil or area[2][2] == nil then
    return "blocked", "mission observation zone bounds are invalid"
  end
  local contracts = spec.contracts or {}
  if domain == "supply-stock" then
    local item = trim(contracts.item)
    local minimum_count = math.max(
      1,
      math.floor(tonumber(contracts.minimum_count) or 1)
    )
    if item == "" then
      return "blocked", "supply-stock contract has no target item"
    end
    local stocked = 0
    local chests = state.supply_chests[supply_key(force.name)] or {}
    for _, chest in pairs(chests) do
      if tostring(chest.surface or "") == surface.name then
        local inventory = chest_inventory(chest)
        if inventory ~= nil and inventory.valid then
          stocked = stocked + inventory.get_item_count(item)
        end
      end
    end
    if stocked < minimum_count then
      return "blocked", "registered supply has " .. tostring(stocked) .. " " ..
        item .. " but requires " .. tostring(minimum_count)
    end
    return "complete", "verified registered supply stock: " .. item .. "=" ..
      tostring(stocked) .. "/" .. tostring(minimum_count)
  end
  if domain == "fish-gathering" then
    local endpoint_id = tostring(contracts.endpoint_id or "")
    local endpoint = state.input_endpoints[endpoint_id]
    if endpoint == nil or tostring(endpoint.item or "") ~=
      tostring(contracts.item or "") then
      return "blocked", "approved gathered-input endpoint is missing"
    end
    local position = table_to_position(contracts.position)
    local entity_name = tostring(contracts.entity or "")
    local chest = position and surface.find_entity(entity_name, position) or nil
    if chest == nil or not chest.valid or chest.force.name ~= force.name or
      tonumber(endpoint.unit_number) ~= chest.unit_number then
      return "blocked", "approved gathered-input buffer identity changed"
    end
    local inventory = chest.get_inventory(defines.inventory.chest)
    local minimum_count = math.max(
      1,
      math.floor(tonumber(contracts.minimum_count) or 1)
    )
    if inventory == nil or not inventory.valid or
      inventory.get_item_count(tostring(contracts.item or "")) <
        minimum_count then
      return "blocked", "approved gathered input is absent from its buffer"
    end
    local remaining = mission_api.approved_entity_by_unit_number(
      surface,
      tonumber(contracts.gatherable_unit_number),
      tostring(contracts.gatherable_name or ""),
      contracts.gatherable_position
    )
    if remaining ~= nil and remaining.valid then
      return "blocked", "approved gatherable still exists after committed collection"
    end
    return "complete", "verified gathered raw fish and registered input buffer"
  end
  if domain == "research-trigger" then
    local technology_name = tostring(contracts.technology or "")
    local technology = force.technologies[technology_name]
    if technology == nil then
      return "blocked", "approved research-trigger technology is unavailable"
    end
    if technology.researched then
      return "complete", "verified world research trigger for " .. technology_name
    end
    local position = table_to_position(contracts.position)
    local entity_name = tostring(contracts.entity or "")
    local entity = position and surface.find_entity(entity_name, position) or nil
    if entity == nil or not entity.valid or entity.force.name ~= force.name then
      return "blocked", "approved research-trigger entity is missing"
    end
    if entity.status == defines.entity_status.no_power or
      entity.status == defines.entity_status.low_power then
      return "working", "waiting for research-trigger pumpjack power"
    end
    return "working", "waiting for Factorio to satisfy " .. technology_name ..
      " from the approved world trigger"
  end
  if domain == "rocket-launch" then
    local verification = task.verification_state or {}
    task.verification_state = verification
    local silo_position = table_to_position(contracts.silo_position)
    local silo = silo_position and surface.find_entity("rocket-silo", silo_position) or nil
    if silo == nil or not silo.valid or silo.force.name ~= force.name or
      (tonumber(contracts.silo_unit_number) ~= nil and
        silo.unit_number ~= tonumber(contracts.silo_unit_number)) then
      return "blocked", "approved rocket silo identity changed before verification"
    end
    local baseline = tonumber(verification.rocket_launch_baseline)
    local ordered_tick = tonumber(verification.rocket_launch_ordered_tick)
    if baseline == nil or ordered_tick == nil then
      return "blocked", "approved rocket launch action was not committed"
    end
    local launched = tonumber(force.rockets_launched) or 0
    local completed = math.max(0, launched - baseline)
    local required = math.max(1, tonumber(contracts.minimum_launches) or 1)
    verification.rockets_launched = completed
    if completed >= required then
      return "complete", "verified " .. tostring(completed) ..
        " rocket launches after approved actions"
    end
    local deadline = tonumber(spec.deadline_ticks) or 21600
    if game.tick - ordered_tick >= deadline then
      return "blocked", "rocket launch was ordered but no completed launch was observed"
    end
    return "working", "waiting for approved rocket launches: " ..
      tostring(completed) .. "/" .. tostring(required)
  end
  if domain == "rocket-construction" then
    local verification = task.verification_state or {}
    task.verification_state = verification
    local silo_position = table_to_position(contracts.silo_position)
    local silo = silo_position and
      surface.find_entity("rocket-silo", silo_position) or nil
    if silo == nil or not silo.valid or silo.force.name ~= force.name then
      return "blocked", "approved rocket silo is missing during construction"
    end
    local bound_unit_number = tonumber(
      verification.rocket_silo_unit_number
    )
    if bound_unit_number ~= nil and
      silo.unit_number ~= bound_unit_number then
      return "blocked", "approved rocket silo identity changed during construction"
    end
    verification.rocket_silo_unit_number = silo.unit_number
    local expected_recipe = tostring(contracts.recipe or "rocket-part")
    local ok_recipe, current_recipe = pcall(function()
      return silo.get_recipe()
    end)
    if not ok_recipe or current_recipe == nil or
      current_recipe.name ~= expected_recipe then
      return "blocked", "approved rocket silo no longer crafts " ..
        expected_recipe
    end
    local required_parts = math.max(
      1,
      math.floor(tonumber(contracts.required_parts) or 100)
    )
    local completed_parts = tonumber(silo.rocket_parts) or 0
    local ok_rocket, rocket = pcall(function()
      return silo.rocket
    end)
    local rocket_ready = ok_rocket and rocket ~= nil and rocket.valid
    verification.rocket_parts_required = required_parts
    verification.rocket_parts_completed = completed_parts
    verification.rocket_ready = rocket_ready
    verification.rocket_construction_started_tick =
      verification.rocket_construction_started_tick or game.tick
    if rocket_ready or completed_parts >= required_parts then
      verification.rocket_completed_tick =
        verification.rocket_completed_tick or game.tick
      return "complete", "verified an assembled rocket in the approved silo"
    end
    local deadline = tonumber(spec.deadline_ticks) or 108000
    local elapsed = game.tick -
      verification.rocket_construction_started_tick
    if elapsed >= deadline then
      local diagnostics = {
        "rocket parts=" .. tostring(completed_parts) ..
          "/" .. tostring(required_parts)
      }
      if silo.status == defines.entity_status.no_power or
        silo.status == defines.entity_status.low_power then
        table.insert(diagnostics, "silo has no usable power")
      elseif silo.status == defines.entity_status.no_ingredients or
        silo.status == defines.entity_status.no_input_fluid or
        silo.status == defines.entity_status.item_ingredient_shortage then
        table.insert(diagnostics, "silo is starved for ingredients")
      elseif silo.status == defines.entity_status.full_output then
        table.insert(diagnostics, "silo output is blocked")
      else
        table.insert(
          diagnostics,
          "silo status=" .. tostring(silo.status)
        )
      end
      local depleted = {}
      for _, contract in ipairs(contracts.ingredient_endpoints or {}) do
        local endpoint_id = tostring(contract.endpoint_id or "")
        local item = tostring(contract.item or "")
        local endpoint = state.input_endpoints[endpoint_id]
        local inventory = chest_inventory(endpoint)
        if inventory == nil or not inventory.valid or
          inventory.get_item_count(item) <= 0 then
          table.insert(depleted, item .. "@" .. endpoint_id)
        end
      end
      if #depleted > 0 then
        table.sort(depleted)
        table.insert(
          diagnostics,
          "depleted endpoints=" .. table.concat(depleted, ",")
        )
      end
      return "blocked", "rocket construction missed its deadline: " ..
        table.concat(diagnostics, "; ")
    end
    return "working", "building rocket parts " ..
      tostring(completed_parts) .. "/" .. tostring(required_parts)
  end
  if domain == "rail-deliveries" then
    local verification = task.verification_state or {}
    task.verification_state = verification
    verification.rail_started_tick =
      verification.rail_started_tick or game.tick
    verification.rail_services = verification.rail_services or {}
    local deadline = tonumber(spec.deadline_ticks) or 21600
    local waiting = {}
    local first_failure = nil
    for _, contract in ipairs(contracts.endpoints or {}) do
      local endpoint_id = tostring(contract.endpoint_id or "")
      local endpoint = state.input_endpoints[endpoint_id]
      local entity = endpoint and resolve_entity(endpoint) or nil
      local expected_position = table_to_position(contract.position)
      if endpoint == nil or entity == nil or not entity.valid or
        expected_position == nil or
        tostring(endpoint.item or "") ~= tostring(contract.item or "") or
        tonumber(endpoint.rate_per_minute) ~=
          tonumber(contract.rate_per_minute) or
        distance(entity.position, expected_position) > 0.1 or
        entity.force.name ~= force.name or
        entity.surface.name ~= surface.name then
        return "blocked", "managed rail output changed: " .. endpoint_id
      end
    end
    for _, contract in ipairs(contracts.services or {}) do
      local service_id = tostring(contract.id or "")
      local service = state.rail_services[service_id]
      if service == nil or tostring(service.task_id or "") ~= task.id or
        tostring(service.revision_hash or "") ~=
          tostring(task.revision_hash or "") then
        return "blocked", "approved rail service is not configured: " ..
          service_id
      end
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
      if train == nil then
        return "blocked", "approved rail service train is missing: " ..
          service_id
      end
      local locomotive_count = 0
      local cargo_wagon_count = 0
      local other_wagon_count = 0
      for _, carriage in pairs(train.carriages or {}) do
        if carriage.valid and carriage.type == "locomotive" then
          locomotive_count = locomotive_count + 1
        elseif carriage.valid and carriage.type == "cargo-wagon" then
          cargo_wagon_count = cargo_wagon_count + 1
        elseif carriage.valid then
          other_wagon_count = other_wagon_count + 1
        end
      end
      if locomotive_count ~=
          math.max(
            1,
            math.floor(tonumber(service.expected_locomotives) or 2)
          ) or
        cargo_wagon_count ~=
          math.max(
            1,
            math.floor(tonumber(service.expected_cargo_wagons) or 1)
          ) or
        other_wagon_count ~= 0 then
        return "blocked", "approved rail service composition changed: " ..
          service_id
      end
      local schedule = train.schedule
      local records = schedule and schedule.records or {}
      if #records ~= 2 or
        tostring(records[1].station or "") ~=
          tostring(service.loading_station or "") or
        tostring(records[2].station or "") ~=
          tostring(service.unloading_station or "") then
        return "blocked", "approved rail schedule changed: " .. service_id
      end
      local loading_wait_matches =
        mission_api.rail_wait_condition_matches(
          records[1],
          service.loading_wait_condition,
          service.inactivity_ticks,
          service.item,
          service.loading_item_count
        )
      local unloading_wait_matches =
        mission_api.rail_wait_condition_matches(
          records[2],
          service.unloading_wait_condition,
          service.inactivity_ticks,
          nil,
          nil
        )
      if not loading_wait_matches or not unloading_wait_matches then
        return "blocked", "approved rail schedule changed: " ..
          service_id .. "; observed waits=" ..
          helpers.table_to_json({
            loading = records[1].wait_conditions or {},
            unloading = records[2].wait_conditions or {}
          })
      end
      if train.manual_mode then
        return "blocked", "approved rail service is in manual mode: " ..
          service_id
      end
      local stops = {}
      for _, stop in ipairs(surface.find_entities_filtered({
        type = "train-stop",
        force = force
      })) do
        if stop.valid and
          (stop.backer_name == service.loading_station or
            stop.backer_name == service.unloading_station) then
          stops[stop.backer_name] = (stops[stop.backer_name] or 0) + 1
          if stop.connected_rail == nil or not stop.connected_rail.valid then
            return "blocked", "approved rail stop lost its rail connection: " ..
              stop.backer_name
          end
        end
      end
      if stops[service.loading_station] ~= 1 or
        stops[service.unloading_station] ~= 1 then
        return "blocked", "approved rail service stop identity changed: " ..
          service_id
      end
      local fuel_count = 0
      for _, group in pairs(train.locomotives or {}) do
        for _, locomotive in pairs(group or {}) do
          local ok_inventory, fuel_inventory = pcall(function()
            return locomotive.get_fuel_inventory()
          end)
          if ok_inventory and fuel_inventory ~= nil and
            fuel_inventory.valid then
            for _, count in pairs(inventory_to_table(fuel_inventory)) do
              fuel_count = fuel_count + (tonumber(count) or 0)
            end
          end
        end
      end
      if fuel_count <= 0 then
        first_failure = first_failure or
          (service_id .. " has no locomotive fuel")
      end
      local deliveries = state.rail_deliveries[service_id] or {}
      local measured_rate = 0
      if #deliveries >= 2 then
        local first = deliveries[1]
        local latest = deliveries[#deliveries]
        local delivered_after_first = 0
        for index = 2, #deliveries do
          delivered_after_first = delivered_after_first +
            (tonumber(deliveries[index].amount) or 0)
        end
        local elapsed = math.max(
          1,
          (tonumber(latest.tick) or game.tick) -
            (tonumber(first.tick) or game.tick)
        )
        measured_rate = delivered_after_first * 3600 / elapsed
      end
      local minimum_rate =
        tonumber(contract.minimum_rate_per_minute) or
        tonumber(service.minimum_rate_per_minute) or
        (tonumber(service.target_rate_per_minute) or 0) * 0.8
      verification.rail_services[service_id] = {
        train_id = service.train_id,
        delivery_count = #deliveries,
        measured_rate_per_minute = measured_rate,
        fuel_count = fuel_count,
        train_state = train.state,
        station = train.station and train.station.backer_name or nil
      }
      if #deliveries < 2 then
        table.insert(
          waiting,
          service_id .. " deliveries=" .. tostring(#deliveries) .. "/2"
        )
      elseif measured_rate < minimum_rate then
        first_failure = first_failure or string.format(
          "%s delivered %.2f/min; need %.2f/min",
          service_id,
          measured_rate,
          minimum_rate
        )
      end
    end
    for _, position_data in ipairs(contracts.mining_drills or {}) do
      local position = table_to_position(position_data)
      local drill = position and
        surface.find_entity("electric-mining-drill", position) or nil
      if drill == nil or not drill.valid or drill.force.name ~= force.name then
        return "blocked", "approved rail outpost mining drill is missing"
      end
      if (tonumber(drill.energy) or 0) <= 0 or
        drill.status == defines.entity_status.no_power or
        drill.status == defines.entity_status.low_power then
        first_failure = first_failure or
          ("mining drill has no usable power at " ..
            tostring(position.x) .. "," .. tostring(position.y))
      end
    end
    if #waiting == 0 and first_failure == nil then
      local rates = {}
      for _, service_id in ipairs(sorted_keys(verification.rail_services)) do
        local service_summary =
          verification.rail_services[service_id] or {}
        table.insert(
          rates,
          string.format(
            "%s %.2f/min",
            service_id,
            tonumber(service_summary.measured_rate_per_minute) or 0
          )
        )
      end
      return "complete", "verified two deliveries per rail service: " ..
        table.concat(rates, ", ")
    end
    if game.tick - verification.rail_started_tick >= deadline then
      return "blocked", "rail delivery verification deadline: " ..
        tostring(first_failure or table.concat(waiting, ", "))
    end
    if first_failure ~= nil then
      table.insert(waiting, first_failure)
    end
    return "working", "waiting for rail service verification: " ..
      table.concat(waiting, ", ")
  end
  if domain == "uranium-processing-stock" then
    local verification = task.verification_state or {}
    task.verification_state = verification
    verification.uranium_stock_started_tick =
      verification.uranium_stock_started_tick or game.tick
    verification.stock_counts = verification.stock_counts or {}
    for _, contract in ipairs(contracts.endpoints or {}) do
      local endpoint_id = tostring(contract.endpoint_id or "")
      local endpoint = state.input_endpoints[endpoint_id]
      local entity = endpoint and resolve_entity(endpoint) or nil
      local expected_position = table_to_position(contract.position)
      if endpoint == nil or entity == nil or not entity.valid or
        expected_position == nil or
        tostring(endpoint.item or "") ~= tostring(contract.item or "") or
        tonumber(endpoint.rate_per_minute) ~=
          tonumber(contract.rate_per_minute) or
        distance(entity.position, expected_position) > 0.1 or
        entity.force.name ~= force.name or
        entity.surface.name ~= surface.name then
        return "blocked", "uranium output endpoint changed: " .. endpoint_id
      end
    end
    local missing = {}
    for item, required_amount in pairs(contracts.stock_targets or {}) do
      local amount = 0
      for _, buffer in ipairs(contracts.stock_buffers or {}) do
        local position = table_to_position(buffer.position)
        local entity = position and surface.find_entity(
          tostring(buffer.entity or ""),
          position
        ) or nil
        if entity == nil or not entity.valid or entity.force.name ~= force.name then
          return "blocked", "approved uranium stock buffer is missing"
        end
        local inventory = entity.get_inventory(defines.inventory.chest)
        if inventory == nil or not inventory.valid then
          return "blocked", "approved uranium stock buffer is not a chest"
        end
        amount = amount + inventory.get_item_count(tostring(item))
      end
      local required = math.max(0, math.floor(tonumber(required_amount) or 0))
      verification.stock_counts[tostring(item)] = amount
      if amount < required then
        table.insert(
          missing,
          tostring(item) .. "=" .. tostring(amount) .. "/" .. tostring(required)
        )
      end
    end
    table.sort(missing)
    if #missing == 0 then
      return "complete", "verified uranium isotope stock targets"
    end
    local elapsed =
      game.tick - verification.uranium_stock_started_tick
    if elapsed >= (tonumber(spec.deadline_ticks) or 21600) then
      return "blocked", "uranium stock deadline: " .. table.concat(missing, ", ")
    end
    return "working", "accumulating uranium stock: " .. table.concat(missing, ", ")
  end
  if domain == "resource-discovery" then
    local found = {}
    for _, entity in ipairs(surface.find_entities_filtered({
      area = area,
      type = "resource"
    })) do
      if entity.valid and (tonumber(entity.amount) or 0) > 0 then
        found[tostring(entity.name)] = true
      end
    end
    local missing = {}
    for _, name in ipairs(contracts.required_resources or {}) do
      if not found[tostring(name)] then
        table.insert(missing, tostring(name))
      end
    end
    if #missing > 0 then
      table.sort(missing)
      return "blocked", "bounded survey is missing " .. table.concat(missing, ", ")
    end
    if contracts.require_water then
      local water_found = false
      for x = math.floor(area[1][1]), math.ceil(area[2][1]), 4 do
        for y = math.floor(area[1][2]), math.ceil(area[2][2]), 4 do
          local tile = surface.get_tile(x, y)
          if tile ~= nil and tile.valid and
            string.find(string.lower(tile.name), "water", 1, true) ~= nil then
            water_found = true
            break
          end
        end
        if water_found then
          break
        end
      end
      if not water_found then
        return "blocked", "bounded survey is missing water"
      end
    end
    return "complete", "verified bounded resource and water contracts"
  end
  if domain == "mining-outputs" then
    for _, contract in ipairs(contracts.endpoints or {}) do
      local endpoint_id = tostring(contract.endpoint_id or "")
      local endpoint = state.input_endpoints[endpoint_id]
      if endpoint == nil then
        return "blocked", "mining output endpoint is missing: " .. endpoint_id
      end
      local entity = resolve_entity(endpoint)
      local expected_position = table_to_position(contract.position)
      if entity == nil or not entity.valid or expected_position == nil or
        tostring(endpoint.item or "") ~= tostring(contract.item or "") or
        tonumber(endpoint.rate_per_minute) ~= tonumber(contract.rate_per_minute) or
        distance(entity.position, expected_position) > 0.1 or
        entity.force.name ~= force.name or entity.surface.name ~= surface.name then
        return "blocked", "mining output endpoint changed: " .. endpoint_id
      end
    end
    for item, required_rate in pairs(contracts.aggregate_rates or {}) do
      local declared_rate = 0
      for _, endpoint in pairs(state.input_endpoints or {}) do
        local entity = resolve_entity(endpoint)
        if entity ~= nil and entity.valid and
          tostring(endpoint.item or "") == tostring(item) and
          entity.force.name == force.name and
          entity.surface.name == surface.name then
          declared_rate = declared_rate +
            math.max(0, tonumber(endpoint.rate_per_minute) or 0)
        end
      end
      if declared_rate + 0.000001 < (tonumber(required_rate) or 0) then
        return "blocked", "aggregate mining contract for " ..
          tostring(item) .. " is " .. tostring(declared_rate) ..
          "/min but requires " .. tostring(required_rate) .. "/min"
      end
    end
    local plan = state.plans[tostring(task.plan_id or "")]
    for _, action in ipairs(plan and plan.actions or {}) do
      local payload = plan_action_payload(action)
      if tostring(action.type or "") == "build" and
        tostring(payload.entity or "") == "electric-mining-drill" then
        local position = table_to_position(payload.position)
        local drill = position and surface.find_entity(
          "electric-mining-drill",
          position
        ) or nil
        if drill == nil or not drill.valid or (tonumber(drill.energy) or 0) <= 0 then
          return "blocked", "mining drill is missing power at " ..
            tostring(position and position.x or "?") .. "," ..
            tostring(position and position.y or "?")
        end
      end
    end
    if #(spec.targets or {}) > 0 or trim(spec.target_item) ~= "" then
      return "continue", "verified powered mining cells and registered ore contracts"
    end
    return "complete", "verified powered mining cells and registered ore contracts"
  end
  if domain == "smelting-outputs" or domain == "production-outputs" or
    domain == "fluid-chemistry-outputs" or
    domain == "sulfuric-electronics-outputs" or
    domain == "water-fed-assembly-outputs" or
    domain == "advanced-oil-components-outputs" or
    domain == "rocket-propellant-outputs" then
    for _, contract in ipairs(contracts.endpoints or {}) do
      local endpoint_id = tostring(contract.endpoint_id or "")
      local endpoint = state.input_endpoints[endpoint_id]
      if endpoint == nil then
        return "blocked", domain .. " endpoint is missing: " .. endpoint_id
      end
      local entity = resolve_entity(endpoint)
      local expected_position = table_to_position(contract.position)
      if entity == nil or not entity.valid or expected_position == nil or
        tostring(endpoint.item or "") ~= tostring(contract.item or "") or
        tonumber(endpoint.rate_per_minute) ~= tonumber(contract.rate_per_minute) or
        distance(entity.position, expected_position) > 0.1 or
        entity.force.name ~= force.name or entity.surface.name ~= surface.name then
        return "blocked", domain .. " endpoint changed: " .. endpoint_id
      end
    end
    if contracts.fluid_routes ~= nil then
      local plan = state.plans[tostring(task.plan_id or "")]
      local actions = planned_action_map(plan or {})
      local pipe_by_position = {}
      for _, route in ipairs(contracts.fluid_routes or {}) do
        local route_id = tostring(route.id or "")
        local expected_fluid = tostring(route.fluid or "")
        local previous_position = nil
        local previous_entity = nil
        local previous_entity_name = nil
        if route_id == "" or expected_fluid == "" or
          #(route.action_ids or {}) == 0 then
          return "blocked", "fluid route contract is incomplete"
        end
        for _, action_id in ipairs(route.action_ids or {}) do
          local action = actions[tostring(action_id)]
          local payload = action and plan_action_payload(action) or {}
          local position = table_to_position(payload.position)
          local entity_name = tostring(payload.entity or "")
          if action == nil or tostring(action.type or "") ~= "build" or
            (entity_name ~= "pipe" and entity_name ~= "pipe-to-ground") or
            position == nil or
            tostring(payload.fluid or "") ~= expected_fluid then
            return "blocked", "fluid route " .. route_id ..
              " has an invalid pipe action " .. tostring(action_id)
          end
          local entity = surface.find_entity(entity_name, position)
          if entity == nil or not entity.valid or entity.force.name ~= force.name then
            return "blocked", "fluid route " .. route_id ..
              " is missing pipe " .. tostring(action_id)
          end
          if previous_position ~= nil then
            local delta_x = position.x - previous_position.x
            local delta_y = position.y - previous_position.y
            local route_distance = math.abs(delta_x) + math.abs(delta_y)
            local connected = route_distance == 1
            if connected and previous_entity_name == "pipe-to-ground" then
              local expected_direction = nil
              if delta_x > 0 then
                expected_direction = defines.direction.east
              elseif delta_x < 0 then
                expected_direction = defines.direction.west
              elseif delta_y > 0 then
                expected_direction = defines.direction.south
              elseif delta_y < 0 then
                expected_direction = defines.direction.north
              end
              connected = previous_entity.direction == expected_direction
            end
            if connected and entity_name == "pipe-to-ground" then
              local expected_direction = nil
              if delta_x > 0 then
                expected_direction = defines.direction.west
              elseif delta_x < 0 then
                expected_direction = defines.direction.east
              elseif delta_y > 0 then
                expected_direction = defines.direction.north
              elseif delta_y < 0 then
                expected_direction = defines.direction.south
              end
              connected = entity.direction == expected_direction
            end
            if not connected and previous_entity_name == "pipe-to-ground" and
              entity_name == "pipe-to-ground" and route_distance <= 10 and
              (delta_x == 0 or delta_y == 0) then
              local previous_direction = nil
              local current_direction = nil
              if delta_x > 0 then
                previous_direction = defines.direction.west
                current_direction = defines.direction.east
              elseif delta_x < 0 then
                previous_direction = defines.direction.east
                current_direction = defines.direction.west
              elseif delta_y > 0 then
                previous_direction = defines.direction.north
                current_direction = defines.direction.south
              elseif delta_y < 0 then
                previous_direction = defines.direction.south
                current_direction = defines.direction.north
              end
              connected = previous_entity.direction == previous_direction and
                entity.direction == current_direction
            end
            if not connected then
              return "blocked", "fluid route " .. route_id ..
                " has disconnected pipe actions"
            end
          end
          local key = tostring(math.floor(position.x)) .. ":" ..
            tostring(math.floor(position.y))
          local existing_pipe = pipe_by_position[key]
          if existing_pipe ~= nil and
            existing_pipe.fluid ~= expected_fluid then
            return "blocked", "approved fluid routes mix " ..
              existing_pipe.fluid ..
              " with " .. expected_fluid
          end
          pipe_by_position[key] = {
            fluid = expected_fluid,
            entity_name = entity_name,
            direction = entity.direction
          }
          previous_position = position
          previous_entity = entity
          previous_entity_name = entity_name
        end
      end
      for key, pipe in pairs(pipe_by_position) do
        local separator = string.find(key, ":", 1, true)
        local x = tonumber(string.sub(key, 1, separator - 1))
        local y = tonumber(string.sub(key, separator + 1))
        for _, offset in ipairs({
          {x = 1, y = 0},
          {x = -1, y = 0},
          {x = 0, y = 1},
          {x = 0, y = -1}
        }) do
          local other = pipe_by_position[
            tostring(x + offset.x) .. ":" .. tostring(y + offset.y)
          ]
          if other ~= nil and other.fluid ~= pipe.fluid then
            local toward_other = nil
            local toward_pipe = nil
            if offset.x > 0 then
              toward_other = defines.direction.east
              toward_pipe = defines.direction.west
            elseif offset.x < 0 then
              toward_other = defines.direction.west
              toward_pipe = defines.direction.east
            elseif offset.y > 0 then
              toward_other = defines.direction.south
              toward_pipe = defines.direction.north
            elseif offset.y < 0 then
              toward_other = defines.direction.north
              toward_pipe = defines.direction.south
            end
            local pipe_closed = pipe.entity_name == "pipe-to-ground" and
              pipe.direction ~= toward_other
            local other_closed = other.entity_name == "pipe-to-ground" and
              other.direction ~= toward_pipe
            if not pipe_closed and not other_closed then
              return "blocked", "approved " .. pipe.fluid ..
                " and " .. other.fluid .. " pipe networks touch"
            end
          end
        end
      end
    end
    return "continue", "verified registered production output contracts"
  end
  if domain == "science-labs" then
    local found_items = {}
    local science_items = contracts.science_items or {}
    for _, contract in ipairs(contracts.endpoints or {}) do
      local endpoint_id = tostring(contract.endpoint_id or "")
      local endpoint = state.input_endpoints[endpoint_id]
      local entity = endpoint and resolve_entity(endpoint) or nil
      local expected_position = table_to_position(contract.position)
      if endpoint == nil or entity == nil or not entity.valid or
        expected_position == nil or
        tostring(endpoint.item or "") ~= tostring(contract.item or "") or
        tonumber(endpoint.rate_per_minute) ~= tonumber(contract.rate_per_minute) or
        distance(entity.position, expected_position) > 0.1 or
        entity.force.name ~= force.name or entity.surface.name ~= surface.name then
        return "blocked", "science input endpoint changed: " .. endpoint_id
      end
      found_items[tostring(endpoint.item)] = true
    end
    for _, item in ipairs(science_items) do
      if not found_items[tostring(item)] then
        return "blocked", "science lab bank is missing an input for " .. tostring(item)
      end
    end
    task.verification_state = task.verification_state or {}
    local verification = task.verification_state
    verification.science_delivery_started_tick =
      verification.science_delivery_started_tick or game.tick
    local waiting_inputs = {}
    for _, position_data in ipairs(contracts.labs or {}) do
      local position = table_to_position(position_data)
      local lab = position and surface.find_entity("lab", position) or nil
      if lab == nil or not lab.valid or lab.force.name ~= force.name then
        return "blocked", "approved science lab is missing"
      end
      if lab.status == defines.entity_status.no_power or
        lab.status == defines.entity_status.low_power then
        return "blocked", "approved science lab has no usable power"
      end
      local inventory = lab.get_inventory(defines.inventory.lab_input)
      for _, item in ipairs(science_items) do
        if inventory == nil or not inventory.valid or
          inventory.get_item_count(tostring(item)) <= 0 then
          table.insert(
            waiting_inputs,
            tostring(item) .. "@" .. tostring(position.x) .. "," ..
              tostring(position.y)
          )
        end
      end
    end
    if #waiting_inputs > 0 then
      local deadline_ticks = math.max(
        600,
        tonumber(spec.deadline_ticks) or 21600
      )
      if game.tick - verification.science_delivery_started_tick >=
        deadline_ticks then
        return "blocked", "science delivery deadline: " ..
          table.concat(waiting_inputs, ", ")
      end
      return "working", "waiting for science delivery to " ..
        tostring(#waiting_inputs) .. " lab inputs"
    end
    return "complete",
      "verified powered science lab bank with delivered registered inputs"
  end

  local poles = surface.find_entities_filtered({
    area = area,
    type = "electric-pole",
    force = force
  })
  if contracts.require_power_anchor and #poles == 0 then
    return "blocked", "mission power contract has no electric-pole anchor"
  end
  local producer_types = {
    "electric-energy-interface",
    "generator",
    "solar-panel",
    "burner-generator",
    "fusion-generator",
    "lightning-attractor"
  }
  local producer_count = 0
  for _, entity_type in ipairs(producer_types) do
    producer_count = producer_count + #surface.find_entities_filtered({
      area = area,
      type = entity_type,
      force = force
    })
  end
  if contracts.require_power_producer and producer_count == 0 then
    return "blocked", "mission power contract has no electrical producer"
  end
  return "complete", "verified powered depot anchor and electrical producer"
end

function verification_buffers_filling(targets, measured_rates)
  local final_ratio = nil
  for _, target in ipairs(targets) do
    local target_rate = tonumber(target.target_rate_per_minute) or 0
    if tostring(target.role or "final") == "final" and target_rate > 0 then
      local ratio = (tonumber(measured_rates[tostring(target.item)]) or 0) /
        target_rate
      if final_ratio == nil or ratio < final_ratio then
        final_ratio = ratio
      end
    end
  end
  if final_ratio == nil then
    return false
  end
  for _, target in ipairs(targets) do
    local target_rate = tonumber(target.target_rate_per_minute) or 0
    if tostring(target.role or "final") ~= "final" and target_rate > 0 then
      local ratio = (tonumber(measured_rates[tostring(target.item)]) or 0) /
        target_rate
      if ratio > final_ratio * 1.1 + 0.05 then
        return true
      end
    end
  end
  return false
end

function verify_task_plan(state, task, surface, force)
  local plan = state.plans[task.plan_id]
  if plan == nil then
    return "blocked", "plan is missing during verification"
  end
  if mission_api.is_site_work_plan(plan) then
    return mission_api.verify_site_work(plan, surface, force)
  end
  local verification = task.verification_state or {}
  task.verification_state = verification
  verification.structure_started_tick =
    verification.structure_started_tick or game.tick
  local structure_ok, structure_error, power_only =
    verify_structure(plan, surface, force)
  if not structure_ok then
    if power_only and
      game.tick - verification.structure_started_tick < 600 then
      return "working", structure_error
    end
    return "blocked", structure_error
  end
  local loaded, ammo_error = mission_api.verify_loaded_ammo(plan, surface, force)
  if loaded == nil then
    return "blocked", ammo_error
  end
  local spec = task.verification or plan.verification or {}
  local contract_status, contract_message =
    mission_api.verify_observation_contract(state, task, spec, surface, force)
  if contract_status ~= nil and contract_status ~= "continue" then
    return contract_status, contract_message
  end
  local targets = spec.targets or {}
  if #targets == 0 and trim(spec.target_item) ~= "" then
    targets = {{
      item = tostring(spec.target_item),
      target_rate_per_minute = tonumber(spec.target_rate_per_minute) or 0,
      minimum_rate_per_minute = tonumber(spec.minimum_rate_per_minute) or 0,
      role = "final"
    }}
  end
  if #targets == 0 then
    return "complete", "verified approved entities"
  end
  local counts = {}
  for _, target in ipairs(targets) do
    local item = tostring(target.item or "")
    local count = production_input_count(force, surface, item)
    if item == "" or count == nil then
      return "blocked", "production statistics are unavailable for " .. item
    end
    counts[item] = count
  end
  local warmup_ticks = tonumber(spec.warmup_ticks) or 3600
  local window_ticks = tonumber(spec.window_ticks) or 7200
  local deadline_ticks = tonumber(spec.deadline_ticks) or 21600
  verification.started_tick = verification.started_tick or game.tick
  verification.samples_by_item = verification.samples_by_item or {}
  verification.measured_rates = verification.measured_rates or {}
  for item, count in pairs(counts) do
    verification.samples_by_item[item] = verification.samples_by_item[item] or {}
    local samples = verification.samples_by_item[item]
    table.insert(samples, {tick = game.tick, count = count})
    while #samples > 256 do
      table.remove(samples, 1)
    end
  end

  local elapsed_total = game.tick - verification.started_tick
  if elapsed_total < warmup_ticks then
    return "working", "warming production for " .. tostring(warmup_ticks - elapsed_total) .. " ticks"
  end
  if verification.warmup_complete_tick == nil then
    verification.warmup_complete_tick = game.tick
    verification.baseline_counts = {}
    for item, count in pairs(counts) do
      verification.baseline_counts[item] = count
      verification.samples_by_item[item] = {{tick = game.tick, count = count}}
    end
    return "working", "warm-up complete; measuring the two-minute production window"
  end
  local measured_ticks = game.tick - verification.warmup_complete_tick
  verification.measured_ticks = measured_ticks
  local all_satisfied = true
  local first_deficient = nil
  local rate_messages = {}
  for _, target in ipairs(targets) do
    local item = tostring(target.item)
    local minimum_rate = tonumber(target.minimum_rate_per_minute) or 0
    local cutoff_tick = game.tick - window_ticks
    local baseline_sample = nil
    for _, sample in ipairs(verification.samples_by_item[item] or {}) do
      if sample.tick <= cutoff_tick and (
        baseline_sample == nil or sample.tick > baseline_sample.tick
      ) then
        baseline_sample = sample
      end
    end
    baseline_sample = baseline_sample or
      (verification.samples_by_item[item] or {})[1] or {
        tick = verification.warmup_complete_tick,
        count = tonumber((verification.baseline_counts or {})[item]) or counts[item]
      }
    local sample_ticks = math.max(0, game.tick - baseline_sample.tick)
    local measured_rate = 0
    if sample_ticks > 0 then
      measured_rate = math.max(0, counts[item] - baseline_sample.count) *
        3600 / sample_ticks
    end
    verification.measured_rates[item] = measured_rate
    if measured_rate < minimum_rate then
      all_satisfied = false
      first_deficient = first_deficient or {
        item = item,
        measured = measured_rate,
        minimum = minimum_rate
      }
    end
    table.insert(rate_messages, string.format("%s %.2f/min", item, measured_rate))
  end
  local contracts = spec.contracts or {}
  local supply_item = trim(contracts.supply_item)
  local minimum_supply_count = math.max(
    0,
    math.floor(tonumber(contracts.minimum_supply_count) or 0)
  )
  local supply_count = 0
  if supply_item ~= "" and minimum_supply_count > 0 then
    local chests = state.supply_chests[supply_key(force.name)] or {}
    for _, chest in pairs(chests) do
      if tostring(chest.surface or "") == surface.name then
        local inventory = chest_inventory(chest)
        if inventory ~= nil and inventory.valid then
          supply_count = supply_count + inventory.get_item_count(supply_item)
        end
      end
    end
    verification.supply_item = supply_item
    verification.supply_count = supply_count
    verification.minimum_supply_count = minimum_supply_count
  end
  if measured_ticks >= window_ticks and all_satisfied then
    if supply_item ~= "" and supply_count < minimum_supply_count then
      return "working", "stocking registered supply " .. supply_item .. " " ..
        tostring(supply_count) .. "/" .. tostring(minimum_supply_count)
    end
    verification.measured_rate_per_minute =
      verification.measured_rates[tostring(spec.target_item or targets[1].item)] or 0
    return "complete", "verified " .. table.concat(rate_messages, ", ") ..
      " over the latest " .. tostring(window_ticks) .. " ticks"
  end
  if elapsed_total >= deadline_ticks then
    if all_satisfied and supply_item ~= "" and
      supply_count < minimum_supply_count then
      return "blocked", "registered supply deadline: " .. supply_item .. "=" ..
        tostring(supply_count) .. "/" .. tostring(minimum_supply_count)
    end
    -- A new line is not at steady state while an intermediate is made faster
    -- than the final product uses it: the surplus is filling belts and
    -- machines, and until they back up it draws shared ingredients away from
    -- the final product. Keep measuring through that, up to three deadlines.
    if not all_satisfied and elapsed_total < deadline_ticks * 3 and
      verification_buffers_filling(targets, verification.measured_rates) then
      return "working", "intermediate buffers are still filling; measuring " ..
        table.concat(rate_messages, ", ")
    end
    local diagnostics = verification_diagnostics(plan, surface, force)
    local deficient = first_deficient or {
      item = "unknown",
      measured = 0,
      minimum = 0
    }
    return "blocked", string.format(
      "verification deadline: first deficient %s at %.2f/min (need %.2f); no power=%d, starved=%d, output blocked=%d",
      deficient.item,
      deficient.measured,
      deficient.minimum,
      diagnostics.no_power,
      diagnostics.starvation,
      diagnostics.output_blockage
    )
  end
  return "working", "measuring " .. table.concat(rate_messages, ", ") ..
    " over " .. tostring(measured_ticks) .. "/" .. tostring(window_ticks) .. " ticks"
end

function pause_completed_batch_production(state, task, fixture_force)
  local plan = state.plans[tostring(task.plan_id or "")]
  local spec = plan and plan.verification or {}
  local contracts = spec.contracts or {}
  if not contracts.pause_and_release_inputs_on_complete and
    fixture_force ~= true then
    return true, nil
  end
  if task.batch_production_paused_tick ~= nil then
    release_input_allocations(task)
    return true, nil
  end
  local surface = plan and get_surface(plan.surface) or nil
  local force = plan and game.forces[plan.force] or nil
  if surface == nil or force == nil then
    return false, "batch production cannot resolve its approved surface or force"
  end
  local paused = 0
  for _, action in ipairs(plan.actions or {}) do
    local payload = plan_action_payload(action)
    if tostring(action.type or "") == "build" and
      trim(payload.recipe) ~= "" and payload.position ~= nil then
      local position = table_to_position(payload.position)
      local entity = position and
        surface.find_entity(tostring(payload.entity or ""), position) or nil
      if entity == nil or not entity.valid or entity.force.name ~= force.name then
        return false, "batch production machine is missing before input release"
      end
      local ok = pcall(function()
        entity.disabled_by_script = true
      end)
      if not ok or entity.active then
        return false, "batch production machine could not be paused safely"
      end
      paused = paused + 1
    end
  end
  if paused == 0 then
    return false, "batch production plan contains no pausable crafting machines"
  end
  task.batch_production_paused_tick = game.tick
  task.batch_production_paused_entities = paused
  release_input_allocations(task)
  add_event("batch_production_paused", {
    execution_id = task.id,
    plan_id = task.plan_id,
    paused_entities = paused,
    player_index = task.owner_player or task.target_player
  })
  return true, nil
end

