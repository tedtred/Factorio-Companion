local _ENV = require("fc.runtime_environment")

mission_api.bootstrap_action_progress = function(
  bootstrap,
  action_id,
  action_type,
  expected_amount
)
  if bootstrap == nil then
    return nil
  end
  bootstrap.action_progress = bootstrap.action_progress or {}
  for _, progress in ipairs(bootstrap.action_progress) do
    if tostring(progress.action_id or "") == tostring(action_id) then
      return progress
    end
  end
  local progress = {
    action_id = tostring(action_id),
    action_type = tostring(action_type),
    status = "pending",
    expected_amount = math.max(
      0,
      math.floor(tonumber(expected_amount) or 0)
    ),
    completed_amount = 0,
    started_tick = 0,
    updated_tick = game.tick,
    details = {}
  }
  table.insert(bootstrap.action_progress, progress)
  return progress
end

mission_api.update_bootstrap_inventory = function(bootstrap, worker)
  if bootstrap == nil or worker == nil or not worker.valid then
    return
  end
  bootstrap.inventory_ledger =
    bootstrap.inventory_ledger or {
      initial = {},
      current = {},
      produced = {},
      consumed = {},
      reserved = {}
    }
  bootstrap.inventory_ledger.current =
    inventory_to_table(worker.get_main_inventory())
  bootstrap.updated_tick = game.tick
end

mission_api.account_bootstrap_items = function(
  bootstrap,
  progress,
  produced,
  consumed
)
  if bootstrap == nil or progress == nil or
    progress.details.accounted == true then
    return
  end
  local ledger = bootstrap.inventory_ledger or {}
  ledger.produced = ledger.produced or {}
  ledger.consumed = ledger.consumed or {}
  for name, count in pairs(produced or {}) do
    ledger.produced[name] =
      (tonumber(ledger.produced[name]) or 0) +
      (tonumber(count) or 0)
  end
  for name, count in pairs(consumed or {}) do
    ledger.consumed[name] =
      (tonumber(ledger.consumed[name]) or 0) +
      (tonumber(count) or 0)
  end
  bootstrap.inventory_ledger = ledger
  progress.details.accounted = true
end

mission_api.worker_survey_sector = function(
  worker,
  force,
  action,
  task,
  record,
  action_id
)
  local center = table_to_position(action.position)
  local radius = math.floor(tonumber(action.radius) or 96)
  local sector_id = trim(action.sector_id)
  if center == nil or radius ~= 96 or sector_id == "" then
    return false, "survey_sector requires an immutable 96-tile sector"
  end
  if distance(worker.position, center) > 8 then
    return false, "bootstrap worker has not reached the survey center", true
  end
  local bootstrap = mission_api.bootstrap_for_task(task, action)
  if bootstrap == nil then
    return false, "survey_sector is not bound to a bootstrap mission"
  end
  local progress = mission_api.bootstrap_action_progress(
    bootstrap,
    action_id,
    "survey_sector",
    1
  )
  if progress.status == "complete" then
    return true, "survey sector was already recorded"
  end
  progress.status = "working"
  progress.started_tick =
    progress.started_tick ~= 0 and progress.started_tick or game.tick
  progress.updated_tick = game.tick
  local response = mission_api.bridge_world_survey({
    force = force.name,
    surface = worker.surface.name,
    center = center,
    radius = radius,
    sector_id = sector_id,
    observer_worker_id = record.id,
    resource_sample_limit = 2048
  })
  if not response.ok then
    progress.status = "blocked"
    progress.details.error = tostring(response.error or "survey failed")
    return false, progress.details.error
  end
  progress.status = "complete"
  progress.completed_amount = 1
  progress.updated_tick = game.tick
  progress.details.sector_id = sector_id
  progress.details.patch_ids =
    response.survey_sector.patch_ids or {}
  bootstrap.phase_checkpoints =
    bootstrap.phase_checkpoints or {}
  bootstrap.phase_checkpoints[
    "survey:" .. sector_id
  ] = game.tick
  bootstrap.checkpoint = {
    phase = "survey",
    tick = game.tick,
    completed_action_id = action_id,
    sector_id = sector_id
  }
  bootstrap.updated_tick = game.tick
  return true, "physically surveyed sector " .. sector_id
end

mission_api.bootstrap_resource_target_is_clear = function(
  surface,
  force,
  candidate
)
  if candidate == nil or not candidate.valid then
    return false
  end
  local position = candidate.position
  local blockers = surface.find_entities_filtered({
    area = {
      {position.x - 2.5, position.y - 2.5},
      {position.x + 2.5, position.y + 2.5}
    },
    force = force
  })
  for _, blocker in ipairs(blockers) do
    if blocker.valid and blocker.type ~= "character" then
      return false
    end
  end
  return true
end

mission_api.next_bootstrap_resource_target = function(
  surface,
  force,
  action,
  target_name,
  prior_position
)
  local bounds = action.resource_patch_bounds or {}
  local left = tonumber(bounds.left or bounds.left_top_x)
  local top = tonumber(bounds.top or bounds.left_top_y)
  local right = tonumber(bounds.right or bounds.right_bottom_x)
  local bottom = tonumber(bounds.bottom or bounds.right_bottom_y)
  local original_position = table_to_position(action.position)
  if original_position == nil then
    return nil
  end
  if left == nil or top == nil or right == nil or bottom == nil or
    left > right or top > bottom then
    left = original_position.x - 48
    top = original_position.y - 48
    right = original_position.x + 48
    bottom = original_position.y + 48
  end
  local reference = prior_position or original_position
  local candidates = surface.find_entities_filtered({
    name = target_name,
    type = "resource",
    area = {{left, top}, {right, bottom}}
  })
  table.sort(candidates, function(left_entity, right_entity)
    local left_distance =
      distance(left_entity.position, reference)
    local right_distance =
      distance(right_entity.position, reference)
    if math.abs(left_distance - right_distance) > 0.001 then
      return left_distance < right_distance
    end
    if left_entity.position.y ~= right_entity.position.y then
      return left_entity.position.y < right_entity.position.y
    end
    return left_entity.position.x < right_entity.position.x
  end)
  for _, candidate in ipairs(candidates) do
    if candidate.valid and
      tonumber(
        mission_api.safe_property(candidate, "amount", 0)
      ) > 0 and
      mission_api.bootstrap_resource_target_is_clear(
        surface,
        force,
        candidate
      ) then
      return candidate
    end
  end
  return nil
end

mission_api.bootstrap_character_mining_ticks = function(
  worker,
  target
)
  local mineable = target.prototype.mineable_properties or {}
  local mining_time = math.max(
    0.01,
    tonumber(mineable.mining_time) or 1
  )
  local base_speed = math.max(
    0.01,
    tonumber(worker.prototype.mining_speed) or 0.5
  )
  local character_modifier = math.max(
    -0.99,
    tonumber(worker.character_mining_speed_modifier) or 0
  )
  local force_modifier = math.max(
    -0.99,
    tonumber(worker.force.manual_mining_speed_modifier) or 0
  )
  local effective_speed = math.max(
    0.01,
    base_speed * (1 + character_modifier) * (1 + force_modifier)
  )
  return math.max(
    1,
    math.ceil(60 * mining_time / effective_speed)
  )
end

mission_api.worker_mine_entity = function(
  worker,
  surface,
  force,
  action,
  task,
  action_id
)
  local target_name = trim(action.entity or action.resource)
  local target_position = table_to_position(action.position)
  local item = trim(action.item)
  local remove_only =
    action.remove_only == true and action.neutral_wreck == true
  local amount = math.max(
    1,
    math.floor(tonumber(action.amount) or 1)
  )
  if remove_only then
    amount = 1
  end
  if target_name == "" or target_position == nil or (
    item == "" and not remove_only
  ) then
    return false, "mine_entity has an invalid immutable contract"
  end
  if not remove_only and prototypes.item[item] == nil then
    return false, "mine_entity output item is unavailable"
  end
  local bootstrap = mission_api.bootstrap_for_task(task, action)
  if bootstrap == nil then
    return false, "mine_entity is not bound to a bootstrap mission"
  end
  local progress = mission_api.bootstrap_action_progress(
    bootstrap,
    action_id,
    "mine_entity",
    amount
  )
  local inventory = worker.get_main_inventory()
  if inventory == nil or not inventory.valid then
    return false, "bootstrap worker has no mining inventory"
  end
  if progress.status == "complete" then
    return true, "mining action was already complete"
  end
  local progress_position = table_to_position(
    progress.details.target_position
  )
  local approved_target_position =
    progress_position or target_position
  local approved_target_name = trim(
    progress.details.target_name or target_name
  )
  if approved_target_name == "" then
    approved_target_name = target_name
  end
  local target = mission_api.approved_entity_by_unit_number(
    surface,
    tonumber(
      progress.details.target_unit_number or action.unit_number
    ),
    approved_target_name,
    approved_target_position
  )
  if (target == nil or not target.valid) and
    trim(action.resource) ~= "" then
    target = mission_api.next_bootstrap_resource_target(
      surface,
      force,
      action,
      target_name,
      approved_target_position
    )
  elseif target ~= nil and target.valid and
    target.type == "resource" and
    not mission_api.bootstrap_resource_target_is_clear(
      surface,
      force,
      target
    ) then
    target = mission_api.next_bootstrap_resource_target(
      surface,
      force,
      action,
      target_name,
      approved_target_position
    )
  end
  if progress.started_tick ~= 0 and remove_only and (
    target == nil or not target.valid
  ) then
    progress.completed_amount = 1
    progress.updated_tick = game.tick
    progress.status = "complete"
    mission_api.account_bootstrap_items(
      bootstrap,
      progress,
      {},
      {}
    )
    mission_api.update_bootstrap_inventory(bootstrap, worker)
    bootstrap.checkpoint = {
      phase = tostring(bootstrap.stage or "starter"),
      tick = game.tick,
      completed_action_id = action_id
    }
    return true, "physically cleared approved neutral crash-site wreck"
  end
  if progress.started_tick == 0 then
    if target == nil or not target.valid then
      return false, "approved natural mining target is missing"
    end
    local approved_wreck =
      remove_only and bootstrap.clear_wrecks == true and
      target.force ~= nil and target.force.name == "neutral" and
      target.type == "simple-entity-with-owner" and
      string.find(
        target.name,
        "crash-site-spaceship-wreck-small-",
        1,
        true
      ) == 1
    if target.type ~= "resource" and target.type ~= "tree" and
      target.type ~= "simple-entity" and not approved_wreck then
      return false, "mine_entity may target only resources, trees, or rocks"
    end
    if remove_only and not approved_wreck then
      return false, "neutral wreck clearing is not approved for this target"
    end
    if target.force ~= nil and target.force.name ~= "neutral" and
      target.force.name == force.name then
      return false, "mine_entity cannot remove force-owned entities"
    end
    progress.started_tick = game.tick
    progress.status = "working"
    progress.details.starting_item_count = remove_only and 0 or
      inventory.get_item_count(item)
    progress.details.target_unit_number =
      tonumber(target.unit_number) or 0
    progress.details.target_name = target.name
    progress.details.target_type = target.type
    progress.details.target_position =
      position_to_table(target.position)
    progress.details.resource_patch_id =
      trim(action.resource_patch_id)
    progress.details.next_character_mine_tick =
      game.tick +
      mission_api.bootstrap_character_mining_ticks(worker, target) +
      15
    progress.details.last_completed_amount = 0
  elseif target ~= nil and target.valid and (
    progress_position == nil or
    distance(target.position, progress_position) > 0.1
  ) then
    pcall(function()
      worker.mining_state = {mining = false}
    end)
    progress.details.target_unit_number =
      tonumber(target.unit_number) or 0
    progress.details.target_position =
      position_to_table(target.position)
  end
  local starting_count = tonumber(
    progress.details.starting_item_count
  ) or 0
  local completed = 0
  if not remove_only then
    completed = math.max(
      0,
      inventory.get_item_count(item) - starting_count
    )
  end
  progress.completed_amount = math.min(amount, completed)
  progress.updated_tick = game.tick
  if not remove_only and completed >= amount then
    pcall(function()
      worker.mining_state = {mining = false}
    end)
    progress.status = "complete"
    local recorded_amount = amount
    if progress.details.target_type == "tree" or
      progress.details.target_type == "simple-entity" then
      recorded_amount = completed
      progress.completed_amount = completed
    end
    mission_api.account_bootstrap_items(
      bootstrap,
      progress,
      {[item] = recorded_amount},
      {}
    )
    mission_api.update_bootstrap_inventory(bootstrap, worker)
    bootstrap.checkpoint = {
      phase = tostring(bootstrap.stage or "starter"),
      tick = game.tick,
      completed_action_id = action_id
    }
    return true, "physically mined " .. tostring(amount) .. " " .. item
  end
  if target == nil or not target.valid then
    if progress.details.target_type == "resource" then
      local prior_position =
        progress_position or target_position
      target = mission_api.next_bootstrap_resource_target(
        surface,
        force,
        action,
        target_name,
        prior_position
      )
      if target ~= nil and target.valid then
        pcall(function()
          worker.mining_state = {mining = false}
        end)
        progress.details.target_unit_number =
          tonumber(target.unit_number) or 0
        progress.details.target_position =
          position_to_table(target.position)
        progress.details.target_name = target.name
        progress.details.target_type = target.type
        progress.details.patch_transitions =
          (tonumber(progress.details.patch_transitions) or 0) + 1
      end
    elseif (
      progress.details.target_type == "tree" or
      progress.details.target_type == "simple-entity"
    ) and type(action.natural_targets) == "table" then
      for _, approved in ipairs(action.natural_targets) do
        local candidate = mission_api.approved_entity_by_unit_number(
          surface,
          tonumber(approved.unit_number),
          trim(approved.entity or approved.name),
          approved.position
        )
        if candidate ~= nil and candidate.valid and (
          candidate.type == "tree" or
          candidate.type == "simple-entity"
        ) then
          target = candidate
          break
        end
      end
      if target ~= nil and target.valid then
        pcall(function()
          worker.mining_state = {mining = false}
        end)
        progress.details.target_unit_number =
          tonumber(target.unit_number) or 0
        progress.details.target_position =
          position_to_table(target.position)
        progress.details.target_name = target.name
        progress.details.target_type = target.type
        progress.details.natural_transitions =
          (tonumber(progress.details.natural_transitions) or 0) + 1
      end
    end
    if target == nil or not target.valid then
      progress.status = "blocked"
      return false,
        "surveyed natural resource patch was exhausted before its contract"
    end
  end
  local reachable = false
  local ok_reach, value = pcall(function()
    return worker.can_reach_entity(target)
  end)
  if ok_reach then
    reachable = value
  else
    reachable = distance(worker.position, target.position) <= 3
  end
  if not reachable then
    return false, "bootstrap worker is moving into mining reach", true
  end
  local last_completed = tonumber(
    progress.details.last_completed_amount
  ) or 0
  local mining_ticks =
    mission_api.bootstrap_character_mining_ticks(worker, target)
  if completed > last_completed then
    progress.details.last_completed_amount = completed
    progress.details.next_character_mine_tick =
      game.tick + mining_ticks + 15
    progress.details.paced_mine_failures = 0
  elseif game.tick >= (
    tonumber(progress.details.next_character_mine_tick) or
    (game.tick + mining_ticks + 15)
  ) then
    local before = remove_only and 0 or
      inventory.get_item_count(item)
    local ok_character_mine, mine_result = pcall(function()
      return worker.mine_entity(target)
    end)
    local after = remove_only and 0 or
      inventory.get_item_count(item)
    local target_removed = target == nil or not target.valid
    local advanced = target_removed or after > before
    progress.details.mining_mode = "paced-character-fallback"
    progress.details.next_character_mine_tick =
      game.tick + mining_ticks + 15
    if ok_character_mine and advanced then
      progress.details.paced_mine_failures = 0
      progress.updated_tick = game.tick
      return false,
        "physically mining " .. (
          remove_only and "approved neutral wreck" or item
        ) .. " with paced character fallback", true
    end
    progress.details.paced_mine_failures =
      (tonumber(progress.details.paced_mine_failures) or 0) + 1
    if progress.details.paced_mine_failures >= 2 then
      progress.status = "blocked"
      progress.details.error = tostring(mine_result)
      return false,
        "physical character mining made no progress after two paced attempts"
    end
  end
  local ok_mining, mining_error = pcall(function()
    worker.walking_state = {
      walking = false,
      direction = defines.direction.north
    }
    worker.update_selected_entity(target.position)
    if worker.selected ~= target then
      worker.selected = target
    end
    worker.mining_state = {
      mining = true,
      position = target.position
    }
  end)
  if not ok_mining then
    progress.status = "blocked"
    progress.details.error = tostring(mining_error)
    return false, "could not start physical character mining"
  end
  progress.status = "working"
  progress.details.mining_progress =
    mission_api.safe_property(worker, "character_mining_progress", 0)
  return false, "physically mining " .. item .. " (" ..
    tostring(completed) .. "/" .. tostring(amount) .. ", progress " ..
    tostring(progress.details.mining_progress or 0) .. ")", true
end

mission_api.credit_physical_craft_trigger = function(
  bootstrap,
  force,
  item,
  amount,
  action_id
)
  bootstrap.craft_trigger_progress =
    bootstrap.craft_trigger_progress or {}
  bootstrap.craft_trigger_progress[item] =
    (tonumber(bootstrap.craft_trigger_progress[item]) or 0) + amount
  local completed = {}
  for name, technology in pairs(force.technologies or {}) do
    if technology.valid and technology.enabled and
      not technology.researched then
      local serialized = mission_api.serialize_technology(technology)
      local trigger = serialized.research_trigger or {}
      local trigger_item = tostring(
        trigger.item or trigger.craft_item or ""
      )
      local required = math.max(
        1,
        math.floor(tonumber(trigger.count) or 1)
      )
      local prerequisites_complete = true
      for _, prerequisite in ipairs(serialized.prerequisites or {}) do
        local prior = force.technologies[tostring(prerequisite)]
        if prior == nil or not prior.researched then
          prerequisites_complete = false
          break
        end
      end
      if tostring(trigger.type or "") == "craft-item" and
        trigger_item == item and prerequisites_complete and
        bootstrap.craft_trigger_progress[item] >= required then
        technology.researched = true
        table.insert(completed, name)
        add_event("bootstrap_craft_trigger_completed", {
          bootstrap_id = bootstrap.id,
          mission_id = bootstrap.mission_id,
          technology = name,
          item = item,
          crafted = bootstrap.craft_trigger_progress[item],
          required = required,
          action_id = action_id
        })
      end
    end
  end
  table.sort(completed)
  return completed
end

mission_api.worker_hand_craft = function(
  worker,
  force,
  action,
  task,
  action_id
)
  local recipe_name = trim(action.recipe)
  local item = trim(action.item)
  local craft_count = math.max(
    1,
    math.floor(tonumber(action.count) or 1)
  )
  local expected_amount = math.max(
    1,
    math.floor(
      tonumber(action.amount) or craft_count
    )
  )
  local recipe = force.recipes[recipe_name]
  if recipe_name == "" or item == "" or recipe == nil or
    recipe.enabled ~= true then
    return false, "hand_craft recipe is unavailable or locked"
  end
  local bootstrap = mission_api.bootstrap_for_task(task, action)
  if bootstrap == nil then
    return false, "hand_craft is not bound to a bootstrap mission"
  end
  local progress = mission_api.bootstrap_action_progress(
    bootstrap,
    action_id,
    "hand_craft",
    expected_amount
  )
  local inventory = worker.get_main_inventory()
  if inventory == nil or not inventory.valid then
    return false, "bootstrap worker has no crafting inventory"
  end
  if progress.status == "complete" then
    return true, "hand-crafting action was already complete"
  end
  if progress.started_tick == 0 then
    local craftable = worker.get_craftable_count(recipe_name)
    if craftable < craft_count then
      return false, "hand_craft is missing legal recipe ingredients"
    end
    progress.started_tick = game.tick
    progress.status = "working"
    progress.details.starting_item_count =
      inventory.get_item_count(item)
    progress.details.recipe = recipe_name
    progress.details.craft_count = craft_count
    local queued = worker.begin_crafting({
      count = craft_count,
      recipe = recipe_name,
      silent = false
    })
    if queued ~= craft_count then
      pcall(function()
        if queued > 0 then
          worker.cancel_crafting({index = 1, count = queued})
        end
      end)
      progress.status = "blocked"
      return false, "hand_craft queue insertion was partial and rolled back"
    end
  end
  local starting_count = tonumber(
    progress.details.starting_item_count
  ) or 0
  local completed = math.max(
    0,
    inventory.get_item_count(item) - starting_count
  )
  progress.completed_amount = math.min(expected_amount, completed)
  progress.updated_tick = game.tick
  if completed >= expected_amount then
    progress.status = "complete"
    local consumed = {}
    for _, ingredient in pairs(recipe.ingredients or {}) do
      if tostring(ingredient.type or "item") == "item" then
        consumed[tostring(ingredient.name)] =
          (consumed[tostring(ingredient.name)] or 0) +
          (tonumber(ingredient.amount) or 0) * craft_count
      end
    end
    mission_api.account_bootstrap_items(
      bootstrap,
      progress,
      {[item] = expected_amount},
      consumed
    )
    local triggered = mission_api.credit_physical_craft_trigger(
      bootstrap,
      force,
      item,
      expected_amount,
      action_id
    )
    progress.details.completed_craft_triggers = triggered
    mission_api.update_bootstrap_inventory(bootstrap, worker)
    bootstrap.checkpoint = {
      phase = tostring(bootstrap.stage or "starter"),
      tick = game.tick,
      completed_action_id = action_id
    }
    return true, "hand-crafted " .. tostring(expected_amount) .. " " .. item
  end
  if worker.crafting_queue_size <= 0 then
    progress.status = "blocked"
    return false, "hand-crafting queue ended before its output contract"
  end
  progress.status = "working"
  return false, "hand-crafting " .. item .. " (" ..
    tostring(completed) .. "/" .. tostring(expected_amount) .. ")", true
end

mission_api.inventory_for_transfer = function(
  worker,
  surface,
  action,
  prefix
)
  local kind = trim(action[prefix .. "_kind"])
  if kind == "" and prefix == "source" then
    kind = "worker"
  end
  if kind == "worker" then
    local worker_id = trim(action[prefix .. "_worker_id"])
    local selected = worker
    if worker_id ~= "" then
      local _, entity = worker_record_by_id(worker_id)
      selected = entity
    end
    if selected == nil or not selected.valid then
      return nil, nil, "transfer worker is missing"
    end
    return selected.get_main_inventory(), selected, nil
  end
  if kind == "player" then
    local player = find_player(
      tonumber(action[prefix .. "_player_index"])
    )
    if player == nil or not player.valid then
      return nil, nil, "transfer player is unavailable"
    end
    return player.get_main_inventory(), player, nil
  end
  if kind == "entity" or kind == "chest" then
    local entity = mission_api.approved_entity_by_unit_number(
      surface,
      tonumber(action[prefix .. "_unit_number"]),
      trim(action[prefix .. "_entity"]),
      action[prefix .. "_position"]
    )
    if entity == nil or not entity.valid then
      return nil, nil, "approved transfer entity is missing"
    end
    local inventory_role = trim(action[prefix .. "_inventory"])
    if inventory_role == "" then
      inventory_role = "chest"
    end
    local inventory = nil
    if inventory_role == "fuel" then
      inventory = entity.get_fuel_inventory()
    elseif inventory_role == "furnace-source" then
      inventory = entity.get_inventory(defines.inventory.furnace_source)
    elseif inventory_role == "furnace-result" then
      inventory = entity.get_inventory(defines.inventory.furnace_result)
    elseif inventory_role == "lab-input" then
      inventory = entity.get_inventory(defines.inventory.lab_input)
    elseif inventory_role == "chest" then
      inventory = entity.get_inventory(defines.inventory.chest)
    else
      return nil, nil, "unsupported transfer inventory role " ..
        inventory_role
    end
    if inventory == nil or not inventory.valid then
      return nil, nil, "approved transfer entity has no " ..
        inventory_role .. " inventory"
    end
    return inventory, entity, nil
  end
  return nil, nil, "unsupported transfer inventory kind " .. kind
end

mission_api.worker_transfer_inventory = function(
  worker,
  surface,
  action,
  task,
  action_id
)
  local items = {}
  for name, count in pairs(action.items or {}) do
    local amount = math.max(
      0,
      math.floor(tonumber(count) or 0)
    )
    if amount > 0 and prototypes.item[tostring(name)] ~= nil then
      items[tostring(name)] = amount
    end
  end
  if next(items) == nil and trim(action.item) ~= "" then
    items[trim(action.item)] = math.max(
      1,
      math.floor(tonumber(action.count) or 1)
    )
  end
  if next(items) == nil then
    return false, "transfer_inventory requires typed item quantities"
  end
  local source, source_owner, source_error =
    mission_api.inventory_for_transfer(
      worker,
      surface,
      action,
      "source"
    )
  if source == nil then
    return false, source_error
  end
  local destination, destination_owner, destination_error =
    mission_api.inventory_for_transfer(
      worker,
      surface,
      action,
      "destination"
    )
  if destination == nil then
    return false, destination_error
  end
  if source == destination then
    return false, "transfer source and destination are identical"
  end
  if action.destination_target_counts == true then
    for name, target_count in pairs(items) do
      items[name] = math.max(
        0,
        target_count - destination.get_item_count(name)
      )
    end
  end
  for _, owner in ipairs({source_owner, destination_owner}) do
    if owner ~= worker and owner.position ~= nil and
      distance(worker.position, owner.position) >
        WORKER_REACH_DISTANCE then
      return false, "bootstrap worker is outside transfer reach", true
    end
  end
  for name, count in pairs(items) do
    if source.get_item_count(name) < count then
      local message = "transfer source is missing " ..
        tostring(count - source.get_item_count(name)) .. " " .. name
      if action.wait_for_items == true then
        return false, message, true
      end
      return false, message
    end
    if mission_api.inventory_insertable_count(
      destination,
      name
    ) < count then
      return false, "transfer destination needs space for " ..
        tostring(count) .. " " .. name
    end
  end
  local removed = {}
  for _, name in ipairs(sorted_keys(items)) do
    local count = items[name]
    local removed_count = source.remove({name = name, count = count})
    if removed_count ~= count then
      for _, value in ipairs(removed) do
        source.insert({name = value.name, count = value.count})
      end
      if removed_count > 0 then
        source.insert({name = name, count = removed_count})
      end
      return false, "transfer removal was partial and rolled back"
    end
    table.insert(removed, {name = name, count = count})
  end
  local inserted = {}
  for _, value in ipairs(removed) do
    local inserted_count = destination.insert({
      name = value.name,
      count = value.count
    })
    if inserted_count ~= value.count then
      if inserted_count > 0 then
        destination.remove({
          name = value.name,
          count = inserted_count
        })
      end
      for _, prior in ipairs(inserted) do
        destination.remove({
          name = prior.name,
          count = prior.count
        })
      end
      for _, prior in ipairs(removed) do
        source.insert({name = prior.name, count = prior.count})
      end
      return false, "transfer insertion was partial and rolled back"
    end
    table.insert(inserted, value)
  end
  local bootstrap = mission_api.bootstrap_for_task(task, action)
  local total = 0
  for _, count in pairs(items) do
    total = total + count
  end
  local progress = mission_api.bootstrap_action_progress(
    bootstrap,
    action_id,
    "transfer_inventory",
    total
  )
  if progress ~= nil then
    progress.status = "complete"
    progress.started_tick =
      progress.started_tick ~= 0 and progress.started_tick or game.tick
    progress.updated_tick = game.tick
    progress.completed_amount = total
    progress.details.items = items
  end
  mission_api.update_bootstrap_inventory(bootstrap, worker)
  return true, "atomically transferred " .. tostring(total) .. " items"
end

mission_api.worker_gather_resource = function(worker, surface, force, action)
  local worker_position = table_to_position(action.position)
  local destination_position = table_to_position(
    action.destination_position or action.position
  )
  local destination_name = tostring(action.destination_entity or "")
  local gatherable_name = tostring(action.gatherable_name or "")
  local gatherable_unit_number = tonumber(action.gatherable_unit_number)
  if gatherable_unit_number ~= nil and gatherable_unit_number <= 0 then
    gatherable_unit_number = nil
  end
  local gatherable_id = trim(action.gatherable_id)
  local item = tostring(action.item or "")
  local amount = math.floor(tonumber(action.amount) or 0)
  if worker_position == nil or destination_position == nil or
    destination_name == "" or gatherable_name == "" or item == "" or
    gatherable_id == "" or amount ~= 1 then
    return false, "gather step has an invalid immutable contract"
  end
  if prototypes.item[item] == nil then
    return false, "gathered item prototype is unavailable"
  end
  local destination = surface.find_entity(
    destination_name,
    destination_position
  )
  if destination == nil or not destination.valid or
    destination.force.name ~= force.name then
    return false, "approved gathering destination is missing"
  end
  if distance(worker.position, destination.position) >
    WORKER_REACH_DISTANCE then
    return false, "worker is too far from the gathering destination"
  end
  local inventory = destination.get_inventory(defines.inventory.chest)
  if inventory == nil or not inventory.valid then
    return false, "approved gathering destination has no chest inventory"
  end
  local gatherable = mission_api.approved_entity_by_unit_number(
    surface,
    gatherable_unit_number,
    gatherable_name,
    action.gatherable_position
  )
  if gatherable == nil or not gatherable.valid or gatherable.type ~= "fish" then
    return false, "approved gatherable identity is missing"
  end
  if distance(worker.position, gatherable.position) >
    WORKER_REACH_DISTANCE then
    return false, "approved gatherable moved outside physical worker reach"
  end
  if distance(destination.position, gatherable.position) >
    WORKER_REACH_DISTANCE then
    return false, "approved gatherable moved away from its shore buffer"
  end
  if not inventory.can_insert({name = item, count = amount}) then
    return false, "approved gathering destination is full"
  end
  local gatherable_position = position_to_table(gatherable.position)
  local destroyed = gatherable.destroy({raise_destroy = true})
  if not destroyed then
    return false, "approved gatherable could not be collected"
  end
  local inserted = inventory.insert({name = item, count = amount})
  if inserted ~= amount then
    if inserted > 0 then
      inventory.remove({name = item, count = inserted})
    end
    surface.create_entity({
      name = gatherable_name,
      position = gatherable_position,
      raise_built = false
    })
    return false, "gathered item transfer was partial and was rolled back"
  end
  return true, "gathered " .. item .. " into the approved shore buffer"
end

