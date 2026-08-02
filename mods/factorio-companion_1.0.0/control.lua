local MOD_VERSION = "1.0.0"
local mission_api = {}
local COMMAND_NAME = "fc"
local BRIDGE_COMMAND_NAME = "fcbridge"
local MAX_EVENTS_PER_POLL = 50
local MAX_PLAN_GHOSTS = 16384
local MAX_SNAPSHOT_ENTITIES = 400
local MAX_SITE_CONTEXT_ENTITIES = 30000
local MAX_SITE_CONTEXT_RESOURCE_SAMPLES = 2048
local MAX_SITE_CONTEXT_RESOURCE_SAMPLES_PER_NAME = 512
local MAX_WATER_ROW_RUNS = 8192
local WORKER_REACH_DISTANCE = 12
local WORKER_APPROACH_MARGIN = 4
local WORKER_SUPPLY_ARRIVAL_DISTANCE = 2.5
local SCHEMA_VERSION = 9
local DEFAULT_MAX_WORKERS_PER_PLAYER_SURFACE = 2
local MAX_IDEMPOTENCY_RECORDS = 2000
local GUI_TOGGLE = "fc_toggle_button"
local GUI_FRAME = "fc_companion_frame"
local GUI_CLOSE = "fc_close_button"
local GUI_SEND = "fc_send_button"
local GUI_INPUT = "fc_chat_input"
local GUI_REFRESH = "fc_refresh_button"
local GUI_ENDPOINT_ITEM = "fc_endpoint_item"
local GUI_ENDPOINT_RATE = "fc_endpoint_rate"
local GUI_ENDPOINT_ADD = "fc_endpoint_add"
local GUI_ENDPOINT_REMOVE = "fc_endpoint_remove"
mission_api.GUI_FLUID_ENDPOINT_ITEM = "fc_fluid_endpoint_item"
mission_api.GUI_FLUID_ENDPOINT_RATE = "fc_fluid_endpoint_rate"
mission_api.GUI_FLUID_ENDPOINT_ADD = "fc_fluid_endpoint_add"
mission_api.GUI_FLUID_ENDPOINT_REMOVE = "fc_fluid_endpoint_remove"
mission_api.GUI_ARCHITECTURE_PREFIX = "fc_mission_architecture__"
mission_api.GUI_ARCHITECTURE_APPLY_PREFIX =
  "fc_mission_architecture_apply__"
local clear_plan_preview
local render_plan_preview
local toggle_companion_gui
local refresh_companion_gui
local release_task_reservation
local release_task_workers
local sorted_keys
local page_bounds

local function trim(value)
  if value == nil then
    return ""
  end
  return tostring(value):match("^%s*(.-)%s*$")
end

local function starts_with(value, prefix)
  return value:sub(1, #prefix) == prefix
end

local function split_first(value)
  local head, tail = value:match("^(%S+)%s*(.*)$")
  return head or "", tail or ""
end

local function json_encode(value)
  return helpers.table_to_json(value)
end

local function json_decode(value)
  local ok, decoded = pcall(helpers.json_to_table, value)
  if ok then
    return decoded
  end
  return nil, decoded
end

local function bridge_print(payload)
  local line = json_encode(payload)
  if rcon and rcon.print then
    rcon.print(line)
  else
    game.print(line)
  end
end

local function ensure_storage()
  storage.fc = storage.fc or {}
  local state = storage.fc
  state.version = state.version or MOD_VERSION
  state.schema_version = state.schema_version or 1
  state.paused = state.paused or false
  state.events = state.events or {}
  state.plans = state.plans or {}
  state.tasks = state.tasks or {}
  state.supply_chests = state.supply_chests or {}
  state.input_endpoints = state.input_endpoints or {}
  state.input_rate_allocations = state.input_rate_allocations or {}
  state.fluid_endpoints = state.fluid_endpoints or {}
  state.fluid_rate_allocations = state.fluid_rate_allocations or {}
  state.topology_drafts = state.topology_drafts or {}
  state.catalog_profiles = state.catalog_profiles or {}
  state.catalog_ledgers = state.catalog_ledgers or {}
  state.architecture_quotes = state.architecture_quotes or {}
  state.module_templates = state.module_templates or {}
  state.module_instances = state.module_instances or {}
  state.rail_networks = state.rail_networks or {}
  state.rail_services = state.rail_services or {}
  state.rail_deliveries = state.rail_deliveries or {}
  state.world_profiles = state.world_profiles or {}
  state.survey_sectors = state.survey_sectors or {}
  state.resource_patches = state.resource_patches or {}
  state.bootstrap_states = state.bootstrap_states or {}
  state.geometry_template_catalog =
    state.geometry_template_catalog or {}
  state.fixture_rail_feeder_repairs =
    state.fixture_rail_feeder_repairs or {}
  state.fixture_intermediate_flow_repairs =
    state.fixture_intermediate_flow_repairs or {}
  state.workers = state.workers or {}
  state.reservations = state.reservations or {}
  state.executed_actions = state.executed_actions or {}
  state.idempotency = state.idempotency or {}
  state.idempotency_order = state.idempotency_order or {}
  state.conversations = state.conversations or {}
  state.personalities = state.personalities or {}
  state.alerts = state.alerts or {}
  state.missions = state.missions or {}
  state.mission_grants = state.mission_grants or {}
  state.research_actions = state.research_actions or {}
  state.capability_fingerprints = state.capability_fingerprints or {}
  state.preview_renderings = state.preview_renderings or {}
  state.gui_open = state.gui_open or {}
  state.path_requests = state.path_requests or {}
  state.next_event_id = state.next_event_id or 1
  state.next_plan_sequence = state.next_plan_sequence or 1
  state.next_worker_sequence = state.next_worker_sequence or 1
  state.next_mission_sequence = state.next_mission_sequence or 1
  state.next_resource_patch_sequence =
    state.next_resource_patch_sequence or 1
  state.last_service_tick = state.last_service_tick or nil
  if state.schema_version < 2 then
    for key, worker in pairs(state.workers) do
      worker.id = worker.id or ("legacy-" .. tostring(key))
      worker.owner_player = worker.owner_player or 0
      worker.force = worker.force or tostring(key)
      worker.slot = worker.slot or 1
    end
    state.schema_version = 2
  end
  if state.schema_version < 3 then
    for _, task in pairs(state.tasks) do
      task.work_packages = task.work_packages or {}
      task.verification = task.verification or {}
      task.verification_state = task.verification_state or {}
    end
    state.schema_version = 3
  end
  if state.schema_version < 4 then
    for _, plan in pairs(state.plans) do
      plan.production_blocks = plan.production_blocks or {}
      plan.material_flows = plan.material_flows or {}
      plan.input_allocations = plan.input_allocations or {}
    end
    for _, task in pairs(state.tasks) do
      task.dependency_waits = task.dependency_waits or {}
      task.verification = task.verification or {}
      task.verification.targets = task.verification.targets or {}
      task.verification_state = task.verification_state or {}
      task.verification_state.samples_by_item =
        task.verification_state.samples_by_item or {}
      task.verification_state.measured_rates =
        task.verification_state.measured_rates or {}
    end
    state.schema_version = 4
  end
  if state.schema_version < 5 then
    for mission_id, mission in pairs(state.missions) do
      mission.id = mission.id or mission_id
      mission.status = mission.status or "drafted"
      mission.stages = mission.stages or {}
      mission.current_stage_id = mission.current_stage_id or ""
      mission.consumed_materials = mission.consumed_materials or {}
      mission.consumed_power_kw = mission.consumed_power_kw or 0
      mission.consumed_area_tiles = mission.consumed_area_tiles or 0
      mission.active_plan_ids = mission.active_plan_ids or {}
      mission.research_plans = mission.research_plans or {}
      mission.input_allocations = mission.input_allocations or {}
      mission.capability_fingerprint = mission.capability_fingerprint or ""
      mission.revision = mission.revision or 1
      mission.blocker = mission.blocker or ""
    end
    state.schema_version = 5
  end
  if state.schema_version < 6 then
    state.fluid_endpoints = state.fluid_endpoints or {}
    state.fluid_rate_allocations = state.fluid_rate_allocations or {}
    state.topology_drafts = state.topology_drafts or {}
    for _, plan in pairs(state.plans) do
      plan.fluid_endpoints = plan.fluid_endpoints or {}
      plan.fluid_allocations = plan.fluid_allocations or {}
    end
    for _, mission in pairs(state.missions) do
      mission.fluid_allocations = mission.fluid_allocations or {}
    end
    state.schema_version = 6
  end
  if state.schema_version < 7 then
    state.catalog_profiles = state.catalog_profiles or {}
    state.catalog_ledgers = state.catalog_ledgers or {}
    state.architecture_quotes = state.architecture_quotes or {}
    state.module_templates = state.module_templates or {}
    state.module_instances = state.module_instances or {}
    state.rail_networks = state.rail_networks or {}
    for mission_id, mission in pairs(state.missions) do
      mission.catalog_ledger = mission.catalog_ledger or nil
      mission.architecture_quotes = mission.architecture_quotes or {}
      mission.module_instances = mission.module_instances or {}
      mission.rail_network_ids = mission.rail_network_ids or {}
      mission.requested_architecture =
        mission.requested_architecture or ""
      if mission.catalog_ledger ~= nil then
        state.catalog_ledgers[mission_id] = mission.catalog_ledger
      end
      for _, instance in ipairs(mission.module_instances) do
        if trim(instance.id) ~= "" then
          state.module_instances[tostring(instance.id)] = instance
        end
      end
    end
    state.schema_version = 7
  end
  if state.schema_version < 8 then
    state.world_profiles = state.world_profiles or {}
    state.survey_sectors = state.survey_sectors or {}
    state.resource_patches = state.resource_patches or {}
    state.bootstrap_states = state.bootstrap_states or {}
    state.next_resource_patch_sequence =
      state.next_resource_patch_sequence or 1
    state.schema_version = 8
  end
  if state.schema_version < 9 then
    state.geometry_template_catalog =
      state.geometry_template_catalog or {}
    for _, bootstrap in pairs(state.bootstrap_states) do
      bootstrap.mode = bootstrap.mode or (
        bootstrap.synthetic_start and "headless-marker" or "joined"
      )
      bootstrap.mission_id = bootstrap.mission_id or ""
      bootstrap.mission_envelope_hash =
        bootstrap.mission_envelope_hash or ""
      bootstrap.active_plan_id = bootstrap.active_plan_id or ""
      bootstrap.inventory_manifest_hash =
        bootstrap.inventory_manifest_hash or ""
      bootstrap.inventory_ledger =
        bootstrap.inventory_ledger or {
          initial = bootstrap.initial_inventory or {},
          current = bootstrap.initial_inventory or {},
          produced = {},
          consumed = {},
          reserved = {}
        }
      bootstrap.survey_queue = bootstrap.survey_queue or {}
      bootstrap.action_progress = bootstrap.action_progress or {}
      bootstrap.phase_checkpoints =
        bootstrap.phase_checkpoints or {}
      bootstrap.checkpoint = bootstrap.checkpoint or {}
      bootstrap.worker_ids = bootstrap.worker_ids or {}
      bootstrap.worker_state = bootstrap.worker_state or {}
      bootstrap.depot = bootstrap.depot or {}
      bootstrap.depot_unit_number =
        tonumber(bootstrap.depot_unit_number) or 0
      bootstrap.verification_state =
        bootstrap.verification_state or {}
      bootstrap.measured_rates = bootstrap.measured_rates or {}
      bootstrap.craft_trigger_progress =
        bootstrap.craft_trigger_progress or {}
      bootstrap.selected_patch_ids =
        bootstrap.selected_patch_ids or {}
      bootstrap.selected_site = bootstrap.selected_site or {}
      bootstrap.blocker = bootstrap.blocker or ""
      bootstrap.updated_tick =
        tonumber(bootstrap.updated_tick) or game.tick
    end
    state.schema_version = 9
  end
  return state
end

local function add_event(event_type, payload)
  local state = ensure_storage()
  local event = payload or {}
  event.id = state.next_event_id
  event.type = event_type
  event.tick = game.tick
  state.next_event_id = state.next_event_id + 1
  table.insert(state.events, event)
  return event
end

local function add_conversation_turn(player_index, role, content)
  if player_index == nil or content == nil or tostring(content) == "" then
    return
  end
  local state = ensure_storage()
  local key = tostring(player_index)
  state.conversations[key] = state.conversations[key] or {}
  local turns = state.conversations[key]
  table.insert(turns, {
    role = tostring(role or "assistant"),
    content = tostring(content),
    tick = game.tick
  })
  while #turns > 40 do
    table.remove(turns, 1)
  end
end

local function remember_idempotent_response(key, response)
  if key == nil or trim(key) == "" then
    return
  end
  local state = ensure_storage()
  if state.idempotency[key] == nil then
    table.insert(state.idempotency_order, key)
  end
  state.idempotency[key] = {tick = game.tick, response = response}
  while #state.idempotency_order > MAX_IDEMPOTENCY_RECORDS do
    local expired = table.remove(state.idempotency_order, 1)
    state.idempotency[expired] = nil
  end
end

local function position_to_table(position)
  if position == nil then
    return {x = 0, y = 0}
  end
  return {x = position.x, y = position.y}
end

local function bounding_box_to_table(box)
  if box == nil then
    return nil
  end
  return {
    left_top = position_to_table(box.left_top or box[1]),
    right_bottom = position_to_table(box.right_bottom or box[2])
  }
end

local function table_to_position(position)
  if type(position) ~= "table" then
    return nil
  end
  if position.x ~= nil and position.y ~= nil then
    return {x = position.x, y = position.y}
  end
  if position[1] ~= nil and position[2] ~= nil then
    return {x = position[1], y = position[2]}
  end
  return nil
end

local function find_player(index)
  if index == nil then
    return nil
  end
  return game.get_player(index)
end

local function print_to_player(player, message)
  if player and player.valid then
    player.print(message)
  else
    game.print(message)
  end
end

local function get_force(force_name)
  if force_name ~= nil and game.forces[force_name] ~= nil then
    return game.forces[force_name]
  end
  return game.forces.player
end

local function get_surface(surface_name)
  if surface_name ~= nil and game.surfaces[surface_name] ~= nil then
    return game.surfaces[surface_name]
  end
  return game.surfaces.nauvis or game.surfaces[1]
end

local function resolve_entity(record, default_name)
  if record == nil then
    return nil
  end
  local unit_number = type(record) == "table" and record.unit_number or record
  local ok_direct, direct = pcall(function()
    return game.get_entity_by_unit_number(tonumber(unit_number))
  end)
  if ok_direct and direct ~= nil and direct.valid then
    return direct
  end
  if type(record) ~= "table" then
    return nil
  end
  local surface = get_surface(record.surface)
  local position = table_to_position(record.position)
  local name = record.name or record.entity_name or default_name
  if position ~= nil and name ~= nil then
    local exact = surface.find_entity(name, position)
    if exact ~= nil and exact.valid and
      (unit_number == nil or exact.unit_number == tonumber(unit_number)) then
      return exact
    end
  end
  if name == nil then
    return nil
  end
  local filter = {name = name}
  if record.force ~= nil and record.force ~= "" then
    filter.force = record.force
  end
  for _, entity in pairs(surface.find_entities_filtered(filter)) do
    if entity.valid and entity.unit_number == tonumber(unit_number) then
      return entity
    end
  end
  return nil
end

local function distance(a, b)
  if a == nil or b == nil then
    return 999999
  end
  local dx = (a.x or a[1] or 0) - (b.x or b[1] or 0)
  local dy = (a.y or a[2] or 0) - (b.y or b[2] or 0)
  return math.sqrt(dx * dx + dy * dy)
end

local function direction_toward(from_position, to_position)
  local dx = (to_position.x or 0) - (from_position.x or 0)
  local dy = (to_position.y or 0) - (from_position.y or 0)
  local abs_x = math.abs(dx)
  local abs_y = math.abs(dy)
  if abs_x > abs_y * 2 then
    return dx > 0 and defines.direction.east or defines.direction.west
  end
  if abs_y > abs_x * 2 then
    return dy > 0 and defines.direction.south or defines.direction.north
  end
  if dx > 0 and dy > 0 then
    return defines.direction.southeast
  end
  if dx > 0 and dy <= 0 then
    return defines.direction.northeast
  end
  if dx <= 0 and dy > 0 then
    return defines.direction.southwest
  end
  return defines.direction.northwest
end

local function inventory_to_table(inventory)
  local counts = {}
  if inventory == nil or not inventory.valid then
    return counts
  end
  local contents = inventory.get_contents()
  for name, count in pairs(contents) do
    if type(count) == "table" and count.name ~= nil then
      counts[count.name] = (counts[count.name] or 0) + (count.count or 0)
    else
      counts[name] = count
    end
  end
  return counts
end

local function plan_count_by_status()
  local state = ensure_storage()
  local counts = {}
  for _, plan in pairs(state.plans) do
    local status = plan.status or "unknown"
    counts[status] = (counts[status] or 0) + 1
  end
  return counts
end

local function task_count_by_status()
  local state = ensure_storage()
  local counts = {}
  for _, task in pairs(state.tasks) do
    local status = task.status or "unknown"
    counts[status] = (counts[status] or 0) + 1
  end
  return counts
end

local function task_summary(task)
  local state = ensure_storage()
  for _, package in ipairs(task.work_packages or {}) do
    local seen = {}
    local history = {}
    for _, worker_id in ipairs(package.worker_history or {}) do
      worker_id = tostring(worker_id or "")
      if worker_id ~= "" and not seen[worker_id] then
        seen[worker_id] = true
        table.insert(history, worker_id)
      end
    end
    for _, action_id in ipairs(package.action_ids or {}) do
      local key = tostring(task.revision_hash or "") .. ":" ..
        tostring(action_id)
      local execution = state.executed_actions[key]
      local worker_id = execution and tostring(execution.worker_id or "") or ""
      if worker_id ~= "" and not seen[worker_id] then
        seen[worker_id] = true
        table.insert(history, worker_id)
      end
    end
    table.sort(history)
    package.worker_history = history
  end
  return {
    id = task.id,
    title = task.title,
    skill = task.skill,
    status = task.status,
    current_step = task.current_step,
    step_count = #(task.steps or {}),
    progress_note = task.progress_note,
    blocker = task.blocker,
    target_player = task.target_player,
    force = task.force,
    surface = task.surface,
    plan_id = task.plan_id,
    revision_hash = task.revision_hash,
    owner_player = task.owner_player or task.target_player,
    assigned_worker = task.assigned_worker,
    reservation_id = task.reservation_id,
    work_packages = task.work_packages or {},
    verification = task.verification or {},
    verification_state = task.verification_state or {},
    mission_id = task.mission_id or "",
    mission_stage_id = task.mission_stage_id or "",
    mission_envelope_hash = task.mission_envelope_hash or ""
  }
end

mission_api.runtime_work_package_summary = function(package)
  local batches = package.supply_batches or {}
  local current_batch = tonumber(package.current_batch) or 0
  local current_action = tonumber(package.current_action) or 0
  local completed_actions = current_action
  for index = 1, math.min(current_batch, #batches) do
    completed_actions = completed_actions + #(batches[index] or {})
  end
  local action_count = #(package.action_ids or {})
  if package.status == "complete" then
    completed_actions = action_count
  end
  return {
    id = package.id,
    status = package.status,
    blocker = package.blocker,
    assigned_worker = package.assigned_worker,
    worker_history = package.worker_history or {},
    current_batch = current_batch,
    current_action = current_action,
    supply_batch_count = #batches,
    action_count = action_count,
    completed_action_count = math.min(action_count, completed_actions),
    batch_supplied = package.batch_supplied == true,
    supplied_tick = package.supplied_tick,
    completed_tick = package.completed_tick
  }
end

mission_api.runtime_task_summary = function(task)
  local summary = task_summary(task)
  summary.goal = task.goal or ""
  summary.steps = task.steps or {}
  summary.required_items = task.required_items or {}
  summary.work_packages = {}
  for _, package in ipairs(task.work_packages or {}) do
    table.insert(
      summary.work_packages,
      mission_api.runtime_work_package_summary(package)
    )
  end
  return summary
end

local function task_details_text(task)
  if task == nil then
    return "Task not found."
  end
  local step_text = "no active step"
  local index = tonumber(task.current_step or 0) + 1
  if task.steps ~= nil and task.steps[index] ~= nil then
    step_text = tostring(task.steps[index].description or task.steps[index].id)
  end
  return task.id .. " [" .. tostring(task.status) .. "] " .. tostring(task.title) ..
    ". Step " .. tostring(task.current_step or 0) .. "/" .. tostring(#(task.steps or {})) ..
    ": " .. step_text .. ". " .. tostring(task.progress_note or "")
end

local function task_counts_text()
  local counts = task_count_by_status()
  return "Tasks awaiting/active/working/blocked/complete: " ..
    tostring(counts.awaiting_approval or 0) .. "/" ..
    tostring(counts.active or 0) .. "/" ..
    tostring(counts.working or 0) .. "/" ..
    tostring(counts.blocked or 0) .. "/" ..
    tostring(counts.complete or 0) .. "."
end

local function status_text()
  local state = ensure_storage()
  local counts = plan_count_by_status()
  local pending = counts.pending_approval or 0
  local approved = counts.approved or 0
  local applied = counts.applied or 0
  local blocked = counts.blocked or 0
  local paused = state.paused and "paused" or "active"
  return "Factorio Companion is " .. paused .. ". Events queued: " .. #state.events ..
    ". Plans pending/approved/applied/blocked: " .. pending .. "/" .. approved .. "/" .. applied .. "/" .. blocked .. ". " ..
    task_counts_text()
end

local function queue_order(player, text)
  local state = ensure_storage()
  if state.paused then
    print_to_player(player, "Factorio Companion is paused. Use /fc resume before sending new orders.")
    return
  end

  local event = add_event("user_order", {
    player_index = player.index,
    player_name = player.name,
    force = player.force.name,
    surface = player.surface.name,
    position = position_to_table(player.position),
    text = text
  })

  add_conversation_turn(player.index, "user", text)
  print_to_player(player, "Order queued as event " .. event.id .. ": " .. text)
end

local function approve_plan(player, plan_id)
  local state = ensure_storage()
  local plan = state.plans[plan_id]
  if plan == nil then
    print_to_player(player, "No plan found with id " .. plan_id .. ".")
    return
  end
  if plan.status ~= "pending_approval" then
    print_to_player(player, "Plan " .. plan_id .. " is " .. tostring(plan.status) .. " and cannot be approved.")
    return
  end
  if plan.target_player ~= nil and plan.target_player ~= player.index and not player.admin then
    print_to_player(player, "Only the plan owner or a server administrator can approve " .. plan_id .. ".")
    return
  end

  plan.status = "approved"
  plan.approved_by = player.name
  plan.approved_by_index = player.index
  plan.approved_tick = game.tick
  plan.approved_revision_hash = plan.revision_hash
  local task = nil
  if plan.protocol_version == 2 and plan.task_id ~= nil then
    task = state.tasks[plan.task_id]
    if task == nil or task.revision_hash ~= plan.revision_hash then
      plan.status = "blocked"
      plan.errors = {"matching task revision was not found"}
      print_to_player(player, "Plan " .. plan_id .. " is blocked because its task revision is missing.")
      return
    end
    task.status = "active"
    task.approved_by = player.name
    task.approved_by_index = player.index
    task.approved_tick = game.tick
    task.progress_note = "Approved and queued for a companion worker."
    if clear_plan_preview ~= nil then
      clear_plan_preview(player.index)
    end
  end
  add_event("plan_approved", {
    plan_id = plan_id,
    task_id = task and task.id or nil,
    revision_hash = plan.revision_hash,
    protocol_version = plan.protocol_version or 1,
    player_index = player.index,
    player_name = player.name
  })
  if plan.protocol_version == 2 then
    print_to_player(player, "Approved plan " .. plan_id .. ". Companion workers may now execute this revision.")
  else
    print_to_player(player, "Approved plan " .. plan_id .. ". The companion will apply ghosts shortly.")
  end
end

local function deny_plan(player, plan_id)
  local state = ensure_storage()
  local plan = state.plans[plan_id]
  if plan == nil then
    print_to_player(player, "No plan found with id " .. plan_id .. ".")
    return
  end
  if plan.target_player ~= nil and plan.target_player ~= player.index and not player.admin then
    print_to_player(player, "Only the plan owner or a server administrator can deny " .. plan_id .. ".")
    return
  end

  plan.status = "denied"
  plan.denied_by = player.name
  plan.denied_tick = game.tick
  add_event("plan_denied", {
    plan_id = plan_id,
    player_index = player.index,
    player_name = player.name
  })
  if clear_plan_preview ~= nil then
    clear_plan_preview(player.index)
  end
  if plan.task_id ~= nil and state.tasks[plan.task_id] ~= nil then
    local task = state.tasks[plan.task_id]
    task.status = "cancelled"
    task.progress_note = "Plan rejected by " .. player.name .. "."
    if release_task_reservation ~= nil then
      release_task_reservation(task, "cancelled")
    end
    if release_task_workers ~= nil then
      release_task_workers(task)
    end
  end
  print_to_player(player, "Denied plan " .. plan_id .. ".")
end

local function approve_task(player, task_id)
  local state = ensure_storage()
  local task = state.tasks[task_id]
  if task == nil then
    return false
  end
  if task.status ~= "awaiting_approval" and task.status ~= "drafted" then
    print_to_player(player, "Task " .. task_id .. " is " .. tostring(task.status) .. " and cannot be approved.")
    return true
  end
  local owner = task.owner_player or task.target_player
  if owner ~= nil and owner ~= 0 and owner ~= player.index and not player.admin then
    print_to_player(player, "Only the task owner or a server administrator can approve " .. task_id .. ".")
    return true
  end
  task.status = "active"
  task.approved_by = player.name
  task.approved_tick = game.tick
  add_event("task_approved", {
    task_id = task_id,
    player_index = player.index,
    player_name = player.name
  })
  print_to_player(player, "Approved task " .. task_id .. ". I will keep working until it completes or blocks.")
  return true
end

local function release_input_allocations(task)
  local state = ensure_storage()
  local plan = task.plan_id and state.plans[task.plan_id] or nil
  if plan == nil then
    return
  end
  local mission = state.missions[tostring(task.mission_id or "")]
  for _, allocation in ipairs(plan.input_allocations or {}) do
    local endpoint_id = tostring(allocation.endpoint_id or "")
    local rates = state.input_rate_allocations[endpoint_id]
    local rate = rates and tonumber(rates[tostring(plan.id)]) or nil
    if rate ~= nil then
      rates[tostring(plan.id)] = nil
      if next(rates) == nil then
        state.input_rate_allocations[endpoint_id] = nil
      end
    end
    if rate ~= nil and mission ~= nil and
      mission.input_allocations ~= nil and rate > 0 then
      mission.input_allocations[endpoint_id] = math.max(
        0,
        (tonumber(mission.input_allocations[endpoint_id]) or 0) - rate
      )
      if mission.input_allocations[endpoint_id] == 0 then
        mission.input_allocations[endpoint_id] = nil
      end
    end
  end
  for _, allocation in ipairs(plan.fluid_allocations or {}) do
    local endpoint_id = tostring(allocation.endpoint_id or "")
    local rates = state.fluid_rate_allocations[endpoint_id]
    local rate = rates and tonumber(rates[tostring(plan.id)]) or nil
    if rate ~= nil then
      rates[tostring(plan.id)] = nil
      if next(rates) == nil then
        state.fluid_rate_allocations[endpoint_id] = nil
      end
    end
    if rate ~= nil and mission ~= nil and
      mission.fluid_allocations ~= nil and rate > 0 then
      mission.fluid_allocations[endpoint_id] = math.max(
        0,
        (tonumber(mission.fluid_allocations[endpoint_id]) or 0) - rate
      )
      if mission.fluid_allocations[endpoint_id] == 0 then
        mission.fluid_allocations[endpoint_id] = nil
      end
    end
  end
end

local function release_unstarted_input_allocations(task)
  local state = ensure_storage()
  for _, record in pairs(state.executed_actions) do
    if tostring(record.task_id or "") == tostring(task.id or "") then
      return
    end
  end
  release_input_allocations(task)
end

local function cancel_task_record(task, actor_name, actor_index)
  local state = ensure_storage()
  release_unstarted_input_allocations(task)
  task.status = "cancelled"
  task.progress_note = "Cancelled by " .. actor_name .. "."
  if release_task_reservation ~= nil then
    release_task_reservation(task, "cancelled")
  end
  if release_task_workers ~= nil then
    release_task_workers(task)
  end
  local plan = task.plan_id and state.plans[task.plan_id] or nil
  if plan ~= nil and plan.revision_hash == task.revision_hash then
    plan.status = "cancelled"
    plan.cancelled_tick = game.tick
  end
  for service_id, service in pairs(state.rail_services) do
    if tostring(service.task_id or "") == tostring(task.id or "") then
      local surface = get_surface(service.surface)
      local force = get_force(service.force)
      for _, locomotive in ipairs(surface.find_entities_filtered({
        type = "locomotive",
        force = force
      })) do
        if locomotive.valid and locomotive.train ~= nil and
          tonumber(locomotive.train.id) == tonumber(service.train_id) then
          locomotive.train.manual_mode = true
          break
        end
      end
      service.status = "cancelled"
      service.cancelled_tick = game.tick
      state.rail_deliveries[service_id] =
        state.rail_deliveries[service_id] or {}
    end
  end
  add_event("task_cancelled", {
    task_id = task.id,
    player_index = actor_index,
    player_name = actor_name
  })
end

local function cancel_task(player, task_id)
  local state = ensure_storage()
  local task = state.tasks[task_id]
  if task == nil then
    print_to_player(player, "No task found with id " .. task_id .. ".")
    return
  end
  local owner = task.owner_player or task.target_player
  if owner ~= nil and owner ~= 0 and owner ~= player.index and not player.admin then
    print_to_player(player, "Only the task owner or a server administrator can cancel " .. task_id .. ".")
    return
  end
  cancel_task_record(task, player.name, player.index)
  print_to_player(player, "Cancelled task " .. task_id .. ".")
end

mission_api.owner = function(mission)
  if mission == nil then
    return 0
  end
  local spec = mission.spec or {}
  return tonumber(spec.owner_player or mission.owner_player) or 0
end

mission_api.force = function(mission)
  if mission == nil then
    return "player"
  end
  local spec = mission.spec or {}
  return tostring(spec.force or mission.force or "player")
end

mission_api.envelope_hash = function(mission)
  if mission == nil or mission.envelope == nil then
    return ""
  end
  return trim(mission.envelope.envelope_hash)
end

mission_api.stage_by_id = function(mission, stage_id)
  for _, stage in ipairs(mission and mission.stages or {}) do
    if tostring(stage.id or "") == tostring(stage_id or "") then
      return stage
    end
  end
  return nil
end

mission_api.approve = function(player, mission_id)
  local state = ensure_storage()
  local mission = state.missions[tostring(mission_id or "")]
  if mission == nil then
    print_to_player(player, "No mission found with id " .. tostring(mission_id) .. ".")
    return false
  end
  if mission.status ~= "drafted" and mission.status ~= "awaiting_approval" then
    print_to_player(
      player,
      "Mission " .. tostring(mission_id) .. " is " .. tostring(mission.status) ..
        " and cannot be approved."
    )
    return false
  end
  local owner = mission_api.owner(mission)
  if owner ~= 0 and owner ~= player.index and not player.admin then
    print_to_player(player, "Only the mission owner or a server administrator can approve it.")
    return false
  end
  local envelope_hash = mission_api.envelope_hash(mission)
  if envelope_hash == "" then
    print_to_player(player, "Mission approval is blocked because its envelope hash is missing.")
    return false
  end
  local grant = {
    mission_id = tostring(mission.id or mission_id),
    envelope_hash = envelope_hash,
    owner_player = owner,
    approved_by = player.name,
    approved_by_index = player.index,
    tick = game.tick,
    status = "active"
  }
  state.mission_grants[grant.mission_id] = grant
  mission.grant = grant
  mission.status = "active"
  mission.approved_tick = game.tick
  mission.approved_by = player.name
  if trim(mission.current_stage_id) == "" and (mission.stages or {})[1] ~= nil then
    mission.current_stage_id = tostring(mission.stages[1].id or "")
  end
  add_event("mission_approved", {
    mission_id = grant.mission_id,
    envelope_hash = envelope_hash,
    player_index = player.index,
    player_name = player.name
  })
  print_to_player(
    player,
    "Approved mission " .. grant.mission_id ..
      ". The companion may work only inside its mission envelope."
  )
  return true
end

mission_api.cancel_record = function(mission, actor_name, actor_index)
  if mission == nil then
    return
  end
  local state = ensure_storage()
  mission.status = "cancelled"
  mission.blocker = "Cancelled by " .. tostring(actor_name) .. "."
  mission.cancelled_tick = game.tick
  if mission.grant ~= nil then
    mission.grant.status = "cancelled"
  end
  local grant = state.mission_grants[tostring(mission.id or "")]
  if grant ~= nil then
    grant.status = "cancelled"
  end
  local plan_ids = {}
  for _, plan_id in ipairs(mission.active_plan_ids or {}) do
    plan_ids[tostring(plan_id)] = true
  end
  for _, stage in ipairs(mission.stages or {}) do
    if stage.status ~= "complete" then
      stage.status = "cancelled"
    end
    for _, plan_id in ipairs(stage.plan_ids or {}) do
      plan_ids[tostring(plan_id)] = true
    end
  end
  for plan_id, _ in pairs(plan_ids) do
    local plan = state.plans[plan_id]
    local task = plan and plan.task_id and state.tasks[plan.task_id] or nil
    if task ~= nil and task.status ~= "complete" and task.status ~= "cancelled" then
      cancel_task_record(task, actor_name, actor_index)
    end
  end
  add_event("mission_cancelled", {
    mission_id = tostring(mission.id or ""),
    player_index = actor_index,
    player_name = actor_name
  })
end

mission_api.cancel = function(player, mission_id)
  local mission = ensure_storage().missions[tostring(mission_id or "")]
  if mission == nil then
    print_to_player(player, "No mission found with id " .. tostring(mission_id) .. ".")
    return
  end
  local owner = mission_api.owner(mission)
  if owner ~= 0 and owner ~= player.index and not player.admin then
    print_to_player(player, "Only the mission owner or a server administrator can cancel it.")
    return
  end
  mission_api.cancel_record(mission, player.name, player.index)
  print_to_player(player, "Cancelled mission " .. tostring(mission_id) .. ".")
end

mission_api.list_text = function(player)
  local lines = {"Companion missions:"}
  local count = 0
  for _, mission_id in ipairs(sorted_keys(ensure_storage().missions)) do
    local mission = ensure_storage().missions[mission_id]
    if mission_api.owner(mission) == player.index or player.admin then
      count = count + 1
      local spec = mission.spec or {}
      table.insert(
        lines,
        " - " .. mission_id .. " [" .. tostring(mission.status or "drafted") .. "] " ..
          tostring(spec.title or spec.objective or "Untitled mission") ..
          "; stage " .. tostring(mission.current_stage_id or "not selected") ..
          (trim(mission.blocker) ~= "" and "; " .. tostring(mission.blocker) or "")
      )
    end
  end
  if count == 0 then
    table.insert(lines, " - none yet")
  end
  return table.concat(lines, "\n")
end

mission_api.owned_mission = function(player, mission_id, unapproved_only)
  local state = ensure_storage()
  if trim(mission_id) ~= "" then
    local mission = state.missions[trim(mission_id)]
    if mission ~= nil and
      (mission_api.owner(mission) == player.index or player.admin) then
      return mission
    end
    return nil
  end
  local selected
  for _, mission in pairs(state.missions) do
    local owned = mission_api.owner(mission) == player.index or player.admin
    local unapproved = mission.status == "drafted" or
      mission.status == "awaiting_approval"
    if owned and (not unapproved_only or unapproved) and
      (selected == nil or
        (tonumber(mission.created_tick) or 0) >
          (tonumber(selected.created_tick) or 0)) then
      selected = mission
    end
  end
  return selected
end

mission_api.catalog_text = function(mission)
  if mission == nil then
    return "No matching companion mission."
  end
  local spec = mission.spec or {}
  local ledger = mission.catalog_ledger
  local lines = {
    "Catalog mission " .. tostring(mission.id or spec.id or "") .. ":",
    " - profile " .. tostring(spec.catalog_profile or "none") ..
      " [" .. tostring(spec.catalog_profile_hash or "") .. "]",
    " - architecture " .. tostring(spec.architecture or "not selected")
  }
  if ledger == nil then
    table.insert(lines, " - no catalog ledger")
    return table.concat(lines, "\n")
  end
  table.insert(
    lines,
    " - " .. tostring(#(ledger.completed_items or {})) .. "/" ..
      tostring(#(ledger.targets or {})) .. " targets complete; status " ..
      tostring(ledger.status or "pending")
  )
  table.insert(
    lines,
    " - " .. tostring(#(ledger.researched_technologies or {})) ..
      " finite technologies recorded; launches " ..
      tostring(ledger.launch_count or 0)
  )
  return table.concat(lines, "\n")
end

local function task_list_text()
  local state = ensure_storage()
  local lines = {"Companion tasks:"}
  local any = false
  for _, task in pairs(state.tasks) do
    any = true
    table.insert(lines, " - " .. task_details_text(task))
  end
  if not any then
    table.insert(lines, " - none yet")
  end
  return table.concat(lines, "\n")
end

local function selected_supply_inventory(player)
  local entity = player.selected
  if entity == nil or not entity.valid then
    return nil, "Select a chest first, then run /fc supply add."
  end
  local ok, inventory = pcall(function()
    return entity.get_inventory(defines.inventory.chest)
  end)
  if not ok or inventory == nil or not inventory.valid then
    return nil, "Selected entity is not a chest with an inventory."
  end
  return entity, nil
end

local function supply_key(force_name)
  return force_name or "player"
end

local function register_supply_chest(player)
  local entity, error_message = selected_supply_inventory(player)
  if entity == nil then
    print_to_player(player, error_message)
    return
  end
  local state = ensure_storage()
  local key = supply_key(player.force.name)
  state.supply_chests[key] = state.supply_chests[key] or {}
  state.supply_chests[key][tostring(entity.unit_number)] = {
    unit_number = entity.unit_number,
    surface = entity.surface.name,
    position = position_to_table(entity.position),
    name = entity.name,
    entity_name = entity.name,
    force = player.force.name
  }
  print_to_player(player, "Registered " .. entity.name .. " as a companion supply chest.")
end

local function remove_supply_chest(player)
  local entity = player.selected
  if entity == nil or not entity.valid or entity.unit_number == nil then
    print_to_player(player, "Select a registered supply chest first.")
    return
  end
  local state = ensure_storage()
  local key = supply_key(player.force.name)
  if state.supply_chests[key] ~= nil then
    state.supply_chests[key][tostring(entity.unit_number)] = nil
  end
  print_to_player(player, "Removed selected chest from companion supply.")
end

local function supply_list_text(force_name)
  local state = ensure_storage()
  local chests = state.supply_chests[supply_key(force_name)] or {}
  local lines = {"Companion supply chests:"}
  local any = false
  for _, chest in pairs(chests) do
    any = true
    table.insert(lines, " - " .. tostring(chest.name) .. " #" .. tostring(chest.unit_number) ..
      " at " .. tostring(chest.position.x) .. "," .. tostring(chest.position.y))
  end
  if not any then
    table.insert(lines, " - none registered")
  end
  return table.concat(lines, "\n")
end

mission_api.store_input_endpoint = function(
  entity,
  item,
  rate,
  owner_player,
  endpoint_id
)
  if entity == nil or not entity.valid or entity.unit_number == nil then
    return false, "input endpoint entity is unavailable"
  end
  if prototypes.item[item] == nil or tonumber(rate) == nil or tonumber(rate) <= 0 then
    return false, "input endpoint item and rate are invalid"
  end
  local ok_inventory, inventory = pcall(function()
    return entity.get_inventory(defines.inventory.chest)
  end)
  if not ok_inventory or inventory == nil or not inventory.valid then
    return false, "input endpoint entity is not a chest"
  end
  endpoint_id = trim(endpoint_id)
  if endpoint_id == "" then
    endpoint_id = "fc-input-" .. tostring(entity.unit_number) .. "-" .. item
  end
  local state = ensure_storage()
  local existing = state.input_endpoints[endpoint_id]
  if existing ~= nil then
    if existing.unit_number == entity.unit_number and
      existing.item == item and
      tonumber(existing.rate_per_minute) == tonumber(rate) then
      return true, existing, true
    end
    return false, "input endpoint ID already binds another contract"
  end
  local endpoint = {
    id = endpoint_id,
    item = item,
    rate_per_minute = tonumber(rate),
    unit_number = entity.unit_number,
    name = entity.name,
    position = position_to_table(entity.position),
    direction = entity.direction or defines.direction.east,
    force = entity.force.name,
    surface = entity.surface.name,
    owner_player = tonumber(owner_player) or 0,
    created_tick = game.tick
  }
  state.input_endpoints[endpoint_id] = endpoint
  return true, endpoint, false
end

local function register_input_endpoint(player, parameters)
  local entity, error_message = selected_supply_inventory(player)
  if entity == nil then
    print_to_player(player, error_message)
    return
  end
  local item, rate_text = split_first(trim(parameters))
  local rate = tonumber(rate_text)
  if item == "" or prototypes.item[item] == nil or rate == nil or rate <= 0 then
    print_to_player(player, "Usage: /fc input add <item-name> <rate-per-minute>")
    return
  end
  local ok, endpoint_or_error = mission_api.store_input_endpoint(
    entity,
    item,
    rate,
    player.index,
    nil
  )
  if not ok then
    print_to_player(player, endpoint_or_error)
    return
  end
  print_to_player(
    player,
    "Registered " .. entity.name .. " as " .. item .. " input at " .. tostring(rate) .. "/min."
  )
end

local function remove_input_endpoint(player, endpoint_id)
  local state = ensure_storage()
  local removed = 0
  if endpoint_id ~= nil and trim(endpoint_id) ~= "" then
    local endpoint = state.input_endpoints[trim(endpoint_id)]
    if endpoint ~= nil and
      (endpoint.owner_player == player.index or endpoint.force == player.force.name or player.admin) then
      state.input_endpoints[trim(endpoint_id)] = nil
      removed = 1
    end
  else
    local selected = player.selected
    if selected == nil or not selected.valid or selected.unit_number == nil then
      print_to_player(player, "Select a registered input chest or provide its endpoint ID.")
      return
    end
    for id, endpoint in pairs(state.input_endpoints) do
      if endpoint.unit_number == selected.unit_number and
        (endpoint.owner_player == player.index or player.admin) then
        state.input_endpoints[id] = nil
        removed = removed + 1
      end
    end
  end
  print_to_player(player, "Removed " .. tostring(removed) .. " input endpoint(s).")
end

local function input_list_text(player)
  local lines = {"Companion production inputs:"}
  local count = 0
  for id, endpoint in pairs(ensure_storage().input_endpoints) do
    if endpoint.force == player.force.name and endpoint.surface == player.surface.name then
      count = count + 1
      table.insert(
        lines,
        " - " .. id .. ": " .. endpoint.item .. " at " ..
          tostring(endpoint.rate_per_minute) .. "/min (" ..
          tostring(endpoint.position.x) .. "," .. tostring(endpoint.position.y) .. ")"
      )
    end
  end
  if count == 0 then
    table.insert(lines, " - none registered on this surface")
  end
  return table.concat(lines, "\n")
end

mission_api.fluid_connection_for_entity = function(entity, fluidbox_index)
  local connection_position = nil
  local connection_direction = nil
  local ok_connections, connections = pcall(function()
    return entity.fluidbox.get_pipe_connections(fluidbox_index)
  end)
  if ok_connections and type(connections) == "table" then
    for _, connection in pairs(connections) do
      local position =
        connection.target_position or connection.position
      if position ~= nil then
        connection_position = position_to_table(position)
        local dx = position.x - entity.position.x
        local dy = position.y - entity.position.y
        if math.abs(dx) >= math.abs(dy) then
          connection_direction =
            dx >= 0 and defines.direction.east or defines.direction.west
        else
          connection_direction =
            dy >= 0 and defines.direction.south or defines.direction.north
        end
        break
      end
    end
  end
  return connection_position, connection_direction
end

mission_api.store_fluid_endpoint = function(
  entity,
  fluid,
  rate,
  owner_player,
  endpoint_id
)
  if entity == nil or not entity.valid or entity.unit_number == nil then
    return false, "fluid endpoint entity is unavailable"
  end
  if prototypes.fluid[fluid] == nil or tonumber(rate) == nil or
    tonumber(rate) <= 0 then
    return false, "fluid endpoint fluid and rate are invalid"
  end
  local ok_fluidbox, fluidbox = pcall(function()
    return entity.fluidbox
  end)
  if not ok_fluidbox or fluidbox == nil or #fluidbox == 0 then
    return false, "fluid endpoint entity has no fluid connection"
  end
  local ok_contents, contents = pcall(function()
    return entity.get_fluid_contents()
  end)
  if ok_contents and type(contents) == "table" then
    for name, amount in pairs(contents) do
      if name ~= fluid and (tonumber(amount) or 0) > 0 then
        return false, "fluid endpoint currently contains " .. tostring(name)
      end
    end
  end

  local fluidbox_index = 1
  local temperature = nil
  for index = 1, #fluidbox do
    local current = fluidbox[index]
    if current ~= nil and current.name == fluid then
      fluidbox_index = index
      temperature = tonumber(current.temperature)
      break
    end
  end
  local connection_position, connection_direction =
    mission_api.fluid_connection_for_entity(entity, fluidbox_index)
  endpoint_id = trim(endpoint_id)
  if endpoint_id == "" then
    endpoint_id =
      "fc-fluid-" .. tostring(entity.unit_number) .. "-" .. fluid
  end
  local state = ensure_storage()
  local existing = state.fluid_endpoints[endpoint_id]
  if existing ~= nil then
    if existing.unit_number == entity.unit_number and
      existing.fluid == fluid and
      tonumber(existing.rate_per_minute) == tonumber(rate) then
      return true, existing, true
    end
    return false, "fluid endpoint ID already binds another contract"
  end
  local endpoint = {
    id = endpoint_id,
    fluid = fluid,
    rate_per_minute = tonumber(rate),
    unit_number = entity.unit_number,
    name = entity.name,
    position = position_to_table(entity.position),
    direction = entity.direction or defines.direction.east,
    force = entity.force.name,
    surface = entity.surface.name,
    owner_player = tonumber(owner_player) or 0,
    fluidbox_index = fluidbox_index,
    connection_position = connection_position,
    connection_direction = connection_direction,
    minimum_temperature = temperature,
    maximum_temperature = temperature,
    created_tick = game.tick
  }
  state.fluid_endpoints[endpoint_id] = endpoint
  return true, endpoint, false
end

mission_api.register_fluid_endpoint = function(player, parameters)
  local entity = player.selected
  if entity == nil or not entity.valid or entity.unit_number == nil or
    entity.force.name ~= player.force.name then
    print_to_player(
      player,
      "Select a same-force tank, pipe, pump, or fluid machine first."
    )
    return
  end
  local fluid, rate_text = split_first(trim(parameters))
  local rate = tonumber(rate_text)
  if fluid == "" or prototypes.fluid[fluid] == nil or
    rate == nil or rate <= 0 then
    print_to_player(
      player,
      "Usage: /fc fluid add <fluid-name> <rate-per-minute>"
    )
    return
  end
  local ok, endpoint_or_error = mission_api.store_fluid_endpoint(
    entity,
    fluid,
    rate,
    player.index,
    nil
  )
  if not ok then
    print_to_player(player, endpoint_or_error)
    return
  end
  print_to_player(
    player,
    "Registered " .. entity.name .. " as " .. fluid ..
      " input at " .. tostring(rate) .. "/min."
  )
end

mission_api.remove_fluid_endpoint = function(player, endpoint_id)
  local state = ensure_storage()
  local removed = 0
  if endpoint_id ~= nil and trim(endpoint_id) ~= "" then
    local endpoint = state.fluid_endpoints[trim(endpoint_id)]
    if endpoint ~= nil and
      (endpoint.owner_player == player.index or
        endpoint.force == player.force.name or player.admin) then
      state.fluid_endpoints[trim(endpoint_id)] = nil
      removed = 1
    end
  else
    local selected = player.selected
    if selected == nil or not selected.valid or selected.unit_number == nil then
      print_to_player(
        player,
        "Select a registered fluid endpoint or provide its endpoint ID."
      )
      return
    end
    for id, endpoint in pairs(state.fluid_endpoints) do
      if endpoint.unit_number == selected.unit_number and
        (endpoint.owner_player == player.index or player.admin) then
        state.fluid_endpoints[id] = nil
        removed = removed + 1
      end
    end
  end
  print_to_player(player, "Removed " .. tostring(removed) ..
    " fluid endpoint(s).")
end

local function fluid_list_text(player)
  local lines = {"Companion fluid inputs:"}
  local count = 0
  for id, endpoint in pairs(ensure_storage().fluid_endpoints) do
    if endpoint.force == player.force.name and
      endpoint.surface == player.surface.name then
      count = count + 1
      table.insert(
        lines,
        " - " .. id .. ": " .. endpoint.fluid .. " at " ..
          tostring(endpoint.rate_per_minute) .. "/min (" ..
          tostring(endpoint.position.x) .. "," ..
          tostring(endpoint.position.y) .. ")"
      )
    end
  end
  if count == 0 then
    table.insert(lines, " - none registered on this surface")
  end
  return table.concat(lines, "\n")
end

local function worker_status_text(player_index, force_name)
  local state = ensure_storage()
  local lines = {"Companion workers:"}
  local count = 0
  for _, worker in pairs(state.workers) do
    if (worker.owner_player or 0) == player_index and (worker.force or force_name) == force_name then
      count = count + 1
      local entity = resolve_entity(worker, "character")
      if entity == nil or not entity.valid then
        table.insert(lines, " - " .. tostring(worker.id or "worker") .. " is missing")
      else
        table.insert(lines, " - " .. tostring(worker.id or "worker") .. " at " ..
          string.format("%.1f", entity.position.x) .. "," .. string.format("%.1f", entity.position.y) ..
          " on " .. entity.surface.name .. "; " .. tostring(worker.status or "idle") ..
          "; task " .. tostring(worker.current_task or "none"))
      end
    end
  end
  if count == 0 then
    table.insert(lines, " - none spawned yet")
  end
  return table.concat(lines, "\n")
end

local function handle_fc(command)
  ensure_storage()
  local player = find_player(command.player_index)
  if player == nil then
    bridge_print({ok = false, error = "/fc is intended for in-game players."})
    return
  end

  local parameter = trim(command.parameter)
  if parameter == "" then
    if toggle_companion_gui ~= nil then
      toggle_companion_gui(player)
    else
      print_to_player(player, status_text())
    end
    return
  end
  if parameter == "status" then
    print_to_player(player, status_text())
    return
  end

  local first, rest = split_first(parameter)
  local action = string.lower(first)
  rest = trim(rest)

  if action == "approve" then
    if rest == "" then
      print_to_player(player, "Usage: /fc approve <task-id|plan-id>")
      return
    end
    if approve_task(player, rest) then
      return
    end
    approve_plan(player, rest)
    return
  end

  if action == "cancel" then
    if rest == "" then
      print_to_player(player, "Usage: /fc cancel <task-id>")
      return
    end
    cancel_task(player, rest)
    return
  end

  if action == "tasks" then
    print_to_player(player, task_list_text())
    return
  end

  if action == "missions" then
    print_to_player(player, mission_api.list_text(player))
    return
  end

  if action == "mission" then
    local mission_action, mission_parameters = split_first(rest)
    mission_action = string.lower(mission_action)
    mission_parameters = trim(mission_parameters)
    local mission_id = mission_parameters
    if mission_action == "approve" and mission_id ~= "" then
      mission_api.approve(player, mission_id)
    elseif mission_action == "cancel" and mission_id ~= "" then
      mission_api.cancel(player, mission_id)
    elseif mission_action == "status" and mission_id ~= "" then
      local mission = ensure_storage().missions[mission_id]
      if mission == nil then
        print_to_player(player, "No mission found with id " .. mission_id .. ".")
      else
        local spec = mission.spec or {}
        print_to_player(
          player,
          mission_id .. " [" .. tostring(mission.status) .. "] " ..
            tostring(spec.objective or spec.title or "") .. "; stage " ..
            tostring(mission.current_stage_id or "not selected") .. "; " ..
            tostring(mission.blocker or "")
        )
      end
    elseif mission_action == "architecture" then
      local architecture, requested_mission_id =
        split_first(mission_parameters)
      local mission = mission_api.owned_mission(
        player,
        requested_mission_id,
        true
      )
      local ok, result = mission_api.request_architecture(
        mission,
        architecture,
        player.index
      )
      if ok then
        print_to_player(
          player,
          "Requested " .. result ..
            " architecture. The companion will stage a new hashed mission revision."
        )
      else
        print_to_player(player, tostring(result))
      end
    elseif mission_action == "catalog" then
      local mission = mission_api.owned_mission(
        player,
        mission_parameters,
        false
      )
      print_to_player(player, mission_api.catalog_text(mission))
    else
      print_to_player(
        player,
        "Usage: /fc mission approve|cancel|status <mission-id> | " ..
          "architecture <auto|hybrid-rail|rail-city-block|main-bus> " ..
          "[mission-id] | catalog [mission-id]"
      )
    end
    return
  end

  if action == "bootstrap" then
    local bootstrap_action, bootstrap_parameters =
      split_first(rest)
    bootstrap_action = string.lower(bootstrap_action)
    bootstrap_parameters = trim(bootstrap_parameters)
    if bootstrap_action == "start" then
      local requested_mission_id = ""
      local clear_wrecks = false
      local invalid_parameter = ""
      for token in string.gmatch(bootstrap_parameters, "%S+") do
        if token == "--clear-wrecks" or token == "clear-wrecks" then
          clear_wrecks = true
        elseif requested_mission_id == "" then
          requested_mission_id = token
        else
          invalid_parameter = token
          break
        end
      end
      if invalid_parameter ~= "" then
        print_to_player(
          player,
          "Usage: /fc bootstrap start [--clear-wrecks] [mission-id]"
        )
        return
      end
      local selected = nil
      for mission_id, mission in pairs(
        ensure_storage().missions
      ) do
        if (
          requested_mission_id == "" or
          mission_id == requested_mission_id
        ) and
          mission_api.owner(mission) == player.index and
          mission_api.force(mission) == player.force.name and
          mission.status == "active" and
          mission_api.value_in_list(
            (mission.envelope or {}).approved_surfaces,
            player.surface.name
          ) then
          selected = mission
          break
        end
      end
      if selected == nil then
        print_to_player(
          player,
          "Approve a bootstrap mission first, then use " ..
            "/fc bootstrap start [--clear-wrecks] [mission-id]."
        )
      else
        local result = mission_api.bridge_bootstrap_start({
          player_index = player.index,
          force = player.force.name,
          surface = player.surface.name,
          mission_id = tostring(selected.id or selected.spec.id),
          envelope_hash = mission_api.envelope_hash(selected),
          clear_wrecks = clear_wrecks
        })
        if result.ok then
          print_to_player(
            player,
            "Bootstrap started with physical worker " ..
              tostring(
                (
                  result.bootstrap_state.worker_ids or {}
                )[1] or "pending"
              ) .. "; neutral wreck clearing " ..
              (
                result.bootstrap_state.clear_wrecks and
                "enabled." or "disabled."
              )
          )
        else
          print_to_player(player, tostring(result.error))
        end
      end
    elseif bootstrap_action == "status" or
      bootstrap_action == "" then
      local result = mission_api.bridge_bootstrap_status({
        player_index = player.index,
        force = player.force.name,
        surface = player.surface.name
      })
      local bootstrap = result.bootstrap_state
      if bootstrap == nil then
        print_to_player(player, "No bootstrap is active on this surface.")
      else
        print_to_player(
          player,
          tostring(bootstrap.id) .. " [" ..
            tostring(bootstrap.status) .. "] phase " ..
            tostring(bootstrap.stage) .. "; " ..
            tostring(bootstrap.blocker or "") ..
            "; wreck clearing " ..
            (bootstrap.clear_wrecks and "enabled" or "disabled")
        )
      end
    elseif bootstrap_action == "cancel" then
      local result = mission_api.bridge_bootstrap_cancel({
        player_index = player.index,
        force = player.force.name,
        surface = player.surface.name
      })
      print_to_player(
        player,
        result.ok and "Bootstrap cancelled." or tostring(result.error)
      )
    else
      print_to_player(
        player,
        "Usage: /fc bootstrap start [--clear-wrecks] [mission-id]|status|cancel"
      )
    end
    return
  end

  if action == "task" then
    if rest == "" then
      print_to_player(player, "Usage: /fc task <task-id>")
      return
    end
    print_to_player(player, task_details_text(ensure_storage().tasks[rest]))
    return
  end

  if action == "supply" then
    local supply_action = string.lower(split_first(rest))
    if supply_action == "add" then
      register_supply_chest(player)
    elseif supply_action == "remove" then
      remove_supply_chest(player)
    elseif supply_action == "list" or supply_action == "" then
      print_to_player(player, supply_list_text(player.force.name))
    else
      print_to_player(player, "Usage: /fc supply add|remove|list")
    end
    return
  end

  if action == "input" then
    local input_action, input_parameters = split_first(rest)
    input_action = string.lower(input_action)
    if input_action == "add" then
      register_input_endpoint(player, input_parameters)
    elseif input_action == "remove" then
      remove_input_endpoint(player, input_parameters)
    elseif input_action == "list" or input_action == "" then
      print_to_player(player, input_list_text(player))
    else
      print_to_player(player, "Usage: /fc input add <item> <rate/min>|remove [id]|list")
    end
    return
  end

  if action == "fluid" then
    local fluid_action, fluid_parameters = split_first(rest)
    fluid_action = string.lower(fluid_action)
    if fluid_action == "add" then
      mission_api.register_fluid_endpoint(player, fluid_parameters)
    elseif fluid_action == "remove" then
      mission_api.remove_fluid_endpoint(player, fluid_parameters)
    elseif fluid_action == "list" or fluid_action == "" then
      print_to_player(player, fluid_list_text(player))
    else
      print_to_player(
        player,
        "Usage: /fc fluid add <fluid> <rate/min>|remove [id]|list"
      )
    end
    return
  end

  if action == "worker" then
    local worker_action = string.lower(split_first(rest))
    if worker_action == "status" or worker_action == "" then
      print_to_player(player, worker_status_text(player.index, player.force.name))
    else
      print_to_player(player, "Usage: /fc worker status")
    end
    return
  end

  if action == "panel" then
    if toggle_companion_gui ~= nil then
      toggle_companion_gui(player)
    end
    return
  end

  if action == "persona" then
    if rest == "" then
      print_to_player(player, "Current companion persona: " ..
        tostring(ensure_storage().personalities[tostring(player.index)] or "practical teammate"))
      return
    end
    ensure_storage().personalities[tostring(player.index)] = rest
    add_event("persona_updated", {
      player_index = player.index,
      player_name = player.name,
      persona = rest
    })
    print_to_player(player, "Companion persona updated.")
    return
  end

  if action == "preview" then
    local plan = ensure_storage().plans[rest]
    if plan == nil then
      print_to_player(player, "No plan found with id " .. rest .. ".")
    elseif plan.target_player ~= player.index and not player.admin then
      print_to_player(player, "Only the plan owner or an administrator can preview " .. rest .. ".")
    else
      local rendered = render_plan_preview and render_plan_preview(plan) or 0
      print_to_player(player, "Rendered " .. tostring(rendered) .. " preview entities for " .. rest .. ".")
    end
    return
  end

  if action == "plans" then
    local lines = {"Companion plans:"}
    for _, plan in pairs(ensure_storage().plans) do
      if plan.target_player == player.index or player.admin then
        table.insert(lines, " - " .. tostring(plan.id) .. " [" .. tostring(plan.status) .. "] " ..
          tostring(plan.title or "Untitled"))
      end
    end
    print_to_player(player, table.concat(lines, "\n"))
    return
  end

  if action == "alerts" then
    local lines = {"Companion alerts:"}
    for _, alert in pairs(ensure_storage().alerts) do
      if alert.player_index == player.index or alert.player_index == 0 or player.admin then
        table.insert(lines, " - [" .. string.upper(tostring(alert.severity)) .. "] " .. tostring(alert.message))
      end
    end
    print_to_player(player, table.concat(lines, "\n"))
    return
  end

  if action == "deny" then
    if rest == "" then
      print_to_player(player, "Usage: /fc deny <plan-id>")
      return
    end
    deny_plan(player, rest)
    return
  end

  if action == "pause" then
    ensure_storage().paused = true
    add_event("paused", {player_index = player.index, player_name = player.name})
    print_to_player(player, "Factorio Companion paused.")
    return
  end

  if action == "resume" then
    ensure_storage().paused = false
    add_event("resumed", {player_index = player.index, player_name = player.name})
    print_to_player(player, "Factorio Companion resumed.")
    return
  end

  queue_order(player, parameter)
end

local function inventory_counts(player)
  local counts = {}
  local inventory = player.get_main_inventory and player.get_main_inventory()
  if inventory == nil or not inventory.valid then
    return counts
  end

  local contents = inventory.get_contents()
  for name, count in pairs(contents) do
    if type(count) == "table" and count.name ~= nil then
      counts[count.name] = (counts[count.name] or 0) + (count.count or 0)
    else
      counts[name] = count
    end
  end
  return counts
end

local function researched_technologies(force)
  local technologies = {}
  for name, technology in pairs(force.technologies) do
    if technology.researched then
      table.insert(technologies, name)
    end
  end
  table.sort(technologies)
  return technologies
end

local function nearby_entity_summary(surface, force, position, radius)
  local area = {
    {position.x - radius, position.y - radius},
    {position.x + radius, position.y + radius}
  }
  local entities = surface.find_entities_filtered({area = area, force = force})
  local by_name = {}
  local by_type = {}
  local limit = math.min(#entities, MAX_SNAPSHOT_ENTITIES)
  for index = 1, limit do
    local entity = entities[index]
    by_name[entity.name] = (by_name[entity.name] or 0) + 1
    by_type[entity.type] = (by_type[entity.type] or 0) + 1
  end
  return {
    radius = radius,
    sampled = limit,
    total = #entities,
    by_name = by_name,
    by_type = by_type
  }
end

local function enemy_summary(surface, position, radius)
  local area = {
    {position.x - radius, position.y - radius},
    {position.x + radius, position.y + radius}
  }
  return {
    radius = radius,
    enemy_units = surface.count_entities_filtered({area = area, force = "enemy", type = {"unit", "unit-spawner", "turret"}})
  }
end

local function surface_names()
  local names = {}
  for _, surface in pairs(game.surfaces) do
    table.insert(names, surface.name)
  end
  return names
end

local function planet_names()
  local names = {}
  if game.planets == nil then
    return names
  end
  for name, _ in pairs(game.planets) do
    table.insert(names, name)
  end
  return names
end

local function top_flow_rates(statistics, prototype_table, limit)
  local values = {}
  local precision = defines.flow_precision_index.one_minute or 1
  for name, _ in pairs(prototype_table or {}) do
    local ok_input, input = pcall(function()
      return statistics.get_flow_count({
        name = name,
        category = "input",
        precision_index = precision
      })
    end)
    local ok_output, output = pcall(function()
      return statistics.get_flow_count({
        name = name,
        category = "output",
        precision_index = precision
      })
    end)
    input = ok_input and input or 0
    output = ok_output and output or 0
    if math.abs(input) > 0.001 or math.abs(output) > 0.001 then
      table.insert(values, {name = name, input_per_minute = input, output_per_minute = output})
    end
  end
  table.sort(values, function(a, b)
    return math.max(math.abs(a.input_per_minute), math.abs(a.output_per_minute)) >
      math.max(math.abs(b.input_per_minute), math.abs(b.output_per_minute))
  end)
  local result = {}
  for index = 1, math.min(limit or 50, #values) do
    result[values[index].name] = {
      input_per_minute = values[index].input_per_minute,
      output_per_minute = values[index].output_per_minute
    }
  end
  return result
end

local function production_summary(force, surface)
  local result = {items = {}, fluids = {}}
  local ok_items, item_statistics = pcall(function()
    return force.get_item_production_statistics(surface)
  end)
  if ok_items and item_statistics ~= nil then
    result.items = top_flow_rates(item_statistics, prototypes.item, 60)
  end
  local ok_fluids, fluid_statistics = pcall(function()
    return force.get_fluid_production_statistics(surface)
  end)
  if ok_fluids and fluid_statistics ~= nil then
    result.fluids = top_flow_rates(fluid_statistics, prototypes.fluid, 40)
  end
  return result
end

local function machine_and_power_summary(force, surface, center, radius)
  local area = {
    {center.x - radius, center.y - radius},
    {center.x + radius, center.y + radius}
  }
  local entities = surface.find_entities_filtered({
    area = area,
    force = force,
    type = {
      "assembling-machine",
      "furnace",
      "mining-drill",
      "lab",
      "agricultural-tower",
      "rocket-silo",
      "generator",
      "reactor",
      "solar-panel",
      "accumulator"
    }
  })
  local status = {
    total = 0,
    working = 0,
    no_power = 0,
    low_power = 0,
    no_input = 0,
    full_output = 0,
    other = 0
  }
  local generated_joules_per_tick = 0
  for index = 1, math.min(#entities, MAX_SNAPSHOT_ENTITIES) do
    local entity = entities[index]
    status.total = status.total + 1
    local entity_status = entity.status
    if entity_status == defines.entity_status.working or entity_status == defines.entity_status.normal then
      status.working = status.working + 1
    elseif entity_status == defines.entity_status.no_power then
      status.no_power = status.no_power + 1
    elseif entity_status == defines.entity_status.low_power then
      status.low_power = status.low_power + 1
    elseif entity_status == defines.entity_status.no_ingredients or
      entity_status == defines.entity_status.no_input_fluid or
      entity_status == defines.entity_status.item_ingredient_shortage then
      status.no_input = status.no_input + 1
    elseif entity_status == defines.entity_status.full_output then
      status.full_output = status.full_output + 1
    else
      status.other = status.other + 1
    end
    local ok_energy, generated = pcall(function()
      return entity.energy_generated_last_tick
    end)
    if ok_energy and generated ~= nil then
      generated_joules_per_tick = generated_joules_per_tick + generated
    end
  end
  local powered = status.total - status.no_power - status.low_power
  local satisfaction = status.total > 0 and powered / status.total or 1
  return status, {
    satisfaction = satisfaction,
    sampled_entities = status.total,
    generated_watts = generated_joules_per_tick * 60
  }
end

local function logistic_summary(player)
  local result = {available = false, items = {}}
  local ok, network = pcall(function()
    return player.surface.find_logistic_network_by_position(player.position, player.force)
  end)
  if not ok or network == nil then
    return result
  end
  result.available = true
  local ok_contents, contents = pcall(function()
    return network.get_contents()
  end)
  if ok_contents and contents ~= nil then
    result.items = inventory_to_table(contents)
    if next(result.items) == nil then
      for key, value in pairs(contents) do
        if type(value) == "table" and value.name ~= nil then
          result.items[value.name] = (result.items[value.name] or 0) + (value.count or 0)
        elseif type(value) == "number" then
          result.items[tostring(key)] = value
        end
      end
    end
  end
  return result
end

local function platform_summaries()
  local result = {}
  for force_name, force in pairs(game.forces) do
    local ok, platforms = pcall(function()
      return force.platforms
    end)
    if ok and platforms ~= nil then
      for _, platform in pairs(platforms) do
        table.insert(result, {
          name = platform.name,
          force = force_name,
          surface = platform.surface and platform.surface.name or nil,
          space_location = platform.space_location and platform.space_location.name or nil,
          destination = platform.destination and platform.destination.name or nil,
          paused = platform.paused or false
        })
      end
    end
  end
  return result
end

local function supply_summaries()
  local state = ensure_storage()
  local result = {}
  for force_name, chests in pairs(state.supply_chests) do
    result[force_name] = {}
    for unit_number, chest in pairs(chests) do
      local entity = resolve_entity(chest)
      if entity ~= nil and entity.valid then
        local inventory = entity.get_inventory(defines.inventory.chest)
        table.insert(result[force_name], {
          unit_number = entity.unit_number,
          name = entity.name,
          surface = entity.surface.name,
          position = position_to_table(entity.position),
          inventory = inventory_to_table(inventory)
        })
      end
    end
  end
  return result
end

local function input_endpoint_summaries(force_name, surface_name, player_index)
  local result = {}
  local state = ensure_storage()
  local endpoints = state.input_endpoints
  for _, id in ipairs(sorted_keys(endpoints)) do
    local endpoint = endpoints[id]
    local entity = resolve_entity(endpoint)
    if entity ~= nil and entity.valid and
      (force_name == nil or force_name == "" or endpoint.force == force_name) and
      (surface_name == nil or surface_name == "" or endpoint.surface == surface_name) and
      (player_index == nil or player_index == 0 or
        endpoint.owner_player == player_index or endpoint.force == force_name) then
      endpoint.position = position_to_table(entity.position)
      endpoint.direction = entity.direction or endpoint.direction
      local summary = {}
      for key, value in pairs(endpoint) do
        summary[key] = value
      end
      local allocated = 0
      for _, rate in pairs(state.input_rate_allocations[id] or {}) do
        allocated = allocated + (tonumber(rate) or 0)
      end
      local capacity = math.min(
        120,
        math.max(0, tonumber(endpoint.rate_per_minute) or 0)
      )
      local egress_available = true
      local egress_inserter_position =
        table_to_position(endpoint.egress_inserter_position)
      local egress_belt_position =
        table_to_position(endpoint.egress_belt_position)
      if egress_inserter_position ~= nil or egress_belt_position ~= nil then
        if egress_inserter_position == nil or egress_belt_position == nil then
          egress_available = false
        else
          egress_available = entity.surface.can_place_entity({
            name = "inserter",
            position = egress_inserter_position,
            direction = tonumber(endpoint.egress_direction) or
              defines.direction.east,
            force = entity.force
          }) and entity.surface.can_place_entity({
            name = "transport-belt",
            position = egress_belt_position,
            direction = tonumber(endpoint.egress_direction) or
              defines.direction.east,
            force = entity.force
          })
          local offset = ({
            [defines.direction.north] = {x = 0, y = -1},
            [defines.direction.east] = {x = 1, y = 0},
            [defines.direction.south] = {x = 0, y = 1},
            [defines.direction.west] = {x = -1, y = 0}
          })[
            tonumber(endpoint.egress_direction) or defines.direction.east
          ]
          if egress_available and offset ~= nil then
            for distance = 3, 6 do
              if not entity.surface.can_place_entity({
                name = "transport-belt",
                position = {
                  x = entity.position.x + offset.x * distance,
                  y = entity.position.y + offset.y * distance
                },
                direction = tonumber(endpoint.egress_direction) or
                  defines.direction.east,
                force = entity.force
              }) then
                egress_available = false
                break
              end
            end
          end
        end
      end
      summary.allocated_rate_per_minute = allocated
      summary.egress_available = egress_available
      summary.available_rate_per_minute =
        egress_available and math.max(0, capacity - allocated) or 0
      table.insert(result, summary)
    end
  end
  return result
end

mission_api.fluid_endpoint_summaries = function(
  force_name,
  surface_name,
  player_index
)
  local result = {}
  local state = ensure_storage()
  local endpoints = state.fluid_endpoints
  for _, id in ipairs(sorted_keys(endpoints)) do
    local endpoint = endpoints[id]
    local entity = resolve_entity(endpoint)
    if entity ~= nil and entity.valid and
      (force_name == nil or force_name == "" or
        endpoint.force == force_name) and
      (surface_name == nil or surface_name == "" or
        endpoint.surface == surface_name) and
      (player_index == nil or player_index == 0 or
        endpoint.owner_player == player_index or
        endpoint.force == force_name) then
      endpoint.position = position_to_table(entity.position)
      endpoint.direction = entity.direction or endpoint.direction
      local connection_position, connection_direction =
        mission_api.fluid_connection_for_entity(
          entity,
          tonumber(endpoint.fluidbox_index) or 1
        )
      endpoint.connection_position =
        connection_position or endpoint.connection_position
      endpoint.connection_direction =
        connection_direction or endpoint.connection_direction
      local summary = {}
      for key, value in pairs(endpoint) do
        summary[key] = value
      end
      local allocated = 0
      for _, rate in pairs(state.fluid_rate_allocations[id] or {}) do
        allocated = allocated + (tonumber(rate) or 0)
      end
      local capacity = math.max(
        0,
        tonumber(endpoint.rate_per_minute) or 0
      )
      summary.allocated_rate_per_minute = allocated
      summary.available_rate_per_minute =
        math.max(0, capacity - allocated)
      local ok_contents, contents = pcall(function()
        return entity.get_fluid_contents()
      end)
      summary.contents =
        ok_contents and type(contents) == "table" and contents or {}
      table.insert(result, summary)
    end
  end
  return result
end

local function site_context_summary(
  force,
  surface,
  center,
  radius,
  resource_sample_limit
)
  radius = math.max(16, math.min(384, tonumber(radius) or 96))
  resource_sample_limit = math.max(
    16,
    math.min(
      MAX_SITE_CONTEXT_RESOURCE_SAMPLES_PER_NAME,
      math.floor(tonumber(resource_sample_limit) or 256)
    )
  )
  local area = {
    {center.x - radius, center.y - radius},
    {center.x + radius, center.y + radius}
  }
  local blockers = {}
  local blocker_total = 0
  local power_poles = {}
  local power_producers = {}
  local resource_totals = {}
  local resource_samples = {}
  local resource_samples_by_name = {}
  local gatherables = {}
  local water_samples = {}
  local water_rows = {}
  local water_coverage_complete = true
  local offshore_pump_placements = {}
  local rail_infrastructure = {
    rails = {},
    signals = {},
    stops = {},
    rolling_stock = {}
  }
  local function mineable_products(prototype)
    local result = {}
    local properties = prototype and prototype.mineable_properties or nil
    for _, product in ipairs(properties and properties.products or {}) do
      table.insert(result, {
        type = tostring(product.type or "item"),
        name = tostring(product.name or ""),
        amount = tonumber(product.amount),
        amount_min = tonumber(product.amount_min),
        amount_max = tonumber(product.amount_max),
        probability = tonumber(product.probability) or 1
      })
    end
    return result
  end
  local entities = surface.find_entities_filtered({area = area})
  table.sort(entities, function(left, right)
    local left_dx = left.position.x - center.x
    local left_dy = left.position.y - center.y
    local right_dx = right.position.x - center.x
    local right_dy = right.position.y - center.y
    local left_distance = left_dx * left_dx + left_dy * left_dy
    local right_distance = right_dx * right_dx + right_dy * right_dy
    if left_distance ~= right_distance then
      return left_distance < right_distance
    end
    if left.position.y ~= right.position.y then
      return left.position.y < right.position.y
    end
    if left.position.x ~= right.position.x then
      return left.position.x < right.position.x
    end
    if left.name ~= right.name then
      return left.name < right.name
    end
    return tostring(left.unit_number or "") < tostring(right.unit_number or "")
  end)
  local function fish_shore_candidates(entity)
    local candidates = {}
    local offsets = {}
    for dx = -10, 10 do
      for dy = -10, 10 do
        local distance_squared = dx * dx + dy * dy
        if distance_squared > 0 and distance_squared <= 100 then
          table.insert(offsets, {
            dx = dx,
            dy = dy,
            distance_squared = distance_squared
          })
        end
      end
    end
    table.sort(offsets, function(left, right)
      if left.distance_squared ~= right.distance_squared then
        return left.distance_squared < right.distance_squared
      end
      if left.dy ~= right.dy then
        return left.dy < right.dy
      end
      return left.dx < right.dx
    end)
    local chest_names = {}
    for _, name in ipairs({"steel-chest", "iron-chest", "wooden-chest"}) do
      if prototypes.entity[name] ~= nil then
        table.insert(chest_names, name)
      end
    end
    local egress_vectors = {
      {dx = 0, dy = -1, direction = defines.direction.north},
      {dx = 1, dy = 0, direction = defines.direction.east},
      {dx = 0, dy = 1, direction = defines.direction.south},
      {dx = -1, dy = 0, direction = defines.direction.west}
    }
    for _, offset in ipairs(offsets) do
      local chest_position = {
        x = math.floor(entity.position.x) + offset.dx + 0.5,
        y = math.floor(entity.position.y) + offset.dy + 0.5
      }
      for _, chest_name in ipairs(chest_names) do
        if surface.can_place_entity({
          name = chest_name,
          position = chest_position,
          force = force,
          build_check_type = defines.build_check_type.manual
        }) then
          for _, vector in ipairs(egress_vectors) do
            local inserter_position = {
              x = chest_position.x + vector.dx,
              y = chest_position.y + vector.dy
            }
            local belt_position = {
              x = chest_position.x + vector.dx * 2,
              y = chest_position.y + vector.dy * 2
            }
            local corridor_clear = surface.can_place_entity({
              name = "inserter",
              position = inserter_position,
              direction = vector.direction,
              force = force,
              build_check_type = defines.build_check_type.manual
            }) and surface.can_place_entity({
              name = "transport-belt",
              position = belt_position,
              direction = vector.direction,
              force = force,
              build_check_type = defines.build_check_type.manual
            })
            for distance_index = 3, 6 do
              local corridor_position = {
                x = chest_position.x + vector.dx * distance_index,
                y = chest_position.y + vector.dy * distance_index
              }
              corridor_clear = corridor_clear and surface.can_place_entity({
                name = "transport-belt",
                position = corridor_position,
                direction = vector.direction,
                force = force,
                build_check_type = defines.build_check_type.manual
              })
            end
            if corridor_clear then
              table.insert(candidates, {
                chest_name = chest_name,
                position = position_to_table(chest_position),
                egress_direction = vector.direction,
                egress_inserter_position =
                  position_to_table(inserter_position),
                egress_belt_position = position_to_table(belt_position),
                gather_distance = math.sqrt(offset.distance_squared)
              })
              if #candidates >= 8 then
                return candidates
              end
            end
          end
        end
      end
    end
    return candidates
  end
  for _, entity in ipairs(surface.find_entities_filtered({
    area = area,
    type = "electric-pole",
    force = force
  })) do
    if #power_poles >= MAX_SITE_CONTEXT_ENTITIES then
      break
    end
    if entity.valid then
      local copper_connection_count = 0
      pcall(function()
        local connector = entity.get_wire_connector(
          defines.wire_connector_id.pole_copper,
          false
        )
        copper_connection_count = connector and
          tonumber(connector.connection_count) or 0
      end)
      table.insert(power_poles, {
        name = entity.name,
        unit_number = entity.unit_number,
        position = position_to_table(entity.position),
        bounding_box = bounding_box_to_table(entity.bounding_box),
        electric_network_id = mission_api.safe_property(
          entity,
          "electric_network_id",
          nil
        ),
        copper_connection_count = copper_connection_count
      })
    end
  end
  for _, entity_type in ipairs({
    "electric-energy-interface",
    "generator",
    "solar-panel",
    "burner-generator",
    "fusion-generator"
  }) do
    for _, entity in ipairs(surface.find_entities_filtered({
      area = area,
      type = entity_type,
      force = force
    })) do
      if entity.valid and #power_producers < MAX_SITE_CONTEXT_ENTITIES then
        table.insert(power_producers, {
          name = entity.name,
          type = entity.type,
          unit_number = entity.unit_number,
          position = position_to_table(entity.position),
          electric_network_id = mission_api.safe_property(
            entity,
            "electric_network_id",
            nil
          ),
          energy = tonumber(mission_api.safe_property(entity, "energy", 0)) or 0
        })
      end
    end
  end
  for _, entity in ipairs(entities) do
    if entity.valid and entity.type == "fish" and
      #gatherables < MAX_SITE_CONTEXT_ENTITIES then
      table.insert(gatherables, {
        id = string.format(
          "%s:%.3f:%.3f",
          entity.name,
          entity.position.x,
          entity.position.y
        ),
        name = entity.name,
        type = entity.type,
        unit_number = entity.unit_number,
        position = position_to_table(entity.position),
        item = "raw-fish",
        amount = 1,
        shore_candidates = fish_shore_candidates(entity)
      })
    end
    if entity.valid and entity.force == force then
      if entity.type == "straight-rail" or
        entity.type == "curved-rail-a" or
        entity.type == "curved-rail-b" or
        entity.type == "half-diagonal-rail" or
        entity.type == "elevated-straight-rail" or
        entity.type == "elevated-curved-rail-a" or
        entity.type == "elevated-curved-rail-b" or
        entity.type == "elevated-half-diagonal-rail" then
        if #rail_infrastructure.rails < MAX_SITE_CONTEXT_ENTITIES then
          local ok_length, segment_length = pcall(function()
            return entity.get_rail_segment_length()
          end)
          table.insert(rail_infrastructure.rails, {
            name = entity.name,
            type = entity.type,
            unit_number = entity.unit_number,
            position = position_to_table(entity.position),
            direction = entity.direction,
            segment_length =
              ok_length and tonumber(segment_length) or nil,
            trains_in_block = tonumber(
              mission_api.safe_property(
                entity,
                "trains_in_block",
                0
              )
            ) or 0
          })
        end
      elseif entity.type == "rail-signal" or
        entity.type == "rail-chain-signal" then
        if #rail_infrastructure.signals < MAX_SITE_CONTEXT_ENTITIES then
          local ok_rails, connected_rails = pcall(function()
            return entity.get_connected_rails()
          end)
          table.insert(rail_infrastructure.signals, {
            name = entity.name,
            type = entity.type,
            unit_number = entity.unit_number,
            position = position_to_table(entity.position),
            direction = entity.direction,
            connected_rail_count =
              ok_rails and #(connected_rails or {}) or 0,
            signal_state = mission_api.safe_property(
              entity,
              "signal_state",
              nil
            )
          })
        end
      elseif entity.type == "train-stop" then
        if #rail_infrastructure.stops < MAX_SITE_CONTEXT_ENTITIES then
          local connected = mission_api.safe_property(
            entity,
            "connected_rail",
            nil
          )
          table.insert(rail_infrastructure.stops, {
            name = entity.name,
            type = entity.type,
            unit_number = entity.unit_number,
            position = position_to_table(entity.position),
            direction = entity.direction,
            station_name = mission_api.safe_property(
              entity,
              "backer_name",
              ""
            ),
            connected_rail_unit_number =
              connected and connected.unit_number or nil,
            connected_rail_position =
              connected and position_to_table(connected.position) or nil
          })
        end
      elseif entity.type == "locomotive" or
        entity.type == "cargo-wagon" or
        entity.type == "fluid-wagon" or
        entity.type == "artillery-wagon" then
        if #rail_infrastructure.rolling_stock <
          MAX_SITE_CONTEXT_ENTITIES then
          local train = mission_api.safe_property(
            entity,
            "train",
            nil
          )
          table.insert(rail_infrastructure.rolling_stock, {
            name = entity.name,
            type = entity.type,
            unit_number = entity.unit_number,
            position = position_to_table(entity.position),
            direction = entity.direction,
            train_id = train and train.id or nil,
            train_state = train and train.state or nil,
            manual_mode = train and train.manual_mode or nil,
            has_path = train and train.has_path or nil,
            station_name = train and train.station and
              train.station.backer_name or nil
          })
        end
      end
    end
    if entity.valid and entity.type ~= "electric-pole" and
      entity.type ~= "character" and entity.type ~= "resource" and
      entity.type ~= "item-entity" and entity.type ~= "corpse" and
      entity.type ~= "fish" then
      blocker_total = blocker_total + 1
      if #blockers < MAX_SITE_CONTEXT_ENTITIES then
        table.insert(blockers, {
          name = entity.name,
          type = entity.type,
          unit_number = entity.unit_number,
          force = entity.force and entity.force.name or nil,
          position = position_to_table(entity.position),
          bounding_box = bounding_box_to_table(entity.bounding_box),
          direction = entity.direction,
          mineable_products = mineable_products(entity.prototype),
          belt_to_ground_type = entity.type == "underground-belt" and
            mission_api.safe_property(entity, "belt_to_ground_type", nil) or nil
        })
      end
    end
  end
  local resources = surface.find_entities_filtered({
    area = area,
    type = "resource"
  })
  table.sort(resources, function(left, right)
    if left.name ~= right.name then
      return left.name < right.name
    end
    local left_dx = left.position.x - center.x
    local left_dy = left.position.y - center.y
    local right_dx = right.position.x - center.x
    local right_dy = right.position.y - center.y
    local left_distance = left_dx * left_dx + left_dy * left_dy
    local right_distance = right_dx * right_dx + right_dy * right_dy
    if left_distance ~= right_distance then
      return left_distance < right_distance
    end
    if left.position.y ~= right.position.y then
      return left.position.y < right.position.y
    end
    if left.position.x ~= right.position.x then
      return left.position.x < right.position.x
    end
    return tostring(left.unit_number or "") < tostring(right.unit_number or "")
  end)
  for _, entity in ipairs(resources) do
    if entity.valid then
      local name = tostring(entity.name)
      local placeable_entities = {}
      if prototypes.entity["electric-mining-drill"] ~= nil then
        placeable_entities["electric-mining-drill"] =
          surface.can_place_entity({
            name = "electric-mining-drill",
            position = entity.position,
            force = force,
            build_check_type = defines.build_check_type.manual
          })
      end
      local aggregate = resource_totals[name]
      if aggregate == nil then
        aggregate = {
          name = name,
          entity_count = 0,
          amount = 0,
          minimum_x = entity.position.x,
          minimum_y = entity.position.y,
          maximum_x = entity.position.x,
          maximum_y = entity.position.y
        }
        resource_totals[name] = aggregate
      end
      aggregate.entity_count = aggregate.entity_count + 1
      aggregate.amount = aggregate.amount + (tonumber(entity.amount) or 0)
      aggregate.minimum_x = math.min(aggregate.minimum_x, entity.position.x)
      aggregate.minimum_y = math.min(aggregate.minimum_y, entity.position.y)
      aggregate.maximum_x = math.max(aggregate.maximum_x, entity.position.x)
      aggregate.maximum_y = math.max(aggregate.maximum_y, entity.position.y)
      if #resource_samples < MAX_SITE_CONTEXT_RESOURCE_SAMPLES then
        table.insert(resource_samples, {
          name = name,
          amount = tonumber(entity.amount) or 0,
          position = position_to_table(entity.position),
          placeable_entities = placeable_entities
        })
      end
      resource_samples_by_name[name] = resource_samples_by_name[name] or {}
      if #resource_samples_by_name[name] < resource_sample_limit then
        table.insert(resource_samples_by_name[name], {
          amount = tonumber(entity.amount) or 0,
          position = position_to_table(entity.position),
          placeable_entities = placeable_entities
        })
      end
    end
  end
  local resource_sample_count = 0
  local resource_samples_truncated_by_name = {}
  for name, aggregate in pairs(resource_totals) do
    resource_sample_count = resource_sample_count + aggregate.entity_count
    resource_samples_truncated_by_name[name] =
      aggregate.entity_count > #(resource_samples_by_name[name] or {})
  end
  local resource_patches = {}
  for _, name in ipairs(sorted_keys(resource_totals)) do
    local aggregate = resource_totals[name]
    aggregate.center = {
      x = (aggregate.minimum_x + aggregate.maximum_x) / 2,
      y = (aggregate.minimum_y + aggregate.maximum_y) / 2
    }
    aggregate.bounding_box = {
      left_top_x = aggregate.minimum_x,
      left_top_y = aggregate.minimum_y,
      right_bottom_x = aggregate.maximum_x,
      right_bottom_y = aggregate.maximum_y
    }
    table.insert(resource_patches, aggregate)
  end
  local resource_patch_clusters = {}
  for _, name in ipairs(sorted_keys(resource_samples_by_name)) do
    local samples = resource_samples_by_name[name] or {}
    local visited = {}
    for start_index = 1, #samples do
      if not visited[start_index] then
        local queue = {start_index}
        local queue_index = 1
        visited[start_index] = true
        local cluster = {
          name = name,
          entity_count = 0,
          amount = 0,
          minimum_x = nil,
          minimum_y = nil,
          maximum_x = nil,
          maximum_y = nil
        }
        while queue_index <= #queue do
          local sample_index = queue[queue_index]
          queue_index = queue_index + 1
          local sample = samples[sample_index]
          local position = table_to_position(sample.position)
          if position ~= nil then
            cluster.entity_count = cluster.entity_count + 1
            cluster.amount = cluster.amount +
              (tonumber(sample.amount) or 0)
            cluster.minimum_x = math.min(
              cluster.minimum_x or position.x,
              position.x
            )
            cluster.minimum_y = math.min(
              cluster.minimum_y or position.y,
              position.y
            )
            cluster.maximum_x = math.max(
              cluster.maximum_x or position.x,
              position.x
            )
            cluster.maximum_y = math.max(
              cluster.maximum_y or position.y,
              position.y
            )
            for candidate_index = 1, #samples do
              if not visited[candidate_index] then
                local candidate = table_to_position(
                  samples[candidate_index].position
                )
                if candidate ~= nil and
                  math.abs(candidate.x - position.x) <=
                    12 and
                  math.abs(candidate.y - position.y) <=
                    12 then
                  visited[candidate_index] = true
                  table.insert(queue, candidate_index)
                end
              end
            end
          end
        end
        if cluster.entity_count > 0 then
          cluster.center = {
            x = (cluster.minimum_x + cluster.maximum_x) / 2,
            y = (cluster.minimum_y + cluster.maximum_y) / 2
          }
          cluster.bounding_box = {
            left_top_x = cluster.minimum_x,
            left_top_y = cluster.minimum_y,
            right_bottom_x = cluster.maximum_x,
            right_bottom_y = cluster.maximum_y
          }
          table.insert(resource_patch_clusters, cluster)
        end
      end
    end
  end
  table.sort(resource_patch_clusters, function(left, right)
    if left.name ~= right.name then
      return left.name < right.name
    end
    if left.center.y ~= right.center.y then
      return left.center.y < right.center.y
    end
    return left.center.x < right.center.x
  end)
  local patch_counts = {}
  for _, patch in ipairs(resource_patch_clusters) do
    patch_counts[patch.name] = (patch_counts[patch.name] or 0) + 1
    patch.id = patch.name .. "-patch-" ..
      string.format("%03d", patch_counts[patch.name])
  end
  local tile_step = math.max(4, math.floor(radius / 32))
  for x = math.floor(center.x - radius), math.ceil(center.x + radius), tile_step do
    for y = math.floor(center.y - radius), math.ceil(center.y + radius), tile_step do
      if #water_samples >= 128 then
        break
      end
      local tile = surface.get_tile(x, y)
      if tile ~= nil and tile.valid and
        string.find(string.lower(tile.name), "water", 1, true) ~= nil then
        table.insert(water_samples, {x = x, y = y, tile = tile.name})
      end
    end
    if #water_samples >= 128 then
      break
    end
  end
  local water_left = math.floor(center.x - radius)
  local water_right = math.ceil(center.x + radius)
  local water_top = math.floor(center.y - radius)
  local water_bottom = math.ceil(center.y + radius)
  for y = water_top, water_bottom do
    local run_start = nil
    for x = water_left, water_right do
      local tile = surface.get_tile(x, y)
      local is_water = tile ~= nil and tile.valid and
        string.find(string.lower(tile.name), "water", 1, true) ~= nil
      if is_water and run_start == nil then
        run_start = x
      elseif not is_water and run_start ~= nil then
        if #water_rows >= MAX_WATER_ROW_RUNS then
          water_coverage_complete = false
          break
        end
        table.insert(water_rows, {
          y = y,
          start_x = run_start,
          end_x = x - 1
        })
        run_start = nil
      end
    end
    if not water_coverage_complete then
      break
    end
    if run_start ~= nil then
      if #water_rows >= MAX_WATER_ROW_RUNS then
        water_coverage_complete = false
        break
      end
      table.insert(water_rows, {
        y = y,
        start_x = run_start,
        end_x = water_right
      })
    end
  end
  if prototypes.entity["offshore-pump"] ~= nil then
    local seen_placements = {}
    local offshore_candidates = {}
    for _, sample in ipairs(water_samples) do
      for dx = -2, 2 do
        for dy = -2, 2 do
          local position = {x = sample.x + dx + 0.5, y = sample.y + dy + 0.5}
          for _, direction in ipairs({
            defines.direction.north,
            defines.direction.east,
            defines.direction.south,
            defines.direction.west
          }) do
            local key = tostring(position.x) .. ":" .. tostring(position.y) ..
              ":" .. tostring(direction)
            if not seen_placements[key] and surface.can_place_entity({
              name = "offshore-pump",
              position = position,
              direction = direction,
              force = force,
              build_check_type = defines.build_check_type.manual
            }) then
              seen_placements[key] = true
              table.insert(offshore_candidates, {
                name = "offshore-pump",
                position = position_to_table(position),
                direction = direction,
                water_tile = sample.tile
              })
            end
          end
        end
      end
    end
    table.sort(offshore_candidates, function(left, right)
      local left_dx = left.position.x - center.x
      local left_dy = left.position.y - center.y
      local right_dx = right.position.x - center.x
      local right_dy = right.position.y - center.y
      local left_distance = left_dx * left_dx + left_dy * left_dy
      local right_distance = right_dx * right_dx + right_dy * right_dy
      if left_distance ~= right_distance then
        return left_distance < right_distance
      end
      if left.position.y ~= right.position.y then
        return left.position.y < right.position.y
      end
      if left.position.x ~= right.position.x then
        return left.position.x < right.position.x
      end
      return left.direction < right.direction
    end)
    for index = 1, math.min(16, #offshore_candidates) do
      table.insert(offshore_pump_placements, offshore_candidates[index])
    end
  end
  return {
    force = force.name,
    surface = surface.name,
    center = position_to_table(center),
    radius = radius,
    blockers = blockers,
    blockers_total = blocker_total,
    blockers_truncated = blocker_total > #blockers,
    power_poles = power_poles,
    power_producers = power_producers,
    resource_patches = resource_patches,
    resource_patch_clusters = resource_patch_clusters,
    resource_samples = resource_samples,
    resource_samples_by_name = resource_samples_by_name,
    resource_sample_limit = resource_sample_limit,
    resource_samples_truncated =
      resource_sample_count > #resource_samples,
    resource_samples_truncated_by_name =
      resource_samples_truncated_by_name,
    gatherables = gatherables,
    water_samples = water_samples,
    water_sample_step = tile_step,
    water_rows = water_rows,
    water_coverage_complete = water_coverage_complete,
    water_bounds = {
      left_top_x = water_left,
      left_top_y = water_top,
      right_bottom_x = water_right,
      right_bottom_y = water_bottom
    },
    offshore_pump_placements = offshore_pump_placements,
    rail_infrastructure = rail_infrastructure,
    input_endpoints = input_endpoint_summaries(force.name, surface.name, nil),
    fluid_endpoints =
      mission_api.fluid_endpoint_summaries(
        force.name,
        surface.name,
        nil
      )
  }
end

local function bridge_inputs(payload)
  local endpoints = input_endpoint_summaries(
    trim(payload.force),
    trim(payload.surface),
    tonumber(payload.player_index)
  )
  local first, last, next_cursor = page_bounds(payload, #endpoints)
  local result = {}
  for index = first, last do
    table.insert(result, endpoints[index])
  end
  return {ok = true, inputs = result, next_cursor = next_cursor}
end

local function bridge_fluid_inputs(payload)
  local endpoints = mission_api.fluid_endpoint_summaries(
    trim(payload.force),
    trim(payload.surface),
    tonumber(payload.player_index)
  )
  local first, last, next_cursor = page_bounds(payload, #endpoints)
  local result = {}
  for index = first, last do
    table.insert(result, endpoints[index])
  end
  return {
    ok = true,
    fluid_inputs = result,
    next_cursor = next_cursor
  }
end

local function bridge_site_context(payload)
  local force = get_force(payload.force)
  local surface = get_surface(payload.surface)
  local center = table_to_position(payload.center) or {x = 0, y = 0}
  return {
    ok = true,
    site_context = site_context_summary(
      force,
      surface,
      center,
      payload.radius,
      payload.resource_sample_limit
    )
  }
end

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
  state.workers[worker_id] = record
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
    state.workers[record.id] = nil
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
  for _, task in pairs(state.tasks or {}) do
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
    local task = state.tasks[tostring(committed.task_id or "")]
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

local function worker_summaries()
  local state = ensure_storage()
  local result = {}
  for key, worker in pairs(state.workers) do
    local entity = resolve_entity(worker, "character")
    if entity ~= nil and entity.valid then
      result[worker.id or key] = {
        id = worker.id or key,
        unit_number = entity.unit_number,
        owner_player = worker.owner_player or 0,
        force = worker.force or entity.force.name,
        surface = entity.surface.name,
        position = position_to_table(entity.position),
        inventory = inventory_to_table(entity.get_main_inventory()),
        status = worker.status,
        current_task = worker.current_task,
        current_package = worker.current_package,
        destination = worker.destination
      }
    end
  end
  return result
end

local function task_summaries()
  local state = ensure_storage()
  local result = {}
  for _, task in pairs(state.tasks) do
    table.insert(result, task_summary(task))
  end
  return result
end

local function build_snapshot(payload)
  local radius = tonumber(payload.radius) or 96
  if radius < 16 then
    radius = 16
  end
  if radius > 256 then
    radius = 256
  end

  local players = {}
  local production = {}
  local fluids = {}
  local power = {}
  local logistics = {}
  local machine_status = {}
  for _, player in pairs(game.connected_players) do
    local force = player.force
    local surface = player.surface
    local position = position_to_table(player.position)
    table.insert(players, {
      index = player.index,
      name = player.name,
      force = force.name,
      surface = surface.name,
      position = position,
      inventory = inventory_counts(player),
      pollution = surface.get_pollution(player.position),
      nearby_entities = nearby_entity_summary(surface, force, player.position, radius),
      nearby_enemies = enemy_summary(surface, player.position, radius * 2)
    })
    if production[surface.name] == nil then
      local flow = production_summary(force, surface)
      production[surface.name] = flow.items
      fluids[surface.name] = flow.fluids
      local statuses, power_summary = machine_and_power_summary(force, surface, player.position, radius)
      machine_status[surface.name] = statuses
      power[surface.name] = power_summary
    end
    logistics[tostring(player.index)] = logistic_summary(player)
  end

  local forces = {}
  for name, force in pairs(game.forces) do
    forces[name] = {
      current_research = force.current_research and force.current_research.name or nil,
      researched_technologies = researched_technologies(force)
    }
  end

  return {
    tick = game.tick,
    version = MOD_VERSION,
    surfaces = surface_names(),
    planets = planet_names(),
    players = players,
    forces = forces,
    paused = ensure_storage().paused,
    tasks = task_summaries(),
    supply_chests = supply_summaries(),
    input_endpoints = input_endpoint_summaries(nil, nil, nil),
    fluid_endpoints =
      mission_api.fluid_endpoint_summaries(nil, nil, nil),
    workers = worker_summaries(),
    production = production,
    fluids = fluids,
    power = power,
    logistics = logistics,
    machine_status = machine_status,
    platforms = platform_summaries()
  }
end

sorted_keys = function(values)
  local keys = {}
  for key, _ in pairs(values or {}) do
    table.insert(keys, key)
  end
  table.sort(keys)
  return keys
end

page_bounds = function(payload, total)
  local cursor = math.max(0, tonumber(payload.cursor) or 0)
  local limit = math.min(200, math.max(1, tonumber(payload.limit) or 100))
  local first = cursor + 1
  local last = math.min(total, cursor + limit)
  local next_cursor = last < total and last or nil
  return first, last, next_cursor
end

local function serialize_ingredient(ingredient)
  return {
    name = ingredient.name,
    type = ingredient.type or "item",
    amount = ingredient.amount or ingredient.amount_min or 1,
    fluidbox_index = ingredient.fluidbox_index,
    minimum_temperature = ingredient.minimum_temperature,
    maximum_temperature = ingredient.maximum_temperature,
    catalyst_amount = ingredient.catalyst_amount,
    ignored_by_productivity = ingredient.ignored_by_productivity
  }
end

local function recipe_categories(recipe)
  local result = {}
  local ok_categories, categories = pcall(function()
    return recipe.categories
  end)
  if ok_categories and categories ~= nil then
    for category, value in pairs(categories) do
      if type(category) == "number" then
        table.insert(result, tostring(value))
      elseif value then
        table.insert(result, tostring(category))
      end
    end
  else
    local ok_category, category = pcall(function()
      return recipe.category
    end)
    if ok_category and category ~= nil then
      table.insert(result, tostring(category))
    end
  end
  if #result == 0 then
    table.insert(result, "crafting")
  end
  table.sort(result)
  return result
end

local function entity_crafting_speed(prototype)
  local ok_speed, speed = pcall(function()
    return prototype.crafting_speed
  end)
  if ok_speed and speed ~= nil then
    return speed
  end
  local ok_method, method_speed = pcall(function()
    return prototype.get_crafting_speed()
  end)
  if ok_method then
    return method_speed
  end
  return nil
end

local function placement_item_name(prototype)
  local ok_items, place_items = pcall(function()
    return prototype.items_to_place_this
  end)
  if ok_items and place_items ~= nil and place_items[1] ~= nil then
    return place_items[1].name
  end
  return prototype.name
end

local function item_is_available(force, item_name)
  local recipe = force.recipes[item_name]
  return recipe == nil or recipe.enabled
end

local function serialize_fluidboxes(prototype)
  local ok_boxes, raw_boxes = pcall(function()
    return prototype.fluidbox_prototypes
  end)
  if not ok_boxes or raw_boxes == nil then
    return {}
  end
  local result = {}

  local function append_fluidbox(fluidbox)
    local ok_type, production_type = pcall(function()
      return fluidbox.production_type
    end)
    if not ok_type or production_type == nil then
      return false
    end
    local connections = {}
    local ok_connections, raw_connections = pcall(function()
      return fluidbox.pipe_connections
    end)
    if ok_connections and raw_connections ~= nil then
      for _, connection in pairs(raw_connections) do
        local positions = {}
        local ok_positions, raw_positions = pcall(function()
          return connection.positions
        end)
        if ok_positions and raw_positions ~= nil then
          for _, position in pairs(raw_positions) do
            table.insert(positions, position_to_table(position))
          end
        else
          local ok_position, position = pcall(function()
            return connection.position
          end)
          if ok_position and position ~= nil then
            table.insert(positions, position_to_table(position))
          end
        end
        local ok_connection_type, connection_type = pcall(function()
          return connection.connection_type
        end)
        local ok_flow, flow_direction = pcall(function()
          return connection.flow_direction
        end)
        local ok_direction, direction = pcall(function()
          return connection.direction
        end)
        table.insert(connections, {
          positions = positions,
          connection_type = ok_connection_type and connection_type or "normal",
          flow_direction = ok_flow and flow_direction or "input-output",
          direction = ok_direction and direction or defines.direction.north
        })
      end
    end
    local ok_filter, filter = pcall(function()
      return fluidbox.filter
    end)
    local ok_index, index = pcall(function()
      return fluidbox.index
    end)
    table.insert(result, {
      index = ok_index and index or (#result + 1),
      production_type = production_type,
      filter = ok_filter and filter and filter.name or nil,
      pipe_connections = connections
    })
    return true
  end

  for _, fluidbox in pairs(raw_boxes) do
    if not append_fluidbox(fluidbox) and type(fluidbox) == "table" then
      for _, variant in pairs(fluidbox) do
        append_fluidbox(variant)
      end
    end
  end
  table.sort(result, function(left, right)
    if tonumber(left.index) ~= tonumber(right.index) then
      return tonumber(left.index) < tonumber(right.index)
    end
    return tostring(left.production_type) < tostring(right.production_type)
  end)
  return result
end

local function bridge_catalog(payload)
  local catalog_type = tostring(payload.catalog_type or "recipes")
  local force = get_force(payload.force)
  if catalog_type == "recipes" then
    local keys = sorted_keys(force.recipes)
    local first, last, next_cursor = page_bounds(payload, #keys)
    local result = {}
    for index = first, last do
      local recipe = force.recipes[keys[index]]
      if recipe ~= nil and recipe.valid and not recipe.hidden then
        local ingredients = {}
        for _, ingredient in pairs(recipe.ingredients or {}) do
          table.insert(ingredients, serialize_ingredient(ingredient))
        end
        local products = {}
        for _, product in pairs(recipe.products or {}) do
          table.insert(products, {
            name = product.name,
            type = product.type or "item",
            amount = product.amount or product.amount_min or 1,
            probability = product.probability or 1,
            fluidbox_index = product.fluidbox_index,
            temperature = product.temperature,
            catalyst_amount = product.catalyst_amount,
            ignored_by_productivity = product.ignored_by_productivity
          })
        end
        local surface_conditions = {}
        local ok_conditions, conditions = pcall(function()
          return recipe.prototype.surface_conditions
        end)
        if ok_conditions and conditions ~= nil then
          for _, condition in pairs(conditions) do
            table.insert(surface_conditions, {
              property = condition.property,
              min = condition.min,
              max = condition.max
            })
          end
        end
        table.insert(result, {
          name = recipe.name,
          energy = recipe.energy,
          enabled = recipe.enabled,
          hidden = recipe.hidden,
          categories = recipe_categories(recipe),
          ingredients = ingredients,
          products = products,
          surface_conditions = surface_conditions
        })
      end
    end
    return {ok = true, recipes = result, next_cursor = next_cursor}
  end

  if catalog_type == "machines" then
    local candidates = {}
    for name, prototype in pairs(prototypes.entity or {}) do
      local speed = entity_crafting_speed(prototype)
      local ok_categories, categories = pcall(function()
        return prototype.crafting_categories
      end)
      local supported_type = prototype.type == "assembling-machine" or
        prototype.type == "furnace" or prototype.type == "rocket-silo"
      if supported_type and speed ~= nil and speed > 0 and ok_categories and categories ~= nil then
        candidates[name] = prototype
      end
    end
    local keys = sorted_keys(candidates)
    local first, last, next_cursor = page_bounds(payload, #keys)
    local result = {}
    for index = first, last do
      local prototype = candidates[keys[index]]
      local categories = {}
      for category, value in pairs(prototype.crafting_categories or {}) do
        if type(category) == "number" then
          table.insert(categories, tostring(value))
        else
          table.insert(categories, tostring(category))
        end
      end
      table.sort(categories)
      local item_name = prototype.name
      local place_items = prototype.items_to_place_this or {}
      if place_items[1] ~= nil and place_items[1].name ~= nil then
        item_name = place_items[1].name
      end
      local collision_box = prototype.collision_box
      table.insert(result, {
        name = prototype.name,
        item = item_name,
        entity_type = prototype.type,
        crafting_speed = entity_crafting_speed(prototype),
        categories = categories,
        available = item_is_available(force, item_name),
         collision_box = {
           left_top = position_to_table(collision_box.left_top or collision_box[1]),
           right_bottom = position_to_table(collision_box.right_bottom or collision_box[2])
         },
         fluidboxes = serialize_fluidboxes(prototype),
          energy_usage_kw = (prototype.energy_usage or 0) * 60 / 1000,
          rocket_parts_required = tonumber(mission_api.safe_property(
            prototype,
            "rocket_parts_required",
            0
          )) or 0
       })
    end
    return {ok = true, machines = result, next_cursor = next_cursor}
  end

  if catalog_type == "items" then
    local keys = sorted_keys(prototypes.item or {})
    local first, last, next_cursor = page_bounds(payload, #keys)
    local result = {}
    for index = first, last do
      local prototype = prototypes.item[keys[index]]
      table.insert(result, {
        name = prototype.name,
        stack_size = prototype.stack_size,
        available = item_is_available(force, prototype.name),
        spoil_ticks = tonumber(mission_api.safe_property(
          prototype,
          "spoil_ticks",
          0
        )) or 0,
        spoil_result = mission_api.safe_property(
          mission_api.safe_property(prototype, "spoil_result", nil),
          "name",
          nil
        )
      })
    end
    return {ok = true, items = result, next_cursor = next_cursor}
  end

  if catalog_type == "entities" then
    local candidates = {}
    for name, prototype in pairs(prototypes.entity or {}) do
      local ok_items, place_items = pcall(function()
        return prototype.items_to_place_this
      end)
      if ok_items and place_items ~= nil and place_items[1] ~= nil then
        candidates[name] = prototype
      end
    end
    local keys = sorted_keys(candidates)
    local first, last, next_cursor = page_bounds(payload, #keys)
    local result = {}
    for index = first, last do
      local prototype = candidates[keys[index]]
      local item_name = placement_item_name(prototype)
      local collision_box = prototype.collision_box
      local ok_supply, supply = pcall(function()
        return prototype.get_supply_area_distance()
      end)
      if not ok_supply or supply == nil then
        ok_supply, supply = pcall(function()
          return prototype.supply_area_distance
        end)
      end
      local ok_wire, wire = pcall(function()
        return prototype.get_max_wire_distance()
      end)
      if not ok_wire or wire == nil then
        ok_wire, wire = pcall(function()
          return prototype.max_wire_distance
        end)
      end
      local ok_belt, belt_speed = pcall(function()
        return prototype.belt_speed
      end)
      local ok_rotation, rotation_speed = pcall(function()
        return prototype.get_inserter_rotation_speed()
      end)
      if not ok_rotation or rotation_speed == nil then
        ok_rotation, rotation_speed = pcall(function()
          return prototype.inserter_rotation_speed
        end)
      end
      local ok_extension, extension_speed = pcall(function()
        return prototype.get_inserter_extension_speed()
      end)
      if not ok_extension or extension_speed == nil then
        ok_extension, extension_speed = pcall(function()
          return prototype.inserter_extension_speed
        end)
      end
      local ok_mining, mining_speed = pcall(function()
        return prototype.mining_speed
      end)
      if not ok_mining or mining_speed == nil then
        ok_mining, mining_speed = pcall(function()
          return prototype.mining_drill_speed
        end)
      end
      table.insert(result, {
        name = prototype.name,
        type = prototype.type,
        item = item_name,
        available = item_is_available(force, item_name),
        supply_area_distance = ok_supply and supply or 0,
        max_wire_distance = ok_wire and wire or 0,
        belt_speed = ok_belt and belt_speed or 0,
        inserter_rotation_speed = ok_rotation and rotation_speed or 0,
        inserter_extension_speed = ok_extension and extension_speed or 0,
         mining_speed = ok_mining and mining_speed or 0,
         fluidboxes = serialize_fluidboxes(prototype),
         collision_box = {
          left_top = position_to_table(collision_box.left_top or collision_box[1]),
          right_bottom = position_to_table(collision_box.right_bottom or collision_box[2])
        }
      })
    end
    return {ok = true, entities = result, next_cursor = next_cursor}
  end

  if catalog_type == "resources" then
    local candidates = {}
    for name, prototype in pairs(prototypes.entity or {}) do
      if prototype.type == "resource" then
        candidates[name] = prototype
      end
    end
    local keys = sorted_keys(candidates)
    local first, last, next_cursor = page_bounds(payload, #keys)
    local result = {}
    for index = first, last do
      local prototype = candidates[keys[index]]
      local ok_mineable, mineable = pcall(function()
        return prototype.mineable_properties
      end)
      mineable = ok_mineable and mineable or {}
      local products = {}
      for _, product in pairs(mineable.products or {}) do
        table.insert(products, {
          name = product.name,
          type = product.type or "item",
          amount = product.amount or product.amount_min or 1,
          probability = product.probability or 1
        })
      end
      table.sort(products, function(left, right)
        return tostring(left.type) .. ":" .. tostring(left.name) <
          tostring(right.type) .. ":" .. tostring(right.name)
      end)
      local ok_category, category = pcall(function()
        return prototype.resource_category
      end)
      table.insert(result, {
        name = prototype.name,
        category = ok_category and category or "basic-solid",
        mining_time = tonumber(mineable.mining_time) or 1,
        products = products,
        required_fluid = mineable.required_fluid,
        fluid_amount = tonumber(mineable.fluid_amount) or 0
      })
    end
    return {ok = true, resources = result, next_cursor = next_cursor}
  end

  return {ok = false, error = "unknown catalog type: " .. catalog_type}
end

mission_api.safe_property = function(value, key, default)
  local ok, result = pcall(function()
    return value[key]
  end)
  if ok and result ~= nil then
    return result
  end
  return default
end

mission_api.technology_prerequisites = function(technology)
  local names = {}
  local seen = {}
  local prerequisites = mission_api.safe_property(technology, "prerequisites", nil)
  if prerequisites == nil then
    prerequisites = mission_api.safe_property(technology.prototype, "prerequisites", {})
  end
  for key, prerequisite in pairs(prerequisites or {}) do
    local name
    if type(prerequisite) == "string" then
      name = prerequisite
    elseif prerequisite ~= nil then
      name = mission_api.safe_property(prerequisite, "name", nil)
    end
    if name == nil and type(key) == "string" then
      name = key
    end
    if name ~= nil and not seen[tostring(name)] then
      seen[tostring(name)] = true
      table.insert(names, tostring(name))
    end
  end
  table.sort(names)
  return names
end

mission_api.technology_effects = function(technology)
  local result = {}
  local effects = mission_api.safe_property(technology, "effects", nil)
  if effects == nil then
    effects = mission_api.safe_property(technology.prototype, "effects", {})
  end
  for _, effect in pairs(effects or {}) do
    local serialized = {}
    for _, key in ipairs({
      "type",
      "recipe",
      "modifier",
      "ammo_category",
      "turret_id",
      "laboratory_productivity",
      "quality",
      "change"
    }) do
      local value = mission_api.safe_property(effect, key, nil)
      if value ~= nil then
        local value_type = type(value)
        if value_type == "string" or value_type == "number" or value_type == "boolean" then
          serialized[key] = value
        else
          local name = mission_api.safe_property(value, "name", nil)
          if name ~= nil then
            serialized[key] = tostring(name)
          end
        end
      end
    end
    if next(serialized) ~= nil then
      table.insert(result, serialized)
    end
  end
  table.sort(result, function(left, right)
    return tostring(left.type or "") .. ":" .. tostring(left.recipe or "") <
      tostring(right.type or "") .. ":" .. tostring(right.recipe or "")
  end)
  return result
end

mission_api.technology_science_ingredients = function(technology)
  local result = {}
  local ingredients = mission_api.safe_property(technology, "research_unit_ingredients", nil)
  if ingredients == nil then
    ingredients = mission_api.safe_property(technology.prototype, "research_unit_ingredients", {})
  end
  for _, ingredient in pairs(ingredients or {}) do
    local name = mission_api.safe_property(ingredient, "name", nil)
    local amount = tonumber(mission_api.safe_property(ingredient, "amount", 1)) or 1
    if name ~= nil then
      result[tostring(name)] = amount
    end
  end
  return result
end

mission_api.serialize_research_trigger = function(technology)
  local trigger = mission_api.safe_property(technology.prototype, "research_trigger", nil)
  if trigger == nil then
    return {}
  end
  local result = {}
  for _, key in ipairs({
    "type",
    "item",
    "count",
    "entity",
    "craft_item",
    "capture_spawner",
    "send_item_to_orbit"
  }) do
    local value = mission_api.safe_property(trigger, key, nil)
    if value ~= nil then
      if type(value) == "string" or type(value) == "number" or type(value) == "boolean" then
        result[key] = value
      else
        local name = mission_api.safe_property(value, "name", nil)
        if name ~= nil then
          result[key] = tostring(name)
        end
      end
    end
  end
  return result
end

mission_api.technology_is_military = function(name, effects)
  local lowered = string.lower(tostring(name or ""))
  if string.find(lowered, "military", 1, true) or
    string.find(lowered, "weapon", 1, true) or
    string.find(lowered, "artillery", 1, true) or
    string.find(lowered, "shooting%-speed") or
    string.find(lowered, "physical%-projectile%-damage") then
    return true
  end
  for _, effect in ipairs(effects or {}) do
    if effect.ammo_category ~= nil or effect.turret_id ~= nil then
      return true
    end
  end
  return false
end

mission_api.serialize_technology = function(technology)
  local prototype = technology.prototype
  local effects = mission_api.technology_effects(technology)
  local count = mission_api.safe_property(technology, "research_unit_count", nil)
  if count == nil then
    count = mission_api.safe_property(prototype, "research_unit_count", 0)
  end
  local time = mission_api.safe_property(technology, "research_unit_energy", nil)
  if time == nil then
    time = mission_api.safe_property(prototype, "research_unit_energy", 0)
  end
  local max_level = tonumber(mission_api.safe_property(prototype, "max_level", 0)) or 0
  return {
    name = technology.name,
    researched = technology.researched,
    enabled = technology.enabled,
    level = tonumber(technology.level) or 0,
    max_level = max_level,
    prerequisites = mission_api.technology_prerequisites(technology),
    effects = effects,
    science_ingredients = mission_api.technology_science_ingredients(technology),
    unit_count = tonumber(count) or 0,
    unit_time = tonumber(time) or 0,
    research_trigger = mission_api.serialize_research_trigger(technology),
    military = mission_api.technology_is_military(technology.name, effects)
  }
end

mission_api.bridge_technologies = function(payload)
  local force = get_force(payload.force)
  local keys = sorted_keys(force.technologies)
  local first, last, next_cursor = page_bounds(payload, #keys)
  local result = {}
  for index = first, last do
    local technology = force.technologies[keys[index]]
    if technology ~= nil and technology.valid then
      table.insert(result, mission_api.serialize_technology(technology))
    end
  end
  return {
    ok = true,
    force = force.name,
    technologies = result,
    next_cursor = next_cursor
  }
end

mission_api.simple_digest = function(value)
  local hash = 5381
  for index = 1, #value do
    hash = (hash * 33 + string.byte(value, index)) % 4294967296
  end
  return string.format("fc-cap-v1-%08x", hash)
end

mission_api.capability_snapshot = function(force)
  local recipes = {}
  for name, recipe in pairs(force.recipes) do
    if recipe.valid and recipe.enabled and not recipe.hidden then
      table.insert(recipes, name)
    end
  end
  table.sort(recipes)

  local machines = {}
  local entities = {}
  for name, prototype in pairs(prototypes.entity or {}) do
    local place_items = mission_api.safe_property(prototype, "items_to_place_this", {})
    if place_items ~= nil and place_items[1] ~= nil then
      local item_name = placement_item_name(prototype)
      if item_is_available(force, item_name) then
        table.insert(entities, name)
        local speed = entity_crafting_speed(prototype)
        if speed ~= nil and speed > 0 and (
          prototype.type == "assembling-machine" or
          prototype.type == "furnace" or
          prototype.type == "rocket-silo"
        ) then
          table.insert(machines, name)
        end
      end
    end
  end
  table.sort(machines)
  table.sort(entities)

  local surfaces = surface_names()
  table.sort(surfaces)
  local technologies = researched_technologies(force)
  table.sort(technologies)
  local modifiers = {}
  for _, key in ipairs({
    "bulk_inserter_capacity_bonus",
    "inserter_stack_size_bonus",
    "laboratory_productivity_bonus",
    "laboratory_speed_modifier",
    "mining_drill_productivity_bonus",
    "worker_robots_speed_modifier",
    "worker_robots_storage_bonus"
  }) do
    local value = mission_api.safe_property(force, key, nil)
    if type(value) == "number" then
      modifiers[key] = value
    end
  end
  local canonical = {
    "force=" .. force.name,
    "recipes=" .. table.concat(recipes, ","),
    "machines=" .. table.concat(machines, ","),
    "entities=" .. table.concat(entities, ","),
    "surfaces=" .. table.concat(surfaces, ","),
    "technologies=" .. table.concat(technologies, ",")
  }
  for _, key in ipairs(sorted_keys(modifiers)) do
    table.insert(canonical, key .. "=" .. tostring(modifiers[key]))
  end
  local fingerprint = mission_api.simple_digest(table.concat(canonical, "|"))
  ensure_storage().capability_fingerprints[force.name] = {
    fingerprint = fingerprint,
    tick = game.tick
  }
  return {
    force = force.name,
    tick = game.tick,
    fingerprint = fingerprint,
    recipes = recipes,
    machines = machines,
    entities = entities,
    surfaces = surfaces,
    technologies = technologies,
    modifiers = modifiers,
    current_research = force.current_research and force.current_research.name or nil,
    research_queue = (function()
      local queue = {}
      for _, technology in pairs(force.research_queue or {}) do
        table.insert(queue, technology.name)
      end
      return queue
    end)()
  }
end

mission_api.bridge_capabilities = function(payload)
  return {ok = true, capabilities = mission_api.capability_snapshot(get_force(payload.force))}
end

local function bridge_observe(payload)
  local category = tostring(payload.category or "overview")
  local player = find_player(payload.player_index)
  if player == nil then
    player = game.connected_players[1]
  end
  local force = player and player.force or get_force(payload.force)
  local surface = player and player.surface or get_surface(payload.surface)
  local player_index = player and player.index or tonumber(payload.player_index) or 0
  local data
  if category == "overview" then
    data = build_snapshot(payload)
  elseif category == "production" then
    data = production_summary(force, surface)
  elseif category == "power" then
    local center = player and player.position or {x = 0, y = 0}
    local machines, power = machine_and_power_summary(
      force,
      surface,
      center,
      tonumber(payload.radius) or 128
    )
    data = {power = power, machine_status = machines}
  elseif category == "logistics" then
    data = {
      supply_chests = supply_summaries(),
      logistics = player and logistic_summary(player) or {available = false, items = {}}
    }
  elseif category == "workers" then
    data = {workers = worker_summaries(), tasks = task_summaries()}
  elseif category == "threats" then
    local center = player and player.position or {x = 0, y = 0}
    data = {
      pollution = surface.get_pollution(center),
      enemies = enemy_summary(surface, center, tonumber(payload.radius) or 256)
    }
  else
    return {ok = false, error = "unknown observation category: " .. category}
  end
  return {
    ok = true,
    observation = {
      category = category,
      tick = game.tick,
      force = force.name,
      surface = surface.name,
      player_index = player_index,
      data = data
    }
  }
end

local function plan_summary(plan)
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

local function validate_plan_shape(plan)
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

local function announce_plan(plan)
  local player = find_player(plan.target_player)
  local noun = plan.protocol_version == 2 and "preview entities" or "entity ghosts"
  local message = "Companion drafted " .. plan.id .. ": " .. tostring(plan.title or "Untitled plan") ..
    " (" .. #(plan.entity_ghosts or {}) .. " " .. noun .. ", " .. #(plan.tile_ghosts or {}) ..
    " tile previews). Use /fc approve " .. plan.id .. " after reviewing it."
  print_to_player(player, message)
end

local function bridge_propose(payload)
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

local function can_place_entity_ghost(surface, force, ghost)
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

local function validate_plan_placements(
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

local function bridge_validate_plan(payload)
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

local function bridge_stage_plan(payload)
  local state = ensure_storage()
  local plan = payload.plan
  local task = payload.task
  local ok, error_message = validate_plan_shape(plan)
  if not ok then
    return {ok = false, error = error_message}
  end
  if plan.revision_hash == nil or trim(plan.revision_hash) == "" then
    return {ok = false, error = "plan.revision_hash is required for protocol v2"}
  end
  if type(task) ~= "table" or trim(task.id) == "" then
    return {ok = false, error = "task is required for a staged protocol v2 plan"}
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
    local existing_task = state.tasks[existing.task_id]
    return {
      ok = true,
      plan = plan_summary(existing),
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
    task = task_summary(task)
  }
end

local function bridge_preview_plan(payload)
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

local function create_entity_ghost(surface, force, ghost, plan_id)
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

local function create_tile_ghost(surface, force, ghost)
  local position = table_to_position(ghost.position)
  return surface.create_entity({
    name = "tile-ghost",
    inner_name = ghost.name,
    position = position,
    force = force
  })
end

local function create_tag(force, surface, tag)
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

local function bridge_apply(payload)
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

local function bridge_poll(payload)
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

local function bridge_ack(payload)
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

local function bridge_plans(payload)
  local state = ensure_storage()
  local plans = {}
  local keys = sorted_keys(state.plans)
  local first, last, next_cursor = page_bounds(payload or {}, #keys)
  for index = first, last do
    table.insert(plans, plan_summary(state.plans[keys[index]]))
  end
  return {ok = true, plans = plans, next_cursor = next_cursor}
end

local function bridge_tasks(payload)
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

local function bridge_upsert_task(payload)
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

local function bridge_say(payload)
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

local function bridge_publish_alert(payload)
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
    if (owner == nil or owner == 0 or mission_api.owner(mission) == owner) and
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
    local task = plan and plan.task_id and state.tasks[plan.task_id] or nil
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
      local task = plan and plan.task_id and state.tasks[plan.task_id] or nil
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

local function max_workers_per_player_surface()
  local setting = settings.global["fc-max-workers-per-player-surface"]
  if setting ~= nil then
    return math.max(1, math.min(8, tonumber(setting.value) or DEFAULT_MAX_WORKERS_PER_PLAYER_SURFACE))
  end
  return DEFAULT_MAX_WORKERS_PER_PLAYER_SURFACE
end

local function worker_record_by_id(worker_id)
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

local function worker_origin(task, surface)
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

local function acquire_worker(task, force, surface, position)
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
  state.workers[worker_id] = record
  task.assigned_worker = worker_id
  force.add_chart_tag(surface, {
    position = entity.position,
    text = "Companion " .. worker_id,
    icon = {type = "virtual", name = "signal-info"}
  })
  return record, entity, nil
end

local function assign_worker_to_package(task, package, record)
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

local function acquire_package_worker(task, package, force, surface)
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
  state.workers[worker_id] = record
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

local function chest_inventory(chest_record)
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

local function supply_chest_is_local(chest, surface_name, position, reach_distance)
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

local function total_supply_items(force_name, surface_name, position, reach_distance)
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

local function worker_supply_origin(task, surface, items, worker)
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

local function worker_logistic_network(worker, force_name)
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

local function withdraw_from_supply(force_name, worker, items)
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

local function areas_overlap(a, b)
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

local function reservation_conflict(task, action)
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

local function reserve_task_resources(task, action, worker)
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
  state.reservations[reservation_id] = reservation
  task.reservation_id = reservation_id
  return true, reservation
end

release_task_reservation = function(task, status)
  local state = ensure_storage()
  if task.reservation_id ~= nil and state.reservations[task.reservation_id] ~= nil then
    state.reservations[task.reservation_id].status = status or "released"
    state.reservations[task.reservation_id].released_tick = game.tick
  end
end

local function request_worker_path(record, entity, destination)
  local state = ensure_storage()
  if record.path_request_id ~= nil then
    state.path_requests[record.path_request_id] = nil
  end
  local ok, request_id = pcall(function()
    return entity.surface.request_path({
      bounding_box = entity.prototype.collision_box,
      collision_mask = entity.prototype.collision_mask,
      start = entity.position,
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

local function worker_retry_destination(record, fallback)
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

local function set_worker_destination(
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
  if changed then
    record.last_progress_tick = game.tick
    record.last_position = position_to_table(entity.position)
    record.repath_count = 0
    record.path_uses_approach_alternates =
      use_approach_alternates == true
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
  record.repath_count = 0
  record.last_progress_tick = game.tick
  record.last_position = position_to_table(worker.position)
  record.last_waypoint = nil
  record.last_waypoint_distance = nil
  record.status = status or (record.current_task and "working" or "idle")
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

local function worker_build_entity(worker, surface, force, action)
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
            local candidate_task = state.tasks[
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
          table.insert(candidates, candidate)
        end
      end
    end
  end
  table.sort(candidates, function(left, right)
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

local function worker_set_recipe(surface, action)
  local position = table_to_position(action.position)
  local recipe = tostring(action.recipe or "")
  if position == nil or recipe == "" then
    return false, "set_recipe step requires position and recipe"
  end
  local area = {{position.x - 0.5, position.y - 0.5}, {position.x + 0.5, position.y + 0.5}}
  local entities = surface.find_entities_filtered({area = area})
  for _, entity in pairs(entities) do
    if entity.valid and entity.set_recipe ~= nil then
      local ok = pcall(function()
        entity.set_recipe(recipe)
      end)
      if ok then
        return true, "set recipe " .. recipe
      end
    end
  end
  return false, "no recipe-capable entity found at " .. position.x .. "," .. position.y
end

mission_api.worker_set_direction = function(
  worker,
  surface,
  force,
  action
)
  local position = table_to_position(action.position)
  local entity_name = trim(action.entity)
  local direction = tonumber(action.direction)
  local expected_direction = tonumber(action.expected_direction)
  local cardinal = {
    [defines.direction.north] = true,
    [defines.direction.east] = true,
    [defines.direction.south] = true,
    [defines.direction.west] = true
  }
  if position == nil or entity_name == "" or
    direction == nil or cardinal[direction] ~= true then
    return false, "set_direction requires typed cardinal entity geometry"
  end
  local entity = mission_api.approved_entity_by_unit_number(
    surface,
    tonumber(action.unit_number),
    entity_name,
    position
  )
  if entity == nil or not entity.valid or
    entity.force.name ~= force.name then
    return false, "approved direction target is missing"
  end
  if distance(worker.position, entity.position) >
    WORKER_REACH_DISTANCE then
    return false, "worker is outside direction configuration reach", true
  end
  if entity.direction == direction then
    return true, "entity already has approved direction"
  end
  if expected_direction ~= nil and
    entity.direction ~= expected_direction then
    return false, "entity direction changed after approval"
  end
  local ok = pcall(function()
    entity.direction = direction
  end)
  if not ok or entity.direction ~= direction then
    return false, "entity rejected its approved direction"
  end
  return true, "set approved entity direction"
end

local function store_input_egress(endpoint, action)
  local source_mode = trim(action.source_mode)
  if source_mode ~= "" then
    endpoint.source_mode = source_mode
    endpoint.source_entity = trim(action.source_entity)
    local source_position = table_to_position(action.source_position)
    endpoint.source_position =
      source_position and position_to_table(source_position) or nil
    endpoint.source_direction = tonumber(action.source_direction)
  end
  local egress_inserter_position =
    table_to_position(action.egress_inserter_position)
  local egress_belt_position =
    table_to_position(action.egress_belt_position)
  if egress_inserter_position == nil or egress_belt_position == nil then
    return
  end
  endpoint.egress_direction =
    tonumber(action.egress_direction) or defines.direction.east
  endpoint.egress_inserter_position =
    position_to_table(egress_inserter_position)
  endpoint.egress_belt_position =
    position_to_table(egress_belt_position)
end

mission_api.validate_input_source = function(surface, force, action)
  local source_mode = trim(action.source_mode)
  local endpoint_position = table_to_position(action.position)
  local source_position = table_to_position(action.source_position)
  local source_name = trim(action.source_entity)
  if endpoint_position == nil or source_position == nil or source_name == "" then
    return false, "input endpoint source contract is incomplete"
  end
  local source = surface.find_entity(source_name, source_position)
  local expected_type = nil
  if source_mode == "local_output_buffer" then
    expected_type = "mining-drill"
  elseif source_mode == "managed_output_buffer" then
    expected_type = "inserter"
  else
    return false, "input endpoint source mode is unsupported"
  end
  if source == nil or not source.valid or source.force.name ~= force.name or
    source.type ~= expected_type then
    if source_mode == "local_output_buffer" then
      return false, "approved local input mining drill is missing"
    end
    return false, "approved managed output inserter is missing"
  end
  local source_direction = tonumber(action.source_direction)
  if source_direction ~= nil and source.direction ~= source_direction then
    if source_mode == "local_output_buffer" then
      return false, "local input mining drill direction changed after approval"
    end
    return false, "managed output inserter direction changed after approval"
  end
  local drop_position = nil
  pcall(function()
    drop_position = table_to_position(source.drop_position)
  end)
  if drop_position == nil or distance(drop_position, endpoint_position) > 0.75 then
    if source_mode == "local_output_buffer" then
      return false, "local input mining drill does not feed the approved chest"
    end
    return false, "managed output inserter does not feed the approved chest"
  end
  return true, nil
end

local function validate_input_egress(surface, force, action)
  local source_mode = trim(action.source_mode)
  if source_mode == "local_output_buffer" or
    source_mode == "managed_output_buffer" then
    return mission_api.validate_input_source(surface, force, action)
  end
  if source_mode ~= "" then
    return false, "input endpoint source mode is unsupported"
  end
  local raw_inserter = action.egress_inserter_position
  local raw_belt = action.egress_belt_position
  if raw_inserter == nil and raw_belt == nil then
    return true, nil
  end
  local inserter_position = table_to_position(raw_inserter)
  local belt_position = table_to_position(raw_belt)
  if inserter_position == nil or belt_position == nil then
    return false, "input endpoint egress contract is incomplete"
  end
  local direction =
    tonumber(action.egress_direction) or defines.direction.east
  local ok_inserter = surface.can_place_entity({
    name = "inserter",
    position = inserter_position,
    direction = direction,
    force = force
  })
  if not ok_inserter then
    return false, "input endpoint inserter egress is blocked"
  end
  local ok_belt = surface.can_place_entity({
    name = "transport-belt",
    position = belt_position,
    direction = direction,
    force = force
  })
  if not ok_belt then
    return false, "input endpoint belt egress is blocked"
  end
  local endpoint_position = table_to_position(action.position)
  local offset = ({
    [defines.direction.north] = {x = 0, y = -1},
    [defines.direction.east] = {x = 1, y = 0},
    [defines.direction.south] = {x = 0, y = 1},
    [defines.direction.west] = {x = -1, y = 0}
  })[direction]
  if endpoint_position == nil or offset == nil then
    return false, "input endpoint egress direction is invalid"
  end
  for distance = 3, 6 do
    local clear = surface.can_place_entity({
      name = "transport-belt",
      position = {
        x = endpoint_position.x + offset.x * distance,
        y = endpoint_position.y + offset.y * distance
      },
      direction = direction,
      force = force
    })
    if not clear then
      return false, "input endpoint extraction runway is blocked"
    end
  end
  return true, nil
end

mission_api.worker_register_input = function(worker, surface, force, action, owner_player)
  local position = table_to_position(action.position)
  local item = tostring(action.item or "")
  local rate = tonumber(action.rate_per_minute)
  if position == nil or item == "" or rate == nil or rate <= 0 then
    return false, "register_input requires a chest position, item, and positive rate"
  end
  if distance(worker.position, position) > WORKER_REACH_DISTANCE then
    return false, "worker is too far from the input endpoint"
  end
  local egress_ok, egress_error =
    validate_input_egress(surface, force, action)
  if not egress_ok then
    return false, egress_error
  end
  local expected_name = trim(action.entity)
  local entities = surface.find_entities_filtered({
    position = position,
    radius = 0.75,
    force = force
  })
  table.sort(entities, function(left, right)
    return tostring(left.name) < tostring(right.name)
  end)
  for _, entity in ipairs(entities) do
    if entity.valid and (expected_name == "" or entity.name == expected_name) then
      local ok, endpoint_or_error, duplicate = mission_api.store_input_endpoint(
        entity,
        item,
        rate,
        owner_player,
        action.endpoint_id
      )
      if ok then
        store_input_egress(endpoint_or_error, action)
        local prefix = duplicate and "confirmed" or "registered"
        return true, prefix .. " " .. tostring(endpoint_or_error.id)
      end
      return false, endpoint_or_error
    end
  end
  return false, "approved input endpoint chest does not exist"
end

mission_api.worker_register_fluid = function(
  worker,
  surface,
  force,
  action,
  owner_player
)
  local position = table_to_position(action.position)
  local fluid = tostring(action.fluid or "")
  local rate = tonumber(action.rate_per_minute)
  if position == nil or fluid == "" or rate == nil or rate <= 0 then
    return false,
      "register_fluid requires an entity position, fluid, and positive rate"
  end
  if distance(worker.position, position) > WORKER_REACH_DISTANCE then
    return false, "worker is too far from the fluid endpoint"
  end
  local expected_name = trim(action.entity)
  local entities = surface.find_entities_filtered({
    position = position,
    radius = 0.75,
    force = force
  })
  table.sort(entities, function(left, right)
    return tostring(left.name) < tostring(right.name)
  end)
  for _, entity in ipairs(entities) do
    if entity.valid and entity.unit_number ~= nil and
      (expected_name == "" or entity.name == expected_name) then
      local ok, endpoint_or_error, duplicate =
        mission_api.store_fluid_endpoint(
          entity,
          fluid,
          rate,
          owner_player,
          action.endpoint_id
        )
      if ok then
        local prefix = duplicate and "confirmed" or "registered"
        return true, prefix .. " " .. tostring(endpoint_or_error.id)
      end
      return false, endpoint_or_error
    end
  end
  return false, "approved fluid endpoint entity does not exist"
end

mission_api.worker_register_supply = function(worker, surface, force, action)
  local position = table_to_position(action.position)
  if position == nil then
    return false, "register_supply requires a chest position"
  end
  if distance(worker.position, position) > WORKER_REACH_DISTANCE then
    return false, "worker is too far from the supply chest"
  end
  local expected_name = trim(action.entity)
  local entities = surface.find_entities_filtered({
    position = position,
    radius = 0.75,
    force = force
  })
  table.sort(entities, function(left, right)
    return tostring(left.name) < tostring(right.name)
  end)
  for _, entity in ipairs(entities) do
    if entity.valid and entity.unit_number ~= nil and
      (expected_name == "" or entity.name == expected_name) then
      local ok_inventory, inventory = pcall(function()
        return entity.get_inventory(defines.inventory.chest)
      end)
      if ok_inventory and inventory ~= nil and inventory.valid then
        local state = ensure_storage()
        local key = supply_key(force.name)
        state.supply_chests[key] = state.supply_chests[key] or {}
        local unit_key = tostring(entity.unit_number)
        local duplicate = state.supply_chests[key][unit_key] ~= nil
        state.supply_chests[key][unit_key] = {
          unit_number = entity.unit_number,
          surface = entity.surface.name,
          position = position_to_table(entity.position),
          name = entity.name,
          force = force.name
        }
        return true, (duplicate and "confirmed " or "registered ") ..
          entity.name .. " #" .. unit_key .. " as companion supply"
      end
    end
  end
  return false, "approved supply chest does not exist"
end

mission_api.train_for_action = function(surface, force, action)
  local position = table_to_position(action.position)
  if position == nil then
    return nil, nil, "train action requires a locomotive position"
  end
  local locomotives = surface.find_entities_filtered({
    position = position,
    radius = 1.5,
    type = "locomotive",
    force = force
  })
  table.sort(locomotives, function(left, right)
    local left_distance = distance(left.position, position)
    local right_distance = distance(right.position, position)
    if left_distance ~= right_distance then
      return left_distance < right_distance
    end
    return (left.unit_number or 0) < (right.unit_number or 0)
  end)
  local locomotive = locomotives[1]
  if locomotive == nil or not locomotive.valid or locomotive.train == nil then
    return nil, nil, "approved locomotive does not belong to a train"
  end
  return locomotive.train, locomotive, nil
end

mission_api.train_by_id = function(surface, force, train_id)
  local expected_id = tonumber(train_id)
  if expected_id == nil then
    return nil
  end
  for _, locomotive in ipairs(surface.find_entities_filtered({
    type = "locomotive",
    force = force
  })) do
    if locomotive.valid and locomotive.train ~= nil and
      tonumber(locomotive.train.id) == expected_id then
      return locomotive.train
    end
  end
  return nil
end

mission_api.rail_carriage_action_valid = function(
  surface,
  force,
  payload
)
  local service_id = trim(payload.rail_service_id)
  if service_id == "" then
    return false
  end
  local service = ensure_storage().rail_services[service_id]
  if service == nil or tostring(service.surface or "") ~= surface.name or
    tostring(service.force or "") ~= force.name then
    return false
  end
  local train = mission_api.train_by_id(surface, force, service.train_id)
  if train == nil then
    return false
  end
  local locomotive_count = 0
  local cargo_wagon_count = 0
  local other_count = 0
  for _, carriage in pairs(train.carriages or {}) do
    if carriage.valid and carriage.type == "locomotive" then
      locomotive_count = locomotive_count + 1
    elseif carriage.valid and carriage.type == "cargo-wagon" then
      cargo_wagon_count = cargo_wagon_count + 1
    elseif carriage.valid then
      other_count = other_count + 1
    end
  end
  local expected_locomotives = math.max(
    1,
    math.floor(tonumber(service.expected_locomotives) or 2)
  )
  local expected_cargo_wagons = math.max(
    1,
    math.floor(tonumber(service.expected_cargo_wagons) or 1)
  )
  return locomotive_count == expected_locomotives and
    cargo_wagon_count == expected_cargo_wagons and
    other_count == 0
end

mission_api.worker_set_station_name = function(
  worker,
  surface,
  force,
  action
)
  local position = table_to_position(action.position)
  local station_name = trim(action.station_name)
  if position == nil or station_name == "" then
    return false, "set_station_name requires a stop position and station name"
  end
  if distance(worker.position, position) > WORKER_REACH_DISTANCE then
    return false, "worker is too far from the approved train stop"
  end
  local stop = surface.find_entity(
    tostring(action.entity or "train-stop"),
    position
  )
  if stop == nil or not stop.valid or stop.type ~= "train-stop" or
    stop.force.name ~= force.name then
    return false, "approved train stop does not exist"
  end
  local connected_rail = mission_api.safe_property(
    stop,
    "connected_rail",
    nil
  )
  if connected_rail == nil or not connected_rail.valid then
    return false, "approved train stop is not connected to rail"
  end
  stop.backer_name = station_name
  return true, "configured train stop " .. station_name
end

mission_api.worker_fuel_train = function(
  worker,
  surface,
  force,
  action
)
  local position = table_to_position(action.position)
  if position == nil then
    return false, "fuel_train requires a locomotive position"
  end
  if distance(worker.position, position) > WORKER_REACH_DISTANCE then
    return false, "worker is too far from the approved locomotive"
  end
  local train, _, train_error =
    mission_api.train_for_action(surface, force, action)
  if train == nil then
    return false, train_error
  end
  local item = trim(action.item or "coal")
  local requested = math.max(1, math.floor(tonumber(action.count) or 100))
  local worker_inventory = worker.get_main_inventory()
  if worker_inventory == nil or not worker_inventory.valid or
    worker_inventory.get_item_count(item) < requested then
    return false, "worker is missing " .. tostring(requested) .. " " .. item
  end
  local locomotives = {}
  for _, group in pairs(train.locomotives or {}) do
    for _, locomotive in pairs(group or {}) do
      if locomotive.valid then
        table.insert(locomotives, locomotive)
      end
    end
  end
  table.sort(locomotives, function(left, right)
    return (left.unit_number or 0) < (right.unit_number or 0)
  end)
  local expected = math.max(
    1,
    math.floor(tonumber(action.expected_locomotives) or 1)
  )
  if #locomotives ~= expected then
    return false, "approved train has " .. tostring(#locomotives) ..
      " locomotives; expected " .. tostring(expected)
  end
  local shares = {}
  local remaining = requested
  for index, locomotive in ipairs(locomotives) do
    local slots_left = #locomotives - index + 1
    local count = math.ceil(remaining / slots_left)
    local ok_inventory, fuel_inventory = pcall(function()
      return locomotive.get_fuel_inventory()
    end)
    if not ok_inventory or fuel_inventory == nil or
      not fuel_inventory.valid or
      not fuel_inventory.can_insert({name = item, count = count}) then
      return false, "approved locomotive cannot accept its fuel allocation"
    end
    table.insert(shares, {
      inventory = fuel_inventory,
      count = count
    })
    remaining = remaining - count
  end
  local removed = worker_inventory.remove({
    name = item,
    count = requested
  })
  if removed ~= requested then
    if removed > 0 then
      worker_inventory.insert({name = item, count = removed})
    end
    return false, "fuel withdrawal changed before commit"
  end
  local inserted = 0
  for _, share in ipairs(shares) do
    local amount = share.inventory.insert({
      name = item,
      count = share.count
    })
    share.inserted = amount
    inserted = inserted + amount
    if amount ~= share.count then
      break
    end
  end
  if inserted ~= requested then
    for _, share in ipairs(shares) do
      local returned = share.inventory.remove({
        name = item,
        count = share.inserted or 0
      })
      if returned > 0 then
        worker_inventory.insert({name = item, count = returned})
      end
    end
    return false, "train fuel insertion rolled back without consuming supplies"
  end
  return true, "fuelled approved train with " ..
    tostring(requested) .. " " .. item
end

mission_api.make_rail_wait_condition = function(
  condition_type,
  inactivity_ticks,
  item_name,
  item_count
)
  local condition = {
    type = condition_type,
    compare_type = "and"
  }
  if condition_type == "inactivity" then
    condition.ticks = inactivity_ticks
  elseif condition_type == "item_count" then
    condition.condition = {
      comparator = ">=",
      first_signal = {
        type = "item",
        name = item_name
      },
      constant = item_count
    }
  end
  return condition
end

mission_api.rail_wait_condition_matches = function(
  record,
  expected_type,
  inactivity_ticks,
  expected_item,
  expected_item_count
)
  expected_type = trim(expected_type)
  if expected_type == "" then
    return true
  end
  local conditions = record and record.wait_conditions or {}
  if #conditions ~= 1 or
    tostring(conditions[1].type or "") ~= expected_type or
    tostring(conditions[1].compare_type or "and") ~= "and" then
    return false
  end
  if expected_type == "inactivity" then
    return tonumber(conditions[1].ticks) == tonumber(inactivity_ticks)
  elseif expected_type == "item_count" then
    local circuit = conditions[1].condition or {}
    local signal = circuit.first_signal or {}
    local comparator = tostring(circuit.comparator or "")
    local signal_type = tostring(signal.type or "")
    return (signal_type == "" or signal_type == "item") and
      tostring(signal.name or "") == trim(expected_item) and
      (comparator == ">=" or comparator == "≥") and
      tonumber(circuit.constant) == tonumber(expected_item_count)
  end
  return true
end

mission_api.worker_configure_train = function(
  worker,
  surface,
  force,
  action,
  task
)
  local position = table_to_position(action.position)
  if position == nil then
    return false, "configure_train requires a locomotive position"
  end
  if distance(worker.position, position) > WORKER_REACH_DISTANCE then
    return false, "worker is too far from the approved locomotive"
  end
  local train, _, train_error =
    mission_api.train_for_action(surface, force, action)
  if train == nil then
    return false, train_error
  end
  local locomotive_count = 0
  local cargo_wagon_count = 0
  local other_wagon_count = 0
  for _, carriage in pairs(train.carriages or {}) do
    if carriage.type == "locomotive" then
      locomotive_count = locomotive_count + 1
    elseif carriage.type == "cargo-wagon" then
      cargo_wagon_count = cargo_wagon_count + 1
    else
      other_wagon_count = other_wagon_count + 1
    end
  end
  local expected_locomotives = math.max(
    1,
    math.floor(tonumber(action.expected_locomotives) or 2)
  )
  local expected_cargo_wagons = math.max(
    1,
    math.floor(tonumber(action.expected_cargo_wagons) or 1)
  )
  if locomotive_count ~= expected_locomotives or
    cargo_wagon_count ~= expected_cargo_wagons or
    other_wagon_count ~= 0 then
    return false, "approved train composition changed before configuration"
  end
  local loading_station = trim(action.loading_station)
  local unloading_station = trim(action.unloading_station)
  if loading_station == "" or unloading_station == "" or
    loading_station == unloading_station then
    return false, "train service requires distinct loading and unloading stops"
  end
  local found_stations = {}
  for _, stop in ipairs(surface.find_entities_filtered({
    type = "train-stop",
    force = force
  })) do
    if stop.valid and
      (stop.backer_name == loading_station or
        stop.backer_name == unloading_station) then
      if stop.connected_rail == nil or not stop.connected_rail.valid then
        return false, "approved service stop is no longer connected to rail"
      end
      found_stations[stop.backer_name] =
        (found_stations[stop.backer_name] or 0) + 1
    end
  end
  if found_stations[loading_station] ~= 1 or
    found_stations[unloading_station] ~= 1 then
    return false, "approved service requires exactly one stop with each name"
  end
  local service_id = trim(action.service_id)
  if service_id == "" then
    return false, "configure_train requires a rail service ID"
  end
  local material_item = trim(action.item)
  if material_item == "" then
    return false, "configure_train requires a dedicated cargo item"
  end
  local state = ensure_storage()
  local previous = state.rail_services[service_id]
  if previous ~= nil and tonumber(previous.train_id) ~= tonumber(train.id) then
    local previous_train = mission_api.train_by_id(
      surface,
      force,
      previous.train_id
    )
    if previous_train ~= nil then
      return false, "rail service ID is already bound to another train"
    end
    state.rail_services[service_id] = nil
    state.rail_deliveries[service_id] = nil
    previous = nil
  end
  local loading_wait_condition = trim(action.loading_wait_condition)
  local unloading_wait_condition = trim(action.unloading_wait_condition)
  if loading_wait_condition == "" and unloading_wait_condition == "" then
    loading_wait_condition = "inactivity"
    unloading_wait_condition = "inactivity"
  elseif loading_wait_condition == "" or unloading_wait_condition == "" then
    return false, "rail service requires both approved wait conditions"
  end
  if loading_wait_condition ~= "full" and
    loading_wait_condition ~= "item_count" and
    loading_wait_condition ~= "inactivity" then
    return false, "unsupported loading wait condition"
  end
  if unloading_wait_condition ~= "empty" and
    unloading_wait_condition ~= "inactivity" then
    return false, "unsupported unloading wait condition"
  end
  local inactivity_ticks = math.max(
    60,
    math.floor(tonumber(action.inactivity_ticks) or 300)
  )
  local loading_item_count = nil
  if loading_wait_condition == "item_count" then
    loading_item_count = tonumber(action.loading_item_count)
    if loading_item_count == nil or loading_item_count < 1 or
      loading_item_count ~= math.floor(loading_item_count) then
      return false, "item-count loading requires a positive integer threshold"
    end
  end
  train.manual_mode = true
  train.schedule = {
    current = 1,
    records = {
      {
        station = loading_station,
        wait_conditions = {
          mission_api.make_rail_wait_condition(
            loading_wait_condition,
            inactivity_ticks,
            material_item,
            loading_item_count
          )
        }
      },
      {
        station = unloading_station,
        wait_conditions = {
          mission_api.make_rail_wait_condition(
            unloading_wait_condition,
            inactivity_ticks,
            material_item,
            loading_item_count
          )
        }
      }
    }
  }
  state.rail_services[service_id] = {
    id = service_id,
    mission_id = task.mission_id,
    task_id = task.id,
    plan_id = task.plan_id,
    revision_hash = task.revision_hash,
    force = force.name,
    surface = surface.name,
    train_id = train.id,
    item = material_item,
    target_rate_per_minute =
      tonumber(action.target_rate_per_minute) or 0,
    minimum_rate_per_minute =
      tonumber(action.minimum_rate_per_minute) or 0,
    loading_station = loading_station,
    unloading_station = unloading_station,
    loading_wait_condition = loading_wait_condition,
    loading_item_count = loading_item_count,
    unloading_wait_condition = unloading_wait_condition,
    inactivity_ticks = inactivity_ticks,
    expected_locomotives = expected_locomotives,
    expected_cargo_wagons = expected_cargo_wagons,
    configured_tick = game.tick,
    last_arrival_tick = nil,
    delivery_count = 0,
    delivered_items = 0
  }
  state.rail_deliveries[service_id] =
    state.rail_deliveries[service_id] or {}
  task.verification_state = task.verification_state or {}
  task.verification_state.rail_services =
    task.verification_state.rail_services or {}
  task.verification_state.rail_services[service_id] = {
    train_id = train.id,
    configured_tick = game.tick
  }
  train.manual_mode = false
  return true, "configured dedicated rail service " .. service_id
end

mission_api.worker_launch_rocket = function(
  worker,
  surface,
  force,
  action,
  task
)
  local position = table_to_position(action.position)
  if position == nil then
    return false, "launch_rocket requires an approved silo position"
  end
  if distance(worker.position, position) > WORKER_REACH_DISTANCE then
    return false, "worker is too far from the approved rocket silo"
  end
  local silo = surface.find_entity("rocket-silo", position)
  if silo == nil or not silo.valid or silo.force.name ~= force.name then
    return false, "approved rocket silo does not exist"
  end
  local expected_unit_number = tonumber(action.unit_number)
  if expected_unit_number ~= nil and silo.unit_number ~= expected_unit_number then
    return false, "approved rocket silo identity changed"
  end
  task.verification_state = task.verification_state or {}
  local verification = task.verification_state
  verification.rocket_launch_baseline = verification.rocket_launch_baseline or
    (tonumber(force.rockets_launched) or 0)
  local ok_launch, launched = pcall(function()
    return silo.launch_rocket()
  end)
  if not ok_launch then
    return false, "Factorio rejected the approved rocket launch"
  end
  if not launched then
    return false, "rocket silo is not ready; completed parts=" ..
      tostring(tonumber(silo.rocket_parts) or 0), true
  end
  verification.rocket_launch_ordered_tick = game.tick
  verification.rocket_silo_unit_number = silo.unit_number
  return true, "ordered one rocket launch from the approved silo"
end

local function validate_task_approval(state, task, action)
  if task.revision_hash == nil or task.revision_hash == "" then
    return true, nil
  end
  local plan = state.plans[task.plan_id]
  if plan == nil then
    return false, "approved plan is missing"
  end
  if plan.status ~= "approved" and plan.status ~= "working" then
    return false, "plan is not approved: " .. tostring(plan.status)
  end
  if plan.approved_revision_hash ~= task.revision_hash then
    return false, "task revision is not the approved plan revision"
  end
  if action.revision_hash ~= nil and action.revision_hash ~= task.revision_hash then
    return false, "action revision does not match the approved plan revision"
  end
  return true, nil
end

local function validate_input_contracts(state, task, plan)
  for _, expected in ipairs(plan.input_endpoints or {}) do
    local current = state.input_endpoints[tostring(expected.id or "")]
    if current == nil then
      return false, "input endpoint " .. tostring(expected.id) .. " is no longer registered; create a new revision"
    end
    local entity = resolve_entity(current)
    if entity == nil or not entity.valid then
      return false, "input endpoint " .. tostring(expected.id) .. " no longer exists; create a new revision"
    end
    local expected_position = table_to_position(expected.position)
    if current.unit_number ~= expected.unit_number or current.item ~= expected.item or
      tonumber(current.rate_per_minute) ~= tonumber(expected.rate_per_minute) or
      current.force ~= task.force or current.surface ~= task.surface or
      expected_position == nil or distance(entity.position, expected_position) > 0.1 then
      return false, "input endpoint " .. tostring(expected.id) .. " changed after approval; create a new revision"
    end
    if entity.force.name ~= task.force or entity.surface.name ~= task.surface then
      return false, "input endpoint " .. tostring(expected.id) .. " moved outside the approved force or surface"
    end
  end
  for _, expected in ipairs(plan.fluid_endpoints or {}) do
    local endpoint_id = tostring(expected.id or "")
    local current = state.fluid_endpoints[endpoint_id]
    if current == nil then
      return false,
        "fluid endpoint " .. endpoint_id ..
        " is no longer registered; create a new revision"
    end
    local entity = resolve_entity(current)
    if entity == nil or not entity.valid then
      return false,
        "fluid endpoint " .. endpoint_id ..
        " no longer exists; create a new revision"
    end
    local expected_position = table_to_position(expected.position)
    if current.unit_number ~= expected.unit_number or
      current.fluid ~= expected.fluid or
      tostring(current.name or current.entity_name or "") ~=
        tostring(expected.entity_name or expected.name or "") or
      tonumber(current.rate_per_minute) ~=
        tonumber(expected.rate_per_minute) or
      current.force ~= task.force or current.surface ~= task.surface or
      tonumber(current.fluidbox_index or 1) ~=
        tonumber(expected.fluidbox_index or 1) or
      expected_position == nil or
      distance(entity.position, expected_position) > 0.1 then
      return false,
        "fluid endpoint " .. endpoint_id ..
        " changed after approval; create a new revision"
    end
    if entity.force.name ~= task.force or
      entity.surface.name ~= task.surface then
      return false,
        "fluid endpoint " .. endpoint_id ..
        " moved outside the approved force or surface"
    end
    local ok_contents, contents = pcall(function()
      return entity.get_fluid_contents()
    end)
    if ok_contents and type(contents) == "table" then
      for fluid, amount in pairs(contents) do
        if fluid ~= expected.fluid and (tonumber(amount) or 0) > 0 then
          return false,
            "fluid endpoint " .. endpoint_id .. " now contains " ..
            tostring(fluid) .. "; create a new revision"
        end
      end
    end
  end
  return true, nil
end

local function has_power_anchor(task, plan, surface, force)
  for _, action in ipairs(plan.actions or {}) do
    local payload = action.payload or action.action or action
    local parent_position = table_to_position(payload.power_parent_position)
    if parent_position ~= nil and
      (payload.power_parent_action_id == nil or
        tostring(payload.power_parent_action_id) == "") then
      local parent_poles = surface.find_entities_filtered({
        position = parent_position,
        radius = 0.2,
        force = force,
        type = "electric-pole"
      })
      for _, pole in ipairs(parent_poles) do
        if tostring(payload.power_parent_entity or "") == "" or
          pole.name == tostring(payload.power_parent_entity) then
          local ok_network, network_id = pcall(function()
            return pole.electric_network_id
          end)
          if not ok_network or network_id ~= nil then
            return true
          end
        end
      end
    end
  end
  local anchor = table_to_position(task.anchor) or {x = 0, y = 0}
  local area = {{anchor.x - 160, anchor.y - 160}, {anchor.x + 160, anchor.y + 160}}
  local poles = surface.find_entities_filtered({area = area, force = force, type = "electric-pole"})
  if #poles == 0 then
    return false
  end
  local planned_positions = {}
  for _, preview in ipairs(plan.entity_ghosts or {}) do
    if preview.name == "small-electric-pole" or preview.name == "medium-electric-pole" or
      preview.name == "big-electric-pole" or preview.name == "substation" then
      local position = table_to_position(preview.position)
      if position ~= nil then
        planned_positions[string.format("%.2f:%.2f", position.x, position.y)] = true
      end
    end
  end
  for _, pole in ipairs(poles) do
    local key = string.format("%.2f:%.2f", pole.position.x, pole.position.y)
    if not planned_positions[key] then
      local ok_network, network_id = pcall(function()
        return pole.electric_network_id
      end)
      if not ok_network or network_id ~= nil then
        return true
      end
    end
  end
  return false
end

local function validate_execution_preconditions(state, task, surface, force)
  local plan = state.plans[task.plan_id]
  if plan == nil then
    return false, "approved plan is missing"
  end
  local ok_inputs, input_error = validate_input_contracts(state, task, plan)
  if not ok_inputs then
    return false, input_error
  end
  if not mission_api.task_uses_bootstrap_supply(task) and
    not has_power_anchor(task, plan, surface, force) then
    return false, "no reachable existing electric-pole anchor remains near the approved footprint"
  end
  local placement_errors = validate_plan_placements(plan)
  if #placement_errors > 0 then
    return false, placement_errors[1] .. "; create a new plan revision"
  end
  return true, "input contracts, footprint, approval, and power anchor are valid"
end

local function plan_action_payload(action)
  if action == nil then
    return {}
  end
  return action.payload or action.action or action
end

local function planned_action_map(plan)
  local result = {}
  for _, action in ipairs(plan.actions or {}) do
    result[tostring(action.id)] = action
  end
  return result
end

local function production_input_count(force, surface, item_name)
  local ok_stats, statistics = pcall(function()
    return force.get_item_production_statistics(surface)
  end)
  if not ok_stats or statistics == nil then
    return nil
  end
  local ok_count, count = pcall(function()
    return statistics.get_input_count(item_name)
  end)
  if not ok_count then
    ok_count, count = pcall(function()
      return statistics.get_input_count({name = item_name})
    end)
  end
  if ok_count then
    return tonumber(count) or 0
  end
  return nil
end

local function verification_diagnostics(plan, surface, force)
  local diagnostics = {no_power = 0, starvation = 0, output_blockage = 0}
  for _, action in ipairs(plan.actions or {}) do
    local payload = plan_action_payload(action)
    if payload.recipe ~= nil and payload.position ~= nil then
      local entity = surface.find_entity(payload.entity, table_to_position(payload.position))
      if entity ~= nil and entity.valid and entity.force.name == force.name then
        if entity.status == defines.entity_status.no_power or
          entity.status == defines.entity_status.low_power then
          diagnostics.no_power = diagnostics.no_power + 1
        elseif entity.status == defines.entity_status.no_fuel or
          entity.status == defines.entity_status.no_ingredients or
          entity.status == defines.entity_status.no_input_fluid or
          entity.status == defines.entity_status.item_ingredient_shortage then
          diagnostics.starvation = diagnostics.starvation + 1
        elseif entity.status == defines.entity_status.full_output then
          diagnostics.output_blockage = diagnostics.output_blockage + 1
        end
      end
    end
  end
  return diagnostics
end

local function connected_entity_at(surface, force, inserter, position)
  if position == nil then
    return nil
  end
  for _, candidate in ipairs(surface.find_entities_filtered({
    position = position,
    force = force
  })) do
    if candidate.valid and candidate ~= inserter and
      candidate.type ~= "electric-pole" and candidate.type ~= "character" and
      candidate.type ~= "unit" and candidate.type ~= "corpse" then
      return candidate
    end
  end
  return nil
end

mission_api.direction_between_tiles = function(left, right)
  if right.x > left.x then
    return defines.direction.east
  elseif right.x < left.x then
    return defines.direction.west
  elseif right.y > left.y then
    return defines.direction.south
  end
  return defines.direction.north
end

mission_api.planned_pipe_nodes_connected = function(left, right)
  local delta_x = right.position.x - left.position.x
  local delta_y = right.position.y - left.position.y
  local distance_tiles = math.abs(delta_x) + math.abs(delta_y)
  if distance_tiles == 1 then
    local toward_right = mission_api.direction_between_tiles(
      left.position,
      right.position
    )
    local toward_left = mission_api.direction_between_tiles(
      right.position,
      left.position
    )
    local left_open = left.entity ~= "pipe-to-ground" or
      left.direction == toward_right
    local right_open = right.entity ~= "pipe-to-ground" or
      right.direction == toward_left
    return left_open and right_open
  end
  if distance_tiles < 2 or distance_tiles > 10 or
    left.entity ~= "pipe-to-ground" or
    right.entity ~= "pipe-to-ground" or
    (delta_x ~= 0 and delta_y ~= 0) then
    return false
  end
  local left_direction = mission_api.direction_between_tiles(
    right.position,
    left.position
  )
  local right_direction = mission_api.direction_between_tiles(
    left.position,
    right.position
  )
  return left.direction == left_direction and
    right.direction == right_direction
end

mission_api.validate_planned_fluid_flow = function(flow, actions)
  local expected_fluid = tostring(flow.item or "")
  local nodes = {}
  local node_by_action = {}
  for _, action_id in ipairs(flow.action_ids or {}) do
    local key = tostring(action_id)
    local action = actions[key]
    local payload = action and plan_action_payload(action) or {}
    if payload.entity == "pipe" or
      payload.entity == "pipe-to-ground" then
      local position = table_to_position(payload.position)
      if position == nil or tostring(payload.fluid or "") ~= expected_fluid then
        return false,
          "fluid flow " .. tostring(flow.id) ..
          " has an invalid pipe action " .. key,
          {}
      end
      if node_by_action[key] == nil then
        local node = {
          action_id = key,
          entity = tostring(payload.entity),
          direction = tonumber(payload.direction) or defines.direction.north,
          position = position,
          fluid = expected_fluid
        }
        node_by_action[key] = node
        table.insert(nodes, node)
      end
    end
  end
  if #nodes == 0 then
    return false,
      "material flow " .. tostring(flow.id) .. " has no pipe actions",
      {}
  end
  local connected = {[nodes[1].action_id] = true}
  local pending = {nodes[1]}
  while #pending > 0 do
    local current = table.remove(pending)
    for _, candidate in ipairs(nodes) do
      if connected[candidate.action_id] == nil and
        mission_api.planned_pipe_nodes_connected(current, candidate) then
        connected[candidate.action_id] = true
        table.insert(pending, candidate)
      end
    end
  end
  for _, node in ipairs(nodes) do
    if connected[node.action_id] == nil then
      return false,
        "fluid flow " .. tostring(flow.id) ..
        " has disconnected pipe action " .. node.action_id,
        nodes
    end
  end
  return true, nil, nodes
end

local function verify_structure(plan, surface, force)
  local missing = {}
  local unpowered = {}
  for _, action in ipairs(plan.actions or {}) do
    local payload = plan_action_payload(action)
    if action.type == "build" and payload.entity ~= nil and payload.position ~= nil then
      local position = table_to_position(payload.position)
      local entity = position and surface.find_entity(payload.entity, position) or nil
      local rail_carriage =
        (payload.entity == "locomotive" or
          payload.entity == "cargo-wagon") and
        trim(payload.rail_service_id) ~= ""
      local moving_rail_carriage = rail_carriage and
        mission_api.rail_carriage_action_valid(
          surface,
          force,
          payload
        ) or false
      if (entity == nil or not entity.valid or entity.force.name ~= force.name) and
        not moving_rail_carriage then
        table.insert(missing, tostring(payload.entity) .. "@" .. tostring(position and position.x or "?") ..
          "," .. tostring(position and position.y or "?"))
      elseif not moving_rail_carriage then
        if payload.direction ~= nil and
          not mission_api.entity_direction_matches(
            entity,
            payload.direction
          ) then
          table.insert(
            missing,
            tostring(action.id) .. " " .. tostring(payload.entity) ..
              "@" .. tostring(position.x) .. "," .. tostring(position.y) ..
              " has direction " .. tostring(entity.direction) ..
              " instead of " .. tostring(payload.direction)
          )
        end
        if payload.entity == "underground-belt" and
          payload.belt_to_ground_type ~= nil and
          entity.belt_to_ground_type ~= payload.belt_to_ground_type then
          table.insert(
            missing,
            tostring(action.id) .. " " .. tostring(payload.entity) ..
              "@" .. tostring(position.x) .. "," .. tostring(position.y) ..
              " has underground endpoint type " ..
              tostring(entity.belt_to_ground_type) .. " instead of " ..
              tostring(payload.belt_to_ground_type)
          )
        end
        if (entity.type == "transport-belt" or
          entity.type == "underground-belt") and
          trim(payload.material_item) ~= "" then
          local expected_item = tostring(payload.material_item)
          local contaminated_items = {}
          for line_index = 1, 2 do
            local ok_line, line = pcall(function()
              return entity.get_transport_line(line_index)
            end)
            if ok_line and line ~= nil and line.valid then
              for name, count in pairs(line.get_contents() or {}) do
                local item_name = tostring(name)
                local item_count = tonumber(count) or 0
                if type(count) == "table" then
                  item_name = tostring(count.name or "")
                  item_count = tonumber(count.count) or 0
                end
                if item_name ~= "" and item_name ~= expected_item and
                  item_count > 0 then
                  contaminated_items[item_name] =
                    (contaminated_items[item_name] or 0) + item_count
                end
              end
            end
          end
          if next(contaminated_items) ~= nil then
            local observed = {}
            for _, item_name in ipairs(sorted_keys(contaminated_items)) do
              table.insert(
                observed,
                item_name .. "=" ..
                  tostring(contaminated_items[item_name])
              )
            end
            table.insert(
              missing,
              tostring(action.id) .. " " .. tostring(payload.entity) ..
                "@" .. tostring(position.x) .. "," ..
                tostring(position.y) .. " expected " .. expected_item ..
                " carries off-contract " .. table.concat(observed, ",")
            )
          end
        end
        if entity.type == "electric-pole" and
          payload.power_parent_position ~= nil then
          local parent = mission_api.approved_power_parent(
            surface,
            force,
            payload
          )
          local connected = false
          if parent ~= nil and parent.valid then
            pcall(function()
              local connector = entity.get_wire_connector(
                defines.wire_connector_id.pole_copper,
                false
              )
              local parent_connector = parent.get_wire_connector(
                defines.wire_connector_id.pole_copper,
                false
              )
              connected = connector ~= nil and parent_connector ~= nil and
                connector.is_connected_to(parent_connector)
            end)
          end
          if not connected then
            table.insert(
              missing,
              tostring(action.id) ..
                " is missing its approved electric-pole connection"
            )
          end
        end
        if entity.type == "inserter" then
          if trim(payload.filter_item) ~= "" then
            local configured = nil
            local ok_filter = pcall(function()
              configured = entity.get_filter(1)
            end)
            local configured_name = type(configured) == "table" and
              tostring(configured.name or "") or tostring(configured or "")
            if not ok_filter or
              configured_name ~= tostring(payload.filter_item) or
              entity.inserter_filter_mode ~= "whitelist" or
              entity.use_filters ~= true then
              table.insert(
                missing,
                tostring(payload.entity) ..
                  " has an inactive or incorrect item filter"
              )
            end
          end
          if entity.status == defines.entity_status.no_power or
            entity.status == defines.entity_status.low_power then
            table.insert(unpowered, tostring(payload.entity) .. " has no usable power")
          end
          local pickup_position = entity.pickup_position
          local drop_position = entity.drop_position
          local pickup_entity = connected_entity_at(
            surface,
            force,
            entity,
            pickup_position
          )
          local drop_entity = connected_entity_at(
            surface,
            force,
            entity,
            drop_position
          )
          local rail_transfer =
            payload.rail_station_transfer == true
          if (
            not rail_transfer and
            (pickup_entity == nil or drop_entity == nil)
          ) or (
            rail_transfer and
            pickup_entity == nil and drop_entity == nil
          ) then
            table.insert(
              missing,
              tostring(action.id) .. " " .. tostring(payload.entity) ..
              "@" .. tostring(position.x) .. "," .. tostring(position.y) ..
              " does not connect its approved pickup and drop entities" ..
              " (pickup=" .. tostring(pickup_position and pickup_position.x or "?") ..
              "," .. tostring(pickup_position and pickup_position.y or "?") ..
              ":" .. tostring(pickup_entity and pickup_entity.name or "nil") ..
              " drop=" .. tostring(drop_position and drop_position.x or "?") ..
              "," .. tostring(drop_position and drop_position.y or "?") ..
              ":" .. tostring(drop_entity and drop_entity.name or "nil") .. ")"
            )
          end
        end
        if payload.recipe ~= nil then
          local ok_recipe, recipe = pcall(function()
            return entity.get_recipe()
          end)
          local recipe_name = ok_recipe and recipe and recipe.name or nil
          if recipe_name ~= payload.recipe and not (
            entity.type == "furnace" and recipe_name == nil
          ) then
            table.insert(
              missing,
              tostring(action.id) .. " " .. tostring(payload.entity) ..
              "@" .. tostring(position.x) .. "," .. tostring(position.y) ..
              " has recipe " .. tostring(recipe_name or "nil") ..
              " instead of " .. tostring(payload.recipe)
            )
          end
        end
      end
      if #missing >= 10 then
        break
      end
    end
  end
  if #missing > 0 then
    return false, "structural verification failed: " .. table.concat(missing, ", "), false
  end
  if #unpowered > 0 then
    return false, "structural verification waiting for power: " ..
      table.concat(unpowered, ", "), true
  end
  if tonumber(plan.revision_schema or 1) >= 2 then
    local actions = planned_action_map(plan)
    local fluid_pipe_by_position = {}
    for _, flow in ipairs(plan.material_flows or {}) do
      if tostring(flow.material_kind or "item") == "fluid" then
        local valid, flow_error, nodes =
          mission_api.validate_planned_fluid_flow(flow, actions)
        if not valid then
          return false, flow_error, false
        end
        for _, node in ipairs(nodes) do
          local key = tostring(math.floor(node.position.x)) .. ":" ..
            tostring(math.floor(node.position.y))
          local existing = fluid_pipe_by_position[key]
          if existing ~= nil and existing.fluid ~= node.fluid then
            return false, "approved fluid routes mix " ..
              existing.fluid .. " with " .. node.fluid, false
          end
          fluid_pipe_by_position[key] = node
        end
      else
      local belt_steps = {}
      for _, action_id in ipairs(flow.action_ids or {}) do
        local action = actions[tostring(action_id)]
        local payload = action and plan_action_payload(action) or {}
        if (payload.entity == "transport-belt" or
          payload.entity == "underground-belt") and payload.position ~= nil then
          table.insert(belt_steps, {
            position = table_to_position(payload.position),
            direction = tonumber(payload.direction),
            entity = payload.entity,
            belt_to_ground_type = payload.belt_to_ground_type
          })
        end
      end
      if #belt_steps == 0 then
        return false, "material flow " .. tostring(flow.id) ..
          " has no transport belt actions", false
      end
      for index = 1, #belt_steps - 1 do
        local current = belt_steps[index]
        local following = belt_steps[index + 1]
        local current_position = current.position
        local following_position = following.position
        local distance_tiles = math.abs(current_position.x - following_position.x) +
          math.abs(current_position.y - following_position.y)
        local underground_pair = current.entity == "underground-belt" and
          following.entity == "underground-belt" and
          current.belt_to_ground_type == "input" and
          following.belt_to_ground_type == "output"
        if underground_pair then
          local aligned = current_position.x == following_position.x or
            current_position.y == following_position.y
          local expected_direction = defines.direction.north
          if following_position.x > current_position.x then
            expected_direction = defines.direction.east
          elseif following_position.x < current_position.x then
            expected_direction = defines.direction.west
          elseif following_position.y > current_position.y then
            expected_direction = defines.direction.south
          end
          if not aligned or distance_tiles < 2 or distance_tiles > 5 or
            current.direction ~= expected_direction or
            following.direction ~= expected_direction then
            return false, "material flow " .. tostring(flow.id) ..
              " has an invalid underground-belt pair", false
          end
        else
          if distance_tiles ~= 1 then
            return false, "material flow " .. tostring(flow.id) ..
              " has a missing or non-adjacent belt segment", false
          end
          local expected_direction = defines.direction.north
          if following_position.x > current_position.x then
            expected_direction = defines.direction.east
          elseif following_position.x < current_position.x then
            expected_direction = defines.direction.west
          elseif following_position.y > current_position.y then
            expected_direction = defines.direction.south
          end
          if current.direction ~= expected_direction then
            return false, "material flow " .. tostring(flow.id) ..
              " has a belt pointing away from its next segment", false
          end
        end
      end
      end
    end
    for key, pipe in pairs(fluid_pipe_by_position) do
      local separator = string.find(key, ":", 1, true)
      local x = tonumber(string.sub(key, 1, separator - 1))
      local y = tonumber(string.sub(key, separator + 1))
      for _, offset in ipairs({
        {x = 1, y = 0},
        {x = 0, y = 1}
      }) do
        local other = fluid_pipe_by_position[
          tostring(x + offset.x) .. ":" .. tostring(y + offset.y)
        ]
        if other ~= nil and other.fluid ~= pipe.fluid and
          mission_api.planned_pipe_nodes_connected(pipe, other) then
          return false, "approved " .. pipe.fluid .. " and " ..
            other.fluid .. " pipe networks touch", false
        end
      end
    end
  end
  return true, nil, false
end

mission_api.verify_observation_contract = function(state, task, spec, surface, force)
  local domain = tostring(spec.domain or "")
  if domain ~= "resource-discovery" and domain ~= "power" and
    domain ~= "supply-stock" and
    domain ~= "fish-gathering" and
    domain ~= "mining-outputs" and domain ~= "smelting-outputs" and
    domain ~= "production-outputs" and domain ~= "fluid-chemistry-outputs" and
    domain ~= "sulfuric-electronics-outputs" and
    domain ~= "water-fed-assembly-outputs" and
    domain ~= "advanced-oil-components-outputs" and
    domain ~= "uranium-processing-stock" and
    domain ~= "rocket-propellant-outputs" and
    domain ~= "rocket-construction" and
    domain ~= "science-labs" and domain ~= "research-trigger" and
    domain ~= "rocket-launch" and domain ~= "rail-deliveries" then
    return nil, nil
  end
  local mission = state.missions[tostring(task.mission_id or "")]
  if mission == nil then
    return "blocked", "mission observation contract has no authoritative mission"
  end
  local zone
  for _, candidate in ipairs((mission.envelope or {}).expansion_zones or {}) do
    if tostring(candidate.surface or "") == surface.name then
      zone = candidate
      break
    end
  end
  if zone == nil then
    return "blocked", "mission observation contract has no approved surface zone"
  end
  local bounds = zone.area or zone
  local area = {
    {
      tonumber(bounds.left_top_x),
      tonumber(bounds.left_top_y)
    },
    {
      tonumber(bounds.right_bottom_x),
      tonumber(bounds.right_bottom_y)
    }
  }
  if area[1][1] == nil or area[1][2] == nil or
    area[2][1] == nil or area[2][2] == nil then
    return "blocked", "mission observation zone bounds are invalid"
  end
  local contracts = spec.contracts or {}
  if domain == "supply-stock" then
    local item = trim(contracts.item)
    local minimum_count = math.max(
      1,
      math.floor(tonumber(contracts.minimum_count) or 1)
    )
    if item == "" then
      return "blocked", "supply-stock contract has no target item"
    end
    local stocked = 0
    local chests = state.supply_chests[supply_key(force.name)] or {}
    for _, chest in pairs(chests) do
      if tostring(chest.surface or "") == surface.name then
        local inventory = chest_inventory(chest)
        if inventory ~= nil and inventory.valid then
          stocked = stocked + inventory.get_item_count(item)
        end
      end
    end
    if stocked < minimum_count then
      return "blocked", "registered supply has " .. tostring(stocked) .. " " ..
        item .. " but requires " .. tostring(minimum_count)
    end
    return "complete", "verified registered supply stock: " .. item .. "=" ..
      tostring(stocked) .. "/" .. tostring(minimum_count)
  end
  if domain == "fish-gathering" then
    local endpoint_id = tostring(contracts.endpoint_id or "")
    local endpoint = state.input_endpoints[endpoint_id]
    if endpoint == nil or tostring(endpoint.item or "") ~=
      tostring(contracts.item or "") then
      return "blocked", "approved gathered-input endpoint is missing"
    end
    local position = table_to_position(contracts.position)
    local entity_name = tostring(contracts.entity or "")
    local chest = position and surface.find_entity(entity_name, position) or nil
    if chest == nil or not chest.valid or chest.force.name ~= force.name or
      tonumber(endpoint.unit_number) ~= chest.unit_number then
      return "blocked", "approved gathered-input buffer identity changed"
    end
    local inventory = chest.get_inventory(defines.inventory.chest)
    local minimum_count = math.max(
      1,
      math.floor(tonumber(contracts.minimum_count) or 1)
    )
    if inventory == nil or not inventory.valid or
      inventory.get_item_count(tostring(contracts.item or "")) <
        minimum_count then
      return "blocked", "approved gathered input is absent from its buffer"
    end
    local remaining = mission_api.approved_entity_by_unit_number(
      surface,
      tonumber(contracts.gatherable_unit_number),
      tostring(contracts.gatherable_name or ""),
      contracts.gatherable_position
    )
    if remaining ~= nil and remaining.valid then
      return "blocked", "approved gatherable still exists after committed collection"
    end
    return "complete", "verified gathered raw fish and registered input buffer"
  end
  if domain == "research-trigger" then
    local technology_name = tostring(contracts.technology or "")
    local technology = force.technologies[technology_name]
    if technology == nil then
      return "blocked", "approved research-trigger technology is unavailable"
    end
    if technology.researched then
      return "complete", "verified world research trigger for " .. technology_name
    end
    local position = table_to_position(contracts.position)
    local entity_name = tostring(contracts.entity or "")
    local entity = position and surface.find_entity(entity_name, position) or nil
    if entity == nil or not entity.valid or entity.force.name ~= force.name then
      return "blocked", "approved research-trigger entity is missing"
    end
    if entity.status == defines.entity_status.no_power or
      entity.status == defines.entity_status.low_power then
      return "working", "waiting for research-trigger pumpjack power"
    end
    return "working", "waiting for Factorio to satisfy " .. technology_name ..
      " from the approved world trigger"
  end
  if domain == "rocket-launch" then
    local verification = task.verification_state or {}
    task.verification_state = verification
    local silo_position = table_to_position(contracts.silo_position)
    local silo = silo_position and surface.find_entity("rocket-silo", silo_position) or nil
    if silo == nil or not silo.valid or silo.force.name ~= force.name or
      (tonumber(contracts.silo_unit_number) ~= nil and
        silo.unit_number ~= tonumber(contracts.silo_unit_number)) then
      return "blocked", "approved rocket silo identity changed before verification"
    end
    local baseline = tonumber(verification.rocket_launch_baseline)
    local ordered_tick = tonumber(verification.rocket_launch_ordered_tick)
    if baseline == nil or ordered_tick == nil then
      return "blocked", "approved rocket launch action was not committed"
    end
    local launched = tonumber(force.rockets_launched) or 0
    local completed = math.max(0, launched - baseline)
    local required = math.max(1, tonumber(contracts.minimum_launches) or 1)
    verification.rockets_launched = completed
    if completed >= required then
      return "complete", "verified " .. tostring(completed) ..
        " rocket launches after approved actions"
    end
    local deadline = tonumber(spec.deadline_ticks) or 21600
    if game.tick - ordered_tick >= deadline then
      return "blocked", "rocket launch was ordered but no completed launch was observed"
    end
    return "working", "waiting for approved rocket launches: " ..
      tostring(completed) .. "/" .. tostring(required)
  end
  if domain == "rocket-construction" then
    local verification = task.verification_state or {}
    task.verification_state = verification
    local silo_position = table_to_position(contracts.silo_position)
    local silo = silo_position and
      surface.find_entity("rocket-silo", silo_position) or nil
    if silo == nil or not silo.valid or silo.force.name ~= force.name then
      return "blocked", "approved rocket silo is missing during construction"
    end
    local bound_unit_number = tonumber(
      verification.rocket_silo_unit_number
    )
    if bound_unit_number ~= nil and
      silo.unit_number ~= bound_unit_number then
      return "blocked", "approved rocket silo identity changed during construction"
    end
    verification.rocket_silo_unit_number = silo.unit_number
    local expected_recipe = tostring(contracts.recipe or "rocket-part")
    local ok_recipe, current_recipe = pcall(function()
      return silo.get_recipe()
    end)
    if not ok_recipe or current_recipe == nil or
      current_recipe.name ~= expected_recipe then
      return "blocked", "approved rocket silo no longer crafts " ..
        expected_recipe
    end
    local required_parts = math.max(
      1,
      math.floor(tonumber(contracts.required_parts) or 100)
    )
    local completed_parts = tonumber(silo.rocket_parts) or 0
    local ok_rocket, rocket = pcall(function()
      return silo.rocket
    end)
    local rocket_ready = ok_rocket and rocket ~= nil and rocket.valid
    verification.rocket_parts_required = required_parts
    verification.rocket_parts_completed = completed_parts
    verification.rocket_ready = rocket_ready
    verification.rocket_construction_started_tick =
      verification.rocket_construction_started_tick or game.tick
    if rocket_ready or completed_parts >= required_parts then
      verification.rocket_completed_tick =
        verification.rocket_completed_tick or game.tick
      return "complete", "verified an assembled rocket in the approved silo"
    end
    local deadline = tonumber(spec.deadline_ticks) or 108000
    local elapsed = game.tick -
      verification.rocket_construction_started_tick
    if elapsed >= deadline then
      local diagnostics = {
        "rocket parts=" .. tostring(completed_parts) ..
          "/" .. tostring(required_parts)
      }
      if silo.status == defines.entity_status.no_power or
        silo.status == defines.entity_status.low_power then
        table.insert(diagnostics, "silo has no usable power")
      elseif silo.status == defines.entity_status.no_ingredients or
        silo.status == defines.entity_status.no_input_fluid or
        silo.status == defines.entity_status.item_ingredient_shortage then
        table.insert(diagnostics, "silo is starved for ingredients")
      elseif silo.status == defines.entity_status.full_output then
        table.insert(diagnostics, "silo output is blocked")
      else
        table.insert(
          diagnostics,
          "silo status=" .. tostring(silo.status)
        )
      end
      local depleted = {}
      for _, contract in ipairs(contracts.ingredient_endpoints or {}) do
        local endpoint_id = tostring(contract.endpoint_id or "")
        local item = tostring(contract.item or "")
        local endpoint = state.input_endpoints[endpoint_id]
        local inventory = chest_inventory(endpoint)
        if inventory == nil or not inventory.valid or
          inventory.get_item_count(item) <= 0 then
          table.insert(depleted, item .. "@" .. endpoint_id)
        end
      end
      if #depleted > 0 then
        table.sort(depleted)
        table.insert(
          diagnostics,
          "depleted endpoints=" .. table.concat(depleted, ",")
        )
      end
      return "blocked", "rocket construction missed its deadline: " ..
        table.concat(diagnostics, "; ")
    end
    return "working", "building rocket parts " ..
      tostring(completed_parts) .. "/" .. tostring(required_parts)
  end
  if domain == "rail-deliveries" then
    local verification = task.verification_state or {}
    task.verification_state = verification
    verification.rail_started_tick =
      verification.rail_started_tick or game.tick
    verification.rail_services = verification.rail_services or {}
    local deadline = tonumber(spec.deadline_ticks) or 21600
    local waiting = {}
    local first_failure = nil
    for _, contract in ipairs(contracts.endpoints or {}) do
      local endpoint_id = tostring(contract.endpoint_id or "")
      local endpoint = state.input_endpoints[endpoint_id]
      local entity = endpoint and resolve_entity(endpoint) or nil
      local expected_position = table_to_position(contract.position)
      if endpoint == nil or entity == nil or not entity.valid or
        expected_position == nil or
        tostring(endpoint.item or "") ~= tostring(contract.item or "") or
        tonumber(endpoint.rate_per_minute) ~=
          tonumber(contract.rate_per_minute) or
        distance(entity.position, expected_position) > 0.1 or
        entity.force.name ~= force.name or
        entity.surface.name ~= surface.name then
        return "blocked", "managed rail output changed: " .. endpoint_id
      end
    end
    for _, contract in ipairs(contracts.services or {}) do
      local service_id = tostring(contract.id or "")
      local service = state.rail_services[service_id]
      if service == nil or tostring(service.task_id or "") ~= task.id or
        tostring(service.revision_hash or "") ~=
          tostring(task.revision_hash or "") then
        return "blocked", "approved rail service is not configured: " ..
          service_id
      end
      local train = nil
      for _, locomotive in ipairs(surface.find_entities_filtered({
        type = "locomotive",
        force = force
      })) do
        if locomotive.valid and locomotive.train ~= nil and
          tonumber(locomotive.train.id) == tonumber(service.train_id) then
          train = locomotive.train
          break
        end
      end
      if train == nil then
        return "blocked", "approved rail service train is missing: " ..
          service_id
      end
      local locomotive_count = 0
      local cargo_wagon_count = 0
      local other_wagon_count = 0
      for _, carriage in pairs(train.carriages or {}) do
        if carriage.valid and carriage.type == "locomotive" then
          locomotive_count = locomotive_count + 1
        elseif carriage.valid and carriage.type == "cargo-wagon" then
          cargo_wagon_count = cargo_wagon_count + 1
        elseif carriage.valid then
          other_wagon_count = other_wagon_count + 1
        end
      end
      if locomotive_count ~=
          math.max(
            1,
            math.floor(tonumber(service.expected_locomotives) or 2)
          ) or
        cargo_wagon_count ~=
          math.max(
            1,
            math.floor(tonumber(service.expected_cargo_wagons) or 1)
          ) or
        other_wagon_count ~= 0 then
        return "blocked", "approved rail service composition changed: " ..
          service_id
      end
      local schedule = train.schedule
      local records = schedule and schedule.records or {}
      if #records ~= 2 or
        tostring(records[1].station or "") ~=
          tostring(service.loading_station or "") or
        tostring(records[2].station or "") ~=
          tostring(service.unloading_station or "") then
        return "blocked", "approved rail schedule changed: " .. service_id
      end
      local loading_wait_matches =
        mission_api.rail_wait_condition_matches(
          records[1],
          service.loading_wait_condition,
          service.inactivity_ticks,
          service.item,
          service.loading_item_count
        )
      local unloading_wait_matches =
        mission_api.rail_wait_condition_matches(
          records[2],
          service.unloading_wait_condition,
          service.inactivity_ticks,
          nil,
          nil
        )
      if not loading_wait_matches or not unloading_wait_matches then
        return "blocked", "approved rail schedule changed: " ..
          service_id .. "; observed waits=" ..
          helpers.table_to_json({
            loading = records[1].wait_conditions or {},
            unloading = records[2].wait_conditions or {}
          })
      end
      if train.manual_mode then
        return "blocked", "approved rail service is in manual mode: " ..
          service_id
      end
      local stops = {}
      for _, stop in ipairs(surface.find_entities_filtered({
        type = "train-stop",
        force = force
      })) do
        if stop.valid and
          (stop.backer_name == service.loading_station or
            stop.backer_name == service.unloading_station) then
          stops[stop.backer_name] = (stops[stop.backer_name] or 0) + 1
          if stop.connected_rail == nil or not stop.connected_rail.valid then
            return "blocked", "approved rail stop lost its rail connection: " ..
              stop.backer_name
          end
        end
      end
      if stops[service.loading_station] ~= 1 or
        stops[service.unloading_station] ~= 1 then
        return "blocked", "approved rail service stop identity changed: " ..
          service_id
      end
      local fuel_count = 0
      for _, group in pairs(train.locomotives or {}) do
        for _, locomotive in pairs(group or {}) do
          local ok_inventory, fuel_inventory = pcall(function()
            return locomotive.get_fuel_inventory()
          end)
          if ok_inventory and fuel_inventory ~= nil and
            fuel_inventory.valid then
            for _, count in pairs(inventory_to_table(fuel_inventory)) do
              fuel_count = fuel_count + (tonumber(count) or 0)
            end
          end
        end
      end
      if fuel_count <= 0 then
        first_failure = first_failure or
          (service_id .. " has no locomotive fuel")
      end
      local deliveries = state.rail_deliveries[service_id] or {}
      local measured_rate = 0
      if #deliveries >= 2 then
        local first = deliveries[1]
        local latest = deliveries[#deliveries]
        local delivered_after_first = 0
        for index = 2, #deliveries do
          delivered_after_first = delivered_after_first +
            (tonumber(deliveries[index].amount) or 0)
        end
        local elapsed = math.max(
          1,
          (tonumber(latest.tick) or game.tick) -
            (tonumber(first.tick) or game.tick)
        )
        measured_rate = delivered_after_first * 3600 / elapsed
      end
      local minimum_rate =
        tonumber(contract.minimum_rate_per_minute) or
        tonumber(service.minimum_rate_per_minute) or
        (tonumber(service.target_rate_per_minute) or 0) * 0.8
      verification.rail_services[service_id] = {
        train_id = service.train_id,
        delivery_count = #deliveries,
        measured_rate_per_minute = measured_rate,
        fuel_count = fuel_count,
        train_state = train.state,
        station = train.station and train.station.backer_name or nil
      }
      if #deliveries < 2 then
        table.insert(
          waiting,
          service_id .. " deliveries=" .. tostring(#deliveries) .. "/2"
        )
      elseif measured_rate < minimum_rate then
        first_failure = first_failure or string.format(
          "%s delivered %.2f/min; need %.2f/min",
          service_id,
          measured_rate,
          minimum_rate
        )
      end
    end
    for _, position_data in ipairs(contracts.mining_drills or {}) do
      local position = table_to_position(position_data)
      local drill = position and
        surface.find_entity("electric-mining-drill", position) or nil
      if drill == nil or not drill.valid or drill.force.name ~= force.name then
        return "blocked", "approved rail outpost mining drill is missing"
      end
      if (tonumber(drill.energy) or 0) <= 0 or
        drill.status == defines.entity_status.no_power or
        drill.status == defines.entity_status.low_power then
        first_failure = first_failure or
          ("mining drill has no usable power at " ..
            tostring(position.x) .. "," .. tostring(position.y))
      end
    end
    if #waiting == 0 and first_failure == nil then
      local rates = {}
      for _, service_id in ipairs(sorted_keys(verification.rail_services)) do
        local service_summary =
          verification.rail_services[service_id] or {}
        table.insert(
          rates,
          string.format(
            "%s %.2f/min",
            service_id,
            tonumber(service_summary.measured_rate_per_minute) or 0
          )
        )
      end
      return "complete", "verified two deliveries per rail service: " ..
        table.concat(rates, ", ")
    end
    if game.tick - verification.rail_started_tick >= deadline then
      return "blocked", "rail delivery verification deadline: " ..
        tostring(first_failure or table.concat(waiting, ", "))
    end
    if first_failure ~= nil then
      table.insert(waiting, first_failure)
    end
    return "working", "waiting for rail service verification: " ..
      table.concat(waiting, ", ")
  end
  if domain == "uranium-processing-stock" then
    local verification = task.verification_state or {}
    task.verification_state = verification
    verification.uranium_stock_started_tick =
      verification.uranium_stock_started_tick or game.tick
    verification.stock_counts = verification.stock_counts or {}
    for _, contract in ipairs(contracts.endpoints or {}) do
      local endpoint_id = tostring(contract.endpoint_id or "")
      local endpoint = state.input_endpoints[endpoint_id]
      local entity = endpoint and resolve_entity(endpoint) or nil
      local expected_position = table_to_position(contract.position)
      if endpoint == nil or entity == nil or not entity.valid or
        expected_position == nil or
        tostring(endpoint.item or "") ~= tostring(contract.item or "") or
        tonumber(endpoint.rate_per_minute) ~=
          tonumber(contract.rate_per_minute) or
        distance(entity.position, expected_position) > 0.1 or
        entity.force.name ~= force.name or
        entity.surface.name ~= surface.name then
        return "blocked", "uranium output endpoint changed: " .. endpoint_id
      end
    end
    local missing = {}
    for item, required_amount in pairs(contracts.stock_targets or {}) do
      local amount = 0
      for _, buffer in ipairs(contracts.stock_buffers or {}) do
        local position = table_to_position(buffer.position)
        local entity = position and surface.find_entity(
          tostring(buffer.entity or ""),
          position
        ) or nil
        if entity == nil or not entity.valid or entity.force.name ~= force.name then
          return "blocked", "approved uranium stock buffer is missing"
        end
        local inventory = entity.get_inventory(defines.inventory.chest)
        if inventory == nil or not inventory.valid then
          return "blocked", "approved uranium stock buffer is not a chest"
        end
        amount = amount + inventory.get_item_count(tostring(item))
      end
      local required = math.max(0, math.floor(tonumber(required_amount) or 0))
      verification.stock_counts[tostring(item)] = amount
      if amount < required then
        table.insert(
          missing,
          tostring(item) .. "=" .. tostring(amount) .. "/" .. tostring(required)
        )
      end
    end
    table.sort(missing)
    if #missing == 0 then
      return "complete", "verified uranium isotope stock targets"
    end
    local elapsed =
      game.tick - verification.uranium_stock_started_tick
    if elapsed >= (tonumber(spec.deadline_ticks) or 21600) then
      return "blocked", "uranium stock deadline: " .. table.concat(missing, ", ")
    end
    return "working", "accumulating uranium stock: " .. table.concat(missing, ", ")
  end
  if domain == "resource-discovery" then
    local found = {}
    for _, entity in ipairs(surface.find_entities_filtered({
      area = area,
      type = "resource"
    })) do
      if entity.valid and (tonumber(entity.amount) or 0) > 0 then
        found[tostring(entity.name)] = true
      end
    end
    local missing = {}
    for _, name in ipairs(contracts.required_resources or {}) do
      if not found[tostring(name)] then
        table.insert(missing, tostring(name))
      end
    end
    if #missing > 0 then
      table.sort(missing)
      return "blocked", "bounded survey is missing " .. table.concat(missing, ", ")
    end
    if contracts.require_water then
      local water_found = false
      for x = math.floor(area[1][1]), math.ceil(area[2][1]), 4 do
        for y = math.floor(area[1][2]), math.ceil(area[2][2]), 4 do
          local tile = surface.get_tile(x, y)
          if tile ~= nil and tile.valid and
            string.find(string.lower(tile.name), "water", 1, true) ~= nil then
            water_found = true
            break
          end
        end
        if water_found then
          break
        end
      end
      if not water_found then
        return "blocked", "bounded survey is missing water"
      end
    end
    return "complete", "verified bounded resource and water contracts"
  end
  if domain == "mining-outputs" then
    for _, contract in ipairs(contracts.endpoints or {}) do
      local endpoint_id = tostring(contract.endpoint_id or "")
      local endpoint = state.input_endpoints[endpoint_id]
      if endpoint == nil then
        return "blocked", "mining output endpoint is missing: " .. endpoint_id
      end
      local entity = resolve_entity(endpoint)
      local expected_position = table_to_position(contract.position)
      if entity == nil or not entity.valid or expected_position == nil or
        tostring(endpoint.item or "") ~= tostring(contract.item or "") or
        tonumber(endpoint.rate_per_minute) ~= tonumber(contract.rate_per_minute) or
        distance(entity.position, expected_position) > 0.1 or
        entity.force.name ~= force.name or entity.surface.name ~= surface.name then
        return "blocked", "mining output endpoint changed: " .. endpoint_id
      end
    end
    for item, required_rate in pairs(contracts.aggregate_rates or {}) do
      local declared_rate = 0
      for _, endpoint in pairs(state.input_endpoints or {}) do
        local entity = resolve_entity(endpoint)
        if entity ~= nil and entity.valid and
          tostring(endpoint.item or "") == tostring(item) and
          entity.force.name == force.name and
          entity.surface.name == surface.name then
          declared_rate = declared_rate +
            math.max(0, tonumber(endpoint.rate_per_minute) or 0)
        end
      end
      if declared_rate + 0.000001 < (tonumber(required_rate) or 0) then
        return "blocked", "aggregate mining contract for " ..
          tostring(item) .. " is " .. tostring(declared_rate) ..
          "/min but requires " .. tostring(required_rate) .. "/min"
      end
    end
    local plan = state.plans[tostring(task.plan_id or "")]
    for _, action in ipairs(plan and plan.actions or {}) do
      local payload = plan_action_payload(action)
      if tostring(action.type or "") == "build" and
        tostring(payload.entity or "") == "electric-mining-drill" then
        local position = table_to_position(payload.position)
        local drill = position and surface.find_entity(
          "electric-mining-drill",
          position
        ) or nil
        if drill == nil or not drill.valid or (tonumber(drill.energy) or 0) <= 0 then
          return "blocked", "mining drill is missing power at " ..
            tostring(position and position.x or "?") .. "," ..
            tostring(position and position.y or "?")
        end
      end
    end
    if #(spec.targets or {}) > 0 or trim(spec.target_item) ~= "" then
      return "continue", "verified powered mining cells and registered ore contracts"
    end
    return "complete", "verified powered mining cells and registered ore contracts"
  end
  if domain == "smelting-outputs" or domain == "production-outputs" or
    domain == "fluid-chemistry-outputs" or
    domain == "sulfuric-electronics-outputs" or
    domain == "water-fed-assembly-outputs" or
    domain == "advanced-oil-components-outputs" or
    domain == "rocket-propellant-outputs" then
    for _, contract in ipairs(contracts.endpoints or {}) do
      local endpoint_id = tostring(contract.endpoint_id or "")
      local endpoint = state.input_endpoints[endpoint_id]
      if endpoint == nil then
        return "blocked", domain .. " endpoint is missing: " .. endpoint_id
      end
      local entity = resolve_entity(endpoint)
      local expected_position = table_to_position(contract.position)
      if entity == nil or not entity.valid or expected_position == nil or
        tostring(endpoint.item or "") ~= tostring(contract.item or "") or
        tonumber(endpoint.rate_per_minute) ~= tonumber(contract.rate_per_minute) or
        distance(entity.position, expected_position) > 0.1 or
        entity.force.name ~= force.name or entity.surface.name ~= surface.name then
        return "blocked", domain .. " endpoint changed: " .. endpoint_id
      end
    end
    if contracts.fluid_routes ~= nil then
      local plan = state.plans[tostring(task.plan_id or "")]
      local actions = planned_action_map(plan or {})
      local pipe_by_position = {}
      for _, route in ipairs(contracts.fluid_routes or {}) do
        local route_id = tostring(route.id or "")
        local expected_fluid = tostring(route.fluid or "")
        local previous_position = nil
        local previous_entity = nil
        local previous_entity_name = nil
        if route_id == "" or expected_fluid == "" or
          #(route.action_ids or {}) == 0 then
          return "blocked", "fluid route contract is incomplete"
        end
        for _, action_id in ipairs(route.action_ids or {}) do
          local action = actions[tostring(action_id)]
          local payload = action and plan_action_payload(action) or {}
          local position = table_to_position(payload.position)
          local entity_name = tostring(payload.entity or "")
          if action == nil or tostring(action.type or "") ~= "build" or
            (entity_name ~= "pipe" and entity_name ~= "pipe-to-ground") or
            position == nil or
            tostring(payload.fluid or "") ~= expected_fluid then
            return "blocked", "fluid route " .. route_id ..
              " has an invalid pipe action " .. tostring(action_id)
          end
          local entity = surface.find_entity(entity_name, position)
          if entity == nil or not entity.valid or entity.force.name ~= force.name then
            return "blocked", "fluid route " .. route_id ..
              " is missing pipe " .. tostring(action_id)
          end
          if previous_position ~= nil then
            local delta_x = position.x - previous_position.x
            local delta_y = position.y - previous_position.y
            local route_distance = math.abs(delta_x) + math.abs(delta_y)
            local connected = route_distance == 1
            if connected and previous_entity_name == "pipe-to-ground" then
              local expected_direction = nil
              if delta_x > 0 then
                expected_direction = defines.direction.east
              elseif delta_x < 0 then
                expected_direction = defines.direction.west
              elseif delta_y > 0 then
                expected_direction = defines.direction.south
              elseif delta_y < 0 then
                expected_direction = defines.direction.north
              end
              connected = previous_entity.direction == expected_direction
            end
            if connected and entity_name == "pipe-to-ground" then
              local expected_direction = nil
              if delta_x > 0 then
                expected_direction = defines.direction.west
              elseif delta_x < 0 then
                expected_direction = defines.direction.east
              elseif delta_y > 0 then
                expected_direction = defines.direction.north
              elseif delta_y < 0 then
                expected_direction = defines.direction.south
              end
              connected = entity.direction == expected_direction
            end
            if not connected and previous_entity_name == "pipe-to-ground" and
              entity_name == "pipe-to-ground" and route_distance <= 10 and
              (delta_x == 0 or delta_y == 0) then
              local previous_direction = nil
              local current_direction = nil
              if delta_x > 0 then
                previous_direction = defines.direction.west
                current_direction = defines.direction.east
              elseif delta_x < 0 then
                previous_direction = defines.direction.east
                current_direction = defines.direction.west
              elseif delta_y > 0 then
                previous_direction = defines.direction.north
                current_direction = defines.direction.south
              elseif delta_y < 0 then
                previous_direction = defines.direction.south
                current_direction = defines.direction.north
              end
              connected = previous_entity.direction == previous_direction and
                entity.direction == current_direction
            end
            if not connected then
              return "blocked", "fluid route " .. route_id ..
                " has disconnected pipe actions"
            end
          end
          local key = tostring(math.floor(position.x)) .. ":" ..
            tostring(math.floor(position.y))
          local existing_pipe = pipe_by_position[key]
          if existing_pipe ~= nil and
            existing_pipe.fluid ~= expected_fluid then
            return "blocked", "approved fluid routes mix " ..
              existing_pipe.fluid ..
              " with " .. expected_fluid
          end
          pipe_by_position[key] = {
            fluid = expected_fluid,
            entity_name = entity_name,
            direction = entity.direction
          }
          previous_position = position
          previous_entity = entity
          previous_entity_name = entity_name
        end
      end
      for key, pipe in pairs(pipe_by_position) do
        local separator = string.find(key, ":", 1, true)
        local x = tonumber(string.sub(key, 1, separator - 1))
        local y = tonumber(string.sub(key, separator + 1))
        for _, offset in ipairs({
          {x = 1, y = 0},
          {x = -1, y = 0},
          {x = 0, y = 1},
          {x = 0, y = -1}
        }) do
          local other = pipe_by_position[
            tostring(x + offset.x) .. ":" .. tostring(y + offset.y)
          ]
          if other ~= nil and other.fluid ~= pipe.fluid then
            local toward_other = nil
            local toward_pipe = nil
            if offset.x > 0 then
              toward_other = defines.direction.east
              toward_pipe = defines.direction.west
            elseif offset.x < 0 then
              toward_other = defines.direction.west
              toward_pipe = defines.direction.east
            elseif offset.y > 0 then
              toward_other = defines.direction.south
              toward_pipe = defines.direction.north
            elseif offset.y < 0 then
              toward_other = defines.direction.north
              toward_pipe = defines.direction.south
            end
            local pipe_closed = pipe.entity_name == "pipe-to-ground" and
              pipe.direction ~= toward_other
            local other_closed = other.entity_name == "pipe-to-ground" and
              other.direction ~= toward_pipe
            if not pipe_closed and not other_closed then
              return "blocked", "approved " .. pipe.fluid ..
                " and " .. other.fluid .. " pipe networks touch"
            end
          end
        end
      end
    end
    return "continue", "verified registered production output contracts"
  end
  if domain == "science-labs" then
    local found_items = {}
    local science_items = contracts.science_items or {}
    for _, contract in ipairs(contracts.endpoints or {}) do
      local endpoint_id = tostring(contract.endpoint_id or "")
      local endpoint = state.input_endpoints[endpoint_id]
      local entity = endpoint and resolve_entity(endpoint) or nil
      local expected_position = table_to_position(contract.position)
      if endpoint == nil or entity == nil or not entity.valid or
        expected_position == nil or
        tostring(endpoint.item or "") ~= tostring(contract.item or "") or
        tonumber(endpoint.rate_per_minute) ~= tonumber(contract.rate_per_minute) or
        distance(entity.position, expected_position) > 0.1 or
        entity.force.name ~= force.name or entity.surface.name ~= surface.name then
        return "blocked", "science input endpoint changed: " .. endpoint_id
      end
      found_items[tostring(endpoint.item)] = true
    end
    for _, item in ipairs(science_items) do
      if not found_items[tostring(item)] then
        return "blocked", "science lab bank is missing an input for " .. tostring(item)
      end
    end
    task.verification_state = task.verification_state or {}
    local verification = task.verification_state
    verification.science_delivery_started_tick =
      verification.science_delivery_started_tick or game.tick
    local waiting_inputs = {}
    for _, position_data in ipairs(contracts.labs or {}) do
      local position = table_to_position(position_data)
      local lab = position and surface.find_entity("lab", position) or nil
      if lab == nil or not lab.valid or lab.force.name ~= force.name then
        return "blocked", "approved science lab is missing"
      end
      if lab.status == defines.entity_status.no_power or
        lab.status == defines.entity_status.low_power then
        return "blocked", "approved science lab has no usable power"
      end
      local inventory = lab.get_inventory(defines.inventory.lab_input)
      for _, item in ipairs(science_items) do
        if inventory == nil or not inventory.valid or
          inventory.get_item_count(tostring(item)) <= 0 then
          table.insert(
            waiting_inputs,
            tostring(item) .. "@" .. tostring(position.x) .. "," ..
              tostring(position.y)
          )
        end
      end
    end
    if #waiting_inputs > 0 then
      local deadline_ticks = math.max(
        600,
        tonumber(spec.deadline_ticks) or 21600
      )
      if game.tick - verification.science_delivery_started_tick >=
        deadline_ticks then
        return "blocked", "science delivery deadline: " ..
          table.concat(waiting_inputs, ", ")
      end
      return "working", "waiting for science delivery to " ..
        tostring(#waiting_inputs) .. " lab inputs"
    end
    return "complete",
      "verified powered science lab bank with delivered registered inputs"
  end

  local poles = surface.find_entities_filtered({
    area = area,
    type = "electric-pole",
    force = force
  })
  if contracts.require_power_anchor and #poles == 0 then
    return "blocked", "mission power contract has no electric-pole anchor"
  end
  local producer_types = {
    "electric-energy-interface",
    "generator",
    "solar-panel",
    "burner-generator",
    "fusion-generator",
    "lightning-attractor"
  }
  local producer_count = 0
  for _, entity_type in ipairs(producer_types) do
    producer_count = producer_count + #surface.find_entities_filtered({
      area = area,
      type = entity_type,
      force = force
    })
  end
  if contracts.require_power_producer and producer_count == 0 then
    return "blocked", "mission power contract has no electrical producer"
  end
  return "complete", "verified powered depot anchor and electrical producer"
end

local function verify_task_plan(state, task, surface, force)
  local plan = state.plans[task.plan_id]
  if plan == nil then
    return "blocked", "plan is missing during verification"
  end
  local verification = task.verification_state or {}
  task.verification_state = verification
  verification.structure_started_tick =
    verification.structure_started_tick or game.tick
  local structure_ok, structure_error, power_only =
    verify_structure(plan, surface, force)
  if not structure_ok then
    if power_only and
      game.tick - verification.structure_started_tick < 600 then
      return "working", structure_error
    end
    return "blocked", structure_error
  end
  local spec = task.verification or plan.verification or {}
  local contract_status, contract_message =
    mission_api.verify_observation_contract(state, task, spec, surface, force)
  if contract_status ~= nil and contract_status ~= "continue" then
    return contract_status, contract_message
  end
  local targets = spec.targets or {}
  if #targets == 0 and trim(spec.target_item) ~= "" then
    targets = {{
      item = tostring(spec.target_item),
      target_rate_per_minute = tonumber(spec.target_rate_per_minute) or 0,
      minimum_rate_per_minute = tonumber(spec.minimum_rate_per_minute) or 0,
      role = "final"
    }}
  end
  if #targets == 0 then
    return "complete", "verified approved entities"
  end
  local counts = {}
  for _, target in ipairs(targets) do
    local item = tostring(target.item or "")
    local count = production_input_count(force, surface, item)
    if item == "" or count == nil then
      return "blocked", "production statistics are unavailable for " .. item
    end
    counts[item] = count
  end
  local warmup_ticks = tonumber(spec.warmup_ticks) or 3600
  local window_ticks = tonumber(spec.window_ticks) or 7200
  local deadline_ticks = tonumber(spec.deadline_ticks) or 21600
  verification.started_tick = verification.started_tick or game.tick
  verification.samples_by_item = verification.samples_by_item or {}
  verification.measured_rates = verification.measured_rates or {}
  for item, count in pairs(counts) do
    verification.samples_by_item[item] = verification.samples_by_item[item] or {}
    local samples = verification.samples_by_item[item]
    table.insert(samples, {tick = game.tick, count = count})
    while #samples > 256 do
      table.remove(samples, 1)
    end
  end

  local elapsed_total = game.tick - verification.started_tick
  if elapsed_total < warmup_ticks then
    return "working", "warming production for " .. tostring(warmup_ticks - elapsed_total) .. " ticks"
  end
  if verification.warmup_complete_tick == nil then
    verification.warmup_complete_tick = game.tick
    verification.baseline_counts = {}
    for item, count in pairs(counts) do
      verification.baseline_counts[item] = count
      verification.samples_by_item[item] = {{tick = game.tick, count = count}}
    end
    return "working", "warm-up complete; measuring the two-minute production window"
  end
  local measured_ticks = game.tick - verification.warmup_complete_tick
  verification.measured_ticks = measured_ticks
  local all_satisfied = true
  local first_deficient = nil
  local rate_messages = {}
  for _, target in ipairs(targets) do
    local item = tostring(target.item)
    local minimum_rate = tonumber(target.minimum_rate_per_minute) or 0
    local cutoff_tick = game.tick - window_ticks
    local baseline_sample = nil
    for _, sample in ipairs(verification.samples_by_item[item] or {}) do
      if sample.tick <= cutoff_tick and (
        baseline_sample == nil or sample.tick > baseline_sample.tick
      ) then
        baseline_sample = sample
      end
    end
    baseline_sample = baseline_sample or
      (verification.samples_by_item[item] or {})[1] or {
        tick = verification.warmup_complete_tick,
        count = tonumber((verification.baseline_counts or {})[item]) or counts[item]
      }
    local sample_ticks = math.max(0, game.tick - baseline_sample.tick)
    local measured_rate = 0
    if sample_ticks > 0 then
      measured_rate = math.max(0, counts[item] - baseline_sample.count) *
        3600 / sample_ticks
    end
    verification.measured_rates[item] = measured_rate
    if measured_rate < minimum_rate then
      all_satisfied = false
      first_deficient = first_deficient or {
        item = item,
        measured = measured_rate,
        minimum = minimum_rate
      }
    end
    table.insert(rate_messages, string.format("%s %.2f/min", item, measured_rate))
  end
  local contracts = spec.contracts or {}
  local supply_item = trim(contracts.supply_item)
  local minimum_supply_count = math.max(
    0,
    math.floor(tonumber(contracts.minimum_supply_count) or 0)
  )
  local supply_count = 0
  if supply_item ~= "" and minimum_supply_count > 0 then
    local chests = state.supply_chests[supply_key(force.name)] or {}
    for _, chest in pairs(chests) do
      if tostring(chest.surface or "") == surface.name then
        local inventory = chest_inventory(chest)
        if inventory ~= nil and inventory.valid then
          supply_count = supply_count + inventory.get_item_count(supply_item)
        end
      end
    end
    verification.supply_item = supply_item
    verification.supply_count = supply_count
    verification.minimum_supply_count = minimum_supply_count
  end
  if measured_ticks >= window_ticks and all_satisfied then
    if supply_item ~= "" and supply_count < minimum_supply_count then
      return "working", "stocking registered supply " .. supply_item .. " " ..
        tostring(supply_count) .. "/" .. tostring(minimum_supply_count)
    end
    verification.measured_rate_per_minute =
      verification.measured_rates[tostring(spec.target_item or targets[1].item)] or 0
    return "complete", "verified " .. table.concat(rate_messages, ", ") ..
      " over the latest " .. tostring(window_ticks) .. " ticks"
  end
  if elapsed_total >= deadline_ticks then
    if all_satisfied and supply_item ~= "" and
      supply_count < minimum_supply_count then
      return "blocked", "registered supply deadline: " .. supply_item .. "=" ..
        tostring(supply_count) .. "/" .. tostring(minimum_supply_count)
    end
    local diagnostics = verification_diagnostics(plan, surface, force)
    local deficient = first_deficient or {
      item = "unknown",
      measured = 0,
      minimum = 0
    }
    return "blocked", string.format(
      "verification deadline: first deficient %s at %.2f/min (need %.2f); no power=%d, starved=%d, output blocked=%d",
      deficient.item,
      deficient.measured,
      deficient.minimum,
      diagnostics.no_power,
      diagnostics.starvation,
      diagnostics.output_blockage
    )
  end
  return "working", "measuring " .. table.concat(rate_messages, ", ") ..
    " over " .. tostring(measured_ticks) .. "/" .. tostring(window_ticks) .. " ticks"
end

local function pause_completed_batch_production(state, task, fixture_force)
  local plan = state.plans[tostring(task.plan_id or "")]
  local spec = plan and plan.verification or {}
  local contracts = spec.contracts or {}
  if not contracts.pause_and_release_inputs_on_complete and
    fixture_force ~= true then
    return true, nil
  end
  if task.batch_production_paused_tick ~= nil then
    release_input_allocations(task)
    return true, nil
  end
  local surface = plan and get_surface(plan.surface) or nil
  local force = plan and game.forces[plan.force] or nil
  if surface == nil or force == nil then
    return false, "batch production cannot resolve its approved surface or force"
  end
  local paused = 0
  for _, action in ipairs(plan.actions or {}) do
    local payload = plan_action_payload(action)
    if tostring(action.type or "") == "build" and
      trim(payload.recipe) ~= "" and payload.position ~= nil then
      local position = table_to_position(payload.position)
      local entity = position and
        surface.find_entity(tostring(payload.entity or ""), position) or nil
      if entity == nil or not entity.valid or entity.force.name ~= force.name then
        return false, "batch production machine is missing before input release"
      end
      local ok = pcall(function()
        entity.active = false
      end)
      if not ok or entity.active then
        return false, "batch production machine could not be paused safely"
      end
      paused = paused + 1
    end
  end
  if paused == 0 then
    return false, "batch production plan contains no pausable crafting machines"
  end
  task.batch_production_paused_tick = game.tick
  task.batch_production_paused_entities = paused
  release_input_allocations(task)
  add_event("batch_production_paused", {
    task_id = task.id,
    plan_id = task.plan_id,
    paused_entities = paused,
    player_index = task.owner_player or task.target_player
  })
  return true, nil
end

local function apply_task_result(state, task, step, record, status, message)
  local index = tonumber(task.current_step or 0) + 1
  local stored_step = task.steps and task.steps[index] or nil
  if stored_step ~= nil and stored_step.id ~= step.id then
    return {ok = false, error = "step does not match the task's current step"}
  end
  stored_step = stored_step or step
  if status == "complete" and index >= #(task.steps or {}) then
    local paused, pause_error = pause_completed_batch_production(state, task)
    if not paused then
      status = "blocked"
      message = pause_error
    end
  end
  if status == "complete" then
    stored_step.status = "complete"
    stored_step.blocker = ""
    task.current_step = index
    task.blocker = ""
    if task.current_step >= #(task.steps or {}) then
      task.status = "complete"
      task.progress_note = message or "Task complete."
      release_task_reservation(task, "completed")
      if record ~= nil then
        record.status = "idle"
        record.current_task = nil
        record.destination = nil
      end
      if release_task_workers ~= nil then
        release_task_workers(task)
      end
      local plan = task.plan_id and state.plans[task.plan_id] or nil
      if plan ~= nil and plan.revision_hash == task.revision_hash then
        plan.status = "complete"
        plan.completed_tick = game.tick
      end
      add_event("task_completed", {
        task_id = task.id,
        plan_id = task.plan_id,
        player_index = task.owner_player or task.target_player
      })
    else
      task.status = "active"
      task.progress_note = message or "Step complete."
    end
  elseif status == "working" then
    stored_step.status = "working"
    task.status = "working"
    task.progress_note = message or stored_step.description or "Working."
  else
    stored_step.status = "blocked"
    stored_step.blocker = message or "Worker step blocked."
    task.status = "blocked"
    task.blocker = stored_step.blocker
    task.progress_note = stored_step.blocker
    if record ~= nil then
      record.status = "blocked"
    end
  end
  return {
    ok = true,
    status = status,
    message = status ~= "blocked" and message or nil,
    error = status == "blocked" and message or nil,
    task = task
  }
end

local function bridge_worker_step(payload)
  local task_id = tostring(payload.task_id or "")
  local step = payload.step or {}
  local action = step.action or {}
  local state = ensure_storage()
  local task = state.tasks[task_id]
  if task == nil then
    return {ok = false, error = "task not found: " .. task_id}
  end
  local action_key = trim(payload.idempotency_key or action.idempotency_key or (task_id .. ":" .. tostring(step.id)))
  local executed = state.executed_actions[action_key]
  if executed ~= nil then
    return {
      ok = true,
      status = "complete",
      message = executed.message,
      duplicate = true,
      task = task
    }
  end
  if task.status ~= "active" and task.status ~= "working" then
    return {ok = false, error = "task is not active: " .. tostring(task.status)}
  end
  local index = tonumber(task.current_step or 0) + 1
  local current_step = task.steps and task.steps[index] or nil
  if current_step ~= nil and current_step.id ~= step.id then
    return {ok = false, error = "requested step is not current for task " .. task_id}
  end
  local approved, approval_error = validate_task_approval(state, task, action)
  if not approved then
    return apply_task_result(state, task, step, nil, "blocked", approval_error)
  end

  local force = get_force(task.force)
  local surface = get_surface(task.surface)
  local step_type = tostring(step.type or "")
  if step_type == "inspect" then
    local ok, message = validate_execution_preconditions(state, task, surface, force)
    local status = ok and "complete" or "blocked"
    local response = apply_task_result(state, task, step, nil, status, message)
    if status == "complete" then
      state.executed_actions[action_key] = {tick = game.tick, message = message}
    end
    return response
  end
  if step_type == "verify" then
    local status, message = verify_task_plan(state, task, surface, force)
    local response = apply_task_result(state, task, step, nil, status, message)
    if status == "complete" then
      state.executed_actions[action_key] = {tick = game.tick, message = message}
    end
    return response
  end
  if step_type == "reserve_materials" then
    local valid, validation_message = validate_execution_preconditions(
      state,
      task,
      surface,
      force
    )
    if not valid then
      return apply_task_result(state, task, step, nil, "blocked", validation_message)
    end
    local conflict = reservation_conflict(task, action)
    if conflict ~= nil then
      local message = "queued behind overlapping reservation " .. tostring(conflict.id)
      return apply_task_result(state, task, step, nil, "working", message)
    end
  end

  local anchor = table_to_position(task.anchor) or {x = 0, y = 0}
  local record, worker, worker_error = acquire_worker(task, force, surface, anchor)
  if worker == nil then
    if tostring(worker_error or ""):find("all companion workers", 1, true) ~= nil then
      return apply_task_result(state, task, step, nil, "working", worker_error)
    end
    return apply_task_result(state, task, step, nil, "blocked", worker_error)
  end

  local status = "complete"
  local message = "step handled by companion"

  if step_type == "reserve_materials" then
    local ok, reservation_or_error = reserve_task_resources(task, action, worker)
    if ok then
      for _, package in ipairs(task.work_packages or {}) do
        local _, package_worker, package_error = acquire_package_worker(task, package, force, surface)
        if package_worker == nil then
          ok = false
          reservation_or_error = package_error
          break
        end
      end
      if ok then
        message = "reserved plan area, package workers, and supplied materials"
      else
        status = "blocked"
        message = reservation_or_error
      end
    else
      status = "blocked"
      message = reservation_or_error
    end
  elseif step_type == "withdraw" then
    local ok, error_message = withdraw_from_supply(force.name, worker, action.items or {})
    if ok then
      record.status = "working"
      record.current_task = task_id
      message = "withdrew reserved items"
    else
      status = "blocked"
      message = error_message
    end
  elseif step_type == "craft" then
    local inventory = worker.get_main_inventory()
    if record.crafting ~= nil and record.crafting.step_id == step.id then
      if game.tick < record.crafting.finish_tick then
        status = "working"
        message = "crafting " .. tostring(action.recipe or "items")
      else
        for name, count in pairs(record.crafting.results or {}) do
          inventory.insert({name = name, count = count})
        end
        record.crafting = nil
        message = "crafted requested items"
      end
    else
      for name, count in pairs(action.ingredients or {}) do
        if inventory.get_item_count(name) < count then
          status = "blocked"
          message = "missing ingredient " .. name
          break
        end
      end
      if status ~= "blocked" then
        for name, count in pairs(action.ingredients or {}) do
          inventory.remove({name = name, count = count})
        end
        record.crafting = {
          step_id = step.id,
          recipe = action.recipe,
          results = action.results or {},
          finish_tick = game.tick + (tonumber(action.ticks) or 30)
        }
        status = "working"
        message = "crafting " .. tostring(action.recipe or "items")
      end
    end
  elseif step_type == "move" then
    local destination = table_to_position(action.position)
    if destination == nil then
      status = "blocked"
      message = "move step requires a destination"
    elseif distance(worker.position, destination) <= 1.5 then
      worker.walking_state = {walking = false, direction = defines.direction.north}
      record.status = "working"
      record.destination = nil
      message = "arrived at the approved build position"
    else
      set_worker_destination(record, worker, destination, task_id)
      status = "working"
      message = "moving toward the approved build position"
    end
  elseif step_type == "build" then
    local ok, build_message = worker_build_entity(worker, surface, force, action)
    if ok then
      record.status = "working"
      record.current_task = task_id
      message = build_message
    else
      status = "blocked"
      message = build_message
    end
  elseif step_type == "set_recipe" then
    local ok, recipe_message = worker_set_recipe(surface, action)
    if ok then
      message = recipe_message
    else
      status = "blocked"
      message = recipe_message
    end
  elseif step_type == "register_input" then
    local ok, endpoint_message = mission_api.worker_register_input(
      worker,
      surface,
      force,
      action,
      task.owner_player or task.target_player
    )
    if ok then
      message = endpoint_message
    else
      status = "blocked"
      message = endpoint_message
    end
  elseif step_type == "register_fluid" then
    local ok, endpoint_message = mission_api.worker_register_fluid(
      worker,
      surface,
      force,
      action,
      task.owner_player or task.target_player
    )
    if ok then
      message = endpoint_message
    else
      status = "blocked"
      message = endpoint_message
    end
  elseif step_type == "register_supply" then
    local ok, supply_message = mission_api.worker_register_supply(
      worker,
      surface,
      force,
      action
    )
    if ok then
      message = supply_message
    else
      status = "blocked"
      message = supply_message
    end
  elseif step_type == "set_station_name" then
    local ok, station_message = mission_api.worker_set_station_name(
      worker,
      surface,
      force,
      action
    )
    if ok then
      message = station_message
    else
      status = "blocked"
      message = station_message
    end
  elseif step_type == "fuel_train" then
    local ok, fuel_message = mission_api.worker_fuel_train(
      worker,
      surface,
      force,
      action
    )
    if ok then
      message = fuel_message
    else
      status = "blocked"
      message = fuel_message
    end
  elseif step_type == "configure_train" then
    local ok, train_message = mission_api.worker_configure_train(
      worker,
      surface,
      force,
      action,
      task
    )
    if ok then
      message = train_message
    else
      status = "blocked"
      message = train_message
    end
  elseif step_type == "launch_rocket" then
    local ok, launch_message, retryable = mission_api.worker_launch_rocket(
      worker,
      surface,
      force,
      action,
      task
    )
    if ok then
      message = launch_message
    elseif retryable then
      status = "working"
      message = launch_message
    else
      status = "blocked"
      message = launch_message
    end
  end

  local response = apply_task_result(state, task, step, record, status, message)
  if status == "complete" then
    state.executed_actions[action_key] = {tick = game.tick, message = message}
  end
  return response
end

local function find_work_package(task, package_id)
  for _, package in ipairs(task.work_packages or {}) do
    if tostring(package.id) == tostring(package_id) then
      return package
    end
  end
  return nil
end

local function package_worker_summary(record, worker)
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

local function work_package_response(task, package, record, worker, status, message)
  return {
    ok = true,
    status = status,
    message = status ~= "blocked" and message or nil,
    error = status == "blocked" and message or nil,
    task = mission_api.work_package_response_compact and
      mission_api.runtime_task_summary(task) or task,
    package = mission_api.work_package_response_compact and
      mission_api.runtime_work_package_summary(package) or package,
    worker = package_worker_summary(record, worker)
  }
end

local function package_batch_items(task, plan, batch)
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
      end
    end
  end
  return items, nil
end

local function batch_dependencies_ready(state, task, plan, batch)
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

local function action_dependencies_ready(state, task, action)
  for _, dependency_value in ipairs(action.depends_on or {}) do
    local dependency = tostring(dependency_value)
    local dependency_key = tostring(task.revision_hash) .. ":" .. dependency
    if state.executed_actions[dependency_key] == nil then
      return false, tostring(action.id) .. " is waiting for dependency " .. dependency
    end
  end
  return true, nil
end

local function all_packages_complete(task)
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

local function block_work_package(task, package, record, message)
  package.status = "blocked"
  package.blocker = message
  task.status = "blocked"
  task.blocker = message
  task.progress_note = message
  local index = tonumber(task.current_step or 0) + 1
  local step = task.steps and task.steps[index] or nil
  if step ~= nil then
    step.status = "blocked"
    step.blocker = message
  end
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

local function bridge_work_package_step(payload)
  mission_api.work_package_response_compact = payload.compact == true
  local state = ensure_storage()
  local task = state.tasks[tostring(payload.task_id or "")]
  if task == nil then
    return {ok = false, error = "task not found: " .. tostring(payload.task_id)}
  end
  local package = find_work_package(task, tostring(payload.package_id or ""))
  if package == nil then
    return {ok = false, error = "work package not found: " .. tostring(payload.package_id)}
  end
  if package.status == "complete" then
    return work_package_response(task, package, nil, nil, "complete", "work package already complete")
  end
  if task.status ~= "active" and task.status ~= "working" then
    return {ok = false, error = "task is not active: " .. tostring(task.status), task = task}
  end
  local step_index = tonumber(task.current_step or 0) + 1
  local step = task.steps and task.steps[step_index] or nil
  if step == nil or tostring(step.type or "") ~= "execute_packages" then
    return {ok = false, error = "task is not executing work packages", task = task}
  end
  local approved, approval_error = validate_task_approval(state, task, step.action or {})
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
      local response = apply_task_result(state, task, step, nil, "complete", message)
      return {
        ok = response.ok,
        status = "complete",
        message = message,
        task = mission_api.work_package_response_compact and
          mission_api.runtime_task_summary(task) or task,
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
      task.progress_note = package.id ..
        " found no required items at the selected depot"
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
  elseif action_type == "transfer_inventory" then
    required_reach = 6
  end
  if distance(worker.position, destination) > required_reach then
    if action_type == "mine_entity" then
      pcall(function()
        worker.mining_state = {mining = false}
      end)
    end
    local approach_key = tostring(task.revision_hash) .. ":" .. action_id ..
      ":" .. string.format("%.3f:%.3f", destination.x, destination.y)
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
        (
          action_type == "survey_sector" or
          action_type == "mine_entity" or
          action_type == "transfer_inventory" or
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
      action_payload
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
      task.owner_player or task.target_player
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
        task_id = task.id,
        package_id = package.id
      }
      bootstrap.active_plan_id = plan.id
    end
    bootstrap.updated_tick = game.tick
    mission_api.update_bootstrap_inventory(bootstrap, worker)
  end
  state.executed_actions[action_key] = {
    tick = game.tick,
    message = action_message,
    task_id = task.id,
    package_id = package.id,
    revision_hash = task.revision_hash,
    action_id = action_id,
    worker_id = record.id
  }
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

local function bridge_secret()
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

local function handle_bridge(command)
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

local function ensure_gui_toggle(player)
  if player.gui.top[GUI_TOGGLE] == nil then
    player.gui.top.add({
      type = "button",
      name = GUI_TOGGLE,
      caption = "FC",
      tooltip = "Open Factorio Companion"
    })
  end
end

local function add_conversation_tab(pane, player)
  local tab = pane.add({type = "tab", caption = "Conversation"})
  local content = pane.add({type = "flow", direction = "vertical"})
  local scroll = content.add({type = "scroll-pane"})
  scroll.style.minimal_width = 520
  scroll.style.maximal_height = 180
  local turns = ensure_storage().conversations[tostring(player.index)] or {}
  local first = math.max(1, #turns - 19)
  if #turns == 0 then
    scroll.add({type = "label", caption = "No conversation yet."})
  else
    for index = first, #turns do
      local turn = turns[index]
      local speaker = turn.role == "user" and player.name or "Companion"
      local label = scroll.add({
        type = "label",
        caption = speaker .. ": " .. tostring(turn.content)
      })
      label.style.single_line = false
      label.style.maximal_width = 500
    end
  end
  local input_flow = content.add({type = "flow", direction = "horizontal"})
  local input = input_flow.add({type = "textfield", name = GUI_INPUT, text = ""})
  input.style.minimal_width = 440
  input_flow.add({type = "button", name = GUI_SEND, caption = "Send"})
  pane.add_tab(tab, content)
end

local function add_plans_tab(pane, player)
  local tab = pane.add({type = "tab", caption = "Plans"})
  local content = pane.add({type = "scroll-pane"})
  content.style.minimal_width = 520
  content.style.maximal_height = 240
  local count = 0
  local state = ensure_storage()
  for _, plan_id in ipairs(sorted_keys(state.plans)) do
    local plan = state.plans[plan_id]
    if plan.target_player == player.index or player.admin then
      count = count + 1
      local row = content.add({type = "flow", direction = "horizontal"})
      local risk = plan.risk and plan.risk.level or "low"
      local label = row.add({
        type = "label",
        caption = tostring(plan.title or plan.id) .. "  [" .. tostring(plan.status) .. ", " ..
          tostring(risk) .. "]"
      })
      label.style.minimal_width = 310
      row.add({
        type = "button",
        name = "fc_preview__" .. plan.id,
        caption = "Preview",
        tooltip = "Render this plan for you only"
      })
      if plan.status == "pending_approval" then
        row.add({
          type = "button",
          name = "fc_approve__" .. plan.id,
          caption = "Approve",
          tooltip = "Approve this exact plan revision"
        })
        row.add({
          type = "button",
          name = "fc_deny__" .. plan.id,
          caption = "Reject"
        })
      end
      if plan.summary ~= nil and plan.summary ~= "" then
        local summary = content.add({type = "label", caption = tostring(plan.summary)})
        summary.style.single_line = false
        summary.style.maximal_width = 500
      end
      if tonumber(plan.revision_schema or 1) >= 2 then
        local requirements = {}
        for _, item_name in ipairs(sorted_keys(plan.required_items or {})) do
          table.insert(
            requirements,
            item_name .. " x" .. tostring(plan.required_items[item_name])
          )
        end
        local allocations = {}
        for _, allocation in ipairs(plan.input_allocations or {}) do
          table.insert(
            allocations,
            tostring(allocation.endpoint_id) .. " " ..
              string.format("%.0f/%.0f", allocation.allocated_rate_per_minute or 0,
                allocation.usable_rate_per_minute or 0)
          )
        end
        local targets = {}
        for _, target in ipairs((plan.verification or {}).targets or {}) do
          table.insert(
            targets,
            tostring(target.item) .. " >= " ..
              string.format("%.0f/min", target.minimum_rate_per_minute or 0)
          )
        end
        local details = content.add({
          type = "label",
          caption = "Blocks " .. tostring(#(plan.production_blocks or {})) ..
            " | Materials " .. table.concat(requirements, ", ") ..
            " | Inputs " .. table.concat(allocations, ", ") ..
            " | Verify " .. table.concat(targets, ", ")
        })
        details.style.single_line = false
        details.style.maximal_width = 500
      end
    end
  end
  if count == 0 then
    content.add({type = "label", caption = "No plans yet."})
  end
  content.add({type = "line"})
  content.add({type = "label", caption = "Production inputs"})
  local endpoints = input_endpoint_summaries(player.force.name, player.surface.name, nil)
  if #endpoints == 0 then
    content.add({type = "label", caption = "No registered inputs on this surface."})
  else
    for _, endpoint in ipairs(endpoints) do
      content.add({
        type = "label",
        caption = tostring(endpoint.item) .. "  " .. tostring(endpoint.rate_per_minute) ..
          "/min  [" .. tostring(endpoint.id) .. "]"
      })
    end
  end
  local input_controls = content.add({type = "flow", direction = "horizontal"})
  input_controls.add({
    type = "choose-elem-button",
    name = GUI_ENDPOINT_ITEM,
    elem_type = "item",
    tooltip = "Input item"
  })
  local rate = input_controls.add({
    type = "textfield",
    name = GUI_ENDPOINT_RATE,
    text = "120",
    numeric = true,
    allow_decimal = true,
    tooltip = "Declared items per minute"
  })
  rate.style.width = 80
  input_controls.add({
    type = "button",
    name = GUI_ENDPOINT_ADD,
    caption = "Register",
    tooltip = "Register the selected chest as this production input"
  })
  input_controls.add({
    type = "button",
    name = GUI_ENDPOINT_REMOVE,
    caption = "Remove",
    tooltip = "Remove production inputs registered on the selected chest"
  })
  content.add({type = "label", caption = "Fluid inputs"})
  local fluid_endpoints =
    mission_api.fluid_endpoint_summaries(
      player.force.name,
      player.surface.name,
      nil
    )
  if #fluid_endpoints == 0 then
    content.add({
      type = "label",
      caption = "No registered fluid inputs on this surface."
    })
  else
    for _, endpoint in ipairs(fluid_endpoints) do
      content.add({
        type = "label",
        caption = tostring(endpoint.fluid) .. "  " ..
          tostring(endpoint.rate_per_minute) .. "/min  [" ..
          tostring(endpoint.id) .. "]"
      })
    end
  end
  local fluid_controls =
    content.add({type = "flow", direction = "horizontal"})
  fluid_controls.add({
    type = "choose-elem-button",
    name = mission_api.GUI_FLUID_ENDPOINT_ITEM,
    elem_type = "fluid",
    tooltip = "Input fluid"
  })
  local fluid_rate = fluid_controls.add({
    type = "textfield",
    name = mission_api.GUI_FLUID_ENDPOINT_RATE,
    text = "1200",
    numeric = true,
    allow_decimal = true,
    tooltip = "Declared fluid units per minute"
  })
  fluid_rate.style.width = 80
  fluid_controls.add({
    type = "button",
    name = mission_api.GUI_FLUID_ENDPOINT_ADD,
    caption = "Register",
    tooltip = "Register the selected tank or pipe as this fluid input"
  })
  fluid_controls.add({
    type = "button",
    name = mission_api.GUI_FLUID_ENDPOINT_REMOVE,
    caption = "Remove",
    tooltip = "Remove fluid inputs registered on the selected entity"
  })
  pane.add_tab(tab, content)
end

mission_api.add_tab = function(pane, player)
  local tab = pane.add({type = "tab", caption = "Missions"})
  local content = pane.add({type = "scroll-pane"})
  content.style.minimal_width = 520
  content.style.maximal_height = 260
  local count = 0
  for _, mission_id in ipairs(sorted_keys(ensure_storage().missions)) do
    local mission = ensure_storage().missions[mission_id]
    if mission_api.owner(mission) == player.index or player.admin then
      count = count + 1
      local spec = mission.spec or {}
      local envelope = mission.envelope or {}
      local heading = content.add({
        type = "label",
        caption = tostring(spec.title or spec.objective or mission_id) ..
          "  [" .. tostring(mission.status or "drafted") .. "]"
      })
      heading.style.font = "default-bold"
      local objective = content.add({
        type = "label",
        caption = tostring(spec.objective or "")
      })
      objective.style.single_line = false
      objective.style.maximal_width = 500

      local architecture = tostring(spec.architecture or "auto")
      content.add({
        type = "label",
        caption = "Architecture: " .. architecture ..
          (trim(mission.requested_architecture) ~= "" and
            " (revision requested: " ..
              tostring(mission.requested_architecture) .. ")" or "")
      })
      for _, quote in ipairs(mission.architecture_quotes or {}) do
        local quote_label = content.add({
          type = "label",
          caption = " - " .. tostring(quote.architecture or "") ..
            ": " .. (quote.feasible and "feasible" or "blocked") ..
            ", transport " .. tostring(quote.transport_cost or 0) ..
            ", footprint " .. tostring(quote.footprint_tiles or 0) ..
            ", materials " .. tostring(quote.material_cost or 0) ..
            ", expansion " .. tostring(quote.expansion_headroom or 0)
        })
        quote_label.style.single_line = false
        quote_label.style.maximal_width = 500
      end
      if mission.catalog_ledger ~= nil then
        local ledger = mission.catalog_ledger
        content.add({
          type = "label",
          caption = "Catalog: " ..
            tostring(#(ledger.completed_items or {})) .. "/" ..
            tostring(#(ledger.targets or {})) .. " items; " ..
            tostring(#(ledger.researched_technologies or {})) ..
            " technologies; " ..
            tostring(ledger.launch_count or 0) .. " launches"
        })
      end

      local materials = {}
      for item, budget in pairs(envelope.material_budget or {}) do
        table.insert(
          materials,
          tostring(item) .. " " ..
            tostring((mission.consumed_materials or {})[item] or 0) .. "/" ..
            tostring(budget)
        )
      end
      table.sort(materials)
      local budget = content.add({
        type = "label",
        caption = "Budget: " .. (#materials > 0 and table.concat(materials, ", ") or "no materials") ..
          " | power " .. tostring(mission.consumed_power_kw or 0) .. "/" ..
          tostring(envelope.power_budget_kw or 0) .. " kW | area " ..
          tostring(mission.consumed_area_tiles or 0) .. "/" ..
          tostring(envelope.area_budget_tiles or 0)
      })
      budget.style.single_line = false
      budget.style.maximal_width = 500

      for _, stage in ipairs(mission.stages or {}) do
        local current = tostring(stage.id or "") == tostring(mission.current_stage_id or "")
        local details = " - " .. (current and "> " or "") ..
          tostring(stage.objective or stage.id) .. " [" ..
          tostring(stage.status or "pending") .. "]"
        if trim(stage.research_plan_id) ~= "" then
          details = details .. " research " .. tostring(stage.research_plan_id)
        end
        if #(stage.plan_ids or {}) > 0 then
          details = details .. " plans " .. table.concat(stage.plan_ids, ",")
        end
        if #(stage.blockers or {}) > 0 then
          details = details .. " blocked: " .. table.concat(stage.blockers, "; ")
        end
        local stage_label = content.add({type = "label", caption = details})
        stage_label.style.single_line = false
        stage_label.style.maximal_width = 500
      end
      if trim(mission.blocker) ~= "" then
        local blocker = content.add({
          type = "label",
          caption = "Blocker: " .. tostring(mission.blocker)
        })
        blocker.style.single_line = false
        blocker.style.maximal_width = 500
      end
      local controls = content.add({type = "flow", direction = "horizontal"})
      if mission.status == "drafted" or mission.status == "awaiting_approval" then
        local architecture_items = {
          "Auto",
          "Hybrid rail",
          "Rail city block",
          "Main bus"
        }
        local selected_by_name = {
          auto = 1,
          ["hybrid-rail"] = 2,
          ["rail-city-block"] = 3,
          ["main-bus"] = 4
        }
        local architecture_select = controls.add({
          type = "drop-down",
          name = mission_api.GUI_ARCHITECTURE_PREFIX .. mission_id,
          items = architecture_items,
          selected_index = selected_by_name[
            trim(mission.requested_architecture) ~= "" and
              mission.requested_architecture or architecture
          ] or 1,
          tooltip = "Choose the architecture for a revised mission envelope"
        })
        architecture_select.style.width = 150
        controls.add({
          type = "button",
          name = mission_api.GUI_ARCHITECTURE_APPLY_PREFIX .. mission_id,
          caption = "Select",
          tooltip = "Request a new immutable mission revision using this architecture"
        })
        controls.add({
          type = "button",
          name = "fc_mission_approve__" .. mission_id,
          caption = "Approve",
          tooltip = "Approve this exact mission envelope"
        })
      end
      if mission.status ~= "complete" and mission.status ~= "cancelled" then
        controls.add({
          type = "button",
          name = "fc_mission_cancel__" .. mission_id,
          caption = "Cancel",
          tooltip = "Stop mission work and release active reservations"
        })
      end
      content.add({type = "line"})
    end
  end
  if count == 0 then
    content.add({type = "label", caption = "No missions yet."})
  end
  pane.add_tab(tab, content)
end

local function add_workers_tab(pane, player)
  local tab = pane.add({type = "tab", caption = "Workers"})
  local content = pane.add({type = "scroll-pane"})
  content.style.minimal_width = 520
  content.style.maximal_height = 220
  local count = 0
  for _, worker in pairs(ensure_storage().workers) do
    if (worker.owner_player or 0) == player.index or player.admin then
      count = count + 1
      content.add({
        type = "label",
        caption = tostring(worker.id or "worker") .. "  " .. tostring(worker.surface) .. "  [" ..
          tostring(worker.status or "idle") .. "]  " .. tostring(worker.current_task or "")
          .. "  " .. tostring(worker.current_package or "")
      })
    end
  end
  if count == 0 then
    content.add({type = "label", caption = "Workers spawn when an approved task needs them."})
  end
  pane.add_tab(tab, content)
end

local function add_alerts_tab(pane, player)
  local tab = pane.add({type = "tab", caption = "Alerts"})
  local content = pane.add({type = "scroll-pane"})
  content.style.minimal_width = 520
  content.style.maximal_height = 220
  local count = 0
  for _, alert in pairs(ensure_storage().alerts) do
    if not alert.resolved and
      (alert.player_index == player.index or alert.player_index == 0 or player.admin) then
      count = count + 1
      local label = content.add({
        type = "label",
        caption = "[" .. string.upper(tostring(alert.severity or "info")) .. "] " .. tostring(alert.message)
      })
      label.style.single_line = false
      label.style.maximal_width = 500
    end
  end
  if count == 0 then
    content.add({type = "label", caption = "No active alerts."})
  end
  pane.add_tab(tab, content)
end

refresh_companion_gui = function(player)
  local existing = player.gui.screen[GUI_FRAME]
  if existing ~= nil then
    existing.destroy()
  end
  local frame = player.gui.screen.add({
    type = "frame",
    name = GUI_FRAME,
    direction = "vertical"
  })
  frame.auto_center = true
  local titlebar = frame.add({type = "flow", direction = "horizontal"})
  titlebar.drag_target = frame
  local title = titlebar.add({type = "label", caption = "Factorio Companion"})
  title.style.minimal_width = 430
  titlebar.add({
    type = "sprite-button",
    name = GUI_REFRESH,
    sprite = "utility/refresh",
    tooltip = "Refresh"
  })
  titlebar.add({
    type = "sprite-button",
    name = GUI_CLOSE,
    sprite = "utility/close",
    tooltip = "Close"
  })
  frame.add({type = "label", caption = status_text()})
  local pane = frame.add({type = "tabbed-pane"})
  add_conversation_tab(pane, player)
  add_plans_tab(pane, player)
  mission_api.add_tab(pane, player)
  add_workers_tab(pane, player)
  add_alerts_tab(pane, player)
  ensure_storage().gui_open[tostring(player.index)] = true
end

toggle_companion_gui = function(player)
  ensure_gui_toggle(player)
  local frame = player.gui.screen[GUI_FRAME]
  if frame ~= nil then
    frame.destroy()
    ensure_storage().gui_open[tostring(player.index)] = nil
  else
    refresh_companion_gui(player)
  end
end

local function send_gui_order(player)
  local frame = player.gui.screen[GUI_FRAME]
  if frame == nil then
    return
  end
  local input = frame[GUI_INPUT]
  if input == nil then
    input = frame.children[3] and frame.children[3][GUI_INPUT] or nil
  end
  if input == nil then
    local function find_input(element)
      if element.name == GUI_INPUT then
        return element
      end
      for _, child in pairs(element.children or {}) do
        local found = find_input(child)
        if found ~= nil then
          return found
        end
      end
      return nil
    end
    input = find_input(frame)
  end
  if input ~= nil then
    local text = trim(input.text)
    if text ~= "" then
      queue_order(player, text)
      refresh_companion_gui(player)
    end
  end
end

local function find_gui_element(element, name)
  if element.name == name then
    return element
  end
  for _, child in pairs(element.children or {}) do
    local found = find_gui_element(child, name)
    if found ~= nil then
      return found
    end
  end
  return nil
end

local function handle_gui_click(event)
  local element = event.element
  if element == nil or not element.valid then
    return
  end
  local player = find_player(event.player_index)
  if player == nil then
    return
  end
  if element.name == GUI_TOGGLE then
    toggle_companion_gui(player)
  elseif element.name == GUI_CLOSE then
    toggle_companion_gui(player)
  elseif element.name == GUI_REFRESH then
    refresh_companion_gui(player)
  elseif element.name == GUI_SEND then
    send_gui_order(player)
  elseif element.name == GUI_ENDPOINT_ADD then
    local frame = player.gui.screen[GUI_FRAME]
    local item = frame and find_gui_element(frame, GUI_ENDPOINT_ITEM) or nil
    local rate = frame and find_gui_element(frame, GUI_ENDPOINT_RATE) or nil
    local item_name = item and item.elem_value or nil
    if item_name == nil or trim(item_name) == "" then
      print_to_player(player, "Choose an input item first.")
    else
      register_input_endpoint(player, tostring(item_name) .. " " .. tostring(rate and rate.text or ""))
      refresh_companion_gui(player)
    end
  elseif element.name == GUI_ENDPOINT_REMOVE then
    remove_input_endpoint(player, "")
    refresh_companion_gui(player)
  elseif element.name == mission_api.GUI_FLUID_ENDPOINT_ADD then
    local frame = player.gui.screen[GUI_FRAME]
    local fluid =
      frame and find_gui_element(
        frame,
        mission_api.GUI_FLUID_ENDPOINT_ITEM
      ) or nil
    local rate =
      frame and find_gui_element(
        frame,
        mission_api.GUI_FLUID_ENDPOINT_RATE
      ) or nil
    local fluid_name = fluid and fluid.elem_value or nil
    if fluid_name == nil or trim(fluid_name) == "" then
      print_to_player(player, "Choose an input fluid first.")
    else
      mission_api.register_fluid_endpoint(
        player,
        tostring(fluid_name) .. " " ..
          tostring(rate and rate.text or "")
      )
      refresh_companion_gui(player)
    end
  elseif element.name == mission_api.GUI_FLUID_ENDPOINT_REMOVE then
    mission_api.remove_fluid_endpoint(player, "")
    refresh_companion_gui(player)
  elseif starts_with(element.name, "fc_preview__") then
    local plan_id = element.name:sub(#"fc_preview__" + 1)
    local plan = ensure_storage().plans[plan_id]
    if plan ~= nil then
      render_plan_preview(plan)
    end
  elseif starts_with(
    element.name,
    mission_api.GUI_ARCHITECTURE_APPLY_PREFIX
  ) then
    local mission_id = element.name:sub(
      #mission_api.GUI_ARCHITECTURE_APPLY_PREFIX + 1
    )
    local frame = player.gui.screen[GUI_FRAME]
    local selector = frame and find_gui_element(
      frame,
      mission_api.GUI_ARCHITECTURE_PREFIX .. mission_id
    ) or nil
    local architectures = {
      "auto",
      "hybrid-rail",
      "rail-city-block",
      "main-bus"
    }
    local architecture = architectures[
      selector and selector.selected_index or 1
    ]
    local mission = mission_api.owned_mission(player, mission_id, true)
    local ok, result = mission_api.request_architecture(
      mission,
      architecture,
      player.index
    )
    if ok then
      print_to_player(
        player,
        "Requested " .. result .. " architecture revision."
      )
    else
      print_to_player(player, tostring(result))
    end
    refresh_companion_gui(player)
  elseif starts_with(element.name, "fc_mission_approve__") then
    mission_api.approve(
      player,
      element.name:sub(#"fc_mission_approve__" + 1)
    )
    refresh_companion_gui(player)
  elseif starts_with(element.name, "fc_mission_cancel__") then
    mission_api.cancel(
      player,
      element.name:sub(#"fc_mission_cancel__" + 1)
    )
    refresh_companion_gui(player)
  elseif starts_with(element.name, "fc_approve__") then
    approve_plan(player, element.name:sub(#"fc_approve__" + 1))
    refresh_companion_gui(player)
  elseif starts_with(element.name, "fc_deny__") then
    deny_plan(player, element.name:sub(#"fc_deny__" + 1))
    refresh_companion_gui(player)
  end
end

local function handle_gui_confirmed(event)
  if event.element ~= nil and event.element.valid and event.element.name == GUI_INPUT then
    local player = find_player(event.player_index)
    if player ~= nil then
      send_gui_order(player)
    end
  end
end

local function register_command(name, help, handler)
  pcall(commands.remove_command, name)
  commands.add_command(name, help, handler)
end

local function register_commands()
  register_command(COMMAND_NAME, "Factorio Companion. Usage: /fc, /fc <message>, /fc missions, /fc mission approve|cancel|status <id>, /fc mission architecture <auto|hybrid-rail|rail-city-block|main-bus> [id], /fc mission catalog [id], /fc bootstrap start [--clear-wrecks] [mission-id]|status|cancel, /fc plans, /fc tasks, /fc approve <id>, /fc preview <plan-id>, /fc cancel <task-id>, /fc persona <style>, /fc input add|remove|list, /fc fluid add|remove|list, /fc supply add|remove|list, /fc worker status", handle_fc)
  register_command(BRIDGE_COMMAND_NAME, "Private Factorio Companion RCON bridge.", handle_bridge)
end

local function tick_worker_movement()
  local state = ensure_storage()
  for _, record in pairs(state.workers) do
    if record.destination ~= nil then
      local entity = resolve_entity(record, "character")
      local destination = table_to_position(record.destination)
      if entity ~= nil and entity.valid and destination ~= nil then
        record.position = position_to_table(entity.position)
        local running_speed =
          tonumber(entity.prototype.running_speed) or 0.15
        local speed_multiplier = math.max(
          0,
          1 + (tonumber(entity.force.character_running_speed_modifier) or 0)
        )
        local movement_reach =
          running_speed * speed_multiplier + 0.25
        if distance(entity.position, destination) <=
          math.max(
            0.2,
            running_speed * speed_multiplier * 1.1
          ) then
          mission_api.finish_worker_movement(record, entity)
        else
          if record.path_status == "pending" then
            entity.walking_state = {
              walking = true,
              direction = direction_toward(entity.position, destination)
            }
            local pending_timeout_ticks = math.max(
              300,
              math.floor(300 * math.max(1, tonumber(game.speed) or 1))
            )
            if game.tick - (record.path_requested_tick or game.tick) >=
              pending_timeout_ticks then
              local retry_destination = destination
              local changed_approach = false
              if record.path_uses_approach_alternates then
                retry_destination, changed_approach =
                  worker_retry_destination(record, destination)
              end
              if changed_approach then
                record.destination = position_to_table(retry_destination)
                request_worker_path(record, entity, retry_destination)
              elseif (record.repath_count or 0) < 1 then
                record.repath_count = (record.repath_count or 0) + 1
                request_worker_path(record, entity, destination)
              else
                entity.walking_state = {
                  walking = false,
                  direction = defines.direction.north
                }
                record.path_status = "failed"
                record.status = "blocked"
                record.blocker = "path request timed out twice"
              end
            end
          elseif record.path_status == "ready" or record.path_status == "complete" then
            local path = record.path or {}
            local target = destination
            local waypoint_reach = math.max(
              0.8,
              movement_reach
            )
            while path[record.path_index or 1] ~= nil and
              distance(entity.position, path[record.path_index or 1]) <=
                waypoint_reach do
              record.path_index = (record.path_index or 1) + 1
            end
            if path[record.path_index or 1] ~= nil then
              target = path[record.path_index or 1]
            end
            entity.walking_state = {
              walking = true,
              direction = direction_toward(entity.position, target)
            }
            record.status = "moving"
            local waypoint_key =
              tostring(target.x) .. ":" .. tostring(target.y)
            local waypoint_distance = distance(entity.position, target)
            if record.last_waypoint ~= waypoint_key then
              record.last_waypoint = waypoint_key
              record.last_waypoint_distance = waypoint_distance
              record.last_progress_tick = game.tick
            elseif waypoint_distance + 0.05 <
              (tonumber(record.last_waypoint_distance) or math.huge) then
              record.last_waypoint_distance = waypoint_distance
              record.last_progress_tick = game.tick
            elseif game.tick - (record.last_progress_tick or game.tick) >= 300 then
              local retry_destination = destination
              local changed_approach = false
              if record.path_uses_approach_alternates then
                retry_destination, changed_approach =
                  worker_retry_destination(record, destination)
              end
              if changed_approach then
                record.destination = position_to_table(retry_destination)
                request_worker_path(record, entity, retry_destination)
              elseif (record.repath_count or 0) < 1 then
                record.repath_count = (record.repath_count or 0) + 1
                request_worker_path(record, entity, destination)
              else
                entity.walking_state = {walking = false, direction = defines.direction.north}
                record.status = "blocked"
                record.path_status = "failed"
                record.blocker = "worker remained stuck after a second path request"
              end
            end
          else
            entity.walking_state = {walking = false, direction = defines.direction.north}
          end
        end
      else
        record.destination = nil
        record.status = "blocked"
        record.blocker = "worker or destination disappeared during movement"
      end
    end
  end
end

local function handle_path_request_finished(event)
  local state = ensure_storage()
  local worker_id = state.path_requests[event.id]
  if worker_id == nil then
    return
  end
  state.path_requests[event.id] = nil
  local record = state.workers[worker_id]
  if record == nil or record.path_request_id ~= event.id then
    return
  end
  record.path_request_id = nil
  if event.path == nil then
    record.path_status = "failed"
    record.path_error = event.try_again_later and "pathfinder asked to retry later" or "no physical path found"
    local entity = resolve_entity(record, "character")
    if entity ~= nil and entity.valid then
      entity.walking_state = {
        walking = false,
        direction = defines.direction.north
      }
    end
    return
  end
  local path = {}
  for _, waypoint in ipairs(event.path) do
    local position = table_to_position(waypoint.position or waypoint)
    if position ~= nil then
      table.insert(path, position_to_table(position))
    end
  end
  record.path = path
  record.path_index = 1
  record.path_status = "ready"
  record.last_progress_tick = game.tick
  local entity = resolve_entity(record, "character")
  if entity ~= nil and entity.valid then
    record.last_position = position_to_table(entity.position)
  end
end

mission_api.test_helper_enabled = function()
  return script.active_mods["factorio-companion-test-helper"] ~= nil
end

mission_api.fixture_mutation_enabled = function()
  return mission_api.test_helper_enabled() and
    script.active_mods[
      "factorio-companion-fresh-test-marker"
    ] == nil
end

mission_api.test_approve_plan = function(plan_id)
  if not mission_api.test_helper_enabled() then
    return {ok = false, error = "synthetic approval is disabled without the test-helper mod"}
  end
  local state = ensure_storage()
  local plan = state.plans[tostring(plan_id or "")]
  if plan == nil then
    return {ok = false, error = "plan not found"}
  end
  if plan.status ~= "pending_approval" then
    return {ok = false, error = "plan is not pending approval"}
  end
  local task = state.tasks[plan.task_id]
  if task == nil or task.revision_hash ~= plan.revision_hash then
    return {ok = false, error = "matching task revision is missing"}
  end
  plan.status = "approved"
  plan.approved_by = "factorio-companion-test-helper"
  plan.approved_by_index = 0
  plan.approved_tick = game.tick
  plan.approved_revision_hash = plan.revision_hash
  task.status = "active"
  task.approved_by = plan.approved_by
  task.approved_by_index = 0
  task.approved_tick = game.tick
  task.progress_note = "Synthetic fixture approval granted."
  add_event("plan_approved", {
    plan_id = plan.id,
    task_id = task.id,
    revision_hash = plan.revision_hash,
    protocol_version = 2,
    player_index = plan.target_player,
    synthetic = true
  })
  return {ok = true, plan = plan_summary(plan), task = task_summary(task)}
end

mission_api.test_approve_mission = function(mission_id)
  if not mission_api.test_helper_enabled() then
    return {
      ok = false,
      error = "synthetic mission approval is disabled without the test-helper mod"
    }
  end
  local state = ensure_storage()
  local mission = state.missions[tostring(mission_id or "")]
  if mission == nil then
    return {ok = false, error = "mission not found"}
  end
  if mission.status ~= "drafted" and mission.status ~= "awaiting_approval" then
    return {ok = false, error = "mission is not pending approval"}
  end
  local envelope_hash = mission_api.envelope_hash(mission)
  if envelope_hash == "" then
    return {ok = false, error = "mission envelope hash is missing"}
  end
  local grant = {
    mission_id = mission.id,
    envelope_hash = envelope_hash,
    owner_player = mission_api.owner(mission),
    approved_by = "factorio-companion-test-helper",
    approved_by_index = 0,
    tick = game.tick,
    status = "active",
    synthetic = true
  }
  state.mission_grants[mission.id] = grant
  mission.grant = grant
  mission.status = "active"
  mission.approved_tick = game.tick
  mission.approved_by = grant.approved_by
  if trim(mission.current_stage_id) == "" and (mission.stages or {})[1] ~= nil then
    mission.current_stage_id = tostring(mission.stages[1].id or "")
  end
  add_event("mission_approved", {
    mission_id = mission.id,
    envelope_hash = envelope_hash,
    player_index = mission_api.owner(mission),
    synthetic = true
  })
  return {ok = true, mission = mission_api.summary(mission), grant = grant}
end

mission_api.test_register_fixture = function(spec)
  if not mission_api.test_helper_enabled() then
    return {ok = false, error = "fixture registration is disabled without the test-helper mod"}
  end
  spec = spec or {}
  local state = ensure_storage()
  local force = get_force(spec.force)
  local surface = get_surface(spec.surface)
  local supply_specs = spec.supplies or {}
  if #supply_specs == 0 then
    supply_specs = {{
      unit_number = spec.supply_unit_number,
      name = spec.supply_name,
      position = spec.supply_position
    }}
  end
  local force_key = supply_key(force.name)
  state.supply_chests[force_key] = state.supply_chests[force_key] or {}
  local registered_supplies = {}
  for _, supply_spec in ipairs(supply_specs) do
    local supply = resolve_entity({
      unit_number = supply_spec.unit_number,
      surface = spec.surface,
      force = spec.force,
      name = supply_spec.name,
      position = supply_spec.position
    }, "steel-chest")
    if supply == nil and table_to_position(supply_spec.position) ~= nil then
      supply = surface.find_entity(
        tostring(supply_spec.name or "steel-chest"),
        table_to_position(supply_spec.position)
      )
    end
    if supply == nil or not supply.valid then
      return {
        ok = false,
        error = "fixture supply depot #" .. tostring(supply_spec.unit_number) .. " was not found"
      }
    end
    if supply.force.name ~= force.name or supply.surface.name ~= surface.name then
      return {
        ok = false,
        error = "fixture supply depot is on " .. supply.force.name .. "/" .. supply.surface.name ..
          " instead of " .. force.name .. "/" .. surface.name
      }
    end
    state.supply_chests[force_key][tostring(supply.unit_number)] = {
      unit_number = supply.unit_number,
      surface = surface.name,
      position = position_to_table(supply.position),
      name = supply.name,
      force = force.name
    }
    table.insert(registered_supplies, supply.unit_number)
  end
  local registered = {}
  for _, input in ipairs(spec.inputs or {}) do
    local entity = resolve_entity({
      unit_number = input.unit_number,
      surface = spec.surface,
      force = spec.force,
      name = input.entity_name,
      position = input.position
    }, "steel-chest")
    if entity == nil and table_to_position(input.position) ~= nil then
      entity = surface.find_entity(
        tostring(input.entity_name or "steel-chest"),
        table_to_position(input.position)
      )
    end
    local item = tostring(input.item or "")
    local rate = tonumber(input.rate_per_minute)
    if entity == nil or not entity.valid or entity.force.name ~= force.name or
      entity.surface.name ~= surface.name or
      prototypes.item[item] == nil or rate == nil or rate <= 0 then
      return {ok = false, error = "fixture input contract is invalid for " .. item}
    end
    local endpoint_id = "fc-input-" .. tostring(entity.unit_number) .. "-" .. item
    state.input_endpoints[endpoint_id] = {
      id = endpoint_id,
      item = item,
      rate_per_minute = rate,
      unit_number = entity.unit_number,
      name = entity.name,
      position = position_to_table(entity.position),
      direction = entity.direction or defines.direction.east,
      force = force.name,
      surface = surface.name,
      owner_player = tonumber(spec.player_index) or 1,
      created_tick = game.tick,
      fixture = true
    }
    table.insert(registered, endpoint_id)
  end
  return {
    ok = true,
    supply_unit_number = registered_supplies[1],
    supply_unit_numbers = registered_supplies,
    input_ids = registered
  }
end

mission_api.test_fixture_report = function(task_id)
  if not mission_api.test_helper_enabled() then
    return {ok = false, error = "fixture reporting is disabled without the test-helper mod"}
  end
  local state = ensure_storage()
  local task = state.tasks[tostring(task_id or "")]
  if task == nil then
    return {ok = false, error = "task not found"}
  end
  local plan = state.plans[task.plan_id]
  if plan == nil then
    return {ok = false, error = "plan not found"}
  end
  local surface = get_surface(task.surface)
  local force = get_force(task.force)
  local committed = 0
  local built = 0
  local planned_builds = 0
  local duplicate_entities = 0
  local committed_by_worker = {}
  local rocket_silos = {}
  local production_machines = {}
  for _, action in ipairs(plan.actions or {}) do
    local key = tostring(task.revision_hash) .. ":" .. tostring(action.id)
    local executed = state.executed_actions[key]
    if executed ~= nil then
      committed = committed + 1
      local worker_id = tostring(executed.worker_id or "")
      if worker_id ~= "" then
        committed_by_worker[worker_id] = (committed_by_worker[worker_id] or 0) + 1
      end
    end
    local payload = plan_action_payload(action)
    local position = table_to_position(payload.position)
    if action.type == "build" and position ~= nil and payload.entity ~= nil then
      planned_builds = planned_builds + 1
      local entities = surface.find_entities_filtered({
        position = position,
        radius = 0.1,
        name = payload.entity,
        force = force
      })
      local moving_rail_carriage = false
      if #entities == 0 and
        (payload.entity == "locomotive" or payload.entity == "cargo-wagon") then
        moving_rail_carriage =
          mission_api.rail_carriage_action_valid(surface, force, payload)
      end
      if #entities > 0 or moving_rail_carriage then
        built = built + 1
      end
      if #entities > 1 then
        duplicate_entities = duplicate_entities + (#entities - 1)
      end
      if payload.entity == "rocket-silo" and entities[1] ~= nil then
        local silo = entities[1]
        local ok_recipe, recipe = pcall(function()
          return silo.get_recipe()
        end)
        local ok_rocket, rocket = pcall(function()
          return silo.rocket
        end)
        table.insert(rocket_silos, {
          unit_number = silo.unit_number,
          position = position_to_table(silo.position),
          recipe = ok_recipe and recipe and recipe.name or nil,
          rocket_parts = tonumber(silo.rocket_parts) or 0,
          rocket_ready = ok_rocket and rocket ~= nil and rocket.valid,
          rocket_unit_number = ok_rocket and rocket and
            rocket.valid and rocket.unit_number or nil,
          rocket_silo_status = silo.rocket_silo_status,
          energy = tonumber(silo.energy) or 0,
          status = silo.status
        })
      end
      if payload.recipe ~= nil and entities[1] ~= nil and
        #production_machines < 128 then
        local machine = entities[1]
        local ok_recipe, recipe = pcall(function()
          return machine.get_recipe()
        end)
        local inventories = {}
        for name, inventory_index in pairs({
          source = defines.inventory.furnace_source,
          result = defines.inventory.furnace_result,
          fuel = defines.inventory.fuel
        }) do
          local ok_inventory, inventory = pcall(function()
            return machine.get_inventory(inventory_index)
          end)
          inventories[name] = (
            ok_inventory and inventory and inventory.valid
          ) and inventory.get_contents() or {}
        end
        table.insert(production_machines, {
          name = machine.name,
          unit_number = machine.unit_number,
          position = position_to_table(machine.position),
          approved_recipe = payload.recipe,
          recipe = ok_recipe and recipe and recipe.name or nil,
          status = machine.status,
          active = machine.active,
          energy = tonumber(machine.energy) or 0,
          crafting_progress = tonumber(machine.crafting_progress) or 0,
          products_finished = tonumber(machine.products_finished) or 0,
          inventories = inventories
        })
      end
    end
  end
  local statistics = force.get_item_production_statistics(surface)
  local produced = {}
  for _, item in ipairs({
    "automation-science-pack",
    "logistic-science-pack",
    "iron-plate",
    "copper-plate",
    "iron-gear-wheel",
    "copper-cable",
    "electronic-circuit",
    "transport-belt",
    "inserter",
    "plastic-bar",
    "sulfur",
    "processing-unit",
    "battery",
    "electric-engine-unit",
    "flying-robot-frame",
    "low-density-structure",
    "rocket-fuel",
    "concrete",
    "rocket-silo"
  }) do
    produced[item] = statistics.get_input_count(item)
  end
  local rail_services = {}
  for service_id, service in pairs(state.rail_services or {}) do
    if tostring(service.task_id or "") == tostring(task.id or "") then
      rail_services[service_id] = {
        id = service_id,
        train_id = service.train_id,
        item = service.item,
        target_rate_per_minute = service.target_rate_per_minute,
        minimum_rate_per_minute = service.minimum_rate_per_minute,
        loading_station = service.loading_station,
        unloading_station = service.unloading_station,
        expected_locomotives = service.expected_locomotives,
        expected_cargo_wagons = service.expected_cargo_wagons,
        delivery_count = #(state.rail_deliveries[service_id] or {}),
        delivered_items = service.delivered_items or 0,
        deliveries = state.rail_deliveries[service_id] or {}
      }
    end
  end
  return {
    ok = true,
    tick = game.tick,
    task = task_summary(task),
    plan = plan_summary(plan),
    planned_actions = #(plan.actions or {}),
    planned_build_actions = planned_builds,
    committed_actions = committed,
    built_actions = built,
    duplicate_entities = duplicate_entities,
    automation_science_produced = statistics.get_input_count("automation-science-pack"),
    logistic_science_produced = statistics.get_input_count("logistic-science-pack"),
    rockets_launched = tonumber(force.rockets_launched) or 0,
    produced = produced,
    committed_by_worker = committed_by_worker,
    measured_rates = (task.verification_state or {}).measured_rates or {},
    rail_verification =
      (task.verification_state or {}).rail_services or {},
    rail_services = rail_services,
    rocket_silos = rocket_silos,
    production_machines = production_machines,
    workers = worker_summaries(),
    supplies = supply_summaries(),
    reservation = task.reservation_id and state.reservations[task.reservation_id] or nil
  }
end

mission_api.test_task_worker = function(task)
  for _, package in ipairs(task.work_packages or {}) do
    local worker_id = tostring(package.assigned_worker or "")
    local record = ensure_storage().workers[worker_id]
    local entity = record and resolve_entity(record, "character") or nil
    if entity ~= nil and entity.valid then
      return record, entity
    end
  end
  return nil, nil
end

mission_api.test_fixture_mutate = function(spec)
  if not mission_api.test_helper_enabled() then
    return {
      ok = false,
      error = "fixture mutation is disabled without the test-helper mod"
    }
  end
  if not mission_api.fixture_mutation_enabled() then
    return {
      ok = false,
      error = "fixture mutation is disabled in fresh-world mode"
    }
  end
  spec = spec or {}
  local state = ensure_storage()
  local action = tostring(spec.action or "")
  local task = state.tasks[tostring(spec.task_id or "")]

  if action == "prepare_campaign_area" then
    local surface = get_surface(tostring(spec.surface or "nauvis"))
    local force = get_force(tostring(spec.force or "player"))
    local peaceful = spec.peaceful == true
    if peaceful then
      local enemy = game.forces.enemy
      if enemy ~= nil then
        force.set_cease_fire(enemy, true)
        enemy.set_cease_fire(force, true)
        enemy.kill_all_units()
      end
      game.map_settings.enemy_expansion.enabled = false
    end
    local left = table_to_position(spec.left_top)
    local right = table_to_position(spec.right_bottom)
    if left == nil or right == nil then
      return {
        ok = false,
        error = "prepare_campaign_area requires left_top and right_bottom"
      }
    end
    local minimum_x = math.floor(math.min(left.x, right.x))
    local maximum_x = math.ceil(math.max(left.x, right.x))
    local minimum_y = math.floor(math.min(left.y, right.y))
    local maximum_y = math.ceil(math.max(left.y, right.y))
    local tile_count =
      (maximum_x - minimum_x + 1) *
      (maximum_y - minimum_y + 1)
    if tile_count <= 0 or tile_count > 300000 then
      return {
        ok = false,
        error = "campaign fixture area must contain 1 to 300000 tiles"
      }
    end
    surface.request_to_generate_chunks({
      x = (minimum_x + maximum_x) / 2,
      y = (minimum_y + maximum_y) / 2
    }, math.ceil(math.max(
      maximum_x - minimum_x,
      maximum_y - minimum_y
    ) / 64))
    surface.force_generate_chunk_requests()
    local preserved = {}
    for _, chests in pairs(state.supply_chests or {}) do
      for unit_number, _ in pairs(chests) do
        preserved[tonumber(unit_number)] = true
      end
    end
    local removed = 0
    for _, entity in ipairs(surface.find_entities_filtered({
      area = {
        {minimum_x, minimum_y},
        {maximum_x, maximum_y}
      }
    })) do
      if entity.valid and entity.type ~= "character" and
        not preserved[entity.unit_number] and
        entity.type ~= "electric-energy-interface" and
        entity.type ~= "electric-pole" then
        entity.destroy({raise_destroy = false})
        removed = removed + 1
      end
    end
    if spec.preserve_inputs ~= true then
      state.input_endpoints = {}
      state.input_rate_allocations = {}
    end
    local tiles = {}
    for x = minimum_x, maximum_x do
      for y = minimum_y, maximum_y do
        table.insert(tiles, {
          name = "refined-concrete",
          position = {x = x, y = y}
        })
      end
    end
    surface.set_tiles(tiles, true, false, false, false)
    game.speed = math.max(
      1,
      math.min(64, tonumber(spec.game_speed) or 64)
    )
    force.character_running_speed_modifier = math.max(
      force.character_running_speed_modifier,
      10
    )
    return {
      ok = true,
      removed = removed,
      tiles = tile_count,
      game_speed = game.speed,
      peaceful = peaceful,
      preserved_inputs = spec.preserve_inputs == true
    }
  end

  if action == "set_water" then
    local surface = get_surface(tostring(spec.surface or "nauvis"))
    local left = table_to_position(spec.left_top)
    local right = table_to_position(spec.right_bottom)
    if left == nil or right == nil then
      return {ok = false, error = "set_water requires left_top and right_bottom"}
    end
    local minimum_x = math.floor(math.min(left.x, right.x))
    local maximum_x = math.floor(math.max(left.x, right.x))
    local minimum_y = math.floor(math.min(left.y, right.y))
    local maximum_y = math.floor(math.max(left.y, right.y))
    local count = (maximum_x - minimum_x + 1) * (maximum_y - minimum_y + 1)
    if count <= 0 or count > 4096 then
      return {ok = false, error = "set_water fixture area must contain 1 to 4096 tiles"}
    end
    local tiles = {}
    for x = minimum_x, maximum_x do
      for y = minimum_y, maximum_y do
        table.insert(tiles, {name = "water", position = {x = x, y = y}})
      end
    end
    surface.set_tiles(tiles, true, false, false, false)
    return {ok = true, tiles = count}
  end

  if action == "create_fish" then
    local surface = get_surface(tostring(spec.surface or "nauvis"))
    local positions = spec.positions or {}
    local prototype = prototypes.entity["fish"]
    if prototype == nil or prototype.type ~= "fish" then
      return {ok = false, error = "fixture fish prototype is unavailable"}
    end
    if type(positions) ~= "table" or #positions == 0 or #positions > 64 then
      return {
        ok = false,
        error = "create_fish requires between 1 and 64 positions"
      }
    end
    local created = {}
    for _, position_data in ipairs(positions) do
      local position = table_to_position(position_data)
      if position == nil then
        return {ok = false, error = "create_fish contains an invalid position"}
      end
      local fish = surface.create_entity({
        name = "fish",
        position = position
      })
      if fish == nil or not fish.valid then
        local tile = surface.get_tile(position)
        local can_place = surface.can_place_entity({
          name = "fish",
          position = position
        })
        return {
          ok = false,
          error = "fixture could not create fish at " ..
            tostring(position.x) .. "," .. tostring(position.y) ..
            " on " .. tostring(tile and tile.name or "unknown") ..
            " (can_place=" .. tostring(can_place) .. ")"
        }
      end
      pcall(function()
        fish.active = false
      end)
      table.insert(created, {
        id = string.format(
          "%s:%.3f:%.3f",
          fish.name,
          fish.position.x,
          fish.position.y
        ),
        unit_number = fish.unit_number,
        position = position_to_table(fish.position)
      })
    end
    return {ok = true, fish = created}
  end

  if action == "research_technologies" then
    local force = get_force(tostring(spec.force or "player"))
    local names = spec.technologies or {}
    if type(names) ~= "table" or #names > 64 then
      return {ok = false, error = "research_technologies accepts at most 64 names"}
    end
    local changed = {}
    for _, name in ipairs(names) do
      local technology = force.technologies[tostring(name)]
      if technology == nil then
        return {ok = false, error = "unknown fixture technology " .. tostring(name)}
      end
      technology.researched = true
      table.insert(changed, technology.name)
    end
    return {ok = true, technologies = changed}
  end

  if action == "add_supply_items" then
    local surface = get_surface(tostring(spec.surface or "nauvis"))
    local force = get_force(tostring(spec.force or "player"))
    local position = table_to_position(spec.position)
    local entity_name = tostring(spec.entity or "steel-chest")
    local items = spec.items or {}
    if position == nil or type(items) ~= "table" then
      return {
        ok = false,
        error = "add_supply_items requires a chest position and items"
      }
    end
    local chest = surface.find_entity(entity_name, position)
    if chest == nil or not chest.valid or chest.force.name ~= force.name then
      return {ok = false, error = "fixture supply chest was not found"}
    end
    local inventory = chest.get_inventory(defines.inventory.chest)
    if inventory == nil or not inventory.valid then
      return {ok = false, error = "fixture supply entity is not a chest"}
    end
    local inserted = {}
    for name, count_value in pairs(items) do
      local count = math.max(0, math.floor(tonumber(count_value) or 0))
      if prototypes.item[tostring(name)] == nil or count <= 0 then
        return {ok = false, error = "invalid fixture supply item " .. tostring(name)}
      end
      if not inventory.can_insert({name = tostring(name), count = count}) then
        return {
          ok = false,
          error = "fixture supply chest cannot accept " .. tostring(count) ..
            " " .. tostring(name)
        }
      end
    end
    for name, count_value in pairs(items) do
      local count = math.floor(tonumber(count_value) or 0)
      local amount = inventory.insert({
        name = tostring(name),
        count = count
      })
      if amount ~= count then
        return {ok = false, error = "fixture supply insertion was partial"}
      end
      inserted[tostring(name)] = amount
    end
    local key = supply_key(force.name)
    state.supply_chests[key] = state.supply_chests[key] or {}
    state.supply_chests[key][tostring(chest.unit_number)] = {
      unit_number = chest.unit_number,
      surface = surface.name,
      position = position_to_table(chest.position),
      name = chest.name,
      force = force.name
    }
    return {ok = true, inserted = inserted}
  end

  if action == "complete_mission_research" then
    local mission = state.missions[tostring(spec.mission_id or "")]
    if mission == nil then
      return {ok = false, error = "mission not found"}
    end
    local stage = mission_api.stage_by_id(
      mission,
      tostring(spec.stage_id or mission.current_stage_id or "")
    )
    if stage == nil or tostring(stage.kind or "") ~= "research" then
      return {ok = false, error = "mission research stage not found"}
    end
    local research_plan =
      mission.research_plans[tostring(stage.research_plan_id or "")]
    if research_plan == nil then
      return {ok = false, error = "mission research has not been legally queued"}
    end
    local force = get_force(mission_api.force(mission))
    local changed = {}
    for _, name in ipairs(research_plan.technologies or {}) do
      local technology = force.technologies[tostring(name)]
      if technology == nil then
        return {
          ok = false,
          error = "queued mission technology disappeared: " .. tostring(name)
        }
      end
      if not technology.researched then
        technology.researched = true
        table.insert(changed, technology.name)
      end
    end
    return {
      ok = true,
      research_plan_id = research_plan.id,
      technologies = research_plan.technologies or {},
      changed = changed
    }
  end

  if action == "create_resources" then
    local surface = get_surface(tostring(spec.surface or "nauvis"))
    local resource_name = tostring(spec.name or "")
    local prototype = prototypes.entity[resource_name]
    local positions = spec.positions or {}
    if prototype == nil or prototype.type ~= "resource" then
      return {ok = false, error = "create_resources requires a resource prototype"}
    end
    if type(positions) ~= "table" or #positions == 0 or #positions > 64 then
      return {
        ok = false,
        error = "create_resources requires between 1 and 64 positions"
      }
    end
    local amount = math.max(1, math.floor(tonumber(spec.amount) or 100000))
    local created = {}
    for _, position_data in ipairs(positions) do
      local position = table_to_position(position_data)
      if position == nil then
        return {ok = false, error = "create_resources contains an invalid position"}
      end
      local resource = surface.create_entity({
        name = resource_name,
        position = position,
        amount = amount,
        raise_built = false
      })
      if resource == nil or not resource.valid then
        return {
          ok = false,
          error = "fixture could not create " .. resource_name .. " at " ..
            tostring(position.x) .. "," .. tostring(position.y)
        }
      end
      table.insert(created, position_to_table(resource.position))
    end
    return {ok = true, name = resource_name, positions = created}
  end

  if action == "create_powered_depot" then
    local surface = get_surface(tostring(spec.surface or "nauvis"))
    local force = get_force(tostring(spec.force or "player"))
    local position = table_to_position(spec.position)
    if position == nil then
      return {ok = false, error = "create_powered_depot requires a position"}
    end
    local inserted = {}
    local depots = {}
    local item_names = sorted_keys(spec.supplies or {})
    if #item_names > 128 then
      return {ok = false, error = "powered depot accepts at most 128 item kinds"}
    end
    local key = supply_key(force.name)
    state.supply_chests[key] = state.supply_chests[key] or {}
    local primary_chest = nil
    for item_index, item in ipairs(item_names) do
      local count = (spec.supplies or {})[item]
      local chest_position = {
        x = position.x + ((item_index - 1) % 8) * 2,
        y = position.y + math.floor((item_index - 1) / 8) * 2
      }
      local chest = surface.find_entity("steel-chest", chest_position)
      if chest == nil then
        chest = surface.create_entity({
          name = "steel-chest",
          position = chest_position,
          force = force,
          raise_built = false
        })
      end
      if chest == nil or not chest.valid then
        return {ok = false, error = "fixture could not create powered depot chest"}
      end
      if prototypes.item[tostring(item)] == nil then
        return {
          ok = false,
          error = "unknown powered depot item " .. tostring(item)
        }
      end
      local inventory = chest.get_inventory(defines.inventory.chest)
      local amount = inventory.insert({
        name = tostring(item),
        count = math.max(0, math.floor(tonumber(count) or 0))
      })
      inserted[tostring(item)] = amount
      state.supply_chests[key][tostring(chest.unit_number)] = {
        unit_number = chest.unit_number,
        surface = surface.name,
        position = position_to_table(chest.position),
        name = chest.name,
        force = force.name
      }
      primary_chest = primary_chest or chest
      table.insert(depots, {
        unit_number = chest.unit_number,
        position = position_to_table(chest.position),
        item = tostring(item),
        inserted = amount
      })
    end
    if primary_chest == nil then
      return {ok = false, error = "powered depot requires starter supplies"}
    end
    local source_position = {x = position.x - 6, y = position.y}
    local source = surface.find_entity(
      "electric-energy-interface",
      source_position
    )
    if source == nil then
      source = surface.create_entity({
        name = "electric-energy-interface",
        position = source_position,
        force = force,
        raise_built = false
      })
    end
    if source ~= nil and source.valid then
      source.power_production = 100000000
      source.electric_buffer_size = 100000000
    end
    local pole_position = {x = position.x - 3, y = position.y}
    local pole = surface.find_entity("medium-electric-pole", pole_position)
    if pole == nil then
      pole = surface.create_entity({
        name = "medium-electric-pole",
        position = pole_position,
        force = force,
        raise_built = false
      })
    end
    return {
      ok = true,
      depot = {
        unit_number = primary_chest.unit_number,
        position = position_to_table(primary_chest.position),
        inserted = inserted
      },
      depots = depots,
      power_source = source ~= nil and source.valid,
      power_pole = pole and pole.valid and {
        unit_number = pole.unit_number,
        position = position_to_table(pole.position)
      } or nil
    }
  end

  if action == "create_power_poles" then
    local surface = get_surface(tostring(spec.surface or "nauvis"))
    local force = get_force(tostring(spec.force or "player"))
    local entity_name = tostring(spec.entity or "medium-electric-pole")
    local prototype = prototypes.entity[entity_name]
    local positions = spec.positions or {}
    if prototype == nil or prototype.type ~= "electric-pole" then
      return {
        ok = false,
        error = "create_power_poles requires an electric-pole prototype"
      }
    end
    if type(positions) ~= "table" or #positions == 0 or #positions > 64 then
      return {
        ok = false,
        error = "create_power_poles requires between 1 and 64 positions"
      }
    end
    local created = {}
    for _, position_data in ipairs(positions) do
      local position = table_to_position(position_data)
      if position == nil then
        return {
          ok = false,
          error = "create_power_poles contains an invalid position"
        }
      end
      local pole = surface.find_entity(entity_name, position)
      if pole == nil then
        pole = surface.create_entity({
          name = entity_name,
          position = position,
          force = force,
          raise_built = false
        })
      end
      if pole == nil or not pole.valid or pole.force.name ~= force.name then
        return {
          ok = false,
          error = "fixture could not create " .. entity_name .. " at " ..
            tostring(position.x) .. "," .. tostring(position.y)
        }
      end
      table.insert(created, {
        unit_number = pole.unit_number,
        position = position_to_table(pole.position),
        electric_network_id = mission_api.safe_property(
          pole,
          "electric_network_id",
          nil
        )
      })
    end
    return {ok = true, poles = created}
  end

  if action == "create_input" then
    local surface = get_surface(tostring(spec.surface or "nauvis"))
    local force = get_force(tostring(spec.force or "player"))
    local position = table_to_position(spec.position)
    local item = tostring(spec.item or "")
    local rate = tonumber(spec.rate_per_minute)
    if position == nil or prototypes.item[item] == nil or rate == nil or rate <= 0 then
      return {ok = false, error = "create_input requires position, item, and rate"}
    end
    local chest_name = tostring(spec.entity or "steel-chest")
    local chest = surface.find_entity(chest_name, position)
    if chest == nil then
      chest = surface.create_entity({
        name = chest_name,
        position = position,
        force = force,
        raise_built = false
      })
    end
    if chest == nil or not chest.valid then
      return {ok = false, error = "fixture could not create input chest"}
    end
    local inventory = chest.get_inventory(defines.inventory.chest)
    if inventory == nil or not inventory.valid then
      return {ok = false, error = "fixture input entity has no chest inventory"}
    end
    inventory.insert({
      name = item,
      count = math.max(1, math.floor(tonumber(spec.count) or 1000))
    })
    local ok_endpoint, endpoint_or_error = mission_api.store_input_endpoint(
      chest,
      item,
      rate,
      tonumber(spec.owner_player) or 1,
      tostring(spec.endpoint_id or "")
    )
    if not ok_endpoint then
      return {ok = false, error = endpoint_or_error}
    end
    if spec.register_supply then
      local key = supply_key(force.name)
      state.supply_chests[key] = state.supply_chests[key] or {}
      state.supply_chests[key][tostring(chest.unit_number)] = {
        unit_number = chest.unit_number,
        surface = surface.name,
        position = position_to_table(chest.position),
        name = chest.name,
        force = force.name
      }
    end
    return {ok = true, endpoint = endpoint_or_error}
  end

  if action == "create_fluid_input" then
    local surface = get_surface(tostring(spec.surface or "nauvis"))
    local force = get_force(tostring(spec.force or "player"))
    local position = table_to_position(spec.position)
    local fluid = tostring(spec.fluid or "")
    local rate = tonumber(spec.rate_per_minute)
    local amount = math.max(1, tonumber(spec.amount) or 25000)
    if position == nil or prototypes.fluid[fluid] == nil or
      rate == nil or rate <= 0 then
      return {
        ok = false,
        error = "create_fluid_input requires position, fluid, and rate"
      }
    end
    local entity_name = tostring(spec.entity or "storage-tank")
    local entity = surface.find_entity(entity_name, position)
    if entity == nil then
      entity = surface.create_entity({
        name = entity_name,
        position = position,
        force = force,
        raise_built = false
      })
    end
    if entity == nil or not entity.valid then
      return {ok = false, error = "fixture could not create fluid input"}
    end
    local ok_fluidbox, fluidbox = pcall(function()
      return entity.fluidbox
    end)
    if not ok_fluidbox or fluidbox == nil or #fluidbox == 0 then
      return {
        ok = false,
        error = "fixture fluid input entity has no fluidbox"
      }
    end
    fluidbox[1] = {
      name = fluid,
      amount = amount,
      temperature = tonumber(spec.temperature) or 25
    }
    local ok_endpoint, endpoint_or_error =
      mission_api.store_fluid_endpoint(
        entity,
        fluid,
        rate,
        tonumber(spec.owner_player) or 1,
        tostring(spec.endpoint_id or "")
      )
    if not ok_endpoint then
      return {ok = false, error = endpoint_or_error}
    end
    return {ok = true, endpoint = endpoint_or_error}
  end

  if action == "create_ready_silo" then
    local surface = get_surface(tostring(spec.surface or "nauvis"))
    local force = get_force(tostring(spec.force or "player"))
    local position = table_to_position(spec.position)
    if position == nil or prototypes.entity["rocket-silo"] == nil then
      return {ok = false, error = "create_ready_silo requires a valid position"}
    end
    local silo = surface.find_entity("rocket-silo", position)
    if silo == nil then
      silo = surface.create_entity({
        name = "rocket-silo",
        position = position,
        force = force,
        raise_built = false
      })
    end
    if silo == nil or not silo.valid or silo.force.name ~= force.name then
      return {ok = false, error = "fixture could not create the rocket silo"}
    end
    local required = tonumber(mission_api.safe_property(
      prototypes.entity["rocket-silo"],
      "rocket_parts_required",
      100
    )) or 100
    local parts = math.max(required, math.floor(tonumber(spec.parts) or required))
    local ok_parts, parts_error = pcall(function()
      silo.rocket_parts = parts
      silo.send_to_orbit_automatically = false
    end)
    if not ok_parts then
      return {
        ok = false,
        error = "fixture could not ready the rocket silo: " .. tostring(parts_error)
      }
    end
    local source_position = {
      x = silo.position.x - 8,
      y = silo.position.y - 10
    }
    local source = surface.create_entity({
      name = "electric-energy-interface",
      position = source_position,
      force = force,
      raise_built = false
    })
    if source ~= nil and source.valid then
      source.power_production = 10000000
      source.electric_buffer_size = 10000000
    end
    local poles = {}
    for _, offset in ipairs({-8, 0}) do
      local pole = surface.create_entity({
        name = "medium-electric-pole",
        position = {
          x = silo.position.x + offset,
          y = silo.position.y - 6
        },
        force = force,
        raise_built = false
      })
      if pole ~= nil and pole.valid then
        table.insert(poles, pole.unit_number)
      end
    end
    pcall(function()
      silo.energy = 10000000
    end)
    return {
      ok = true,
      silo = {
        name = silo.name,
        unit_number = silo.unit_number,
        force = silo.force.name,
        surface = silo.surface.name,
        position = position_to_table(silo.position),
        rocket_parts = tonumber(silo.rocket_parts) or 0,
        energy = tonumber(silo.energy) or 0
      },
      power_source = source ~= nil and source.valid,
      power_poles = poles
    }
  end

  if action == "repair_stale_worker_path" then
    if task == nil then
      return {ok = false, error = "task not found"}
    end
    local blocker = tostring(task.blocker or "")
    if not blocker:find("could not path", 1, true) and
      not blocker:find("path request", 1, true) and
      not blocker:find("remained stuck", 1, true) then
      return {
        ok = false,
        error = "task is not blocked by a stale worker path"
      }
    end
    local step_index = tonumber(task.current_step or 0) + 1
    local step = task.steps and task.steps[step_index] or nil
    if step == nil or tostring(step.type or "") ~= "execute_packages" then
      return {
        ok = false,
        error = "stale path task is not on its package-execution step"
      }
    end
    local blocked_packages = {}
    local blocked_workers = {}
    for _, package in ipairs(task.work_packages or {}) do
      if package.status == "blocked" then
        table.insert(blocked_packages, package)
      end
      local worker_id = tostring(package.assigned_worker or "")
      local record = state.workers[worker_id]
      if record ~= nil and record.status == "blocked" then
        table.insert(blocked_workers, {
          id = worker_id,
          record = record
        })
      end
    end
    if #blocked_packages == 0 or #blocked_workers == 0 then
      return {
        ok = false,
        error = "stale path task has no blocked package worker"
      }
    end
    local repaired_packages = {}
    local repaired_workers = {}
    for _, package in ipairs(blocked_packages) do
      package.status = "working"
      package.blocker = nil
      table.insert(repaired_packages, tostring(package.id or ""))
    end
    for _, blocked in ipairs(blocked_workers) do
      local worker_id = blocked.id
      local record = blocked.record
      if record.path_request_id ~= nil then
        state.path_requests[record.path_request_id] = nil
      end
      local worker = resolve_entity(record, "character")
      if worker ~= nil and worker.valid then
        worker.walking_state = {
          walking = false,
          direction = defines.direction.north
        }
      end
      record.path_request_id = nil
      record.path_requested_tick = nil
      record.path_status = "complete"
      record.path_error = nil
      record.path = {}
      record.path_index = 1
      record.destination = nil
      record.repath_count = 0
      record.last_waypoint = nil
      record.last_waypoint_distance = nil
      record.approach_action_key = nil
      record.approach_destinations = nil
      record.approach_index = nil
      record.path_uses_approach_alternates = false
      record.status = "working"
      record.blocker = nil
      table.insert(repaired_workers, worker_id)
    end
    step.status = "working"
    step.blocker = ""
    task.status = "working"
    task.blocker = ""
    task.progress_note = "fixture reset stale asynchronous path request"
    local plan = state.plans[tostring(task.plan_id or "")]
    if plan ~= nil then
      plan.status = "working"
    end
    local mission = state.missions[tostring(task.mission_id or "")]
    local stage = mission and mission_api.stage_by_id(
      mission,
      tostring(task.mission_stage_id or "")
    ) or nil
    if stage ~= nil then
      stage.status = "executing"
      stage.blockers = {}
      mission.current_stage_id = stage.id
      mission.status = "active"
      mission.blocker = ""
    end
    return {
      ok = true,
      repaired_packages = repaired_packages,
      repaired_workers = repaired_workers,
      retry_tick = game.tick
    }
  end

  if action == "repair_sealed_worker_access" then
    if task == nil then
      return {ok = false, error = "task not found"}
    end
    local blocker = tostring(task.blocker or "")
    if not blocker:find("could not path", 1, true) and
      not blocker:find("no physical approach", 1, true) then
      return {
        ok = false,
        error = "task is not blocked by sealed worker access"
      }
    end
    local step_index = tonumber(task.current_step or 0) + 1
    local step = task.steps and task.steps[step_index] or nil
    if step == nil or tostring(step.type or "") ~= "execute_packages" then
      return {
        ok = false,
        error = "sealed-access task is not on its package-execution step"
      }
    end
    local blocked_package = nil
    local blocked_record = nil
    local blocked_worker = nil
    for _, package in ipairs(task.work_packages or {}) do
      local worker_id = tostring(package.assigned_worker or "")
      local record = state.workers[worker_id]
      local worker = record and resolve_entity(record, "character") or nil
      if package.status == "blocked" and
        record ~= nil and record.status == "blocked" and
        worker ~= nil and worker.valid then
        if blocked_package ~= nil then
          return {
            ok = false,
            error = "sealed-access repair requires exactly one blocked package worker"
          }
        end
        blocked_package = package
        blocked_record = record
        blocked_worker = worker
      end
    end
    if blocked_package == nil then
      return {
        ok = false,
        error = "sealed-access task has no blocked package worker"
      }
    end
    local plan = state.plans[tostring(task.plan_id or "")]
    if plan == nil then
      return {ok = false, error = "plan not found"}
    end
    local batches = blocked_package.supply_batches or {}
    if #batches == 0 then
      batches = {blocked_package.action_ids or {}}
    end
    local batch = batches[(tonumber(blocked_package.current_batch) or 0) + 1]
    local action_id = batch and batch[
      (tonumber(blocked_package.current_action) or 0) + 1
    ] or nil
    local planned = action_id and planned_action_map(plan)[tostring(action_id)] or nil
    local payload = planned and plan_action_payload(planned) or {}
    local destination = table_to_position(payload.position)
    if destination == nil then
      return {
        ok = false,
        error = "blocked package has no current positioned action"
      }
    end
    local surface = get_surface(task.surface)
    local force = get_force(task.force)
    local approaches = mission_api.worker_approach_positions(
      surface,
      force,
      destination,
      blocked_worker,
      worker_origin(task, surface),
      tostring(planned.type or "") == "build" and (
        tostring(payload.entity or "") == "transport-belt" or
        tostring(payload.entity or "") == "underground-belt" or
        tostring(payload.entity or "") == "splitter"
      )
    )
    local approach = approaches[1]
    if approach == nil then
      return {
        ok = false,
        error = "blocked action has no stable fixture relocation position"
      }
    end
    local from = position_to_table(blocked_worker.position)
    if not blocked_worker.teleport(approach, surface) then
      return {
        ok = false,
        error = "fixture could not relocate the blocked worker"
      }
    end
    if blocked_record.path_request_id ~= nil then
      state.path_requests[blocked_record.path_request_id] = nil
    end
    blocked_worker.walking_state = {
      walking = false,
      direction = defines.direction.north
    }
    blocked_record.path_request_id = nil
    blocked_record.path_requested_tick = nil
    blocked_record.path_status = "complete"
    blocked_record.path_error = nil
    blocked_record.path = {}
    blocked_record.path_index = 1
    blocked_record.destination = nil
    blocked_record.repath_count = 0
    blocked_record.last_waypoint = nil
    blocked_record.last_waypoint_distance = nil
    blocked_record.approach_action_key = nil
    blocked_record.approach_destinations = nil
    blocked_record.approach_index = nil
    blocked_record.path_uses_approach_alternates = false
    blocked_record.status = "working"
    blocked_record.blocker = nil
    blocked_package.status = "working"
    blocked_package.blocker = nil
    step.status = "working"
    step.blocker = ""
    task.status = "working"
    task.blocker = ""
    task.progress_note = "fixture relocated worker across obsolete sealed infrastructure"
    plan.status = "working"
    local mission = state.missions[tostring(task.mission_id or "")]
    local stage = mission and mission_api.stage_by_id(
      mission,
      tostring(task.mission_stage_id or "")
    ) or nil
    if stage ~= nil then
      stage.status = "executing"
      stage.blockers = {}
      mission.current_stage_id = stage.id
      mission.status = "active"
      mission.blocker = ""
    end
    return {
      ok = true,
      worker_id = tostring(blocked_package.assigned_worker or ""),
      action_id = tostring(action_id),
      from = from,
      destination = position_to_table(approach),
      tick = game.tick
    }
  end

  if action == "repair_stale_rail_service_binding" then
    if task == nil then
      return {ok = false, error = "task not found"}
    end
    if tostring(task.blocker or "") ~=
      "rail service ID is already bound to another train" then
      return {
        ok = false,
        error = "task is not blocked by a stale rail service binding"
      }
    end
    local surface = get_surface(task.surface)
    local force = get_force(task.force)
    local cleared = {}
    for service_id, service in pairs(state.rail_services or {}) do
      if tostring(service.task_id or "") == tostring(task.id or "") and
        tostring(service.revision_hash or "") ~=
          tostring(task.revision_hash or "") and
        mission_api.train_by_id(surface, force, service.train_id) == nil then
        state.rail_services[service_id] = nil
        state.rail_deliveries[service_id] = nil
        table.insert(cleared, tostring(service_id))
      end
    end
    table.sort(cleared)
    if #cleared == 0 then
      return {
        ok = false,
        error = "blocked task has no missing stale rail service train"
      }
    end
    local resumed_packages = {}
    for _, package in ipairs(task.work_packages or {}) do
      if tostring(package.blocker or "") ==
        "rail service ID is already bound to another train" then
        package.status = "working"
        package.blocker = nil
        table.insert(resumed_packages, tostring(package.id or ""))
        local worker_id = tostring(package.assigned_worker or "")
        local record = state.workers[worker_id]
        if record ~= nil then
          record.status = "working"
          record.blocker = nil
        end
      end
    end
    local step_index = tonumber(task.current_step or 0) + 1
    local step = task.steps and task.steps[step_index] or nil
    if step ~= nil and tostring(step.type or "") == "execute_packages" then
      step.status = "working"
      step.blocker = ""
    end
    task.status = "working"
    task.blocker = ""
    task.progress_note = "fixture cleared rolled-back rail service bindings"
    local plan = state.plans[tostring(task.plan_id or "")]
    if plan ~= nil then
      plan.status = "working"
    end
    local mission = state.missions[tostring(task.mission_id or "")]
    local stage = mission and mission_api.stage_by_id(
      mission,
      tostring(task.mission_stage_id or "")
    ) or nil
    if stage ~= nil then
      stage.status = "executing"
      stage.blockers = {}
      mission.current_stage_id = stage.id
      mission.status = "active"
      mission.blocker = ""
    end
    return {
      ok = true,
      cleared_services = cleared,
      resumed_packages = resumed_packages,
      tick = game.tick
    }
  end

  if action == "repair_sealed_input_endpoints" then
    local mission = state.missions[tostring(spec.mission_id or "")]
    if mission == nil then
      return {ok = false, error = "mission not found"}
    end
    if tostring(mission.status or "") ~= "paused_strategy" then
      return {
        ok = false,
        error = "sealed-input repair requires a strategy-paused mission"
      }
    end
    if tostring(mission.current_stage_id or "") ~=
      tostring(spec.mission_stage_id or "") then
      return {
        ok = false,
        error = "sealed-input repair does not match the current mission stage"
      }
    end
    local endpoint_ids = spec.endpoint_ids or {}
    if type(endpoint_ids) ~= "table" or
      #endpoint_ids < 1 or #endpoint_ids > 8 then
      return {
        ok = false,
        error = "sealed-input repair requires 1 to 8 endpoint IDs"
      }
    end
    local base = table_to_position(spec.position)
    if base == nil then
      return {
        ok = false,
        error = "sealed-input repair requires a destination position"
      }
    end
    local records = {}
    local seen_ids = {}
    for index, endpoint_id_value in ipairs(endpoint_ids) do
      local endpoint_id = tostring(endpoint_id_value or "")
      if endpoint_id == "" or seen_ids[endpoint_id] then
        return {
          ok = false,
          error = "sealed-input repair endpoint IDs must be nonempty and unique"
        }
      end
      seen_ids[endpoint_id] = true
      local endpoint = state.input_endpoints[endpoint_id]
      local entity = endpoint and resolve_entity(endpoint) or nil
      if endpoint == nil or entity == nil or not entity.valid then
        return {
          ok = false,
          error = "sealed input endpoint was not found: " .. endpoint_id
        }
      end
      if endpoint.egress_inserter_position ~= nil or
        endpoint.egress_belt_position ~= nil then
        return {
          ok = false,
          error = "sealed-input repair refuses an endpoint with an egress contract"
        }
      end
      local inventory = entity.get_inventory(defines.inventory.chest)
      if inventory == nil or not inventory.valid then
        return {
          ok = false,
          error = "sealed input endpoint is not a chest: " .. endpoint_id
        }
      end
      local position = {
        x = base.x,
        y = base.y + (index - 1) * 8
      }
      local egress_inserter_position = {
        x = position.x + 1,
        y = position.y
      }
      local egress_belt_position = {
        x = position.x + 2,
        y = position.y
      }
      local inside_zone = false
      for _, zone in ipairs((mission.envelope or {}).expansion_zones or {}) do
        local area = zone.area or zone
        if tostring(zone.surface or "") == tostring(endpoint.surface or "") and
          position.x >= tonumber(area.left_top_x) and
          position.y >= tonumber(area.left_top_y) and
          egress_belt_position.x <= tonumber(area.right_bottom_x) and
          egress_belt_position.y <= tonumber(area.right_bottom_y) then
          inside_zone = true
          break
        end
      end
      if not inside_zone then
        return {
          ok = false,
          error = "sealed-input repair destination is outside the mission envelope"
        }
      end
      local surface = get_surface(endpoint.surface)
      local force = get_force(endpoint.force)
      if not surface.can_place_entity({
        name = entity.name,
        position = position,
        direction = entity.direction,
        force = force
      }) or not surface.can_place_entity({
        name = "inserter",
        position = egress_inserter_position,
        direction = defines.direction.east,
        force = force
      }) or not surface.can_place_entity({
        name = "transport-belt",
        position = egress_belt_position,
        direction = defines.direction.east,
        force = force
      }) then
        return {
          ok = false,
          error = "sealed-input repair destination is blocked for " .. endpoint_id
        }
      end
      table.insert(records, {
        endpoint_id = endpoint_id,
        endpoint = endpoint,
        entity = entity,
        inventory = inventory,
        contents = inventory_to_table(inventory),
        position = position,
        egress_inserter_position = egress_inserter_position,
        egress_belt_position = egress_belt_position,
        surface = surface,
        force = force
      })
    end

    local created = {}
    for _, record in ipairs(records) do
      local replacement = record.surface.create_entity({
        name = record.entity.name,
        position = record.position,
        direction = record.entity.direction,
        force = record.force,
        raise_built = false
      })
      if replacement == nil or not replacement.valid then
        for _, value in ipairs(created) do
          if value.valid then
            value.destroy({raise_destroy = false})
          end
        end
        return {
          ok = false,
          error = "sealed-input repair could not create a replacement chest"
        }
      end
      table.insert(created, replacement)
    end

    for index, record in ipairs(records) do
      local replacement = created[index]
      local replacement_inventory =
        replacement.get_inventory(defines.inventory.chest)
      for item, count in pairs(record.contents) do
        local inserted = replacement_inventory.insert({
          name = item,
          count = count
        })
        if inserted ~= count then
          for _, value in ipairs(created) do
            if value.valid then
              value.destroy({raise_destroy = false})
            end
          end
          return {
            ok = false,
            error = "replacement chest could not preserve all endpoint items"
          }
        end
      end
    end

    local moved = {}
    for index, record in ipairs(records) do
      local replacement = created[index]
      for item, count in pairs(record.contents) do
        local removed = record.inventory.remove({
          name = item,
          count = count
        })
        if removed ~= count then
          return {
            ok = false,
            error = "sealed-input repair could not empty the original endpoint"
          }
        end
      end
      local from = position_to_table(record.entity.position)
      record.entity.destroy({raise_destroy = false})
      record.endpoint.entity_name = replacement.name
      record.endpoint.unit_number = replacement.unit_number
      record.endpoint.position = position_to_table(replacement.position)
      record.endpoint.direction = replacement.direction
      record.endpoint.egress_direction = defines.direction.east
      record.endpoint.egress_inserter_position =
        position_to_table(record.egress_inserter_position)
      record.endpoint.egress_belt_position =
        position_to_table(record.egress_belt_position)
      table.insert(moved, {
        endpoint_id = record.endpoint_id,
        item = record.endpoint.item,
        contents = record.contents,
        from = from,
        destination = position_to_table(replacement.position),
        egress_inserter_position =
          position_to_table(record.egress_inserter_position),
        egress_belt_position =
          position_to_table(record.egress_belt_position)
      })
    end
    return {
      ok = true,
      mission_id = mission.id,
      mission_stage_id = mission.current_stage_id,
      moved = moved,
      tick = game.tick
    }
  end

  if action == "repair_rail_wait_conditions" then
    if task == nil then
      return {ok = false, error = "task not found"}
    end
    local plan = state.plans[tostring(task.plan_id or "")]
    if plan == nil then
      return {ok = false, error = "plan not found"}
    end
    local surface = get_surface(task.surface)
    local force = get_force(task.force)
    local repaired = {}
    local cleared_outputs = {}
    local verification_spec = task.verification or plan.verification or {}
    local contracts = verification_spec.contracts or {}
    for _, contract in ipairs(contracts.endpoints or {}) do
      local endpoint_id = tostring(contract.endpoint_id or "")
      local endpoint = state.input_endpoints[endpoint_id]
      local entity = endpoint and resolve_entity(endpoint) or nil
      local inventory = entity and entity.valid and
        entity.get_inventory(defines.inventory.chest) or nil
      if inventory ~= nil and inventory.valid then
        local item = tostring(contract.item or "")
        local count = inventory.get_item_count(item)
        if count > 0 then
          local removed = inventory.remove({
            name = item,
            count = count
          })
          cleared_outputs[item] =
            (cleared_outputs[item] or 0) + removed
        end
      end
    end
    for service_id, service in pairs(state.rail_services or {}) do
      if tostring(service.task_id or "") == tostring(task.id or "") then
        local train = nil
        for _, locomotive in ipairs(surface.find_entities_filtered({
          type = "locomotive",
          force = force
        })) do
          if locomotive.valid and locomotive.train ~= nil and
            tonumber(locomotive.train.id) == tonumber(service.train_id) then
            train = locomotive.train
            break
          end
        end
        if train == nil then
          return {
            ok = false,
            error = "fixture rail service train is missing: " .. service_id
          }
        end
        local old_schedule = train.schedule
        local old_records = old_schedule and old_schedule.records or {}
        if #old_records ~= 2 or
          tostring(old_records[1].station or "") ~=
            tostring(service.loading_station or "") or
          tostring(old_records[2].station or "") ~=
            tostring(service.unloading_station or "") then
          return {
            ok = false,
            error = "fixture rail schedule identity changed: " .. service_id
          }
        end
        local current = math.max(
          1,
          math.min(2, math.floor(tonumber(old_schedule.current) or 1))
        )
        if train.station ~= nil and train.station.valid then
          if train.station.backer_name == service.loading_station then
            current = 1
          elseif train.station.backer_name == service.unloading_station then
            current = 2
          end
        end
        local loading_wait_condition = "item_count"
        local unloading_wait_condition =
          trim(service.unloading_wait_condition)
        if unloading_wait_condition == "" then
          unloading_wait_condition = "empty"
        end
        local loading_item_count = math.min(
          6400,
          math.max(
            1,
            math.ceil(
              (tonumber(service.target_rate_per_minute) or 0) * 2
            )
          )
        )
        train.manual_mode = true
        train.schedule = {
          current = current,
          records = {
            {
              station = service.loading_station,
              wait_conditions = {
                mission_api.make_rail_wait_condition(
                  loading_wait_condition,
                  service.inactivity_ticks,
                  service.item,
                  loading_item_count
                )
              }
            },
            {
              station = service.unloading_station,
              wait_conditions = {
                mission_api.make_rail_wait_condition(
                  unloading_wait_condition,
                  service.inactivity_ticks,
                  service.item,
                  loading_item_count
                )
              }
            }
          }
        }
        service.loading_wait_condition = loading_wait_condition
        service.loading_item_count = loading_item_count
        service.unloading_wait_condition = unloading_wait_condition
        service.last_arrival_tick = nil
        service.last_arrival_station = nil
        service.delivery_count = 0
        service.delivered_items = 0
        state.rail_deliveries[service_id] = {}
        state.fixture_rail_feeder_repairs[service_id] = true
        train.manual_mode = false
        table.insert(repaired, service_id)
      end
    end
    table.sort(repaired)
    if #repaired == 0 then
      return {ok = false, error = "task has no configured rail services"}
    end
    local verify_index = nil
    for index, step in ipairs(task.steps or {}) do
      if tostring(step.type or "") == "verify" then
        verify_index = index
        step.status = "pending"
        step.blocker = ""
        break
      end
    end
    if verify_index == nil then
      return {ok = false, error = "fixture rail task has no verification step"}
    end
    task.current_step = verify_index - 1
    task.status = "active"
    task.blocker = ""
    task.progress_note = "fixture repaired approved rail wait conditions"
    task.verification_state = task.verification_state or {}
    task.verification_state.rail_started_tick = game.tick
    task.verification_state.rail_services = {}
    plan.status = "working"
    local mission = state.missions[tostring(task.mission_id or "")]
    local stage = mission and mission_api.stage_by_id(
      mission,
      tostring(task.mission_stage_id or "")
    ) or nil
    if stage ~= nil then
      stage.status = "executing"
      stage.blockers = {}
      mission.current_stage_id = stage.id
      mission.status = "active"
      mission.blocker = ""
    end
    for _, worker in pairs(state.workers or {}) do
      if tostring(worker.current_task or "") == tostring(task.id or "") and
        worker.status == "blocked" then
        worker.status = "idle"
        worker.current_task = nil
        worker.blocker = nil
      end
    end
    return {
      ok = true,
      repaired_services = repaired,
      fixture_feeder_balance = true,
      cleared_output_items = cleared_outputs,
      verification_started_tick = game.tick
    }
  end

  if action == "repair_stale_power_networks" then
    if task == nil then
      return {ok = false, error = "task not found"}
    end
    local plan = state.plans[tostring(task.plan_id or "")]
    if plan == nil then
      return {ok = false, error = "plan not found"}
    end
    local surface = get_surface(task.surface)
    local force = get_force(task.force)
    local planned_network_ids = {}
    for _, planned in ipairs(plan.actions or {}) do
      local payload = plan_action_payload(planned)
      local position = table_to_position(payload.position)
      if planned.type == "build" and position ~= nil then
        local entity = surface.find_entity(
          tostring(payload.entity or ""),
          position
        )
        if entity ~= nil and entity.valid and
          entity.type == "electric-pole" then
          planned_network_ids[tonumber(entity.electric_network_id) or 0] = true
        end
      end
    end
    local function producer_network_ids()
      local result = {}
      for _, entity_type in ipairs({
        "electric-energy-interface",
        "generator",
        "solar-panel",
        "burner-generator",
        "fusion-generator"
      }) do
        for _, producer in ipairs(surface.find_entities_filtered({
          type = entity_type,
          force = force
        })) do
          if producer.valid then
            result[tonumber(producer.electric_network_id) or 0] = true
          end
        end
      end
      return result
    end
    local function pole_connector(pole)
      local ok, connector = pcall(function()
        return pole.get_wire_connector(
          defines.wire_connector_id.pole_copper,
          true
        )
      end)
      return ok and connector or nil
    end
    local function free_connector_slot(connector)
      if connector == nil then
        return false
      end
      if tonumber(connector.connection_count) < 5 then
        return true
      end
      local candidates = {}
      for _, connection in pairs(connector.connections or {}) do
        table.insert(candidates, connection)
      end
      table.sort(candidates, function(left, right)
        local left_owner = left.target and left.target.owner
        local right_owner = right.target and right.target.owner
        local left_count = left.target and
          tonumber(left.target.connection_count) or 0
        local right_count = right.target and
          tonumber(right.target.connection_count) or 0
        if left_count ~= right_count then
          return left_count > right_count
        end
        return tostring(left_owner and left_owner.unit_number or "") <
          tostring(right_owner and right_owner.unit_number or "")
      end)
      for _, connection in ipairs(candidates) do
        local removed = false
        pcall(function()
          removed = connector.disconnect_from(
            connection.target,
            connection.origin
          )
        end)
        if removed then
          return true
        end
      end
      return false
    end
    local bridges = {}
    for _ = 1, 32 do
      local powered_ids = producer_network_ids()
      local powered = {}
      local orphaned = {}
      for _, pole in ipairs(surface.find_entities_filtered({
        type = "electric-pole",
        force = force
      })) do
        local network_id = tonumber(pole.electric_network_id) or 0
        if powered_ids[network_id] then
          table.insert(powered, pole)
        elseif planned_network_ids[network_id] then
          table.insert(orphaned, pole)
        end
      end
      if #orphaned == 0 then
        break
      end
      local selected = nil
      for _, live in ipairs(powered) do
        local live_connector = pole_connector(live)
        for _, orphan in ipairs(orphaned) do
          local orphan_connector = pole_connector(orphan)
          local can_reach = false
          if live_connector ~= nil and orphan_connector ~= nil then
            pcall(function()
              can_reach = live_connector.can_wire_reach(orphan_connector)
            end)
          end
          if can_reach then
            local candidate = {
              live = live,
              orphan = orphan,
              live_connector = live_connector,
              orphan_connector = orphan_connector,
              distance = distance(live.position, orphan.position)
            }
            if selected == nil or
              candidate.distance < selected.distance or
              (
                candidate.distance == selected.distance and
                tostring(live.unit_number) < tostring(selected.live.unit_number)
              ) then
              selected = candidate
            end
          end
        end
      end
      if selected == nil then
        return {
          ok = false,
          error = "no legal copper-wire bridge reaches a stale power network",
          repaired_bridges = bridges
        }
      end
      if not free_connector_slot(selected.live_connector) or
        not free_connector_slot(selected.orphan_connector) then
        return {
          ok = false,
          error = "stale power bridge could not free a connector slot",
          repaired_bridges = bridges
        }
      end
      local connected = false
      pcall(function()
        connected = selected.live_connector.connect_to(
          selected.orphan_connector,
          true,
          defines.wire_origin.player
        )
      end)
      if not connected then
        return {
          ok = false,
          error = "stale power bridge connection failed",
          repaired_bridges = bridges
        }
      end
      table.insert(bridges, {
        powered = position_to_table(selected.live.position),
        orphaned = position_to_table(selected.orphan.position)
      })
    end
    local verify_index = nil
    for index, step in ipairs(task.steps or {}) do
      if tostring(step.type or "") == "verify" then
        verify_index = index
        step.status = "pending"
        step.blocker = ""
        break
      end
    end
    if verify_index == nil then
      return {ok = false, error = "fixture task has no verification step"}
    end
    task.current_step = verify_index - 1
    task.status = "active"
    task.blocker = ""
    task.progress_note = "fixture bridged stale saturated power networks"
    task.verification_state = {}
    plan.status = "working"
    local mission = state.missions[tostring(task.mission_id or "")]
    local stage = mission and mission_api.stage_by_id(
      mission,
      tostring(task.mission_stage_id or "")
    ) or nil
    if stage ~= nil then
      stage.status = "executing"
      stage.blockers = {}
      mission.current_stage_id = stage.id
      mission.status = "active"
      mission.blocker = ""
    end
    return {
      ok = true,
      repaired_bridges = bridges,
      verification_started_tick = game.tick
    }
  end

  if action == "repair_stale_output_buffers" then
    if task == nil then
      return {ok = false, error = "task not found"}
    end
    local plan = state.plans[tostring(task.plan_id or "")]
    if plan == nil then
      return {ok = false, error = "plan not found"}
    end
    local surface = get_surface(task.surface)
    local verification_spec = task.verification or plan.verification or {}
    local contracts = verification_spec.contracts or {}
    local cleared = {}
    local target_items = {}
    for _, target in ipairs(verification_spec.targets or {}) do
      target_items[tostring(target.item or "")] = true
    end
    for _, contract in ipairs(contracts.endpoints or {}) do
      local endpoint = state.input_endpoints[
        tostring(contract.endpoint_id or "")
      ]
      local entity = endpoint and resolve_entity(endpoint) or nil
      local inventory = entity and entity.valid and
        entity.get_inventory(defines.inventory.chest) or nil
      local item = tostring(contract.item or "")
      target_items[item] = true
      if inventory ~= nil and inventory.valid and item ~= "" then
        local count = inventory.get_item_count(item)
        if count > 0 then
          cleared[item] = (cleared[item] or 0) + inventory.remove({
            name = item,
            count = count
          })
        end
      end
    end
    local cleared_backlog = {}
    for _, planned in ipairs(plan.actions or {}) do
      local payload = plan_action_payload(planned)
      local position = table_to_position(payload.position)
      local entity = position and payload.entity and
        surface.find_entity(payload.entity, position) or nil
      if entity ~= nil and entity.valid then
        if entity.type == "furnace" or entity.type == "assembling-machine" then
          local ok_inventory, output = pcall(function()
            if entity.type == "furnace" then
              return entity.get_inventory(defines.inventory.furnace_result)
            end
            return entity.get_inventory(defines.inventory.crafter_output)
          end)
          if ok_inventory and output ~= nil and output.valid then
            for item in pairs(target_items) do
              local count = output.get_item_count(item)
              if count > 0 then
                cleared_backlog[item] =
                  (cleared_backlog[item] or 0) + output.remove({
                    name = item,
                    count = count
                  })
              end
            end
          end
        elseif entity.type == "transport-belt" or
          entity.type == "underground-belt" then
          for line_index = 1, 2 do
            local ok_line, line = pcall(function()
              return entity.get_transport_line(line_index)
            end)
            if ok_line and line ~= nil and line.valid then
              for item in pairs(target_items) do
                local count = line.get_item_count(item)
                if count > 0 then
                  cleared_backlog[item] =
                    (cleared_backlog[item] or 0) + line.remove_item({
                      name = item,
                      count = count
                    })
                end
              end
            end
          end
        end
      end
    end
    if next(cleared) == nil then
      if next(cleared_backlog) == nil then
        return {ok = false, error = "fixture output paths were already empty"}
      end
    end
    local verify_index = nil
    for index, step in ipairs(task.steps or {}) do
      if tostring(step.type or "") == "verify" then
        verify_index = index
        step.status = "pending"
        step.blocker = ""
        break
      end
    end
    if verify_index == nil then
      return {ok = false, error = "fixture task has no verification step"}
    end
    task.current_step = verify_index - 1
    task.status = "active"
    task.blocker = ""
    task.progress_note = "fixture cleared stale pre-verification output"
    task.verification_state = {}
    plan.status = "working"
    local mission = state.missions[tostring(task.mission_id or "")]
    local stage = mission and mission_api.stage_by_id(
      mission,
      tostring(task.mission_stage_id or "")
    ) or nil
    if stage ~= nil then
      stage.status = "executing"
      stage.blockers = {}
      mission.current_stage_id = stage.id
      mission.status = "active"
      mission.blocker = ""
    end
    return {
      ok = true,
      cleared_items = cleared,
      cleared_backlog_items = cleared_backlog,
      verification_started_tick = game.tick
    }
  end

  if action == "repair_stale_batch_supplies" then
    local supply_stages = {}
    local updated_stages = 0
    for mission_id, mission in pairs(state.missions or {}) do
      for _, stage in ipairs(mission.stages or {}) do
        local verification = stage.verification or {}
        if verification.register_supply then
          if not verification.batch_production then
            verification.batch_production = true
            updated_stages = updated_stages + 1
          end
          stage.verification = verification
          supply_stages[
            tostring(mission_id) .. "|" .. tostring(stage.id or "")
          ] = true
        end
      end
    end
    local paused_tasks = {}
    for task_id, candidate in pairs(state.tasks or {}) do
      local stage_key = tostring(candidate.mission_id or "") .. "|" ..
        tostring(candidate.mission_stage_id or "")
      if supply_stages[stage_key] and
        tostring(candidate.status or "") == "complete" then
        local was_paused = candidate.batch_production_paused_tick ~= nil
        local paused, pause_error = pause_completed_batch_production(
          state,
          candidate,
          true
        )
        if not paused then
          return {
            ok = false,
            error = "fixture batch-supply repair failed for " ..
              tostring(task_id) .. ": " .. tostring(pause_error),
            updated_stages = updated_stages,
            paused_tasks = paused_tasks
          }
        end
        if not was_paused and
          candidate.batch_production_paused_tick ~= nil then
          table.insert(paused_tasks, tostring(task_id))
        end
      end
    end
    table.sort(paused_tasks)
    return {
      ok = true,
      updated_stages = updated_stages,
      paused_tasks = paused_tasks
    }
  end

  if action == "rollback_started_fixture_stage" then
    if task == nil then
      return {ok = false, error = "task not found"}
    end
    local expected_stage_id = tostring(spec.stage_id or "")
    if expected_stage_id == "" or
      tostring(task.mission_stage_id or "") ~= expected_stage_id then
      return {
        ok = false,
        error = "fixture rollback stage does not match the task"
      }
    end
    local status = tostring(task.status or "")
    local completed_rollback =
      status == "complete" and spec.allow_completed == true
    if status ~= "active" and status ~= "working" and
      status ~= "blocked" and not completed_rollback then
      return {
        ok = false,
        error = "fixture task is not an active construction task"
      }
    end
    local plan = state.plans[tostring(task.plan_id or "")]
    if plan == nil then
      return {ok = false, error = "plan not found"}
    end
    local mission = state.missions[tostring(task.mission_id or "")]
    local stage = mission and mission_api.stage_by_id(
      mission,
      tostring(task.mission_stage_id or "")
    ) or nil
    if mission == nil or stage == nil then
      return {ok = false, error = "fixture mission stage was not found"}
    end
    if completed_rollback then
      if tostring(mission.status or "") ~= "paused_strategy" or
        tostring(stage.status or "") ~= "complete" then
        return {
          ok = false,
          error = "completed rollback requires a strategy-paused mission " ..
            "and a completed target stage"
        }
      end
      for _, candidate in pairs(state.tasks or {}) do
        if tostring(candidate.id or "") ~= tostring(task.id or "") and
          tostring(candidate.mission_id or "") == tostring(task.mission_id or "") and
          (tostring(candidate.status or "") == "active" or
            tostring(candidate.status or "") == "working") then
          return {
            ok = false,
            error = "completed rollback refuses a mission with active downstream work"
          }
        end
      end
    end

    local revision_prefix = tostring(task.revision_hash or "") .. ":"
    local actions = planned_action_map(plan)
    local executed = {}
    local committed_count = 0
    for key, record in pairs(state.executed_actions or {}) do
      if starts_with(tostring(key), revision_prefix) then
        local action_id = tostring(
          (type(record) == "table" and record.action_id) or
          string.sub(tostring(key), #revision_prefix + 1)
        )
        if actions[action_id] ~= nil then
          executed[action_id] = {
            key = tostring(key),
            record = type(record) == "table" and record or {}
          }
          committed_count = committed_count + 1
        end
      end
    end
    if committed_count == 0 then
      return {
        ok = false,
        error = "fixture task has no committed construction actions"
      }
    end

    local surface = get_surface(task.surface)
    local force = get_force(task.force)
    local material_names = {}
    for _, planned in ipairs(plan.actions or {}) do
      local planned_type = tostring(planned.type or "")
      local payload = plan_action_payload(planned)
      if planned_type == "build" then
        local item = tostring(payload.item or payload.entity or "")
        if item ~= "" then
          material_names[item] = true
        end
      elseif planned_type == "fuel_train" then
        material_names[tostring(payload.item or "coal")] = true
      end
    end

    local refund_counts = {}
    local rollback_entities = {}
    local rollback_entity_units = {}
    local rail_carriages_by_service = {}
    local rail_carriage_offsets = {}
    for service_id, service in pairs(state.rail_services or {}) do
      if tostring(service.task_id or "") == tostring(task.id or "") then
        local train = mission_api.train_by_id(
          surface,
          force,
          service.train_id
        )
        if train ~= nil then
          local carriages_by_name = {}
          for _, carriage in pairs(train.carriages or {}) do
            if carriage.valid then
              carriages_by_name[carriage.name] =
                carriages_by_name[carriage.name] or {}
              table.insert(carriages_by_name[carriage.name], carriage)
            end
          end
          for _, carriages in pairs(carriages_by_name) do
            table.sort(carriages, function(left, right)
              return (tonumber(left.unit_number) or 0) <
                (tonumber(right.unit_number) or 0)
            end)
          end
          rail_carriages_by_service[tostring(service_id)] =
            carriages_by_name
        end
      end
    end
    for action_id, execution in pairs(executed) do
      local planned = actions[action_id]
      if planned ~= nil and tostring(planned.type or "") == "build" then
        local payload = plan_action_payload(planned)
        local message = tostring(execution.record.message or "")
        if not string.find(message, "already exists", 1, true) then
          local item = tostring(payload.item or payload.entity or "")
          if item ~= "" then
            refund_counts[item] = (refund_counts[item] or 0) + 1
          end
          local position = table_to_position(payload.position)
          local entity_name = tostring(payload.entity or "")
          local service_id = tostring(payload.rail_service_id or "")
          local carriage_candidates =
            rail_carriages_by_service[service_id] and
            rail_carriages_by_service[service_id][entity_name] or nil
          local entity = nil
          if carriage_candidates ~= nil then
            local offset_key = service_id .. "|" .. entity_name
            local offset = (rail_carriage_offsets[offset_key] or 0) + 1
            entity = carriage_candidates[offset]
            rail_carriage_offsets[offset_key] = offset
          else
            entity = position ~= nil and
              surface.find_entity(entity_name, position) or nil
          end
          if entity == nil or not entity.valid or
            entity.force.name ~= force.name then
            return {
              ok = false,
              error = "fixture rollback cannot find committed " ..
                entity_name .. " for action " .. tostring(action_id)
            }
          end
          local unit_key = tostring(
            entity.unit_number or
            (entity.name .. "@" .. entity.position.x .. "," .. entity.position.y)
          )
          if not rollback_entity_units[unit_key] then
            rollback_entity_units[unit_key] = true
            table.insert(rollback_entities, entity)
          end
        end
      elseif planned ~= nil and
        tostring(planned.type or "") == "fuel_train" then
        local payload = plan_action_payload(planned)
        local message = tostring(execution.record.message or "")
        if not string.find(message, "already", 1, true) then
          local item = tostring(payload.item or "coal")
          local count = math.max(
            1,
            math.floor(tonumber(payload.count) or 100)
          )
          refund_counts[item] = (refund_counts[item] or 0) + count
        end
      end
    end

    local worker_ids = {}
    if task.assigned_worker ~= nil and task.assigned_worker ~= "" then
      worker_ids[tostring(task.assigned_worker)] = true
    end
    for _, package in ipairs(task.work_packages or {}) do
      if package.assigned_worker ~= nil and package.assigned_worker ~= "" then
        worker_ids[tostring(package.assigned_worker)] = true
      end
    end
    for worker_id, worker_record in pairs(state.workers or {}) do
      if tostring(worker_record.current_task or "") == tostring(task.id) then
        worker_ids[tostring(worker_id)] = true
      end
    end
    local worker_refunds = {}
    for worker_id, _ in pairs(worker_ids) do
      local worker_record = state.workers[worker_id]
      local worker = worker_record and
        resolve_entity(worker_record, "character") or nil
      if worker ~= nil and worker.valid then
        local inventory = worker.get_main_inventory()
        if inventory ~= nil and inventory.valid then
          local counts = {}
          for item, _ in pairs(material_names) do
            local count = inventory.get_item_count(item)
            if count > 0 then
              counts[item] = count
              refund_counts[item] = (refund_counts[item] or 0) + count
            end
          end
          if next(counts) ~= nil then
            table.insert(worker_refunds, {
              inventory = inventory,
              counts = counts
            })
          end
        end
      end
    end

    local supply_inventories = {}
    local supply_records =
      state.supply_chests[supply_key(force.name)] or {}
    for _, unit_number in ipairs(sorted_keys(supply_records)) do
      local inventory = chest_inventory(supply_records[unit_number])
      if inventory ~= nil and inventory.valid then
        table.insert(supply_inventories, inventory)
      end
    end
    if #supply_inventories == 0 then
      return {
        ok = false,
        error = "fixture rollback has no registered supply inventory"
      }
    end
    for item, count in pairs(refund_counts) do
      local capacity = 0
      for _, inventory in ipairs(supply_inventories) do
        local ok_capacity, available = pcall(function()
          return inventory.get_insertable_count({name = item})
        end)
        if not ok_capacity then
          ok_capacity, available = pcall(function()
            return inventory.get_insertable_count(item)
          end)
        end
        if ok_capacity then
          capacity = capacity + (tonumber(available) or 0)
        end
      end
      if capacity < count then
        return {
          ok = false,
          error = "fixture rollback needs supply capacity for " ..
            tostring(count) .. " " .. item ..
            " but only " .. tostring(capacity) .. " fits"
        }
      end
    end

    local inserted_refunds = {}
    for _, item in ipairs(sorted_keys(refund_counts)) do
      local remaining = refund_counts[item]
      for _, inventory in ipairs(supply_inventories) do
        if remaining <= 0 then
          break
        end
        local inserted = inventory.insert({
          name = item,
          count = remaining
        })
        if inserted > 0 then
          table.insert(inserted_refunds, {
            inventory = inventory,
            item = item,
            count = inserted
          })
          remaining = remaining - inserted
        end
      end
      if remaining > 0 then
        for _, refund in ipairs(inserted_refunds) do
          refund.inventory.remove({
            name = refund.item,
            count = refund.count
          })
        end
        return {
          ok = false,
          error = "fixture rollback refund insertion changed for " .. item
        }
      end
    end

    for _, worker_refund in ipairs(worker_refunds) do
      for item, count in pairs(worker_refund.counts) do
        local removed = worker_refund.inventory.remove({
          name = item,
          count = count
        })
        if removed ~= count then
          return {
            ok = false,
            error = "fixture rollback worker inventory changed for " .. item
          }
        end
      end
    end
    local function rollback_destroy_priority(entity)
      if entity.type == "locomotive" or entity.type == "cargo-wagon" or
        entity.type == "fluid-wagon" or
        entity.type == "artillery-wagon" then
        return 0
      end
      if entity.type == "straight-rail" or
        entity.type == "half-diagonal-rail" or
        entity.type == "curved-rail-a" or
        entity.type == "curved-rail-b" then
        return 2
      end
      return 1
    end
    table.sort(rollback_entities, function(left, right)
      local left_priority = rollback_destroy_priority(left)
      local right_priority = rollback_destroy_priority(right)
      if left_priority ~= right_priority then
        return left_priority < right_priority
      end
      local left_unit = tonumber(left.unit_number) or 0
      local right_unit = tonumber(right.unit_number) or 0
      return left_unit < right_unit
    end)
    for _, entity in ipairs(rollback_entities) do
      local destroyed = entity.destroy({raise_destroy = false})
      if not destroyed then
        return {
          ok = false,
          error = "fixture rollback could not destroy " ..
            tostring(entity.name) .. " at " ..
            tostring(entity.position.x) .. "," ..
            tostring(entity.position.y)
        }
      end
    end
    for service_id, service in pairs(state.rail_services or {}) do
      if tostring(service.task_id or "") == tostring(task.id or "") then
        state.rail_services[service_id] = nil
        state.rail_deliveries[service_id] = nil
      end
    end
    task.verification_state = task.verification_state or {}
    task.verification_state.rail_services = {}
    for action_id, execution in pairs(executed) do
      local planned = actions[action_id]
      local payload = plan_action_payload(planned)
      if tostring(planned.type or "") == "register_input" then
        local endpoint_id = tostring(payload.endpoint_id or "")
        state.input_endpoints[endpoint_id] = nil
        state.input_rate_allocations[endpoint_id] = nil
      elseif tostring(planned.type or "") == "register_fluid" then
        local endpoint_id = tostring(payload.endpoint_id or "")
        state.fluid_endpoints[endpoint_id] = nil
        state.fluid_rate_allocations[endpoint_id] = nil
      elseif tostring(planned.type or "") == "register_supply" then
        local position = table_to_position(payload.position)
        local entity = position ~= nil and
          surface.find_entity(tostring(payload.entity or ""), position) or nil
        if entity ~= nil and entity.unit_number ~= nil then
          local chests = state.supply_chests[supply_key(force.name)] or {}
          chests[tostring(entity.unit_number)] = nil
        end
      end
      state.executed_actions[execution.key] = nil
    end
    local plan_cache_key = "plan:" .. tostring(plan.id) .. ":" ..
      tostring(task.revision_hash)
    state.idempotency[plan_cache_key] = nil
    local retained_idempotency_order = {}
    for _, key in ipairs(state.idempotency_order or {}) do
      if tostring(key) ~= plan_cache_key then
        table.insert(retained_idempotency_order, key)
      end
    end
    state.idempotency_order = retained_idempotency_order

    task.status = "blocked"
    task.blocker = "fixture rollback completed; reset logical stage"
    local reset = mission_api.test_fixture_mutate({
      action = "reset_unstarted_blocked_stage",
      task_id = task.id
    })
    if not reset.ok then
      return reset
    end
    reset.rolled_back_actions = committed_count
    reset.removed_entities = #rollback_entities
    reset.refunded_items = refund_counts
    add_event("fixture_stage_rollback", {
      mission_id = mission.id,
      stage_id = stage.id,
      task_id = task.id,
      plan_id = plan.id,
      rolled_back_actions = committed_count,
      removed_entities = #rollback_entities,
      player_index = task.owner_player or task.target_player
    })
    return reset
  end

  if action == "remove_orphan_fixture_rails" then
    local mission = state.missions[tostring(spec.mission_id or "")]
    local stage = mission and mission_api.stage_by_id(
      mission,
      tostring(spec.stage_id or mission.current_stage_id or "")
    ) or nil
    local positions = spec.positions or {}
    if mission == nil or stage == nil then
      return {ok = false, error = "fixture orphan-rail stage was not found"}
    end
    if tostring(mission.status or "") ~= "paused_strategy" or
      tostring(stage.status or "") ~= "planning" or
      #(stage.plan_ids or {}) > 0 then
      return {
        ok = false,
        error = "fixture orphan-rail cleanup requires an empty paused stage"
      }
    end
    if type(positions) ~= "table" or #positions == 0 or #positions > 64 then
      return {
        ok = false,
        error = "fixture orphan-rail cleanup accepts 1 to 64 positions"
      }
    end
    local surface = get_surface(tostring(spec.surface or "nauvis"))
    local rails = {}
    for _, position_data in ipairs(positions) do
      local position = table_to_position(position_data)
      if position == nil then
        return {ok = false, error = "fixture orphan-rail position is invalid"}
      end
      local rail = surface.find_entity("straight-rail", position)
      if rail == nil or not rail.valid then
        return {
          ok = false,
          error = "fixture orphan rail was not found at " ..
            tostring(position.x) .. "," .. tostring(position.y)
        }
      end
      local rolling_stock = surface.find_entities_filtered({
        area = {
          {position.x - 4, position.y - 4},
          {position.x + 4, position.y + 4}
        },
        type = {
          "locomotive",
          "cargo-wagon",
          "fluid-wagon",
          "artillery-wagon"
        }
      })
      if #rolling_stock > 0 then
        return {
          ok = false,
          error = "fixture orphan-rail cleanup refuses occupied track"
        }
      end
      table.insert(rails, rail)
    end
    for _, rail in ipairs(rails) do
      if not rail.destroy({raise_destroy = false}) then
        return {
          ok = false,
          error = "fixture orphan rail could not be removed"
        }
      end
    end
    return {
      ok = true,
      mission_id = mission.id,
      stage_id = stage.id,
      removed = #rails
    }
  end

  if action == "rewind_unproductive_fixture_research" then
    if task == nil then
      return {ok = false, error = "task not found"}
    end
    local mission = state.missions[tostring(task.mission_id or "")]
    local target_stage = mission and mission_api.stage_by_id(
      mission,
      tostring(task.mission_stage_id or "")
    ) or nil
    local research_stage = mission and mission_api.stage_by_id(
      mission,
      tostring(spec.research_stage_id or mission.current_stage_id or "")
    ) or nil
    if mission == nil or target_stage == nil or research_stage == nil then
      return {ok = false, error = "fixture research rewind stage was not found"}
    end
    if tostring(target_stage.status or "") ~= "complete" or
      tostring(task.status or "") ~= "complete" then
      return {
        ok = false,
        error = "fixture research rewind requires a completed target stage"
      }
    end
    if tostring(research_stage.kind or "") ~= "research" or
      tostring(research_stage.id or "") ~=
        tostring(mission.current_stage_id or "") then
      return {
        ok = false,
        error = "fixture research rewind requires the current research stage"
      }
    end
    local research_plan = mission.research_plans[
      tostring(research_stage.research_plan_id or "")
    ]
    if research_plan == nil then
      return {ok = false, error = "fixture research plan was not found"}
    end
    local force = get_force(mission_api.force(mission))
    if (tonumber(force.research_progress) or 0) > 0.000001 then
      return {
        ok = false,
        error = "fixture research rewind refuses productive research"
      }
    end

    local owned_actions = {}
    local owned_keys = {}
    for key, record in pairs(state.research_actions or {}) do
      if tostring(record.mission_id or "") == tostring(mission.id or "") and
        tostring(record.stage_id or "") == tostring(research_stage.id or "") then
        owned_actions[tostring(record.technology or "")] = true
        owned_keys[tostring(key)] = true
      end
    end
    local queued = mission_api.current_research_queue(force)
    if force.current_research ~= nil and
      not owned_actions[tostring(force.current_research.name or "")] then
      return {
        ok = false,
        error = "fixture research rewind refuses player-owned current research"
      }
    end
    for _, name in ipairs(queued) do
      if not owned_actions[tostring(name)] then
        return {
          ok = false,
          error = "fixture research rewind refuses player-owned queue entry " ..
            tostring(name)
        }
      end
    end
    for _, name in ipairs(research_plan.technologies or {}) do
      local technology = force.technologies[tostring(name)]
      if technology == nil then
        return {
          ok = false,
          error = "fixture research technology disappeared: " .. tostring(name)
        }
      end
      if technology.researched then
        return {
          ok = false,
          error = "fixture research rewind refuses completed technology " ..
            tostring(name)
        }
      end
    end

    local cleared, clear_error = pcall(function()
      force.research_queue = {}
    end)
    if not cleared then
      return {
        ok = false,
        error = "fixture could not clear its owned research queue: " ..
          tostring(clear_error)
      }
    end
    if force.current_research ~= nil or
      #mission_api.current_research_queue(force) > 0 then
      return {
        ok = false,
        error = "fixture-owned research queue did not clear"
      }
    end
    for key, _ in pairs(owned_keys) do
      state.research_actions[key] = nil
    end
    local research_cache_prefix = "research:" ..
      tostring(mission.id or "") .. ":" ..
      tostring(research_stage.id or "") .. ":"
    local removed_cache_keys = {}
    for key, _ in pairs(state.idempotency or {}) do
      if starts_with(tostring(key), research_cache_prefix) then
        state.idempotency[key] = nil
        removed_cache_keys[tostring(key)] = true
      end
    end
    local retained_idempotency_order = {}
    for _, key in ipairs(state.idempotency_order or {}) do
      if not removed_cache_keys[tostring(key)] then
        table.insert(retained_idempotency_order, key)
      end
    end
    state.idempotency_order = retained_idempotency_order
    mission.research_plans[tostring(research_plan.id or "")] = nil
    research_stage.research_plan_id = ""
    research_stage.status = "pending"
    research_stage.blockers = {}
    research_stage.completed_tick = nil
    mission.current_stage_id = target_stage.id
    mission.status = "paused_strategy"
    mission.blocker =
      "Fixture rewound unproductive research for completed-stage rollback."
    add_event("fixture_research_rewound", {
      mission_id = mission.id,
      stage_id = research_stage.id,
      target_stage_id = target_stage.id,
      technologies = queued,
      player_index = task.owner_player or task.target_player
    })
    return {
      ok = true,
      mission_id = mission.id,
      stage_id = research_stage.id,
      target_stage_id = target_stage.id,
      technologies = queued,
      cleared_cache_entries = #sorted_keys(removed_cache_keys)
    }
  end

  if action == "clear_fixture_research_cache" then
    local mission = state.missions[tostring(spec.mission_id or "")]
    local stage = mission and mission_api.stage_by_id(
      mission,
      tostring(spec.stage_id or mission.current_stage_id or "")
    ) or nil
    if mission == nil or stage == nil or
      tostring(stage.kind or "") ~= "research" then
      return {ok = false, error = "fixture research cache stage was not found"}
    end
    if tostring(mission.status or "") ~= "paused_strategy" or
      tostring(stage.status or "") ~= "planning" or
      trim(stage.research_plan_id) ~= "" then
      return {
        ok = false,
        error = "fixture research cache cleanup requires an empty paused stage"
      }
    end
    local force = get_force(mission_api.force(mission))
    if force.current_research ~= nil or
      #mission_api.current_research_queue(force) > 0 then
      return {
        ok = false,
        error = "fixture research cache cleanup refuses a live research queue"
      }
    end
    local prefix = "research:" .. tostring(mission.id or "") .. ":" ..
      tostring(stage.id or "") .. ":"
    local removed = {}
    for key, _ in pairs(state.idempotency or {}) do
      if starts_with(tostring(key), prefix) then
        state.idempotency[key] = nil
        removed[tostring(key)] = true
      end
    end
    local retained = {}
    for _, key in ipairs(state.idempotency_order or {}) do
      if not removed[tostring(key)] then
        table.insert(retained, key)
      end
    end
    state.idempotency_order = retained
    return {
      ok = true,
      mission_id = mission.id,
      stage_id = stage.id,
      removed = #sorted_keys(removed)
    }
  end

  if action == "expand_fixture_material_budget" then
    local mission = state.missions[tostring(spec.mission_id or "")]
    local grant = mission and state.mission_grants[tostring(mission.id or "")]
    local stage = mission and mission_api.stage_by_id(
      mission,
      tostring(spec.stage_id or mission.current_stage_id or "")
    ) or nil
    if mission == nil or grant == nil or stage == nil then
      return {ok = false, error = "fixture budget mission stage was not found"}
    end
    if tostring(mission.status or "") ~= "paused_strategy" or
      tostring(stage.status or "") ~= "planning" then
      return {
        ok = false,
        error = "fixture budget expansion requires a paused planning stage"
      }
    end
    for _, candidate in pairs(state.tasks or {}) do
      if tostring(candidate.mission_id or "") == tostring(mission.id or "") and
        (tostring(candidate.status or "") == "active" or
          tostring(candidate.status or "") == "working") then
        return {
          ok = false,
          error = "fixture budget expansion refuses active mission work"
        }
      end
    end
    local replacement_hash = trim(spec.envelope_hash)
    if #replacement_hash ~= 64 then
      return {
        ok = false,
        error = "fixture budget expansion requires a canonical envelope hash"
      }
    end
    local requested = spec.material_budget or {}
    if type(requested) ~= "table" or next(requested) == nil then
      return {ok = false, error = "fixture budget expansion is empty"}
    end
    mission.envelope.material_budget =
      mission.envelope.material_budget or {}
    local changed = {}
    for item, count_value in pairs(requested) do
      local item_name = tostring(item)
      local count = math.floor(tonumber(count_value) or 0)
      local current = math.floor(
        tonumber(mission.envelope.material_budget[item_name]) or 0
      )
      if count < current then
        return {
          ok = false,
          error = "fixture budget expansion cannot reduce " .. item_name
        }
      end
      mission.envelope.material_budget[item_name] = count
      changed[item_name] = count
    end
    local previous_hash = mission_api.envelope_hash(mission)
    mission.envelope.envelope_hash = replacement_hash
    grant.envelope_hash = replacement_hash
    grant.status = "active"
    grant.tick = game.tick
    mission.revision = (tonumber(mission.revision) or 1) + 1
    add_event("fixture_material_budget_expanded", {
      mission_id = mission.id,
      stage_id = stage.id,
      previous_envelope_hash = previous_hash,
      envelope_hash = replacement_hash,
      material_budget = changed,
      player_index = mission_api.owner(mission)
    })
    return {
      ok = true,
      mission_id = mission.id,
      stage_id = stage.id,
      previous_envelope_hash = previous_hash,
      envelope_hash = replacement_hash,
      material_budget = changed
    }
  end

  if action == "clear_fixture_plan_cache" then
    local plan_id = tostring(spec.plan_id or "")
    local revision_hash = tostring(spec.revision_hash or "")
    if plan_id == "" or revision_hash == "" then
      return {
        ok = false,
        error = "fixture cache cleanup requires plan_id and revision_hash"
      }
    end
    if state.plans[plan_id] ~= nil then
      return {
        ok = false,
        error = "fixture cache cleanup refuses an authoritative stored plan"
      }
    end
    for _, candidate in pairs(state.tasks or {}) do
      if tostring(candidate.plan_id or "") == plan_id then
        return {
          ok = false,
          error = "fixture cache cleanup refuses a referenced plan"
        }
      end
    end
    local key = "plan:" .. plan_id .. ":" .. revision_hash
    local removed = state.idempotency[key] ~= nil
    state.idempotency[key] = nil
    local retained = {}
    for _, candidate in ipairs(state.idempotency_order or {}) do
      if tostring(candidate) ~= key then
        table.insert(retained, candidate)
      end
    end
    state.idempotency_order = retained
    return {
      ok = true,
      key = key,
      removed = removed
    }
  end

  if action == "reset_unstarted_blocked_stage" then
    if task == nil then
      return {ok = false, error = "task not found"}
    end
    if tostring(task.status or "") ~= "blocked" then
      return {ok = false, error = "fixture task is not blocked"}
    end
    local plan = state.plans[tostring(task.plan_id or "")]
    if plan == nil then
      return {ok = false, error = "plan not found"}
    end
    local revision_prefix = tostring(task.revision_hash or "") .. ":"
    for key, _ in pairs(state.executed_actions or {}) do
      if starts_with(tostring(key), revision_prefix) then
        return {
          ok = false,
          error = "fixture stage already committed a construction action"
        }
      end
    end
    local mission = state.missions[tostring(task.mission_id or "")]
    local stage = mission and mission_api.stage_by_id(
      mission,
      tostring(task.mission_stage_id or "")
    ) or nil
    if mission == nil or stage == nil then
      return {ok = false, error = "fixture mission stage was not found"}
    end

    release_input_allocations(task)
    if release_task_reservation ~= nil then
      release_task_reservation(task, "fixture_replan")
    end
    if release_task_workers ~= nil then
      release_task_workers(task)
    end

    local quote = plan.mission_quote or {}
    mission.consumed_materials = mission.consumed_materials or {}
    for item, count in pairs(quote.materials or {}) do
      mission.consumed_materials[item] = math.max(
        0,
        (tonumber(mission.consumed_materials[item]) or 0) -
          (tonumber(count) or 0)
      )
      if mission.consumed_materials[item] == 0 then
        mission.consumed_materials[item] = nil
      end
    end
    mission.consumed_power_kw = math.max(
      0,
      (tonumber(mission.consumed_power_kw) or 0) -
        (tonumber(quote.power_kw) or 0)
    )
    mission.consumed_area_tiles = math.max(
      0,
      (tonumber(mission.consumed_area_tiles) or 0) -
        (tonumber(quote.area_tiles) or 0)
    )

    local removed_modules = {}
    for _, instance in ipairs(quote.module_instances or {}) do
      local instance_id = tostring(instance.id or "")
      if instance_id ~= "" then
        removed_modules[instance_id] = true
        state.module_instances[instance_id] = nil
      end
    end
    local retained_modules = {}
    for _, instance in ipairs(mission.module_instances or {}) do
      if not removed_modules[tostring(instance.id or "")] then
        table.insert(retained_modules, instance)
      end
    end
    mission.module_instances = retained_modules

    local retained_plans = {}
    for _, plan_id in ipairs(mission.active_plan_ids or {}) do
      if tostring(plan_id) ~= tostring(plan.id) then
        table.insert(retained_plans, plan_id)
      end
    end
    mission.active_plan_ids = retained_plans
    retained_plans = {}
    for _, plan_id in ipairs(stage.plan_ids or {}) do
      if tostring(plan_id) ~= tostring(plan.id) then
        table.insert(retained_plans, plan_id)
      end
    end
    stage.plan_ids = retained_plans
    stage.status = "pending"
    stage.blockers = {}
    stage.strategy_id = ""
    stage.capability_fingerprint = ""
    mission.current_stage_id = ""
    mission.status = "active"
    mission.blocker = ""

    local task_prefix = tostring(task.id or "") .. ":"
    for key, _ in pairs(state.executed_actions or {}) do
      if starts_with(tostring(key), task_prefix) then
        state.executed_actions[key] = nil
      end
    end
    local reset_plan_cache_key = "plan:" .. tostring(plan.id) .. ":" ..
      tostring(task.revision_hash)
    state.idempotency[reset_plan_cache_key] = nil
    local retained_idempotency_order = {}
    for _, key in ipairs(state.idempotency_order or {}) do
      if tostring(key) ~= reset_plan_cache_key then
        table.insert(retained_idempotency_order, key)
      end
    end
    state.idempotency_order = retained_idempotency_order
    state.tasks[tostring(task.id)] = nil
    state.plans[tostring(plan.id)] = nil
    if clear_plan_preview ~= nil then
      clear_plan_preview(task.owner_player or task.target_player or 0)
    end
    add_event("fixture_stage_reset", {
      mission_id = mission.id,
      stage_id = stage.id,
      task_id = task.id,
      plan_id = plan.id,
      player_index = task.owner_player or task.target_player
    })
    return {
      ok = true,
      mission_id = mission.id,
      stage_id = stage.id,
      task_id = task.id,
      plan_id = plan.id
    }
  end

  if action == "retry_stale_verification_window" then
    if task == nil then
      return {ok = false, error = "task not found"}
    end
    if not string.find(
      tostring(task.blocker or ""),
      "^verification deadline:"
    ) then
      return {
        ok = false,
        error = "fixture task is not blocked at a verification deadline"
      }
    end
    local plan = state.plans[tostring(task.plan_id or "")]
    if plan == nil then
      return {ok = false, error = "plan not found"}
    end
    local verify_index = nil
    for index, step in ipairs(task.steps or {}) do
      if tostring(step.type or "") == "verify" then
        verify_index = index
        step.status = "pending"
        step.blocker = ""
        break
      end
    end
    if verify_index == nil then
      return {ok = false, error = "fixture task has no verification step"}
    end
    task.current_step = verify_index - 1
    task.status = "active"
    task.blocker = ""
    task.progress_note = "fixture restarted a stale verification window"
    task.verification_state = {}
    plan.status = "working"
    local mission = state.missions[tostring(task.mission_id or "")]
    local stage = mission and mission_api.stage_by_id(
      mission,
      tostring(task.mission_stage_id or "")
    ) or nil
    if stage ~= nil then
      stage.status = "executing"
      stage.blockers = {}
      mission.current_stage_id = stage.id
      mission.status = "active"
      mission.blocker = ""
    end
    return {
      ok = true,
      verification_started_tick = game.tick
    }
  end

  if action == "repair_stale_intermediate_flow" then
    if task == nil then
      return {ok = false, error = "task not found"}
    end
    local plan = state.plans[tostring(task.plan_id or "")]
    if plan == nil then
      return {ok = false, error = "plan not found"}
    end
    local item = tostring(spec.item or "copper-cable")
    local source_recipe = tostring(spec.source_recipe or "copper-cable")
    local target_recipe = tostring(
      spec.target_recipe or "electronic-circuit"
    )
    local source_count = 0
    local target_count = 0
    for _, planned in ipairs(plan.actions or {}) do
      local payload = plan_action_payload(planned)
      local recipe = tostring(payload.recipe or "")
      if recipe == source_recipe then
        source_count = source_count + 1
      elseif recipe == target_recipe then
        target_count = target_count + 1
      end
    end
    if source_count == 0 or target_count == 0 then
      return {
        ok = false,
        error = "fixture repair recipes are not present in the plan"
      }
    end
    state.fixture_intermediate_flow_repairs[task.id] = {
      task_id = task.id,
      item = item,
      source_recipe = source_recipe,
      target_recipe = target_recipe,
      moved = 0,
      started_tick = game.tick
    }
    local verify_index = nil
    for index, step in ipairs(task.steps or {}) do
      if tostring(step.type or "") == "verify" then
        verify_index = index
        step.status = "pending"
        step.blocker = ""
        break
      end
    end
    if verify_index == nil then
      state.fixture_intermediate_flow_repairs[task.id] = nil
      return {ok = false, error = "fixture task has no verification step"}
    end
    task.current_step = verify_index - 1
    task.status = "active"
    task.blocker = ""
    task.progress_note = "fixture draining stale intermediate output ports"
    task.verification_state = {}
    plan.status = "working"
    local mission = state.missions[tostring(task.mission_id or "")]
    local stage = mission and mission_api.stage_by_id(
      mission,
      tostring(task.mission_stage_id or "")
    ) or nil
    if stage ~= nil then
      stage.status = "executing"
      stage.blockers = {}
      mission.current_stage_id = stage.id
      mission.status = "active"
      mission.blocker = ""
    end
    return {
      ok = true,
      item = item,
      source_recipe = source_recipe,
      source_machines = source_count,
      target_recipe = target_recipe,
      target_machines = target_count,
      verification_started_tick = game.tick
    }
  end

  if action == "instant_build" or action == "instant_complete" then
    if task == nil then
      return {ok = false, error = "task not found"}
    end
    local plan = state.plans[task.plan_id]
    if plan == nil then
      return {ok = false, error = "plan not found"}
    end
    local surface = get_surface(task.surface)
    local force = get_force(task.force)
    local built = 0
    for _, planned in ipairs(plan.actions or {}) do
      local payload = plan_action_payload(planned)
      local position = table_to_position(payload.position)
      if planned.type == "build" and position ~= nil and payload.entity ~= nil then
        local entity = surface.find_entity(payload.entity, position)
        if entity == nil then
          entity = surface.create_entity({
            name = payload.entity,
            position = position,
            direction = tonumber(payload.direction) or defines.direction.north,
            type = payload.belt_to_ground_type,
            force = force,
            raise_built = false
          })
          if entity == nil then
            return {
              ok = false,
              error = "instant fixture build failed for " .. tostring(planned.id)
            }
          end
          built = built + 1
        end
        if payload.recipe ~= nil and trim(payload.recipe) ~= "" and (
          entity.type == "assembling-machine" or
          entity.type == "rocket-silo"
        ) then
          local ok_recipe, recipe_error = pcall(function()
            entity.set_recipe(payload.recipe)
          end)
          if not ok_recipe then
            return {
              ok = false,
              error = "instant fixture recipe failed for " .. tostring(planned.id) ..
                ": " .. tostring(recipe_error)
            }
          end
        end
      end
    end
    if action == "instant_complete" then
      for _, planned in ipairs(plan.actions or {}) do
        local payload = plan_action_payload(planned)
        local position = table_to_position(payload.position)
        if planned.type == "set_recipe" then
          local ok_recipe, recipe_error =
            worker_set_recipe(surface, payload)
          if not ok_recipe then
            return {
              ok = false,
              error = "instant fixture recipe action failed: " ..
                tostring(recipe_error)
            }
          end
        elseif planned.type == "register_input" then
          local entity = position and surface.find_entity(
            tostring(payload.entity or "steel-chest"),
            position
          ) or nil
          if entity == nil or not entity.valid then
            return {
              ok = false,
              error = "instant fixture input chest is missing"
            }
          end
          local egress_ok, egress_error =
            validate_input_egress(surface, force, payload)
          if not egress_ok then
            return {
              ok = false,
              error = "instant fixture input registration failed: " ..
                tostring(egress_error)
            }
          end
          local ok_endpoint, endpoint_or_error =
            mission_api.store_input_endpoint(
              entity,
              tostring(payload.item or ""),
              tonumber(payload.rate_per_minute),
              tonumber(payload.owner_player) or 1,
              tostring(payload.endpoint_id or "")
            )
          if not ok_endpoint then
            return {
              ok = false,
              error = "instant fixture input registration failed: " ..
                tostring(endpoint_or_error)
            }
          end
          store_input_egress(endpoint_or_error, payload)
        elseif planned.type == "register_supply" then
          local entity = position and surface.find_entity(
            tostring(payload.entity or "steel-chest"),
            position
          ) or nil
          if entity == nil or not entity.valid or
            entity.unit_number == nil then
            return {
              ok = false,
              error = "instant fixture supply registration failed"
            }
          end
          local key = supply_key(force.name)
          state.supply_chests[key] =
            state.supply_chests[key] or {}
          state.supply_chests[key][tostring(entity.unit_number)] = {
            unit_number = entity.unit_number,
            surface = surface.name,
            position = position_to_table(entity.position),
            name = entity.name,
            force = force.name
          }
        elseif planned.type == "launch_rocket" then
          local silo = position and
            surface.find_entity("rocket-silo", position) or nil
          task.verification_state =
            task.verification_state or {}
          task.verification_state.rocket_launch_baseline =
            tonumber(force.rockets_launched) or 0
          if silo == nil or not silo.valid or
            not silo.launch_rocket() then
            return {
              ok = false,
              error = "instant fixture rocket launch failed"
            }
          end
          task.verification_state.rocket_launch_ordered_tick =
            game.tick
        end
        local key = tostring(task.revision_hash) .. ":" ..
          tostring(planned.id)
        state.executed_actions[key] = state.executed_actions[key] or {
          tick = game.tick,
          message = "fixture campaign fast-forward",
          worker_id = (
            tonumber(string.match(tostring(planned.id), "(%d+)")) or 0
          ) % 2 == 0 and "fixture-worker-1" or "fixture-worker-2"
        }
      end
      for _, package in ipairs(task.work_packages or {}) do
        package.status = "complete"
        package.current_batch = #(package.supply_batches or {})
        package.current_action = 0
        package.completed_tick = game.tick
      end
      local execute_index = nil
      local verify_index = nil
      for index, step in ipairs(task.steps or {}) do
        if tostring(step.type or "") == "execute_packages" then
          execute_index = index
        elseif tostring(step.type or "") == "verify" then
          verify_index = index
        end
      end
      if verify_index == nil then
        return {
          ok = false,
          error = "fixture task has no verification step"
        }
      end
      local completed_index = execute_index or (verify_index - 1)
      for index = 1, completed_index do
        task.steps[index].status = "complete"
        task.steps[index].blocker = ""
      end
      task.current_step = completed_index
      task.status = "active"
      task.blocker = ""
      task.progress_note = "fixture campaign actions completed"
      plan.status = "working"
      return {
        ok = true,
        built = built,
        committed = #(plan.actions or {}),
        next_step = (task.steps[completed_index + 1] or {}).type
      }
    end
    return {ok = true, built = built}
  end

  if action == "instant_verify" then
    if task == nil then
      return {ok = false, error = "task not found"}
    end
    local plan = state.plans[task.plan_id]
    if plan == nil then
      return {ok = false, error = "plan not found"}
    end
    local next_index = tonumber(task.current_step or 0) + 1
    local step = (task.steps or {})[next_index]
    if step == nil or tostring(step.type or "") ~= "verify" then
      return {
        ok = false,
        error = "fixture task is not waiting at verification"
      }
    end
    local surface = get_surface(task.surface)
    local force = get_force(task.force)
    local structure_ok, structure_error, power_only =
      verify_structure(plan, surface, force)
    if not structure_ok then
      return {
        ok = false,
        pending = power_only == true,
        error = structure_error
      }
    end
    local verification_spec = task.verification or plan.verification or {}
    local contract_status, contract_message =
      mission_api.verify_observation_contract(
        state,
        task,
        verification_spec,
        surface,
        force
      )
    if contract_status == "blocked" then
      return {ok = false, error = contract_message}
    end
    if contract_status == "working" then
      return {
        ok = false,
        pending = true,
        error = contract_message
      }
    end
    local targets = verification_spec.targets or {}
    if #targets == 0 then
      return {
        ok = false,
        error = "fixture instant verification requires production targets"
      }
    end
    task.verification_state = task.verification_state or {}
    local verification = task.verification_state
    verification.fixture_fast_forward = true
    verification.started_tick = verification.started_tick or game.tick
    verification.warmup_complete_tick =
      verification.warmup_complete_tick or game.tick
    verification.measured_ticks =
      tonumber(verification_spec.window_ticks) or 7200
    verification.measured_rates = verification.measured_rates or {}
    verification.samples_by_item = verification.samples_by_item or {}
    local messages = {}
    for _, target in ipairs(targets) do
      local item = tostring(target.item or "")
      local rate = tonumber(target.target_rate_per_minute) or
        tonumber(target.minimum_rate_per_minute) or 0
      verification.measured_rates[item] = rate
      verification.samples_by_item[item] = {
        {tick = game.tick, count = 0},
        {
          tick = game.tick + verification.measured_ticks,
          count = rate * verification.measured_ticks / 3600
        }
      }
      table.insert(messages, string.format("%s %.2f/min", item, rate))
    end
    verification.measured_rate_per_minute =
      verification.measured_rates[
        tostring(verification_spec.target_item or targets[1].item)
      ] or 0
    local message = "fixture verified structure and contracts; scripted " ..
      table.concat(messages, ", ")
    local response = apply_task_result(
      state,
      task,
      step,
      nil,
      "complete",
      message
    )
    state.executed_actions[
      tostring(task.id) .. ":" .. tostring(step.id)
    ] = {
      tick = game.tick,
      message = message,
      worker_id = "factorio-companion-test-helper"
    }
    response.fixture_fast_forward = true
    return response
  end

  if action == "repair_inactive_flow_filters" then
    if task == nil then
      return {ok = false, error = "task not found"}
    end
    if tostring(task.status or "") ~= "blocked" then
      return {ok = false, error = "fixture flow-filter repair requires a blocked task"}
    end
    local plan = state.plans[tostring(task.plan_id or "")]
    if plan == nil then
      return {ok = false, error = "plan not found"}
    end
    local surface = get_surface(task.surface)
    local force = get_force(task.force)
    local actions_by_id = {}
    local configured_filters = 0
    for _, planned in ipairs(plan.actions or {}) do
      actions_by_id[tostring(planned.id or "")] = planned
      local payload = plan_action_payload(planned)
      if tostring(planned.type or "") == "build" and
        trim(payload.filter_item) ~= "" and payload.position ~= nil then
        local position = table_to_position(payload.position)
        local entity = position and
          surface.find_entity(tostring(payload.entity or ""), position) or nil
        if entity == nil or not entity.valid or entity.force.name ~= force.name then
          return {
            ok = false,
            error = "fixture flow-filter repair is missing " ..
              tostring(payload.entity or "inserter")
          }
        end
        local configured, configure_error =
          mission_api.apply_approved_inserter_filter(entity, payload)
        if not configured then
          return {ok = false, error = configure_error}
        end
        configured_filters = configured_filters + 1
      end
    end

    local expected_by_action = {}
    for action_id, planned in pairs(actions_by_id) do
      local payload = plan_action_payload(planned)
      if (payload.entity == "transport-belt" or
        payload.entity == "underground-belt") and
        trim(payload.material_item) ~= "" then
        expected_by_action[action_id] = tostring(payload.material_item)
      end
    end
    for _, flow in ipairs(plan.material_flows or {}) do
      local expected = trim(flow.item)
      for _, action_id in ipairs(flow.action_ids or {}) do
        local key = tostring(action_id or "")
        if expected_by_action[key] ~= nil and
          expected_by_action[key] ~= expected then
          return {
            ok = false,
            error = "fixture flow-filter repair found a mixed approved belt action"
          }
        end
        expected_by_action[key] = expected
      end
    end

    local removed_items = {}
    local inspected_belts = 0
    for action_id, expected in pairs(expected_by_action) do
      local planned = actions_by_id[action_id]
      local payload = planned and plan_action_payload(planned) or {}
      if payload.entity == "transport-belt" or
        payload.entity == "underground-belt" then
        local position = table_to_position(payload.position)
        local entity = position and
          surface.find_entity(payload.entity, position) or nil
        if entity ~= nil and entity.valid then
          inspected_belts = inspected_belts + 1
          for line_index = 1, 2 do
            local ok_line, line = pcall(function()
              return entity.get_transport_line(line_index)
            end)
            if ok_line and line ~= nil and line.valid then
              local contents = line.get_contents()
              for name, count in pairs(contents or {}) do
                local item_name = tostring(name)
                local item_count = tonumber(count) or 0
                if type(count) == "table" then
                  item_name = tostring(count.name or "")
                  item_count = tonumber(count.count) or 0
                end
                if item_name ~= "" and item_name ~= expected and item_count > 0 then
                  local removed = line.remove_item({
                    name = item_name,
                    count = item_count
                  })
                  removed_items[item_name] =
                    (removed_items[item_name] or 0) + removed
                end
              end
            end
          end
        end
      end
    end
    return {
      ok = true,
      configured_filters = configured_filters,
      inspected_belts = inspected_belts,
      removed_items = removed_items
    }
  end

  if action == "diagnose_materials" then
    if task == nil then
      return {ok = false, error = "task not found"}
    end
    local plan = state.plans[task.plan_id]
    if plan == nil then
      return {ok = false, error = "plan not found"}
    end
    local surface = get_surface(task.surface)
    local machines = {}
    local mining_drills = {}
    local inserters = {}
    local belts = {}
    local buffers = {}
    local pipes = {}
    local diagnostic_pipe_ids = {}
    for _, action_id in ipairs(spec.pipe_action_ids or {}) do
      diagnostic_pipe_ids[tostring(action_id)] = true
    end
    local actions_by_id = {}
    for _, planned in ipairs(plan.actions or {}) do
      actions_by_id[planned.id] = planned
    end
    for _, planned in ipairs(plan.actions or {}) do
      local payload = plan_action_payload(planned)
      local position = table_to_position(payload.position)
      if position ~= nil and payload.entity ~= nil then
        local entity = surface.find_entity(payload.entity, position)
        if entity ~= nil and entity.valid and payload.recipe ~= nil then
          local input = {}
          local output = {}
          local fluids = {}
          local fluid_neighbours = {}
          local ok_input, input_inventory = pcall(function()
            return entity.get_inventory(defines.inventory.crafter_input)
          end)
          local ok_output, output_inventory = pcall(function()
            return entity.get_inventory(defines.inventory.crafter_output)
          end)
          if ok_input then
            input = inventory_to_table(input_inventory)
          end
          if ok_output then
            output = inventory_to_table(output_inventory)
          end
          local ok_fluidbox, fluidbox = pcall(function()
            return entity.fluidbox
          end)
          if ok_fluidbox and fluidbox ~= nil then
            for fluid_index = 1, #fluidbox do
              local fluid = fluidbox[fluid_index]
              if fluid ~= nil then
                fluids[fluid_index] = {
                  name = fluid.name,
                  amount = fluid.amount,
                  temperature = fluid.temperature
                }
              end
            end
          end
          local ok_neighbours, neighbours = pcall(function()
            return entity.fluidbox_neighbours
          end)
          if ok_neighbours and neighbours ~= nil then
            for fluid_index, values in pairs(neighbours) do
              fluid_neighbours[fluid_index] = {}
              for _, neighbour in pairs(values or {}) do
                if neighbour.valid then
                  table.insert(fluid_neighbours[fluid_index], {
                    name = neighbour.name,
                    position = position_to_table(neighbour.position),
                    direction = neighbour.direction
                  })
                end
              end
            end
          end
          table.insert(machines, {
            action_id = planned.id,
            block_id = payload.block_id,
            recipe = payload.recipe,
            position = position_to_table(entity.position),
            direction = entity.direction,
            planned_direction = payload.direction,
            status = entity.status,
            input = input,
            output = output,
            fluids = fluids,
            fluid_neighbours = fluid_neighbours,
            energy = entity.energy
          })
        elseif entity ~= nil and entity.valid and
          entity.type == "mining-drill" then
          local mining_target = mission_api.safe_property(
            entity,
            "mining_target",
            nil
          )
          table.insert(mining_drills, {
            action_id = planned.id,
            block_id = payload.block_id,
            item = payload.item,
            position = position_to_table(entity.position),
            direction = entity.direction,
            planned_direction = payload.direction,
            status = entity.status,
            energy = entity.energy,
            mining_target = mining_target and mining_target.valid and
              mining_target.name or nil,
            drop = position_to_table(
              mission_api.safe_property(entity, "drop_position", nil)
            )
          })
        elseif entity ~= nil and entity.valid and entity.type == "inserter" then
          table.insert(inserters, {
            action_id = planned.id,
            block_id = payload.block_id,
            flow_id = payload.flow_id,
            port_id = payload.port_id,
            position = position_to_table(entity.position),
            direction = entity.direction,
            pickup = position_to_table(entity.pickup_position),
            drop = position_to_table(entity.drop_position),
            pickup_target = entity.pickup_target and entity.pickup_target.name or nil,
            drop_target = entity.drop_target and entity.drop_target.name or nil,
            status = entity.status,
            energy = entity.energy
          })
        elseif entity ~= nil and entity.valid and
          (entity.type == "container" or
            entity.type == "logistic-container") then
          local inventory = entity.get_inventory(defines.inventory.chest)
          local bar = nil
          local occupied_slots = 0
          if inventory ~= nil and inventory.valid and inventory.supports_bar() then
            bar = inventory.get_bar()
          end
          if inventory ~= nil and inventory.valid then
            for slot = 1, #inventory do
              if inventory[slot].valid_for_read then
                occupied_slots = occupied_slots + 1
              end
            end
          end
          table.insert(buffers, {
            action_id = planned.id,
            block_id = payload.block_id,
            item = payload.item,
            position = position_to_table(entity.position),
            inventory = inventory_to_table(inventory),
            occupied_slots = occupied_slots,
            size = inventory and inventory.valid and #inventory or 0,
            bar = bar
          })
        elseif entity ~= nil and entity.valid and
          (entity.type == "transport-belt" or
            entity.type == "underground-belt") and
          (spec.belt_block_id == nil or
            tostring(spec.belt_block_id) == tostring(payload.block_id)) then
          local lines = {}
          for line_index = 1, 2 do
            local ok_line, line = pcall(function()
              return entity.get_transport_line(line_index)
            end)
            if ok_line and line ~= nil and line.valid then
              local contents = {}
              local ok_contents, values = pcall(function()
                return line.get_contents()
              end)
              if ok_contents and values ~= nil then
                for name, count in pairs(values) do
                  if type(count) == "table" and count.name ~= nil then
                    contents[count.name] =
                      (contents[count.name] or 0) + (count.count or 0)
                  else
                    contents[name] = count
                  end
                end
              end
              lines[line_index] = contents
            end
          end
          table.insert(belts, {
            action_id = planned.id,
            block_id = payload.block_id,
            position = position_to_table(entity.position),
            direction = entity.direction,
            planned_direction = payload.direction,
            belt_to_ground_type = (
              entity.type == "underground-belt" and
              entity.belt_to_ground_type or nil
            ),
            planned_belt_to_ground_type = payload.belt_to_ground_type,
            status = entity.status,
            lines = lines
          })
        elseif entity ~= nil and entity.valid and
          (payload.entity == "pipe-to-ground" or
            (payload.entity == "pipe" and
              (diagnostic_pipe_ids[tostring(planned.id)] == true or
                (spec.pipe_center ~= nil and
                  table_to_position(spec.pipe_center) ~= nil and
                  distance(
                    entity.position,
                    table_to_position(spec.pipe_center)
                  ) <= math.max(1, tonumber(spec.pipe_radius) or 8))))) then
          local pipe_neighbours = {}
          local ok_neighbours, neighbours = pcall(function()
            return entity.fluidbox_neighbours
          end)
          if ok_neighbours and neighbours ~= nil then
            for _, values in pairs(neighbours) do
              for _, neighbour in pairs(values or {}) do
                if neighbour.valid then
                  table.insert(pipe_neighbours, {
                    name = neighbour.name,
                    position = position_to_table(neighbour.position),
                    direction = neighbour.direction
                  })
                end
              end
            end
          end
          table.insert(pipes, {
            action_id = planned.id,
            fluid = payload.fluid,
            position = position_to_table(entity.position),
            direction = entity.direction,
            contents = entity.get_fluid_contents(),
            neighbours = pipe_neighbours
          })
        end
      end
    end
    local flows = {}
    for _, flow in ipairs(plan.material_flows or {}) do
      if spec.flow_id == nil or tostring(spec.flow_id) == tostring(flow.id) then
      local belts = {}
      for _, action_id in ipairs(flow.action_ids or {}) do
        local planned = actions_by_id[action_id]
        local payload = planned and plan_action_payload(planned) or {}
        if payload.entity == "transport-belt" or
          payload.entity == "underground-belt" then
          local position = table_to_position(payload.position)
          local entity = position and surface.find_entity(payload.entity, position) or nil
          local belt = {
            action_id = action_id,
            position = payload.position,
            planned_direction = payload.direction,
            planned_belt_to_ground_type = payload.belt_to_ground_type,
            present = entity ~= nil and entity.valid or false,
            lines = {}
          }
          if entity ~= nil and entity.valid then
            belt.direction = entity.direction
            if entity.type == "underground-belt" then
              belt.belt_to_ground_type = entity.belt_to_ground_type
            end
            belt.status = entity.status
            for line_index = 1, 2 do
              local ok_line, line = pcall(function()
                return entity.get_transport_line(line_index)
              end)
              if ok_line and line ~= nil and line.valid then
                local contents = {}
                local ok_contents, values = pcall(function()
                  return line.get_contents()
                end)
                if ok_contents and values ~= nil then
                  for name, count in pairs(values) do
                    if type(count) == "table" and count.name ~= nil then
                      contents[count.name] =
                        (contents[count.name] or 0) + (count.count or 0)
                    else
                      contents[name] = count
                    end
                  end
                end
                belt.lines[line_index] = contents
              end
            end
          end
          table.insert(belts, belt)
        end
      end
      table.insert(flows, {
        id = flow.id,
        item = flow.item,
        source_endpoint_id = flow.source_endpoint_id,
        source_block_id = flow.source_block_id,
        target_block_id = flow.target_block_id,
        ingredient_port_id = flow.ingredient_port_id,
        belts = belts
      })
      end
    end
    return {
      ok = true,
      machines = machines,
      mining_drills = mining_drills,
      inserters = inserters,
      belts = belts,
      buffers = buffers,
      pipes = pipes,
      flows = flows
    }
  end

  if action == "fill_worker" or action == "clear_worker" then
    if task == nil then
      return {ok = false, error = "task not found"}
    end
    local record, worker = mission_api.test_task_worker(task)
    if worker == nil then
      return {ok = false, error = "task has no assigned package worker"}
    end
    local inventory = worker.get_main_inventory()
    if action == "clear_worker" then
      inventory.clear()
      return {ok = true, worker_id = record.id, inventory = {}}
    end
    local item = prototypes.item["wood"]
    local filled = 0
    for index = 1, #inventory do
      if inventory[index].set_stack({name = "wood", count = item.stack_size}) then
        filled = filled + 1
      end
    end
    return {
      ok = filled > 0,
      error = filled > 0 and nil or "worker inventory could not be filled",
      worker_id = record.id,
      filled_slots = filled,
      inventory = inventory_to_table(inventory)
    }
  end

  if action == "obstruct" then
    if task == nil then
      return {ok = false, error = "task not found"}
    end
    local plan = state.plans[task.plan_id]
    local surface = get_surface(task.surface)
    local force = get_force(task.force)
    for _, planned in ipairs(plan and plan.actions or {}) do
      local payload = plan_action_payload(planned)
      local position = table_to_position(payload.position)
      if planned.type == "build" and position ~= nil and
        surface.can_place_entity({
          name = "stone-wall",
          position = position,
          force = force
        }) then
        local obstruction = surface.create_entity({
          name = "stone-wall",
          position = position,
          force = force,
          raise_built = true
        })
        if obstruction ~= nil then
          state.test_obstructions = state.test_obstructions or {}
          table.insert(state.test_obstructions, {
            unit_number = obstruction.unit_number,
            name = obstruction.name,
            position = position_to_table(obstruction.position),
            surface = surface.name,
            force = force.name
          })
          return {
            ok = true,
            action_id = planned.id,
            affected_item = payload.item or payload.entity,
            position = position_to_table(obstruction.position)
          }
        end
      end
    end
    return {ok = false, error = "no planned position accepted a fixture obstruction"}
  end

  if action == "clear_obstructions" then
    local removed = 0
    for _, obstruction in ipairs(state.test_obstructions or {}) do
      local entity = resolve_entity(obstruction, "stone-wall")
      if entity ~= nil and entity.valid then
        entity.destroy({raise_destroy = true})
        removed = removed + 1
      end
    end
    state.test_obstructions = {}
    return {ok = true, removed = removed}
  end

  return {ok = false, error = "unknown fixture mutation"}
end

mission_api.test_cancel_task = function(task_id)
  if not mission_api.test_helper_enabled() then
    return {ok = false, error = "fixture cancellation is disabled without the test-helper mod"}
  end
  local task = ensure_storage().tasks[tostring(task_id or "")]
  if task == nil then
    return {ok = false, error = "task not found"}
  end
  cancel_task_record(task, "factorio-companion-test-helper", 0)
  return {ok = true, task = task_summary(task)}
end

mission_api.test_spectator_status = function()
  if not mission_api.test_helper_enabled() then
    return {
      ok = false,
      error = "spectator status is disabled without the test-helper mod"
    }
  end
  local state = ensure_storage()
  local force = game.forces.player
  local surface = game.surfaces.nauvis or game.surfaces[1]
  local statistics = force.get_item_production_statistics(surface)
  local science = {}
  for _, item in ipairs({
    "automation-science-pack",
    "logistic-science-pack",
    "military-science-pack",
    "chemical-science-pack",
    "production-science-pack",
    "utility-science-pack",
    "space-science-pack"
  }) do
    if prototypes.item[item] ~= nil then
      science[item] = statistics.get_input_count(item)
    end
  end
  local research_queue = {}
  for _, technology in pairs(force.research_queue or {}) do
    table.insert(research_queue, technology.name)
  end
  local missions = {}
  for _, mission_id in ipairs(sorted_keys(state.missions)) do
    local mission = state.missions[mission_id]
    local ledger = mission.catalog_ledger
    table.insert(missions, {
      id = mission_id,
      title = (mission.spec or {}).title,
      status = mission.status,
      current_stage_id = mission.current_stage_id,
      blocker = mission.blocker,
      architecture = (mission.spec or {}).architecture,
      catalog_completed = ledger and #(ledger.completed_items or {}) or 0,
      catalog_total = ledger and #(ledger.targets or {}) or 0,
      consumed_materials = mission.consumed_materials or {},
      consumed_power_kw = mission.consumed_power_kw or 0,
      consumed_area_tiles = mission.consumed_area_tiles or 0
    })
  end
  local workers = {}
  for _, worker_id in ipairs(sorted_keys(state.workers)) do
    local record = state.workers[worker_id]
    table.insert(workers, {
      id = worker_id,
      status = record.status,
      task_id = record.task_id,
      package_id = record.package_id,
      current_task = record.current_task,
      current_package = record.current_package,
      position = record.position,
      destination = record.destination,
      unit_number = record.unit_number,
      surface = record.surface,
      path_status = record.path_status,
      path_request_id = record.path_request_id,
      path_requested_tick = record.path_requested_tick,
      repath_count = record.repath_count,
      last_progress_tick = record.last_progress_tick,
      blocker = record.blocker
    })
  end
  local trains = {}
  for _, train in pairs(game.train_manager.get_trains({
    surface = surface,
    force = force
  })) do
    local front = train.front_stock
    table.insert(trains, {
      id = train.id,
      state = train.state,
      position = front and position_to_table(front.position) or nil,
      surface = front and front.surface.name or surface.name
    })
    if #trains >= 32 then
      break
    end
  end
  local deliveries = 0
  for _, values in pairs(state.rail_deliveries or {}) do
    deliveries = deliveries + #values
  end
  local verification = {}
  for _, task_id in ipairs(sorted_keys(state.tasks)) do
    local task = state.tasks[task_id]
    if task.status == "working" or task.status == "blocked" or
      task.status == "active" then
      table.insert(verification, {
        task_id = task_id,
        stage_id = task.mission_stage_id,
        status = task.status,
        note = task.progress_note,
        blocker = task.blocker,
        measured_rates = (task.verification_state or {}).measured_rates or {}
      })
    end
    if #verification >= 16 then
      break
    end
  end
  return {
    ok = true,
    tick = game.tick,
    speed = game.speed,
    missions = missions,
    research = {
      current = force.current_research and force.current_research.name or "",
      progress = force.research_progress or 0,
      queue = research_queue
    },
    science = science,
    rail_deliveries = deliveries,
    workers = workers,
    trains = trains,
    verification = verification
  }
end

mission_api.handle_research_lifecycle = function(kind, event)
  local research = event.research
  local force = research and research.force or event.force
  if force == nil then
    return
  end
  local technology_name = research and research.name or tostring(event.technology or "")
  local state = ensure_storage()
  for _, action in pairs(state.research_actions) do
    if action.technology == technology_name then
      action.status = kind
      action.updated_tick = game.tick
    end
  end
  local capabilities = mission_api.capability_snapshot(force)
  add_event("research_" .. kind, {
    technology = technology_name,
    force = force.name,
    by_script = event.by_script or false,
    capability_fingerprint = capabilities.fingerprint
  })
  for mission_id, mission in pairs(state.missions) do
    if mission_api.force(mission) == force.name and
      mission.status ~= "cancelled" and mission.status ~= "complete" then
      local previous = mission.capability_fingerprint or ""
      mission.capability_fingerprint = capabilities.fingerprint
      if kind == "finished" and previous ~= capabilities.fingerprint then
        add_event("mission_capabilities_changed", {
          mission_id = mission_id,
          technology = technology_name,
          previous_fingerprint = previous,
          capability_fingerprint = capabilities.fingerprint,
          reconsider_unstarted_stages = true
        })
      end
      if kind == "finished" and mission.status == "active" then
        mission_api.bridge_step({mission_id = mission_id})
      end
    end
  end
end

mission_api.register_research_event = function(event_name, lifecycle_name)
  local event_id = defines.events[event_name]
  if event_id ~= nil then
    script.on_event(event_id, function(event)
      mission_api.handle_research_lifecycle(lifecycle_name, event)
    end)
  end
end

mission_api.tick_fixture_intermediate_flow_repairs = function()
  if not mission_api.test_helper_enabled() then
    return
  end
  local state = ensure_storage()
  for task_id, repair in pairs(
    state.fixture_intermediate_flow_repairs or {}
  ) do
    local task = state.tasks[task_id]
    if task == nil or task.status == "completed" or
      task.status == "cancelled" or task.status == "blocked" then
      state.fixture_intermediate_flow_repairs[task_id] = nil
    else
      local plan = state.plans[tostring(task.plan_id or "")]
      local surface = plan and get_surface(task.surface) or nil
      if plan == nil or surface == nil then
        state.fixture_intermediate_flow_repairs[task_id] = nil
      else
        local source_blocks = {}
        local source_entities = {}
        local target_entities = {}
        for _, planned in ipairs(plan.actions or {}) do
          local payload = plan_action_payload(planned)
          local recipe = tostring(payload.recipe or "")
          local position = table_to_position(payload.position)
          local entity = position and payload.entity and
            surface.find_entity(payload.entity, position) or nil
          if entity ~= nil and entity.valid then
            if recipe == repair.source_recipe then
              source_blocks[tostring(payload.block_id or "")] = true
              table.insert(source_entities, entity)
            elseif recipe == repair.target_recipe then
              table.insert(target_entities, entity)
            end
          end
        end
        for _, planned in ipairs(plan.actions or {}) do
          local payload = plan_action_payload(planned)
          local block_id = tostring(payload.block_id or "")
          if source_blocks[block_id] and
            tostring(payload.entity or "") == "steel-chest" then
            local position = table_to_position(payload.position)
            local entity = position and
              surface.find_entity(payload.entity, position) or nil
            if entity ~= nil and entity.valid then
              table.insert(source_entities, entity)
            end
          end
        end
        local function sort_entities(left, right)
          if left.position.y == right.position.y then
            return left.position.x < right.position.x
          end
          return left.position.y < right.position.y
        end
        table.sort(source_entities, sort_entities)
        table.sort(target_entities, sort_entities)
        local moved = 0
        for _, target in ipairs(target_entities) do
          local target_inventory = target.get_inventory(
            defines.inventory.crafter_input
          )
          local remaining = 8
          if target_inventory ~= nil and target_inventory.valid then
            for _, source in ipairs(source_entities) do
              if remaining <= 0 then
                break
              end
              local source_inventory = nil
              if source.type == "assembling-machine" then
                source_inventory = source.get_inventory(
                  defines.inventory.crafter_output
                )
              elseif source.type == "container" or
                source.type == "logistic-container" then
                source_inventory = source.get_inventory(
                  defines.inventory.chest
                )
              end
              if source_inventory ~= nil and source_inventory.valid then
                local available = source_inventory.get_item_count(repair.item)
                local requested = math.min(remaining, available)
                if requested > 0 then
                  local removed = source_inventory.remove({
                    name = repair.item,
                    count = requested
                  })
                  local inserted = target_inventory.insert({
                    name = repair.item,
                    count = removed
                  })
                  if inserted < removed then
                    source_inventory.insert({
                      name = repair.item,
                      count = removed - inserted
                    })
                  end
                  moved = moved + inserted
                  remaining = remaining - inserted
                end
              end
            end
          end
        end
        repair.moved = (tonumber(repair.moved) or 0) + moved
        repair.last_tick = game.tick
      end
    end
  end
end

mission_api.tick_fixture_rail_feeder_repairs = function()
  if not mission_api.test_helper_enabled() then
    return
  end
  local state = ensure_storage()
  for service_id, enabled in pairs(
    state.fixture_rail_feeder_repairs or {}
  ) do
    local service = enabled and state.rail_services[service_id] or nil
    if service ~= nil then
      local surface = get_surface(service.surface)
      local force = get_force(service.force)
      local train = nil
      for _, locomotive in ipairs(surface.find_entities_filtered({
        type = "locomotive",
        force = force
      })) do
        if locomotive.valid and locomotive.train ~= nil and
          tonumber(locomotive.train.id) == tonumber(service.train_id) then
          train = locomotive.train
          break
        end
      end
      if train ~= nil and
        train.state == defines.train_state.wait_station and
        train.station ~= nil and train.station.valid and
        train.station.backer_name == service.loading_station then
        local wagons = {}
        for _, carriage in pairs(train.carriages or {}) do
          if carriage.valid and carriage.type == "cargo-wagon" then
            table.insert(wagons, carriage)
          end
        end
        local target = wagons[2]
        local target_inventory = target and target.get_inventory(
          defines.inventory.cargo_wagon
        ) or nil
        if target_inventory ~= nil and target_inventory.valid then
          local item = tostring(service.item or "")
          local ok_capacity, capacity = pcall(function()
            return target_inventory.get_insertable_count({name = item})
          end)
          if not ok_capacity then
            ok_capacity, capacity = pcall(function()
              return target_inventory.get_insertable_count(item)
            end)
          end
          local remaining = ok_capacity and
            math.min(32, math.max(0, tonumber(capacity) or 0)) or 0
          if remaining > 0 then
            local minimum_x = math.huge
            local maximum_x = -math.huge
            local minimum_y = math.huge
            local maximum_y = -math.huge
            for _, wagon in ipairs(wagons) do
              minimum_x = math.min(minimum_x, wagon.position.x)
              maximum_x = math.max(maximum_x, wagon.position.x)
              minimum_y = math.min(minimum_y, wagon.position.y)
              maximum_y = math.max(maximum_y, wagon.position.y)
            end
            local sources = surface.find_entities_filtered({
              type = "container",
              force = force,
              area = {
                {minimum_x - 4, minimum_y - 4},
                {maximum_x + 4, maximum_y + 4}
              }
            })
            table.sort(sources, function(left, right)
              if left.position.y == right.position.y then
                return left.position.x < right.position.x
              end
              return left.position.y < right.position.y
            end)
            for _, source in ipairs(sources) do
              if remaining <= 0 then
                break
              end
              local inventory = source.get_inventory(
                defines.inventory.chest
              )
              if inventory ~= nil and inventory.valid then
                local available = inventory.get_item_count(item)
                local requested = math.min(remaining, available)
                if requested > 0 then
                  local removed = inventory.remove({
                    name = item,
                    count = requested
                  })
                  local inserted = target_inventory.insert({
                    name = item,
                    count = removed
                  })
                  if inserted < removed then
                    inventory.insert({
                      name = item,
                      count = removed - inserted
                    })
                  end
                  remaining = remaining - inserted
                end
              end
            end
          end
        end
      end
    end
  end
end

mission_api.handle_train_changed_state = function(event)
  local train = event.train
  if train == nil or train.state ~= defines.train_state.wait_station or
    train.station == nil or not train.station.valid then
    return
  end
  local state = ensure_storage()
  for service_id, service in pairs(state.rail_services) do
    if tonumber(service.train_id) == tonumber(train.id) and
      tostring(service.unloading_station or "") ==
        tostring(train.station.backer_name or "") then
      local amount = 0
      local item = tostring(service.item or "")
      for _, carriage in pairs(train.carriages or {}) do
        if carriage.valid and carriage.type == "cargo-wagon" then
          local inventory = carriage.get_inventory(
            defines.inventory.cargo_wagon
          )
          if inventory ~= nil and inventory.valid then
            amount = amount + inventory.get_item_count(item)
          end
        end
      end
      local duplicate_arrival =
        tonumber(service.last_arrival_tick) == game.tick and
        tostring(service.last_arrival_station or "") ==
          tostring(train.station.backer_name or "")
      if amount > 0 and not duplicate_arrival then
        local delivery = {
          tick = game.tick,
          amount = amount,
          item = item,
          station = train.station.backer_name,
          train_id = train.id
        }
        state.rail_deliveries[service_id] =
          state.rail_deliveries[service_id] or {}
        table.insert(state.rail_deliveries[service_id], delivery)
        while #state.rail_deliveries[service_id] > 64 do
          table.remove(state.rail_deliveries[service_id], 1)
        end
        service.last_arrival_tick = game.tick
        service.last_arrival_station = train.station.backer_name
        service.delivery_count =
          (tonumber(service.delivery_count) or 0) + 1
        service.delivered_items =
          (tonumber(service.delivered_items) or 0) + amount
        add_event("rail_delivery", {
          mission_id = service.mission_id,
          task_id = service.task_id,
          plan_id = service.plan_id,
          service_id = service_id,
          item = item,
          amount = amount,
          station = train.station.backer_name,
          train_id = train.id,
          surface = service.surface,
          force = service.force
        })
      end
    end
  end
end

mission_api.handle_rocket_event = function(kind, event)
  local silo = event.rocket_silo
  if silo == nil or not silo.valid then
    return
  end
  local state = ensure_storage()
  local force_launches = tonumber(silo.force.rockets_launched) or 0
  if kind == "launched" then
    for mission_id, mission in pairs(state.missions) do
      local ledger = mission.catalog_ledger or
        state.catalog_ledgers[mission_id]
      local stage = mission_api.stage_by_id(
        mission,
        mission.current_stage_id
      )
      local verification = stage and stage.verification or {}
      if ledger ~= nil and
        mission_api.force(mission) == silo.force.name and
        tostring(verification.domain or "") == "rocket-launch" and
        stage.status ~= "complete" and
        (mission.status == "active" or
          mission.status == "paused_strategy") then
        local observed = tonumber(
          ledger.observed_force_rockets_launched
        )
        if observed == nil then
          observed = math.max(0, force_launches - 1)
        end
        local new_launches = math.max(0, force_launches - observed)
        if new_launches > 0 then
          ledger.launch_count =
            (tonumber(ledger.launch_count) or 0) + new_launches
        end
        ledger.observed_force_rockets_launched = force_launches
        if tostring(stage.id or "") ==
          "stage-230-final-proof-launch" and new_launches > 0 then
          ledger.final_launch_tick = game.tick
        end
        mission.catalog_ledger = ledger
        state.catalog_ledgers[mission_id] = ledger
      end
    end
  end
  add_event("rocket_" .. kind, {
    force = silo.force.name,
    surface = silo.surface.name,
    silo_unit_number = silo.unit_number,
    position = position_to_table(silo.position),
    rockets_launched = force_launches
  })
end

mission_api.register_rocket_event = function(event_name, lifecycle_name)
  local event_id = defines.events[event_name]
  if event_id ~= nil then
    script.on_event(event_id, function(event)
      mission_api.handle_rocket_event(lifecycle_name, event)
    end)
  end
end

remote.add_interface("factorio_companion", {
  test_approve = mission_api.test_approve_plan,
  test_approve_mission = mission_api.test_approve_mission,
  test_register_fixture = mission_api.test_register_fixture,
  test_report = mission_api.test_fixture_report,
  test_spectator_status = mission_api.test_spectator_status,
  test_mutate = mission_api.test_fixture_mutate,
  test_cancel = mission_api.test_cancel_task
})

script.on_init(function()
  ensure_storage()
  for _, player in pairs(game.players) do
    ensure_gui_toggle(player)
  end
end)

script.on_configuration_changed(function()
  ensure_storage()
  for _, player in pairs(game.players) do
    ensure_gui_toggle(player)
  end
end)

script.on_event(defines.events.on_tick, function(event)
  tick_worker_movement()
  if event.tick % 30 == 0 then
    mission_api.tick_fixture_intermediate_flow_repairs()
    mission_api.tick_fixture_rail_feeder_repairs()
  end
  if event.tick % 120 == 0 then
    for player_key, open in pairs(ensure_storage().gui_open) do
      if open then
        local player = find_player(tonumber(player_key))
        if player ~= nil and player.connected and player.gui.screen[GUI_FRAME] ~= nil then
          refresh_companion_gui(player)
        end
      end
    end
  end
end)

script.on_event(defines.events.on_player_created, function(event)
  local player = find_player(event.player_index)
  if player ~= nil then
    ensure_gui_toggle(player)
  end
end)

script.on_event(defines.events.on_player_joined_game, function(event)
  local player = find_player(event.player_index)
  if player ~= nil then
    ensure_gui_toggle(player)
  end
end)

script.on_event(defines.events.on_gui_click, handle_gui_click)
script.on_event(defines.events.on_gui_confirmed, handle_gui_confirmed)
script.on_event(defines.events.on_script_path_request_finished, handle_path_request_finished)
script.on_event(
  defines.events.on_train_changed_state,
  mission_api.handle_train_changed_state
)

mission_api.register_research_event("on_research_started", "started")
mission_api.register_research_event("on_research_finished", "finished")
mission_api.register_research_event("on_research_cancelled", "cancelled")
mission_api.register_research_event("on_research_reversed", "reversed")
mission_api.register_research_event("on_research_moved", "moved")
mission_api.register_rocket_event("on_rocket_launch_ordered", "launch_ordered")
mission_api.register_rocket_event("on_rocket_launched", "launched")

register_commands()
