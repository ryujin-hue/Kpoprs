from fastapi.testclient import TestClient

from app.main import app


def test_root():
    with TestClient(app) as client:
        response = client.get("/")
    assert response.status_code == 200
    assert response.json()["docs"] == "/docs"


def test_health():
    with TestClient(app) as client:
        response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_invalid_page_size():
    with TestClient(app) as client:
        response = client.get("/media?per_page=500")
    assert response.status_code == 422


def test_search_requires_query():
    with TestClient(app) as client:
        response = client.get("/search")
    assert response.status_code == 422


def test_profile_subtypes_are_explicit():
    with TestClient(app) as client:
        response = client.get("/profile-subtypes")
    assert response.status_code == 200
    assert "girlsplanet999" in response.json()["supported_subtypes"]


def test_profile_search_validates_subtype(monkeypatch):
    async def fake_search(query, page, per_page, subtype=None):
        return [{"title": query, "subtype": subtype}]

    monkeypatch.setattr("app.main.client.search", fake_search)
    with TestClient(app) as client:
        response = client.get("/profiles/search?q=Kim&subtype=girlsplanet999")
    assert response.status_code == 200
    assert response.json() == [{"title": "Kim", "subtype": "girlsplanet999"}]


def test_profile_search_rejects_unknown_subtype():
    with TestClient(app) as client:
        response = client.get("/profiles/search?q=Kim&subtype=not-real")
    assert response.status_code == 422
