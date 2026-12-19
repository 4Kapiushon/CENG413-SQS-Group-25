# Likely questions and answers (CENG413 SQS Group 25)

Answers are written to be said out loud. Check each one against what the team really did, because every member must be able to explain it.

## The project

**What are the goals of the project, and why are we building it?**
A tracker that links requirements, sprints and tests, so a team can see what is verified, failing or still untested. It follows the course chain: epic, requirement, test case, step, result.

**What functionalities did we add?**
- Projects with three roles: PM, BA and QA.
- Epics, requirements with acceptance criteria, test cases with steps and runs, and sprints with a board.
- Status computed from the results: one failed step fails the test and the requirement; all passed means verified.
- Login with roles (a QA deleting a requirement gets a 403).
- Evidence attachments.
- A dark dashboard with charts and tabs.
- The 24 required features (FR-01 to FR-24), plus the optional roles and evidence.

**Which languages are used in the frontend and backend?**
- Backend: Python (FastAPI) and SQL (Postgres).
- Frontend: plain HTML, CSS and JavaScript, no framework.
- Also: a Dockerfile, YAML (GitHub Actions) and Markdown.

**Why are the frontend and the API in one VibeHub service?**
FastAPI serves the page and the API together. It is simple, the same origin makes cookies and CSRF protection straightforward, and there is only one thing to build, scan and deploy.

**Is it a good frontend?**
A dark dashboard with charts and six tabs, no framework. User text goes through `textContent`, so injected HTML never runs.

## Files, git and Docker

**What do the GitHub files do?**
- `main.py` and `app/*.py`: the API, auth and status logic.
- `app/migrations/`: the database changes (Alembic).
- `app/static/tracker.html`: the whole frontend.
- `test_*.py`: the tests.
- `Dockerfile`: builds the image.
- `.github/workflows/tests.yml`: runs the tests on every push.
- `README.md`: the front page.
- `docs/`: API, operations, features, decisions and the AI log.
- `AGENTS.md`: the rules for the AI tool.

**What do the git commands do?**
- `git clone` copies the repo to your computer.
- `git add` stages changes; `git commit` saves them locally.
- `git push` uploads commits to GitHub; `git pull` downloads others' commits.
- `git status`, `git diff` and `git log` show what changed.

**What is Docker?**
A Dockerfile is the recipe for an image; a container is a running copy of it. Ours has a test stage, and VibeHub builds it with kaniko. Containers are disposable, so nothing important may live on the container's disk.

## Storage, evidence and Redis

**Screenshots as evidence, and Docker?**
Evidence is PNG, JPEG or PDF, checked by its first bytes, with 2 MiB per file and 5 per step. We store it in Postgres because a container's disk disappears on redeploy.

**"We shouldn't use a database for the data itself / we need object storage for pictures."**
We stored the files in Postgres on purpose: it was simple, transactional and survived redeploys. The honest limits are that it does not scale to large files and it makes backups bigger. The better design is object storage (S3 or MinIO) for the file bytes, with Postgres keeping only the metadata and a key. Say that we know this and why we chose the simple version.

**What is Redis, and did we use it?**
An in-memory key-value store, used for caching, sessions, rate limits and queues. We do not use it. Our sessions and login rate limit live in Postgres, which was enough for this size. If asked what we would move: sessions and rate limiting.

**What is the point of SQL and Postgres?**
SQL is the language for talking to a database; Postgres is the engine that stores the data and answers. We need a database because the container's disk is wiped on every redeploy, and Postgres gives us relationships (epic, requirement, test, step, result), transactions, safe use by several people at once, fast counts for the dashboard, and migrations.

**Screenshots of documents?**
PDFs are accepted as evidence, as above.

## Security and operations

**Are there vulnerabilities after you deployed? VibeHub detects them.**
VibeHub scans every build (secrets, SAST, dependencies, image) and its build gate blocks fixable findings. Our releases show 0 findings and a passed gate. Debian findings with no published fix do not block. When a fixed OS package once blocked build 20261216.3 (the `login` and `passwd` packages, HIGH), we mitigated it with `ARG APT_REFRESH` so the image rebuilds with updated packages; the next build passed.

**How do you configure the app?**
- Configuration and secrets live in VibeHub (for example `REGISTRATION_CODE`), never in the repo.
- The database comes from the Postgres component.
- Migrations run at startup.
- Probes are `/healthz` and `/readyz`.

**What happens if I try to cancel or delete every file?**
(My reading: the repo or the evidence files.) The app can be rebuilt from GitHub, and the data lives in Postgres, not in the files. Deleting rows or archiving is separate from deleting code. If the question meant something else, ask the professor to clarify.

**Our team decides to cancel a feature we implemented. What do we do?**
Remove the route, the UI and the tests, update FEATURES.md and add a note to the decision records. If there is data, add a migration rather than editing history. Requirements and projects are archived, not hard-deleted.

## VibeHub and the team

**Why VibeHub, and how is it different from GitHub alone?**
GitHub stores and tests code. VibeHub builds the image, scans it, produces an SBOM, gates the release, deploys, runs and restarts it, and keeps release history and rollback.

**What is your feedback about VibeHub?**
Good: the scans, build gate, rollback and one-click release flow are strong. Weaker: the agent token locks periodically and needs approval, and the seeded sample files skew GitHub's language bar.

**After graduation, do you want to develop something in Python?**
This one is yours to answer. Python, FastAPI and Postgres is a stack you now know.

**How were responsibilities shared among the group members?**
The tracker roles are Arsalan (PM), Mohammad (BA), and Oğuzhan and Praneeth (QA). For who did what in the building, tell the truth: Claude Code did much of the coding and the AI log records it. Write down who did the planning, reviewing, testing and documentation.

**What was the hardest part?**
Pick one you can explain:
- The build blocked on a cached OS layer.
- Keeping status computed from results instead of stored.
- Login security (cookies, CSRF, roles).
