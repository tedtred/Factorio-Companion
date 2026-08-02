local _ENV = require("fc.runtime_environment")

function bridge_secret()
  local setting = settings.global["fc-bridge-secret"]
  if setting == nil then
    return ""
  end
  return trim(setting.value)
end

mission_api.bridge_rail_services = function(payload)
  local state = ensure_storage()
  local services = {}
  for service_id, service in pairs(state.rail_services) do
    if (trim(payload.force) == "" or
        tostring(service.force or "") == trim(payload.force)) and
      (trim(payload.surface) == "" or
        tostring(service.surface or "") == trim(payload.surface)) and
      (trim(payload.mission_id) == "" or
        tostring(service.mission_id or "") == trim(payload.mission_id)) then
      local deliveries = state.rail_deliveries[service_id] or {}
      local measured_rate = 0
      if #deliveries >= 2 then
        local first = deliveries[1]
        local latest = deliveries[#deliveries]
        local delivered = 0
        for index = 2, #deliveries do
          delivered = delivered +
            (tonumber(deliveries[index].amount) or 0)
        end
        measured_rate = delivered * 3600 / math.max(
          1,
          (tonumber(latest.tick) or game.tick) -
            (tonumber(first.tick) or game.tick)
        )
      end
      table.insert(services, {
        id = service_id,
        mission_id = service.mission_id,
        task_id = service.task_id,
        plan_id = service.plan_id,
        revision_hash = service.revision_hash,
        force = service.force,
        surface = service.surface,
        train_id = service.train_id,
        item = service.item,
        target_rate_per_minute = service.target_rate_per_minute,
        minimum_rate_per_minute = service.minimum_rate_per_minute,
        loading_station = service.loading_station,
        unloading_station = service.unloading_station,
        loading_wait_condition = service.loading_wait_condition,
        loading_item_count = service.loading_item_count,
        unloading_wait_condition = service.unloading_wait_condition,
        expected_locomotives = service.expected_locomotives,
        expected_cargo_wagons = service.expected_cargo_wagons,
        configured_tick = service.configured_tick,
        delivery_count = #deliveries,
        delivered_items = service.delivered_items or 0,
        measured_rate_per_minute = measured_rate,
        last_delivery = deliveries[#deliveries]
      })
    end
  end
  table.sort(services, function(left, right)
    return tostring(left.id) < tostring(right.id)
  end)
  local first, last, next_cursor = page_bounds(payload, #services)
  local page = {}
  for index = first, last do
    table.insert(page, services[index])
  end
  return {
    ok = true,
    rail_services = page,
    next_cursor = next_cursor
  }
end

mission_api.bridge_catalog_profile = function(payload)
  local state = ensure_storage()
  local profile_hash = trim(payload.profile_hash)
  local mission_id = trim(payload.mission_id)
  if profile_hash == "" and mission_id ~= "" then
    local mission = state.missions[mission_id]
    if mission ~= nil then
      profile_hash = trim(
        (mission.spec or {}).catalog_profile_hash or
        (mission.envelope or {}).catalog_profile_hash
      )
    end
  end
  local profile = state.catalog_profiles[profile_hash]
  if profile == nil then
    return {ok = false, error = "catalog profile not found"}
  end
  local entries = profile.entries or {}
  local first, last, next_cursor = page_bounds(payload, #entries)
  local page = {}
  for index = first, last do
    table.insert(page, entries[index])
  end
  return {
    ok = true,
    catalog_profile = {
      id = profile.id,
      source_game_version = profile.source_game_version,
      runtime_game_version = profile.runtime_game_version,
      difficulty = profile.difficulty,
      manifest_hash = profile.manifest_hash,
      item_mappings = profile.item_mappings or {},
      technology_mappings = profile.technology_mappings or {},
      finite_technologies = profile.finite_technologies or {},
      excluded_prototypes = profile.excluded_prototypes or {},
      entries = page
    },
    next_cursor = next_cursor
  }
end

mission_api.bridge_catalog_status = function(payload)
  local state = ensure_storage()
  local mission_id = trim(payload.mission_id)
  local mission = state.missions[mission_id]
  if mission == nil then
    return {ok = false, error = "mission not found"}
  end
  local ledger = mission.catalog_ledger or state.catalog_ledgers[mission_id]
  if ledger == nil then
    return {ok = false, error = "mission has no catalog ledger"}
  end
  local targets = ledger.targets or {}
  local first, last, next_cursor = page_bounds(payload, #targets)
  local page = {}
  for index = first, last do
    table.insert(page, targets[index])
  end
  local completed = ledger.completed_items or {}
  return {
    ok = true,
    catalog_status = {
      mission_id = mission_id,
      profile_id = ledger.profile_id,
      profile_hash = ledger.profile_hash,
      status = ledger.status or "pending",
      completed_count = #completed,
      target_count = #targets,
      completed_items = completed,
      current_stock = ledger.current_stock or {},
      produced_totals = ledger.produced_totals or {},
      behavior_checks = ledger.behavior_checks or {},
      researched_technologies =
        ledger.researched_technologies or {},
      launch_count = ledger.launch_count or 0,
      final_launch_tick = ledger.final_launch_tick or 0,
      targets = page
    },
    next_cursor = next_cursor
  }
end

mission_api.bridge_architecture_quotes = function(payload)
  local state = ensure_storage()
  local mission_id = trim(payload.mission_id)
  local mission = state.missions[mission_id]
  if mission == nil then
    return {ok = false, error = "mission not found"}
  end
  local quotes = mission.architecture_quotes or
    state.architecture_quotes[mission_id] or {}
  local first, last, next_cursor = page_bounds(payload, #quotes)
  local page = {}
  for index = first, last do
    table.insert(page, quotes[index])
  end
  return {
    ok = true,
    architecture_quotes = page,
    selected_architecture = tostring(
      (mission.spec or {}).architecture or ""
    ),
    requested_architecture =
      tostring(mission.requested_architecture or ""),
    next_cursor = next_cursor
  }
end

mission_api.request_architecture = function(
  mission,
  architecture,
  player_index
)
  local allowed = {
    auto = true,
    ["hybrid-rail"] = true,
    ["rail-city-block"] = true,
    ["main-bus"] = true
  }
  architecture = string.lower(trim(architecture))
  if not allowed[architecture] then
    return false, "unknown factory architecture"
  end
  if mission == nil then
    return false, "mission not found"
  end
  if mission.status ~= "drafted" and
    mission.status ~= "awaiting_approval" then
    return false, "architecture is immutable after mission approval"
  end
  mission.requested_architecture = architecture
  add_event("mission_architecture_requested", {
    mission_id = tostring(mission.id or (mission.spec or {}).id or ""),
    architecture = architecture,
    player_index = tonumber(player_index) or mission_api.owner(mission),
    current_envelope_hash = mission_api.envelope_hash(mission)
  })
  return true, architecture
end

mission_api.bridge_select_architecture = function(payload)
  local mission_id = trim(payload.mission_id)
  local mission = ensure_storage().missions[mission_id]
  local ok, result = mission_api.request_architecture(
    mission,
    payload.architecture,
    payload.player_index
  )
  if not ok then
    return {ok = false, error = result}
  end
  return {
    ok = true,
    status = "revision_requested",
    architecture = result,
    mission = mission_api.summary(mission)
  }
end

mission_api.bridge_module_templates = function(payload)
  local templates = {}
  for _, template in pairs(ensure_storage().module_templates) do
    table.insert(templates, template)
  end
  table.sort(templates, function(left, right)
    return tostring(left.id or "") < tostring(right.id or "")
  end)
  local first, last, next_cursor = page_bounds(payload, #templates)
  local page = {}
  for index = first, last do
    table.insert(page, templates[index])
  end
  return {
    ok = true,
    module_templates = page,
    next_cursor = next_cursor
  }
end

mission_api.bridge_rail_networks = function(payload)
  local networks = {}
  for _, network in pairs(ensure_storage().rail_networks) do
    if (trim(payload.force) == "" or
        tostring(network.force or "") == trim(payload.force)) and
      (trim(payload.surface) == "" or
        tostring(network.surface or "") == trim(payload.surface)) and
      (trim(payload.mission_id) == "" or
        tostring(network.mission_id or "") == trim(payload.mission_id)) then
      table.insert(networks, network)
    end
  end
  table.sort(networks, function(left, right)
    return tostring(left.id or "") < tostring(right.id or "")
  end)
  local first, last, next_cursor = page_bounds(payload, #networks)
  local page = {}
  for index = first, last do
    table.insert(page, networks[index])
  end
  return {
    ok = true,
    rail_networks = page,
    next_cursor = next_cursor
  }
end

function handle_bridge(command)
  ensure_storage()
  if command.player_index ~= nil then
    local player = find_player(command.player_index)
    print_to_player(player, "The companion bridge is only available through RCON.")
    return
  end

  local payload, error_message = json_decode(command.parameter or "{}")
  if payload == nil then
    bridge_print({ok = false, error = "invalid JSON: " .. tostring(error_message)})
    return
  end

  local secret = bridge_secret()
  if secret ~= "" and payload.secret ~= secret then
    bridge_print({ok = false, error = "invalid bridge secret"})
    return
  end

  local action = tostring(payload.action or "")
  local request_id = tostring(payload.request_id or "")
  local idempotency_key = trim(payload.idempotency_key)
  local cacheable = idempotency_key ~= "" and action ~= "worker_step" and
    action ~= "work_package_step" and action ~= "inputs" and
    action ~= "fluid_inputs" and action ~= "site_context" and
    action ~= "world_profile" and action ~= "world_survey" and
    action ~= "survey_sectors" and action ~= "resource_patches" and
    action ~= "bootstrap_state" and action ~= "bootstrap_status" and
    action ~= "bootstrap_step" and action ~= "template_catalog" and
    action ~= "layout_quote" and
    action ~= "rail_services" and
    action ~= "catalog_profile" and action ~= "catalog_status" and
    action ~= "architecture_quotes" and
    action ~= "module_templates" and action ~= "rail_networks" and
    action ~= "poll" and action ~= "snapshot" and action ~= "observe" and
    action ~= "catalog" and action ~= "technologies" and action ~= "capabilities" and
    action ~= "missions" and action ~= "plans" and action ~= "tasks" and
    action ~= "validate_plan" and action ~= "ping"
  if cacheable then
    local cached = ensure_storage().idempotency[idempotency_key]
    if cached ~= nil then
      local cached_response = cached.response
      cached_response.request_id = request_id
      cached_response.version = tonumber(payload.version) or 1
      cached_response.duplicate = true
      bridge_print(cached_response)
      return
    end
  end

  local response
  if action == "ping" then
    response = {
      ok = true,
      version = MOD_VERSION,
      protocol_version = 2,
      schema_version = SCHEMA_VERSION,
      tick = game.tick
    }
  elseif action == "poll" then
    response = bridge_poll(payload)
  elseif action == "ack" then
    response = bridge_ack(payload)
  elseif action == "snapshot" then
    response = {ok = true, snapshot = build_snapshot(payload)}
  elseif action == "observe" then
    response = bridge_observe(payload)
  elseif action == "catalog" then
    response = bridge_catalog(payload)
  elseif action == "technologies" then
    response = mission_api.bridge_technologies(payload)
  elseif action == "capabilities" then
    response = mission_api.bridge_capabilities(payload)
  elseif action == "inputs" then
    response = bridge_inputs(payload)
  elseif action == "fluid_inputs" then
    response = bridge_fluid_inputs(payload)
  elseif action == "site_context" then
    response = bridge_site_context(payload)
  elseif action == "world_profile" then
    response = mission_api.bridge_world_profile(payload)
  elseif action == "world_survey" then
    response = mission_api.bridge_world_survey(payload)
  elseif action == "survey_sectors" then
    response = mission_api.bridge_survey_sectors(payload)
  elseif action == "resource_patches" then
    response = mission_api.bridge_resource_patches(payload)
  elseif action == "begin_bootstrap" then
    response = mission_api.bridge_begin_bootstrap(payload)
  elseif action == "bootstrap_state" then
    response = mission_api.bridge_bootstrap_state(payload)
  elseif action == "bootstrap_start" then
    response = mission_api.bridge_bootstrap_start(payload)
  elseif action == "bootstrap_status" then
    response = mission_api.bridge_bootstrap_status(payload)
  elseif action == "bootstrap_cancel" then
    response = mission_api.bridge_bootstrap_cancel(payload)
  elseif action == "template_catalog" then
    response = mission_api.bridge_template_catalog(payload)
  elseif action == "layout_quote" then
    response = mission_api.bridge_layout_quote(payload)
  elseif action == "rail_services" then
    response = mission_api.bridge_rail_services(payload)
  elseif action == "catalog_profile" then
    response = mission_api.bridge_catalog_profile(payload)
  elseif action == "catalog_status" then
    response = mission_api.bridge_catalog_status(payload)
  elseif action == "architecture_quotes" then
    response = mission_api.bridge_architecture_quotes(payload)
  elseif action == "select_architecture" then
    response = mission_api.bridge_select_architecture(payload)
  elseif action == "module_templates" then
    response = mission_api.bridge_module_templates(payload)
  elseif action == "rail_networks" then
    response = mission_api.bridge_rail_networks(payload)
  elseif action == "propose" then
    response = bridge_propose(payload)
  elseif action == "stage_plan" then
    response = bridge_stage_plan(payload)
  elseif action == "missions" then
    response = mission_api.bridge_list(payload)
  elseif action == "stage_mission" then
    response = mission_api.bridge_stage(payload)
  elseif action == "approve_mission" then
    response = mission_api.bridge_approve(payload)
  elseif action == "cancel_mission" then
    response = mission_api.bridge_cancel(payload)
  elseif action == "mission_step" then
    response = mission_api.bridge_step(payload)
  elseif action == "queue_research" then
    response = mission_api.bridge_queue_research(payload)
  elseif action == "validate_plan" then
    response = bridge_validate_plan(payload)
  elseif action == "preview_plan" then
    response = bridge_preview_plan(payload)
  elseif action == "apply" then
    response = bridge_apply(payload)
  elseif action == "plans" then
    response = bridge_plans(payload)
  elseif action == "tasks" then
    response = bridge_tasks(payload)
  elseif action == "upsert_task" then
    response = bridge_upsert_task(payload)
  elseif action == "worker_step" then
    response = bridge_worker_step(payload)
  elseif action == "work_package_step" then
    local maximum_actions = math.max(
      1,
      math.min(32, math.floor(tonumber(payload.max_actions) or 1))
    )
    local committed_actions = 0
    for _ = 1, maximum_actions do
      local burst_task = ensure_storage().tasks[tostring(payload.task_id or "")]
      local burst_package = burst_task and find_work_package(
        burst_task,
        tostring(payload.package_id or "")
      ) or nil
      local before_batch = burst_package and
        (tonumber(burst_package.current_batch) or 0) or -1
      local before_action = burst_package and
        (tonumber(burst_package.current_action) or 0) or -1
      response = bridge_work_package_step(payload)
      if not response.ok then
        break
      end
      burst_task = ensure_storage().tasks[tostring(payload.task_id or "")]
      burst_package = burst_task and find_work_package(
        burst_task,
        tostring(payload.package_id or "")
      ) or nil
      local committed = burst_package ~= nil and
        (tonumber(burst_package.current_batch) or 0) == before_batch and
        (tonumber(burst_package.current_action) or 0) == before_action + 1
      if not committed then
        break
      end
      committed_actions = committed_actions + 1
    end
    response.burst_committed = committed_actions
  elseif action == "bootstrap_step" then
    if payload.finalize == true then
      response = mission_api.bridge_bootstrap_finalize(payload)
    elseif trim(payload.task_id) ~= "" and
      trim(payload.package_id) ~= "" then
      response = bridge_work_package_step(payload)
      local bootstrap_status =
        mission_api.bridge_bootstrap_status(payload)
      response.bootstrap_state =
        bootstrap_status.bootstrap_state
    else
      response = mission_api.bridge_bootstrap_status(payload)
      response.status = response.bootstrap_state and
        response.bootstrap_state.status or "not_started"
    end
  elseif action == "say" then
    response = bridge_say(payload)
  elseif action == "publish_alert" then
    response = bridge_publish_alert(payload)
  else
    response = {ok = false, error = "unknown bridge action: " .. action}
  end

  response.request_id = request_id
  response.version = tonumber(payload.version) or 1
  if cacheable and response.ok then
    remember_idempotent_response(idempotency_key, response)
  end
  bridge_print(response)
end

