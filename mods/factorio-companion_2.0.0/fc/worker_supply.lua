local _ENV = require("fc.runtime_environment")

function max_workers_per_player_surface()
  local setting = settings.global["fc-max-workers-per-player-surface"]
  if setting ~= nil then
    return math.max(1, math.min(8, tonumber(setting.value) or DEFAULT_MAX_WORKERS_PER_PLAYER_SURFACE))
  end
  return DEFAULT_MAX_WORKERS_PER_PLAYER_SURFACE
end

function worker_record_by_id(worker_id)
  local state = ensure_storage()
  local record = state.workers[worker_id]
  if record ~= nil then
    local entity = resolve_entity(record, "character")
    if entity ~= nil and entity.valid then
      return record, entity
    end
  end
  return nil, nil
end

function worker_origin(task, surface)
  local state = ensure_storage()
  local chests = state.supply_chests[supply_key(task.force)] or {}
  for _, unit_number in ipairs(sorted_keys(chests)) do
    local chest = chests[unit_number]
    if chest.surface == surface.name then
      local entity = resolve_entity(chest)
      if entity ~= nil and entity.valid then
        return entity.position
      end
    end
  end
  local owner = find_player(task.owner_player or task.target_player)
  if owner ~= nil and owner.valid and owner.surface.name == surface.name then
    return owner.position
  end
  return nil
end

function acquire_worker(task, force, surface, position)
  local state = ensure_storage()
  local owner_player = task.owner_player or task.target_player or 0
  if task.assigned_worker ~= nil and task.assigned_worker ~= "" then
    local record, entity = worker_record_by_id(task.assigned_worker)
    if entity ~= nil and entity.surface.name == surface.name then
      return record, entity
    end
    task.assigned_worker = nil
  end

  local pool_count = 0
  local available_record = nil
  local available_entity = nil
  for _, candidate in pairs(state.workers) do
    if (candidate.owner_player or 0) == owner_player and
      (candidate.force or force.name) == force.name and
      candidate.surface == surface.name then
      pool_count = pool_count + 1
      local entity = resolve_entity(candidate, "character")
      if entity ~= nil and entity.valid and
        (candidate.current_task == task.id or candidate.current_task == nil or candidate.status == "idle") then
        available_record = candidate
        available_entity = entity
        break
      end
    end
  end
  if available_entity ~= nil then
    task.assigned_worker = available_record.id
    available_record.current_task = task.id
    return available_record, available_entity
  end

  if pool_count >= max_workers_per_player_surface() then
    return nil, nil, "all companion workers on " .. surface.name .. " are busy"
  end

  local origin = worker_origin(task, surface)
  if origin == nil then
    return nil, nil, "register a same-surface supply depot or remain on " .. surface.name ..
      " so a companion worker has a physical starting point"
  end
  local spawn_position = surface.find_non_colliding_position("character", origin, 16, 0.5, true)
  if spawn_position == nil then
    return nil, nil, "could not find space for a companion worker near its same-surface origin"
  end
  local entity = surface.create_entity({
    name = "character",
    position = spawn_position,
    force = force,
    raise_built = true
  })
  if entity == nil then
    return nil, nil, "could not create companion worker character"
  end

  local worker_id = "fc-worker-" .. tostring(owner_player) .. "-" .. tostring(state.next_worker_sequence)
  state.next_worker_sequence = state.next_worker_sequence + 1
  local record = {
    id = worker_id,
    unit_number = entity.unit_number,
    name = "character",
    owner_player = owner_player,
    force = force.name,
    surface = surface.name,
    position = position_to_table(entity.position),
    status = "idle",
    current_task = task.id,
    destination = nil
  }
  state_repository.store_worker(record)
  task.assigned_worker = worker_id
  force.add_chart_tag(surface, {
    position = entity.position,
    text = "Companion " .. worker_id,
    icon = {type = "virtual", name = "signal-info"}
  })
  return record, entity, nil
end

function assign_worker_to_package(task, package, record)
  package.assigned_worker = record.id
  package.worker_history = package.worker_history or {}
  local seen = false
  for _, worker_id in ipairs(package.worker_history) do
    if tostring(worker_id) == tostring(record.id) then
      seen = true
      break
    end
  end
  if not seen then
    table.insert(package.worker_history, record.id)
    table.sort(package.worker_history)
  end
  package.status = package.status == "complete" and "complete" or "working"
  record.current_task = task.id
  record.current_package = package.id
  record.status = record.status == "moving" and "moving" or "working"
end

function acquire_package_worker(task, package, force, surface)
  local state = ensure_storage()
  local owner_player = task.owner_player or task.target_player or 0
  if package.assigned_worker ~= nil and package.assigned_worker ~= "" then
    local record, entity = worker_record_by_id(package.assigned_worker)
    if entity ~= nil and entity.surface.name == surface.name and
      record.current_task == task.id and record.current_package == package.id then
      return record, entity, nil
    end
    package.assigned_worker = ""
  end

  local pool_count = 0
  for _, candidate in pairs(state.workers) do
    if (candidate.owner_player or 0) == owner_player and
      (candidate.force or force.name) == force.name and
      candidate.surface == surface.name then
      pool_count = pool_count + 1
      local entity = resolve_entity(candidate, "character")
      local available = candidate.current_task == nil or candidate.status == "idle" or
        (candidate.current_task == task.id and candidate.current_package == nil)
      if entity ~= nil and entity.valid and available then
        assign_worker_to_package(task, package, candidate)
        return candidate, entity, nil
      end
    end
  end

  if pool_count >= max_workers_per_player_surface() then
    return nil, nil, "all companion workers on " .. surface.name .. " are assigned"
  end
  local origin = worker_origin(task, surface)
  if origin == nil then
    return nil, nil, "register a same-surface companion supply depot"
  end
  local spawn_position = surface.find_non_colliding_position("character", origin, 16, 0.5, true)
  if spawn_position == nil then
    return nil, nil, "could not find space for a package worker near the depot"
  end
  local entity = surface.create_entity({
    name = "character",
    position = spawn_position,
    force = force,
    raise_built = true
  })
  if entity == nil then
    return nil, nil, "could not create a package worker"
  end
  local worker_id = "fc-worker-" .. tostring(owner_player) .. "-" .. tostring(state.next_worker_sequence)
  state.next_worker_sequence = state.next_worker_sequence + 1
  local record = {
    id = worker_id,
    unit_number = entity.unit_number,
    name = "character",
    owner_player = owner_player,
    force = force.name,
    surface = surface.name,
    position = position_to_table(entity.position),
    status = "working",
    current_task = task.id,
    current_package = package.id,
    destination = nil,
    path = {},
    path_index = 1,
    repath_count = 0,
    last_progress_tick = game.tick,
    last_position = position_to_table(entity.position)
  }
  state_repository.store_worker(record)
  assign_worker_to_package(task, package, record)
  force.add_chart_tag(surface, {
    position = entity.position,
    text = "Companion " .. worker_id,
    icon = {type = "virtual", name = "signal-info"}
  })
  return record, entity, nil
end

release_task_workers = function(task)
  local state = ensure_storage()
  local worker_ids = {}
  if task.assigned_worker ~= nil and task.assigned_worker ~= "" then
    worker_ids[task.assigned_worker] = true
  end
  for _, package in ipairs(task.work_packages or {}) do
    if package.assigned_worker ~= nil and package.assigned_worker ~= "" then
      worker_ids[package.assigned_worker] = true
    end
    package.assigned_worker = ""
    if package.status ~= "complete" then
      package.status = "cancelled"
    end
  end
  for worker_id, _ in pairs(worker_ids) do
    local worker = state.workers[worker_id]
    if worker ~= nil then
      if worker.path_request_id ~= nil then
        state.path_requests[worker.path_request_id] = nil
      end
      worker.status = "idle"
      worker.current_task = nil
      worker.current_package = nil
      worker.destination = nil
      unindex_worker_movement(worker)
      worker.path_request_id = nil
      worker.path = {}
      local entity = resolve_entity(worker, "character")
      if entity ~= nil and entity.valid then
        entity.walking_state = {walking = false, direction = defines.direction.north}
        pcall(function()
          entity.mining_state = {mining = false}
        end)
      end
    end
  end
  task.assigned_worker = nil
end

function chest_inventory(chest_record)
  if chest_record == nil or chest_record.unit_number == nil then
    return nil
  end
  local entity = resolve_entity(chest_record)
  if entity == nil or not entity.valid then
    return nil
  end
  local ok, inventory = pcall(function()
    return entity.get_inventory(defines.inventory.chest)
  end)
  if ok then
    return inventory
  end
  return nil
end

function supply_chest_is_local(chest, surface_name, position, reach_distance)
  if surface_name ~= nil and chest.surface ~= surface_name then
    return false
  end
  if position == nil then
    return true
  end
  local chest_position = table_to_position(chest.position)
  return chest_position ~= nil and
    distance(chest_position, position) <=
      (tonumber(reach_distance) or WORKER_REACH_DISTANCE)
end

function total_supply_items(force_name, surface_name, position, reach_distance)
  local state = ensure_storage()
  local chests = state.supply_chests[supply_key(force_name)] or {}
  local counts = {}
  for _, chest in pairs(chests) do
    if supply_chest_is_local(chest, surface_name, position, reach_distance) then
      local inventory = chest_inventory(chest)
      if inventory ~= nil and inventory.valid then
        for name, count in pairs(inventory_to_table(inventory)) do
          counts[name] = (counts[name] or 0) + count
        end
      end
    end
  end
  return counts
end

function worker_supply_origin(task, surface, items, worker)
  local requested = false
  for _, count in pairs(items or {}) do
    if (tonumber(count) or 0) > 0 then
      requested = true
      break
    end
  end
  if not requested then
    return worker_origin(task, surface)
  end
  local state = ensure_storage()
  local chests = state.supply_chests[supply_key(task.force)] or {}
  local candidates = {}
  local source_positions = {}
  if worker ~= nil and worker.valid then
    table.insert(candidates, {
      x = worker.position.x,
      y = worker.position.y
    })
  end
  for _, unit_number in ipairs(sorted_keys(chests)) do
    local chest = chests[unit_number]
    if chest.surface == surface.name then
      local entity = resolve_entity(chest)
      if entity ~= nil and entity.valid then
        local position = {
          x = entity.position.x,
          y = entity.position.y
        }
        if #source_positions < 32 then
          table.insert(source_positions, position)
        end
        if worker ~= nil and worker.valid then
          local approaches = mission_api.worker_approach_positions(
            surface,
            get_force(task.force),
            position,
            worker,
            worker.position,
            false,
            WORKER_SUPPLY_ARRIVAL_DISTANCE
          )
          for _, approach in ipairs(approaches) do
            table.insert(candidates, approach)
          end
        else
          table.insert(candidates, position)
        end
      end
    end
  end
  for first = 1, #source_positions do
    for second = first + 1, #source_positions do
      table.insert(candidates, {
        x = (source_positions[first].x + source_positions[second].x) / 2,
        y = (source_positions[first].y + source_positions[second].y) / 2
      })
    end
  end
  local best_candidate = nil
  local best_coverage = 0
  for _, candidate in ipairs(candidates) do
    local is_current_position = worker ~= nil and worker.valid and
      distance(candidate, worker.position) <= 0.1
    local is_stable = worker == nil or not worker.valid or
      is_current_position or mission_api.worker_position_is_stable(
        surface,
        get_force(task.force),
        candidate,
        worker
      )
    -- Workers can finish this movement short of the exact midpoint. Reserve
    -- that arrival tolerance so every counted chest remains in actual reach.
    local available = {}
    if is_stable then
      available = total_supply_items(
        task.force,
        surface.name,
        candidate,
        WORKER_REACH_DISTANCE - WORKER_SUPPLY_ARRIVAL_DISTANCE - 0.5
      )
    end
    local sufficient = true
    local coverage = 0
    for name, count in pairs(items or {}) do
      local requested_count = tonumber(count) or 0
      local available_count = available[name] or 0
      coverage = coverage + math.min(
        requested_count,
        available_count
      )
      if available_count < requested_count then
        sufficient = false
      end
    end
    if sufficient then
      return candidate
    end
    if coverage > best_coverage then
      best_candidate = candidate
      best_coverage = coverage
    end
  end
  if best_candidate ~= nil then
    return best_candidate
  end
  return worker_origin(task, surface)
end

function worker_logistic_network(worker, force_name)
  if worker == nil or not worker.valid then
    return nil
  end
  local ok, network = pcall(function()
    return worker.surface.find_logistic_network_by_position(worker.position, get_force(force_name))
  end)
  if ok then
    return network
  end
  return nil
end

function withdraw_from_supply(force_name, worker, items)
  local worker_inventory = worker.get_main_inventory()
  local surface_name = worker.surface.name
  local available = total_supply_items(force_name, surface_name, worker.position)
  local network = worker_logistic_network(worker, force_name)
  for name, count in pairs(items or {}) do
    if network ~= nil then
      local ok_network, network_count = pcall(function()
        return network.get_item_count(name)
      end)
      if ok_network then
        available[name] = (available[name] or 0) + network_count
      end
    end
    if (available[name] or 0) < count then
      return false, "missing " .. tostring(count - (available[name] or 0)) .. " " .. name ..
        " in companion supply chests, registered depots, or the local logistic network"
    end
    local ok_capacity, capacity = pcall(function()
      return worker_inventory.get_insertable_count({name = name})
    end)
    if not ok_capacity then
      ok_capacity, capacity = pcall(function()
        return worker_inventory.get_insertable_count(name)
      end)
    end
    if ok_capacity and capacity < count then
      return false, "worker inventory needs space for " .. tostring(count) .. " " .. name
    end
  end

  local state = ensure_storage()
  local chests = state.supply_chests[supply_key(force_name)] or {}
  local removed = {}
  for name, count in pairs(items or {}) do
    local remaining = count
    for _, chest in pairs(chests) do
      if remaining <= 0 then
        break
      end
      if supply_chest_is_local(chest, surface_name, worker.position) then
        local inventory = chest_inventory(chest)
        if inventory ~= nil and inventory.valid then
          local available_here = inventory.get_item_count(name)
          local take = math.min(available_here, remaining)
          if take > 0 then
            local removed_here = inventory.remove({name = name, count = take})
            if removed_here > 0 then
              table.insert(removed, {inventory = inventory, name = name, count = removed_here})
              remaining = remaining - removed_here
            end
          end
        end
      end
    end
    if remaining > 0 and network ~= nil then
      local removed_from_network = network.remove_item({name = name, count = remaining})
      if removed_from_network > 0 then
        table.insert(removed, {
          network = network,
          name = name,
          count = removed_from_network
        })
        remaining = remaining - removed_from_network
      end
    end
    if remaining > 0 then
      for _, entry in ipairs(removed) do
        if entry.inventory ~= nil then
          entry.inventory.insert({name = entry.name, count = entry.count})
        elseif entry.network ~= nil then
          entry.network.insert({name = entry.name, count = entry.count})
        end
      end
      return false, "supply changed while withdrawing " .. name
    end
  end

  local inserted_by_name = {}
  for _, entry in ipairs(removed) do
    local inserted = worker_inventory.insert({name = entry.name, count = entry.count})
    inserted_by_name[entry.name] = (inserted_by_name[entry.name] or 0) + inserted
    if inserted < entry.count then
      for name, count in pairs(inserted_by_name) do
        worker_inventory.remove({name = name, count = count})
      end
      for _, rollback in ipairs(removed) do
        if rollback.inventory ~= nil then
          rollback.inventory.insert({name = rollback.name, count = rollback.count})
        elseif rollback.network ~= nil then
          rollback.network.insert({name = rollback.name, count = rollback.count})
        end
      end
      return false, "worker inventory changed while withdrawing " .. entry.name
    end
  end
  return true, nil
end

function areas_overlap(a, b)
  if a == nil or b == nil then
    return false
  end
  return not (
    (a.right_bottom_x or 0) <= (b.left_top_x or 0) or
    (b.right_bottom_x or 0) <= (a.left_top_x or 0) or
    (a.right_bottom_y or 0) <= (b.left_top_y or 0) or
    (b.right_bottom_y or 0) <= (a.left_top_y or 0)
  )
end

function reservation_conflict(task, action)
  local conflicts = {}
  local area = action.area or {}
  for _, reservation in pairs(ensure_storage().reservations) do
    if reservation.status == "active" and reservation.surface == task.surface and
      reservation.plan_id ~= task.plan_id and areas_overlap(area, reservation.area) then
      table.insert(conflicts, reservation)
    end
  end
  table.sort(conflicts, function(a, b)
    local a_tick = tonumber(a.created_tick) or 0
    local b_tick = tonumber(b.created_tick) or 0
    if a_tick == b_tick then
      return tostring(a.id) < tostring(b.id)
    end
    return a_tick < b_tick
  end)
  return conflicts[1]
end

mission_api.task_uses_bootstrap_supply = function(task)
  local packages = task.work_packages or {}
  if #packages == 0 then
    return false
  end
  for _, package in ipairs(packages) do
    if tostring(package.supply_mode or "depot") ~= "bootstrap" then
      return false
    end
  end
  return true
end

function reserve_task_resources(task, action, worker)
  local state = ensure_storage()
  if task.reservation_id ~= nil and state.reservations[task.reservation_id] ~= nil then
    return true, state.reservations[task.reservation_id]
  end
  local area = action.area or {}
  local items = action.items or task.required_items or {}
  local conflict = reservation_conflict(task, action)
  if conflict ~= nil then
    return false, "planned area is queued behind reservation " .. tostring(conflict.id)
  end
  local reserved_items = {}
  for _, reservation in pairs(state.reservations) do
    if reservation.status == "active" and reservation.force == task.force then
      for name, count in pairs(reservation.items or {}) do
        reserved_items[name] = (reserved_items[name] or 0) + count
      end
    end
  end
  if not mission_api.task_uses_bootstrap_supply(task) then
    local available = total_supply_items(task.force, task.surface, nil)
    local network = worker_logistic_network(worker, task.force)
    for name, count in pairs(items) do
      if network ~= nil then
        local ok_network, network_count = pcall(function()
          return network.get_item_count(name)
        end)
        if ok_network then
          available[name] = (available[name] or 0) + network_count
        end
      end
      if (available[name] or 0) - (reserved_items[name] or 0) < count then
        return false, "not enough unreserved " .. name .. " in companion supplies"
      end
    end
  end
  local reservation_id = "fc-reservation-" .. tostring(task.id)
  local reservation = {
    id = reservation_id,
    plan_id = task.plan_id,
    task_id = task.id,
    owner_player = task.owner_player or task.target_player,
    force = task.force,
    surface = task.surface,
    area = area,
    items = items,
    status = "active",
    created_tick = game.tick
  }
  state_repository.store_reservation(reservation)
  task.reservation_id = reservation_id
  return true, reservation
end

release_task_reservation = function(task, status)
  local state = ensure_storage()
  if task.reservation_id ~= nil and state.reservations[task.reservation_id] ~= nil then
    local reservation = state.reservations[task.reservation_id]
    reservation.status = status or "released"
    reservation.released_tick = game.tick
    state_repository.sync_reservation(reservation)
  end
end

function request_worker_path(record, entity, destination)
  local state = ensure_storage()
  if record.path_request_id ~= nil then
    state.path_requests[record.path_request_id] = nil
  end
  local start = table_to_position(record.path_start_override)
  if start ~= nil and distance(start, entity.position) > 4 then
    -- The worker has walked on since; its own position is the start again.
    record.path_start_override = nil
    start = nil
  end
  start = start or entity.position
  local ok, request_id = pcall(function()
    return entity.surface.request_path({
      bounding_box = entity.prototype.collision_box,
      collision_mask = entity.prototype.collision_mask,
      start = start,
      goal = destination,
      force = entity.force,
      radius = 0.25,
      can_open_gates = true,
      pathfind_flags = {cache = false},
      path_resolution_modifier = 1,
      max_gap_size = 0,
      entity_to_ignore = entity
    })
  end)
  if not ok or request_id == nil then
    record.path_request_id = nil
    record.path_status = "failed"
    record.path_error = "path request failed: " .. tostring(request_id)
    entity.walking_state = {
      walking = false,
      direction = defines.direction.north
    }
    return false, record.path_error
  end
  record.path_request_id = request_id
  record.path_status = "pending"
  record.path_requested_tick = game.tick
  record.path = {}
  record.path_index = 1
  record.last_waypoint = nil
  record.last_waypoint_distance = nil
  state.path_requests[request_id] = record.id
  entity.walking_state = {
    walking = true,
    direction = direction_toward(entity.position, destination)
  }
  return true, nil
end

-- The nearest spot within a few tiles where the worker overlaps nothing, or
-- nil when it already stands free or there is none.
mission_api.worker_free_position = function(entity)
  local ok, free = pcall(function()
    return entity.surface.find_non_colliding_position(
      entity.name,
      entity.position,
      3,
      0.25
    )
  end)
  if not ok or free == nil then
    return nil
  end
  if distance(free, entity.position) < 0.05 then
    return nil
  end
  return free
end

function worker_retry_destination(record, fallback)
  local candidates = record.approach_destinations or {}
  local index = tonumber(record.approach_index) or 1
  if candidates[index + 1] ~= nil then
    record.approach_index = index + 1
    local alternate = table_to_position(candidates[index + 1])
    if alternate ~= nil then
      return alternate, true
    end
  end
  return fallback, false
end

function index_worker_movement(record)
  state_repository.index_mover(record)
end

function unindex_worker_movement(record)
  state_repository.unindex_mover(record)
end

function set_worker_destination(
  record,
  entity,
  destination,
  task_id,
  use_approach_alternates
)
  local changed = record.destination == nil or distance(record.destination, destination) > 0.1
  record.destination = position_to_table(destination)
  record.status = "moving"
  record.current_task = task_id
  index_worker_movement(record)
  if changed then
    record.last_progress_tick = game.tick
    record.last_position = position_to_table(entity.position)
    record.repath_count = 0
    record.path_uses_approach_alternates =
      use_approach_alternates == true
    record.path_start_override = nil
    record.path_unstuck_tried = false
    return request_worker_path(record, entity, destination)
  end
  if record.path_status == "failed" then
    if record.path_uses_approach_alternates then
      local alternate, changed_approach =
        worker_retry_destination(record, destination)
      if changed_approach then
        record.destination = position_to_table(alternate)
        return request_worker_path(record, entity, alternate)
      end
    end
    if (record.repath_count or 0) < 1 then
      record.repath_count = (record.repath_count or 0) + 1
      return request_worker_path(record, entity, destination)
    end
    -- A worker can come to rest overlapping something it built, such as the
    -- half-tile gap between a chest and an inserter. The game's pathfinder
    -- then rejects every path that starts there, although the worker can
    -- simply walk out. Before giving up, plan once more from the nearest
    -- spot where it stands free, starting again with the first approach.
    if not record.path_unstuck_tried then
      record.path_unstuck_tried = true
      local free = mission_api.worker_free_position(entity)
      if free ~= nil then
        local first = table_to_position(
          (record.approach_destinations or {})[1]
        )
        if record.path_uses_approach_alternates and first ~= nil then
          record.approach_index = 1
        else
          first = destination
        end
        record.destination = position_to_table(first)
        record.repath_count = 0
        record.path_start_override = position_to_table(free)
        return request_worker_path(record, entity, first)
      end
    end
    return false,
      record.path_error or "no physical path found after two attempts"
  end
  return true, nil
end

mission_api.finish_worker_movement = function(record, worker, status)
  local state = ensure_storage()
  if record.path_request_id ~= nil then
    state.path_requests[record.path_request_id] = nil
  end
  record.path_request_id = nil
  record.destination = nil
  record.path = {}
  record.path_index = 1
  record.path_status = "complete"
  record.path_uses_approach_alternates = false
  record.path_start_override = nil
  record.path_unstuck_tried = false
  record.repath_count = 0
  record.last_progress_tick = game.tick
  record.last_position = position_to_table(worker.position)
  record.last_waypoint = nil
  record.last_waypoint_distance = nil
  record.status = status or (record.current_task and "working" or "idle")
  unindex_worker_movement(record)
  worker.walking_state = {
    walking = false,
    direction = defines.direction.north
  }
end

mission_api.approved_power_parent = function(surface, force, action)
  local position = table_to_position(action.power_parent_position)
  if position == nil then
    return nil
  end
  local candidates = surface.find_entities_filtered({
    position = position,
    radius = 0.1,
    type = "electric-pole",
    force = force
  })
  table.sort(candidates, function(left, right)
    if left.name ~= right.name then
      return left.name < right.name
    end
    return tostring(left.unit_number or "") < tostring(right.unit_number or "")
  end)
  local expected_name = tostring(action.power_parent_entity or "")
  for _, candidate in ipairs(candidates) do
    if candidate.valid and
      (expected_name == "" or candidate.name == expected_name) then
      return candidate
    end
  end
  return nil
end

mission_api.connect_approved_power_parent = function(
  surface,
  force,
  entity,
  action
)
  if entity.type ~= "electric-pole" or action.power_parent_position == nil then
    return true, nil
  end
  local parent = mission_api.approved_power_parent(surface, force, action)
  if parent == nil or not parent.valid then
    return false, "approved electric-pole parent is missing"
  end
  local ok_connectors, child_connector, parent_connector = pcall(function()
    return entity.get_wire_connector(
      defines.wire_connector_id.pole_copper,
      true
    ), parent.get_wire_connector(
      defines.wire_connector_id.pole_copper,
      true
    )
  end)
  if not ok_connectors or child_connector == nil or parent_connector == nil then
    return false, "approved electric-pole copper connector is unavailable"
  end
  local existing_connections = {}
  for _, connection in pairs(child_connector.connections or {}) do
    table.insert(existing_connections, {
      target = connection.target,
      origin = connection.origin
    })
  end
  for _, connection in ipairs(existing_connections) do
    pcall(function()
      child_connector.disconnect_from(
        connection.target,
        connection.origin
      )
    end)
  end
  local ok_connected, connected = pcall(function()
    return child_connector.connect_to(
      parent_connector,
      true,
      defines.wire_origin.player
    )
  end)
  if not ok_connected or not connected then
    return false, "could not connect the approved electric-pole parent"
  end
  return true, nil
end

mission_api.apply_approved_inserter_filter = function(entity, action)
  local filter_item = trim(action.filter_item)
  if filter_item == "" then
    return true, nil
  end
  if entity == nil or not entity.valid or entity.type ~= "inserter" then
    return false, "approved filter requires an inserter"
  end
  if prototypes.item[filter_item] == nil then
    return false, "approved inserter filter item is unavailable"
  end
  local ok_filter, filter_error = pcall(function()
    entity.inserter_filter_mode = "whitelist"
    entity.set_filter(1, filter_item)
    entity.use_filters = true
  end)
  if not ok_filter then
    return false, "could not configure approved inserter filter: " ..
      tostring(filter_error)
  end
  local configured = nil
  local ok_read = pcall(function()
    configured = entity.get_filter(1)
  end)
  local configured_name = type(configured) == "table" and
    tostring(configured.name or "") or tostring(configured or "")
  if not ok_read or configured_name ~= filter_item or
    entity.inserter_filter_mode ~= "whitelist" or
    entity.use_filters ~= true then
    return false, "approved inserter filter did not persist"
  end
  return true, nil
end

mission_api.entity_direction_matches = function(entity, expected_direction)
  if entity == nil or not entity.valid or expected_direction == nil then
    return true
  end
  local expected = tonumber(expected_direction)
  if expected == nil or entity.direction == expected then
    return true
  end
  local supports_direction = mission_api.safe_property(
    entity,
    "supports_direction",
    mission_api.safe_property(
      entity.prototype,
      "supports_direction",
      nil
    )
  )
  if supports_direction == false then
    return true
  end
  if entity.type == "assembling-machine" then
    local ok_recipe, recipe = pcall(function()
      return entity.get_recipe()
    end)
    if ok_recipe and recipe ~= nil then
      local uses_fluid = false
      for _, ingredient in ipairs(recipe.ingredients or {}) do
        if tostring(ingredient.type or "item") == "fluid" then
          uses_fluid = true
          break
        end
      end
      if not uses_fluid then
        for _, product in ipairs(recipe.products or {}) do
          if tostring(product.type or "item") == "fluid" then
            uses_fluid = true
            break
          end
        end
      end
      if not uses_fluid then
        return true
      end
    end
  end
  local directionless_types = {
    ["container"] = true,
    ["logistic-container"] = true,
    ["linked-container"] = true,
    ["proxy-container"] = true,
    ["electric-pole"] = true,
    ["pipe"] = true,
    ["lab"] = true
  }
  if directionless_types[entity.type] then
    return true
  end
  if entity.type == "generator" then
    return entity.direction % 8 == expected % 8
  end
  return false
end

