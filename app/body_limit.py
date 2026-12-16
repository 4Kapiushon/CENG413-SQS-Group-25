"""Request body size limits (docs/DECISIONS.md, ADR-001 runtime rules, "Request body limits").

VibeHub's proxy passes request bodies of at least 30 MiB, and without a limit the app
would read any body into memory before checking it, even on /api/auth/login without a
login. This middleware refuses a body over the limit with 413:
  - at once when Content-Length says it is too big (nothing is read), and
  - while reading, when the bytes received pass the limit (a body sent in chunks
    without Content-Length, or with a Content-Length that lies).

Every body gets DEFAULT_LIMIT, except the routes in LARGE_BODY_ROUTES: their valid
bodies can be bigger (a test case's steps: 100 steps x 2 x 2 000 characters; an evidence
file: 2 MiB, the same as its limit in app/api_evidence.py).
test_body_limit.py checks that the largest valid body of each kind still fits.
"""
import re

from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse

DEFAULT_LIMIT = 64 * 1024
LARGE_LIMIT = 2 * 1024 * 1024

# (method, full-path pattern) of the routes that take LARGE_LIMIT.
LARGE_BODY_ROUTES = [
    ("POST", re.compile(r"/api/projects/\d+/test-cases")),   # create a test case with its steps
    ("PUT", re.compile(r"/api/test-cases/\d+/steps")),       # replace a test case's steps
    ("POST", re.compile(r"/api/runs/\d+/steps/\d+/evidence")),  # attach a file (ADR-006)
]


def limit_for(method: str, path: str) -> int:
    """The largest request body, in bytes, accepted for this method and path."""
    for route_method, pattern in LARGE_BODY_ROUTES:
        if method == route_method and pattern.fullmatch(path):
            return LARGE_LIMIT
    return DEFAULT_LIMIT


def _size(limit: int) -> str:
    return f"{limit // (1024 * 1024)} MiB" if limit >= 1024 * 1024 else f"{limit // 1024} KiB"


def too_large_message(limit: int) -> str:
    return f"The request body is larger than {_size(limit)}."


class BodySizeLimitMiddleware:
    """Plain ASGI middleware; the route never sees more than the limit."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = limit_for(scope["method"], scope["path"])
        message = too_large_message(limit)

        for name, value in scope["headers"]:
            if name == b"content-length":
                try:
                    declared = int(value)
                except ValueError:
                    break  # the server itself rejects a malformed Content-Length
                if declared > limit:
                    await JSONResponse({"detail": message}, status_code=413)(scope, receive, send)
                    return

        received = 0
        response_started = False

        async def limited_receive():
            nonlocal received
            event = await receive()
            if event["type"] == "http.request":
                received += len(event.get("body", b""))
                if received > limit:
                    # FastAPI re-raises Starlette's HTTPException while reading a body,
                    # so its handler answers 413 with this detail.
                    raise HTTPException(413, message)
            return event

        async def tracking_send(event):
            nonlocal response_started
            if event["type"] == "http.response.start":
                response_started = True
            await send(event)

        try:
            await self.app(scope, limited_receive, tracking_send)
        except HTTPException as exc:
            # Only reached if no exception handler answered (a route outside FastAPI's).
            if exc.status_code != 413 or response_started:
                raise
            await JSONResponse({"detail": message}, status_code=413)(scope, receive, send)
