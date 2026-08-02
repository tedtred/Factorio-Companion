local repository = {}

repository.MOD_VERSION = "2.0.0"
repository.PROTOCOL_VERSION = 2
repository.SCHEMA_VERSION = 1
repository.PLAN_REVISION_SCHEMA = 6
repository.FRESH_SAVE_ERROR =
  "Factorio Companion 2.0 requires a fresh save and a new companion database."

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
  tasks = "execution",
  work_queue = "execution",
  supply_chests = "execution",
  workers = "execution",
  active_movers = "execution",
  reservations = "execution",
  executed_actions = "execution",
  path_requests = "execution",
  fixture_rail_feeder_repairs = "execution",
  fixture_intermediate_flow_repairs = "execution",
  test_obstructions = "execution",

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
        tasks = {},
        work_queue = {},
        supply_chests = {},
        workers = {},
        active_movers = {},
        reservations = {},
        executed_actions = {},
        path_requests = {},
        fixture_rail_feeder_repairs = {},
        fixture_intermediate_flow_repairs = {},
        test_obstructions = {}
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
        alerts = {}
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
    type(root.contexts) == "table"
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

function repository.initialize()
  local root = storage[root_key]
  if root ~= nil then
    if not root_is_current(root) then
      return false, repository.FRESH_SAVE_ERROR
    end
  elseif storage.fc ~= nil then
    return false, repository.FRESH_SAVE_ERROR
  elseif game ~= nil and game.tick > 0 then
    return false, repository.FRESH_SAVE_ERROR
  else
    root = new_root(game and game.tick or 0)
    storage[root_key] = root
  end
  cached_root = root
  cached_view = make_view(root)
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
