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
| projects | shipped | Create, edit, archive/unarchive; names unique regardless of case; `/api/projects` | app/api.py | database | hard-delete | app/models.py `Project` |
| epics | shipped | Per project; priority low/medium/high/critical (default medium, filterable); archive/unarchive | app/api.py | projects | hard-delete | app/models.py `Epic` |
| requirements | shipped | Per project, optional epic (same project, not archived), acceptance criteria; filter by epic; soft delete by BA or PM (ADR-005) | app/api.py | projects, epics | hard-delete | app/models.py `Requirement` |
| tracker-page | shipped | `/tracker`: static page with login, members, projects, epics, requirements, test cases, runs with evidence, sprints and the board; sections as tabs (Overview, Members, Epics, Requirements, Test cases, Sprints; open tab in the URL hash, arrow keys, sticky row, counts from the overview, links switch tab, the live board refreshes only on the Sprints tab); overview and sprint stat tiles, a test results bar, a "Saved" note after each change; dark theme; controls by role (textContent only) | app/static/tracker.html | projects, epics, requirements | — | app/static/tracker.html |
| test-cases | shipped | Test cases with ordered steps, copy, archive, links to requirements in the same project | app/api_testcases.py | requirements | hard-delete | app/models.py `TestCase` |
| test-runs | shipped | Runs copy the steps; step results on the latest run only; history newest first | app/api_testcases.py | test-cases | delete-runs | app/models.py `TestRun` |
| derived-status | shipped | Test and requirement status from slide 6, computed when read; requirement `?status=` filter, linked tests | app/status.py | test-runs | stored-status | app/status.py |
| sprints | shipped | Sprints planned → active → closed, one active per project, requirements in one open sprint, live summary | app/api_sprints.py | requirements, derived-status | hard-delete, reopen | app/models.py `Sprint` |
| sprint-board | shipped | Board columns = requirement status; live while open (page reloads every 15 s), frozen at close | app/api_sprints.py | sprints, derived-status | — | app/api_sprints.py `get_board` |
| tracker-charts | shipped | Inline SVG charts on `/tracker` (createElementNS, no library): requirements donut, test case and sprint results stacked bars, a bar per sprint row and per epic, a run history strip in the open test case; numbers also as text, aria-label and segment titles; draw-in once, off under reduced motion | app/static/tracker.html | tracker-page, project-overview | burndown (no status history) | app/static/tracker.html `drawBar`, `drawDonut` |
| project-overview | shipped | `GET /api/projects/{id}/overview`: requirement counts per status (deleted skipped), test case counts per status (archived skipped), the active sprint and requirement counts per epic (archived epics included), for the page's overview tiles and charts; read-only, any member | app/api.py | requirements, test-cases, sprints, derived-status | — | app/api.py `project_overview` |
| ci-tests | shipped | Tests in the pipeline: Dockerfile `test` stage (unit tests; a failure fails the VibeHub build) and GitHub Actions (all tests with Postgres and Node, no skips) | .github/workflows/tests.yml | — | — | Dockerfile `test` stage |
| login-roles | shipped | App accounts (registration code, scrypt), Postgres sessions, CSRF token, rate limits; one role per project (PM/BA/QA), 404/403/401; `CLAIM_UNOWNED_PROJECTS_FOR` | app/auth.py | database, projects | sso-proxy | app/auth.py `ACTIONS` |
| body-limit | shipped | Request bodies over 64 KiB (2 MiB for a test case's steps or an evidence file) get 413 before any route reads them; `Content-Length` and bytes read both checked | app/body_limit.py | — | — | app/body_limit.py `limit_for` |
| evidence | shipped | Evidence files on a step result: PNG/JPEG/PDF checked from the bytes, 2 MiB per file, 5 per step, 25 MiB per project, 100 MiB in all (`EVIDENCE_TOTAL_MAX_MIB`); QA attaches and removes, everyone views; stored in Postgres, contents never in lists | app/api_evidence.py | test-runs, login-roles | object-storage, pod-disk | app/models.py `EvidenceFile` |
