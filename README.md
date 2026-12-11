# CENG413-SQS-Group-25

Group 25 (4 members)

Arsalan Akbar Tunio (220218366)
Mohammad Elsalti (230212301)
Oğuzhan Demirtaş (220212025)
Praneeth Nishshanka Pimburawe Gedara (220218303)

## What this is

CENG413 term project: a tracker for requirements, sprints and tests, built with
Python (FastAPI) and deployed on VibeHub. The current release is the first
skeleton (health probes, landing page, `/api/info`); the tracker features are
added in later releases.

## Run locally

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate      Linux/macOS: source .venv/bin/activate
pip install -r requirements-dev.txt
python main.py            # listens on PORT, default 8080
```

Check it: `http://localhost:8080/healthz` and `/readyz` return 200.

## Run the tests

```bash
pytest
```

## Configuration (environment variables only)

| Variable | Meaning | Default |
|---|---|---|
| `PORT` | listen port | `8080` |
| `APP_VERSION` | shown by `/api/info` | `dev` |
| `DATABASE_URL`, `REDIS_URL` | set by VibeHub when a component is linked | unset |

No secrets are stored in the repository or the Dockerfile. `.env*` files are git-ignored.

## Docker

```bash
docker build -t tracker .
docker run --rm -p 8080:8080 tracker
```

The image is multi-stage, uses pinned dependencies (`requirements.txt`), runs as
the non-root user 65532 and has a `HEALTHCHECK` on `/healthz`.

## AI use log

| Tool | Task | What we changed | One mistake it made |
|---|---|---|---|
| Claude | First release: `main.py`, tests, Dockerfile, README | _to be filled in by the team after reviewing_ | _to be filled in by the team_ |
