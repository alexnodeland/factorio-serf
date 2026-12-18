-- What each agent is doing right now, for every player: a panel (state, task, latest thought) that floats where the
-- player drags it (first top left) or docks on the left, and a short state line over the agent's head. The orchestrator pushes state (API.status); jobs come from the queue.
-- "idle" only shows when the model is out of usage: otherwise an agent is thinking or doing something.
local agents = require("scripts.agents")
local jobs = require("scripts.jobs")
local link = require("scripts.link")

local panel = {}
local NAME = "factorio_serf_panel"
local TASKS = "factorio_serf_tasks"
local NOTE = "factorio_serf_note"
local NOTE_TEXT = NOTE .. "_text"   -- the note's text box (not "text", which on the frame reads its text attribute)

local C = {
  thinking = { 0.55, 0.75, 1 }, doing = { 0.5, 0.95, 0.5 }, warn = { 1, 0.65, 0.2 }, bad = { 1, 0.35, 0.3 },
  dim = { 0.7, 0.7, 0.7 }, thought = { 0.85, 0.85, 0.75 },
}

local VERB = {
  move = "walking", mine = "mining", craft = "crafting", place = "building", insert = "loading", take = "fetching",
  set_recipe = "setting a recipe", rotate = "rotating", research = "queuing research", wait = "waiting on a job",
  connect = "laying a line", follow = "following", come = "coming", fuel = "refueling", build_ghosts = "building",
  configure = "configuring", limit = "setting a limit", equip = "suiting up", pickup = "picking up",
}

local function hex(c) return string.format("%.2f,%.2f,%.2f", c[1] or c.r, c[2] or c.g, c[3] or c.b) end
local function color(c, s) return "[color=" .. hex(c) .. "]" .. s .. "[/color]" end

local function doing_words(a)
  local job = a.job and jobs.describe(a.job)
  if not job then return nil end
  local w = VERB[job.op] or job.op:gsub("_", " ")
  if job.walking_to then w = w .. " to " .. math.floor(job.walking_to[1]) .. "," .. math.floor(job.walking_to[2]) end
  local q = #(a.queue or {})
  if q > 0 then w = w .. " (+" .. q .. " queued)" end
  return w
end

-- Returns long text (panel), short text (over the head), color.
local function state_of(a)
  if not agents.alive(a) then return "dead, respawning", "respawning", C.bad end
  if not link.online(link.client_of(a)) or a.state == "offline" then
    return "offline: " .. (a.owner and (a.owner .. "'s serf app") or "the orchestrator") .. " isn't running", "offline", C.dim
  end
  local doing = doing_words(a)
  local secs = math.floor((game.tick - (a.state_since or game.tick)) / 60)
  local st, detail = a.state, a.state_detail or ""
  if st == "limit" then
    return "idle: out of Claude usage" .. (detail ~= "" and (" (" .. detail .. ")") or ""), "out of usage", C.bad
  elseif st == "paused" then
    return "paused: " .. detail, "paused", C.warn
  elseif st == "error" then
    return "retrying: " .. detail, "retrying", C.warn
  elseif st == "thinking" then
    -- the seconds come back apart, for the strip to show at its right edge (live test: "the seconds passed should be
    -- right justified", not pushed about by the dots)
    local dots = string.rep(".", 1 + math.floor(game.tick / 30) % 3)
    local t = "thinking" .. dots
    if doing then return doing .. "  +  " .. t, (doing:gsub(" %(.*", "")), C.doing, secs .. "s" end
    return t, t, C.thinking, secs .. "s"
  end
  if doing then return doing, doing:gsub(" %(.*", ""), C.doing end
  if st == "waiting" then
    return "waiting for orders" .. (a.owner and (" from " .. a.owner) or ""), "ready for orders", C.dim
  end
  return "deciding what's next", "...", C.thinking
end

local function update_overhead(a, short, c)
  if not agents.alive(a) then return end
  if not (a.state_tag and a.state_tag.valid) then
    a.state_tag = rendering.draw_text {
      text = short, surface = a.char.surface, target = { entity = a.char, offset = { 0, -3.15 } },
      color = c, scale = 0.85, alignment = "center", vertical_alignment = "middle", use_rich_text = false,
    }
  elseif a.state_tag.text ~= short then
    a.state_tag.text = short
    a.state_tag.color = c
  end
end

-- Only an agent that's here and has its app connected gets a card, a state over its head and the Teach shortcut:
-- with none, the mod shows nothing.
local function shown(a)
  return not a.away and link.online(link.client_of(a)) and a.state ~= "offline"
end

function panel.refresh()
  panel.refresh_tasks()
  storage.panel_hidden = storage.panel_hidden or {}
  local brand = storage.brand or { title = "Serfs" }
  local names = {}
  for name in pairs(storage.agents) do names[#names + 1] = name end
  table.sort(names)
  local cards = {}
  for _, name in ipairs(names) do
    local a = storage.agents[name]
    if not shown(a) then
      if a.state_tag and a.state_tag.valid then a.state_tag.destroy() end
      a.state_tag = nil
    else
      local _, short, c = state_of(a)
      update_overhead(a, short, c)
      cards[#cards + 1] = a
    end
  end
  for _, p in pairs(game.connected_players) do
    local ok, err = pcall(panel.draw_left, p, cards, brand)
    if not ok then panel.gui_error(p, err) end
  end
end

-- Where the main panel lives. It floats in gui.screen, where the player can drag it by its title bar, unless they
-- turned on the per-player setting that docks it on the left as before (gui.left, which Factorio pins to the left
-- edge). Its spot is kept per player in storage, so it survives the panel being destroyed (hidden, no serf shown,
-- docking) and saves. A player, 17 Dec: "its kinda in the way".
local DOCKED = "factorio-serf-panel-docked"

local function docked(p)
  local s = p.mod_settings and p.mod_settings[DOCKED]
  return s and s.value == true or false
end

-- The first spot: top left, where the docked panel sits, in pixels at the player's display scale.
local function first_spot(p)
  local s = p.display_scale or 1
  return { x = math.floor(10 * s), y = math.floor(60 * s) }
end

-- A spot with the window's top-left corner well inside the screen (after a resolution or scale change, a spot kept
-- from a bigger screen can be off it).
local function on_screen(p, loc)
  local r = p.display_resolution or { width = 1920, height = 1080 }
  local m = math.floor(60 * (p.display_scale or 1))
  local x = math.max(0, math.min(loc.x or 0, r.width - m))
  local y = math.max(0, math.min(loc.y or 0, r.height - m))
  return { x = math.floor(x), y = math.floor(y) }
end

local function spots()
  storage.panel_spot = storage.panel_spot or {}
  return storage.panel_spot
end

-- The Tasks and note windows' spots, per window and per player: each opens centred the first time, then where that
-- player last left it (closed and reopened, or a new note replacing the last), instead of re-centring every time.
local WINDOWS = { [TASKS] = true, [NOTE] = true }

local function window_spots(name)
  storage.window_spot = storage.window_spot or {}
  storage.window_spot[name] = storage.window_spot[name] or {}
  return storage.window_spot[name]
end

-- Put a just-opened Tasks or note window where the player left it (pulled on screen), or centred the first time.
local function place_window(p, f)
  local spot = window_spots(f.name)[p.index]
  if spot then f.location = on_screen(p, spot) else f.auto_center = true end
end

-- Sizes. Factorio has no drag-to-resize for mod windows, so each window has smaller and bigger buttons in its title
-- bar that step through three sizes, today's in the middle and the default. The size is what the player reads: the
-- panel's order text width, the Tasks window's height and line width, the note's text box. Kept per window and per
-- player in storage (an index into these lists; none means today's), so it survives the window being destroyed and
-- saves. /crew-panel reset forgets it.
local SIZES = {
  [NAME] = { { order = 330 }, { order = 420 }, { order = 560 } },
  [TASKS] = { { height = 400, line = 360 }, { height = 560, line = 460 }, { height = 760, line = 620 } },
  [NOTE] = { { width = 360, height = 240 }, { width = 480, height = 320 }, { width = 680, height = 480 } },
}
local TODAY = 2

local function size_index(p, name)
  local kept = storage.window_size and storage.window_size[name]
  return kept and kept[p.index] or TODAY
end

local function size_of(p, name) return SIZES[name][size_index(p, name)] end

-- The size buttons, named <window>_smaller and <window>_bigger.
local SIZE_BUTTONS = {}
for name in pairs(SIZES) do
  SIZE_BUTTONS[name .. "_smaller"] = { name, -1 }
  SIZE_BUTTONS[name .. "_bigger"] = { name, 1 }
end

local function size_buttons(bar, name)
  bar.add { type = "button", name = name .. "_smaller", caption = "-", style = "frame_action_button",
    tooltip = { "factorio-serf-gui.smaller" } }
  bar.add { type = "button", name = name .. "_bigger", caption = "+", style = "frame_action_button",
    tooltip = { "factorio-serf-gui.bigger" } }
end

-- Minimised: the main panel collapsed to its title bar and one summary line ("2 serfs: 1 busy, 1 needs you"), with
-- no serf strips and no Tasks button. Per player in storage, so it survives the panel being destroyed (hidden, no serf
-- shown, docking) and saves; /crew-panel reset expands it. A player, 17 Dec: "it needs a minimise button", "and a
-- maximise thing too", "like to bring it back up": one button that flips between the two.
local MINIMISE = NAME .. "_minimise"

local function minimised(p)
  return storage.panel_min ~= nil and storage.panel_min[p.index] == true
end

-- The minimised panel's one line: how many serfs are shown, how many run an order, and how many need the player.
local function summary_of(cards)
  local n, busy, needs = #cards, 0, 0
  for _, a in ipairs(cards) do
    local now = a.board and a.board.now
    if now and now.needs then needs = needs + 1
    elseif now then busy = busy + 1 end
  end
  local parts = {}
  if busy > 0 then parts[#parts + 1] = busy .. " busy" end
  if needs > 0 then parts[#parts + 1] = color(C.thinking, needs .. " needs you") end
  return n .. (n == 1 and " serf" or " serfs") .. (#parts > 0 and (": " .. table.concat(parts, ", ")) or "")
end

-- The main panel's title bar: the title, a grip, the size buttons and the minimise button. Floating, the title, grip
-- and bar drag the panel; docked (gui.left can't be dragged) the bar only holds the title and the buttons.
local function title_bar(f, brand, dock, min)
  local bar = f.add { type = "flow", name = "titlebar", direction = "horizontal" }
  local t = bar.add { type = "label", name = "title", caption = brand.title, style = "frame_title" }
  local grip = bar.add { type = "empty-widget", name = "grip", style = not dock and "draggable_space_header" or nil }
  grip.style.horizontally_stretchable = true
  grip.style.height = 24
  grip.style.minimal_width = 24
  if not dock then
    bar.drag_target = f
    t.drag_target = f
    grip.drag_target = f
  end
  size_buttons(bar, NAME)
  bar.add { type = "button", name = MINIMISE, caption = min and "^" or "_", style = "frame_action_button",
    tooltip = { min and "factorio-serf-gui.restore" or "factorio-serf-gui.minimise" } }
end

function panel.draw_left(p, cards, brand)
  do
    local on = #cards > 0
    if p.is_shortcut_available("factorio-serf-teach") ~= on then p.set_shortcut_available("factorio-serf-teach", on) end
    local dock = docked(p)
    local where = dock and p.gui.left or p.gui.screen
    -- the panel in the other place (the 0.4.7 one in gui.left, or the setting just changed) goes
    local other = (dock and p.gui.screen or p.gui.left)[NAME]
    if other then other.destroy() end
    local f = where[NAME]
    if #cards == 0 or storage.panel_hidden[p.index] then
      if f then f.destroy() end
    else
      local min = minimised(p)
      -- a panel of an older shape (no body, no title bar, no size or minimise buttons), or minimised or expanded when
      -- the player wants the other, is drawn again (at the spot kept for it)
      if f and not (f.titlebar and f.titlebar[MINIMISE] and f.titlebar[NAME .. "_bigger"]
          and (min and f.summary or (not min and f.body))) then
        f.destroy() f = nil
      end
      if not f then
        f = where.add { type = "frame", name = NAME, direction = "vertical" }
        title_bar(f, brand, dock, min)
        if not dock then f.location = on_screen(p, spots()[p.index] or first_spot(p)) end
        if min then
          f.add { type = "label", name = "summary", caption = "" }
        else
          f.add { type = "flow", name = "body", direction = "vertical" }
          f.add { type = "button", name = TASKS .. "_open", caption = "Tasks (Ctrl+Shift+J)",
            tooltip = "What your serf is doing: its plan's steps and its queue" }
        end
      end
      f.titlebar.title.caption = brand.title
      local width = size_of(p, NAME).order
      f.style.maximal_width = width + 20  -- never narrower than the order text
      if min then
        local caption = summary_of(cards)
        if f.summary.caption ~= caption then f.summary.caption = caption end
      else
        local body = f.body
        body.clear()
        for i, a in ipairs(cards) do
          if i > 1 then body.add { type = "line" } end
          panel.draw_strip(body, a, width)
        end
      end
    end
  end
end

-- The game says one of the player's screen windows moved (the player dragged it). Keep the panel's new spot. Other
-- mods' windows and elements already gone are none of ours.
function panel.on_moved(e)
  local el = e.element
  if not (el and el.valid) then return end
  local name = el.name
  if name ~= NAME and not WINDOWS[name] then return end
  local p = game.get_player(e.player_index)
  if not (p and p.gui.screen[name] == el) then return end
  local l = el.location
  if not l then return end
  local kept = name == NAME and spots() or window_spots(name)
  kept[p.index] = { x = l.x, y = l.y }
end

-- The player's resolution or display scale changed: pull the open panel, Tasks and note windows back on screen. A
-- closed one is put on screen when it next opens.
function panel.on_display_changed(e)
  local p = game.get_player(e.player_index)
  if not p then return end
  local ok, err = pcall(function()
    for _, name in ipairs({ NAME, TASKS, NOTE }) do
      local f = p.gui.screen[name]
      local l = f and f.location
      if l then
        local c = on_screen(p, l)
        if c.x ~= l.x or c.y ~= l.y then
          f.location = c
          if name == NAME then spots()[p.index] = c
          elseif window_spots(name)[p.index] then window_spots(name)[p.index] = c end
        end
      end
    end
  end)
  if not ok then panel.gui_error(p, err) end
end

-- The docked setting changed: the next draw puts the panel where the setting says, now.
function panel.on_setting_changed(e)
  if e.setting ~= DOCKED or not e.player_index then return end
  panel.refresh()
end

-- The always-on strip for one serf (mockup C): name and state, the step it's on with a progress bar, its order, and
-- how many orders wait, need the player or failed lately. From the board its app sends (API.board).
function panel.draw_strip(parent, a, width)
  width = width or SIZES[NAME][TODAY].order
  local long, _, c, clock = state_of(a)
  local b = a.board or {}
  local now, plan = b.now, b.plan
  local steps = (now and plan and plan.order == now.id and plan.steps) or {}
  local done, cur = 0, nil
  for i, st in ipairs(steps) do
    if st.state == "ok" then done = done + 1 end
    if not cur and (st.state == "run" or st.state == "fail") then cur = i end
  end
  local top = parent.add { type = "flow", direction = "horizontal" }
  top.style.horizontal_spacing = 8
  top.style.minimal_width = width - 40  -- as wide as the progress bar, so what sits at the right edge stays put
  top.add { type = "label", caption = color(a.color, "[font=default-bold]" .. a.name .. "[/font]") }
  local st = top.add { type = "label", caption = color(c, long) }
  st.style.maximal_width = width - 130
  local right = {}
  if #steps > 0 then right[#right + 1] = "step " .. (cur or done) .. " of " .. #steps end
  if clock then right[#right + 1] = clock end
  if #right > 0 then
    local pad = top.add { type = "label", caption = "" }
    pad.style.horizontally_stretchable = true
    top.add { type = "label", caption = "[font=default-small]" .. color(C.dim, table.concat(right, "   ")) .. "[/font]" }
  end
  if #steps > 0 then
    local bar = parent.add { type = "progressbar", value = done / #steps }
    bar.style.horizontally_stretchable = true
    bar.style.minimal_width = width - 40
  end
  if now then
    local l = parent.add { type = "label", caption = "[font=default-small]#" .. tostring(now.id) .. " " .. tostring(now.text or "") .. "[/font]" }
    l.style.single_line = false
    l.style.maximal_width = width
  end
  local failed = 0
  for _, o in ipairs(b.recent or {}) do if o.status == "failed" then failed = failed + 1 end end
  local chips = {}
  if #(b.queue or {}) > 0 then chips[#chips + 1] = color(C.dim, #b.queue .. " queued") end
  if now and now.needs then chips[#chips + 1] = color(C.thinking, "needs you") end
  if failed > 0 then chips[#chips + 1] = color(C.bad, failed .. " failed lately") end
  if #chips > 0 then parent.add { type = "label", caption = "[font=default-small]" .. table.concat(chips, "   ") .. "[/font]" } end
end

-- Serf tasks: a window (open it with Ctrl+Shift+J, the panel's Tasks button or /serf tasks) with each serf's order and
-- the steps of its plan (done, now, failed, to do), its queue and what finished lately. The serf's app sends this
-- (API.board); the window is rebuilt when that changes, and every 5 s for the clock. Live test: "It's unclear to me
-- the queue of actions that the agent is taking, I want to see the full list".
local MARK = { ok = { "done", { 0.5, 0.95, 0.5 } }, run = { "now", { 1, 0.85, 0.3 } }, fail = { "failed", { 1, 0.4, 0.35 } },
  todo = { "", { 0.7, 0.7, 0.7 } } }

local function mins(secs)
  secs = math.max(0, math.floor(secs))
  if secs < 60 then return secs .. "s" end
  return math.floor(secs / 60) .. "m " .. (secs % 60) .. "s"
end

local LINE = SIZES[TASKS][TODAY].line  -- the line width of the Tasks window being filled (fill_tasks sets it)

local function add_line(parent, text, font)
  local l = parent.add { type = "label", caption = font and ("[font=" .. font .. "]" .. text .. "[/font]") or text }
  l.style.single_line = false
  l.style.maximal_width = LINE
  return l
end

local function fill_tasks(box, line)
  LINE = line or SIZES[TASKS][TODAY].line
  box.clear()
  local names = {}
  for name in pairs(storage.agents) do names[#names + 1] = name end
  table.sort(names)
  local any = false
  for _, name in ipairs(names) do
    local a = storage.agents[name]
    if shown(a) then
      any = true
      local b = a.board or {}
      local long, _, c, clock = state_of(a)
      add_line(box, color(a.color, "[font=default-bold]" .. name .. "[/font]") .. "  " .. color(c, long)
        .. (clock and color(C.dim, "  " .. clock) or ""))
      local now = b.now
      if now then
        local secs = (now.secs or 0) + (game.tick - (a.board_tick or game.tick)) / 60
        add_line(box, "[font=default-bold]Now:[/font] #" .. tostring(now.id) .. " " .. tostring(now.text or "")
          .. color(C.dim, "  (" .. tostring(now.status or "") .. ", " .. mins(secs) .. ")"))
      else
        add_line(box, color(C.dim, "No order running."))
      end
      local plan = b.plan
      if now and plan and plan.order == now.id then
        if plan.goal and plan.goal ~= "" then add_line(box, "[font=default-bold]Plan:[/font] " .. tostring(plan.goal)) end
        for i, st in ipairs(plan.steps or {}) do
          local m = MARK[st.state or "todo"] or MARK.todo
          local tag = m[1] ~= "" and (color(m[2], "[" .. m[1] .. "]") .. " ") or ""
          add_line(box, "   " .. i .. ". " .. tag .. color(st.state == "todo" and C.dim or { 1, 1, 1 }, tostring(st.text or "")),
            "default-small")
        end
      elseif now and b.thinking then
        add_line(box, color(C.thinking, "Planning it..."))
      end
      local q = b.queue or {}
      add_line(box, "[font=default-bold]Queue:[/font] " .. (#q == 0 and color(C.dim, "empty") or ""))
      for _, o in ipairs(q) do
        add_line(box, "   #" .. tostring(o.id) .. " " .. tostring(o.text or "") .. color(C.dim, "  (" .. tostring(o.by or "")
          .. ((o.notes or 0) > 0 and (", +" .. o.notes .. " notes") or "") .. ")"), "default-small")
      end
      local r = b.recent or {}
      if #r > 0 then
        add_line(box, "[font=default-bold]Recent:[/font]")
        for _, o in ipairs(r) do
          local col = o.status == "done" and MARK.ok[2] or (o.status == "failed" and MARK.fail[2] or C.dim)
          add_line(box, "   #" .. tostring(o.id) .. " " .. color(col, tostring(o.status or "")) .. "  " .. tostring(o.text or ""),
            "default-small")
        end
      end
      box.add { type = "line" }
    end
  end
  if not any then add_line(box, color(C.dim, "No serf is connected.")) end
end

local function open_tasks(p)
  local f = p.gui.screen[TASKS]
  if f then return f end
  local size = size_of(p, TASKS)
  f = p.gui.screen.add { type = "frame", name = TASKS, direction = "vertical" }
  f.style.maximal_width = size.line + 40
  local bar = f.add { type = "flow", direction = "horizontal" }
  local title = bar.add { type = "label", caption = "[font=default-bold]Serf tasks[/font]" }
  title.drag_target = f
  local pad = bar.add { type = "label", caption = "" }  -- pushes the button right, and drags the window too
  pad.style.horizontally_stretchable = true
  pad.drag_target = f
  size_buttons(bar, TASKS)
  bar.add { type = "button", name = TASKS .. "_close", caption = "Close", tooltip = "Ctrl+Shift+J opens it again" }
  local sp = f.add { type = "scroll-pane", name = "scroll" }
  sp.style.maximal_height = size.height
  sp.add { type = "flow", name = "box", direction = "vertical" }
  place_window(p, f)
  return f
end

function panel.refresh_tasks(force)
  storage.tasks_open = storage.tasks_open or {}
  local newest = 0
  for _, a in pairs(storage.agents) do newest = math.max(newest, a.board_tick or 0) end
  for idx in pairs(storage.tasks_open) do
    local p = game.get_player(idx)
    local f = p and p.connected and p.gui.screen[TASKS]
    if not f then
      storage.tasks_open[idx] = nil
    elseif force or (storage.tasks_drawn or {})[idx] ~= newest or game.tick % 300 == 0 then
      local ok, err = pcall(fill_tasks, f.scroll.box, size_of(p, TASKS).line)
      if not ok then panel.gui_error(p, err) end
      storage.tasks_drawn = storage.tasks_drawn or {}
      storage.tasks_drawn[idx] = newest
    end
  end
end

function panel.toggle_tasks(player)
  storage.tasks_open = storage.tasks_open or {}
  local f = player.gui.screen[TASKS]
  if f then
    f.destroy()
    storage.tasks_open[player.index] = nil
    return
  end
  local ok, err = pcall(open_tasks, player)
  if not ok then return panel.gui_error(player, err) end
  storage.tasks_open[player.index] = true
  panel.refresh_tasks(true)
end

-- A GUI mistake (this code can't run on the headless test servers) shows once in chat instead of stopping the game.
function panel.gui_error(player, err)
  storage.gui_errors = storage.gui_errors or {}
  local key = tostring(err):sub(1, 200)
  if storage.gui_errors[key] then return end
  storage.gui_errors[key] = true
  if player and player.valid then player.print("[serf] window error (tell the developer): " .. key, { color = { 1, 0.4, 0.3 } }) end
end

function panel.on_click(e)
  local el = e.element
  if not (el and el.valid) then return end
  local p = game.get_player(e.player_index)
  -- Read the name once: toggle_tasks can destroy the clicked button (it lives in the tasks window), and touching
  -- el afterwards is a fatal "LuaGuiElement was invalid" error that ends a multiplayer game.
  local name = el.name
  if name == TASKS .. "_close" or name == TASKS .. "_open" then panel.toggle_tasks(p) return end
  local sb = SIZE_BUTTONS[name]
  if sb then panel.resize(p, sb[1], sb[2]) return end
  if name == MINIMISE then panel.minimise(p) return end
  if name == NOTE .. "_close" and p.gui.screen[NOTE] then p.gui.screen[NOTE].destroy() end
end

-- Give an open Tasks or note window the player's size for it now (the main panel takes it on its next draw).
local function apply_size(p, name)
  local f = p.gui.screen[name]
  if not f then return end
  local size = size_of(p, name)
  if name == TASKS then
    f.style.maximal_width = size.line + 40
    f.scroll.style.maximal_height = size.height
    fill_tasks(f.scroll.box, size.line)
  elseif name == NOTE then
    -- The text box's name isn't "text": on the frame, f.text is the frame's own text attribute (only textfields and
    -- text boxes have one), and reading it is a runtime error, not a child lookup.
    local box = f[NOTE_TEXT]
    if box then
      box.style.width = size.width
      box.style.height = size.height
    end
  end
end

-- A size button: one step smaller or bigger for this player's window; past either end nothing changes.
function panel.resize(p, name, step)
  local i = math.max(1, math.min(#SIZES[name], size_index(p, name) + step))
  if i == size_index(p, name) then return end
  storage.window_size = storage.window_size or {}
  storage.window_size[name] = storage.window_size[name] or {}
  storage.window_size[name][p.index] = i ~= TODAY and i or nil
  if name == NAME then return panel.refresh() end
  local ok, err = pcall(apply_size, p, name)
  if not ok then panel.gui_error(p, err) end
end

-- A window with something the serf looked up for this player (its in-game wiki): a title and text they can scroll,
-- select and copy (a read-only text box). A new note replaces the last one. The user, 30 Oct: a wiki that answers
-- in a window, not in the chat.
function panel.show_note(p, title, text)
  if p.gui.screen[NOTE] then p.gui.screen[NOTE].destroy() end
  local f = p.gui.screen.add { type = "frame", name = NOTE, direction = "vertical" }
  local bar = f.add { type = "flow", direction = "horizontal" }
  local t = bar.add { type = "label", caption = "[font=default-bold]" .. title .. "[/font]" }
  t.drag_target = f
  local pad = bar.add { type = "label", caption = "" }
  pad.style.horizontally_stretchable = true
  pad.drag_target = f
  size_buttons(bar, NOTE)
  bar.add { type = "button", name = NOTE .. "_close", caption = "Close" }
  local box = f.add { type = "text-box", name = NOTE_TEXT, text = text }
  box.read_only = true
  box.word_wrap = true
  local size = size_of(p, NOTE)
  box.style.width = size.width
  box.style.height = size.height
  place_window(p, f)
end

-- The minimise button: collapse the main panel to its title bar and summary line where it stands, or bring it back
-- up (at the spot it was dragged to, at its size). Only this player's panel changes.
function panel.minimise(p)
  storage.panel_min = storage.panel_min or {}
  storage.panel_min[p.index] = not minimised(p) or nil
  panel.refresh()
end

function panel.toggle(player)
  storage.panel_hidden = storage.panel_hidden or {}
  storage.panel_hidden[player.index] = not storage.panel_hidden[player.index]
  panel.refresh()
end

-- /crew-panel [hide|show|reset]: no argument shows or hides it as before; reset puts it back at its first spot and
-- size and shows it, and sends the Tasks and note windows back to centred at today's sizes (an open one now, a closed
-- one when it next opens).
function panel.command(player, param)
  storage.panel_hidden = storage.panel_hidden or {}
  local arg = tostring(param or ""):lower():gsub("^%s+", ""):gsub("%s+$", "")
  if arg == "" then return panel.toggle(player) end
  if arg == "hide" then
    storage.panel_hidden[player.index] = true
  elseif arg == "show" then
    storage.panel_hidden[player.index] = nil
  elseif arg == "reset" then
    storage.panel_hidden[player.index] = nil
    if storage.panel_min then storage.panel_min[player.index] = nil end
    spots()[player.index] = nil
    local f = player.gui.screen[NAME]
    if f then f.destroy() end
    for name in pairs(SIZES) do
      if storage.window_size and storage.window_size[name] then storage.window_size[name][player.index] = nil end
    end
    for name in pairs(WINDOWS) do
      window_spots(name)[player.index] = nil
      local w = player.gui.screen[name]
      if w then
        w.auto_center = true
        local ok, err = pcall(apply_size, player, name)
        if not ok then panel.gui_error(player, err) end
      end
    end
  else
    player.print("[serf] /crew-panel shows or hides the serf panel. /crew-panel hide, /crew-panel show, or "
      .. "/crew-panel reset to put it back where it first appeared at its first size (and the Tasks and note windows "
      .. "back in the middle at their first sizes).")
    return
  end
  panel.refresh()
end

return panel
