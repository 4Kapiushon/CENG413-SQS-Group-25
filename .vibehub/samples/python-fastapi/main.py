# VibeHub integration sample — one file, five platform integrations.
#
# This single main.py demonstrates everything a typical vibe-coder app needs
# from VibeHub (FastAPI):
#
#   1) SSO login via the platform auth proxy   — VK_AUTH_URL, VK_AUTH_PATH, VK_APP_URL
#   2) AI chat via the platform AI gateway      — VK_LLM_API_KEY, VK_LLM_BASE_URL, VK_AVAILABLE_LLM_MODELS
#   3) Postgres + Redis + Dragonfly + object storage — DATABASE_URL, REDIS_URL, DRAGONFLY_URL,
#      MINIO_*, SEAWEEDFS_*, RUSTFS_*
#   4) Mail via the platform mail gateway       — VK_MAIL_API_URL, VK_MAIL_USER, VK_MAIL_TOKEN
#
# pip install fastapi uvicorn httpx openai redis psycopg[binary]
#
# GOLDEN RULE: every VK_*, DATABASE_URL, REDIS_URL, DRAGONFLY_URL, MINIO_*, SEAWEEDFS_* and RUSTFS_*
# value is INJECTED BY THE
# PLATFORM at deploy time. Never hardcode or commit them.
#
# DEBUGGING — use logging to stdout (never log secrets).
#
# Human (browser): Project → your service → Pods tab → select a pod → Logs (live tail).
#
# Agent (AAT): stream the same stdout over SSE with your agent token (deploy:read):
#   1) GET /api/v1/agent/services/{slug}/pods
#      Authorization: Bearer <agent-token>
#   2) GET /api/v1/agent/services/{slug}/pods/{pod}/logs?follow=true&tail=100
#      Same Authorization header; response is text/event-stream.
#      Parse lines prefixed with "data: " until event stream_end (10 min server cap).
# Build step logs use GET /api/v1/agent/builds/{buildId}/logs?step=… (same SSE shape).
# Do not write logs to files on the container disk — they are lost on pod restart.

import hashlib
import hmac
import json
import logging
import os
from datetime import datetime, timezone
from typing import Annotated
from urllib.parse import quote

import httpx
import psycopg
import redis
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse
from openai import OpenAI
from pydantic import BaseModel

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
log = logging.getLogger("vibehub-sample")

# =============================================================================
# 1) SSO — the platform does LOGIN ONLY. Your app owns AUTHORIZATION.
# =============================================================================
#
#   VibeHub auth proxy  ->  login page, OIDC with the SSO provider, callback,
#                           one-time ?code= returned to your app.
#   YOUR APPLICATION    ->  exchange code, create YOUR session, enforce WHO may
#                           access WHAT. Authorization is 100% yours.
#
# auth_required=true only injects VK_AUTH_* env vars — YOUR middleware must
# protect routes. The edge gateway does not do it for you.

SESSION_COOKIE = "app_session"


class VibehubAuth:
    def __init__(self) -> None:
        self.auth_url = (os.getenv("VK_AUTH_URL") or "").rstrip("/")
        self.auth_path = (os.getenv("VK_AUTH_PATH") or "").strip("/")
        self.app_url = (os.getenv("VK_APP_URL") or "").rstrip("/")
        self.enabled = bool(self.auth_url and self.auth_path and self.app_url)

    def login_url(self, return_to: str) -> str:
        # VK_AUTH_PATH is used verbatim; only return_to is encoded.
        return f"{self.auth_url}/auth/{self.auth_path}/login?return_to={quote(return_to, safe='')}"

    def token_url(self) -> str:
        return f"{self.auth_url}/auth/{self.auth_path}/token"

    async def exchange(self, code: str) -> dict:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.post(self.token_url(), data={"code": code})
        if resp.status_code != 200:
            log.warning("sso: token exchange failed status=%s", resp.status_code)
            raise HTTPException(status_code=401, detail="token exchange failed")
        # { sub, email, name, picture, idp_id, idp_alias, idp_label, user_key }
        # user_key = "{idp_id}:{sub}" is unique across ALL IdPs the platform serves — use it (as an
        # opaque string) for your user records and role assignments. sub alone is only unique per IdP
        # and email is not an identifier (the same address can exist in two organisations).
        identity = resp.json()
        if not identity.get("user_key"):  # never fall back to email / bare sub
            raise HTTPException(status_code=401, detail="token response without user_key")
        log.info("sso: session started user_key=%s idp=%s", identity.get("user_key"), identity.get("idp_label"))
        return identity


auth = VibehubAuth()


# --- App session + AUTHORIZATION (your responsibility) ----------------------
#
# The helpers below are deliberately simple. In a real app you would sign the
# cookie, use a JWT, or a server-side store. require_role is where authorization
# lives — the platform never does this for you.
#
# Pods are ephemeral and often run in multiple replicas. In-memory sessions kept
# inside the app process are lost on restart/rollout and behave inconsistently
# after scale-up (each replica has its own memory). When REDIS_URL is linked,
# prefer server-side sessions there — all replicas share the same store, so login
# state stays consistent. Store only a random session id in the cookie; keep
# user_key/roles in Redis with a TTL (EXPIRE / SET ... EX) — never omit TTL on session keys.
# Otherwise use a signed JWT or Postgres-backed sessions — Redis is optional, not required.


def set_session(response: Response, identity: dict) -> None:
    # DEMO ONLY: plain cookie with email. In production persist user_key (primary key)
    # in a signed cookie / JWT / server-side session so it cannot be forged.
    response.set_cookie(SESSION_COOKIE, identity.get("email", ""), httponly=True)


def current_user(request: Request) -> dict | None:
    email = request.cookies.get(SESSION_COOKIE)
    if not email:
        return None
    # Demo restores email only; production should load user_key from your signed session.
    return {"email": email}


async def require_login(request: Request) -> dict:
    """LOGIN enforcement (SSO). Platform told us WHO — we gate access."""
    if not auth.enabled:
        return {"email": "local@dev"}  # SSO off locally

    user = current_user(request)
    if not user:
        return_to = auth.app_url + str(request.url.path)
        if request.url.query:
            return_to += "?" + request.url.query
        log.info("sso: redirecting to login path=%s", request.url.path)
        raise HTTPException(status_code=307, headers={"Location": auth.login_url(return_to)})
    return user


def require_role(role: str):
    """AUTHORIZATION — your rules, not the platform's."""

    async def _dep(user: Annotated[dict, Depends(require_login)]) -> dict:
        if not app_has_role(user, role):  # e.g. look up user["user_key"] in your DB (never email / bare sub)
            log.warning("authz: forbidden role=%s email=%s", role, user.get("email"))
            raise HTTPException(status_code=403, detail="forbidden — your app decides authorization")
        return user

    return _dep


def app_has_role(user: dict, role: str) -> bool:
    # Replace with a real lookup (DB table, tenant membership, etc.).
    # Returning True here just keeps the sample runnable.
    _ = user, role
    return True


# --- Public vs gated UX (your product choice) --------------------------------
#
# APP_AUTH_MODE (user-set on your service env, not platform-injected):
#   landing (default) — "/" and "/chat" are public; "/app" requires SSO.
#   gate              — no anonymous pages except "/chat"; "/" sends unauthenticated users to login.
#
# /login  — starts platform SSO (return_to=/app). /logout — clears your session cookie.


def auth_mode() -> str:
    return "gate" if os.getenv("APP_AUTH_MODE", "").lower() == "gate" else "landing"


def clear_session(response: Response) -> None:
    response.delete_cookie(SESSION_COOKIE)


def dashboard_payload(user: dict) -> dict:
    pg = ping_postgres()
    rd = ping_redis()
    df = ping_dragonfly()
    mn = ping_minio()
    sw = smoke_s3("SEAWEEDFS")
    rf = smoke_s3("RUSTFS")
    log.info(
        "app: user=%s postgres=%s redis=%s dragonfly=%s minio=%s seaweedfs=%s rustfs=%s",
        user.get("email"), pg, rd, df, mn, sw, rf,
    )
    return {
        "signed_in_as": user.get("email"),
        "ai_model": ai_cfg["model"],
        "ai_models": ai_cfg["available"],
        "sso": sso_status(),
        "postgres": pg,
        "redis": rd,
        "dragonfly": df,
        "minio": mn,
        "seaweedfs": sw,
        "rustfs": rf,
        "mail": mail_status(),
        "logout": "/logout",
    }


# =============================================================================
# 2) AI — platform AI gateway via injected virtual key
# =============================================================================
#
#   VK_LLM_API_KEY            — required virtual key (budget + rate capped)
#   VK_LLM_BASE_URL           — gateway URL (OpenAI-compatible client base_url)
#   VK_AVAILABLE_LLM_MODELS   — optional JSON array, e.g. ["claude-sonnet","gpt-4o"]
#
# VK_AVAILABLE_LLM_MODELS is NOT required for AI to work, but when present it is
# the authoritative list of models this key may call. Pick from this list —
# hardcoding a model not in the array fails at the gateway.


def load_ai_config() -> dict:
    api_key = os.getenv("VK_LLM_API_KEY", "")
    base_url = os.getenv("VK_LLM_BASE_URL") or None
    model = os.getenv("VK_LLM_MODEL") or ""
    available: list[str] = []
    raw = os.getenv("VK_AVAILABLE_LLM_MODELS", "")
    if raw:
        try:
            available = json.loads(raw)
        except json.JSONDecodeError:
            log.warning("VK_AVAILABLE_LLM_MODELS is not valid JSON — ignoring")

    if available:
        if not model or model not in available:
            log.info("model %r not in %s — using %r", model, available, available[0])
            model = available[0]
    elif not model:
        model = "gpt-4o-mini"

    client = OpenAI(api_key=api_key, base_url=base_url) if api_key else None
    return {"api_key": api_key, "model": model, "available": available, "client": client}


ai_cfg = load_ai_config()


class ChatBody(BaseModel):
    message: str
    model: str | None = None


def resolve_model(requested: str | None, cfg: dict) -> str:
    requested = (requested or "").strip()
    available: list[str] = cfg["available"]
    if requested:
        if not available or requested in available:
            return requested
    return cfg["model"]


def chat_models(cfg: dict) -> list[str]:
    available: list[str] = cfg["available"]
    return available if available else [cfg["model"]]


def chat_page_html(cfg: dict) -> str:
    opts = []
    for m in chat_models(cfg):
        sel = " selected" if m == cfg["model"] else ""
        opts.append(f'<option value="{m}"{sel}>{m}</option>')
    options = "\n".join(opts)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>AI Chat</title>
<style>
body{{font-family:system-ui,sans-serif;max-width:640px;margin:2rem auto;padding:0 1rem}}
label{{display:block;margin-top:1rem;font-weight:600}}
select,textarea,button{{font:inherit;width:100%;box-sizing:border-box}}
textarea{{min-height:5rem;margin-top:.25rem}}
#out{{white-space:pre-wrap;margin-top:1rem;padding:1rem;border:1px solid #ccc;border-radius:4px;min-height:3rem}}
button{{margin-top:.75rem;width:auto;padding:.5rem 1.25rem;cursor:pointer}}
</style>
</head>
<body>
<h1>AI Chat</h1>
<p>No login required. Models come from <code>VK_AVAILABLE_LLM_MODELS</code> when the platform injects it.</p>
<label for="model">Model</label>
<select id="model">
{options}
</select>
<label for="msg">Message</label>
<textarea id="msg" placeholder="Ask something…"></textarea>
<button id="send" type="button">Send</button>
<div id="out"></div>
<script>
const modelEl=document.getElementById("model");
const msgEl=document.getElementById("msg");
const outEl=document.getElementById("out");
const sendBtn=document.getElementById("send");
sendBtn.onclick=async()=>{{
  const message=msgEl.value.trim();
  if(!message)return;
  outEl.textContent="…";
  sendBtn.disabled=true;
  try{{
    const r=await fetch("/chat",{{method:"POST",headers:{{"Content-Type":"application/json"}},body:JSON.stringify({{message,model:modelEl.value}})}});
    const data=await r.json().catch(()=>({{}}));
    if(!r.ok){{outEl.textContent=data.detail||r.statusText;return;}}
    outEl.textContent=(data.model?data.model+": ":"")+(data.reply||"");
  }}catch(e){{outEl.textContent=String(e);}}
  finally{{sendBtn.disabled=false;}}
}};
</script>
</body>
</html>"""


# =============================================================================
# 3) Postgres, Redis, MinIO — injected when components are linked
# =============================================================================
#
#   DATABASE_URL  — Postgres (SQL / durable records)
#
# Tables, columns, and seed INSERTs are owned by your app. Ship an in-app migration
# runner (e.g. Alembic, Django migrations) for initial schema + later ALTERs; run
# pending migrations on startup or entrypoint via DATABASE_URL. Optional seed data
# belongs in the same flow (idempotent INSERT … ON CONFLICT). Do not request
# cluster-external DB access — Postgres is in-cluster only; laptop/VPN/port-forward is
# not a supported migration workflow on VibeHub.
#
#   REDIS_URL     — Redis (shared sessions across replicas, survive restarts, cache)
#
# Reuse one client/pool (below) — redis.from_url() on every request leaks sockets.
#
# Redis keys never expire unless you set a TTL — use EXPIRE or SET ... EX on every
# session/cache key. Stale keys accumulate forever without TTL (a common oversight).
#
# Redis logical databases (db 0–15) isolate keyspaces — useful for tenant/session
# separation. Platform REDIS_URL uses db 0. Optional REDIS_DB_NUM (user-set on your
# service deployment env, not platform-injected) selects another db index.
#
#   MINIO_*       — MinIO (object storage — never ./uploads on container disk)
#
# MinIO env: MINIO_ENDPOINT, MINIO_PORT, MINIO_USE_SSL, MINIO_ACCESS_KEY,
# MINIO_SECRET_KEY, MINIO_BUCKET. Use S3-compatible clients for PutObject.


def ping_postgres() -> str:
    dsn = os.getenv("DATABASE_URL")
    if not dsn:
        return "not linked"
    try:
        with psycopg.connect(dsn, connect_timeout=3) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS vibehub_smoke (
                    id smallint PRIMARY KEY,
                    note text NOT NULL,
                    touched_at timestamptz NOT NULL
                )
                """
            )
            conn.execute(
                """
                INSERT INTO vibehub_smoke (id, note, touched_at) VALUES (1, 'sample', now())
                ON CONFLICT (id) DO UPDATE SET note = EXCLUDED.note, touched_at = now()
                """
            )
            row = conn.execute("SELECT note FROM vibehub_smoke WHERE id = 1").fetchone()
            if not row or row[0] != "sample":
                return "error: unexpected smoke row"
        return "ok (r/w)"
    except Exception as exc:
        return f"error: {exc}"


_redis_client: redis.Redis | None = None


def redis_client() -> redis.Redis | None:
    """Lazy singleton — from_url() creates a connection pool; call once per process.

    Safe across a linked Redis/Dragonfly pod restart (which changes that pod's IP, not this
    hostname): the pool opens sockets lazily and re-resolves the hostname on every new
    connection, so a broken connection after a restart is replaced with a fresh, correctly
    resolved one — no manual reconnect/DNS-refresh logic needed here.
    """
    global _redis_client
    raw = os.getenv("REDIS_URL")
    if not raw:
        return None
    if _redis_client is None:
        kwargs: dict = {"socket_connect_timeout": 3}
        db_raw = os.getenv("REDIS_DB_NUM")
        if db_raw:
            try:
                kwargs["db"] = int(db_raw)
            except ValueError:
                pass
        _redis_client = redis.from_url(raw, **kwargs)
    return _redis_client


def _smoke_redis_kv(client: redis.Redis, key: str) -> str:
    """SET + GET with TTL — proves the URL works beyond PING."""
    try:
        val = datetime.now(timezone.utc).isoformat()
        client.set(key, val, ex=120)
        got = client.get(key)
        if got is None:
            return "error: smoke miss"
        if isinstance(got, bytes):
            got = got.decode()
        if got != val:
            return "error: smoke mismatch"
        return "ok (r/w)"
    except Exception as exc:
        return f"error: {exc}"


def ping_redis() -> str:
    client = redis_client()
    if client is None:
        return "not linked"
    return _smoke_redis_kv(client, "vibehub:smoke:redis")


_dragonfly_client: redis.Redis | None = None


def dragonfly_client() -> redis.Redis | None:
    """Lazy singleton for DRAGONFLY_URL (Redis-protocol compatible; can link with Redis).

    Same restart-safety as redis_client() above: the pool re-resolves the hostname on every
    new connection, so a broken connection after the linked pod's own restart is replaced
    with a fresh, correctly resolved one.
    """
    global _dragonfly_client
    raw = os.getenv("DRAGONFLY_URL")
    if not raw:
        return None
    if _dragonfly_client is None:
        _dragonfly_client = redis.from_url(raw, socket_connect_timeout=3)
    return _dragonfly_client


def ping_dragonfly() -> str:
    client = dragonfly_client()
    if client is None:
        return "not linked"
    return _smoke_redis_kv(client, "vibehub:smoke:dragonfly")


def ping_minio() -> str:
    host = os.getenv("MINIO_ENDPOINT")
    if not host:
        return "not linked"
    port = os.getenv("MINIO_PORT") or "9000"
    scheme = "https" if os.getenv("MINIO_USE_SSL", "").lower() == "true" else "http"
    url = f"{scheme}://{host}:{port}/minio/health/live"
    try:
        import urllib.request

        with urllib.request.urlopen(url, timeout=3) as resp:
            if resp.status != 200:
                return f"error: status {resp.status}"
    except Exception as exc:
        return f"error: {exc}"
    bucket = os.getenv("MINIO_BUCKET")
    if not bucket:
        return "ok"
    # Upload example (pip install minio):
    #   from minio import Minio
    #   client = Minio(
    #       f"{host}:{port}",
    #       access_key=os.getenv("MINIO_ACCESS_KEY"),
    #       secret_key=os.getenv("MINIO_SECRET_KEY"),
    #       secure=scheme == "https",
    #   )
    #   client.put_object(bucket, f"uploads/{filename}", data, length)
    return f"ok (bucket={bucket})"


#   SEAWEEDFS_* / RUSTFS_* — SeaweedFS / RustFS object storage (S3 API)
#
# Same six keys as MinIO under a vendor prefix: <P>_ENDPOINT, <P>_PORT, <P>_USE_SSL,
# <P>_ACCESS_KEY, <P>_SECRET_KEY, <P>_BUCKET. Prefixes differ on purpose so several stores
# can be linked to one service. Real apps should use an S3 SDK (boto3 with
# Config(s3={"addressing_style": "path"}), region_name="us-east-1"); this smoke signs
# requests by hand (AWS SigV4) only to keep the sample dependency-free.
#
# Smoke: create the bucket if missing (RustFS does not create it; SeaweedFS does), then
# PUT and GET one small object under vibehub-smoke/. Path-style URLs — in-cluster DNS has
# no per-bucket virtual hosts.


def _s3_request(client: httpx.Client, host: str, access_key: str, secret_key: str,
                method: str, path: str, body: bytes = b"") -> httpx.Response:
    now = datetime.now(timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    day = amz_date[:8]
    payload_hash = hashlib.sha256(body).hexdigest()
    signed_headers = "host;x-amz-content-sha256;x-amz-date"
    canonical = "\n".join([
        method, path, "", f"host:{host}", f"x-amz-content-sha256:{payload_hash}",
        f"x-amz-date:{amz_date}", "", signed_headers, payload_hash,
    ])
    scope = f"{day}/us-east-1/s3/aws4_request"
    to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical.encode()).hexdigest()])
    key = ("AWS4" + secret_key).encode()
    for part in (day, "us-east-1", "s3", "aws4_request"):
        key = hmac.new(key, part.encode(), hashlib.sha256).digest()
    signature = hmac.new(key, to_sign.encode(), hashlib.sha256).hexdigest()
    headers = {
        "x-amz-content-sha256": payload_hash,
        "x-amz-date": amz_date,
        "Authorization": f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, "
                         f"SignedHeaders={signed_headers}, Signature={signature}",
    }
    return client.request(method, path, content=body if method != "GET" else None, headers=headers)


def smoke_s3(prefix: str) -> str:
    endpoint = os.getenv(f"{prefix}_ENDPOINT")
    if not endpoint:
        return "not linked"
    port = os.getenv(f"{prefix}_PORT")
    scheme = "https" if os.getenv(f"{prefix}_USE_SSL", "").lower() == "true" else "http"
    host = f"{endpoint}:{port}" if port else endpoint
    access_key = os.getenv(f"{prefix}_ACCESS_KEY", "")
    secret_key = os.getenv(f"{prefix}_SECRET_KEY", "")
    bucket = os.getenv(f"{prefix}_BUCKET", "")
    try:
        with httpx.Client(base_url=f"{scheme}://{host}", timeout=5) as client:
            # CreateBucket is idempotent here: 409 BucketAlreadyOwnedByYou counts as success.
            mk = _s3_request(client, host, access_key, secret_key, "PUT", f"/{bucket}")
            if mk.status_code not in (200, 409):
                return f"error: create bucket status {mk.status_code}"
            key = f"/{bucket}/vibehub-smoke/{prefix.lower()}.txt"
            val = datetime.now(timezone.utc).isoformat()
            put = _s3_request(client, host, access_key, secret_key, "PUT", key, val.encode())
            if put.status_code != 200:
                return f"error: put status {put.status_code}"
            get = _s3_request(client, host, access_key, secret_key, "GET", key)
            if get.status_code != 200:
                return f"error: get status {get.status_code}"
            if get.text != val:
                return "error: smoke mismatch"
            return "ok (r/w)"
    except Exception as exc:
        return f"error: {exc}"


# =============================================================================
# 4) Mail — platform mail gateway via injected per-service credential
# =============================================================================
#
#   VK_MAIL_API_URL — cluster-internal endpoint to POST to (never the public
#                      API — this URL is not reachable from outside the cluster)
#   VK_MAIL_USER     — for future use; non-secret credential handle (not used for auth itself,
#                      carried for symmetry with the eventual SMTP wrapper)
#   VK_MAIL_TOKEN    — bearer secret; send as `Authorization: Bearer <token>`
#
# All three are injected together, or none at all — check VK_MAIL_TOKEN before
# using the others. The platform decides the sender identity and relay; this
# app only supplies recipients, subject, and body. There is no `from` field —
# supplying one would be rejected, not silently ignored.
#
# Minting happens automatically the first time an operator turns mail ON for
# this service (Settings → Mail) — there is no button in this app's own UI to
# request a credential; it is provisioned for you.


def mail_status() -> str:
    return "ok" if os.getenv("VK_MAIL_TOKEN") else "not linked"


async def send_mail(to: list[str], subject: str, text: str) -> dict:
    api_url = os.getenv("VK_MAIL_API_URL")
    token = os.getenv("VK_MAIL_TOKEN")
    if not api_url or not token:
        raise HTTPException(status_code=503, detail="mail disabled — VK_MAIL_TOKEN not set")

    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.post(
            api_url,
            headers={"Authorization": f"Bearer {token}"},
            json={"to": to, "subject": subject, "text": text},
        )
    if resp.status_code != 202:
        log.warning("mail: send failed status=%s body=%s", resp.status_code, resp.text[:200])
        raise HTTPException(status_code=502, detail="mail send failed")
    body = resp.json()
    log.info("mail: queued queue_id=%s", body.get("data", {}).get("queue_id"))
    return body.get("data", {})


class MailTestBody(BaseModel):
    to: str


def sso_status() -> str:
    return "enabled" if auth.enabled else "not linked"


def component_status() -> dict[str, str]:
    pg = ping_postgres()
    rd = ping_redis()
    df = ping_dragonfly()
    mn = ping_minio()
    sw = smoke_s3("SEAWEEDFS")
    rf = smoke_s3("RUSTFS")
    log.info(
        "components: postgres=%s redis=%s dragonfly=%s minio=%s seaweedfs=%s rustfs=%s",
        pg, rd, df, mn, sw, rf,
    )
    return {"postgres": pg, "redis": rd, "dragonfly": df, "minio": mn, "seaweedfs": sw, "rustfs": rf}


def landing_text() -> str:
    cs = component_status()
    return (
        "Welcome — public landing page (no login required).\n"
        f"sso:      {sso_status()}\n"
        f"postgres:  {cs['postgres']}\n"
        f"redis:     {cs['redis']}\n"
        f"dragonfly: {cs['dragonfly']}\n"
        f"minio:     {cs['minio']}\n"
        f"seaweedfs: {cs['seaweedfs']}\n"
        f"rustfs:    {cs['rustfs']}\n"
        f"mail:     {mail_status()}\n"
        "AI chat: /chat\n"
        "Send a test mail: POST /mail/test {\"to\": \"you@example.com\"}\n"
        "Sign in: /login\n"
        "Set APP_AUTH_MODE=gate to require login before any page.\n"
    )


# =============================================================================
# FastAPI app
# =============================================================================

app = FastAPI(title="VibeHub sample")


@app.get("/healthz")
@app.get("/readyz")
async def probes() -> PlainTextResponse:
    # Register probes BEFORE auth — otherwise K8s readiness redirects to login.
    return PlainTextResponse("ok")


@app.get("/login")
async def login_start():
    if not auth.enabled:
        return RedirectResponse("/app", status_code=302)
    return RedirectResponse(auth.login_url(auth.app_url + "/app"), status_code=302)


@app.get("/logout")
async def logout():
    resp = RedirectResponse("/", status_code=302)
    clear_session(resp)
    return resp


@app.get("/")
async def home(request: Request):
    if auth_mode() == "gate":
        user = await require_login(request)
        return dashboard_payload(user)
    user = current_user(request)
    if user:
        return RedirectResponse("/app", status_code=302)
    return PlainTextResponse(landing_text())


@app.get("/chat", response_class=HTMLResponse)
async def chat_page() -> HTMLResponse:
    return HTMLResponse(chat_page_html(ai_cfg))


@app.get("/app")
async def app_dashboard(request: Request):
    if auth.enabled and request.query_params.get("code"):
        user = await auth.exchange(request.query_params["code"])
        resp = RedirectResponse("/app", status_code=302)
        set_session(resp, user)
        return resp
    user = await require_login(request)
    return dashboard_payload(user)


@app.post("/chat")
async def chat(body: ChatBody):
    client = ai_cfg["client"]
    if not client:
        raise HTTPException(status_code=503, detail="AI disabled — VK_LLM_API_KEY not set")

    msg = body.message.strip()
    if not msg:
        raise HTTPException(status_code=400, detail="message is required")
    model = resolve_model(body.model, ai_cfg)

    try:
        resp = client.chat.completions.create(
            model=model,
            max_completion_tokens=256,
            messages=[
                {"role": "system", "content": "You are a concise assistant."},
                {"role": "user", "content": msg},
            ],
        )
    except Exception as exc:
        log.exception("ai completion failed")
        raise HTTPException(status_code=502, detail="AI request failed") from exc

    choice = resp.choices[0].message.content if resp.choices else ""
    log.info("ai: completion model=%s tokens=%s", resp.model, resp.usage.total_tokens if resp.usage else 0)
    return {
        "model": resp.model,
        "reply": choice,
        "total_tokens": resp.usage.total_tokens if resp.usage else 0,
    }


@app.post("/mail/test")
async def mail_test(body: MailTestBody):
    to = body.to.strip()
    if not to:
        raise HTTPException(status_code=400, detail="to is required")
    return await send_mail(
        to=[to],
        subject="VibeHub sample: test mail",
        text="This is a test email sent via the platform mail gateway.",
    )


# uvicorn main:app --host 0.0.0.0 --port \${PORT:-8000}
