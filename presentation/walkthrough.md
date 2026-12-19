# How we built the tracker (CENG413 SQS Group 25)

The build in the order it happened. Each part is short enough to say out loud.

## 1. Setup and pipeline
We created a VibeHub project (service `group-25-web`) and connected it to the GitHub repo. A release is a pipeline: git-clone, secret-scan, sast, sca, kaniko-build, image-push, image-scan, sbom, sbom-store, build-gate, then a separate Deploy step. We built the pipeline first, so every later change shipped the same way. Say: "we got the delivery path working before the features."

## 2. The base app
Python 3.12 with FastAPI, served by uvicorn. `main.py` starts the app and has the public `/healthz` and `/readyz` probes (readyz also checks the database). `/docs` is the automatic API documentation. `/` is a landing page with a link to `/tracker`.

## 3. The database
Postgres 16 from VibeHub, used through SQLAlchemy, with Alembic migrations in `app/migrations/versions/0001..0006`. Migrations run at startup under an advisory lock, so two pods cannot migrate at once. Design decisions to quote:
- **Status is computed, never stored.** A stored status can disagree with its results; computing it means it cannot.
- **Keyset pagination** for lists, so large lists stay fast.
- **`extra="forbid"` on request models:** unknown fields are rejected instead of ignored.
- **No durable state on the container disk**, because containers are disposable.

## 4. The tracker features
The chain from the course: epic, requirement, test case, step, result.
- The BA writes requirements under epics, with acceptance criteria.
- The PM creates projects and sprints and puts requirements in a sprint.
- QA writes test cases and steps, starts a **run** (the run copies the steps at that moment), and sets each step's result.
- `app/status.py` applies the rules:
  - any step failed: test failed
  - all steps passed: test passed
  - all tests passed: requirement verified
  - any test failed: requirement failed
  - some tests not run: waiting for tests
- The sprint board shows requirements by status.
- The API is split into `api.py`, `api_testcases.py`, `api_sprints.py` and `api_evidence.py`.

## 5. Request body cap
Any request over 64 KiB gets a 413. The step routes and the evidence upload allow 2 MiB. This protects the server from huge uploads.

## 6. Login and roles (phase 5a)
- Passwords are hashed with scrypt.
- The session cookie is `__Host-session` (HTTPS only, tied to our host), and sessions live in Postgres.
- There is a login rate limit.
- **CSRF protection:** `/api/auth/me` returns a token, sent back in the `X-CSRF-Token` header, plus an Origin check.
- **Roles per project:** PM, BA, QA. A QA trying to delete a requirement gets a 403 ("A QA analyst cannot delete requirements."). Non-members get 404 and logged-out users get 401.
- Registration needs a code, `REGISTRATION_CODE`, kept as a VibeHub secret, never in the repo.

## 7. Evidence (phase 5b)
QA attaches PNG, JPEG or PDF files to a step on the latest run. The type is checked from the file's first bytes (415 otherwise). Limits: 2 MiB per file, 5 per step, 25 MiB per project, 100 MiB total. The files sit in Postgres in two tables (`evidence_files`, `evidence_blobs`). Remember the object-storage point: we know the better design and why we chose the simple one.

## 8. The tracker page and charts
`app/static/tracker.html` is the entire frontend: plain HTML, CSS and JavaScript, no framework and no build step.
- **Safety rules:** user text only through `textContent` (so injected HTML never runs), every URL through `apiUrl()`, `fetch()` only inside one `api()` function, and API errors shown in a visible banner.
- **Dashboard:** dark theme, stat tiles and inline SVG charts (requirements donut, test-case bar, sprint and epic bars, run history strip).
- **Six tabs:** Overview, Members, Epics, Requirements, Test cases, Sprints, with hash URLs like `#sprints`.
- **Overview endpoint:** `GET /api/projects/{id}/overview` (read-only, any member) returns the counts the charts draw.
- The Node page tests check these rules, and they fail if a rule is broken.

## 9. Tests and CI
355 tests. GitHub Actions runs all of them with Postgres and Node (`REQUIRE_ALL_TESTS=1` makes skipped tests an error). The Docker build runs a smaller set (155 passed, 200 skipped), because VibeHub's build has no Postgres or Node. We required a green Actions run before every VibeHub build.

## 10. Security checks and the one build problem
VibeHub's scans found 0 issues in our releases. The one blocked build (20261216.3) was an OS package fix hidden by a cached layer. We fixed it with `ARG APT_REFRESH` in the Dockerfile, which forces a fresh `apt-get upgrade`.

## 11. Docs and the AI log
The README has the team, features, how to run, and the AI use log. `docs/` has `API.md`, `OPERATIONS.md`, `FEATURES.md`, `DECISIONS.md` (decision records) and `AI-LOG.md` (23 entries with the mistake each time). Be upfront: AI wrote much of the code, and the log lists each tool, task, change and mistake. The course allows this because of the log and because you can explain every line.

## 12. Release and team data
Release 20261217.2 (commit `0c3200e`) is live. Four real accounts exist (one PM, one BA and two QA), with one active project, "Online Bookshop". A Market listing "SQS Tracker · Group 25" is published on VibeHub.
