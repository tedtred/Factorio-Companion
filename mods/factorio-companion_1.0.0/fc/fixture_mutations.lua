local _ENV = require("fc.runtime_environment")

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

