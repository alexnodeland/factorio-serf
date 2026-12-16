"""Several serfs for one player's own app (UDP). The mod knows a player's app as one client, so one app runs all of
that player's serfs: one game link (game.Hub) and one actor per serf. `/serf add` brings in another, up to the
server's cap (the mod setting "serfs per player", 2 unless the host changes it); `/serf remove` ends one. With one
serf the app behaves as it always did.

Who acts on a chat line (`route`):
- the owner names serfs (`@miner`, or `miner ...` as the first word): those serfs;
- `@all`: every serf;
- a settings line (`@serf use sonnet`, `@serf set effort low`): every serf;
- a map ping: the serf that just asked for one, else as below;
- anything else from the owner (`@serf ...`, a follow-up, a stop): the serf they're talking with, the one they named
  or that spoke last, so a bare "stop" goes to whichever serf spoke last (name the serf, or say "@all stop"). It
  reads the line once (one model call, not one per serf). When the line is a new order and that serf is busy, a
  free serf takes it (Actor._on_chat asks `free_other`); with none free it queues there;
- one of the player's own serfs talking: context for the others, never an order or a reply;
- another player: every serf, which applies its own rules (orders only from its owner unless --share).
The serfs that don't act on a line still hear it, as context.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass
from pathlib import Path

from .actor import MODELS, PING, Actor, names_serf, parse_settings
from .game import Game, Hub, serf_name
from .rcon import GameError

log = logging.getLogger(__name__)

PING_FOR = 300  # seconds a serf's "ping where you want it" waits for the ping (the actor's own window)


@dataclass
class Seat:
    """What `route` needs to know about one serf."""
    name: str
    busy: bool = False
    away: bool = False
    touched: float = 0.0  # when the owner last named it or it last spoke
    asked_ping: float = 0.0  # when it last asked for a ping (0: never)


def route(speaker: str, msg: str, owner: str | None, seats: list[Seat], now: float) -> tuple[set[str], str]:
    """The serfs that act on a chat line, and why. `seats` in the order the serfs came in (a tie goes to the
    earliest). The rest hear the line as context."""
    names = [s.name for s in seats]
    if len(seats) <= 1:
        return set(names), "only"
    if speaker in names:
        return set(), "sibling"
    if owner and speaker != owner:
        return set(names), "other player"
    # with several serfs "@serf" means "one of my serfs", so a serf actually called "serf" is reached by @serf as well
    named = {s.name for s in seats if s.name.lower() != "serf" and names_serf(msg, s.name)}
    if named:
        return named, "named"
    if re.search(r"@all\b", msg, re.I):
        return set(names), "all"
    if parse_settings(msg) and re.search(r"@serf\b", msg, re.I):
        return set(names), "settings"
    here = [s for s in seats if not s.away] or seats
    if PING.fullmatch(msg):
        asking = [s for s in here if s.asked_ping and now - s.asked_ping < PING_FOR]
        if asking:
            return {max(asking, key=lambda s: s.asked_ping).name}, "ping asked for"
    focus = max(here, key=lambda s: s.touched)  # max keeps the first of equals: the earliest serf
    return {focus.name}, "focus"


def busy(a: Actor) -> bool:
    return a._busy() or bool(a.project and a.project.active)


class Team:
    """The player's serfs in this world, run by one app."""

    def __init__(self, hub: Hub, jev, state: Path, *, think: bool = True, effort: str | None = None,
                 model: str | None = None, share: bool = False, wanted: str | None = None, note: str | None = None):
        self.hub, self.jev, self.state = hub, jev, state
        self.think, self.effort, self.model, self.share = think, effort, model, share
        self.wanted, self.note = wanted, note
        self.actors: dict[str, Actor] = {}  # in the order they came in
        self.touched: dict[str, float] = {}
        self.away: dict[str, tuple[Game, asyncio.Task]] = {}  # serfs sent off, waiting for /serf join
        self._tasks: list[asyncio.Task] = []
        self._expect = 0  # serfs being taken over at start (so the first one's greeting already counts the others)
        hub.route = self._route

    # ------------------------------------------------------------------ chat
    def seats(self) -> list[Seat]:
        return [Seat(n, busy(a), bool(a.g.away), max(self.touched.get(n, 0.0), a.last_said_t or 0.0),
                     a.asked_ping[0] if a.asked_ping else 0.0) for n, a in self.actors.items()]

    def _route(self, c: dict) -> tuple[set[str], str]:
        speaker, msg = str(c.get("player") or "?"), str(c.get("message") or "")
        acting, why = route(speaker, msg, self.hub.you, self.seats(), time.time())
        if why in ("named", "focus", "ping asked for"):
            now = time.time()
            for n in acting:
                self.touched[n] = now
        return acting, why

    def free_other(self, a: Actor) -> Actor | None:
        """Another serf with nothing to do, for a new order `a` can't start now (the earliest such serf)."""
        for n, b in self.actors.items():
            if b is not a and not busy(b) and not b.g.away:
                self.touched[n] = time.time()
                return b
        return None

    # ------------------------------------------------------------------ serfs in and out
    async def run(self, stop: asyncio.Event) -> None:
        owned = [a for a in await self.hub.owned() if not self.wanted or a.get("name") == self.wanted]
        self._expect = len(owned)
        for agent in owned:  # serfs this player already has in the world: taken over
            await self._add_safely(agent["name"])
        self._expect = 0
        if not self.actors:
            self._waiting()
        self._tasks += [asyncio.create_task(self._adds()), asyncio.create_task(self._removals())]
        await stop.wait()
        print("stopping...", flush=True)
        await self.stop()

    def _waiting(self) -> None:
        print(f"connected to {self.hub.you or 'your game'}'s Factorio. In the game, type /serf add to bring in your "
              "serf.", flush=True)

    async def _tell(self, text: str) -> None:
        try:
            await self.hub.call("tell", player=self.hub.you, text=text)
        except Exception:  # noqa: BLE001
            pass

    async def _adds(self) -> None:
        """A player's /serf add (the mod only sends one while they're under the server's cap)."""
        while True:
            ev = await self.hub.adds.get()
            try:
                await self._add_from(ev)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001  (one failed add must not stop the next)
                log.exception("/serf add failed")
                await self._tell(f"[serf] Couldn't bring in a serf: {e!r}")

    async def _add_from(self, ev: dict) -> None:
        asked = ev.get("name")
        model = asked if asked in MODELS else None  # "/serf add sonnet": a serf on that model
        if model:
            asked = None
        if asked and (asked in self.actors or asked in self.away):
            await self._tell(f"[serf] {asked} is already here.")
            return
        try:
            taken = await self.hub.taken()
        except Exception:  # noqa: BLE001
            taken = set(self.actors)
        first = self.wanted if not self.actors else None
        name = serf_name(asked or first, self.hub.you or ev.get("player") or "", taken)
        await self._add_safely(name, ev, model)

    async def _add_safely(self, name: str, ev: dict | None = None, model: str | None = None) -> Actor | None:
        """add, and when anything fails the view goes and the player is told (a timeout, a planner that won't start)."""
        try:
            return await self.add(name, ev, model)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            log.exception("bringing in %s failed", name)
            if name not in self.actors and name not in self.away:
                for g in [g for g in self.hub.views if g.name == name]:
                    self.hub.drop(g)
            await self._tell(f"[serf] Couldn't bring in {name}: {e!r}")
            return None

    async def add(self, name: str, ev: dict | None = None, model: str | None = None) -> Actor | None:
        g = self.hub.view(name)
        try:
            if ev:
                await g.spawn(position=ev.get("position"), surface=ev.get("surface"))
            else:
                await g.spawn()
        except GameError as e:  # a name another player's serf has, or the server's limit
            self.hub.drop(g)
            await self._tell(f"[serf] Couldn't bring in {name}: {e}")
            return None
        if g.away:  # sent away in an earlier session: it stays away until a player calls it back
            print(f"{name} is away (a player sent it off); waiting for /serf join {name}", flush=True)
            self.away[name] = (g, asyncio.create_task(self._when_back(g, model)))
            return None
        return await self._start(g, model)

    async def _when_back(self, g: Game, model: str | None) -> None:
        while True:
            ev = await g.events.get()
            if ev.get("agent") == g.name and ev.get("type") == "joined":
                g.away = False
                self.away.pop(g.name, None)
                try:
                    await self._start(g, model)
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # noqa: BLE001
                    log.exception("starting %s failed", g.name)
                    self.hub.drop(g)
                    await self._tell(f"[serf] {g.name} couldn't start: {e!r}")
                return

    async def _start(self, g: Game, model: str | None) -> Actor:
        a = Actor(g, self.jev, self.state / g.name, g.name, think=self.think, thinker_effort=self.effort)
        a.share, a.team = self.share, self
        m = model or self.model
        if m:
            a.set_model(MODELS.get(m, m))
        await a.start()
        self.actors[g.name] = a
        you = self.hub.you
        who = f"{you}'s serf" if you else "a serf"
        if max(len(self.actors), self._expect) == 1:
            talk = f"{you}: talk to me with @serf" if you else f"talk to me with @{g.name}"
            leave = "/serf leave sends me away, /serf join brings me back"
        else:
            talk = f"{you or 'you'}: @{g.name} for me, @serf for whichever of us is free, @all for all of us"
            leave = f"/serf leave {g.name} sends me away, /serf join {g.name} brings me back"
        await g.say(f"{g.name} here, {who} ({a.settings_words()}). {talk}; {leave}. A line starting with ! is a note "
                    "for the developers.")
        if self.note:  # live testing: what changed since the last restart
            await g.say(f"[update] {self.note}")
        print(f"{g.name} is in the game. Logs: {self.state / g.name}. Ctrl-C to stop.", flush=True)
        return a

    async def _removals(self) -> None:
        """/serf remove: the mod has taken the character away; its actor stops."""
        while True:
            ev = await self.hub.removed.get()
            name = ev.get("agent")
            try:
                waiting = self.away.pop(name, None)
                if waiting:  # removed while away: it never started
                    waiting[1].cancel()
                    self.hub.drop(waiting[0])
                a = self.actors.pop(name, None)
                if a:
                    self.hub.drop(a.g)
                    await a.stop()
                if a or waiting:
                    print(f"{name} was removed by {ev.get('by') or 'a player'}.", flush=True)
                    if not self.actors and not self.away:
                        self._waiting()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("stopping %s failed", name)

    async def stop(self) -> None:
        self._tasks += [t for _, t in self.away.values()]
        for t in self._tasks:
            t.cancel()
        for t in self._tasks:
            try:
                await t
            except BaseException:
                pass
        for a in list(self.actors.values()):
            await a.stop()
            await a.g.stop()
            if a.thinker:
                print(f"{a.name} thinker: {a.thinker.stats}", flush=True)
