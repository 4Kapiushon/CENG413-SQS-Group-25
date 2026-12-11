# VibeHub platform integration samples

Annotated, working references per stack. Each subdirectory is one stack template (language / framework); its name is the matching VibeHub stack id. Pick the folder that matches the stack your code uses.

**Golden rule:** `VK_*`, `DATABASE_URL`, `REDIS_URL`, `DRAGONFLY_URL`, `MINIO_*`, `SEAWEEDFS_*`, and `RUSTFS_*` are **injected by the platform at deploy time**. Never hardcode, commit, or set them manually in the UI as custom literals (except user-owned keys like `APP_AUTH_MODE`).

This tree was seeded once when VibeHub set up this repository. Newer platform samples are not synced automatically — use the Agent Setup Code tab or download archive for the latest reference.

**Line endings:** the seed includes a root `.gitattributes` that pins `*.sh` and `Dockerfile` to LF. Do not convert those to CRLF — Alpine `sh` in sample Dockerfiles fails with `set: illegal option -` if scripts arrive with Windows line endings.

---

## Choose a sample

1. Identify the stack your code uses (language / framework) — the code decides, not a platform setting.
2. Open the matching directory below. The service's **`skillset_id`** names that folder when it is set to something other than `default`.
3. Read that sample's `README.md`, then its entry source file.
4. Copy or merge into the **repository root** (what the build pipeline clones). Do not build from `.vibehub/samples/` directly unless your Dockerfile says so.
5. Keep the dependency **lock file** with the manifest (`package-lock.json`, pinned `requirements.txt`, `go.sum`, `packages.lock.json`, …) and let the Dockerfile install only from it — every build then gets the same versions, and VibeHub can show the service's full dependency tree (direct and transitive) instead of a flat list. Maven has no lock file: pin exact versions in `pom.xml` (see `java-maven/README.md`).

| Stack id | Conventional port | Sample directory |
|----------|-------------------|------------------|
| `dotnet-8` | 8080 | [dotnet-8/](dotnet-8/) |
| `dotnet-10` | 8080 | [dotnet-10/](dotnet-10/) |
| `go-stdlib` | 8080 | [go-stdlib/](go-stdlib/) |
| `java-maven` | 8080 | [java-maven/](java-maven/) |
| `node-20` | 3000 | [node-20/](node-20/) |
| `nextjs-15` | 3000 | [nextjs-15/](nextjs-15/) |
| `python-fastapi` | 8000 | [python-fastapi/](python-fastapi/) |

The app listen port and Dockerfile `EXPOSE` must agree with the service's port in VibeHub. The conventional port above is only the default for a new app that has no port yet.

---

## What every sample demonstrates

1. **SSO** — platform auth proxy (`VK_AUTH_URL`, `VK_AUTH_PATH`, `VK_APP_URL`)
2. **AI chat** — platform AI gateway (`VK_LLM_API_KEY`, `VK_LLM_BASE_URL`, `VK_AVAILABLE_LLM_MODELS`)
3. **Components** — when linked, Postgres / Redis / Dragonfly / SeaweedFS / RustFS run a tiny **write→read smoke** on landing/dashboard (not on `/healthz`/`/readyz`): `ok (r/w)`. MinIO stays a live health check (`DATABASE_URL`, `REDIS_URL`, `DRAGONFLY_URL`, `MINIO_*`, `SEAWEEDFS_*`, `RUSTFS_*`). The SeaweedFS / RustFS smoke creates the bucket if missing, then PUTs and GETs `vibehub-smoke/<vendor>.txt`; it signs S3 requests by hand (AWS SigV4) only so the samples need no extra dependency — real apps should use an S3 SDK with path-style addressing.
4. **Mail** — platform mail gateway (`VK_MAIL_API_URL`, `VK_MAIL_USER`, `VK_MAIL_TOKEN`) — cluster-internal only, credential auto-minted when an operator turns mail on for the service (Settings → Mail); there is no in-app action that requests one

---

## Hard rules (all skillsets)

### Health probes

Register **`GET /healthz`** (liveness) and **`GET /readyz`** (readiness) **before** any auth middleware. They must return `200` without SSO. If probes hit a login redirect, the pod never becomes ready.

### Config from environment only

No secrets, hostnames, or listen ports in source or Dockerfile except skillset defaults documented for local dev. Use `PORT` (or the skillset's conventional env such as `ASPNETCORE_URLS`) at runtime.

### Public URL / FQDN — runtime only (no image rebuild)

When the service's public FQDN changes in VibeHub, the platform updates **`VK_APP_URL`** (and related auth env) at **deploy time** and rolls pods. The **same container image** must keep working — hostname must not be baked in at `docker build`.

| Do | Avoid |
|----|-------|
| Read `VK_APP_URL`, `VK_AUTH_URL`, `VK_AUTH_PATH` from server-side env at pod start or per request | `ARG` / `ENV` with a hostname in the Dockerfile before `npm run build`, `next build`, or `vite build` |
| Use **relative** browser paths (`fetch('/api/…')`, same-origin links) | `NEXT_PUBLIC_*` (or Vite `VITE_*`) for app URL, API base, or auth endpoints — inlined into the client bundle at **build time** |
| Build SSO `return_to` on the server: `VK_APP_URL + path` | Hardcoded `https://…` hostnames in committed source |
| Treat FQDN change as **redeploy** (new env + rollout) | Treat FQDN change as **rebuild image** |

Node and Next.js skillsets: see [node-20/README.md](node-20/README.md) and [nextjs-15/README.md](nextjs-15/README.md) for framework-specific pitfalls.

### Stateless pods

Container disk is ephemeral. On restart, local files are lost.

| Need | Use |
|------|-----|
| User uploads / blobs | Object storage component → `MINIO_*` (minio), `SEAWEEDFS_*` (seaweedfs), or `RUSTFS_*` (rustfs). Same six keys per vendor prefix (`ENDPOINT`, `PORT`, `USE_SSL`, `ACCESS_KEY`, `SECRET_KEY`, `BUCKET`); use path-style S3, region `us-east-1`, and create the bucket idempotently (RustFS does not create it). |
| Shared sessions (multi-replica) | Redis → `REDIS_URL` and/or Dragonfly → `DRAGONFLY_URL` (both may be linked), **TTL on every session key**. Samples prove the link with a short-TTL SET/GET smoke key. |
| Persistent rows | Postgres → `DATABASE_URL`. Samples upsert a single `vibehub_smoke` row (idempotent). |

### Component restarts — never cache a resolved IP

A linked component (Redis, Dragonfly, Postgres, MinIO, SeaweedFS, RustFS) can restart independently of your
service's pods — its own pod IP changes when that happens, even though your `REDIS_URL` /
`DATABASE_URL` / `DRAGONFLY_URL` / `MINIO_ENDPOINT` / `SEAWEEDFS_ENDPOINT` / `RUSTFS_ENDPOINT` value does not. These env vars carry the
component's stable in-cluster **Service DNS name**, not a pod IP — always connect by re-resolving
that hostname instead of resolving it once and reusing the IP yourself. These samples show two
valid ways to do that:

- **Short-lived, per-call connections** (java-maven, node-20, nextjs-15, dotnet-8/10) — a fresh
  connection is opened, used, and closed for each smoke check, so the hostname is re-resolved
  every time by construction. Nothing to reconnect — there's nothing to go stale.
- **A reused singleton/pool held for the process lifetime** (python-fastapi, go-stdlib) — here
  the underlying client library must reconnect (and re-resolve DNS) on failure rather than
  retrying against a cached IP forever; see `redis_client()` in `python-fastapi/main.py` and
  `loadRedisClient()` in `go-stdlib/main.go` for the pattern and why it's safe.

### SSO — platform login only

VibeHub runs OIDC with your org's IdP. The application must **not** implement OAuth, PKCE, or MSAL for browser login.

| Step | Application responsibility |
|------|----------------------------|
| Unauthenticated browser | Redirect to `{VK_AUTH_URL}/auth/{VK_AUTH_PATH}/login?return_to=<absolute URL>` |
| Callback | `?code=` on your URL → `POST …/auth/{VK_AUTH_PATH}/token` (form `code=`) → `{sub, email, name, picture, idp_id, idp_alias, idp_label, user_key}` |
| After token exchange | Create an **app-local session** (cookie / server store); redirect to a clean URL without `?code=` |
| Authorization (roles) | **Your app** — platform returns identity claims only. Key users and role assignments on `user_key` (`{idp_id}:{sub}`, opaque, unique across all IdPs) — never on `email` or a bare `sub` |
| Logout | Clear app session → redirect to `{VK_AUTH_URL}/auth/{VK_AUTH_PATH}/logout?return_to=…` |

### `APP_AUTH_MODE` (user-set, not platform-injected)

| Value | Behavior |
|-------|----------|
| `landing` (default) | `/` and `/chat` public; `/app` requires SSO |
| `gate` | Only `/chat` and probes are anonymous; `/` requires login |

### Runtime image hardening (image-scan)

Reference Dockerfiles invoke shared hardening scripts from [`_shared/`](_shared/) at **build time** (`COPY` + `RUN`). Build context is the **repository root** — the `.vibehub` tree is seeded when the platform repo is provisioned.

| Base | Shared script |
|------|----------------|
| `node:*-alpine` | [`node-alpine-harden.sh`](_shared/node-alpine-harden.sh) — `apk upgrade` + remove bundled npm CLI |
| `alpine` (Go final stage) | [`alpine-ca-certificates-upgrade.sh`](_shared/alpine-ca-certificates-upgrade.sh) |
| Temurin / .NET Alpine | [`alpine-apk-upgrade.sh`](_shared/alpine-apk-upgrade.sh) |
| `python:*-slim` | [`debian-apt-upgrade.sh`](_shared/debian-apt-upgrade.sh) |

Build stages may still contain toolchain CVEs; the final image is what image-scan evaluates. Rebuild after sample updates to pick up base-image fixes.

---

## HTTP contract (reference app)

| Method | Path | Access | Purpose |
|--------|------|--------|---------|
| GET | `/healthz` | Public | Liveness |
| GET | `/readyz` | Public | Readiness |
| GET | `/` | Public in `landing` mode | Landing + SSO/component status |
| GET | `/login` | Public | Start platform SSO |
| GET | `/logout` | Public | Clear app session |
| GET | `/app` | SSO required | Dashboard JSON |
| GET | `/chat` | Public | AI chat HTML UI |
| POST | `/chat` | Public | AI completion JSON `{"message":"…","model":"…"}` |

---

## Agents

1. Detect the stack from the code (manifests, entry files). `services[].skillset_id` from `GET /api/v1/agent/context` names the folder when it is not `default`.
2. Open the matching sample folder — do not mix files from different stack folders.
3. Follow bootstrap + **`aat-workflow`** for build, deploy, and log review.
4. Auth tasks → fetch **`vibehub-app-auth`** before writing middleware.

---

## Sample layout

```
.vibehub/samples/<stack id>/
  README.md      — stack-specific run commands, deps, notes
  <entry-file>   — annotated reference source (copy to service root)
  Dockerfile     — reference container build for this stack
```

The repository root is the deployable service; `.vibehub/samples/` is the **reference library** seeded by the platform.
