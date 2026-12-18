-- The mod's reply framing (mod/factorio-serf/scripts/link.lua) against stand-ins for Factorio: every packet it sends,
-- header included, fits a Mac's default UDP send limit (9216 bytes: bigger ones never left, 12-16), the parts put
-- back together are the reply byte for byte (multi-byte characters across part edges too), and the pacing sends
-- them all within a few ticks.
--
--     lua5.4 tests/link_packets.lua
local ROOT = (arg and arg[0] or ""):match("^(.*)/tests/[^/]*$") or "."
package.path = ROOT .. "/mod/factorio-serf/scripts/?.lua;" .. package.path

local FAILS = 0
local function check(name, cond, info)
  print((cond and "ok   " or "FAIL ") .. name .. ((not cond and info) and ("  (" .. tostring(info) .. ")") or ""))
  if not cond then FAILS = FAILS + 1 end
end

local MAC_MAX = 9216
local sent = {}
_G.storage = {}
_G.game = { tick = 0, connected_players = {} }
_G.helpers = {
  send_udp = function(port, data, player) sent[#sent + 1] = { port = port, data = data, player = player } end,
  recv_udp = function() end,
  write_file = function(name, data, append, player)
    _G.written[#_G.written + 1] = { name = name, data = data, append = append, player = player }
  end,
}
_G.written = {}
local link = require("link")
link.init()

local function reply_parts(reply)
  sent = {}
  link.on_udp({ payload = "CC1 ab12 1 1\n{}", player_index = 1, source_port = 5555 }, function() return reply end)
  local ticks = 0
  for _ = 1, 1000 do
    local before = #sent
    game.tick = game.tick + 1
    ticks = ticks + 1
    link.udp_tick()
    if #sent == before and before > 0 then break end
  end
  return sent, ticks
end

local function rebuild(parts)
  local bodies, n = {}, nil
  for _, m in ipairs(parts) do
    local id, i, of, body = m.data:match("^CC1 (%w+) (%d+) (%d+)\n(.*)$")
    if not id then return nil, "bad header: " .. m.data:sub(1, 30) end
    n = tonumber(of)
    bodies[tonumber(i)] = body
  end
  for i = 1, n or 0 do if not bodies[i] then return nil, "part " .. i .. " missing" end end
  return table.concat(bodies), n
end

local function biggest(parts)
  local m = 0
  for _, p in ipairs(parts) do m = math.max(m, #p.data) end
  return m
end

-- a scan-sized reply (the lost ones were 9.3 to 86 KB), plain ASCII
local scan = '{"ok":true,"data":{"ents":[' .. string.rep('{"u":5619,"n":"stone-furnace","x":-45.5,"y":60.5},', 2000) .. ']}}'
local parts, ticks = reply_parts(scan)
local back, n = rebuild(parts)
check("a big reply goes out in parts that each fit a Mac's 9216-byte limit", biggest(parts) <= MAC_MAX,
  "biggest " .. biggest(parts))
check("its parts put back together are the reply", back == scan, n)
check("all parts go out within a few ticks", ticks <= 30, ticks .. " ticks for " .. #parts .. " parts")
check("to the port the request came from, from the player who sent it", parts[1].port == 5555 and parts[1].player == 1)

-- multi-byte characters at every offset across the part edges
local all_ok = true
for shift = 0, 3 do
  local s = string.rep("a", shift) .. string.rep("é漢🚂", 4000)
  local p = reply_parts(s)
  local b = rebuild(p)
  if b ~= s or biggest(p) > MAC_MAX then all_ok = false end
  for _, m in ipairs(p) do
    local body = m.data:match("\n(.*)$")
    if not utf8.len(body) then all_ok = false end -- a part cut a character in two
  end
end
check("multi-byte text: no character cut across parts, and the parts rebuild it", all_ok)

-- a small reply is one packet
local small = reply_parts('{"ok":true,"data":{}}')
check("a small reply is one packet", #small == 1 and small[1].data == 'CC1 ab12 1 1\n{"ok":true,"data":{}}', #small)

-- replies as files ("CF1" requests, mod 0.4.7: a Mac's Factorio dies after ~9,900 UDP sends, #19)
local function file_reply(reply, payload)
  sent, written = {}, {}
  link.on_udp({ payload = payload or "CF1 cd34 1 1\n{}", player_index = 2, source_port = 6666 }, function() return reply end)
  for _ = 1, 5 do
    game.tick = game.tick + 1
    link.udp_tick()
  end
  return written
end
local w = file_reply(scan)
check("a CF1 request's reply is one file and no UDP send", #w == 1 and #sent == 0, #w .. " files, " .. #sent .. " sends")
check("the file is factorio-serf/replies/<app's port>/<id>.txt, written for the player who asked, not appended",
  w[1] and w[1].name == "factorio-serf/replies/6666/cd34.txt" and w[1].player == 2 and w[1].append == false,
  w[1] and w[1].name)
local head, body = w[1].data:match("^(CF1 cd34 %d+)\n(.*)$")
check("it says the reply's length in bytes, then the whole reply", head == "CF1 cd34 " .. #scan and body == scan, head)
local uni = string.rep("é漢🚂", 3000)
local wu = file_reply(uni)
local n = tonumber(wu[1].data:match("^CF1 cd34 (%d+)\n"))
check("multi-byte text: the length counts bytes", n == #uni and n > utf8.len(uni), n)
local parted = file_reply('{"ok":true}', "CF1 ef56 1 2\n{\"op\":")
check("a request in parts answers once all parts are in", #parted == 0)
parted = file_reply('{"ok":true}', 'CF1 ef56 2 2\n"ping"}')
check("... then as a file", #parted == 1 and parted[1].name == "factorio-serf/replies/6666/ef56.txt", #parted)
written = {}
local plain = reply_parts('{"ok":true,"data":{}}')
check("a CC1 request still gets UDP replies", #plain == 1 and #written == 0)

print(FAILS == 0 and "ALL OK" or (FAILS .. " FAILED"))
os.exit(FAILS == 0 and 0 or 1)
