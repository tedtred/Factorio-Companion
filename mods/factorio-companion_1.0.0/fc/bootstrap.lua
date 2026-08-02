local _ENV = require("fc.runtime_environment")

mission_api.world_state_key = function(force_name, surface_name)
  return tostring(force_name) .. ":" .. tostring(surface_name)
end

mission_api.bootstrap_state_key = function(
  player_index,
  force_name,
  surface_name
)
  return tostring(player_index or 0) .. ":" ..
    mission_api.world_state_key(force_name, surface_name)
end

mission_api.stable_text_hash = function(value)
  local hash = 5381
  for index = 1, #value do
    hash = (hash * 33 + string.byte(value, index)) % 2147483647
  end
  return string.format("fc-world-v1-%08x", hash)
end

mission_api.map_setting_value = function(value)
  if type(value) == "number" then
    return tonumber(string.format("%.12g", value))
  end
  if type(value) == "boolean" or type(value) == "string" then
    return value
  end
  return tostring(value or "")
end

mission_api.world_profile_summary = function(force, surface)
  local ok_settings, map_gen_settings = pcall(function()
    return surface.map_gen_settings
  end)
  map_gen_settings = ok_settings and map_gen_settings or {}
  local controls = {}
  for name, control in pairs(map_gen_settings.autoplace_controls or {}) do
    controls[tostring(name)] = {
      frequency = mission_api.map_setting_value(control.frequency),
      size = mission_api.map_setting_value(control.size),
      richness = mission_api.map_setting_value(control.richness)
    }
  end
  local mods = {}
  for name, version in pairs(script.active_mods or {}) do
    mods[tostring(name)] = tostring(version)
  end
  local enemy_control = controls["enemy-base"] or {}
  local function control_enabled(value)
    if value == nil then
      return true
    end
    if type(value) == "number" then
      return value > 0
    end
    local normalized = string.lower(tostring(value))
    return normalized ~= "none" and normalized ~= "0" and
      normalized ~= "false"
  end
  local enemy_bases_enabled =
    control_enabled(enemy_control.frequency) and
    control_enabled(enemy_control.size)
  local signature_parts = {
    tostring(surface.name),
    tostring(force.name),
    tostring(map_gen_settings.seed or 0),
    tostring(script.active_mods.base or ""),
    tostring(map_gen_settings.width or 0),
    tostring(map_gen_settings.height or 0),
    tostring(map_gen_settings.starting_area or ""),
    tostring(map_gen_settings.peaceful_mode == true),
    tostring(enemy_bases_enabled)
  }
  for _, name in ipairs(sorted_keys(controls)) do
    local control = controls[name]
    table.insert(
      signature_parts,
      name .. "=" .. tostring(control.frequency) .. "," ..
        tostring(control.size) .. "," .. tostring(control.richness)
    )
  end
  for _, name in ipairs(sorted_keys(mods)) do
    table.insert(signature_parts, name .. "@" .. mods[name])
  end
  local profile = {
    surface = surface.name,
    force = force.name,
    seed = tonumber(map_gen_settings.seed) or 0,
    game_version = tostring(script.active_mods.base or ""),
    base_version = tostring(script.active_mods.base or ""),
    enemy_bases_enabled = enemy_bases_enabled,
    peaceful_mode = map_gen_settings.peaceful_mode == true,
    width = tonumber(map_gen_settings.width) or 0,
    height = tonumber(map_gen_settings.height) or 0,
    starting_area = tostring(map_gen_settings.starting_area or ""),
    autoplace_controls = controls,
    active_mods = mods,
    tick = game.tick,
    profile_fingerprint = mission_api.stable_text_hash(
      table.concat(signature_parts, "|")
    )
  }
  ensure_storage().world_profiles[
    mission_api.world_state_key(force.name, surface.name)
  ] = profile
  return profile
end

mission_api.bridge_world_profile = function(payload)
  local force = get_force(payload.force)
  local surface = get_surface(payload.surface)
  return {
    ok = true,
    world_profile = mission_api.world_profile_summary(force, surface)
  }
end

mission_api.patch_bounds = function(patch)
  local bounds = patch.bounding_box or {}
  return {
    left_top_x = tonumber(bounds.left_top_x) or
      tonumber(bounds.minimum_x) or 0,
    left_top_y = tonumber(bounds.left_top_y) or
      tonumber(bounds.minimum_y) or 0,
    right_bottom_x = tonumber(bounds.right_bottom_x) or
      tonumber(bounds.maximum_x) or 0,
    right_bottom_y = tonumber(bounds.right_bottom_y) or
      tonumber(bounds.maximum_y) or 0
  }
end

mission_api.patch_bounds_touch = function(left, right, margin)
  local a = mission_api.patch_bounds(left)
  local b = mission_api.patch_bounds(right)
  local distance = tonumber(margin) or 0
  return not (
    a.right_bottom_x + distance < b.left_top_x or
    b.right_bottom_x + distance < a.left_top_x or
    a.right_bottom_y + distance < b.left_top_y or
    b.right_bottom_y + distance < a.left_top_y
  )
end

mission_api.merge_patch_observation = function(
  state,
  force,
  surface,
  sector_id,
  observed,
  physically_observed
)
  local key = mission_api.world_state_key(force.name, surface.name)
  state.resource_patches[key] = state.resource_patches[key] or {}
  local patches = state.resource_patches[key]
  local resource_name = tostring(observed.name or "")
  local selected = nil
  for _, patch_id in ipairs(sorted_keys(patches)) do
    local candidate = patches[patch_id]
    if tostring(candidate.resource or "") == resource_name and
      mission_api.patch_bounds_touch(candidate, observed, 12) then
      selected = candidate
      break
    end
  end
  if selected == nil then
    local patch_id = "fc-patch-" ..
      string.format("%08d", state.next_resource_patch_sequence)
    state.next_resource_patch_sequence =
      state.next_resource_patch_sequence + 1
    selected = {
      id = patch_id,
      resource = resource_name,
      surface = surface.name,
      force = force.name,
      first_seen_tick = game.tick,
      last_seen_tick = game.tick,
      observed_amount = 0,
      observed_entities = 0,
      sector_ids = {},
      observations = {},
      status = physically_observed and "active" or "provisional"
    }
    patches[patch_id] = selected
  end
  selected.observations = selected.observations or {}
  selected.observations[sector_id] = {
    amount = tonumber(observed.amount) or 0,
    entity_count = tonumber(observed.entity_count) or 0,
    bounding_box = mission_api.patch_bounds(observed),
    tick = game.tick,
    physically_observed = physically_observed
  }
  selected.last_seen_tick = game.tick
  selected.observed_amount = math.max(
    tonumber(selected.observed_amount) or 0,
    tonumber(observed.amount) or 0
  )
  selected.observed_entities = math.max(
    tonumber(selected.observed_entities) or 0,
    tonumber(observed.entity_count) or 0
  )
  if physically_observed then
    selected.status = "active"
  end
  local bounds = mission_api.patch_bounds(observed)
  local existing = selected.bounding_box and
    mission_api.patch_bounds(selected) or bounds
  selected.bounding_box = {
    left_top_x = math.min(existing.left_top_x, bounds.left_top_x),
    left_top_y = math.min(existing.left_top_y, bounds.left_top_y),
    right_bottom_x = math.max(
      existing.right_bottom_x,
      bounds.right_bottom_x
    ),
    right_bottom_y = math.max(
      existing.right_bottom_y,
      bounds.right_bottom_y
    )
  }
  selected.center = {
    x = (
      selected.bounding_box.left_top_x +
      selected.bounding_box.right_bottom_x
    ) / 2,
    y = (
      selected.bounding_box.left_top_y +
      selected.bounding_box.right_bottom_y
    ) / 2
  }
  local sector_ids = {}
  for known_sector_id, _ in pairs(selected.observations) do
    table.insert(sector_ids, known_sector_id)
  end
  table.sort(sector_ids)
  selected.sector_ids = sector_ids
  return selected
end

mission_api.bridge_world_survey = function(payload)
  local state = ensure_storage()
  local force = get_force(payload.force)
  local surface = get_surface(payload.surface)
  local center = table_to_position(payload.center) or {x = 0, y = 0}
  local radius = math.max(
    16,
    math.min(384, math.floor(tonumber(payload.radius) or 96))
  )
  local observer_worker_id = trim(payload.observer_worker_id)
  local physically_observed = false
  if observer_worker_id ~= "" then
    local record = state.workers[observer_worker_id]
    local worker = record and resolve_entity(record, "character") or nil
    if worker == nil or not worker.valid then
      return {ok = false, error = "survey observer worker is missing"}
    end
    if worker.force.name ~= force.name or
      worker.surface.name ~= surface.name then
      return {
        ok = false,
        error = "survey observer worker is on another force or surface"
      }
    end
    if distance(worker.position, center) > 8 then
      return {
        ok = false,
        error = "survey observer worker has not reached the sector center"
      }
    end
    physically_observed = true
  end
  local sector_id = trim(payload.sector_id)
  if sector_id == "" then
    sector_id = surface.name .. ":" ..
      tostring(math.floor(center.x)) .. ":" ..
      tostring(math.floor(center.y)) .. ":" .. tostring(radius)
  end
  local context = site_context_summary(
    force,
    surface,
    center,
    radius,
    payload.resource_sample_limit
  )
  local patch_ids = {}
  local touched_patches = {}
  for _, observed in ipairs(context.resource_patch_clusters or {}) do
    local patch = mission_api.merge_patch_observation(
      state,
      force,
      surface,
      sector_id,
      observed,
      physically_observed
    )
    table.insert(patch_ids, patch.id)
    table.insert(touched_patches, patch)
  end
  table.sort(patch_ids)
  table.sort(touched_patches, function(left, right)
    return tostring(left.id) < tostring(right.id)
  end)
  local key = mission_api.world_state_key(force.name, surface.name)
  state.survey_sectors[key] = state.survey_sectors[key] or {}
  local sector = {
    id = sector_id,
    surface = surface.name,
    force = force.name,
    center = position_to_table(center),
    radius = radius,
    bounds = {
      left_top_x = center.x - radius,
      left_top_y = center.y - radius,
      right_bottom_x = center.x + radius,
      right_bottom_y = center.y + radius
    },
    patch_ids = patch_ids,
    surveyed_tick = game.tick,
    observer_worker_id = observer_worker_id,
    blockers_total = tonumber(context.blockers_total) or 0,
    water_found = #(context.water_samples or {}) > 0,
    coverage_complete = physically_observed and
      not context.resource_samples_truncated and
      context.water_coverage_complete ~= false,
    status = physically_observed and "complete" or "provisional"
  }
  state.survey_sectors[key][sector_id] = sector
  add_event("world_sector_surveyed", {
    sector_id = sector_id,
    force = force.name,
    surface = surface.name,
    physically_observed = physically_observed,
    patch_ids = patch_ids
  })
  return {
    ok = true,
    survey_sector = sector,
    resource_patches = touched_patches
  }
end

mission_api.bridge_survey_sectors = function(payload)
  local state = ensure_storage()
  local requested_force = trim(payload.force)
  local requested_surface = trim(payload.surface)
  local sectors = {}
  for _, by_id in pairs(state.survey_sectors) do
    for _, sector in pairs(by_id) do
      if (requested_force == "" or sector.force == requested_force) and
        (requested_surface == "" or sector.surface == requested_surface) then
        table.insert(sectors, sector)
      end
    end
  end
  table.sort(sectors, function(left, right)
    return tostring(left.id) < tostring(right.id)
  end)
  local first, last, next_cursor = page_bounds(payload, #sectors)
  local page = {}
  for index = first, last do
    table.insert(page, sectors[index])
  end
  return {
    ok = true,
    survey_sectors = page,
    next_cursor = next_cursor
  }
end

mission_api.bridge_resource_patches = function(payload)
  local state = ensure_storage()
  local requested_force = trim(payload.force)
  local requested_surface = trim(payload.surface)
  local requested_resource = trim(payload.resource)
  local patches = {}
  for _, by_id in pairs(state.resource_patches) do
    for _, patch in pairs(by_id) do
      if (requested_force == "" or patch.force == requested_force) and
        (requested_surface == "" or patch.surface == requested_surface) and
        (requested_resource == "" or
          patch.resource == requested_resource) then
        table.insert(patches, patch)
      end
    end
  end
  table.sort(patches, function(left, right)
    return tostring(left.id) < tostring(right.id)
  end)
  local first, last, next_cursor = page_bounds(payload, #patches)
  local page = {}
  for index = first, last do
    table.insert(page, patches[index])
  end
  return {
    ok = true,
    resource_patches = page,
    next_cursor = next_cursor
  }
end

mission_api.bridge_begin_bootstrap = function(payload)
  local state = ensure_storage()
  local player_index = tonumber(payload.player_index) or 0
  local force = get_force(payload.force)
  local surface = get_surface(payload.surface)
  local key = mission_api.bootstrap_state_key(
    player_index,
    force.name,
    surface.name
  )
  if state.bootstrap_states[key] ~= nil then
    return {
      ok = true,
      bootstrap_state = state.bootstrap_states[key],
      duplicate = true
    }
  end
  local player = find_player(player_index)
  local synthetic = payload.synthetic_start == true
  local origin
  local initial_inventory
  if player ~= nil and player.valid then
    if player.force.name ~= force.name or
      player.surface.name ~= surface.name then
      return {
        ok = false,
        error = "bootstrap owner is on another force or surface"
      }
    end
    origin = position_to_table(player.position)
    initial_inventory = inventory_to_table(player.get_main_inventory())
    synthetic = false
  elseif synthetic and mission_api.test_helper_enabled ~= nil and
    mission_api.test_helper_enabled() then
    origin = table_to_position(payload.origin) or {x = 0, y = 0}
    origin = position_to_table(origin)
    initial_inventory = {}
    for name, count in pairs(payload.initial_inventory or {}) do
      if prototypes.item[name] ~= nil and tonumber(count) > 0 then
        initial_inventory[name] = math.floor(tonumber(count))
      end
    end
  else
    return {
      ok = false,
      error = "a connected owner is required to begin fresh-world bootstrap"
    }
  end
  local profile = mission_api.world_profile_summary(force, surface)
  local bootstrap = {
    id = "fc-bootstrap-" .. tostring(player_index) .. "-" ..
      tostring(surface.index),
    owner_player = player_index,
    force = force.name,
    surface = surface.name,
    origin = origin,
    world_profile_fingerprint = profile.profile_fingerprint,
    status = "surveying",
    stage = "survey",
    initial_inventory = initial_inventory,
    selected_patch_ids = {},
    selected_site = {},
    depot_unit_number = 0,
    worker_ids = {},
    blocker = "",
    started_tick = game.tick,
    updated_tick = game.tick,
    synthetic_start = synthetic
  }
  state.bootstrap_states[key] = bootstrap
  add_event("bootstrap_started", {
    bootstrap_id = bootstrap.id,
    player_index = player_index,
    force = force.name,
    surface = surface.name,
    world_profile_fingerprint = profile.profile_fingerprint,
    synthetic_start = synthetic
  })
  return {ok = true, bootstrap_state = bootstrap}
end

mission_api.bridge_bootstrap_state = function(payload)
  local key = mission_api.bootstrap_state_key(
    tonumber(payload.player_index) or 0,
    trim(payload.force),
    trim(payload.surface)
  )
  return {
    ok = true,
    bootstrap_state = ensure_storage().bootstrap_states[key]
  }
end

mission_api.fresh_test_marker_enabled = function()
  return script.active_mods[
    "factorio-companion-fresh-test-marker"
  ] ~= nil
end

mission_api.freeplay_created_items = function()
  local interface = remote.interfaces["freeplay"]
  if interface ~= nil and interface["get_created_items"] ~= nil then
    local ok, created_items = pcall(function()
      return remote.call("freeplay", "get_created_items")
    end)
    if ok and type(created_items) == "table" then
      local result = {}
      for name, count in pairs(created_items) do
        local amount = math.max(
          0,
          math.floor(tonumber(count) or 0)
        )
        if prototypes.item[tostring(name)] ~= nil and amount > 0 then
          result[tostring(name)] = amount
        end
      end
      if next(result) ~= nil then
        return result, "freeplay"
      end
    end
  end
  if mission_api.fresh_test_marker_enabled() then
    return {
      ["burner-mining-drill"] = 1,
      ["firearm-magazine"] = 10,
      ["iron-plate"] = 8,
      ["pistol"] = 1,
      ["stone-furnace"] = 1,
      ["wood"] = 1
    }, "fresh-test-marker"
  end
  return nil, "Freeplay get_created_items is unavailable"
end

mission_api.inventory_manifest_hash = function(items)
  local parts = {}
  for _, name in ipairs(sorted_keys(items or {})) do
    table.insert(
      parts,
      tostring(name) .. "=" ..
        tostring(math.floor(tonumber(items[name]) or 0))
    )
  end
  return mission_api.stable_text_hash(table.concat(parts, "|"))
end

mission_api.inventory_insertable_count = function(inventory, name)
  local ok, count = pcall(function()
    return inventory.get_insertable_count({name = name})
  end)
  if not ok then
    ok, count = pcall(function()
      return inventory.get_insertable_count(name)
    end)
  end
  return ok and (tonumber(count) or 0) or 0
end

mission_api.atomic_control_transfer = function(source, destination, items)
  local destination_inventory = destination.get_main_inventory()
  if destination_inventory == nil or not destination_inventory.valid then
    return false, "bootstrap worker has no main inventory"
  end
  for name, count in pairs(items or {}) do
    count = math.max(0, math.floor(tonumber(count) or 0))
    if source.get_item_count(name) < count then
      return false, "source inventory is missing " ..
        tostring(count - source.get_item_count(name)) .. " " .. name
    end
    if mission_api.inventory_insertable_count(
      destination_inventory,
      name
    ) < count then
      return false, "bootstrap worker needs space for " ..
        tostring(count) .. " " .. name
    end
  end
  local transferred = {}
  for _, name in ipairs(sorted_keys(items or {})) do
    local count = math.max(
      0,
      math.floor(tonumber(items[name]) or 0)
    )
    if count > 0 then
      local removed = source.remove_item({name = name, count = count})
      if removed ~= count then
        for _, value in ipairs(transferred) do
          destination.remove_item({
            name = value.name,
            count = value.count
          })
          source.insert({
            name = value.name,
            count = value.count
          })
        end
        if removed > 0 then
          source.insert({name = name, count = removed})
        end
        return false, "bootstrap inventory removal was partial and rolled back"
      end
      local inserted = destination.insert({
        name = name,
        count = count
      })
      if inserted ~= count then
        if inserted > 0 then
          destination.remove_item({name = name, count = inserted})
        end
        source.insert({name = name, count = count})
        for _, value in ipairs(transferred) do
          destination.remove_item({
            name = value.name,
            count = value.count
          })
          source.insert({
            name = value.name,
            count = value.count
          })
        end
        return false, "bootstrap inventory insertion was partial and rolled back"
      end
      table.insert(transferred, {name = name, count = count})
    end
  end
  return true, nil
end

mission_api.insert_bootstrap_contract = function(worker, items)
  local inventory = worker.get_main_inventory()
  if inventory == nil or not inventory.valid then
    return false, "bootstrap worker has no main inventory"
  end
  for name, count in pairs(items or {}) do
    if mission_api.inventory_insertable_count(inventory, name) <
      (tonumber(count) or 0) then
      return false, "bootstrap worker cannot hold the Freeplay contract"
    end
  end
  local inserted_items = {}
  for _, name in ipairs(sorted_keys(items or {})) do
    local count = math.max(
      0,
      math.floor(tonumber(items[name]) or 0)
    )
    local inserted = inventory.insert({name = name, count = count})
    if inserted ~= count then
      if inserted > 0 then
        inventory.remove({name = name, count = inserted})
      end
      for _, value in ipairs(inserted_items) do
        inventory.remove({
          name = value.name,
          count = value.count
        })
      end
      return false, "headless Freeplay inventory insertion was partial"
    end
    table.insert(inserted_items, {name = name, count = count})
  end
  return true, nil
end

mission_api.spawn_bootstrap_worker = function(
  state,
  owner_player,
  force,
  surface,
  origin
)
  local spawn_position = surface.find_non_colliding_position(
    "character",
    origin,
    16,
    0.5,
    true
  )
  if spawn_position == nil then
    return nil, nil, "no physical bootstrap-worker spawn is available"
  end
  local worker = surface.create_entity({
    name = "character",
    position = spawn_position,
    force = force,
    raise_built = true
  })
  if worker == nil or not worker.valid then
    return nil, nil, "could not create the physical bootstrap worker"
  end
  local worker_id = "fc-worker-" .. tostring(owner_player) .. "-" ..
    tostring(state.next_worker_sequence)
  state.next_worker_sequence = state.next_worker_sequence + 1
  local record = {
    id = worker_id,
    unit_number = worker.unit_number,
    name = "character",
    owner_player = owner_player,
    force = force.name,
    surface = surface.name,
    position = position_to_table(worker.position),
    status = "idle",
    current_task = nil,
    current_package = nil,
    destination = nil,
    path = {},
    path_index = 1,
    repath_count = 0,
    last_progress_tick = game.tick,
    last_position = position_to_table(worker.position),
    bootstrap_role = "primary"
  }
  state_repository.store_worker(record)
  force.add_chart_tag(surface, {
    position = worker.position,
    text = "Bootstrap worker " .. worker_id,
    icon = {type = "virtual", name = "signal-info"}
  })
  return record, worker, nil
end

mission_api.bootstrap_grant = function(
  state,
  mission_id,
  player_index,
  force_name,
  surface_name
)
  local mission = state.missions[mission_id]
  local grant = state.mission_grants[mission_id]
  if mission == nil or grant == nil or grant.status ~= "active" then
    return nil, nil, "bootstrap requires an active mission grant"
  end
  if grant.envelope_hash ~= mission_api.envelope_hash(mission) then
    return nil, nil, "bootstrap mission grant is stale"
  end
  if mission_api.owner(mission) ~= player_index then
    return nil, nil, "bootstrap owner does not match the mission"
  end
  if mission_api.force(mission) ~= force_name then
    return nil, nil, "bootstrap force does not match the mission"
  end
  local envelope = mission.envelope or {}
  if not mission_api.value_in_list(
    envelope.approved_surfaces,
    surface_name
  ) then
    return nil, nil, "bootstrap surface is outside the mission envelope"
  end
  for _, required_action in ipairs({
    "construction",
    "configuration",
    "gathering",
    "hand-crafting"
  }) do
    if not mission_api.value_in_list(
      envelope.allowed_actions,
      required_action
    ) then
      return nil, nil, required_action ..
        " is outside the bootstrap mission envelope"
    end
  end
  return mission, grant, nil
end

mission_api.refresh_bootstrap_state = function(bootstrap)
  if bootstrap == nil then
    return nil
  end
  bootstrap.clear_wrecks = bootstrap.clear_wrecks == true
  local state = ensure_storage()
  local primary_id = tostring(
    (bootstrap.worker_ids or {})[1] or ""
  )
  local record = state.workers[primary_id]
  local worker = record and resolve_entity(record, "character") or nil
  if worker ~= nil and worker.valid then
    bootstrap.worker_state = {
      id = primary_id,
      unit_number = worker.unit_number,
      status = record.status,
      position = position_to_table(worker.position),
      inventory = inventory_to_table(worker.get_main_inventory()),
      current_task = record.current_task,
      current_package = record.current_package
    }
    bootstrap.inventory_ledger =
      bootstrap.inventory_ledger or {}
    bootstrap.inventory_ledger.current =
      inventory_to_table(worker.get_main_inventory())
  end
  bootstrap.updated_tick = game.tick
  return bootstrap
end

mission_api.bridge_bootstrap_start = function(payload)
  local state = ensure_storage()
  local player_index = tonumber(payload.player_index) or 0
  local force = get_force(payload.force)
  local surface = get_surface(payload.surface)
  local mission_id = trim(payload.mission_id)
  if mission_id == "" then
    return {ok = false, error = "bootstrap_start requires mission_id"}
  end
  local mission, grant, grant_error = mission_api.bootstrap_grant(
    state,
    mission_id,
    player_index,
    force.name,
    surface.name
  )
  if mission == nil then
    return {ok = false, error = grant_error}
  end
  if trim(payload.envelope_hash) ~= grant.envelope_hash then
    return {ok = false, error = "bootstrap_start envelope hash is stale"}
  end
  local key = mission_api.bootstrap_state_key(
    player_index,
    force.name,
    surface.name
  )
  if state.bootstrap_states[key] ~= nil then
    if payload.clear_wrecks ~= nil then
      state.bootstrap_states[key].clear_wrecks =
        payload.clear_wrecks == true
    end
    return {
      ok = true,
      bootstrap_state = mission_api.refresh_bootstrap_state(
        state.bootstrap_states[key]
      ),
      duplicate = true
    }
  end

  local created_items, contract_source =
    mission_api.freeplay_created_items()
  if created_items == nil then
    return {ok = false, error = contract_source}
  end
  local player = find_player(player_index)
  local marker_start = player == nil and
    mission_api.fresh_test_marker_enabled()
  if player == nil and not marker_start then
    return {
      ok = false,
      error = "a connected owner is required outside the fresh test marker"
    }
  end
  local origin = player and player.valid and player.position or
    table_to_position(payload.origin) or {x = 0, y = 0}
  if player ~= nil and player.valid and (
    player.force.name ~= force.name or
    player.surface.name ~= surface.name
  ) then
    return {ok = false, error = "bootstrap owner is on another force or surface"}
  end
  local record, worker, worker_error =
    mission_api.spawn_bootstrap_worker(
      state,
      player_index,
      force,
      surface,
      origin
    )
  if worker == nil then
    return {ok = false, error = worker_error}
  end
  local transferred
  local transfer_error
  if marker_start then
    transferred, transfer_error =
      mission_api.insert_bootstrap_contract(worker, created_items)
  else
    transferred, transfer_error =
      mission_api.atomic_control_transfer(
        player,
        worker,
        created_items
      )
  end
  if not transferred then
    state_repository.remove_worker(record.id)
    worker.destroy({raise_destroy = true})
    return {ok = false, error = transfer_error}
  end

  local total_items = 0
  for _, count in pairs(created_items) do
    total_items = total_items + (tonumber(count) or 0)
  end
  local profile = mission_api.world_profile_summary(force, surface)
  local bootstrap = {
    id = "fc-bootstrap-" .. tostring(player_index) .. "-" ..
      tostring(surface.index),
    owner_player = player_index,
    force = force.name,
    surface = surface.name,
    origin = position_to_table(origin),
    world_profile_fingerprint = profile.profile_fingerprint,
    status = "surveying",
    stage = "survey",
    mode = marker_start and "headless-marker" or "joined",
    mission_id = mission_id,
    mission_envelope_hash = grant.envelope_hash,
    active_plan_id = "",
    initial_inventory = created_items,
    inventory_manifest_hash =
      mission_api.inventory_manifest_hash(created_items),
    inventory_ledger = {
      initial = created_items,
      current = inventory_to_table(worker.get_main_inventory()),
      produced = {},
      consumed = {},
      reserved = {}
    },
    selected_patch_ids = {},
    selected_site = {},
    survey_queue = {},
    depot_unit_number = 0,
    depot = {},
    worker_ids = {record.id},
    worker_state = {},
    blocker = "",
    phase_checkpoints = {start = game.tick},
    checkpoint = {
      phase = "survey",
      tick = game.tick,
      completed_action_count = 0
    },
    action_progress = {
      {
        action_id = "bootstrap-inventory-handoff",
        action_type = "transfer_inventory",
        status = "complete",
        expected_amount = total_items,
        completed_amount = total_items,
        started_tick = game.tick,
        updated_tick = game.tick,
        details = {contract_source = contract_source}
      }
    },
    verification_state = {},
    measured_rates = {},
    craft_trigger_progress = {},
    started_tick = game.tick,
    updated_tick = game.tick,
    synthetic_start = marker_start,
    clear_wrecks = payload.clear_wrecks == true
  }
  record.bootstrap_id = bootstrap.id
  state.bootstrap_states[key] = bootstrap
  mission.bootstrap_id = bootstrap.id
  mission.status = "active"
  mission.blocker = ""
  mission_api.refresh_bootstrap_state(bootstrap)
  add_event("bootstrap_started", {
    bootstrap_id = bootstrap.id,
    mission_id = mission_id,
    envelope_hash = grant.envelope_hash,
    player_index = player_index,
    force = force.name,
    surface = surface.name,
    worker_id = record.id,
    inventory_manifest_hash = bootstrap.inventory_manifest_hash,
    clear_wrecks = bootstrap.clear_wrecks,
    contract_source = contract_source,
    mode = bootstrap.mode
  })
  return {ok = true, bootstrap_state = bootstrap}
end

mission_api.bridge_bootstrap_status = function(payload)
  local key = mission_api.bootstrap_state_key(
    tonumber(payload.player_index) or 0,
    trim(payload.force),
    trim(payload.surface)
  )
  return {
    ok = true,
    bootstrap_state = mission_api.refresh_bootstrap_state(
      ensure_storage().bootstrap_states[key]
    )
  }
end

mission_api.bridge_bootstrap_finalize = function(payload)
  local state = ensure_storage()
  local player_index = tonumber(payload.player_index) or 0
  local force = get_force(payload.force)
  local surface = get_surface(payload.surface)
  local key = mission_api.bootstrap_state_key(
    player_index,
    force.name,
    surface.name
  )
  local bootstrap = state.bootstrap_states[key]
  if bootstrap == nil then
    return {ok = false, error = "bootstrap state was not found"}
  end
  if trim(payload.bootstrap_id) ~= tostring(bootstrap.id or "") then
    return {ok = false, error = "bootstrap finalize ID does not match"}
  end
  if bootstrap.status == "complete" then
    return {
      ok = true,
      status = "complete",
      duplicate = true,
      bootstrap_state =
        mission_api.refresh_bootstrap_state(bootstrap)
    }
  end
  if bootstrap.status == "cancelled" then
    return {ok = false, error = "cancelled bootstrap cannot be finalized"}
  end
  local mission_id = trim(payload.mission_id)
  if mission_id == "" or mission_id ~= tostring(bootstrap.mission_id or "") then
    return {ok = false, error = "bootstrap finalize mission does not match"}
  end
  local mission, grant, grant_error = mission_api.bootstrap_grant(
    state,
    mission_id,
    player_index,
    force.name,
    surface.name
  )
  if mission == nil then
    return {ok = false, error = grant_error}
  end
  if trim(payload.envelope_hash) ~= tostring(grant.envelope_hash or "") or
    trim(payload.envelope_hash) ~=
      tostring(bootstrap.mission_envelope_hash or "") then
    return {ok = false, error = "bootstrap finalize envelope hash is stale"}
  end
  if tostring(mission.status or "") ~= "complete" then
    return {
      ok = false,
      error = "bootstrap mission is not complete"
    }
  end
  local depot_position = table_to_position(
    (bootstrap.depot or {}).position
  )
  local depot = depot_position and
    mission_api.approved_entity_by_unit_number(
      surface,
      tonumber(bootstrap.depot_unit_number),
      trim((bootstrap.depot or {}).entity),
      depot_position
    ) or nil
  if depot == nil or not depot.valid or depot.force.name ~= force.name then
    return {ok = false, error = "bootstrap depot is missing"}
  end

  local measured_rates = {}
  for _, task in pairs(state.executions or {}) do
    if tostring(task.mission_id or "") == mission_id then
      if tostring(task.status or "") ~= "complete" then
        return {
          ok = false,
          error = "bootstrap mission task is not complete: " ..
            tostring(task.id or "")
        }
      end
      for item, rate in pairs(
        (task.verification_state or {}).measured_rates or {}
      ) do
        local name = tostring(item)
        measured_rates[name] = math.max(
          tonumber(measured_rates[name]) or 0,
          tonumber(rate) or 0
        )
      end
    end
  end
  for item, minimum in pairs(
    ((mission.spec or {}).completion_metrics or {})
  ) do
    local measured = tonumber(measured_rates[tostring(item)]) or 0
    if measured + 0.01 < (tonumber(minimum) or 0) then
      return {
        ok = false,
        error = string.format(
          "bootstrap rate is below contract: %s %.2f/%.2f per minute",
          tostring(item),
          measured,
          tonumber(minimum) or 0
        )
      }
    end
  end

  local build_action_ids = {}
  for _, plan_id in ipairs(mission.active_plan_ids or {}) do
    local plan = state.plans[tostring(plan_id)]
    for _, action in ipairs((plan and plan.actions) or {}) do
      if tostring(action.type or "") == "build" then
        build_action_ids[tostring(action.id or "")] = true
      end
    end
  end
  local contributing_workers = {}
  for _, committed in pairs(state.executed_actions or {}) do
    local task = state.executions[
      tostring(committed.execution_id or "")
    ]
    local worker_id = tostring(committed.worker_id or "")
    if task ~= nil and
      tostring(task.mission_id or "") == mission_id and
      build_action_ids[tostring(committed.action_id or "")] and
      worker_id ~= "" then
      contributing_workers[worker_id] = true
    end
  end
  local contributor_count = 0
  local contributor_ids = {}
  for worker_id in pairs(contributing_workers) do
    contributor_count = contributor_count + 1
    table.insert(contributor_ids, worker_id)
  end
  table.sort(contributor_ids)
  if contributor_count < 2 then
    return {
      ok = false,
      error = "bootstrap requires construction commits from two workers"
    }
  end

  bootstrap.status = "complete"
  bootstrap.stage = "plates"
  bootstrap.blocker = ""
  bootstrap.measured_rates = measured_rates
  bootstrap.verification_state = {
    status = "complete",
    completed_tick = game.tick,
    measured_rates = measured_rates,
    contributing_workers = contributor_ids
  }
  bootstrap.phase_checkpoints =
    bootstrap.phase_checkpoints or {}
  bootstrap.phase_checkpoints.plates = game.tick
  bootstrap.checkpoint = {
    phase = "plates",
    tick = game.tick,
    completed = true
  }
  bootstrap.completed_tick = game.tick
  bootstrap.updated_tick = game.tick
  mission_api.refresh_bootstrap_state(bootstrap)
  add_event("bootstrap_complete", {
    bootstrap_id = bootstrap.id,
    mission_id = mission_id,
    envelope_hash = grant.envelope_hash,
    measured_rates = measured_rates,
    contributing_workers = contributor_ids
  })
  return {
    ok = true,
    status = "complete",
    bootstrap_state = bootstrap
  }
end

mission_api.bridge_bootstrap_cancel = function(payload)
  local state = ensure_storage()
  local key = mission_api.bootstrap_state_key(
    tonumber(payload.player_index) or 0,
    trim(payload.force),
    trim(payload.surface)
  )
  local bootstrap = state.bootstrap_states[key]
  if bootstrap == nil then
    return {ok = false, error = "bootstrap state was not found"}
  end
  if trim(payload.bootstrap_id) ~= "" and
    trim(payload.bootstrap_id) ~= tostring(bootstrap.id) then
    return {ok = false, error = "bootstrap_cancel ID does not match"}
  end
  if bootstrap.status == "complete" then
    return {ok = false, error = "completed bootstrap cannot be cancelled"}
  end
  bootstrap.status = "cancelled"
  bootstrap.blocker = "Cancelled by the mission owner."
  bootstrap.cancelled_tick = game.tick
  bootstrap.updated_tick = game.tick
  for _, worker_id in ipairs(bootstrap.worker_ids or {}) do
    local record = state.workers[tostring(worker_id)]
    local worker = record and resolve_entity(record, "character") or nil
    if record ~= nil then
      record.status = "idle"
      record.current_task = nil
      record.current_package = nil
      record.destination = nil
      record.path = {}
      unindex_worker_movement(record)
    end
    if worker ~= nil and worker.valid then
      worker.walking_state = {
        walking = false,
        direction = defines.direction.north
      }
      pcall(function()
        worker.mining_state = {mining = false}
      end)
      pcall(function()
        while worker.crafting_queue_size > 0 do
          local queued = worker.crafting_queue[1]
          worker.cancel_crafting({
            index = 1,
            count = queued and queued.count or 1
          })
        end
      end)
    end
  end
  local mission = state.missions[tostring(bootstrap.mission_id or "")]
  if mission ~= nil and mission.status ~= "cancelled" then
    mission_api.cancel_record(
      mission,
      "companion service",
      tonumber(bootstrap.owner_player) or 0
    )
  end
  add_event("bootstrap_cancelled", {
    bootstrap_id = bootstrap.id,
    mission_id = bootstrap.mission_id,
    player_index = bootstrap.owner_player
  })
  return {
    ok = true,
    bootstrap_state = mission_api.refresh_bootstrap_state(bootstrap)
  }
end

mission_api.geometry_template_summaries = function()
  return {
    {
      id = "fluid-1-input-v1", version = 1,
      capability = "fluid-machine-cell", width = 7, height = 5,
      fingerprint = "a41f4b30ba9139cc4e632557490b69f8772c514748052bdb1e9129d17f031ce0"
    },
    {
      id = "fluid-2-input-v1", version = 1,
      capability = "fluid-machine-cell", width = 7, height = 5,
      fingerprint = "35aa3ab7bba2b2176f7528b86a90ca6bf1832cfe6f39d4f8e4750dbb37826824"
    },
    {
      id = "furnace-row-v1", version = 1,
      capability = "furnace-row", width = 17, height = 7,
      fingerprint = "6a26e88208189fa0be4cfa2af3df7ab69baf5e78ab3e6afba642013cdd0efa37"
    },
    {
      id = "solid-one-input-v1", version = 1,
      capability = "solid-machine-cell", width = 9, height = 7,
      fingerprint = "02cfc030f92d0088cd0c458f81fe71b8c9b9ac78f5e8c6ae4a037726b59829bd"
    },
    {
      id = "solid-three-input-v1", version = 1,
      capability = "solid-machine-cell", width = 9, height = 8,
      fingerprint = "81402d7c79f234697340cccc135c696b9fcda1a91847b9cf77620c54b05f2bf9"
    },
    {
      id = "solid-two-input-v1", version = 1,
      capability = "solid-machine-cell", width = 9, height = 8,
      fingerprint = "4bfc593bc824d8e130c97bb40d58708679ee70ba8b9a7919f82c7fddc11603cf"
    },
    {
      id = "starter-depot-v1", version = 1,
      capability = "starter-depot", width = 6, height = 2,
      fingerprint = "fd73056c0bee4c01df3790443f1edcfc59aef634c3a4549b48c9da730144e1be"
    },
    {
      id = "steam-one-boiler-two-engine-v1", version = 1,
      capability = "steam-power", width = 12, height = 9,
      fingerprint = "5b4bae143ae2a422abbdbe3f93b6d9aa370e18ae6df3ea959611fdd9d19e7502"
    }
  }
end

mission_api.bridge_template_catalog = function(payload)
  local templates = mission_api.geometry_template_summaries()
  local first, last, next_cursor = page_bounds(payload, #templates)
  local page = {}
  for index = first, last do
    table.insert(page, templates[index])
  end
  return {
    ok = true,
    manifest_schema = 1,
    manifest_hash =
      "8b98aebc67d0bf418f7498a268c24312cc7194431a6654880cca2e609b2fbfe1",
    templates = page,
    next_cursor = next_cursor
  }
end

mission_api.bridge_layout_quote = function(payload)
  local state = ensure_storage()
  local plan = state.plans[trim(payload.plan_id)]
  local contract = plan and plan.layout_contract or
    payload.layout_contract
  if type(contract) ~= "table" then
    return {ok = false, error = "layout contract was not found"}
  end
  local score = contract.score or {}
  local routes = contract.routes or {}
  local instances = contract.instances or {}
  if #instances > 1024 or #routes > 4096 then
    return {ok = false, error = "layout contract exceeds bounded quote limits"}
  end
  return {
    ok = true,
    layout_quote = {
      planner_version = tostring(
        contract.planner_version or
        (plan and plan.planner_version) or ""
      ),
      layout_schema = tonumber(contract.layout_schema) or 1,
      capability_fingerprint =
        tostring(contract.capability_fingerprint or ""),
      world_profile_fingerprint =
        tostring(contract.world_profile_fingerprint or ""),
      site_context_hash = tostring(contract.site_context_hash or ""),
      seed = tonumber(contract.seed) or 0,
      bounds = contract.bounds or {},
      production_core_bounds =
        contract.production_core_bounds or {},
      score = score,
      template_count = #instances,
      route_count = #routes,
      canonical_fingerprint =
        tostring(score.canonical_fingerprint or "")
    }
  }
end

