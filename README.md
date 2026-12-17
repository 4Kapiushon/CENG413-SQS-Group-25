# CENG413-SQS-Group-25 · SQS Tracker

[![tests](https://github.com/4Kapiushon/CENG413-SQS-Group-25/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/4Kapiushon/CENG413-SQS-Group-25/actions/workflows/tests.yml)

A tracker for requirements, sprints and tests (CENG413 term project), built with Python (FastAPI) and Postgres, deployed on VibeHub.

**Live:** https://ceng413-220218366-group-25.okan-uni.atptech.services/tracker

## Team

Group 25.

| Name | Student no. | Role |
|---|---|---|
| Arsalan Akbar Tunio | 220218366 | Project manager |
| Mohammad Elsalti | 230212301 | Business analyst |
| Oğuzhan Demirtaş | 220212025 | QA analyst |
| Praneeth Nishshanka Pimburawe Gedara | 220218303 | QA analyst |

## Features

- Projects, epics (with priority) and requirements with acceptance criteria; archive instead of delete
- Test cases with ordered steps, copy, and links to requirements
- Test runs with step results and a run history; evidence files (PNG, JPEG, PDF) on step results
- Status derived from the latest runs (course slide 6), never stored: a test passes or fails, a requirement is verified, failed or waiting for tests
- Sprints (planned → active → closed) with a live board that is frozen at close
- Login with a role per project (project manager, business analyst, QA analyst); the API answers 403 when a role may not act
- The `/tracker` page: dashboard tiles and charts, the project sections as tabs
- Health probes `/healthz` and `/readyz`; tests in GitHub Actions and in the VibeHub build

The full list is in [`docs/FEATURES.md`](docs/FEATURES.md).

## Run and test locally

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate      Linux/macOS: source .venv/bin/activate
pip install -r requirements-dev.txt
python main.py            # http://localhost:8080, port from PORT
pytest                    # database and page tests skip without Postgres and Node
```

To log in on `/tracker`, set `DATABASE_URL` and a `REGISTRATION_CODE` of your choice, then create an account.
Running every test (Postgres in Docker, Node), CI, configuration and Docker: [`docs/OPERATIONS.md`](docs/OPERATIONS.md).

## Project structure

```text
main.py               app entry: health probes, landing page, /api/info, startup migrations
app/                  API routes, login and roles, status rules, models, database, migrations
app/static/tracker.html   the /tracker page
test_*.py, conftest.py    tests (unit, Postgres integration, page tests in Node)
Dockerfile            build, test stage and runtime image
.github/workflows/    GitHub Actions test run
docs/                 documentation (below)
```

## Documentation

- [`docs/API.md`](docs/API.md): API endpoints, list and body rules, login and the role table
- [`docs/OPERATIONS.md`](docs/OPERATIONS.md): running and testing, CI, configuration, Docker, VibeHub runtime notes
- [`docs/FEATURES.md`](docs/FEATURES.md): one line per feature
- [`docs/DECISIONS.md`](docs/DECISIONS.md): decisions (ADRs), build phases and the course slides
- [`docs/AI-LOG-DRAFT.md`](docs/AI-LOG-DRAFT.md): draft AI use log rows, before they move below
- [`AGENTS.md`](AGENTS.md): notes for AI agents

## AI use log

| Tool | Task | What we changed | One mistake it made |
|---|---|---|---|
| Claude | First release: `main.py`, tests, Dockerfile, README | _to be filled in by the team after reviewing_ | _to be filled in by the team_ |
