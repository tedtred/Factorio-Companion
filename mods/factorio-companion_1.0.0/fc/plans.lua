local _ENV = require("fc.runtime_environment")

function plan_summary(plan)
  return {
    id = plan.id,
    plan_id = plan.plan_id or plan.id,
    revision = plan.revision,
    revision_hash = plan.revision_hash,
    protocol_version = plan.protocol_version or 1,
    title = plan.title,
    status = plan.status,
    target_player = plan.target_player,
    force = plan.force,
    surface = plan.surface,
    entity_ghost_count = #(plan.entity_ghosts or {}),
    tile_ghost_count = #(plan.tile_ghosts or {}),
    tag_count = #(plan.tags or {}),
    summary = plan.summary,
    risk = plan.risk,
    task_id = plan.task_id,
    approved_revision_hash = plan.approved_revision_hash
  }
end

function validate_plan_shape(plan)
  if type(plan) ~= "table" then
    return false, "plan must be an object"
  end
  plan.id = plan.id or plan.plan_id
  plan.plan_id = plan.plan_id or plan.id
  if trim(plan.id) == "" then
    return false, "plan.id is required"
  end
  if type(plan.entity_ghosts) ~= "table" then
    return false, "plan.entity_ghosts is required"
  end
  if #(plan.entity_ghosts or {}) > MAX_PLAN_GHOSTS then
    return false, "plan exceeds max ghost count"
  end
  for index, ghost in ipairs(plan.entity_ghosts) do
    if type(ghost.name) ~= "string" or trim(ghost.name) == "" then
      return false, "entity ghost " .. index .. " is missing name"
    end
    if table_to_position(ghost.position) == nil then
      return false, "entity ghost " .. index .. " has invalid position"
    end
  end
  for index, ghost in ipairs(plan.tile_ghosts or {}) do
    if type(ghost.name) ~= "string" or trim(ghost.name) == "" then
      return false, "tile ghost " .. index .. " is missing name"
    end
    if table_to_position(ghost.position) == nil then
      return false, "tile ghost " .. index .. " has invalid position"
    end
  end
  if tonumber(plan.revision_schema or 1) >= 2 then
    if type(plan.production_blocks) ~= "table" or
      type(plan.material_flows) ~= "table" or
      type(plan.input_allocations) ~= "table" then
      return false, "schema-2 plans require production blocks, material flows, and input allocations"
    end
    local actions = {}
    for index, action in ipairs(plan.actions or {}) do
      local action_id = trim(action.id)
      if action_id == "" then
        return false, "plan action " .. tostring(index) .. " is missing an ID"
      end
      if actions[action_id] ~= nil then
        return false, "duplicate plan action ID " .. action_id
      end
      actions[action_id] = action
    end
    for action_id, action in pairs(actions) do
      for _, dependency in ipairs(action.depends_on or {}) do
        if actions[tostring(dependency)] == nil then
          return false, action_id .. " depends on missing action " .. tostring(dependency)
        end
      end
    end
    local visiting = {}
    local visited = {}
    local function visit(action_id)
      if visited[action_id] then
        return true, nil
      end
      if visiting[action_id] then
        return false, "action dependency cycle includes " .. action_id
      end
      visiting[action_id] = true
      for _, dependency in ipairs(actions[action_id].depends_on or {}) do
        local ok_visit, visit_error = visit(tostring(dependency))
        if not ok_visit then
          return false, visit_error
        end
      end
      visiting[action_id] = nil
      visited[action_id] = true
      return true, nil
    end
    for action_id, _ in pairs(actions) do
      local ok_visit, visit_error = visit(action_id)
      if not ok_visit then
        return false, visit_error
      end
    end
    local blocks = {}
    for _, block in ipairs(plan.production_blocks) do
      local block_id = trim(block.id)
      if block_id == "" or blocks[block_id] ~= nil then
        return false, "production block IDs must be non-empty and unique"
      end
      blocks[block_id] = true
    end
    local flows = {}
    for _, flow in ipairs(plan.material_flows) do
      local flow_id = trim(flow.id)
      if flow_id == "" or flows[flow_id] ~= nil then
        return false, "material flow IDs must be non-empty and unique"
      end
      if not blocks[tostring(flow.target_block_id or "")] then
        return false, flow_id .. " references a missing target block"
      end
      if trim(flow.source_block_id) ~= "" and
        not blocks[tostring(flow.source_block_id)] then
        return false, flow_id .. " references a missing source block"
      end
      for _, action_id in ipairs(flow.action_ids or {}) do
        if actions[tostring(action_id)] == nil then
          return false, flow_id .. " references missing action " .. tostring(action_id)
        end
      end
      flows[flow_id] = true
    end
  end
  if tonumber(plan.revision_schema or 1) >= 4 then
    if type(plan.fluid_endpoints) ~= "table" or
      type(plan.fluid_allocations) ~= "table" then
      return false,
        "schema-4 plans require fluid endpoints and fluid allocations"
    end
  end
  return true, nil
end

function announce_plan(plan)
  local player = find_player(plan.target_player)
  local noun = plan.protocol_version == 2 and "preview entities" or "entity ghosts"
  local message = "Companion drafted " .. plan.id .. ": " .. tostring(plan.title or "Untitled plan") ..
    " (" .. #(plan.entity_ghosts or {}) .. " " .. noun .. ", " .. #(plan.tile_ghosts or {}) ..
    " tile previews). Use /fc approve " .. plan.id .. " after reviewing it."
  print_to_player(player, message)
end

function bridge_propose(payload)
  local state = ensure_storage()
  local plan = payload.plan
  local ok, error_message = validate_plan_shape(plan)
  if not ok then
    return {ok = false, error = error_message}
  end

  if state.plans[plan.id] ~= nil and state.plans[plan.id].status ~= "denied" then
    return {ok = false, error = "plan already exists: " .. plan.id}
  end

  plan.status = "pending_approval"
  plan.created_tick = game.tick
  state.plans[plan.id] = plan
  add_event("plan_pending_approval", {plan_id = plan.id, title = plan.title})
  announce_plan(plan)
  return {ok = true, plan = plan_summary(plan)}
end

function can_place_entity_ghost(surface, force, ghost)
  local position = table_to_position(ghost.position)
  local direction = tonumber(ghost.direction) or defines.direction.north
  local ok, result = pcall(function()
    return surface.can_place_entity({
      name = ghost.name,
      position = position,
      direction = direction,
      type = ghost.belt_to_ground_type,
      force = force,
      build_check_type = defines.build_check_type.manual_ghost
    })
  end)
  if not ok then
    return false, result
  end
  if not result then
    return false, "blocked placement for " .. ghost.name .. " at " .. position.x .. "," .. position.y
  end
  return true, nil
end

clear_plan_preview = function(player_index)
  local state = ensure_storage()
  local key = tostring(player_index)
  for _, object in pairs(state.preview_renderings[key] or {}) do
    if object ~= nil and object.valid then
      object.destroy()
    end
  end
  state.preview_renderings[key] = {}
end

render_plan_preview = function(plan)
  local player = find_player(plan.target_player)
  if player == nil then
    return 0
  end
  clear_plan_preview(player.index)
  local state = ensure_storage()
  local key = tostring(player.index)
  local objects = {}
  local surface = get_surface(plan.surface)
  for _, ghost in ipairs(plan.entity_ghosts or {}) do
    local position = table_to_position(ghost.position)
    if position ~= nil then
      local ok, object = pcall(function()
        return rendering.draw_sprite({
          sprite = "entity/" .. tostring(ghost.name),
          target = position,
          surface = surface,
          players = {player},
          tint = {r = 0.25, g = 0.95, b = 0.75, a = 0.55},
          x_scale = 0.8,
          y_scale = 0.8,
          render_layer = "entity-info-icon"
        })
      end)
      if ok and object ~= nil then
        table.insert(objects, object)
      else
        local ok_box, box = pcall(function()
          return rendering.draw_rectangle({
            color = {r = 0.25, g = 0.95, b = 0.75, a = 0.8},
            width = 2,
            filled = false,
            left_top = {x = position.x - 1.25, y = position.y - 1.25},
            right_bottom = {x = position.x + 1.25, y = position.y + 1.25},
            surface = surface,
            players = {player},
            draw_on_ground = true
          })
        end)
        if ok_box and box ~= nil then
          table.insert(objects, box)
        end
      end
    end
  end
  state.preview_renderings[key] = objects
  return #objects
end

mission_api.planned_collision_box = function(ghost)
  local prototype = prototypes.entity[tostring(ghost.name or "")]
  local position = table_to_position(ghost.position)
  if prototype == nil or position == nil then
    return nil
  end
  local raw = prototype.collision_box
  local left_top = raw.left_top or raw[1]
  local right_bottom = raw.right_bottom or raw[2]
  local corners = {
    {x = left_top.x, y = left_top.y},
    {x = left_top.x, y = right_bottom.y},
    {x = right_bottom.x, y = left_top.y},
    {x = right_bottom.x, y = right_bottom.y}
  }
  local orientation = math.floor((tonumber(ghost.direction) or 0) / 4) % 4
  local minimum_x = math.huge
  local minimum_y = math.huge
  local maximum_x = -math.huge
  local maximum_y = -math.huge
  for _, corner in ipairs(corners) do
    local x = corner.x
    local y = corner.y
    if orientation == 1 then
      x, y = -y, x
    elseif orientation == 2 then
      x, y = -x, -y
    elseif orientation == 3 then
      x, y = y, -x
    end
    minimum_x = math.min(minimum_x, position.x + x)
    minimum_y = math.min(minimum_y, position.y + y)
    maximum_x = math.max(maximum_x, position.x + x)
    maximum_y = math.max(maximum_y, position.y + y)
  end
  return {
    left = minimum_x,
    top = minimum_y,
    right = maximum_x,
    bottom = maximum_y
  }
end

mission_api.planned_collision_layers = function(ghost)
  local prototype = prototypes.entity[tostring(ghost.name or "")]
  if prototype == nil then
    return {}, 0
  end
  local ok_mask, mask = pcall(function()
    return prototype.collision_mask
  end)
  if not ok_mask or mask == nil then
    return {}, 0
  end
  local ok_layers, layers = pcall(function()
    return mask.layers
  end)
  local source = ok_layers and layers or mask
  local result = {}
  local count = 0
  local ok_pairs = pcall(function()
    for key, value in pairs(source or {}) do
      local layer = type(key) == "number" and value or key
      local enabled = type(key) == "number" or value == true
      if enabled and layer ~= nil and not result[tostring(layer)] then
        result[tostring(layer)] = true
        count = count + 1
      end
    end
  end)
  if not ok_pairs then
    return {}, 0
  end
  return result, count
end

mission_api.planned_entities_collide = function(left, right)
  local left_box = mission_api.planned_collision_box(left)
  local right_box = mission_api.planned_collision_box(right)
  if left_box == nil or right_box == nil then
    return false
  end
  local boxes_overlap =
    left_box.left < right_box.right and
    right_box.left < left_box.right and
    left_box.top < right_box.bottom and
    right_box.top < left_box.bottom
  if not boxes_overlap then
    return false
  end
  local left_layers, left_count =
    mission_api.planned_collision_layers(left)
  local right_layers, right_count =
    mission_api.planned_collision_layers(right)
  if left_count == 0 or right_count == 0 then
    return false
  end
  for layer, _ in pairs(left_layers) do
    if right_layers[layer] then
      return true
    end
  end
  return false
end

mission_api.planned_collision_record = function(ghost)
  local layers, layer_count =
    mission_api.planned_collision_layers(ghost)
  return {
    ghost = ghost,
    box = mission_api.planned_collision_box(ghost),
    layers = layers,
    layer_count = layer_count
  }
end

mission_api.planned_collision_records_collide = function(left, right)
  if left.box == nil or right.box == nil then
    return false
  end
  local boxes_overlap =
    left.box.left < right.box.right and
    right.box.left < left.box.right and
    left.box.top < right.box.bottom and
    right.box.top < left.box.bottom
  if not boxes_overlap or
    left.layer_count == 0 or right.layer_count == 0 then
    return false
  end
  for layer, _ in pairs(left.layers) do
    if right.layers[layer] then
      return true
    end
  end
  return false
end

mission_api.planned_rail_dependent_placement_valid = function(
  surface,
  force,
  ghost,
  planned_rails
)
  local name = tostring(ghost.name or "")
  if name ~= "locomotive" and name ~= "cargo-wagon" and
    name ~= "fluid-wagon" and name ~= "artillery-wagon" and
    name ~= "train-stop" then
    return false
  end
  local position = table_to_position(ghost.position)
  if position == nil then
    return false
  end
  local supported = false
  if name == "train-stop" then
    local direction = tonumber(ghost.direction) or defines.direction.north
    for _, rail in ipairs(planned_rails or {}) do
      local rail_position = table_to_position(rail.position)
      if rail_position ~= nil then
        if (direction == defines.direction.north or
            direction == defines.direction.south) and
          math.abs(
            rail_position.x -
              (
                direction == defines.direction.north and
                  (position.x - 2) or
                  (position.x + 2)
              )
          ) < 0.2 and
          math.abs(rail_position.y - position.y) <= 6 then
          supported = true
          break
        elseif (direction == defines.direction.east or
            direction == defines.direction.west) and
          math.abs(rail_position.y - (position.y - 2)) < 0.2 and
          math.abs(rail_position.x - position.x) <= 6 then
          supported = true
          break
        end
      end
    end
  else
    for _, rail in ipairs(planned_rails or {}) do
      local rail_position = table_to_position(rail.position)
      if rail_position ~= nil and
        math.abs(rail_position.x - position.x) < 0.2 and
        math.abs(rail_position.y - position.y) <= 1.1 then
        supported = true
        break
      end
    end
  end
  if not supported then
    return false
  end
  local box = mission_api.planned_collision_box(ghost)
  if box == nil then
    return false
  end
  for x = math.floor(box.left), math.ceil(box.right) - 1 do
    for y = math.floor(box.top), math.ceil(box.bottom) - 1 do
      local tile = surface.get_tile(x, y)
      if tile == nil or not tile.valid or
        string.find(string.lower(tile.name), "water", 1, true) ~= nil then
        return false
      end
    end
  end
  for _, entity in ipairs(surface.find_entities_filtered({
    area = {
      {box.left, box.top},
      {box.right, box.bottom}
    }
  })) do
    if entity.valid and entity.force ~= force and
      entity.type ~= "resource" and entity.type ~= "item-entity" and
      entity.type ~= "corpse" and entity.type ~= "character" then
      return false
    end
    if entity.valid and entity.force == force and
      entity.type ~= "straight-rail" and
      entity.type ~= "curved-rail-a" and
      entity.type ~= "curved-rail-b" and
      entity.type ~= "half-diagonal-rail" and
      entity.type ~= "resource" and entity.type ~= "item-entity" and
      entity.type ~= "corpse" and entity.type ~= "character" then
      return false
    end
  end
  return true
end

mission_api.plan_allows_natural_clearance = function(plan)
  local clearances =
    (plan.mission_quote or {}).natural_clearances or {}
  if #clearances == 0 then
    return false
  end
  local state = ensure_storage()
  local mission_id = trim(plan.mission_id)
  local mission = state.missions[mission_id]
  local grant = state.mission_grants[mission_id]
  if mission == nil or grant == nil or grant.status ~= "active" or
    grant.envelope_hash ~= mission_api.envelope_hash(mission) or
    trim(plan.mission_envelope_hash) ~= grant.envelope_hash then
    return false
  end
  return mission_api.value_in_list(
    (mission.envelope or {}).allowed_actions,
    "gathering"
  )
end

mission_api.natural_clearance_matches = function(clearance, entity)
  if entity == nil or not entity.valid or
    entity.force == nil or entity.force.name ~= "neutral" or
    (entity.type ~= "tree" and entity.type ~= "simple-entity") then
    return false
  end
  local expected_unit = tonumber(clearance.unit_number)
  if expected_unit ~= nil and expected_unit > 0 then
    return entity.unit_number == expected_unit
  end
  local expected_position = table_to_position(clearance.position)
  return tostring(clearance.name or "") == entity.name and
    expected_position ~= nil and
    math.abs(expected_position.x - entity.position.x) < 0.01 and
    math.abs(expected_position.y - entity.position.y) < 0.01
end

mission_api.planned_natural_clearance_valid = function(
  surface,
  force,
  plan,
  ghost
)
  if not mission_api.plan_allows_natural_clearance(plan) then
    return false
  end
  local box = mission_api.planned_collision_box(ghost)
  if box == nil then
    return false
  end
  local ghost_layers, ghost_layer_count =
    mission_api.planned_collision_layers(ghost)
  if ghost_layer_count == 0 then
    return false
  end
  for x = math.floor(box.left), math.ceil(box.right) - 1 do
    for y = math.floor(box.top), math.ceil(box.bottom) - 1 do
      local tile = surface.get_tile(x, y)
      if tile == nil or not tile.valid then
        return false
      end
      local ok_mask, mask = pcall(function()
        return tile.prototype.collision_mask
      end)
      local ok_layers, layers = pcall(function()
        return mask and mask.layers
      end)
      local source = ok_layers and layers or mask
      local collides = false
      pcall(function()
        for key, value in pairs(source or {}) do
          local layer = type(key) == "number" and value or key
          local enabled = type(key) == "number" or value == true
          if enabled and ghost_layers[tostring(layer)] then
            collides = true
          end
        end
      end)
      if collides then
        return false
      end
    end
  end

  local matched_clearance = false
  local clearances =
    (plan.mission_quote or {}).natural_clearances or {}
  for _, entity in ipairs(surface.find_entities_filtered({
    area = {
      {box.left, box.top},
      {box.right, box.bottom}
    }
  })) do
    local live_ghost = {
      name = entity.name,
      position = position_to_table(entity.position),
      direction = entity.direction
    }
    if entity.valid and
      mission_api.planned_entities_collide(ghost, live_ghost) then
      local permitted = false
      for _, clearance in ipairs(clearances) do
        if mission_api.natural_clearance_matches(clearance, entity) then
          permitted = true
          matched_clearance = true
          break
        end
      end
      if not permitted then
        return false
      end
    end
  end
  return matched_clearance
end

function validate_plan_placements(
  plan,
  allow_planned_natural_clearance
)
  local surface = get_surface(plan.surface)
  local force = get_force(plan.force)
  local errors = {}
  local bucket_size = 8
  local buckets = {}
  local planned_rails = {}
  for _, ghost in ipairs(plan.entity_ghosts or {}) do
    if tostring(ghost.name or "") == "straight-rail" or
      tostring(ghost.name or "") == "curved-rail-a" or
      tostring(ghost.name or "") == "curved-rail-b" or
      tostring(ghost.name or "") == "half-diagonal-rail" then
      table.insert(planned_rails, ghost)
    end
  end
  for _, ghost in ipairs(plan.entity_ghosts or {}) do
    local ok, error_message = can_place_entity_ghost(surface, force, ghost)
    if not ok and allow_planned_natural_clearance == true and
      mission_api.planned_natural_clearance_valid(
        surface,
        force,
        plan,
        ghost
      ) then
      ok = true
      error_message = nil
    end
    if not ok and mission_api.planned_rail_dependent_placement_valid(
      surface,
      force,
      ghost,
      planned_rails
    ) then
      ok = true
      error_message = nil
    end
    if not ok then
      table.insert(errors, tostring(error_message))
    else
      local record = mission_api.planned_collision_record(ghost)
      local candidates = {}
      local candidate_seen = {}
      if record.box ~= nil and record.layer_count > 0 then
        local minimum_x = math.floor(record.box.left / bucket_size)
        local maximum_x = math.floor(record.box.right / bucket_size)
        local minimum_y = math.floor(record.box.top / bucket_size)
        local maximum_y = math.floor(record.box.bottom / bucket_size)
        for bucket_x = minimum_x, maximum_x do
          for bucket_y = minimum_y, maximum_y do
            local key = tostring(bucket_x) .. ":" .. tostring(bucket_y)
            for _, prior in ipairs(buckets[key] or {}) do
              if not candidate_seen[prior] then
                candidate_seen[prior] = true
                table.insert(candidates, prior)
              end
            end
          end
        end
        for _, prior in ipairs(candidates) do
          if mission_api.planned_collision_records_collide(prior, record) then
            local prior_position = table_to_position(prior.ghost.position)
            local ghost_position = table_to_position(ghost.position)
            table.insert(
              errors,
              "planned collision between " ..
                tostring(prior.ghost.name) .. " at " ..
                tostring(prior_position.x) .. "," ..
                tostring(prior_position.y) .. " and " ..
                tostring(ghost.name) .. " at " ..
                tostring(ghost_position.x) .. "," ..
                tostring(ghost_position.y)
            )
            break
          end
        end
        for bucket_x = minimum_x, maximum_x do
          for bucket_y = minimum_y, maximum_y do
            local key = tostring(bucket_x) .. ":" .. tostring(bucket_y)
            buckets[key] = buckets[key] or {}
            table.insert(buckets[key], record)
          end
        end
      end
    end
    if #errors >= 25 then
      break
    end
  end
  return errors
end

function bridge_validate_plan(payload)
  local plan = payload.plan
  local ok, error_message = validate_plan_shape(plan)
  if not ok then
    return {ok = false, error = error_message}
  end
  local errors = validate_plan_placements(plan, true)
  if #errors > 0 then
    return {ok = true, status = "blocked", errors = errors}
  end
  return {ok = true, status = "valid", placement_count = #(plan.entity_ghosts or {})}
end

function bridge_stage_plan(payload)
  local state = ensure_storage()
  local plan = payload.plan
  local task = payload.execution or payload.task
  local ok, error_message = validate_plan_shape(plan)
  if not ok then
    return {ok = false, error = error_message}
  end
  if plan.revision_hash == nil or trim(plan.revision_hash) == "" then
    return {ok = false, error = "plan.revision_hash is required for protocol v2"}
  end
  if type(task) ~= "table" or trim(task.id) == "" then
    return {
      ok = false,
      error = "execution is required for a staged protocol v2 plan"
    }
  end
  if task.revision_hash ~= plan.revision_hash then
    return {ok = false, error = "task revision hash does not match plan revision"}
  end
  local mission_context = nil
  if trim(plan.mission_id) ~= "" then
    local mission_ok, mission_error, context =
      mission_api.validate_subplan(plan, task)
    if not mission_ok then
      return {ok = false, error = mission_error}
    end
    mission_context = context
  end

  local existing = state.plans[plan.id]
  if existing ~= nil and existing.revision_hash == plan.revision_hash then
    local existing_task = state.executions[existing.execution_id] or
      state.tasks[existing.task_id]
    return {
      ok = true,
      plan = plan_summary(existing),
      execution = existing_task and task_summary(existing_task) or nil,
      task = existing_task and task_summary(existing_task) or nil
    }
  end
  if existing ~= nil and existing.status == "approved" then
    local existing_task = state.tasks[existing.task_id]
    if existing_task ~= nil and tonumber(existing_task.current_step or 0) > 2 then
      return {
        ok = false,
        error = "the approved plan has started world mutations; cancel it and create a new goal instead"
      }
    end
    if existing_task ~= nil then
      release_unstarted_input_allocations(existing_task)
      existing_task.status = "cancelled"
      existing_task.progress_note = "Superseded by plan revision " .. tostring(plan.revision or "?") .. "."
      if release_task_reservation ~= nil then
        release_task_reservation(existing_task, "superseded")
      end
      if release_task_workers ~= nil then
        release_task_workers(existing_task)
      end
    end
    existing.status = "superseded"
    existing.approved_revision_hash = nil
  end

  plan.protocol_version = 2
  plan.status = mission_context and "approved" or "pending_approval"
  plan.created_tick = game.tick
  plan.approved_revision_hash = mission_context and plan.revision_hash or nil
  plan.task_id = task.id
  plan.execution_id = task.id
  task.status = mission_context and "active" or "awaiting_approval"
  task.plan_id = plan.id
  task.revision_hash = plan.revision_hash
  task.owner_player = task.owner_player or task.target_player
  task.progress_note = mission_context and
    "Auto-granted inside the approved mission envelope." or
    "Waiting for plan approval."
  task.work_packages = task.work_packages or {}
  task.verification = task.verification or {}
  task.verification_state = task.verification_state or {}
  for _, package in ipairs(task.work_packages) do
    package.status = package.status or "pending"
    package.assigned_worker = package.assigned_worker or ""
    package.worker_history = package.worker_history or {}
    package.current_batch = tonumber(package.current_batch) or 0
    package.current_action = tonumber(package.current_action) or 0
    package.batch_supplied = package.batch_supplied or false
  end
  state.plans[plan.id] = plan
  state.executions[task.id] = task
  state.tasks[task.id] = task
  if mission_context ~= nil then
    mission_api.commit_subplan(mission_context, plan, task)
  end

  local rendered = render_plan_preview(plan)
  if mission_context ~= nil then
    add_event("mission_plan_auto_granted", {
      mission_id = plan.mission_id,
      stage_id = plan.mission_stage_id,
      envelope_hash = plan.mission_envelope_hash,
      plan_id = plan.id,
      task_id = task.id,
      revision_hash = plan.revision_hash,
      player_index = plan.target_player
    })
  else
    add_event("plan_pending_approval", {
      plan_id = plan.id,
      task_id = task.id,
      revision_hash = plan.revision_hash,
      protocol_version = 2,
      player_index = plan.target_player,
      title = plan.title
    })
    announce_plan(plan)
  end
  return {
    ok = true,
    status = mission_context and "approved" or "pending_approval",
    rendered = rendered,
    plan = plan_summary(plan),
    execution = task_summary(task),
    task = task_summary(task)
  }
end

function bridge_preview_plan(payload)
  local plan = ensure_storage().plans[tostring(payload.plan_id or "")]
  if plan == nil then
    return {ok = false, error = "plan not found"}
  end
  local player_index = tonumber(payload.player_index) or plan.target_player
  if player_index ~= plan.target_player then
    local player = find_player(player_index)
    if player == nil or not player.admin then
      return {ok = false, error = "only the plan owner or an administrator can preview this plan"}
    end
  end
  return {ok = true, rendered = render_plan_preview(plan)}
end

function create_entity_ghost(surface, force, ghost, plan_id)
  local position = table_to_position(ghost.position)
  local direction = tonumber(ghost.direction) or defines.direction.north
  return surface.create_entity({
    name = "entity-ghost",
    inner_name = ghost.name,
    position = position,
    direction = direction,
    type = ghost.belt_to_ground_type,
    force = force,
    tags = {
      fc_plan_id = plan_id,
      fc_role = ghost.role or ""
    },
    raise_built = true
  })
end

function create_tile_ghost(surface, force, ghost)
  local position = table_to_position(ghost.position)
  return surface.create_entity({
    name = "tile-ghost",
    inner_name = ghost.name,
    position = position,
    force = force
  })
end

function create_tag(force, surface, tag)
  local position = table_to_position(tag.position)
  if position == nil then
    return nil
  end
  local spec = {
    position = position,
    text = tostring(tag.text or "Companion marker"),
    icon = tag.icon or {type = "virtual", name = "signal-info"}
  }
  local ok, result = pcall(function()
    return force.add_chart_tag(surface, spec)
  end)
  if ok then
    return result
  end
  return nil
end

function bridge_apply(payload)
  local state = ensure_storage()
  local plan_id = payload.plan_id
  local plan = state.plans[plan_id]
  if plan == nil then
    return {ok = false, error = "plan not found: " .. tostring(plan_id)}
  end
  if plan.status ~= "approved" then
    return {ok = false, error = "plan must be approved before apply; current status is " .. tostring(plan.status)}
  end

  local surface = get_surface(plan.surface)
  local force = get_force(plan.force)
  local validation_errors = {}
  for _, ghost in ipairs(plan.entity_ghosts or {}) do
    local ok, error_message = can_place_entity_ghost(surface, force, ghost)
    if not ok then
      table.insert(validation_errors, error_message)
    end
  end

  if #validation_errors > 0 then
    plan.status = "blocked"
    plan.blocked_tick = game.tick
    plan.errors = validation_errors
    add_event("plan_blocked", {plan_id = plan_id, errors = validation_errors})
    return {ok = false, status = "blocked", errors = validation_errors}
  end

  local created_entities = 0
  local created_tiles = 0
  local created_tags = 0
  local apply_errors = {}

  for _, ghost in ipairs(plan.entity_ghosts or {}) do
    local ok, result = pcall(create_entity_ghost, surface, force, ghost, plan_id)
    if ok and result ~= nil then
      created_entities = created_entities + 1
    else
      table.insert(apply_errors, tostring(result))
    end
  end

  for _, ghost in ipairs(plan.tile_ghosts or {}) do
    local ok, result = pcall(create_tile_ghost, surface, force, ghost)
    if ok and result ~= nil then
      created_tiles = created_tiles + 1
    else
      table.insert(apply_errors, tostring(result))
    end
  end

  for _, tag in ipairs(plan.tags or {}) do
    local created = create_tag(force, surface, tag)
    if created ~= nil then
      created_tags = created_tags + 1
    end
  end

  if #apply_errors > 0 then
    plan.status = "blocked"
    plan.errors = apply_errors
    add_event("plan_blocked", {plan_id = plan_id, errors = apply_errors})
    return {ok = false, status = "blocked", errors = apply_errors}
  end

  plan.status = "applied"
  plan.applied_tick = game.tick
  plan.applied_counts = {
    entity_ghosts = created_entities,
    tile_ghosts = created_tiles,
    tags = created_tags
  }
  add_event("plan_applied", {plan_id = plan_id, counts = plan.applied_counts})
  print_to_player(find_player(plan.target_player), "Companion applied ghosts for " .. plan_id .. ".")

  return {
    ok = true,
    status = "applied",
    counts = plan.applied_counts
  }
end

function bridge_poll(payload)
  local state = ensure_storage()
  state.last_service_tick = game.tick
  local limit = tonumber(payload.limit) or MAX_EVENTS_PER_POLL
  if limit < 1 then
    limit = 1
  end
  if limit > MAX_EVENTS_PER_POLL then
    limit = MAX_EVENTS_PER_POLL
  end

  local events = {}
  if tonumber(payload.version) == 2 then
    local after = tonumber(payload.after) or 0
    for _, event in ipairs(state.events) do
      if event.id > after then
        table.insert(events, event)
        if #events >= limit then
          break
        end
      end
    end
  else
    for _ = 1, math.min(limit, #state.events) do
      table.insert(events, table.remove(state.events, 1))
    end
  end
  return {
    ok = true,
    paused = state.paused,
    events = events,
    queued = #state.events
  }
end

function bridge_ack(payload)
  local state = ensure_storage()
  local ids = {}
  for _, event_id in ipairs(payload.event_ids or {}) do
    ids[tonumber(event_id)] = true
  end
  local through_id = tonumber(payload.through_id)
  local remaining = {}
  local acked = 0
  for _, event in ipairs(state.events) do
    if ids[event.id] or (through_id ~= nil and event.id <= through_id) then
      acked = acked + 1
    else
      table.insert(remaining, event)
    end
  end
  state.events = remaining
  return {ok = true, acked = acked, queued = #state.events}
end

function bridge_plans(payload)
  local state = ensure_storage()
  local plans = {}
  local keys = sorted_keys(state.plans)
  local first, last, next_cursor = page_bounds(payload or {}, #keys)
  for index = first, last do
    table.insert(plans, plan_summary(state.plans[keys[index]]))
  end
  return {ok = true, plans = plans, next_cursor = next_cursor}
end

function bridge_tasks(payload)
  local state = ensure_storage()
  local tasks = {}
  local status = payload.status
  local filtered = {}
  for id, task in pairs(state.tasks) do
    if status == nil or status == "" or task.status == status then
      filtered[id] = task
    end
  end
  local keys = sorted_keys(filtered)
  local first, last, next_cursor = page_bounds(payload, #keys)
  for index = first, last do
    local task = filtered[keys[index]]
    table.insert(
      tasks,
      payload.runtime_summary == true and
        mission_api.runtime_task_summary(task) or task
    )
  end
  return {ok = true, tasks = tasks, next_cursor = next_cursor}
end

function bridge_upsert_task(payload)
  local task = payload.task
  if type(task) ~= "table" or trim(task.id) == "" then
    return {ok = false, error = "task.id is required"}
  end
  local state = ensure_storage()
  local existing = state.tasks[task.id]
  if existing ~= nil and existing.revision_hash ~= nil and existing.revision_hash ~= "" then
    if task.revision_hash ~= existing.revision_hash then
      return {ok = false, error = "task revision hash cannot be changed through upsert_task"}
    end
    if tonumber(task.current_step or 0) < tonumber(existing.current_step or 0) then
      return {ok = true, task = task_summary(existing), stale = true}
    end
  end
  task.owner_player = task.owner_player or task.target_player
  state.tasks[task.id] = task
  if task.status == "awaiting_approval" then
    local player = find_player(task.target_player)
    print_to_player(player, "Companion drafted task " .. task.id .. ": " .. tostring(task.title) ..
      ". Use /fc approve " .. task.id .. " to let me start.")
  end
  return {ok = true, task = task_summary(task)}
end

function bridge_say(payload)
  local message = tostring(payload.message or "")
  local player = find_player(payload.player_index)
  if message ~= "" then
    print_to_player(player, "[Companion] " .. message)
    if player ~= nil then
      add_conversation_turn(player.index, "assistant", message)
    end
  end
  return {ok = true}
end

function bridge_publish_alert(payload)
  local fingerprint = trim(payload.fingerprint)
  if fingerprint == "" then
    return {ok = false, error = "alert fingerprint is required"}
  end
  local state = ensure_storage()
  local alert = {
    fingerprint = fingerprint,
    message = tostring(payload.message or ""),
    severity = tostring(payload.severity or "info"),
    player_index = tonumber(payload.player_index) or 0,
    data = payload.data or {},
    tick = game.tick,
    resolved = false
  }
  state.alerts[fingerprint] = alert
  local player = find_player(alert.player_index)
  print_to_player(player, "[Companion " .. string.upper(alert.severity) .. "] " .. alert.message)
  if player ~= nil then
    add_conversation_turn(player.index, "assistant", alert.message)
  end
  return {ok = true, alert = alert}
end

