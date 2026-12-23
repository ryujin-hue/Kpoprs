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
    """In-memory TTL cache with single-flight protection.

    Cloudflare Python Workers can serve requests from the same isolate on
    different event loops. This cache avoids loop-bound asyncio primitives:
    plain dict access is atomic on the event loop, and in-flight requests are
    keyed by event loop id so a future is never awaited from another loop.
    """

    def __init__(self, ttl_seconds: int = 900, max_entries: int = 500) -> None:
        self.ttl_seconds = max(1, int(ttl_seconds))
        self.max_entries = max(1, int(max_entries))
        self._items: dict[str, tuple[float, Any]] = {}
        self._inflight: dict[tuple[int, str], asyncio.Future[Any]] = {}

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

    async def get_or_load(self, key: str, loader: Callable[[], Awaitable[Any]]) -> Any:
        """Return a cached value or run exactly one loader for concurrent callers."""
        cached = await self.get(key)
        if cached is not None:
            return cached

        loop = asyncio.get_running_loop()
        flight_key = (id(loop), key)
        existing = self._inflight.get(flight_key)
        if existing is not None:
            return _clone(await asyncio.shield(existing))

        future: asyncio.Future[Any] = loop.create_future()
        self._inflight[flight_key] = future
        try:
            value = await loader()
        except BaseException as exc:
            if not future.done():
                future.set_exception(exc)
                # Mark the exception as retrieved when nobody else is waiting.
                future.exception()
            raise
        else:
            await self.set(key, value)
            if not future.done():
                future.set_result(value)
            return _clone(value)
        finally:
            self._inflight.pop(flight_key, None)
