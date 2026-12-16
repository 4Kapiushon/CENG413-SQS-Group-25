"""Unit tests for the first release. Run with:  pytest"""
import logging

import pytest
from fastapi import FastAPI, Response
from fastapi.testclient import TestClient

from main import SECURITY_HEADERS, SecurityHeadersMiddleware, api_docs_settings, app

client = TestClient(app)


def test_healthz_returns_200():
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_readyz_returns_200_without_a_database(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    response = client.get("/readyz")
    assert response.status_code == 200
    assert response.json() == {"status": "ready", "database": "not configured"}


def test_index_page_is_served():
    response = client.get("/")
    assert response.status_code == 200
    assert "tracker" in response.text.lower()
    assert "<h1>SQS Tracker · Group 25</h1>" in response.text


def test_info_reports_linked_components_without_leaking_values(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgres://user:topsecret@db/app")
    monkeypatch.delenv("REDIS_URL", raising=False)

    response = client.get("/api/info")

    assert response.status_code == 200
    assert response.json()["components"] == {"postgres": True, "redis": False}
    assert "topsecret" not in response.text


def _log_access(path: str) -> None:
    """Writes an access line the same way uvicorn does."""
    logging.getLogger("uvicorn.access").info(
        '%s - "%s %s HTTP/%s" %d', "10.0.0.1:1234", "GET", path, "1.1", 200
    )


@pytest.mark.parametrize("path", ["/healthz", "/readyz", "/readyz?full=1"])
def test_probe_requests_are_not_access_logged(caplog, path):
    with caplog.at_level(logging.INFO, logger="uvicorn.access"):
        _log_access(path)
    assert caplog.records == []


@pytest.mark.parametrize("path", ["/", "/api/info", "/healthz-other"])
def test_other_requests_are_still_access_logged(caplog, path):
    with caplog.at_level(logging.INFO, logger="uvicorn.access"):
        _log_access(path)
    assert len(caplog.records) == 1
    assert path in caplog.records[0].getMessage()


def test_api_docs_are_on_by_default():
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 200


@pytest.mark.parametrize("value", ["false", "0", "no", "off", " FALSE "])
def test_api_docs_can_be_turned_off(value):
    docs_off = TestClient(FastAPI(**api_docs_settings({"API_DOCS_ENABLED": value})))
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert docs_off.get(path).status_code == 404


@pytest.mark.parametrize("value", ["true", "1", "yes", ""])
def test_api_docs_stay_on_for_other_values(value):
    assert api_docs_settings({"API_DOCS_ENABLED": value}) == {}


@pytest.mark.parametrize("path", ["/", "/api/info", "/healthz", "/readyz", "/docs", "/no-such-page"])
def test_security_headers_on_every_response(path):
    response = client.get(path)
    for name, value in SECURITY_HEADERS.items():
        assert response.headers[name] == value


def test_security_headers_do_not_override_a_route_header():
    custom = FastAPI()
    custom.add_middleware(SecurityHeadersMiddleware)

    @custom.get("/framed")
    def framed(response: Response) -> dict:
        response.headers["X-Frame-Options"] = "SAMEORIGIN"
        return {}

    response = TestClient(custom).get("/framed")
    assert response.headers["X-Frame-Options"] == "SAMEORIGIN"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
