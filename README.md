# factorio-serf

**[The landing page and manual](https://alexnodeland.github.io/factorio-serf/)**: what it does, how to start, and
everything you can say to it.

A Factorio 2.1 character, the serf, that plays next to you and takes orders from chat. It plays by the same rules as
a human player: it walks, reaches, carries and crafts like one. It splits the work:
- **Opus** reads every chat line (one quick, low-effort call with the situation: what it's doing, its queue, what
  just failed), plans the jobs asynchronously, and can run a whole goal as a project.
- **Sonnet** answers the small questions code asks: is this order one of the fast paths below, and with what (which
  product, ore, tier, tech), and which fault a player means (`jev/quick_reader.py`).
- **Code** does everything exact in between, including what to do when a step fails.

On 22 October 2026 it launched a rocket from a fresh map after about 19 hours of play, with an Opus player giving
the orders; another serf launched from a midgame base running "beat the game" as its own project.

This is version 2. The first serf (Claude agents acting step by step) is on the `serf-v1` branch and tag
`serf-v1-final`.

**Needs:** Factorio 2.1.24 with Space Age (the last 2.0 version of the mod is 0.3.6, commit 43c75d6) and a Claude
subscription logged in to Claude Code on the same computer. Every player who wants a serf runs the app with their own
login. Nothing else: no API keys. MIT licensed.

See [docs/DESIGN.md](docs/DESIGN.md) for how the parts fit together.

## Play

Every player who wants a serf does this on their own computer:
1. Install [Claude Code](https://claude.com/claude-code) and log in with your own Claude account.
2. Install the app (Python 3.10 or newer and [pipx](https://pipx.pypa.io)):
   `pipx install git+https://github.com/alexnodeland/factorio-serf`
3. Download the mod from this fork's [releases](https://github.com/alexnodeland/factorio-serf/releases) (0.4.3, or
   the 0.4.8 pre-release for `/serf add` with a model and a profile, one-call belt lookups, the turrets lookup, big
   replies and file replies on a Mac, and a serf panel you can move; the mod portal has only 0.4.0, without this
   fork's features) and put the zip, still zipped, in Factorio's `mods` folder, with no other serf zip. Everyone in
   a game needs the same zip, and "Synchronize mods with server" can't fetch it, so copy the host's in by hand. In
   Steam, set Factorio's launch options to `--enable-lua-udp 27200`.
4. Start Factorio and load or join a game with Serf on. Run `serf`, then type `/serf add` in the game chat.

The app talks only to your own game, on your own Claude login, and drives only the serfs you added: in multiplayer
each player brings their own. The server needs the mod and nothing else.

On a Mac, use serf mod 0.4.4 or later. macOS won't send a UDP packet over 9 KB, and older mods send the game's
big replies (looks around a busy base) in bigger packets, so those never reach the app. If the game runs an older
mod, the app tells you so in chat. Until everyone in the game has 0.4.4, running
`sudo sysctl -w net.inet.udp.maxdgram=65535` in Terminal and restarting Factorio should get them through (it lasts
until the Mac restarts).

On a Mac, Factorio also crashes after about 9,900 UDP replies in one launch: each one leaks a system resource
(Factorio 2.1.25, [#19](https://github.com/alexnodeland/factorio-serf/issues/19)). With serf mod 0.4.7 the app asks
for its replies as files in Factorio's script-output folder instead, which sends nothing over UDP. Set
`FACTORIO_SCRIPT_OUTPUT` if your Factorio data folder isn't in the usual place, and `SERF_FILE_REPLIES=0` to keep UDP
replies. With an older mod in the game, the app polls the game fast only while a serf waits on a job, every second
while one is idle, and every 5 seconds with none in the game. A serf at work then still uses up the replies in an
hour or two, and restarting Factorio starts the count again.

From a checkout of this repo (for working on it): link `mod/factorio-serf` into your Factorio mods folder, start
Factorio with `--enable-lua-udp 27200`, then run:

```
.venv/bin/python -m jev.cli play --udp 27200            # single player, or a client in multiplayer
.venv/bin/python -m jev.cli play --rcon 127.0.0.1:27015 --password-file <file>   # a server you run
```

Talk to it with `@serf`, for example:
- `@serf red science stopped at [gps=..]`
- `@serf I need 20 inserters in the chest at [gps=..]`
- `@serf make gears off this belt [gps=..]`
- `@serf belt the coal from [gps=..] to the boiler at [gps=..]`
- `@serf research solar`
- `@serf swap the belts on the line at [gps=..] for red ones`
- `@serf set up an iron mine on the patch at [gps=..] and belt the ore to [gps=..]`
- `@serf two more just like it at [gps=..] and [gps=..]`
- `@serf catch 20 fish` (or `go fishing`, `bring me some fish`)

None of these need the planner: Sonnet reads the order (a few seconds) and code does it. A fishing order is read by
code alone: the serf walks to the nearest water with fish (within 256 tiles) and catches the raw fish asked for (20
with no number; each fish gives 5) from the shore, says what it caught, and hands them over when asked to bring them.
An order that only asks for fish (`bring me some fish`) and any other job that needs raw fish take it from storage
first, then fish for the rest. Anything it isn't sure of goes to the planner, which also looks over what the actor
built by itself when it has nothing else to do. A plan that doesn't get there sends the next one at max thinking
effort. Add `--no-think` to run with Sonnet and code only (also what happens when Opus hits a usage limit): chat then
follows plain rules (a line with `@serf` is an order, "stop" stops).

It gets materials the way a player in a bot base does. When it stands in (or within 40 tiles of) a logistic
network that has robots and holds the items, robots bring them. Otherwise it walks to chests, and it hand-crafts only
what isn't stored on its planet. Robots are tried again when chests can't be walked to. Personal logistics need
logistic robotics researched. When storage can't supply an item, it takes it off belts by hand before crafting or
mining: any belt carrying it up to 128 tiles away, in any direction, for up to 2 minutes per item it needs, stopping as
soon as it has enough. A belt farther than 128 tiles is never used (between its 16 search directions the reach drops
to about 125 tiles). It only takes items; it never moves, turns or removes a belt.

**Role tags** tell the serfs what a place is for: a map tag whose text starts with `serf:` and a role word (any
case; words after it are notes for people, `serf:mall main mall`). `serf:mall` marks a mall: every container and
machine output within 48 tiles of the tag. When a serf needs items, robots come first: when a logistic network it
stands in (or is within 40 tiles of) holds them, robots bring them and it walks nowhere. Then it goes to the malls on
its planet, every one of them, nearest first, however far away they are, and hand-crafts what they don't hold from
the ingredients they do. When the nearest mall is more than 100 tiles off and what it carries covers 40% or more of
the need, it crafts that much from its pockets first. A mall that holds none of what's needed costs no trip. Then it
gets the rest the usual way (the chests near where it's working, hand-crafting). It would rather wait than mine:
before it mines anything for an item a mall makes (a machine in the mall has that recipe set), and before any fetch,
craft or stocking gives up on such an item, it goes to that mall and waits up to 3 minutes, taking the output as it
comes, and says in chat what it's waiting for. Only then does it mine (or report the item short), and it says so. A
mall that doesn't make the item is no reason to wait, and a mall that gave nothing in its 3 minutes isn't waited on
again for that item for 5 minutes. Tags are read at most once a minute, and other `serf:` words mean nothing yet.
With no `serf:mall` tag nothing changes. This needs no new mod.

`serf:dump` marks a dump: the chests within 10 tiles of the tag (`serf:dumpster` isn't one). It's where a serf puts
the spares it carries. Before an order, while idle and before a hop to another planet (which stores everything first),
the spares go to the dumps on its planet, nearest first, however far away. When its pocket fills in the middle of a
step (mining, taking, emptying a chest), it uses a dump only within 150 tiles, and otherwise a chest near it, so a
step isn't broken up by long walks. If every dump is full, they go where they always did (a chest near the serf, else
a new one beside it) and the serf says in chat that the dump is full, at most once every 10 minutes. A dump inside a
mall is an easy mall: serfs put spares in its chests, and serfs needing items take them from there like any mall
chest, so a mall gets stocked with everyone's leftovers. A mall's chests with no dump over them never take spares
(except a chest a serf placed there itself for its spares), and what a serf took from a mall or dump in the last 10
minutes isn't a spare, so it never puts back what it just fetched. Every order's text for the planner names the dumps,
so `@serf put them in the dump` works. With no `serf:mall` or `serf:dump` tag nothing changes. This needs no new mod.

**Marked for removal:** things you mark with a deconstruction planner, it can find and pick up. `@serf clean up the
items marked for removal, put them in the mall` works: its planner looks up where the marked things are (how many, in
groups, with each one's position), picks up every marked thing in an area with what's inside, however many there are,
and never anything that isn't marked, then puts the items where you said. The same lookup finds ghosts (planned
buildings). With no place named it searches 128 tiles around the serf (256 at most), not the whole planet. This needs
no new mod.

It also answers game questions from this game's own recipes and the Factorio wiki: `@serf how do I make plastic?`,
`@serf what's on vulcanus?`. With mod 0.4.1 the answer opens in a window you can scroll and copy from (older mods: a
few chat lines only you see). Ctrl+Shift+J shows what it's doing and what's queued.

With a Todo List that has the serf's interface (the Todo-List mod plus the patch in `bench/live_mods/`, not yet in the
released mod), tasks assigned to the serf become its orders, and `@serf put the oil outpost on the todo list` adds one
(for the serf, for you, or for nobody, as you say).

**Your serf, your settings** (you pay for it, so you choose; nothing else changes):

| | at start | in chat |
|---|---|---|
| the planner's and chat reader's model (opus by default) | `serf --model sonnet` | `@serf use sonnet` |
| how hard the planner thinks | `serf --effort high` | `@serf set effort low`/`medium`/`high`/`max` |
| the quick reads' model (sonnet by default) | `serf --quick-model haiku` | `@serf set quick haiku` |
| show them | | `@serf settings` |

**Feedback:** start a chat line with `!` (`! it took my belts apart`) when something goes wrong. On a server with the
`serf-flags` service (see `hosting/`), that saves the world right then with your note and what every serf was doing,
for whoever works on the serf; your own app also notes it in your serf's log (`~/.local/state/jev/<time>/`).

Opus and Sonnet run through the local Claude Code login (the Agent SDK). Jev, TypeSafe's model, did Sonnet's part
until 2026-11-01; `lab/` holds the question tests from then.

### Playing on a server with friends

Every player who wants a serf brings their own: they install the app as above and run `serf` on their own computer,
with their own Claude login. In the game, `/serf add` brings yours in next to you (named `serf`, or `<you>-serf` if
someone else's already is). Your serf takes orders only from you, and to you it's always `@serf`. `@serf help` lists everything you can say to it in chat; `/serf help`, the /serf commands. Others can see it
work but can't spend your Claude usage (`@serf messaging anyone`, or starting with `serf --share`, lets anyone who
names it give it orders). The mod keeps serfs
from taking over each other, and the server can cap how many each player has (mod setting).

**Several serfs:** each `/serf add` brings in another, up to the server's cap (2 unless the host changes it), and one
`serf` app runs them all. Name them as you add them (`/serf add miner`). `@miner ...` talks to that one, `@serf ...`
to the one you're talking with (a new order goes to a free one if that one is busy), and `@mine ...` or `@team ...` to
all of your own. `@all ...` reaches every player's serfs: all of yours, plus other players' when messaging allows it.
`/serf remove miner` sends one away.

**Serfs talk to each other:** your serfs see each other (each one's profile, what it's doing and its queue) and can
message each other: tell one something, ask it something, or ask it to do a job. A job one serf asks of another goes
in that serf's queue after your own orders and Todo tasks, and the one that asked hears how it ended. Every message
shows in chat (`builder → miner (work): bring 50 iron plates to the chest at ...`). `@miner cancel #3` drops one
order from a serf's queue, whoever asked for it. Limits keep it from running up your usage: a serf working on
another's request can't pass work on, each serf sends at most a few messages every ten minutes, and only a few
requests can be open at once.

Who can message your serfs is up to you, and it's kept for every world:

- `@serf messaging own` (the default): your serfs, with each other.
- `@serf messaging anyone`: other players and their serfs too. Another player who names one of your serfs asks it
  for work, which runs after your own orders; they can change or stop only what they asked for, and they hear in
  chat how it ended. Other players' serfs can send yours notes, jobs and questions, a few every ten minutes per
  player. A question goes to the asked serf's planner, quoted and marked as the other player's serf's, and the answer
  goes back to the asker as a note. That part needs serf mod 0.4.2 or later in the game, for everyone in it; on an
  older mod, other players still can.
  Your `@all ...` also goes to one serf of each other player in the game, as a job that runs after their player's
  own orders, and `@all stop` tells each of them to drop what you asked for. Their player's own messaging setting
  decides whether their serf takes it. Settings, profile and help lines stay with your own serfs.
- `@serf messaging off`: no messages between serfs.

For your serfs and another player's to message each other, both of you need `@serf messaging anyone`, and the other
player needs a serf app with messaging (this one). Serfs never read each other's chat lines, so a serf talking to
another in chat reaches only the players. When your setting turns another player's serf away, you hear about it
privately in chat, once an hour per player.

**Profiles** give a serf a role: instructions its planner reads alongside its own, like a system prompt. A profile
shapes how a serf plans and what it favours; it never makes one turn down an order. Five are built in: `builder`,
`miner`, `defender` (turrets, walls, ammo and the research behind them), `gunner` (keeps the gun turrets loaded and
rebuilds destroyed ones; see below) and `ops` (looks at the whole base, finds what holds it back, and hands each fix to
the serf that suits it). A serf named like a profile starts with
it (`/serf add defender`), and each keeps the profile you gave it when you restart the app. You can also name the
profile and the model as you add one: `/serf add bob builder`, `/serf add bob sonnet`, or `/serf add bob sonnet
builder` (either order, any case). A model word (`opus`, `sonnet`, `haiku`, `fable`) is always the model; with none,
the serf runs on the app's default (Opus unless `serf --model` says otherwise). A profile named this way beats one
the serf's name would give it (`/serf add miner builder` gets builder), and it's kept just like
`@bob profile builder`. A profile that doesn't exist still brings the serf in, without it, and chat lists the ones
there are. A serf that's already here keeps its profile. This needs serf mod 0.4.5 or later; an older mod ignores the
extra words.

| | in chat |
|---|---|
| list them, and who has which | `@serf profiles` |
| give one to a serf, or take it away | `@miner profile builder`, `@miner profile none` |
| which one it has | `@miner profile` |
| read one | `@serf profile show defender` |
| make your own, or change it | `@serf profile new guard: Keep the north wall's turrets loaded...`, `@serf profile edit guard: ...` |
| delete yours | `@serf profile delete guard` |

**The gunner's turret watch:** a serf with the `gunner` profile checks every gun turret about once a minute while
it's idle, in code, with no model call. Each turret holding fewer magazines than the threshold (10 by default, at most
100, a turret's one stack) is loaded to it or more from storage, nearest first, with the kind of magazine it already
holds (else the best in storage). A turret takes one kind at a time, so one holding a kind that storage has none of
keeps it until it's used up, and the gunner says so once. It never crafts ammo or takes it from another turret: with
none in storage it says so once in chat, with a map ping to a low turret. Magazines it took and couldn't load yet (your
order came first, or a turret was out of reach) are loaded on a later round, not taken again. A destroyed turret (its ghost) gets one rebuild order for the planner, which any order of yours cancels, and
an order of yours stops a round at the next turret. With every turret full, a check is one lookup. It needs serf mod
0.4.6 to see every turret on the planet; with an older mod it covers the turrets within 96 tiles of the gunner and the
ones it has loaded before.

| | in chat |
|---|---|
| how many magazines each turret should hold | `@gunner set ammo 20` |
| pause the watch, resume it | `@gunner watch off`, `@gunner watch on` |
| what it's set to | `@gunner watch` |

`@gunner` is the serf's name, or any serf with the gunner profile; `@serf set ammo 20` reaches every gunner you have.
The settings are kept by serf name in `~/.config/factorio-serf/turret_watch.json`.

Your own profiles are plain text files in `~/.config/factorio-serf/profiles/` (first line: a one-line summary), kept
for every world; one named like a built-in replaces it for you. Which serf has which is in
`~/.config/factorio-serf/serfs.json` (`$FACTORIO_SERF_CONFIG` moves both). The built-ins are in `jev/data/profiles/`.

To host a world: [hosting/](hosting/README.md) (setup, tools, backups, the `!` collector, notes for a Claude Code
session that runs the server).

### Projects

A goal bigger than one plan runs as a project: `@serf project: automate green science`, `@serf beat the game`, or
any big order the planner decides needs several builds in a row. An Opus manager inside the serf then gives it one
order at a time, checks progress between them (research, machines by recipe, what's been made), keeps a journal,
and says when it's done or stuck. Your own orders go first; `@serf stop` ends the project, and its notes are kept, so
`@serf carry on with the project: ...` picks it up. The manager can save order sequences that worked as playbooks
(`library/playbooks.json`) for later projects.

## Test

```
.venv/bin/python bench/run.py --scenario bench/scenarios/t-starved.json --instance 53     # one scored run
.venv/bin/python bench/batch.py --tag mytag -P 5 t-deliver t-starved tbm-3                # many, in parallel
.venv/bin/python bench/loop.py --suite bench/suites/core.json --tag loop1 -P 5 --budget 40 --until 16:00
.venv/bin/python bench/report.py --tags loop1                                               # vs the serf
.venv/bin/python tests/timeline.py bench/runs/<run_id>                                      # what happened
```

The scenarios, scoring and scripted player are the same as factorio-serf's. Biters are always off in test worlds.

How far it gets into the game:

```
.venv/bin/python scripts/new_world.py campaign-w3 3003                  # a fresh peaceful Space Age world
.venv/bin/python bench/campaign.py --name p1 --world campaign-w3 --mode project --gen-hours 4 --gens 12 --instance 85
.venv/bin/python bench/campaign.py --name c1 --world campaign-w3 --mode strategist ...   # an outside Opus player instead
bench/ladder.sh 83 1 3 green oil blue purple                             # one order per rung, 3 rounds
.venv/bin/python bench/campaign_report.py                                # everything so far, as JSON
```

A campaign plays a world in generations (4 h each by default), each from the last one's save, or a new world when it
got nowhere; progress is probed every few minutes against a 0-10 milestone ladder (`jev/progress.py`: smelting,
power, red, green, oil, blue, purple, yellow, silo, rocket). Files go to `bench/campaigns/<name>/`.

### In-game checks on a Steam install

`tests/live_checks.py` drives a real headless server over RCON (no player, no planner, no model calls). The test
servers come from `scripts/instance.py`, which runs the install in `server/factorio` by default. On a machine with
only a Steam copy of Factorio, name that install with `FACTORIO_SERF_INSTALL` (the folder holding `bin/` and `data/`):

```
export FACTORIO_SERF_INSTALL=~/.local/share/Steam/steamapps/common/Factorio   # snap Steam: ~/snap/steam/common/.local/share/Steam/...
.venv/bin/python scripts/instance.py newstage /tmp/serf-test/test.zip          # a fresh test map, biters off
.venv/bin/python tests/live_checks.py --instance 61 --stage /tmp/serf-test/test.zip --only queue,abort
```

- **The variable:** only the install's `bin/` and `data/` are used. Unset, everything is as before (`server/factorio`).
- **newstage:** writes a new map to the path you give it, so no save of yours is needed or touched. `queue` and `abort`
  need nothing on the map; most other checks build near spawn, and some need the crew-test stage, a save that isn't in this repo.
- **The try-outs:** `mallfar`, `mallpart`, `mallplanner`, `mallwait` (malls, `serf:mall` tags) and `beltfar`,
  `beltnone` (grabbing off belts with `belt_search`) and `pickmarked` (picking up 42 furnaces marked for removal,
  past the 40 one lookup lists, and none of the unmarked ones beside them) and `dumptidy` (full pockets, a
  chest beside the serf and a `serf:dump` 300 tiles off: the spares go to the dump, then to the chest once the dump is
  full) build their own fixture far from spawn and
  run on a newstage map, with no model calls. `mallwait` waits out the real 3-minute mall wait, so it takes about 4
  minutes.
- **The slots:** instance K is its own folder `server/instances/K` (git-ignored), game port 34200+K and RCON 27100+K on
  127.0.0.1, with a random password. Use slots 60-69 (`live_checks.py` takes no other), at most two at a time (61 and 62 on a desktop), and never two
  runs on one slot: starting a slot stops whatever server holds it.
- **Never point them at:** your own Factorio data folder (`~/.factorio`, `~/snap/steam/common/.factorio` for snap
  Steam, or `~/Library/Application Support/factorio` on a Mac: your saves, mods and config; `instance.py` refuses an
  install or a stage save there), a running game of yours, a shared server
  (`/opt/factorio`) or its slots, or UDP port 27200, where your own serf app listens. Test servers never open Lua UDP
  on 27200, and each is stopped by its own PID.

The real app can talk to a test server too, over RCON only, so it never touches your app's UDP 27200:

```
.venv/bin/python scripts/instance.py start 62 /tmp/serf-test/test.zip      # prints rcon_port and password_file
.venv/bin/python -m jev.cli play --rcon 127.0.0.1:27162 --password-file server/instances/62/rcon-password --no-think
.venv/bin/python scripts/instance.py stop 62
```

The mod's `chat` op (RCON only) injects a line as if a player said it; `@serf help` is answered by code, with no model
call, and every line the serf says lands in its log (`~/.local/state/jev/<time>/actor.jsonl`, kind `say`).

## Encoding lab

Each lab replays Jev's decisions on hand-labelled cases, without starting the game:

```
.venv/bin/python lab/eval_chat.py         # chat sorting (CHAT_SET=chat_holdout.jsonl for the check set)
.venv/bin/python lab/eval_recovery.py     # what to do after a failed step
.venv/bin/python lab/eval_changes.py      # does a mid-job message change the plan
.venv/bin/python lab/eval_quick.py        # quick builds: product, count, output, refusals (--holdout for the check set)
.venv/bin/python lab/eval_belt.py         # is it a belt job
.venv/bin/python lab/eval_research.py     # which research
```

`bench/digest.py <tag>` summarises a loop: time per order, where the time went, Jev's low-confidence calls to label,
and the lessons Opus wrote.

## Layout

| Path | What |
|---|---|
| `jev/actor.py` | the character's loops: chat, orders, plans, recovery, verifying, fast playbooks |
| `jev/decide.py` | the core Jev questions (state encodings and options) |
| `jev/fastpaths.py` | the actor's own paths for common orders (tried before Opus), and Opus's background reviews of them |
| `jev/quickbuild.py`, `quickbelt.py`, `quickmine.py`, `quickcopy.py` | what Jev is asked and how code lays it out for each path |
| `jev/craft.py` | how many of a building can be had from storage, machine outputs and crafting |
| `jev/thinker.py` | Opus: tools, prompt, plan submission |
| `jev/world.py` | scan → belt lines, feeders, machine states, faults with fixes, summaries |
| `jev/steps.py` | plan steps → mod actions (fetching, power, routing, building ghosts) |
| `jev/lint.py` | the plan checker |
| `jev/router.py` | multi-belt router (undergrounds, tiers, kits) |
| `jev/blueprints.py`, `jev/blueprints/` | built-in, game-tested blocks |
| `jev/library.py` | the agent layer: lessons and designs Opus writes, playbooks the project manager writes |
| `jev/project.py` | projects: the Opus manager that turns a big goal into orders |
| `jev/progress.py` | how far into the game a world is (probe, milestones, rates) |
| `mod/factorio-serf/` | the mod (forked), plus `scan`, `grab`, `query`, ingredient fetching and pole wiring |
| `bench/`, `lab/`, `tests/` | testing |
