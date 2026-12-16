"""Request body limits (app/body_limit.py). No database needed: a body over the limit is
refused before any route, login check or database call."""
import asyncio
import json

import pytest

import main
from app import body_limit, db
from app.body_limit import DEFAULT_LIMIT, LARGE_LIMIT, limit_for
from conftest import new_client

URL = "/api/auth/login"  # public, and reads a JSON body: the worst case before the cap


@pytest.fixture(autouse=True)
def dummy_database(monkeypatch):
    """A database that is never reached: refused bodies stop before it, others at 401/422."""
    monkeypatch.setenv("DATABASE_URL", "postgres://u:p@localhost:1/none")
    db.dispose_engine()
    yield
    db.dispose_engine()


def _post(size: int, url: str = URL, method: str = "POST"):
    return new_client().request(method, url, content=b"a" * size,
                                headers={"Content-Type": "application/json", "Origin": "https://testserver"})


def test_a_body_over_64_kib_is_refused_with_413_and_security_headers():
    response = _post(DEFAULT_LIMIT + 1)
    assert response.status_code == 413
    assert response.json() == {"detail": "The request body is larger than 64 KiB."}
    assert response.headers["X-Content-Type-Options"] == "nosniff"


def test_a_body_of_exactly_64_kib_reaches_the_route():
    assert _post(DEFAULT_LIMIT).status_code == 422  # read and parsed: not valid JSON


def test_a_body_sent_in_chunks_without_content_length_is_counted():
    def chunks():
        for _ in range(DEFAULT_LIMIT // 1024 + 1):
            yield b"a" * 1024

    response = new_client().post(URL, content=chunks(), headers={"Content-Type": "application/json"})
    assert response.status_code == 413


def _run_asgi(headers, chunks, path=URL):
    """Calls the real app with hand-made ASGI events; returns (status, body, bytes the app read)."""
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
             "scheme": "https", "path": path, "raw_path": path.encode(), "root_path": "",
             "query_string": b"", "headers": headers, "client": ("test", 1), "server": ("testserver", 443)}
    events = [{"type": "http.request", "body": c, "more_body": i < len(chunks) - 1} for i, c in enumerate(chunks)]
    sent, read = [], [0]

    async def receive():
        event = events.pop(0) if events else {"type": "http.disconnect"}
        read[0] += len(event.get("body", b""))
        return event

    async def send(event):
        sent.append(event)

    asyncio.run(main.app(scope, receive, send))
    status = next(e["status"] for e in sent if e["type"] == "http.response.start")
    body = b"".join(e.get("body", b"") for e in sent if e["type"] == "http.response.body")
    return status, json.loads(body), read[0]


def test_a_content_length_that_lies_does_not_get_past_the_limit():
    chunks = [b"a" * 32 * 1024] * 4  # 128 KiB, announced as 10 bytes
    status, body, read = _run_asgi([(b"content-type", b"application/json"), (b"content-length", b"10")], chunks)
    assert status == 413 and body == {"detail": "The request body is larger than 64 KiB."}
    assert read <= DEFAULT_LIMIT + 32 * 1024  # stopped at the first chunk past the limit


def test_a_too_large_content_length_is_refused_without_reading_the_body():
    status, _, read = _run_asgi([(b"content-length", str(DEFAULT_LIMIT + 1).encode())], [b"a" * 10])
    assert status == 413 and read == 0


def test_steps_routes_take_up_to_2_mib():
    assert _post(DEFAULT_LIMIT + 1, "/api/projects/1/test-cases").status_code == 422  # read: not 413
    assert _post(LARGE_LIMIT + 1, "/api/projects/1/test-cases").json() == {
        "detail": "The request body is larger than 2 MiB."}
    assert _post(LARGE_LIMIT + 1, "/api/test-cases/1/steps", "PUT").status_code == 413
    # Only those two: the same paths with another method, or another path, keep 64 KiB.
    assert limit_for("GET", "/api/projects/1/test-cases") == DEFAULT_LIMIT
    assert limit_for("POST", "/api/projects/1/test-cases/2") == DEFAULT_LIMIT
    assert limit_for("POST", "/api/test-cases/1/steps") == DEFAULT_LIMIT


# --- The limits never refuse a valid body -----------------------------------------------

def _largest(schema: dict, defs: dict):
    """The largest valid JSON value for a JSON schema: every string at its maximum length in
    3-byte characters with a newline in each 50 (escaped as 2 bytes), every list at its maximum."""
    if "$ref" in schema:
        return _largest(defs[schema["$ref"].split("/")[-1]], defs)
    options = schema.get("anyOf") or schema.get("oneOf")
    if options:
        return max((_largest(o, defs) for o in options), key=lambda v: len(json.dumps(v, ensure_ascii=False)))
    kind = schema.get("type")
    if "enum" in schema:
        return max(schema["enum"], key=lambda v: len(str(v)))
    if "const" in schema:
        return schema["const"]
    if kind == "object":
        return {name: _largest(prop, defs) for name, prop in schema.get("properties", {}).items()}
    if kind == "array":
        return [_largest(schema["items"], defs)] * schema["maxItems"]
    if kind == "string":
        if schema.get("format") == "date":
            return "2026-12-16"
        # Plain-str fields checked in code (username, password, codes) are at most 128 characters.
        length = schema.get("maxLength", 128)
        return ("€" * 49 + "\n") * (length // 50) + "€" * (length % 50)
    if kind == "integer":
        return 9223372036854775807
    if kind == "boolean":
        return False
    if kind == "null":
        return None
    raise AssertionError(f"unhandled schema {schema}")


def test_the_largest_valid_body_of_every_route_fits_its_limit():
    spec = main.app.openapi()
    defs = spec["components"]["schemas"]
    checked = {}
    for path, operations in spec["paths"].items():
        for method, operation in operations.items():
            content = operation.get("requestBody", {}).get("content", {}).get("application/json")
            if not content:
                continue
            largest = json.dumps(_largest(content["schema"], defs), ensure_ascii=False).encode()
            concrete = "/".join("123456789" if part.startswith("{") else part for part in path.split("/"))
            limit = limit_for(method.upper(), concrete)
            assert len(largest) <= limit, (method, path, len(largest), limit)
            checked[(method, path)] = len(largest)
    assert len(checked) >= 15  # 19 routes take a JSON body today
    # The 64 KiB limit is enough for everything but the steps (about 1.2 MB at most).
    big = {key for key, size in checked.items() if size > DEFAULT_LIMIT}
    assert big == {("post", "/api/projects/{project_id}/test-cases"), ("put", "/api/test-cases/{test_case_id}/steps")}


def test_the_large_routes_match_real_endpoints():
    """A typo in a pattern would silently give the steps routes 64 KiB."""
    paths = main.app.openapi()["paths"]
    for method, pattern in body_limit.LARGE_BODY_ROUTES:
        matches = [p for p, ops in paths.items() if method.lower() in ops
                   and pattern.fullmatch("/".join("1" if s.startswith("{") else s for s in p.split("/")))]
        assert len(matches) == 1, (method, pattern.pattern, matches)
