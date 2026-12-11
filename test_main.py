"""Unit tests for the first release. Run with:  pytest"""
from fastapi.testclient import TestClient

from main import app

client = TestClient(app)


def test_healthz_returns_200():
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_readyz_returns_200():
    response = client.get("/readyz")
    assert response.status_code == 200
    assert response.json() == {"status": "ready"}


def test_index_page_is_served():
    response = client.get("/")
    assert response.status_code == 200
    assert "tracker" in response.text.lower()


def test_info_reports_linked_components_without_leaking_values(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgres://user:topsecret@db/app")
    monkeypatch.delenv("REDIS_URL", raising=False)

    response = client.get("/api/info")

    assert response.status_code == 200
    assert response.json()["components"] == {"postgres": True, "redis": False}
    assert "topsecret" not in response.text
