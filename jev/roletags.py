"""Role tags: map tags whose text starts with `serf:<role>` tell the serfs what a place is for.

The role word follows `serf:` with no space, any case, and ends at whitespace or the end of the text; anything after
it is free text for people (`serf:mall main mall`). `serf:mallard` is not a mall. Two roles mean something:
- `mall`: the containers and machine outputs within MALL_RADIUS tiles of a `serf:mall` tag are the mall, and getting
  items looks there right after what logistic robots can bring (Runner.from_malls).
- `dump`: the containers within DUMP_RADIUS tiles of a `serf:dump` tag are the dump, where a serf puts the spares it
  carries (Runner.tidy), nearest dump first, at any distance. A dump inside a mall is an "easy mall" (a player's term):
  its chests take spares and are fetched from like any mall chest. Mall chests with no dump over them never take spares.

Tags are read with the mod's `tags` op, at most once a minute per planet, and nothing in a tag's text or position can
break getting items: odd tags are skipped.

"The mall makes X" means a machine inside a mall has X's recipe set (`RoleTags.makers`, from the mod's `scan`): before
the app mines anything for X, the serf waits at that mall for its output (Runner.wait_at_mall).
"""
from __future__ import annotations

import logging
import math
import time

log = logging.getLogger("jev.roletags")

MALL_RADIUS = 48      # the mall: everything within this many tiles of its tag (a player: "make it a 48 radius")
DUMP_RADIUS = 10      # the dump: the containers within this many tiles of its tag (a player: "pretty small, like 10")
ROLES = ("mall", "dump")  # the role words that mean something
TTL = 60.0            # seconds a read of the tags is good for
READ_LIMIT = 500      # tags asked for in a first read, nearest first; more are read when the planet has more
ALL_LIMIT = 100000    # a sanity bound on a planet's tag count (a junk "total" in a reply), not a cap on malls
_HEAD = 64            # only this much of a tag's text is looked at
HOLDS_LOOKUP = 400    # item kinds asked about per mall when listing what it holds (the planner's order text)
HOLDS_SHOWN = 30      # item kinds named per mall in the planner's order text
_FAR = 1e7            # positions past this are junk, not a place on the map


def role_of(text) -> str | None:
    """The role word of a tag's text, lower case: "serf:Mall west" -> "mall". None when it isn't a role tag."""
    if not isinstance(text, str):
        return None
    head = text[:_HEAD]
    if head[:5].lower() != "serf:":
        return None
    words = head[5:].split(None, 1)
    if not words or head[5:6].isspace():
        return None
    return words[0].lower()


def _xy(t: dict) -> tuple[float, float] | None:
    try:
        x, y = float(t.get("x")), float(t.get("y"))
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(x) and math.isfinite(y)) or abs(x) > _FAR or abs(y) > _FAR:
        return None
    return x, y


def places(tags, role: str, surface: str | None = None) -> list[dict]:
    """The tags with this role, as [{x, y, text}] (text cut short). Tags of another planet are left out."""
    out = []
    for t in tags if isinstance(tags, list) else []:
        if not isinstance(t, dict) or role_of(t.get("text")) != role:
            continue
        if surface and t.get("surface") and t.get("surface") != surface:
            continue
        p = _xy(t)
        if p:
            out.append({"x": p[0], "y": p[1], "text": t["text"][:80]})
    return out


class RoleTags:
    """The serf's planet's role tags, read at most once a minute (per planet)."""

    def __init__(self, ttl: float = TTL):
        self.ttl = ttl
        self._cache: dict = {}  # surface -> (time read, {role: [places]})
        self._made: dict = {}   # (surface, mall x, mall y) -> (time scanned, {recipe: [(x, y), ...]})

    async def _read(self, g, at, surface: str | None = None) -> dict:
        """The planet's role places, {role: [{x, y, text}]} for each of ROLES, read at most once a minute. Every
        role's place counts, however many tags the planet has: when the first read was cut short, all are read."""
        now = time.monotonic()
        hit = self._cache.get(surface)
        if hit is None or now - hit[0] >= self.ttl:
            found: dict = {role: [] for role in ROLES}
            try:
                kw = {"center": [float(at[0]), float(at[1])], "limit": READ_LIMIT}
                r = await g.call("tags", **kw)
                if isinstance(r, dict):
                    # every mall on the planet counts, however many tags it has: when the first read was cut
                    # short, read them all (the mod keeps the nearest `limit`, and has no paging)
                    try:
                        total = int(r.get("total") or 0)
                    except (TypeError, ValueError):
                        total = 0
                    tags = r.get("tags")
                    found = {role: places(tags, role, surface) for role in ROLES}
                    if isinstance(tags, list) and len(tags) >= READ_LIMIT and total > len(tags):
                        try:
                            r2 = await g.call("tags", **{**kw, "limit": min(total, ALL_LIMIT)})
                            if isinstance(r2, dict) and isinstance(r2.get("tags"), list):
                                found = {role: places(r2["tags"], role, surface) for role in ROLES}
                        except Exception as e:  # noqa: BLE001
                            log.info("full tags read failed (%r): only the nearest %d tags looked at", e, len(tags))
            except Exception as e:  # noqa: BLE001
                log.info("tags read failed (%r): no malls or dumps for now", e)
            hit = (now, found)
            self._cache[surface] = hit
        return hit[1]

    @staticmethod
    def _nearest(found: list, at) -> list[dict]:
        out = [{**m, "d": math.hypot(m["x"] - float(at[0]), m["y"] - float(at[1]))} for m in found]
        out.sort(key=lambda m: m["d"])
        return out

    async def malls(self, g, at, surface: str | None = None) -> list[dict]:
        """The malls on the serf's planet, nearest to `at` first, each {x, y, text, d}. [] when there are none or
        the tags can't be read (an old mod, a lost reply): getting items then goes on as without malls."""
        # every mall, at any distance (a player's answer: "All malls first")
        return self._nearest((await self._read(g, at, surface)).get("mall") or [], at)

    async def dumps(self, g, at, surface: str | None = None) -> list[dict]:
        """The dumps (serf:dump tags) on the serf's planet, nearest to `at` first, each {x, y, text, d}: where tidy
        puts spares, at any distance. [] when there are none or the tags can't be read (tidy is then as before)."""
        return self._nearest((await self._read(g, at, surface)).get("dump") or [], at)

    async def makers(self, g, mall: dict, recipe: str, surface: str | None = None) -> list[tuple[float, float]]:
        """Where inside this mall a machine has `recipe` set: [(x, y)], nearest the tag first ([] when none, or the
        scan can't be read). A mall's machines are scanned at most once a minute."""
        return list((await self.made(g, mall, surface)).get(recipe) or [])

    async def made(self, g, mall: dict, surface: str | None = None) -> dict:
        """What this mall's machines make: {recipe: [(x, y), ...]} nearest the tag first ({} when nothing, or the scan
        can't be read). Scanned at most once a minute per mall."""
        try:
            mx, my = float(mall["x"]), float(mall["y"])
        except (KeyError, TypeError, ValueError):
            return {}
        key = (surface, round(mx, 1), round(my, 1))
        now = time.monotonic()
        hit = self._made.get(key)
        if hit is None or now - hit[0] >= self.ttl:
            made: dict = {}
            try:
                r = await g.scan(center=[mx, my], radius=MALL_RADIUS)
                for e in (r.get("ents") if isinstance(r, dict) else None) or []:
                    if not isinstance(e, dict) or e.get("ghost") or not isinstance(e.get("r"), str):
                        continue
                    p = _xy(e)
                    if p and math.hypot(p[0] - mx, p[1] - my) <= MALL_RADIUS + 1:
                        made.setdefault(e["r"], []).append(p)
            except Exception as e:  # noqa: BLE001
                log.info("mall scan failed (%r): no machines known there for now", e)
            for lst in made.values():
                lst.sort(key=lambda p: math.hypot(p[0] - mx, p[1] - my))
            hit = (now, made)
            self._made[key] = hit
        return {r: list(ps) for r, ps in hit[1].items()}

    async def holds(self, g, mall: dict, items) -> dict:
        """What this mall's containers and machine outputs (within MALL_RADIUS of its tag) hold of `items`:
        {item: n}, only what it has some of ({} when nothing, or the lookup fails). The mod has no "list a chest's
        contents" op the app can use here, so the caller names the candidates (the planet's stored items)."""
        try:
            mx, my = float(mall["x"]), float(mall["y"])
            items = sorted({str(i) for i in items if isinstance(i, str) and i})[:HOLDS_LOOKUP]
        except (KeyError, TypeError, ValueError):
            return {}
        if not items:
            return {}
        try:
            r = await g.call("sources", x=mx, y=my, radius=MALL_RADIUS, items=items, limit=1)
        except Exception as e:  # noqa: BLE001
            log.info("mall contents lookup failed (%r)", e)
            return {}
        out = {}
        for item, n in ((r.get("totals") if isinstance(r, dict) else None) or {}).items():
            try:
                n = int(n)
            except (TypeError, ValueError):
                continue
            if n > 0 and isinstance(item, str):
                out[item] = n
        return out


def _gps(v: float) -> str:
    v = round(float(v), 1)
    s = f"{(0.0 if v == 0 else v):.1f}"
    return s[:-2] if s.endswith(".0") else s


def _label(text) -> str:
    """The free text after a tag's role word ("serf:mall main mall" -> "main mall"), one plain line, short."""
    if not isinstance(text, str):
        return ""
    rest = text[:_HEAD][5:].split(None, 1)
    words = rest[1] if len(rest) > 1 else ""
    words = "".join(c if c.isprintable() else " " for c in words)
    return " ".join(words.replace('"', "'").split())[:40]


def planner_words(malls: list[dict]) -> str:
    """The order text's lines about the malls: where each is (the [gps] of its tag), what it holds and what its
    machines make, and how to use them. `malls` is [{x, y, text, d, holds: {item: n}, makes: [recipe]}], nearest
    first. "" with no malls."""
    lines = []
    for m in malls or []:
        try:
            x, y, d = float(m["x"]), float(m["y"]), float(m.get("d") or 0)
        except (KeyError, TypeError, ValueError):
            continue
        name = _label(m.get("text"))
        held = sorted((m.get("holds") or {}).items(), key=lambda kv: (-kv[1], kv[0]))
        holds = ", ".join(f"{n} {i}" for i, n in held[:HOLDS_SHOWN]) or "nothing right now"
        if len(held) > HOLDS_SHOWN:
            holds += f" and {len(held) - HOLDS_SHOWN} more kinds"
        makes = sorted(m.get("makes") or [])
        called = f' "{name}"' if name else ""
        lines.append(f"- the mall{called} at [gps={_gps(x)},{_gps(y)}], {d:.0f} tiles from the character: holds {holds}"
                     + (f"; its machines make {', '.join(makes[:20])}" if makes else ""))
    if not lines:
        return ""
    return ("\n\nMalls (map tags whose text starts with serf:mall; a mall is every chest and machine output within "
            f"{MALL_RADIUS} tiles of its tag, wherever it is on this planet, and it's there for you to take from):\n"
            + "\n".join(lines)
            + "\nGet items from a mall before other chests, crafting or mining: a fetch or craft step, and a plan's own "
            "item gathering, already ask logistic robots first (when a network near you holds the item) and then look "
            "in the malls at any distance, and take x y from a mall chest works too. Don't plan mine steps, or "
            "crafting from plates, for anything a mall holds. For something a mall makes but has run out of, a fetch "
            "of it waits at that mall for its output before mining anything: prefer that to mining, and mine only "
            "as the last resort.")


def dump_words(dumps: list[dict], malls: list[dict] | None = None) -> str:
    """The order text's lines about the dumps: where each is (the [gps] of its tag) and what it's for, so an order
    can say "put them in the dump". `dumps` is [{x, y, text, d}], nearest first; a dump within a mall's MALL_RADIUS
    of its tag is said to be in that mall (an "easy mall"). "" with no dumps."""
    lines = []
    for m in dumps or []:
        try:
            x, y, d = float(m["x"]), float(m["y"]), float(m.get("d") or 0)
        except (KeyError, TypeError, ValueError):
            continue
        name = _label(m.get("text"))
        called = f' "{name}"' if name else ""
        inside = ""
        for mall in malls or []:
            try:
                if math.hypot(float(mall["x"]) - x, float(mall["y"]) - y) <= MALL_RADIUS:
                    inside = (f" (inside the mall at [gps={_gps(mall['x'])},{_gps(mall['y'])}]: what goes in is "
                              "there for any serf to take)")
                    break
            except (KeyError, TypeError, ValueError):
                continue
        lines.append(f"- the dump{called} at [gps={_gps(x)},{_gps(y)}], {d:.0f} tiles from the character{inside}")
    if not lines:
        return ""
    return ("\n\nDumps (map tags whose text starts with serf:dump; a dump is the chests within "
            f"{DUMP_RADIUS} tiles of its tag, wherever it is on this planet): where spare items go.\n"
            + "\n".join(lines)
            + "\nWhen an order says \"put them in the dump\" (or to drop, store or get rid of what you carry), put "
            f"them in a dump's chests: insert steps into chests within {DUMP_RADIUS} tiles of its tag (look there for "
            "the chests), the nearest dump first. When pockets fill up mid-job, the actor already puts the spares in "
            "the nearest dump with room (within 150 tiles in the middle of a step, at any distance otherwise): don't plan "
            "trips to the dump just to make room.")
