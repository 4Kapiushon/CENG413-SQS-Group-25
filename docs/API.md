# API, login and roles

Moved from the README. The live API docs are at `/docs` and `/redoc`.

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
