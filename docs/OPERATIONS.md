# Running, testing and deploying

Moved from the README: the full local setup, the tests, CI, configuration, Docker and the VibeHub runtime notes.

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
| GitHub Actions (`.github/workflows/tests.yml`) | every push and pull request to `main` | all 355: unit, Postgres 16 integration, Node page tests | about 3 min | nothing by itself: we don't start a VibeHub build of a red commit (AGENTS.md) |
| VibeHub build (`test` stage of the `Dockerfile`) | every build | the 155 that need neither Postgres nor Node (200 skip) | about 15 s | the image: no image is pushed, so nothing can be deployed |

In Actions, `REQUIRE_ALL_TESTS=1` turns any skipped test into a failed run, so a
missing database or Node cannot hide tests behind a green result. The runtime image
copies the app from the `test` stage, so it holds exactly the code that passed;
it contains no tests and no pytest. Test tools are pinned in `requirements-dev.txt`.

**Reading a failure**

- **GitHub:** the README's tests badge and the commit turn red (✗). Open the run under
  *Actions → tests*, step *Run all tests*: pytest's summary lists each
  `FAILED test_file.py::test_name` with its assertion. A list of skipped tests under
  `REQUIRE_ALL_TESTS` means Postgres or Node was missing, not that a test failed.
- **VibeHub:** the build's `build` step is *Failed*. Its log ends with pytest's
  report (`FAILED …`, `1 failed, 154 passed, 200 skipped`), then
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
