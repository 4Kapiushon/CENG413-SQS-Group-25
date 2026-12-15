# Decisions

Lasting decisions, newest first. Supersede an entry instead of stacking a new one on top.

## ADR-002 Archive instead of delete; phase 2 fields (2026-12-15, accepted)

### Context
Course slides: projects "create, edit, archive", epics "with priority"; requirements
"create, edit, filter, see linked tests"; the BA "adds acceptance criteria". There is no
login until phase 5, so anyone with the URL can change data (ADR-001, accepted risk).

### Decision
- No hard deletes before login exists. Projects and epics have `archived_at`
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
- Statuses are computed by queries when read, not stored, so they cannot drift.
- No durable files on pod disk. Evidence attachments (phase 5) go to an object storage
  component.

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
  can read and change tracker data. Demo data only until then.
- Memory: about 70–105 MiB per pod after phase 1 (limit 350 MiB); still one uvicorn worker.
- Test runs and results are kept forever, indexed on `(project_id, created_at)`; revisit
  retention past about 100k rows.

### Testing
Tests that need the database run against a Postgres container in Docker locally, with the
same migrations. Tests without the database keep running with plain `pytest`.
