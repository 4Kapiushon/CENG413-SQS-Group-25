"""Requirements / sprints / tests tracker - first release (skeleton).

This first version only proves the platform contract works end to end:
  - /healthz and /readyz return 200 (VibeHub probes them)
  - the app listens on PORT (default 8080, the service port in VibeHub)
  - all configuration comes from environment variables, nothing is hardcoded
  - the process shuts down gracefully on SIGTERM (uvicorn handles the signal;
    we only set how long it may wait for in-flight requests)

The tracker features (projects, epics, requirements, sprints, test cases,
test runs) are added in later releases.
"""
import os

from fastapi import FastAPI
from fastapi.responses import HTMLResponse

app = FastAPI(title="CENG413 SQS Group 25 - Tracker")


# --- Health probes -----------------------------------------------------------
# Registered first, before any other route or middleware, because VibeHub calls
# them to decide whether the container is alive (liveness) and may receive
# traffic (readiness).

@app.get("/healthz")
def healthz() -> dict:
    """Liveness: the process is up and can answer."""
    return {"status": "ok"}


@app.get("/readyz")
def readyz() -> dict:
    """Readiness: the app can serve requests.

    Later, when a database is linked, this should also check the connection.
    """
    return {"status": "ready"}


# --- Pages / API -------------------------------------------------------------

@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        "<title>Tracker</title></head><body>"
        "<h1>Requirements, sprints and tests tracker</h1>"
        "<p>CENG413 term project - SQS Group 25. First release is running.</p>"
        "</body></html>"
    )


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

    # The platform does not inject PORT, so 8080 is our fallback.
    port = int(os.environ.get("PORT", "8080"))
    uvicorn.run(
        "main:app",
        host="0.0.0.0",
        port=port,
        timeout_graceful_shutdown=20,  # seconds to finish in-flight requests on SIGTERM
    )
