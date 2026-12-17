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
layer and migrations (phase 1), projects, epics and requirements (phase 2),
test cases, runs and the derived status (phase 3), sprints with the live board
(phase 4), login and a role per project (phase 5a) and evidence attachments (phase 5b),
with a page at `/tracker`. The phases are in [`docs/DECISIONS.md`](docs/DECISIONS.md).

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
- To restart the pod, use the **Restart** button on the service's **Runtime** page in VibeHub.
  Deploying the image that is already running again does not restart it.
- Kubernetes probes `GET /healthz` (liveness) and `GET /readyz` (readiness)
  every 10 s. Those requests are left out of the access log on purpose.

## Tracker API

The page at `/tracker` uses these endpoints; `/docs` lists them with their fields.
Every endpoint below needs a login (see Login and roles); without one it answers 401.

| Endpoint | Does |
|---|---|
| `POST /api/auth/register`, `POST /api/auth/login` | create an account (needs the team registration code), log in |
| `POST /api/auth/logout`, `GET /api/auth/me` | log out; who is logged in, with the CSRF token |
| `GET` / `POST /api/projects/{id}/members`, `PATCH …/members/{user_id}`, `POST …/members/{user_id}/remove` | list members; add by username with a role; change a role; remove |
| `POST /api/projects`, `GET /api/projects` | create (you become its PM), list the projects you are a member of (`my_role`) |
| `GET` / `PATCH /api/projects/{id}`, `POST …/archive`, `POST …/unarchive` | read, edit, archive |
| `GET /api/projects/{id}/overview` | counts for the page's tiles: requirements per status (deleted ones skipped), test cases per status (archived ones skipped), the active sprint, requirements per status for each epic that has any |
| `POST` / `GET /api/projects/{id}/epics` (`?priority=`) | create, list epics |
| `GET` / `PATCH /api/epics/{id}`, `POST …/archive`, `POST …/unarchive` | read, edit, archive |
| `POST` / `GET /api/projects/{id}/requirements` (`?epic_id=`) | create, list requirements |
| `GET` / `PATCH` / `DELETE /api/requirements/{id}` | read, edit (`"epic_id": null` removes it from its epic), delete (BA or PM) |
| `GET /api/projects/{id}/requirements?status=` | `waiting_for_tests`, `failed` or `verified` |
| `GET /api/requirements/{id}/test-cases` | its linked tests, each with its status |
| `POST` / `GET /api/projects/{id}/test-cases` (`?status=`, `?requirement_id=`) | create (with steps), list |
| `GET` / `PATCH /api/test-cases/{id}`, `PUT …/steps`, `POST …/copy`, `…/archive`, `…/unarchive` | read, edit, replace steps, copy, archive |
| `GET` / `POST /api/test-cases/{id}/requirements`, `POST …/requirements/{rid}/unlink` | linked requirements, link, unlink |
| `POST` / `GET /api/test-cases/{id}/runs` | start a run (copies the steps), run history newest first |
| `GET /api/runs/{id}`, `PATCH /api/runs/{id}/steps/{position}` | a run with its results; set a step's result |
| `POST /api/runs/{id}/steps/{position}/evidence?name=` | attach a file to a step result (the body is the raw file) |
| `GET /api/runs/{id}/evidence`, `GET /api/evidence/{id}/file`, `POST /api/evidence/{id}/remove` | a run's evidence (names and sizes only), download one file, remove it |
| `POST` / `GET /api/projects/{id}/sprints` (`?state=`) | create, list (each with its live summary) |
| `GET` / `PATCH /api/sprints/{id}`, `POST …/start`, `POST …/close` | read, edit, start, close (planned → active → closed) |
| `POST /api/sprints/{id}/requirements`, `POST …/requirements/{rid}/remove` | put a requirement in the sprint, remove it |
| `GET /api/sprints/{id}/board` | columns Waiting for tests, Failed, Verified; live while open, frozen at close |
| `GET /api/projects/{id}/requirements?sprint_id=` | requirements in a sprint; every requirement shows its open sprint |

- Lists: `?limit=` (default 50, max 200) and `?after=<last id>`; responses are
  `{"items": [...], "next_after": <id or null>}`. Archived items only with `?include_archived=true`.
- Request bodies reject unknown fields (422) and may be at most 64 KiB (2 MiB when they carry a
  test case's steps or an evidence file); a larger body gets 413. Duplicate project name (any case): 409.
  Epic from another project or archived: 422. New items in an archived project: 409.
- Archive instead of delete (ADR-002 in `docs/DECISIONS.md`). Exceptions (ADR-003): replacing
  a test case's steps, and unlinking a test case. The one `DELETE` is a requirement's (ADR-005):
  a soft delete, so it leaves lists, status and links and its open sprint, but stays on
  closed sprints' boards (marked `deleted`).
- Status is never stored. Every requirement and test case response carries the status
  computed from the latest runs, using the slide 6 rules in `app/status.py` (ADR-003).
  Only the latest run of a test case takes results.
- Evidence (ADR-006): PNG, JPEG or PDF, recognised from the file's contents; the name's
  extension must match (else 415). At most 2 MiB per file (413), 5 files per step result,
  25 MiB per project and 100 MiB for the whole tracker (`EVIDENCE_TOTAL_MAX_MIB`). Over a cap:
  409, e.g. "This project's evidence is full: 24.1 of 25 MiB used, and this file needs 1.4 MiB.
  Remove old evidence first." Files are stored in Postgres, so they survive restarts and
  redeploys. Evidence changes only on the latest run of a test case that is not archived.
  Removing a file deletes it.
- Sprints (ADR-004): one active sprint per project; a requirement is in at most one open
  sprint; a closed sprint cannot change and its board shows each requirement's status
  at close.

## Login and roles

Accounts are kept by the app (no SSO provider is configured on VibeHub; ADR-005).

- **Register** with a username, a password (12 to 128 characters) and the team's
  registration code. The code is the `REGISTRATION_CODE` secret in VibeHub's environment
  settings; it is never in the repository. Without it, registration is closed.
- **Passwords** are stored as scrypt hashes. **Sessions** are kept in Postgres (they work
  on every replica and survive restarts): they end after 12 hours unused, after 7 days, or at
  logout. The cookie is `__Host-session` (`HttpOnly`, `Secure`, `SameSite=Lax`).
- **Every write** needs the session's CSRF token in the `X-CSRF-Token` header (from
  `/api/auth/me` or the login response); a write from another site is refused (403).
- **Rate limits:** 5 failed logins per account in 15 minutes, or 10 wrong registration
  codes, answer 429 for 15 minutes.
- Passwords, the registration code and session tokens are never logged.

**A role per project** (course slides 3 and 7). Whoever creates a project is its PM; the PM
adds people who have an account. A project always keeps at least one PM.

| Action | PM | BA | QA |
|---|:-:|:-:|:-:|
| Read anything in the project (lists, status, linked tests, history, board, members) | ✓ | ✓ | ✓ |
| Edit, archive or unarchive the project; add members, change roles, remove members | ✓ | 403 | 403 |
| Create, edit, archive or unarchive epics | ✓ | 403 | 403 |
| Create or edit requirements, including acceptance criteria | 403 | ✓ | 403 |
| **Delete a requirement** | ✓ | ✓ | **403** |
| Create, edit, copy, archive test cases; edit steps; link or unlink requirements | 403 | 403 | ✓ |
| Start a run, set step results | 403 | 403 | ✓ |
| View and download evidence | ✓ | ✓ | ✓ |
| Attach or remove evidence | 403 | 403 | ✓ |
| Create, edit, start or close sprints; add or remove sprint requirements | ✓ | 403 | 403 |

Not a member of the project: 404 (its existence is not revealed). Not logged in: 401.
`/healthz`, `/readyz`, `/`, `/tracker` and `/api/info` need no login.

**Existing data:** projects created before login have no members. Set
`CLAIM_UNOWNED_PROJECTS_FOR` to a username; when that user next logs in (or registers),
they become PM of every project without members. Remove the setting afterwards.

## Run locally

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate      Linux/macOS: source .venv/bin/activate
pip install -r requirements-dev.txt
python main.py            # listens on PORT, default 8080
```

Check it: `http://localhost:8080/healthz` and `/readyz` return 200;
`http://localhost:8080/docs` shows the API docs. To log in on `/tracker`, run with
`DATABASE_URL` set and a `REGISTRATION_CODE` of your choice, then create an account.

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
| GitHub Actions (`.github/workflows/tests.yml`) | every push and pull request to `main` | all 311: unit, Postgres 16 integration, Node page tests | about 3 min | nothing by itself: we don't start a VibeHub build of a red commit (AGENTS.md) |
| VibeHub build (`test` stage of the `Dockerfile`) | every build | the 155 that need neither Postgres nor Node (156 skip) | about 15 s | the image: no image is pushed, so nothing can be deployed |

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
  report (`FAILED …`, `1 failed, 154 passed, 156 skipped`), then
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
| `REGISTRATION_CODE` | team code needed to create an account (secret: set it in VibeHub, never in the repo) | unset: registration closed |
| `CLAIM_UNOWNED_PROJECTS_FOR` | username that becomes PM of projects without members at its next login; remove after use | unset |
| `EVIDENCE_TOTAL_MAX_MIB` | cap for all evidence files in the tracker, in MiB (a positive whole number, or the app does not start); check the Postgres disk before raising it (ADR-006) | `100` |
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

The runtime stage installs Debian's security updates, but the build caches that step. If
the VibeHub image scan blocks on a package that has a published fix (`FINDING:` and
`BLOCK:` in the `image-scan` log), set `APT_REFRESH` in the `Dockerfile` to today's date and
rebuild: the changed step runs the upgrade again.

## AI use log

| Tool | Task | What we changed | One mistake it made |
|---|---|---|---|
| Claude | First release: `main.py`, tests, Dockerfile, README | _to be filled in by the team after reviewing_ | _to be filled in by the team_ |
