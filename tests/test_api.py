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
