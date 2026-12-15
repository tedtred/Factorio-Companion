local repository = {}

repository.MOD_VERSION = "2.0.0"
repository.PROTOCOL_VERSION = 2
repository.SCHEMA_VERSION = 1
repository.PLAN_REVISION_SCHEMA = 6
repository.FRESH_SAVE_ERROR =
  "Factorio Companion 2.0 found Companion 1.x state in this save. It " ..
  "requires a fresh save or a save without 1.x companion state, and a " ..
  "new companion database."

local root_key = "factorio_companion"
local cached_root = nil
local cached_view = nil
local inert_root = nil
local inert_view = nil

local key_context = {
  missions = "mission",
  mission_grants = "mission",
  research_actions = "mission",
  catalog_ledgers = "mission",
  architecture_quotes = "mission",
  module_instances = "mission",

  plans = "planning",
  topology_drafts = "planning",
  catalog_profiles = "planning",
  module_templates = "planning",
  geometry_template_catalog = "planning",
  input_rate_allocations = "planning",
  fluid_rate_allocations = "planning",
  preview_renderings = "planning",

  executions = "execution",
  work_queue = "execution",
  execution_index_status = "execution",
  supply_chests = "execution",
  workers = "execution",
  worker_index_status = "execution",
  active_movers = "execution",
  reservations = "execution",
  reservation_index_status = "execution",
  executed_actions = "execution",
  path_requests = "execution",

  input_endpoints = "world",
  fluid_endpoints = "world",
  world_profiles = "world",
  survey_sectors = "world",
  resource_patches = "world",
  bootstrap_states = "world",
  capability_fingerprints = "world",
  rail_networks = "world",
  rail_services = "world",
  rail_deliveries = "world",

  events = "interface",
  idempotency = "interface",
  idempotency_order = "interface",
  conversations = "interface",
  personalities = "interface",
  alerts = "interface",
  service_setup = "interface",

  gui_open = "ui"
}

local sequence_keys = {
  next_event_id = true,
  next_plan_sequence = true,
  next_worker_sequence = true,
  next_mission_sequence = true,
  next_resource_patch_sequence = true
}

local metadata_keys = {
  version = true,
  protocol_version = true,
  schema_version = true,
  plan_revision_schema = true,
  paused = true,
  last_service_tick = true,
  initialized_tick = true
}

local function new_root(initialized_tick)
  return {
    version = repository.MOD_VERSION,
    protocol_version = repository.PROTOCOL_VERSION,
    schema_version = repository.SCHEMA_VERSION,
    plan_revision_schema = repository.PLAN_REVISION_SCHEMA,
    paused = false,
    initialized_tick = initialized_tick or 0,
    last_service_tick = nil,
    sequences = {
      next_event_id = 1,
      next_plan_sequence = 1,
      next_worker_sequence = 1,
      next_mission_sequence = 1,
      next_resource_patch_sequence = 1
    },
    contexts = {
      mission = {
        missions = {},
        mission_grants = {},
        research_actions = {},
        catalog_ledgers = {},
        architecture_quotes = {},
        module_instances = {}
      },
      planning = {
        plans = {},
        topology_drafts = {},
        catalog_profiles = {},
        module_templates = {},
        geometry_template_catalog = {},
        input_rate_allocations = {},
        fluid_rate_allocations = {},
        preview_renderings = {}
      },
      execution = {
        executions = {},
        work_queue = {},
        execution_index_status = {},
        supply_chests = {},
        workers = {},
        worker_index_status = {},
        active_movers = {},
        reservations = {},
        reservation_index_status = {},
        executed_actions = {},
        path_requests = {}
      },
      world = {
        input_endpoints = {},
        fluid_endpoints = {},
        world_profiles = {},
        survey_sectors = {},
        resource_patches = {},
        bootstrap_states = {},
        capability_fingerprints = {},
        rail_networks = {},
        rail_services = {},
        rail_deliveries = {}
      },
      interface = {
        events = {},
        idempotency = {},
        idempotency_order = {},
        conversations = {},
        personalities = {},
        alerts = {},
        service_setup = {}
      },
      ui = {gui_open = {}},
      diagnostics = {
        counters = {},
        gauges = {},
        last_errors = {}
      }
    }
  }
end

local function root_is_current(root)
  return type(root) == "table" and
    root.version == repository.MOD_VERSION and
    root.protocol_version == repository.PROTOCOL_VERSION and
    root.schema_version == repository.SCHEMA_VERSION and
    root.plan_revision_schema == repository.PLAN_REVISION_SCHEMA and
    type(root.contexts) == "table" and
    type(root.contexts.execution) == "table" and
    type(root.contexts.execution.work_queue) == "table" and
    type(root.contexts.execution.execution_index_status) == "table" and
    type(root.contexts.execution.active_movers) == "table" and
    type(root.contexts.execution.worker_index_status) == "table" and
    type(root.contexts.execution.reservation_index_status) == "table"
end

local function value_for(root, key)
  local context_name = key_context[key]
  if context_name ~= nil then
    return root.contexts[context_name][key]
  end
  if sequence_keys[key] then
    return root.sequences[key]
  end
  if metadata_keys[key] then
    return root[key]
  end
  return nil
end

local function assign_value(root, key, value)
  local context_name = key_context[key]
  if context_name ~= nil then
    root.contexts[context_name][key] = value
    return
  end
  if sequence_keys[key] then
    root.sequences[key] = value
    return
  end
  if metadata_keys[key] then
    root[key] = value
    return
  end
  error("unknown Factorio Companion state key: " .. tostring(key))
end

local function make_view(root)
  return setmetatable({}, {
    __index = function(_, key)
      return value_for(root, key)
    end,
    __newindex = function(_, key, value)
      assign_value(root, key, value)
    end
  })
end

local function current_root()
  local root = storage[root_key]
  if root_is_current(root) then
    return root
  end
  return nil
end

local active_execution_status = {
  active = true,
  working = true,
  blocked = true
}

local function adjust_gauge(context, name, amount)
  context.gauges[name] = math.max(
    0,
    (tonumber(context.gauges[name]) or 0) + amount
  )
end

local function sorted_table_keys(values)
  local keys = {}
  for key in pairs(values or {}) do
    table.insert(keys, tostring(key))
  end
  table.sort(keys)
  return keys
end

local function sync_execution_in_root(root, execution)
  if type(execution) ~= "table" then
    return
  end
  local execution_id = tostring(execution.id or "")
  if execution_id == "" then
    return
  end
  local context = root.contexts.execution
  local diagnostics = root.contexts.diagnostics
  local status = tostring(execution.status or "unknown")
  local previous = context.execution_index_status[execution_id]
  if previous ~= status then
    if previous ~= nil then
      adjust_gauge(diagnostics, "execution.status." .. previous, -1)
    else
      adjust_gauge(diagnostics, "execution.records", 1)
    end
    adjust_gauge(diagnostics, "execution.status." .. status, 1)
    context.execution_index_status[execution_id] = status
  end
  if active_execution_status[status] then
    context.work_queue[execution_id] = true
  else
    context.work_queue[execution_id] = nil
  end
  diagnostics.gauges["execution.active"] =
    #sorted_table_keys(context.work_queue)
end

local function sync_worker_in_root(root, record)
  if type(record) ~= "table" then
    return
  end
  local worker_id = tostring(record.id or "")
  if worker_id == "" then
    return
  end
  local context = root.contexts.execution
  local diagnostics = root.contexts.diagnostics
  local status = tostring(record.status or "unknown")
  local previous = context.worker_index_status[worker_id]
  if previous == nil then
    adjust_gauge(diagnostics, "worker.records", 1)
  end
  context.worker_index_status[worker_id] = status
  diagnostics.gauges["worker.moving"] =
    #sorted_table_keys(context.active_movers)
end

function repository.rebuild_runtime_indexes()
  local root = current_root()
  if root == nil then
    return false
  end
  local context = root.contexts.execution
  local diagnostics = root.contexts.diagnostics
  context.work_queue = {}
  context.execution_index_status = {}
  context.active_movers = {}
  context.worker_index_status = {}
  context.reservation_index_status = {}
  for key in pairs(diagnostics.gauges) do
    if tostring(key):match("^execution%.") or
      tostring(key):match("^worker%.") then
      diagnostics.gauges[key] = nil
    end
  end
  for _, execution in pairs(context.executions) do
    sync_execution_in_root(root, execution)
  end
  for worker_id, record in pairs(context.workers) do
    if tostring(record.status or "") == "moving" then
      context.active_movers[tostring(worker_id)] = true
    end
    sync_worker_in_root(root, record)
  end
  local executed_action_records = 0
  for _ in pairs(context.executed_actions) do
    executed_action_records = executed_action_records + 1
  end
  diagnostics.gauges["execution.executed_actions"] =
    executed_action_records
  local active_reservations = 0
  for reservation_id, reservation in pairs(context.reservations) do
    local status = tostring(reservation.status or "unknown")
    context.reservation_index_status[tostring(reservation_id)] = status
    if status == "active" then
      active_reservations = active_reservations + 1
    end
  end
  diagnostics.gauges["execution.active_reservations"] = active_reservations
  diagnostics.gauges["execution.active"] =
    #sorted_table_keys(context.work_queue)
  diagnostics.gauges["worker.moving"] =
    #sorted_table_keys(context.active_movers)
  return true
end

function repository.store_execution(execution)
  local root = current_root()
  if root == nil or type(execution) ~= "table" then
    return false
  end
  local execution_id = tostring(execution.id or "")
  if execution_id == "" then
    return false
  end
  root.contexts.execution.executions[execution_id] = execution
  sync_execution_in_root(root, execution)
  return true
end

function repository.sync_execution(execution)
  local root = current_root()
  if root == nil then
    return false
  end
  sync_execution_in_root(root, execution)
  return true
end

function repository.active_execution_ids()
  local root = current_root()
  if root == nil then
    return {}
  end
  return sorted_table_keys(root.contexts.execution.work_queue)
end

function repository.execution_status_counts()
  local root = current_root()
  if root == nil then
    return {}
  end
  local counts = {}
  for _, status in ipairs({
    "awaiting_approval",
    "active",
    "working",
    "blocked",
    "complete",
    "cancelled"
  }) do
    counts[status] = tonumber(
      root.contexts.diagnostics.gauges["execution.status." .. status]
    ) or 0
  end
  return counts
end

function repository.sync_worker(record)
  local root = current_root()
  if root == nil then
    return false
  end
  sync_worker_in_root(root, record)
  return true
end

function repository.store_worker(record)
  local root = current_root()
  if root == nil or type(record) ~= "table" then
    return false
  end
  local worker_id = tostring(record.id or "")
  if worker_id == "" then
    return false
  end
  root.contexts.execution.workers[worker_id] = record
  sync_worker_in_root(root, record)
  return true
end

function repository.remove_worker(worker_id)
  local root = current_root()
  if root == nil then
    return false
  end
  local context = root.contexts.execution
  local diagnostics = root.contexts.diagnostics
  worker_id = tostring(worker_id or "")
  if context.worker_index_status[worker_id] ~= nil then
    adjust_gauge(diagnostics, "worker.records", -1)
  end
  context.workers[worker_id] = nil
  context.worker_index_status[worker_id] = nil
  context.active_movers[worker_id] = nil
  diagnostics.gauges["worker.moving"] =
    #sorted_table_keys(context.active_movers)
  return true
end

function repository.index_mover(record)
  local root = current_root()
  if root == nil or type(record) ~= "table" then
    return false
  end
  local worker_id = tostring(record.id or "")
  if worker_id == "" then
    return false
  end
  root.contexts.execution.active_movers[worker_id] = true
  sync_worker_in_root(root, record)
  return true
end

function repository.unindex_mover(record)
  local root = current_root()
  if root == nil or type(record) ~= "table" then
    return false
  end
  root.contexts.execution.active_movers[tostring(record.id or "")] = nil
  sync_worker_in_root(root, record)
  return true
end

function repository.unindex_mover_id(worker_id)
  local root = current_root()
  if root == nil then
    return false
  end
  root.contexts.execution.active_movers[tostring(worker_id or "")] = nil
  root.contexts.diagnostics.gauges["worker.moving"] =
    #sorted_table_keys(root.contexts.execution.active_movers)
  return true
end

function repository.record_executed_action(action_key, record)
  local root = current_root()
  if root == nil or tostring(action_key or "") == "" or
    type(record) ~= "table" then
    return false
  end
  local context = root.contexts.execution
  if context.executed_actions[action_key] == nil then
    adjust_gauge(
      root.contexts.diagnostics,
      "execution.executed_actions",
      1
    )
  end
  context.executed_actions[action_key] = record
  return true
end

function repository.store_reservation(reservation)
  local root = current_root()
  if root == nil or type(reservation) ~= "table" then
    return false
  end
  local reservation_id = tostring(reservation.id or "")
  if reservation_id == "" then
    return false
  end
  local context = root.contexts.execution
  local previous = context.reservation_index_status[reservation_id]
  local status = tostring(reservation.status or "unknown")
  if previous ~= status then
    if previous == "active" then
      adjust_gauge(
        root.contexts.diagnostics,
        "execution.active_reservations",
        -1
      )
    end
    if status == "active" then
      adjust_gauge(
        root.contexts.diagnostics,
        "execution.active_reservations",
        1
      )
    end
  end
  context.reservations[reservation_id] = reservation
  context.reservation_index_status[reservation_id] = status
  return true
end

function repository.sync_reservation(reservation)
  return repository.store_reservation(reservation)
end

function repository.initialize()
  local root = storage[root_key]
  if root ~= nil then
    if not root_is_current(root) then
      return false, repository.FRESH_SAVE_ERROR
    end
  elseif storage.fc ~= nil then
    return false, repository.FRESH_SAVE_ERROR
  else
    -- The companion may be added to a save that is already in progress. Only
    -- leftover 1.x companion state keeps it inert.
    root = new_root(game and game.tick or 0)
    storage[root_key] = root
  end
  cached_root = root
  cached_view = make_view(root)
  repository.rebuild_runtime_indexes()
  return true, nil
end

function repository.is_active()
  return current_root() ~= nil
end

function repository.inert_reason()
  if repository.is_active() then
    return nil
  end
  return repository.FRESH_SAVE_ERROR
end

function repository.ensure()
  local root = current_root()
  if root ~= nil then
    if root ~= cached_root or cached_view == nil then
      cached_root = root
      cached_view = make_view(root)
    end
    return cached_view
  end
  if inert_root == nil then
    inert_root = new_root(0)
    inert_view = make_view(inert_root)
  end
  return inert_view
end

function repository.context(name)
  local root = current_root()
  if root == nil then
    return nil, repository.FRESH_SAVE_ERROR
  end
  local context = root.contexts[tostring(name or "")]
  if context == nil then
    return nil, "unknown state context: " .. tostring(name)
  end
  return context, nil
end

function repository.diagnostics()
  local context, error_message = repository.context("diagnostics")
  if context == nil then
    return {active = false, error = error_message}
  end
  return {
    active = true,
    version = repository.MOD_VERSION,
    protocol_version = repository.PROTOCOL_VERSION,
    schema_version = repository.SCHEMA_VERSION,
    counters = context.counters,
    gauges = context.gauges,
    last_errors = context.last_errors
  }
end

function repository.increment(name, amount)
  local context = repository.context("diagnostics")
  if context == nil then
    return
  end
  local key = tostring(name or "")
  if key == "" then
    return
  end
  context.counters[key] =
    (tonumber(context.counters[key]) or 0) + (tonumber(amount) or 1)
end

function repository.set_gauge(name, value)
  local context = repository.context("diagnostics")
  if context == nil then
    return
  end
  local key = tostring(name or "")
  if key ~= "" then
    context.gauges[key] = tonumber(value) or 0
  end
end

function repository.record_error(kind, message)
  local context = repository.context("diagnostics")
  if context == nil then
    return
  end
  table.insert(context.last_errors, {
    kind = tostring(kind or "runtime"),
    message = tostring(message or "unknown error"),
    tick = game and game.tick or 0
  })
  while #context.last_errors > 20 do
    table.remove(context.last_errors, 1)
  end
end

return repository
