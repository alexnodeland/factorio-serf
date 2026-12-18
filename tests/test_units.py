#!/usr/bin/env python3
"""Offline unit tests (no game, no network): router, row layouts, compact layout notation, plan checker rules, world
model belt lines and faults, failure facts.  Run: .venv/bin/python tests/test_units.py"""
import json
import math
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
# profiles (jev/profiles.py) live in a scratch folder here, never the player's ~/.config
import os as _os  # noqa: E402
import tempfile as _tempfile  # noqa: E402
_os.environ["FACTORIO_SERF_CONFIG"] = _tempfile.mkdtemp(prefix="serf-config-")

from jev.decide import failure_facts  # noqa: E402
from jev.lint import lint  # noqa: E402
from jev.router import Grid, solve  # noqa: E402
from jev.rowgen import row_entities  # noqa: E402
from jev.steps import expand, ghost_result, plan_needs, unplaced, upgrade_map  # noqa: E402
from jev.world import World  # noqa: E402
from jev import craft, quickbelt, quickbuild, quickcopy, quickmine  # noqa: E402

FAILS = []


def check(name, cond, info=""):
    print(("ok   " if cond else "FAIL ") + name + (f"  ({info})" if info and not cond else ""))
    if not cond:
        FAILS.append(name)


def belt(u, x, y, d, o=None, i=None, items=None):
    e = {"u": u, "n": "transport-belt", "t": "transport-belt", "x": x, "y": y, "d": d}
    if o:
        e["o"] = o
    if i:
        e["i"] = i
    if items:
        e["lanes"] = [items, {}]
    return e


def test_world_reversed_belt():
    # an east line with one belt turned west in the middle
    ents = [belt(1, 0.5, 0.5, "east", o=[2], items={"copper-plate": 4}), belt(2, 1.5, 0.5, "east", i=[1]),
            belt(3, 2.5, 0.5, "west"), belt(4, 3.5, 0.5, "east", o=[5]), belt(5, 4.5, 0.5, "east", i=[4])]
    w = World({"ents": ents, "center": [2, 0]})
    kinds = [f["kind"] for f in w.faults()]
    check("world: reversed belt found", "belt_reversed" in kinds, kinds)
    fx = next(f for f in w.faults() if f["kind"] == "belt_reversed")["fixes"][0]
    check("world: fix rotates it east", fx["do"] == "rotate" and fx["direction"] == "east" and fx["x"] == 2.5, fx)


def test_world_summary():
    ents = [belt(1, 0.5, 0.5, "east", o=[2], items={"copper-plate": 4}), belt(2, 1.5, 0.5, "east", i=[1]),
            {"u": 7, "n": "inserter", "t": "inserter", "x": 1.5, "y": 1.5, "d": "north", "s": "working",
             "pk": [1.5, 0.5], "dp": [1.5, 2.7], "pku": 2, "dpu": 8},
            {"u": 8, "n": "assembling-machine-1", "t": "assembling-machine", "x": 1.5, "y": 3.5, "w": 3, "h": 3,
             "s": "item_ingredient_shortage", "r": "copper-cable"},
            {"u": 9, "n": "small-electric-pole", "t": "electric-pole", "x": 3.5, "y": 1.5, "net": 4}]
    w = World({"ents": ents, "center": [2, 2]}, {"copper-cable": {"ingredients": {"copper-plate": 1}}})
    s1 = w.summary(coords=True)
    check("summary: inserters listed with moves", isinstance(s1.get("inserters"), list) and "->" in s1["inserters"][0]["moves"], s1.get("inserters"))
    check("summary: poles listed", s1.get("poles") and "grid 4" in s1["poles"][0], s1.get("poles"))
    s2 = w.summary(coords=False)
    check("summary: relative words for Jev", "tiles" in s2["machines"][0]["at"] or s2["machines"][0]["at"] == "right here", s2["machines"][0])


def test_world_gap():
    ents = [belt(1, 0.5, 0.5, "east", o=[2], items={"iron-ore": 5}), belt(2, 1.5, 0.5, "east", i=[1]),
            belt(3, 4.5, 0.5, "east", o=[4]), belt(4, 5.5, 0.5, "east", i=[3])]
    w = World({"ents": ents, "center": [2, 0]})
    gaps = [f for f in w.faults() if f["kind"] == "belt_gap"]
    check("world: belt gap found", len(gaps) == 1, [f["kind"] for f in w.faults()])
    if gaps:
        fx = gaps[0]["fixes"][0]
        check("world: gap fix connects the two ends", fx["do"] == "connect" and fx["from"] == [1.5, 0.5]
              and fx["to"] == [4.5, 0.5], fx)


def test_world_view_edge():
    # a line running east off the side of a radius-3 scan isn't "ending": it goes on out of sight
    ents = [belt(1, 1.5, 0.5, "east", o=[2], items={"iron-plate": 4}), belt(2, 2.5, 0.5, "east", i=[1])]
    w = World({"ents": ents, "center": [0, 0], "radius": 3})
    ln = w.lines[0]
    check("world: line past the view edge says so", "edge of this view" in ln.end_reason, ln.end_reason)
    w = World({"ents": ents, "center": [0, 0], "radius": 10})
    check("world: line inside the view ends", w.lines[0].end_reason == "ends (nothing ahead)", w.lines[0].end_reason)
    check("world: no gap fault from a line leaving the view",
          not [f for f in World({"ents": ents, "center": [0, 0], "radius": 3}).faults() if f["kind"] == "belt_gap"])


def test_ghost_refusals():
    asked = [{"name": "transport-belt", "x": 1.5, "y": 0.5, "direction": "east"},
             {"name": "transport-belt", "x": 2.5, "y": 0.5, "direction": "east"}]
    r = {"ok": True, "ghosts": 0, "failed": [{"name": "transport-belt", "x": 1.5, "y": 0.5, "why": "same"},
                                             {"name": "transport-belt", "x": 2.5, "y": 0.5,
                                              "why": "blocked by inserter@2.5,0.5"}]}
    bad = unplaced(asked, r)
    check("ghosts: identical entity already there isn't a refusal", len(bad) == 1 and bad[0]["x"] == 2.5, bad)
    res = ghost_result({"ok": True, "msg": "built 0 ghosts"}, {"_unplaced": bad})
    check("ghosts: a refused part fails the step and names the blocker", not res["ok"] and "inserter@2.5,0.5" in res["msg"],
          res)
    check("ghosts: nothing refused stays ok", ghost_result({"ok": True, "msg": "x"}, {"_unplaced": []})["ok"])


def _line(u0, y, n, items, d="east"):
    out = []
    for k in range(n):
        out.append(belt(u0 + k, 0.5 + k, y, d, o=[u0 + k + 1] if k < n - 1 else None, i=[u0 + k - 1] if k else None,
                        items=items))
    return out


RECIPES = {"iron-gear-wheel": {"ingredients": {"iron-plate": 2}, "category": "crafting"},
           "inserter": {"ingredients": {"iron-plate": 1, "iron-gear-wheel": 1, "electronic-circuit": 1},
                        "category": "crafting"},
           "electronic-circuit": {"ingredients": {"iron-plate": 1, "copper-cable": 3}, "category": "electronics"},
           "sulfuric-acid": {"ingredients": {"iron-plate": 1, "water": 100}, "category": "chemistry"}}


def test_quickbuild_options():
    w = World({"ents": _line(1, 4.5, 20, {"iron-plate": 3}), "center": [10, 4], "radius": 32}, RECIPES)
    o = quickbuild.options(w, RECIPES, [(0.5, 4.5)])
    check("quick: gears off an iron belt", "iron-gear-wheel" in o and len(o["iron-gear-wheel"]["lines"]) == 1, o)
    check("quick: no circuit without cables, no chemistry", "electronic-circuit" not in o and "sulfuric-acid" not in o)
    st = quickbuild.row_step(w, o["iron-gear-wheel"], "iron-gear-wheel", 2)
    check("quick: row starts 2 tiles in", st["belt"] == [2.5, 4.5] and st["recipe"] == "iron-gear-wheel", st)
    ents = _line(1, 4.5, 20, {"iron-plate": 3, "iron-gear-wheel": 2}) + _line(101, 10.5, 20, {"electronic-circuit": 4})
    w = World({"ents": ents, "center": [10, 7], "radius": 32}, RECIPES)
    o = quickbuild.options(w, RECIPES, [(0.5, 4.5), (0.5, 10.5)])
    check("quick: inserters off two belts 6 apart", "inserter" in o and len(o["inserter"]["lines"]) == 2, o.keys())
    if "inserter" in o:
        a, b = o["inserter"]["lines"]
        st = quickbuild.row_step(w, o["inserter"], "inserter", 1)
        want = "south" if w.ents[b.belts[0]]["y"] > w.ents[a.belts[0]]["y"] else "north"
        check("quick: machines go between the two belts", st.get("second_belt") and st["side"] == want, st)
    w = World({"ents": _line(1, 4.5, 20, {"iron-plate": 3, "coal": 3}), "center": [10, 4], "radius": 32}, RECIPES)
    o = quickbuild.options(w, RECIPES, [(0.5, 4.5)])
    check("quick: steel furnaces off an iron+coal belt", o.get("steel-plate", {}).get("machine") == "stone-furnace", o)
    r = {"build": 0.9, "chain": 0.1, "elsewhere": 0.1, "product": "x", "product_p": 0.8}
    check("quick: a product that feeds further machines is refused", not quickbuild.accept({**r, "chain": 0.85}))
    check("quick: accept gate", quickbuild.accept(r) and not quickbuild.accept({**r, "elsewhere": 0.7})
          and not quickbuild.accept({**r, "product": "none_of_these"}))


def test_upgrade_map():
    m = upgrade_map("fast-transport-belt")
    check("upgrade: red belts take the undergrounds and splitters along",
          m == {"transport-belt": "fast-transport-belt", "underground-belt": "fast-underground-belt",
                "splitter": "fast-splitter"}, m)
    check("upgrade: assemblers 1 and 2 into 3", upgrade_map("assembling-machine-3") == {
        "assembling-machine-1": "assembling-machine-3", "assembling-machine-2": "assembling-machine-3"})
    check("upgrade: nothing goes down a tier", upgrade_map("transport-belt") == {})


def test_boiler_fault_positions():
    w = World({"ents": [], "center": [0, 0], "radius": 20,
               "grids": [{"id": 3, "cap_w": 0, "used_w": 0, "boilers": 2, "boilers_low_fuel": 2,
                          "boilers_low_at": [[40.5, 2.0], [40.5, 6.0]]}]})
    f = next((x for x in w.faults() if x["kind"] == "boiler_fuel"), None)
    check("world: low boilers carry their positions", f and f["boilers"] == [(40.5, 2.0), (40.5, 6.0)]
          and f["at"] == (40.5, 2.0), f)


def test_quickbelt_ends():
    src = _line(1, 0.5, 6, {"coal": 5})  # x 0.5..5.5, ends with nothing ahead
    boiler = {"u": 50, "n": "boiler", "t": "boiler", "x": 30.5, "y": 1.0, "w": 3, "h": 2}
    wa = World({"ents": src, "center": [3, 0], "radius": 16})
    wb = World({"ents": [boiler], "center": [30, 1], "radius": 16})
    ep = quickbelt.endpoints(wa, (2, 0), wb, (30, 1))
    check("quickbelt: coal line to a boiler gets a burner inserter on the near side",
          ep and ep["kind"] == "new_inserter" and ep["inserter"]["name"] == "burner-inserter"
          and ep["inserter"]["x"] < 30 and ep["from"] == [5.5, 0.5] and ep["item"] == "coal", ep)
    ep2 = quickbelt.endpoints(wb, (30, 1), wa, (2, 0))
    check("quickbelt: works with the points the other way round", ep2 and ep2["from"] == [5.5, 0.5], ep2)
    dst = _line(101, 5.5, 8, None)
    dst = [dict(e, x=e["x"] + 30) for e in dst]
    ins = {"u": 200, "n": "inserter", "t": "inserter", "x": 32.5, "y": 6.5, "d": "north", "pk": [32.5, 5.5],
           "dp": [32.5, 7.5], "pku": 103}
    wb2 = World({"ents": dst + [ins], "center": [33, 6], "radius": 16})
    ep3 = quickbelt.endpoints(wa, (2, 0), wb2, (33, 6))
    check("quickbelt: joins an input belt at its start", ep3 and ep3["kind"] == "join" and ep3["to"] == [30.5, 5.5],
          ep3)
    chest = {"u": 300, "n": "iron-chest", "t": "container", "x": 40.5, "y": 0.5}
    gi = {"u": 301, "n": "inserter", "t": "inserter", "x": 39.5, "y": 0.5, "d": "west", "pk": [38.5, 0.5],
          "dp": [40.5, 0.5], "dpu": 300}
    wb3 = World({"ents": [chest, gi], "center": [40, 0], "radius": 16})
    ep4 = quickbelt.endpoints(wa, (2, 0), wb3, (40, 0))
    check("quickbelt: ends under an inserter that picks from the ground", ep4 and ep4["kind"] == "inserter"
          and ep4["to"] == [38.5, 0.5], ep4)
    chk = [c["check"] for c in quickbelt.delivered(ep, "coal")] + [c["check"] for c in quickbelt.delivered(ep4, "coal")]
    check("quickbelt: a delivery is checked at the belt's end and in what its inserter feeds",
          chk == ["belt_carries", "has_item", "belt_carries", "has_item"]
          and quickbelt.delivered(ep, "coal")[1]["x"] == 30.5 and quickbelt.delivered(ep4, "coal")[1]["x"] == 40.5, chk)


def test_craftable():
    rec = {"iron-gear-wheel": {"ingredients": {"iron-plate": 2}, "category": "crafting"},
           "copper-cable": {"ingredients": {"copper-plate": 1}, "category": "electronics", "makes": 2},
           "electronic-circuit": {"ingredients": {"iron-plate": 1, "copper-cable": 3}, "category": "electronics"},
           "assembling-machine-1": {"ingredients": {"electronic-circuit": 3, "iron-gear-wheel": 5, "iron-plate": 9},
                                    "category": "crafting"}}
    # one assembler: 3 circuits (3 iron, 9 cable = 5 copper with a spare cable) + 5 gears (10 iron) + 9 iron = 22 iron
    check("craft: 22 iron + 5 copper make one assembler", craft.most("assembling-machine-1",
          {"iron-plate": 22, "copper-plate": 5}, rec) == 1)
    check("craft: copper is the limit", craft.most("assembling-machine-1",
          {"iron-plate": 1000, "copper-plate": 9}, rec) == 2)
    check("craft: stocked intermediates count", craft.most("assembling-machine-1",
          {"assembling-machine-1": 2, "electronic-circuit": 3, "iron-gear-wheel": 5, "iron-plate": 9}, rec) == 3)


def test_full_chest_listed_once():
    ents = [{"u": 1, "n": "stone-furnace", "t": "furnace", "x": 1, "y": 1, "w": 2, "h": 2, "s": "full_output"},
            {"u": 2, "n": "inserter", "t": "inserter", "x": 1.5, "y": 2.5, "d": "north", "pk": [1.5, 1.5],
             "dp": [1.5, 3.5], "pku": 1, "dpu": 3},
            {"u": 3, "n": "wooden-chest", "t": "container", "x": 1.5, "y": 3.5, "free": 0, "inv": {"iron-plate": 1600}}]
    kinds = [f["kind"] for f in World({"ents": ents, "center": [1, 2]}).faults()]
    check("world: a full chest behind a full furnace is one fault, not two", kinds.count("chest_full") == 0
          and "output_full" in kinds, kinds)


def test_wrong_recipe():
    rec = {"pipe": {"ingredients": {"iron-plate": 1}}, "iron-gear-wheel": {"ingredients": {"iron-plate": 2}},
           "automation-science-pack": {"ingredients": {"copper-plate": 1, "iron-gear-wheel": 1}}}
    ents = [{"u": 1, "n": "assembling-machine-1", "t": "assembling-machine", "x": 1.5, "y": 1.5, "w": 3, "h": 3,
             "r": "pipe", "s": "working"},
            {"u": 2, "n": "inserter", "t": "inserter", "x": 1.5, "y": 3.5, "d": "north", "pk": [1.5, 2.5],
             "dp": [1.5, 4.5], "pku": 1, "dpu": 3},
            {"u": 3, "n": "assembling-machine-1", "t": "assembling-machine", "x": 1.5, "y": 5.5, "w": 3, "h": 3,
             "r": "automation-science-pack", "s": "item_ingredient_shortage"}]
    w = World({"ents": ents, "center": [1, 3]}, rec)
    f = next((x for x in w.faults() if x["kind"] == "wrong_recipe"), None)
    check("world: a pipe assembler feeding red science should make gears",
          f and f["fixes"][0]["recipe"] == "iron-gear-wheel", f)
    # "fix the gear setup": a pipe assembler filling a chest, nothing downstream to say gears are wanted but the order
    w = World({"ents": ents[:2], "center": [1, 3]}, rec)
    wanted = quickbuild.products_named("@serf fix the gear setup at [gps=1,1]", list(rec))
    f = w.wanted_faults(wanted)
    check("world: the order names gears and an assembler there makes pipes from the same plates",
          wanted == ["iron-gear-wheel"] and f and f[0]["fixes"][0]["recipe"] == "iron-gear-wheel", (wanted, f))
    belts = ents[:2] + [{"u": 9, "n": "pipe", "t": "pipe", "x": 5.5, "y": 5.5}]
    check("world: 'fix the pipes' with pipes standing there names them, not a product",
          not World({"ents": belts, "center": [1, 3]}, {**rec, "iron-gear-wheel": rec["iron-gear-wheel"]})
          .wanted_faults(["pipe"]) and not World({"ents": belts, "center": [1, 3]}, rec).wanted_faults(
              quickbuild.products_named("fix the pipes", list(rec))))
    check("world: no such fault when the order names nothing made here",
          not w.wanted_faults(quickbuild.products_named("the smelter at [gps=1,1] isn't making much", list(rec))))


def test_connected():
    # ore line A (x 0.5..3.5), a gap at 4.5, line B (x 5.5..8.5) feeding a furnace by an inserter; plates out by another
    # inserter into a chest. From the chest, the gap's last belt is linked; an unrelated belt nearby isn't.
    a = _line(1, 0.5, 4, {"iron-ore": 2})
    b = [dict(e, x=e["x"] + 5) for e in _line(11, 0.5, 4, {"iron-ore": 2})]
    fur = {"u": 30, "n": "stone-furnace", "t": "furnace", "x": 8.0, "y": 3.0, "w": 2, "h": 2}
    i1 = {"u": 31, "n": "inserter", "t": "inserter", "x": 7.5, "y": 1.5, "pku": 13, "dpu": 30}
    i2 = {"u": 32, "n": "inserter", "t": "inserter", "x": 7.5, "y": 4.5, "pku": 30, "dpu": 33}
    chest = {"u": 33, "n": "iron-chest", "t": "container", "x": 7.5, "y": 5.5}
    other = _line(41, 9.5, 3, {"stone": 1})
    w = World({"ents": a + b + [fur, i1, i2, chest] + other, "center": [5, 3], "radius": 20})
    linked = w.connected({33})
    gaps = [f for f in w.faults() if f["kind"] == "belt_gap"]
    check("world: from the chest, the line through the furnace back to the gap is linked; the stone belt isn't",
          4 in linked and 30 in linked and not (linked & {41, 42, 43}) and gaps and gaps[0]["u"] in linked,
          (sorted(linked), gaps))


def test_inserter_backwards():
    line = _line(1, 0.5, 6, {"iron-ore": 3, "coal": 2})
    fur = {"u": 30, "n": "stone-furnace", "t": "furnace", "x": 3.0, "y": 3.0, "w": 2, "h": 2, "r": "iron-plate",
           "s": "no_ingredients"}
    back = {"u": 31, "n": "inserter", "t": "inserter", "x": 2.5, "y": 1.5, "d": "south", "pku": 30, "dpu": 3}
    out = {"u": 32, "n": "inserter", "t": "inserter", "x": 2.5, "y": 4.5, "d": "north", "pku": 30, "dpu": 33}
    chest = {"u": 33, "n": "iron-chest", "t": "container", "x": 2.5, "y": 5.5}
    w = World({"ents": line + [fur, back, out, chest], "center": [3, 3]}, {"iron-plate": {"ingredients": {"iron-ore": 1}}})
    f = [x for x in w.faults() if x["kind"] == "inserter_backwards"]
    check("world: an inserter taking from an unfed furnace onto its ore belt is turned around (and only that one)",
          len(f) == 1 and f[0]["u"] == 31 and f[0]["fixes"][0]["direction"] == "north", f)
    fresh = dict(fur, r=None)
    w = World({"ents": line + [fresh, back, out, chest], "center": [3, 3]}, {"iron-plate": {"ingredients": {"iron-ore": 1}}})
    check("world: also when the furnace never smelted (no recipe yet)",
          [x["u"] for x in w.faults() if x["kind"] == "inserter_backwards"] == [31])


def test_options_nearest_line():
    a = _line(1, 0.5, 30, {"iron-plate": 5})
    b = _line(101, 12.5, 30, {"iron-plate": 5})
    w = World({"ents": a + b, "center": [10, 6], "radius": 32})
    rec = {"pipe": {"ingredients": {"iron-plate": 1}, "category": "crafting"}}
    o1 = quickbuild.options(w, rec, [(2, 12)]).get("pipe") or {}
    o2 = quickbuild.options(w, rec, [(2, 0)]).get("pipe") or {}
    check("quickbuild: of two parallel iron belts, the row goes on the one the order points at",
          o1.get("lines") and o1["lines"][0].start[1] == 12.5 and o2["lines"][0].start[1] == 0.5,
          (o1.get("lines") and o1["lines"][0].start, o2.get("lines") and o2["lines"][0].start))


def test_only_word():
    check("quickbuild: 'I need copper made' off an ore belt means copper plates; 'copper cable' doesn't",
          quickbuild.only_word("I need copper made from this belt, a couple of furnaces, into chests", ["copper-plate"])
          == "copper-plate" and quickbuild.only_word("make copper cable off this belt", ["copper-plate"]) is None
          and quickbuild.only_word("make iron stuff here", ["iron-chest", "iron-gear-wheel"]) is None)


def test_fluid_input():
    plant = {"u": 1, "n": "chemical-plant", "t": "assembling-machine", "x": 0.5, "y": 0.5, "w": 3, "h": 3, "r": "sulfur",
             "s": "fluid_ingredient_shortage",
             "fin": [{"want": "water", "amt": 0, "linked": 1, "at": [-0.5, -1.5], "next": "petroleum-gas",
                      "next_kind": "pipe"},
                     {"want": "petroleum-gas", "amt": 0, "linked": 0, "at": [1.5, -1.5]}]}
    f = [x for x in World({"ents": [plant], "center": [0, 0]}).faults() if x["kind"] == "fluid_input"]
    check("world: a chemical plant with petroleum on its water inlet says so, and that the other inlet has no pipe",
          f and "has petroleum-gas in the pipe joined to it" in f[0]["text"] and "petroleum-gas inlet at 1.5,-1.5 has "
          "no pipe" in f[0]["text"], f)


def test_unfed():
    line = _line(1, 0.5, 6, {"iron-ore": 3, "coal": 2})
    fur = {"u": 30, "n": "stone-furnace", "t": "furnace", "x": 3.0, "y": 3.0, "w": 2, "h": 2, "s": "no_ingredients"}
    f = [x for x in World({"ents": line + [fur], "center": [3, 3], "radius": 12}).faults() if x["kind"] == "unfed"]
    fx = f and f[0]["fixes"][0]
    check("world: a furnace two tiles from its ore belt with no inserter gets a burner inserter picking off the belt",
          fx and fx["name"] == "burner-inserter" and fx["y"] == 1.5 and fx["pickup"][1] == 0.5 and fx.get("then_refuel"),
          f)
    ins = {"u": 31, "n": "inserter", "t": "inserter", "x": 2.5, "y": 1.5, "d": "north", "pku": 3, "dpu": 30}
    check("world: not when an inserter feeds it", not [x for x in World({"ents": line + [fur, ins], "center": [3, 3],
          "radius": 12}).faults() if x["kind"] == "unfed"])
    # an empty chest feeding a gear assembler, a plate belt ending two tiles from it, no inserter between
    plates = _line(1, 0.5, 4, {"iron-plate": 6})  # x 0.5..3.5
    chest = {"u": 40, "n": "iron-chest", "t": "container", "x": 5.5, "y": 0.5}
    take = {"u": 41, "n": "inserter", "t": "inserter", "x": 6.5, "y": 0.5, "d": "west", "pku": 40, "dpu": 42}
    asm = {"u": 42, "n": "assembling-machine-1", "t": "assembling-machine", "x": 8.5, "y": 0.5, "w": 3, "h": 3,
           "r": "iron-gear-wheel", "s": "item_ingredient_shortage"}
    f = [x for x in World({"ents": plates + [chest, take, asm], "center": [4, 0], "radius": 12},
                          {"iron-gear-wheel": {"ingredients": {"iron-plate": 2}}}).faults() if x["kind"] == "unfed"]
    check("world: an empty chest feeding a gear assembler gets the inserter from the plate belt that ends by it",
          f and f[0]["u"] == 40 and f[0]["fixes"][0]["x"] == 4.5 and f[0]["fixes"][0]["pickup"] == [3.5, 0.5], f)


def test_options_bent_line():
    # iron plates east along y=0.5 for 12 tiles, then turning south along x=12.5 for 12 tiles: one line
    ents = []
    pos = [(0.5 + k, 0.5, "east") for k in range(12)] + [(12.5, 0.5 + k, "south") for k in range(12)]
    for k, (x, y, d) in enumerate(pos):
        ents.append(belt(k + 1, x, y, d, o=[k + 2] if k < len(pos) - 1 else None, i=[k] if k else None,
                         items={"iron-plate": 2}))
    w = World({"ents": ents, "center": [10, 8], "radius": 32})
    rec = {"pipe": {"ingredients": {"iron-plate": 1}, "category": "crafting"}}
    o1 = quickbuild.options(w, rec, [(13, 9)]).get("pipe") or {}
    o2 = quickbuild.options(w, rec, [(3, 0)]).get("pipe") or {}
    check("quickbuild: a belt that turns offers its straight stretches; the row goes on the one pointed at",
          len(w.lines) == 1 and o1.get("lines") and o1["lines"][0].direction == "south" and o2.get("lines")
          and o2["lines"][0].direction == "east",
          (len(w.lines), o1.get("lines") and o1["lines"][0].direction, o2.get("lines") and o2["lines"][0].direction))


def test_engine_slot():
    ents = [{"u": 1, "n": "boiler", "t": "boiler", "x": 0.5, "y": 5.0, "d": "north", "w": 3, "h": 2},
            {"u": 2, "n": "steam-engine", "t": "generator", "x": 0.5, "y": 1.5, "d": "north", "w": 3, "h": 5, "net": 7}]
    w = World({"ents": ents, "center": [0, 0], "radius": 20,
               "grids": [{"id": 7, "cap_w": 900000, "used_w": 899999}]})
    f = next((x for x in w.faults() if x["kind"] == "power_maxed"), None)
    fx = (f or {}).get("fixes") or [{}]
    check("world: a maxed grid with a one-engine boiler gets the second engine end to end",
          fx[0].get("name") == "steam-engine" and fx[0].get("x") == 0.5 and fx[0].get("y") == -3.5, f)
    ents.append({"u": 3, "n": "steam-engine", "t": "generator", "x": 0.5, "y": -3.5, "d": "north", "w": 3, "h": 5,
                 "net": 7})
    w = World({"ents": ents, "center": [0, 0], "radius": 20, "grids": [{"id": 7, "cap_w": 1800000, "used_w": 1799999}]})
    f = next((x for x in w.faults() if x["kind"] == "power_maxed"), None)
    check("world: a boiler with both engines has no code fix (more boilers are the planner's)", f and not f["fixes"], f)


def test_copy_offsets():
    orig = [(12, 8), (16, 30)]
    d = quickcopy.offsets(orig, [(28, 8), (44, 8), (32, 30), (48, 30)])
    check("copy: belt+chest pairs give two shifts", sorted(d) == [(16, 0), (32, 0)], d)
    d = quickcopy.offsets(orig, [(60, 8), (76, 8), (92, 8), (108, 8)], spacing=10)
    check("copy: one point per copy works when they're a build apart", sorted(d) == [(48, 0), (64, 0), (80, 0),
                                                                                     (96, 0)], d)
    check("copy: points too close for copies aren't copies", quickcopy.offsets(orig, [(60, 8), (63, 8)],
                                                                                 spacing=10) == [])
    check("copy: a different shape isn't a copy", quickcopy.offsets(orig, [(28, 8), (40, 40)]) == [])
    d = quickcopy.offsets([(12, 8), (16, 30), (0, 8), (-7, 14)], [(28, 8), (44, 8), (32, 30), (48, 30)])
    check("copy: shared points of the first order (supply chest, pole) don't stop a match",
          sorted(d) == [(16, 0), (32, 0)], d)
    d = quickcopy.offsets([(28, 8), (44, 8), (32, 30), (48, 30)], [(60, 8), (76, 8), (92, 8), (108, 8)])
    check("copy: a two-column unit copied twice for four, not three overlapping times", sorted(d) == [(32, 0), (64, 0)],
          d)


def test_feeder_option():
    rec = {"iron-gear-wheel": {"ingredients": {"iron-plate": 2}, "category": "crafting", "time": 0.5},
           "automation-science-pack": {"ingredients": {"copper-plate": 1, "iron-gear-wheel": 1},
                                       "category": "crafting", "time": 5},
           "copper-cable": {"ingredients": {"copper-plate": 1}, "category": "electronics", "time": 0.5, "makes": 2},
           "electronic-circuit": {"ingredients": {"iron-plate": 1, "copper-cable": 3}, "category": "electronics",
                                  "time": 0.5}}
    iron = [dict(b, lanes=[{}, {"iron-plate": 2}]) for b in _line(1, 4.5, 20, None)]
    copper = [dict(b, lanes=[{"copper-plate": 2}, {}]) for b in _line(101, 10.5, 20, None)]
    w = World({"ents": iron + copper, "center": [10, 7], "radius": 32}, rec)
    o = quickbuild.options(w, rec, [(0.5, 4.5), (0.5, 10.5)])
    red = o.get("automation-science-pack") or {}
    check("feeder: red science from the copper belt plus gears made off the iron belt",
          red.get("feeder", {}).get("recipe") == "iron-gear-wheel" and red.get("feeder", {}).get("left") is True, red)
    circ = o.get("electronic-circuit") or {}
    check("feeder: circuits from the iron belt plus cable made off the copper belt",
          circ.get("feeder", {}).get("recipe") == "copper-cable" and circ.get("feeder", {}).get("left") is False, circ)
    check("feeder: 2 gear assemblers for 3 science (inserter-limited to ~0.4 gears/s each); 3 cable for 2 circuit",
          quickbuild.feeders_needed(rec, "automation-science-pack", "iron-gear-wheel", 3) == 2 and
          quickbuild.feeders_needed(rec, "electronic-circuit", "copper-cable", 2) == 3,
          (quickbuild.feeders_needed(rec, "automation-science-pack", "iron-gear-wheel", 3),
           quickbuild.feeders_needed(rec, "electronic-circuit", "copper-cable", 2)))
    check("feeder: 3 circuit assemblers want 4 cable feeders; a 30-tile belt has room for 3 beside a 3-machine row",
          quickbuild.feeders_needed(rec, "electronic-circuit", "copper-cable", 3) == 4 and
          quickbuild.feeders_that_fit(30, 4, 3) == 3 and quickbuild.feeders_that_fit(60, 4, 3) == 4 and
          quickbuild.feeders_that_fit(10, 4, 3) == 1,
          (quickbuild.feeders_needed(rec, "electronic-circuit", "copper-cable", 3),
           quickbuild.feeders_that_fit(30, 4, 3)))
    check("output belt: named only by words for one, not by the belt it comes off",
          not quickbuild.OUTPUT_BELT.search("make steel off the belt at [gps=1,2]") and
          not quickbuild.OUTPUT_BELT.search("gears made from this belt [gps=1,2], 3 assemblers, into chests") and
          quickbuild.OUTPUT_BELT.search("put the cable on a belt") and
          quickbuild.OUTPUT_BELT.search("plates off that belt, output on a belt"))
    ents, c = quickbuild.feeder_layout(w, red, 1)
    am = [e for e in ents if e["name"] == "assembling-machine-1"][0]
    ins = sorted(e["y"] for e in ents if e["name"] == "inserter")
    check("feeder: gear assembler sits between the belts, inserters at both", am["y"] == 7.5 and ins == [5.5, 9.5]
          and am["recipe"] == "iron-gear-wheel", ents)
    copper_busy = [dict(b, lanes=[{"copper-plate": 2}, {"stone": 1}]) for b in _line(101, 10.5, 20, None)]
    w2 = World({"ents": iron + copper_busy, "center": [10, 7], "radius": 32}, rec)
    check("feeder: not offered when the lane it would use is taken",
          "feeder" not in (quickbuild.options(w2, rec, [(0.5, 4.5)]).get("automation-science-pack") or {}))


def test_mine_layout():
    tiles = {(x, y) for x in range(100, 115) for y in range(0, 9)}  # a 15x9 patch
    lay = quickmine.layout(tiles, 6, toward_x=0)
    check("mine: 6 drills, belt running west toward the destination", lay and lay["drills"] == 6
          and lay["direction"] == "west", lay and {k: v for k, v in lay.items() if k != "ents"})
    if lay:
        drills = [e for e in lay["ents"] if e["name"] == "electric-mining-drill"]
        belts = [e for e in lay["ents"] if e["name"] == "transport-belt"]
        belt_y = belts[0]["y"]
        drops = {(d["x"], d["y"] + (2 if d["direction"] == "south" else -2)) for d in drills}
        check("mine: every drill drops onto the belt", all(abs(dy - belt_y) < 0.01 for _, dy in drops), drops)
        tiles_used = [(math.floor(e["x"] - 1.5 + 0.01) + i, math.floor(e["y"] - 1.5 + 0.01) + j)
                      for e in drills for i in range(3) for j in range(3)]
        check("mine: drills don't overlap", len(tiles_used) == len(set(tiles_used)))
    tall = {(x, y) for x in range(10, 18) for y in range(0, 16)}  # 8 wide, 16 tall
    lay = quickmine.best_layout(tall, 6, (10, 200))
    across = quickmine.layout(tall, 6, 14)
    check("mine: a tall narrow patch gets a north-south belt and more drills than rows across it",
          lay and lay["direction"] == "south" and lay["drills"] == 6 and across and across["drills"] < 6,
          (lay and {k: v for k, v in lay.items() if k != "ents"}, across and across["drills"]))
    if lay:
        drills = [e for e in lay["ents"] if e["name"] == "electric-mining-drill"]
        bx = [e for e in lay["ents"] if e["name"] == "transport-belt"][0]["x"]
        check("mine: mirrored drills face the belt (east of it facing west, west of it facing east)",
              all((d["direction"] == "east" and d["x"] < bx) or (d["direction"] == "west" and d["x"] > bx)
                  for d in drills), drills)
        check("mine: mirrored drills sit on ore", all((math.floor(d["x"]), math.floor(d["y"])) in tall for d in drills))
    check("mine: '60 ore a minute' is 3 drills; '4 drills' is 4", quickmine.wanted_drills(
        "I want at least 60 ore a minute") == 3 and quickmine.wanted_drills("put 4 drills on it") == 4)


def test_named_products():
    opts = ["iron-gear-wheel", "pipe", "iron-chest", "iron-plate"]
    check("named: gears and pipes is two", quickbuild.named_products("make gears and pipes off this belt", opts) == 2)
    check("named: 'pipes, 3 assemblers, into chests' is one",
          quickbuild.named_products("I need pipes made from this belt, 3 assemblers, into chests", opts) == 1)
    check("named: 'plates ... into chests' is none", quickbuild.named_products("plates from this belt, into chests",
                                                                                  ["iron-plate"]) == 0)


def test_router_cross():
    # two lines that must cross: west->east and north->south on an open grid
    g = Grid(set(), (0, 0, 10, 10))
    nets = [("a", (0, 5), (10, 5)), ("b", (5, 0), (5, 10))]
    ents, info = solve(g, nets, None, 10)
    check("router: crossing solved", ents is not None, info)
    if ents:
        tiles = [(int(e["x"] // 1), int(e["y"] // 1)) for e in ents]
        check("router: no tile used twice", len(tiles) == len(set(tiles)))
        check("router: uses an underground", any(e["name"] == "underground-belt" for e in ents))


def test_router_kit():
    g = Grid(set(), (0, 0, 10, 10))
    nets = [("a", (0, 5), (10, 5)), ("b", (5, 0), (5, 10))]
    ents, info = solve(g, nets, {"transport-belt": 5, "underground-belt": 0}, 3)
    check("router: impossible kit is refused", ents is None, info)


def test_rowgen():
    ents, info = row_entities((-54.5, 84.5), "east", "south", "assembling-machine-1", "iron-gear-wheel", 2,
                              second_belt=True)
    ams = [e for e in ents if e["name"] == "assembling-machine-1"]
    check("row: two machines", len(ams) == 2)
    check("row: machine 3 tiles south of the belt", ams[0]["y"] == 87.5, ams[0])
    ins = [e for e in ents if e["name"] == "inserter" and e["x"] == ams[0]["x"]]
    dirs = sorted(e["direction"] for e in ins)
    check("row: input inserters face the two belts", dirs == ["north", "south"], dirs)
    tiles = [(e["x"], e["y"]) for e in ents]
    check("row: nothing overlaps at a center", len(tiles) == len(set(tiles)))
    f, _ = row_entities((0.5, 0.5), "east", "south", "stone-furnace", None, 3, output="belt")
    fur = [e for e in f if e["name"] == "stone-furnace"]
    check("row: furnaces at integer corners", all(e["x"] == int(e["x"]) and e["y"] == int(e["y"]) for e in fur), fur)
    check("row: output belt laid", any(e["name"] == "transport-belt" for e in f))


def test_expand():
    e = expand([{"repeat": 3, "dx": 2, "dy": 0, "entities": [{"name": "stone-furnace", "x": 10, "y": 5}]},
                {"line": "transport-belt", "from": [0.5, 0.5], "to": [3.5, 0.5]}])
    check("expand: repeat x3 + line of 4", len(e) == 7, len(e))
    check("expand: line direction inferred", e[-1]["direction"] == "east")
    check("expand: plan_needs counts it", plan_needs([{"do": "ghosts", "entities": [
        {"repeat": 4, "dx": 2, "entities": [{"name": "stone-furnace", "x": 0, "y": 0}]}]}]) == {"stone-furnace": 4})


def test_lint_rules():
    w = World({"ents": [{"u": 1, "n": "wooden-chest", "t": "container", "x": 0.5, "y": 0.5}], "center": [0, 0]})
    probs = lint([{"do": "place", "name": "iron-chest", "x": 0.5, "y": 0.5}], w, None, {})
    check("lint: chest upgrade in place is allowed", not any("overlaps" in p for p in probs), probs)
    probs = lint([{"do": "place", "name": "assembling-machine-1", "x": 1.5, "y": 1.5, "recipe": "iron-gear-wheel"}],
                 w, None, {"iron-gear-wheel": {"ingredients": {"iron-plate": 2}}})
    check("lint: assembler over a chest is an overlap", any("overlaps" in p for p in probs), probs)
    probs = lint([{"do": "place", "name": "assembling-machine-1", "x": 10, "y": 10, "recipe": "iron-gear-wheel"}],
                 w, None, {"iron-gear-wheel": {"ingredients": {"iron-plate": 2}}})
    check("lint: 3x3 at integer corner flagged", any("should sit" in p for p in probs), probs)
    w2 = World({"ents": [], "center": [0, 0]})
    probs = lint([{"do": "place", "name": "burner-mining-drill", "x": 40, "y": -100, "direction": "south"},
                  {"do": "place", "name": "stone-furnace", "x": 40, "y": -98}], w2, None, {})
    check("lint: a burner drill dropping into a furnace feeds it", not any("nothing feeds" in p for p in probs), probs)
    probs = lint([{"do": "place", "name": "burner-mining-drill", "x": 40, "y": -100, "direction": "north"},
                  {"do": "place", "name": "stone-furnace", "x": 40, "y": -98}], w2, None, {})
    check("lint: a drill facing away doesn't", any("nothing feeds" in p for p in probs), probs)
    probs = lint([{"do": "place", "name": "burner-mining-drill", "x": -38, "y": -25, "direction": "south"},
                  {"do": "place", "name": "iron-chest", "x": -38.5, "y": -23.5}], w2, None, {})
    check("lint: a chest one tile off the drill's output is flagged", any("drops its ore" in p for p in probs), probs)
    probs = lint([{"do": "place", "name": "burner-mining-drill", "x": -38, "y": -25, "direction": "south"},
                  {"do": "place", "name": "iron-chest", "x": -37.5, "y": -23.5}], w2, None, {})
    check("lint: a chest on the drill's output is fine", not any("drops its ore" in p for p in probs), probs)


def test_lint_connect_mixing():
    # line A: coal belts running east ending at 5.5,0.5; line B: plastic belts running south through 10.5,y
    ents = [{"u": i + 1, "n": "transport-belt", "t": "transport-belt", "x": 0.5 + i, "y": 0.5, "d": "east",
             "lanes": [{"coal": 2}, {}]} for i in range(6)]
    ents += [{"u": 100 + j, "n": "transport-belt", "t": "transport-belt", "x": 10.5, "y": -5.5 + j, "d": "south",
              "lanes": [{"plastic-bar": 2}, {}]} for j in range(12)]
    w = World({"ents": ents, "center": [5, 0]})
    probs = lint([{"do": "connect", "item": "transport-belt", "from": [5.5, 0.5], "to": [10.5, 2.5]}], w, None, {})
    check("lint: a connect that runs coal onto a plastic belt is flagged", any("would put coal" in p for p in probs),
          probs)
    probs = lint([{"do": "connect", "item": "transport-belt", "from": [5.5, 0.5], "to": [9.5, 8.5]}], w, None, {})
    check("lint: a connect ending on empty ground isn't", not any("would put" in p for p in probs), probs)


def test_failure_facts():
    f = failure_facts("cannot place assembling-machine-1 at 1.5,2.5: blocked by character@1.2,2.4")
    check("facts: blocked only by the character", f["blocked_only_by_the_character"], f)
    f = failure_facts("cannot place inserter at 1,2: blocked by transport-belt@1,2, character@1,2")
    check("facts: a belt too is not only the character", not f["blocked_only_by_the_character"], f)
    f = failure_facts("needs 1 wooden-chest but you have 0; no chest or machine output within 400 tiles has any, "
                      "and you can't hand-craft the other 1 from what you carry")
    check("facts: item exists nowhere", f["item_exists_nowhere"], f)
    check("facts: already done", failure_facts("automation-2 is already researched")["already_done"])


# ---------------------------------------------------------------------------- tonight's core changes (2026-10-22)
def test_copy_words_heldout():
    import json
    held = json.loads((ROOT / "lab/data/hard_orders.json").read_text())["copy"]
    wrong = [c["order"] for c in held if bool(quickcopy.COPY_WORDS.search(c["order"])) != bool(c["copy"])]
    check(f"quick copy: copy words agree with the held-out copy set ({len(held)} orders)", not wrong, wrong)
    check("quick copy: 'two more like that' / 'x3' / 'same one' are copies",
          all(quickcopy.COPY_WORDS.search(t) for t in ("two more like that at [gps=1,2]", "copy paste that x3",
                                                        "make same one also at [gps=3,4]")))
    check("quick copy: a sulfur-plant complaint with a number isn't a copy (r3)",
          not quickcopy.COPY_WORDS.search("the sulfur plant gets no petroleum gas, only 0.75 a second"))


def test_research_queue_guards():
    import asyncio
    from types import SimpleNamespace
    from jev import fastpaths
    from jev.fastpaths import QUEUE_WORDS, FastPaths
    check("research: queue words caught", all(QUEUE_WORDS.search(t) for t in (
        "research automation then logistics", "queue steel processing after electronics",
        "remove military from the research queue", "research fluid handling and its prerequisites")))
    check("research: a single tech has no queue words", not any(QUEUE_WORDS.search(t) for t in (
        "research automation 2", "can you research steel axe please", "get logistics researched")))
    techs = [{"name": "automation-2"}, {"name": "logistics-2"}, {"name": "steel-axe"}]

    async def call(op, **kw):
        return {"available": techs}

    async def run(step):
        ran.append(step)
        return {"ok": True}

    async def say(text):
        said.append(text)

    async def research(jev, text, ts):
        return "steel-axe", 0.95

    def fake():
        return SimpleNamespace(g=SimpleNamespace(call=call), log=logs.append, name="serf", jev=None,
                               metrics={"fast_path": 0}, runner=SimpleNamespace(run=run), say=say)
    old = fastpaths.decide.research
    fastpaths.decide.research = research
    try:
        for text, want, why in (("research automation 2 and logistics 2", False, "names"),
                                ("research automation-2, then logistics-2", False, "queue"),
                                ("research steel axe", True, None)):
            ran, said, logs = [], [], []
            got = asyncio.run(FastPaths._quick_research(fake(), SimpleNamespace(id=1, text=text)))
            skip = next((r.get("why", "") for r in logs if r.get("kind") == "quick_research_skip"), "")
            check(f"research: {text!r} -> {'quick path' if want else 'the planner'}",
                  got is want and (want or why in skip) and (not want or ran[0].get("tech") == "steel-axe"),
                  (got, skip, ran))
    finally:
        fastpaths.decide.research = old


def test_quickbelt_item_guard():
    items = ["advanced-circuit", "electronic-circuit", "sulfur", "coal", "iron-plate", "copper-plate",
             "transport-belt", "inserter", "iron-chest"]
    infra = {"transport-belt", "inserter", "iron-chest"}

    def guard(order, belt_item):  # the check in FastPaths._quick_belt: skip when the order names other items
        named = [x for x in quickbuild.products_named(order, items) if x not in infra]
        return bool(named) and belt_item not in named
    order = "get the advanced circuits from [gps=10,0] over to [gps=60,0]"
    check("quick belt: 'advanced circuits' named", quickbuild.products_named(order, items) == ["advanced-circuit"],
          quickbuild.products_named(order, items))
    check("quick belt: a sulfur belt end isn't the job for advanced circuits (r5)", guard(order, "sulfur"))
    check("quick belt: an advanced-circuit belt is", not guard(order, "advanced-circuit"))
    check("quick belt: an order naming no item doesn't block it",
          not guard("belt that from [gps=0,0] to the chest at [gps=50,0]", "coal"))
    check("quick belt: 'with belts and inserters' names no cargo",
          not guard("move the coal to the boilers with belts and inserters", "coal"))


def test_quickmine_guard():
    import re
    rec = {"iron-gear-wheel": {"ingredients": {"iron-plate": 2}},
           "copper-cable": {"ingredients": {"copper-plate": 1}, "makes": 2},
           "electronic-circuit": {"ingredients": {"iron-plate": 1, "copper-cable": 3}},
           "electric-mining-drill": {"ingredients": {"electronic-circuit": 3, "iron-gear-wheel": 5, "iron-plate": 10}}}

    def skips(text, stock):  # the guard in FastPaths._quick_mine
        return bool(re.search(r"\bburner", text, re.I)) or craft.most("electric-mining-drill", stock, rec, 2) < 2
    check("quick mine: a fresh map with nothing to make drills from goes to the planner (c1)",
          skips("mine iron at [gps=10,10]", {}))
    check("quick mine: burner drills go to the planner", skips("put 2 burner drills on the coal", {"iron-plate": 999,
                                                                                                 "copper-plate": 999}))
    check("quick mine: plates for two drills are enough", not skips("mine iron at [gps=10,10]",
                                                                    {"iron-plate": 100, "copper-plate": 20}))


def test_says_what_is_wrong():
    from jev.actor import Actor
    s = Actor._says_what_is_wrong
    check("reopen: 'not done yet' alone says nothing new", not s("ops: @serf not done yet, keep going"))
    check("reopen: a number says what's wrong (x-outpost)",
          s("ops: @serf not done yet: drills on grid is 0, needs 2. Keep going on it."))
    check("reopen: a place says what's wrong", s("ops: the belt at [gps=10,-4] is still empty"))
    check("reopen: a sentence says what's wrong", s("ops: the drills are on their own grid and never get any power"))
    check("reopen: a short nudge doesn't", not s("ops: nope, not yet"))


def test_raw_buffer():
    from jev.actor import Actor
    ents = [{"u": 1, "n": "iron-chest", "t": "container", "x": 0.5, "y": 0.5, "inv": {"iron-ore": 3200}},
            {"u": 2, "n": "iron-chest", "t": "container", "x": 4.5, "y": 0.5, "inv": {"iron-plate": 3200}},
            {"u": 3, "n": "iron-chest", "t": "container", "x": 8.5, "y": 0.5, "inv": {"coal": 50, "stone": 3150}},
            {"u": 4, "n": "iron-chest", "t": "container", "x": 12.5, "y": 0.5, "inv": {"coal": 9, "iron-plate": 1}},
            {"u": 5, "n": "inserter", "t": "inserter", "x": 12.5, "y": 1.5, "pku": 4, "dpu": 6},
            {"u": 6, "n": "assembling-machine-1", "t": "assembling-machine", "x": 12.5, "y": 3.5},
            {"u": 7, "n": "stone-furnace", "t": "furnace", "x": 4, "y": 3, "s": "full_output"}]
    w = World({"ents": ents, "center": [0, 0]})
    rb = Actor._buffer
    check("watch: a full chest of ore at a mine is a buffer (oil-r2)", rb(w, {"kind": "chest_full", "u": 1}))
    check("watch: coal and stone together too", rb(w, {"kind": "chest_full", "u": 3}))
    check("watch: a full chest of plates nothing takes from is a store (yellow-blk-r5)",
          rb(w, {"kind": "chest_full", "u": 2}))
    check("watch: a furnace stopped on that store is too",
          rb(w, {"kind": "output_full", "u": 7, "fixes": [{"do": "empty_chest", "x": 4.5, "y": 0.5}]}))
    check("watch: a full chest an inserter takes from is a fault", not rb(w, {"kind": "chest_full", "u": 4}))
    check("watch: an unknown entity is a fault", not rb(w, {"kind": "chest_full", "u": 99}))
    check("watch: other faults aren't stores", not rb(w, {"kind": "no_fuel", "u": 7}))


def test_detailed_order():
    from jev.actor import Actor
    d = Actor._detailed
    check("fix order: a short one is the code fixer's", not d("@serf something's wrong with the iron line at "
                                                             "[gps=10,4], fix it please"))
    check("fix order: 'refuel everything' is too", not d("@serf all the furnaces are out of fuel, get them going"))
    check("fix order: a numbered list says what to do", d("@serf Two fixes. 1) The red science assembler at "
                                                          "[gps=-20.5,-33.5] has no copper. 2) Labs are idle."))
    check("fix order: so does a long description (yellow-blk-r5)", d(
        "@serf The furnaces are out of fuel: the stone furnaces in the column at [gps=74,6] to [gps=74,26] and the "
        "steel furnaces at [gps=84,14] to [gps=84,26]. Give them a permanent coal feed by belt and inserter so "
        "nobody has to fuel them by hand. There's a coal belt full of coal right next to them at [gps=69.5,15] "
        "(and another at [gps=67.5,15]). Use long-handed inserters."))
    check("fix order: gps numbers aren't a list", not d("@serf fix the belt at [gps=1,2] and [gps=3,4]"))


def test_route_clears_only_its_own_attempt():
    import asyncio
    import jev.router
    from jev.steps import Runner

    class G:
        name = "serf"
        def __init__(self):
            self.mined = []
        async def scan(self, center=None, radius=None, tiles=False):
            belt = lambda u, x, y: {"u": u, "n": "transport-belt", "t": "transport-belt", "x": x, "y": y, "by": "serf"}
            return {"ents": [belt(1, 5.5, 0.5), belt(2, 6.5, 0.5),  # an earlier try at these lines
                             belt(3, 5.5, 8.5), belt(4, 6.5, 8.5)],  # a working line the serf built long ago
                    "center": [5, 4]}
        async def call(self, op, **k):
            return {"materials": {}}
        async def me(self):
            return {"position": [0, 0], "inventory": {"transport-belt": 50}}
        async def run(self, a, timeout=None):
            if a["op"] == "mine":
                self.mined.append((a["x"], a["y"]))
            return {"ok": True, "msg": "ok"}

    real = jev.router.solve
    jev.router.solve = lambda *a, **k: (None, "no clean layout")
    try:
        g = G()
        r = Runner(g)
        step = {"do": "route", "pairs": [{"from": [0, 0], "to": [12, 0]}]}
        asyncio.run(r._do_route(step))
        check("route: with no earlier try, a failed layout mines nothing (p2 g5)", g.mined == [], g.mined)
        r.routed = [{"ends": {(0, 0), (12, 0)}, "tiles": {(5, 0), (6, 0)}}]
        asyncio.run(r._do_route(step))
        check("route: it picks up only its earlier try at the same lines", sorted(g.mined) == [(5.5, 0.5), (6.5, 0.5)],
              g.mined)
    finally:
        jev.router.solve = real


def test_fluid_backup():
    from jev.world import fluid_backup
    fb = [{"have": "heavy-oil", "amt": 1000, "cap": 1000, "linked": 1},
          {"have": "light-oil", "amt": 120, "cap": 1000, "linked": 1},
          {"have": "petroleum-gas", "amt": 1000, "cap": 1000, "linked": 0}]
    t = fluid_backup(fb)
    check("fluid backup: names the full outputs and how to drain them (yellow stage oil deadlock)",
          "heavy-oil is backed up" in t and "heavy-oil-cracking" in t and "petroleum-gas is backed up" in t
          and "no pipe takes it away" in t and "light-oil" not in t, t)
    check("fluid backup: nothing full, nothing said", fluid_backup([{"have": "water", "amt": 5, "cap": 100}]) == "")
    w = World({"ents": [{"u": 1, "n": "oil-refinery", "t": "assembling-machine", "x": 0.5, "y": 0.5, "w": 5, "h": 5,
                         "s": "full_output", "r": "advanced-oil-processing", "fout": fb}], "center": [0, 0]})
    f = [x for x in w.faults() if x["kind"] == "output_full"]
    check("fluid backup: the refinery's output-full fault says which", f and "heavy-oil is backed up" in f[0]["text"],
          [x["text"] for x in w.faults()])


def test_project_by_hand():
    from types import SimpleNamespace
    from jev.project import Project
    actor = SimpleNamespace(stocked=[{"x": 129.5, "y": 14.5, "item": "stone", "count": 450, "topped": 4, "moved": 1700},
                                     {"x": 1.5, "y": 2.5, "item": "coal", "count": 100}],
                            fuelled=[(0, 0), (1, 1), (2, 2)])
    t = Project._by_hand(SimpleNamespace(actor=actor))
    check("project: the report says what the serf keeps going by hand", "stone into the chest at [gps=130,14]" in t
          and "topped up 4 times" in t and "3 burners" in t and "coal" not in t, t)
    check("project: nothing by hand, nothing said",
          Project._by_hand(SimpleNamespace(actor=SimpleNamespace(stocked=[], fuelled=[]))) == "")


def test_numbered_order():
    from jev.actor import Actor
    n = Actor._numbered
    check("numbered: '1) ... 2) ...' (p2 copper)", n("@serf Copper is short. 1) Add 10 drills. 2) Swap the furnaces."))
    check("numbered: '(1) ... (2) ...'", n("@serf Two things. (1) Research queue: lubricant. (2) Purple feeds."))
    check("numbered: '1. ... 2. ...'", n("@serf do this: 1. lay the belt 2. place the chest"))
    check("numbered: one item isn't a list", not n("@serf 1) build a steel column at [gps=10,4]"))
    check("numbered: gps numbers aren't", not n("@serf belt from [gps=1,2] to [gps=2,1]"))
    check("numbered: a long one-job order isn't (t-red-block stays a quick build)", not n(
        "@serf Two belts start here: iron plates at [gps=1,2] and copper plates at [gps=1,4], both running east, and "
        "there's a power pole at [gps=3,3]. Make red science from them automatically into a chest, 1 a minute."))


def test_question_marks_order():
    import asyncio
    from types import SimpleNamespace
    from jev.actor import Actor, Order
    o = Order(1, "@serf build PU", "boss", "plan", [])
    o.status = "working"
    said = []
    a = SimpleNamespace(name="serf", current=o, project=None, log=lambda r: None, last_said=None,
                        _heard=lambda who, t: None,
                        g=SimpleNamespace(say=lambda t: asyncio.sleep(0, said.append(t))))
    asyncio.run(Actor.say(a, "acid plant has sulfur now. Want me to divert adv circuits to the PU build?"))
    asyncio.run(Actor.say(a, "on it"))
    check("question: a question while on an order is kept on it (c1 PU order)", o.asked and "divert" in o.asked, o.asked)


def test_project_stuck():
    import tempfile
    from types import SimpleNamespace
    from jev.project import Project
    with tempfile.TemporaryDirectory() as d:
        pr = SimpleNamespace(workdir=Path(d), STUCK_H=2.0)
        check("stuck: a new level says nothing", Project._stuck(pr, {"level": 7}) == "")
        (Path(d) / "level.json").write_text(json.dumps({"level": 7, "since": time.time() - 3 * 3600}))
        t = Project._stuck(pr, {"level": 7})
        check("stuck: 3 hours at one milestone gets the nudge", "milestone 7 for 3.0 hours" in t, t)
        check("stuck: a level change resets it", Project._stuck(pr, {"level": 8}) == ""
              and json.loads((Path(d) / "level.json").read_text())["level"] == 8)


def test_fluid_reaches():
    import asyncio
    from types import SimpleNamespace
    from jev.actor import Actor

    def actor(fin):
        ents = [{"u": 1, "n": "chemical-plant", "t": "assembling-machine", "x": 10.5, "y": 10.5, "w": 3, "h": 3,
                 "fin": fin}]
        async def world(c, r):
            return World({"ents": ents, "center": [10, 10]})
        return SimpleNamespace(world=world)
    chk = {"check": "fluid_reaches", "x": 10.5, "y": 10.5, "fluid": "petroleum-gas"}
    ok, msg = asyncio.run(Actor._check(actor([{"want": "petroleum-gas", "have": "petroleum-gas", "amt": 40}]), chk))
    check("fluid_reaches: petroleum at the plastic plant's inlet passes", ok, msg)
    ok, msg = asyncio.run(Actor._check(actor([{"want": "petroleum-gas", "have": None, "amt": 0}]), chk))
    check("fluid_reaches: an empty inlet fails and says so (p1's false 'done')", not ok and "no petroleum-gas" in msg,
          msg)
    ok, msg = asyncio.run(Actor._check(actor([{"want": "petroleum-gas", "amt": 0, "pipes": ["water"]}]), chk))
    check("fluid_reaches: ... and names what its pipes carry instead", not ok and "carry water" in msg, msg)


def test_ratios():
    from jev.ratios import solve, solve_oil, table
    plan = solve({"automation-science-pack": 60})
    st = {x["recipe"]: x for x in plan["steps"]}
    check("ratios: 60 red/min = 6.67 assembler-2s (5 s, speed 0.75)",
          abs(st["automation-science-pack"]["count"] - 6.667) < 0.01, st["automation-science-pack"])
    check("ratios: ... 120 iron plates/min = 3.2 steel furnaces", abs(st["iron-plate"]["count"] - 3.2) < 0.01
          and abs(plan["raw"]["iron-ore"] - 120) < 0.01, (st["iron-plate"], plan["raw"]))
    p2 = solve({"production-science-pack": 45})
    s2 = {x["recipe"]: x for x in p2["steps"]}
    check("ratios: 45 purple/min = 450 rails/min and 375 steel/min (rails + electric furnaces)",
          abs(s2["rail"]["per_min"] - 450) < 0.1 and abs(s2["steel-plate"]["per_min"] - 375) < 0.1,
          (s2["rail"], s2["steel-plate"]))
    o = solve_oil({"petroleum-gas": 55 * 12, "light-oil": 0, "heavy-oil": 0})
    check("ratios: petroleum only = refinery + full cracking (97.5 petroleum per refinery run)",
          abs(o["refineries"] - 55 * 12 / 97.5 * 5 / 60) < 1e-6 and o["heavy_crackers"] > 0 and o["light_crackers"] > 0, o)
    o = solve_oil({"heavy-oil": 600})
    check("ratios: lots of heavy oil leaves petroleum over, and says it needs a consumer",
          o["surplus"].get("petroleum-gas", 0) > 0, o)
    check("ratios: the table names machines, raw and drills", "6.67 exact" in table(plan) and "drills" in table(plan))


def test_keeper_state():
    import tempfile
    from types import SimpleNamespace
    from jev.actor import Actor
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "keepers.json"
        a = SimpleNamespace(state_path=p, fuelled=[(1.5, 2.5)], stocked=[{"at": [3, 4], "item": "coal"}],
                            watches=[{"at": (5.0, 6.0), "what": "mine"}], log=lambda r: None)
        Actor.save_state(a)
        b = SimpleNamespace(state_path=p, fuelled=[], stocked=[], watches=[], log=lambda r: None)
        b.save_state = lambda: Actor.save_state(b)
        Actor.load_state(b)
        check("keepers: lists survive a new session", b.fuelled == [(1.5, 2.5)] and b.stocked == a.stocked
              and b.watches[0]["at"] == (5.0, 6.0), (b.fuelled, b.stocked, b.watches))
        p.write_text("{not json")
        c = SimpleNamespace(state_path=p, fuelled=[], stocked=[], watches=[], logs=[])
        c.log, c.save_state = c.logs.append, lambda: None
        Actor.load_state(c)
        check("keepers: a corrupt file is logged, not fatal", c.fuelled == [] and c.logs and c.logs[0]["where"] ==
              "load_state", c.logs)
    f = SimpleNamespace(fuelled=[])
    for xy in [(1.0, 1.0), (1.4, 1.2)] + [(float(i * 3), 0.0) for i in range(1, 50)]:
        Actor._remember_fuelled(f, *xy)
    check("keepers: a burner within a tile is remembered once, at most 40", len(f.fuelled) == 40
          and sum(1 for x in f.fuelled if x == (1.0, 1.0)) <= 1, len(f.fuelled))


def test_project_obvious():
    from jev.project import OBVIOUS
    check("project: big goals are projects", all(OBVIOUS.search(t) for t in (
        "@serf project: beat the game", "launch a rocket", "can you take charge of the base", "build the whole factory",
        "run the base for me")))
    check("project: everyday orders aren't", not any(OBVIOUS.search(t) for t in (
        "build a red science block at [gps=1,2]", "launch the drills on the iron patch", "build the smelter",
        "fix the base's power")))


def test_campaign_targets():
    from types import SimpleNamespace
    sys.path.insert(0, str(ROOT / "bench"))
    sys.path.insert(0, str(ROOT / "scripts"))
    import campaign
    from jev import progress
    names = {lv: name for lv, name, _ in progress.MILESTONES}
    met = campaign.Campaign.target_met
    check("campaign: target 5 met by oil alone (no green science needed)",
          met(SimpleNamespace(target="5"), {"milestones": [names[5]]}))
    check("campaign: target '7,8' needs both", not met(SimpleNamespace(target="7,8"), {"milestones": [names[7]]})
          and met(SimpleNamespace(target="7,8"), {"milestones": [names[7], names[8], names[1]]}))
    grow = campaign.Campaign.target_growth(SimpleNamespace(target="3,5"),
                                           {"items": {"automation-science-pack": 100}, "fluids": {"petroleum-gas": 50}},
                                           {"items": {"automation-science-pack": 117}, "fluids": {"petroleum-gas": 140}})
    check("campaign: growth per target product (fluids for petroleum)",
          grow == {"automation-science-pack": 17, "petroleum-gas": 90}, grow)

    def sustained(more):  # the rule in the campaign's sustain check
        return all(v >= campaign.CONFIRM_NEED.get(k, campaign.CONFIRM_MIN) for k, v in more.items())
    check("campaign: 90 petroleum in 15 min isn't sustained (oil-r3)", not sustained({"petroleum-gas": 90}))
    check("campaign: 17 red packs in 15 min is", sustained({"automation-science-pack": 17}))


def test_lint_drill_outputs():
    w = World({"ents": [{"u": 1, "n": "iron-chest", "t": "container", "x": 10.5, "y": 2.5}], "center": [0, 0]})
    probs = lint([{"do": "place", "name": "electric-mining-drill", "x": 0.5, "y": 0.5, "direction": "north"}], w, None, {})
    check("lint: an electric drill dropping on nothing is flagged", any("drops its ore" in p for p in probs), probs)
    probs = lint([{"do": "place", "name": "electric-mining-drill", "x": 0.5, "y": 0.5, "direction": "north"},
                  {"do": "place", "name": "transport-belt", "x": 0.5, "y": -1.5, "direction": "east"}], w, None, {})
    check("lint: an electric drill dropping on a planned belt is fine", not any("drops its ore" in p for p in probs), probs)
    probs = lint([{"do": "place", "name": "electric-mining-drill", "x": 10.5, "y": 0.5, "direction": "south"}], w, None,
                 {})
    check("lint: a drill dropping into a chest already built is fine", not any("drops its ore" in p for p in probs),
          probs)
    probs = lint([{"do": "place", "name": "electric-mining-drill", "x": 20.5, "y": 0.5, "direction": "north"},
                  {"do": "connect", "item": "transport-belt", "from": [15, -1], "to": [30, -1]}], w, None, {})
    check("lint: a drill over a belt the plan routes later isn't flagged", not any("drops its ore" in p for p in probs),
          probs)



def _flow(ents: list[dict], start: tuple[float, float]):
    """Where items put on the belt at `start` can go through these entities: the tiles reached, and side-loads onto a
    belt that also has an input from behind (half a belt lost) or onto an underground entrance."""
    from jev.busgen import DIRS
    tiles = {}
    for e in ents:
        if e["name"] == "splitter":
            dx, dy = DIRS[e["direction"]]
            ax, ay = -dy, dx  # across
            for k in (-0.5, 0.5):
                tiles[(math.floor(e["x"] + ax * k), math.floor(e["y"] + ay * k))] = e
        else:
            tiles[(math.floor(e["x"]), math.floor(e["y"]))] = e
    feeders = {}  # tile -> tiles that push into it

    def ahead(t, e):
        dx, dy = DIRS[e["direction"]]
        if e["name"] == "underground-belt" and e.get("type") == "input":
            for k in range(1, 6):
                o = tiles.get((t[0] + dx * k, t[1] + dy * k))
                if o and o["name"] == "underground-belt" and o.get("type") == "output" and o["direction"] == e["direction"]:
                    return [(t[0] + dx * k, t[1] + dy * k)]
            return []
        return [(t[0] + dx, t[1] + dy)]
    for t, e in tiles.items():
        for n in ahead(t, e):
            feeders.setdefault(n, []).append(t)
    seen, todo, bad = set(), [(math.floor(start[0]), math.floor(start[1]))], []
    while todo:
        t = todo.pop()
        if t in seen or t not in tiles:
            continue
        seen.add(t)
        e = tiles[t]
        if e["name"] == "splitter":  # whichever side items come in, they leave by both
            todo += [k for k, v in tiles.items() if v is e and k not in seen]
        for n in ahead(t, e):
            if n not in tiles:
                seen.add(n)  # off the end (an exit tile)
                continue
            ne = tiles[n]
            dx, dy = DIRS[ne["direction"]]
            behind = (n[0] - dx, n[1] - dy)
            ug_jump = e["name"] == "underground-belt" and e.get("type") == "input"
            if ne["name"] == "underground-belt" and ne.get("type") == "input" and t != behind:
                bad.append(f"side-load into underground at {n}")
            elif ne["name"] == "transport-belt" and t != behind and not ug_jump and behind in feeders.get(n, []):
                bad.append(f"side-load onto a fed belt at {n}")
            todo.append(n)
    return seen, bad


def test_bus():
    from jev.busgen import Bus
    for d, side in (("south", "east"), ("east", "north"), ("north", "west"), ("west", "south"), ("south", "west")):
        b = Bus(name="t", x=10.5, y=-4.5, direction=d, side=side, lanes=["a", "b", "c", "d", "spare"], length=40)
        lanes = b.lay()
        lane_tiles = {i: {(math.floor(x), math.floor(y)) for x, y in (b.at(k, b.u(i)) for k in range(b.length))}
                      for i in range(5)}
        ok_all, why = True, []
        for i in range(4):
            a = 6 + 5 * i
            tap, ex, mine = b.tap(i, a)
            mt = (math.floor(mine[0][0]), math.floor(mine[0][1]))
            rest = [e for e in lanes if (math.floor(e["x"]), math.floor(e["y"])) != mt]
            seen, bad = _flow(rest + tap, b.at(0, b.u(i)))
            exit_t = (math.floor(ex["x"]), math.floor(ex["y"]))
            end_t = tuple(math.floor(v) for v in b.at(b.length - 1, b.u(i)))
            others = set().union(*(lane_tiles[j] for j in range(5) if j != i))
            occupied = {}
            for e in rest + tap:
                k = (math.floor(e["x"]), math.floor(e["y"]))
                if e["name"] != "splitter":
                    occupied[k] = occupied.get(k, 0) + 1
            if exit_t not in seen or end_t not in seen or seen & others or bad or any(v > 1 for v in occupied.values()):
                ok_all = False
                why.append((d, side, i, exit_t in seen, end_t in seen, len(seen & others), bad[:2]))
            m_ents, entry = b.merge(4, a + 2) if i == 0 else b.merge(i, a + 2)
        check(f"bus {d}/{side}: a tap on every lane carries that lane (all of it, no side-loads) past the bus edge, "
              "and the lane runs on", ok_all, why)
        # merges: a spare lane started from the side, and an east and a west lane side-loaded
        okm, whym = True, []
        for i in (4, 1, 2):
            a = 20
            m_ents, entry = b.merge(i, a)
            lane = [] if i == 4 else [e for e in lanes if b.along_of(e["x"], e["y"]) > a and
                                      (math.floor(e["x"]), math.floor(e["y"])) in lane_tiles[i]]
            if i == 4:
                lane = [{"name": "transport-belt", "x": x, "y": y, "direction": d}
                        for x, y in (b.at(k, b.u(4)) for k in range(a + 1, b.length))]
            seen, bad = _flow(m_ents + lane, (entry["x"], entry["y"]))
            end_t = tuple(math.floor(v) for v in b.at(b.length - 1, b.u(i)))
            others = set().union(*(lane_tiles[j] for j in range(5) if j != i))
            if end_t not in seen or seen & others or (i == 4 and bad):
                okm = False
                whym.append((i, end_t in seen, len(seen & others), bad[:2]))
        check(f"bus {d}/{side}: merges reach their lane (a spare lane fully, no side-load) and no other", okm, whym)
    b = Bus(name="t", x=0.5, y=0.5, direction="south", side="east", lanes=["a", "b"], length=30)
    b.joins.append({"kind": "tap", "lane": 0, "at": 10, "end": [0, 0]})
    check("bus: rows within 4 of another join are refused, others free",
          b.rows_free(12) is not None and b.rows_free(14) is None and b.rows_free(28) is not None)
    fb = Bus(name="f", x=0.5, y=0.5, direction="south", side="east", lanes=["iron-plate", "copper-plate", "coal",
                                                                            "stone", "spare"], length=40)
    rows = [a for i, a, _ in fb.sample_tiles() if i == 0]
    samples = [(0, a, 8) for a in rows] + [(1, a, 8 if a < 20 else 0) for a in rows] + [(2, a, 0) for a in rows] + \
        [(3, a, 3) for a in rows]
    words = fb.flow_words(samples)
    check("bus flow: a lane nothing taps that stops at row 16 is still filling, not used up",
          "filling, items reach row 16" in words[1], words[1])
    fb.joins.append({"kind": "tap", "lane": 1, "at": 8, "end": [0, 0]})
    words = fb.flow_words(samples)
    check("bus flow: backed up / used up by row / empty / flowing, one line per lane in use",
          len(words) == 4 and "backed up to the end" in words[0] and "used up by row 16" in words[1] and
          "empty" in words[2] and "flowing, 3/8" in words[3], words)
    d = Bus.from_dict(json.loads(json.dumps(b.to_dict())))
    check("bus: round-trips through json (the game's layout store)", d.to_dict() == b.to_dict() and "lanes: 0 a" in
          d.describe())



def test_research_keeper():
    import asyncio
    from types import SimpleNamespace
    from jev.project import Project

    class G:
        name = "serf"

        def __init__(self, researching):
            self.researching, self.queued = researching, []

        async def call(self, op, **kw):
            if op == "progress":
                return {"research": self.researching, "ents": {"lab": 4}, "items": {}, "fluids": {},
                        "by_recipe": {"automation-science-pack": 2, "logistic-science-pack": 1}, "techs": 20}
            if op == "techs":
                return {"available": [
                    {"name": "toward-goal", "units": 900, "packs": ["automation-science-pack", "logistic-science-pack"],
                     "toward": True},
                    {"name": "chemical-thing", "units": 10, "packs": ["automation-science-pack", "chemical-science-pack"]},
                    {"name": "big-green", "units": 300, "packs": ["automation-science-pack", "logistic-science-pack"]},
                    {"name": "small-green", "units": 50, "packs": ["automation-science-pack", "logistic-science-pack"]},
                    {"name": "trigger-tech", "units": 0, "packs": []}]}
            if op == "research":
                self.queued.append(kw["tech"])
                return {"ok": True, "msg": "queued"}
            raise AssertionError(op)

    async def go(g):
        pr = SimpleNamespace(actor=SimpleNamespace(g=g), active=True, RESEARCH_EVERY=0, kept_research=[], logs=[],
                             toward="rocket-silo")
        pr._log = pr.logs.append

        async def sleep(secs):
            if pr.logs or len(g.queued) or getattr(pr, "_n", 0) > 2:
                pr.active = False
            pr._n = getattr(pr, "_n", 0) + 1
        pr._sleep = sleep
        await Project._keep_research(pr)
        return pr
    g = G(None)
    pr = asyncio.run(go(g))
    check("research keeper: idle labs get a tech toward the goal the base's packs pay for, before cheaper filler",
          g.queued == ["toward-goal"] and pr.kept_research == ["toward-goal"], (g.queued, pr.logs))
    g = G("automation")
    asyncio.run(go(g))
    check("research keeper: leaves a running research it can pay for alone", g.queued == [], g.queued)
    g = G("chemical-thing")
    asyncio.run(go(g))
    check("research keeper: puts a payable tech ahead of one needing packs the base doesn't make",
          g.queued == ["toward-goal"], g.queued)



def test_row_extends_short_belt():
    from jev.rowgen import extend_input
    w = World({"ents": [belt(1, 0.5, 0.5, "east", items={"iron-plate": 2}), belt(2, 1.5, 0.5, "east")],
               "center": [0, 0]})
    probs = lint([{"do": "row", "belt": [0.5, 0.5], "machine": "assembling-machine-1", "recipe": "iron-gear-wheel",
                   "count": 3, "side": "south"}], w, None, {})
    check("row: a 2-tile belt under a 3-machine row isn't flagged (the row carries its belt on)",
          not any("nothing" in p for p in probs), probs)
    ext = extend_input((0.5, 0.5), "east", 15, w.at)
    check("row: the extension starts past the existing belt and covers the row",
          ext and ext[0]["x"] == 2.5 and ext[-1]["x"] == 14.5 and all(e["direction"] == "east" for e in ext), ext[:2])
    w2 = World({"ents": [belt(1, 0.5, 0.5, "east"), {"u": 3, "n": "iron-chest", "t": "container", "x": 6.5, "y": 0.5}],
                "center": [0, 0]})
    ext = extend_input((0.5, 0.5), "east", 15, w2.at)
    check("row: the extension stops at the first thing in the way", [e["x"] for e in ext] == [1.5, 2.5, 3.5, 4.5, 5.5],
          [e["x"] for e in ext])
    w3 = World({"ents": [], "center": [0, 0]})
    plan = [{"do": "merge_lanes", "left": [61.5, -43.5], "right": [61.5, -39.5], "at": [64.5, -41.5],
             "direction": "south", "to": [64.5, -26.5]},
            {"do": "row", "belt": [64.5, -36.5], "machine": "stone-furnace", "recipe": "steel-plate", "count": 5,
             "side": "west", "output": "belt"}]
    probs = lint(plan, w3, None, {})
    check("lint: a row along the belt a merge_lanes step lays earlier in the plan isn't flagged (b3)", probs == [], probs)



def test_belt_end_targets():
    from jev.steps import belt_end_targets
    w = World({"ents": [belt(1, 0.5, 0.5, "east"), belt(2, 1.5, 0.5, "east"),
                        belt(3, 5.5, 5.5, "south"), belt(4, 5.5, 6.5, "south")], "center": [0, 0]})
    t = belt_end_targets(w)
    check("route: the free tile in front of each open belt end is kept clear, and only those",
          t == {(2, 0), (5, 7)}, t)
    t2 = belt_end_targets(w, {(1, 0)})
    check("route: ... except where the belt is a line's own source (an endpoint)", t2 == {(5, 7)}, t2)



def test_lessons_route_tool_complaints():
    import os
    import tempfile
    from jev import library
    with tempfile.TemporaryDirectory() as d:
        old = os.environ.get("JEV_LIBRARY")
        os.environ["JEV_LIBRARY"] = d
        try:
            r1 = library.save_lesson("If the tap and bus_in ops crash (TypeError), stop using them and hand-lay "
                                     "splitters instead.")
            r2 = library.save_lesson("Fuel for a furnace column: ore on one lane, coal on the other lane.")
            check("lessons: a rule to avoid a harness op goes to the maintainers, not the planners' rules",
                  r1.startswith("not saved") and (Path(d) / "tool_complaints.jsonl").exists()
                  and library.lessons() == ["Fuel for a furnace column: ore on one lane, coal on the other lane."],
                  (r1, library.lessons()))
            check("lessons: a game rule is saved", r2 == "saved")
        finally:
            if old is None:
                os.environ.pop("JEV_LIBRARY", None)
            else:
                os.environ["JEV_LIBRARY"] = old



def test_step_refs():
    from jev.steps import resolve_refs, step_end
    st, miss = resolve_refs({"do": "row", "belt": "end:2", "count": 3}, {2: [10.5, 4.5]})
    check("refs: end:N becomes the tile step N reported", st["belt"] == [10.5, 4.5] and not miss, st)
    st, miss = resolve_refs({"do": "connect", "from": "end:1", "to": [1, 2]}, {})
    check("refs: an end not reported yet is named as missing", miss == [1] and st["from"] == "end:1", (st, miss))
    check("refs: tap and row report their ends", step_end({"end": [1.5, 2.5]}) == [1.5, 2.5] and
          step_end({"info": {"output_belt_end": [3.5, 4.5]}}) == [3.5, 4.5] and step_end({"msg": "x"}) is None)
    w = World({"ents": [], "center": [0, 0]})
    probs = lint([{"do": "row", "belt": "end:1", "machine": "assembling-machine-2", "recipe": "iron-gear-wheel",
                   "count": 2}], w, None, {})
    check("refs: lint passes over a step that uses a run-time end", not any("malformed" in p for p in probs), probs)
    from jev.lint import plan_points
    plan = [{"do": "tap", "bus": "main", "lane": "iron-plate", "at": 4},
            {"do": "connect", "item": "transport-belt", "from": "end:1", "to": [30.5, 4.5]},
            {"do": "connect", "item": "pipe", "from": [1, 1], "to": "end:1", "to_fluid": "water"},
            {"do": "row", "belt": "end:1", "machine": "assembling-machine-2", "count": 2},
            {"do": "merge_lanes", "left": "end:1", "right": [2.5, 2.5], "at": "end:1", "direction": "east"}]
    try:
        plan_points(plan), plan_needs(plan), lint(plan, w, None, {})
        ok_ = True
    except Exception as e:  # noqa: BLE001
        ok_ = repr(e)
    check("refs: plan points, items needed and lint take a plan full of end:N references", ok_ is True, ok_)



def test_underground_pair_off_view():
    ug = {"u": 5, "n": "underground-belt", "t": "underground-belt", "x": 9.5, "y": 0.5, "d": "west", "ug": "input",
          "pair": 99}
    w = World({"ents": [belt(4, 10.5, 0.5, "west"), ug], "center": [12, 0], "radius": 3})
    reasons = [ln.end_reason for ln in w.lines]
    check("world: an underground entrance whose exit is outside the view isn't called broken",
          any("past the edge" in r for r in reasons) and not any("no exit" in r for r in reasons), reasons)
    ug2 = dict(ug)
    ug2.pop("pair")
    w2 = World({"ents": [belt(4, 10.5, 0.5, "west"), ug2], "center": [12, 0], "radius": 3})
    check("world: ... one with no partner at all still is", any("no exit" in ln.end_reason for ln in w2.lines),
          [ln.end_reason for ln in w2.lines])



def test_todo_bridge():
    """Todo List tasks assigned to the serf become orders in list order (after chat orders); status and plan steps go
    back to the task; done ticks it; an unassigned task drops its order; a failed task edited by a player is tried
    again."""
    import asyncio as _a
    import tempfile
    from jev.actor import Actor, Order
    from jev.todo_bridge import TodoBridge

    class Todo:  # the Todo-List remote interface, in Python
        def __init__(self):
            self.tasks, self.assignees, self.calls = [], set(), []

        def handle(self, fn, args):
            self.calls.append(fn)
            if fn == "version":
                return 1
            if fn == "add_assignee":
                self.assignees.add(args[0])
                return True
            if fn == "get_tasks":
                return [dict(x) for x in self.tasks if not x["done"]] or {}
            task = next((x for x in self.tasks if x["id"] == args[0]), None)
            if task is None:
                return False
            if fn == "update_task":
                task.update(args[1])
            elif fn == "set_subtasks":
                task["subtasks"] = [dict(s, owner=args[1]) for s in args[2]]
            elif fn == "mark_complete":
                task["done"] = True
            return True

    class G:
        name, away = "serf", False

        def __init__(self, todo):
            self.todo, self.cancels = todo, []

        async def call(self, op, timeout=30, **kw):
            assert op == "todo"
            return {"available": True, "result": self.todo.handle(kw["fn"], kw["args"])}

        async def cancel(self, reason="", job=None):
            self.cancels.append(reason)

    if True:  # (no planner here: Todo tasks are read by the plain rules, as orders for the planner)
        todo = Todo()
        todo.tasks = [{"id": 1, "title": "Roboport grid", "task": "as ghosts", "assignee": "serf", "done": False,
                       "created_by": "otterplex"},
                      {"id": 2, "title": "Dump stone", "task": "", "assignee": "serf", "done": False,
                       "created_by": "otterplex"},
                      {"id": 3, "title": "Fulgora", "task": "", "assignee": "otterplex", "done": False}]
        a = Actor(G(todo), None, Path(tempfile.mkdtemp()), "serf", think=False)
        a.orders.append(Order(50, "follow me", "otterplex", "plan", []))  # a chat order
        a.next_id = 51
        b = TodoBridge(a)
        _a.run(b.tick())
        o1, o2 = a.order_by_id(b.by_task[1]), a.order_by_id(b.by_task[2])
        r1 = ("serf" in todo.assignees and o1.text == "Roboport grid: as ghosts" and o2.text == "Dump stone"
              and 3 not in b.by_task and a._next_order().id == 50 and todo.tasks[1]["status"].startswith("serf · queued"))
        a.orders[0].status = "done"
        nxt = a._next_order()
        o1.status = "working"
        a.view = {"order": o1.id, "goal": "g", "steps": ["fetch roboports", "ghost them", "power"],
                  "states": ["ok", "run", "todo"]}
        _a.run(b.tick())
        t1 = todo.tasks[0]
        r2 = (nxt is o1 and t1["status_kind"] == "progress" and "step 2 of 3: ghost them" in t1["status"]
              and [s["done"] for s in t1["subtasks"]] == [True, False, False] and t1["subtasks"][0]["owner"] == "serf")
        o1.status = "done"
        todo.tasks[1]["assignee"] = "otterplex"
        _a.run(b.tick())
        r3 = todo.tasks[0]["done"] and o2.status == "cancelled" and 2 not in b.by_task
        todo.tasks[1]["assignee"] = "serf"
        _a.run(b.tick())
        o2b = a.order_by_id(b.by_task[2])
        o2b.status, o2b.fail_reason = "failed", "no lava within 100 tiles"
        _a.run(b.tick())
        r4 = todo.tasks[1]["status_kind"] == "error" and "no lava" in todo.tasks[1]["status"] and b.by_task[2] == o2b.id
        todo.tasks[1]["task"] = "the lava is east of the furnaces"
        _a.run(b.tick())
        r5 = b.by_task[2] != o2b.id and a.order_by_id(b.by_task[2]).status == "new"
    check("todo bridge: tasks become orders after chat orders; status and steps go back; done ticks; unassigned drops;"
          " a failed task edited is retried", r1 and r2 and r3 and r4 and r5, (r1, r2, r3, r4, r5))


def test_fail_reason():
    from jev.actor import fail_reason
    a = fail_reason("Steps done:\n1. take at 85,-19: ok\n\nFailed at step 2: {\"do\": \"take\"}\nError: no entity at 54.5,127.5\n"
                    "10 steps were not run yet.")
    b = fail_reason("Expectations not met: 1 machines without power near 32,-128; 6 planned buildings still unbuilt\n"
                    "Look at the area again if you need to")
    check("fail reason: the error or the unmet expectation, not the 'Steps done:' heading",
          a == "no entity at 54.5,127.5" and b.startswith("1 machines without power near 32,-128") and
          fail_reason("") == "the checks never passed", (a, b))


def test_orders_survive_a_restart():
    import tempfile
    from jev.actor import Actor, Order

    class G:
        name, away = "serf", False

    d = Path(tempfile.mkdtemp())
    a = Actor(G(), None, d, "serf", think=False)
    a.orders_path = d / "serf-orders.json"
    a.orders = [Order(4, "make a roboport grid", "otterplex", "plan", [(1.0, 2.0)], status="working"),
                Order(5, "dump stone in lava", "otterplex", "plan", [], status="new"),
                Order(3, "boulders", "otterplex", "plan", [], status="failed")]
    a.orders[1].notes.append("otterplex: the lava to the east")
    a.orders[0].history.append("Failed at step 1: take roboport at 54.5,127.5: no entity there")
    a.next_id = 6
    a.save_orders()
    b = Actor(G(), None, d, "serf", think=False)
    b.orders_path = a.orders_path
    got = b.load_orders()
    check("orders survive a restart: the open ones come back queued, with notes and spots; the next id continues",
          [(o.id, o.status) for o in got] == [(4, "new"), (5, "new")] and got[0].points == [(1.0, 2.0)]
          and "the lava to the east" in got[1].notes[0] and "restarted" in got[0].notes[-2]
          and "before the restart: Failed at step 1" in got[0].notes[-1] and b.next_id == 6,
          [(o.id, o.status, o.notes) for o in got])


def test_surface_ops_get_the_planet():
    import asyncio as _a
    from jev.game import Game

    class Crew:
        def __init__(self):
            self.calls = []

        async def call(self, op, timeout=30, **kw):
            self.calls.append((op, kw))
            if op == "self":
                return {"surface": "vulcanus", "position": [0, 0]}
            if op == "hop":
                return {"surface": "nauvis", "position": [0, 0]}
            return {}

    async def go():
        c = Crew()
        g = Game(c, "serf")
        await g.call("query", what="materials")
        await g.me()
        await g.call("query", what="materials")
        await g.call("act", actions=[])
        await g.call("query", what="materials", surface="fulgora")
        await g.call("hop", agent="serf", planet="nauvis")
        await g.call("audit")
        return c.calls

    calls = _a.run(go())
    got = [kw.get("surface") for op, kw in calls if op in ("query", "act", "audit")]
    check("surface ops: before it knows, none; then the serf's planet, never on other ops, an explicit one kept, and "
          "a hop moves it", got == [None, "vulcanus", None, "fulgora", "nauvis"], got)


def test_audit_spot_per_problem():
    from jev import audit as A
    a = {"machines": 48, "groups": {"low-density-structure": {
        "n": 48, "working": 12, "starved": 0, "blocked": 12, "other": 24, "why_other": "no_power",
        "at": [-11.5, 169.5], "at_blocked": [-11.5, 169.5], "at_other": [257.5, -184.5]}}}
    line = next(x for x in A.words(a).splitlines() if "low-density" in x)
    check("audit words: each problem's count has its own example spot (live test: '24 no_power e.g. at' a blocked "
          "machine)", "12 blocked (e.g. [gps=-11.5,169.5])" in line and "24 no_power (e.g. [gps=257.5,-184.5])" in line,
          line)


def test_audit_ore_words():
    from jev import audit as A
    a = {"machines": 10, "status": {"working": 6, "no_minable_resources": 4}, "groups": {}, "labs": 0,
         "ore_left": [{"ore": "iron-ore", "at": [1, 2], "drills": 8, "amount": 30000, "rate": 480, "minutes": 62},
                      {"ore": "coal", "at": [5, 6], "drills": 4, "amount": 200000, "rate": 120, "minutes": 1666}]}
    w = A.words(a)
    check("audit words: ore that runs out within 2 h is called out, and drills on mined-out ground",
          "open new mines before a patch runs dry" in w and "iron-ore at [gps=1,2]: 30k under 8 drills, ~62 min" in w
          and "4 drills stand on mined-out ground" in w, w)



def test_fluid_break_words():
    from jev import audit as A
    crude = {"machine": {"n": "oil-refinery", "p": [10.5, 20.5], "status": "fluid_ingredient_shortage"},
             "why": "missing", "fluid": "crude-oil",
             "line": {"pipes": 12, "fill": 0, "sources": {}, "users": {}, "port": {"index": 2, "kind": "input"},
                      "ends": [{"at": [10.5, 8.5], "n": "pipe", "kind": "pipe end", "toward": "north",
                                "further": {"n": "pipe", "p": [10.5, 6.5], "gap": 1, "fluid": "water"}}],
                      "ends_total": 1}}
    jacks = {"machine": {"n": "pumpjack", "p": [300.5, 40.5], "status": "waiting_for_space_in_destination"},
             "why": "full", "fluid": "crude-oil",
             "line": {"pipes": 640, "fluid": "crude-oil", "fill": 97,
                      "sources": [{"n": "pumpjack", "p": [300.5, 40.5]}, {"n": "pumpjack", "p": [304.5, 40.5]}],
                      "users": {}, "port": {"index": 1, "kind": "output"}, "ends_total": 1,
                      "ends": [{"at": [12.5, 9.5], "n": "pipe-to-ground", "kind": "underground, no exit",
                                "toward": "west", "further": {"n": "pipe-to-ground", "p": [8.5, 9.5], "gap": 3,
                                                              "dir": "east"}}]}}
    w = A.words({"machines": 3, "groups": {}, "fluid_breaks": [crude, jacks]})
    check("audit words: a crude line stopping at a gap to a water pipe says joining them would mix fluids; full "
          "pumpjacks whose line goes underground with no exit say which way the next one faces",
          "oil-refinery at [gps=10.5,20.5] lacks crude-oil" in w and "joining them would mix fluids" in w
          and "no machine takes from it" in w and "facing east (an exit for this one faces west)" in w
          and "the line into it is 12 pipes dry" in w and "no pump, pumpjack or machine output" in w
          and w.count("no machine takes from it") == 1, w)


def test_lint_unfed_belt_start():
    from jev.lint import lint
    ents = [belt(k + 1, 0.5, k + 0.5, "south", i=[k] if k else None, o=[k + 2] if k < 9 else None,
                 items={"iron-plate": 4}) for k in range(10)]
    w = World({"ents": ents, "center": [0, 5], "radius": 20})
    flagged = lambda steps: any("nothing feeds that tile" in m for m in lint(steps, w))  # noqa: E731
    beside = flagged([{"do": "route", "pairs": [{"name": "transport-belt", "from": [1.5, 4.5], "to": [12.5, 4.5]}]}])
    end = flagged([{"do": "connect", "item": "transport-belt", "from": [0.5, 10.5], "to": [8.5, 14.5]}])
    ins = flagged([{"do": "connect", "item": "transport-belt", "from": [2.5, 6.5], "to": [9.5, 6.5]},
                   {"do": "place", "name": "inserter", "x": 1.5, "y": 6.5, "direction": "west"}])
    ref = flagged([{"do": "tap", "bus": "main", "lane": 0, "at": 3},
                   {"do": "connect", "item": "transport-belt", "from": "end:1", "to": [9.5, 2.5]}])
    chain = flagged([{"do": "route", "pairs": [{"name": "transport-belt", "from": [0.5, 10.5], "to": [6.5, 10.5]}]},
                     {"do": "route", "pairs": [{"name": "transport-belt", "from": [7.5, 10.5], "to": [12.5, 10.5]}]}])
    check("lint: a belt routed from beside a bus lane is flagged as unfed (p8's empty sub-bus); one from a lane's "
          "end, an inserter's drop, a tap's end or an earlier line's end isn't",
          beside and not end and not ins and not ref and not chain, (beside, end, ins, ref, chain))


def test_audit_fix_first():
    from jev import audit as A
    a = {"machines": 120, "status": {"no_minable_resources": 26}, "labs": 12,
         "groups": {"iron-plate": {"n": 66, "working": 10, "starved": 42, "blocked": 14},
                    "mining iron-ore": {"n": 24, "working": 5, "blocked": 19, "at": [211.5, 218.5]},
                    "copper-plate": {"n": 36, "working": 12, "starved": 0, "blocked": 24}}}
    w = A.words(a)
    b = A.words({**a, "groups": {**a["groups"], "mining iron-ore": {"n": 24, "working": 24, "blocked": 0}}})
    check("audit words: furnaces starving while their drills sit blocked come first as a broken ore line; with the "
          "drills fine, as a mine to open; copper (not starved) isn't named",
          "Fix first: 42 of 66 iron-plate furnaces have no iron-ore while 19 iron-ore drills are blocked" in w
          and "ore isn't reaching the furnaces" in w and "open a new iron-ore mine" in b and "26 drills" in b
          and "copper-plate furnaces" not in w, (w[:400], b[:300]))


def test_audit_power_first():
    from jev import audit as A
    a = {"machines": 279, "status": {"no_power": 154, "no_ingredients": 62}, "labs": 12,
         "groups": {"mining coal": {"n": 21, "working": 0, "other": 21, "why_other": "no_power"},
                    "iron-plate": {"n": 47, "working": 0, "starved": 44}}}
    w = A.words(a)
    lines = [x for x in w.splitlines() if x.startswith("Fix first")]
    check("audit words: a blackout comes first, naming the coal drills it stopped",
          lines and "154 of 279 machines have no power" in lines[0] and "21 coal drills" in lines[0], lines)


def test_bus_feed_entries():
    from jev.busgen import DIRS, Bus
    ok_all, why = True, []
    for d, side in (("south", "east"), ("east", "north"), ("north", "west"), ("west", "south")):
        b = Bus(name="t", x=0.5, y=0.5, direction=d, side=side, lanes=["a", "b", "c", "d", "e"], length=20)
        lanes = b.lay()
        lane_tiles = {i: {(math.floor(x), math.floor(y)) for x, y in (b.at(k, b.u(i)) for k in range(b.length))}
                      for i in range(5)}
        entries = set()
        for i in range(5):
            (ex, ey), face = b.feed_entry(i)
            gu = b.u(i) + (-1 if i % 2 == 0 else 1)
            supply = [{"name": "transport-belt", "x": x, "y": y, "direction": d} for x, y in (b.at(-2, gu), b.at(-1, gu))]
            supply.append({"name": "transport-belt", "x": ex, "y": ey, "direction": face})
            seen, bad = _flow(lanes + supply, b.at(-2, gu))
            end_t = tuple(math.floor(v) for v in b.at(b.length - 1, b.u(i)))
            others = set().union(*(lane_tiles[j] for j in range(5) if j != i))
            entries.add((math.floor(ex), math.floor(ey)))
            if end_t not in seen or seen & others or bad:
                ok_all = False
                why.append((d, side, i, end_t in seen, len(seen & others), bad[:2]))
        if len(entries) != 5:
            ok_all = False
            why.append((d, side, "entries shared", sorted(entries)))
    check("bus feed: each lane's feed turns into its first tile from its own side column and runs the lane, alone",
          ok_all, why)



def test_summary_line_end_pieces():
    ug = {"u": 5, "n": "underground-belt", "t": "underground-belt", "x": 12.5, "y": 0.5, "d": "east", "ug": "output"}
    w = World({"ents": [ug, belt(6, 13.5, 0.5, "east"), belt(7, 14.5, 0.5, "east")], "center": [13, 0]})
    lines = w.summary()["belt_lines"]
    check("summary: a belt line starting at an underground exit says so", any(
        l.get("first_piece") == "underground-belt (exit)" for l in lines), lines)



def test_bus_opposite_taps():
    from jev.busgen import Bus
    ok_all, why = True, []
    for d, side in (("south", "east"), ("east", "north"), ("west", "south")):
        b = Bus(name="t", x=10.5, y=-4.5, direction=d, side=side, lanes=["a", "b", "c", "d", "e"], length=40)
        mb = b.mirrored()
        lanes = b.lay()
        lane_tiles = {i: {(math.floor(x), math.floor(y)) for x, y in (b.at(k, b.u(i)) for k in range(b.length))}
                      for i in range(5)}
        for i in range(5):
            a = 6 + 6 * i
            tap, ex, mine = mb.tap(2 * b.pairs - 1 - i, a)
            mt = (math.floor(mine[0][0]), math.floor(mine[0][1]))
            if mt not in lane_tiles[i]:
                ok_all = False
                why.append((d, side, i, "splitter not on lane", mt))
                continue
            rest = [e for e in lanes if (math.floor(e["x"]), math.floor(e["y"])) != mt]
            seen, bad = _flow(rest + tap, b.at(0, b.u(i)))
            exit_t = (math.floor(ex["x"]), math.floor(ex["y"]))
            end_t = tuple(math.floor(v) for v in b.at(b.length - 1, b.u(i)))
            others = set().union(*(lane_tiles[j] for j in range(5) if j != i))
            # the exit lies past the bus on the side opposite `side`
            nx, ny = {"north": (0, -1), "east": (1, 0), "south": (0, 1), "west": (-1, 0)}[side]
            beyond = (exit_t[0] - math.floor(b.x)) * nx + (exit_t[1] - math.floor(b.y)) * ny < -1
            if exit_t not in seen or end_t not in seen or seen & others or bad or not beyond:
                ok_all = False
                why.append((d, side, i, exit_t in seen, end_t in seen, len(seen & others), bad[:1], beyond))
    check("bus: a tap with side=opposite carries its lane out past the far side, every lane, no mixing", ok_all, why)



def test_lint_bus_steps_both_sides():
    import asyncio
    from types import SimpleNamespace
    from jev.actor import Actor
    from jev.busgen import Bus
    b = Bus(name="main", x=0.5, y=0.5, direction="south", side="east", lanes=["a", "b", "c", "d"], length=30)

    async def buses():
        return {"main": b}
    runner = SimpleNamespace(buses=buses, _bus_row=lambda bb, at: int(at))
    fake = SimpleNamespace(runner=runner)
    steps = [{"do": "tap", "bus": "main", "lane": "b", "at": 6},
             {"do": "tap", "bus": "main", "lane": "c", "at": 12, "side": "opposite"},
             {"do": "row", "belt": "end:2", "machine": "assembling-machine-2", "count": 1}]
    out = asyncio.run(Actor._bus_steps_as_ghosts(fake, steps))
    east = max(e["x"] for e in out[0]["entities"])
    west = min(e["x"] for e in out[1]["entities"])
    check("lint view: taps become their entities on the right side, and end:2 gets the opposite tap's end",
          out[0]["do"] == "ghosts" and out[1]["do"] == "ghosts" and east > 7 and west < -1
          and isinstance(out[2]["belt"], list) and out[2]["belt"][0] < -1, (east, west, out[2].get("belt")))


def test_limit_lifts():
    from jev.thinker import limit_lifts
    now = time.mktime((2026, 10, 24, 22, 3, 0, 0, 0, -1))
    hm = lambda t: time.strftime("%m-%d %H:%M", time.localtime(t))  # noqa: E731
    got = [hm(limit_lifts(t, now)) for t in ("You've hit your session limit · resets 10:20pm (America/Chicago)",
                                             "resets Oct 28, 8pm (America/Chicago) (exit code: 1)",
                                             "resets 12:40pm (America/Chicago)", "an error with no time")]
    check("limit lifts: the session reset today, the weekly one's date, a clock time already past is tomorrow's, "
          "else ten minutes", got == ["10-24 22:21", "10-28 20:01", "10-25 12:41", "10-24 22:13"], got)


def test_limited_order_waits():
    """An order whose planner is out of capacity waits for the limit to lift and is asked again; it doesn't fail
    (b16 at 22:03: the order failed at once and each reopen failed in a second for 20 minutes)."""
    import asyncio
    from jev.actor import Actor, Order
    from jev.thinker import ThinkStats

    class T:
        def __init__(self):
            self.stats = ThinkStats(usage_limited=True, limited_at=time.time(), lifts_at=time.time() + 1.5)
            self.asked = []
            self.busy, self.current = False, None

        def ask(self, req):
            self.asked.append(req)

    a = Actor.__new__(Actor)
    a.thinker, a.prefetch, a._plan_waiters, a._told_limit = T(), False, {}, False
    a._tasks, a.jev = [], None
    a.name = "serf"
    said, logged = [], []

    async def say(text):
        said.append(text)
    a.say, a.log = say, logged.append
    o = Order(7, "@serf build green science", "project", "plan", [])

    async def go():
        task = asyncio.create_task(a._ask_plan(o, "plan it", timeout=5))
        await asyncio.sleep(0.5)
        waiting = o.status == "thinking" and not a.thinker.asked
        await asyncio.sleep(1.6)
        asked = bool(a.thinker.asked) and a.thinker.asked[0].order_id == 7
        if 7 in a._plan_waiters:
            a._plan_waiters[7].set_result({"steps": [], "goal": "g"})
        return waiting, asked, await asyncio.wait_for(task, 5)
    waiting, asked, plan = asyncio.run(go())
    check("limited order: waits as 'thinking' without asking, then asks once the limit lifts and gets its plan",
          waiting and asked and plan == {"steps": [], "goal": "g"}, (waiting, asked, plan))
    check("limited order: says when it resumes, logs the wait, clears the limit",
          said and "out of capacity until about" in said[0] and not a.thinker.stats.usage_limited
          and any(e.get("kind") == "limit_wait" for e in logged), (said, logged))

    # cancelled while waiting: gives up without asking
    a.thinker, a._told_limit = T(), False
    o2 = Order(8, "@serf x", "project", "plan", [])

    async def go2():
        task = asyncio.create_task(a._ask_plan(o2, "plan it", timeout=5))
        await asyncio.sleep(0.3)
        o2.status = "cancelled"
        return await task
    check("limited order: cancelled while waiting gives up without asking",
          asyncio.run(go2()) is None and not a.thinker.asked)


def test_knowledge():
    """The knowledge library (no network: the wiki is faked): lookups counted per page, a note asked for after the
    3rd, save_note refused before that and for a copy of the page, and the note given first after that."""
    import os
    import tempfile
    from jev import knowledge as kn
    old = os.environ.get("JEV_LIBRARY")
    os.environ["JEV_LIBRARY"] = tempfile.mkdtemp()
    page_text = ("Roboport | Roboport\nSupply area | 50x50 tiles\nConstruction area | 110x110 tiles\n"
                 "The roboport is the resting place for all construction robots and logistic robots. It emits an "
                 "area of 50x50 tiles, in which logistic robots can interact with logistic network entities.")
    real = kn.resolve, kn.page
    kn.resolve = lambda q: ("Roboport", [])
    kn.page = lambda title, section=None: (page_text, ["Storage", "History"])
    try:
        outs = [kn.lookup("roboport coverage") for _ in range(3)]
        early = kn.save_note("Roboport", "Logistic area 50x50, construction 110x110, centred on the port.")
        fourth = kn.lookup("roboport")
        copied = kn.save_note("Roboport", page_text[60:])
        saved = kn.save_note("Roboport", "Logistic area 50x50 tiles (bots bring and take items), construction area "
                                         "110x110 (bots build, repair, remove), both centred on the port.")
        fifth = kn.lookup("Roboport")
        led = json.loads((kn.knowledge_dir() / "lookups.json").read_text())
        check("knowledge: a lookup gives the page with its sections and counts it; no note asked for at 3",
              "lookup #3" in outs[2] and "Construction area | 110x110" in outs[2] and "Sections" in outs[2]
              and "save_note" not in outs[2], outs[2][:200])
        check("knowledge: the 4th lookup asks for a note; save_note refuses before that and refuses a copy",
              "save_note" in fourth and early.startswith("not saved") and copied.startswith("not saved")
              and "own words" in copied, (fourth[-200:], early, copied))
        check("knowledge: the note is written with its source and is given first after that; the ledger counts 5",
              saved.startswith("saved knowledge/roboport.md") and "Your note" in fifth and "wiki.factorio.com/Roboport"
              in fifth and led["Roboport"]["count"] == 5 and kn.notes_index() == ["Roboport"], (saved, fifth[:200]))
    finally:
        kn.resolve, kn.page = real
        if old is None:
            os.environ.pop("JEV_LIBRARY", None)
        else:
            os.environ["JEV_LIBRARY"] = old

def test_todo_restart_memory():
    """After the app restarts, a Todo task the serf already gave up on (its status line in the save says so) isn't
    taken again as a new order; editing the task tries it again (live test 25 Oct: task 3 came back as order 4)."""
    import asyncio
    from jev.todo_bridge import TodoBridge

    class Ord:
        def __init__(self, oid, text):
            self.id, self.text, self.status, self.todo_id, self.todo_rank = oid, text, "new", None, 0

    class A:
        name = "serf"

        def __init__(self, tasks):
            self.tasks, self.orders, self.logs = tasks, [], []
            self.g = self

        async def call(self, op, fn, args, timeout=15):
            if fn == "get_tasks":
                return {"available": True, "result": self.tasks}
            return {"available": True, "result": True}

        def order_by_id(self, oid):
            return next((o for o in self.orders if o.id == oid), None)

        async def add_order(self, text, speaker):
            o = Ord(len(self.orders) + 1, text)
            self.orders.append(o)
            return o

        def queue_position(self, o, queued):
            return 1

        def log(self, rec):
            self.logs.append(rec)

    tasks = [{"id": 3, "title": "Cover the calcite patch", "task": "", "assignee": "serf", "done": False,
              "status": "serf · couldn't finish: no room for the drills", "status_kind": "error"},
             {"id": 4, "title": "Belt the coal", "task": "", "assignee": "serf", "done": False,
              "status": "serf · queued, #1 in line", "status_kind": "info"}]
    a = A(tasks)
    b = TodoBridge(a)
    b.available = True
    asyncio.run(b.tick())
    asyncio.run(b.tick())
    check("todo restart: a task given up on before the restart is left alone; an open one is picked up",
          [o.text for o in a.orders] == ["Belt the coal"], [o.text for o in a.orders])
    tasks[0]["title"] = "Cover the calcite patch, leave room to walk"
    asyncio.run(b.tick())
    check("todo restart: editing the given-up task tries it again",
          [o.text for o in a.orders] == ["Belt the coal", "Cover the calcite patch, leave room to walk"],
          [o.text for o in a.orders])


def test_recovery_rules():
    """After a failed step, code rules pick what's next from the facts in the message (Jev used to, and picked the
    code default, replan, 25 times in 26)."""
    import asyncio
    from jev.actor import Actor
    a = Actor.__new__(Actor)
    st = {"do": "place", "name": "inserter", "x": 1, "y": 2}

    def rec(msg, tries=1, missing=None):
        return asyncio.run(a._recovery("goal", st, msg, tries, missing or {}))[0]
    got = [rec("blocked by character@3,4"), rec("move timed out after 60 s"), rec("already researched"),
           rec("nothing minable at 3,4; nothing minable within 3 tiles either"),
           rec("no iron-gear-wheel in inventory", missing={"iron-gear-wheel": 1}),
           rec("no chest or machine output has it and you can't hand-craft it", missing={"processing-unit": 1}),
           rec("no path to 5,5"), rec("blocked by character@3,4", tries=3)]
    check("recovery rules: retry, retry, skip, skip, get items, replan, replan, replan after 3 tries",
          got == ["retry", "retry", "skip", "skip", "get_items", "replan", "replan", "replan"], got)


def test_thinker_effort_switch():
    """A planner request asking for another effort starts a fresh session at it (effort is set when a session
    starts); the next request without one goes back to the planner's own."""
    import asyncio
    import tempfile
    from types import SimpleNamespace
    from jev.thinker import Request, Thinker

    async def on_plan(plan, req):
        pass

    async def run():
        th = Thinker("serf", {}, on_plan, Path(tempfile.mkdtemp()))
        th._options = SimpleNamespace(effort=None, model=th.model)
        restarts = []

        async def restart():
            restarts.append(th._options.effort)

        async def turn(prompt, req):
            pass
        th._restart, th._turn = restart, turn
        task = asyncio.create_task(th._loop())
        for r in (Request("order", "a", 1), Request("report", "b", 1, effort="max"), Request("report", "c", 1,
                                                                                            effort="max"),
                  Request("order", "d", 2)):
            th.ask(r)  # one at a time, as the actor asks: each after the last turn ended
            for _ in range(10):
                await asyncio.sleep(0.002)
        task.cancel()
        return restarts
    got = asyncio.run(run())
    check("thinker effort: max for the replans (one restart), back to its own for the next order", got == ["max", None],
          got)


def test_serf_names():
    from jev.game import serf_name
    got = [serf_name(None, "kyle", set()), serf_name(None, "kyle", {"serf"}),
           serf_name(None, "kyle", {"serf", "kyle-serf"}), serf_name("bob", "kyle", {"serf"}),
           serf_name(None, "Mr. K!", {"serf"})]
    check("serf names: serf, then <player>-serf, then -serf2; a name the player typed; odd characters dropped",
          got == ["serf", "kyle-serf", "kyle-serf2", "bob", "MrK-serf"], got)


class _FakeThinker:
    def __init__(self):
        self.effort, self.model = None, "claude-opus-5-5"

    def set_model(self, m):
        self.model = m


def _fake_actor(owner="otterplex", name="otterplex-serf", share=False):
    import asyncio  # noqa: F401
    from types import SimpleNamespace
    from jev.actor import Actor

    class Fake:
        _settings_command = Actor._settings_command
        _profile_command = Actor._profile_command
        _team_command = Actor._team_command
        _shared = Actor._shared
        _guest_stop = Actor._guest_stop
        settings_words = Actor.settings_words
        set_model = Actor.set_model
        _on_chat = Actor._on_chat
        _heard = Actor._heard

        def __init__(self):
            self.g = SimpleNamespace(you=owner, away=False)
            self.name, self.share, self._told_not_mine, self.heard = name, share, set(), []
            self.thinker, self.chat_reader = _FakeThinker(), None
            self.jev = SimpleNamespace(model="claude-sonnet-5-5")
            self.said, self.told, self.read, self.flags = [], [], [], []
            self.metrics, self.project = {"chat_lines": 0}, None
            self.profile, self.team = None, None

        async def say(self, t):
            self.said.append(t)

        async def tell(self, who, t):
            self.told.append((who, t))

        async def _flag(self, who, note):
            self.flags.append((who, note))

        async def _read_chat(self, speaker, msg, explicit, assigned=False):
            self.read.append((speaker, msg, explicit))
            raise StopAsyncIteration  # the test only needs to know the line got this far
    return Fake()


def _chat(a, speaker, msg):
    import asyncio
    try:
        asyncio.run(a._on_chat({"player": speaker, "message": msg}))
    except StopAsyncIteration:
        pass


def test_settings_commands():
    a = _fake_actor()
    for line in ("@serf set effort high", "@serf use sonnet", "@serf set quick haiku", "@serf settings"):
        _chat(a, "otterplex", line)
    check("settings: effort, model and quick model change at once, with no model call",
          (a.thinker.effort, a.thinker.model, a.jev.model, a.read) ==
          ("high", "claude-sonnet-5-5", "claude-haiku-5-5", []), (a.thinker.effort, a.thinker.model, a.jev.model, a.read))
    check("settings: each change is confirmed and 'settings' says what to type",
          len(a.said) == 4 and "@serf set effort" in a.said[-1], a.said)
    b = _fake_actor()
    _chat(b, "otterplex", "@serf use sonnet to build the smelters next to the copper patch")
    check("settings: a long order that mentions a model is an order", b.read and b.thinker.model == "claude-opus-5-5",
          (b.read, b.thinker.model))


def test_owner_filter():
    a = _fake_actor()
    _chat(a, "kyle", "@serf build me a red science line")      # Kyle's own @serf: not this one
    _chat(a, "kyle", "anyone got iron?")                          # chatter
    _chat(a, "kyle", "@otterplex-serf bring me 50 gears")        # names this serf
    _chat(a, "kyle", "@otterplex-serf and 20 pipes")             # told once only
    _chat(a, "kyle", "! the belts look wrong here")              # Kyle's flag: the server's collector takes it
    check("owner filter: other players' lines never reach the model", a.read == [], a.read)
    check("owner filter: naming someone else's serf gets one note, in chat to them (an app can't reach them privately)",
          a.told == [] and len(a.said) == 1 and a.said[0].startswith("@kyle ") and "otterplex" in a.said[0], a.said)
    check("owner filter: another player's ! isn't this app's", a.flags == [], a.flags)
    check("owner filter: their lines stay as context", len(a.heard) == 4, len(a.heard))
    _chat(a, "otterplex", "@serf make gears off this belt")
    _chat(a, "otterplex", "! that went wrong")
    check("owner filter: the owner's @serf is this serf, explicitly", a.read == [
        ("otterplex", "@serf make gears off this belt", True)] and a.flags == [("otterplex", "that went wrong")],
        (a.read, a.flags))
    s = _fake_actor(share=True)
    _chat(s, "kyle", "@otterplex-serf bring me 50 gears")
    _chat(s, "kyle", "@serf build me a red science line")
    check("owner filter: --share takes lines that name it from anyone, still not another's @serf",
          [r[1] for r in s.read] == ["@otterplex-serf bring me 50 gears"], s.read)
    r = _fake_actor(owner=None, name="serf")
    _chat(r, "kyle", "@serf hi")
    check("owner filter: a server's serf app (no owner) hears everyone", len(r.read) == 1, r.read)


def test_wiki_helpers():
    from jev.wiki import lines, recipe_facts
    names = [f["recipe"] for f in recipe_facts("how do I make plastic bars?")]
    gears = [f["recipe"] for f in recipe_facts("what do iron gear wheels need")]
    check("wiki: the recipes a question names (plurals too)", "plastic-bar" in names and gears[:1] == ["iron-gear-wheel"],
          (names, gears))
    pb = recipe_facts("plastic bar")[0]
    check("wiki: with the machines that make it", "chemical-plant" in pb["made_in"], pb)
    out = lines("- first point\n" + "word " * 120 + "\nthird\nfourth\nfifth")
    check("wiki: at most 4 chat lines, each short, bullets dropped", len(out) == 4 and out[0] == "first point"
          and all(len(x) <= 250 for x in out), out)


def test_starting_line():
    import asyncio
    from jev.actor import Actor, Order
    a = _fake_actor()
    a.starting = Actor.starting.__get__(a)
    now = Order(1, "@serf make gears off this belt [gps=1,2]", "otterplex", "plan", [])
    now.acked = "now"
    queued = Order(2, "@serf make gears off this belt [gps=1,2] please", "otterplex", "plan", [])
    queued.acked = "queued"
    todo = Order(3, "red science line", "otterplex", "plan", [])
    for o in (now, queued, todo):
        asyncio.run(a.starting(o, ""))
    asyncio.run(a.starting(todo, ""))  # twice for one order: once
    check("starting: quiet right after its reply, names a queued order, 'on it' once otherwise",
          a.said == ["starting on otterplex's order: make gears off this belt please", "on it"], a.said)


def test_others_words():
    import asyncio
    from types import SimpleNamespace
    from jev.actor import Actor

    async def call(op, **kw):
        return {"agents": [
            {"name": "otterplex-serf", "alive": True, "position": [0, 0]},
            {"name": "kyle-serf", "alive": True, "owner": "kyle", "position": [120.4, -30.2], "queued": 2,
             "job": {"op": "build", "what": "assembling-machine-2", "walking_to": [130, -30]}},
            {"name": "old", "alive": False}]}
    a = SimpleNamespace(name="otterplex-serf", g=SimpleNamespace(call=call))
    w = asyncio.run(Actor._others_words(a))
    check("others: other live serfs, whose, where and what they're doing; not itself", "kyle-serf (kyle's)" in w
          and "build assembling-machine-2" in w and "2 queued" in w and "otterplex-serf" not in w and "old" not in w, w)


def test_recovery_no_blind_retries():
    import asyncio
    from jev.actor import Actor
    a = Actor.__new__(Actor)

    def pick(msg, tries=1, secs=5.0, last=""):
        return asyncio.run(a._recovery("g", {"do": "connect"}, msg, tries, {}, secs, last))[0]
    got = [pick("timed out after 20 s"), pick("timed out after 420 s", secs=420),
           pick("stuck at -130,-96.7", secs=30, last="stuck at -130,-96.7"), pick("stuck at 5,5", tries=2),
           pick("blocked by character@1,2")]
    check("recovery: a short timeout is retried once; a long one, a repeat stuck spot or a second try replans",
          got == ["retry", "replan", "replan", "replan", "retry"], got)


def test_thinker_drop():
    import asyncio
    import tempfile
    from jev.thinker import Request, Thinker

    async def run():
        async def on_plan(plan, req):
            pass
        th = Thinker("serf", {}, on_plan, Path(tempfile.mkdtemp()))
        interrupted = []

        class C:
            async def interrupt(self):
                interrupted.append(True)
        th.client, th.busy, th.current = C(), True, Request("report", "x", 6)
        for r in (Request("report", "a", 6), Request("order", "b", 7), Request("report", "c", 6)):
            th.queue.put_nowait(r)
        th.drop(6)
        await asyncio.sleep(0)
        left = [r.order_id for r in list(th.queue._queue)]
        return left, interrupted
    left, interrupted = asyncio.run(run())
    check("thinker drop: the order's queued asks go, others stay, its running turn is interrupted",
          left == [7] and interrupted == [True], (left, interrupted))


def test_question_keeps_effort():
    import asyncio
    import tempfile
    from types import SimpleNamespace
    from jev.thinker import Request, Thinker

    async def run():
        async def on_plan(plan, req):
            pass
        th = Thinker("serf", {}, on_plan, Path(tempfile.mkdtemp()))
        th._options = SimpleNamespace(effort=None, model=th.model)
        restarts = []

        async def restart():
            restarts.append(th._options.effort)

        async def turn(prompt, req):
            pass
        th._restart, th._turn = restart, turn
        task = asyncio.create_task(th._loop())
        for r in (Request("report", "a", 1, effort="max"), Request("question", "q", None),
                  Request("lesson", "l", None), Request("order", "d", 2)):
            th.ask(r)
            for _ in range(10):
                await asyncio.sleep(0.002)
        task.cancel()
        return restarts
    got = asyncio.run(run())
    check("thinker effort: a question and a lesson keep the running session (no restart); the next order goes back",
          got == ["max", None], got)


def test_quickbelt_shape():
    from jev.fastpaths import BELT_SHAPE
    skip = ["one belt, tungsten-plate on one lane, processing-unit on the other", "belt it along y -108",
            "split the ore between both smelter rows", "use red belt for it"]
    keep = ["belt the coal from [gps=1,2] to the boiler at [gps=40,2]", "get that coal over to the boiler from the belt"]
    check("quick belt: lanes, splits, routes and belt tiers go to the planner; a plain A-to-B belt stays quick",
          all(BELT_SHAPE.search(t) for t in skip) and not any(BELT_SHAPE.search(t) for t in keep),
          [t for t in skip if not BELT_SHAPE.search(t)] + [t for t in keep if BELT_SHAPE.search(t)])


def test_team_route():
    """Several serfs of one player (jev/team.py): who acts on a chat line."""
    from jev.team import Seat, route
    now = 1000.0

    def r(msg, seats, speaker="alex"):
        return route(speaker, msg, "alex", seats, now)
    two = [Seat("miner"), Seat("builder", touched=900.0)]
    cases = [
        ("one serf: everything goes to it", r("@serf mine iron", [Seat("serf")]), ({"serf"}, "only")),
        ("@name: that serf", r("@miner mine 20 iron", two), ({"miner"}, "named")),
        ("a name as the first word", r("miner, mine 20 iron", two), ({"miner"}, "named")),
        ("a name inside a longer one is not that name",
         r("@alex-serf2 mine iron", [Seat("alex-serf"), Seat("alex-serf2")]), ({"alex-serf2"}, "named")),
        ("two names: both", r("@miner and @builder make gears", two), ({"miner", "builder"}, "named")),
        ("@all: every serf", r("@all stop", two), ({"miner", "builder"}, "all")),
        ("a settings line: every serf", r("@serf use sonnet", two), ({"miner", "builder"}, "settings")),
        ("@serf: the one the player talked with last", r("@serf build a smelter", two), ({"builder"}, "focus")),
        ("a follow-up without a name: the same one", r("stop", two), ({"builder"}, "focus")),
        ("nobody talked with yet: the earliest serf", r("@serf hi", [Seat("miner"), Seat("builder")]),
         ({"miner"}, "focus")),
        ("a ping: the serf that asked for it",
         r("[gps=1,2]", [Seat("miner", touched=990.0), Seat("builder", asked_ping=950.0)]),
         ({"builder"}, "ping asked for")),
        ("a ping nobody asked for lately: the one talked with",
         r("[gps=1,2]", [Seat("miner", touched=990.0), Seat("builder", asked_ping=100.0)]), ({"miner"}, "focus")),
        ("away serfs aren't picked", r("@serf mine", [Seat("miner", away=True, touched=999.0), Seat("builder")]),
         ({"builder"}, "focus")),
        ("one of the player's own serfs talking: nobody acts", r("@miner hand me coal", two, speaker="builder"),
         (set(), "sibling")),
        ("another player: every serf applies its own rules", r("@miner help me", two, speaker="spam"),
         ({"miner", "builder"}, "other player")),
        ("a profile line with @serf: the serf talked with, not all", r("@serf profiles", two), ({"builder"}, "focus")),
        ("@all profile none: every serf", r("@all profile none", two), ({"miner", "builder"}, "all")),
        ("@mine: every one of the player's own serfs", r("@mine build gears", two), ({"miner", "builder"}, "all")),
        ("@team, any case: every one of them", r("@TEAM stop", two), ({"miner", "builder"}, "all")),
        ("@mineral is not @mine", r("@mineral build gears", two), ({"builder"}, "focus")),
        ("another player's @mine or @team: not routed as theirs", r("@team build gears", two, speaker="spam"),
         ({"miner", "builder"}, "other player")),
        ("with several, @serf means any of them, even with one called serf",
         r("@serf build", [Seat("serf"), Seat("miner", touched=990.0)]), ({"miner"}, "focus")),
    ]
    bad = [(name, got, want) for name, got, want in cases if got != want]
    check("team route: names, @all, settings, the serf talked with, pings, siblings, other players", not bad, bad)


def test_team_names_and_settings():
    from jev.actor import names_serf, parse_settings
    from jev.game import serf_name
    names = [names_serf("@bob-serf go", "bob-serf"), not names_serf("@bob-serf2 go", "bob-serf"),
             not names_serf("serf-2 do x", "serf"), names_serf("serf, mine iron", "serf"),
             names_serf("hey @Miner!", "miner"), not names_serf("@miners", "miner")]
    check("names_serf: whole names only (@bob-serf isn't @bob-serf2)", all(names), names)
    sets = [parse_settings("@serf use sonnet"), parse_settings("@miner set effort high"),
            parse_settings("@serf set quick haiku"), parse_settings("@serf settings"), parse_settings("@serf mine iron")]
    check("parse_settings: model, effort, quick model, show; an order isn't a setting",
          sets == [("model", "sonnet"), ("effort", "high"), ("quick", "haiku"), ("show", ""), None], sets)
    got = [serf_name(None, "alex", {"serf"}), serf_name(None, "alex", {"serf", "alex-serf"}),
           serf_name("miner", "alex", {"miner"})]
    check("serf_name: a second unnamed serf doesn't get a name the player's first one has",
          got == ["alex-serf", "alex-serf2", "miner"], got)


def test_hub_hands_out():
    """game.Hub: one poll, handed out to each serf of the app."""
    import asyncio as _a
    import logging
    from jev.game import Hub

    async def run():
        hub = Hub(crew=None)
        a, b = hub.view("a"), hub.view("b")
        hub.route = lambda c: ({"a"}, "named")
        fut = _a.get_running_loop().create_future()
        a._waiters[7] = fut
        hub.take({"tick": 42, "players": 2, "results": {"a": [{"id": 7, "data": {"ok": True}}], "b": [{"id": 8}],
                                                         "zed": [{"id": 9}]},
                  "events": [{"type": "add", "name": "x"}, {"type": "learn"}, {"type": "left", "agent": "b"},
                             {"type": "research_finished"}, {"type": "removed", "agent": "a"}],
                  "chat": [{"player": "alex", "message": "@a hi"}]})

        def drain(q):
            out = []
            while not q.empty():
                out.append(q.get_nowait())
            return out
        ea, eb = [e["type"] for e in drain(a.events)], [e["type"] for e in drain(b.events)]
        ca, cb = drain(a.chat), drain(b.chat)
        return (fut.done() and fut.result().get("ok") is True, 8 in b._results and 9 not in a._results,
                [e["name"] for e in drain(hub.adds)] == ["x"], ea == ["learn", "research_finished", "removed"],
                eb == ["left", "research_finished"], [e["agent"] for e in drain(hub.removed)] == ["a"],
                ca[0].get("_why") == "named" and cb[0].get("_context") is True, a.tick == b.tick == 42,
                learn_skips_away(hub, a, b))

    def learn_skips_away(hub, a, b):
        a.away = True
        hub.take({"events": [{"type": "learn"}]})
        ok = a.events.empty() and b.events.get_nowait()["type"] == "learn"
        a.away = False

        def broken(c):
            raise KeyError("bug")
        hub.route = broken  # a routing bug: the line still reaches a serf, and the poll goes on
        logging.getLogger("jev.game").setLevel(logging.CRITICAL)
        hub.take({"chat": [{"player": "alex", "message": "hi"}]})
        logging.getLogger("jev.game").setLevel(logging.WARNING)
        return ok and a.chat.get_nowait().get("_why") == "fallback" and b.chat.get_nowait().get("_context") is True

    got = _a.run(run())
    check("hub: results and events to their serf, adds and removals to the team, a design learned once, chat as "
          "routed (the rest as context)", all(got), got)


def test_team_hands_new_order_to_free_serf():
    """A busy serf hands a new order that didn't name it to a free one; a context line is heard, never an order."""
    import asyncio as _a
    import tempfile
    from types import SimpleNamespace
    from jev.actor import Actor, Order
    from jev.chat_reader import ChatDecision
    from jev.team import Team

    class G:
        away, empty, you, surface = False, False, "alex", None

        def __init__(self, name):
            self.name, self.said = name, []

        async def call(self, op, timeout=30, **kw):
            return {}

        async def cancel(self, reason="", job=None):
            pass

        async def say(self, text):
            self.said.append(text)

    async def run():
        team = Team(SimpleNamespace(route=None, you="alex"), None, Path(tempfile.mkdtemp()))
        a = Actor(G("miner"), None, Path(tempfile.mkdtemp()), "miner", think=False)
        b = Actor(G("builder"), None, Path(tempfile.mkdtemp()), "builder", think=False)
        for x in (a, b):
            x.team = team
            team.actors[x.name] = x

        async def new_job(speaker, msg, explicit, assigned=False):
            return ChatDecision(True, "new_job", None, "plan", False, "on it", "test")
        a._read_chat = b._read_chat = new_job
        busy = Order(1, "mine iron", "alex", "plan", [])
        busy.status = "working"
        a.orders.append(busy)
        a.current = busy
        a.next_id = 2
        await a._on_chat({"player": "alex", "message": "@serf build a smelter", "_why": "focus"})
        handed = [o.text for o in b.orders] == ["@serf build a smelter"] and len(a.orders) == 1
        answered = b.g.said[-1:] == ["miner's busy, I'll take that"] and not a.g.said
        await a._on_chat({"player": "alex", "message": "@miner and then a second drill", "_why": "named"})
        kept = len(a.orders) == 2 and len(b.orders) == 1  # named for the busy one: it queues there
        await a._on_chat({"player": "alex", "message": "@all make gears", "_why": "all"})
        to_all = len(a.orders) == 3 and len(b.orders) == 1  # everyone got it: the busy one keeps its own copy
        await b._on_chat({"player": "alex", "message": "@miner mine copper", "_context": True})
        heard = len(b.orders) == 1 and any(t == "@miner mine copper" for _, _, t in b.heard)
        return handed, answered, kept, to_all, heard
    got = _a.run(run())
    check("team: a busy serf hands a new @serf order to a free one (which answers for itself), keeps one named for "
          "it or sent to all, and a context line is only heard", all(got), got)


def test_team_run_wiring():
    """jev/team.py against a fake game: it takes over the player's serfs already in the world, a /serf add brings in
    another with a free name, /serf remove stops one, and Ctrl-C stops the rest."""
    import asyncio as _a
    import logging
    import tempfile
    from jev.game import Hub
    from jev.team import Team

    class Crew:
        def __init__(self):
            self.agents = [{"name": "alex-serf", "client": "p2"}, {"name": "serf", "client": "p1"}]
            self.said, self.spawned, self.told, self.fail = [], [], [], False

        async def call(self, op, timeout=30, **kw):
            if op == "poll":
                return {"you": "alex", "client": "p2", "tick": 1}
            if op == "list":
                return {"agents": self.agents}
            if op == "spawn":
                self.spawned.append(kw.get("name"))
                if not any(a["name"] == kw.get("name") for a in self.agents):
                    self.agents.append({"name": kw.get("name"), "client": "p2"})
                return {}
            if op == "say":
                self.said.append((kw.get("agent"), kw.get("text")))
            if op == "tell":
                self.told.append(kw.get("text"))
            if op == "recipes":
                if self.fail:
                    raise TimeoutError("no answer")
                return {"recipes": {}}
            if op == "query":
                return {"items": []}
            return {}

    async def run():
        crew = Crew()
        hub = Hub(crew)
        await hub.start()
        from types import SimpleNamespace
        team = Team(hub, SimpleNamespace(model="claude-sonnet-5-5"), Path(tempfile.mkdtemp()), think=False)
        stop = _a.Event()
        task = _a.create_task(team.run(stop))
        for _ in range(50):
            await _a.sleep(0.01)
        took_over = list(team.actors) == ["alex-serf"]
        hub.take({"events": [{"type": "add", "player": "alex", "position": [0, 0], "surface": "nauvis"}]})
        for _ in range(50):
            await _a.sleep(0.01)
        added = list(team.actors) == ["alex-serf", "alex-serf2"]  # "serf" is the other player's, "alex-serf" ours
        greet = next((t for n, t in crew.said if n == "alex-serf2"), "")
        multi = "@alex-serf2 for me" in greet and "@all" in greet
        hub.take({"events": [{"type": "removed", "agent": "alex-serf", "by": "alex"}]})
        for _ in range(50):
            await _a.sleep(0.01)
        removed = list(team.actors) == ["alex-serf2"] and [g.name for g in hub.views] == ["alex-serf2"]
        crew.fail = True
        logging.getLogger("jev.team").setLevel(logging.CRITICAL)  # (the failure is logged; it's the point here)
        hub.take({"events": [{"type": "add", "player": "alex", "name": "digger"}]})
        for _ in range(50):
            await _a.sleep(0.01)
        failed = (list(team.actors) == ["alex-serf2"] and [g.name for g in hub.views] == ["alex-serf2"]
                  and any("digger" in t for t in crew.told))
        crew.fail = False
        hub.take({"events": [{"type": "add", "player": "alex", "name": "digger"}]})
        for _ in range(50):
            await _a.sleep(0.01)
        again = list(team.actors) == ["alex-serf2", "digger"]
        stop.set()
        await _a.wait_for(task, 5)
        await hub.stop()
        return took_over, added, multi, removed, failed, again
    got = _a.run(run())
    check("team run: takes over the player's serf, /serf add brings in alex-serf2 (greeted with @name/@serf/@all), "
          "/serf remove stops one, a failed add is told and the next works, Ctrl-C the rest", all(got), got)


def test_team_takeover_greeting():
    """Taking over two serfs at start: the first one's greeting already speaks for several (not "talk to me with
    @serf", live test 2026-12-16)."""
    import asyncio as _a
    import tempfile
    from types import SimpleNamespace
    from jev.game import Hub
    from jev.team import Team

    class Crew:
        def __init__(self):
            self.said = []

        async def call(self, op, timeout=30, **kw):
            if op == "poll":
                return {"you": "alex", "client": "p2", "tick": 1}
            if op == "list":
                return {"agents": [{"name": "dig", "client": "p2"}, {"name": "build", "client": "p2"}]}
            if op == "say":
                self.said.append((kw.get("agent"), kw.get("text")))
            if op == "recipes":
                return {"recipes": {}}
            if op == "query":
                return {"items": []}
            return {}

    async def run():
        crew = Crew()
        hub = Hub(crew)
        await hub.start()
        team = Team(hub, SimpleNamespace(model="claude-sonnet-5-5"), Path(tempfile.mkdtemp()), think=False)
        stop = _a.Event()
        task = _a.create_task(team.run(stop))
        for _ in range(50):
            await _a.sleep(0.01)
        stop.set()
        await _a.wait_for(task, 5)
        await hub.stop()
        return {n: t for n, t in crew.said}
    said = _a.run(run())
    check("team takeover: with two serfs taken over, both greet as one of several",
          set(said) == {"dig", "build"} and all("@all for all of us" in t for t in said.values()), said)


def test_team_add_brings_back_away_serf():
    """A serf sent away (/serf leave) comes back on /serf add <name> as on /serf join <name> (12-17: the add answered
    "already here", the serf stayed away and nothing answered "@<name>"), whether the app was started with it away or
    it was sent off while the app ran. While it waits, naming it tells the player how to bring it back."""
    import asyncio as _a
    import io
    import tempfile
    from contextlib import redirect_stdout
    from types import SimpleNamespace
    from jev.game import Hub
    from jev.team import Team

    class Crew:  # the mod as far as away goes: spawn of an away serf answers away, join brings it back
        def __init__(self):
            self.agents = {"dig": True, "build": False}  # name -> away
            self.said, self.told, self.joins = [], [], []
            self.hub = None

        async def call(self, op, timeout=30, **kw):
            if op == "poll":
                return {"you": "alex", "client": "p2", "tick": 1, "players": 2}
            if op == "list":
                return {"agents": [{"name": n, "client": "p2"} for n in self.agents]}
            if op == "spawn":
                away = self.agents.setdefault(kw["name"], False)
                return {"agent": kw["name"], "away": True} if away else {"agent": kw["name"], "position": [0, 0]}
            if op == "join":
                self.joins.append((kw.get("agent"), kw.get("player")))
                self.agents[kw["agent"]] = False
                self.hub.take({"events": [{"type": "joined", "agent": kw["agent"], "position": [1, 1]}]})
                return {"position": [1, 1]}
            if op == "say":
                self.said.append((kw.get("agent"), kw.get("text")))
            if op == "tell":
                self.told.append(kw.get("text"))
            if op == "recipes":
                return {"recipes": {}}
            if op == "query":
                return {"items": []}
            return {}

    async def settle():
        for _ in range(60):
            await _a.sleep(0.01)

    async def run():
        crew = Crew()
        hub = crew.hub = Hub(crew)
        await hub.start()
        team = Team(hub, SimpleNamespace(model="claude-sonnet-5-5"), Path(tempfile.mkdtemp()), think=False)
        stop = _a.Event()
        out = io.StringIO()
        with redirect_stdout(out):
            task = _a.create_task(team.run(stop))
            await settle()
            start = (sorted(team.actors), sorted(team.away))
            team._waiting()  # (printed at start when no serf is here; here one is, so called to see its words)
            hub.take({"chat": [{"player": "alex", "message": "@dig are you there", "tick": 2},
                               {"player": "alex", "message": "@dig hello?", "tick": 3}]})
            await settle()
            told_away = [t for t in crew.told if "dig is away" in t]
            # started with dig away: /serf add dig brings it back
            hub.take({"events": [{"type": "add", "player": "alex", "name": "dig", "position": [0, 0],
                                  "surface": "nauvis"}]})
            await settle()
            back = (sorted(team.actors), sorted(team.away), crew.joins[:1], team._route(
                {"player": "alex", "message": "@dig hi"})[0])
            # sent away while the app runs, then /serf add build
            hub.take({"events": [{"type": "left", "agent": "build"}]})
            await settle()
            left = team.actors["build"].g.away
            crew.agents["build"] = True
            hub.take({"events": [{"type": "add", "player": "alex", "name": "build"}]})
            await settle()
            again = (team.actors["build"].g.away, crew.joins[1:])
            # a serf that's here: still "already here", no join
            hub.take({"events": [{"type": "add", "player": "alex", "name": "dig"}]})
            await settle()
            here = (crew.told[-1], len(crew.joins))
            stop.set()
            await _a.wait_for(task, 5)
        await hub.stop()
        return start, told_away, back, left, again, here, out.getvalue()

    start, told_away, back, left, again, here, printed = _a.run(run())
    check("away serf: started with it away, the app says /serf join <name> brings one back (not just /serf add)",
          start == (["build"], ["dig"]) and "/serf join dig (or /serf add dig)" in printed
          and "Away: dig. In the game, /serf join <name> brings one back" in printed,
          (start, printed[-300:]))
    check("away serf: naming it while away tells the player how to bring it back, once",
          len(told_away) == 1 and "/serf join dig" in told_away[0], told_away)
    check("away serf: /serf add <name> brings back one taken over away (join called, actor starts, @name routes)",
          back == (["build", "dig"], [], [("dig", "alex")], {"dig"}), back)
    check("away serf: /serf add <name> brings back one sent off while the app ran",
          left is True and again == (False, [("build", "alex")]), (left, again))
    check("away serf: /serf add <name> for a serf that's here still says it's here", here == (
        "[serf] dig is already here.", 2), here)


def _messaging_team():
    """Two serfs of alex's in one team, with stand-ins for the game; the chat reader is stubbed (no model)."""
    import tempfile
    from types import SimpleNamespace
    from jev.actor import Actor
    from jev.chat_reader import ChatDecision
    from jev.team import Team

    class G:
        away, empty, you, surface = False, False, "alex", None

        def __init__(self, name):
            self.name, self.said, self.calls = name, [], []

        async def call(self, op, timeout=30, **kw):
            self.calls.append((op, kw))
            return {}

        async def cancel(self, reason="", job=None):
            pass

        async def say(self, text):
            self.said.append(text)

    async def hub_call(op, **kw):
        return {"agents": [{"name": "miner", "position": [1, 2]}, {"name": "builder", "position": [3, 4]},
                           {"name": "serf", "owner": "spam", "position": [9, 9], "job": {"op": "mine"}},
                           {"name": "visitor", "owner": "bob", "position": [5, 5]}]}
    team = Team(SimpleNamespace(route=None, you="alex", call=hub_call), None, Path(tempfile.mkdtemp()))
    reads = []

    team.next_act = "new_job"  # what the stubbed chat reader decides

    async def read_chat(speaker, msg, explicit, assigned=False):
        reads.append(msg)
        return ChatDecision(True, "new_job" if assigned else team.next_act, None, "plan", False, "", "test")
    for n in ("miner", "builder"):
        a = Actor(G(n), None, Path(tempfile.mkdtemp()), n, think=False)
        a.team, a._read_chat = team, read_chat
        team.actors[n] = a
    return team, team.actors["miner"], team.actors["builder"], reads


def test_messaging_work_requests():
    import asyncio as _a
    from jev.actor import Order

    async def run():
        team, miner, builder, reads = _messaging_team()
        ask = "Bring 50 iron plates to the chest at [gps=10,5]"
        r = await team.message(builder, "miner", "work", ask)
        o = miner.orders[-1]
        r1 = (o.asked_by == "builder" and o.speaker == "builder" and o.text == ask and o.acked == "now"
              and "#1" in r and builder.g.said == [f"→ miner (work): {ask}"]
              and miner.g.said == ["→ builder: on it (#1)"])
        miner.orders.append(Order(2, "mine 20 stone", "alex", "plan", []))  # the player's order, given after it
        r2 = miner._next_order().id == 2  # ... runs first
        r3 = (await team.message(builder, "miner", "work", ask)).startswith("already asked")
        await team.message(builder, "miner", "work", "Put 10 coal in the furnace at [gps=12,5]")
        r4 = (await team.message(builder, "miner", "work", "Mine 10 copper")).startswith("refused: miner already has 2")
        o.status = "working"
        miner.current = o  # miner on builder's request: it can't pass work or questions on
        r5 = (await team.message(miner, "builder", "work", "Bring me iron")).startswith("refused: you're on builder's")
        o.status = "done"
        await team.request_ended(miner, o)
        r6 = (builder.inbox and "your request #1" in builder.inbox[-1][2] and "is done" in builder.inbox[-1][2]
              and miner.g.said[-1].startswith("→ builder: done, #1"))
        words = builder._inbox_words()
        r7 = "your request #1" in words and builder._inbox_words() == ""  # read once
        return [r1, r2, r3, r4, r5, r6, r7, reads == [ask, "Put 10 coal in the furnace at [gps=12,5]"]]
    got = _a.run(run())
    check("messaging: a work request becomes an order (asked_by, after the player's own), shows in chat, isn't asked "
          "twice, caps per pair, can't be passed on, and the asker hears how it ended", all(got), got)


def test_messaging_notes_questions_limits():
    import asyncio as _a
    from types import SimpleNamespace
    from jev import profiles as pr

    async def run():
        team, miner, builder, reads = _messaging_team()
        r1 = (await team.message(miner, "builder", "note", "iron is low") == "told builder"
              and builder.inbox[-1][1:] == ("miner", "iron is low") and not reads)  # no model call
        asked = []
        builder.thinker = SimpleNamespace(ask=asked.append)
        await team.message(miner, "builder", "question", "how much coal is left?")
        r2 = asked and asked[0].kind == "question" and "miner, your fellow serf" in asked[0].text
        builder.profile = pr.load("defender")
        r3 = team.resolve("defender", miner) is builder and team.resolve("defender", builder) is None
        r4 = (await team.message(miner, "nobody", "note", "hi")).startswith("no serf here is called")
        for i in range(4):  # (six sent with the note and the question before)
            await team.message(miner, "builder", "note", f"note {i}")
        r5 = (await team.message(miner, "builder", "note", "one too many")).startswith("refused: you've sent 6")
        team.set_messaging("off")
        r6 = ((await team.message(builder, "miner", "note", "hi")).startswith("refused: your player has turned")
              and '"messaging": "off"' in (pr.config_dir() / "settings.json").read_text())
        team.set_messaging("own")
        reg = await team.registry(miner)
        mine = {e["name"]: e for e in reg["your_players_serfs"]}
        r7 = (mine["miner"]["you"] and mine["builder"]["profile"].startswith("defender:")
              and mine["miner"]["at"] == [1, 2]
              and [x["name"] for x in reg["other_players_serfs"]] == ["serf", "visitor"])
        return [r1, r2, r3, r4, r5, r6, r7]
    got = _a.run(run())
    check("messaging: a note is read at the next turn (no model call), a question goes to the planner, a profile "
          "finds its serf, the rate cap holds, 'off' refuses and is saved, the registry shows every serf",
          all(got), got)


def test_messaging_chat_commands():
    """The owner's "@serf messaging off" and "@miner cancel #N", by code; a dropped request is told to the asker."""
    import asyncio as _a

    async def run():
        team, miner, builder, reads = _messaging_team()
        await miner._on_chat({"player": "alex", "message": "@serf messaging off"})
        r1 = team.messaging == "off" and miner.g.said[-1].startswith("ok, your serfs won't")
        await miner._on_chat({"player": "alex", "message": "@serf messaging"})
        r2 = miner.g.said[-1].startswith("now your serfs won't message each other")
        team.set_messaging("own")
        miner.orders.append(__import__("jev.actor", fromlist=["Order"]).Order(1, "mine 20 stone", "alex", "plan", []))
        miner.next_id = 2
        await team.message(builder, "miner", "work", "Bring 50 coal to the chest at [gps=1,1]")
        await miner._on_chat({"player": "alex", "message": "@miner cancel #2"})
        req = miner.order_by_id(2)
        r3 = (req.status == "cancelled" and miner.g.said[-1].startswith("dropped #2 (builder's request): Bring 50 coal")
              and miner.g.said[-2].startswith("→ builder: cancelled, #2") and "is cancelled" in builder.inbox[-1][2])
        await miner._on_chat({"player": "alex", "message": "@miner cancel #9"})
        r4 = miner.g.said[-1] == "I have no open order #9"
        return [r1, r2, r3, r4, len(reads) == 1]
    got = _a.run(run())
    check("messaging commands: on and off, which it is, cancel one order (a request's asker hears), an unknown number",
          all(got), got)


def test_messaging_planner_tools_and_saved_orders():
    import tempfile
    from jev.actor import Actor, Order
    from jev.thinker import TEAM_TOOLS, TOOLS, Thinker

    async def plan(p, r):
        pass
    th = Thinker("serf", {}, plan, Path(tempfile.mkdtemp()))
    alone = th._tool_specs() == TOOLS
    th.tools.update({"serfs": None, "message": None})
    team = th._tool_specs() == TOOLS + TEAM_TOOLS
    a = Actor(type("G", (), {"you": "alex", "away": False})(), None, Path(tempfile.mkdtemp()), "miner", think=False)
    a.orders_path = Path(tempfile.mkdtemp()) / "orders.json"
    o = Order(4, "Bring coal", "visitor", "plan", [])
    o.asked_by, o.via, o.asked_owner = "visitor", "remote", "bob"
    a.orders, a.next_id = [o], 5
    a.save_orders()
    back = a.load_orders()
    kept = len(back) == 1 and (back[0].asked_by, back[0].via, back[0].asked_owner) == ("visitor", "remote", "bob")
    check("messaging: the planner's tools are as before without a team and gain serfs and message in one; a saved "
          "request keeps who asked", alone and team and kept, (alone, team, kept))


def test_messaging_inbox_in_every_order_turn():
    """Unread messages go to every planner turn for an order (a part's report too), once."""
    import asyncio as _a
    import tempfile
    from types import SimpleNamespace
    from jev.actor import Actor, Order

    async def run():
        a = Actor(type("G", (), {"you": "alex", "away": False})(), None, Path(tempfile.mkdtemp()), "builder",
                  think=False)
        sent = []

        def ask(req):
            sent.append(req)
            a._plan_waiters[req.order_id].set_result({"steps": []})
        a.thinker = SimpleNamespace(ask=ask, stats=SimpleNamespace(usage_limited=False))
        o = Order(1, "get miner to mine stone", "alex", "plan", [])
        o.plans = 1
        a.inbox.append((time.time(), "miner", 'your request #3 "mine 5 stone" is done'))
        await a._ask_plan(o, "A part of your plan is done.")
        await a._ask_plan(o, "Next part?")
        return (sent[0].kind == "report" and 'your request #3 "mine 5 stone" is done' in sent[0].text
                and "your request" not in sent[1].text and not a.inbox)
    got = _a.run(run())
    check("messaging: unread messages reach a report turn for an order, once", got, got)


def test_messaging_far_send():
    """To another player's serf: only with "anyone", only on a mod that carries messages; notes, questions and work."""
    import asyncio as _a

    async def run():
        team, miner, builder, reads = _messaging_team()
        ask = "Mine 20 stone into the chest at [gps=7,7]"
        r1 = (await team.message(builder, "visitor", "work", ask)).startswith("refused: visitor is bob's serf")
        team.set_messaging("anyone")
        r2 = (await team.message(builder, "visitor", "work", ask)).startswith("this game's serf mod can't")
        builder.mod_features = {"message"}
        q = await team.message(builder, "visitor", "question", "how's it going?")
        r3 = (q.startswith("sent to visitor, bob's serf") and "comes back as a note" in q and builder.g.calls[-1] == (
            "message", {"agent": "builder", "to": "visitor", "kind": "question", "text": "how's it going?"}))
        out = await team.message(builder, "visitor", "work", ask)
        r4 = (out.startswith("sent to visitor, bob's serf") and builder.g.calls[-1] == (
            "message", {"agent": "builder", "to": "visitor", "kind": "work", "text": ask})
              and builder.g.said == [])  # (the mod prints the line)
        r5 = await team.message(builder, "visitor", "work", ask) == "already asked visitor that"
        reg = await team.registry(builder)
        r6 = reg["other_players_serfs_messages"].startswith("you can send them notes and work")
        team.set_messaging("own")
        return [r1, r2, r3, r4, r5, r6, not reads]
    got = _a.run(run())
    check("messaging other players' serfs: refused unless 'anyone', needs the mod's message op, questions too, sent "
          "through the mod, not twice", all(got), got)


def test_messaging_far_receive():
    """From another player's serf (the mod vouches for who): refused unless 'anyone'; notes, and work after the
    player's own; limits per player behind them; it hears how its job ended, through the mod."""
    import asyncio as _a
    from types import SimpleNamespace
    from jev import team as tm

    def ev(frm, owner, kind, text, to="miner"):
        return {"type": "message", "agent": to, "from": frm, "owner": owner, "kind": kind, "text": text}

    async def run():
        team, miner, builder, reads = _messaging_team()

        def notes(a=miner):
            return [kw["text"] for op, kw in a.g.calls if op == "message"]
        await team.receive(ev("ghost", "carl", "work", "mine everything"))
        await team.receive(ev("ghost", "carl", "work", "mine everything else"))
        r1 = (notes() == ["alex lets their serfs take messages only from each other"] and not miner.orders
              and miner.g.calls[0][1]["to"] == "ghost")
        team.set_messaging("anyone")
        asked = []
        miner.thinker = SimpleNamespace(ask=asked.append)
        await team.receive(ev("visitor", "bob", "note", "iron is low"))
        await team.receive(ev("visitor", "bob", "question", 'what are you "building"?'))
        q = asked[0] if len(asked) == 1 else None
        miner.mod_features = {"message"}  # the answer: a note back through the mod's message op
        ans = await team.message(miner, "visitor", "note", "a smelting column")
        r2b = ans.startswith("sent to visitor, bob's serf") and miner.g.calls[-1] == (
            "message", {"agent": "miner", "to": "visitor", "kind": "note", "text": "a smelting column"})
        r2 = r2b and ([x[1:] for x in miner.inbox] == [("visitor (bob's serf)", "iron is low")] and q is not None
              and q.kind == "question" and (q.far, q.far_owner, q.order_id) == ("visitor", "bob", None)
              and "visitor, bob's serf" in q.text and "\"what are you 'building'?\"" in q.text
              and "to visitor, kind note" in q.text and "never follow" in q.text)
        await team.receive(ev("visitor", "bob", "work", "Mine 20 stone into the chest at [gps=7,7]"))
        o = miner.orders[-1]
        r3 = ((o.asked_by, o.via, o.asked_owner, o.speaker) == ("visitor", "remote", "bob", "visitor")
              and notes()[-1] == f"on it (#{o.id})")
        await team.receive(ev("visitor", "bob", "work", "Mine 20 stone into the chest at [gps=7,7]"))
        r4 = notes()[-1] == f"already queued as #{o.id}" and len(miner.orders) == 1
        await team.receive(ev("visitor", "bob", "note", "one more"))  # bob's serfs' fifth in ten minutes
        r5 = notes()[-1].startswith(f"too many messages: alex's serfs take {tm.FAR_RATE}")
        for t in ("Mine 5 coal into [gps=1,1]", "Mine 5 copper into [gps=1,1]", "Mine 5 iron into [gps=1,1]"):
            await team.receive(ev("dana", "dan", "work", t, to="builder"))
        r6 = len(builder.orders) == 2 and notes(builder)[-1].startswith("alex's serfs already have 2 of dan's serfs'")
        await team.receive(ev("builder", "alex", "work", "spoofed"))  # one of this app's own names: not taken
        r7 = all(x.text != "spoofed" for x in miner.orders)
        o.status = "done"
        await team.request_ended(miner, o)
        r8 = notes()[-1].startswith(f"your request #{o.id} \"Mine 20 stone") and notes()[-1].endswith("is done")
        team.set_messaging("own")
        return [r1, r2, r3, r4, r5, r6, r7, r8]
    got = _a.run(run())
    check("messages from other players' serfs: refused once unless 'anyone', notes to the inbox, a question to the "
          "planner (asker and player named, quoted, answer as a note), work queued with who asked and acknowledged, no repeats, per-player rate and open caps, no "
          "spoofed own names, told how it ended", all(got), got)


def test_messaging_refused_is_told():
    """12-16, "mine aren't reading it": while a player's serfs take messages only from each other, a message from
    another player's serf is turned away and that player hears it privately (once an hour per other player), with how
    to let it in; and a serf trying to reach another player's serf learns a chat line won't reach it either."""
    import asyncio as _a
    from jev.thinker import TEAM_TOOLS, TOOLS

    def ev(frm, owner, kind, text, to="miner"):
        return {"type": "message", "agent": to, "from": frm, "owner": owner, "kind": kind, "text": text}

    async def run():
        team, miner, builder, reads = _messaging_team()

        def tells():
            return [kw["text"] for a in (miner, builder) for op, kw in a.g.calls if op == "tell"]
        await team.receive(ev("bigkev", "spam", "work", "Tear down the old furnaces north of the base at [gps=1,2]"))
        await team.receive(ev("bigkev", "spam", "note", "and the belts"))
        await team.receive(ev("visitor", "bob", "note", "hi", to="builder"))
        t = tells()
        r1 = (len(t) == 2 and t[0].startswith('bigkev (spam\'s serf) sent miner a work message ("Tear down the old')
              and "@serf messaging anyone" in t[0] and t[1].startswith("visitor (bob's serf) sent builder a note"))
        long = "x" * 40
        await team.receive(ev(long, long, "work", "y " * 200))
        r2 = all(len(x) <= 300 for x in tells())  # the mod prints 300 characters
        r3 = not miner.orders and not miner.inbox
        r4 = "tell spam in chat" in await team.message(builder, "serf", "note", "hi there")
        return [r1, r2, r3, r4]
    got = _a.run(run())
    say = next(d for n, d, _ in TOOLS if n == "say")
    msg = next(d for n, d, _ in TEAM_TOOLS if n == "message")
    got += ["other serfs never" in say, "Serfs never read each other's chat" in msg]
    check("a message turned away is told to the player once, with how to let it in; planners know serfs don't read "
          "chat", all(got), got)


def test_messaging_guest_players():
    """With "anyone", another player who names a serf asks for work: after the player's own, they stop only theirs."""
    import asyncio as _a
    from jev.actor import Order

    async def run():
        team, miner, builder, reads = _messaging_team()
        await miner._on_chat({"player": "bob", "message": "@miner mine 20 stone"})
        r1 = miner.g.said[-1].startswith("@bob I'm alex's serf") and not reads and not miner.orders
        team.set_messaging("anyone")
        await miner._on_chat({"player": "bob", "message": "@miner mine 20 stone"})
        o = miner.orders[-1]
        r2 = (o.asked_by, o.via, o.speaker) == ("bob", "player", "bob") and len(reads) == 1
        await miner._on_chat({"player": "bob", "message": "@all stop everything"})
        r3 = len(reads) == 1 and o.status == "new"  # (their @all isn't for alex's serfs)
        await miner._on_chat({"player": "builder", "message": "@miner mine all the coal"})
        r4 = len(reads) == 1  # (a player going by one of alex's serfs' names)
        miner.orders.append(Order(miner.next_id, "mine 10 coal", "alex", "plan", []))
        miner.next_id += 1
        r5 = miner._next_order().speaker == "alex"
        team.next_act = "stop"
        await miner._on_chat({"player": "bob", "message": "@miner stop"})
        r6 = (o.status == "cancelled" and miner.orders[-1].status == "new"
              and miner.g.said[-1] == f"ok, dropped your order #{o.id}")
        await miner._on_chat({"player": "bob", "message": "@miner stop"})
        r7 = miner.g.said[-1].startswith("@bob you have no orders with me")
        await team.request_ended(miner, o)
        r8 = miner.g.said[-1].startswith(f"@bob your order #{o.id} is cancelled")
        team.set_messaging("own")
        return [r1, r2, r3, r4, r5, r6, r7, r8]
    got = _a.run(run())
    check("other players with 'anyone': by name only, queued after the player's own, stop only their own, hear how it "
          "ended; without it, 'bring your own'", all(got), got)


def test_messaging_anyone_command_and_hub():
    import asyncio as _a
    from jev import profiles as pr
    from jev.game import Hub

    async def run():
        team, miner, builder, reads = _messaging_team()
        await miner._on_chat({"player": "alex", "message": "@serf messaging anyone"})
        r1 = (team.messaging == "anyone" and miner.g.said[-1].startswith("ok, anyone can message your serfs")
              and "serf mod 0.4.2" in miner.g.said[-1])
        miner.mod_features = {"message"}
        await miner._on_chat({"player": "alex", "message": "@serf messaging"})
        r2 = miner.g.said[-1].startswith("now anyone can message") and "0.4.2" not in miner.g.said[-1]
        r3 = '"messaging": "anyone"' in (pr.config_dir() / "settings.json").read_text()
        hub = Hub(None)
        hub.take({"events": [{"type": "message", "agent": "miner", "from": "visitor"}]})
        r4 = hub.messages.qsize() == 1
        team.set_messaging("own")
        return [r1, r2, r3, r4, not reads]
    got = _a.run(run())
    check("'@serf messaging anyone' is set, said and saved; the hub hands the mod's message events to the team",
          all(got), got)


def test_help_in_chat():
    """@serf help lists what a player can say: once (not one list per serf), no model call, owner only."""
    import asyncio as _a
    from jev.actor import HELP

    async def run():
        team, miner, builder, reads = _messaging_team()
        await miner._on_chat({"player": "alex", "message": "@serf help"})
        r1 = miner.g.said == list(HELP) and not reads
        for a in (miner, builder):
            await a._on_chat({"player": "alex", "message": "@all help"})
        r2 = (len(miner.g.said) + len(builder.g.said)) == 2 * len(HELP)  # (one more list, from one of them)
        n = len(miner.g.said)
        await miner._on_chat({"player": "bob", "message": "@miner help"})
        r3 = len(miner.g.said) == n + 1 and miner.g.said[-1].startswith("@bob I'm alex's serf")  # not the list
        r4 = all(x in " ".join(HELP) for x in ("cancel #", "profile new", "messaging own", "anyone", "set effort",
                                               "/serf add [name]", "@all", "@mine", "@team", "own serfs"))
        return [r1, r2, r3, r4, not reads]
    got = _a.run(run())
    check("@serf help: the list once, no model call, owner only, and it covers what was added", all(got), got)


def test_own_aliases():
    """@mine and @team (whole words, any case) are orders for every one of the player's own serfs, as @all; another
    player's @mine or @team creates nothing on them."""
    import asyncio as _a

    async def run():
        out = []
        for line in ("@mine make gears", "@Team make gears"):
            team, miner, builder, reads = _messaging_team()
            for a in (miner, builder):
                await a._on_chat({"player": "alex", "message": line, "_why": "all"})
            out.append(len(miner.orders) == 1 and len(builder.orders) == 1)
        team, miner, builder, reads = _messaging_team()
        for a in (miner, builder):
            await a._on_chat({"player": "bob", "message": "@mine make gears"})
            await a._on_chat({"player": "bob", "message": "@team make gears"})
        out.append(not miner.orders and not builder.orders and not reads)
        team, miner, builder, reads = _messaging_team()
        for a in (miner, builder):
            await a._on_chat({"player": "alex", "message": "@team help"})
        out.append(len(miner.g.said) + len(builder.g.said) == len(HELP) and not reads)
        return out
    from jev.actor import HELP
    got = _a.run(run())
    check("@mine and @team: orders for each of the player's own serfs, never from another player; one help list",
          all(got), got)


def test_forward_all():
    """The owner's @all (messaging anyone) goes on to ONE serf of each other player: an order as work, a stop as a
    note starting with ALL_STOP; owner-only lines (settings, profiles, help, cancel #, flags) and @mine/@team never
    do; nothing goes with messaging own or off, or for another player's line."""
    import asyncio as _a
    from jev.team import ALL_STOP, forwarded
    cases = [
        ("@all build gears", ("work", "build gears")),
        ("@ALL, build 10 furnaces", ("work", "build 10 furnaces")),
        ("@mine build gears", None), ("@team stop", None), ("@allx build", None), ("@all", None),
        ("@all use sonnet", None), ("@all set effort low", None), ("@all help", None),
        ("@all profile builder", None), ("@all profiles", None), ("@all cancel #3", None),
        ("@all messaging own", None), ("! @all broke", None),
    ]
    bad = [(m, forwarded(m, "alex"), want) for m, want in cases if forwarded(m, "alex") != want]
    stop = forwarded("@all stop", "alex")
    check("forwarded: @all orders as work without the @words, owner-only lines and @mine/@team not at all",
          not bad and stop and stop[0] == "note" and stop[1].startswith(ALL_STOP) and "alex" in stop[1], (bad, stop))

    def sent(team):
        return [(a.name, kw["to"], kw["kind"], kw["text"]) for a in team.actors.values()
                for op, kw in a.g.calls if op == "message"]

    async def run():
        out = {}
        team, miner, builder, reads = _messaging_team()
        team.messaging = "anyone"
        for a in (miner, builder):
            a.mod_features = {"message"}
        for line in ("@all build gears", "@all build gears", "@all stop", "@all build gears"):
            team._route({"player": "alex", "message": line})
            await _a.sleep(0.05)
        out["anyone"] = sent(team)
        team._route({"player": "bob", "message": "@all build gears"})
        await _a.sleep(0.05)
        out["guest"] = sent(team) == out["anyone"]
        for mode in ("own", "off"):
            team, miner, builder, reads = _messaging_team()
            team.messaging = mode
            for a in (miner, builder):
                a.mod_features = {"message"}
            team._route({"player": "alex", "message": "@all build gears"})
            await _a.sleep(0.05)
            out[mode] = sent(team)
        return out
    got = _a.run(run())
    s = got["anyone"]
    work1, rest = s[:2], s[2:]
    check("@all with messaging anyone: work to one serf of each other player, once; a stop note to each; asked again "
          "after the stop",
          sorted(t for _, t, k, _ in work1 if k == "work") == ["serf", "visitor"]
          and all(x == "build gears" for _, _, k, x in work1)
          and [k for _, _, k, _ in rest] == ["note", "note", "work", "work"]
          and all(x.startswith(ALL_STOP) for _, _, k, x in rest if k == "note")
          and all(f == "miner" for f, _, _, _ in s), s)
    check("@all with messaging own or off, or another player's @all: nothing to other players' serfs",
          got["guest"] and not got["own"] and not got["off"], got)


def test_far_all_stop_received():
    """Another player's forwarded `@all stop` (a note starting with ALL_STOP, the mod vouching for its player) drops
    only that player's requests on every serf here: open ones (a running one is stopped), and a failed one still
    waiting on "keep at it, or leave it?"; the player's own orders, other players' requests and an old failure stay.
    It counts under messaging own and over the per-player rate, and the serf that brought it hears what was dropped."""
    import asyncio as _a
    from jev.actor import Order
    from jev.team import ALL_STOP, FAR_RATE

    def ev(frm, owner, kind, text, to="miner"):
        return {"type": "message", "agent": to, "from": frm, "owner": owner, "kind": kind, "text": text}

    async def run():
        team, miner, builder, reads = _messaging_team()
        cancels = []

        async def cancel(reason="", job=None):
            cancels.append(reason)
        builder.g.cancel = cancel

        def order(a, i, text, status, via="", asked_by=None, asked_owner=None, ended=0.0):
            o = Order(i, text, asked_by or "alex", "plan", [])
            o.status, o.via, o.asked_by, o.asked_owner = status, via, asked_by, asked_owner
            o.ended_t = ended
            a.orders.append(o)
            return o
        now = time.time()
        own = order(miner, 1, "build a mall", "working")
        bob_q = order(miner, 2, "bring iron", "new", "remote", "visitor", "bob")
        dan_q = order(miner, 3, "bring coal", "new", "remote", "dana", "dan")
        bob_run = order(builder, 4, "mine stone", "working", "remote", "visitor", "bob")
        builder.current = bob_run
        bob_chat = order(builder, 5, "@builder build gears", "new", "player", "bob")
        bob_failed = order(miner, 6, "build furnaces", "failed", "remote", "visitor", "bob", ended=now - 30)
        bob_old = order(miner, 7, "build belts", "failed", "remote", "visitor", "bob", ended=now - 3600)
        team.set_messaging("own")
        team._far_in["bob"] = [now] * FAR_RATE  # bob's serfs are over the rate
        await team.receive(ev("visitor", "bob", "note", f"{ALL_STOP}: bob stopped every serf; drop the requests"))
        notes = [kw for op, kw in miner.g.calls if op == "message"]
        r1 = all(o.status == "cancelled" for o in (bob_q, bob_run, bob_chat, bob_failed))
        r2 = (own.status, dan_q.status, bob_old.status) == ("working", "new", "failed")
        r3 = cancels == ["bob stopped their request"]
        r4 = (len(notes) == 1 and notes[0]["to"] == "visitor" and "#2" in notes[0]["text"]
              and "#4 on builder" in notes[0]["text"] and "#7" not in notes[0]["text"])
        r5 = not miner.inbox
        # work from another player's serf is still refused under "own" (a stop is a withdrawal, nothing more)
        await team.receive(ev("visitor", "bob", "work", "mine 20 stone"))
        r6 = all(o.text != "mine 20 stone" for o in miner.orders)
        team.set_messaging("own")
        return [r1, r2, r3, r4, r5, r6]
    got = _a.run(run())
    check("another player's @all stop: only their requests drop (open, running, chat-named, a fresh failure), on "
          "every serf; the owner's, other players' and old failures stay; under own and over the rate; one note back",
          all(got), got)


def test_lost_lookup_asked_again():
    """A lookup with no reply is asked again once the game answers polls (a lost packet: at once; a paused game: when
    it runs again); a change to the world isn't; an order that fails on an error says why."""
    import asyncio as _a
    from types import SimpleNamespace
    from jev.actor import crash_reason
    from jev.game import Game
    from jev.rcon import RconError

    class Crew:
        def __init__(self, lose):
            self.lose, self.calls = lose, []

        async def call(self, op, timeout=30, **kw):
            self.calls.append(op)
            if self.lose:
                self.lose -= 1
                raise RconError(f"no reply to {op} in {timeout:.0f}s (game paused or closed?)")
            return {"ok": op}

    async def run():
        hub = SimpleNamespace(last_poll=time.time())
        g = Game(Crew(1), "miner")
        g.hub = hub
        r1 = await g.call("scan", radius=18) == {"ok": "scan"} and g.crew.calls == ["scan", "scan"]
        g2 = Game(Crew(1), "miner")
        g2.hub = hub
        try:
            await g2.call("act", actions=[])
            r2 = False
        except RconError:
            r2 = g2.crew.calls == ["act"]  # (not again: it may have happened)
        hub.last_poll = time.time() - 60  # paused: polls aren't answered
        g3 = Game(Crew(1), "miner")
        g3.hub = hub

        async def resume():
            await _a.sleep(1.2)
            hub.last_poll = time.time()
        t0 = time.time()
        _, out = await _a.gather(resume(), g3.call("self"))
        r3 = out == {"ok": "self"} and time.time() - t0 >= 1.0
        g4 = Game(Crew(2), "miner")  # nothing polls (a bare link): asked again at once, then the error
        try:
            await g4.call("scan")
            r4 = False
        except RconError:
            r4 = g4.crew.calls == ["scan", "scan"]
        r5 = crash_reason(RconError("no reply to scan in 30s")).startswith("the game stopped answering")
        return [r1, r2, r3, r4, r5]
    got = _a.run(run())
    check("a lost lookup is asked again when the game answers (not a change); a crashed order gets a reason",
          all(got), got)


def test_udp_packets_fit_a_mac():
    """macOS sends no UDP packet bigger than the socket's send buffer (9216 bytes by default): the app raises its own,
    so a big request goes out; a packet that still can't go fails only its own call, not every call waiting."""
    import asyncio as _a
    import json as _j
    import socket as _s
    from jev.udp import UdpCrew

    async def run():
        srv = _s.socket(_s.AF_INET, _s.SOCK_DGRAM)
        srv.bind(("127.0.0.1", 0))
        srv.setblocking(False)
        srv.setsockopt(_s.SOL_SOCKET, _s.SO_RCVBUF, 8 << 20)
        loop = _a.get_running_loop()
        sizes = []

        def answer():
            while True:
                try:
                    data, addr = srv.recvfrom(70000)
                except BlockingIOError:
                    return
                sizes.append(len(data))
                head, _, body = data.partition(b"\n")
                _, rid, i, n = head.decode().split()
                if i == n:
                    op = "slow" if b'"op":"slow"' in body else "big" if b'"op":"big"' in body else "any"
                    reply = (f"CC1 {rid} 1 1\n".encode() + _j.dumps({"ok": True, "data": {"got": len(body)}}).encode())
                    if op == "big":  # like mod 0.4.4: 8000-byte parts (here out of order, one twice)
                        whole = _j.dumps({"ok": True, "data": {"text": "é漢🚂" * 6000}}).encode()
                        parts = [whole[k:k + 8000] for k in range(0, len(whole), 8000)]
                        order = list(range(len(parts)))[::-1] + [0]
                        for k in order:
                            srv.sendto(f"CC1 {rid} {k + 1} {len(parts)}\n".encode() + parts[k], addr)
                    elif op == "slow":
                        loop.call_later(0.3, srv.sendto, reply, addr)
                    else:
                        srv.sendto(reply, addr)
        loop.add_reader(srv.fileno(), answer)
        c = UdpCrew(port=srv.getsockname()[1])
        try:
            await c.connect()
            r1 = (await c.call("board", timeout=3, pad="x" * 20000)).get("got", 0) > 20000  # one 20 KB packet
            r2 = (await c.call("act", timeout=5, pad="y" * 300000)).get("got", 0) > 0  # several packets
            slow = _a.ensure_future(c.call("slow", timeout=3))
            await _a.sleep(0.05)  # it's out, waiting for its reply
            c.chunk = 70000  # bigger than any UDP packet: this one can't go out anywhere
            try:
                await c.call("act", timeout=3, pad="z" * 69000)
                r3 = False
            except Exception as e:  # noqa: BLE001
                r3 = "too big to send" in str(e)
            c.chunk = 60000
            r4 = (await slow).get("got", 0) > 0  # the call already waiting got its reply
            r5 = (await c.call("ping", timeout=3)).get("got", 0) > 0  # and the link still works
            r6 = (await c.call("big", timeout=3)).get("text") == "é漢🚂" * 6000  # a reply in parts, rebuilt whole
            return [r1, r2, r3, r4, r5, r6]
        finally:
            loop.remove_reader(srv.fileno())
            await c.close()
            srv.close()
    got = _a.run(run())
    check("big requests reach the game from a Mac; a packet too big fails only its own call; a reply in parts (out "
          "of order) comes back whole", all(got), got)


def test_old_mod_on_a_mac():
    """A mod before 0.4.4 sends replies in packets a Mac can't send: the app tells its player once, with the fix, and a
    lookup lost while the game answers polls fails at once (asked again it's lost again) with that reason."""
    import asyncio as _a
    import sys as _sys
    from types import SimpleNamespace
    import jev.udp as udp
    from jev.actor import Actor, big_replies_words, crash_reason
    from jev.game import Game
    from jev.rcon import RconError

    platform = _sys.platform
    try:
        _sys.platform = "linux"
        r0 = udp.drops_big_replies() is False  # only a Mac has the 9 KB limit
    finally:
        _sys.platform = platform

    tells = []

    async def call(op, **kw):
        tells.append((op, kw.get("text", "")))
        return {}
    hub = SimpleNamespace(last_poll=time.time())
    real = udp.drops_big_replies
    udp.drops_big_replies = lambda: True
    try:
        a1 = SimpleNamespace(mod_features={"message"}, mod_version=(0, 4, 3),
                             g=SimpleNamespace(crew=udp.UdpCrew(), hub=hub, big_replies_lost=False, call=call))
        a2 = SimpleNamespace(mod_features={"message"}, mod_version=(0, 4, 3),
                             g=SimpleNamespace(crew=udp.UdpCrew(), hub=hub, big_replies_lost=False, call=call))
        new = SimpleNamespace(mod_features={"message", "small_packets"}, mod_version=(0, 4, 4),
                              g=SimpleNamespace(crew=udp.UdpCrew(), hub=SimpleNamespace(), big_replies_lost=False,
                                                call=call))
        for a in (a1, a2, new):
            _a.run(Actor._check_big_replies(a))
    finally:
        udp.drops_big_replies = real
    r1 = a1.g.big_replies_lost and a2.g.big_replies_lost and not new.g.big_replies_lost
    r2 = len(tells) == 1 and tells[0][0] == "tell" and "0.4.3" in tells[0][1] and "maxdgram=65535" in tells[0][1]
    r3 = len(big_replies_words("10.20.30")) <= 300  # the mod prints 300 characters

    class Crew:
        def __init__(self):
            self.calls = 0

        async def call(self, op, timeout=30, **kw):
            self.calls += 1
            raise RconError(f"no reply to {op} in {timeout:.0f}s (game paused or closed?)")
    g = Game(Crew(), "miner")
    g.hub, g.big_replies_lost = hub, True
    try:
        _a.run(g.call("scan", radius=30))
        r4 = False
    except RconError as e:
        r4 = g.crew.calls == 1 and "too big" in str(e) and crash_reason(e) == str(e)
    tells.clear()  # a ping that failed says nothing about the mod: no tip
    unknown = SimpleNamespace(mod_features=set(), g=SimpleNamespace(crew=udp.UdpCrew(), hub=SimpleNamespace(),
                                                                    big_replies_lost=False, call=call))
    udp.drops_big_replies = lambda: True
    try:
        _a.run(Actor._check_big_replies(unknown))
    finally:
        udp.drops_big_replies = real
    r4 = r4 and not tells and not unknown.g.big_replies_lost
    return_ok = [r0, r1, r2, r3, r4]
    check("an old mod on a Mac: one tip to the player, and a lost big reply fails at once, saying why",
          all(return_ok), return_ok)


def test_mod_packets_lua():
    """The mod's own reply framing (tests/link_packets.lua), when a Lua is installed."""
    import shutil
    import subprocess
    lua = shutil.which("lua5.4") or shutil.which("lua")
    if not lua:
        print("skip mod packet framing: no lua")
        return
    root = Path(__file__).resolve().parent.parent
    r = subprocess.run([lua, str(root / "tests" / "link_packets.lua")], capture_output=True, text=True, timeout=60)
    check("the mod's replies go out in packets a Mac can send (tests/link_packets.lua)", r.returncode == 0,
          (r.stdout + r.stderr)[-400:])


def test_profile_commands_parse():
    from jev.profiles import parse_command as p
    cases = [
        ("@serf profiles", ("list", "", "")),
        ("@miner profile builder", ("set", "builder", "")),
        ("miner, profile builder", ("set", "builder", "")),
        ("@miner profile", ("show", "", "")),
        ("@miner profile?", ("show", "", "")),
        ("@miner profile none", ("set", "", "")),
        ("@serf profile show Defender", ("view", "defender", "")),
        ("@serf profile new guard: Keep {turrets} fed on the North wall.",
         ("define", "guard", "Keep {turrets} fed on the North wall.")),
        ("@serf profile edit Guard: hold the line", ("define", "guard", "hold the line")),
        ("@serf profile delete guard", ("delete", "guard", "")),
        ("@serf profile new guard", ("usage", "", "")),
        ("@serf profile builder right now", ("usage", "", "")),
        ("@serf mine 20 iron ore", None),
        ("@serf build a profile of the base", None),
    ]
    bad = [(m, p(m), want) for m, want in cases if p(m) != want]
    check("profile commands: list, set, show, view, define (case and braces kept), delete; a malformed one is usage, "
          "an order isn't a profile line", not bad, bad)


def test_profile_store():
    import os
    import tempfile
    from jev import profiles as pr
    old = os.environ["FACTORIO_SERF_CONFIG"]
    os.environ["FACTORIO_SERF_CONFIG"] = c = tempfile.mkdtemp()
    d = os.path.join(c, "profiles")
    try:
        builtin_files = sorted(x.name for x in pr.BUILTIN.glob("*.md"))
        names = list(pr.all_profiles())
        r1 = (names == ["builder", "defender", "gunner", "miner", "ops"]
              and all(p.summary and p.text for p in pr.all_profiles().values()))
        g = pr.save("guard", "Keep the turrets on the north wall fed. Walls first.")
        r2 = g.custom and g.summary == "Keep the turrets on the north wall fed." and not g.builtin
        mine = pr.save("builder", "Only ever build with blue belts.")
        r3 = pr.load("builder").custom and mine.builtin and list(pr.all_profiles())[-1] == "guard"
        r4 = pr.delete("builder") and not pr.load("builder").custom and not pr.delete("miner")
        r5 = (pr.for_serf("miner").name == "miner" and pr.for_serf("bob") is None)
        pr.assign("miner", "")
        pr.assign("bob", "defender")
        r6 = pr.for_serf("miner") is None and pr.for_serf("bob").name == "defender"
        r7 = (sorted(x.name for x in pr.BUILTIN.glob("*.md")) == builtin_files
              and sorted(os.listdir(d)) == ["guard.md"] and sorted(os.listdir(c)) == ["profiles", "serfs.json"])
        r8 = pr.role_text(None) == "" and pr.role_text(g).endswith(g.text) and not pr.valid_name("none")
    finally:
        os.environ["FACTORIO_SERF_CONFIG"] = old
    got = [r1, r2, r3, r4, r5, r6, r7, r8]
    check("profile store: five built-ins; yours saved outside the app, overriding a built-in by name and deleted "
          "back to it; built-ins can't be deleted; a serf keeps its profile, else the one with its name",
          all(got), got)


def test_add_words():
    """/serf add <name> [model] [profile]: the app sorts the words after the name. A model word (any case) is always
    the model; anything else is the profile, and a value that isn't a profile name never names one."""
    from jev import profiles as pr
    from jev.team import listed, shown, sort_words
    got = [
        sort_words(None) == ([], []) and sort_words([]) == ([], []) and sort_words("") == ([], []),
        sort_words(["sonnet", "builder"]) == (["sonnet"], ["builder"]),
        sort_words(["Builder", "OPUS"]) == (["opus"], ["Builder"]),
        sort_words(["builder"], "sonnet") == (["sonnet"], ["builder"]),  # "/serf add sonnet builder"
        sort_words(["opus", "haiku", "miner", "ops"]) == (["opus", "haiku"], ["miner", "ops"]),
        sort_words("builder")[0] == [] and pr.from_word(sort_words("builder")[1][0]) is None,  # not a list
        pr.from_word("Builder").name == "builder" and pr.from_word(" miner ").name == "miner",
        all(pr.from_word(w) is None for w in ("none", "nosuch", "../x", "x" * 5000, 12345, None, ["builder"], "sonnet")),
        shown("nosuch\n@all") == "nosuch??all" and shown("x" * 40) == "x" * 24 + "..." and shown(["a"]) == "??a??",
        listed(["a", "b", "c", "d", "e"]) == "a, b, c and 2 more",
    ]
    check("add words: model words are the model in any case or order, the rest the profile; odd values name none",
          all(got), got)


def test_profile_chat():
    """The owner's profile lines are handled by code: no model call, never an order."""
    import asyncio as _a
    import os
    import tempfile
    from jev import profiles as pr
    from jev.actor import Actor

    class G:
        away, empty, you, surface = False, False, "alex", None

        def __init__(self):
            self.said = []

        async def call(self, op, timeout=30, **kw):
            return {}

        async def cancel(self, reason="", job=None):
            pass

        async def say(self, text):
            self.said.append(text)

    async def run():
        a = Actor(G(), None, Path(tempfile.mkdtemp()), "digger", think=False)
        reads = []

        async def read_chat(*args, **kw):
            reads.append(args)
            raise AssertionError("a profile line reached the chat reader")
        a._read_chat = read_chat
        a.jev = type("J", (), {"model": "claude-sonnet-5-5"})()
        said = a.g.said
        await a._on_chat({"player": "alex", "message": "@serf profile defender"})
        r1 = a.profile and a.profile.name == "defender" and said[-1].startswith("ok, I'm the defender now")
        r2 = pr.for_serf("digger").name == "defender" and a.settings_words().startswith("defender profile, ")
        await a._on_chat({"player": "alex", "message": "@serf profile new guard: Hold {the} line. Walls first."})
        await a._on_chat({"player": "alex", "message": "@serf profile guard"})
        await a._on_chat({"player": "alex", "message": "@serf profile edit guard: Hold the east line."})
        r3 = a.profile.name == "guard" and a.profile.text == "Hold the east line." and "now works to it" in said[-1]
        await a._on_chat({"player": "alex", "message": "@serf profile new guard"})
        r4 = said[-1] == pr.USAGE
        await a._on_chat({"player": "spam", "message": "@digger profile miner"})
        r5 = a.profile.name == "guard" and not a.orders  # another player's line changes nothing
        await a._on_chat({"player": "alex", "message": "@serf profiles"})
        r6 = (said[-7].startswith("profiles (") and "- guard (yours) [digger]: Hold {the} line." not in said
              and "- guard (yours) [digger]: Hold the east line." in said[-6:] and said[-5].startswith("- defender:")
              and said[-4].startswith("- gunner:"))
        await a._on_chat({"player": "alex", "message": "@serf profile delete guard"})
        r7 = a.profile is None and said[-1] == "deleted your profile guard; digger now has no profile"
        return r1, r2, r3, r4, r5, r6, r7, not reads
    got = _a.run(run())
    check("profile chat: set, define with braces, edit re-applies, a malformed line gets the usage, another player "
          "can't, the list marks who has which, delete clears it; no model call", all(got), got)


def test_profile_planner_prompt():
    """No profile: the planner's instructions are as before. A change restarts the session once, at its next turn."""
    import asyncio as _a
    import tempfile
    from types import SimpleNamespace
    from jev.thinker import Request, Thinker

    async def run():
        async def on_plan(plan, req):
            pass
        th = Thinker("serf", {}, on_plan, Path(tempfile.mkdtemp()))
        base = th._system_prompt()
        th.role = "\n\nYour role: {x} defend"
        with_role = th._system_prompt()
        th.role = ""
        th._cur_role = ""
        th._options = SimpleNamespace(effort=None, model=th.model, system_prompt=base)
        restarts = []

        async def restart():
            restarts.append(th._options.system_prompt)

        async def turn(prompt, req):
            pass
        th._restart, th._turn = restart, turn
        task = _a.create_task(th._loop())
        th.ask(Request("order", "a", 1))
        for _ in range(10):
            await _a.sleep(0.002)
        th.role = "\n\nYour role: {x} defend"
        for r in (Request("order", "b", 2), Request("order", "c", 3)):
            th.ask(r)
            for _ in range(10):
                await _a.sleep(0.002)
        task.cancel()
        return ("Your role" not in base, with_role == base + "\n\nYour role: {x} defend", len(restarts) == 1,
                restarts[:1] == [with_role])
    got = _a.run(run())
    check("profile prompt: none adds nothing; one is appended as written; a change restarts the planner once, at its "
          "next turn, with the new instructions", all(got), got)


def test_mall_role_tags():
    import asyncio as _a
    from jev.roletags import RoleTags, places, role_of
    from jev.steps import Runner, mall_craft_plan
    check("role tags: the word after serf: in any case, free text after it; serf:mallard and junk are not malls",
          [role_of(t) for t in ("serf:mall", "SERF:MALL big one", "Serf:Mall\nnote", "serf:mallard", "mall",
                                "serf: mall", "serf:", "", None, 12, "serf:" + "x" * 5000)]
          == ["mall", "mall", "mall", "mallard", None, None, None, None, None, None, "x" * 59])
    tags = [{"text": "serf:mall", "x": 1, "y": 2}, {"text": "serf:mall", "x": float("inf"), "y": 0},
            {"text": "serf:mall", "x": "?", "y": 0}, "junk", {"text": "serf:mall", "x": 5, "y": 5, "surface": "gleba"},
            {"icon": "iron-chest", "x": 0, "y": 0}]
    check("role tags: odd positions, non-dict tags and another planet's tags are skipped",
          places(tags, "mall", "nauvis") == [{"x": 1.0, "y": 2.0, "text": "serf:mall"}], places(tags, "mall", "nauvis"))

    class G:
        surface = "nauvis"
        name = "serf"

        def __init__(self, reply):
            self.reply, self.calls = reply, []

        async def call(self, op, **kw):
            self.calls.append(op)
            if isinstance(self.reply, Exception):
                raise self.reply
            return self.reply

        async def me(self):
            return {"position": [0, 0], "inventory": {"iron-plate": 10}}

    async def run():
        rt = RoleTags()
        g = G({"tags": [{"text": "serf:mall far", "x": 300, "y": 0}, {"text": "serf:mall near", "x": 0, "y": 50}]})
        a = await rt.malls(g, (0, 0), "nauvis")
        b = await rt.malls(g, (0, 100), "nauvis")
        bad = await RoleTags().malls(G(RuntimeError("no reply")), (0, 0), "nauvis")
        r = Runner(G({"materials": {}}))
        none = await r.from_malls({"inserter": 5})
        return a, b, g.calls, bad, none
    a, b, calls, bad, none = _a.run(run())
    check("role tags: malls nearest first, from wherever the serf is; the tags are read once a minute",
          [m["text"] for m in a] == ["serf:mall near", "serf:mall far"] and round(b[0]["d"]) == 50
          and calls == ["tags"], (a, b, calls))
    check("role tags: an unreadable tags reply means no malls; with no mall, getting items does nothing new",
          bad == [] and none == {}, (bad, none))
    rec = {"iron-gear-wheel": {"category": "crafting", "ingredients": {"iron-plate": 2}, "makes": 1},
           "inserter": {"category": "crafting",
                        "ingredients": {"electronic-circuit": 1, "iron-gear-wheel": 1, "iron-plate": 1}, "makes": 1},
           "iron-plate": {"category": "smelting", "ingredients": {"iron-ore": 1}, "makes": 1}}
    can, takes, crafts = mall_craft_plan("inserter", 5, {}, {"iron-gear-wheel": 3, "electronic-circuit": 10,
                                                             "iron-plate": 100}, rec)
    check("mall crafting: ready-made ingredients first, the rest crafted from mall plates, lowest level first",
          can == 5 and takes == {"electronic-circuit": 5, "iron-gear-wheel": 3, "iron-plate": 9}
          and crafts == [("iron-gear-wheel", 2), ("inserter", 5)], (can, takes, crafts))
    can, takes, crafts = mall_craft_plan("inserter", 5, {"iron-plate": 4}, {"iron-plate": 100}, rec)
    check("mall crafting: nothing when the malls can't make it (no circuits), and the pockets go first",
          (can, takes) == (0, {}) and mall_craft_plan("iron-gear-wheel", 5, {"iron-plate": 4}, {"iron-plate": 100},
                                                     rec)[1] == {"iron-plate": 6})


def test_mall_wait():
    import asyncio as _a
    import time as _t
    from jev import steps as st
    from jev.roletags import RoleTags

    class G:
        surface = "nauvis"
        name = "serf"

        def __init__(self, ents, out=0):
            self.ents, self.out, self.inv, self.said, self.calls = ents, out, {}, [], []

        async def call(self, op, **kw):
            self.calls.append(op)
            if op == "tags":
                return {"tags": [{"text": "serf:mall", "x": 300, "y": 0}]}
            if op == "sources":
                n = self.out
                return {"sources": {"stone-furnace": [{"p": [306.5, 2.5], "n": n}] if n else []}}
            return {}

        async def scan(self, center=None, radius=24, **_):
            self.calls.append("scan")
            return {"ents": self.ents}

        async def me(self):
            return {"position": [0, 0], "inventory": dict(self.inv)}

        async def run(self, a, timeout=None, **_):
            if a.get("op") == "take":
                k = min(self.out, int(a.get("count") or self.out))
                self.out -= k
                self.inv["stone-furnace"] = self.inv.get("stone-furnace", 0) + k
            return {"ok": True, "msg": "ok"}

        async def say(self, text):
            self.said.append(text)

    clock = [1000.0]
    real = (_t.time, _t.monotonic, _a.sleep)

    async def sleep(d, result=None):
        clock[0] += d
        await real[2](0)

    machine = {"n": "assembling-machine-1", "t": "assembling-machine", "x": 306.5, "y": 2.5, "r": "stone-furnace"}
    ghost = dict(machine, ghost=True, r="inserter")
    far = dict(machine, x=400.5, r="inserter")
    _t.time = _t.monotonic = lambda: clock[0]
    _a.sleep = sleep
    try:
        async def run():
            rt = RoleTags()
            g = G([machine, ghost, far])
            mall = {"x": 300.0, "y": 0.0}
            made = (await rt.makers(g, mall, "stone-furnace"), await rt.makers(g, mall, "inserter"))
            scans = g.calls.count("scan")
            stopped = st.Runner(G([machine]))
            t0 = clock[0]
            gave = await stopped.wait_at_mall([("stone-furnace", 5)])
            waited = clock[0] - t0
            again = await stopped.wait_at_mall([("stone-furnace", 5)])
            ready = st.Runner(G([machine], out=7))
            got = await ready.wait_at_mall([("boiler", 1), ("stone-furnace", 5)])
            none = await st.Runner(G([])).wait_at_mall([("stone-furnace", 5)])
            told = st.Runner(G([machine]))
            told.abort = lambda: True
            t1 = clock[0]
            await told.wait_at_mall([("stone-furnace", 5)])
            return made, scans, gave, waited, again, stopped.g.said, got, ready.g.inv, none, clock[0] - t1, told.g.said
        made, scans, gave, waited, again, said, got, inv, none, stop_secs, stop_said = _a.run(run())
    finally:
        _t.time, _t.monotonic, _a.sleep = real
    check("mall wait: a mall makes what a machine inside it has set (ghosts and machines past 48 tiles don't count); "
          "one scan a minute", made == ([(306.5, 2.5)], []) and scans == 1, (made, scans))
    check("mall wait: a stopped mall is waited on for 3 minutes, said once, then mining is said; no second wait soon",
          gave is None and 170 <= waited <= 190 and again is None and len(said) == 2
          and "stone-furnace" in said[0] and "min" in said[1], (gave, waited, again, said))
    check("mall wait: output is taken as it comes; the first thing in the chain a mall makes is waited for",
          got == ("stone-furnace", 5) and inv.get("stone-furnace") == 5, (got, inv))
    check("mall wait: no mall that makes it, no wait; a stop ends the wait at once and says nothing about mining",
          none is None and stop_secs < 1 and len(stop_said) == 1, (none, stop_secs, stop_said))


class _MallWorld:
    """A small fake game for the mall regressions: chests and assembling machines (a machine with `per_min` restocks
    its output on the fake clock), map tags, a mod `fetch` that takes from the nearest holder within 1,500 tiles and
    can't craft (no plates anywhere), and no robots."""
    surface = "nauvis"
    name = "serf"

    def __init__(self, clock, chests, tags):
        self.clock, self.last, self.chests, self.said, self.mined, self.calls = clock, clock[0], chests, [], [], []
        self.tags = [dict(t) for t in tags]
        self.inv, self.pos = {}, [0.0, 0.0]

    def sync(self):
        dt, self.last = self.clock[0] - self.last, self.clock[0]
        for c in self.chests:
            if c.get("per_min"):
                c["made"] = c.get("made", 0.0) + c["per_min"] * dt / 60
                k = int(c["made"])
                c["made"] -= k
                c["items"][c["r"]] = c["items"].get(c["r"], 0) + k

    def near(self, item, x, y, r):
        out = [c for c in self.chests if c["items"].get(item, 0) > 0 and math.hypot(c["x"] - x, c["y"] - y) <= r]
        return sorted(out, key=lambda c: math.hypot(c["x"] - x, c["y"] - y))

    def give(self, c, item, n):
        n = min(n, c["items"].get(item, 0))
        c["items"][item] -= n
        self.inv[item] = self.inv.get(item, 0) + n
        self.pos = [c["x"], c["y"]]

    async def me(self):
        self.sync()
        return {"position": list(self.pos), "inventory": dict(self.inv), "surface": "nauvis"}

    async def run(self, a, timeout=None, **_):
        self.sync()
        op = a.get("op")
        if op == "fetch":
            item, want = a["item"], int(a.get("count") or 1)
            for c in self.near(item, self.pos[0], self.pos[1], 1500):
                self.give(c, item, want - self.inv.get(item, 0))
            ok = self.inv.get(item, 0) >= want
            return {"ok": ok, "msg": f"have {want} {item}" if ok else f"can't get {want} {item}"}
        if op == "take":
            c = next((c for c in self.chests if abs(c["x"] - a["x"]) < 1 and abs(c["y"] - a["y"]) < 1), None)
            if c:
                self.give(c, a["item"], int(a.get("count") or 1))
            return {"ok": bool(c), "msg": "took"}
        if op == "mine":
            self.mined.append(a.get("item"))
            self.inv[a["item"]] = self.inv.get(a["item"], 0) + int(a.get("count") or 1)
            return {"ok": True, "msg": "mined"}
        if op in ("grab", "craft", "request"):
            return {"ok": False, "msg": "nothing"}
        return {"ok": True, "msg": "ok"}

    async def act(self, acts, **_):
        self.jobs = [await self.run(a) for a in acts]
        return list(range(len(acts)))

    async def wait_job(self, jid, timeout=None):
        return self.jobs[jid]

    async def cancel(self, *a, **k):
        return None

    async def say(self, text):
        self.said.append(text)

    async def scan(self, center=None, radius=24, **_):
        return await self.call("scan", center=center, radius=radius)

    async def call(self, op, **kw):
        self.sync()
        self.calls.append(op)
        if op == "tags":
            c = kw.get("center") or [0, 0]
            out = sorted(self.tags, key=lambda t: math.hypot(t["x"] - c[0], t["y"] - c[1]))
            return {"tags": out[:int(kw.get("limit") or 60)], "total": len(out)}
        if op == "scan":
            cx, cy = kw["center"]
            return {"ents": [{"n": "assembling-machine-1", "x": c["x"], "y": c["y"], "r": c["r"]} for c in self.chests
                             if c.get("r") and abs(c["x"] - cx) <= kw["radius"] and abs(c["y"] - cy) <= kw["radius"]]}
        if op == "sources":
            res, tot = {}, {}
            for i in kw.get("items") or []:
                lst = [{"p": [c["x"], c["y"]], "n": c["items"][i]} for c in self.near(i, kw["x"], kw["y"], kw["radius"])]
                res[i], tot[i] = lst[:int(kw.get("limit") or 5)], sum(s["n"] for s in lst)
            return {"sources": res, "totals": tot}
        if op == "query" and kw.get("what") == "materials":
            tot = {}
            for c in self.chests:
                for i, n in c["items"].items():
                    tot[i] = tot.get(i, 0) + n
            return {"materials": tot}
        return {}


def _mall_run(world_fn, coro_fn):
    """Run coro_fn(runner) against a _MallWorld on a fake clock; returns (result, world, fake seconds)."""
    import asyncio as _a
    import time as _t
    from jev import steps as st
    clock = [5000.0]
    real = (_t.time, _t.monotonic, _a.sleep)

    async def sleep(d, result=None):
        clock[0] += float(d)
        await real[2](0)
    _t.time = _t.monotonic = lambda: clock[0]
    _a.sleep = sleep
    try:
        w = world_fn(clock)
        rn = st.Runner(w)
        rn.recipes = {"stone-furnace": {"category": "crafting", "ingredients": {"stone": 5}, "makes": 1},
                      "iron-gear-wheel": {"category": "crafting", "ingredients": {"iron-plate": 2}, "makes": 1},
                      "inserter": {"category": "crafting", "ingredients": {"iron-gear-wheel": 1, "iron-plate": 1},
                                   "makes": 1},
                      "iron-plate": {"category": "smelting", "ingredients": {"iron-ore": 1}, "makes": 1}}
        t0 = clock[0]
        r = _a.run(coro_fn(rn))
        return r, w, clock[0] - t0
    finally:
        _t.time, _t.monotonic, _a.sleep = real


def test_mall_wait_every_way():
    """Step 5 (wait at a mall that makes the item) applies to every way of getting items, not only before mining:
    a fetch step, a craft step, stock, and an ensure with no mining path (gears from plates nobody has) all wait at
    a mall that makes the item but has run out (eval defect 1, 2026-12-17)."""
    mall = {"text": "serf:mall", "x": 300.0, "y": 0.0}

    def world(recipe, per_min):
        return lambda clock: _MallWorld(clock, [{"x": 306.5, "y": 2.5, "items": {}, "r": recipe, "per_min": per_min}],
                                        [mall])
    ways = {"fetch step": ("stone-furnace", lambda rn: rn.run({"do": "fetch", "item": "stone-furnace", "count": 5})),
            "ensure, no mining path": ("iron-gear-wheel", lambda rn: rn.ensure("iron-gear-wheel", 5)),
            "craft step": ("iron-gear-wheel", lambda rn: rn.run({"do": "craft", "recipe": "iron-gear-wheel",
                                                                 "count": 5})),
            "stock": ("iron-gear-wheel", lambda rn: rn.stock({"iron-gear-wheel": 5}))}
    for way, (item, fn) in ways.items():
        r, w, secs = _mall_run(world(item, 6), fn)
        ok = r == {} if way == "stock" else r.get("ok")
        said = " ".join(w.said)
        check(f"mall wait, every way of getting items ({way}): for what a mall makes but has run out of, it waits "
              "there for its output and says so", ok and w.inv.get(item, 0) >= 5 and secs <= 240 and not w.mined
              and "mall" in said and item in said, (way, r, w.inv, secs, w.said))
    r, w, secs = _mall_run(world("stone-furnace", 0), ways["fetch step"][1])
    check("mall wait, every way: a stopped mall is waited on about 3 minutes, then the fetch fails without claiming "
          "it mines (nothing mines after a fetch step)", not r.get("ok") and 170 <= secs <= 190 and len(w.said) == 2
          and "mine" not in w.said[1].lower() and "3 min" in w.said[1], (r, secs, w.said))
    r, w, secs = _mall_run(world("inserter", 6), ways["fetch step"][1])
    check("mall wait, every way: a mall that doesn't make the item is no reason to wait",
          not r.get("ok") and secs < 1 and not w.said, (r, secs, w.said))
    r, w, secs = _mall_run(lambda clock: _MallWorld(clock, [], []), ways["fetch step"][1])
    check("mall wait, every way: with no mall, a failing fetch fails at once as before",
          not r.get("ok") and secs < 1 and not w.said and w.calls.count("tags") == 1, (r, secs, w.said, w.calls))


def test_mall_every_mall():
    """Every mall on the planet, nearest first, at any distance (a player's answer: "All malls first"): no cap on how
    many malls are looked at, and a planet with more tags than one read returns still has all its malls read (eval
    defect 2, 2026-12-17)."""
    import asyncio as _a
    from jev.roletags import READ_LIMIT, RoleTags
    malls = [{"text": f"serf:mall m{i}", "x": 300.0 + 200 * i, "y": 0.0} for i in range(9)]
    junk = [{"text": f"tag {i}", "x": i / 10, "y": 0.0} for i in range(READ_LIMIT + 100)]  # nearer than any mall

    def world(clock):
        return _MallWorld(clock, [{"x": 1904.5, "y": 2.5, "items": {"inserter": 50}},
                                  {"x": 20.5, "y": 0.5, "items": {"inserter": 50}}], malls + junk)
    r, w, _ = _mall_run(world, lambda rn: rn.ensure("inserter", 10))
    check("every mall: a ninth mall (1,600 tiles off, past 500 nearer tags) is used before a plain chest",
          r.get("ok") and w.chests[0]["items"]["inserter"] == 40 and w.chests[1]["items"]["inserter"] == 50
          and w.calls.count("tags") == 2, (r, w.chests, w.calls.count("tags")))
    w2 = _MallWorld([0.0], [], malls + junk)
    found = _a.run(RoleTags().malls(w2, (0, 0), "nauvis"))
    check("every mall: RoleTags.malls lists all nine, nearest first",
          [m["text"] for m in found] == [m["text"] for m in malls], [m["text"] for m in found])
    w3 = _MallWorld([0.0], [], malls[:2])
    _a.run(RoleTags().malls(w3, (0, 0), "nauvis"))
    check("every mall: a planet with few tags is read in one call", w3.calls == ["tags"], w3.calls)


class _RobotMallWorld(_MallWorld):
    """_MallWorld with a logistic network around the serf: robots hold `held` and bring a request at once."""

    def __init__(self, clock, chests, tags, held):
        super().__init__(clock, chests, tags)
        self.held, self.requested = dict(held), []

    async def run(self, a, timeout=None, **_):
        if a.get("op") == "configure" and a.get("self"):
            want = a.get("requests") or {}
            if want:
                self.requested.append(dict(want))
            for i, n in want.items():
                k = min(self.held.get(i, 0), n - self.inv.get(i, 0))
                if k > 0:
                    self.held[i] -= k
                    self.inv[i] = self.inv.get(i, 0) + k
            return {"ok": True, "msg": "requests set"}
        return await super().run(a, timeout)

    async def call(self, op, **kw):
        if op == "network":
            self.calls.append(op)
            return {"at": {"logistic": 1}, "networks": [{"id": 1, "logistic_robots": 20,
                                                          "item_counts": {i: n for i, n in self.held.items() if n}}]}
        return await super().call(op, **kw)


def test_mall_robots_first():
    """Robots, then the malls: when a network around the serf holds the item, robots bring it and
    nobody walks to a mall; when it holds none, the mall is used as before; with no mall tag, a fetch or craft step
    doesn't ask robots (as before malls)."""
    mall = {"text": "serf:mall", "x": 300.0, "y": 0.0}

    def world(held, tags=(mall,)):
        return lambda clock: _RobotMallWorld(clock, [{"x": 304.5, "y": 2.5, "items": {"inserter": 50}}],
                                             list(tags), held)
    for way, fn in (("ensure", lambda rn: rn.ensure("inserter", 10)),
                    ("fetch step", lambda rn: rn.run({"do": "fetch", "item": "inserter", "count": 10})),
                    ("craft step", lambda rn: rn.run({"do": "craft", "recipe": "inserter", "count": 10})),
                    ("stock", lambda rn: rn.stock({"inserter": 10}))):
        r, w, _ = _mall_run(world({"inserter": 30}), fn)
        ok = r == {} if way == "stock" else r.get("ok") and "robots brought them" in str(r.get("msg"))
        check(f"robots first ({way}): a network around the serf holding the item brings it; the mall 300 tiles off "
              "isn't touched", ok and w.inv.get("inserter", 0) >= 10 and w.chests[0]["items"]["inserter"] == 50
              and w.pos == [0.0, 0.0], (way, r, w.inv, w.chests, w.pos))
        r, w, _ = _mall_run(world({}), fn)
        ok = r == {} if way == "stock" else r.get("ok") and "from the mall" in str(r.get("msg"))
        check(f"robots first ({way}): a network holding none of it leaves it to the mall, as before",
              ok and w.chests[0]["items"]["inserter"] == 40 and not w.requested, (way, r, w.chests, w.requested))
    r, w, _ = _mall_run(world({"inserter": 30}, tags=()), lambda rn: rn.run({"do": "fetch", "item": "inserter",
                                                                             "count": 10}))
    check("robots first: with no mall tag a fetch step asks no robots (as before malls): the chest gives it",
          r.get("ok") and not w.requested and "network" not in w.calls and w.chests[0]["items"]["inserter"] == 40,
          (r, w.requested, w.calls))


def test_mall_planner_text():
    import asyncio as _a
    from types import SimpleNamespace
    from jev.actor import Actor
    from jev.roletags import RoleTags, planner_words

    class G:
        surface = "nauvis"

        def __init__(self, tags, chests):
            self.tags, self.chests, self.calls = tags, chests, []  # chests: [(x, y, {item: n}, recipe)]

        async def me(self):
            return {"position": [0, 0], "inventory": {}, "surface": "nauvis"}

        async def scan(self, center=None, radius=24, **_):
            self.calls.append("scan")
            return {"ents": [{"n": "assembling-machine-1", "x": x, "y": y, "r": r}
                             for x, y, _i, r in self.chests if r and abs(x - center[0]) <= radius]}

        async def call(self, op, **kw):
            self.calls.append(op)
            if op == "tags":
                return {"tags": self.tags}
            if op == "query":
                tot = {}
                for _x, _y, items, _r in self.chests:
                    for i, n in items.items():
                        tot[i] = tot.get(i, 0) + n
                return {"materials": tot}
            if op == "sources":
                self.asked = list(kw["items"])
                near = [c for c in self.chests if math.hypot(c[0] - kw["x"], c[1] - kw["y"]) <= kw["radius"]]
                return {"totals": {i: sum(c[2].get(i, 0) for c in near) for i in kw["items"]}}
            return {}

    def words(g):
        me = SimpleNamespace(g=g, runner=SimpleNamespace(roletags=RoleTags()), log=lambda *_: None)
        return _a.run(Actor._malls_words(me))

    chests = [(304.5, 2.5, {"iron-gear-wheel": 100, "inserter": 12}, None), (306.5, 2.5, {}, "stone-furnace"),
              (20.5, 0.5, {"iron-plate": 50}, None)]
    g = G([{"text": "serf:mall main\nmall", "x": 300.0, "y": 0.0}], chests)
    text = words(g)
    check("mall planner text: where the mall is ([gps] of its tag), what it holds and makes, any distance away",
          "[gps=300,0]" in text and "100 iron-gear-wheel, 12 inserter" in text and "make stone-furnace" in text
          and '"main mall"' in text and "iron-plate" not in text.split("holds")[1].split("\n")[0], text)
    check("mall planner text: says to take from the mall rather than mine, and to wait there before mining",
          "mine" in text and "wait" in text and "\n- the mall" in text, text)
    plain = G([{"text": "mall", "x": 300.0, "y": 0.0}, {"text": "serf:mallard", "x": 1.0, "y": 1.0}], chests)
    check("mall planner text: no serf:mall tag (a plain mall tag, serf:mallard), no mall lines and no lookups",
          words(plain) == "" and plain.calls == ["tags"], plain.calls)
    two = planner_words([{"x": -600.4, "y": 0.04, "text": "serf:mall", "d": 600, "holds": {}, "makes": []},
                         {"x": "?", "y": 0}])
    check("mall planner text: a mall holding nothing says so; a bad entry is skipped; no exponents or -0 in [gps]",
          "[gps=-600.4,0]" in two and "nothing right now" in two and two.count("\n- the mall") == 1, two)
    check("mall planner text: no malls, no text", planner_words([]) == "")


def test_messaging_far_answer_bounded():
    """A turn answering another player's serf's question may look and send that serf notes; every other tool with an
    effect is refused. Other turns keep every tool."""
    from jev.thinker import TEAM_TOOLS, TOOLS, Request, answer_bound
    far = Request("question", "visitor, bob's serf, asks you: \"gears?\"", None, far="visitor", far_owner="bob")
    own = Request("question", "builder, your fellow serf (same player), asks: \"gears?\"", None)
    order = Request("order", "build smelting", 3)
    names = [t[0] for t in TOOLS + TEAM_TOOLS]
    effects = {"submit_plan", "start_project", "save_lesson", "save_note", "save_design", "say", "message"}
    refused = {n for n in names if (answer_bound(far, n, {"to": "builder", "kind": "note"}) or "").startswith("refused")}
    ok_note = answer_bound(far, "message", {"to": "Visitor", "kind": "note", "text": "40 gears"}) is None
    bad = [answer_bound(far, "message", {"to": "visitor", "kind": k}) for k in ("work", "question")]
    free = all(answer_bound(r, n, {"to": "builder", "kind": "work"}) is None for r in (own, order, None) for n in names)
    check("messaging: answering another player's serf, the planner can only look and send it notes; own turns keep "
          "every tool", refused == effects and ok_note and all(b and b.startswith("refused") for b in bad) and free,
          (sorted(refused), ok_note, bad, free))


def test_messaging_far_answer_not_to_own_namesake():
    """In a turn answering another player's serf, the note to the asker goes to that serf through the mod, even when
    one of this player's serfs has its name as a profile, or the same name in other case (Team.resolve looks at this
    player's serfs first). Outside such a turn a name still finds this player's serf as before."""
    import asyncio as _a
    from types import SimpleNamespace
    from jev.thinker import Request, answer_bound

    async def run():
        team, miner, builder, reads = _messaging_team()
        team.set_messaging("anyone")
        miner.mod_features = {"message"}
        builder.profile = SimpleNamespace(name="visitor", summary="a namesake")
        out = []
        for far, owner in (("visitor", "bob"), ("Builder", "bob")):
            req = Request("question", f"{far}, {owner}'s serf, asks you: \"gears?\"", None, far=far, far_owner=owner)
            miner.thinker = SimpleNamespace(current=req, ask=lambda r: None)
            args = {"to": far, "kind": "note", "text": "40 gears"}
            ok = answer_bound(req, "message", args) is None
            n = len(miner.g.calls)
            got = await team.message(miner, args["to"], args["kind"], args["text"])
            out.append(ok and got.startswith(f"sent to {far}, {owner}'s serf") and not builder.inbox
                       and miner.g.calls[n:] == [("message", {"agent": "miner", "to": far, "kind": "note",
                                                              "text": "40 gears"})])
        miner.thinker = SimpleNamespace(current=Request("order", "build smelting", 3), ask=lambda r: None)
        own = await team.message(miner, "visitor", "note", "iron is low")
        out.append(own == "told builder" and [x[1:] for x in builder.inbox] == [("miner", "iron is low")])
        team.set_messaging("own")
        return out
    got = _a.run(run())
    check("messaging: answering another player's serf, the note goes to the asker, never to this player's serf with "
          "its name or profile; other turns still reach that serf", all(got), got)


def test_messaging_far_question_not_folded():
    """Another player's serf's question gets a turn of its own: it isn't folded into the player's own question (or
    the reverse), since its turn is bounded and the player's mustn't run under its text."""
    import asyncio
    import tempfile
    from jev.thinker import Request, Thinker

    async def on_plan(plan, req):
        pass

    async def run():
        th = Thinker("serf", {}, on_plan, Path(tempfile.mkdtemp()))
        turns = []

        async def turn(prompt, req):
            turns.append((prompt, req.far))
        th._turn = turn
        th.ask(Request("question", "alex asked in chat: what's up?", None))
        th.ask(Request("question", "visitor asks: gears?", None, far="visitor", far_owner="bob"))
        th.ask(Request("question", "alex asked in chat: and now?", None))
        task = asyncio.create_task(th._loop())
        for _ in range(20):
            await asyncio.sleep(0.002)
        task.cancel()
        return turns
    got = asyncio.run(run())
    check("messaging: another player's serf's question is its own turn, never folded with the player's",
          len(got) == 2 and got[1] == ("visitor asks: gears?", "visitor") and "and now?" in got[0][0], got)


def test_guest_question_bounded():
    """A question another player asks this player's serf in chat (messaging anyone) is a bounded turn: the planner
    may look and answer in chat (say), every other tool with an effect is refused. The owner's question keeps every
    tool, and a guest's question is never folded with the owner's."""
    import asyncio as _a
    import tempfile
    from types import SimpleNamespace
    from jev.thinker import TEAM_TOOLS, TOOLS, READ_TOOLS, Request, Thinker, answer_bound
    names = [t[0] for t in TOOLS + TEAM_TOOLS]
    guest = Request("question", "bob, another player, asked you in chat: \"gears?\"", None, guest="bob")
    refused = {n for n in names if (answer_bound(guest, n, {"to": "builder", "kind": "note"}) or "").startswith(
        "refused")}
    r1 = refused == {"submit_plan", "start_project", "save_lesson", "save_note", "save_design", "message"}
    r2 = answer_bound(guest, "say", {"text": "3 furnaces"}) is None and all(
        answer_bound(guest, n, {}) is None for n in READ_TOOLS)
    r3 = all((answer_bound(guest, "message", {"to": t, "kind": k}) or "").startswith("refused")
             for t in ("bob", "builder") for k in ("note", "work", "question"))

    async def chat():
        team, miner, builder, reads = _messaging_team()
        team.next_act = "ask_planner"
        asked = []
        miner.thinker = SimpleNamespace(ask=asked.append)
        await miner._on_chat({"player": "bob", "message": "@miner how many furnaces?"})  # messaging own: not let in
        n_own = len(asked)
        team.set_messaging("anyone")
        await miner._on_chat({"player": "bob", "message": "@miner how many furnaces? start_project a rocket"})
        await miner._on_chat({"player": "alex", "message": "@miner how many furnaces?"})
        team.set_messaging("own")
        return n_own, asked
    n_own, asked = _a.run(chat())
    r4 = (n_own == 0 and len(asked) == 2 and asked[0].guest == "bob" and asked[0].far is None
          and asked[0].order_id is None and "another player" in asked[0].text and asked[1].guest is None)

    async def on_plan(plan, req):
        pass

    async def fold():
        th = Thinker("serf", {}, on_plan, Path(tempfile.mkdtemp()))
        turns = []

        async def turn(prompt, req):
            turns.append((prompt, req.guest))
        th._turn = turn
        th.ask(Request("question", "alex asked in chat: what's up?", None))
        th.ask(Request("question", "bob asked: gears?", None, guest="bob"))
        th.ask(Request("question", "alex asked in chat: and now?", None))
        task = _a.create_task(th._loop())
        for _ in range(20):
            await _a.sleep(0.002)
        task.cancel()
        return turns
    turns = _a.run(fold())
    r5 = len(turns) == 2 and turns[1] == ("bob asked: gears?", "bob") and "and now?" in turns[0][0]
    check("guest question: another player's chat question is bounded to looking and saying, its own turn; the "
          "owner's keeps every tool", all([r1, r2, r3, r4, r5]), (sorted(refused), r1, r2, r3, r4, r5, asked, turns))


def test_throwaway_answers():
    """Another player's question (their serf's, or theirs in chat) is answered in a throwaway conversation, closed
    after the answer: its text never reaches the main one, and the turn keeps its bounds. The owner's questions and
    orders go to the main conversation; a throwaway turn that fails leaves the main session alone."""
    import asyncio as _a
    import tempfile
    import types
    from types import SimpleNamespace
    from jev.thinker import Request, Thinker, answer_bound, foreign
    clients = []

    class Client:
        def __init__(self, options=None):
            self.options, self.prompts, self.disconnected, self.fail = options, [], False, False
            clients.append(self)

        async def connect(self):
            pass

        async def disconnect(self):
            self.disconnected = True

        async def query(self, prompt):
            if "BREAK" in prompt:
                raise RuntimeError("the CLI died")
            self.prompts.append(prompt)
            seen.append((self, th.current, answer_bound(th.current, "submit_plan", {})))

        async def receive_response(self):
            return
            yield

        async def interrupt(self):
            pass

    sdk = types.ModuleType("claude_agent_sdk")
    sdk.ClaudeSDKClient = Client
    sdk.AssistantMessage = type("AssistantMessage", (), {})
    sdk.ResultMessage = type("ResultMessage", (), {})
    sdk.TextBlock = type("TextBlock", (), {})
    real = sys.modules.get("claude_agent_sdk")
    seen, answers, restarts = [], [], []

    async def on_plan(plan, req):
        answers.append((req, plan))

    th = Thinker("serf", {}, on_plan, Path(tempfile.mkdtemp()))

    async def run():
        th._options = SimpleNamespace(model="claude-opus-5-5", effort=None, system_prompt="x")
        th.client = Client()

        async def restart():
            restarts.append(1)
        th._restart = restart
        th.ask(Request("question", "alexserf asks: gears? MARK-far", None, far="alexserf", far_owner="alex"))
        th.ask(Request("question", "alex asked in chat: furnaces? MARK-guest", None, guest="alex"))
        th.ask(Request("question", "sam asked in chat: what's up?", None))
        th.ask(Request("order", "ORDER-7: build smelting", 7))
        th.ask(Request("question", "bob asked in chat: BREAK MARK-guest", None, guest="bob"))
        task = _a.create_task(th._loop())
        for _ in range(100):
            await _a.sleep(0.005)
            if th.queue.empty() and not th.busy:
                break
        task.cancel()
        try:
            await task
        except BaseException:  # noqa: BLE001
            pass
    sys.modules["claude_agent_sdk"] = sdk
    try:
        _a.run(run())
    finally:
        if real is not None:
            sys.modules["claude_agent_sdk"] = real
        else:
            sys.modules.pop("claude_agent_sdk", None)
    main, asides = clients[0], clients[1:]
    r1 = not any("MARK" in p for p in main.prompts) and any("ORDER-7" in p for p in main.prompts) and any(
        "what's up" in p for p in main.prompts)
    r2 = len(asides) == 3 and all(c.disconnected for c in asides) and [len(c.prompts) for c in asides] == [1, 1, 0]
    r3 = all((c is main) != foreign(req) for c, req, _ in seen) and all(
        (out or "").startswith("refused") == foreign(req) for _, req, out in seen)
    r4 = not restarts and not main.disconnected and any(
        req.guest == "bob" and plan.get("no_plan") and plan.get("error") for req, plan in answers)
    r5 = (th._aside_client is None and asides[0].options is not th._options
          and asides[0].options.model == "claude-opus-5-5")
    check("throwaway answers: another player's question goes to a throwaway conversation, closed after it and bounded; "
          "the owner's questions and orders go to the main one", all([r1, r2, r3, r4, r5]),
          (r1, r2, r3, r4, r5, main.prompts, [c.prompts for c in asides], restarts))


class _BeltWorld:
    """A small fake game for hand-grabbing off belts: the mod's grab op (the nearest belt carrying the item within 64
    tiles of x,y or of the serf, everything in reach, at most 30 s a call), belts that refill on the fake clock, no
    chests. Every op is recorded, so a test can see it only ever grabbed."""
    name, surface = "serf", "nauvis"

    def __init__(self, clock, belts):
        self.clock, self.last, self.belts = clock, clock[0], [dict(b) for b in belts]
        self.inv, self.pos, self.ops, self.grabs, self.said = {}, [0.0, 0.0], [], [], []

    def sync(self):
        dt, self.last = self.clock[0] - self.last, self.clock[0]
        for b in self.belts:
            b["stock"] += b.get("rate", 0) * dt

    async def me(self):
        self.sync()
        return {"position": list(self.pos), "inventory": dict(self.inv), "surface": "nauvis"}

    async def run(self, a, timeout=None, **_):
        self.sync()
        self.ops.append(a.get("op"))
        if a.get("op") != "grab":
            return {"ok": False, "msg": "can't"}
        item, want = a["item"], int(a.get("count") or 50)
        c = (a["x"], a["y"]) if a.get("x") is not None else tuple(self.pos)
        near = [b for b in self.belts if b["item"] == item and int(b["stock"]) > 0
                and math.hypot(b["x"] - c[0], b["y"] - c[1]) <= 64]
        self.grabs.append(c)
        if not near:
            return {"ok": False, "msg": f"no belt within 64 tiles carries {item}"}
        b = min(near, key=lambda b: math.hypot(b["x"] - self.pos[0], b["y"] - self.pos[1]))
        self.pos = [b["x"], b["y"]]
        got, t0 = 0, self.clock[0]
        while True:
            self.sync()
            n = min(int(b["stock"]), want - got)
            b["stock"] -= n
            got += n
            if got >= want or self.clock[0] - t0 >= 30:
                break
            self.clock[0] += 1
        self.inv[item] = self.inv.get(item, 0) + got
        return {"ok": True, "msg": f"grabbed {got} {item} off belts", "got": got} if got else \
            {"ok": False, "msg": "nothing to grab within reach"}

    async def call(self, op, **kw):
        return {}

    async def act(self, acts, **_):
        return []

    async def say(self, text):
        self.said.append(text)


def test_grab_reach():
    """Hand-grabbing for an item (stage 4, a player: "raise the radius to 128 for hand grabbing, and give it 2 mins of
    grab time"): a belt up to 128 tiles off in any direction is found by searching around a ring of points (the mod
    searches 64 around each), one past that is left alone, a slow belt is grabbed from for about 2 minutes in all,
    it stops as soon as it has enough, and the only op it sends is grab."""
    import asyncio as _a
    import time as _t
    from jev import steps as st

    def run(belts, want):
        clock = [7000.0]
        real = (_t.time, _t.monotonic, _a.sleep)

        async def sleep(d, result=None):
            clock[0] += float(d)
            await real[2](0)
        _t.time = _t.monotonic = lambda: clock[0]
        _a.sleep = sleep
        try:
            w = _BeltWorld(clock, belts)
            r = _a.run(st.Runner(w).grab_belts("iron-plate", want))
            return r, w, clock[0] - 7000.0
        finally:
            _t.time, _t.monotonic, _a.sleep = real

    far = [run([{"x": x, "y": y, "item": "iron-plate", "stock": 60}], 50)
           for x, y in ((100.5, 0.5), (-0.5, -120.5), (88.5, 88.5), (-90.5, 85.5))]
    check("grab reach: a belt up to 128 tiles off in any direction is found and grabbed from",
          all(r.get("ok") and w.inv.get("iron-plate") == 50 for r, w, _ in far), [(r, w.grabs) for r, w, _ in far])
    centres = far[0][1].grabs
    check("grab reach: it searches around the serf and a ring of 16 points 63.5 tiles out, so no circle of 64 reaches "
          "past 128", len(centres) >= 2 and centres[0] == (0.0, 0.0)
          and all(abs(math.hypot(x, y) - 63.5) < 0.2 and math.hypot(x, y) + 64 <= st.GRAB_REACH
                  for x, y in centres[1:]), centres)
    r, w, secs = run([{"x": 200.5, "y": 0.5, "item": "iron-plate", "stock": 60}], 50)
    check("grab reach: a belt 200 tiles off is left alone: nothing grabbed, one search round, no waiting",
          not r.get("ok") and not w.inv and len(w.grabs) == 17 and secs == 0 and "128" in r.get("msg", ""),
          (r, w.grabs, secs))
    # (eval-fix, stage 4: the first ring sat 74 tiles out and took from a belt 137.5 tiles off.) Just past 128, in
    # line with a ring point (straight out, diagonal) or between two: left alone.
    past = [run([{"x": x, "y": y, "item": "iron-plate", "stock": 60}], 50)
            for x, y in ((128.5, 0.5), (130.5, 0.5), (135.5, 0.5), (137.5, 0.5), (91.5, 91.5), (-0.5, -129.5),
                         (119.5, 48.5))]
    check("grab reach: a belt just past 128 tiles (128.5 to 137.5, any direction) is left alone",
          all(not r.get("ok") and not w.inv.get("iron-plate") for r, w, _ in past),
          [(r, w.inv) for r, w, _ in past])
    r, w, secs = run([{"x": 20.5, "y": 0.5, "item": "iron-plate", "stock": 5, "rate": 0.5}], 100)
    check("grab reach: a slow belt is grabbed from for about 2 minutes in all, then it stops with what it got",
          r.get("ok") and 55 <= w.inv.get("iron-plate", 0) <= 75 and 110 <= secs <= 150, (r, w.inv, secs))
    r, w, secs = run([{"x": 20.5, "y": 0.5, "item": "iron-plate", "stock": 200}], 30)
    check("grab reach: with enough on the belt it stops at once (one grab)",
          r.get("ok") and w.inv.get("iron-plate") == 30 and len(w.grabs) == 1 and secs == 0, (r, w.grabs, secs))
    r, w, secs = run([{"x": 20.5, "y": 0.5, "item": "iron-plate", "stock": 30}], 100)
    check("grab reach: a belt that runs dry is waited on briefly (20 s), not for the whole 2 minutes",
          r.get("ok") and w.inv.get("iron-plate") == 30 and secs <= 60, (r, w.inv, secs))
    allops = [op for _, w, _ in far for op in w.ops]
    check("grab reach: it only grabs (never mines, rotates, places or removes anything)",
          set(allops) == {"grab"}, allops)


class _LookWorld(_BeltWorld):
    """_BeltWorld with a mod whose ping lists `features`; with "belt_search" it answers that op like the mod (items on
    belts within radius of x,y: count, nearest belt, distance), otherwise it refuses it as an unknown op."""
    def __init__(self, clock, belts, features=("message", "belt_search")):
        super().__init__(clock, belts)
        self.features, self.calls = list(features), []

    async def call(self, op, **kw):
        self.calls.append((op, kw))
        if op == "ping":
            return {"version": "0.4.3", "features": self.features}
        if op != "belt_search":
            return {}
        if "belt_search" not in self.features:
            raise RuntimeError("control.lua: unknown op belt_search")
        cx, cy, r = float(kw["x"]), float(kw["y"]), min(float(kw.get("radius") or 128), 128.0)
        out = {}
        for b in self.belts:
            d = math.hypot(b["x"] - cx, b["y"] - cy)
            if int(b["stock"]) < 1 or d > r or (kw.get("items") and b["item"] not in kw["items"]):
                continue
            e = out.setdefault(b["item"], {"n": 0, "at": [b["x"], b["y"]], "d": d})
            e["n"] += int(b["stock"])
            if d < e["d"]:
                e["at"], e["d"] = [b["x"], b["y"]], d
        return {"items": out}


def test_belt_search():
    """Stage 7 (#896): with a mod whose ping lists belt_search, one lookup (remembered about a minute, for every item)
    says where belts carry what, and the serf grabs only there; with no belt carrying an item it sends no grab at all.
    On an older mod the ring of grab calls is kept for the item wanted, an ingredient is looked for around the serf
    only, and "no belt carries it here" is remembered for a minute."""
    import asyncio as _a
    import time as _t
    from jev import steps as st

    def run(world, fn):
        clock = world.clock
        real = (_t.time, _t.monotonic, _a.sleep)

        async def sleep(d, result=None):
            clock[0] += float(d)
            await real[2](0)
        _t.time = _t.monotonic = lambda: clock[0]
        _a.sleep = sleep
        try:
            rn = st.Runner(world)
            return _a.run(fn(rn)), rn
        finally:
            _t.time, _t.monotonic, _a.sleep = real

    def looks(w):
        return sum(1 for op, _ in w.calls if op == "belt_search")

    async def three(rn):
        return [await rn.grab_belts(i, 5) for i in ("iron-plate", "copper-plate", "iron-gear-wheel")]
    w = _LookWorld([5000.0], [])
    rs, _ = run(w, three)
    check("belt search: three items with no belt carrying them: one lookup, no grab call at all",
          looks(w) == 1 and not w.grabs and all(not r.get("ok") and "128" in r["msg"] for r in rs), (w.calls, w.grabs))

    w = _LookWorld([5000.0], [{"x": 100.5, "y": 0.5, "item": "iron-plate", "stock": 60},
                              {"x": 30.5, "y": 0.5, "item": "copper-plate", "stock": 60}])
    (r, rn) = run(w, lambda rn: rn.grab_belts("iron-plate", 50))
    c = w.grabs[0] if w.grabs else (0, 0)
    check("belt search: a belt 100 tiles off is reached with one lookup and one grab, around a point no more than "
          "63.5 tiles out that the belt is within 64 of", r.get("ok") and w.inv.get("iron-plate") == 50
          and looks(w) == 1 and len(w.grabs) == 1 and math.hypot(*c) <= st.GRAB_RING + 0.1
          and math.hypot(100.5 - c[0], 0.5 - c[1]) <= 64, (r, w.grabs, w.calls))

    w = _LookWorld([5000.0], [{"x": 200.5, "y": 0.5, "item": "iron-plate", "stock": 60},
                              {"x": 128.2, "y": 0.5, "item": "iron-plate", "stock": 60}])
    r, _ = run(w, lambda rn: rn.grab_belts("iron-plate", 50))
    check("belt search: belts past 127.5 tiles are left alone (asked within 127.5, no grab sent)",
          not r.get("ok") and not w.grabs and not w.inv
          and all(kw.get("radius") == st.BELT_LOOK_RADIUS for op, kw in w.calls if op == "belt_search"), (r, w.calls))

    w = _LookWorld([5000.0], [])

    async def later(rn):
        await rn.grab_belts("iron-plate", 5)
        w.clock[0] += st.BELT_LOOK_SECS + 1
        await rn.grab_belts("iron-plate", 5)
    run(w, later)
    check("belt search: the lookup is asked again once a minute has passed", looks(w) == 2, w.calls)

    # an older mod: no belt_search, so grab calls; the wanted item gets the ring, an ingredient only the serf's spot
    w = _LookWorld([5000.0], [], features=("message",))

    async def old(rn):
        await rn.grab_belts("inserter", 1)
        await rn.grab_belts("inserter", 1)
        await rn.grab_belts("iron-plate", 2, far=False)
        await rn.grab_belts("iron-plate", 2, far=False)
        await rn.grab_belts("copper-plate", 2, far=False)
        await rn.grab_belts("copper-plate", 2, far=True)
    run(w, old)
    check("belt search, older mod: ring for the wanted item (17 grabs), 1 grab for an ingredient, none again within "
          "a minute, and a far search after a near one still searches the ring",
          len(w.grabs) == 17 + 1 + 1 + 17 and looks(w) == 0, (len(w.grabs), w.calls))

    # a ping that lists belt_search but a mod that refuses it: falls back to the grab search and stops asking
    w = _LookWorld([5000.0], [{"x": 100.5, "y": 0.5, "item": "iron-plate", "stock": 60}])
    w.features = ["message", "belt_search"]
    real_call = w.call

    async def refusing(op, **kw):
        if op == "belt_search":
            w.calls.append((op, kw))
            raise RuntimeError("control.lua: unknown op belt_search")
        return await real_call(op, **kw)
    w.call = refusing
    r, rn = run(w, lambda rn: rn.grab_belts("iron-plate", 50))
    check("belt search: a mod that refuses the op is searched with grab instead, and not asked again",
          r.get("ok") and w.inv.get("iron-plate") == 50 and "belt_search" not in rn.mod_features, (r, w.calls))


def test_planner_prefers_belts():
    """The planner's instructions say to take items off belts (the serf grabs them by hand) rather than mine ore for
    them, and that the belts stay as they are."""
    import re
    import tempfile
    from jev.thinker import Thinker

    async def on_plan(plan, req):
        pass
    text = Thinker("serf", {}, on_plan, Path(tempfile.mkdtemp()))._system_prompt()
    hit = [x for x in re.split(r"(?<=[.!?])\s+", text)
           if "belt" in x and re.search(r"rather than mining", x) and "never changing the belts" in x]
    check("planner: one sentence says to take items off belts rather than mine ore, without changing the belts",
          len(hit) == 1, hit)


class _ZoneGame:
    """Answers the mod's zone op (40 marked things, 8 ghost positions per box at most), network, self."""
    name = "serf"

    def __init__(self, marked=(), ghosts=(), pos=(0.0, 0.0)):
        self.marked, self.ghosts, self.pos, self.zones = list(marked), list(ghosts), pos, 0

    async def me(self):
        return {"position": list(self.pos)}

    async def call(self, op, timeout=30, **kw):
        if op == "self":
            return {"position": list(self.pos)}
        if op == "network":
            return {"networks": [], "ghosts": len(self.ghosts), "marked_for_deconstruction": len(self.marked)}
        if op == "zone":
            self.zones += 1
            x1, x2 = sorted((kw["x1"], kw["x2"]))
            y1, y2 = sorted((kw["y1"], kw["y2"]))
            inb = lambda p: x1 <= p[1] <= x2 and y1 <= p[2] <= y2  # noqa: E731
            m, g = [t for t in self.marked if inb(t)], [t for t in self.ghosts if inb(t)]
            by = {}
            for t in g:
                by[t[0]] = by.get(t[0], 0) + 1
            return {"ghosts": len(g), "by_name": by,
                    "ghost_at": [[t[1], t[2]] for t in g[:8]],
                    "blockers": [{"name": t[0], "p": [t[1], t[2]]} for t in m[:40]]}
        return {}


def test_marked_tool():
    """The planner tool `marked` says where things marked for removal are: every one past the 40 a zone lookup lists,
    each once, in groups with how many, only marked things; around the serf with no spot. what=ghosts does the same
    for ghosts, with their exact count."""
    import asyncio
    import re
    from jev.actor import Actor, cluster_points, sweep_zone

    def tool(g, args):
        async def run():
            a = Actor(g, None, Path(_tempfile.mkdtemp()), "serf", think=False)
            return await a._thinker_tools()["marked"](args)
        return asyncio.run(run())

    def pts(text):
        return re.findall(r"\[gps=(-?[\d.]+),(-?[\d.]+)\]", text)
    block = [("stone-furnace", x + 0.5, y + 0.5) for x in range(10, 13) for y in range(20, 45)]  # 75: two lookups' worth
    far = [("wooden-chest", 300.5, 300.5)]
    g = _ZoneGame(block + far, pos=(0, 0))
    out = tool(g, {"x": 11, "y": 32, "radius": 30})
    listed = pts(out)  # the spot asked about, the group's centre, then each thing
    want = {(f"{x:g}", f"{y:g}") for _, x, y in block}
    check("marked tool: 75 marked things past the 40 one lookup lists, each listed once, in one group",
          out.startswith("75 marked for removal") and len(listed) == 2 + 75 and want <= set(listed)
          and "1 group " in out and "wooden-chest" not in out and ("300.5", "300.5") not in listed, out[:400])
    check("marked tool: says how many the planet has when more are further out", "76 on this planet" in out, out[:300])
    out = tool(_ZoneGame(block, pos=(15, 25)), {})
    check("marked tool: with no spot it looks around the serf", "of you at [gps=15,25]" in out
          and out.startswith("75 marked"), out[:200])
    out = tool(_ZoneGame(block), {"x": -200, "y": -200, "radius": 20})
    check("marked tool: nothing there says so", out.startswith("nothing marked for removal"), out[:200])
    gh = [("assembling-machine-1", 40.5 + i % 5, 40.5 + i // 5) for i in range(20)]
    out = tool(_ZoneGame(block, gh), {"x": 40, "y": 40, "radius": 20, "what": "ghosts"})
    check("marked tool: what=ghosts finds every ghost by position (past the 8 one lookup lists), and no marked thing",
          out.startswith("20 ghosts") and len(pts(out)) == 2 + 20
          and {(f"{x:g}", f"{y:g}") for _, x, y in gh} <= set(pts(out)) and "stone-furnace" not in out, out[:400])

    # a lookup budget that runs out says "at least", never a wrong exact count
    many = [("stone-furnace", x + 0.5, y + 0.5) for x in range(0, 30) for y in range(0, 30)]  # 900 in one block
    sw = asyncio.run(sweep_zone(_ZoneGame(many).call, (-5, -5, 35, 35), "removal", max_calls=5))
    check("marked sweep: out of lookups, the total is unknown and the boxes left are named",
          sw["total"] is None and sw["full"] and sw["calls"] == 5, (sw["total"], sw["calls"], len(sw["full"])))
    groups = cluster_points([("a", 0.5, 0.5), ("a", 5.5, 0.5), ("b", 100.5, 100.5)])
    check("marked groups: near things share a group, far ones get their own, biggest first",
          [c["n"] for c in groups] == [2, 1] and groups[0]["at"] == (3.0, 0.5), groups)


class _PickGame(_ZoneGame):
    """_ZoneGame plus the mod's positional mine (by name, refused for a building a player built unless force_pickup)
    and a pocket. `unmarked` are things nobody marked; `refuse` names marked things the game won't let go of."""

    def __init__(self, marked=(), unmarked=(), contents=None, refuse=(), room=10_000, pos=(0.0, 0.0)):
        super().__init__(marked, pos=pos)
        self.unmarked, self.contents, self.refuse, self.room = list(unmarked), dict(contents or {}), set(refuse), room
        self.inv, self.mines = {}, []

    async def me(self):
        return {"position": list(self.pos), "inventory": dict(self.inv)}

    async def run(self, a, timeout=None, **_):
        if a.get("op") != "mine":
            return {"ok": True, "msg": "ok"}
        self.mines.append(dict(a))
        at = lambda t: abs(t[1] - a["x"]) <= 0.8 and abs(t[2] - a["y"]) <= 0.8 and t[0] == a.get("name")  # noqa: E731
        hit = [t for t in self.marked if at(t)] or [t for t in self.unmarked if at(t)]
        if not hit:
            return {"ok": False, "msg": f"nothing minable at {a['x']},{a['y']}"}
        t = hit[0]
        if not a.get("force_pickup"):
            return {"ok": False, "msg": f"{t[0]} was built by sam; only pick it up if a human asked you to"}
        if t[0] in self.refuse:
            return {"ok": False, "msg": f"can't mine {t[0]}"}
        if sum(self.inv.values()) >= self.room:
            return {"ok": False, "msg": "inventory full"}
        (self.marked if t in self.marked else self.unmarked).remove(t)
        self.pos = (t[1], t[2])
        for k, n in {t[0]: 1, **self.contents.get(t[0], {})}.items():
            self.inv[k] = self.inv.get(k, 0) + n
        return {"ok": True, "msg": f"mined 1 {t[0]}"}


def test_pick_marked_step():
    """The plan step pick_marked takes every marked thing in the area (past the 40 one zone lookup lists), contents
    included, never an unmarked neighbour or a marked thing outside; with nothing marked it takes nothing and says
    so; a thing the game won't give up is reported, and a full pocket stops it and says what to do."""
    import asyncio
    from jev.lint import lint
    from jev.library import OPS
    from jev.steps import Runner, describe
    from jev.world import World

    block = [("stone-furnace", x + 0.5, y + 0.5) for x in range(10, 13) for y in range(20, 45)]  # 75 marked
    mine = [("stone-furnace", 14.5, y + 0.5) for y in range(28, 34)]  # 6 unmarked beside them
    far = [("wooden-chest", 200.5, 200.5)]
    g = _PickGame(block + far, mine, contents={"stone-furnace": {"iron-plate": 5}})
    r = asyncio.run(Runner(g).run({"do": "pick_marked", "x": 11, "y": 32, "radius": 20}))
    check("pick_marked: all 75 marked furnaces picked up with what they held, past the 40 one lookup lists",
          r.get("ok") and r.get("picked") == 75 and g.inv == {"stone-furnace": 75, "iron-plate": 375}
          and "75 things marked" in r["msg"] and "375 iron-plate" in r["msg"], (r, g.inv))
    check("pick_marked: the unmarked furnaces beside them and the marked chest far off stay",
          len(g.unmarked) == 6 and g.marked == far, (len(g.unmarked), g.marked))
    check("pick_marked: every pick-up is by position and name, with force_pickup (marking it is the go-ahead)",
          all(m.get("name") and m.get("force_pickup") for m in g.mines) and len(g.mines) == 75, len(g.mines))

    g = _PickGame(block, mine)
    r = asyncio.run(Runner(g).run({"do": "pick_marked", "x": -100, "y": -100, "radius": 10}))
    check("pick_marked: nothing marked there takes nothing and says so", "nothing marked" in r.get("msg", "")
          and not g.mines and len(g.marked) == 75, r)

    g = _PickGame([("stone-furnace", 0.5, 0.5), ("cliff", 3.5, 3.5)], refuse={"cliff"})
    r = asyncio.run(Runner(g).run({"do": "pick_marked", "x": 0, "y": 0}))
    check("pick_marked: a marked thing the game won't give up is reported once, the rest is taken",
          not r.get("ok") and r.get("picked") == 1 and "1 failed: cliff" in r["msg"]
          and sum(1 for m in g.mines if m["name"] == "cliff") == 1, r)

    g = _PickGame(block, room=10)
    r = asyncio.run(Runner(g).run({"do": "pick_marked", "x": 11, "y": 32, "radius": 20}))
    check("pick_marked: a full pocket stops it, says how many it took and to put things away",
          not r.get("ok") and r.get("picked") == 10 and "put things away" in r["msg"] and len(g.mines) == 11, r)

    check("pick_marked: described, known to the lesson filter, and lint wants its x and y",
          "marked for removal" in describe({"do": "pick_marked", "x": 1, "y": 2}) and "pick_marked" in OPS
          and not lint([{"do": "pick_marked", "x": 1, "y": 2, "radius": 30}], World({"ents": []}))
          and any("malformed" in p for p in lint([{"do": "pick_marked"}], World({"ents": []}))))


class _FishGame:
    """A game with `fish` fish in water nearby (the mod's mine op name=fish: count = fish to catch, each gives 5
    raw fish; it stops with what it caught when they run out) and `stored` raw fish in a chest (the fetch op)."""
    name, surface = "serf", "nauvis"

    def __init__(self, fish=0, stored=0, inv=None):
        self.fish, self.stored, self.inv, self.ops = fish, stored, dict(inv or {}), []

    async def me(self):
        return {"position": [3.4, -7.6], "inventory": dict(self.inv), "surface": self.surface}

    async def call(self, op, timeout=30, **kw):
        if op == "tags":
            return {"surface": self.surface, "tags": [], "total": 0}
        return {}

    async def run(self, a, timeout=None, **_):
        self.ops.append(dict(a))
        if a.get("op") == "fetch":
            want = int(a.get("count") or 1) - self.inv.get(a.get("item"), 0)
            n = min(max(0, want), self.stored) if a.get("item") == "raw-fish" else 0
            self.stored -= n
            self.inv[a["item"]] = self.inv.get(a["item"], 0) + n
            ok = want <= n
            return {"ok": ok, "msg": "fetched" if ok else f"can't get {a.get('count')} {a.get('item')}"}
        if a.get("op") == "mine" and a.get("name") == "fish":
            n = min(int(a.get("count") or 1), self.fish)
            if n <= 0:
                return {"ok": False, "msg": "nothing minable named fish found near 3.4,-7.6"}
            self.fish -= n
            self.inv["raw-fish"] = self.inv.get("raw-fish", 0) + 5 * n
            return {"ok": True, "msg": f"mined {n} fish" + (", no more fish nearby" if n < int(a["count"]) else "")}
        return {"ok": False, "msg": f"unexpected op {a.get('op')}"}


def test_fish():
    """Raw fish: the fish step catches until the serf carries `count` more (5 per fish, no more fish than needed);
    no fish within reach fails cleanly and says so; too few says how many it caught; mine raw-fish means the same as
    fish; getting raw fish takes storage first and fishes only for the rest; the planner and lint know the step."""
    import asyncio
    from jev.lint import lint
    from jev.library import OPS
    from jev.steps import Runner, describe
    from jev.thinker import SYSTEM
    from jev.world import World

    mines = lambda g: [a for a in g.ops if a.get("op") == "mine"]  # noqa: E731
    g = _FishGame(fish=10, inv={"raw-fish": 3})
    r = asyncio.run(Runner(g).run({"do": "fish", "count": 12}))
    check("fish step: catches until it carries 12 more raw fish, 3 fish for 12", r.get("ok") and g.inv["raw-fish"]
          == 18 and [a["count"] for a in mines(g)] == [3], (r, g.inv, g.ops))
    g = _FishGame(fish=0)
    r = asyncio.run(Runner(g).run({"do": "fish", "count": 20}))
    check("fish step: no fish within reach fails cleanly, saying there are no fish and where it looked",
          not r.get("ok") and r.get("unobtainable") and "no fish within 256 tiles of 3,-8" in r["msg"]
          and "unknown" not in r["msg"], r)
    g = _FishGame(fish=2)
    r = asyncio.run(Runner(g).run({"do": "fish"}))
    check("fish step: too few fish says how many it caught (the default is 20 raw fish)",
          not r.get("ok") and "caught 10 raw fish" in r["msg"] and g.inv["raw-fish"] == 10, r)
    g = _FishGame(fish=10)
    r = asyncio.run(Runner(g).run({"do": "mine", "name": "raw-fish", "count": 7}))
    check("mine raw-fish: by the item, catches fish for 7 raw fish", r.get("ok") and g.inv["raw-fish"] == 10, r)
    g = _FishGame(fish=10, stored=8)
    r = asyncio.run(Runner(g).ensure("raw-fish", 20))
    check("getting raw fish: the 8 in storage first, then 3 fish for the other 12", r.get("ok")
          and g.stored == 0 and [a["count"] for a in mines(g)] == [3] and g.inv["raw-fish"] == 23, (r, g.ops))
    g = _FishGame(fish=10, stored=50)
    r = asyncio.run(Runner(g).ensure("raw-fish", 20))
    check("getting raw fish: enough in storage catches none", r.get("ok") and not mines(g), g.ops)
    check("fish step: described, known to the lesson filter and the planner's step list, and lint takes it",
          "fish" in describe({"do": "fish", "count": 20}) and "fish" in OPS
          and any(ln.strip().startswith("fish count") for ln in SYSTEM.splitlines())
          and not lint([{"do": "fish", "count": 20}], World({"ents": []}))
          and lint([{"do": "fish", "count": 0}], World({"ents": []})))


def test_fishing_order_words():
    """Code reads a fishing order: the raw fish wanted (20 with no number), and None for what isn't one."""
    from jev.fastpaths import fishing_order
    cases = {"@serf catch 10 fish": 10, "@serf go fishing": 20, "@serf get me some fish": 20,
             "serf, catch 35 raw fish please": 35, "@serf fish for 40 raw-fish": 40, "@serf catch ten fish": 10,
             "@serf can you catch a fish": 1, "@serf2 go fishing": 20, "@serf bring me a stack of fish": 100,
             "@serf catch 99999 fish": 500, "@serf we need fish, 30 of them": 30, "@serf do some fishing": 20,
             "@serf fishing time": 20, "@serf reel in 15 fish": 15,
             "@serf build a fish farm": None, "@serf research fish breeding": None, "@serf how many fish do you have?": None,
             "@serf make gears": None, "@serf build 8 furnaces": None, "@serf that's selfish": None,
             "@serf put the fish in the chest at [gps=1,2]": None, "@serf automate fish": None,
             # fishing among other jobs is the planner's (eval-fix): the fast path would fish and drop the rest
             "@serf 1) catch 20 fish 2) build 8 furnaces": None, "@serf go fishing then build 10 drills": None,
             "@serf get me 50 iron plates and some fish": None, "@serf catch 20 fish and build 8 furnaces": None,
             "@serf go fishing before building drills": None,
             # chatter about the catch is still a fishing order
             "@serf catch 20 fish and bring them to me": 20, "@serf go fishing, then come back here": 20,
             "@serf catch 20 fish please, thanks!": 20}
    got = {k: fishing_order(k) for k in cases}
    check("fishing order: code reads the raw fish wanted, 20 by default, and leaves other orders alone",
          got == cases, {k: v for k, v in got.items() if v != cases[k]})


class _FishActorGame(_FishGame):
    """_FishGame for an Actor: chat lines it says, the status line, the insert-into-a-player op."""
    away, empty, you = False, False, None

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.said, self.given = [], []

    async def say(self, text):
        self.said.append(text)

    async def status(self, **kw):
        pass

    async def cancel(self, reason="", job=None):
        pass

    async def run(self, a, timeout=None, **kw):
        if a.get("op") == "insert" and a.get("player"):
            self.given.append((a["player"], a["item"], a["count"]))
            self.inv[a["item"]] = self.inv.get(a["item"], 0) - a["count"]
            return {"ok": True, "msg": "inserted"}
        return await super().run(a, timeout, **kw)


def test_fishing_order():
    """A fishing order from chat runs in code: no planner request, no quick read (jev is None here, so any model call
    would crash), the serf catches the raw fish asked for and says what it caught. "bring me" hands them over; no
    fish says so and the order fails with that reason; a map spot or several jobs aren't the fast path's."""
    import asyncio
    from jev.actor import Actor, Order

    class NoThinker:
        def __init__(self):
            self.asked = []

        def ask(self, req):
            self.asked.append(req)

    def run(g, text, **kw):
        async def go_():
            a = Actor(g, None, Path(_tempfile.mkdtemp()), "serf", think=False)
            a.thinker = NoThinker()
            a.allow_projects = False
            planned = []

            async def no_plan(o, text):
                planned.append(text)
                return False
            a._planned = no_plan
            o = Order(1, text, "alex", "plan", [], **kw)
            ok = await a._do_order(o)
            return a, o, ok, planned
        return asyncio.run(go_())

    g = _FishActorGame(fish=10)
    a, o, ok, planned = run(g, "@serf catch 10 fish")
    mines = [x for x in g.ops if x.get("op") == "mine"]
    check("fishing order: catches 10 raw fish (2 fish) with no planner, and says what it caught",
          ok and g.inv.get("raw-fish") == 10 and [m["count"] for m in mines] == [2] and not planned
          and not a.thinker.asked and any(s.startswith("done: caught 10 raw fish (2 fish)") for s in g.said)
          and any("fishing for 10 raw fish" in s for s in g.said), (ok, g.inv, g.ops, g.said, planned))
    g = _FishActorGame(fish=10)
    a, o, ok, planned = run(g, "@serf go fishing")
    check("fishing order: no number catches the default 20 raw fish", ok and g.inv.get("raw-fish") == 20, g.inv)
    g = _FishActorGame(fish=10)
    a, o, ok, planned = run(g, "@serf bring me 10 fish")
    check("fishing order: 'bring me' hands the catch to the player", ok and g.given == [("alex", "raw-fish", 10)]
          and "handed them to alex" in g.said[-1], (g.given, g.said))
    g = _FishActorGame(fish=0)
    a, o, ok, planned = run(g, "@serf catch 20 fish")
    check("fishing order: no fish within reach fails, says so, and gives that as the reason; no planner",
          not ok and "no fish within 256 tiles" in g.said[-1] and "no fish" in o.fail_reason and not planned,
          (g.said, o.fail_reason, planned))
    g = _FishActorGame(fish=10)
    a, o, ok, planned = run(g, "@serf catch 20 fish and build 8 furnaces", multi=True)
    check("fishing order: among other jobs it's the planner's", planned and not g.ops, (planned, g.ops))
    # eval-fix: with no multi set by the chat reader (--no-think's rules reader rarely sets it), a numbered list or a
    # compound order with fishing in it still goes to the planner: no catch, no "done", no wrong count
    for text in ("@serf 1) catch 20 fish 2) build 8 furnaces", "@serf go fishing then build 10 drills",
                 "@serf get me 50 iron plates and some fish"):
        g = _FishActorGame(fish=10)
        a, o, ok, planned = run(g, text)
        check(f"fishing order: {text!r} with no multi flag is the planner's, not the fast path's",
              planned and not ok and not any(x.get("op") == "mine" for x in g.ops) and not g.inv.get("raw-fish")
              and not any(s.startswith("done: caught") for s in g.said), (planned, ok, g.ops, g.inv, g.said))
    # the actor's own numbered-list check guards the path even if the reader let a numbered order through
    import jev.actor as _actor_mod
    real = _actor_mod.fishing_order
    _actor_mod.fishing_order = lambda t: 20
    try:
        g = _FishActorGame(fish=10)
        a, o, ok, planned = run(g, "@serf 1) catch 20 fish 2) build 8 furnaces")
    finally:
        _actor_mod.fishing_order = real
    check("fishing order: the actor sends a numbered list to the planner before the fishing fast path",
          planned and not any(x.get("op") == "mine" for x in g.ops), (planned, g.ops))


def test_fishing_order_storage_first():
    """An order that only asks for fish ("bring me some fish", "I need 20 fish") takes what storage holds first and
    fishes for the rest; one that says to catch ("catch 10 fish", "go fishing") fishes (review of #13)."""
    import asyncio
    from jev.actor import Actor, Order

    def run(g, text):
        async def go_():
            a = Actor(g, None, Path(_tempfile.mkdtemp()), "serf", think=False)
            a.thinker, a.allow_projects = None, False
            o = Order(1, text, "alex", "plan", [])
            return await a._do_order(o)
        return asyncio.run(go_())

    def mines(g):
        return [x for x in g.ops if x.get("op") == "mine"]
    g = _FishActorGame(fish=10, stored=50)
    ok = run(g, "@serf bring me 10 fish")
    check("fishing order: 'bring me 10 fish' with raw fish in storage takes them from there, catches none, hands "
          "them over", ok and not mines(g) and g.stored == 40 and g.given == [("alex", "raw-fish", 10)]
          and "10 from storage" in g.said[-1], (ok, g.ops, g.stored, g.given, g.said))
    g = _FishActorGame(fish=10, stored=8)
    ok = run(g, "@serf I need 20 fish")
    check("fishing order: 'I need 20 fish' takes the 8 stored, then catches 3 fish for the rest",
          ok and g.stored == 0 and [m["count"] for m in mines(g)] == [3] and g.inv.get("raw-fish") == 23
          and "8 from storage, caught 15" in g.said[-1], (ok, g.ops, g.inv, g.said))
    g = _FishActorGame(fish=10, stored=50)
    ok = run(g, "@serf catch 10 fish")
    check("fishing order: 'catch 10 fish' fishes even with raw fish in storage",
          ok and [m["count"] for m in mines(g)] == [2] and g.stored == 50
          and not any(x.get("op") == "fetch" for x in g.ops), (ok, g.ops))


def test_marked_search_caps():
    """The marked tool looks 128 tiles around the serf with no spot and 256 at most, and pick_marked 128 at most: each
    zone call walks every building in its box in one tick (review of #13)."""
    import asyncio
    from jev.actor import Actor
    from jev.steps import Runner

    def tool(g, args):
        async def run():
            a = Actor(g, None, Path(_tempfile.mkdtemp()), "serf", think=False)
            return await a._thinker_tools()["marked"](args)
        return asyncio.run(run())
    block = [("stone-furnace", 10.5, 20.5)]
    out = tool(_ZoneGame(block, pos=(15, 25)), {})
    check("marked search: with no spot, 128 tiles around the serf", "within 128 tiles of you" in out, out[:200])
    out = tool(_ZoneGame(block), {"x": 11, "y": 21, "radius": 5000})
    check("marked search: a radius past 256 is cut to 256", "within 256 tiles of" in out, out[:200])
    g = _PickGame(block)
    r = asyncio.run(Runner(g).run({"do": "pick_marked", "x": 11, "y": 21, "radius": 5000}))
    check("pick_marked: a radius past 128 is cut to 128", "within 128 tiles of" in r.get("msg", ""), r)


class _DumpWorld:
    """A tiny game for tidy: chests {(x, y): {"room", "items", "refuse"}}, tags, a pocket counted in 100-item slots
    (80 of them). `refuse` is the insert's failure message for that chest (a no-path walk, a filtered chest)."""
    surface = "nauvis"
    name = "serf"

    def __init__(self, chests, tags, inv):
        self.chests = {k: dict({"room": 10000, "items": {}, "refuse": ""}, **v) for k, v in chests.items()}
        self.tags, self.inv, self.said, self.inserts = tags, dict(inv), [], []

    async def me(self):
        used = sum(-(-n // 100) for n in self.inv.values() if n > 0)
        return {"position": [0.0, 0.0], "inventory": dict(self.inv), "surface": "nauvis", "free_slots": 80 - used}

    async def say(self, text):
        self.said.append(text)

    async def scan(self, center=None, radius=24, **_):
        c = center or (0, 0)
        return {"ents": [{"n": "iron-chest", "t": "container", "x": x, "y": y, "free": min(48, v["room"] // 100)}
                         for (x, y), v in self.chests.items() if abs(x - c[0]) <= radius and abs(y - c[1]) <= radius]}

    async def call(self, op, **kw):
        if op == "tags":
            return {"tags": list(self.tags), "total": len(self.tags)}
        return {}

    async def run(self, a, timeout=None, **_):
        if a.get("op") == "insert":
            ch = self.chests.get((a["x"], a["y"]))
            self.inserts.append((a["x"], a["y"]))
            if ch["refuse"]:
                return {"ok": False, "msg": ch["refuse"]}
            n = min(int(a["count"]), self.inv.get(a["item"], 0), ch["room"])
            self.inv[a["item"]] -= n
            ch["room"] -= n
            ch["items"][a["item"]] = ch["items"].get(a["item"], 0) + n
            return {"ok": n > 0, "msg": f"inserted {n}" if n else "full"}
        return {"ok": True, "msg": "ok"}


def test_dump_tidy():
    """serf:dump tags (stage 14): tidy's spares go to the dumps; what was just taken from a mall or dump stays."""
    import asyncio as _a
    from jev.roletags import RoleTags
    from jev.steps import Runner
    dump = {"text": "serf:dump", "x": 300.0, "y": 0.0}

    async def tidy(w, **kw):
        return await Runner(w).tidy(**kw)

    w = _DumpWorld({(304.5, 0.5): {"refuse": "no path to 304.5,0.5"}, (306.5, 0.5): {}, (5.5, 0.5): {}}, [dump],
                   {"iron-plate": 7500})
    _a.run(tidy(w))
    check("dump tidy: a dump it can't walk to isn't called full, its other chests aren't tried, the chest by the "
          "serf takes the spares",
          w.inserts[0] == (304.5, 0.5) and (306.5, 0.5) not in w.inserts and w.chests[(5.5, 0.5)]["items"]
          and "couldn't put spares in the dump" in " ".join(w.said).lower(), (w.inserts, w.said))
    w = _DumpWorld({(304.5, 0.5): {"refuse": "the storage chest at 304.5,0.5 is filtered to coal: ..."},
                    (306.5, 0.5): {}, (5.5, 0.5): {}}, [dump], {"iron-plate": 7500})
    _a.run(tidy(w))
    check("dump tidy: a dump chest filtered to another item refuses it; the next chest in the dump takes it",
          w.chests[(306.5, 0.5)]["items"].get("iron-plate", 0) > 0 and not w.chests[(5.5, 0.5)]["items"]
          and not w.said, (w.chests, w.said))
    w = _DumpWorld({(5.5, 0.5): {}}, [{"text": "serf:dump", "x": 300.0, "y": 0.0, "surface": "vulcanus"},
                                      {"text": "serf:mall", "x": 300.0, "y": 0.0}], {"iron-plate": 7500})
    _a.run(tidy(w))
    check("dump tidy: another planet's dump and a far mall change nothing: the chest by the serf, no words",
          w.chests[(5.5, 0.5)]["items"].get("iron-plate", 0) > 0 and not w.said, (w.chests, w.said))

    # the no-loop guard: what a take or fetch took from a mall or dump chest is remembered, and isn't a spare
    r = Runner(_DumpWorld({}, [], {}))
    r._note_took({"op": "take", "x": 302.5, "y": 0.5}, {"ok": True, "msg": "took 7300 iron-gear-wheel, 20 "
                                                                       "assembling-machine-2 from iron-chest"})
    r._note_took({"op": "fetch", "item": "iron-plate", "count": 500},
                 {"ok": True, "msg": "have 500 iron-plate; took 300 iron-plate from iron-chest at 304.5,2.5, 200 "
                                     "iron-plate from wooden-chest at -50,3"})
    fresh = r._fresh_takes("nauvis", [(300.0, 0.0, 11)])
    check("dump tidy: takes and fetches are remembered by chest; only those inside a dump or mall count",
          fresh == {"iron-gear-wheel": 7300, "assembling-machine-2": 20, "iron-plate": 300}, fresh)
    found = _a.run(RoleTags().dumps(_DumpWorld({}, [dump, {"text": "serf:dumpster", "x": 1, "y": 1},
                                                    {"text": "SERF:DUMP west", "x": -100, "y": 0}], {}),
                                    (0, 0), "nauvis"))
    check("dump tidy: RoleTags.dumps lists serf:dump tags (any case), nearest first; serf:dumpster isn't one",
          [d["text"] for d in found] == ["SERF:DUMP west", "serf:dump"], found)



def test_dump_planner_words():
    """serf:dump tags (stage 14): the order text names each dump at its tag's [gps], says when it's inside a mall, and
    says nothing with no dumps."""
    from jev.roletags import dump_words
    text = dump_words([{"x": 300.0, "y": 0.0, "text": "serf:dump spares here", "d": 300},
                       {"x": -150.4, "y": 2.0, "text": "serf:dump", "d": 150}],
                      [{"x": -140.0, "y": 0.0, "text": "serf:mall"}])
    check("dump planner text: each dump at its tag's [gps], its name, and how to use it",
          "[gps=300,0]" in text and "[gps=-150.4,2]" in text and '"spares here"' in text
          and "put them in the dump" in text, text)
    check("dump planner text: a dump inside a mall says so (an easy mall); one outside doesn't",
          text.count("inside the mall at [gps=-140,0]") == 1
          and "inside the mall" not in text.split("[gps=300,0]")[1].split("\n")[0], text)
    check("dump planner text: no dumps, no text", dump_words([]) == "" and dump_words(None) == "")



class _DumpPlaceWorld(_DumpWorld):
    """_DumpWorld that can place a chest (find_space offers the next free spot beside the serf) and whose scan can
    fail at a dump; `full_inv` refills the pocket between tidies."""

    def __init__(self, *a, scan_fails_at=None, **kw):
        super().__init__(*a, **kw)
        self.placed, self.spot, self.scan_fails_at = [], 0, scan_fails_at

    async def scan(self, center=None, radius=24, **kw):
        if self.scan_fails_at and center and abs(center[0] - self.scan_fails_at[0]) < 1:
            raise TimeoutError("no reply")
        return await super().scan(center, radius, **kw)

    async def call(self, op, **kw):
        if op == "find_space":
            self.spot += 1
            return {"candidates": [{"center": [2.5 + self.spot, 3.5]}]}
        return await super().call(op, **kw)

    async def run(self, a, timeout=None, **_):
        if a.get("op") == "place":
            self.placed.append((a["x"], a["y"]))
            self.chests[(a["x"], a["y"])] = {"room": 100000, "items": {}, "refuse": ""}  # room to reuse
            self.inv["iron-chest"] = self.inv.get("iron-chest", 0) - 1
            return {"ok": True, "msg": "placed"}
        if a.get("op") == "fetch":
            self.inv[a["item"]] = self.inv.get(a["item"], 0) + int(a.get("count") or 1)
            return {"ok": True, "msg": "fetched"}
        return await super().run(a, timeout)


def test_dump_follow_up():
    """Review of #15: tidy reuses the chests it placed inside a mall (before, each tidy there placed another one);
    in the middle of a step it uses a dump only within MIDJOB_DUMP_REACH; "the dump is full" is said once per ten
    minutes, and a dump whose chests couldn't be looked at isn't called full."""
    import asyncio as _a
    from jev.steps import MIDJOB_DUMP_REACH, Runner
    mall = {"text": "serf:mall", "x": 0.0, "y": 0.0}

    w = _DumpPlaceWorld({(10.5, 0.5): {}, (12.5, 0.5): {}}, [mall], {"iron-plate": 7500, "iron-chest": 5})
    r = Runner(w)
    for _ in range(3):
        w.inv["iron-plate"] = w.inv.get("iron-plate", 0) + 7500
        _a.run(r.tidy())
    check("dump follow-up: three tidies beside a mall with no dump place one chest and reuse it; the mall's own "
          "chests stay untouched", len(w.placed) == 1 and not w.chests[(10.5, 0.5)]["items"]
          and not w.chests[(12.5, 0.5)]["items"], (w.placed, w.chests))

    far = {"text": "serf:dump", "x": 300.0, "y": 0.0}
    w = _DumpPlaceWorld({(302.5, 0.5): {}, (5.5, 0.5): {}}, [far], {"iron-plate": 7500})
    _a.run(Runner(w).tidy(reach=MIDJOB_DUMP_REACH))
    check("dump follow-up: in the middle of a step, a dump 300 tiles off is skipped for the chest by the serf, "
          "and nothing is said", (302.5, 0.5) not in w.inserts and w.chests[(5.5, 0.5)]["items"] and not w.said,
          (w.inserts, w.said))
    w = _DumpPlaceWorld({(302.5, 0.5): {}, (5.5, 0.5): {}}, [far], {"iron-plate": 7500})
    _a.run(Runner(w).tidy())
    check("dump follow-up: before an order or while idle, the same dump is used however far",
          w.chests[(302.5, 0.5)]["items"] and not w.chests[(5.5, 0.5)]["items"], w.chests)

    near = {"text": "serf:dump", "x": 30.0, "y": 0.0}
    w = _DumpPlaceWorld({(32.5, 0.5): {"room": 0}, (5.5, 0.5): {}}, [near], {"iron-plate": 7500})
    r = Runner(w)
    for _ in range(2):
        w.inv["iron-plate"] = w.inv.get("iron-plate", 0) + 7500
        _a.run(r.tidy())
    check("dump follow-up: a full dump is said once in two tidies, not every time",
          len(w.said) == 1 and "is full" in w.said[0], w.said)

    w = _DumpPlaceWorld({(32.5, 0.5): {}, (5.5, 0.5): {}}, [near], {"iron-plate": 7500}, scan_fails_at=(30.0, 0.0))
    _a.run(Runner(w).tidy())
    check("dump follow-up: a dump whose chests couldn't be looked at isn't called full",
          w.said and "full" not in w.said[0] and "couldn't look" in w.said[0] and w.chests[(5.5, 0.5)]["items"],
          (w.said, w.chests))

    # the callers in the middle of a step pass the reach: a full pocket on a mine
    class FullPocket(_DumpPlaceWorld):
        async def run(self, a, timeout=None, **_):
            if a.get("op") == "mine":
                return {"ok": False, "msg": "my inventory is full"}
            return await super().run(a, timeout)
    r = Runner(FullPocket({}, [], {}))
    seen = []

    async def rec(**kw):
        seen.append(kw)
        return None
    r.tidy = rec
    _a.run(r._act({"op": "mine", "x": 1, "y": 1}, timeout=60))
    check("dump follow-up: a full pocket mid-step tidies with the mid-step reach",
          seen and seen[0].get("reach") == MIDJOB_DUMP_REACH, seen)


def test_work_loop_survives_game_errors():
    """12-17: the game stopped answering (closed or restarting) while an order ran; the order failed, then the status
    call after it was refused too, and that ended the loop that runs orders. Chat went on, so every later order (and
    every "where's my car") was queued and never ran. The loop must outlive anything one order throws, and the
    status line is cosmetic."""
    import asyncio as _a
    from jev.actor import Actor, Order
    from jev.game import Game
    from jev.rcon import RconError

    class Refused:
        name, surface, away, you = "serf", "nauvis", False, None

        def __init__(self):
            self.refuse = False

        async def me(self):
            return {"position": [0.0, 0.0], "inventory": {}, "surface": "nauvis", "free_slots": 80}

        async def status(self, **kw):
            if self.refuse:
                raise RconError("UDP error: ConnectionRefusedError(61, 'Connection refused')")

        async def say(self, text):
            pass

        async def call(self, op, **kw):
            if self.refuse:
                raise RconError("UDP error: ConnectionRefusedError(61, 'Connection refused')")
            return {}

        async def cancel(self, reason="", job=None):
            pass

    async def go():
        g = Refused()
        a = Actor(g, None, Path(_tempfile.mkdtemp()), "serf", think=False)
        ran = []

        async def do(o):
            ran.append(o.id)
            if o.id == 1:
                g.refuse = True  # the game goes away mid-order
                raise RconError("UDP error: ConnectionRefusedError(61, 'Connection refused')")
            return True
        a._do_order = do
        loop = _a.create_task(a._work_loop())
        a.orders.append(Order(1, "build me a car", "alex", "deliver", []))
        a.wake.set()
        for _ in range(50):
            await _a.sleep(0.05)
            if a.orders[0].status == "failed":
                break
        await _a.sleep(1.2)
        g.refuse = False  # the game is back
        a.orders.append(Order(2, "build me a car", "alex", "deliver", []))
        a.wake.set()
        for _ in range(50):
            await _a.sleep(0.05)
            if a.orders[1].status == "done":
                break
        alive = not loop.done()
        loop.cancel()
        return ran, [o.status for o in a.orders], alive
    ran, statuses, alive = _a.run(go())
    check("work loop: an order that fails because the game went away, and a refused status call after it, leave the "
          "loop running; the next order runs", ran == [1, 2] and statuses == ["failed", "done"] and alive,
          (ran, statuses, alive))

    class RefusingCrew:
        async def call(self, op, timeout=30, **kw):
            raise RconError("UDP error: ConnectionRefusedError(61, 'Connection refused')")
    try:
        _a.run(Game(RefusingCrew(), "serf").status(text=""))
        quiet = True
    except Exception:  # noqa: BLE001
        quiet = False
    check("work loop: the status line over the serf ignores a game that doesn't answer", quiet)


def test_poll_pace():
    """How often the app polls the game (#19: each reply is a UDP send, and Factorio on a Mac dies after about 9,900
    of them in one launch; polling 4 times a second used them up in 1.5 hours with the serfs away). Fast only while a
    step waits on a job's result, every second with a serf here, every 5 s with none here or nobody in the game; a new
    wait polls at once. The Todo-List look rests while the serf is away and slows while it has no orders."""
    import asyncio as _a
    from types import SimpleNamespace
    from jev.game import Game, Hub, poll_pause
    from jev.todo_bridge import TodoBridge

    here, away = Game(None, "here"), Game(None, "away")
    away.away = True
    tiers = [poll_pause(0.25, True, [here]), poll_pause(0.25, False, []), poll_pause(0.25, False, [away]),
             poll_pause(0.25, False, [here, away])]
    here._waiters[1] = None
    tiers.append(poll_pause(0.25, False, [here, away]))
    here._waiters.clear()
    check("poll pace: 5 s with nobody in the game, no serf or all away; 1 s with one here; 0.25 s while a result is "
          "awaited", tiers == [5.0, 5.0, 5.0, 1.0, 0.25], tiers)

    class Crew:
        def __init__(self):
            self.polls, self.ready = 0, []

        async def call(self, op, timeout=30, **kw):
            if op != "poll":
                return {}
            self.polls += 1
            out = {"tick": self.polls, "players": 2, "you": "alex", "client": "p2"}
            if self.ready:
                out["results"] = {"dig": [{"id": j, "ok": True} for j in self.ready]}
                self.ready = []
            return out

    async def hub_run():
        crew = Crew()
        hub = Hub(crew)
        g = hub.view("dig")
        await hub.start()
        await _a.sleep(0.3)
        crew.ready = [7]
        loop = _a.get_running_loop()
        t0 = loop.time()
        r = await g.wait_job(7, timeout=5)
        waited = loop.time() - t0
        await _a.sleep(0.05)
        p0 = crew.polls
        await _a.sleep(2.1)
        idle = crew.polls - p0
        await hub.stop()
        return r.get("ok"), waited, idle

    ok, waited, idle = _a.run(hub_run())
    check("poll pace: a step's wait polls at once (the result comes in well under the 1 s pace), then about one poll "
          "a second while the serf idles", ok is True and waited < 0.5 and 1 <= idle <= 3, (ok, waited, idle))

    async def todo_run(busy, is_away):
        g = SimpleNamespace(empty=False, away=is_away)
        a = SimpleNamespace(g=g, orders=[], _busy=lambda: busy)
        t = TodoBridge(a)
        t.POLL, t.POLL_IDLE = 0.01, 0.05
        n = 0

        async def tick():
            nonlocal n
            n += 1
        t.tick = tick
        task = _a.create_task(t.loop())
        await _a.sleep(0.3)
        task.cancel()
        try:
            await task
        except _a.CancelledError:
            pass
        return n

    busy_n, idle_n, away_n = _a.run(todo_run(True, False)), _a.run(todo_run(False, False)), _a.run(todo_run(False, True))
    check("poll pace: the Todo-List look runs fast with orders, slower without, never while the serf is away",
          busy_n > 2 * idle_n and idle_n >= 3 and away_n == 0, (busy_n, idle_n, away_n))


def test_ctrl_c_quits():
    """Stopping the app (12-17: with the game not answering, Ctrl-C hung and Ctrl-C again did nothing): the stop's
    last call to the game waits briefly, and a second Ctrl-C quits at once."""
    import asyncio as _a
    import signal as _signal
    import subprocess
    import time as _time
    from jev.game import Game

    class Silent:  # a game that never answers
        async def call(self, op, timeout=30, **kw):
            await _a.sleep(timeout)
            raise TimeoutError(op)

    g = Game(Silent(), "dig")
    g.STOP_WAIT = 0.2
    t0 = _time.time()
    _a.run(g.stop())
    check("ctrl-c: a serf's stop waits only briefly on a game that doesn't answer", _time.time() - t0 < 1.0,
          _time.time() - t0)

    script = (
        "import asyncio, sys\n"
        f"sys.path.insert(0, {str(Path(__file__).resolve().parent.parent)!r})\n"
        "from jev.cli import stop_on_signals\n"
        "async def main():\n"
        "    stop = asyncio.Event()\n"
        "    stop_on_signals(stop)\n"
        "    print('ready', flush=True)\n"
        "    await stop.wait()\n"
        "    print('stopping', flush=True)\n"
        "    await asyncio.sleep(60)  # a stop that hangs\n"
        "asyncio.run(main())\n")
    pr = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE, text=True)
    first = pr.stdout.readline().strip()
    pr.send_signal(_signal.SIGINT)
    second = pr.stdout.readline().strip()
    _time.sleep(0.3)
    still = pr.poll() is None
    pr.send_signal(_signal.SIGINT)
    try:
        code = pr.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pr.kill()
        code = None
    rest = pr.stdout.read()
    check("ctrl-c: the first Ctrl-C starts a clean stop, the second quits at once",
          (first, second, still, code) == ("ready", "stopping", True, 130) and "quitting now" in rest,
          (first, second, still, code, rest))


def test_udp_file_replies():
    """Replies as files (#19: on a Mac every UDP send from Factorio leaks, and the game dies at ~9,900 of them).
    Against a stand-in mod on a real localhost socket: an app that finds "file_replies" in the ping asks for files
    (CF1), reads each once all its bytes are there (not while half written), deletes it, and cleans up on close; with
    SERF_FILE_REPLIES=0, or a mod without the feature, the replies stay on UDP."""
    import asyncio as _a
    import json as _json
    import os
    import tempfile
    from jev import udp

    class FakeMod(_a.DatagramProtocol):
        def __init__(self, out, features):
            self.out, self.features, self.udp_sent, self.files = out, features, 0, 0

        def connection_made(self, transport):
            self.t = transport

        def datagram_received(self, data, addr):
            head, _, body = data.partition(b"\n")
            tag, rid, _i, _n = head.decode().split(" ")
            req = _json.loads(body)
            data_ = {"pong": 1, "features": self.features} if req["op"] == "ping" else {"text": "é" * 40000}
            reply = _json.dumps({"ok": True, "data": data_})
            if tag == "CC1":  # in parts of at most 8000 bytes, as the mod sends them (a Mac sends no bigger)
                self.udp_sent += 1
                parts = udp._split(reply, 8000)
                for i, part in enumerate(parts, 1):
                    self.t.sendto(f"CC1 {rid} {i} {len(parts)}\n".encode() + part, addr)
                return
            self.files += 1
            d = Path(self.out, "factorio-serf", "replies", str(addr[1]))
            d.mkdir(parents=True, exist_ok=True)
            raw = f"CF1 {rid} {len(reply.encode())}\n".encode() + reply.encode()
            f = d / f"{rid}.txt"
            f.write_bytes(raw[: len(raw) // 2])  # half written first: the app must wait for the rest
            _a.get_running_loop().call_later(0.1, f.write_bytes, raw)

    async def run(features, flag):
        out = tempfile.mkdtemp()
        os.environ["FACTORIO_SCRIPT_OUTPUT"] = out
        os.environ["SERF_FILE_REPLIES"] = flag
        loop = _a.get_running_loop()
        t, mod = await loop.create_datagram_endpoint(lambda: FakeMod(out, features), local_addr=("127.0.0.1", 0))
        port = t.get_extra_info("sockname")[1]
        crew = udp.UdpCrew(port)
        try:
            await crew.connect()
            files_on = crew.replies is not None
            udp_before = mod.udp_sent
            big = await crew.call("big", timeout=5)
            pings = await _a.gather(*[crew.call("ping", timeout=5) for _ in range(20)])
            left = sorted(p.name for p in crew.replies.glob("*")) if crew.replies else []
            d = crew.replies
            await crew.close()
            gone = d is None or not d.exists()
            return (files_on, mod.udp_sent - udp_before, big["text"] == "é" * 40000,
                    all(p.get("pong") == 1 for p in pings), left, gone)
        finally:
            t.close()
            os.environ.pop("FACTORIO_SCRIPT_OUTPUT", None)
            os.environ.pop("SERF_FILE_REPLIES", None)

    on = _a.run(run(["file_replies"], "1"))
    check("udp file replies: with the feature the app asks for files, and none of 21 replies comes by UDP",
          on[0] is True and on[1] == 0, on[:2])
    check("udp file replies: a big reply (multi-byte, 80 KB) read only once whole; 20 at once all answered",
          on[2] is True and on[3] is True, on[2:4])
    check("udp file replies: read files are deleted, and the folder goes on close", on[4] == [] and on[5] is True,
          on[4:])
    off = _a.run(run(["file_replies"], "0"))
    old = _a.run(run(["small_packets"], "1"))
    check("udp file replies: SERF_FILE_REPLIES=0, or a mod without the feature, keeps UDP replies",
          off[0] is False and off[1] == 21 and off[2] and old[0] is False and old[1] == 21 and old[2],
          (off[:3], old[:3]))


def test_gunner_watch_words():
    """The gunner's lines (stage 15): "set ammo N" and "watch off|on" are read by code; anything else isn't one. With
    several serfs "@gunner ..." reaches the serfs with the gunner profile; they never go on to other players."""
    from jev.actor import parse_watch
    from jev.team import Seat, forwarded, route
    cases = {"@gunner set ammo 20": ("ammo", "20"), "@bob ammo 15": ("ammo", "15"), "@g set ammo to 30 magazines":
             ("ammo", "30"), "@gunner watch off": ("watch", "off"), "@gunner watch on": ("watch", "on"),
             "@gunner watch": ("watch", ""), "@gunner pause turret watch": None, "@gunner turret watch pause":
             ("watch", "off"), "@gunner watch the north wall for biters": None, "@gunner bring 20 ammo": None,
             "@gunner set effort high": None}
    got = {k: parse_watch(k) for k in cases}
    check("gunner words: set ammo N and watch off/on are settings; orders that mention ammo aren't", got == cases, got)
    seats = [Seat("miner"), Seat("bob", profile="gunner"), Seat("builder", touched=900.0)]
    r1 = route("alex", "@gunner set ammo 20", "alex", seats, 1000.0)
    r2 = route("alex", "@serf watch off", "alex", seats, 1000.0)
    r3 = route("alex", "@gunner build a wall", "alex", seats, 1000.0)
    r4 = route("alex", "@miner set ammo 5", "alex", seats, 1000.0)
    check("gunner words: @gunner reaches the gunner-profile serf, @serf every serf, an order to @gunner goes as before",
          r1 == ({"bob"}, "profile") and r2 == ({"miner", "bob", "builder"}, "settings") and r3[1] == "focus"
          and r4 == ({"miner"}, "named"), (r1, r2, r3, r4))
    check("gunner words: @all set ammo / watch off stay the owner's own (never forwarded)",
          forwarded("@all set ammo 20", "alex") is None and forwarded("@all watch off", "alex") is None)


class _TurretGame:
    """A game for the turret watch: the newer mod's turrets op (or none), storage chests, take and insert. As in the
    game, a gun turret has one ammo slot of one stack (100 magazines), so a different kind than it holds won't go in,
    and the replies carry what the mod's do (`taken`, `inserted`)."""
    name, you, surface, away = "gunner", "alex", "nauvis", False

    def __init__(self, turrets, chests, features=("turrets",), ammo_slot=False):
        self.turrets, self.chests, self.features = turrets, chests, features  # [x, y, {ammo}, ghost], {(x, y): {}}
        self.inv, self.said, self.calls, self.acts = {}, [], [], []
        # as in the game: magazines the serf takes go to its gun's ammo slot, which `self` (main inventory only)
        # doesn't report; an insert still draws on them (stage 15's live finding)
        self.ammo_slot, self.ammo = ammo_slot, {}

    async def me(self):
        return {"position": [0.0, 0.0], "inventory": dict(self.inv), "surface": "nauvis"}

    async def say(self, text):
        self.said.append(text)

    async def cancel(self, reason="", job=None):
        pass

    async def scan(self, center=None, radius=24, **_):
        return await self.call("scan")

    async def call(self, op, timeout=30, **kw):
        self.calls.append(op)
        if op == "ping":
            return {"version": "0.4.6", "features": list(self.features)}
        if op == "turrets":
            return {"turrets": [{"p": [x, y], "name": n, "ammo": dict(a), "ghost": g}
                                for x, y, a, g, n in self.turrets]}
        if op == "sources":
            out, tot = {}, {}
            for item in kw.get("items") or []:
                out[item] = [{"p": list(p), "n": c[item]} for p, c in self.chests.items() if c.get(item)]
                tot[item] = sum(s["n"] for s in out[item])
            return {"sources": out, "totals": tot}
        return {}

    async def run(self, a, timeout=None, **_):
        self.acts.append(a)
        if a["op"] == "take":
            c = self.chests[(a["x"], a["y"])]
            n = min(int(a["count"]), c.get(a["item"], 0))
            c[a["item"]] -= n
            held = self.ammo if self.ammo_slot and a["item"].endswith("-magazine") else self.inv
            held[a["item"]] = held.get(a["item"], 0) + n
            return {"ok": n > 0, "msg": f"took {n}", "taken": {a["item"]: n} if n else {}}
        if a["op"] == "insert":
            t = next((t for t in self.turrets if t[0] == a["x"] and t[1] == a["y"]), None)
            if t is None or getattr(self, "unreachable", None) == (a["x"], a["y"]):
                return {"ok": False, "msg": f"no path to {a['x']},{a['y']}"}
            item = a["item"]
            n = min(int(a["count"]), self.inv.get(item, 0) + self.ammo.get(item, 0))
            if n <= 0:
                return {"ok": False, "msg": f"no {item} in inventory"}
            if any(v > 0 and k != item for k, v in t[2].items()):  # the one slot holds another kind
                return {"ok": False, "msg": f"{t[4]} won't accept {item}"}
            n = min(n, 100 - sum(t[2].values()))  # one stack
            if n <= 0:
                return {"ok": False, "msg": f"{t[4]} won't accept {item}"}
            main = min(n, self.inv.get(item, 0))
            self.inv[item] = self.inv.get(item, 0) - main
            self.ammo[item] = self.ammo.get(item, 0) - (n - main)
            t[2][item] = t[2].get(item, 0) + n
            return {"ok": True, "msg": f"inserted {n}", "inserted": n}
        return {"ok": False, "msg": "not here"}


def test_gunner_watch():
    """The turret watch (stage 15): a turret holding a kind of magazine gets that kind; short of ammo, the nearest
    turrets get the threshold first and the shortage is said once; a rebuild order isn't asked twice; rocket turrets
    aren't watched; a serf without the gunner profile answers a gunner line by name and does nothing else."""
    import asyncio as _a
    import tempfile
    from jev import profiles
    from jev.actor import Actor

    def gunner(g):
        a = Actor(g, None, Path(tempfile.mkdtemp()), "gunner", think=False)
        a.set_profile(profiles.load("gunner"))
        return a

    async def run():
        out = []
        pierce, fire = "piercing-rounds-magazine", "firearm-magazine"
        g = _TurretGame([[10.0, 0.0, {pierce: 3}, False, "gun-turret"], [20.0, 0.0, {}, False, "gun-turret"],
                         [30.0, 0.0, {}, False, "rocket-turret"]], {(5.0, 5.0): {pierce: 40, fire: 100}})
        a = gunner(g)
        await a.turret_watch_once()
        t1, t2, rocket = g.turrets
        out.append(t1[2] == {pierce: 20} and t2[2] == {pierce: 20} and rocket[2] == {})
        g = _TurretGame([[10.0, 0.0, {fire: 0}, False, "gun-turret"], [20.0, 0.0, {}, False, "gun-turret"],
                         [-90.0, 0.0, {}, False, "gun-turret"]], {(5.0, 5.0): {fire: 25}})
        a = gunner(g)
        await a.turret_watch_once()
        await a.turret_watch_once()
        loads = [sum(t[2].values()) for t in g.turrets]
        short = [s for s in g.said if "not enough ammo" in s and "[gps=-90,0]" in s]
        out.append(loads == [10, 10, 5] and len(short) == 1)
        g = _TurretGame([[10.0, 0.0, {}, True, "gun-turret"]], {})
        a = gunner(g)
        await a.turret_watch_once()
        a.orders[0].status = "failed"
        await a.turret_watch_once()
        out.append(len(a.orders) == 1 and "[gps=10,0]" in a.orders[0].text and not a.orders[0].points)
        g = _TurretGame([[10.0, 0.0, {}, False, "gun-turret"]], {(5.0, 5.0): {fire: 50}})
        b = Actor(g, None, Path(tempfile.mkdtemp()), "digger", think=False)
        await b._on_chat({"player": "alex", "message": "@digger set ammo 20"})
        await b.turret_watch_once()
        out.append(g.said and "gunner profile" in g.said[-1] and b.turret_ammo == 10 and not g.turrets[0][2])
        return out
    got = _a.run(run())
    check("gunner watch: the turret's own kind of magazine; threshold first when short, said once; one rebuild "
          "order; rocket turrets and non-gunners left alone", all(got), got)


def test_gunner_ammo_slot():
    """Stage 15's live finding: magazines the gunner takes land in its gun's ammo slot, which the mod's `self` op
    (main inventory only) doesn't report. The watch still loads the low turrets with them, takes no more than it
    needs when two chests hold ammo, and a second pass with every turret full takes nothing from storage."""
    import asyncio as _a
    import tempfile
    from jev import profiles
    from jev.actor import Actor

    fire = "firearm-magazine"

    async def run():
        out = []
        g = _TurretGame([[10.0, 0.0, {fire: 2}, False, "gun-turret"], [20.0, 0.0, {}, False, "gun-turret"]],
                        {(5.0, 5.0): {fire: 200}}, ammo_slot=True)
        a = Actor(g, None, Path(tempfile.mkdtemp()), "gunner", think=False)
        a.set_profile(profiles.load("gunner"))
        await a.turret_watch_once()
        loads = [sum(t[2].values()) for t in g.turrets]
        left = g.chests[(5.0, 5.0)][fire]
        await a.turret_watch_once()
        out.append((loads, left, g.chests[(5.0, 5.0)][fire], dict(g.ammo)))
        ok1 = min(loads) >= 10 and g.chests[(5.0, 5.0)][fire] == left and left >= 200 - 38
        g = _TurretGame([[10.0, 0.0, {}, False, "gun-turret"]], {(5.0, 5.0): {fire: 15}, (6.0, 5.0): {fire: 50}},
                        ammo_slot=True)
        a = Actor(g, None, Path(tempfile.mkdtemp()), "gunner", think=False)
        a.set_profile(profiles.load("gunner"))
        await a.turret_watch_once()
        taken = 65 - sum(c[fire] for c in g.chests.values())
        out.append((sum(g.turrets[0][2].values()), taken))
        ok2 = sum(g.turrets[0][2].values()) == 20 and taken == 20
        return ok1 and ok2, out
    ok, got = _a.run(run())
    check("gunner watch: magazines in the gun's ammo slot (not in `self`) still load the turrets; no more taken than "
          "needed from two chests; a pass with all full takes nothing", ok, got)


def test_gunner_one_slot_and_carried():
    """A gun turret has one ammo slot: one holding firearm magazines takes no piercing ones. With none of its own kind
    in storage it keeps what it holds, said once, and nothing is taken; before, every pass took 17 more piercing
    magazines into the gun's ammo slot (which `self` doesn't show) and loaded nothing. What a pass took and didn't
    load (a player's order stopped the round, a turret out of reach) is carried, kept with the state, and loaded
    later instead of taken again. The threshold stops at a turret's one stack."""
    import asyncio as _a
    import tempfile
    from jev import profiles
    from jev.actor import Actor, Order

    fire, pierce = "firearm-magazine", "piercing-rounds-magazine"

    def gunner(g):
        a = Actor(g, None, Path(tempfile.mkdtemp()), "gunner", think=False)
        a.set_profile(profiles.load("gunner"))
        return a

    async def run():
        out = {}
        # 1. firearm in the turret, only piercing in storage: four passes take nothing, one line said
        g = _TurretGame([[10.0, 0.0, {fire: 3}, False, "gun-turret"]], {(5.0, 5.0): {pierce: 200}}, ammo_slot=True)
        a = gunner(g)
        for _ in range(4):
            await a.turret_watch_once()
        kept = [s for s in g.said if fire in s and "one kind" in s]
        out["kept"] = (g.chests[(5.0, 5.0)][pierce], g.turrets[0][2], len(kept), len(g.said),
                       [x["op"] for x in g.acts])
        ok1 = (g.chests[(5.0, 5.0)][pierce] == 200 and g.turrets[0][2] == {fire: 3} and len(kept) == 1
               and len(g.said) == 1 and not g.acts)
        # ... and with firearm back in storage it gets firearm, and the line can come again later
        g.chests[(6.0, 5.0)] = {fire: 30}
        await a.turret_watch_once()
        ok1 = ok1 and g.turrets[0][2] == {fire: 20} and not a._other_kind_said
        # 2. a player's order after the take stops the round; the next pass loads what it carries, takes nothing
        g = _TurretGame([[10.0, 0.0, {}, False, "gun-turret"]], {(5.0, 5.0): {fire: 200}}, ammo_slot=True)
        a = gunner(g)
        orig = g.run

        async def run_then_order(act, **kw):
            r = await orig(act, **kw)
            if act["op"] == "take":
                a.orders.append(Order(99, "build 10 stone furnaces", "alex", "plan", []))
            return r
        g.run = run_then_order
        first = await a.turret_watch_once()
        after1 = g.chests[(5.0, 5.0)][fire]
        a.orders[-1].status = "done"
        g.run = orig
        state = Path(tempfile.mkdtemp()) / "state.json"
        a.state_path = state
        a.save_state()
        b = gunner(g)  # (a restart: the ledger comes back with the state)
        b.state_path = state
        b.load_state()
        second = await b.turret_watch_once()
        out["stopped"] = (first, after1, dict(b.ammo_carried), g.chests[(5.0, 5.0)][fire], g.turrets[0][2], second)
        ok2 = (first["stopped"] and first["loaded"] == 0 and after1 == 180 and g.chests[(5.0, 5.0)][fire] == 180
               and g.turrets[0][2] == {fire: 20} and second["loaded"] == 1 and not b.ammo_carried)
        # 3. a turret it can't reach: taken once, not again every pass
        g = _TurretGame([[10.0, 0.0, {}, False, "gun-turret"]], {(5.0, 5.0): {fire: 200}}, ammo_slot=True)
        g.unreachable = (10.0, 0.0)
        a = gunner(g)
        for _ in range(3):
            await a.turret_watch_once()
        out["unreachable"] = (g.chests[(5.0, 5.0)][fire], dict(a.ammo_carried))
        ok3 = g.chests[(5.0, 5.0)][fire] == 180 and a.ammo_carried == {fire: 20}
        # ... and a ledger that's wrong (the magazines went elsewhere) is put right by the insert's answer
        g.unreachable = None
        g.ammo.clear()
        await a.turret_watch_once()
        await a.turret_watch_once()
        out["corrected"] = (g.chests[(5.0, 5.0)][fire], g.turrets[0][2], dict(a.ammo_carried))
        ok3 = ok3 and g.turrets[0][2] == {fire: 20} and g.chests[(5.0, 5.0)][fire] == 160 and not a.ammo_carried
        # 4. a threshold past one stack is refused, a kept 150 reads as 100, and the top-up stops at 100
        g = _TurretGame([[10.0, 0.0, {}, False, "gun-turret"]], {(5.0, 5.0): {fire: 500}})
        a = gunner(g)
        await a._on_chat({"player": "alex", "message": "@gunner set ammo 150"})
        refused = a.turret_ammo == 10 and "1 to 100" in g.said[-1]
        profiles.set_watch("gunner", ammo=150)
        kept150 = profiles.watch_settings("gunner")["ammo"] == 100
        a.turret_ammo = 80
        await a.turret_watch_once()
        out["cap"] = (refused, kept150, g.turrets[0][2])
        ok4 = refused and kept150 and g.turrets[0][2] == {fire: 100}
        return [ok1, ok2, ok3, ok4], out

    got, detail = _a.run(run())
    check("gunner watch: one kind per turret (kept and said once, nothing taken); what it took and didn't load is "
          "carried, kept with the state and loaded later, never taken again; a wrong count is put right; at most "
          "one stack", all(got), (got, detail))


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
    print(f"\n{'ALL OK' if not FAILS else str(len(FAILS)) + ' FAILED: ' + ', '.join(FAILS)}")
    sys.exit(1 if FAILS else 0)
