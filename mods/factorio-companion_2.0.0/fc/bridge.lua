local _ENV = require("fc.runtime_environment")

bridge_registry = require("fc.bridge_registry")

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

function bridge_ping(_payload)
  return {
    ok = true,
    version = MOD_VERSION,
    protocol_version = 2,
    schema_version = SCHEMA_VERSION,
    plan_revision_schema = state_repository.PLAN_REVISION_SCHEMA,
    tick = game.tick
  }
end

function bridge_work_queue(payload)
  local state = ensure_storage()
  local records = {}
  local execution_ids = {}
  local requested_id = trim(payload.execution_id)
  if requested_id ~= "" then
    if state.executions[requested_id] ~= nil then
      execution_ids = {requested_id}
    end
  elseif payload.include_terminal == true then
    execution_ids = sorted_keys(state.executions)
  else
    execution_ids = state_repository.active_execution_ids()
  end
  local examined = 0
  for _, execution_id in ipairs(execution_ids) do
    local execution = state.executions[execution_id]
    examined = examined + 1
    local status = tostring(execution.status or "")
    local include_terminal = payload.include_terminal == true or
      requested_id ~= ""
    local is_active = status == "active" or status == "working" or
      status == "blocked"
    if (trim(payload.status) == "" or trim(payload.status) == status) and
      (include_terminal or is_active) then
      local summary = mission_api.runtime_execution_summary(execution)
      summary.execution_id = execution_id
      table.insert(records, summary)
    end
  end
  state_repository.increment("work_queue.reads", 1)
  state_repository.increment("work_queue.records_examined", examined)
  table.sort(records, function(left, right)
    return tostring(left.execution_id or left.id or "") <
      tostring(right.execution_id or right.id or "")
  end)
  local first, last, next_cursor = page_bounds(payload, #records)
  local page = {}
  for index = first, last do
    table.insert(page, records[index])
  end
  return {
    ok = true,
    work = page,
    total_active = #state_repository.active_execution_ids(),
    records_examined = examined,
    next_cursor = next_cursor
  }
end

function bridge_cancel_execution(payload)
  local state = ensure_storage()
  local execution_id = tostring(payload.execution_id or "")
  local execution = state.executions[execution_id]
  if execution == nil then
    return {ok = false, error = "execution not found: " .. execution_id}
  end
  local owner = tonumber(payload.player_index) or
    tonumber(execution.owner_player) or tonumber(execution.target_player) or 0
  if owner ~= tonumber(execution.owner_player or execution.target_player) and
    not payload.admin_override then
    return {
      ok = false,
      error = "only the execution owner or an administrator may cancel it"
    }
  end
  cancel_task_record(execution, "companion service", owner)
  local summary = mission_api.runtime_execution_summary(execution)
  return {ok = true, execution = summary}
end

function bridge_diagnostics(_payload)
  local active_executions = #state_repository.active_execution_ids()
  local diagnostics = state_repository.diagnostics()
  local gauges = diagnostics.gauges or {}
  diagnostics.ok = true
  diagnostics.tick = game.tick
  diagnostics.operations = bridge_registry.descriptors(false)
  diagnostics.execution = {
    active = active_executions,
    total_records = state_repository.execution_status_counts(),
    executed_action_records =
      tonumber(gauges["execution.executed_actions"]) or 0,
    reservations =
      tonumber(gauges["execution.active_reservations"]) or 0
  }
  diagnostics.workers = {
    total = tonumber(gauges["worker.records"]) or 0,
    moving = tonumber(gauges["worker.moving"]) or 0,
    indexed_movers = tonumber(gauges["worker.moving"]) or 0
  }
  return diagnostics
end

function bridge_work_package_burst(payload)
  local maximum_actions = math.max(
    1,
    math.min(32, math.floor(tonumber(payload.max_actions) or 1))
  )
  local response = nil
  local committed_actions = 0
  local execution_id = tostring(
    payload.execution_id or ""
  )
  for _ = 1, maximum_actions do
    local state = ensure_storage()
    local burst_task = state.executions[execution_id]
    local burst_package = burst_task and find_work_package(
      burst_task,
      tostring(payload.package_id or "")
    ) or nil
    local before_batch = burst_package and
      (tonumber(burst_package.current_batch) or 0) or -1
    local before_action = burst_package and
      (tonumber(burst_package.current_action) or 0) or -1
    response = bridge_work_package_step(payload)
    if burst_task ~= nil then
      state_repository.sync_execution(burst_task)
    end
    if not response.ok then
      break
    end
    state = ensure_storage()
    burst_task = state.executions[execution_id]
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
  response = response or {ok = false, error = "work package did not advance"}
  state_repository.sync_execution(
    ensure_storage().executions[execution_id]
  )
  response.burst_committed = committed_actions
  return response
end

function bridge_bootstrap_step(payload)
  if payload.finalize == true then
    return mission_api.bridge_bootstrap_finalize(payload)
  end
  if trim(payload.execution_id) ~= "" and
    trim(payload.package_id) ~= "" then
    local response = bridge_work_package_burst(payload)
    local bootstrap_status = mission_api.bridge_bootstrap_status(payload)
    response.bootstrap_state = bootstrap_status.bootstrap_state
    return response
  end
  local response = mission_api.bridge_bootstrap_status(payload)
  response.status = response.bootstrap_state and
    response.bootstrap_state.status or "not_started"
  return response
end

function register_bridge_operation(
  name,
  kind,
  permission,
  handler,
  paginated,
  cache_result,
  legacy
)
  bridge_registry.register(name, {
    kind = kind,
    permission = permission,
    handler = handler,
    idempotent = true,
    paginated = paginated == true,
    cache_result = cache_result == true,
    legacy = legacy == true
  })
end

register_bridge_operation("ping", "query", "read", bridge_ping)
register_bridge_operation("poll", "query", "read", bridge_poll, true)
register_bridge_operation("ack", "mutation", "read", bridge_ack)
register_bridge_operation(
  "service_setup", "mutation", "conversation",
  function(payload)
    return bridge_service_setup(payload)
  end
)
register_bridge_operation("snapshot", "query", "read", function(payload)
  return {ok = true, snapshot = build_snapshot(payload)}
end)
register_bridge_operation("observe", "query", "read", bridge_observe)
register_bridge_operation("catalog", "query", "read", bridge_catalog, true)
register_bridge_operation(
  "technologies", "query", "read", mission_api.bridge_technologies, true
)
register_bridge_operation(
  "capabilities", "query", "read", mission_api.bridge_capabilities
)
register_bridge_operation("inputs", "query", "read", bridge_inputs, true)
register_bridge_operation(
  "fluid_inputs", "query", "read", bridge_fluid_inputs, true
)
register_bridge_operation(
  "register_sources", "mutation", "plan",
  mission_api.bridge_register_sources, false, true
)
register_bridge_operation(
  "site_context", "query", "read", bridge_site_context, true
)
register_bridge_operation(
  "factory_model", "query", "read", mission_api.bridge_factory_model
)
register_bridge_operation(
  "factory_entities", "query", "read", mission_api.bridge_factory_entities,
  true
)
register_bridge_operation(
  "discover_sources", "query", "read", mission_api.bridge_discover_sources
)
register_bridge_operation(
  "adopt_sources", "mutation", "plan", mission_api.bridge_adopt_sources,
  false, true
)
register_bridge_operation(
  "world_profile", "query", "read", mission_api.bridge_world_profile
)
register_bridge_operation(
  "world_survey", "query", "read", mission_api.bridge_world_survey
)
register_bridge_operation(
  "survey_sectors", "query", "read", mission_api.bridge_survey_sectors, true
)
register_bridge_operation(
  "resource_patches", "query", "read", mission_api.bridge_resource_patches, true
)
register_bridge_operation(
  "begin_bootstrap", "mutation", "mission", mission_api.bridge_begin_bootstrap,
  false, true
)
register_bridge_operation(
  "bootstrap_state", "query", "read", mission_api.bridge_bootstrap_state
)
register_bridge_operation(
  "bootstrap_start", "mutation", "mission", mission_api.bridge_bootstrap_start,
  false, true
)
register_bridge_operation(
  "bootstrap_status", "query", "read", mission_api.bridge_bootstrap_status
)
register_bridge_operation(
  "bootstrap_step", "mutation", "execute", bridge_bootstrap_step
)
register_bridge_operation(
  "bootstrap_cancel", "mutation", "mission", mission_api.bridge_bootstrap_cancel,
  false, true
)
register_bridge_operation(
  "template_catalog", "query", "read", mission_api.bridge_template_catalog, true
)
register_bridge_operation(
  "layout_quote", "query", "plan", mission_api.bridge_layout_quote
)
register_bridge_operation(
  "rail_services", "query", "read", mission_api.bridge_rail_services, true
)
register_bridge_operation(
  "catalog_profile", "query", "read", mission_api.bridge_catalog_profile
)
register_bridge_operation(
  "catalog_status", "query", "read", mission_api.bridge_catalog_status
)
register_bridge_operation(
  "architecture_quotes", "query", "plan", mission_api.bridge_architecture_quotes
)
register_bridge_operation(
  "select_architecture", "mutation", "mission",
  mission_api.bridge_select_architecture, false, true
)
register_bridge_operation(
  "module_templates", "query", "read", mission_api.bridge_module_templates, true
)
register_bridge_operation(
  "rail_networks", "query", "read", mission_api.bridge_rail_networks, true
)
register_bridge_operation(
  "stage_plan", "mutation", "plan", bridge_stage_plan, false, true
)
register_bridge_operation(
  "missions", "query", "read", mission_api.bridge_list, true
)
register_bridge_operation(
  "stage_mission", "mutation", "mission", mission_api.bridge_stage, false, true
)
register_bridge_operation(
  "approve_mission", "mutation", "mission", mission_api.bridge_approve,
  false, true
)
register_bridge_operation(
  "cancel_mission", "mutation", "mission", mission_api.bridge_cancel, false, true
)
register_bridge_operation(
  "mission_step", "mutation", "mission", mission_api.bridge_step
)
register_bridge_operation(
  "queue_research", "mutation", "research", mission_api.bridge_queue_research,
  false, true
)
register_bridge_operation(
  "validate_plan", "query", "plan", bridge_validate_plan
)
register_bridge_operation(
  "preview_plan", "mutation", "plan", bridge_preview_plan, false, true
)
register_bridge_operation("plans", "query", "read", bridge_plans, true)
register_bridge_operation(
  "work_queue", "query", "read", bridge_work_queue, true
)
register_bridge_operation(
  "work_package_step", "mutation", "execute", bridge_work_package_burst
)
register_bridge_operation(
  "cancel_execution", "mutation", "execute", bridge_cancel_execution,
  false, true
)
register_bridge_operation(
  "diagnostics", "query", "read", bridge_diagnostics
)
register_bridge_operation(
  "say", "mutation", "conversation", bridge_say, false, true
)
register_bridge_operation(
  "publish_alert", "mutation", "conversation", bridge_publish_alert, false, true
)

function handle_bridge(command)
  if command.player_index ~= nil then
    local player = find_player(command.player_index)
    print_to_player(
      player,
      "The companion bridge is only available through RCON."
    )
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
  if not state_repository.is_active() then
    bridge_print({
      ok = false,
      inert = true,
      error = state_repository.inert_reason(),
      request_id = request_id,
      version = 2,
      mod_version = MOD_VERSION,
      protocol_version = 2,
      schema_version = SCHEMA_VERSION
    })
    return
  end

  local descriptor = bridge_registry.lookup(action)
  if descriptor == nil then
    bridge_print({
      ok = false,
      error = "unknown bridge action: " .. action,
      request_id = request_id,
      version = 2
    })
    return
  end

  state_repository.increment("bridge.requests", 1)
  state_repository.increment(
    "bridge.request_body_bytes",
    #(command.parameter or "")
  )
  state_repository.increment("bridge.operation." .. action, 1)
  local idempotency_key = trim(payload.idempotency_key)
  local cacheable = descriptor.cache_result and idempotency_key ~= ""
  if cacheable then
    local cached = ensure_storage().idempotency[idempotency_key]
    if cached ~= nil then
      local cached_response = cached.response
      cached_response.request_id = request_id
      cached_response.version = 2
      cached_response.duplicate = true
      state_repository.increment("bridge.idempotent_replays", 1)
      bridge_print(cached_response)
      return
    end
  end

  local ok_dispatch, response, dispatch_error = pcall(
    bridge_registry.dispatch,
    action,
    payload
  )
  if not ok_dispatch then
    dispatch_error = response
    response = nil
  end
  if response == nil then
    local message = tostring(dispatch_error or "bridge handler returned no response")
    state_repository.increment("bridge.errors", 1)
    state_repository.record_error(action, message)
    response = {ok = false, error = message}
  end
  response.request_id = request_id
  response.version = 2
  if cacheable and response.ok then
    remember_idempotent_response(idempotency_key, response)
  end
  bridge_print(response)
end
