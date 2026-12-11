# Skillset `python-fastapi`

**Port:** `8000` · **Entry:** `main.py` · **Index:** [../README.md](../README.md)

Copy `main.py`, `requirements.in`, `requirements.txt`, and root `Dockerfile` before the first platform build.

**Pinned dependencies:** `requirements.in` lists the direct dependencies; `requirements.txt` pins them **and every transitive dependency** to exact versions. The Dockerfile installs only from `requirements.txt`. After changing `requirements.in`, re-resolve and commit the updated `requirements.txt` in the same change (e.g. `pip-compile requirements.in`).

## Dependencies

`fastapi uvicorn httpx openai redis psycopg[binary]` — direct list in `requirements.in`, pinned set in `requirements.txt`.

## Local run

```bash
pip install -r requirements.txt
uvicorn main:app --host 0.0.0.0 --port ${PORT:-8000}
```

## Files

| File | Role |
|------|------|
| `main.py` | Annotated platform reference |
| `requirements.txt` | pip deps for local run and AI Workspace |
| `Dockerfile` | Multi-stage build, `PORT`/`EXPOSE 8000`, `/healthz` |
