import pytest

from app.config import settings
from app.main import client


@pytest.fixture(autouse=True)
def isolate_state(monkeypatch):
    """Clear shared cache/rate state and remove artificial throttle delays."""
    client.cache._items.clear()
    client.cache._inflight.clear()
    client._upstream_locks.clear()
    client._clients.clear()
    client._last_request = 0.0
    monkeypatch.setattr(settings, "upstream_min_interval_seconds", 0.0)
    yield
    client.cache._items.clear()
    client.cache._inflight.clear()
    client._upstream_locks.clear()
    client._clients.clear()
    client._last_request = 0.0
