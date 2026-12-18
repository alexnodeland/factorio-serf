-- Factorio Serf: AI teammates as script-driven characters, driven by an app outside the game.
-- Protocol: a JSON request { op = ..., ... } and one JSON reply { ok, data | error }, over RCON (`/crew <json>`,
-- reply via rcon.print) or localhost UDP (scripts/link.lua). Players bring in their own with `/serf add`.
local util = require("scripts.util")
local agents = require("scripts.agents")
local movement = require("scripts.movement")
local jobs = require("scripts.jobs")
local observe = require("scripts.observe")
local scan = require("scripts.scan")
local panel = require("scripts.panel")
local triggers = require("scripts.triggers")
local marks = require("scripts.marks")
local late = require("scripts.late")
local orders = require("scripts.orders")
local link = require("scripts.link")
local fluids = require("scripts.fluids")

script.on_init(agents.init)
script.on_configuration_changed(agents.init)

-- Bump when agents.init gains new storage keys; checked from storage so it stays multiplayer-deterministic.
local SCHEMA = 3

script.on_event(defines.events.on_tick, function()
  if storage.schema ~= SCHEMA then
    agents.init()
    storage.schema = SCHEMA
  end
  link.udp_tick()
  jobs.tick()
  if game.tick % 30 == 0 then panel.refresh() end
  if game.tick % 60 == 0 then
    agents.respawn_tick()
    movement.gc()
    link.gc()
  end
end)

script.on_event(defines.events.on_script_path_request_finished, movement.on_path)

-- Entities built by construction robots (any force), so tests can tell whether the crew uses its bots.
script.on_event(defines.events.on_robot_built_entity, function()
  storage.robot_built = (storage.robot_built or 0) + 1
end)

script.on_event(defines.events.on_research_finished, function(e)
  local t = e.research
  local unlocks = {}
  for _, eff in pairs(t.prototype.effects or {}) do
    if eff.type == "unlock-recipe" then unlocks[#unlocks + 1] = eff.recipe end
  end
  agents.event { type = "research_finished", tech = t.name, unlocks = unlocks }
  triggers.recheck(t.force)
end)

script.on_event(defines.events.on_entity_died, function(e) agents.on_died(e.entity) end,
  { { filter = "type", type = "character" } })

-- /serf leave and /serf join (also "@serf leave" / "@serf join" in chat): the named serf, else the player's own,
-- else the first one anyone can call (one hosted by the server).
local function pick_serf(p, arg, away)
  if arg then
    local a = storage.agents[arg]
    if not a then return nil, "No serf called " .. arg .. "." end
    return a
  end
  local mine, open = nil, nil
  local names = {}
  for name in pairs(storage.agents) do names[#names + 1] = name end
  table.sort(names)
  for _, name in ipairs(names) do
    local a = storage.agents[name]
    if (a.away == true) == away then
      if a.owner == p.name then mine = mine or a elseif not a.owner then open = open or a end
    end
  end
  return mine or open, away and "No serf is away." or "No serf here to send away."
end

local function serf_leave(p, a)
  if a.owner and a.owner ~= p.name and not p.admin then return p.print("[serf] " .. a.name .. " isn't yours.") end
  if a.away then return p.print("[serf] " .. a.name .. " is already away. /serf join brings it back.") end
  jobs.cancel(a, "left the game")
  agents.leave(a)
  game.print("[serf] " .. a.name .. " left the game (" .. p.name .. "). /serf join brings it back.")
end

local function serf_join(p, a)
  if a.owner and a.owner ~= p.name and not p.admin then return p.print("[serf] " .. a.name .. " isn't yours.") end
  if not a.away and agents.alive(a) then return p.print("[serf] " .. a.name .. " is already here.") end
  agents.join(a, p)
  game.print("[serf] " .. a.name .. " joined the game.")
end

-- A test copy of someone's world (jev/peace.py marks it when it removes the biters): say so to everyone who joins, so
-- nobody saves it over their real game (it happened: a client's local save of the test server replaced theirs).
script.on_event(defines.events.on_player_joined_game, function(e)
  if not storage.test_copy then return end
  local p = game.get_player(e.player_index)
  if p then
    p.print("[serf] TEST COPY: biters were removed from this world. Don't save it over your real game.",
      { color = { 1, 0.4, 0.3 } })
  end
end)

script.on_event(defines.events.on_console_chat, function(e)
  if not e.player_index then return end
  local p = game.get_player(e.player_index)
  if not p then return end
  local nm, verb = (e.message or ""):match("^%s*@([%w_%-]+)[%s,:]+(%a+)[%s%.!]*$")
  local a = nm and (storage.agents[nm] or storage.agents[nm:lower()])
  verb = verb and verb:lower()
  if a and (verb == "leave" or verb == "join") then
    if verb == "leave" then serf_leave(p, a) else serf_join(p, a) end
    return  -- a command, not an order for it
  end
  link.push("chat", { tick = game.tick, player = p.name, message = e.message, position = util.xy(p.position) })
end)

---------------------------------------------------------------------- API
local API = {}

-- The surface a request is about: the one it names, else its agent's planet, else nauvis (on Vulcanus the reads all
-- defaulted to nauvis: "what's in storage" listed Nauvis's chests).
local function surface_for(req)
  local s = req.surface and game.surfaces[req.surface]
  if s then return s end
  local a = req.agent and storage.agents[req.agent]
  if a and a.char and a.char.valid then return a.char.surface end
  return game.surfaces.nauvis
end

local function agent_of(req) return agents.get(req.agent) end
local function live(req)
  local a = agent_of(req)
  if a.away then error("agent " .. a.name .. " is away (a player types /serf join to bring it back)") end
  if not agents.alive(a) then error("agent " .. a.name .. " is dead (respawning)") end
  return a
end

API.ping = function()
  return { pong = game.tick, version = script.active_mods["factorio-serf"], seed = game.surfaces.nauvis.map_gen_settings.seed,
    features = { "message", "small_packets", "belt_search", "turrets", "file_replies" } }
end

-- A line from the serf app to one player (e.g. "that name is taken"). Over UDP: only to the app's own player.
API.tell = function(req, ctx)
  local p = ctx.udp and game.get_player(ctx.player_index) or util.find_player(tostring(req.player or ""))
  if p then p.print("[serf] " .. tostring(req.text or ""):sub(1, 300)) end
  return {}
end

-- A window for one player with something the serf looked up (title, text). Over UDP: only the app's own player.
API.note = function(req, ctx)
  local p = ctx.udp and game.get_player(ctx.player_index) or util.find_player(tostring(req.player or ""))
  if not p then error("no player " .. tostring(req.player), 0) end
  panel.show_note(p, tostring(req.title or "serf"):sub(1, 80), tostring(req.text or ""):sub(1, 6000))
  return {}
end

API.spawn = function(req)
  local a = agents.spawn(req)
  if a.away then return { agent = a.name, away = true } end
  return { agent = a.name, position = util.xy(a.char.position) }
end

-- The orchestrator's (and tests') way to what /serf leave and /serf join do.
API.leave = function(req)
  local a = agent_of(req)
  jobs.cancel(a, "left the game")
  agents.leave(a)
  return { away = true }
end
API.join = function(req)
  local a = agent_of(req)
  agents.join(a, req.player and util.find_player(req.player))
  return { position = util.xy(a.char.position) }
end

-- To another planet's spawn, empty-handed (agents.can_hop): the teammate's stand-in for a rocket ride.
API.hop = function(req)
  local a = live(req)
  local sf, why = agents.can_hop(a, req.planet)
  if not sf then error(why, 0) end
  jobs.cancel(a, "hopped to " .. sf.name)
  local c = agents.hop(a, sf)
  return { surface = sf.name, position = util.xy(c.position) }
end

API.despawn = function(req) agents.despawn(req.agent) return {} end

API.list = function()
  local out = {}
  for name, a in pairs(storage.agents) do
    out[#out + 1] = { name = name, alive = agents.alive(a) and true or false, position = agents.alive(a) and util.xy(a.char.position) or nil,
      job = jobs.describe(a.job), queued = #a.queue, stats = a.stats, client = link.client_of(a), owner = a.owner }
  end
  return { agents = out }
end

API.act = function(req)
  local a = live(req)
  local actions = req.actions or { req.action }
  return { job_ids = jobs.enqueue(a, actions, req.replace) }
end

API.cancel = function(req)  -- req.job: cancel only that job (running or queued); otherwise everything
  return { cancelled = jobs.cancel(agent_of(req), req.reason, req.job) }
end

-- Live status from the orchestrator. Any field may be sent alone:
--   text: the agent's own status line; state: thinking | ready | limit | paused | error | offline;
--   detail: words for that state; thought: the model's latest words; task: what it's working on; model.
API.status = function(req)
  local a = agent_of(req)
  if req.text ~= nil then a.status_text = tostring(req.text):sub(1, 140) end
  if req.state ~= nil and req.state ~= a.state then a.state, a.state_since = tostring(req.state), game.tick end
  if req.detail ~= nil then a.state_detail = tostring(req.detail):sub(1, 100) end
  if req.thought ~= nil then a.thought = tostring(req.thought):sub(1, 160) end
  if req.task ~= nil then a.task_text = tostring(req.task):sub(1, 100) end
  if req.model ~= nil then a.model = tostring(req.model):sub(1, 40) end
  return {}
end

-- What the serf's app is doing, for the Serf tasks window (panel.lua): {now = {id, text, status, secs}, plan = {order,
-- goal, steps = {{text, state = ok|run|fail|todo}}}, queue = {{id, text, by, notes}}, recent = {{id, text, status}},
-- thinking}. Strings are cut and lists capped here.
local function cut(s, n) return s ~= nil and tostring(s):sub(1, n) or nil end
API.board = function(req)
  local a = agent_of(req)
  local b = type(req.board) == "table" and req.board or {}
  local out = { thinking = b.thinking == true, queue = {}, recent = {} }
  if type(b.now) == "table" then
    out.now = { id = tonumber(b.now.id), text = cut(b.now.text, 160), status = cut(b.now.status, 20), secs = tonumber(b.now.secs) or 0,
      needs = cut(b.now.needs, 160) }
  end
  if type(b.plan) == "table" then
    out.plan = { order = tonumber(b.plan.order), goal = cut(b.plan.goal, 200), steps = {} }
    for i, st in ipairs(type(b.plan.steps) == "table" and b.plan.steps or {}) do
      if i > 60 then break end
      out.plan.steps[i] = { text = cut(st.text, 120), state = cut(st.state, 8) }
    end
  end
  for i, o in ipairs(type(b.queue) == "table" and b.queue or {}) do
    if i > 15 then break end
    out.queue[i] = { id = tonumber(o.id), text = cut(o.text, 140), by = cut(o.by, 40), notes = tonumber(o.notes) or 0 }
  end
  for i, o in ipairs(type(b.recent) == "table" and b.recent or {}) do
    if i > 6 then break end
    out.recent[i] = { id = tonumber(o.id), text = cut(o.text, 100), status = cut(o.status, 20) }
  end
  a.board, a.board_tick = out, game.tick
  return {}
end

-- Look and naming for the panel: title (e.g. "otterplex's daemon") and the word for one agent.
API.brand = function(req)
  storage.brand = { title = tostring(req.title or "Serfs"):sub(1, 60), kind = tostring(req.kind or "agent"):sub(1, 30) }
  return {}
end

API.say = function(req)
  agents.say(agent_of(req), tostring(req.text or ""))
  return {}
end

API.observe = function(req)
  local a = live(req)
  local out = { self = observe.self(a), world = observe.world(a) }
  if req.nearby ~= false then out.nearby = observe.nearby(a, req.radius, req.center and util.pos(req.center)) end
  return out
end

API.mark = function(req)
  local a = live(req)
  local m = marks.add(a.char.surface, a.name, req)
  return { id = m.id }
end
API.unmark = function(req) marks.remove(req.id) return {} end
-- Todo List (the Todo-List mod) through its remote interface, for the serf's task bridge (jev/todo_bridge.py): only
-- these calls; {available = false} when that mod (or its interface) isn't in this game.
local TODO_CALLS = { version = true, get_event_ids = true, get_tasks = true, get_task = true, add_assignee = true,
  remove_assignee = true, add_task = true, update_task = true, set_subtasks = true, mark_complete = true, mark_open = true }
API.todo = function(req)
  local fn = tostring(req.fn or "")
  if not TODO_CALLS[fn] then error("todo: no call " .. fn, 0) end
  local iface = remote.interfaces["Todo-List"]
  if not (iface and iface[fn]) then return { available = false } end
  local args = type(req.args) == "table" and req.args or {}
  return { available = true, result = remote.call("Todo-List", fn, table.unpack(args, 1, 4)) }
end

-- The players' map tags on a surface (the agent's planet by default), nearest the center first: how players name
-- places and purpose-built chests ("foundry feed", "mall"). Live test: "can you read my map tags?"
API.tags = function(req)
  local s = surface_for(req)
  local c = util.pos(req.center)
  local area = c and req.radius and { { c.x - req.radius, c.y - req.radius }, { c.x + req.radius, c.y + req.radius } } or nil
  local out = {}
  for _, t in pairs(game.forces.player.find_chart_tags(s, area)) do
    local icon = t.icon and (t.icon.name or "") or ""
    out[#out + 1] = { text = t.text or "", icon = icon, x = math.floor(t.position.x * 10) / 10,
      y = math.floor(t.position.y * 10) / 10, by = t.last_user and t.last_user.name or nil }
  end
  if c then
    table.sort(out, function(p, q) return (p.x - c.x) ^ 2 + (p.y - c.y) ^ 2 < (q.x - c.x) ^ 2 + (q.y - c.y) ^ 2 end)
  end
  local n = #out
  while #out > (tonumber(req.limit) or 60) do table.remove(out) end
  return { surface = s.name, tags = out, total = n }
end
API.marks = function() return { marks = marks.list() } end

-- Ghosts waiting to be built: count and the items they need, near a point (or the whole map).
API.ghosts = function(req)
  local surface = surface_for(req)
  local f = { type = "entity-ghost", force = "player" }
  if req.x then f.position, f.radius = { req.x, req.y }, req.radius or 64 end
  local need, n, nearest = {}, 0, nil
  for _, g in pairs(surface.find_entities_filtered(f)) do
    n = n + 1
    for _, it in pairs(g.ghost_prototype.items_to_place_this or {}) do
      need[it.name] = (need[it.name] or 0) + (it.count or 1)
    end
    nearest = nearest or util.xy(g.position)
  end
  return { count = n, needs = need, example = nearest }
end

-- What's in the way of building in an area: entities (trees/rocks are clearable by mining) and water tiles.
API.blockers = function(req)
  local surface = surface_for(req)
  local area = { { req.x1, req.y1 }, { req.x2, req.y2 } }
  local out, clearable = {}, 0
  for _, e in pairs(surface.find_entities_filtered { area = area }) do
    local t = e.type
    if t ~= "resource" and t ~= "character" and t ~= "corpse" and t ~= "character-corpse" and t ~= "item-entity"
        and t ~= "decorative" then
      if t == "tree" or t == "simple-entity" then
        clearable = clearable + 1
      elseif #out < 12 then
        local label = t == "entity-ghost" and ("ghost of " .. e.ghost_name) or e.name
        out[#out + 1] = label .. "@" .. util.xy(e.position)[1] .. "," .. util.xy(e.position)[2]
      end
    end
  end
  local water = surface.count_tiles_filtered { area = area, collision_mask = "water_tile" }
  return { blockers = out, trees_or_rocks = clearable, water_tiles = water }
end

-- Base health, like the game's alert icons: what's out of fuel or power, and whether labs are researching.
API.alerts = function(req)
  local surface = surface_for(req)
  local force = game.forces.player
  local S = defines.entity_status
  local watch = { [S.no_fuel] = "no_fuel", [S.no_power] = "no_power", [S.low_power] = "low_power",
    [S.missing_science_packs] = "starved", [S.item_ingredient_shortage] = "starved" }
  local out, total = {}, 0
  for _, e in pairs(surface.find_entities_filtered { force = force,
    type = { "boiler", "furnace", "mining-drill", "assembling-machine", "lab", "inserter" } }) do
    total = total + 1
    local okS, st = pcall(function() return e.status end)
    local name = okS and st and watch[st]
    if name == "starved" and e.type == "assembling-machine" then
      -- only science packs: an idle mall assembler waiting for plates is normal
      local okR, r = pcall(function() return e.get_recipe() end)
      if not (okR and r and r.name:find("science%-pack")) then name = nil end
    end
    if name then
      local key = e.type .. ":" .. name
      local b = out[key]
      if not b then b = { n = 0, at = {} } out[key] = b end
      b.n = b.n + 1
      if #b.at < 3 then b.at[#b.at + 1] = util.xy(e.position) end
    end
  end
  local labs = surface.count_entities_filtered { force = force, type = "lab" }
  return { problems = out, checked = total, labs = labs, researching = force.current_research and force.current_research.name or nil }
end

-- The numbers a player keeps glancing at: research, lab utilisation, science and plate flow per minute.
API.vitals = function(req)
  local f, s = game.forces.player, surface_for(req)
  local st = f.get_item_production_statistics(s)
  local function pm(n, cat)
    local ok, v = pcall(st.get_flow_count, { name = n, category = cat or "input",
      precision_index = defines.flow_precision_index.one_minute, count = true })
    return ok and math.floor(v + 0.5) or 0
  end
  local S = defines.entity_status
  local labs, working, starved, missing = 0, 0, 0, {}
  local r = f.current_research
  local needs = {}
  if r then
    local okI, ing = pcall(function() return r.research_unit_ingredients end)
    for _, it in pairs(okI and ing or {}) do needs[#needs + 1] = it.name end
  end
  for _, e in pairs(s.find_entities_filtered { type = "lab", force = f }) do
    labs = labs + 1
    local okS, stt = pcall(function() return e.status end)
    if okS and stt == S.working then working = working + 1
    elseif okS and stt == S.missing_science_packs then
      starved = starved + 1
      local inv = e.get_inventory(defines.inventory.lab_input)
      for _, n in ipairs(needs) do
        if inv and inv.get_item_count(n) == 0 then missing[n] = (missing[n] or 0) + 1 end
      end
    end
  end
  local okQ, q = pcall(function() return #f.research_queue end)
  local packs = { red = "automation-science-pack", green = "logistic-science-pack", blue = "chemical-science-pack",
    purple = "production-science-pack", yellow = "utility-science-pack" }
  local used, made = {}, {}
  for k, n in pairs(packs) do
    local u, m = pm(n, "output"), pm(n, "input")
    if u > 0 then used[k] = u end
    if m > 0 then made[k] = m end
  end
  return { research = r and r.name or nil, progress = r and math.floor(f.research_progress * 100) or nil,
    queued = okQ and math.max(q - 1, 0) or nil, labs = labs, labs_working = working, labs_starved = starved,
    labs_missing = missing,
    science_used = used, science_made = made,
    plates = { iron = pm("iron-plate"), copper = pm("copper-plate"), steel = pm("steel-plate"),
      circuits = pm("electronic-circuit") } }
end

API.research = function(req) return jobs.research_direct(req) end
API.diagnose = function(req) return late.diagnose(req) end
API.copy = function(req) return late.copy(req) end
API.paste = function(req) return late.paste(req) end
API.blueprint_info = function(req) return late.blueprint_info(req) end
API.order = function(req) return late.order(req) end
API.network = function(req) return late.network(req) end
API.calc = function(req) return late.calc(req) end
API.find_space = function(req) return late.find_space(req) end
API.zone = function(req) return orders.zone(req) end
API.sources = function(req) return orders.sources(req) end
API.check = function(req) return orders.check(req) end

API.self = function(req) return observe.self(live(req)) end
API.nearby = function(req) return observe.nearby(live(req), req.radius) end
-- Power for what was just built: area={x1,y1,x2,y2} (a build zone) or positions=[[x,y],...] (what an act placed).
API.power_check = function(req)
  local s = req.agent and live(req).char.surface or game.surfaces[req.surface or "nauvis"]
  local f = game.forces.player
  local list, area = {}, nil
  if req.positions then
    for _, p in ipairs(req.positions) do
      for _, e in pairs(s.find_entities_filtered { position = { p[1], p[2] }, radius = 0.5, force = f }) do list[#list + 1] = e end
    end
  else
    area = { { req.x1, req.y1 }, { req.x2, req.y2 } }
    list = s.find_entities_filtered { area = area, force = f }
  end
  return observe.power_check(s, list, area, req.ghosts)
end

API.map = function(req) return observe.map(live(req), req.radius, util.pos(req.center)) end
API.find = function(req) return observe.find(live(req), req) end
-- Where an item is stored (chests, machine outputs), nearest first; nil item = not an item name.
API.stored = function(req)
  local proto = req.item and prototypes.item[req.item]
  if not proto then return { item = false } end
  local c = live(req).char
  local r = req.radius or 400
  -- on the character's own planet (live test on Vulcanus: "30 roboports in the chest at 54,127" were on Nauvis)
  local src = orders.sources { items = { req.item }, x = c.position.x, y = c.position.y, radius = r, limit = 5,
    surface = c.surface.name }
  local recipe = c.force.recipes[req.item]
  local per = recipe and recipe.enabled and recipe.products[1].name == req.item and (recipe.products[1].amount or 1)
  local okC, runs = pcall(function() return per and c.get_craftable_count(recipe) or 0 end)
  return { item = true, stored = src.sources[req.item], in_storage_total = src.totals[req.item], radius = r,
    craftable = okC and per and runs * per or 0,
    entity = proto.place_result ~= nil or prototypes.entity[req.item] ~= nil }
end
API.trace = function(req) return observe.trace(req.agent and live(req) or nil, req) end
API.pipes = function(req) return fluids.trace(req) end
API.world = function(req) return observe.world(req.agent and storage.agents[req.agent] or nil) end
API.recipes = function(req) return { recipes = observe.recipes(live(req), req) } end
API.techs = function(req) return { available = observe.techs(live(req), req) } end
API.production = function(req) return observe.production(live(req), req) end

-- Read-only lookups the agent app needs that would otherwise take eval (which only RCON may use):
--   items        names of every (not hidden) item prototype
--   materials    totals of every item in the force's storage chests (not endless ones), {item = n}
--   live_pole    the nearest pole on a grid that has produced power, within radius (default 300) of x,y
--   clutter      trees and rocks within radius (default 8, max 32) of x,y: {name, x, y}
--   ore          the tiles of resource `name` within radius (default 16, max 32) of x,y
--   items_near   totals of the given items in containers near x,y (radius), e.g. a belt puzzle's kit
--   tech         one technology `name`: researched, current, queued, progress (0..1), unlocks {recipe = detail}
--   mine_for     the nearest tree or rock whose mining gives `item`, within radius (default 256, max 512) of x,y
--                (or of the agent): {kinds = prototype names, nearest = {name, x, y, d} or nil}
API.query = function(req)
  local s = surface_for(req)
  local w = req.what
  if w == "items" then
    local t = {}
    for n, p in pairs(prototypes.item) do if not p.hidden then t[#t + 1] = n end end
    return { items = t }
  elseif w == "materials" then
    local t = {}
    for _, c in pairs(s.find_entities_filtered { type = { "container", "logistic-container" }, force = "player" }) do
      local inv = c.get_inventory(defines.inventory.chest)
      if inv then for _, it in pairs(inv.get_contents()) do t[it.name] = (t[it.name] or 0) + it.count end end
    end
    if req.outputs then
      -- what furnaces and assemblers have finished (fetch takes from there too)
      for _, m in pairs(s.find_entities_filtered { type = { "furnace", "assembling-machine" }, force = "player" }) do
        local inv = m.get_output_inventory()
        if inv then for _, it in pairs(inv.get_contents()) do t[it.name] = (t[it.name] or 0) + it.count end end
      end
    end
    return { materials = t }
  elseif w == "live_pole" then
    local p = { x = tonumber(req.x) or 0, y = tonumber(req.y) or 0 }
    local best, bd, nets = nil, nil, {}
    for _, e in pairs(s.find_entities_filtered { type = "electric-pole", position = p,
      radius = math.min(tonumber(req.radius) or 300, 500), force = "player" }) do
      local id = e.electric_network_id
      if id and nets[id] == nil then nets[id] = scan.grid(e).live end
      if id and nets[id] then
        local d = (e.position.x - p.x) ^ 2 + (e.position.y - p.y) ^ 2
        if not bd or d < bd then best, bd = e, d end
      end
    end
    return { pole = best and { best.position.x, best.position.y } or nil }
  elseif w == "ore" then
    -- the tiles of one resource within radius (default 16, max 32) of x,y: {x, y} tile corners
    local p = { x = tonumber(req.x) or 0, y = tonumber(req.y) or 0 }
    local r = math.min(tonumber(req.radius) or 16, 32)
    local out = {}
    for _, e in pairs(s.find_entities_filtered { area = { { p.x - r, p.y - r }, { p.x + r, p.y + r } }, type = "resource",
      name = req.name, limit = 4500 }) do
      out[#out + 1] = { math.floor(e.position.x), math.floor(e.position.y) }
    end
    return { tiles = out }
  elseif w == "tech" then
    local f = game.forces.player
    local t = f.technologies[req.name or ""]
    if not t then return { error = "no technology named " .. tostring(req.name) } end
    local unlocks = {}
    for _, eff in pairs(t.prototype.effects or {}) do
      if eff.type == "unlock-recipe" and f.recipes[eff.recipe] then
        local r = f.recipes[eff.recipe]
        local ing = {}
        for _, i in pairs(r.ingredients) do ing[i.name] = i.amount end
        local first = r.products[1]
        unlocks[eff.recipe] = { ingredients = ing, category = util.recipe_category(r), time = r.energy,
          makes = first and (first.amount or first.amount_min) or 1 }
      end
    end
    local cur = f.current_research
    local current = cur ~= nil and cur.name == t.name
    local queued = false
    for _, q in pairs(f.research_queue or {}) do if q.name == t.name then queued = true end end
    local progress = 0
    pcall(function() progress = current and f.research_progress or (t.saved_progress or 0) end)
    return { tech = t.name, researched = t.researched, current = current, queued = queued, progress = progress,
      unlocks = unlocks }
  elseif w == "clutter" then
    -- trees and rocks in a square around x,y (what has to go before building there)
    local p = { x = tonumber(req.x) or 0, y = tonumber(req.y) or 0 }
    local r = math.min(tonumber(req.radius) or 8, 32)
    local out = {}
    for _, e in pairs(s.find_entities_filtered { area = { { p.x - r, p.y - r }, { p.x + r, p.y + r } },
      type = { "tree", "simple-entity" }, limit = 400 }) do
      out[#out + 1] = { e.name, e.position.x, e.position.y }
    end
    return { clutter = out }
  elseif w == "mine_for" then
    local p = { x = tonumber(req.x), y = tonumber(req.y) }
    if not (p.x and p.y) then
      local a = req.agent and storage.agents[req.agent]
      p = (a and a.char and a.char.valid) and a.char.position or { x = 0, y = 0 }
    end
    local kinds = util.mined_for(req.item or "")
    if #kinds == 0 then return { kinds = kinds } end
    local far = math.min(tonumber(req.radius) or 256, 512)
    for _, r in ipairs { 32, 128, far } do
      local best, bd
      for _, e in pairs(s.find_entities_filtered { name = kinds, position = p, radius = math.min(r, far), limit = 200 }) do
        local d = util.dist(e.position, p)
        if not bd or d < bd then best, bd = e, d end
      end
      if best then
        return { kinds = kinds, nearest = { best.name, best.position.x, best.position.y, math.floor(bd) } }
      end
      if r >= far then break end
    end
    return { kinds = kinds }
  end
  error("unknown query " .. tostring(w))
end

-- One compact snapshot of an area (all buildings, belts with neighbours, grids as numbers) for the world model.
API.scan = function(req) return scan.area(req.agent and storage.agents[req.agent] or nil, req) end

API.inspect = function(req)
  local a = live(req)
  local p = util.pos(req.position or { req.x, req.y })
  local list = a.char.surface.find_entities_filtered { position = p, radius = req.radius or 1 }
  local out = {}
  for _, e in pairs(list) do
    if e.type ~= "character" then
      local d = { n = e.name, type = e.type, p = util.xy(e.position) }
      if e.type == "resource" then d.amount = e.amount end
      local okS, st = pcall(function() return e.status end)
      if okS and st then d.status = util.STATUS_NAMES[st] end
      local invs = {}
      for i = 1, e.get_max_inventory_index() do
        local inv = e.get_inventory(i)
        if inv and #inv > 0 then
          local c = util.contents(inv)
          if next(c) then invs[#invs + 1] = c end
        end
      end
      if #invs > 0 then d.inventories = invs end
      if e.type == "assembling-machine" or e.type == "furnace" then
        local okR, r = pcall(e.get_recipe)
        if okR and r then d.recipe = r.name end
        d.progress = e.crafting_progress
      end
      d.power = util.power(e)
      if e.type == "accumulator" and e.electric_buffer_size and e.electric_buffer_size > 0 then
        d.charge = math.floor(e.energy / e.electric_buffer_size * 100) .. "%"
      end
      if e.type == "electric-pole" then d.grid = observe.grid(e) end
      if e.supports_direction then d.dir = util.DIR_NAMES[e.direction] end
      if e.type == "inserter" then
        d.pickup, d.drop = util.xy(e.pickup_position), util.xy(e.drop_position)
        d.sides = util.inserter_sides(e)
      end
      if e.type == "underground-belt" then
        d.ug = e.belt_to_ground_type == "input" and "input (entrance)" or "output (exit)"
      end
      if e.type == "transport-belt" or e.type == "underground-belt" or e.type == "splitter" then
        local lanes = {}
        for i = 1, 2 do
          local okL, line = pcall(e.get_transport_line, i)
          if okL and line then
            local c = {}
            for _, it in pairs(line.get_contents()) do c[it.name] = (c[it.name] or 0) + it.count end
            lanes[i == 1 and "left" or "right"] = next(c) and c or "empty"
          end
        end
        d.lanes = lanes
      end
      local fb = util.fluidbox(e)
      if fb and #fb > 0 then
        local fl = {}
        for i = 1, #fb do
          local f = fb[i]
          if f then fl[f.name] = math.floor((fl[f.name] or 0) + f.amount) end
        end
        if next(fl) then d.fluids = fl end
      end
      out[#out + 1] = d
    end
  end
  return { entities = out }
end

-- One serf messages another player's serf (the serf app's message tool, when its player lets anyone message their
-- serfs). The sender is the app's own serf: over UDP the guard checks req.agent. Who sent it and whose it is come from
-- here, never from the request. The line shows in chat as the sender's; the message goes, as an event, only to the app
-- that drives the other serf, which decides what to do with it (an app that doesn't know messages ignores it).
local MESSAGE_KINDS = { note = true, question = true, work = true }
local MESSAGE_MAX = 300
API.message = function(req)
  local a = agent_of(req)
  local b = storage.agents[tostring(req.to or "")]
  if not b then error("no serf called " .. tostring(req.to), 0) end
  if b == a then error("a serf can't message itself", 0) end
  local kind = MESSAGE_KINDS[req.kind] and req.kind or "note"
  local text = (tostring(req.text or ""):gsub("%c", " "):gsub("%s+", " "):gsub("^ ", ""))
  if #text > MESSAGE_MAX then -- cut before a character's first byte, not through a UTF-8 character
    local i = MESSAGE_MAX
    while i > 0 and text:byte(i + 1) >= 0x80 and text:byte(i + 1) < 0xC0 do i = i - 1 end
    text = text:sub(1, i)
  end
  if text == "" or text == " " then error("an empty message", 0) end
  local to = link.client_of(b)
  if not link.online(to) then error(b.name .. "'s serf app isn't running", 0) end
  agents.say(a, "→ " .. b.name .. " (" .. kind .. "): " .. text)
  link.push("event", { type = "message", agent = b.name, from = a.name, owner = a.owner, kind = kind, text = text,
    tick = game.tick }, to)
  return { to = b.name, owner = b.owner }
end

-- Dev/testing: chat as if a player said it (RCON only). Shows in game chat too.
API.chat = function(req)
  local name, msg = tostring(req.player or "tester"), tostring(req.message or "")
  game.print("[color=0.7,0.7,0.7]" .. name .. " (via console):[/color] " .. msg)
  link.push("chat", { tick = game.tick, player = name, message = msg, position = req.position })
  return {}
end

-- Everything new for this orchestrator since its last poll: player chat, its agents' job results and events.
-- Polling is also the heartbeat: the panel shows an agent "offline" when its orchestrator stops.
API.poll = function(req, ctx) return link.poll(ctx, req) end

-- Launch the rocket in a silo, like a player pressing its Launch button: the character must be at the silo and the
-- rocket ready.
API.launch = function(req)
  local c = live(req).char
  local at = { x = tonumber(req.x) or c.position.x, y = tonumber(req.y) or c.position.y }
  local silo = c.surface.find_entities_filtered { type = "rocket-silo", force = c.force, position = at, radius = 8,
    limit = 1 }[1]
  if not silo then error("no rocket silo near " .. at.x .. "," .. at.y, 0) end
  if util.dist(c.position, silo.position) > 12 then error("too far from the silo: walk to it first", 0) end
  if silo.rocket_silo_status ~= defines.rocket_silo_status.rocket_ready then
    local parts = 0
    pcall(function() parts = silo.rocket_parts end)
    error("the rocket isn't ready yet (" .. parts .. " parts built)", 0)
  end
  local before = c.force.rockets_launched
  local okL, launched = pcall(function() return silo.launch_rocket() end)
  if not okL or not launched then error("the game refused the launch" .. (okL and "" or (": " .. tostring(launched))), 0) end
  -- The game counts a rocket in force.rockets_launched only when it has cleared the silo (about 25 s later, checked
  -- in 2.0.77 with Space Age; no cargo destination needed), so report the count including this one.
  return { launched = true, rockets = before + 1, rockets_counted_now = before }
end

-- How far into the game the force is (read-only): research, totals made, machines standing, rockets. The names to
-- count come with the request (jev/progress.py), so the list can grow without a mod release.
-- How the base is doing, the way a player sizes it up: every machine's state, grouped by what it makes (with what
-- the starved ones lack and where one of them stands), chests a person has to fill by hand, belt and pipe per
-- machine, and the science the labs took in the last minute. Read-only; the serf's audit tool and the campaign's
-- unattended score use it.
API.audit = function(req)
  local s, f = surface_for(req), game.forces.player
  local names = {}
  for n, v in pairs(defines.entity_status) do names[v] = n end
  local feeders, takers = {}, {}
  for _, i in pairs(s.find_entities_filtered { type = 'inserter', force = f }) do
    local d, p = i.drop_target, i.pickup_target
    if d and d.unit_number then feeders[d.unit_number] = true end
    if p and p.unit_number then takers[p.unit_number] = true end
  end
  local out = { machines = 0, status = {}, groups = {}, hand_fed = {}, belts = 0, pipes = 0, labs = 0,
    labs_working = 0 }
  local crafting = { ['assembling-machine'] = true, furnace = true, lab = true, ['mining-drill'] = true }
  for _, e in pairs(s.find_entities_filtered { force = f, type = { 'assembling-machine', 'furnace', 'lab',
    'mining-drill', 'container', 'transport-belt', 'underground-belt', 'splitter', 'pipe', 'pipe-to-ground' } }) do
    local t = e.type
    if crafting[t] then
      out.machines = out.machines + 1
      local st = names[e.status] or 'unknown'
      out.status[st] = (out.status[st] or 0) + 1
      local what = e.name
      if t == 'assembling-machine' or t == 'furnace' then
        local okR, r = pcall(e.get_recipe)
        if okR and r then what = r.name elseif t == 'furnace' and e.previous_recipe then
          pcall(function() what = e.previous_recipe.name.name or e.previous_recipe.name end)
        end
      elseif t == 'mining-drill' then
        local okM, mt = pcall(function() return e.mining_target end)
        what = 'mining ' .. ((okM and mt and mt.name) or '?')
      elseif t == 'lab' then
        out.labs = out.labs + 1
        if st == 'working' then out.labs_working = out.labs_working + 1 end
        what = 'lab'
      end
      if type(what) ~= 'string' then what = e.name end
      local g = out.groups[what] or { n = 0, working = 0, starved = 0, blocked = 0, other = 0 }
      g.n = g.n + 1
      if st == 'working' or st == 'normal' then g.working = g.working + 1
      elseif st:find('shortage') or st:find('missing') or st == 'no_ingredients' or st == 'no_minable_resources' then
        g.starved = g.starved + 1
        g.at = g.at or util.xy(e.position)
        g.at_starved = g.at_starved or util.xy(e.position)  -- an example of each problem, not just the first one seen
        g.why = g.why or st
        if st == 'item_ingredient_shortage' and (t == 'assembling-machine' or t == 'furnace') then
          -- which ingredient it's short of: p6's manager read "6 starved" as sulfur and sent the serf after a belt
          -- that was fine; the row lacked advanced circuits
          pcall(function()
            local r = e.get_recipe() or (t == 'furnace' and e.previous_recipe and prototypes.recipe[e.previous_recipe.name.name or e.previous_recipe.name])
            local inv = e.get_inventory(defines.inventory.crafter_input)
            if r and inv then
              g.lacks = g.lacks or {}
              for _, ing in pairs(r.ingredients) do
                if ing.type == 'item' and inv.get_item_count(ing.name) < ing.amount then
                  g.lacks[ing.name] = (g.lacks[ing.name] or 0) + 1
                end
              end
            end
          end)
        end
      elseif st:find('full') or st:find('waiting_for_space') then
        g.blocked = g.blocked + 1
        g.at = g.at or util.xy(e.position)
        g.at_blocked = g.at_blocked or util.xy(e.position)
      else
        g.other = g.other + 1
        g.why_other = g.why_other or st
        g.at = g.at or util.xy(e.position)
        g.at_other = g.at_other or util.xy(e.position)
      end
      out.groups[what] = g
    elseif t == 'container' then
      if e.unit_number and takers[e.unit_number] and not feeders[e.unit_number] then
        if #out.hand_fed < 40 then
          local inv = e.get_inventory(defines.inventory.chest)
          local top
          for _, it in pairs(inv and inv.get_contents() or {}) do if not top or it.count > top.count then top = it end end
          out.hand_fed[#out.hand_fed + 1] = { at = util.xy(e.position), holds = top and (top.count .. ' ' .. top.name) or 'nothing' }
        end
      end
    elseif t == 'pipe' or t == 'pipe-to-ground' then out.pipes = out.pipes + 1
    else out.belts = out.belts + 1 end
  end
  -- ore left under the drills, by patch (drills grouped by ore and a 64-tile cell): a player expands mining before
  -- a patch runs dry; p7's iron ran out at 8 h with 9 drills already on empty ground, and c1's base starved the same way
  out.ore_left = {}
  do
    local groups, seen = {}, {}
    for _, d in pairs(s.find_entities_filtered { force = f, type = 'mining-drill' }) do
      local okR, r = pcall(function() return d.prototype.mining_drill_radius end)
      r = (okR and r) or 2.49
      local tgt = d.mining_target
      local ore = tgt and tgt.name
      if ore and ore ~= 'crude-oil' then
        local key = ore .. '@' .. math.floor(d.position.x / 64) .. ',' .. math.floor(d.position.y / 64)
        local g = groups[key] or { ore = ore, at = util.xy(d.position), drills = 0, amount = 0, rate = 0 }
        g.drills = g.drills + 1
        local okS, sp = pcall(function() return d.prototype.mining_speed end)
        g.rate = g.rate + 60 * ((okS and sp) or 0.5)
        for _, res in pairs(s.find_entities_filtered { area = { { d.position.x - r, d.position.y - r }, { d.position.x + r, d.position.y + r } }, name = ore }) do
          local k = res.position.x .. ',' .. res.position.y
          if not seen[k] then seen[k] = true g.amount = g.amount + res.amount end
        end
        groups[key] = g
      end
    end
    for _, g in pairs(groups) do
      g.minutes = g.rate > 0 and math.floor(g.amount / g.rate) or nil
      out.ore_left[#out.ore_left + 1] = g
    end
    table.sort(out.ore_left, function(a, b) return (a.minutes or 1e9) < (b.minutes or 1e9) end)
  end
  -- gaps in pipe lines: a dead-end plain pipe holding fluid with an empty dead-end pipe 2-3 tiles straight ahead and
  -- free ground between (p7: a 650-tile crude line stopped one tile short of the base leg; dry for over an hour)
  out.pipe_gaps = {}
  local function dead_end(e)
    local okC, cs = pcall(util.fluidbox(e).get_connections, 1)
    return okC and cs and #cs == 1, okC and cs and cs[1] and cs[1].owner
  end
  for _, e in pairs(s.find_entities_filtered { force = f, name = 'pipe' }) do
    if #out.pipe_gaps >= 10 then break end
    local fl = util.fluidbox(e)[1]
    local is_end, nb = dead_end(e)
    if fl and fl.amount > 1 and is_end and nb then
      local vx, vy = e.position.x - nb.position.x, e.position.y - nb.position.y
      local ax, ay = (vx > 0.5 and 1) or (vx < -0.5 and -1) or 0, (vy > 0.5 and 1) or (vy < -0.5 and -1) or 0
      if (ax == 0) ~= (ay == 0) then
        for k = 2, 3 do
          local q = { x = e.position.x + ax * k, y = e.position.y + ay * k }
          local o = s.find_entities_filtered { position = q, radius = 0.3, force = f, type = { 'pipe', 'pipe-to-ground' }, limit = 1 }[1]
          if o then
            local ofl = util.fluidbox(o)[1]
            local free = true
            for j2 = 1, k - 1 do
              local g = { x = e.position.x + ax * j2, y = e.position.y + ay * j2 }
              if s.count_entities_filtered { position = g, radius = 0.3, limit = 1,
                  type = { 'resource', 'character', 'corpse', 'item-entity' }, invert = true } > 0 then free = false end
            end
            if free and (not ofl or ofl.amount < 1) then
              out.pipe_gaps[#out.pipe_gaps + 1] = { at = util.xy(e.position), to = util.xy(o.position), fluid = fl.name, gap = k - 1 }
            end
            break
          end
        end
      end
    end
  end
  local okB, br = pcall(fluids.breaks, s, f, 4)
  out.fluid_breaks = okB and br or { error = tostring(br) }
  local okL, ls = pcall(fluids.long_segments, s, f, 6)
  out.long_pipes = okL and ls or {}
  local stats = f.get_item_production_statistics(s)
  out.science_per_min = {}
  for _, n in pairs { 'automation-science-pack', 'logistic-science-pack', 'military-science-pack',
    'chemical-science-pack', 'production-science-pack', 'utility-science-pack', 'space-science-pack' } do
    local okF, v = pcall(function()
      -- already per minute (measured: 222.3 against 222.75 iron plates counted over a minute)
      return stats.get_flow_count { name = n, category = 'output', precision_index = defines.flow_precision_index.one_minute, count = false }
    end)
    if okF and v and v > 0 then out.science_per_min[n] = math.floor(v * 10 + 0.5) / 10 end
  end
  return out
end

-- Named layouts the planners lay out and build on (a main bus: its lanes, taps and merges), kept in the save so
-- they outlive a session and every serf sees the same ones. req.key + req.value sets one, req.delete drops it.
API.layout = function(req)
  storage.layout = storage.layout or {}
  if req.key and req.delete then
    storage.layout[req.key] = nil
  elseif req.key and req.value ~= nil then
    storage.layout[req.key] = req.value
  end
  return { layout = storage.layout }
end

-- Items on the belts at the given tiles (req.tiles = {{x, y}, ...}), for reading how full a bus lane is along its
-- length. Read-only.
API.belt_items = function(req)
  local s = surface_for(req)
  local out = {}
  for i, t in ipairs(req.tiles or {}) do
    local n, what = 0, {}
    for _, e in pairs(s.find_entities_filtered { position = { t[1], t[2] }, type = { "transport-belt", "underground-belt", "splitter" } }) do
      for l = 1, 2 do
        for _, c in pairs(e.get_transport_line(l).get_contents()) do
          n = n + c.count
          what[c.name] = (what[c.name] or 0) + c.count
        end
      end
    end
    out[i] = { n = n, items = what }
  end
  return { tiles = out }
end

-- Which items ride belts near a point, in one call: for each item, how many are on those belts and where the nearest
-- belt carrying it is (req.x, req.y, default the agent's position; req.radius, at most 128; req.items, optional
-- filter). The app asks this once instead of trying grab around a ring for every ingredient. Read-only.
local BELT_SEARCH_MAX = 128
local BELT_TYPES = { "transport-belt", "underground-belt", "splitter" }
local function coord(v)
  local n = tonumber(v)
  if not n or n ~= n or math.abs(n) > 1000000 then return nil end
  return n
end
API.belt_search = function(req)
  local s = surface_for(req)
  local a = type(req.agent) == "string" and storage.agents[req.agent] or nil
  local center
  if req.x ~= nil or req.y ~= nil then
    local x, y = coord(req.x), coord(req.y)
    if not (x and y) then error("belt_search needs numbers x and y within the map", 0) end
    center = { x = x, y = y }
  elseif a and agents.alive(a) then
    center = a.char.position
  else
    error("belt_search needs x, y or a live agent", 0)
  end
  local radius = tonumber(req.radius)
  if not radius or radius ~= radius or radius <= 0 or radius > BELT_SEARCH_MAX then radius = BELT_SEARCH_MAX end
  local want
  if type(req.items) == "string" then req.items = { req.items } end
  if type(req.items) == "table" then
    for _, n in pairs(req.items) do
      if type(n) == "string" then want = want or {}; want[n] = true end
    end
  end
  local filter = { type = BELT_TYPES, position = center, radius = radius }
  if a and agents.alive(a) then filter.force = a.char.force end
  local out = {}
  for _, b in pairs(s.find_entities_filtered(filter)) do
    local here = {}
    local okM, lines = pcall(function() return b.get_max_transport_line_index() end)
    for li = 1, (okM and lines or 2) do
      local okL, line = pcall(b.get_transport_line, li)
      if okL and line then
        for _, c in pairs(line.get_contents()) do
          if not want or want[c.name] then here[c.name] = (here[c.name] or 0) + c.count end
        end
      end
    end
    if next(here) then
      local d = util.dist(b.position, center)
      for name, n in pairs(here) do
        local e = out[name]
        if not e then
          out[name] = { n = n, at = util.xy(b.position), d = math.floor(d * 10 + 0.5) / 10 }
        else
          e.n = e.n + n
          if d < e.d then e.at, e.d = util.xy(b.position), math.floor(d * 10 + 0.5) / 10 end
        end
      end
    end
  end
  return { items = out, center = util.xy(center), radius = radius }
end

-- Every one of the players' gun turrets (ammo turrets) on the serf's planet, with the magazines in each, and the
-- ghosts of destroyed ones (ghost = true, no ammo), in one call: the gunner's turret watch asks this once a minute
-- instead of walking the base. Only the agent's force (else the player force), never the enemy's. req.limit caps
-- the list (default and most TURRETS_MAX; anything else gets the default); truncated says some were left out.
-- Read-only.
local TURRETS_MAX = 2000
API.turrets = function(req)
  local s = surface_for(req)
  local a = type(req.agent) == "string" and storage.agents[req.agent] or nil
  local force = (a and agents.alive(a)) and a.char.force or game.forces.player
  local limit = tonumber(req.limit)
  if not limit or limit ~= limit or limit < 1 or limit > TURRETS_MAX then limit = TURRETS_MAX end
  limit = math.floor(limit)
  local out, truncated = {}, false
  for _, t in pairs(s.find_entities_filtered { type = "ammo-turret", force = force }) do
    if #out >= limit then truncated = true break end
    local ammo = {}
    local okI, inv = pcall(t.get_inventory, defines.inventory.turret_ammo)
    if okI and inv then ammo = util.contents(inv) end
    out[#out + 1] = { p = util.xy(t.position), name = t.name, ammo = ammo, ghost = false }
  end
  for _, g in pairs(s.find_entities_filtered { ghost_type = "ammo-turret", force = force }) do
    if #out >= limit then truncated = true break end
    out[#out + 1] = { p = util.xy(g.position), name = g.ghost_name, ammo = {}, ghost = true }
  end
  return { turrets = out, surface = s.name, truncated = truncated }
end

API.progress = function(req)
  local f, s = game.forces.player, surface_for(req)
  local out = { tick = game.tick, techs = 0, items = {}, fluids = {}, ents = {}, by_recipe = {}, rockets = 0,
    labs_working = 0 }
  for _, t in pairs(f.technologies) do if t.researched then out.techs = out.techs + 1 end end
  if f.current_research then out.research = f.current_research.name end
  pcall(function() out.rockets = f.rockets_launched end)
  local ist = f.get_item_production_statistics(s)
  for _, n in pairs(req.items or {}) do
    if prototypes.item[n] then out.items[n] = ist.get_input_count(n) end
  end
  pcall(function()
    local fst = f.get_fluid_production_statistics(s)
    for _, n in pairs(req.fluids or {}) do
      if prototypes.fluid[n] then out.fluids[n] = fst.get_input_count(n) end
    end
  end)
  for _, n in pairs(req.entities or {}) do
    if prototypes.entity[n] then out.ents[n] = s.count_entities_filtered { name = n, force = f } end
  end
  for _, m in pairs(s.find_entities_filtered { type = { "assembling-machine", "furnace" }, force = f }) do
    local name
    pcall(function()
      local r = m.get_recipe()
      if not r and m.type == "furnace" and m.previous_recipe then r = m.previous_recipe.name end
      name = type(r) == "string" and r or (r and r.name)
    end)
    if name then out.by_recipe[name] = (out.by_recipe[name] or 0) + 1 end
  end
  for _, l in pairs(s.find_entities_filtered { type = "lab", force = f }) do
    if l.status == defines.entity_status.working then out.labs_working = out.labs_working + 1 end
  end
  return out
end

-- Dev helper: run Lua in mod context (RCON only). Returns whatever the chunk returns.
API.eval = function(req)
  local fn, err = load(req.code, "crew-eval", "t", setmetatable({ storage = storage, util = util }, { __index = _G }))
  if not fn then error(err) end
  return { result = fn() }
end

-- Ops only a server operator (RCON) may use: test helpers that inject chat or run code.
local TRUSTED_ONLY = { eval = true, chat = true, brand = true, as_player = true }

-- A player's own app (UDP) drives only the agents it owns, within the server's limits.
local function guard(req, ctx)
  if TRUSTED_ONLY[req.op] then error(req.op .. " is only for the server operator (RCON)", 0) end
  if req.op == "spawn" then
    if not settings.global["factorio-serf-player-serfs"].value then error("this server doesn't allow player serfs", 0) end
    -- From a player's machine the serf is theirs. From the server's own machine (player 0: an operator's app on
    -- the server box) it may be for any player.
    local p = ctx.player_index > 0 and game.get_player(ctx.player_index)
      or util.find_player(tostring(req.owner or ""))
    if not p then error("spawn needs a player (owner)", 0) end
    local existing = storage.agents[req.name or ""]
    if existing and existing.client ~= ctx.client then error("the name " .. req.name .. " is taken", 0) end
    if not existing then
      local mine = 0
      for _, a in pairs(storage.agents) do if a.client == ctx.client then mine = mine + 1 end end
      local cap = settings.global["factorio-serf-serfs-per-player"].value
      if mine >= cap then error("you already have " .. mine .. " (the server allows " .. cap .. ")", 0) end
    end
    req.owner, req.near_player = p.name, req.near_player or p.name
    if game.is_multiplayer() then req.starter_kit = false end -- no free items on shared servers
  elseif req.agent ~= nil then
    local a = storage.agents[req.agent]
    if a and a.client ~= ctx.client then error(tostring(req.agent) .. " belongs to someone else", 0) end
  end
end

-- One request in, one JSON reply out, whatever carried it.
local function dispatch(json, ctx)
  local okk, res = pcall(function()
    local req = helpers.json_to_table(json or "{}")
    if type(req) ~= "table" then error("bad JSON") end
    local fn = API[req.op or ""]
    if not fn then error("unknown op " .. tostring(req.op)) end
    if ctx.udp then
      guard(req, ctx)
    elseif not ctx.trusted and TRUSTED_ONLY[req.op] then
      error(req.op .. " is RCON-only")
    end
    if req.op == "spawn" then req.client = ctx.client end
    return fn(req, ctx)
  end)
  if okk then return helpers.table_to_json { ok = true, data = res } end
  return helpers.table_to_json { ok = false, error = tostring(res) }
end

script.on_event(defines.events.on_udp_packet_received, function(e) link.on_udp(e, dispatch) end)

-- Tests (RCON only): run a request exactly as a player's own app would send it over UDP, minus the socket.
API.as_player = function(req)
  local pi = tonumber(req.player_index) or 1
  return helpers.json_to_table(dispatch(helpers.table_to_json(req.request or {}),
    { client = "p" .. pi, player_index = pi, udp = true }))
end

commands.add_command("crew", "Serf API (RCON/admin). Takes JSON.", function(cmd)
  if cmd.player_index then
    -- Admins can call it from the console to look at things; the reply is printed to them.
    local p = game.get_player(cmd.player_index)
    if not (p and p.admin) then return end
    p.print(dispatch(cmd.parameter, { client = "console", player_index = cmd.player_index, udp = false }))
    return
  end
  local req_client = (cmd.parameter or ""):match('"client"%s*:%s*"([%w_%-]+)"')
  rcon.print(dispatch(cmd.parameter, { client = req_client or "rcon", trusted = true }))
end)

---------------------------------------------------------------------- /serf
local SETUP = table.concat({
  "[serf] No serf app is connected for you. To bring in a serf, on your own computer:",
  "  1. Install the app and log in once: see github.com/stirby/factorio-serf (pip install, then `claude login` or an API key).",
  "  2. Start Factorio with the launch option  --enable-lua-udp 27200  (Steam: Factorio > Properties > Launch options).",
  "  3. Run  serf  and type /serf add again.",
}, "\n")

local function owned_by(p)
  local out = {}
  for name, a in pairs(storage.agents) do
    if a.owner == p.name then out[#out + 1] = name end
  end
  table.sort(out)
  return out
end

-- Gives the serf's things to its player (or drops them at the player's feet), then removes the character.
local function dismiss(name, p)
  local a = storage.agents[name]
  if agents.alive(a) then
    for _, id in pairs { defines.inventory.character_main, defines.inventory.character_guns,
      defines.inventory.character_ammo, defines.inventory.character_armor, defines.inventory.character_trash } do
      local inv = a.char.get_inventory(id)
      if inv then
        for _, it in pairs(inv.get_contents()) do
          local stack = { name = it.name, count = it.count, quality = it.quality }
          local got = (p.character and p.insert(stack)) or 0
          if got < it.count then
            stack.count = it.count - got
            p.surface.spill_item_stack { position = p.position, stack = stack, enable_looted = true }
          end
        end
      end
    end
  end
  local client = link.client_of(a)
  agents.despawn(name)
  link.push("event", { type = "removed", agent = name, by = p.name, tick = game.tick }, client)
end

-- Teaching designs: whatever blueprint or blueprint book the player holds goes into their serf's design library.
local function design_name(label, fallback)
  local n = (label or ""):lower():gsub("%[[^%]]*%]", ""):gsub("[^%w_%-]+", "-"):gsub("%-+", "-"):gsub("^%-", "")
    :gsub("%-$", ""):sub(1, 40)
  return n ~= "" and n or fallback
end

-- Collects { {name, string}, ... }; names come from labels, made unique.
local function design_list()
  local out, used = {}, {}
  return out, function(label, str, fallback)
    local n = design_name(label, fallback)
    local base, k = n, 2
    while used[n] do n, k = base .. "-" .. k, k + 1 end
    used[n] = true
    out[#out + 1] = { name = n, string = str }
  end
end

-- Every set-up blueprint in an item stack: the blueprint itself, or all of a book's (nested books too).
local function stack_designs(st, prefix, add)
  if not (st and st.valid_for_read) then return end
  if st.is_blueprint then
    if st.is_blueprint_setup() then add(st.label, st.export_stack(), prefix) end
  elseif st.is_blueprint_book then
    local inv = st.get_inventory(defines.inventory.item_main)
    local book = design_name(st.label, prefix)
    for i = 1, inv and #inv or 0 do stack_designs(inv[i], book .. "-" .. i, add) end
  end
end

-- What the player holds: a blueprint or book item, or (single player) one picked straight from the library.
local function held_designs(p, name)
  local out, add = design_list()
  local cs = p.cursor_stack
  local book
  if cs and cs.valid_for_read and (cs.is_blueprint or cs.is_blueprint_book) then
    book = cs.is_blueprint_book and (cs.label or "book") or nil
    stack_designs(cs, name or ("design-" .. game.tick), add)
  elseif p.cursor_record then
    -- Picked straight from the blueprint library. "Game blueprints" are part of the save, so every peer can read
    -- them. "My blueprints" exist only on that player's computer: reading one on a server could desync, so they're
    -- read in single player only.
    local r = p.cursor_record
    if game.is_multiplayer() and not r.valid_for_write then return out, nil, "mine" end
    if r.is_preview then return out, nil, "preview" end
    pcall(function()
      local function from_record(rec, prefix)
        if rec.type == "blueprint" then
          if not rec.is_preview and rec.is_blueprint_setup() then add(rec.label, rec.export_record(), prefix) end
        elseif rec.type == "blueprint-book" then
          local b = design_name(rec.label, prefix)
          for i, sub in pairs(rec.contents or {}) do from_record(sub, b .. "-" .. i) end
        end
      end
      book = r.type == "blueprint-book" and (r.label or "book") or nil
      from_record(r, name or ("design-" .. game.tick))
    end)
  end
  if name and #out == 1 then out[1].name = name end -- /serf learn <name> names a single blueprint
  return out, book
end

local function teach(p, name)
  local designs, book, why = held_designs(p, name)
  if why == "mine" then
    p.print("[serf] That one is in My blueprints, which only your computer has. Drag it into Game blueprints (or "
      .. "your inventory) and teach it from there.")
    return
  elseif why == "preview" then
    p.print("[serf] That blueprint is still loading; try again in a moment.")
    return
  elseif #designs == 0 then
    p.print("[serf] Hold a blueprint or a blueprint book first (from your inventory or Game blueprints), then teach it.")
    return
  end
  -- Their own app, else the server's: designs taught on a server go to the serfs that server runs.
  local client = link.client_for_player(p.index) or link.server_client()
  if not client then
    p.print(SETUP)
    return
  end
  link.push("event", { type = "learn", designs = designs, book = book, player = p.name, tick = game.tick }, client)
  p.print("[serf] Teaching " .. (book and (#designs .. " designs from " .. book) or designs[1].name) .. "...")
end

script.on_event(defines.events.on_lua_shortcut, function(e)
  if e.prototype_name == "factorio-serf-teach" then teach(game.get_player(e.player_index)) end
end)
script.on_event("factorio-serf-teach", function(e) teach(game.get_player(e.player_index)) end)
script.on_event("factorio-serf-tasks", function(e) panel.toggle_tasks(game.get_player(e.player_index)) end)
script.on_event(defines.events.on_gui_click, panel.on_click)
script.on_event(defines.events.on_gui_location_changed, panel.on_moved)
script.on_event({ defines.events.on_player_display_resolution_changed, defines.events.on_player_display_scale_changed },
  panel.on_display_changed)
script.on_event(defines.events.on_runtime_mod_setting_changed, panel.on_setting_changed)

commands.add_command("serf", "Bring in an AI helper: /serf add [name] [model] [profile], /serf remove [name], /serf learn [name], /serf list, /serf help", function(cmd)
  local p = cmd.player_index and game.get_player(cmd.player_index)
  if not p then return end
  local words = {}
  for w in (cmd.parameter or ""):gmatch("%S+") do words[#words + 1] = w end
  local sub, arg = words[1] or "help", words[2]
  if sub == "leave" then
    local a, why = pick_serf(p, arg, false)
    if a then serf_leave(p, a) else p.print("[serf] " .. why) end
    return
  end
  if sub == "join" and pick_serf(p, arg, true) then
    return serf_join(p, (pick_serf(p, arg, true)))
  end
  if sub == "add" or sub == "join" then
    if not settings.global["factorio-serf-player-serfs"].value then
      p.print("[serf] This server doesn't allow player serfs (mod setting).")
      return
    end
    if arg and not arg:match("^[%w_%-]+$") then
      p.print("[serf] Names are letters, digits, - and _.")
      return
    end
    -- The words after the name (a model, a profile, either order) go to the app as typed: it decides which is which.
    local extra = { table.unpack(words, 3) }
    if #extra > 2 then
      p.print("[serf] /serf add [name] [model] [profile]: one model (like sonnet) and one profile (like builder) at most.")
      return
    end
    for _, w in ipairs(extra) do
      if not w:match("^[%w_%-]+$") then
        local shown = #w > 40 and (w:sub(1, 40) .. "...") or w
        p.print("[serf] A model or profile name is letters, digits, - and _, so not " .. shown .. ".")
        return
      end
    end
    local client = link.client_for_player(p.index)
    if not client then
      p.print(SETUP)
      return
    end
    local cap = settings.global["factorio-serf-serfs-per-player"].value
    if client == "p" .. p.index and #owned_by(p) >= cap then
      p.print("[serf] You already have " .. table.concat(owned_by(p), ", ") .. " (this server allows " .. cap .. ").")
      return
    end
    link.push("event", { type = "add", player = p.name, player_index = p.index, name = arg,
      position = util.xy(p.position), surface = p.surface.name, tick = game.tick, words = extra[1] and extra or nil },
      client)
    p.print("[serf] Calling a serf...")
  elseif sub == "learn" then
    -- Teach your serf a design: hold a blueprint or a book (or click the Teach serf shortcut), or paste a string.
    if arg and not arg:match("^[%w_%-]+$") then
      p.print("[serf] /serf learn [name]  while holding a blueprint or book, or  /serf learn <name> <blueprint string>")
      return
    end
    if words[3] then
      local client = link.client_for_player(p.index) or link.server_client()
      if not client then
        p.print(SETUP)
        return
      end
      link.push("event", { type = "learn", designs = { { name = arg, string = words[3] } }, player = p.name,
        tick = game.tick }, client)
      p.print("[serf] Teaching " .. arg .. "...")
      return
    end
    teach(p, arg)
  elseif sub == "remove" then
    local mine = owned_by(p)
    local name = arg or mine[1]
    local a = name and storage.agents[name]
    if not a then
      p.print("[serf] " .. (arg and ("No serf called " .. arg) or "You have no serf") .. ".")
    elseif a.owner ~= p.name and not p.admin then
      p.print("[serf] " .. name .. " isn't yours.")
    else
      dismiss(name, p)
      game.print("[serf] " .. name .. " left (dismissed by " .. p.name .. ").")
    end
  elseif sub == "tasks" then
    panel.toggle_tasks(p)
  elseif sub == "list" then
    local lines = {}
    for name, a in pairs(storage.agents) do
      lines[#lines + 1] = "  " .. name .. (a.owner and (" (with " .. a.owner .. ")") or "")
        .. (link.online(link.client_of(a)) and "" or ", offline")
    end
    table.sort(lines)
    p.print(#lines > 0 and ("[serf] In this world:\n" .. table.concat(lines, "\n")) or "[serf] No serfs in this world yet.")
  else
    p.print("[serf] /serf add [name] [model] [profile]: bring in a helper, or one more (runs on your computer with your Claude login).\n"
      .. "  Model and profile are optional, in either order: /serf add bob sonnet builder. With no model, the app's default (opus unless set).\n"
      .. "  Named builder, miner, defender or ops, it takes that role. A name stays: to rename one, remove it and add it again.\n"
      .. "  /serf leave [name]: it leaves the game, keeping its items.  /serf join [name]: it comes back next to you.\n"
      .. "  /serf learn [name]: teach it the blueprint or book you're holding (or click Teach serf in the toolbar).\n"
      .. "  /serf remove [name]: send yours away (you get its items).  /serf list: who's here.\n"
      .. "  /serf tasks (or Ctrl+Shift+J): what your serfs are doing, their plans' steps and their queues.\n"
      .. "  Talk to them in chat: @serf build more iron smelting; @<name> for one of them, @all for all.\n"
      .. "  @serf help: everything else you can say (profiles, cancelling an order, messaging between serfs, settings).")
  end
end)

commands.add_command("crew-panel", "Show or hide the serf panel. /crew-panel hide, /crew-panel show, /crew-panel reset (back where it first appeared, the Tasks and note windows back in the middle).", function(cmd)
  if cmd.player_index then panel.command(game.get_player(cmd.player_index), cmd.parameter) end
end)

remote.add_interface("factorio-serf", {
  agents = function() return storage.agents end,
  -- What teaching this item stack would send (tests; other mods).
  stack_designs = function(stack, prefix)
    local out, add = design_list()
    stack_designs(stack, prefix or "design", add)
    return out
  end,
})
