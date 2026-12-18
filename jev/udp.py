"""The game link for a player's own serf app: localhost UDP, no server or RCON needed.

Factorio must be started with `--enable-lua-udp PORT` (it binds that port); the mod reads packets every tick
and answers to the port they came from. Works in single player and from a client in multiplayer (the request
becomes an input action, every peer runs it, only this machine sends the reply). Requests are answered while
the game runs: a paused single-player game answers nothing until it resumes.
Framing both ways (scripts/link.lua): b"CC1 <id> <part> <parts>\\n" + body chunk.

macOS refuses to send a UDP datagram bigger than a socket's send buffer, and a new socket's is 9216 bytes
(`net.inet.udp.maxdgram`): "Message too long". This app raises its own; Factorio doesn't, so the mod sends small
packets from 0.4.4. An older mod's replies over 9 KB never reach a Mac (12-16: 28 scans in two hours of play).

On a Mac every UDP send from Factorio (2.1.25) leaks one libnotify registration, and the game dies at about 9,900 of
them in one launch (#19). From mod 0.4.7 (ping lists "file_replies") the app asks for its replies as files instead:
it sends its requests as "CF1 ..." and the mod writes each reply to
script-output/factorio-serf/replies/<this app's port>/<id>.txt as "CF1 <id> <bytes>\n<reply>". The app reads it
once all the bytes are there and deletes it. SERF_FILE_REPLIES=1/0 turns that on or off (default: on a Mac only);
FACTORIO_SCRIPT_OUTPUT names the script-output folder when Factorio's data isn't in the usual place.
"""
from __future__ import annotations

import asyncio
import errno
import itertools
import json
import logging
import os
import socket
import sys
import time
from pathlib import Path

from .rcon import GameError, RconError

log = logging.getLogger(__name__)

DEFAULT_PORT = 27200
CHUNK = 60000  # bytes of body per packet, when the socket's send buffer allows it (an older mod takes 64 parts)
SEND_BUFFER = 256 << 10
OLD_MOD_PACKET = 60100  # the biggest packet a mod before 0.4.4 sends (60000 bytes of body and the header)
REPLY_DIR = ("factorio-serf", "replies")  # under script-output (the mod's scripts/link.lua)
READ_EVERY = 0.01  # seconds between looks for reply files while requests wait
STALE_REPLY = 60.0  # a reply file nobody waits for (its request timed out) goes after this long
SETUP_HINT = ("is Factorio running with the launch option `--enable-lua-udp {port}`, a game loaded (not the main "
              "menu, not paused) and the factorio-serf mod enabled?")


def drops_big_replies() -> bool:
    """True on a Mac where a mod before 0.4.4 can't send its big replies: a new UDP socket's send buffer (what
    Factorio's gets) is smaller than the mod's biggest packet. `sudo sysctl -w net.inet.udp.maxdgram=65535` and a
    Factorio restart lift it."""
    if sys.platform != "darwin":
        return False
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            return s.getsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF) < OLD_MOD_PACKET
    except OSError:
        return False


def script_output() -> Path | None:
    """Factorio's script-output folder on this machine (FACTORIO_SCRIPT_OUTPUT, else the usual place), if its data
    folder is there."""
    env = os.environ.get("FACTORIO_SCRIPT_OUTPUT")
    if env:
        return Path(env).expanduser()
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / "factorio"
    elif sys.platform.startswith("win"):
        base = Path(os.environ.get("APPDATA") or Path.home()) / "Factorio"
    else:
        base = Path.home() / ".factorio"
    return base / "script-output" if base.is_dir() else None


def want_file_replies() -> bool:
    """SERF_FILE_REPLIES decides; else a Mac only, where Factorio's UDP sends leak (#19)."""
    v = os.environ.get("SERF_FILE_REPLIES")
    if v is not None:
        return v.strip().lower() not in ("", "0", "false", "no", "off")
    return sys.platform == "darwin"


def _split(body: str, size_max: int = CHUNK) -> list[bytes]:
    """Chunks of at most size_max bytes, never splitting a character."""
    out, cur, size = [], [], 0
    for ch in body:
        b = ch.encode()
        if size + len(b) > size_max:
            out.append(b"".join(cur))
            cur, size = [], 0
        cur.append(b)
        size += len(b)
    out.append(b"".join(cur))
    return out


class _Proto(asyncio.DatagramProtocol):
    def __init__(self, owner: "UdpCrew"):
        self.owner = owner

    def datagram_received(self, data: bytes, addr) -> None:
        self.owner._received(data)

    def error_received(self, exc: Exception) -> None:  # e.g. ICMP port unreachable: nothing listens on the port
        self.owner._send_error(exc)


class UdpCrew:
    """Same interface as rcon.Crew (connect, close, call) over localhost UDP."""

    def __init__(self, port: int = DEFAULT_PORT, host: str = "127.0.0.1"):
        self.host, self.port = host, port
        self._transport: asyncio.DatagramTransport | None = None
        self._ids = itertools.count(1)
        self._pending: dict[str, asyncio.Future] = {}
        self._parts: dict[str, dict[int, bytes]] = {}
        self.chunk = CHUNK
        self._sending: str | None = None  # the request going out right now (a packet it can't send fails only it)
        self.replies: Path | None = None  # where the mod writes this app's replies, once it does (mod 0.4.7+)
        self._reader: asyncio.Task | None = None
        self._wake = asyncio.Event()  # a request waits: look for its reply file

    async def connect(self) -> None:
        await self.close()
        loop = asyncio.get_running_loop()
        self._transport, _ = await loop.create_datagram_endpoint(lambda: _Proto(self),
                                                                 remote_addr=(self.host, self.port))
        sock = self._transport.get_extra_info("socket")
        try:  # room for a big reply; the OS caps it (default Linux: ~416 KB, which the mod's pacing stays under)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8 << 20)
        except OSError:
            pass
        try:  # macOS sends no datagram bigger than this (9216 bytes unless raised): a big request would fail
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, SEND_BUFFER)
        except OSError:
            pass
        try:
            self.chunk = max(1024, min(CHUNK, sock.getsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF) - 128))
        except OSError:
            self.chunk = 8000
        try:
            pong = await self.call("ping", timeout=5)
        except (RconError, asyncio.TimeoutError):
            await self.close()
            raise RconError(f"no answer on UDP {self.host}:{self.port}: " + SETUP_HINT.format(port=self.port))
        if want_file_replies() and "file_replies" in ((pong or {}).get("features") or []):
            await self._use_files()

    async def _use_files(self) -> None:
        """Replies as files from here on, if one comes through (else UDP, as before: a wrong folder, say)."""
        out = script_output()
        if out is None or not self._transport:
            log.warning("replies stay on UDP: no Factorio script-output folder found (FACTORIO_SCRIPT_OUTPUT names it)")
            return
        d = out.joinpath(*REPLY_DIR, str(self._transport.get_extra_info("sockname")[1]))
        for f in d.glob("*.txt") if d.is_dir() else []:  # (a port used before, by an app gone since)
            f.unlink(missing_ok=True)
        self.replies = d
        self._reader = asyncio.create_task(self._read_replies())
        try:
            await self.call("ping", timeout=5)
        except (RconError, asyncio.TimeoutError):
            log.warning("replies stay on UDP: none came as a file in %s", d)
            self._stop_files()

    def _stop_files(self) -> None:
        if self._reader:
            self._reader.cancel()
        self._reader = None
        d, self.replies = self.replies, None
        for f in d.glob("*.txt") if d and d.is_dir() else []:
            f.unlink(missing_ok=True)
        try:
            if d:
                d.rmdir()
        except OSError:
            pass

    async def _read_replies(self) -> None:
        swept = time.monotonic()
        while True:
            if not self._pending:
                self._wake.clear()
                await self._wake.wait()
            for rid in list(self._pending):
                self._take_file(rid)
            if time.monotonic() - swept > STALE_REPLY:
                swept = time.monotonic()
                self._sweep()
            await asyncio.sleep(READ_EVERY)

    def _take_file(self, rid: str) -> None:
        """The reply to `rid` if its file is all there (the mod may still be writing it)."""
        if not self.replies:
            return
        p = self.replies / f"{rid}.txt"
        try:
            raw = p.read_bytes()
        except OSError:  # not there yet
            return
        head, sep, body = raw.partition(b"\n")
        if not sep:
            return
        try:
            tag, fid, n = head.decode().split(" ")
            size = int(n)
        except ValueError:
            return
        if tag != "CF1" or fid != rid or len(body) < size:
            return
        p.unlink(missing_ok=True)
        fut = self._pending.pop(rid, None)
        if fut and not fut.done():
            fut.set_result(body[:size].decode(errors="replace"))

    def _sweep(self) -> None:
        """Reply files nobody waits for any more (their requests timed out)."""
        d = self.replies
        now = time.time()
        for f in d.glob("*.txt") if d and d.is_dir() else []:
            try:
                if f.stem not in self._pending and now - f.stat().st_mtime > STALE_REPLY:
                    f.unlink(missing_ok=True)
            except OSError:
                pass

    async def close(self) -> None:
        self._stop_files()
        if self._transport:
            self._transport.close()
        self._transport = None
        self._fail_all(RconError("UDP link closed"))

    def _send_error(self, exc: Exception) -> None:
        """A packet too big to send fails the request it belongs to; anything else (nothing listens on the port) is
        the link's, and fails every call waiting on it."""
        rid = self._sending
        if rid and getattr(exc, "errno", None) == errno.EMSGSIZE:
            fut = self._pending.pop(rid, None)
            self._parts.pop(rid, None)
            if fut and not fut.done():
                fut.set_exception(RconError(f"UDP error: a packet of this request was too big to send ({exc})"))
            return
        self._fail_all(RconError(f"UDP error: {exc!r}"))

    def _fail_all(self, exc: Exception) -> None:
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(exc)
        self._pending.clear()
        self._parts.clear()

    def _received(self, data: bytes) -> None:
        head, _, chunk = data.partition(b"\n")
        try:
            tag, rid, i, n = head.decode().split(" ")
            i, n = int(i), int(n)
        except ValueError:
            return
        if tag != "CC1" or rid not in self._pending:
            return
        parts = self._parts.setdefault(rid, {})
        parts[i] = chunk
        if len(parts) < n:
            return
        del self._parts[rid]
        fut = self._pending.pop(rid)
        if not fut.done():
            fut.set_result(b"".join(parts[k] for k in range(1, n + 1)).decode(errors="replace"))

    async def call(self, op: str, timeout: float = 90, **kw):
        if not self._transport:
            raise RconError("UDP link not connected")
        kw["op"] = op
        rid = format(next(self._ids), "x")
        fut = asyncio.get_running_loop().create_future()
        self._pending[rid] = fut
        chunks = _split(json.dumps(kw, separators=(",", ":")), self.chunk)
        tag = "CF1" if self.replies else "CC1"  # CF1: the reply comes as a file (mod 0.4.7+)
        if self.replies:
            self._wake.set()
        for i, c in enumerate(chunks, 1):
            self._sending = rid
            try:
                self._transport.sendto(f"{tag} {rid} {i} {len(chunks)}\n".encode() + c)
            finally:
                self._sending = None
            if fut.done():  # it couldn't go out
                break
            if i % 3 == 0:
                await asyncio.sleep(0.02)  # like the mod: a few packets at a time
        try:
            raw = await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            self._pending.pop(rid, None)
            self._parts.pop(rid, None)
            raise RconError(f"no reply to {op} in {timeout:.0f}s (game paused or closed?)")
        try:
            reply = json.loads(raw)
        except json.JSONDecodeError:
            raise GameError(f"non-JSON reply to {op}: {raw[:300]}")
        if not reply.get("ok"):
            raise GameError(reply.get("error", "unknown error"))
        data = reply.get("data")
        return {} if data == [] else data
