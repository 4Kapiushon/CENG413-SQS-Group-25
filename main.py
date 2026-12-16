"""Requirements / sprints / tests tracker - first release (skeleton).

This first version only proves the platform contract works end to end:
  - /healthz and /readyz return 200 (VibeHub probes them)
  - the app listens on PORT (default 8080, the service port in VibeHub)
  - all configuration comes from environment variables, nothing is hardcoded
  - the process shuts down gracefully on SIGTERM (uvicorn handles the signal;
    we only set how long it may wait for in-flight requests)

Phase 1 adds the database layer (app/db.py) and migrations that run once at
startup (app/migrate.py). The tracker features (projects, epics, requirements,
sprints, test cases, test runs) follow in the phases in docs/DECISIONS.md.
"""
import logging
import os
from contextlib import asynccontextmanager

from pathlib import Path

from fastapi import FastAPI, Response
from fastapi.responses import FileResponse, HTMLResponse
from starlette.datastructures import MutableHeaders

from app import api, api_auth, api_evidence, api_sprints, api_testcases, db
from app.body_limit import BodySizeLimitMiddleware

logger = logging.getLogger("app")

# --- Logging -----------------------------------------------------------------
# VibeHub probes /healthz and /readyz every 10 seconds. Logging each probe would
# write ~17,000 access lines a day per replica and bury the real requests, so
# those two paths are left out of the access log. Failed probes still show up
# as Kubernetes events on the pod.

PROBE_PATHS = {"/healthz", "/readyz"}


class ProbeAccessLogFilter(logging.Filter):
    """Drops uvicorn access-log lines for the health probe paths."""

    def filter(self, record: logging.LogRecord) -> bool:
        # uvicorn logs: '%s - "%s %s HTTP/%s" %d' with
        # args = (client, method, path_with_query, http_version, status)
        args = record.args
        if isinstance(args, tuple) and len(args) >= 3:
            path = str(args[2]).split("?", 1)[0]
            if path in PROBE_PATHS:
                return False
        return True


# Filters stay on the logger when uvicorn applies its logging config.
logging.getLogger("uvicorn.access").addFilter(ProbeAccessLogFilter())

# --- App ---------------------------------------------------------------------
# The interactive API docs (/docs, /redoc, /openapi.json) are on by default.
# Set API_DOCS_ENABLED=false (or 0 / no / off) to hide them, e.g. once the
# tracker endpoints should not be listed publicly.

def api_docs_settings(env=os.environ) -> dict:
    """FastAPI arguments for the API docs pages, read from API_DOCS_ENABLED."""
    value = env.get("API_DOCS_ENABLED", "true").strip().lower()
    if value in {"false", "0", "no", "off"}:
        return {"docs_url": None, "redoc_url": None, "openapi_url": None}
    return {}  # FastAPI defaults: /docs, /redoc, /openapi.json


@asynccontextmanager
async def lifespan(app: FastAPI):
    yield
    # Shutdown (after uvicorn has drained in-flight requests): close DB connections.
    db.dispose_engine()


app = FastAPI(
    title="CENG413 SQS Group 25 - Tracker",
    lifespan=lifespan,
    **api_docs_settings(),
)


# --- Security headers --------------------------------------------------------
# Added to every response. Kept minimal on purpose: no script/style policy, so
# the /docs pages (which load their assets from a CDN) keep working.

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": "frame-ancestors 'none'",
}


class SecurityHeadersMiddleware:
    """Plain ASGI middleware: sets SECURITY_HEADERS unless a route already set one."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in SECURITY_HEADERS.items():
                    if name not in headers:
                        headers[name] = value
            await send(message)

        await self.app(scope, receive, send_with_headers)


# Request bodies over 64 KiB (2 MiB for a test case's steps or an evidence file) get
# 413 before any route reads them (app/body_limit.py). Added before the security headers,
# so its 413 gets them too.
app.add_middleware(BodySizeLimitMiddleware)
app.add_middleware(SecurityHeadersMiddleware)


# --- Health probes -----------------------------------------------------------
# Registered before the other routes, because VibeHub calls them to decide
# whether the container is alive (liveness) and may receive traffic
# (readiness). They must never sit behind auth; the security-headers middleware
# above only adds headers and never blocks a request.

@app.get("/healthz")
def healthz() -> dict:
    """Liveness: the process is up and can answer.

    Never touches the database: a database outage must not make Kubernetes
    restart healthy pods.
    """
    return {"status": "ok"}


@app.get("/readyz")
def readyz(response: Response) -> dict:
    """Readiness: the app can serve requests.

    With a database linked, runs SELECT 1 (1 s timeout); on failure answers 503
    so the pod gets no traffic until the database is back (it is not restarted).
    """
    if not db.database_configured():
        return {"status": "ready", "database": "not configured"}
    try:
        db.check_database()
    except Exception as exc:  # any failure means "not ready"; never leak details
        logger.warning("Readiness: database check failed (%s)", type(exc).__name__)
        response.status_code = 503
        return {"status": "not ready", "database": "unavailable"}
    return {"status": "ready", "database": "ok"}


# --- Pages / API -------------------------------------------------------------

@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        "<title>Tracker</title></head><body>"
        "<h1>Requirements, sprints and tests tracker</h1>"
        "<p>CENG413 term project - SQS Group 25.</p>"
        "<p><a href='/tracker'>Open the tracker</a> (projects, epics, requirements, test cases, runs, sprints and the board)</p>"
        "</body></html>"
    )


TRACKER_PAGE = Path(__file__).resolve().parent / "app" / "static" / "tracker.html"


@app.get("/tracker", include_in_schema=False)
def tracker_page() -> FileResponse:
    """The tracker UI: one static page that calls the /api endpoints."""
    return FileResponse(TRACKER_PAGE, media_type="text/html")


# Every /api data route needs a login (app/auth.py); /api/auth/register and /login
# create one. /healthz, /readyz, /, /tracker and /api/info stay public.
app.include_router(api_auth.router)
app.include_router(api_auth.members)
app.include_router(api.router)
app.include_router(api_testcases.router)
app.include_router(api_sprints.router)
app.include_router(api_evidence.router)


@app.get("/api/info")
def info() -> dict:
    """Which platform components are linked. Shows only yes/no, never values,
    because the values (connection strings) are secrets."""
    return {
        "app": "tracker",
        "version": os.environ.get("APP_VERSION", "dev"),
        "components": {
            "postgres": bool(os.environ.get("DATABASE_URL")),
            "redis": bool(os.environ.get("REDIS_URL")),
        },
    }


# --- Entry point -------------------------------------------------------------

if __name__ == "__main__":
    import uvicorn

    from app.migrate import migrate_on_startup

    logging.basicConfig(level=logging.INFO, format="%(levelname)-9s %(name)s: %(message)s")
    # Before the server starts listening: apply pending migrations once (under a
    # Postgres advisory lock, so replicas starting together do not race). If this
    # fails, the process exits and Kubernetes restarts the pod.
    migrate_on_startup()

    # The platform does not inject PORT, so 8080 is our fallback.
    port = int(os.environ.get("PORT", "8080"))
    uvicorn.run(
        "main:app",
        host="0.0.0.0",
        port=port,
        timeout_graceful_shutdown=20,  # seconds to finish in-flight requests on SIGTERM
    )
