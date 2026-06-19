"""Per-host shared rate limiters and HTTP client registry (P2-8).

This module exposes a process-global registry of async/threading rate limiters
keyed by host. DeepSeek calls, NCBI E-utilities, Crossref, Unpaywall, EuropePMC,
Semantic Scholar etc. all share the same limiter when they target the same host
so concurrent code paths cannot collectively exceed published rate limits.

The limiters are intentionally conservative defaults; callers may override via
``configure_rate_limit``.
"""

from __future__ import annotations

import asyncio
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Iterator
from urllib.parse import urlparse


@dataclass
class HostPolicy:
    max_rate: float  # requests per ``time_period`` seconds
    time_period: float = 1.0


# Conservative defaults. NCBI without API key: 3 rps. Crossref polite pool: ~50 rpm.
# Unpaywall: 100k/day per email, low burst; bioRxiv/EuropePMC: no published limit
# but be polite.
_DEFAULT_POLICIES: dict[str, HostPolicy] = {
    "api.deepseek.com": HostPolicy(max_rate=4, time_period=1.0),
    "eutils.ncbi.nlm.nih.gov": HostPolicy(max_rate=3, time_period=1.0),
    "api.crossref.org": HostPolicy(max_rate=5, time_period=1.0),
    "api.unpaywall.org": HostPolicy(max_rate=5, time_period=1.0),
    "www.ebi.ac.uk": HostPolicy(max_rate=5, time_period=1.0),
    "europepmc.org": HostPolicy(max_rate=5, time_period=1.0),
    "api.biorxiv.org": HostPolicy(max_rate=3, time_period=1.0),
    "api.semanticscholar.org": HostPolicy(max_rate=1, time_period=1.0),
}

_policies: dict[str, HostPolicy] = dict(_DEFAULT_POLICIES)
_lock = threading.Lock()
_thread_limiters: dict[str, "_ThreadTokenBucket"] = {}
_async_limiters: dict[str, object] = {}


def configure_rate_limit(host: str, *, max_rate: float, time_period: float = 1.0) -> None:
    """Override the policy for ``host``. Resets the cached limiters."""

    with _lock:
        _policies[host.lower()] = HostPolicy(max_rate=max_rate, time_period=time_period)
        _thread_limiters.pop(host.lower(), None)
        _async_limiters.pop(host.lower(), None)


def _host_from_url(url: str) -> str:
    parsed = urlparse(url)
    return (parsed.hostname or "unknown").lower()


class _ThreadTokenBucket:
    """A simple token-bucket limiter usable from synchronous threads."""

    def __init__(self, max_rate: float, time_period: float) -> None:
        self.capacity = max(1.0, float(max_rate))
        self.refill_rate = self.capacity / max(time_period, 1e-6)
        self._tokens = self.capacity
        self._last = time.monotonic()
        self._cv = threading.Condition()

    def _refill(self, now: float) -> None:
        elapsed = max(0.0, now - self._last)
        self._tokens = min(self.capacity, self._tokens + elapsed * self.refill_rate)
        self._last = now

    def acquire(self) -> None:
        with self._cv:
            while True:
                now = time.monotonic()
                self._refill(now)
                if self._tokens >= 1.0:
                    self._tokens -= 1.0
                    return
                missing = 1.0 - self._tokens
                wait = missing / self.refill_rate
                self._cv.wait(timeout=wait + 0.005)


def _get_thread_limiter(host: str) -> _ThreadTokenBucket:
    host = host.lower()
    with _lock:
        limiter = _thread_limiters.get(host)
        if limiter is not None:
            return limiter
        policy = _policies.get(host, HostPolicy(max_rate=2.0, time_period=1.0))
        limiter = _ThreadTokenBucket(policy.max_rate, policy.time_period)
        _thread_limiters[host] = limiter
        return limiter


@contextmanager
def rate_limited(url: str) -> Iterator[None]:
    """Block until the shared per-host token bucket grants a token."""

    limiter = _get_thread_limiter(_host_from_url(url))
    limiter.acquire()
    yield


def get_async_limiter(host_or_url: str):
    """Lazily instantiate an ``aiolimiter.AsyncLimiter`` for ``host``."""

    host = _host_from_url(host_or_url) if "/" in host_or_url else host_or_url.lower()
    with _lock:
        limiter = _async_limiters.get(host)
        if limiter is not None:
            return limiter
        policy = _policies.get(host, HostPolicy(max_rate=2.0, time_period=1.0))
        try:
            from aiolimiter import AsyncLimiter  # type: ignore[import-not-found]
        except ImportError:  # pragma: no cover - aiolimiter is a hard dep but be lenient
            limiter = _NullAsyncLimiter()
        else:
            limiter = AsyncLimiter(policy.max_rate, policy.time_period)
        _async_limiters[host] = limiter
        return limiter


class _NullAsyncLimiter:
    async def __aenter__(self):  # pragma: no cover
        await asyncio.sleep(0)
        return self

    async def __aexit__(self, exc_type, exc, tb):  # pragma: no cover
        return False
