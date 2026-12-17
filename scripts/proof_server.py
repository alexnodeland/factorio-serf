#!/usr/bin/env python3
"""Proof: a headless Factorio server from the Steam install, in a throwaway folder, driven over RCON.

    scripts/proof_server.py start --state /tmp/x/server.json   # returns once RCON answers; writes the state file
    scripts/proof_server.py stop  --state /tmp/x/server.json   # stops that server by its PID, removes its folder

Everything the server writes lives in one temporary folder (its config.ini, write-data, mod folder, save and log):
the work tree's serf mod plus base, a freshly created map, game and RCON ports picked at run time (never 34197,
27015 or 27200) and bound to 127.0.0.1, and a random RCON password. There is no Lua UDP link (no
`--enable-lua-udp`), so a serf app listening on UDP 27200 can't attach to this world; the proof talks RCON only.
The Steam user's own data folder (~/snap/steam/common/.factorio: saves, mods, config) is never read or written,
and `stop` only signals the PID it started, after checking that PID still runs from this server's folder.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from jev.rcon import Crew, Rcon  # noqa: E402

BIN = Path.home() / "snap/steam/common/.local/share/Steam/steamapps/common/Factorio/bin/x64/factorio"
MOD_SRC = ROOT / "mod/factorio-serf"
STEAM_DATA = Path.home() / "snap/steam/common/.factorio"  # the player's own saves, mods and config: hands off
PREFIX = "serf-proof-"
RESERVED = {34197, 27015, 27200}  # Factorio's default game port, RCON's usual default, the live serf app's UDP port
PORT_RANGE = (40000, 48999)
INGAME = "changing state from(CreatingGame) to(InGame)"
OFF_MODS = ["space-age", "quality", "elevated-rails", "recycler"]


class ProofError(Exception):
    """A plain-words reason the server couldn't be started or stopped."""


# ---------------------------------------------------------------- helpers
def _free(port: int) -> bool:
    for kind in (socket.SOCK_DGRAM, socket.SOCK_STREAM):
        s = socket.socket(socket.AF_INET, kind)
        try:
            s.bind(("127.0.0.1", port))
        except OSError:
            return False
        finally:
            s.close()
    return True


def _pick_ports(n: int) -> list[int]:
    picked: list[int] = []
    rng = random.SystemRandom()
    for _ in range(500):
        p = rng.randint(*PORT_RANGE)
        if p not in RESERVED and p not in picked and _free(p):
            picked.append(p)
            if len(picked) == n:
                return picked
    raise ProofError("couldn't find free local ports for the game and RCON")


def _tail(path: Path, n: int = 20) -> str:
    try:
        return "\n".join(path.read_text(errors="replace").splitlines()[-n:])
    except OSError:
        return "(no log)"


def _cmdline(pid: int) -> list[str]:
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return []
    return [x.decode(errors="replace") for x in raw.split(b"\0") if x]


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:
        return Path(f"/proc/{pid}/stat").read_text().split()[2] != "Z"
    except (OSError, IndexError):
        return False


def _ours(pid: int, folder: Path) -> bool:
    """True only if pid is a Factorio process running from this server's own temporary folder."""
    argv = _cmdline(pid)
    return bool(argv) and argv[0].endswith("factorio") and any(str(folder) in a for a in argv)


def _safe_folder(folder: Path) -> bool:
    """The folder this script made: directly in the temp dir, named with our prefix, outside the player's data."""
    f = Path(os.path.realpath(folder))
    tmp = Path(os.path.realpath(tempfile.gettempdir()))
    return (f.parent == tmp and f.name.startswith(PREFIX)
            and not str(f).startswith(os.path.realpath(STEAM_DATA)))


def _remove(folder: Path) -> None:
    if folder.exists() and _safe_folder(folder):
        shutil.rmtree(folder, ignore_errors=True)


def _kill(pid: int, folder: Path, proc: subprocess.Popen | None = None) -> None:
    """SIGINT, then SIGTERM, then SIGKILL, to this one PID only, and only while it is still our server."""
    for sig, wait in ((signal.SIGINT, 30), (signal.SIGTERM, 10), (signal.SIGKILL, 5)):
        if proc is not None:
            if proc.poll() is not None:
                return
        elif not _alive(pid) or not _ours(pid, folder):
            return
        try:
            os.kill(pid, sig)
        except ProcessLookupError:
            return
        end = time.time() + wait
        while time.time() < end:
            if (proc.poll() is not None) if proc is not None else not _alive(pid):
                return
            time.sleep(0.25)


async def _rcon_answers(port: int, password: str) -> dict:
    """Connect, run a console command, ask the mod for its version. Raises if any of it fails."""
    rc = Rcon("127.0.0.1", port, password)
    crew = Crew(rc)
    await crew.connect()
    try:
        # The first Lua command in a game only warns that achievements get disabled; get that out of the way.
        await rc.command("/sc rcon.print(game.tick)", timeout=10)
        tick = (await rc.command("/sc rcon.print(game.tick)", timeout=10)).strip()
        if not tick.isdigit():
            raise ProofError(f"a console command over RCON didn't answer a tick: {tick!r}")
        ping = await crew.call("ping", timeout=10)
        if not (isinstance(ping, dict) and ping.get("version")):
            raise ProofError(f"the serf mod didn't answer ping: {ping!r}")
        return {"tick": int(tick), "mod_version": ping.get("version")}
    finally:
        await crew.close()


# ---------------------------------------------------------------- start / stop
def start(state_path: Path, timeout: float = 170) -> dict:
    if not BIN.is_file() or not os.access(BIN, os.X_OK):
        raise ProofError(f"the Steam Factorio binary isn't there or can't run: {BIN}")
    if not (MOD_SRC / "info.json").is_file():
        raise ProofError(f"the serf mod isn't in this work tree: {MOD_SRC}")
    version = json.loads((MOD_SRC / "info.json").read_text())["version"]
    folder = Path(tempfile.mkdtemp(prefix=PREFIX))
    proc: subprocess.Popen | None = None
    try:
        game_port, rcon_port = _pick_ports(2)
        password = secrets.token_urlsafe(24)
        (folder / "config").mkdir()
        config = folder / "config/config.ini"
        config.write_text(f"[path]\nread-data=__PATH__executable__/../../data\nwrite-data={folder}\n")
        mods = folder / "mods"
        mods.mkdir()
        shutil.copytree(MOD_SRC, mods / f"factorio-serf_{version}")
        ml = [{"name": "base", "enabled": True}, {"name": "factorio-serf", "enabled": True}]
        ml += [{"name": n, "enabled": False} for n in OFF_MODS]
        (mods / "mod-list.json").write_text(json.dumps({"mods": ml}, indent=2))
        (folder / "server-settings.json").write_text(json.dumps({
            "name": "serf headless proof", "description": "throwaway proof server",
            "visibility": {"public": False, "lan": False}, "require_user_verification": False,
            "max_players": 0, "auto_pause": False, "only_admins_can_pause_the_game": True,
            "autosave_interval": 100000, "autosave_slots": 1, "autosave_only_on_server": True,
            "non_blocking_saving": False, "allow_commands": "admins-only",
        }, indent=2))
        save = folder / "saves/proof.zip"
        save.parent.mkdir()
        base = [str(BIN), "-c", str(config), "--mod-directory", str(mods)]

        # 1. a fresh map
        create_log = folder / "create.log"
        with open(create_log, "w") as logf:
            try:
                r = subprocess.run(base + ["--create", str(save)], stdout=logf, stderr=subprocess.STDOUT,
                                   stdin=subprocess.DEVNULL, cwd=folder, timeout=120)
            except subprocess.TimeoutExpired:
                raise ProofError("creating a fresh map took over 120 s and was stopped:\n" + _tail(create_log))
        if r.returncode != 0 or not save.exists():
            raise ProofError(f"the Steam binary couldn't create a map (exit {r.returncode}):\n" + _tail(create_log))

        # 2. the server, detached so it outlives this script; its output goes to a log, not our pipes
        log = folder / "server.log"
        cmd = base + ["--start-server", str(save),
                      "--server-settings", str(folder / "server-settings.json"),
                      "--bind", f"127.0.0.1:{game_port}",
                      "--rcon-bind", f"127.0.0.1:{rcon_port}", "--rcon-password", password]
        with open(log, "w") as logf:
            proc = subprocess.Popen(cmd, stdout=logf, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                    cwd=folder, start_new_session=True, close_fds=True)
        state = {"pid": proc.pid, "rcon_port": rcon_port, "password": password, "game_port": game_port,
                 "host": "127.0.0.1", "write_data": str(folder), "folder": str(folder), "log": str(log),
                 "binary": str(BIN), "mod_version": version, "lua_udp": None}
        state_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(state_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)  # it holds the password
        with os.fdopen(fd, "w") as f:
            json.dump(state, f, indent=2)

        # 3. wait for InGame, then for RCON and the mod to answer
        deadline = time.time() + timeout
        while True:
            if proc.poll() is not None:
                raise ProofError(f"the server quit while starting (exit {proc.returncode}):\n" + _tail(log))
            if INGAME in log.read_text(errors="replace"):
                break
            if time.time() > deadline:
                raise ProofError(f"the server didn't reach the game within {timeout:.0f} s:\n" + _tail(log))
            time.sleep(0.5)
        last = "no answer"
        while True:
            if proc.poll() is not None:
                raise ProofError(f"the server quit while starting (exit {proc.returncode}):\n" + _tail(log))
            try:
                answer = asyncio.run(asyncio.wait_for(_rcon_answers(rcon_port, password), 25))
                break
            except Exception as e:  # noqa: BLE001
                last = str(e) or repr(e)
            if time.time() > deadline:
                raise ProofError(f"the server runs but RCON on 127.0.0.1:{rcon_port} never answered ({last})")
            time.sleep(1)
        state.update(answer)
        fd = os.open(state_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(state, f, indent=2)
        return state
    except BaseException:
        if proc is not None:
            _kill(proc.pid, folder, proc)
            try:
                proc.wait(5)
            except subprocess.TimeoutExpired:
                pass
        _remove(folder)
        try:
            state_path.unlink()
        except OSError:
            pass
        raise


def stop(state_path: Path) -> str:
    try:
        s = json.loads(state_path.read_text())
        pid, folder = int(s["pid"]), Path(s.get("folder") or s["write_data"])
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise ProofError(f"can't read the state file {state_path}: {e}")
    if not _safe_folder(folder):
        raise ProofError(f"the state file names a folder this script didn't make, so nothing was touched: {folder}")
    if _alive(pid) and not _ours(pid, folder):
        msg = f"pid {pid} is no longer this server (its PID was reused), so it was left alone"
    elif _alive(pid):
        _kill(pid, folder)
        if _alive(pid):
            raise ProofError(f"server pid {pid} didn't stop; its folder was kept: {folder}")
        msg = f"stopped server pid {pid}"
    else:
        msg = f"server pid {pid} had already exited"
    _remove(folder)
    if folder.exists():
        raise ProofError(f"{msg}, but couldn't remove its folder {folder}")
    try:
        state_path.unlink()
    except OSError:
        pass
    return f"{msg}; removed {folder}"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("action", choices=["start", "stop"])
    ap.add_argument("--state", required=True, help="JSON file holding the running server's pid, ports and password")
    ap.add_argument("--timeout", type=float, default=170, help="start: seconds to wait for RCON (default 170)")
    a = ap.parse_args()
    state_path = Path(a.state).resolve()
    try:
        if a.action == "start":
            s = start(state_path, a.timeout)
            print(f"server up: pid {s['pid']}, game 127.0.0.1:{s['game_port']}, RCON 127.0.0.1:{s['rcon_port']} "
                  f"(password in {state_path}), tick {s['tick']}, serf mod {s['mod_version']}, folder {s['folder']}")
        else:
            print(stop(state_path))
    except ProofError as e:
        print(f"{a.action} failed: {e}", file=sys.stderr)
        return 1
    except Exception as e:  # noqa: BLE001  (anything unforeseen still exits non-zero with a reason)
        print(f"{a.action} failed: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print(f"{a.action} interrupted; anything it started was stopped and removed", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
