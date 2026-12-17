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
- [`docs/AI-LOG.md`](docs/AI-LOG.md): the full AI use log, with dates, checks and numbers
- [`AGENTS.md`](AGENTS.md): notes for AI agents

## AI use log

Full entries with the checks and numbers: [`docs/AI-LOG.md`](docs/AI-LOG.md)

| Tool | Task | What we changed | One mistake it made |
|---|---|---|---|
| Claude (chat) | Explain the term project from the class transcript, slides and sample prompt | We checked it against the slides and asked follow-ups | Repeated the transcript's misspelling of the platform ("WibeUp/VibUp"); corrected to VibeHub once we gave the real site URL |
| Claude (chat) + Claude in Chrome | GitHub token, VibeHub MCP setup, project created on VibeHub | We use a second project, "Group 25" (approved by the instructor); the old ".ignore" project still needs deleting by course staff | Had not checked every VibeHub sidebar page for a delete option; admitted it when we asked, then checked them all |
| Claude (chat) | First release: `main.py`, 4 tests, Dockerfile, `requirements.txt`, README | We chose Python/FastAPI, ran the tests and the app ourselves, and pushed `fc67c3e` | `requirements.txt` missed `opentelemetry-api`; caught from our local install log and pinned |
| Claude (chat) + Claude in Chrome | First VibeHub build (20261211.1) and scan review | We did not deploy until the image was clean | Left `pip` with 5 Medium CVEs in the runtime image; caught by the image scan, `pip` removed, rebuild clean |
| Claude in Chrome | Deploy 20261211.2, publish the web address, live checks | We approved the deploy and the public address | None noted |
| Claude Code + VibeHub MCP | Security, memory and scaling review (0 Critical, 0 High, 1 Medium, 6 Low) | We chose which fixes to make and which to skip | Proposed commit messages with a Co-Authored-By trailer we had asked not to include, and some edits ran without asking because auto mode was on; we rejected the trailer and turned auto mode off |
| Claude Code + VibeHub MCP | Build 20261215.1 and deploy; live check of headers and logs | We approved the build, the deploy and one live check | None noted |
| Claude Code + Claude (chat) | Tracker design note (ADR-001) | We replaced its roles with the course roles (PM, BA, QA), made login a later phase and answered its open questions | The first draft did not match the course (wrong roles, login as a blocker); caught by us against the slides |
| Claude in Chrome | Install Postgres 16 on VibeHub and link it to the service | We approved the install and the link | Said it would stop before any redeploy, but linking restarts the pod automatically; harmless (same image), and it said so afterwards |
| Claude Code + VibeHub MCP | Phase 1: database layer, migrations under a lock, `/readyz` database check | We required integration tests against a real Postgres and the docs in the same change | Built SQL with an f-string; VibeHub's SAST blocked build 20261215.2, fixed with a bound parameter. It also forgot the docs update until it re-read AGENTS.md |
| Claude Code | Phase 2: projects, epics, requirements, `/tracker` page | We set the design from the slides: archive instead of delete, epic priority, acceptance criteria, unique names | The first design had hard deletes and no epic priority or acceptance criteria (FR-01–08); caught by us before any code |
| Claude Code | Fix the live `/tracker` page (epic lists stayed empty) | We found the bug live and asked for query strings built only with URLSearchParams, visible errors and a test | The page joined URLs by hand (a second "?" gave 422) with no visible error, and its tests never ran its URLs; caught by us on the live page, not by the tests |
| Claude Code | Phase 3: test cases, steps, runs, derived status | We gave the slide 3–6 text, answered the design questions and asked for a test per slide 6 rule | Timed a query with single cold requests and nearly reverted a correct query; caught by the AI itself with `EXPLAIN ANALYZE` and repeated timing |
| Claude Code | Phase 4: sprints, live board, sprint summary | We set the sprint rules (one active sprint, board frozen at close, polling) and asked for the slide 9 demo as a test | Joined queries in an order SQLAlchemy could not resolve, and its first fix failed too; caught by the test suite, replaced with subqueries |
| Claude Code | Tests in the pipeline: Dockerfile test stage and GitHub Actions | We chose both, with pinned actions, read-only permissions and no VibeHub build of a red commit | The design let Actions pass green while the Postgres and Node tests were skipped; caught by the AI before committing, fixed with `REQUIRE_ALL_TESTS=1` |
| Claude Code | Phase 5a: login and a role per project | We chose app accounts with the registration code as a VibeHub secret, strict slide 3 roles plus PM delete, and never logging secrets | Its script for moving the old tests also renamed `api` inside a page-test regex, so a URL check could no longer fail; caught by the AI reviewing its changes, restored |
| Claude Code | Request body limit: 64 KiB, 2 MiB for test case steps | We asked for it as its own fix with its own tests and accepted the 2 MiB exception | A test expected 401 for an oversized body, but FastAPI reads the body first (422); caught when the test failed, corrected |
| Claude Code | Phase 5b: evidence files stored in Postgres | We chose Postgres over the AI's object storage proposal and set the size limits | Its live-check script printed a stale output file, so a 413 seemed to carry the wrong message; caught by the AI from the response size |
| Claude Code with the Impeccable plugin | Light redesign of `/tracker` (HTML and CSS only) | We chose the look, no files outside `app/static/`, and a made-up local registration code for the review | The first version overflowed the phone width by about 40 px; caught by the AI measuring at 390 px, fixed before the review |
| Claude Code (Impeccable guidance) | Overview endpoint and dark dashboard | We chose the dark look and a server endpoint over counting on the page, kept the animated background, and asked for the endpoint first | A page test still passed with the refresh call deleted; caught by the AI's break-the-rule check, fixed. Every status dot was grey (a CSS slip), caught in the browser |
| Claude Code | Charts: per-epic counts, donut, stacked bars, run history strip | We chose per-epic counts in the overview, no burndown, a draw-in only once and a counts line | A loop variable hid the endpoint's `counts()` helper, so projects with epics answered 500; caught by the new tests. A test gap on redraws was caught by its break-the-rule check |
| Claude Code | Project sections as tabs | We chose tabs, the open tab in the URL, the board refresh only on the Sprints tab and a sticky tab row | At phone width the open tab was not scrolled into view; caught by the AI's phone check. Its first test for it passed without the fix; caught by the break-the-rule check |
| Claude Code (VibeHub MCP) | Build and deploy of release 20261217.1 (`31d3159`) | We built only after GitHub Actions was green, and approved the unlock, the scan results, the deploy and the release notes | None in this step |
