# CENG413-SQS-Group-25

[![tests](https://github.com/4Kapiushon/CENG413-SQS-Group-25/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/4Kapiushon/CENG413-SQS-Group-25/actions/workflows/tests.yml)

Group 25 (4 members)

Arsalan Akbar Tunio (220218366)
Mohammad Elsalti (230212301)
Oğuzhan Demirtaş (220212025)
Praneeth Nishshanka Pimburawe Gedara (220218303)

## What this is

CENG413 term project: a tracker for requirements, sprints and tests, built with
Python (FastAPI) and deployed on VibeHub. The current release is the skeleton
(health probes, landing page, `/api/info`, API docs pages) plus the database
layer and migrations (phase 1), projects, epics and requirements (phase 2), and
test cases, runs and the derived status (phase 3), and sprints with the live board
(phase 4), with a page at `/tracker`; optional login and roles follow in the phases in
[`docs/DECISIONS.md`](docs/DECISIONS.md).

Feature list: [`docs/FEATURES.md`](docs/FEATURES.md). Notes for AI agents: [`AGENTS.md`](AGENTS.md).

## On VibeHub

- Live: https://ceng413-220218366-group-25.okan-uni.atptech.services
  (API docs at `/docs` and `/redoc` unless `API_DOCS_ENABLED=false`)
- Service `group-25-web`, port 8080, one replica, linked to the Postgres 16
  component (VibeHub injects `DATABASE_URL`).
- On start, each pod applies pending database migrations before it listens;
  a Postgres advisory lock makes sure only one pod migrates at a time.
  `/readyz` answers 503 while the database is unreachable (no traffic, no
  restart); `/healthz` never touches the database.
- VibeHub builds the `main` branch from GitHub, so push before building.
- Kubernetes probes `GET /healthz` (liveness) and `GET /readyz` (readiness)
  every 10 s. Those requests are left out of the access log on purpose.

## Tracker API

The page at `/tracker` uses these endpoints; `/docs` lists them with their fields.
Demo data only: there is no login yet.

| Endpoint | Does |
|---|---|
| `POST /api/projects`, `GET /api/projects` | create, list |
| `GET` / `PATCH /api/projects/{id}`, `POST …/archive`, `POST …/unarchive` | read, edit, archive |
| `POST` / `GET /api/projects/{id}/epics` (`?priority=`) | create, list epics |
| `GET` / `PATCH /api/epics/{id}`, `POST …/archive`, `POST …/unarchive` | read, edit, archive |
| `POST` / `GET /api/projects/{id}/requirements` (`?epic_id=`) | create, list requirements |
| `GET` / `PATCH /api/requirements/{id}` | read, edit (`"epic_id": null` removes it from its epic) |
| `GET /api/projects/{id}/requirements?status=` | `waiting_for_tests`, `failed` or `verified` |
| `GET /api/requirements/{id}/test-cases` | its linked tests, each with its status |
| `POST` / `GET /api/projects/{id}/test-cases` (`?status=`, `?requirement_id=`) | create (with steps), list |
| `GET` / `PATCH /api/test-cases/{id}`, `PUT …/steps`, `POST …/copy`, `…/archive`, `…/unarchive` | read, edit, replace steps, copy, archive |
| `GET` / `POST /api/test-cases/{id}/requirements`, `POST …/requirements/{rid}/unlink` | linked requirements, link, unlink |
| `POST` / `GET /api/test-cases/{id}/runs` | start a run (copies the steps), run history newest first |
| `GET /api/runs/{id}`, `PATCH /api/runs/{id}/steps/{position}` | a run with its results; set a step's result |
| `POST` / `GET /api/projects/{id}/sprints` (`?state=`) | create, list (each with its live summary) |
| `GET` / `PATCH /api/sprints/{id}`, `POST …/start`, `POST …/close` | read, edit, start, close (planned → active → closed) |
| `POST /api/sprints/{id}/requirements`, `POST …/requirements/{rid}/remove` | put a requirement in the sprint, remove it |
| `GET /api/sprints/{id}/board` | columns Waiting for tests, Failed, Verified; live while open, frozen at close |
| `GET /api/projects/{id}/requirements?sprint_id=` | requirements in a sprint; every requirement shows its open sprint |

- Lists: `?limit=` (default 50, max 200) and `?after=<last id>`; responses are
  `{"items": [...], "next_after": <id or null>}`. Archived items only with `?include_archived=true`.
- Request bodies reject unknown fields (422). Duplicate project name (any case): 409.
  Epic from another project or archived: 422. New items in an archived project: 409.
- Nothing is deleted (ADR-002 in `docs/DECISIONS.md`): there are no `DELETE` endpoints.
  Exceptions (ADR-003): replacing a test case's steps, and unlinking a test case.
- Status is never stored. Every requirement and test case response carries the status
  computed from the latest runs, using the slide 6 rules in `app/status.py` (ADR-003).
  Only the latest run of a test case takes results.
- Sprints (ADR-004): one active sprint per project; a requirement is in at most one open
  sprint; a closed sprint cannot change and its board shows each requirement's status
  at close.

## Run locally

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate      Linux/macOS: source .venv/bin/activate
pip install -r requirements-dev.txt
python main.py            # listens on PORT, default 8080
```

Check it: `http://localhost:8080/healthz` and `/readyz` return 200;
`http://localhost:8080/docs` shows the API docs.

Without `DATABASE_URL` the app starts without a database: migrations are skipped
(with a warning) and `/readyz` reports `"database": "not configured"`. To apply
migrations by hand against the database in `DATABASE_URL`: `python -m app.migrate`.

## Run the tests

```bash
pytest
```

The database integration tests are skipped unless `TEST_DATABASE_URL` points at
a disposable Postgres (they reset its migration history). With Docker:

```bash
docker run --rm -d --name tracker-pg -e POSTGRES_PASSWORD=test -p 127.0.0.1:55432:5432 postgres:16
TEST_DATABASE_URL=postgresql://postgres:test@127.0.0.1:55432/postgres pytest
docker stop tracker-pg    # --rm removes it
```

The `/tracker` page tests run the page's own script in Node.js (any recent version on
`PATH`) to check every URL it requests; without Node they are skipped.

## CI

The tests run in two places; both must be green before a release.

| Where | When | Tests | Time | A failure blocks |
|---|---|---|---|---|
| GitHub Actions (`.github/workflows/tests.yml`) | every push and pull request to `main` | all 160: unit, Postgres 16 integration, Node page tests | about 2 min | nothing by itself: we don't start a VibeHub build of a red commit (AGENTS.md) |
| VibeHub build (`test` stage of the `Dockerfile`) | every build | the 99 that need neither Postgres nor Node (61 skip) | about 10 s | the image: no image is pushed, so nothing can be deployed |

In Actions, `REQUIRE_ALL_TESTS=1` turns any skipped test into a failed run, so a
missing database or Node cannot hide tests behind a green result. The runtime image
copies the app from the `test` stage, so it holds exactly the code that passed;
it contains no tests and no pytest. Test tools are pinned in `requirements-dev.txt`.

**Reading a failure**

- **GitHub:** the badge above and the commit turn red (✗). Open the run under
  *Actions → tests*, step *Run all tests*: pytest's summary lists each
  `FAILED test_file.py::test_name` with its assertion. A list of skipped tests under
  `REQUIRE_ALL_TESTS` means Postgres or Node was missing, not that a test failed.
- **VibeHub:** the build's `build` step is *Failed*. Its log ends with pytest's
  report (`FAILED …`, `1 failed, 98 passed, 61 skipped`), then
  `RUN python -m pytest … did not complete successfully: exit code: 1`. No image is
  pushed and the live release is unchanged. The scans before the build step still run.

Run the same check as VibeHub locally with `docker build .`.

## Configuration (environment variables only)

| Variable | Meaning | Default |
|---|---|---|
| `PORT` | listen port | `8080` |
| `APP_VERSION` | shown by `/api/info` | `dev` |
| `API_DOCS_ENABLED` | `false` / `0` / `no` / `off` hides `/docs`, `/redoc` and `/openapi.json` | on |
| `DATABASE_URL`, `REDIS_URL` | set by VibeHub when a component is linked (secret: never logged) | unset |
| `DB_POOL_MAX` | database connections per pod (keep pods × this under Postgres' limit) | `5` |
| `TEST_DATABASE_URL` | tests only: disposable Postgres for the integration tests | unset |

No secrets are stored in the repository or the Dockerfile. `.env*` files are git-ignored.

## Docker

```bash
docker build -t tracker .
docker run --rm -p 8080:8080 tracker
```

The image is multi-stage, uses pinned dependencies (`requirements.txt`), runs as
the non-root user 65532. Its `test` stage runs the unit tests; a failing test fails
the build (see CI). It has no Docker `HEALTHCHECK`: VibeHub (Kubernetes)
probes `/healthz` and `/readyz` itself. Every response carries basic security
headers (`nosniff`, no framing, a strict referrer policy).

## AI use log

| Tool | Task | What we changed | One mistake it made |
|---|---|---|---|
| Claude | First release: `main.py`, tests, Dockerfile, README | _to be filled in by the team after reviewing_ | _to be filled in by the team_ |
