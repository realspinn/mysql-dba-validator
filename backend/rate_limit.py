"""Admission control for the public demo's expensive route (POST /api/validate).

Only used when MDV_PUBLIC_DEMO=1. The desktop application never imports a limit from here.

Two token buckets, checked together under one lock so a request is either admitted by both
or by neither (no refunds, no ordering races):

- a per-client bucket, used only when the client address can be established safely;
- a global bucket, which also covers clients spread over many addresses.

A request costs one unit per 4 KiB of SQL, from 1 to 16 units. Measured analysis cost grows
roughly linearly with size (docs/security/RATE_LIMITING_DESIGN.md), so a 64 KiB request is
charged about sixteen times a small one. Every burst must be at least the dearest single
request, otherwise that request could never be admitted.

State is in process memory. It is not shared between processes or instances and is lost on
restart; the per-client table is bounded.
"""

from __future__ import annotations

import ipaddress
import logging
import math
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Callable

COST_UNIT_BYTES = 4096
MAX_COST = 16  # 64 KiB of SQL, the public demo's input limit

log = logging.getLogger("mdv.limits")


def request_cost(sql_bytes: int) -> int:
    """Units charged for SQL of this many UTF-8 bytes: 1 to MAX_COST."""
    return min(MAX_COST, max(1, math.ceil(sql_bytes / COST_UNIT_BYTES)))


@dataclass(frozen=True)
class Decision:
    admitted: bool
    # "client" (this client's allowance is spent) or "global" (the service-wide one is);
    # None when admitted.
    scope: str | None = None
    retry_after: int = 0


class _Bucket:
    __slots__ = ("capacity", "rate", "tokens", "updated")

    def __init__(self, capacity: float, rate: float, now: float):
        self.capacity = capacity
        self.rate = rate
        self.tokens = capacity
        self.updated = now

    def refill(self, now: float) -> None:
        elapsed = now - self.updated
        if elapsed > 0:  # a clock that does not advance never adds or removes tokens
            self.tokens = min(self.capacity, self.tokens + elapsed * self.rate)
            self.updated = now

    def wait_for(self, cost: float) -> int:
        """Whole seconds until `cost` tokens are available, at least 1."""
        return max(1, math.ceil((cost - self.tokens) / self.rate))


class Limiter:
    def __init__(self, *, global_rate: float, global_burst: float, client_rate: float,
                 client_burst: float, max_clients: int = 4096,
                 clock: Callable[[], float] = time.monotonic):
        for name, value in (("global_rate", global_rate), ("client_rate", client_rate)):
            if not value > 0:
                raise ValueError(f"{name} must be greater than 0")
        for name, value in (("global_burst", global_burst), ("client_burst", client_burst)):
            if value < MAX_COST:
                raise ValueError(f"{name} must be at least {MAX_COST}, the dearest single request")
        if max_clients < 1:
            raise ValueError("max_clients must be at least 1")
        self._clock = clock
        self._lock = threading.Lock()
        self._global = _Bucket(global_burst, global_rate, clock())
        self._client_rate = client_rate
        self._client_burst = client_burst
        self._max_clients = max_clients
        # Least recently used first. A client idle for burst/rate seconds has a full
        # bucket again, which is the same as having no entry, so such entries are dropped.
        self._clients: OrderedDict[str, _Bucket] = OrderedDict()
        self._idle_seconds = client_burst / client_rate

    def admit(self, identity: str | None, cost: int) -> Decision:
        cost = min(MAX_COST, max(1, cost))
        with self._lock:
            now = self._clock()
            self._global.refill(now)
            client = None
            if identity is not None:
                client = self._client_bucket(identity, now)
                if client.tokens < cost:
                    return Decision(False, "client", client.wait_for(cost))
            if self._global.tokens < cost:
                return Decision(False, "global", self._global.wait_for(cost))
            self._global.tokens -= cost
            if client is not None:
                client.tokens -= cost
            return Decision(True)

    def client_count(self) -> int:
        with self._lock:
            return len(self._clients)

    def _client_bucket(self, identity: str, now: float) -> _Bucket:
        bucket = self._clients.get(identity)
        if bucket is None:
            self._drop_expired(now)
            while len(self._clients) >= self._max_clients:
                self._clients.popitem(last=False)
            bucket = _Bucket(self._client_burst, self._client_rate, now)
            self._clients[identity] = bucket
        else:
            self._clients.move_to_end(identity)
            bucket.refill(now)
        return bucket

    def _drop_expired(self, now: float) -> None:
        while self._clients:
            oldest = next(iter(self._clients.values()))
            if now - oldest.updated < self._idle_seconds:
                break
            self._clients.popitem(last=False)


def client_identity(scope, trusted_hops: int | None) -> str | None:
    """The bucket key for the client, or None when it cannot be established safely.

    Without a configured number of trusted proxy hops there is no safe source: behind a
    hosting proxy the connection address is the proxy's, shared by every visitor, and any
    X-Forwarded-For entry the client wrote itself is forgeable. None then means the
    per-client layer is skipped and only the global limit applies.

    With N hops, the entry N places from the right of the combined X-Forwarded-For list is
    the one the outermost trusted proxy added; entries further left are client-supplied and
    never used. Several header lines are joined in order. Anything that is not a plain IP
    address, or a list shorter than N, gives None.

    IPv4-mapped IPv6 addresses count as the IPv4 address; IPv6 clients are keyed by /64,
    since one subscriber normally holds a whole /64.
    """
    if not trusted_hops:
        return None
    values = [value for name, value in scope.get("headers", ()) if name == b"x-forwarded-for"]
    if not values:
        return None
    try:
        entries = b",".join(values).decode("ascii").split(",")
    except UnicodeDecodeError:
        return None
    if len(entries) < trusted_hops:
        return None
    try:
        address = ipaddress.ip_address(entries[-trusted_hops].strip())
    except ValueError:
        return None
    if address.version == 6:
        if address.ipv4_mapped is not None:
            address = address.ipv4_mapped
        else:
            return str(ipaddress.ip_network((int(address) >> 64 << 64, 64)))
    return str(address)


class Stats:
    """Plain counters; no addresses, paths or SQL. Logged, not served."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._lock = threading.Lock()
        self._clock = clock
        self.counts = {"admitted": 0, "rate_limited": 0, "busy": 0, "limiter_errors": 0,
                       "completed": 0}
        self.active = 0
        self.seconds_total = 0.0
        self.seconds_max = 0.0
        self._last_log: dict[str, float] = {}

    def count(self, name: str) -> None:
        with self._lock:
            self.counts[name] += 1

    def started(self) -> None:
        with self._lock:
            self.active += 1

    def finished(self, seconds: float) -> None:
        with self._lock:
            self.active -= 1
            self.counts["completed"] += 1
            self.seconds_total += seconds
            self.seconds_max = max(self.seconds_max, seconds)

    def log_rejection(self, kind: str, interval: float = 30.0) -> None:
        """One WARNING line per kind per `interval` seconds, so a flood cannot flood the log."""
        with self._lock:
            now = self._clock()
            last = self._last_log.get(kind)
            if last is not None and now - last < interval:
                return
            self._last_log[kind] = now
            snapshot = dict(self.counts, active=self.active,
                            seconds_max=round(self.seconds_max, 2))
        log.warning("public demo rejected a request (%s): %s", kind, snapshot)
