"""In-process UTC calibration for an SDK session. Never sets the system clock.

The NTP decoder, voting, holdover and smooth adjustment follow the SuperPy
Taiwan and US demos. The MCP owns one background poller, independent of SDK
calls and callback delivery. No credential or broker data enters this module.
"""
from datetime import datetime, timedelta, timezone
import asyncio
from dataclasses import dataclass
from ipaddress import ip_address
from itertools import combinations
import secrets
import socket
from statistics import median
import struct
import sys
import time
import threading


SOURCES = ('time.stdtime.gov.tw', 'time.cloudflare.com', 'ntp.nict.jp', 'time.nist.gov')
POLL_SECONDS = 30 * 60
RETRY_SECONDS = 5 * 60
HOLD_SECONDS = 2 * 60 * 60
MAX_OFFSET = 60.0
MAX_SPREAD = .250
MAX_RTT = .500
NTP_EPOCH = 2_208_988_800
ERA = 1 << 32


@dataclass(frozen=True)
class Sample:
    source: str
    # UTC Unix seconds at monotonic zero. A later OS time adjustment is not added again.
    origin: float
    rtt: float
    peer: str = ''
    observed: float | None = None


class Refused(ValueError):
    """Stop asking a server which explicitly declines service."""


def decode(host, reply, nonce, sent, received, local, *, peer=''):
    if len(reply) < 48 or reply[24:32] != nonce:
        raise ValueError('unmatched reply')
    header, stratum = reply[:2]
    if header & 7 != 4 or (header >> 3) & 7 not in (3, 4):
        raise ValueError('unexpected server mode or version')
    if stratum == 0:
        raise Refused('server refused query')
    if header >> 6 == 3 or stratum > 15:
        raise ValueError('server unsynchronized')
    delay, dispersion = struct.unpack('!iI', reply[4:12])
    if abs(delay) / 131072 + dispersion / 65536 > 1:
        raise ValueError('server time uncertainty too large')
    rtt = received - sent
    if not 0 <= rtt <= MAX_RTT:
        raise ValueError('unreliable round trip')
    t2, t3 = struct.unpack('!QQ', reply[32:48])
    if not t2 or not t3:
        raise ValueError('missing server timestamps')

    def unix(t):
        stamp = t / ERA - NTP_EPOCH
        return stamp + round((local - stamp) / ERA) * ERA

    inbound, outbound = unix(t2), unix(t3)
    if not 0 <= outbound - inbound <= rtt + .002:
        raise ValueError('invalid processing time')
    # The two midpoints give the NTP offset without trusting the wall clock during I/O.
    return Sample(host, (inbound + outbound - sent - received) / 2, rtt, peer, received)


async def probe(host):
    loop = asyncio.get_running_loop()
    async with asyncio.timeout(2):
        addresses = await loop.getaddrinfo(host, 123, type=socket.SOCK_DGRAM)
        addresses = [entry for entry in addresses if ip_address(entry[4][0]).is_global]
        if not addresses:
            raise OSError('no time service address')
        family, kind, protocol, _, address = addresses[0]
        with socket.socket(family, kind, protocol) as sock:
            sock.setblocking(False)
            await loop.sock_connect(sock, address)
            nonce = secrets.token_bytes(8)
            request = b'\x23' + bytes(39) + nonce
            sent = time.monotonic()
            await loop.sock_sendall(sock, request)
            reply = await loop.sock_recv(sock, 512)
            return decode(host, reply, nonce, sent, time.monotonic(), time.time(), peer=address[0])


def _voters(samples):
    # Only count each operator once. No single host, split vote or ambiguous chain.
    sources = {s.source: s for s in samples}
    values = sorted({s.peer or s.source: s for s in sources.values()}.values(), key=lambda s: s.origin)
    for size in range(len(values), max(1, len(values) // 2), -1):
        groups = [g for g in combinations(values, size) if g[-1].origin - g[0].origin <= MAX_SPREAD]
        if groups:
            return groups[0] if len(groups) == 1 else None
    return None


@dataclass(frozen=True)
class Fix:
    origin: float
    checked: float
    sources: int
    adjustment: float = 0
    basis: int = 1
    applied: float | None = None
    uncertainty: float = 1.0

    def instant(self, tick):
        # Move smoothly between good observations. Each refresh spans at most 250 ms.
        start = self.checked if self.applied is None else self.applied
        return self.origin + tick - self.adjustment * max(0., 1 - (tick - start) / 30)


def _sleep_bias():
    """Measure accumulated Windows sleep time independently of clock adjustments."""
    if sys.platform != 'win32':
        return None
    try:
        import ctypes
        kernel = ctypes.windll.kernel32
        uptime = kernel['GetTickCount64']
        uptime.restype = ctypes.c_uint64
        awake = ctypes.c_uint64()
        if kernel.QueryUnbiasedInterruptTime(ctypes.byref(awake)):
            return uptime() / 1000 - awake.value / 10_000_000
    except (AttributeError, ImportError, OSError):
        pass
    return None


TAIPEI = timezone(timedelta(hours=8))


class MarketClock:
    """Publish a single immutable (fix, issue) for lock-free receipt timestamps."""

    def __init__(self, *, query=None, monotonic=time.monotonic, wall=time.time, sleep_bias=_sleep_bias):
        self.query = query
        self.monotonic, self.wall, self.sleep_bias = monotonic, wall, sleep_bias
        self._snapshot = (None, "idle")
        self._last_sleep_bias=None
        self.refused = set()
        self._closed = threading.Event()
        self.first_check = threading.Event()
        self._task = None
        self._thread = None

    def start(self):
        if self._thread is not None or self._closed.is_set():
            return
        self._snapshot = (None, "checking")
        try:
            self._thread = threading.Thread(target=self._worker, name="superpy-market-time", daemon=True)
            self._thread.start()
        except (RuntimeError, OSError):
            self._snapshot = (None, "unavailable")
            self.first_check.set()

    def _worker(self):
        try:
            with asyncio.Runner() as runner:
                runner.run(self._run())
        except asyncio.CancelledError:
            pass
        except Exception:
            self._snapshot = (self._snapshot[0], "unavailable")
        finally:
            self.first_check.set()
            self._task = None

    async def _run(self):
        self._task = asyncio.current_task()
        while not self._closed.is_set():
            bias = self.sleep_bias()
            await self.refresh()
            self.first_check.set()
            fix, issue = self._snapshot
            due = self.monotonic() + RETRY_SECONDS if issue else fix.checked + POLL_SECONDS
            while not self._closed.is_set() and self.monotonic() < due:
                before = self.monotonic()
                await asyncio.sleep(min(1., max(0., due - before)))
                latest = self.sleep_bias()
                if latest is not None and bias is not None:
                    if latest - bias > .25:
                        break
                elif self.monotonic() - before >= 5 and not issue and self.monotonic() - fix.checked >= RETRY_SECONDS:
                    break
                bias = latest

    def close(self):
        self._closed.set()
        task = self._task
        if task is not None:
            try:
                task.get_loop().call_soon_threadsafe(task.cancel)
            except RuntimeError:
                pass

    async def refresh(self):
        hosts = tuple(h for h in SOURCES if h not in self.refused)
        replies = await asyncio.gather(*((self.query or probe)(h) for h in hosts), return_exceptions=True)
        if self._closed.is_set():
            return
        self.refused.update(h for h, r in zip(hosts, replies) if isinstance(r, Refused))
        tick = self.monotonic()
        previous = self._snapshot[0]
        samples = [r for h, r in zip(hosts, replies)
                   if isinstance(r, Sample) and r.source == h and r.observed is not None
                   and 0 <= tick - r.observed < HOLD_SECONDS and 0 <= r.rtt <= MAX_RTT]
        group = _voters(samples)
        if not group:
            self._snapshot = (previous, "disagreement" if len(samples) >= 2 else "unavailable")
            return
        origin = median(s.origin for s in group)
        if abs(origin + tick - self.wall()) > MAX_OFFSET:
            self._snapshot = (previous, "out_of_range")
            return
        bias=self.sleep_bias()
        current = previous and 0 <= tick - previous.checked < HOLD_SECONDS and not self._resumed(bias)
        adjustment = origin + tick - previous.instant(tick) if current else 0.
        if abs(adjustment) > MAX_SPREAD:
            self._snapshot = (previous, "disagreement")
            return
        basis = previous.basis if current else (previous.basis + 1 if previous else 1)
        oldest = min(s.observed for s in group)
        # A guard band for the decision at a session edge, not a precision guarantee.
        uncertainty = max(abs(s.origin-origin) + s.rtt/2 for s in group) + abs(adjustment) + .01
        self._snapshot = (Fix(origin, oldest, len(group), adjustment, basis, tick, uncertainty), None)
        self._last_sleep_bias=bias

    def _resumed(self,bias):
        return bias is not None and self._last_sleep_bias is not None and bias-self._last_sleep_bias>.25

    def _sample(self):
        fix, issue = self._snapshot
        tick = self.monotonic()
        age = tick - fix.checked if fix else None
        if fix and 0 <= age < HOLD_SECONDS:
            if self._resumed(self.sleep_bias()):
                return self.wall(),"resume_pending",None,"resync_after_sleep",age
            return fix.instant(tick), "holdover" if issue else "synced", fix, issue, age
        return self.wall(), "expired" if fix else issue, None, issue, age

    def stamp(self):
        instant, state, *_ = self._sample()
        return {"received_at": datetime.fromtimestamp(instant, timezone.utc).isoformat(timespec="milliseconds"),
                "time_basis": state if state in ("synced", "holdover") else "computer"}

    def status(self):
        instant, state, fix, issue, age = self._sample()
        utc = datetime.fromtimestamp(instant, timezone.utc)
        return {"state": state, "issue": issue if issue not in ("checking", "idle") else None,
                "sources": fix.sources if fix else 0,
                "uncertainty_seconds": round(fix.uncertainty + age * .0001, 4) if fix else None,
                "age_seconds": int(age) if age is not None else None,
                "correction_seconds": round(instant - self.wall(), 3) if fix else None,
                "time_basis": state if fix else "computer",
                "utc": utc.isoformat(timespec="milliseconds"),
                "taipei": utc.astimezone(TAIPEI).isoformat(timespec="milliseconds")}
