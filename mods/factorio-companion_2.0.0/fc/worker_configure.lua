local _ENV = require("fc.runtime_environment")

function worker_set_recipe(surface, action)
  local position = table_to_position(action.position)
  local recipe = tostring(action.recipe or "")
  if position == nil or recipe == "" then
    return false, "set_recipe step requires position and recipe"
  end
  local area = {{position.x - 0.5, position.y - 0.5}, {position.x + 0.5, position.y + 0.5}}
  local entities = surface.find_entities_filtered({area = area})
  for _, entity in pairs(entities) do
    if entity.valid and entity.set_recipe ~= nil then
      local ok = pcall(function()
        entity.set_recipe(recipe)
      end)
      if ok then
        return true, "set recipe " .. recipe
      end
    end
  end
  return false, "no recipe-capable entity found at " .. position.x .. "," .. position.y
end

mission_api.worker_set_direction = function(
  worker,
  surface,
  force,
  action
)
  local position = table_to_position(action.position)
  local entity_name = trim(action.entity)
  local direction = tonumber(action.direction)
  local expected_direction = tonumber(action.expected_direction)
  local cardinal = {
    [defines.direction.north] = true,
    [defines.direction.east] = true,
    [defines.direction.south] = true,
    [defines.direction.west] = true
  }
  if position == nil or entity_name == "" or
    direction == nil or cardinal[direction] ~= true then
    return false, "set_direction requires typed cardinal entity geometry"
  end
  local entity = mission_api.approved_entity_by_unit_number(
    surface,
    tonumber(action.unit_number),
    entity_name,
    position
  )
  if entity == nil or not entity.valid or
    entity.force.name ~= force.name then
    return false, "approved direction target is missing"
  end
  if distance(worker.position, entity.position) >
    WORKER_REACH_DISTANCE then
    return false, "worker is outside direction configuration reach", true
  end
  if entity.direction == direction then
    return true, "entity already has approved direction"
  end
  if expected_direction ~= nil and
    entity.direction ~= expected_direction then
    return false, "entity direction changed after approval"
  end
  local ok = pcall(function()
    entity.direction = direction
  end)
  if not ok or entity.direction ~= direction then
    return false, "entity rejected its approved direction"
  end
  return true, "set approved entity direction"
end

function store_input_egress(endpoint, action)
  local source_mode = trim(action.source_mode)
  if source_mode ~= "" then
    endpoint.source_mode = source_mode
    endpoint.source_entity = trim(action.source_entity)
    local source_position = table_to_position(action.source_position)
    endpoint.source_position =
      source_position and position_to_table(source_position) or nil
    endpoint.source_direction = tonumber(action.source_direction)
  end
  local egress_inserter_position =
    table_to_position(action.egress_inserter_position)
  local egress_belt_position =
    table_to_position(action.egress_belt_position)
  if egress_inserter_position == nil or egress_belt_position == nil then
    return
  end
  endpoint.egress_direction =
    tonumber(action.egress_direction) or defines.direction.east
  endpoint.egress_inserter_position =
    position_to_table(egress_inserter_position)
  endpoint.egress_belt_position =
    position_to_table(egress_belt_position)
end

mission_api.validate_input_source = function(surface, force, action)
  local source_mode = trim(action.source_mode)
  local endpoint_position = table_to_position(action.position)
  local source_position = table_to_position(action.source_position)
  local source_name = trim(action.source_entity)
  if endpoint_position == nil or source_position == nil or source_name == "" then
    return false, "input endpoint source contract is incomplete"
  end
  local source = surface.find_entity(source_name, source_position)
  local expected_type = nil
  if source_mode == "local_output_buffer" then
    expected_type = "mining-drill"
  elseif source_mode == "managed_output_buffer" then
    expected_type = "inserter"
  else
    return false, "input endpoint source mode is unsupported"
  end
  if source == nil or not source.valid or source.force.name ~= force.name or
    source.type ~= expected_type then
    if source_mode == "local_output_buffer" then
      return false, "approved local input mining drill is missing"
    end
    return false, "approved managed output inserter is missing"
  end
  local source_direction = tonumber(action.source_direction)
  if source_direction ~= nil and source.direction ~= source_direction then
    if source_mode == "local_output_buffer" then
      return false, "local input mining drill direction changed after approval"
    end
    return false, "managed output inserter direction changed after approval"
  end
  local drop_position = nil
  pcall(function()
    drop_position = table_to_position(source.drop_position)
  end)
  if drop_position == nil or distance(drop_position, endpoint_position) > 0.75 then
    if source_mode == "local_output_buffer" then
      return false, "local input mining drill does not feed the approved chest"
    end
    return false, "managed output inserter does not feed the approved chest"
  end
  return true, nil
end

-- Names what stands on a blocked egress tile, so the player can clear it.
mission_api.egress_blocker_text = function(surface, position)
  local names = {}
  local seen = {}
  for _, entity in ipairs(surface.find_entities_filtered({
    area = {
      {position.x - 0.49, position.y - 0.49},
      {position.x + 0.49, position.y + 0.49}
    }
  })) do
    if entity.valid and entity.type ~= "character" and
      entity.type ~= "resource" and not seen[entity.name] then
      seen[entity.name] = true
      table.insert(names, entity.name)
    end
  end
  if #names == 0 then
    return " at " .. position.x .. "," .. position.y
  end
  return " by " .. table.concat(names, ", ") ..
    " at " .. position.x .. "," .. position.y
end

-- A chest's way out is two tiles the approved plan names. Trees and rocks
-- standing on them are mined when the mission's grant allows gathering.
mission_api.clear_natural_egress = function(worker, surface, plan, action)
  if not mission_api.plan_grants_gathering(plan) then
    return 0
  end
  local inventory = worker.get_main_inventory()
  if inventory == nil or not inventory.valid then
    return 0
  end
  local cleared = 0
  for _, raw in ipairs({
    action.egress_inserter_position,
    action.egress_belt_position
  }) do
    local position = table_to_position(raw)
    if position ~= nil and
      distance(worker.position, position) <= WORKER_REACH_DISTANCE then
      for _, entity in ipairs(surface.find_entities_filtered({
        area = {
          {position.x - 0.49, position.y - 0.49},
          {position.x + 0.49, position.y + 0.49}
        },
        type = {"tree", "simple-entity"},
        force = "neutral"
      })) do
        local ok_mine, mined = pcall(function()
          return entity.mine({
            inventory = inventory,
            force = true,
            raise_destroyed = true
          })
        end)
        if ok_mine and mined == true then
          cleared = cleared + 1
        end
      end
    end
  end
  return cleared
end

function validate_input_egress(surface, force, action)
  local source_mode = trim(action.source_mode)
  if source_mode == "local_output_buffer" or
    source_mode == "managed_output_buffer" then
    return mission_api.validate_input_source(surface, force, action)
  end
  if source_mode ~= "" then
    return false, "input endpoint source mode is unsupported"
  end
  local raw_inserter = action.egress_inserter_position
  local raw_belt = action.egress_belt_position
  if raw_inserter == nil and raw_belt == nil then
    return true, nil
  end
  local inserter_position = table_to_position(raw_inserter)
  local belt_position = table_to_position(raw_belt)
  if inserter_position == nil or belt_position == nil then
    return false, "input endpoint egress contract is incomplete"
  end
  local direction =
    tonumber(action.egress_direction) or defines.direction.east
  local ok_inserter = surface.can_place_entity({
    name = "inserter",
    position = inserter_position,
    direction = direction,
    force = force
  })
  if not ok_inserter then
    return false, "input endpoint inserter egress is blocked" ..
      mission_api.egress_blocker_text(surface, inserter_position)
  end
  local ok_belt = surface.can_place_entity({
    name = "transport-belt",
    position = belt_position,
    direction = direction,
    force = force
  })
  if not ok_belt then
    return false, "input endpoint belt egress is blocked" ..
      mission_api.egress_blocker_text(surface, belt_position)
  end
  local endpoint_position = table_to_position(action.position)
  local offset = ({
    [defines.direction.north] = {x = 0, y = -1},
    [defines.direction.east] = {x = 1, y = 0},
    [defines.direction.south] = {x = 0, y = 1},
    [defines.direction.west] = {x = -1, y = 0}
  })[direction]
  if endpoint_position == nil or offset == nil then
    return false, "input endpoint egress direction is invalid"
  end
  for distance = 3, 6 do
    local clear = surface.can_place_entity({
      name = "transport-belt",
      position = {
        x = endpoint_position.x + offset.x * distance,
        y = endpoint_position.y + offset.y * distance
      },
      direction = direction,
      force = force
    })
    if not clear then
      return false, "input endpoint extraction runway is blocked"
    end
  end
  return true, nil
end

mission_api.worker_register_input = function(
  worker,
  surface,
  force,
  action,
  owner_player,
  plan
)
  local position = table_to_position(action.position)
  local item = tostring(action.item or "")
  local rate = tonumber(action.rate_per_minute)
  if position == nil or item == "" or rate == nil or rate <= 0 then
    return false, "register_input requires a chest position, item, and positive rate"
  end
  if distance(worker.position, position) > WORKER_REACH_DISTANCE then
    return false, "worker is too far from the input endpoint"
  end
  mission_api.clear_natural_egress(worker, surface, plan, action)
  local egress_ok, egress_error =
    validate_input_egress(surface, force, action)
  if not egress_ok then
    return false, egress_error
  end
  local expected_name = trim(action.entity)
  local entities = surface.find_entities_filtered({
    position = position,
    radius = 0.75,
    force = force
  })
  table.sort(entities, function(left, right)
    return tostring(left.name) < tostring(right.name)
  end)
  for _, entity in ipairs(entities) do
    if entity.valid and (expected_name == "" or entity.name == expected_name) then
      local ok, endpoint_or_error, duplicate = mission_api.store_input_endpoint(
        entity,
        item,
        rate,
        owner_player,
        action.endpoint_id
      )
      if ok then
        store_input_egress(endpoint_or_error, action)
        local prefix = duplicate and "confirmed" or "registered"
        return true, prefix .. " " .. tostring(endpoint_or_error.id)
      end
      return false, endpoint_or_error
    end
  end
  return false, "approved input endpoint chest does not exist"
end

mission_api.worker_register_fluid = function(
  worker,
  surface,
  force,
  action,
  owner_player
)
  local position = table_to_position(action.position)
  local fluid = tostring(action.fluid or "")
  local rate = tonumber(action.rate_per_minute)
  if position == nil or fluid == "" or rate == nil or rate <= 0 then
    return false,
      "register_fluid requires an entity position, fluid, and positive rate"
  end
  if distance(worker.position, position) > WORKER_REACH_DISTANCE then
    return false, "worker is too far from the fluid endpoint"
  end
  local expected_name = trim(action.entity)
  local entities = surface.find_entities_filtered({
    position = position,
    radius = 0.75,
    force = force
  })
  table.sort(entities, function(left, right)
    return tostring(left.name) < tostring(right.name)
  end)
  for _, entity in ipairs(entities) do
    if entity.valid and entity.unit_number ~= nil and
      (expected_name == "" or entity.name == expected_name) then
      local ok, endpoint_or_error, duplicate =
        mission_api.store_fluid_endpoint(
          entity,
          fluid,
          rate,
          owner_player,
          action.endpoint_id
        )
      if ok then
        local prefix = duplicate and "confirmed" or "registered"
        return true, prefix .. " " .. tostring(endpoint_or_error.id)
      end
      return false, endpoint_or_error
    end
  end
  return false, "approved fluid endpoint entity does not exist"
end

mission_api.worker_register_supply = function(worker, surface, force, action)
  local position = table_to_position(action.position)
  if position == nil then
    return false, "register_supply requires a chest position"
  end
  if distance(worker.position, position) > WORKER_REACH_DISTANCE then
    return false, "worker is too far from the supply chest"
  end
  local expected_name = trim(action.entity)
  local entities = surface.find_entities_filtered({
    position = position,
    radius = 0.75,
    force = force
  })
  table.sort(entities, function(left, right)
    return tostring(left.name) < tostring(right.name)
  end)
  for _, entity in ipairs(entities) do
    if entity.valid and entity.unit_number ~= nil and
      (expected_name == "" or entity.name == expected_name) then
      local ok_inventory, inventory = pcall(function()
        return entity.get_inventory(defines.inventory.chest)
      end)
      if ok_inventory and inventory ~= nil and inventory.valid then
        local state = ensure_storage()
        local key = supply_key(force.name)
        state.supply_chests[key] = state.supply_chests[key] or {}
        local unit_key = tostring(entity.unit_number)
        local duplicate = state.supply_chests[key][unit_key] ~= nil
        state.supply_chests[key][unit_key] = {
          unit_number = entity.unit_number,
          surface = entity.surface.name,
          position = position_to_table(entity.position),
          name = entity.name,
          force = force.name
        }
        return true, (duplicate and "confirmed " or "registered ") ..
          entity.name .. " #" .. unit_key .. " as companion supply"
      end
    end
  end
  return false, "approved supply chest does not exist"
end

mission_api.train_for_action = function(surface, force, action)
  local position = table_to_position(action.position)
  if position == nil then
    return nil, nil, "train action requires a locomotive position"
  end
  local locomotives = surface.find_entities_filtered({
    position = position,
    radius = 1.5,
    type = "locomotive",
    force = force
  })
  table.sort(locomotives, function(left, right)
    local left_distance = distance(left.position, position)
    local right_distance = distance(right.position, position)
    if left_distance ~= right_distance then
      return left_distance < right_distance
    end
    return (left.unit_number or 0) < (right.unit_number or 0)
  end)
  local locomotive = locomotives[1]
  if locomotive == nil or not locomotive.valid or locomotive.train == nil then
    return nil, nil, "approved locomotive does not belong to a train"
  end
  return locomotive.train, locomotive, nil
end

mission_api.train_by_id = function(surface, force, train_id)
  local expected_id = tonumber(train_id)
  if expected_id == nil then
    return nil
  end
  for _, locomotive in ipairs(surface.find_entities_filtered({
    type = "locomotive",
    force = force
  })) do
    if locomotive.valid and locomotive.train ~= nil and
      tonumber(locomotive.train.id) == expected_id then
      return locomotive.train
    end
  end
  return nil
end

mission_api.rail_carriage_action_valid = function(
  surface,
  force,
  payload
)
  local service_id = trim(payload.rail_service_id)
  if service_id == "" then
    return false
  end
  local service = ensure_storage().rail_services[service_id]
  if service == nil or tostring(service.surface or "") ~= surface.name or
    tostring(service.force or "") ~= force.name then
    return false
  end
  local train = mission_api.train_by_id(surface, force, service.train_id)
  if train == nil then
    return false
  end
  local locomotive_count = 0
  local cargo_wagon_count = 0
  local other_count = 0
  for _, carriage in pairs(train.carriages or {}) do
    if carriage.valid and carriage.type == "locomotive" then
      locomotive_count = locomotive_count + 1
    elseif carriage.valid and carriage.type == "cargo-wagon" then
      cargo_wagon_count = cargo_wagon_count + 1
    elseif carriage.valid then
      other_count = other_count + 1
    end
  end
  local expected_locomotives = math.max(
    1,
    math.floor(tonumber(service.expected_locomotives) or 2)
  )
  local expected_cargo_wagons = math.max(
    1,
    math.floor(tonumber(service.expected_cargo_wagons) or 1)
  )
  return locomotive_count == expected_locomotives and
    cargo_wagon_count == expected_cargo_wagons and
    other_count == 0
end

mission_api.worker_set_station_name = function(
  worker,
  surface,
  force,
  action
)
  local position = table_to_position(action.position)
  local station_name = trim(action.station_name)
  if position == nil or station_name == "" then
    return false, "set_station_name requires a stop position and station name"
  end
  if distance(worker.position, position) > WORKER_REACH_DISTANCE then
    return false, "worker is too far from the approved train stop"
  end
  local stop = surface.find_entity(
    tostring(action.entity or "train-stop"),
    position
  )
  if stop == nil or not stop.valid or stop.type ~= "train-stop" or
    stop.force.name ~= force.name then
    return false, "approved train stop does not exist"
  end
  local connected_rail = mission_api.safe_property(
    stop,
    "connected_rail",
    nil
  )
  if connected_rail == nil or not connected_rail.valid then
    return false, "approved train stop is not connected to rail"
  end
  stop.backer_name = station_name
  return true, "configured train stop " .. station_name
end

mission_api.worker_fuel_train = function(
  worker,
  surface,
  force,
  action
)
  local position = table_to_position(action.position)
  if position == nil then
    return false, "fuel_train requires a locomotive position"
  end
  if distance(worker.position, position) > WORKER_REACH_DISTANCE then
    return false, "worker is too far from the approved locomotive"
  end
  local train, _, train_error =
    mission_api.train_for_action(surface, force, action)
  if train == nil then
    return false, train_error
  end
  local item = trim(action.item or "coal")
  local requested = math.max(1, math.floor(tonumber(action.count) or 100))
  local worker_inventory = worker.get_main_inventory()
  if worker_inventory == nil or not worker_inventory.valid or
    worker_inventory.get_item_count(item) < requested then
    return false, "worker is missing " .. tostring(requested) .. " " .. item
  end
  local locomotives = {}
  for _, group in pairs(train.locomotives or {}) do
    for _, locomotive in pairs(group or {}) do
      if locomotive.valid then
        table.insert(locomotives, locomotive)
      end
    end
  end
  table.sort(locomotives, function(left, right)
    return (left.unit_number or 0) < (right.unit_number or 0)
  end)
  local expected = math.max(
    1,
    math.floor(tonumber(action.expected_locomotives) or 1)
  )
  if #locomotives ~= expected then
    return false, "approved train has " .. tostring(#locomotives) ..
      " locomotives; expected " .. tostring(expected)
  end
  local shares = {}
  local remaining = requested
  for index, locomotive in ipairs(locomotives) do
    local slots_left = #locomotives - index + 1
    local count = math.ceil(remaining / slots_left)
    local ok_inventory, fuel_inventory = pcall(function()
      return locomotive.get_fuel_inventory()
    end)
    if not ok_inventory or fuel_inventory == nil or
      not fuel_inventory.valid or
      not fuel_inventory.can_insert({name = item, count = count}) then
      return false, "approved locomotive cannot accept its fuel allocation"
    end
    table.insert(shares, {
      inventory = fuel_inventory,
      count = count
    })
    remaining = remaining - count
  end
  local removed = worker_inventory.remove({
    name = item,
    count = requested
  })
  if removed ~= requested then
    if removed > 0 then
      worker_inventory.insert({name = item, count = removed})
    end
    return false, "fuel withdrawal changed before commit"
  end
  local inserted = 0
  for _, share in ipairs(shares) do
    local amount = share.inventory.insert({
      name = item,
      count = share.count
    })
    share.inserted = amount
    inserted = inserted + amount
    if amount ~= share.count then
      break
    end
  end
  if inserted ~= requested then
    for _, share in ipairs(shares) do
      local returned = share.inventory.remove({
        name = item,
        count = share.inserted or 0
      })
      if returned > 0 then
        worker_inventory.insert({name = item, count = returned})
      end
    end
    return false, "train fuel insertion rolled back without consuming supplies"
  end
  return true, "fuelled approved train with " ..
    tostring(requested) .. " " .. item
end

mission_api.make_rail_wait_condition = function(
  condition_type,
  inactivity_ticks,
  item_name,
  item_count
)
  local condition = {
    type = condition_type,
    compare_type = "and"
  }
  if condition_type == "inactivity" then
    condition.ticks = inactivity_ticks
  elseif condition_type == "item_count" then
    condition.condition = {
      comparator = ">=",
      first_signal = {
        type = "item",
        name = item_name
      },
      constant = item_count
    }
  end
  return condition
end

mission_api.rail_wait_condition_matches = function(
  record,
  expected_type,
  inactivity_ticks,
  expected_item,
  expected_item_count
)
  expected_type = trim(expected_type)
  if expected_type == "" then
    return true
  end
  local conditions = record and record.wait_conditions or {}
  if #conditions ~= 1 or
    tostring(conditions[1].type or "") ~= expected_type or
    tostring(conditions[1].compare_type or "and") ~= "and" then
    return false
  end
  if expected_type == "inactivity" then
    return tonumber(conditions[1].ticks) == tonumber(inactivity_ticks)
  elseif expected_type == "item_count" then
    local circuit = conditions[1].condition or {}
    local signal = circuit.first_signal or {}
    local comparator = tostring(circuit.comparator or "")
    local signal_type = tostring(signal.type or "")
    return (signal_type == "" or signal_type == "item") and
      tostring(signal.name or "") == trim(expected_item) and
      (comparator == ">=" or comparator == "≥") and
      tonumber(circuit.constant) == tonumber(expected_item_count)
  end
  return true
end

mission_api.worker_configure_train = function(
  worker,
  surface,
  force,
  action,
  task
)
  local position = table_to_position(action.position)
  if position == nil then
    return false, "configure_train requires a locomotive position"
  end
  if distance(worker.position, position) > WORKER_REACH_DISTANCE then
    return false, "worker is too far from the approved locomotive"
  end
  local train, _, train_error =
    mission_api.train_for_action(surface, force, action)
  if train == nil then
    return false, train_error
  end
  local locomotive_count = 0
  local cargo_wagon_count = 0
  local other_wagon_count = 0
  for _, carriage in pairs(train.carriages or {}) do
    if carriage.type == "locomotive" then
      locomotive_count = locomotive_count + 1
    elseif carriage.type == "cargo-wagon" then
      cargo_wagon_count = cargo_wagon_count + 1
    else
      other_wagon_count = other_wagon_count + 1
    end
  end
  local expected_locomotives = math.max(
    1,
    math.floor(tonumber(action.expected_locomotives) or 2)
  )
  local expected_cargo_wagons = math.max(
    1,
    math.floor(tonumber(action.expected_cargo_wagons) or 1)
  )
  if locomotive_count ~= expected_locomotives or
    cargo_wagon_count ~= expected_cargo_wagons or
    other_wagon_count ~= 0 then
    return false, "approved train composition changed before configuration"
  end
  local loading_station = trim(action.loading_station)
  local unloading_station = trim(action.unloading_station)
  if loading_station == "" or unloading_station == "" or
    loading_station == unloading_station then
    return false, "train service requires distinct loading and unloading stops"
  end
  local found_stations = {}
  for _, stop in ipairs(surface.find_entities_filtered({
    type = "train-stop",
    force = force
  })) do
    if stop.valid and
      (stop.backer_name == loading_station or
        stop.backer_name == unloading_station) then
      if stop.connected_rail == nil or not stop.connected_rail.valid then
        return false, "approved service stop is no longer connected to rail"
      end
      found_stations[stop.backer_name] =
        (found_stations[stop.backer_name] or 0) + 1
    end
  end
  if found_stations[loading_station] ~= 1 or
    found_stations[unloading_station] ~= 1 then
    return false, "approved service requires exactly one stop with each name"
  end
  local service_id = trim(action.service_id)
  if service_id == "" then
    return false, "configure_train requires a rail service ID"
  end
  local material_item = trim(action.item)
  if material_item == "" then
    return false, "configure_train requires a dedicated cargo item"
  end
  local state = ensure_storage()
  local previous = state.rail_services[service_id]
  if previous ~= nil and tonumber(previous.train_id) ~= tonumber(train.id) then
    local previous_train = mission_api.train_by_id(
      surface,
      force,
      previous.train_id
    )
    if previous_train ~= nil then
      return false, "rail service ID is already bound to another train"
    end
    state.rail_services[service_id] = nil
    state.rail_deliveries[service_id] = nil
    previous = nil
  end
  local loading_wait_condition = trim(action.loading_wait_condition)
  local unloading_wait_condition = trim(action.unloading_wait_condition)
  if loading_wait_condition == "" and unloading_wait_condition == "" then
    loading_wait_condition = "inactivity"
    unloading_wait_condition = "inactivity"
  elseif loading_wait_condition == "" or unloading_wait_condition == "" then
    return false, "rail service requires both approved wait conditions"
  end
  if loading_wait_condition ~= "full" and
    loading_wait_condition ~= "item_count" and
    loading_wait_condition ~= "inactivity" then
    return false, "unsupported loading wait condition"
  end
  if unloading_wait_condition ~= "empty" and
    unloading_wait_condition ~= "inactivity" then
    return false, "unsupported unloading wait condition"
  end
  local inactivity_ticks = math.max(
    60,
    math.floor(tonumber(action.inactivity_ticks) or 300)
  )
  local loading_item_count = nil
  if loading_wait_condition == "item_count" then
    loading_item_count = tonumber(action.loading_item_count)
    if loading_item_count == nil or loading_item_count < 1 or
      loading_item_count ~= math.floor(loading_item_count) then
      return false, "item-count loading requires a positive integer threshold"
    end
  end
  train.manual_mode = true
  train.schedule = {
    current = 1,
    records = {
      {
        station = loading_station,
        wait_conditions = {
          mission_api.make_rail_wait_condition(
            loading_wait_condition,
            inactivity_ticks,
            material_item,
            loading_item_count
          )
        }
      },
      {
        station = unloading_station,
        wait_conditions = {
          mission_api.make_rail_wait_condition(
            unloading_wait_condition,
            inactivity_ticks,
            material_item,
            loading_item_count
          )
        }
      }
    }
  }
  state.rail_services[service_id] = {
    id = service_id,
    mission_id = task.mission_id,
    task_id = task.id,
    plan_id = task.plan_id,
    revision_hash = task.revision_hash,
    force = force.name,
    surface = surface.name,
    train_id = train.id,
    item = material_item,
    target_rate_per_minute =
      tonumber(action.target_rate_per_minute) or 0,
    minimum_rate_per_minute =
      tonumber(action.minimum_rate_per_minute) or 0,
    loading_station = loading_station,
    unloading_station = unloading_station,
    loading_wait_condition = loading_wait_condition,
    loading_item_count = loading_item_count,
    unloading_wait_condition = unloading_wait_condition,
    inactivity_ticks = inactivity_ticks,
    expected_locomotives = expected_locomotives,
    expected_cargo_wagons = expected_cargo_wagons,
    configured_tick = game.tick,
    last_arrival_tick = nil,
    delivery_count = 0,
    delivered_items = 0
  }
  state.rail_deliveries[service_id] =
    state.rail_deliveries[service_id] or {}
  task.verification_state = task.verification_state or {}
  task.verification_state.rail_services =
    task.verification_state.rail_services or {}
  task.verification_state.rail_services[service_id] = {
    train_id = train.id,
    configured_tick = game.tick
  }
  train.manual_mode = false
  return true, "configured dedicated rail service " .. service_id
end

mission_api.worker_launch_rocket = function(
  worker,
  surface,
  force,
  action,
  task
)
  local position = table_to_position(action.position)
  if position == nil then
    return false, "launch_rocket requires an approved silo position"
  end
  if distance(worker.position, position) > WORKER_REACH_DISTANCE then
    return false, "worker is too far from the approved rocket silo"
  end
  local silo = surface.find_entity("rocket-silo", position)
  if silo == nil or not silo.valid or silo.force.name ~= force.name then
    return false, "approved rocket silo does not exist"
  end
  local expected_unit_number = tonumber(action.unit_number)
  if expected_unit_number ~= nil and silo.unit_number ~= expected_unit_number then
    return false, "approved rocket silo identity changed"
  end
  task.verification_state = task.verification_state or {}
  local verification = task.verification_state
  verification.rocket_launch_baseline = verification.rocket_launch_baseline or
    (tonumber(force.rockets_launched) or 0)
  local ok_launch, launched = pcall(function()
    return silo.launch_rocket()
  end)
  if not ok_launch then
    return false, "Factorio rejected the approved rocket launch"
  end
  if not launched then
    return false, "rocket silo is not ready; completed parts=" ..
      tostring(tonumber(silo.rocket_parts) or 0), true
  end
  verification.rocket_launch_ordered_tick = game.tick
  verification.rocket_silo_unit_number = silo.unit_number
  return true, "ordered one rocket launch from the approved silo"
end

