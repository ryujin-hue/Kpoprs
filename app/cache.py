import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any


def _clone(value: Any) -> Any:
    """Shallow-copy containers so callers cannot mutate cached entries."""
    if isinstance(value, list):
        return list(value)
    if isinstance(value, dict):
        return dict(value)
    return value


class TTLCache:
    """In-memory TTL cache with duplicate-request protection.

    Cloudflare Python Workers can serve requests from the same isolate on
    different event loops. This cache avoids loop-bound asyncio primitives and
    never shares a Future between requests: plain dict/set access is atomic on
    the event loop, and concurrent callers wait by polling the cache instead of
    awaiting another request's asyncio object.
    """

    def __init__(self, ttl_seconds: int = 900, max_entries: int = 500) -> None:
        self.ttl_seconds = max(1, int(ttl_seconds))
        self.max_entries = max(1, int(max_entries))
        self._items: dict[str, tuple[float, Any]] = {}
        self._inflight: set[str] = set()

    def _purge_expired(self, now: float) -> None:
        expired = [key for key, (expires_at, _) in self._items.items() if expires_at <= now]
        for key in expired:
            self._items.pop(key, None)

    async def get(self, key: str) -> Any | None:
        item = self._items.get(key)
        if item is None:
            return None
        expires_at, value = item
        if expires_at <= time.monotonic():
            self._items.pop(key, None)
            return None
        return _clone(value)

    async def set(self, key: str, value: Any) -> None:
        now = time.monotonic()
        self._purge_expired(now)
        while len(self._items) >= self.max_entries:
            oldest = min(self._items, key=lambda item_key: self._items[item_key][0])
            self._items.pop(oldest, None)
        self._items[key] = (now + self.ttl_seconds, _clone(value))

    async def clear(self) -> None:
        self._items.clear()
        self._inflight.clear()

    async def get_or_load(
        self,
        key: str,
        loader: Callable[[], Awaitable[Any]],
        *,
        wait_timeout: float = 30.0,
        poll_interval: float = 0.05,
    ) -> Any:
        """Return a cached value or run one loader while concurrent callers wait."""
        cached = await self.get(key)
        if cached is not None:
            return cached

        if key in self._inflight:
            deadline = time.monotonic() + max(0.0, wait_timeout)
            while key in self._inflight and time.monotonic() < deadline:
                await asyncio.sleep(poll_interval)
                cached = await self.get(key)
                if cached is not None:
                    return cached
            # The previous loader finished without a value or timed out. Fall
            # through and load this request on its own.

        self._inflight.add(key)
        try:
            value = await loader()
            await self.set(key, value)
            return _clone(value)
        finally:
            self._inflight.discard(key)
