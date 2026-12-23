import asyncio

import httpx
import pytest
import respx

from app.cache import TTLCache
from app.client import DBKpopClient, UpstreamError, normalize_media_item

MEDIA_URL = "https://dbkpop.com/wp-json/wp/v2/media"


@pytest.mark.asyncio
async def test_content_uses_discovered_custom_rest_namespace(monkeypatch):
    client = DBKpopClient()
    captured = {}

    async def discover_types():
        return {"artist": {"rest_base": "artists", "rest_namespace": "dbkpop/v1"}}

    async def collection(route, **kwargs):
        captured["route"] = route
        captured["kwargs"] = kwargs
        return [{"slug": "sample-artist"}]

    monkeypatch.setattr(client, "discover_types", discover_types)
    monkeypatch.setattr(client, "collection", collection)
    result = await client.content("artist", page=2, per_page=10, search="sample")

    assert captured["route"] == "dbkpop/v1/artists"
    assert captured["kwargs"] == {"page": 2, "per_page": 10, "search": "sample"}
    assert result == [{"slug": "sample-artist"}]


@pytest.mark.asyncio
async def test_content_defaults_missing_namespace_to_wp_v2(monkeypatch):
    client = DBKpopClient()
    captured = {}

    async def discover_types():
        return {"artist": {"rest_base": "artists"}}

    async def collection(route, **kwargs):
        captured["route"] = route
        return []

    monkeypatch.setattr(client, "discover_types", discover_types)
    monkeypatch.setattr(client, "collection", collection)
    await client.content("artist")

    assert captured["route"] == "wp/v2/artists"


@pytest.mark.asyncio
async def test_content_rejects_unknown_post_type(monkeypatch):
    client = DBKpopClient()

    async def discover_types():
        return {}

    monkeypatch.setattr(client, "discover_types", discover_types)
    with pytest.raises(UpstreamError) as exc_info:
        await client.content("not-public")

    assert exc_info.value.status_code == 404
    assert exc_info.value.code == "NOT_FOUND"


@pytest.mark.asyncio
async def test_search_passes_public_subtype_filter(monkeypatch):
    client = DBKpopClient()
    captured = {}

    async def collection(route, **kwargs):
        captured["route"] = route
        captured["kwargs"] = kwargs
        return [{"id": 7, "subtype": "girlsplanet999"}]

    monkeypatch.setattr(client, "collection", collection)
    result = await client.search("Kim", page=2, per_page=5, subtype="girlsplanet999")

    assert captured["route"] == "wp/v2/search"
    assert captured["kwargs"] == {
        "page": 2,
        "per_page": 5,
        "search": "Kim",
        "extra": {"type": "post", "subtype": "girlsplanet999"},
    }
    assert result == [{"id": 7, "subtype": "girlsplanet999"}]


@respx.mock
@pytest.mark.asyncio
async def test_cache_miss_then_hit():
    route = respx.get(MEDIA_URL).mock(return_value=httpx.Response(200, json=[{"id": 1}]))
    client = DBKpopClient()

    first = await client.get("wp/v2/media", {"page": 1, "per_page": 5})
    second = await client.get("wp/v2/media", {"per_page": 5, "page": 1})
    third = await client.get("wp/v2/media", {"page": 2, "per_page": 5})

    assert first == [{"id": 1}]
    assert second == [{"id": 1}]
    assert third == [{"id": 1}]
    assert route.call_count == 2


@respx.mock
@pytest.mark.asyncio
async def test_concurrent_requests_share_one_upstream_call():
    calls = 0

    async def handler(request):
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.05)
        return httpx.Response(200, json=[{"id": 1}])

    respx.get(MEDIA_URL).mock(side_effect=handler)
    client = DBKpopClient()

    results = await asyncio.gather(
        *[client.get("wp/v2/media", {"page": 1, "per_page": 5}) for _ in range(6)]
    )

    assert all(result == [{"id": 1}] for result in results)
    assert calls == 1


@respx.mock
@pytest.mark.asyncio
async def test_errors_are_not_cached():
    route = respx.get(MEDIA_URL).mock(
        side_effect=[
            httpx.Response(503),
            httpx.Response(200, json=[{"id": 9}]),
        ]
    )
    client = DBKpopClient()

    with pytest.raises(UpstreamError) as exc_info:
        await client.get("wp/v2/media", {"page": 1, "per_page": 5})
    assert exc_info.value.status_code == 502
    assert exc_info.value.code == "UPSTREAM_ERROR"

    result = await client.get("wp/v2/media", {"page": 1, "per_page": 5})
    assert result == [{"id": 9}]
    assert route.call_count == 2


@respx.mock
@pytest.mark.asyncio
async def test_403_and_429_are_not_retried():
    for status, expected_status, expected_code in (
        (403, 503, "UPSTREAM_ACCESS_DENIED"),
        (429, 429, "UPSTREAM_RATE_LIMITED"),
    ):
        respx.clear()
        route = respx.get(MEDIA_URL).mock(return_value=httpx.Response(status))
        client = DBKpopClient()
        with pytest.raises(UpstreamError) as exc_info:
            await client.media(page=1, per_page=5)
        assert exc_info.value.status_code == expected_status
        assert exc_info.value.code == expected_code
        assert route.call_count == 1


@respx.mock
def test_client_is_safe_across_multiple_event_loops():
    # Workers can reuse one isolate and serve requests on a new event loop.
    route = respx.get(MEDIA_URL).mock(return_value=httpx.Response(200, json=[{"id": 1}]))
    client = DBKpopClient()

    async def call(page):
        return await client.get("wp/v2/media", {"page": page, "per_page": 5})

    assert asyncio.run(call(1)) == [{"id": 1}]
    assert asyncio.run(call(2)) == [{"id": 1}]
    assert route.call_count == 2


@respx.mock
@pytest.mark.asyncio
async def test_media_normalizes_records_and_preserves_source_urls():
    raw = [
        {
            "id": 1,
            "source_url": "https://dbkpop.com/wp-content/uploads/real.jpg",
            "link": "https://dbkpop.com/media/real/",
            "_embedded": {"author": [{"name": "Editor"}]},
        },
        {
            "id": 2,
            "source_url": None,
            "media_details": {
                "sizes": {
                    "medium": {"source_url": "https://dbkpop.com/uploads/medium.jpg"},
                }
            },
            "_embedded": {"wp:featuredmedia": [{"source_url": "https://dbkpop.com/featured.jpg"}]},
        },
        {"id": 3, "title": {"rendered": "No image"}},
    ]
    respx.get(MEDIA_URL).mock(return_value=httpx.Response(200, json=raw))
    client = DBKpopClient()

    rows = await client.media(page=1, per_page=3)

    assert rows[0]["image_url"] == "https://dbkpop.com/wp-content/uploads/real.jpg"
    assert rows[0]["source_url"] == "https://dbkpop.com/wp-content/uploads/real.jpg"
    assert rows[0]["attribution"] == {
        "source": "DBKPOP",
        "link": "https://dbkpop.com/media/real/",
        "author": "Editor",
    }
    assert rows[1]["image_url"] == "https://dbkpop.com/uploads/medium.jpg"
    assert rows[1]["attribution"]["author"] is None
    assert rows[2]["image_url"] is None
    assert "placeholder" not in str(rows[2]).lower()
    # Original metadata is preserved.
    assert rows[2]["title"] == {"rendered": "No image"}


def test_normalize_media_item_handles_odd_shapes():
    assert normalize_media_item("unexpected") == {
        "image_url": None,
        "attribution": {"source": "DBKPOP"},
        "raw": "unexpected",
    }
    assert normalize_media_item({"_embedded": None})["image_url"] is None
    assert normalize_media_item({"_embedded": []})["image_url"] is None
    assert normalize_media_item({"source_url": "javascript:alert(1)"})["image_url"] is None
    assert (
        normalize_media_item({"source_url": "//dbkpop.com/image.jpg"})["image_url"]
        == "https://dbkpop.com/image.jpg"
    )
    nested = normalize_media_item(
        {"_embedded": {"wp:featuredmedia": [{"media_details": {"sizes": "bad"}}]}}
    )
    assert nested["image_url"] is None


def test_ttl_cache_expires_entries():
    async def run():
        cache = TTLCache(ttl_seconds=1, max_entries=2)
        await cache.set("a", {"v": 1})
        assert await cache.get("a") == {"v": 1}
        cache._items["a"] = (0.0, {"v": 1})
        assert await cache.get("a") is None
        await cache.set("b", [1])
        await cache.set("c", [2])
        await cache.set("d", [3])
        assert await cache.get("b") is None
        assert await cache.get("d") == [3]

    asyncio.run(run())
