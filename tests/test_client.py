import pytest

from app.client import DBKpopClient, UpstreamError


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
    try:
        result = await client.content("artist", page=2, per_page=10, search="sample")
    finally:
        await client.close()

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
    try:
        await client.content("artist")
    finally:
        await client.close()

    assert captured["route"] == "wp/v2/artists"


@pytest.mark.asyncio
async def test_content_rejects_unknown_post_type(monkeypatch):
    client = DBKpopClient()

    async def discover_types():
        return {}

    monkeypatch.setattr(client, "discover_types", discover_types)
    try:
        with pytest.raises(UpstreamError) as exc_info:
            await client.content("not-public")
    finally:
        await client.close()

    assert exc_info.value.status_code == 404
