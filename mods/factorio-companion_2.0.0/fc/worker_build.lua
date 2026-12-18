local _ENV = require("fc.runtime_environment")

-- Mine the trees and rocks the approved plan lists as standing under this
-- build. Only neutral natural entities named in the plan's own clearance
-- list are touched, and only from within the worker's reach.
function worker_clear_planned_natural(worker, surface, plan, action)
  if plan == nil or not mission_api.plan_allows_natural_clearance(plan) then
    return 0
  end
  local position = table_to_position(action.position)
  if position == nil or
    distance(worker.position, position) > WORKER_REACH_DISTANCE then
    return 0
  end
  local box = mission_api.planned_collision_box({
    name = tostring(action.entity or ""),
    position = action.position,
    direction = action.direction
  })
  local inventory = worker.get_main_inventory()
  if box == nil or inventory == nil or not inventory.valid then
    return 0
  end
  local clearances = (plan.mission_quote or {}).natural_clearances or {}
  local cleared = 0
  for _, entity in ipairs(surface.find_entities_filtered({
    area = {{box.left, box.top}, {box.right, box.bottom}},
    type = {"tree", "simple-entity"}
  })) do
    for _, clearance in ipairs(clearances) do
      if mission_api.natural_clearance_matches(clearance, entity) then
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
        break
      end
    end
  end
  return cleared
end

function worker_build_entity(worker, surface, force, action, plan)
  local entity_name = tostring(action.entity or "")
  local item_name = tostring(action.item or entity_name)
  local position = table_to_position(action.position)
  if entity_name == "" or position == nil then
    return false, "build step requires entity and position"
  end
  local existing = surface.find_entity(entity_name, position)
  if existing ~= nil and existing.valid and existing.force.name == force.name then
    if action.direction ~= nil and
      not mission_api.entity_direction_matches(
        existing,
        action.direction
      ) then
      return false, entity_name .. " has the wrong direction"
    end
    if entity_name == "underground-belt" and action.belt_to_ground_type ~= nil and
      existing.belt_to_ground_type ~= action.belt_to_ground_type then
      return false, entity_name .. " has the wrong underground endpoint type"
    end
    local ok_filter, filter_error =
      mission_api.apply_approved_inserter_filter(existing, action)
    if not ok_filter then
      return false, filter_error
    end
    local ok_power, power_error = mission_api.connect_approved_power_parent(
      surface,
      force,
      existing,
      action
    )
    if not ok_power then
      return false, power_error
    end
    return true, entity_name .. " already exists at the approved position"
  end
  if distance(worker.position, position) > WORKER_REACH_DISTANCE then
    return false, "worker is too far from build site"
  end
  local inventory = worker.get_main_inventory()
  if inventory == nil or not inventory.valid then
    return false, "worker inventory is unavailable"
  end
  if inventory.get_item_count(item_name) < 1 then
    return false, "worker is missing " .. item_name
  end
  local direction = tonumber(action.direction) or defines.direction.north
  worker_clear_planned_natural(worker, surface, plan, action)
  local can_place = surface.can_place_entity({
    name = entity_name,
    position = position,
    direction = direction,
    type = action.belt_to_ground_type,
    force = force
  })
  if not can_place then
    local nearby_workers = surface.find_entities_filtered({
      position = position,
      radius = 4,
      type = "character",
      force = force
    })
    for _, nearby in ipairs(nearby_workers) do
      if nearby.valid and nearby.unit_number ~= worker.unit_number then
        local state = ensure_storage()
        local completed_record = nil
        local completed_task = nil
        for _, candidate in pairs(state.workers) do
          local candidate_entity = resolve_entity(candidate, "character")
          if candidate_entity ~= nil and candidate_entity.valid and
            candidate_entity.unit_number == nearby.unit_number then
            local candidate_task = state.executions[
              tostring(candidate.current_task or "")
            ]
            if candidate_task ~= nil then
              for _, candidate_package in ipairs(
                candidate_task.work_packages or {}
              ) do
                if tostring(candidate_package.id or "") ==
                  tostring(candidate.current_package or "") and
                  candidate_package.status == "complete" then
                  completed_record = candidate
                  completed_task = candidate_task
                  break
                end
              end
            end
            break
          end
        end
        if completed_record ~= nil and completed_task ~= nil then
          local clearance_key = table.concat({
            tostring(completed_task.id or ""),
            tostring(entity_name),
            string.format("%.3f", position.x),
            string.format("%.3f", position.y)
          }, ":")
          if completed_record.clearance_action_key ~= clearance_key or
            completed_record.destination == nil then
            local approaches = mission_api.worker_approach_positions(
              surface,
              force,
              position,
              nearby,
              worker_origin(completed_task, surface),
              false,
              7
            )
            if approaches[1] == nil then
              approaches = mission_api.worker_approach_positions(
                surface,
                force,
                position,
                nearby,
                worker_origin(completed_task, surface),
                true,
                7
              )
            end
            if approaches[1] ~= nil then
              completed_record.approach_destinations = {}
              for _, approach in ipairs(approaches) do
                table.insert(
                  completed_record.approach_destinations,
                  position_to_table(approach)
                )
              end
              completed_record.approach_index = 1
              completed_record.clearance_action_key = clearance_key
              completed_record.blocker = nil
              local redirected = set_worker_destination(
                completed_record,
                nearby,
                approaches[1],
                completed_task.id,
                true
              )
              if redirected then
                return false,
                  "redirecting a completed package worker clear of " ..
                    entity_name,
                  true
              end
            end
          else
            return false,
              "waiting for a completed package worker to clear " ..
                entity_name,
              true
          end
        end
        return false, "waiting for another package worker to clear " .. entity_name, true
      end
    end
    local nearby_entities = surface.find_entities_filtered({
      position = position,
      radius = 2
    })
    table.sort(nearby_entities, function(left, right)
      if left.name ~= right.name then
        return left.name < right.name
      end
      return tostring(left.unit_number or "") < tostring(right.unit_number or "")
    end)
    local diagnostics = {}
    for _, nearby in ipairs(nearby_entities) do
      if nearby.valid and nearby.unit_number ~= worker.unit_number and #diagnostics < 8 then
        table.insert(
          diagnostics,
          nearby.name .. "@" ..
            tostring(math.floor(nearby.position.x * 10) / 10) .. "," ..
            tostring(math.floor(nearby.position.y * 10) / 10)
        )
      end
    end
    local detail = #diagnostics > 0 and
      "; nearby " .. table.concat(diagnostics, " ") or
      "; no nearby entity blocker was found"
    return false, "cannot place " .. entity_name .. " at " .. position.x .. "," .. position.y ..
      "; worker at " .. tostring(math.floor(worker.position.x * 10) / 10) .. "," ..
      tostring(math.floor(worker.position.y * 10) / 10) .. detail
  end
  inventory.remove({name = item_name, count = 1})
  local created = surface.create_entity({
    name = entity_name,
    position = position,
    direction = direction,
    type = action.belt_to_ground_type,
    force = force,
    raise_built = true
  })
  if created == nil then
    inventory.insert({name = item_name, count = 1})
    return false, "failed to create " .. entity_name
  end
  if action.recipe ~= nil and
    action.defer_recipe ~= true and
    created.set_recipe ~= nil then
    pcall(function()
      created.set_recipe(action.recipe)
    end)
  end
  if created.valid and created.direction ~= direction then
    created.direction = direction
  end
  local ok_filter, filter_error =
    mission_api.apply_approved_inserter_filter(created, action)
  if not ok_filter then
    created.destroy({raise_destroy = true})
    inventory.insert({name = item_name, count = 1})
    return false, filter_error
  end
  local ok_power, power_error = mission_api.connect_approved_power_parent(
    surface,
    force,
    created,
    action
  )
  if not ok_power then
    created.destroy({raise_destroy = true})
    inventory.insert({name = item_name, count = 1})
    return false, power_error
  end
  return true, "built " .. entity_name
end

mission_api.worker_position_is_stable = function(
  surface,
  force,
  position,
  worker,
  allow_belts
)
  if not surface.can_place_entity({
    name = "character",
    position = position,
    force = force,
    entity_to_ignore = worker
  }) then
    return false
  end
  if allow_belts == true then
    return true
  end
  return #surface.find_entities_filtered({
    position = position,
    radius = 1,
    type = {
      "transport-belt",
      "underground-belt",
      "splitter",
      "loader",
      "loader-1x1"
    }
  }) == 0
end

mission_api.worker_stand_position = function(
  surface,
  force,
  build_position,
  worker,
  clearance,
  origin
)
  local stand_distance = math.max(5, (tonumber(clearance) or 0) + 3)
  local maximum_distance = math.max(
    stand_distance,
    WORKER_REACH_DISTANCE - 2
  )
  local reference = origin or worker.position
  local offsets = {}
  local search_radius = math.floor(maximum_distance)
  for offset_x = -search_radius, search_radius do
    for offset_y = -search_radius, search_radius do
      local offset_distance = math.sqrt(
        offset_x * offset_x + offset_y * offset_y
      )
      if offset_distance >= stand_distance and
        offset_distance <= maximum_distance then
        table.insert(offsets, {x = offset_x, y = offset_y})
      end
    end
  end
  table.sort(offsets, function(left, right)
    local left_position = {
      x = build_position.x + left.x,
      y = build_position.y + left.y
    }
    local right_position = {
      x = build_position.x + right.x,
      y = build_position.y + right.y
    }
    local left_distance = distance(reference, left_position)
    local right_distance = distance(reference, right_position)
    if math.abs(left_distance - right_distance) > 0.01 then
      return left_distance < right_distance
    end
    left_distance = distance(worker.position, left_position)
    right_distance = distance(worker.position, right_position)
    if math.abs(left_distance - right_distance) > 0.01 then
      return left_distance < right_distance
    end
    if left.x ~= right.x then
      return left.x < right.x
    end
    return left.y < right.y
  end)
  for _, offset in ipairs(offsets) do
    local candidate = {
      x = build_position.x + offset.x,
      y = build_position.y + offset.y
    }
    if mission_api.worker_position_is_stable(
      surface,
      force,
      candidate,
      worker
    ) then
      return candidate
    end
  end
  local fallback = surface.find_non_colliding_position(
    "character",
    build_position,
    maximum_distance,
    0.5,
    true
  )
  if fallback ~= nil and
    distance(fallback, build_position) >= stand_distance and
    mission_api.worker_position_is_stable(
    surface,
    force,
    fallback,
    worker
  ) then
    return fallback
  end
  return nil
end

mission_api.worker_approach_positions = function(
  surface,
  force,
  build_position,
  worker,
  origin,
  allow_belts,
  approach_radius
)
  local outer_radius = approach_radius ~= nil and
    math.max(1, math.floor(tonumber(approach_radius) or 1)) or
    math.floor(
      WORKER_REACH_DISTANCE - WORKER_APPROACH_MARGIN
    )
  local inner_radius = math.max(1, outer_radius - 2)
  local reference = origin or worker.position
  local candidates = {}
  local on_belt = {}
  for offset_x = -outer_radius, outer_radius do
    for offset_y = -outer_radius, outer_radius do
      local radius_squared = offset_x * offset_x + offset_y * offset_y
      if radius_squared >= inner_radius * inner_radius and
        radius_squared <= outer_radius * outer_radius then
        local candidate = {
          x = build_position.x + offset_x,
          y = build_position.y + offset_y
        }
        if mission_api.worker_position_is_stable(
          surface,
          force,
          candidate,
          worker,
          allow_belts
        ) then
          -- A belt carries a standing worker out of reach before the action
          -- finishes, so a tile beside a belt is only a last resort.
          if allow_belts == true and
            not mission_api.worker_position_is_stable(
              surface,
              force,
              candidate,
              worker,
              false
            ) then
            on_belt[tostring(candidate.x) .. ":" .. tostring(candidate.y)] =
              true
          end
          table.insert(candidates, candidate)
        end
      end
    end
  end
  table.sort(candidates, function(left, right)
    local left_belt =
      on_belt[tostring(left.x) .. ":" .. tostring(left.y)] == true
    local right_belt =
      on_belt[tostring(right.x) .. ":" .. tostring(right.y)] == true
    if left_belt ~= right_belt then
      return right_belt
    end
    local left_distance = distance(worker.position, left)
    local right_distance = distance(worker.position, right)
    if math.abs(left_distance - right_distance) > 0.01 then
      return left_distance < right_distance
    end
    left_distance = distance(reference, left)
    right_distance = distance(reference, right)
    if math.abs(left_distance - right_distance) > 0.01 then
      return left_distance < right_distance
    end
    if left.y ~= right.y then
      return left.y < right.y
    end
    return left.x < right.x
  end)
  if candidates[1] ~= nil then
    local result = {}
    local selected = {}
    local minimum_separation = math.max(2, outer_radius / 2)
    for _, candidate in ipairs(candidates) do
      local separated = true
      for _, prior in ipairs(result) do
        if distance(prior, candidate) < minimum_separation then
          separated = false
          break
        end
      end
      if separated then
        table.insert(result, candidate)
        selected[tostring(candidate.x) .. ":" .. tostring(candidate.y)] = true
      end
      if #result >= 8 then
        break
      end
    end
    for _, candidate in ipairs(candidates) do
      local key = tostring(candidate.x) .. ":" .. tostring(candidate.y)
      if not selected[key] then
        table.insert(result, candidate)
        selected[key] = true
      end
      if #result >= 12 then
        break
      end
    end
    return result
  end
  local fallback = surface.find_non_colliding_position(
    "character",
    build_position,
    outer_radius,
    0.5,
    true
  )
  if fallback ~= nil and mission_api.worker_position_is_stable(
    surface,
    force,
    fallback,
    worker,
    allow_belts
  ) then
    return {fallback}
  end
  return {}
end

mission_api.worker_blocks_build_site = function(surface, force, worker, action)
  local entity_name = tostring(action.entity or "")
  local position = table_to_position(action.position)
  if entity_name == "" or position == nil then
    return false, 0
  end
  local existing = surface.find_entity(entity_name, position)
  if existing ~= nil and existing.valid and existing.force.name == force.name then
    return false, 0
  end
  local prototype = prototypes.entity[entity_name]
  if prototype == nil then
    return false, 0
  end
  local entity_box = prototype.collision_box
  local entity_left = table_to_position(entity_box.left_top or entity_box[1])
  local entity_right = table_to_position(entity_box.right_bottom or entity_box[2])
  if entity_left == nil or entity_right == nil then
    return false, 0
  end
  local entity_extent = math.max(
    math.abs(entity_left.x),
    math.abs(entity_left.y),
    math.abs(entity_right.x),
    math.abs(entity_right.y)
  )
  local clearance = entity_extent + 1.5
  return (
    math.abs(worker.position.x - position.x) < clearance and
    math.abs(worker.position.y - position.y) < clearance
  ), clearance
end

mission_api.approved_entity_by_unit_number = function(
  surface,
  unit_number,
  entity_name,
  approved_position
)
  entity_name = trim(entity_name)
  unit_number = tonumber(unit_number)
  if unit_number ~= nil and unit_number <= 0 then
    unit_number = nil
  end
  local entity = nil
  if unit_number ~= nil then
    pcall(function()
      entity = game.get_entity_by_unit_number(unit_number)
    end)
  end
  if entity ~= nil and entity.valid and entity.surface == surface and
    (entity_name == "" or entity.name == entity_name) then
    return entity
  end
  if unit_number == nil and entity_name == "" then
    return nil
  end
  local position = table_to_position(approved_position)
  if position == nil then
    return nil
  end
  local filter = {
    position = position,
    radius = unit_number == nil and 1 or WORKER_REACH_DISTANCE
  }
  if entity_name ~= "" then
    filter.name = entity_name
  end
  local candidates = surface.find_entities_filtered(filter)
  table.sort(candidates, function(left, right)
    local left_distance = distance(left.position, position)
    local right_distance = distance(right.position, position)
    if math.abs(left_distance - right_distance) > 0.001 then
      return left_distance < right_distance
    end
    if left.position.y ~= right.position.y then
      return left.position.y < right.position.y
    end
    return left.position.x < right.position.x
  end)
  for _, candidate in ipairs(candidates) do
    if candidate.valid and (
      unit_number == nil or candidate.unit_number == unit_number
    ) then
      return candidate
    end
  end
  return nil
end

mission_api.bootstrap_for_task = function(task, action)
  local state = ensure_storage()
  local bootstrap_id = trim(action and action.bootstrap_id)
  for _, bootstrap in pairs(state.bootstrap_states) do
    if (
      bootstrap_id ~= "" and
      tostring(bootstrap.id or "") == bootstrap_id
    ) or (
      bootstrap_id == "" and
      tostring(bootstrap.mission_id or "") ==
        tostring(task and task.mission_id or "") and
      tonumber(bootstrap.owner_player or 0) ==
        tonumber(
          task and (
            task.owner_player or task.target_player
          ) or 0
        ) and
      tostring(bootstrap.force or "") ==
        tostring(task and task.force or "") and
      tostring(bootstrap.surface or "") ==
        tostring(task and task.surface or "")
    ) then
      return bootstrap
    end
  end
  return nil
end

