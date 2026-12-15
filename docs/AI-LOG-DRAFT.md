# AI use log (DRAFT, to be confirmed by the team)

Status: draft. Every row needs a team member to read it, correct it, and confirm
it is true before it moves into the README's AI use log. Nothing here is final.

Tools used:
- **Claude (chat)**, with Claude in Chrome: explanations, first code draft, VibeHub UI steps
- **Claude Code** with the **VibeHub MCP** connection: code changes, commits, builds, deploys

| # | Date | Tool | Task | What we changed / decided | One mistake (AI) and how it was caught |
|---|---|---|---|---|---|
| 1 | 11 Dec 2026 | Claude (chat) | Explain the term project from the class transcript, slides and sample prompt | We checked the explanation against the slides; asked follow-ups (fixed topic vs free stack, explaining code, sprints, GitHub token) | The transcript mis-spelled the platform ("WibeUp/VibUp"), and the AI repeated it at first. Corrected to VibeHub after we gave the real site URL. |
| 2 | 11 Dec 2026 | Claude (chat) + Claude in Chrome | GitHub token, VibeHub MCP setup, project created without the `.vibehub/` samples checkbox | A second project "Group 25" was created (approved by the instructor) and is the one we use. The old ".ignore" project still needs deleting by course staff. | Asked whether it had checked every VibeHub sidebar page for a delete option, the AI admitted it had not, then checked them all. |
| 3 | 11 Dec 2026 | Claude (chat) | First release code: `main.py` (health checks, landing page, `/api/info`), 4 tests, Dockerfile, pinned `requirements.txt`, README | We chose Python/FastAPI, ran `pytest` and the app locally ourselves, and pushed (`fc67c3e`). | `requirements.txt` missed `opentelemetry-api`, which FastAPI pulls in. Caught from our local install log; pinned. |
| 4 | 11 Dec 2026 | Claude (chat) + Claude in Chrome | First VibeHub build (20261211.1) and review of scan results | We did not deploy until the image was clean. | The image kept `pip` 25.0.1 with 5 Medium CVEs (image scan). Fixed by removing `pip` from the runtime image (`54ef0c7`); rebuild 20261211.2 was clean. |
| 5 | 12 Dec 2026 | Claude in Chrome | Deploy 20261211.2, publish the web address, check `/healthz` and `/api/info` live | We approved the deploy and the public address. | None noted. |
| 6 | 15 Dec 2026 | Claude Code + VibeHub MCP (`handoff-app-assessment` pack) | Security / memory / scaling review: 0 Critical, 0 High, 1 Medium, 6 Low | We chose the steps: probe log filter, API docs toggle (kept ON for the demo), security headers, HEALTHCHECK removal, docs. Skipped: memory request, keep-alive timeout, digest/hash pinning. | Proposed commit messages with a `Co-Authored-By` trailer we had asked not to include; some edits ran without asking because auto mode was on. We rejected the trailer and turned auto mode off. |
| 7 | 15 Dec 2026 | Claude Code + VibeHub MCP | Build 20261215.1 and deploy; live check of headers and logs | We approved build, deploy, and one live `GET /` check. | None noted. |
| 8 | 15 Dec 2026 | Claude Code + Claude (chat) | Design note for the tracker (`docs/DECISIONS.md`, ADR-001) | We replaced the AI's owner/member/viewer roles with the course roles (PM, BA, QA), moved login/SSO to an optional later phase, and answered its open questions (test/requirement statuses, board columns, Docker Postgres for tests). | The first draft did not match the course (wrong roles, login as a blocker). Caught by us comparing it to the slides. |
| 9 | 15 Dec 2026 | Claude in Chrome | Install Postgres 16 (Small) from VibeHub Components and link it to `group-25-web` | We approved the install and link. | The AI said it would stop before any redeploy, but linking restarts the pod automatically. Harmless (same image), and it said so afterwards. |
| 10 | 15 Dec 2026 | Claude Code + VibeHub MCP | Phase 1: SQLAlchemy/Alembic/psycopg, database layer, migrations once under an advisory lock, `/readyz` database check | We required integration tests against a real Postgres container before committing, and asked for the docs (README, FEATURES) in the same change. | Built a SQL statement with an f-string (`SET LOCAL statement_timeout = {…}`); VibeHub's SAST blocked build 20261215.2 (rule `avoid-sqlalchemy-text`). Replaced with a bound parameter; rebuild 20261215.3 passed and was deployed. Also forgot the docs update until it re-read its own AGENTS.md rule. |
| 11 | 15 Dec 2026 | Claude Code | Phase 2: projects, epics, requirements (migration 0002, API with list limits, `/tracker` page). Build 20261215.4 passed every scan first time; deployed, migration 0002 applied on start | We answered the design questions from the course slides: archive instead of delete (no deletes before login), priority on epics, acceptance criteria on requirements, project names unique regardless of case, filter requirements by epic now. We required integration tests in a temporary Postgres before committing. | The first design offered hard-delete endpoints and had no epic priority or acceptance criteria, so it did not match FR-01–08 on slide 5. Caught by us comparing the design with the slides before any code was written. |

## Still to add as work continues
- Phase 3 (test cases, steps, runs, status roll-up)
- Phase 4 (sprints, board)
- Any optional phase 5 work
- The `/rederive` study sessions, if you count them as project AI use
