"""Serf profiles: a role for a serf, given as instructions its planner reads alongside its own (jev/thinker.py). A
profile shapes how a serf plans and what it favours; it never makes one turn down an order.

Built-in profiles ship with the app (jev/data/profiles/*.md). A player's own live outside every checkout, in
~/.config/factorio-serf/profiles ($FACTORIO_SERF_CONFIG/profiles), so they carry across worlds; one with a built-in's
name overrides it there. Which profile each serf has is kept in the same folder's serfs.json, by serf name, so a
restarted app keeps it. A serf whose name is a profile's ("/serf add miner") starts with that profile, unless the add
names one ("/serf add miner builder", or with a model word too: "/serf add bob sonnet builder"; jev/team.py).

A profile file: a one-line summary, a blank line, then the instructions.

In game chat (Actor._profile_command, the owner only): "@miner profile builder", "@miner profile" (which one),
"@miner profile none", "@serf profiles", "@serf profile show builder", "@serf profile new guard: <instructions>",
"@serf profile edit guard: <instructions>", "@serf profile delete guard". Built in: builder, miner, defender,
gunner, ops.

A serf with the gunner profile also runs the turret watch in code (jev/actor.py Actor.turret_watch_once). Its settings
("@gunner set ammo 20", "@gunner watch off") are kept by serf name in the same folder's turret_watch.json.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

BUILTIN = Path(__file__).parent / "data" / "profiles"
NAME = re.compile(r"[a-z][a-z0-9_-]{0,23}")
# command words, and the model words "/serf add" reads as a model
RESERVED = {"none", "off", "clear", "new", "edit", "delete", "remove", "show", "list", "all", "serf", "opus", "sonnet",
            "haiku", "fable"}


@dataclass
class Profile:
    name: str
    summary: str
    text: str
    custom: bool = False  # the player's own (or their copy of a built-in)
    builtin: bool = False  # a built-in of this name exists (so deleting a custom one brings it back)


def config_dir() -> Path:
    if os.environ.get("FACTORIO_SERF_CONFIG"):
        return Path(os.environ["FACTORIO_SERF_CONFIG"])
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "factorio-serf"


def user_dir() -> Path:
    return config_dir() / "profiles"


def valid_name(name: str) -> bool:
    return bool(NAME.fullmatch(name)) and name not in RESERVED


def _read(path: Path, name: str, custom: bool) -> Profile:
    raw = path.read_text(encoding="utf-8").strip()
    first, _, rest = raw.partition("\n")
    rest = rest.strip()
    return Profile(name, first.strip(), rest or first.strip(), custom=custom, builtin=(BUILTIN / f"{name}.md").exists())


def load(name: str) -> Profile | None:
    name = name.lower()
    if not NAME.fullmatch(name):
        return None
    for d, custom in ((user_dir(), True), (BUILTIN, False)):
        p = d / f"{name}.md"
        if p.is_file():
            return _read(p, name, custom)
    return None


def from_word(word: object) -> Profile | None:
    """The profile a word from the game names ("/serf add bob builder"), any case; None when it names none or isn't
    a profile name at all (a number, a list, "none", "../x", a very long string)."""
    if not isinstance(word, str) or len(word) > 64:
        return None
    word = word.strip().lower()
    return load(word) if valid_name(word) else None


def names() -> list[str]:
    """Every profile's name, built-ins first."""
    return list(all_profiles())


def all_profiles() -> dict[str, Profile]:
    """Built-ins first (in name order), then the player's own; a player's copy of a built-in takes its place."""
    out: dict[str, Profile] = {}
    for d, custom in ((BUILTIN, False), (user_dir(), True)):
        if d.is_dir():
            for p in sorted(d.glob("*.md")):
                if NAME.fullmatch(p.stem):
                    out[p.stem] = _read(p, p.stem, custom)
    return out


def summary_of(text: str) -> str:
    """A profile's one-line summary from its instructions: their first sentence, cut short."""
    first = re.split(r"(?<=[.!?])\s", text.strip(), maxsplit=1)[0]
    return first if len(first) <= 90 else first[:87].rstrip() + "..."


def save(name: str, text: str) -> Profile:
    d = user_dir()
    d.mkdir(parents=True, exist_ok=True)
    text = text.strip()
    (d / f"{name}.md").write_text(f"{summary_of(text)}\n\n{text}\n", encoding="utf-8")
    p = load(name)
    assert p
    return p


def delete(name: str) -> bool:
    """Delete the player's own profile (a built-in can't be deleted). False when there's none of theirs by that name."""
    p = user_dir() / f"{name}.md"
    if not p.is_file():
        return False
    p.unlink()
    return True


# ---------------------------------------------------------------------- which serf has which
def _serfs_file() -> Path:
    return config_dir() / "serfs.json"


def _serfs() -> dict[str, str]:
    try:
        d = json.loads(_serfs_file().read_text(encoding="utf-8"))
        return {str(k): str(v) for k, v in d.items()} if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def assign(serf: str, profile: str | None) -> None:
    """Remember a serf's profile ("" or None: it has none, on purpose)."""
    d = _serfs()
    d[serf] = profile or ""
    f = _serfs_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(d, indent=1, sort_keys=True) + "\n", encoding="utf-8")


def for_serf(serf: str) -> Profile | None:
    """The profile a serf starts with: the one it was given last, else the profile with its name, else none."""
    d = _serfs()
    if serf in d:
        return load(d[serf]) if d[serf] else None
    return load(serf)


def role_text(p: Profile | None) -> str:
    """What the planner reads (empty without a profile: its prompt is then exactly as it was before profiles)."""
    if not p:
        return ""
    return (f"\n\nYour role: the \"{p.name}\" profile, chosen by your player. It shapes how you plan and what you "
            "favour on your own; it never stops you doing what your player asks.\n" + p.text)


# ---------------------------------------------------------------------- the gunner's turret watch
WATCH_DEFAULTS = {"ammo": 10, "on": True}  # magazines a turret should hold at least; the watch runs
TURRET_HOLDS = 100  # magazines a gun turret holds: one ammo slot, and a magazine stacks to 100


def _watch_file() -> Path:
    return config_dir() / "turret_watch.json"


def _watch_all() -> dict:
    try:
        d = json.loads(_watch_file().read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def watch_settings(serf: str) -> dict:
    """A serf's turret watch settings ({"ammo": threshold, "on": bool}), the defaults for anything not set."""
    mine = _watch_all().get(serf)
    out = dict(WATCH_DEFAULTS)
    if isinstance(mine, dict):
        a = mine.get("ammo")
        if isinstance(a, int) and not isinstance(a, bool) and a >= 1:
            out["ammo"] = min(a, TURRET_HOLDS)  # (up to 200 was allowed before a turret's one stack was counted)
        if isinstance(mine.get("on"), bool):
            out["on"] = mine["on"]
    return out


def set_watch(serf: str, **kw) -> None:
    """Keep a serf's changed turret watch settings (ammo=N, on=bool) for the next session."""
    d = _watch_all()
    mine = d.get(serf) if isinstance(d.get(serf), dict) else {}
    mine.update({k: v for k, v in kw.items() if k in WATCH_DEFAULTS})
    d[serf] = mine
    f = _watch_file()
    try:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(d, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    except OSError:
        pass  # (the actor still has them for this session)


# ---------------------------------------------------------------------- chat
def parse_command(msg: str) -> tuple[str, str, str] | None:
    """A profile line from chat as (op, name, text), or None when the line is about something else. op: list, show
    (this serf's), view (one profile's text), set (name "" clears it), define, delete, usage (a profile line it can't
    read). Leading @names and a leading "name," are skipped; the instructions keep their case."""
    m = re.match(r"\s*(?:@\S+[\s,:]*)*(?:[\w-]+[,:]\s*)?(profiles?)\b(.*)\Z", msg, re.I | re.S)
    if not m:
        return None
    word, rest = m.group(1).lower(), m.group(2).strip()
    if word == "profiles":
        return ("list", "", "") if not rest or re.fullmatch(r"\W*", rest) else ("usage", "", "")
    if not rest or re.fullmatch(r"\?+", rest):
        return "show", "", ""
    head, _, tail = rest.partition(" ")
    head, tail = head.lower().rstrip(":,"), tail.strip()
    if head == "list" and not tail:
        return "list", "", ""
    if head in ("none", "off", "clear") and not tail:
        return "set", "", ""
    if head == "show" and tail:
        return "view", tail.lower().rstrip(".!?"), ""
    if head in ("delete", "remove") and tail:
        return "delete", tail.lower().rstrip(".!?"), ""
    if head in ("new", "edit"):
        n = re.match(r"([\w-]+)\s*:\s*(.+)\Z", tail, re.S)
        return ("define", n.group(1).lower(), n.group(2).strip()) if n else ("usage", "", "")
    if not tail:
        return "set", head.rstrip(".!?"), ""
    return "usage", "", ""


USAGE = ("profiles: @serf profiles lists them; @<serf> profile <name> sets one, @<serf> profile none clears it; "
         "@serf profile show <name>; @serf profile new <name>: <instructions>; @serf profile edit <name>: "
         "<instructions>; @serf profile delete <name>")
