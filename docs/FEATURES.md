# Features

One line per capability. Status: planned · wip · shipped · deprecated.

| id | status | summary | path | depends_on | conflicts_with | ssot |
|---|---|---|---|---|---|---|
| health-probes | shipped | `GET /healthz` liveness (never the DB), `GET /readyz` readiness with DB `SELECT 1` (no auth, ever) | main.py | database | — | main.py `healthz`, `readyz` |
| probe-log-filter | shipped | Probe requests left out of the uvicorn access log | main.py | health-probes | — | main.py `ProbeAccessLogFilter` |
| landing-page | shipped | Static HTML page at `/` | main.py | — | — | main.py `index` |
| api-info | shipped | `GET /api/info`: version + linked components as yes/no, never values | main.py | — | — | main.py `info` |
| api-docs | shipped | `/docs`, `/redoc`, `/openapi.json`; off with `API_DOCS_ENABLED=false` | main.py | — | — | main.py `api_docs_settings` |
| security-headers | shipped | nosniff, no framing, referrer policy on every response | main.py | — | — | main.py `SECURITY_HEADERS` |
| database | shipped | Shared SQLAlchemy engine from `DATABASE_URL`, pool from `DB_POOL_MAX`, migrate-once at startup under an advisory lock | app/ | postgres | — | app/db.py, app/migrate.py |
| tracker | planned | Projects, epics, requirements, sprints, test cases, test runs | — | postgres | — | — |
