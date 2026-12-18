-- Off-game smoke test of the serf mod's GUI (scripts/panel.lua: the serf panel, floating or docked on the left, the
-- Serf tasks window and the note window, with their size buttons).
-- GUI code can't run on the headless test servers (no players), so this runs it in plain Lua against stand-in GUI
-- elements that enforce the rules most likely to break in game: known element types, style properties that only
-- some elements have, drag targets, progressbar values. Any error, or a "window error" the panel prints, fails.
--
--     lua5.4 tests/gui_smoke.lua        (from the repo root)
package.path = "mod/factorio-serf/?.lua;" .. package.path

local FAILS = 0
local function check(name, cond, info)
  print((cond and "ok   " or "FAIL ") .. name .. ((not cond and info) and ("  (" .. tostring(info) .. ")") or ""))
  if not cond then FAILS = FAILS + 1 end
end

-- stand-in GUI elements -------------------------------------------------------------------------------------------
local TYPES = { frame = true, flow = true, label = true, button = true, ["sprite-button"] = true, line = true,
  ["scroll-pane"] = true, progressbar = true, ["empty-widget"] = true, textfield = true, table = true,
  checkbox = true, ["drop-down"] = true, ["text-box"] = true }
local STYLE_ONLY = {  -- style property -> element types that have it (Factorio errors on the others)
  horizontal_spacing = { flow = true, table = true }, vertical_spacing = { flow = true, table = true },
  single_line = { label = true },
}
local DRAG_FROM = { flow = true, label = true, frame = true, ["empty-widget"] = true }
-- Attributes only some element types have. In Factorio an attribute wins over a child of the same name, and reading
-- or writing one an element doesn't support is a runtime error, so frame.text never finds a child named "text".
local ATTR_ONLY = { text = { textfield = true, ["text-box"] = true } }

local function new_style(kind)
  return setmetatable({}, { __newindex = function(t, k, v)
    local only = STYLE_ONLY[k]
    if only and not only[kind] then error("style." .. k .. " doesn't exist on a " .. kind, 2) end
    rawset(t, k, v)
  end })
end

local Element = {}
local function new_element(spec, parent, root)
  if not TYPES[spec.type] then error("unknown element type " .. tostring(spec.type), 3) end
  if spec.type == "progressbar" and spec.value and (spec.value < 0 or spec.value > 1) then
    error("progressbar value out of range: " .. spec.value, 3)
  end
  local e = { type = spec.type, name = spec.name, caption = spec.caption, value = spec.value, tooltip = spec.tooltip,
    text = ATTR_ONLY.text[spec.type] and spec.text or nil,
    valid = true, children = {}, parent = parent, root = root, _named = {} }
  e.style = new_style(spec.type)
  return setmetatable(e, Element)
end
Element.__index = function(e, k)
  local only = ATTR_ONLY[k]
  if only then
    if not only[rawget(e, "type")] then error(k .. " isn't an attribute of a " .. tostring(rawget(e, "type")), 2) end
    return nil
  end
  -- methods are called with a dot in Factorio (e.add{...}, e.destroy()); a colon works too
  if Element[k] then return function(a, b) if a == e then return Element[k](e, b) end return Element[k](e, a) end end
  local named = rawget(e, "_named")
  if named and named[k] then return named[k] end
  return nil
end
Element.__newindex = function(e, k, v)
  if ATTR_ONLY[k] and not ATTR_ONLY[k][e.type] then error(k .. " isn't an attribute of a " .. e.type, 2) end
  if k == "drag_target" then
    if not DRAG_FROM[e.type] then error("drag_target can't be set on a " .. e.type, 2) end
    if not (v and v.parent and v.parent.is_screen) then error("drag_target must be a top-level screen element", 2) end
  elseif k == "auto_center" or k == "location" then
    if not (e.parent and e.parent.is_screen) then error(k .. " only on a top-level screen element", 2) end
    if k == "location" and not (type(v) == "table" and type(v.x) == "number" and type(v.y) == "number") then
      error("bad location", 2)
    end
  end
  rawset(e, k, v)
end
function Element.add(e, spec)
  if not e.valid then error("add on an invalid element", 2) end
  if spec.name and e._named[spec.name] then error("duplicate child name " .. spec.name, 2) end
  local c = new_element(spec, e, e.root or e)
  table.insert(e.children, c)
  if spec.name then e._named[spec.name] = c end
  return c
end
function Element.clear(e)
  for _, c in ipairs(e.children) do c.valid = false end
  e.children, e._named = {}, {}
end
function Element.destroy(e)
  e.valid = false
  local p = e.parent
  if p then
    for i, c in ipairs(p.children) do if c == e then table.remove(p.children, i) break end end
    if e.name then p._named[e.name] = nil end
  end
end
local function root(is_screen)
  local r = setmetatable({ type = "flow", valid = true, children = {}, _named = {}, is_screen = is_screen,
    style = new_style("flow") }, Element)
  return r
end

-- the game, as panel.lua uses it ----------------------------------------------------------------------------------
local printed = {}
local player = { index = 1, name = "otterplex", valid = true, connected = true,
  gui = { left = root(false), screen = root(true) }, shortcuts = {}, display_scale = 1,
  display_resolution = { width = 1920, height = 1080 },
  mod_settings = { ["factorio-serf-panel-docked"] = { value = false } } }
function player.print(msg) printed[#printed + 1] = tostring(msg) end
function player.is_shortcut_available(name) return player.shortcuts[name] or false end
function player.set_shortcut_available(name, on) player.shortcuts[name] = on end

game = { tick = 0, connected_players = { player }, players = { player } }
function game.get_player(i) return i == 1 and player or nil end
storage = { agents = {} }
rendering = { draw_text = function(t) return { valid = true, text = t.text, color = t.color, destroy = function() end } end }

package.preload["scripts.agents"] = function() return { alive = function(a) return a.char ~= nil end } end
package.preload["scripts.jobs"] = function()
  return { describe = function(job) if not job then return nil end return { op = job.op, walking_to = job.to } end }
end
package.preload["scripts.link"] = function()
  return { online = function() return true end, client_of = function() return "rcon" end }
end

local panel = require("scripts.panel")

local function serf(board, extra)
  local a = { name = "serf", color = { r = 0.94, g = 0.55, b = 0.24 }, char = { surface = "vulcanus", valid = true },
    state = "working", state_since = 0, board = board, board_tick = 0, queue = {} }
  for k, v in pairs(extra or {}) do a[k] = v end
  return a
end

local FULL = {
  thinking = false,
  now = { id = 4, text = '"make a clean grid of robot ports as ghosts"', status = "working", secs = 192 },
  plan = { order = 4, goal = "roboports ~48 apart", steps = {
    { text = "fetch 10 roboport", state = "ok" }, { text = "lay out 6 buildings", state = "ok" },
    { text = "power 23,-140", state = "run" }, { text = "build ghosts", state = "todo" } } },
  queue = { { id = 5, text = "dump stone in lava", by = "otterplex", notes = 1 } },
  recent = { { id = 3, text = "boulders", status = "failed" }, { id = 2, text = "rocks", status = "done" } },
}
local BOARDS = {
  { "a full board", FULL },
  { "no board yet", nil },
  { "an empty board", { queue = {}, recent = {} } },
  { "planning, no plan yet", { thinking = true, now = { id = 7, text = '"x"', status = "thinking", secs = 3 }, queue = {}, recent = {} } },
  { "needs the player", { now = { id = 8, text = '"y"', status = "working", secs = 9, needs = "ping where you want it" },
    plan = { order = 8, goal = "", steps = { { text = "a", state = "fail" } } }, queue = {}, recent = {} } },
  { "a plan for another order", { now = { id = 9, text = '"z"', status = "working", secs = 1 },
    plan = { order = 2, goal = "old", steps = { { text = "a", state = "ok" } } }, queue = {}, recent = {} } },
  { "odd states and missing text", { now = { id = 10, status = "working" },
    plan = { order = 10, steps = { { state = "weird" }, {} } }, queue = { {} }, recent = { {} } } },
}

local function run(name, fn)
  printed = {}
  local ok, err = pcall(fn)
  local werr = nil
  for _, p in ipairs(printed) do if p:find("window error") then werr = p end end
  check(name, ok and not werr, err or werr)
end

for _, case in ipairs(BOARDS) do
  storage.agents = { serf = serf(case[2]) }
  game.tick = game.tick + 30
  run("panel strip: " .. case[1], function() panel.refresh() end)
  run("tasks window opens: " .. case[1], function()
    if player.gui.screen.factorio_serf_tasks then panel.toggle_tasks(player) end
    panel.toggle_tasks(player)
    assert(player.gui.screen.factorio_serf_tasks, "no window")
    game.tick = game.tick + 30
    panel.refresh()
  end)
end

storage.agents = { serf = serf(FULL) }
run("panel: the Tasks button and the window's Close button toggle it", function()
  panel.refresh()
  local f = player.gui.screen.factorio_serf_panel
  assert(f and f.factorio_serf_tasks_open, "no Tasks button on the panel")
  if player.gui.screen.factorio_serf_tasks then panel.toggle_tasks(player) end
  panel.on_click({ element = f.factorio_serf_tasks_open, player_index = 1 })
  local w = player.gui.screen.factorio_serf_tasks
  assert(w, "the Tasks button didn't open the window")
  local close
  local function find(e) for _, c in ipairs(e.children) do if c.name == "factorio_serf_tasks_close" then close = c end find(c) end end
  find(w)
  assert(close, "no Close button")
  panel.on_click({ element = close, player_index = 1 })
  assert(not player.gui.screen.factorio_serf_tasks, "Close didn't close it")
end)
run("panel: a panel from before the Tasks button is replaced", function()
  if player.gui.left.factorio_serf_panel then player.gui.left.factorio_serf_panel.destroy() end
  player.gui.left:add { type = "frame", name = "factorio_serf_panel" }  -- the old shape: no body flow
  panel.refresh()
  assert(not player.gui.left.factorio_serf_panel, "old gui.left panel still there")
  assert(player.gui.screen.factorio_serf_panel.body, "old panel not rebuilt")
end)
run("panel: floats with a title bar that drags it, and keeps a dragged spot", function()
  local f = player.gui.screen.factorio_serf_panel
  assert(f and f.titlebar, "no floating panel with a title bar")
  local handle = false
  local function walk(e) for _, c in ipairs(e.children) do if rawget(c, "drag_target") == f then handle = true end walk(c) end end
  walk(f)
  assert(handle, "nothing drags the panel")
  assert(f.location and f.location.x <= 40 and f.location.y <= 250, "not at the first spot")
  f.location = { x = 500, y = 300 }
  panel.on_moved({ element = f, player_index = 1 })
  panel.on_moved({ element = { valid = false }, player_index = 1 })
  f.destroy()
  panel.refresh()
  local g = player.gui.screen.factorio_serf_panel
  assert(g and g.location.x == 500 and g.location.y == 300, "spot not kept when the panel was redrawn")
end)
run("panel: the docked setting puts it on the left, and back", function()
  player.mod_settings["factorio-serf-panel-docked"] = { value = true }
  panel.on_setting_changed({ setting = "factorio-serf-panel-docked", player_index = 1 })
  assert(player.gui.left.factorio_serf_panel and not player.gui.screen.factorio_serf_panel, "not docked")
  assert(player.gui.left.factorio_serf_panel.factorio_serf_tasks_open, "docked panel has no Tasks button")
  player.mod_settings["factorio-serf-panel-docked"] = { value = false }
  panel.on_setting_changed({ setting = "factorio-serf-panel-docked", player_index = 1 })
  local f = player.gui.screen.factorio_serf_panel
  assert(f and not player.gui.left.factorio_serf_panel, "not floating again")
  assert(f.location.x == 500 and f.location.y == 300, "undocked panel lost its spot")
end)
run("panel: off-screen after a resolution change is pulled back on", function()
  local f = player.gui.screen.factorio_serf_panel
  f.location = { x = 3000, y = 2000 }
  panel.on_moved({ element = f, player_index = 1 })
  panel.on_display_changed({ player_index = 1 })
  assert(f.location.x <= 1880 and f.location.y <= 1040, "still off-screen")
end)
run("panel: /crew-panel hide, show, reset and nonsense", function()
  panel.command(player, "hide")
  assert(not player.gui.screen.factorio_serf_panel, "hide didn't hide")
  panel.command(player, " Show ")
  assert(player.gui.screen.factorio_serf_panel, "show didn't show")
  panel.command(player, "reset")
  local f = player.gui.screen.factorio_serf_panel
  assert(f and f.location.x <= 40 and f.location.y <= 250, "reset didn't put it at the first spot")
  panel.command(player, "what \\ 99999999999999999999")
  panel.command(player, nil)
  assert(not player.gui.screen.factorio_serf_panel, "a bare /crew-panel didn't hide it")
  panel.command(player, nil)
  assert(player.gui.screen.factorio_serf_panel, "a bare /crew-panel didn't show it again")
end)
storage.agents = { serf = serf(FULL, { away = true }) }
run("panel: an away serf shows nothing", function()
  panel.refresh()
  assert(not player.gui.screen.factorio_serf_panel and not player.gui.left.factorio_serf_panel, "panel still shown")
end)

storage.agents = { serf = serf({ thinking = true, now = { id = 7, text = '"x"', status = "thinking", secs = 3 },
  queue = {}, recent = {} }, { state = "thinking", state_since = 0 }) }
run("panel: thinking keeps its seconds at the right edge, apart from the moving dots", function()
  local labels = {}
  local function walk(e) for _, c in ipairs(e.children) do if c.type == "label" then labels[#labels + 1] = c end walk(c) end end
  for _, t in ipairs({ 600, 630, 660 }) do
    game.tick = t
    if player.gui.screen.factorio_serf_panel then player.gui.screen.factorio_serf_panel.destroy() end
    panel.refresh()
    labels = {}
    walk(player.gui.screen.factorio_serf_panel)
    local state, right
    for i, l in ipairs(labels) do
      if tostring(l.caption):find("thinking") then state, right = l, labels[i + 2] end
    end
    assert(state and not tostring(state.caption):find("%ds"), "seconds still in the state text: " .. tostring(state and state.caption))
    assert(right and tostring(right.caption):find(math.floor(t / 60) .. "s", 1, true), "no seconds at the right: "
      .. tostring(right and right.caption))
  end
end)

run("note: a wiki answer opens in a window with a close button, and a new one replaces it", function()
  panel.show_note(player, "plastic bars", "1 coal + 20 petroleum gas -> 2 plastic, in a chemical plant")
  panel.show_note(player, "red science", "1 copper plate + 1 gear, 5 s")
  local f = player.gui.screen.factorio_serf_note
  assert(f, "no note window")
  local box, close
  local function walk(e) for _, c in ipairs(e.children) do
    if c.type == "text-box" then box = c end
    if c.name == "factorio_serf_note_close" then close = c end
    walk(c) end end
  walk(f)
  assert(box and box.text:find("copper plate") and box.read_only, "the text box doesn't hold the latest note")
  assert(close, "no close button")
  panel.on_click({ element = close, player_index = player.index })
  assert(not player.gui.screen.factorio_serf_note, "close didn't close it")
end)

run("tasks and note windows: centred first, then where they were left; reset centres them", function()
  storage.window_spot = nil
  for _, name in ipairs({ "factorio_serf_tasks", "factorio_serf_note" }) do
    if player.gui.screen[name] then player.gui.screen[name].destroy() end
  end
  storage.tasks_open = {}
  panel.toggle_tasks(player)
  local t = player.gui.screen.factorio_serf_tasks
  assert(t and t.auto_center and not t.location, "first Tasks window not centred")
  t.location = { x = 300, y = 200 }
  panel.on_moved({ element = t, player_index = 1 })
  panel.toggle_tasks(player)
  panel.toggle_tasks(player)
  t = player.gui.screen.factorio_serf_tasks
  assert(t.location and t.location.x == 300 and t.location.y == 200 and not t.auto_center, "Tasks didn't reopen where left")
  panel.show_note(player, "plastic", "x")
  local n = player.gui.screen.factorio_serf_note
  assert(n.auto_center, "first note not centred")
  n.location = { x = 5000, y = 4000 }
  panel.on_moved({ element = n, player_index = 1 })
  panel.show_note(player, "gears", "y")
  n = player.gui.screen.factorio_serf_note
  assert(n.location and n.location.x <= 1880 and n.location.y <= 1040, "next note opened off-screen")
  panel.command(player, "reset")
  assert(player.gui.screen.factorio_serf_tasks.auto_center, "reset didn't centre the open Tasks window")
  panel.toggle_tasks(player)
  panel.toggle_tasks(player)
  assert(player.gui.screen.factorio_serf_tasks.auto_center, "after reset, Tasks didn't reopen centred")
  panel.show_note(player, "gears", "z")
  assert(player.gui.screen.factorio_serf_note.auto_center, "after reset, the note didn't open centred")
end)

run("sizes: each window's smaller and bigger buttons step through three sizes, kept, and reset to today's", function()
  local function find(e, name)
    for _, c in ipairs(e.children) do
      if c.name == name and c.valid then return c end
      local hit = find(c, name)
      if hit then return hit end
    end
  end
  local function press(win, which)
    local f = player.gui.screen[win] or player.gui.left[win]
    local b = assert(f and find(f, win .. "_" .. which), "no " .. win .. "_" .. which .. " button")
    panel.on_click({ element = b, player_index = 1 })
    panel.refresh()
  end
  local function order_width()
    local f = player.gui.screen.factorio_serf_panel or player.gui.left.factorio_serf_panel
    local w
    local function walk(e) for _, c in ipairs(e.children) do
      if c.type == "label" and tostring(c.caption):find("robot ports", 1, true) then w = c.style.maximal_width end
      walk(c) end end
    walk(f)
    assert(f.style.maximal_width >= w, "the panel frame is narrower than its order text")
    return w
  end
  storage.agents = { serf = serf(FULL) }
  storage.window_size = nil
  panel.command(player, "show")
  assert(order_width() == 420, "panel doesn't start at today's size")
  press("factorio_serf_panel", "bigger") press("factorio_serf_panel", "bigger")
  local big = order_width()
  assert(big > 420, "bigger didn't widen the panel")
  press("factorio_serf_panel", "smaller") press("factorio_serf_panel", "smaller") press("factorio_serf_panel", "smaller")
  local small = order_width()
  assert(small < 420, "smaller didn't narrow the panel")
  press("factorio_serf_panel", "bigger")
  assert(order_width() == 420, "one bigger from the smallest isn't today's size")
  -- docked, the panel has the buttons too (and nothing drags it)
  player.mod_settings["factorio-serf-panel-docked"] = { value = true }
  panel.on_setting_changed({ setting = "factorio-serf-panel-docked", player_index = 1 })
  press("factorio_serf_panel", "bigger")
  assert(player.gui.left.factorio_serf_panel and order_width() == big, "the docked panel's bigger button")
  player.mod_settings["factorio-serf-panel-docked"] = { value = false }
  panel.on_setting_changed({ setting = "factorio-serf-panel-docked", player_index = 1 })
  assert(order_width() == big, "undocking lost the size")
  -- the Tasks window grows taller and wider, and keeps it on close and reopen
  if not player.gui.screen.factorio_serf_tasks then panel.toggle_tasks(player) end
  press("factorio_serf_tasks", "bigger") press("factorio_serf_tasks", "bigger")
  panel.toggle_tasks(player) panel.toggle_tasks(player)
  local t = player.gui.screen.factorio_serf_tasks
  assert(t.scroll.style.maximal_height > 560 and t.style.maximal_width > 500, "the Tasks window didn't grow")
  -- the note's text box: an open note resizes there and then, and the next note keeps it
  local function note_box()
    local hit
    local function walk(e) for _, c in ipairs(e.children) do if c.type == "text-box" and c.valid then hit = c end walk(c) end end
    walk(assert(player.gui.screen.factorio_serf_note, "no note window"))
    return assert(hit, "no text box in the note")
  end
  panel.show_note(player, "plastic", "x")
  local open = note_box()
  press("factorio_serf_note", "smaller")
  assert(open.valid and open.style.width < 480 and open.style.height < 320, "smaller didn't shrink the open note")
  press("factorio_serf_note", "bigger") press("factorio_serf_note", "bigger")
  assert(open.valid and open.style.width > 480 and open.style.height > 320, "bigger didn't grow the open note")
  press("factorio_serf_note", "smaller") press("factorio_serf_note", "smaller")
  panel.show_note(player, "gears", "y")
  local box = note_box()
  assert(box.style.width < 480 and box.style.height < 320, "the next note forgot its smaller size")
  panel.command(player, "reset")
  assert(order_width() == 420, "reset didn't restore the panel's size")
  assert(player.gui.screen.factorio_serf_tasks.scroll.style.maximal_height == 560, "reset didn't restore the Tasks size")
  assert(note_box() == box, "reset replaced the open note instead of resizing it")
  assert(box.style.width == 480 and box.style.height == 320, "reset didn't restore the open note's size")
end)

run("minimise: the panel collapses to its title bar and a summary line, and comes back up, floating and docked", function()
  local function find(e, name)
    for _, c in ipairs(e.children) do
      if c.name == name and c.valid then return c end
      local hit = find(c, name)
      if hit then return hit end
    end
  end
  local function the_panel() return player.gui.screen.factorio_serf_panel or player.gui.left.factorio_serf_panel end
  local function press()
    local b = assert(the_panel() and find(the_panel(), "factorio_serf_panel_minimise"), "no minimise button")
    panel.on_click({ element = b, player_index = 1 })
    panel.refresh()
  end
  local function plain(t) return (tostring(t):gsub("%[[^%]]*%]", "")) end
  storage.agents = { serf = serf(FULL), bob = serf(BOARDS[5][2], { name = "bob" }) }
  panel.command(player, "reset")
  local f = the_panel()
  assert(f.body and f.factorio_serf_tasks_open, "not expanded after reset")
  f.location = { x = 500, y = 300 }
  panel.on_moved({ element = f, player_index = 1 })
  press()
  f = the_panel()
  assert(f and f.summary and not f.body and not f.factorio_serf_tasks_open, "not collapsed to the title bar and a line")
  assert(f.location.x == 500 and f.location.y == 300, "minimising moved it")
  local t = plain(f.summary.caption)
  assert(t:find("^2 serfs") and t:find("needs you") and not t:find("\n"), "summary: " .. t)
  storage.agents.bob = nil
  panel.refresh()
  t = plain(the_panel().summary.caption)
  assert(t:find("^1 serf") and not t:find("1 serfs") and not t:find("needs you"), "summary not kept current: " .. t)
  panel.command(player, "hide") panel.command(player, "show")
  assert(the_panel().summary, "hide and show expanded it")
  player.mod_settings["factorio-serf-panel-docked"] = { value = true }
  panel.on_setting_changed({ setting = "factorio-serf-panel-docked", player_index = 1 })
  assert(player.gui.left.factorio_serf_panel and player.gui.left.factorio_serf_panel.summary, "docking expanded it")
  press()
  assert(player.gui.left.factorio_serf_panel.body, "the docked button didn't bring it back up")
  press()
  player.mod_settings["factorio-serf-panel-docked"] = { value = false }
  panel.on_setting_changed({ setting = "factorio-serf-panel-docked", player_index = 1 })
  assert(player.gui.screen.factorio_serf_panel.summary, "undocking expanded it")
  panel.command(player, "reset")
  assert(player.gui.screen.factorio_serf_panel.body, "reset didn't expand it")
end)

print(FAILS == 0 and "\nALL OK" or ("\n" .. FAILS .. " FAILED"))
os.exit(FAILS == 0 and 0 or 1)
