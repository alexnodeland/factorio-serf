"""Play: put the serf into a running game and let it take orders from chat.

    serf                                     # installed with pip or pipx: the same as play --udp 27200

    # single player (or a multiplayer client): start Factorio with --enable-lua-udp 27200, load a game
    .venv/bin/python -m jev.cli play --udp 27200
    # a server you run: RCON
    .venv/bin/python -m jev.cli play --rcon 127.0.0.1:27015 --password-file server/rcon-password
Options: --name serf, --no-think (Sonnet + code only, no Opus), --effort for the thinker, --capture DIR (players'
orders become test cases, and a "!" line in chat saves a flag for the developer: jev/capture.py), --note TEXT (said
after the greeting: what changed since the last restart).
Over UDP one app runs all of the player's serfs (jev/team.py): each /serf add brings in another, up to the server's
cap; name them with /serf add <name> and talk to one with @<name>, to whichever is free with @serf, to all with @all.
Logs go to ~/.local/state/jev/<time>/ (actor.jsonl, quick.jsonl; over UDP, one folder per serf). The library
(lessons, designs) is JEV_LIBRARY, <repo>/library, or ~/.local/share/factorio-serf/library for an installed app.
Ctrl-C stops it; the characters stay in the game.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import signal
import sys
import time
from pathlib import Path

from .actor import MODELS, Actor
from .game import Game
from .rcon import Crew, GameError, Rcon
from .quick_reader import reader


async def play(a) -> None:
    if a.rcon:
        host, port = a.rcon.rsplit(":", 1)
        pw = Path(a.password_file).read_text().strip() if a.password_file else a.password
        r = Rcon(host, int(port), pw)
        await r.connect()
        g = Game(Crew(r), a.name or "serf", idle_when_empty=True)
        spawn = {"client": "rcon"}
    else:
        from .udp import UdpCrew
        u = UdpCrew(a.udp)
        await u.connect()
        return await play_own(a, u)
    state = Path.home() / ".local" / "state" / "jev" / time.strftime("%Y%m%d-%H%M%S")
    state.mkdir(parents=True, exist_ok=True)
    jev = reader(log_path=state / "quick.jsonl")
    if a.quick_model:
        jev.model = MODELS.get(a.quick_model, a.quick_model)
    await g.start(**spawn)
    if g.away:
        # sent away in an earlier session: it stays away until a player calls it back
        print(f"{g.name} is away (a player sent it off); waiting for /serf join", flush=True)
        while True:
            ev = await g.events.get()
            if ev.get("agent") == g.name and ev.get("type") == "joined":
                g.away = False
                break
    actor = Actor(g, jev, state, g.name, think=not a.no_think, thinker_effort=a.effort)
    actor.share = a.share
    if a.model:
        actor.set_model(MODELS.get(a.model, a.model))
    if a.rcon and a.password_file:  # a server's serf: its open orders survive a restart of this app
        actor.orders_path = Path(a.password_file).resolve().parent / f"{g.name}-orders.json"
    if a.capture:
        if not a.rcon:
            raise SystemExit("--capture needs --rcon (the save is the server's /server-save)")
        from .capture import Capture
        saves = Path(a.server_saves) if a.server_saves else Path(a.password_file).resolve().parent / "saves"
        world = next((z.stem for z in sorted(saves.glob("*.zip")) if not z.name.startswith("live-")), "")
        cap = Capture(r.command, Path(a.capture), saves, world=world, log_path=state / "actor.jsonl")
        actor.on_new_order, actor.on_order_end, actor.on_flag = cap.order, cap.end, cap.flag
        print(f"capturing players' orders as test cases in {a.capture} (world {world})", flush=True)
    await actor.start()
    who = f"{g.you}'s serf" if g.you else "a serf"
    talk = f"{g.you}: talk to me with @serf" if g.you else f"talk to me with @{g.name}"
    hello = [f"{g.name} here, {who} ({actor.settings_words()}). {talk}; /serf leave sends me away, /serf join "
             f"brings me back. @serf help lists the rest."]
    if a.note:  # live testing: what changed since the last restart
        hello.append(f"[update] {a.note}")
    for line in hello:
        await g.say(line)
    actor.log({"kind": "greeting", "text": "\n".join(hello)})  # (not "say": its words aren't a reply to anyone)
    log_game_lines(actor, g)
    print(f"{g.name} is in the game. Logs: {state}. Ctrl-C to stop.", flush=True)
    stop = asyncio.Event()
    stop_on_signals(stop)
    await stop.wait()
    print("stopping... (Ctrl-C again quits at once)", flush=True)
    await actor.stop()
    await g.stop()
    await jev.close()
    print(f"jev: {jev.stats.as_dict()}", flush=True)
    if actor.thinker:
        print(f"thinker: {actor.thinker.stats}", flush=True)


def log_game_lines(actor: Actor, g: Game) -> None:
    """Every line the serf says in game goes in its log as a "say" record. Actor.say logs its own lines; lines said
    straight through Game.say (the @serf help list, which mustn't count as talk) were missing from the log, so a
    reply seen in game couldn't be found afterwards. Actor.say's own lines aren't logged twice."""
    raw = g.say

    async def say(text: str) -> None:
        if text is not actor.last_said:
            actor.log({"kind": "say", "text": text, "direct": True})
        await raw(text)
    g.say = say


async def play_own(a, crew) -> None:
    """A player's own app (UDP): their serfs in this world, one actor each (jev/team.py). It takes over the serfs
    they already have here, then each /serf add brings in another, up to the server's cap."""
    from .game import Hub
    from .team import Team
    state = Path.home() / ".local" / "state" / "jev" / time.strftime("%Y%m%d-%H%M%S")
    state.mkdir(parents=True, exist_ok=True)
    jev = reader(log_path=state / "quick.jsonl")
    if a.quick_model:
        jev.model = MODELS.get(a.quick_model, a.quick_model)
    hub = Hub(crew)
    await hub.start()
    team = Team(hub, jev, state, think=not a.no_think, effort=a.effort, model=a.model, share=a.share, wanted=a.name,
                note=a.note)
    stop = asyncio.Event()
    stop_on_signals(stop)
    try:
        await team.run(stop)
    finally:
        await hub.stop()
        await jev.close()
    print(f"jev: {jev.stats.as_dict()}", flush=True)


def stop_on_signals(stop: asyncio.Event) -> None:
    """Ctrl-C (or TERM) stops the app cleanly; a second one quits at once. (12-17: with the game not answering, the
    clean stop waited on it, and Ctrl-C again did nothing.) The serf's model processes end with it: they are in the
    terminal's process group, and their input closes when this process goes."""
    loop = asyncio.get_running_loop()

    def hit() -> None:
        if stop.is_set():
            print("quitting now", flush=True)
            os._exit(130)
        stop.set()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, hit)


async def own_serf(g: Game, wanted: str | None) -> str | None:
    """A player's own app: take over their serf in this world, or wait for /serf add and bring one in there. Returns
    the model a "/serf add sonnet" asked for."""
    def waiting():
        print(f"connected to {g.you or 'your game'}'s Factorio. In the game, type /serf add to bring in your serf.",
              flush=True)
    while True:
        ev = await g.pick_serf(wanted, waiting, not_names=MODELS)
        try:
            if ev is None:
                await g.spawn()
            else:
                await g.spawn(position=ev.get("position"), surface=ev.get("surface"))
            break
        except GameError as e:  # a name another player's serf has, or the server's limit
            wanted = None
            try:
                await g.call("tell", player=g.you, text=f"[serf] Couldn't bring in {g.name}: {e}")
            except Exception:  # noqa: BLE001
                pass
    while not g.chat.empty():  # what was said before it arrived isn't for it
        g.chat.get_nowait()
    asked = (ev or {}).get("name")
    return asked if asked in MODELS else None


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    pl = sub.add_parser("play")
    pl.add_argument("--udp", type=int, nargs="?", const=27200, default=27200)
    pl.add_argument("--rcon", help="host:port")
    pl.add_argument("--password-file")
    pl.add_argument("--password")
    pl.add_argument("--name", help="the serf's name (default: what /serf add names, else serf, else <you>-serf)")
    pl.add_argument("--model", help="the planner's and chat reader's model: opus (default), sonnet, haiku, fable or a "
                    "full model id; '@serf use sonnet' in chat changes it")
    pl.add_argument("--quick-model", help="the model for quick questions (default sonnet)")
    pl.add_argument("--share", action="store_true", help="take orders from any player who names this serf (default: "
                    "only from you; each player brings their own)")
    pl.add_argument("--capture", metavar="DIR", help="save each player's order with a save of the world as a test case "
                    "(jev/capture.py); RCON only")
    pl.add_argument("--server-saves", metavar="DIR", help="where the server writes /server-save (default: the "
                    "password file's folder + /saves, as for scripts/instance.py servers)")
    pl.add_argument("--note", help="said in game after the greeting (live testing: what changed since the restart)")
    pl.add_argument("--no-think", action="store_true")
    pl.add_argument("--effort", help="how hard the planner thinks: low, medium, high or max; '@serf set effort high' "
                    "in chat changes it")
    a = p.parse_args()
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    asyncio.run(play(a))


def serf() -> None:
    """The `serf` command of an installed app: `serf` alone plays over UDP 27200; `serf --name bob` and the like take
    play's options."""
    if len(sys.argv) < 2 or sys.argv[1].startswith("-"):
        sys.argv.insert(1, "play")
    main()


if __name__ == "__main__":
    main()
