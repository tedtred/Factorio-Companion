local _ENV = require("fc.runtime_environment")

-- In-game setup window: shows whether the companion service is connected and
-- lets an administrator hand it a model API key. The key is held only until
-- the service collects it over RCON; the service saves it on the host. Durable
-- events are journaled, so the key never rides in one.

GUI_SETUP_OPEN = "fc_setup_open"
GUI_SETUP_FRAME = "fc_setup_frame"
GUI_SETUP_CLOSE = "fc_setup_close"
GUI_SETUP_PROVIDER = "fc_setup_provider"
GUI_SETUP_KEY = "fc_setup_key"
GUI_SETUP_SAVE = "fc_setup_save"
SERVICE_SEEN_TICKS = 600

local providers = {
  {id = "claude", caption = "Claude (Anthropic key)"},
  {id = "openai", caption = "OpenAI key"},
  {id = "none", caption = "No model (built-in rules only)"}
}

local reasoner_names = {
  claude = "Claude",
  anthropic = "Claude",
  openai = "OpenAI",
  responses = "OpenAI"
}

function service_recently_seen()
  local last = ensure_storage().last_service_tick
  return last ~= nil and game.tick - last <= SERVICE_SEEN_TICKS
end

function service_status_text()
  if not service_recently_seen() then
    return "Companion service: not connected. Run start.bat (or " ..
      "factorio-companion) on the computer that hosts this game."
  end
  local record = ensure_storage().service_setup or {}
  local status = record.status
  if type(status) ~= "table" then
    return "Companion service: connected."
  end
  local name = reasoner_names[tostring(status.reasoner or "")]
  if name == nil then
    return "Companion service: connected. Model: none, built-in rules only."
  end
  if status.key_configured ~= true then
    return "Companion service: connected. Model: " .. name ..
      ", but no API key is set."
  end
  return "Companion service: connected. Model: " .. name .. "."
end

local function add_wrapped_label(parent, caption)
  local label = parent.add({type = "label", caption = caption})
  label.style.single_line = false
  label.style.maximal_width = 420
  return label
end

function open_setup_gui(player)
  local existing = player.gui.screen[GUI_SETUP_FRAME]
  if existing ~= nil then
    existing.destroy()
  end
  local frame = player.gui.screen.add({
    type = "frame",
    name = GUI_SETUP_FRAME,
    direction = "vertical"
  })
  frame.auto_center = true
  local titlebar = frame.add({type = "flow", direction = "horizontal"})
  titlebar.drag_target = frame
  local title = titlebar.add({type = "label", caption = "Companion setup"})
  title.style.minimal_width = 380
  titlebar.add({
    type = "sprite-button",
    name = GUI_SETUP_CLOSE,
    sprite = "utility/close",
    tooltip = "Close"
  })
  add_wrapped_label(frame, service_status_text())
  frame.add({type = "line"})
  if not player.admin then
    add_wrapped_label(
      frame,
      "Only an administrator can change the model or its API key."
    )
    return
  end
  local captions = {}
  for _, provider in ipairs(providers) do
    table.insert(captions, provider.caption)
  end
  frame.add({type = "label", caption = "Model"})
  frame.add({
    type = "drop-down",
    name = GUI_SETUP_PROVIDER,
    items = captions,
    selected_index = 1
  })
  frame.add({type = "label", caption = "API key"})
  local key = frame.add({
    type = "textfield",
    name = GUI_SETUP_KEY,
    text = "",
    is_password = true
  })
  key.style.minimal_width = 420
  frame.add({type = "button", name = GUI_SETUP_SAVE, caption = "Save"})
  add_wrapped_label(
    frame,
    "The key goes to the companion service on the host computer and is " ..
      "saved there, not in this save file. Other players in a multiplayer " ..
      "game receive what you type here, so with players you do not trust, " ..
      "put the key in the service's config file instead."
  )
end

function toggle_setup_gui(player)
  local frame = player.gui.screen[GUI_SETUP_FRAME]
  if frame ~= nil then
    frame.destroy()
  else
    open_setup_gui(player)
  end
end

local function submit_setup(player)
  local frame = player.gui.screen[GUI_SETUP_FRAME]
  if frame == nil then
    return
  end
  if not player.admin then
    print_to_player(player, "Only an administrator can change the model key.")
    return
  end
  if not service_recently_seen() then
    print_to_player(
      player,
      "The companion service is not connected, so nothing was sent. " ..
        "Start it on the host computer, then press Save again."
    )
    return
  end
  local selector = frame[GUI_SETUP_PROVIDER]
  local field = frame[GUI_SETUP_KEY]
  local provider = providers[selector and selector.selected_index or 1] or
    providers[1]
  local key = field and trim(field.text) or ""
  if provider.id ~= "none" and key == "" then
    print_to_player(player, "Paste the API key first.")
    return
  end
  if provider.id == "none" then
    key = ""
  end
  local state = ensure_storage()
  local record = state.service_setup or {}
  record.pending = {
    provider = provider.id,
    api_key = key,
    player_index = player.index,
    tick = game.tick
  }
  state.service_setup = record
  if field ~= nil then
    field.text = ""
  end
  print_to_player(
    player,
    "Sent to the companion service. It will confirm here in a few seconds."
  )
end

-- Returns true when the click belonged to the setup window.
function handle_setup_click(player, element)
  if element.name == GUI_SETUP_OPEN then
    toggle_setup_gui(player)
    return true
  end
  if element.name == GUI_SETUP_CLOSE then
    local frame = player.gui.screen[GUI_SETUP_FRAME]
    if frame ~= nil then
      frame.destroy()
    end
    return true
  end
  if element.name == GUI_SETUP_SAVE then
    submit_setup(player)
    return true
  end
  return false
end

function handle_setup_confirmed(player, element)
  if element.name == GUI_SETUP_KEY then
    submit_setup(player)
    return true
  end
  return false
end

-- The service calls this every cycle. It reports which model it is using and
-- collects, exactly once, whatever an administrator submitted.
function bridge_service_setup(payload)
  local state = ensure_storage()
  state.last_service_tick = game.tick
  local record = state.service_setup or {}
  if type(payload.status) == "table" then
    record.status = {
      reasoner = tostring(payload.status.reasoner or ""),
      key_configured = payload.status.key_configured == true,
      tick = game.tick
    }
  end
  local pending = record.pending
  record.pending = nil
  state.service_setup = record
  return {ok = true, pending = pending}
end
