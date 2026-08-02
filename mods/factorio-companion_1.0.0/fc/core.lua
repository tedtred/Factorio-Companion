local _ENV = require("fc.runtime_environment")

MOD_VERSION = "1.0.0"
mission_api = {}
COMMAND_NAME = "fc"
BRIDGE_COMMAND_NAME = "fcbridge"
MAX_EVENTS_PER_POLL = 50
MAX_PLAN_GHOSTS = 16384
MAX_SNAPSHOT_ENTITIES = 400
MAX_SITE_CONTEXT_ENTITIES = 30000
MAX_SITE_CONTEXT_RESOURCE_SAMPLES = 2048
MAX_SITE_CONTEXT_RESOURCE_SAMPLES_PER_NAME = 512
MAX_WATER_ROW_RUNS = 8192
WORKER_REACH_DISTANCE = 12
WORKER_APPROACH_MARGIN = 4
WORKER_SUPPLY_ARRIVAL_DISTANCE = 2.5
SCHEMA_VERSION = 9
DEFAULT_MAX_WORKERS_PER_PLAYER_SURFACE = 2
MAX_IDEMPOTENCY_RECORDS = 2000
GUI_TOGGLE = "fc_toggle_button"
GUI_FRAME = "fc_companion_frame"
GUI_CLOSE = "fc_close_button"
GUI_SEND = "fc_send_button"
GUI_INPUT = "fc_chat_input"
GUI_REFRESH = "fc_refresh_button"
GUI_ENDPOINT_ITEM = "fc_endpoint_item"
GUI_ENDPOINT_RATE = "fc_endpoint_rate"
GUI_ENDPOINT_ADD = "fc_endpoint_add"
GUI_ENDPOINT_REMOVE = "fc_endpoint_remove"
mission_api.GUI_FLUID_ENDPOINT_ITEM = "fc_fluid_endpoint_item"
mission_api.GUI_FLUID_ENDPOINT_RATE = "fc_fluid_endpoint_rate"
mission_api.GUI_FLUID_ENDPOINT_ADD = "fc_fluid_endpoint_add"
mission_api.GUI_FLUID_ENDPOINT_REMOVE = "fc_fluid_endpoint_remove"
mission_api.GUI_ARCHITECTURE_PREFIX = "fc_mission_architecture__"
mission_api.GUI_ARCHITECTURE_APPLY_PREFIX =
  "fc_mission_architecture_apply__"
clear_plan_preview = nil
render_plan_preview = nil
toggle_companion_gui = nil
refresh_companion_gui = nil
release_task_reservation = nil
release_task_workers = nil
sorted_keys = nil
page_bounds = nil

function trim(value)
  if value == nil then
    return ""
  end
  return tostring(value):match("^%s*(.-)%s*$")
end

function starts_with(value, prefix)
  return value:sub(1, #prefix) == prefix
end

function split_first(value)
  local head, tail = value:match("^(%S+)%s*(.*)$")
  return head or "", tail or ""
end

function json_encode(value)
  return helpers.table_to_json(value)
end

function json_decode(value)
  local ok, decoded = pcall(helpers.json_to_table, value)
  if ok then
    return decoded
  end
  return nil, decoded
end

function bridge_print(payload)
  local line = json_encode(payload)
  if rcon and rcon.print then
    rcon.print(line)
  else
    game.print(line)
  end
end

function ensure_storage()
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

function add_event(event_type, payload)
  local state = ensure_storage()
  local event = payload or {}
  event.id = state.next_event_id
  event.type = event_type
  event.tick = game.tick
  state.next_event_id = state.next_event_id + 1
  table.insert(state.events, event)
  return event
end

function add_conversation_turn(player_index, role, content)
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

function remember_idempotent_response(key, response)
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

function position_to_table(position)
  if position == nil then
    return {x = 0, y = 0}
  end
  return {x = position.x, y = position.y}
end

function bounding_box_to_table(box)
  if box == nil then
    return nil
  end
  return {
    left_top = position_to_table(box.left_top or box[1]),
    right_bottom = position_to_table(box.right_bottom or box[2])
  }
end

function table_to_position(position)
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

function find_player(index)
  if index == nil then
    return nil
  end
  return game.get_player(index)
end

function print_to_player(player, message)
  if player and player.valid then
    player.print(message)
  else
    game.print(message)
  end
end

function get_force(force_name)
  if force_name ~= nil and game.forces[force_name] ~= nil then
    return game.forces[force_name]
  end
  return game.forces.player
end

function get_surface(surface_name)
  if surface_name ~= nil and game.surfaces[surface_name] ~= nil then
    return game.surfaces[surface_name]
  end
  return game.surfaces.nauvis or game.surfaces[1]
end

function resolve_entity(record, default_name)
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

function distance(a, b)
  if a == nil or b == nil then
    return 999999
  end
  local dx = (a.x or a[1] or 0) - (b.x or b[1] or 0)
  local dy = (a.y or a[2] or 0) - (b.y or b[2] or 0)
  return math.sqrt(dx * dx + dy * dy)
end

function direction_toward(from_position, to_position)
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

function inventory_to_table(inventory)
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

function plan_count_by_status()
  local state = ensure_storage()
  local counts = {}
  for _, plan in pairs(state.plans) do
    local status = plan.status or "unknown"
    counts[status] = (counts[status] or 0) + 1
  end
  return counts
end

function task_count_by_status()
  local state = ensure_storage()
  local counts = {}
  for _, task in pairs(state.tasks) do
    local status = task.status or "unknown"
    counts[status] = (counts[status] or 0) + 1
  end
  return counts
end

function task_summary(task)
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

function task_details_text(task)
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

function task_counts_text()
  local counts = task_count_by_status()
  return "Tasks awaiting/active/working/blocked/complete: " ..
    tostring(counts.awaiting_approval or 0) .. "/" ..
    tostring(counts.active or 0) .. "/" ..
    tostring(counts.working or 0) .. "/" ..
    tostring(counts.blocked or 0) .. "/" ..
    tostring(counts.complete or 0) .. "."
end

function status_text()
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

function queue_order(player, text)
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

function approve_plan(player, plan_id)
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

function deny_plan(player, plan_id)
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

function approve_task(player, task_id)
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

function release_input_allocations(task)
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

function release_unstarted_input_allocations(task)
  local state = ensure_storage()
  for _, record in pairs(state.executed_actions) do
    if tostring(record.task_id or "") == tostring(task.id or "") then
      return
    end
  end
  release_input_allocations(task)
end

function cancel_task_record(task, actor_name, actor_index)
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

function cancel_task(player, task_id)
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

function task_list_text()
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

function selected_supply_inventory(player)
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

function supply_key(force_name)
  return force_name or "player"
end

function register_supply_chest(player)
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

function remove_supply_chest(player)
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

function supply_list_text(force_name)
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

function register_input_endpoint(player, parameters)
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

function remove_input_endpoint(player, endpoint_id)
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

function input_list_text(player)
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

function fluid_list_text(player)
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

function worker_status_text(player_index, force_name)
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

function handle_fc(command)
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

