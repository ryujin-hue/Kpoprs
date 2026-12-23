import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from app.main import app

MEDIA_URL = "https://dbkpop.com/wp-json/wp/v2/media"
TYPES_URL = "https://dbkpop.com/wp-json/wp/v2/types"


def wp_media(**overrides):
    record = {
        "id": 1,
        "slug": "card-1",
        "title": {"rendered": "Card 1"},
        "link": "https://dbkpop.com/media/card-1/",
        "source_url": "https://dbkpop.com/wp-content/uploads/card1.jpg",
        "media_details": {
            "sizes": {
                "large": {"source_url": "https://dbkpop.com/wp-content/uploads/card1-large.jpg"}
            }
        },
        "_embedded": {"author": [{"name": "DBKPOP"}]},
    }
    record.update(overrides)
    return record


def test_root():
    with TestClient(app) as client:
        response = client.get("/")
    body = response.json()
    assert response.status_code == 200
    assert body["ok"] is True
    assert body["data"]["docs"] == "/docs"
    assert body["source"] == "Kpoprs"


def test_health():
    with TestClient(app) as client:
        response = client.get("/health")
    body = response.json()
    assert response.status_code == 200
    assert body["ok"] is True
    assert body["data"]["status"] == "ok"
    assert body["data"]["upstream"] == "https://dbkpop.com"


def test_cors_allows_starpop_next_origin():
    with TestClient(app) as client:
        response = client.get(
            "/health", headers={"Origin": "https://starpop-next.pages.dev"}
        )
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "https://starpop-next.pages.dev"


def test_invalid_page_size():
    with respx.mock, TestClient(app) as client:
        response = client.get("/media?per_page=500")
    assert response.status_code == 400
    body = response.json()
    assert body["ok"] is False
    assert body["error"]["code"] == "INVALID_REQUEST"


def test_invalid_page_number():
    with TestClient(app) as client:
        response = client.get("/media?page=0&per_page=5")
        non_numeric = client.get("/media?page=abc")
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "INVALID_REQUEST"
    assert non_numeric.status_code == 400
    assert non_numeric.json()["error"]["code"] == "INVALID_REQUEST"


def test_search_requires_query():
    with TestClient(app) as client:
        response = client.get("/search")
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "INVALID_REQUEST"


@respx.mock
def test_media_success_envelope_and_image_integrity():
    records = [
        wp_media(),
        wp_media(
            id=2,
            slug="card-2",
            source_url=None,
            link="https://dbkpop.com/media/card-2/",
            media_details={
                "sizes": {
                    "thumbnail": {"source_url": "https://dbkpop.com/uploads/card2-thumb.jpg"},
                    "large": {"source_url": "https://dbkpop.com/uploads/card2-large.jpg"},
                }
            },
            _embedded=None,
        ),
        wp_media(id=3, slug="card-3", source_url=None, media_details={}, _embedded="odd"),
        wp_media(
            id=4,
            slug="card-4",
            source_url=None,
            media_details={},
            _embedded=["not", "a", "dict"],
        ),
    ]
    route = respx.get(MEDIA_URL).mock(return_value=httpx.Response(200, json=records))

    with TestClient(app) as client:
        response = client.get("/media?page=1&per_page=5")

    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["source"] == "DBKPOP"
    assert body["count"] == 4
    assert body["data"] == body["items"]
    assert len(body["data"]) == 4

    first = body["data"][0]
    assert first["image_url"] == "https://dbkpop.com/wp-content/uploads/card1.jpg"
    assert first["source_url"] == "https://dbkpop.com/wp-content/uploads/card1.jpg"
    assert first["title"] == {"rendered": "Card 1"}
    assert first["attribution"] == {
        "source": "DBKPOP",
        "link": "https://dbkpop.com/media/card-1/",
        "author": "DBKPOP",
    }

    second = body["data"][1]
    assert second["image_url"] == "https://dbkpop.com/uploads/card2-large.jpg"
    assert second["attribution"]["link"] == "https://dbkpop.com/media/card-2/"

    # Records without usable image data must not get a fake placeholder URL.
    assert body["data"][2]["image_url"] is None
    assert body["data"][3]["image_url"] is None
    assert route.call_count == 1
    assert route.calls[0].request.url.params["page"] == "1"
    assert route.calls[0].request.url.params["per_page"] == "5"


@respx.mock
def test_media_empty_results():
    respx.get(MEDIA_URL).mock(return_value=httpx.Response(200, json=[]))
    with TestClient(app) as client:
        response = client.get("/media?page=1&per_page=5")
    assert response.status_code == 200
    body = response.json()
    assert body == {
        "ok": True,
        "data": [],
        "count": 0,
        "source": "DBKPOP",
        "items": [],
    }


@respx.mock
def test_profile_subtypes_are_explicit():
    with TestClient(app) as client:
        response = client.get("/profile-subtypes")
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert "girlsplanet999" in body["data"]["supported_subtypes"]


@respx.mock
def test_profile_search_validates_subtype():
    route = respx.get("https://dbkpop.com/wp-json/wp/v2/search").mock(
        return_value=httpx.Response(200, json=[{"id": 1, "title": "Kim"}])
    )
    with TestClient(app) as client:
        response = client.get("/profiles/search?q=Kim&subtype=girlsplanet999")
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["data"] == [{"id": 1, "title": "Kim"}]
    assert route.calls[0].request.url.params["subtype"] == "girlsplanet999"


def test_profile_search_rejects_unknown_subtype():
    with TestClient(app) as client:
        response = client.get("/profiles/search?q=Kim&subtype=not-real")
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "INVALID_REQUEST"


@respx.mock
def test_sources_discovers_public_types():
    respx.get("https://dbkpop.com/wp-json/").mock(
        return_value=httpx.Response(200, json={"namespaces": ["wp/v2", "dbkpop/v1"]})
    )
    respx.get(TYPES_URL).mock(
        return_value=httpx.Response(
            200,
            json={"artist": {"name": "Artists", "rest_base": "artists"}, "bad": "ignored"},
        )
    )
    with TestClient(app) as client:
        response = client.get("/sources")
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["data"]["api_index_namespaces"] == ["wp/v2", "dbkpop/v1"]
    assert body["data"]["post_types"] == {"artist": {"name": "Artists", "rest_base": "artists"}}


@respx.mock
def test_idols_and_groups_report_unsupported_not_500():
    respx.get(TYPES_URL).mock(return_value=httpx.Response(200, json={}))
    with TestClient(app) as client:
        idols = client.get("/idols")
        groups = client.get("/groups")
        idol_detail = client.get("/idols/some-slug")
    for response in (idols, groups, idol_detail):
        assert response.status_code == 501
        body = response.json()
        assert body["ok"] is False
        assert body["error"]["code"] == "NOT_SUPPORTED"


@respx.mock
def test_content_unknown_post_type_is_404():
    respx.get(TYPES_URL).mock(return_value=httpx.Response(200, json={}))
    with TestClient(app) as client:
        response = client.get("/content/not-public")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "NOT_FOUND"


@respx.mock
def test_idol_detail_not_found_when_type_exists():
    respx.get(TYPES_URL).mock(
        return_value=httpx.Response(
            200, json={"artist": {"rest_base": "artists", "rest_namespace": "dbkpop/v1"}}
        )
    )
    respx.get("https://dbkpop.com/wp-json/dbkpop/v1/artists").mock(
        return_value=httpx.Response(200, json=[{"slug": "other"}])
    )
    with TestClient(app) as client:
        response = client.get("/idols/missing")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "NOT_FOUND"


def assert_safe_upstream_error(response, status, code):
    assert response.status_code == status
    body = response.json()
    assert set(body) == {"ok", "error"}
    assert body["ok"] is False
    assert body["error"]["code"] == code
    assert isinstance(body["error"]["message"], str)
    assert "Traceback" not in response.text
    assert "DBKPOP_API" not in response.text


@respx.mock
def test_upstream_timeout_returns_504():
    respx.get(MEDIA_URL).mock(side_effect=httpx.ReadTimeout("timeout"))
    with TestClient(app) as client:
        response = client.get("/media?page=1&per_page=5")
    assert_safe_upstream_error(response, 504, "UPSTREAM_TIMEOUT")


@respx.mock
def test_upstream_403_returns_safe_error():
    route = respx.get(MEDIA_URL).mock(return_value=httpx.Response(403, text="Just a moment..."))
    with TestClient(app) as client:
        response = client.get("/media?page=1&per_page=5")
    assert_safe_upstream_error(response, 503, "UPSTREAM_ACCESS_DENIED")
    # Must not retry or attempt to bypass the refusal.
    assert route.call_count == 1


@respx.mock
def test_upstream_429_returns_429_without_retry():
    route = respx.get(MEDIA_URL).mock(return_value=httpx.Response(429))
    with TestClient(app) as client:
        response = client.get("/media?page=1&per_page=5")
    assert_safe_upstream_error(response, 429, "UPSTREAM_RATE_LIMITED")
    assert route.call_count == 1


@respx.mock
def test_upstream_5xx_returns_502():
    respx.get(MEDIA_URL).mock(return_value=httpx.Response(503, text="upstream down"))
    with TestClient(app) as client:
        response = client.get("/media?page=1&per_page=5")
    assert_safe_upstream_error(response, 502, "UPSTREAM_ERROR")


@respx.mock
def test_upstream_invalid_json_returns_502():
    respx.get(MEDIA_URL).mock(
        return_value=httpx.Response(200, content=b"<html>not json</html>", headers={"content-type": "text/html"})
    )
    with TestClient(app) as client:
        response = client.get("/media?page=1&per_page=5")
    assert_safe_upstream_error(response, 502, "UPSTREAM_INVALID_RESPONSE")


@respx.mock
def test_upstream_wrong_json_shape_returns_502():
    respx.get(MEDIA_URL).mock(
        return_value=httpx.Response(200, json={"code": "rest_error", "message": "bad"})
    )
    with TestClient(app) as client:
        response = client.get("/media?page=1&per_page=5")
    assert_safe_upstream_error(response, 502, "UPSTREAM_INVALID_RESPONSE")


@respx.mock
def test_upstream_connection_failure_returns_502():
    respx.get(MEDIA_URL).mock(side_effect=httpx.ConnectError("connection refused"))
    with TestClient(app) as client:
        response = client.get("/media?page=1&per_page=5")
    assert_safe_upstream_error(response, 502, "UPSTREAM_CONNECTION_ERROR")


@respx.mock
def test_unexpected_runtime_error_returns_502_not_500():
    respx.get(MEDIA_URL).mock(side_effect=RuntimeError("runtime shim exploded"))
    with TestClient(app) as client:
        response = client.get("/media?page=1&per_page=5")
    assert_safe_upstream_error(response, 502, "UPSTREAM_CONNECTION_ERROR")


@respx.mock
def test_unhandled_internal_error_hides_details(monkeypatch):
    async def broken(*args, **kwargs):
        raise RuntimeError("secret internal state")

    monkeypatch.setattr("app.main.client.media", broken)
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/media?page=1&per_page=5")
    assert_safe_upstream_error(response, 500, "INTERNAL_ERROR")
    assert "secret internal state" not in response.text


@respx.mock
def test_shared_client_survives_repeated_requests_across_lifespans():
    route = respx.get(MEDIA_URL).mock(
        return_value=httpx.Response(200, json=[wp_media()])
    )
    with TestClient(app) as client:
        first = client.get("/media?page=2&per_page=5")
    # The second TestClient runs a new ASGI lifespan cycle, like a new Worker request.
    with TestClient(app) as client:
        second = client.get("/media?page=3&per_page=5")
    assert first.status_code == 200
    assert second.status_code == 200
    assert second.json()["data"][0]["image_url"].startswith("https://dbkpop.com/")
    assert route.call_count == 2


@pytest.mark.parametrize(
    ("path", "expected_source"),
    [
        ("/galleries?page=1&per_page=5", "DBKPOP"),
        ("/search?q=test&page=1&per_page=5", "DBKPOP"),
    ],
)
@respx.mock
def test_other_collection_endpoints_use_envelope(path, expected_source):
    respx.route(method="GET", url__startswith="https://dbkpop.com/wp-json/").mock(
        return_value=httpx.Response(200, json=[{"id": 1}])
    )
    with TestClient(app) as client:
        response = client.get(path)
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["data"] == [{"id": 1}]
    assert body["count"] == 1
    assert body["source"] == expected_source
