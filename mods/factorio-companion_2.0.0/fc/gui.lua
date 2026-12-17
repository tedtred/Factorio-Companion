local _ENV = require("fc.runtime_environment")

function ensure_gui_toggle(player)
  if player.gui.top[GUI_TOGGLE] == nil then
    player.gui.top.add({
      type = "button",
      name = GUI_TOGGLE,
      caption = "FC",
      tooltip = "Open Factorio Companion"
    })
  end
end

local GUI_STATUS = "fc_status_label"
local GUI_OFFLINE = "fc_offline_label"
local GUI_TABS = "fc_tabs"
local GUI_TAB_CONVERSATION = "fc_tab_conversation"
local GUI_CONVERSATION = "fc_conversation_scroll"
local GUI_TAB_PLANS = "fc_tab_plans"
local GUI_PLAN_LIST = "fc_plan_list"
local GUI_ENDPOINT_LIST = "fc_endpoint_list"
local GUI_FLUID_ENDPOINT_LIST = "fc_fluid_endpoint_list"
local GUI_TAB_MISSIONS = "fc_tab_missions"
local GUI_TAB_WORKERS = "fc_tab_workers"
local GUI_TAB_ALERTS = "fc_tab_alerts"

-- The panel refreshes every couple of seconds while it is open. Each tab is
-- split into a "fill" function that redraws only the read-only content and a
-- builder that runs once, so a refresh never destroys a field the player is
-- typing in, the selected tab, or the place the window was dragged to.

local function fill_conversation(scroll, player)
  scroll.clear()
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
  local last = turns[#turns]
  local signature = tostring(#turns) .. ":" ..
    string.sub(tostring(last and last.content or ""), 1, 80)
  if (scroll.tags or {}).signature ~= signature then
    scroll.tags = {signature = signature}
    scroll.scroll_to_bottom()
  end
end

function add_conversation_tab(pane, player)
  local tab = pane.add({type = "tab", caption = "Conversation"})
  local content = pane.add({
    type = "flow",
    name = GUI_TAB_CONVERSATION,
    direction = "vertical"
  })
  local scroll = content.add({type = "scroll-pane", name = GUI_CONVERSATION})
  scroll.style.minimal_width = 520
  scroll.style.maximal_height = 180
  fill_conversation(scroll, player)
  local input_flow = content.add({type = "flow", direction = "horizontal"})
  local input = input_flow.add({type = "textfield", name = GUI_INPUT, text = ""})
  input.style.minimal_width = 440
  input_flow.add({type = "button", name = GUI_SEND, caption = "Send"})
  pane.add_tab(tab, content)
end

local function fill_plan_list(content, player)
  content.clear()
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
  if count == 0 then
    content.add({type = "label", caption = "No plans yet."})
  end
end

local function fill_endpoint_list(content, player)
  content.clear()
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
end

local function fill_fluid_endpoint_list(content, player)
  content.clear()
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
end

function add_plans_tab(pane, player)
  local tab = pane.add({type = "tab", caption = "Plans"})
  local content = pane.add({type = "scroll-pane", name = GUI_TAB_PLANS})
  content.style.minimal_width = 520
  content.style.maximal_height = 240
  fill_plan_list(
    content.add({type = "flow", name = GUI_PLAN_LIST, direction = "vertical"}),
    player
  )
  content.add({type = "line"})
  content.add({type = "label", caption = "Production inputs"})
  fill_endpoint_list(
    content.add({
      type = "flow",
      name = GUI_ENDPOINT_LIST,
      direction = "vertical"
    }),
    player
  )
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
  fill_fluid_endpoint_list(
    content.add({
      type = "flow",
      name = GUI_FLUID_ENDPOINT_LIST,
      direction = "vertical"
    }),
    player
  )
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

mission_api.fill_tab = function(content, player)
  -- Keep an architecture the player picked but has not applied yet.
  local picked = {}
  for _, child in pairs(content.children) do
    for _, control in pairs(child.type == "flow" and child.children or {}) do
      if control.type == "drop-down" and
        control.selected_index ~= (control.tags or {}).shown then
        picked[control.name] = control.selected_index
      end
    end
  end
  content.clear()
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
        architecture_select.tags = {
          shown = architecture_select.selected_index
        }
        local kept = picked[architecture_select.name]
        if kept ~= nil and kept >= 1 and kept <= #architecture_items then
          architecture_select.selected_index = kept
        end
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
end

mission_api.add_tab = function(pane, player)
  local tab = pane.add({type = "tab", caption = "Missions"})
  local content = pane.add({type = "scroll-pane", name = GUI_TAB_MISSIONS})
  content.style.minimal_width = 520
  content.style.maximal_height = 260
  mission_api.fill_tab(content, player)
  pane.add_tab(tab, content)
end

local function fill_workers(content, player)
  content.clear()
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
end

function add_workers_tab(pane, player)
  local tab = pane.add({type = "tab", caption = "Workers"})
  local content = pane.add({type = "scroll-pane", name = GUI_TAB_WORKERS})
  content.style.minimal_width = 520
  content.style.maximal_height = 220
  fill_workers(content, player)
  pane.add_tab(tab, content)
end

local function fill_alerts(content, player)
  content.clear()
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
end

function add_alerts_tab(pane, player)
  local tab = pane.add({type = "tab", caption = "Alerts"})
  local content = pane.add({type = "scroll-pane", name = GUI_TAB_ALERTS})
  content.style.minimal_width = 520
  content.style.maximal_height = 220
  fill_alerts(content, player)
  pane.add_tab(tab, content)
end

local OFFLINE_TEXT =
  "The companion service is not connected. Press Setup for help."

-- Redraws the open panel without rebuilding it. Returns false when the frame
-- was built by an older version of the mod and has to be rebuilt once.
local function update_companion_gui(frame, player)
  local status = frame[GUI_STATUS]
  local offline = frame[GUI_OFFLINE]
  local pane = frame[GUI_TABS]
  if status == nil or offline == nil or pane == nil then
    return false
  end
  local conversation = pane[GUI_TAB_CONVERSATION]
  local plans = pane[GUI_TAB_PLANS]
  local missions = pane[GUI_TAB_MISSIONS]
  local workers = pane[GUI_TAB_WORKERS]
  local alerts = pane[GUI_TAB_ALERTS]
  if conversation == nil or conversation[GUI_CONVERSATION] == nil or
    plans == nil or plans[GUI_PLAN_LIST] == nil or
    plans[GUI_ENDPOINT_LIST] == nil or
    plans[GUI_FLUID_ENDPOINT_LIST] == nil or
    missions == nil or workers == nil or alerts == nil then
    return false
  end
  status.caption = status_text()
  offline.visible = not service_recently_seen()
  fill_conversation(conversation[GUI_CONVERSATION], player)
  fill_plan_list(plans[GUI_PLAN_LIST], player)
  fill_endpoint_list(plans[GUI_ENDPOINT_LIST], player)
  fill_fluid_endpoint_list(plans[GUI_FLUID_ENDPOINT_LIST], player)
  mission_api.fill_tab(missions, player)
  fill_workers(workers, player)
  fill_alerts(alerts, player)
  return true
end

refresh_companion_gui = function(player)
  local existing = player.gui.screen[GUI_FRAME]
  if existing ~= nil then
    if update_companion_gui(existing, player) then
      ensure_storage().gui_open[tostring(player.index)] = true
      return
    end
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
  title.style.minimal_width = 360
  titlebar.add({
    type = "button",
    name = GUI_SETUP_OPEN,
    caption = "Setup",
    tooltip = "Connection status and model API key"
  })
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
  frame.add({type = "label", name = GUI_STATUS, caption = status_text()})
  local offline = frame.add({
    type = "label",
    name = GUI_OFFLINE,
    caption = OFFLINE_TEXT
  })
  offline.visible = not service_recently_seen()
  local pane = frame.add({type = "tabbed-pane", name = GUI_TABS})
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

function send_gui_order(player)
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
      input.text = ""
      refresh_companion_gui(player)
      if input.valid then
        input.focus()
      end
    end
  end
end

function find_gui_element(element, name)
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

function handle_gui_click(event)
  local element = event.element
  if element == nil or not element.valid then
    return
  end
  local player = find_player(event.player_index)
  if player == nil then
    return
  end
  if handle_setup_click(player, element) then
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

function handle_gui_confirmed(event)
  if event.element == nil or not event.element.valid then
    return
  end
  local player = find_player(event.player_index)
  if player == nil then
    return
  end
  if handle_setup_confirmed(player, event.element) then
    return
  end
  if event.element.name == GUI_INPUT then
    send_gui_order(player)
  end
end

function register_command(name, help, handler)
  pcall(commands.remove_command, name)
  commands.add_command(name, help, handler)
end

function register_commands()
  register_command(COMMAND_NAME, "Factorio Companion. Usage: /fc, /fc <message>, /fc setup, /fc status, /fc diagnostics, /fc missions, /fc mission approve|cancel|status <id>, /fc mission architecture <auto|hybrid-rail|rail-city-block|main-bus> [id], /fc mission catalog [id], /fc bootstrap start [--clear-wrecks] [mission-id]|status|cancel, /fc plans, /fc tasks, /fc approve <id>, /fc preview <plan-id>, /fc cancel <execution-id>, /fc persona <style>, /fc input add|remove|list, /fc fluid add|remove|list, /fc supply add|remove|list, /fc worker status", handle_fc)
  register_command(BRIDGE_COMMAND_NAME, "Private Factorio Companion RCON bridge.", handle_bridge)
end

function tick_worker_movement()
  local state = ensure_storage()
  local visits = 0
  for worker_id in pairs(state.active_movers) do
    local record = state.workers[worker_id]
    if record == nil or record.destination == nil then
      state_repository.unindex_mover_id(worker_id)
    else
      visits = visits + 1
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
                unindex_worker_movement(record)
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
                unindex_worker_movement(record)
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
        unindex_worker_movement(record)
      end
    end
  end
  state_repository.increment("worker.tick_iterations", visits)
  state_repository.set_gauge(
    "worker.active_movers",
    #sorted_keys(state.active_movers)
  )
end

function handle_path_request_finished(event)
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

