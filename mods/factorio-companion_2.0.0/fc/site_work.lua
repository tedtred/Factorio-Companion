local _ENV = require("fc.runtime_environment")

-- Worker verbs for a factory that already exists: remove, upgrade in place,
-- repair, load ammunition, and return recovered materials to the depot. Every
-- target is bound to the exact entity (unit number, name, and position) the
-- player approved. Ammunition may also go to a turret the same approved plan
-- builds, which has no unit number yet and is bound by name and position.

local PROTECTED_TYPES = {
  ["character"] = true,
  ["car"] = true,
  ["spider-vehicle"] = true,
  ["locomotive"] = true,
  ["cargo-wagon"] = true,
  ["fluid-wagon"] = true,
  ["artillery-wagon"] = true
}

local SITE_WORK_ACTIONS = {
  deconstruct_entity = true,
  upgrade_entity = true,
  repair_entity = true,
  load_ammo = true,
  stow_materials = true
}

-- The ammunition category of an ammo item, or nil for any other item.
mission_api.item_ammo_category = function(prototype)
  local ok, category = pcall(function()
    return prototype.ammo_category
  end)
  if not ok or category == nil then
    return nil
  end
  if type(category) == "string" then
    return category
  end
  local ok_name, name = pcall(function()
    return category.name
  end)
  return ok_name and name or nil
end

-- The ammunition categories a turret prototype fires, as sorted names.
mission_api.entity_ammo_categories = function(prototype)
  local names = {}
  local seen = {}
  local ok, attack = pcall(function()
    return prototype.attack_parameters
  end)
  if not ok or attack == nil then
    return names
  end
  local function add(value)
    local name = value
    if type(value) ~= "string" then
      local ok_name, resolved = pcall(function()
        return value.name
      end)
      name = ok_name and resolved or nil
    end
    if type(name) == "string" and name ~= "" and not seen[name] then
      seen[name] = true
      table.insert(names, name)
    end
  end
  local ok_list, categories = pcall(function()
    return attack.ammo_categories
  end)
  if ok_list and type(categories) == "table" then
    for _, value in pairs(categories) do
      add(value)
    end
  end
  local ok_single, single = pcall(function()
    return attack.ammo_category
  end)
  if ok_single and single ~= nil then
    add(single)
  end
  table.sort(names)
  return names
end

mission_api.turret_ammo_inventory = function(entity)
  local ok, inventory = pcall(function()
    return entity.get_inventory(defines.inventory.turret_ammo)
  end)
  if ok and inventory ~= nil and inventory.valid then
    return inventory
  end
  return nil
end

-- Where a load step puts its items: a turret's ammunition slots, or the
-- robot slots of a roboport.
mission_api.loadable_inventory = function(entity)
  local ammo = mission_api.turret_ammo_inventory(entity)
  if ammo ~= nil then
    return ammo
  end
  local ok, inventory = pcall(function()
    if entity.type ~= "roboport" then
      return nil
    end
    return entity.get_inventory(defines.inventory.roboport_robot)
  end)
  if ok and inventory ~= nil and inventory.valid then
    return inventory
  end
  return nil
end

-- The inventory one load step fills. A step with slot "fuel" fills the
-- burner of a vehicle; any other step fills ammunition or robot slots.
mission_api.load_step_inventory = function(entity, action)
  if trim((action or {}).slot) ~= "fuel" then
    return mission_api.loadable_inventory(entity)
  end
  local ok, inventory = pcall(function()
    return entity.get_fuel_inventory()
  end)
  if ok and inventory ~= nil and inventory.valid then
    return inventory
  end
  return nil
end

mission_api.is_site_work_action = function(action_type)
  return SITE_WORK_ACTIONS[tostring(action_type or "")] == true
end

mission_api.is_site_work_plan = function(plan)
  return plan ~= nil and
    tostring((plan.verification or {}).domain or "") == "site-work"
end

mission_api.plan_removes_entities = function(plan)
  for _, action in ipairs((plan or {}).actions or {}) do
    if tostring(action.type or "") == "deconstruct_entity" then
      return true
    end
  end
  return false
end

-- `game.get_entity_by_unit_number` only resolves prototypes that opt in, so
-- identity falls back to the approved name and position.
local function entity_by_identity(surface, unit_number, entity_name, position)
  unit_number = tonumber(unit_number)
  if unit_number == nil then
    return nil
  end
  local entity = nil
  pcall(function()
    entity = game.get_entity_by_unit_number(unit_number)
  end)
  if entity ~= nil and entity.valid then
    return entity
  end
  if position == nil or trim(entity_name) == "" or
    prototypes.entity[trim(entity_name)] == nil then
    return nil
  end
  for _, candidate in pairs(surface.find_entities_filtered({
    name = trim(entity_name),
    position = position,
    radius = 0.6
  })) do
    if candidate.valid and candidate.unit_number == unit_number then
      return candidate
    end
  end
  return nil
end

local function approved_target(surface, force, action)
  local position = table_to_position(action.position)
  local entity_name = trim(action.entity)
  local unit_number = tonumber(action.unit_number)
  if position == nil or entity_name == "" or unit_number == nil or
    unit_number <= 0 then
    return nil, "site work requires an approved entity identity"
  end
  local entity = entity_by_identity(surface, unit_number, entity_name, position)
  if entity == nil or not entity.valid then
    return nil, nil
  end
  if entity.surface ~= surface or entity.force.name ~= force.name then
    return nil, "approved entity is outside the approved force or surface"
  end
  if distance(entity.position, position) > 0.1 then
    return nil, "approved entity moved after approval"
  end
  return entity, nil
end

local function worker_in_reach(worker, entity)
  return distance(worker.position, entity.position) <= WORKER_REACH_DISTANCE
end

local function spill_stack(surface, position, stack)
  local ok = pcall(function()
    surface.spill_item_stack({
      position = position,
      stack = stack,
      enable_looted = true,
      allow_belts = false
    })
  end)
  if not ok then
    pcall(function()
      surface.spill_item_stack(position, stack, true, nil, false)
    end)
  end
end

-- Moves every stack of a scratch inventory to the worker; anything that does
-- not fit is dropped at the worker's feet, as it would be for a player.
local function hand_over(worker, scratch)
  local inventory = worker.get_main_inventory()
  local carried = 0
  local spilled = 0
  for index = 1, #scratch do
    local stack = scratch[index]
    if stack.valid_for_read then
      local count = stack.count
      local inserted = 0
      if inventory ~= nil and inventory.valid then
        inserted = inventory.insert(stack)
      end
      carried = carried + inserted
      if inserted < count then
        stack.count = count - inserted
        spill_stack(worker.surface, worker.position, stack)
        spilled = spilled + (count - inserted)
      end
    end
  end
  return carried, spilled
end

mission_api.worker_deconstruct_entity = function(
  worker,
  surface,
  force,
  action,
  task
)
  local entity, target_error = approved_target(surface, force, action)
  if target_error ~= nil then
    return false, target_error
  end
  if entity == nil then
    return true, "approved entity is already gone"
  end
  if entity.name ~= trim(action.entity) then
    return false, "a different entity now occupies the approved identity"
  end
  if PROTECTED_TYPES[entity.type] then
    return false, entity.type .. " entities are never removed by the companion"
  end
  local role = mission_api.companion_unit_index()[entity.unit_number]
  if role ~= nil then
    return false, "the companion's own " .. role ..
      " cannot be removed; unregister it first"
  end
  local ok_minable, minable = pcall(function()
    return entity.minable
  end)
  if not ok_minable or minable ~= true then
    return false, entity.name .. " is not minable"
  end
  if not worker_in_reach(worker, entity) then
    return false, "worker is outside removal reach", true
  end
  local record = {
    name = entity.name,
    position = position_to_table(entity.position),
    direction = entity.direction or 0,
    unit_number = entity.unit_number,
    tick = game.tick
  }
  pcall(function()
    local recipe = entity.get_recipe()
    if recipe ~= nil then
      record.recipe = recipe.name
    end
  end)
  pcall(function()
    record.quality = entity.quality.name
  end)
  local scratch = game.create_inventory(512)
  local ok_mine, mined = pcall(function()
    return entity.mine({
      inventory = scratch,
      force = true,
      raise_destroyed = true
    })
  end)
  if not ok_mine or mined ~= true then
    scratch.destroy()
    return false, "could not mine " .. record.name .. ": " .. tostring(mined)
  end
  local carried, spilled = hand_over(worker, scratch)
  scratch.destroy()
  local plan = ensure_storage().plans[tostring(task.plan_id or "")]
  if plan ~= nil then
    -- Undo ledger: enough to rebuild what was removed.
    plan.removed_entities = plan.removed_entities or {}
    table.insert(plan.removed_entities, record)
  end
  local message = "removed " .. record.name .. " and recovered " ..
    tostring(carried) .. " items"
  if spilled > 0 then
    message = message .. " (" .. tostring(spilled) ..
      " dropped beside the worker)"
  end
  return true, message
end

mission_api.worker_upgrade_entity = function(worker, surface, force, action)
  local target_name = trim(action.target)
  local item_name = trim(action.item)
  local target_prototype = prototypes.entity[target_name]
  if target_prototype == nil or prototypes.item[item_name] == nil then
    return false, "upgrade target or its item does not exist"
  end
  local position = table_to_position(action.position)
  if position ~= nil then
    local upgraded = surface.find_entity(target_name, position)
    if upgraded ~= nil and upgraded.valid and
      upgraded.force.name == force.name then
      return true, "entity is already " .. target_name
    end
  end
  local entity, target_error = approved_target(surface, force, action)
  if target_error ~= nil then
    return false, target_error
  end
  if entity == nil then
    return false, "approved upgrade target no longer exists"
  end
  if entity.name == target_name then
    return true, "entity is already " .. target_name
  end
  if entity.name ~= trim(action.entity) then
    return false, "entity changed after approval"
  end
  local source_group = entity.prototype.fast_replaceable_group
  if source_group == nil or
    source_group ~= target_prototype.fast_replaceable_group then
    return false, target_name .. " cannot replace " .. entity.name ..
      " in place"
  end
  if not worker_in_reach(worker, entity) then
    return false, "worker is outside upgrade reach", true
  end
  local inventory = worker.get_main_inventory()
  if inventory == nil or not inventory.valid or
    inventory.get_item_count(item_name) < 1 then
    return false, "worker is missing " .. item_name
  end
  local old_name = entity.name
  local old_item = nil
  pcall(function()
    local items = entity.prototype.items_to_place_this
    old_item = items[1].name
  end)
  local old_item_before = old_item and inventory.get_item_count(old_item) or 0
  local specification = {
    name = target_name,
    position = entity.position,
    direction = entity.direction,
    force = force,
    fast_replace = true,
    character = worker,
    spill = false,
    raise_built = true
  }
  pcall(function()
    specification.quality = entity.quality
  end)
  if entity.type == "underground-belt" then
    specification.type = entity.belt_to_ground_type
  elseif entity.type == "loader" or entity.type == "loader-1x1" then
    specification.type = entity.loader_type
  end
  local ok_create, created = pcall(function()
    return surface.create_entity(specification)
  end)
  if not ok_create or created == nil or not created.valid or
    created.name ~= target_name then
    return false, "could not upgrade " .. old_name .. " to " ..
      target_name .. ": " .. tostring(created)
  end
  inventory.remove({name = item_name, count = 1})
  if old_item ~= nil and
    inventory.get_item_count(old_item) <= old_item_before then
    -- Scripted fast replacement did not hand the old item back.
    local returned = inventory.insert({name = old_item, count = 1})
    if returned < 1 then
      spill_stack(surface, worker.position, {name = old_item, count = 1})
    end
  end
  return true, "upgraded " .. old_name .. " to " .. target_name
end

mission_api.worker_repair_entity = function(worker, surface, force, action)
  local entity, target_error = approved_target(surface, force, action)
  if target_error ~= nil then
    return false, target_error
  end
  if entity == nil then
    return false, "approved repair target no longer exists"
  end
  local ok_health, health, maximum = pcall(function()
    return entity.health, entity.max_health
  end)
  if not ok_health or health == nil or maximum == nil then
    return false, entity.name .. " has no health to repair"
  end
  local missing = maximum - health
  if missing <= 0.5 then
    return true, entity.name .. " is already at full health"
  end
  if not worker_in_reach(worker, entity) then
    return false, "worker is outside repair reach", true
  end
  local item_name = trim(action.item)
  local inventory = worker.get_main_inventory()
  if inventory == nil or not inventory.valid or
    prototypes.item[item_name] == nil or
    inventory.get_item_count(item_name) < 1 then
    return false, "worker is missing " .. item_name
  end
  local remaining = missing
  local guard = 0
  while remaining > 0 and guard < 200 do
    guard = guard + 1
    local stack = inventory.find_item_stack(item_name)
    if stack == nil or not stack.valid_for_read then
      break
    end
    local available = nil
    pcall(function()
      available = stack.durability
    end)
    if available == nil or available <= 0 then
      -- Not a durability tool in this mod set: one item repairs fully.
      stack.count = stack.count - 1
      remaining = 0
      break
    end
    local spend = math.min(available, remaining)
    stack.drain_durability(spend)
    remaining = remaining - spend
  end
  entity.health = maximum - math.max(0, remaining)
  if remaining > 0.5 then
    return false, "ran out of " .. item_name .. " while repairing " ..
      entity.name
  end
  return true, "repaired " .. entity.name
end

-- A turret this plan builds has no unit number when the plan is approved, so
-- it is found by its approved name at its approved position.
local function ammo_target(surface, force, action)
  if (tonumber(action.unit_number) or 0) > 0 then
    return approved_target(surface, force, action)
  end
  local position = table_to_position(action.position)
  local entity_name = trim(action.entity)
  if position == nil or entity_name == "" or
    prototypes.entity[entity_name] == nil then
    return nil, "loading ammunition requires an approved turret and position"
  end
  local entity = surface.find_entity(entity_name, position)
  if entity == nil or not entity.valid then
    return nil, nil
  end
  if entity.force.name ~= force.name then
    return nil, "approved turret belongs to another force"
  end
  return entity, nil
end

mission_api.worker_load_ammo = function(worker, surface, force, action)
  local entity, target_error = ammo_target(surface, force, action)
  if target_error ~= nil then
    return false, target_error
  end
  if entity == nil then
    return false, "approved turret no longer exists"
  end
  if entity.name ~= trim(action.entity) then
    return false, "a different entity now occupies the approved identity"
  end
  local ammo = mission_api.load_step_inventory(entity, action)
  if ammo == nil then
    return false, entity.name .. " has no inventory to load"
  end
  local item_name = trim(action.item)
  if prototypes.item[item_name] == nil then
    return false, "item " .. item_name .. " does not exist"
  end
  local wanted = math.max(1, math.floor(tonumber(action.count) or 1))
  if not worker_in_reach(worker, entity) then
    return false, "worker is outside loading reach", true
  end
  local inventory = worker.get_main_inventory()
  if inventory == nil or not inventory.valid or
    inventory.get_item_count(item_name) < 1 then
    return false, "worker is missing " .. item_name
  end
  local offered = math.min(wanted, inventory.get_item_count(item_name))
  local ok_insert, inserted = pcall(function()
    return ammo.insert({name = item_name, count = offered})
  end)
  if not ok_insert or (tonumber(inserted) or 0) < 1 then
    if ammo.get_item_count(item_name) > 0 then
      return true, entity.name .. " already holds " .. item_name
    end
    if not ammo.is_empty() and entity.type ~= "roboport" then
      return true, entity.name .. " is already full"
    end
    return false, entity.name .. " does not accept " .. item_name
  end
  inventory.remove({name = item_name, count = inserted})
  return true, "loaded " .. tostring(inserted) .. " " .. item_name ..
    " into " .. entity.name
end

mission_api.worker_stow_materials = function(worker, surface, force, action)
  local inventory = worker.get_main_inventory()
  if inventory == nil or not inventory.valid then
    return false, "worker inventory is unavailable"
  end
  local chests = ensure_storage().supply_chests[supply_key(force.name)] or {}
  local depots = {}
  for _, key in ipairs(sorted_keys(chests)) do
    local chest = chests[key]
    if supply_chest_is_local(chest, surface.name, worker.position) then
      local depot = chest_inventory(chest)
      if depot ~= nil and depot.valid then
        table.insert(depots, depot)
      end
    end
  end
  if #depots == 0 then
    return false, "no registered depot is within reach to receive materials",
      true
  end
  local stowed = 0
  local kept = 0
  for index = 1, #inventory do
    local stack = inventory[index]
    if stack.valid_for_read then
      for _, depot in ipairs(depots) do
        if not stack.valid_for_read then
          break
        end
        local inserted = depot.insert(stack)
        if inserted > 0 then
          stowed = stowed + inserted
          if inserted >= stack.count then
            stack.clear()
          else
            stack.count = stack.count - inserted
          end
        end
      end
      if stack.valid_for_read then
        kept = kept + stack.count
      end
    end
  end
  local message = "returned " .. tostring(stowed) .. " items to the depot"
  if kept > 0 then
    message = message .. "; " .. tostring(kept) ..
      " stay with the worker because the depot is full"
  end
  return true, message
end

mission_api.execute_site_work_action = function(
  action_type,
  worker,
  surface,
  force,
  action,
  task
)
  if action_type == "deconstruct_entity" then
    return mission_api.worker_deconstruct_entity(
      worker,
      surface,
      force,
      action,
      task
    )
  elseif action_type == "upgrade_entity" then
    return mission_api.worker_upgrade_entity(worker, surface, force, action)
  elseif action_type == "repair_entity" then
    return mission_api.worker_repair_entity(worker, surface, force, action)
  elseif action_type == "load_ammo" then
    return mission_api.worker_load_ammo(worker, surface, force, action)
  end
  return mission_api.worker_stow_materials(worker, surface, force, action)
end

-- Items a worker must carry for one site-work action.
mission_api.site_work_action_items = function(action_type, payload, items)
  if action_type == "upgrade_entity" then
    local item_name = trim(payload.item)
    if item_name ~= "" then
      items[item_name] = (items[item_name] or 0) + 1
    end
  elseif action_type == "repair_entity" or action_type == "load_ammo" then
    local item_name = trim(payload.item)
    if item_name ~= "" then
      items[item_name] = (items[item_name] or 0) +
        math.max(1, math.floor(tonumber(payload.count) or 1))
    end
  end
end

-- Ammunition steps of any plan: every approved turret must hold some.
mission_api.verify_loaded_ammo = function(plan, surface, force)
  local loaded = 0
  for _, action in ipairs(plan.actions or {}) do
    if tostring(action.type or "") == "load_ammo" then
      local payload = plan_action_payload(action)
      local entity = ammo_target(surface, force, payload)
      if entity == nil or not entity.valid then
        return nil, tostring(payload.entity) ..
          " was destroyed before it could be loaded"
      end
      local ammo = mission_api.load_step_inventory(entity, payload)
      if ammo == nil or ammo.is_empty() then
        return nil, tostring(payload.entity) .. " at " ..
          string.format("%.1f,%.1f", entity.position.x, entity.position.y) ..
          (entity.type == "roboport" and " has no robots" or
            trim(payload.slot) == "fuel" and " has no fuel" or
            " has no ammunition")
      end
      loaded = loaded + 1
    end
  end
  return loaded, nil
end

mission_api.verify_site_work = function(plan, surface, force)
  local removed = 0
  local upgraded = 0
  local repaired = 0
  for _, action in ipairs(plan.actions or {}) do
    local action_type = tostring(action.type or "")
    local payload = plan_action_payload(action)
    local entity = entity_by_identity(
      surface,
      payload.unit_number,
      payload.entity,
      table_to_position(payload.position)
    )
    if action_type == "deconstruct_entity" then
      if entity ~= nil and entity.valid then
        return "blocked", tostring(payload.entity) .. " at " ..
          string.format(
            "%.1f,%.1f",
            entity.position.x,
            entity.position.y
          ) .. " was not removed"
      end
      removed = removed + 1
    elseif action_type == "upgrade_entity" then
      local position = table_to_position(payload.position)
      local target = position and
        surface.find_entity(trim(payload.target), position) or nil
      if target == nil or not target.valid or
        target.force.name ~= force.name then
        return "blocked", tostring(payload.entity) ..
          " was not upgraded to " .. tostring(payload.target)
      end
      upgraded = upgraded + 1
    elseif action_type == "repair_entity" then
      if entity == nil or not entity.valid then
        return "blocked", tostring(payload.entity) ..
          " was destroyed before it could be repaired"
      end
      if entity.get_health_ratio() < 0.995 then
        return "blocked", tostring(payload.entity) .. " is still damaged"
      end
      repaired = repaired + 1
    end
  end
  local loaded, ammo_error = mission_api.verify_loaded_ammo(plan, surface, force)
  if loaded == nil then
    return "blocked", ammo_error
  end
  return "complete", "verified " .. tostring(removed) .. " removals, " ..
    tostring(upgraded) .. " upgrades, " .. tostring(repaired) ..
    " repairs, and " .. tostring(loaded) .. " loaded turrets or vehicles"
end

local PREVIEW_COLORS = {
  deconstruct_entity = {r = 0.95, g = 0.2, b = 0.2, a = 0.85},
  upgrade_entity = {r = 0.95, g = 0.8, b = 0.2, a = 0.85},
  repair_entity = {r = 0.3, g = 0.9, b = 0.4, a = 0.85},
  load_ammo = {r = 0.3, g = 0.6, b = 0.95, a = 0.85}
}

mission_api.render_site_work_preview = function(plan, player, surface, objects)
  if not mission_api.is_site_work_plan(plan) then
    return
  end
  local drawn = 0
  for _, action in ipairs(plan.actions or {}) do
    local color = PREVIEW_COLORS[tostring(action.type or "")]
    local payload = plan_action_payload(action)
    local position = table_to_position(payload.position)
    if color ~= nil and position ~= nil and drawn < 4000 then
      local left_top = {x = position.x - 0.45, y = position.y - 0.45}
      local right_bottom = {x = position.x + 0.45, y = position.y + 0.45}
      local entity = entity_by_identity(
        surface,
        payload.unit_number,
        payload.entity,
        position
      )
      if entity ~= nil and entity.valid then
        local box = entity.selection_box
        left_top = {x = box.left_top.x, y = box.left_top.y}
        right_bottom = {x = box.right_bottom.x, y = box.right_bottom.y}
      end
      local ok, object = pcall(function()
        return rendering.draw_rectangle({
          color = color,
          width = 2,
          filled = false,
          left_top = left_top,
          right_bottom = right_bottom,
          surface = surface,
          players = {player},
          draw_on_ground = false
        })
      end)
      if ok and object ~= nil then
        table.insert(objects, object)
        drawn = drawn + 1
      end
    end
  end
end

mission_api.site_work_summary_text = function(plan)
  local counts = {}
  for _, action in ipairs(plan.actions or {}) do
    local action_type = tostring(action.type or "")
    counts[action_type] = (counts[action_type] or 0) + 1
  end
  local parts = {}
  if (counts.deconstruct_entity or 0) > 0 then
    table.insert(parts, tostring(counts.deconstruct_entity) .. " removals")
  end
  if (counts.upgrade_entity or 0) > 0 then
    table.insert(parts, tostring(counts.upgrade_entity) .. " upgrades")
  end
  if (counts.repair_entity or 0) > 0 then
    table.insert(parts, tostring(counts.repair_entity) .. " repairs")
  end
  if (counts.load_ammo or 0) > 0 then
    table.insert(parts, tostring(counts.load_ammo) .. " entities to load")
  end
  return table.concat(parts, ", ")
end
