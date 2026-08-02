local _ENV = require("fc.runtime_environment")

mission_api.register_sources = function(spec)
  spec = spec or {}
  local state = ensure_storage()
  local force = get_force(spec.force)
  local surface = get_surface(spec.surface)
  local supply_specs = spec.supplies or {}
  if #supply_specs == 0 and (
    spec.supply_unit_number ~= nil or
    spec.supply_name ~= nil or
    spec.supply_position ~= nil
  ) then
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
        error = "supply depot #" .. tostring(supply_spec.unit_number) .. " was not found"
      }
    end
    if supply.force.name ~= force.name or supply.surface.name ~= surface.name then
      return {
        ok = false,
        error = "supply depot is on " .. supply.force.name .. "/" .. supply.surface.name ..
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
  local registered_endpoints = {}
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
      return {ok = false, error = "input contract is invalid for " .. item}
    end
    local ok_endpoint, endpoint_or_error = mission_api.store_input_endpoint(
      entity,
      item,
      rate,
      tonumber(spec.player_index) or 1,
      tostring(input.endpoint_id or "")
    )
    if not ok_endpoint then
      return {ok = false, error = endpoint_or_error}
    end
    table.insert(registered, endpoint_or_error.id)
    table.insert(registered_endpoints, endpoint_or_error)
  end
  local registered_fluids = {}
  for _, input in ipairs(spec.fluid_inputs or {}) do
    local entity = resolve_entity({
      unit_number = input.unit_number,
      surface = spec.surface,
      force = spec.force,
      name = input.entity_name,
      position = input.position
    }, "storage-tank")
    if entity == nil and table_to_position(input.position) ~= nil then
      entity = surface.find_entity(
        tostring(input.entity_name or "storage-tank"),
        table_to_position(input.position)
      )
    end
    local fluid = tostring(input.fluid or "")
    local rate = tonumber(input.rate_per_minute)
    if entity == nil or not entity.valid or
      entity.force.name ~= force.name or entity.surface.name ~= surface.name or
      prototypes.fluid[fluid] == nil or rate == nil or rate <= 0 then
      return {ok = false, error = "fluid contract is invalid for " .. fluid}
    end
    local ok_endpoint, endpoint_or_error = mission_api.store_fluid_endpoint(
      entity,
      fluid,
      rate,
      tonumber(spec.player_index) or 1,
      tostring(input.endpoint_id or "")
    )
    if not ok_endpoint then
      return {ok = false, error = endpoint_or_error}
    end
    table.insert(registered_fluids, endpoint_or_error)
  end
  return {
    ok = true,
    supply_unit_number = registered_supplies[1],
    supply_unit_numbers = registered_supplies,
    input_ids = registered,
    input_endpoints = registered_endpoints,
    fluid_endpoints = registered_fluids
  }
end

mission_api.bridge_register_sources = mission_api.register_sources

