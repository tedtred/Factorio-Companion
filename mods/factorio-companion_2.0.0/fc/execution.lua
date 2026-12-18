local _ENV = require("fc.runtime_environment")

function find_work_package(task, package_id)
  for _, package in ipairs(task.work_packages or {}) do
    if tostring(package.id) == tostring(package_id) then
      return package
    end
  end
  return nil
end

function package_worker_summary(record, worker)
  if record == nil or worker == nil then
    return nil
  end
  return {
    id = record.id,
    unit_number = record.unit_number,
    status = record.status,
    current_task = record.current_task,
    current_package = record.current_package,
    position = position_to_table(worker.position),
    destination = record.destination,
    path_status = record.path_status,
    path_requested_tick = record.path_requested_tick,
    repath_count = record.repath_count or 0,
    path_index = record.path_index or 0,
    path_count = #(record.path or {}),
    next_waypoint = (record.path or {})[record.path_index or 1],
    last_progress_tick = record.last_progress_tick,
    last_waypoint = record.last_waypoint,
    last_waypoint_distance = record.last_waypoint_distance,
    approach_index = record.approach_index,
    approach_destinations = record.approach_destinations
  }
end

mission_api.work_package_response_compact = false

function work_package_response(task, package, record, worker, status, message)
  local task_value = mission_api.work_package_response_compact and
    mission_api.runtime_execution_summary(task) or task
  return {
    ok = true,
    status = status,
    message = status ~= "blocked" and message or nil,
    error = status == "blocked" and message or nil,
    execution = task_value,
    package = mission_api.work_package_response_compact and
      mission_api.runtime_work_package_summary(package) or package,
    worker = package_worker_summary(record, worker)
  }
end

function package_batch_items(task, plan, batch)
  local actions = planned_action_map(plan)
  local items = {}
  for _, action_id in ipairs(batch or {}) do
    local key = tostring(task.revision_hash) .. ":" .. tostring(action_id)
    if ensure_storage().executed_actions[key] == nil then
      local action = actions[tostring(action_id)]
      if action == nil then
        return nil, "work package references missing action " .. tostring(action_id)
      end
      local action_type = tostring(action.type or "")
      local payload = plan_action_payload(action)
      if action_type == "build" then
        local item_name = tostring(payload.item or payload.entity or "")
        if item_name == "" then
          return nil, "build action " .. tostring(action_id) .. " has no placement item"
        end
        items[item_name] = (items[item_name] or 0) + 1
      elseif action_type == "fuel_train" then
        local item_name = trim(payload.item or "coal")
        local count = math.max(
          1,
          math.floor(tonumber(payload.count) or 100)
        )
        items[item_name] = (items[item_name] or 0) + count
      else
        mission_api.site_work_action_items(action_type, payload, items)
      end
    end
  end
  return items, nil
end

function batch_dependencies_ready(state, task, plan, batch)
  local actions = planned_action_map(plan)
  local earlier = {}
  for _, action_id_value in ipairs(batch or {}) do
    local action_id = tostring(action_id_value)
    local action = actions[action_id]
    if action == nil then
      return false, "work package references missing action " .. action_id
    end
    local action_key = tostring(task.revision_hash) .. ":" .. action_id
    if state.executed_actions[action_key] == nil then
      for _, dependency_value in ipairs(action.depends_on or {}) do
        local dependency = tostring(dependency_value)
        local dependency_key = tostring(task.revision_hash) .. ":" .. dependency
        if state.executed_actions[dependency_key] == nil and not earlier[dependency] then
          return false, action_id .. " is waiting for dependency " .. dependency
        end
      end
    end
    earlier[action_id] = true
  end
  return true, nil
end

function action_dependencies_ready(state, task, action)
  for _, dependency_value in ipairs(action.depends_on or {}) do
    local dependency = tostring(dependency_value)
    local dependency_key = tostring(task.revision_hash) .. ":" .. dependency
    if state.executed_actions[dependency_key] == nil then
      return false, tostring(action.id) .. " is waiting for dependency " .. dependency
    end
  end
  return true, nil
end

function all_packages_complete(task)
  if #(task.work_packages or {}) == 0 then
    return false
  end
  for _, package in ipairs(task.work_packages) do
    if package.status ~= "complete" then
      return false
    end
  end
  return true
end

function block_work_package(task, package, record, message)
  task.blocked_from_phase = task.phase or "execute_packages"
  package.status = "blocked"
  package.blocker = message
  task.status = "blocked"
  task.phase = "blocked"
  task.blocker = message
  task.progress_note = message
  if record ~= nil then
    record.status = "blocked"
    record.blocker = message
    local worker = resolve_entity(record, "character")
    if worker ~= nil and worker.valid then
      worker.walking_state = {
        walking = false,
        direction = defines.direction.north
      }
      pcall(function()
        worker.mining_state = {mining = false}
      end)
    end
  end
end

function execution_phase_response(task, status, message)
  local value = mission_api.work_package_response_compact and
    mission_api.runtime_execution_summary(task) or task
  return {
    ok = true,
    status = status,
    message = status ~= "blocked" and message or nil,
    error = status == "blocked" and message or nil,
    execution = value
  }
end

function first_work_package(task)
  for _, package in ipairs(task.work_packages or {}) do
    if package.status ~= "complete" then
      return package
    end
  end
  return (task.work_packages or {})[1]
end

function advance_execution_phase(state, task)
  local phase = tostring(task.phase or "inspect")
  if phase == "execute_packages" then
    return nil
  end

  local action = task.reservation or {}
  action.plan_id = action.plan_id or task.plan_id
  action.revision_hash = action.revision_hash or task.revision_hash
  local approved, approval_error = validate_task_approval(
    state,
    task,
    action
  )
  if not approved then
    task.blocked_from_phase = phase
    task.phase = "blocked"
    task.status = "blocked"
    task.blocker = approval_error
    return execution_phase_response(task, "blocked", approval_error)
  end

  local surface = get_surface(task.surface)
  local force = get_force(task.force)
  if phase == "inspect" then
    local ok, message = validate_execution_preconditions(
      state,
      task,
      surface,
      force
    )
    task.blocked_from_phase = ok and nil or phase
    task.phase = ok and "reserve" or "blocked"
    task.status = ok and "active" or "blocked"
    task.blocker = ok and "" or message
    task.progress_note = message
    return execution_phase_response(
      task,
      ok and "complete" or "blocked",
      message
    )
  end

  if phase == "reserve" then
    local valid, message = validate_execution_preconditions(
      state,
      task,
      surface,
      force
    )
    if not valid then
      task.blocked_from_phase = phase
      task.phase = "blocked"
      task.status = "blocked"
      task.blocker = message
      return execution_phase_response(task, "blocked", message)
    end
    local conflict = reservation_conflict(task, action)
    if conflict ~= nil then
      task.status = "working"
      task.progress_note = "queued behind overlapping reservation " ..
        tostring(conflict.id)
      return execution_phase_response(
        task,
        "working",
        task.progress_note
      )
    end
    local anchor = table_to_position(task.anchor) or {x = 0, y = 0}
    local record, worker, worker_error = acquire_worker(
      task,
      force,
      surface,
      anchor
    )
    if worker == nil then
      local blocked = tostring(worker_error or ""):find(
        "all companion workers",
        1,
        true
      ) == nil
      task.status = blocked and "blocked" or "working"
      task.phase = blocked and "blocked" or phase
      task.blocked_from_phase = blocked and phase or nil
      task.blocker = blocked and worker_error or ""
      return execution_phase_response(
        task,
        blocked and "blocked" or "working",
        worker_error
      )
    end
    local reserved, reservation_or_error = reserve_task_resources(
      task,
      action,
      worker
    )
    if reserved then
      for _, package in ipairs(task.work_packages or {}) do
        local _, package_worker, package_error = acquire_package_worker(
          task,
          package,
          force,
          surface
        )
        if package_worker == nil then
          reserved = false
          reservation_or_error = package_error
          break
        end
      end
    end
    if not reserved then
      task.blocked_from_phase = phase
      task.phase = "blocked"
      task.status = "blocked"
      task.blocker = reservation_or_error
      return execution_phase_response(
        task,
        "blocked",
        reservation_or_error
      )
    end
    local complete_message =
      "reserved plan area, package workers, and supplied materials"
    task.phase = "execute_packages"
    task.status = "active"
    task.progress_note = complete_message
    return execution_phase_response(task, "complete", complete_message)
  end

  if phase == "verify" then
    local status, message = verify_task_plan(state, task, surface, force)
    if status == "complete" then
      local paused, pause_error = pause_completed_batch_production(
        state,
        task
      )
      if not paused then
        status = "blocked"
        message = pause_error
      end
    end
    task.status = status == "complete" and "complete" or status
    task.phase = status == "complete" and "complete" or
      (status == "blocked" and "blocked" or "verify")
    task.blocked_from_phase = status == "blocked" and "verify" or nil
    task.blocker = status == "blocked" and message or ""
    task.progress_note = message
    if status == "complete" then
      release_task_reservation(task, "completed")
      if release_task_workers ~= nil then
        release_task_workers(task)
      end
      local plan = state.plans[task.plan_id]
      if plan ~= nil and plan.revision_hash == task.revision_hash then
        plan.status = "complete"
        plan.completed_tick = game.tick
      end
      add_event("execution_completed", {
        execution_id = task.id,
        plan_id = task.plan_id,
        player_index = task.owner_player or task.target_player
      })
    end
    return execution_phase_response(task, status, message)
  end

  task.blocked_from_phase = phase
  task.phase = "blocked"
  task.status = "blocked"
  task.blocker = "unsupported execution phase: " .. phase
  return execution_phase_response(task, "blocked", task.blocker)
end

function bridge_work_package_step(payload)
  mission_api.work_package_response_compact = payload.compact == true
  local state = ensure_storage()
  local execution_id = tostring(
    payload.execution_id or ""
  )
  local task = state.executions[execution_id]
  if task == nil then
    return {
      ok = false,
      error = "execution not found: " .. execution_id
    }
  end
  local package = find_work_package(task, tostring(payload.package_id or "")) or
    first_work_package(task)
  if package == nil then
    return {ok = false, error = "work package not found: " .. tostring(payload.package_id)}
  end
  if task.status == "complete" and package.status == "complete" then
    return work_package_response(
      task,
      package,
      nil,
      nil,
      "complete",
      "work package already complete"
    )
  end
  if task.status ~= "active" and task.status ~= "working" then
    return {
      ok = false,
      error = "execution is not active: " .. tostring(task.status),
      execution = execution_summary(task)
    }
  end
  local phase_response = advance_execution_phase(state, task)
  if phase_response ~= nil then
    return phase_response
  end
  if package.status == "complete" then
    return work_package_response(
      task,
      package,
      nil,
      nil,
      "complete",
      "work package already complete"
    )
  end
  local approved, approval_error = validate_task_approval(
    state,
    task,
    {
      plan_id = task.plan_id,
      revision_hash = task.revision_hash
    }
  )
  if not approved then
    block_work_package(task, package, nil, approval_error)
    return work_package_response(task, package, nil, nil, "blocked", approval_error)
  end
  local plan = state.plans[task.plan_id]
  if plan == nil or plan.revision_hash ~= task.revision_hash then
    local message = "approved plan revision is unavailable"
    block_work_package(task, package, nil, message)
    return work_package_response(task, package, nil, nil, "blocked", message)
  end

  local force = get_force(task.force)
  local surface = get_surface(task.surface)
  local record, worker, worker_error = acquire_package_worker(task, package, force, surface)
  if worker == nil then
    local message = worker_error or "package worker is unavailable"
    task.status = "working"
    task.progress_note = message
    package.status = "queued"
    return work_package_response(task, package, nil, nil, "working", message)
  end
  if record.status == "blocked" and record.blocker ~= nil then
    block_work_package(task, package, record, record.blocker)
    return work_package_response(task, package, record, worker, "blocked", record.blocker)
  end

  local batches = package.supply_batches or {}
  if #batches == 0 then
    batches = {package.action_ids or {}}
    package.supply_batches = batches
  end
  package.current_batch = tonumber(package.current_batch) or 0
  package.current_action = tonumber(package.current_action) or 0
  if package.current_batch >= #batches then
    package.status = "complete"
    package.completed_tick = game.tick
    local origin = worker_origin(task, surface)
    if origin ~= nil and
      distance(worker.position, origin) > WORKER_SUPPLY_ARRIVAL_DISTANCE then
      local ok_path, path_error = set_worker_destination(
        record,
        worker,
        origin,
        task.id
      )
      if not ok_path then
        local message = "completed worker could not clear the build area: " ..
          tostring(path_error)
        block_work_package(task, package, record, message)
        return work_package_response(task, package, record, worker, "blocked", message)
      end
    else
      mission_api.finish_worker_movement(
        record,
        worker,
        "waiting_verification"
      )
    end
    if all_packages_complete(task) then
      local message = "all work packages completed without duplicate mutations"
      task.status = "active"
      task.progress_note = message
      task.phase = "verify"
      local execution_value = mission_api.work_package_response_compact and
        mission_api.runtime_execution_summary(task) or task
      return {
        ok = true,
        status = "complete",
        message = message,
        execution = execution_value,
        package = mission_api.work_package_response_compact and
          mission_api.runtime_work_package_summary(package) or package,
        worker = package_worker_summary(record, worker)
      }
    end
    task.status = "working"
    task.progress_note = package.id ..
      " complete and clearing the build area; another package is still working"
    return work_package_response(task, package, record, worker, "complete", task.progress_note)
  end

  local batch = batches[package.current_batch + 1]
  if package.current_action >= #batch then
    package.current_batch = package.current_batch + 1
    package.current_action = 0
    package.batch_supplied = false
    package.status = "working"
    task.status = "working"
    task.progress_note = package.id .. " completed supply trip " .. tostring(package.current_batch)
    return work_package_response(task, package, record, worker, "working", task.progress_note)
  end

  if not package.batch_supplied then
    local dependencies_ready, dependency_error =
      batch_dependencies_ready(state, task, plan, batch)
    if not dependencies_ready then
      package.status = "waiting_dependency"
      task.status = "working"
      task.dependency_waits = task.dependency_waits or {}
      task.dependency_waits[package.id] = {
        tick = game.tick,
        message = dependency_error
      }
      task.progress_note = package.id .. ": " .. tostring(dependency_error)
      return work_package_response(
        task,
        package,
        record,
        worker,
        "waiting_dependency",
        task.progress_note
      )
    end
    if tostring(package.supply_mode or "depot") == "bootstrap" then
      package.batch_supplied = true
      package.status = "working"
      package.supplied_tick = game.tick
      record.status = "working"
      task.status = "working"
      task.progress_note = package.id ..
        " is using the physical bootstrap inventory"
      return work_package_response(
        task,
        package,
        record,
        worker,
        "working",
        task.progress_note
      )
    end
    local items, item_error = package_batch_items(task, plan, batch)
    if items == nil then
      block_work_package(task, package, record, item_error)
      return work_package_response(task, package, record, worker, "blocked", item_error)
    end
    local worker_inventory = worker.get_main_inventory()
    local needed_items = {}
    for name, count in pairs(items) do
      local remaining = math.max(
        0,
        (tonumber(count) or 0) - worker_inventory.get_item_count(name)
      )
      if remaining > 0 then
        needed_items[name] = remaining
      end
    end
    if next(needed_items) == nil then
      package.batch_supplied = true
      package.status = "working"
      package.supplied_tick = game.tick
      record.status = "working"
      task.status = "working"
      task.progress_note = package.id .. " completed its accumulated supply trip"
      return work_package_response(
        task,
        package,
        record,
        worker,
        "working",
        task.progress_note
      )
    end
    local origin = worker_supply_origin(task, surface, needed_items, worker)
    if origin == nil then
      local message = "registered same-surface depot is missing"
      block_work_package(task, package, record, message)
      return work_package_response(task, package, record, worker, "blocked", message)
    end
    -- The selected origin may be a midpoint whose reach radius covers several
    -- supply chests. Withdrawals use the worker's actual position, so it must
    -- reach that midpoint rather than merely its outer radius.
    if distance(worker.position, origin) > WORKER_SUPPLY_ARRIVAL_DISTANCE then
      if record.path_status == "failed" and (record.repath_count or 0) >= 1 then
        local message =
          "worker could not path back to the registered depot from " ..
          string.format("%.1f,%.1f", worker.position.x, worker.position.y) ..
          " after two attempts: " ..
          tostring(record.path_error or record.blocker or "no physical path")
        block_work_package(task, package, record, message)
        return work_package_response(task, package, record, worker, "blocked", message)
      end
      local ok_path, path_error = set_worker_destination(record, worker, origin, task.id)
      if not ok_path and (record.repath_count or 0) >= 1 then
        block_work_package(task, package, record, path_error)
        return work_package_response(task, package, record, worker, "blocked", path_error)
      end
      package.status = "working"
      task.status = "working"
      task.progress_note = package.id .. " is returning to the depot"
      return work_package_response(task, package, record, worker, "working", task.progress_note)
    end
    mission_api.finish_worker_movement(record, worker, "working")
    local local_available = total_supply_items(
      force.name,
      surface.name,
      worker.position
    )
    local network = worker_logistic_network(worker, force.name)
    local withdrawal = {}
    for name, count in pairs(needed_items) do
      local available_count = local_available[name] or 0
      if network ~= nil then
        local ok_network, network_count = pcall(function()
          return network.get_item_count(name)
        end)
        if ok_network then
          available_count = available_count + network_count
        end
      end
      local take = math.min(count, available_count)
      if take > 0 then
        withdrawal[name] = take
      end
    end
    if next(withdrawal) == nil then
      package.status = "waiting_supply"
      record.status = "waiting_supply"
      task.status = "working"
      local wanted = {}
      for _, name in ipairs(sorted_keys(needed_items)) do
        if #wanted < 4 then
          table.insert(wanted, tostring(needed_items[name]) .. " " .. name)
        end
      end
      task.progress_note = package.id ..
        " found no required items at the selected depot (still needs " ..
        table.concat(wanted, ", ") .. ")"
      return work_package_response(
        task,
        package,
        record,
        worker,
        "working",
        task.progress_note
      )
    end
    local ok_supply, supply_error = withdraw_from_supply(
      force.name,
      worker,
      withdrawal
    )
    if not ok_supply then
      package.status = "waiting_supply"
      record.status = "waiting_supply"
      task.status = "working"
      task.progress_note = package.id .. " is waiting for supplies: " .. tostring(supply_error)
      return work_package_response(task, package, record, worker, "working", task.progress_note)
    end
    local complete_manifest = true
    for name, count in pairs(items) do
      if worker_inventory.get_item_count(name) < count then
        complete_manifest = false
        break
      end
    end
    package.batch_supplied = complete_manifest
    package.status = "working"
    if complete_manifest then
      package.supplied_tick = game.tick
    end
    record.status = "working"
    task.status = "working"
    task.progress_note = (
      complete_manifest and
      package.id .. " loaded supply trip " ..
        tostring(package.current_batch + 1) or
      package.id .. " loaded a partial manifest and will visit another depot"
    )
    return work_package_response(task, package, record, worker, "working", task.progress_note)
  end

  local action_id = tostring(batch[package.current_action + 1])
  local action = planned_action_map(plan)[action_id]
  if action == nil then
    local message = "work package references missing action " .. action_id
    block_work_package(task, package, record, message)
    return work_package_response(task, package, record, worker, "blocked", message)
  end
  local action_key = tostring(task.revision_hash) .. ":" .. action_id
  local executed = state.executed_actions[action_key]
  if executed ~= nil then
    package.current_action = package.current_action + 1
    task.progress_note = action_id .. " was already committed; advancing without mutation"
    return work_package_response(task, package, record, worker, "working", task.progress_note)
  end
  local dependencies_ready, dependency_error =
    action_dependencies_ready(state, task, action)
  if not dependencies_ready then
    package.status = "waiting_dependency"
    task.status = "working"
    task.dependency_waits = task.dependency_waits or {}
    task.dependency_waits[package.id] = {
      tick = game.tick,
      message = dependency_error
    }
    task.progress_note = package.id .. ": " .. tostring(dependency_error)
    return work_package_response(
      task,
      package,
      record,
      worker,
      "waiting_dependency",
      task.progress_note
    )
  end
  local action_payload = plan_action_payload(action)
  local action_type = tostring(action.type or "")
  local action_entity = tostring(action_payload.entity or "")
  local allow_belt_approach =
    action_type == "transfer_inventory" or
    (
      action_type == "build" and (
        action_entity == "transport-belt" or
        action_entity == "underground-belt" or
        action_entity == "splitter"
      )
    )
  local destination = table_to_position(action_payload.position)
  if destination == nil and action_type == "hand_craft" then
    destination = worker.position
  end
  if action_type == "mine_entity" then
    local bootstrap = mission_api.bootstrap_for_task(
      task,
      action_payload
    )
    local progress = mission_api.bootstrap_action_progress(
      bootstrap,
      action_id,
      "mine_entity",
      tonumber(action_payload.amount) or 1
    )
    local current_target = progress and
      table_to_position(progress.details.target_position) or nil
    if current_target ~= nil then
      destination = current_target
    end
  end
  if destination == nil then
    local message = action_type .. " action " .. action_id ..
      " has no valid position"
    block_work_package(task, package, record, message)
    return work_package_response(task, package, record, worker, "blocked", message)
  end
  local required_reach = WORKER_REACH_DISTANCE
  if action_type == "survey_sector" then
    required_reach = 7.5
  elseif action_type == "move_to" then
    required_reach = 1
  elseif action_type == "mine_entity" then
    required_reach = math.max(
      1.5,
      math.min(
        3,
        tonumber(worker.resource_reach_distance) or 3
      ) - 0.25
    )
  elseif action_type == "transfer_inventory" or
    action_type == "stow_materials" then
    required_reach = 6
  elseif action_type == "gather_resource" then
    required_reach = 1.5
  end
  if distance(worker.position, destination) > required_reach then
    if action_type == "mine_entity" then
      pcall(function()
        worker.mining_state = {mining = false}
      end)
    end
    local approach_key = tostring(task.revision_hash) .. ":" .. action_id ..
      ":" .. string.format(
        "%.3f:%.3f:%.3f",
        destination.x,
        destination.y,
        required_reach
      )
    local approach
    if record.approach_action_key == approach_key and
      (record.approach_destinations or {})[
        tonumber(record.approach_index) or 1
      ] ~= nil then
      approach = table_to_position(
        record.approach_destinations[
          tonumber(record.approach_index) or 1
        ]
      )
    end
    if approach == nil or not mission_api.worker_position_is_stable(
      surface,
      force,
      approach,
      worker,
      allow_belt_approach
    ) then
      local approaches = mission_api.worker_approach_positions(
        surface,
        force,
        destination,
        worker,
        worker_origin(task, surface),
        allow_belt_approach,
        -- A worker stops up to a tile short of its waypoint. Stowing aims
        -- well inside its reach so that stop still counts as arrived.
        action_type == "stow_materials" and required_reach - 2 or (
          action_type == "survey_sector" or
          action_type == "mine_entity" or
          action_type == "transfer_inventory" or
          action_type == "gather_resource" or
          action_type == "move_to"
        ) and required_reach or nil
      )
      record.approach_action_key = approach_key
      record.approach_destinations = {}
      for _, candidate in ipairs(approaches) do
        table.insert(
          record.approach_destinations,
          position_to_table(candidate)
        )
      end
      record.approach_index = 1
      approach = approaches[1]
    end
    if approach == nil then
      local message = "no physical approach position exists for " .. action_id
      block_work_package(task, package, record, message)
      return work_package_response(task, package, record, worker, "blocked", message)
    end
    local ok_path, path_error = set_worker_destination(
      record,
      worker,
      approach,
      task.id,
      true
    )
    if not ok_path then
      local message =
        "worker could not path to " .. action_id ..
        " after exhausting physical approaches: " ..
        tostring(path_error or "no physical path")
      block_work_package(task, package, record, message)
      return work_package_response(task, package, record, worker, "blocked", message)
    end
    task.status = "working"
    package.status = "working"
    task.progress_note = package.id .. " is walking to " .. action_id
    return work_package_response(task, package, record, worker, "working", task.progress_note)
  end
  if record.destination ~= nil then
    mission_api.finish_worker_movement(record, worker, "working")
  end
  local needs_standoff = false
  local build_clearance = 0
  if action_type == "build" and
    action_payload.entity ~= "transport-belt" and
    action_payload.entity ~= "underground-belt" then
    needs_standoff, build_clearance =
      mission_api.worker_blocks_build_site(
        surface,
        force,
        worker,
        action_payload
      )
  end
  if needs_standoff then
    local stand_key = tostring(task.revision_hash) .. ":" .. action_id
    local stand_position
    if record.stand_action_key == stand_key and record.stand_destination ~= nil then
      stand_position = table_to_position(record.stand_destination)
    end
    if stand_position == nil or not mission_api.worker_position_is_stable(
      surface,
      force,
      stand_position,
      worker
    ) then
      stand_position = mission_api.worker_stand_position(
        surface,
        force,
        destination,
        worker,
        build_clearance,
        worker_origin(task, surface)
      )
      record.stand_action_key = stand_key
      record.stand_destination = stand_position and position_to_table(stand_position) or nil
    end
    if stand_position == nil then
      local message = "no reachable stand-off position exists near " .. action_id
      block_work_package(task, package, record, message)
      return work_package_response(task, package, record, worker, "blocked", message)
    end
    if distance(worker.position, stand_position) > 0.5 then
      local ok_path, path_error = set_worker_destination(
        record,
        worker,
        stand_position,
        task.id
      )
      if not ok_path and (record.repath_count or 0) >= 1 then
        block_work_package(task, package, record, path_error)
        return work_package_response(task, package, record, worker, "blocked", path_error)
      end
      task.status = "working"
      package.status = "working"
      task.progress_note = package.id .. " is stepping clear to build " .. action_id
      return work_package_response(task, package, record, worker, "working", task.progress_note)
    end
    record.stand_action_key = nil
    record.stand_destination = nil
  end

  local ok_action
  local action_message
  local retryable = false
  if action_type == "build" then
    ok_action, action_message, retryable = worker_build_entity(
      worker,
      surface,
      force,
      action_payload,
      ensure_storage().plans[tostring(task.plan_id or "")]
    )
  elseif mission_api.is_site_work_action(action_type) then
    ok_action, action_message, retryable =
      mission_api.execute_site_work_action(
        action_type,
        worker,
        surface,
        force,
        action_payload,
        task
      )
  elseif action_type == "set_recipe" then
    ok_action, action_message = worker_set_recipe(surface, action_payload)
  elseif action_type == "set_direction" then
    ok_action, action_message, retryable =
      mission_api.worker_set_direction(
        worker,
        surface,
        force,
        action_payload
      )
  elseif action_type == "gather_resource" then
    ok_action, action_message = mission_api.worker_gather_resource(
      worker,
      surface,
      force,
      action_payload
    )
  elseif action_type == "survey_sector" then
    ok_action, action_message, retryable =
      mission_api.worker_survey_sector(
        worker,
        force,
        action_payload,
        task,
        record,
        action_id
      )
  elseif action_type == "move_to" then
    ok_action = true
    action_message = "worker reached the approved movement waypoint"
  elseif action_type == "mine_entity" then
    ok_action, action_message, retryable =
      mission_api.worker_mine_entity(
        worker,
        surface,
        force,
        action_payload,
        task,
        action_id
      )
  elseif action_type == "hand_craft" then
    ok_action, action_message, retryable =
      mission_api.worker_hand_craft(
        worker,
        force,
        action_payload,
        task,
        action_id
      )
  elseif action_type == "transfer_inventory" then
    ok_action, action_message, retryable =
      mission_api.worker_transfer_inventory(
        worker,
        surface,
        action_payload,
        task,
        action_id
      )
  elseif action_type == "register_input" then
    ok_action, action_message = mission_api.worker_register_input(
      worker,
      surface,
      force,
      action_payload,
      task.owner_player or task.target_player,
      ensure_storage().plans[tostring(task.plan_id or "")]
    )
  elseif action_type == "register_fluid" then
    ok_action, action_message = mission_api.worker_register_fluid(
      worker,
      surface,
      force,
      action_payload,
      task.owner_player or task.target_player
    )
  elseif action_type == "register_supply" then
    ok_action, action_message = mission_api.worker_register_supply(
      worker,
      surface,
      force,
      action_payload
    )
  elseif action_type == "set_station_name" then
    ok_action, action_message = mission_api.worker_set_station_name(
      worker,
      surface,
      force,
      action_payload
    )
  elseif action_type == "fuel_train" then
    ok_action, action_message = mission_api.worker_fuel_train(
      worker,
      surface,
      force,
      action_payload
    )
  elseif action_type == "configure_train" then
    ok_action, action_message = mission_api.worker_configure_train(
      worker,
      surface,
      force,
      action_payload,
      task
    )
  elseif action_type == "launch_rocket" then
    ok_action, action_message, retryable =
      mission_api.worker_launch_rocket(
        worker,
        surface,
        force,
        action_payload,
        task
      )
  else
    ok_action = false
    action_message = "work packages do not support action type " .. action_type
  end
  if not ok_action then
    if retryable then
      package.status = "working"
      record.status = "working"
      task.status = "working"
      task.progress_note = package.id .. ": " .. action_message
      return work_package_response(task, package, record, worker, "working", task.progress_note)
    end
    block_work_package(task, package, record, action_message)
    return work_package_response(task, package, record, worker, "blocked", action_message)
  end
  local bootstrap = mission_api.bootstrap_for_task(
    task,
    action_payload
  )
  local bootstrap_phase = trim(action_payload.bootstrap_phase)
  local is_bootstrap_phase =
    bootstrap_phase == "survey" or
    bootstrap_phase == "starter" or
    bootstrap_phase == "power" or
    bootstrap_phase == "plates"
  if bootstrap ~= nil then
    bootstrap.worker_ids = bootstrap.worker_ids or {}
    if not mission_api.value_in_list(bootstrap.worker_ids, record.id) then
      table.insert(bootstrap.worker_ids, record.id)
      table.sort(bootstrap.worker_ids)
    end
    if action_type == "register_supply" then
      local depot_position = table_to_position(action_payload.position)
      local depot = depot_position and
        mission_api.approved_entity_by_unit_number(
          surface,
          tonumber(action_payload.unit_number),
          trim(action_payload.entity),
          depot_position
        ) or nil
      if depot ~= nil and depot.valid then
        bootstrap.depot_unit_number = tonumber(depot.unit_number) or 0
        bootstrap.depot = {
          unit_number = tonumber(depot.unit_number) or 0,
          entity = depot.name,
          position = position_to_table(depot.position),
          registered_tick = game.tick
        }
      end
    end
    if type(action_payload.bootstrap_selected_site) == "table" then
      bootstrap.selected_site = action_payload.bootstrap_selected_site
    end
    if type(action_payload.bootstrap_patch_ids) == "table" then
      bootstrap.selected_patch_ids = action_payload.bootstrap_patch_ids
    end
    if is_bootstrap_phase and bootstrap.status ~= "complete" then
      bootstrap.stage = bootstrap_phase
      bootstrap.status = (
        bootstrap_phase == "plates" and
        action_payload.bootstrap_complete == true
      ) and "complete" or "working"
      bootstrap.phase_checkpoints =
        bootstrap.phase_checkpoints or {}
      bootstrap.phase_checkpoints[bootstrap_phase] = game.tick
    end
    if bootstrap.status ~= "complete" then
      bootstrap.checkpoint = {
        phase = tostring(bootstrap.stage or ""),
        tick = game.tick,
        completed_action_id = action_id,
        execution_id = task.id,
        package_id = package.id
      }
      bootstrap.active_plan_id = plan.id
    end
    bootstrap.updated_tick = game.tick
    mission_api.update_bootstrap_inventory(bootstrap, worker)
  end
  state_repository.record_executed_action(action_key, {
    tick = game.tick,
    message = action_message,
    execution_id = task.id,
    package_id = package.id,
    revision_hash = task.revision_hash,
    action_id = action_id,
    worker_id = record.id
  })
  package.current_action = package.current_action + 1
  package.status = "working"
  package.blocker = nil
  record.status = "working"
  record.blocker = nil
  record.stand_action_key = nil
  record.stand_destination = nil
  record.approach_action_key = nil
  record.approach_destinations = nil
  record.approach_index = nil
  task.status = "working"
  task.blocker = ""
  task.progress_note = package.id .. ": " .. action_message
  plan.status = "working"
  return work_package_response(task, package, record, worker, "working", task.progress_note)
end

