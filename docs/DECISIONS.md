# Decisions

Lasting decisions, newest first. Supersede an entry instead of stacking a new one on top.

## Source: course slides (quoted as given by the team)

- Slide 3, Manager / PM: "Creates the project. Enters the main requirements (epics).
  Opens sprints and puts requirements in them."
- Slide 3, Business analyst: writes requirements under epics, adds acceptance criteria.
- Slide 3, QA analyst: "Writes test cases linked to requirements. Adds test steps. Runs
  tests and sets results, with evidence if needed."
- Slide 4: "Traceability: epic → requirement → test case → step → result. Live status:
  when QA sets a result, the requirement and the sprint show it right away."
- Slide 5: "Test cases: Link to requirements, ordered steps, copy. FR-09 to 13. Sprint:
  Create, add and remove requirements, states. FR-14 to 17. Execution and live status:
  Step results, derived status, sprint board, history. FR-18 to 24."
- Slide 6: "Any step of a test failed → the test failed. All steps passed → the test
  passed. All tests of a requirement passed → requirement verified. Any test of a
  requirement failed → requirement failed. Some tests have not run yet → requirement
  waiting for tests. These rules are your best unit tests."
- Slide 9, plan: "Week 1: Base and publish — App live on VibeHub, pipeline skeleton,
  project / requirement / test case screens. Week 2: Core flow — Sprints, test execution,
  derived status, tests green in the pipeline. Week 3: Board, polish, bonus — Live board,
  security checks, README, AI log, demo ready." Demo: "Create a project, write a
  requirement and a test, put it in a sprint, run the test, fail one step, show the
  board change."
- Slide 7 (optional): "Roles and permissions: Login, a role per project. A QA analyst
  cannot delete a requirement. The API says 403. Evidence attachments: Add a screenshot
  or file to a test result. Size and type limits. Files must survive a restart. AI
  features: Priority suggestions, draft test cases, sprint summary. The user accepts or
  rejects. Your own AI API key, never in the code."

## ADR-006 Evidence attachments in Postgres (phase 5b) (2026-12-16, accepted)

Replaces the object-storage notes in ADR-001 (runtime rules) and ADR-003 (decision).

### Context
Slide 7: "Evidence attachments: Add a screenshot or file to a test result. Size and type
limits. Files must survive a restart." ADR-001 planned an object storage component. No
platform rule requires one: AGENTS.md only forbids durable state on container disk, and the
`object-storage-app-integration` pack ("blobs in object storage") applies to projects that use
such a component. Installing one needs a maintainer and adds an S3 library, a second system to
keep consistent, and a storage container in CI. The VibeHub packs, the Postgres template and
the project context do not state how much storage the Postgres component has. The team gave
the numbers on 2026-12-16: a **1 GiB disk with 407 MiB used** (336 MiB WAL, 31 MiB data), so
about 617 MiB free. Every uploaded byte is also written to the WAL, so an upload briefly
needs about twice its size on disk until that WAL is recycled.

### Decision
- **Files are stored in Postgres**, which survives restarts and redeploys. Contents live in
  their own table, `evidence_blobs` (one row per file, `content bytea`, storage `EXTERNAL`
  because PNG, JPEG and PDF are already compressed). Metadata lives in `evidence_files`.
  Only the download endpoint reads `evidence_blobs`; a test fails if any other request does.
- **Limits:** 2 MiB per file; 5 files per step result; **25 MiB per project**; **100 MiB
  for the whole tracker**, overridable with the env var `EVIDENCE_TOTAL_MAX_MIB` (a positive
  whole number; anything else stops the app at startup). 100 MiB of evidence plus its WAL
  stays well inside the ~617 MiB free, and 25 MiB lets four projects fill up before the
  tracker does. Over a cap, the upload gets 409 and the page banner shows how much is used:
  "This project's evidence is full: 24.1 of 25 MiB used, and this file needs 1.4 MiB. Remove
  old evidence first." or "The tracker's evidence storage is full: 99.2 of 100 MiB used, and
  this file needs 1.4 MiB. Remove old evidence first." Both totals are `SUM(size_bytes)` over
  `evidence_files`, checked inside the upload transaction after a transaction advisory lock,
  so two uploads at once cannot both slip under a cap.
- **Types:** PNG, JPEG, PDF, recognised from the file's first bytes; the name's extension must
  match. The browser's content type is ignored. Stored and served type = the detected type.
- **Roles:** QA attaches and removes, on the latest run of a test case that is not archived
  (as for results, ADR-003); every member views and downloads.
- **Removal** deletes the file (a real delete, like unlinking, ADR-003).
- **Downloads** send `nosniff`, `Content-Security-Policy: sandbox`, and `Content-Disposition`
  (images inline, PDF as attachment) with a cleaned file name.

### Consequences
- No component, no new dependency, one transaction per upload: no orphan files.
- The database grows with evidence (at most 25 MiB per project, 100 MiB in all) and so do
  its backups; removing evidence frees space for reuse, it does not shrink the database
  files at once. The caps count file sizes, not disk use: WAL and table overhead come on top.
- Raising `EVIDENCE_TOTAL_MAX_MIB` should wait until someone checks the disk again.
- Uploads queue behind one lock; that is fine for a class tracker, not for heavy traffic.
- A download holds its file (at most 2 MiB) in memory; a few at a time at most.
- If evidence outgrows Postgres, moving the contents to object storage is one migration and
  one module; `evidence_files` stays.

## ADR-005 Login, a role per project, requirement delete (phase 5a) (2026-12-16, accepted)

### Context
Slide 7 asks for login and a role per project, with QA getting 403 on requirement delete.
VibeHub has no SSO provider configured for this service, so the platform auth proxy
(the plan in ADR-001) cannot be used; asking course staff would make 5a wait.

### Decision
- **App-managed accounts.** Registration needs `REGISTRATION_CODE`, a VibeHub secret
  env var (never in the repository); without it registration is closed. Passwords:
  scrypt (Python's hashlib; N=2^14, r=8, p=1, 16-byte salt), 12 to 128 characters, at
  most two hashes at once. Users are keyed on `user_key` (`local:<uuid>`), so a platform
  login can be added later without changing roles or data.
- **Sessions in Postgres** (`user_sessions`): the cookie `__Host-session` holds 32 random
  bytes, the table only their SHA-256. 12 h idle, 7 days at most, logout deletes the row.
  Expired rows are removed during logins (no scheduled job; it would run on every replica).
- **CSRF:** every write needs the session's token in `X-CSRF-Token`; a write whose
  `Origin` is another site is refused. `SameSite=Lax` on the cookie as well.
- **Rate limits** in Postgres (`login_attempts`): 5 failed logins per account or 10 wrong
  registration codes in 15 minutes give 429.
- **Roles** (`project_members`): one per user per project, `pm`, `ba` or `qa`. The creator
  of a project is its PM; the PM adds members by username and keeps at least one PM. The
  role x action table is `ACTIONS` in `app/auth.py` (docs/API.md, Login and roles): strict
  slide 3 roles, plus the PM may delete requirements. Not a member: 404; role not
  allowed: 403; no login: 401. `/healthz`, `/readyz`, `/`, `/tracker`, `/api/info` stay public.
- **Requirement delete** (`DELETE /api/requirements/{id}`, supersedes ADR-002's "no
  delete" for requirements): a soft delete (`deleted_at`). The requirement leaves lists,
  status, links and its open sprint; closed sprints' boards keep it, marked `deleted`,
  because they are history. No undelete endpoint.
- **Existing data:** migration 0005 gives old projects no members. `CLAIM_UNOWNED_PROJECTS_FOR`
  (a username) makes that user PM of every project without members when they next log in
  or register; the team removes the setting after it has run.
- Never logged or returned: passwords, the registration code, session and CSRF tokens.

### Consequences
- The page shows a login form; controls a role cannot use are hidden (the API enforces).
- Accepted risk: no password reset (a teammate re-registers), no email. Anyone with the
  code can register, but sees nothing until a PM adds them to a project.
- Tests: every endpoint × every role (`test_auth.py`, its own copy of the table), sessions,
  CSRF, rate limits, the claim and soft delete. The full suite takes about 3 minutes in CI.

## ADR-004 Sprints and the live board (phase 4) (2026-12-15, accepted)

### Context
Slides 3, 5 and 9 (above): the PM opens sprints and puts requirements in them; sprint
states; a live board whose cards move when QA sets results; slide 4: the sprint shows it
right away. ADR-001: board columns are the requirement statuses.

### Decision
- **Tables (revision 0004):** `sprints` (name unique per project regardless of case,
  optional goal and dates with end not before start, `state`, `started_at`, `closed_at`)
  and `sprint_requirements` (composite foreign keys keep sprint and requirement in one
  project; `status_at_close`).
- **States:** planned → active → closed. Closing a planned sprint cancels it. No reopen.
  At most one active sprint per project (a partial unique index in the database). The
  state is stored because it is the PM's decision, not a derived status.
- **Membership:** a requirement is in at most one planned or active sprint; when a sprint
  closes its requirements stay in its history and are not carried over automatically.
  At most 200 requirements per sprint. A closed sprint cannot change. Removing a
  requirement from an open sprint deletes the link row: the same narrow exception to
  ADR-002 as unlinking a test case.
- **Board:** columns Waiting for tests, Failed, Verified, from the slide 6 rules. A planned
  or active sprint's board is always live (computed on every read). A closed sprint's
  board is frozen: closing copies each requirement's status into `status_at_close` in the
  same transaction; it is a historical snapshot, like a run's copied step text.
- **Sprint summary** (slide 4): every sprint response carries counts per column, live
  while open and as at close once closed, so the list shows them next to the name.
- **Live in the browser:** the page reloads the board after the user's own actions and
  every 15 s while the board is open and the tab is visible. No server push: that would
  need shared pub/sub across replicas.
- **Roles:** with no login before phase 5, anyone can create, start and close sprints;
  "the PM opens sprints" is enforced with roles in phase 5. (Superseded by ADR-005: only the PM.)

### Consequences
- The slide 9 demo is an integration test that walks the API end to end.
- The board is one query of at most 200 cards; polling costs one such query per open
  board every 15 s.

## ADR-003 Test cases, runs and derived status (phase 3) (2026-12-15, accepted)

### Context
Slides 3–6 (above): test cases linked to requirements, ordered steps, copy; step
results, derived status, history; live status. ADR-001 already says statuses are
computed when read, never stored.

### Decision
- **Tables (revision 0003):** `test_cases` (archive, `copied_from_id`), `test_steps`
  (ordered by `position`), `test_case_requirements` (links; composite foreign keys keep
  both ends in one project), `test_runs` (optional `tester_name`, max 100, and `note`),
  `test_step_results`. No status column anywhere.
- **History:** a run copies the step text when it starts, so later step edits never
  change what an old run shows. Runs and results are never deleted.
- **Status rules** (slide 6 plus our answers), in `app/status.py`:
  - Run: any step failed → failed; all steps passed → passed; otherwise → not run
    (also a run with no steps).
  - Test case: the status of its latest run; no run yet → not run.
  - Requirement, from its linked **non-archived** test cases: any failed → failed
    (failed wins over not run); all passed → verified; otherwise → waiting for tests
    (also with no linked tests).
- **Results go on the latest run only.** Older runs are history; to retest, start a new run.
- **Copy** keeps the description and steps, not the requirement links or runs, so a copy
  never changes a requirement's status.
- **Archived test cases** are left out of the roll-up and still listed, marked archived,
  under the requirement's linked tests. An archived project or test case refuses new runs.
- **Narrow exceptions to ADR-002 (no hard deletes):** `PUT /api/test-cases/{id}/steps`
  replaces the step list, so removed steps are deleted (runs keep their copy); a test case
  can be unlinked from a requirement (`POST …/unlink`). There is still no `DELETE` verb.
- Evidence attachments stay in phase 5 (they need object storage). (Replaced by ADR-006: they are stored in Postgres.)
- **Packaging (supersedes the ADR-001 line):** the Dockerfile copies `main.py` and the whole `app/` folder, so new files under `app/` need no new `COPY` line; anything outside `app/` still does.
  Since the CI change the runtime stage copies them from the `test` stage, so a new file outside `app/` needs a `COPY` line in both stages.
- **OS updates and the build cache (2026-12-16):** the build reused the cached `apt-get upgrade`
  layer, so build 20261216.3 shipped `login`/`passwd` without Debian's published fix and the
  image scan blocked it. The step now starts with `ARG APT_REFRESH` (a date); changing the date
  reruns the upgrade.

### Consequences
- Each slide 6 rule and each example of the design is a unit test on the Python rules;
  integration tests check that the SQL the API runs gives the same answers.
- Status is one query per list page (a LATERAL subquery computes each linked test's
  status once). Measured locally: 200 requirements with 600 linked tests, 6,000 runs and
  30,000 step results: 3.5 ms in the database, about 20 ms per request.

## ADR-002 Archive instead of delete; phase 2 fields (2026-12-15, accepted)

### Context
Course slides: projects "create, edit, archive", epics "with priority"; requirements
"create, edit, filter, see linked tests"; the BA "adds acceptance criteria". There is no
login until phase 5, so anyone with the URL can change data (ADR-001, accepted risk).

### Decision
- No hard deletes before login exists. (ADR-005 adds a soft delete for requirements only.) Projects and epics have `archived_at`
  (archive/unarchive endpoints); archived items are hidden from lists unless
  `?include_archived=true`. Requirements have no delete. Foreign keys do not cascade.
- An archived project refuses new epics and requirements (409); a requirement cannot be
  put under an archived epic (422). Existing items stay readable and editable.
- Epics have `priority` (low / medium / high / critical, default medium, filterable).
  Requirements have optional `acceptance_criteria` and no priority.
- Project names are unique regardless of case (unique index on `lower(name)`).
- A requirement's epic must be in the same project, enforced by a composite foreign key
  `(project_id, epic_id) -> epics(project_id, id)`, not only by the API.

### Consequences
- Removing data needs a database operation by the team until delete endpoints exist (phase 5).
- Requirement filtering by status arrives with the status roll-up in phase 3.

## ADR-001 Tracker data layer and build order (2026-12-15, accepted)

### Context
The app is a FastAPI skeleton on VibeHub (service `group-25-web`, one replica, public web,
no login). The tracker (projects, epics, requirements, test cases, sprints) needs a database.
Login and permissions are optional and come last.

### Decision

**Database:** Postgres, installed and linked by the team from VibeHub Components.
VibeHub injects `DATABASE_URL`. SQLAlchemy 2 + Alembic + psycopg 3, pinned in
`requirements.txt` in the same change that first uses them.

**Runtime rules (must stay true at any replica count):**
- Migrations run once per deploy: `alembic upgrade head` at container start, holding
  `pg_advisory_lock`, so other replicas wait instead of racing. Migrations are
  expand-then-contract (add → deploy → backfill → drop later), so old and new pods can run
  side by side during a rolling update.
- Pool size from `DB_POOL_MAX` (default 5), `pool_pre_ping=True` to reconnect after a
  Postgres restart, a pool wait timeout, connect timeout 5 s, statement timeout 10 s.
  The engine is disposed on shutdown.
- `/healthz` never touches the database. `/readyz` runs `SELECT 1` (1 s timeout), so a pod
  without a database stops receiving traffic but is not restarted.
- Every list endpoint takes `limit` (default 50, max 200) and a cursor. Nothing loads a
  whole table.
- **Request body limits (2026-12-16):** VibeHub's proxy passed bodies of at least 30 MiB, and
  the app read any body into memory before checking it, even on the public login. Now every
  body over 64 KiB gets 413 before a route reads it (`app/body_limit.py`), checked from
  `Content-Length` and again while reading. Only the two routes that take a test case's
  steps allow 2 MiB: 100 steps of 2 × 2 000 characters can reach about 1.2 MB of JSON.
  The evidence upload also allows 2 MiB, its file limit (ADR-006).
  A test builds the largest valid body of every route from its schema and checks it fits.
- Statuses are computed by queries when read, not stored, so they cannot drift.
- No durable files on pod disk. Evidence attachments (phase 5) go to an object storage
  component. (Replaced by ADR-006: evidence files are stored in Postgres; still nothing on pod disk.)

**Status roll-up** (from each test case's latest run):
- Test: any step failed → **failed**; all steps passed → **passed**; otherwise (some
  steps not run, none failed, or no run yet) → **not run**.
- Requirement, from its linked tests: any failed → **failed**; all passed → **verified**;
  otherwise (some not run, none failed) → **waiting for tests**. A requirement with no
  linked tests is also **waiting for tests**.

**Board (phase 4):** a sprint's board has one column per requirement status:
**Waiting for tests**, **Failed**, **Verified**. A card's column comes from the roll-up,
so cards move when test results change, not by dragging.

**Build order** (each phase is its own approved change):
1. Postgres linked, database layer, first migration, `/readyz` database check.
2. Projects, epics, requirements.
3. Test cases with ordered steps; test runs with per-step results; the status roll-up.
4. Sprints and the board.
5. Optional: login (VibeHub auth proxy, users keyed on `user_key`, shared sessions,
   app-side login rate limit), roles and permissions for the course's three roles —
   **Manager (PM)**, **Business analyst**, **QA analyst** — and evidence attachments.

**Packaging:** the Dockerfile copies only `main.py` today. Every new Python file or folder
(an `app/` package, `alembic/`, `alembic.ini`) needs a matching `COPY` line in the same
change, or the image starts without it.

### Deferred until login exists (phase 5)
Session store and session cleanup job, CSRF / `Origin` checks, login rate limiting,
the role × action table.

### Consequences
- Accepted risk: until phase 5 the app has no login and is public, so anyone with the URL
  can read and change tracker data. Demo data only until then. (Closed by ADR-005: login and roles.)
- Memory: about 70–105 MiB per pod after phase 1 (limit 350 MiB); still one uvicorn worker.
- Test runs and results are kept forever, indexed on `(project_id, created_at)`; revisit
  retention past about 100k rows.

### Testing
Tests that need the database run against a Postgres container in Docker locally, with the
same migrations. Tests without the database keep running with plain `pytest`.
