local _ENV = require("fc.runtime_environment")

mission_api.value_in_list = function(values, expected)
  for _, value in ipairs(values or {}) do
    if tostring(value) == tostring(expected) then
      return true
    end
  end
  return false
end

mission_api.summary = function(mission)
  return {
    id = mission.id,
    spec = mission.spec or {},
    envelope = mission.envelope or {},
    grant = mission.grant,
    stages = mission.stages or {},
    status = mission.status,
    current_stage_id = mission.current_stage_id or "",
    consumed_materials = mission.consumed_materials or {},
    consumed_power_kw = mission.consumed_power_kw or 0,
    consumed_area_tiles = mission.consumed_area_tiles or 0,
    input_allocations = mission.input_allocations or {},
    fluid_allocations = mission.fluid_allocations or {},
    active_plan_ids = mission.active_plan_ids or {},
    capability_fingerprint = mission.capability_fingerprint or "",
    blocker = mission.blocker or "",
    revision = mission.revision or 1,
    catalog_ledger = mission.catalog_ledger,
    architecture_quotes = mission.architecture_quotes or {},
    module_instances = mission.module_instances or {},
    rail_network_ids = mission.rail_network_ids or {},
    requested_architecture = mission.requested_architecture or "",
    research_plans = mission.research_plans or {},
    created_tick = mission.created_tick,
    approved_tick = mission.approved_tick
  }
end

mission_api.validate_shape = function(mission)
  if type(mission) ~= "table" then
    return false, "mission is required"
  end
  local spec = mission.spec
  local envelope = mission.envelope
  if type(spec) ~= "table" or trim(spec.id or mission.id) == "" then
    return false, "mission.spec.id is required"
  end
  local mission_id = tostring(spec.id or mission.id)
  if mission.id ~= nil and tostring(mission.id) ~= mission_id then
    return false, "mission.id must match mission.spec.id"
  end
  if type(envelope) ~= "table" or tostring(envelope.mission_id or "") ~= mission_id then
    return false, "mission envelope must bind the same mission ID"
  end
  if trim(envelope.envelope_hash) == "" then
    return false, "mission envelope hash is required"
  end
  local envelope_schema = tonumber(envelope.envelope_schema) or 1
  if envelope_schema < 1 or envelope_schema > 2 then
    return false, "unsupported mission envelope schema"
  end
  if envelope_schema >= 2 then
    local architectures = {
      ["hybrid-rail"] = true,
      ["rail-city-block"] = true,
      ["main-bus"] = true
    }
    local architecture = tostring(envelope.architecture or "")
    if not architectures[architecture] then
      return false, "schema-2 mission requires a resolved architecture"
    end
    local profile_hash = trim(envelope.catalog_profile_hash)
    if profile_hash == "" or
      profile_hash ~= trim(spec.catalog_profile_hash) then
      return false, "schema-2 mission catalog hash is not bound to its spec"
    end
    if tostring(spec.architecture or "") ~= architecture then
      return false, "schema-2 mission architecture is not bound to its spec"
    end
    if trim(envelope.research_closure_hash) == "" or
      trim(envelope.stock_targets_hash) == "" or
      trim(envelope.rail_standard) == "" then
      return false, "schema-2 mission is missing campaign contract hashes"
    end
    for template_id, version in pairs(
      envelope.module_template_versions or {}
    ) do
      if trim(template_id) == "" or (tonumber(version) or 0) <= 0 then
        return false, "schema-2 mission has an invalid module template version"
      end
    end
  end
  local owner = tonumber(spec.owner_player) or 0
  if owner <= 0 or tonumber(envelope.owner_player) ~= owner then
    return false, "mission envelope owner does not match the mission owner"
  end
  local force_name = tostring(spec.force or "player")
  if tostring(envelope.force or "") ~= force_name or game.forces[force_name] == nil then
    return false, "mission envelope force is invalid"
  end
  local surfaces = envelope.approved_surfaces or {}
  if #surfaces == 0 then
    return false, "mission envelope requires an approved surface"
  end
  local seen_surfaces = {}
  for _, surface_name in ipairs(surfaces) do
    surface_name = tostring(surface_name)
    if game.surfaces[surface_name] == nil then
      return false, "unknown mission surface: " .. surface_name
    end
    if seen_surfaces[surface_name] then
      return false, "mission surfaces must be unique"
    end
    seen_surfaces[surface_name] = true
  end
  if #surfaces > 1 and not envelope.allow_cross_surface then
    return false, "cross-surface mission work is not approved"
  end
  if #(envelope.expansion_zones or {}) == 0 then
    return false, "mission envelope requires at least one bounded expansion zone"
  end
  local zone_ids = {}
  for _, zone in ipairs(envelope.expansion_zones or {}) do
    local zone_id = trim(zone.id)
    local surface_name = tostring(zone.surface or "")
    local area = zone.area or zone
    local left = tonumber(area.left_top_x)
    local top = tonumber(area.left_top_y)
    local right = tonumber(area.right_bottom_x)
    local bottom = tonumber(area.right_bottom_y)
    if zone_id == "" or zone_ids[zone_id] then
      return false, "mission expansion-zone IDs must be nonempty and unique"
    end
    zone_ids[zone_id] = true
    if not seen_surfaces[surface_name] then
      return false, "mission expansion zone uses an unapproved surface"
    end
    if left == nil or top == nil or right == nil or bottom == nil or
      right <= left or bottom <= top then
      return false, "mission expansion zone " .. zone_id .. " has invalid bounds"
    end
  end
  local allowed_actions = {
    construction = true,
    configuration = true,
    gathering = true,
    ["hand-crafting"] = true,
    research = true,
    deconstruction = true,
    military = true
  }
  for _, action in ipairs(envelope.allowed_actions or {}) do
    if not allowed_actions[tostring(action)] then
      return false, "unknown mission action: " .. tostring(action)
    end
    if action == "deconstruction" and not envelope.allow_deconstruction then
      return false, "deconstruction action requires explicit envelope permission"
    end
    if action == "military" and not envelope.allow_military then
      return false, "military action requires explicit envelope permission"
    end
  end
  local tolerance = tonumber(envelope.tolerance) or 0.15
  if tolerance < 0 or tolerance > 0.15 then
    return false, "mission budget tolerance must be between 0 and 15 percent"
  end
  if (tonumber(envelope.power_budget_kw) or 0) < 0 or
    (tonumber(envelope.area_budget_tiles) or 0) < 0 then
    return false, "mission power and area budgets cannot be negative"
  end
  for item, count in pairs(envelope.material_budget or {}) do
    if prototypes.item[tostring(item)] == nil or (tonumber(count) or -1) < 0 then
      return false, "invalid mission material budget for " .. tostring(item)
    end
  end
  local stage_ids = {}
  for _, stage in ipairs(mission.stages or {}) do
    local stage_id = trim(stage.id)
    if stage_id == "" or stage_ids[stage_id] then
      return false, "mission stage IDs must be nonempty and unique"
    end
    stage_ids[stage_id] = true
    if tostring(stage.mission_id or mission_id) ~= mission_id then
      return false, "mission stage belongs to another mission: " .. stage_id
    end
  end
  return true, nil
end

mission_api.risk_rank = function(value)
  local ranks = {low = 1, medium = 2, high = 3, critical = 4}
  return ranks[string.lower(tostring(value or "low"))] or 99
end

mission_api.validate_subplan = function(plan, task)
  local state = ensure_storage()
  local mission_id = tostring(plan.mission_id or "")
  local mission = state.missions[mission_id]
  local grant = state.mission_grants[mission_id]
  if mission == nil or grant == nil or grant.status ~= "active" then
    return false, "mission subplan requires an active mission grant"
  end
  local envelope = mission.envelope or {}
  if grant.envelope_hash ~= mission_api.envelope_hash(mission) or
    tostring(plan.mission_envelope_hash or "") ~= grant.envelope_hash or
    tostring(task.mission_envelope_hash or "") ~= grant.envelope_hash then
    return false, "mission subplan does not match the approved envelope hash"
  end
  if tostring(task.mission_id or "") ~= mission_id or
    tostring(task.mission_stage_id or "") ~= tostring(plan.mission_stage_id or "") then
    return false, "mission task binding does not match its plan"
  end
  local stage = mission_api.stage_by_id(mission, plan.mission_stage_id)
  if stage == nil or stage.status == "complete" or stage.status == "cancelled" then
    return false, "mission subplan targets an unavailable stage"
  end
  if tonumber(plan.target_player) ~= mission_api.owner(mission) or
    tostring(plan.force or "") ~= mission_api.force(mission) then
    return false, "mission subplan owner or force does not match the mission"
  end
  if not mission_api.value_in_list(envelope.approved_surfaces, plan.surface) then
    return false, "mission subplan uses an unapproved surface"
  end
  if not mission_api.value_in_list(envelope.allowed_actions, "construction") then
    return false, "construction is outside this mission envelope"
  end
  if mission_api.risk_rank((plan.risk or {}).level) >
    mission_api.risk_rank(envelope.max_risk) then
    return false, "mission subplan exceeds the approved risk"
  end
  for _, action in ipairs(plan.actions or {}) do
    local action_type = tostring(action.type or "")
    local risk = tostring(action.risk or "low")
    if (action_type == "deconstruct" or action_type == "mine") and
      not envelope.allow_deconstruction then
      return false, "mission subplan contains unapproved deconstruction"
    end
    if (
      action_type == "register_input" or
      action_type == "register_fluid" or
      action_type == "register_supply" or
      action_type == "set_direction" or
      action_type == "set_station_name" or
      action_type == "fuel_train" or
      action_type == "configure_train"
    ) and
      not mission_api.value_in_list(envelope.allowed_actions, "configuration") then
      return false, "mission subplan contains unapproved configuration"
    end
    if action_type == "gather_resource" and
      not mission_api.value_in_list(envelope.allowed_actions, "gathering") then
      return false, "mission subplan contains unapproved gathering"
    end
    if (
      action_type == "survey_sector" or
      action_type == "mine_entity" or
      action_type == "move_to"
    ) and
      not mission_api.value_in_list(
        envelope.allowed_actions,
        "gathering"
      ) then
      return false, "mission subplan contains unapproved bootstrap gathering"
    end
    if action_type == "hand_craft" and
      not mission_api.value_in_list(
        envelope.allowed_actions,
        "hand-crafting"
      ) then
      return false, "mission subplan contains unapproved hand crafting"
    end
    if action_type == "transfer_inventory" and
      not mission_api.value_in_list(
        envelope.allowed_actions,
        "configuration"
      ) then
      return false, "mission subplan contains an unapproved inventory transfer"
    end
    if mission_api.risk_rank(risk) > mission_api.risk_rank(envelope.max_risk) then
      return false, "mission subplan action exceeds the approved risk"
    end
  end

  for _, allocation in ipairs(plan.input_allocations or {}) do
    local endpoint_id = tostring(allocation.endpoint_id or "")
    local endpoint = state.input_endpoints[endpoint_id]
    local requested = tonumber(allocation.allocated_rate_per_minute) or 0
    if endpoint == nil then
      return false, "mission input allocation references missing endpoint " ..
        endpoint_id
    end
    if tostring(endpoint.item or "") ~= tostring(allocation.item or "") then
      return false, "mission input allocation item changed for " .. endpoint_id
    end
    if requested < 0 then
      return false, "mission input allocation rate cannot be negative"
    end
    local used = 0
    for allocation_plan_id, rate in pairs(
      state.input_rate_allocations[endpoint_id] or {}
    ) do
      if tostring(allocation_plan_id) ~= tostring(plan.id) then
        used = used + (tonumber(rate) or 0)
      end
    end
    local capacity = math.min(
      120,
      math.max(0, tonumber(endpoint.rate_per_minute) or 0)
    )
    if used + requested > capacity + 0.000001 then
      return false, "mission input capacity exceeded for " .. endpoint_id ..
        ": requested " .. tostring(requested) .. ", available " ..
        tostring(math.max(0, capacity - used)) .. "/min"
    end
  end
  for _, allocation in ipairs(plan.fluid_allocations or {}) do
    local endpoint_id = tostring(allocation.endpoint_id or "")
    local endpoint = state.fluid_endpoints[endpoint_id]
    local requested = tonumber(allocation.allocated_rate_per_minute) or 0
    if endpoint == nil then
      return false,
        "mission fluid allocation references missing endpoint " ..
        endpoint_id
    end
    if tostring(endpoint.fluid or "") ~=
      tostring(allocation.fluid or "") then
      return false,
        "mission fluid allocation changed for " .. endpoint_id
    end
    if requested < 0 then
      return false, "mission fluid allocation rate cannot be negative"
    end
    local used = 0
    for allocation_plan_id, rate in pairs(
      state.fluid_rate_allocations[endpoint_id] or {}
    ) do
      if tostring(allocation_plan_id) ~= tostring(plan.id) then
        used = used + (tonumber(rate) or 0)
      end
    end
    local capacity = math.max(
      0,
      tonumber(endpoint.rate_per_minute) or 0
    )
    if used + requested > capacity + 0.000001 then
      return false,
        "mission fluid capacity exceeded for " .. endpoint_id ..
        ": requested " .. tostring(requested) .. ", available " ..
        tostring(math.max(0, capacity - used)) .. "/min"
    end
  end

  local quote = plan.mission_quote or {}
  if (tonumber(envelope.envelope_schema) or 1) >= 2 then
    if tostring(quote.architecture or "") ~=
      tostring(envelope.architecture or "") then
      return false, "mission plan architecture does not match its envelope"
    end
    if trim(quote.catalog_profile_hash) ~=
      trim(envelope.catalog_profile_hash) then
      return false, "mission plan catalog profile does not match its envelope"
    end
    if trim(quote.stock_targets_hash) ~=
      trim(envelope.stock_targets_hash) then
      return false, "mission plan stock targets do not match its envelope"
    end
  end
  local quote_materials = quote.materials or quote.material_quote or {}
  for item, required in pairs(plan.required_items or {}) do
    if tonumber(quote_materials[item]) ~= tonumber(required) then
      return false, "mission material quote does not bind " .. tostring(item)
    end
  end
  for item, quoted in pairs(quote_materials) do
    if tonumber((plan.required_items or {})[item]) ~= tonumber(quoted) then
      return false, "mission material quote contains an unplanned item " .. tostring(item)
    end
  end
  local tolerance = tonumber(envelope.tolerance) or 0.15
  for item, required in pairs(plan.required_items or {}) do
    local budget = tonumber((envelope.material_budget or {})[item]) or 0
    local consumed = tonumber((mission.consumed_materials or {})[item]) or 0
    if budget <= 0 or consumed + tonumber(required) > budget * (1 + tolerance) then
      return false, "mission material budget exceeded for " .. tostring(item)
    end
  end
  local quoted_power = tonumber(quote.power_kw) or 0
  local power_budget = tonumber(envelope.power_budget_kw) or 0
  if quoted_power < 0 or
    (quoted_power > 0 and (
      power_budget <= 0 or
      (tonumber(mission.consumed_power_kw) or 0) + quoted_power >
        power_budget * (1 + tolerance)
    )) then
    return false, "mission power budget exceeded"
  end

  local minimum_x
  local minimum_y
  local maximum_x
  local maximum_y
  for _, preview in ipairs(plan.entity_ghosts or plan.entity_previews or {}) do
    local position = table_to_position(preview.position)
    if position ~= nil then
      minimum_x = minimum_x and math.min(minimum_x, position.x) or position.x
      minimum_y = minimum_y and math.min(minimum_y, position.y) or position.y
      maximum_x = maximum_x and math.max(maximum_x, position.x) or position.x
      maximum_y = maximum_y and math.max(maximum_y, position.y) or position.y
      local inside_zone = false
      for _, zone in ipairs(envelope.expansion_zones or {}) do
        local area = zone.area or zone
        if tostring(zone.surface or "") == tostring(plan.surface) and
          position.x >= tonumber(area.left_top_x) and
          position.y >= tonumber(area.left_top_y) and
          position.x <= tonumber(area.right_bottom_x) and
          position.y <= tonumber(area.right_bottom_y) then
          inside_zone = true
          break
        end
      end
      if not inside_zone then
        return false, "mission subplan position lies outside approved expansion zones"
      end
    end
  end
  local actual_area = 0
  if minimum_x ~= nil then
    actual_area = (maximum_x - minimum_x + 1) * (maximum_y - minimum_y + 1)
  end
  local quoted_area = tonumber(quote.area_tiles) or 0
  if quoted_area + 0.001 < actual_area then
    return false, "mission area quote is smaller than the compiled footprint"
  end
  local area_budget = tonumber(envelope.area_budget_tiles) or 0
  if quoted_area < 0 or
    (quoted_area > 0 and (
      area_budget <= 0 or
      (tonumber(mission.consumed_area_tiles) or 0) + quoted_area >
        area_budget * (1 + tolerance)
    )) then
    return false, "mission area budget exceeded"
  end
  return true, nil, {
    mission = mission,
    stage = stage,
    quote_materials = quote_materials,
    quoted_power = quoted_power,
    quoted_area = quoted_area
  }
end

mission_api.commit_subplan = function(context, plan, task)
  local state = ensure_storage()
  local mission = context.mission
  local stage = context.stage
  mission.consumed_materials = mission.consumed_materials or {}
  for item, count in pairs(context.quote_materials or {}) do
    mission.consumed_materials[item] =
      (tonumber(mission.consumed_materials[item]) or 0) + tonumber(count)
  end
  mission.consumed_power_kw =
    (tonumber(mission.consumed_power_kw) or 0) + context.quoted_power
  mission.consumed_area_tiles =
    (tonumber(mission.consumed_area_tiles) or 0) + context.quoted_area
  mission.input_allocations = mission.input_allocations or {}
  for _, allocation in ipairs(plan.input_allocations or {}) do
    local endpoint_id = tostring(allocation.endpoint_id or "")
    local rate = tonumber(allocation.allocated_rate_per_minute) or 0
    if endpoint_id ~= "" and rate > 0 then
      state.input_rate_allocations[endpoint_id] =
        state.input_rate_allocations[endpoint_id] or {}
      state.input_rate_allocations[endpoint_id][tostring(plan.id)] = rate
      mission.input_allocations[endpoint_id] =
        (tonumber(mission.input_allocations[endpoint_id]) or 0) + rate
    end
  end
  mission.fluid_allocations = mission.fluid_allocations or {}
  for _, allocation in ipairs(plan.fluid_allocations or {}) do
    local endpoint_id = tostring(allocation.endpoint_id or "")
    local rate = tonumber(allocation.allocated_rate_per_minute) or 0
    if endpoint_id ~= "" and rate > 0 then
      state.fluid_rate_allocations[endpoint_id] =
        state.fluid_rate_allocations[endpoint_id] or {}
      state.fluid_rate_allocations[endpoint_id][tostring(plan.id)] = rate
      mission.fluid_allocations[endpoint_id] =
        (tonumber(mission.fluid_allocations[endpoint_id]) or 0) + rate
    end
  end
  for _, instance in ipairs((plan.mission_quote or {}).module_instances or {}) do
    local instance_id = trim(instance.id)
    if instance_id ~= "" then
      state.module_instances[instance_id] = instance
      mission.module_instances = mission.module_instances or {}
      local found = false
      for index, existing in ipairs(mission.module_instances) do
        if tostring(existing.id or "") == instance_id then
          mission.module_instances[index] = instance
          found = true
          break
        end
      end
      if not found then
        table.insert(mission.module_instances, instance)
      end
    end
  end
  local rail_network = (plan.mission_quote or {}).rail_network
  if type(rail_network) == "table" and trim(rail_network.id) ~= "" then
    local network_id = tostring(rail_network.id)
    state.rail_networks[network_id] = rail_network
    mission.rail_network_ids = mission.rail_network_ids or {}
    if not mission_api.value_in_list(mission.rail_network_ids, network_id) then
      table.insert(mission.rail_network_ids, network_id)
    end
  end
  if not mission_api.value_in_list(mission.active_plan_ids, plan.id) then
    table.insert(mission.active_plan_ids, plan.id)
  end
  stage.plan_ids = stage.plan_ids or {}
  if not mission_api.value_in_list(stage.plan_ids, plan.id) then
    table.insert(stage.plan_ids, plan.id)
  end
  stage.status = "executing"
  stage.strategy_id = tostring((plan.mission_quote or {}).strategy_id or "")
  stage.capability_fingerprint =
    tostring((plan.mission_quote or {}).capability_fingerprint or "")
  mission.current_stage_id = stage.id
  mission.status = "active"
  mission.blocker = ""
  plan.approved_by = "mission:" .. mission.id
  plan.approved_tick = game.tick
  task.approved_by = plan.approved_by
  task.approved_tick = game.tick
end

mission_api.bridge_stage = function(payload)
  local state = ensure_storage()
  local mission = payload.mission
  local ok, error_message = mission_api.validate_shape(mission)
  if not ok then
    return {ok = false, error = error_message}
  end
  local mission_id = tostring(mission.spec.id)
  local envelope_hash = trim(mission.envelope.envelope_hash)
  local existing = state.missions[mission_id]
  if existing ~= nil then
    if mission_api.envelope_hash(existing) == envelope_hash and
      tonumber(existing.revision or 1) == tonumber(mission.revision or 1) then
      return {ok = true, mission = mission_api.summary(existing), duplicate = true}
    end
    local grant = state.mission_grants[mission_id]
    if grant ~= nil and grant.status == "active" then
      return {
        ok = false,
        error = "an approved mission envelope is immutable; cancel it before staging another revision"
      }
    end
  end
  mission.id = mission_id
  mission.status = "awaiting_approval"
  mission.grant = nil
  mission.current_stage_id = mission.current_stage_id or ""
  mission.consumed_materials = mission.consumed_materials or {}
  mission.consumed_power_kw = tonumber(mission.consumed_power_kw) or 0
  mission.consumed_area_tiles = tonumber(mission.consumed_area_tiles) or 0
  mission.active_plan_ids = mission.active_plan_ids or {}
  mission.input_allocations = mission.input_allocations or {}
  mission.fluid_allocations = mission.fluid_allocations or {}
  mission.catalog_ledger = mission.catalog_ledger or nil
  mission.architecture_quotes = mission.architecture_quotes or {}
  mission.module_instances = mission.module_instances or {}
  mission.rail_network_ids = mission.rail_network_ids or {}
  mission.requested_architecture = ""
  mission.capability_fingerprint = mission.capability_fingerprint or ""
  mission.blocker = ""
  mission.revision = tonumber(mission.revision) or 1
  mission.research_plans = mission.research_plans or payload.research_plans or {}
  if payload.catalog_profile ~= nil then
    local profile_hash = trim(payload.catalog_profile.manifest_hash)
    if profile_hash == "" then
      return {ok = false, error = "catalog profile manifest hash is required"}
    end
    state.catalog_profiles[profile_hash] = payload.catalog_profile
  end
  for _, template in ipairs(payload.module_templates or {}) do
    if trim(template.id) == "" then
      return {ok = false, error = "module template ID is required"}
    end
    state.module_templates[tostring(template.id)] = template
  end
  if mission.catalog_ledger ~= nil then
    state.catalog_ledgers[mission_id] = mission.catalog_ledger
  end
  state.architecture_quotes[mission_id] = mission.architecture_quotes
  for _, instance in ipairs(mission.module_instances) do
    if trim(instance.id) ~= "" then
      state.module_instances[tostring(instance.id)] = instance
    end
  end
  mission.created_tick = game.tick
  for _, stage in ipairs(mission.stages or {}) do
    stage.mission_id = mission_id
    stage.status = stage.status or "pending"
    stage.dependencies = stage.dependencies or {}
    stage.required_capabilities = stage.required_capabilities or {}
    stage.plan_ids = stage.plan_ids or {}
    stage.blockers = stage.blockers or {}
  end
  state.missions[mission_id] = mission
  add_event("mission_pending_approval", {
    mission_id = mission_id,
    envelope_hash = envelope_hash,
    player_index = mission_api.owner(mission),
    title = mission.spec.title,
    objective = mission.spec.objective
  })
  print_to_player(
    find_player(mission_api.owner(mission)),
    "Companion drafted mission " .. mission_id .. ": " ..
      tostring(mission.spec.title or mission.spec.objective) ..
      ". Review its envelope in the Missions panel before approval."
  )
  return {ok = true, status = "awaiting_approval", mission = mission_api.summary(mission)}
end

mission_api.bridge_list = function(payload)
  local state = ensure_storage()
  local filtered = {}
  for mission_id, mission in pairs(state.missions) do
    local owner = tonumber(payload.player_index)
    local force_name = trim(payload.force)
    local status = trim(payload.status)
    local requested_id = trim(payload.mission_id)
    local active_only = payload.active_only == true
    local terminal = mission.status == "complete" or
      mission.status == "cancelled"
    if (requested_id == "" or requested_id == mission_id) and
      (not active_only or not terminal) and
      (owner == nil or owner == 0 or mission_api.owner(mission) == owner) and
      (force_name == "" or mission_api.force(mission) == force_name) and
      (status == "" or mission.status == status) then
      filtered[mission_id] = mission
    end
  end
  local keys = sorted_keys(filtered)
  local first, last, next_cursor = page_bounds(payload, #keys)
  local result = {}
  for index = first, last do
    table.insert(result, mission_api.summary(filtered[keys[index]]))
  end
  return {ok = true, missions = result, next_cursor = next_cursor}
end

mission_api.bridge_approve = function(payload)
  local mission_id = tostring(payload.mission_id or "")
  local mission = ensure_storage().missions[mission_id]
  if mission == nil then
    return {ok = false, error = "mission not found"}
  end
  local grant = ensure_storage().mission_grants[mission_id]
  if grant == nil or grant.status ~= "active" then
    return {
      ok = false,
      error = "mission approval must be granted by its owner or an administrator in game"
    }
  end
  if trim(payload.envelope_hash) ~= grant.envelope_hash then
    return {ok = false, error = "mission grant does not match the requested envelope hash"}
  end
  return {ok = true, mission = mission_api.summary(mission), grant = grant}
end

mission_api.bridge_cancel = function(payload)
  local mission_id = tostring(payload.mission_id or "")
  local mission = ensure_storage().missions[mission_id]
  if mission == nil then
    return {ok = false, error = "mission not found"}
  end
  local owner = tonumber(payload.player_index) or mission_api.owner(mission)
  if owner ~= mission_api.owner(mission) and not payload.admin_override then
    return {ok = false, error = "only the mission owner or an administrator may cancel it"}
  end
  mission_api.cancel_record(mission, "companion service", owner)
  return {ok = true, mission = mission_api.summary(mission)}
end

mission_api.current_research_queue = function(force)
  local result = {}
  for _, technology in pairs(force.research_queue or {}) do
    table.insert(result, technology.name)
  end
  return result
end

mission_api.research_scope = function(mission, stage)
  local allowed = {}
  for _, name in ipairs(stage and stage.required_capabilities or {}) do
    allowed[tostring(name)] = true
  end
  local constraints = mission.spec and mission.spec.constraints or {}
  for _, name in ipairs(constraints.allowed_technologies or {}) do
    allowed[tostring(name)] = true
  end
  return allowed
end

mission_api.bridge_queue_research = function(payload)
  local state = ensure_storage()
  local mission_id = tostring(payload.mission_id or "")
  local mission = state.missions[mission_id]
  local grant = state.mission_grants[mission_id]
  if mission == nil or grant == nil or grant.status ~= "active" or
    grant.envelope_hash ~= mission_api.envelope_hash(mission) then
    return {ok = false, error = "an active matching mission grant is required"}
  end
  if not mission_api.value_in_list(mission.envelope.allowed_actions, "research") then
    return {ok = false, error = "research is outside this mission envelope"}
  end
  local force = get_force(mission_api.force(mission))
  local capabilities = mission_api.capability_snapshot(force)
  if trim(payload.capability_fingerprint) ~= capabilities.fingerprint then
    return {ok = false, error = "capabilities changed; recompute the research plan"}
  end
  local research_plan = payload.research_plan
  if type(research_plan) ~= "table" or trim(research_plan.id) == "" then
    return {ok = false, error = "research_plan.id is required"}
  end
  if tostring(research_plan.mission_id or "") ~= mission_id then
    return {ok = false, error = "research plan belongs to another mission"}
  end
  local stage = mission_api.stage_by_id(
    mission,
    tostring(payload.stage_id or mission.current_stage_id or "")
  )
  if stage == nil or tostring(stage.kind or "") ~= "research" then
    return {ok = false, error = "the current mission stage is not a research stage"}
  end
  if trim(stage.research_plan_id) ~= "" and stage.research_plan_id ~= research_plan.id then
    return {ok = false, error = "research plan ID does not match the approved stage"}
  end
  local scope = mission_api.research_scope(mission, stage)
  local planned = {}
  local planned_order = {}
  for _, name in ipairs(research_plan.technologies or {}) do
    name = tostring(name)
    if planned[name] then
      return {ok = false, error = "research plan contains duplicate technology " .. name}
    end
    planned[name] = true
    table.insert(planned_order, name)
  end
  if #planned_order == 0 then
    for _, name in ipairs(stage.required_capabilities or {}) do
      local technology = force.technologies[tostring(name)]
      if technology == nil or not technology.valid or not technology.researched then
        return {
          ok = false,
          error = "empty research plan does not satisfy " .. tostring(name)
        }
      end
    end
    mission.research_plans[research_plan.id] = research_plan
    stage.research_plan_id = research_plan.id
    stage.status = "researching"
    mission.status = "active"
    mission.blocker = ""
    add_event("mission_research_queued", {
      mission_id = mission_id,
      stage_id = stage.id,
      research_plan_id = research_plan.id,
      technologies = {},
      capability_fingerprint = capabilities.fingerprint
    })
    return {
      ok = true,
      status = "already_researched",
      queued = {},
      existing_queue_preserved = mission_api.current_research_queue(force),
      mission = mission_api.summary(mission)
    }
  end
  local target_in_scope = false
  for name, _ in pairs(scope) do
    if planned[name] then
      target_in_scope = true
    end
  end
  if not target_in_scope then
    return {ok = false, error = "research plan does not advance an approved stage capability"}
  end

  local available = {}
  for name, technology in pairs(force.technologies) do
    if technology.researched then
      available[name] = true
    end
  end
  local existing_queue = mission_api.current_research_queue(force)
  for _, name in ipairs(existing_queue) do
    available[name] = true
  end
  for _, name in ipairs(planned_order) do
    local technology = force.technologies[name]
    if technology == nil or not technology.valid or not technology.enabled then
      return {ok = false, error = "technology is unavailable: " .. name}
    end
    local serialized = mission_api.serialize_technology(technology)
    if next(serialized.research_trigger or {}) ~= nil then
      return {
        ok = false,
        error = name .. " requires a world research trigger and cannot be queued"
      }
    end
    if serialized.military and not mission.envelope.allow_military then
      return {ok = false, error = "military research is outside this mission grant: " .. name}
    end
    for _, prerequisite in ipairs(serialized.prerequisites) do
      if not available[prerequisite] and not planned[prerequisite] then
        return {
          ok = false,
          error = name .. " is missing prerequisite " .. prerequisite
        }
      end
    end
    for _, prerequisite in ipairs(serialized.prerequisites) do
      if planned[prerequisite] and not available[prerequisite] then
        local prerequisite_index
        local technology_index
        for index, candidate in ipairs(planned_order) do
          if candidate == prerequisite then
            prerequisite_index = index
          elseif candidate == name then
            technology_index = index
          end
        end
        if prerequisite_index == nil or technology_index == nil or
          prerequisite_index >= technology_index then
          return {ok = false, error = "research plan is not in prerequisite order"}
        end
      end
    end
    available[name] = true
  end

  local queued = {}
  local existing = {}
  for _, name in ipairs(existing_queue) do
    existing[name] = true
  end
  for _, name in ipairs(planned_order) do
    local technology = force.technologies[name]
    if not technology.researched and not existing[name] then
      local ok_add, added = pcall(function()
        return force.add_research(name)
      end)
      if not ok_add or not added then
        return {ok = false, error = "Factorio rejected research queue append for " .. name}
      end
      existing[name] = true
      table.insert(queued, name)
      local action_key = grant.envelope_hash .. ":research:" .. name
      state.research_actions[action_key] = {
        mission_id = mission_id,
        stage_id = stage.id,
        research_plan_id = research_plan.id,
        technology = name,
        queued_tick = game.tick,
        capability_fingerprint = capabilities.fingerprint
      }
    end
  end
  mission.research_plans[research_plan.id] = research_plan
  stage.research_plan_id = research_plan.id
  stage.status = "researching"
  mission.status = "active"
  mission.blocker = ""
  add_event("mission_research_queued", {
    mission_id = mission_id,
    stage_id = stage.id,
    research_plan_id = research_plan.id,
    technologies = queued,
    capability_fingerprint = capabilities.fingerprint
  })
  return {
    ok = true,
    status = "queued",
    queued = queued,
    existing_queue_preserved = existing_queue,
    mission = mission_api.summary(mission)
  }
end

mission_api.stage_dependencies_complete = function(mission, stage)
  for _, dependency_id in ipairs(stage.dependencies or {}) do
    local dependency = mission_api.stage_by_id(mission, dependency_id)
    if dependency == nil or dependency.status ~= "complete" then
      return false
    end
  end
  return true
end

mission_api.stage_research_complete = function(force, research_plan)
  if research_plan == nil then
    return false
  end
  for _, name in ipairs(research_plan.technologies or {}) do
    local technology = force.technologies[tostring(name)]
    if technology == nil or not technology.researched then
      return false
    end
  end
  return true
end

mission_api.catalog_behavior_verified = function(force, check, item)
  check = trim(check)
  item = trim(item)
  if check == "" then
    return true
  end
  if check == "barrel-container-equivalence" then
    return item == "barrel" and prototypes.item["barrel"] ~= nil
  end
  if check == "bulk-inserter-throughput" then
    return item == "bulk-inserter" and
      prototypes.entity["bulk-inserter"] ~= nil
  end
  if check == "configured-filter-inserter" then
    return (item == "fast-inserter" or item == "bulk-inserter") and
      prototypes.entity[item] ~= nil
  end
  if check == "efficiency-module-effect" then
    return starts_with(item, "efficiency-module") and
      prototypes.item[item] ~= nil
  end
  if check == "green-circuit-wire-connection" or
    check == "red-circuit-wire-connection" then
    return item == "copper-cable" and prototypes.item[item] ~= nil
  end
  if check == "legacy-handgun-stock" then
    return item == "submachine-gun" and prototypes.item[item] ~= nil
  end
  if check == "logistic-chest-mode" then
    return (
      item == "active-provider-chest" or
      item == "buffer-chest" or
      item == "passive-provider-chest" or
      item == "requester-chest" or
      item == "storage-chest"
    ) and prototypes.entity[item] ~= nil
  end
  if check == "portable-reactor-output" then
    return item == "fission-reactor-equipment" and
      prototypes.equipment ~= nil and
      prototypes.equipment[item] ~= nil
  end
  if check == "rocket-part-control-input" then
    return item == "processing-unit" and
      prototypes.item[item] ~= nil and
      prototypes.entity["rocket-silo"] ~= nil
  end
  if check == "space-science-launch" then
    return item == "rocket-silo" and
      (tonumber(force.rockets_launched) or 0) > 0
  end
  if check == "spidertron-remote-control" then
    return item == "spidertron" and prototypes.entity[item] ~= nil
  end
  if check == "artillery-remote-control" then
    return item == "artillery-turret" and prototypes.entity[item] ~= nil
  end
  if check == "discharge-defense-remote-control" then
    return item == "discharge-defense-equipment" and
      prototypes.equipment ~= nil and
      prototypes.equipment[item] ~= nil
  end
  return false
end

mission_api.catalog_output_stock = function(plan, item)
  local quote = plan.mission_quote or {}
  local buffers = quote.catalog_output_buffers or {}
  if #buffers == 0 then
    return nil, "catalog plan has no authoritative managed output buffers"
  end
  local surface = get_surface(tostring(plan.surface or "nauvis"))
  local force = get_force(tostring(plan.force or "player"))
  local amount = 0
  for _, spec in ipairs(buffers) do
    local position = table_to_position(spec.position)
    local entity = position and surface.find_entity(
      tostring(spec.entity or ""),
      position
    ) or nil
    if entity == nil or not entity.valid or entity.force.name ~= force.name then
      return nil, "catalog managed output buffer is missing"
    end
    local inventory = entity.get_inventory(defines.inventory.chest)
    if inventory == nil or not inventory.valid then
      return nil, "catalog managed output is not a chest"
    end
    amount = amount + inventory.get_item_count(item)
  end
  return amount, nil
end

mission_api.record_catalog_batch = function(state, mission, stage)
  local ledger = mission.catalog_ledger
  if ledger == nil then
    return false, "catalog stage has no authoritative ledger"
  end
  ledger.completed_plan_ids = ledger.completed_plan_ids or {}
  ledger.completed_items = ledger.completed_items or {}
  ledger.current_stock = ledger.current_stock or {}
  ledger.produced_totals = ledger.produced_totals or {}
  ledger.behavior_checks = ledger.behavior_checks or {}
  local force = get_force(mission_api.force(mission))
  local completed = {}
  for _, target_id in ipairs(ledger.completed_items) do
    completed[tostring(target_id)] = true
  end
  for _, plan_id in ipairs(stage.plan_ids or {}) do
    local plan = state.plans[tostring(plan_id)]
    local task = plan and plan.task_id and state.executions[plan.task_id] or nil
    if plan ~= nil and task ~= nil and task.status == "complete" and
      not ledger.completed_plan_ids[tostring(plan_id)] then
      local quote = plan.mission_quote or {}
      local item = trim(quote.catalog_item)
      local required_amount = math.max(
        0,
        tonumber(quote.catalog_amount) or 0
      )
      local behavior_check = trim(quote.catalog_behavior_check)
      local behavior_item = trim(quote.catalog_behavior_item)
      if behavior_item == "" then
        behavior_item = item
      end
      if behavior_check ~= "" and not mission_api.catalog_behavior_verified(
        force,
        behavior_check,
        behavior_item
      ) then
        return false,
          "catalog behavior check is not verified: " ..
          tostring(behavior_check)
      end
      if behavior_check ~= "" then
        ledger.behavior_checks[behavior_check] = true
      end
      local amount, stock_error = mission_api.catalog_output_stock(plan, item)
      if amount == nil then
        return false, stock_error
      end
      if item == "" or required_amount <= 0 or amount < required_amount then
        return false,
          "catalog managed stock for " .. tostring(item) .. " is " ..
          tostring(amount or 0) .. "/" .. tostring(required_amount)
      end
      for _, target_id in ipairs(quote.catalog_targets or {}) do
        completed[tostring(target_id)] = true
      end
      if item ~= "" and amount > 0 then
        ledger.current_stock[item] =
          (tonumber(ledger.current_stock[item]) or 0) + amount
        ledger.produced_totals[item] =
          (tonumber(ledger.produced_totals[item]) or 0) + amount
      end
      ledger.completed_plan_ids[tostring(plan_id)] = true
    end
  end
  ledger.completed_items = sorted_keys(completed)
  local complete = #(ledger.completed_items or {}) >= #(ledger.targets or {})
  ledger.status = complete and "complete" or "working"
  mission.catalog_ledger = ledger
  state.catalog_ledgers[tostring(mission.id)] = ledger
  return complete, nil
end

mission_api.stock_in_managed_buffers = function(plan, buffers, item)
  local surface = get_surface(tostring(plan.surface or "nauvis"))
  local force = get_force(tostring(plan.force or "player"))
  local amount = 0
  for _, spec in ipairs(buffers or {}) do
    local position = table_to_position(spec.position)
    local entity = position and surface.find_entity(
      tostring(spec.entity or ""),
      position
    ) or nil
    if entity == nil or not entity.valid or entity.force.name ~= force.name then
      return nil, "managed stock buffer is missing"
    end
    local inventory = entity.get_inventory(defines.inventory.chest)
    if inventory == nil or not inventory.valid then
      return nil, "managed stock buffer is not a chest"
    end
    amount = amount + inventory.get_item_count(item)
  end
  return amount, nil
end

mission_api.record_prestock_catalog = function(state, mission, stage)
  local ledger = mission.catalog_ledger
  if ledger == nil then
    return true, nil
  end
  ledger.prestock_plan_ids = ledger.prestock_plan_ids or {}
  ledger.completed_items = ledger.completed_items or {}
  ledger.current_stock = ledger.current_stock or {}
  ledger.produced_totals = ledger.produced_totals or {}
  local completed = {}
  for _, target_id in ipairs(ledger.completed_items) do
    completed[tostring(target_id)] = true
  end
  for _, plan_id in ipairs(stage.plan_ids or {}) do
    local plan = state.plans[tostring(plan_id)]
    local records = plan and
      (plan.mission_quote or {}).prestock_catalog_targets or {}
    if #records > 0 and not ledger.prestock_plan_ids[tostring(plan_id)] then
      for _, record in ipairs(records) do
        local item = trim(record.item)
        local required = math.max(0, tonumber(record.amount) or 0)
        local amount, stock_error = mission_api.stock_in_managed_buffers(
          plan,
          record.buffers,
          item
        )
        if amount == nil then
          return false, stock_error
        end
        if item == "" or required <= 0 or amount < required then
          return false, "managed prestock for " .. tostring(item) .. " is " ..
            tostring(amount or 0) .. "/" .. tostring(required)
        end
        local target_ids = record.catalog_targets or {}
        if #target_ids == 0 then
          target_ids = {}
          for _, target in ipairs(ledger.targets or {}) do
            if tostring(target.item or "") == item then
              table.insert(target_ids, tostring(target.catalog_id or ""))
            end
          end
        end
        for _, target_id in ipairs(target_ids) do
          if trim(target_id) ~= "" then
            completed[tostring(target_id)] = true
          end
        end
        ledger.current_stock[item] = math.max(
          tonumber(ledger.current_stock[item]) or 0,
          amount
        )
        ledger.produced_totals[item] =
          (tonumber(ledger.produced_totals[item]) or 0) + amount
      end
      ledger.prestock_plan_ids[tostring(plan_id)] = true
    end
  end
  ledger.completed_items = sorted_keys(completed)
  mission.catalog_ledger = ledger
  state.catalog_ledgers[tostring(mission.id)] = ledger
  return true, nil
end

mission_api.bridge_step = function(payload)
  local state = ensure_storage()
  local mission_id = tostring(payload.mission_id or "")
  local mission = state.missions[mission_id]
  local grant = state.mission_grants[mission_id]
  if mission == nil then
    return {ok = false, error = "mission not found"}
  end
  if grant == nil or grant.status ~= "active" or
    grant.envelope_hash ~= mission_api.envelope_hash(mission) then
    return {ok = false, error = "mission has no active matching grant"}
  end
  if mission.status == "cancelled" or mission.status == "complete" then
    return {ok = true, status = mission.status, mission = mission_api.summary(mission)}
  end
  local force = get_force(mission_api.force(mission))
  local capabilities = mission_api.capability_snapshot(force)
  mission.capability_fingerprint = capabilities.fingerprint

  local stage = mission_api.stage_by_id(mission, mission.current_stage_id)
  if stage == nil or stage.status == "complete" then
    stage = nil
    for _, candidate in ipairs(mission.stages or {}) do
      if candidate.status ~= "complete" and candidate.status ~= "cancelled" and
        mission_api.stage_dependencies_complete(mission, candidate) then
        stage = candidate
        break
      end
    end
    mission.current_stage_id = stage and stage.id or ""
  end
  if stage == nil then
    local incomplete = false
    for _, candidate in ipairs(mission.stages or {}) do
      if candidate.status ~= "complete" and candidate.status ~= "cancelled" then
        incomplete = true
      end
    end
    if incomplete then
      mission.status = "blocked"
      mission.blocker = "No mission stage has satisfied dependencies."
    else
      mission.status = "complete"
      mission.blocker = ""
      add_event("mission_complete", {
        mission_id = mission_id,
        capability_fingerprint = capabilities.fingerprint
      })
    end
    return {ok = true, status = mission.status, mission = mission_api.summary(mission)}
  end

  if not mission_api.stage_dependencies_complete(mission, stage) then
    mission.status = "blocked"
    mission.blocker = "Stage dependencies are incomplete."
    stage.status = "blocked"
    stage.blockers = {mission.blocker}
    return {ok = true, status = "blocked", mission = mission_api.summary(mission)}
  end

  if tostring(stage.kind or "") == "linked_mission" then
    local linked_id = tostring(
      (stage.verification or {}).linked_mission_id or ""
    )
    local linked = state.missions[linked_id]
    if linked == nil then
      stage.status = "blocked"
      mission.status = "blocked"
      mission.blocker = "Linked mission is missing: " .. linked_id
    elseif linked.status == "cancelled" then
      stage.status = "blocked"
      mission.status = "blocked"
      mission.blocker = "Linked mission was cancelled: " .. linked_id
    elseif linked.status == "complete" then
      stage.status = "complete"
      stage.completed_tick = game.tick
      mission.status = "active"
      mission.blocker = ""
      add_event("mission_stage_complete", {
        mission_id = mission_id,
        stage_id = stage.id,
        kind = stage.kind,
        linked_mission_id = linked_id,
        capability_fingerprint = capabilities.fingerprint
      })
    else
      stage.status = "executing"
      mission.status = "active"
      mission.blocker = "Waiting for linked mission " .. linked_id ..
        " (" .. tostring(linked.status or "unknown") .. ")."
    end
  elseif tostring(stage.kind or "") == "research" then
    local research_plan = mission.research_plans[tostring(stage.research_plan_id or "")]
    if research_plan == nil then
      stage.status = "planning"
      mission.status = "paused_strategy"
      mission.blocker = "A typed research strategy is required for " .. tostring(stage.id) .. "."
    elseif mission_api.stage_research_complete(force, research_plan) then
      stage.status = "complete"
      stage.completed_tick = game.tick
      mission.status = "active"
      mission.blocker = ""
      add_event("mission_stage_complete", {
        mission_id = mission_id,
        stage_id = stage.id,
        kind = stage.kind,
        capability_fingerprint = capabilities.fingerprint
      })
    else
      stage.status = "researching"
      mission.status = "active"
      mission.blocker = ""
    end
  else
    local any_plan = false
    local all_complete = true
    local blocker = nil
    for _, plan_id in ipairs(stage.plan_ids or {}) do
      any_plan = true
      local plan = state.plans[tostring(plan_id)]
      local task = plan and plan.task_id and state.executions[plan.task_id] or nil
      if plan == nil or task == nil then
        blocker = "Stage plan or task is missing: " .. tostring(plan_id)
        all_complete = false
      elseif task.status == "blocked" then
        local task_blocker =
          task.blocker or task.progress_note or "Stage task blocked."
        local step_index = tonumber(task.current_step or 0) + 1
        local current_step = task.steps and task.steps[step_index] or nil
        local resumable_supply_shortage =
          current_step ~= nil and
          tostring(current_step.type or "") == "reserve_materials" and
          string.find(
            tostring(task_blocker),
            "not enough unreserved ",
            1,
            true
          ) == 1
        local resumable_power_wait = false
        if current_step ~= nil and
          tostring(current_step.type or "") == "verify" and
          string.find(
            tostring(task_blocker),
            "structural verification waiting for power:",
            1,
            true
          ) == 1 then
          local surface = get_surface(task.surface)
          resumable_power_wait = true
          for _, planned in ipairs(plan.actions or {}) do
            local payload =
              planned.payload or planned.action or planned
            local position = table_to_position(payload.position)
            if planned.type == "build" and position ~= nil then
              local entity = surface.find_entity(
                tostring(payload.entity or ""),
                position
              )
              if entity ~= nil and entity.valid and
                entity.type == "inserter" and (
                  entity.status == defines.entity_status.no_power or
                  entity.status == defines.entity_status.low_power
                ) then
                resumable_power_wait = false
                break
              end
            end
          end
        end
        if resumable_supply_shortage or resumable_power_wait then
          current_step.status = "pending"
          current_step.blocker = ""
          task.status = "active"
          task.blocker = ""
          task.progress_note = resumable_power_wait and
            "Power recovered; retrying structural verification." or
            "Supply changed; retrying reservation."
          for _, worker in pairs(state.workers or {}) do
            if tostring(worker.current_task or "") == tostring(task.id) and
              worker.status == "blocked" then
              worker.status = "idle"
              worker.blocker = nil
            end
          end
          stage.status = "executing"
          stage.blockers = {}
          all_complete = false
        else
          blocker = task_blocker
          all_complete = false
        end
      elseif task.status ~= "complete" then
        all_complete = false
      end
    end
    if not any_plan then
      stage.status = "planning"
      mission.status = "paused_strategy"
      mission.blocker = "A typed construction strategy is required for " .. tostring(stage.id) .. "."
    elseif blocker ~= nil then
      stage.status = "blocked"
      stage.blockers = {blocker}
      mission.status = "blocked"
      mission.blocker = blocker
      add_event("mission_stage_blocked", {
        mission_id = mission_id,
        stage_id = stage.id,
        blocker = blocker
      })
    elseif all_complete then
      if tostring(stage.kind or "") == "catalog" then
        local catalog_complete, catalog_error =
          mission_api.record_catalog_batch(state, mission, stage)
        if catalog_error ~= nil then
          stage.status = "blocked"
          stage.blockers = {catalog_error}
          mission.status = "blocked"
          mission.blocker = catalog_error
        elseif catalog_complete then
          stage.status = "complete"
          stage.completed_tick = game.tick
          mission.status = "active"
          mission.blocker = ""
          add_event("mission_stage_complete", {
            mission_id = mission_id,
            stage_id = stage.id,
            kind = stage.kind,
            capability_fingerprint = capabilities.fingerprint
          })
        else
          stage.plan_ids = {}
          stage.status = "planning"
          mission.status = "paused_strategy"
          mission.blocker =
            "The next verified catalog batch requires a typed strategy."
          add_event("mission_catalog_batch_complete", {
            mission_id = mission_id,
            stage_id = stage.id,
            completed = #(mission.catalog_ledger.completed_items or {}),
            total = #(mission.catalog_ledger.targets or {}),
            capability_fingerprint = capabilities.fingerprint
          })
        end
      else
        local _, prestock_error =
          mission_api.record_prestock_catalog(state, mission, stage)
        if prestock_error ~= nil then
          stage.status = "blocked"
          stage.blockers = {prestock_error}
          mission.status = "blocked"
          mission.blocker = prestock_error
        else
          stage.status = "complete"
          stage.completed_tick = game.tick
          mission.status = "active"
          mission.blocker = ""
          add_event("mission_stage_complete", {
            mission_id = mission_id,
            stage_id = stage.id,
            kind = stage.kind,
            capability_fingerprint = capabilities.fingerprint
          })
        end
      end
    else
      stage.status = tostring(stage.kind) == "verification" and "verifying" or "executing"
      mission.status = "active"
      mission.blocker = ""
    end
  end
  return {
    ok = true,
    status = mission.status,
    stage = stage,
    capabilities = capabilities,
    mission = mission_api.summary(mission)
  }
end

