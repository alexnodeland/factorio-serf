"""The game link: RCON calls to the mod, a poll loop that turns chat and job results into events, and helpers to run
one action and wait for its result."""
from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Callable

from .rcon import Crew, GameError, Rcon, RconError

log = logging.getLogger("jev.game")

# ops that read one surface and take it as `surface` (most default to nauvis): they get the character's own planet
# (live test on Vulcanus: "what's in storage" listed Nauvis's chests, so a prefetch went after drills Vulcanus didn't
# have)
SURFACE_OPS = {"query", "audit", "alerts", "vitals", "ghosts", "blockers", "diagnose", "copy", "paste", "order",
               "network", "find_space", "zone", "sources", "check", "belt_items", "progress", "calc", "tags",
               "belt_search"}


GPS = re.compile(r"\[gps=\s*(-?[\d.]+)\s*,\s*(-?[\d.]+)\s*\]")  # [gps=x,y]: no planet named


# Lookups (they change nothing in the world): one that gets no answer is asked again once the game answers polls
# again, instead of failing the order it was for (12-16: one scan reply that never came failed a whole order).
LOOKUPS = frozenset({"ping", "list", "observe", "ghosts", "blockers", "alerts", "vitals", "blueprint_info", "network",
                     "calc", "find_space", "sources", "check", "self", "nearby", "power_check", "map", "find", "stored",
                     "trace", "pipes", "world", "recipes", "techs", "production", "query", "scan", "inspect",
                     "belt_items", "progress", "marks", "belt_search"})


def serf_name(asked: str | None, player: str, taken: set[str]) -> str:
    """The name for a new serf: what the player asked for, else "serf", else "<player>-serf" (then -2, -3...).
    `taken` is every name in use, the asking app's own serfs included."""
    if asked:
        return asked
    base = re.sub(r"[^\w-]", "", player) or "player"
    for n in ["serf", f"{base}-serf"] + [f"{base}-serf{i}" for i in range(2, 50)]:
        if n not in taken:
            return n
    return f"{base}-serf{int(time.time()) % 10000}"


# How long between polls. Each poll's reply is one UDP send from the game, and Factorio on a Mac dies after about
# 9,900 of those in one launch (#19): polling 4 times a second used them up in 1.5 hours of play, serfs idle or away.
# So the app polls fast only while a step waits on a job's result (a new wait polls at once), and slowly otherwise.
POLL_IDLE = 1.0  # a serf here with no job result awaited (chat is heard within a second)
POLL_REST = 5.0  # no serf here (none yet, or all sent away), or nobody in the game


def poll_pause(busy_secs: float, empty: bool, views: list["Game"]) -> float:
    """Seconds until the next poll, for the serfs `views` this poll is for."""
    if empty:
        return POLL_REST
    if any(g._waiters for g in views):
        return busy_secs
    if any(not g.away for g in views):
        return max(busy_secs, POLL_IDLE)
    return max(busy_secs, POLL_REST)


async def rest(hurry: asyncio.Event, secs: float) -> None:
    """Sleep `secs`, or less if a step starts waiting on a job's result meanwhile."""
    try:
        await asyncio.wait_for(hurry.wait(), secs)
    except asyncio.TimeoutError:
        pass
    hurry.clear()


class Game:
    def __init__(self, crew: Crew, name: str = "serf", poll_secs: float = 0.25, idle_when_empty: bool = False):
        self.crew, self.name, self.poll_secs = crew, name, poll_secs
        # Nobody connected: a server that auto-pauses still runs a tick for each command it gets, so polling 4 times a
        # second kept an empty live world moving at ~4 ticks/s, biters included. With idle_when_empty the app polls
        # every 5 s and its board, todo and watch loops rest until someone joins.
        self.idle_when_empty, self.empty = idle_when_empty, False
        self.players: int | None = None
        self.chat: asyncio.Queue = asyncio.Queue()
        self.events: asyncio.Queue = asyncio.Queue()
        self._waiters: dict[int, asyncio.Future] = {}
        self._results: dict[int, dict] = {}  # results that arrived before anyone waited for them
        self._hurry = asyncio.Event()  # a step waits on a job's result: poll now (own poll loop only)
        self._task: asyncio.Task | None = None
        self.tick = 0
        self.last_poll = 0.0
        self.hub: "Hub | None" = None  # the one poll loop, when this is one of several serfs' views (it polls for all)
        self.big_replies_lost = False  # an older mod on a Mac: replies over 9 KB never arrive (jev/udp.py)
        self.away = False  # a player sent the character away (/serf leave); /serf join brings it back
        self.surface: str | None = None  # the character's planet, from its last self report or hop
        # a player's own app (UDP): that player's name and this app's client id ("p<index>"), from the first poll;
        # None over RCON, where the app may serve anyone
        self.you: str | None = None
        self.client: str | None = None

    @classmethod
    async def connect(cls, host: str, port: int, password: str, name: str = "serf") -> "Game":
        rcon = Rcon(host, port, password)
        await rcon.connect()
        return cls(Crew(rcon), name)

    async def call(self, op: str, timeout: float = 30, **kw):
        if op in SURFACE_OPS and "surface" not in kw and self.surface:
            kw["surface"] = self.surface
        try:
            r = await self.crew.call(op, timeout=timeout, **kw)
        except RconError as e:
            if op not in LOOKUPS or "no reply" not in str(e):
                raise
            src = self.hub or self
            if self.big_replies_lost and src.last_poll and time.time() - src.last_poll < 3:
                # the game answers polls, and this Mac loses an older mod's big replies: asked again, it's lost again
                raise RconError(f"no reply to {op} while the game answers: likely too big to reach this Mac (serf "
                                "mod 0.4.4 fixes it)") from e
            # a lost packet (the polls still get answers: ask again at once) or a paused game (a menu, a save, a
            # player joining: ask again when it runs)
            log.warning("no reply to %s; asking again once the game answers", op)
            await self.answering()
            r = await self.crew.call(op, timeout=timeout, **kw)
        if op == "hop" and isinstance(r, dict) and r.get("surface"):
            self.surface = r["surface"]
        return r

    async def answering(self, limit: float = 900) -> bool:
        """Until the game answers polls again: at once after a lost packet, when it runs again after a pause (up to
        `limit` seconds). False if it didn't, or nothing polls (then there's nothing to wait for)."""
        src = self.hub or self
        t0 = time.time()
        while src.last_poll and time.time() - t0 < limit:
            if time.time() - src.last_poll < 3:
                return True
            await asyncio.sleep(1)
        return False

    async def start(self, spawn: bool = True, **spawn_args) -> None:
        """Spawn (or take over) the character. Over RCON pass client="rcon" (the default); over UDP the mod sets
        the client and owner from the packet, so pass nothing."""
        if spawn:
            await self.spawn(**spawn_args)
        d = await self.call("poll")  # start the feed now: no stale chat
        if isinstance(d, dict):
            self.you, self.client = d.get("you"), d.get("client")
        self._task = asyncio.create_task(self._poll_loop())

    async def spawn(self, **spawn_args) -> None:
        args = {"client": "rcon", **spawn_args} if not hasattr(self.crew, "port") else dict(spawn_args)
        d = await self.call("spawn", name=self.name, **args)
        self.away = bool(isinstance(d, dict) and d.get("away"))
        if not self.away:
            try:
                await self.me()  # its planet, for the surface ops
            except Exception:  # noqa: BLE001
                pass

    async def pick_serf(self, wanted: str | None, on_wait=None, not_names=()) -> dict | None:
        """A player's own app: the serf to run. Theirs if they already have one in this world (taken over at once,
        the return is None); else it waits for the player's /serf add and returns that event. The name is the one they
        typed, else `wanted`, else "serf" while it's free, else "<player>-serf" (in multiplayer each player brings
        their own, and the mod refuses a name another player's serf has). Words in `not_names` (model names:
        "/serf add sonnet") aren't taken as a name."""
        agents = (await self.call("list")).get("agents") or []
        mine = [a for a in agents if a.get("client") == self.client]
        if wanted and any(a["name"] == wanted for a in mine) or (not wanted and mine):
            self.name = wanted or mine[0]["name"]
            return None
        if on_wait:
            on_wait()
        while True:
            ev = await self.events.get()
            if ev.get("type") != "add":
                continue
            # every name in use (none of this app's are: it has none yet, or it would have taken one over above)
            taken = {a["name"] for a in (await self.call("list")).get("agents") or []}
            asked = ev.get("name") if ev.get("name") not in not_names else None
            self.name = serf_name(asked or wanted, self.you or ev.get("player") or "", taken)
            return ev

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except BaseException:
                pass
        try:  # (briefly: a game that doesn't answer mustn't hold up stopping the app)
            await self.call("cancel", timeout=self.STOP_WAIT, agent=self.name, reason="stopped")
        except Exception:
            pass

    async def _poll_loop(self) -> None:
        while True:
            try:
                d = await self.call("poll", timeout=15)
                self._took(d)
                for c in d.get("chat") or []:
                    await self.chat.put(c)
                for ev in d.get("events") or []:
                    await self.events.put(ev)
                self._take_results((d.get("results") or {}).get(self.name) or [])
            except asyncio.CancelledError:
                raise
            except (GameError, RconError, asyncio.TimeoutError) as e:
                log.warning("poll failed: %r", e)
                await asyncio.sleep(1)
            await rest(self._hurry, poll_pause(self.poll_secs, self.empty, [self]))

    def _took(self, d: dict) -> None:
        """What every poll says about the game itself (the same for every serf of the app)."""
        self.last_poll = time.time()
        self.tick = d.get("tick", self.tick)
        self.empty = self.idle_when_empty and d.get("players") == 0  # a mod before this field: never empty
        self.players = d.get("players")  # players online (None from a mod before 0.3.5)

    def _take_results(self, rs: list | None) -> None:
        """This serf's job results: to whoever waits for the job, else kept until someone does."""
        for r in rs if isinstance(rs, list) else []:
            data = r.pop("data", None)
            if isinstance(data, dict):
                for k, v in data.items():
                    r.setdefault(k, v)
            jid = r.get("id")
            fut = self._waiters.pop(jid, None)
            if fut and not fut.done():
                fut.set_result(r)
            else:
                self._results[jid] = r


    # ------------------------------------------------------------------ actions
    async def act(self, actions: list[dict], replace: bool = False) -> list[int]:
        d = await self.call("act", agent=self.name, actions=actions, replace=replace)
        return d.get("job_ids") or []

    async def wait_job(self, jid: int, timeout: float = 300) -> dict:
        if jid in self._results:
            return self._results.pop(jid)
        fut = asyncio.get_running_loop().create_future()
        self._waiters[jid] = fut
        (self.hub or self)._hurry.set()  # (the poll may be resting a second or more)
        try:
            return await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            self._waiters.pop(jid, None)
            return {"id": jid, "ok": False, "msg": f"timed out after {timeout:.0f}s", "timeout": True}

    STOP_WAIT = 3.0  # seconds the stop's last call to the game may take
    QUEUE_WAIT = 600.0  # longest an action waits in the mod's queue behind other jobs before giving up
    CRAFT_CAP = 18 * 60.0  # a fetch or craft still crafting runs on past its timeout up to this (the mod stops jobs at 20 min)

    async def run(self, action: dict, timeout: float = 300, replace: bool = False,
                  queue_timeout: float | None = None) -> dict:
        """Queue one action and wait for its result: {ok, msg, ...}.

        The character does one job at a time and several tasks (the plan, keepers, restocks) queue into the same
        mod queue, so an action can wait behind another task's long job (p2: a restock insert waited 240 s behind a
        fetch hand-crafting 557 pipes and was reported as "timed out", though it never started). So `timeout` is how
        long the job may RUN; waiting in the queue counts separately, up to queue_timeout (default max(timeout, 10
        min)). Either way only this job is withdrawn, never the job of whoever is running ahead of it."""
        op = action.get("op")
        try:
            ids = await self.act([action], replace=replace)
        except GameError as e:
            return {"ok": False, "msg": str(e), "op": op}
        if not ids:
            return {"ok": False, "msg": "not queued", "op": op}
        jid = ids[0]
        try:
            return await self._wait_run(jid, op, timeout, queue_timeout)
        except asyncio.CancelledError:
            # our caller was stopped (an order cancelled, a task torn down): withdraw the job, or it runs on in the
            # mod with nobody waiting and everything queued behind it times out
            try:
                await asyncio.shield(self.cancel(f"{op}: its caller stopped", job=jid))
            except Exception:  # noqa: BLE001
                pass
            raise

    async def _wait_run(self, jid: int, op, timeout: float, queue_timeout: float | None) -> dict:
        qcap = queue_timeout if queue_timeout is not None else max(timeout, self.QUEUE_WAIT)
        t0 = time.monotonic()
        ran = None  # how long the mod says our job has been running
        ahead: dict = {}
        last_craft = None  # the crafting queue at the last extension
        while True:
            r = await self.wait_job(jid, min(10.0, max(1.0, timeout)))
            if not r.get("timeout"):
                return r
            st = await self._job_state(jid)
            if st is None:  # couldn't ask; fall back to wall-clock time since queueing
                if time.monotonic() - t0 > qcap + timeout:
                    break
                continue
            if st.get("running"):
                ran = st.get("secs", 0)
                craft = st.get("crafting")
                if ran >= timeout and op in ("fetch", "craft") and craft and craft != last_craft \
                        and ran < self.CRAFT_CAP:
                    # still hand-crafting, and getting on with it since the last look: a long craft isn't stuck
                    # (c1: 110 advanced circuits at 6 s each timed out at 300 s, five times in a row)
                    last_craft = craft
                    timeout = ran + 60
                elif ran >= timeout:
                    await self.cancel(f"{op} timed out", job=jid)
                    return {"id": jid, "ok": False, "op": op, "timeout": True,
                            "msg": f"timed out after {timeout:.0f}s"}
            else:
                ahead = st.get("ahead") or ahead
                if time.monotonic() - t0 >= qcap:
                    await self.cancel(f"{op} waited too long in the queue", job=jid)
                    what = ahead.get("what") or ahead.get("op") or "other jobs"
                    behind = f"job {ahead.get('id')} ({what}, running {ahead.get('secs', '?')}s)" if ahead else what
                    return {"id": jid, "ok": False, "op": op, "timeout": True, "queued": True,
                            "msg": f"timed out after {qcap:.0f}s waiting in the queue: never started, the character was "
                                   f"busy with {behind}" + (f" and {st['queued'] - 1} more queued ahead"
                                                            if st.get("queued", 0) > 1 else "")}
        await self.cancel(f"{op} timed out", job=jid)
        return {"id": jid, "ok": False, "op": op, "timeout": True, "msg": f"timed out after {timeout:.0f}s"}

    async def _job_state(self, jid: int) -> dict | None:
        """Our job running ({running, secs}) or not yet ({ahead: the running job, queued: queue length}); None if the
        mod couldn't be asked."""
        try:
            me = await self.call("self", agent=self.name, timeout=15)
        except (GameError, RconError, asyncio.TimeoutError):
            return None
        job = me.get("job") or {}
        if job.get("id") == jid:
            return {"running": True, "secs": job.get("secs", 0), "crafting": me.get("crafting")}
        return {"running": False, "ahead": job, "queued": me.get("queued", 0)}

    async def cancel(self, reason: str = "replanned", job: int | None = None) -> None:
        """Cancel the character's running job and everything queued, or only `job` (by id)."""
        kw = {"job": job} if job is not None else {}
        try:
            await self.call("cancel", agent=self.name, reason=reason, **kw)
        except GameError:
            pass

    async def say(self, text: str) -> None:
        if self.surface and self.surface != "nauvis":
            # a map ping without a planet opens Nauvis (live test on Vulcanus: "the bot pings always show nauvis")
            text = GPS.sub(lambda m: f"[gps={m.group(1)},{m.group(2)},{self.surface}]", text)
        try:
            await self.call("say", agent=self.name, text=text[:500])
        except GameError as e:
            log.warning("say failed: %r", e)

    async def status(self, **kw) -> None:
        """The line over the serf's head: cosmetic, so a game that doesn't answer (closed, restarting) is no error
        (12-17: a refused UDP call here, right after an order failed, ended the loop that runs orders)."""
        try:
            await self.call("status", agent=self.name, **kw)
        except (GameError, RconError, asyncio.TimeoutError):
            pass

    # ------------------------------------------------------------------ reading
    async def me(self) -> dict:
        d = await self.call("self", agent=self.name)
        if isinstance(d, dict) and d.get("surface"):
            self.surface = d["surface"]
        return d

    async def scan(self, center=None, radius: int = 24, tiles: bool = False) -> dict:
        kw = {"radius": radius, "agent": self.name}
        if tiles:
            kw["tiles"] = True
        if center is not None:
            kw["center"] = list(center)
        return await self.call("scan", timeout=30, **kw)

    async def eval(self, code: str):
        return (await self.call("eval", code=code, timeout=60)).get("result")


class Hub:
    """One game link for a player's own app that runs several serfs (UDP): the mod knows the app as one client, so
    one poll loop reads its feed and hands it out. Each serf is a Game view (`view`) that never polls: its job results
    and the events about it go to it, a player's `/serf add` to `adds`, a serf's removal to `removed` as well, a taught
    design to one serf only (they share the library), and each chat line to `route`, which says which serfs act on
    it; the rest get it as context only (`_context`). Two apps on one player would each poll the same client's feed
    and steal each other's lines and results, so this is the way to have more than one serf."""

    def __init__(self, crew: Crew, poll_secs: float = 0.25, idle_when_empty: bool = False):
        self.crew, self.poll_secs, self.idle_when_empty = crew, poll_secs, idle_when_empty
        self.views: list[Game] = []
        self.adds: asyncio.Queue = asyncio.Queue()
        self.removed: asyncio.Queue = asyncio.Queue()
        self.messages: asyncio.Queue = asyncio.Queue()  # from other players' serfs, through the mod (jev/team.py)
        # chat line -> (names of the serfs that act on it, why); None: every serf acts on every line. Each acting
        # serf gets the line with the reason as `_why` (a serf hands a new order on only when the line reached it as
        # "focus": an order to everyone or to it by name stays where it was sent).
        self.route: Callable[[dict], tuple[set[str], str]] | None = None
        self.you: str | None = None
        self.client: str | None = None
        self.tick, self.players, self.empty, self.last_poll = 0, None, False, 0.0
        self._hurry = asyncio.Event()  # a serf's step waits on a job's result: poll now
        self._task: asyncio.Task | None = None

    async def call(self, op: str, timeout: float = 30, **kw):
        return await self.crew.call(op, timeout=timeout, **kw)

    async def start(self) -> None:
        d = await self.call("poll")  # start the feed now: no stale chat
        if isinstance(d, dict):
            self.you, self.client = d.get("you"), d.get("client")
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except BaseException:
                pass

    def view(self, name: str) -> Game:
        g = Game(self.crew, name, self.poll_secs, self.idle_when_empty)
        g.you, g.client, g.tick, g.players, g.empty = self.you, self.client, self.tick, self.players, self.empty
        g.hub = self
        self.views.append(g)
        return g

    def drop(self, g: Game) -> None:
        if g in self.views:
            self.views.remove(g)

    async def owned(self) -> list[dict]:
        """The serfs in this world this app's client already owns (taken over at start)."""
        agents = (await self.call("list")).get("agents") or []
        return [a for a in agents if isinstance(a, dict) and a.get("client") == self.client]

    async def taken(self) -> set[str]:
        """Every serf name in use in this world, the app's own included (a second serf can't be called "serf" too)."""
        agents = (await self.call("list")).get("agents") or []
        return {a["name"] for a in agents if isinstance(a, dict) and a.get("name")}

    async def _loop(self) -> None:
        while True:
            try:
                self.take(await self.call("poll", timeout=15))
            except asyncio.CancelledError:
                raise
            except (GameError, RconError, asyncio.TimeoutError) as e:
                log.warning("poll failed: %r", e)
                await asyncio.sleep(1)
            except Exception:  # noqa: BLE001  (the only poll loop: a bug in handing out must not end it)
                log.exception("handing out a poll failed")
                await asyncio.sleep(1)
            await rest(self._hurry, poll_pause(self.poll_secs, self.empty, self.views))

    def take(self, d: dict) -> None:
        """One poll's worth, handed out."""
        if not isinstance(d, dict):
            return
        self.last_poll = time.time()
        self.tick = d.get("tick", self.tick)
        self.empty = self.idle_when_empty and d.get("players") == 0
        self.players = d.get("players")
        views = list(self.views)
        results = d.get("results") or {}
        for g in views:
            g._took(d)
            g._take_results(results.get(g.name) if isinstance(results, dict) else [])
        for ev in d.get("events") or []:
            kind, agent = ev.get("type"), ev.get("agent")
            if kind == "add":
                self.adds.put_nowait(ev)
                continue
            if kind == "message":  # the team takes it or not (its messaging setting, its limits)
                self.messages.put_nowait(ev)
                continue
            if kind == "learn":  # Teach serf: one serf learns it for all (designs go to the shared library)
                here = [g for g in views if not g.away] or views  # (an away serf only waits to be called back)
                if here:
                    here[0].events.put_nowait(ev)
                continue
            if kind == "removed" and any(g.name == agent for g in views):
                self.removed.put_nowait(ev)
            for g in views:
                if not agent or g.name == agent:
                    g.events.put_nowait(ev)
        for c in d.get("chat") or []:
            acting, why = None, ""
            if self.route:
                try:
                    acting, why = self.route(c)
                except Exception:  # noqa: BLE001  (a routing bug: the first serf acts, so the line isn't lost)
                    log.exception("routing a chat line failed")
                    acting, why = {views[0].name} if views else set(), "fallback"
            for g in views:
                if acting is None:
                    g.chat.put_nowait(c)
                else:
                    g.chat.put_nowait({**c, "_why": why} if g.name in acting else {**c, "_context": True})
