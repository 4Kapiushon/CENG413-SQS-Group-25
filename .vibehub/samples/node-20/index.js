// VibeHub integration sample — one file, five platform integrations.
//
// This single index.js demonstrates everything a typical vibe-coder app needs
// from VibeHub (Express on Node 20):
//
//   1) SSO login via the platform auth proxy   — VK_AUTH_URL, VK_AUTH_PATH, VK_APP_URL
//   2) AI chat via the platform AI gateway      — VK_LLM_API_KEY, VK_LLM_BASE_URL, VK_AVAILABLE_LLM_MODELS
//   3) Postgres + Redis + Dragonfly + object storage — DATABASE_URL, REDIS_URL, DRAGONFLY_URL,
//      MINIO_*, SEAWEEDFS_*, RUSTFS_*
//   4) Mail via the platform mail gateway       — VK_MAIL_API_URL, VK_MAIL_USER, VK_MAIL_TOKEN
//
// npm install express cookie-parser openai pg redis
//
// GOLDEN RULE: every VK_*, DATABASE_URL, REDIS_URL, DRAGONFLY_URL, MINIO_*, SEAWEEDFS_* and RUSTFS_*
// value is INJECTED BY THE
// PLATFORM at deploy time. Never hardcode or commit them.
//
// DEBUGGING — use console.log / console.warn / console.error (stdout/stderr; never log secrets).
//
// Human (browser): Project → your service → Pods tab → select a pod → Logs (live tail).
//
// Agent (AAT): stream the same stdout over SSE with your agent token (deploy:read):
//   1) GET /api/v1/agent/services/{slug}/pods
//      Authorization: Bearer <agent-token>
//   2) GET /api/v1/agent/services/{slug}/pods/{pod}/logs?follow=true&tail=100
//      Same Authorization header; response is text/event-stream.
//      Parse lines prefixed with "data: " until event stream_end (10 min server cap).
// Build step logs use GET /api/v1/agent/builds/{buildId}/logs?step=… (same SSE shape).
// Do not write logs to files on the container disk — they are lost on pod restart.

const crypto = require('crypto');
const express = require('express');
const cookieParser = require('cookie-parser');
const OpenAI = require('openai');
const { Client: PgClient } = require('pg');
const { createClient: createRedisClient } = require('redis');

const SESSION_COOKIE = 'app_session';

// =============================================================================
// 1) SSO — the platform does LOGIN ONLY. Your app owns AUTHORIZATION.
// =============================================================================
//
//   VibeHub auth proxy  ->  login page, OIDC with the SSO provider, callback,
//                           one-time ?code= returned to your app.
//   YOUR APPLICATION    ->  exchange code, create YOUR session, enforce WHO may
//                           access WHAT. Authorization is 100% yours.
//
// auth_required=true only injects VK_AUTH_* env vars — YOUR middleware must
// protect routes. The edge gateway does not do it for you.

function loadAuth() {
  const authURL = (process.env.VK_AUTH_URL || '').replace(/\/+$/, '');
  const authPath = (process.env.VK_AUTH_PATH || '').replace(/^\/+|\/+$/g, '');
  const appURL = (process.env.VK_APP_URL || '').replace(/\/+$/, '');
  const enabled = Boolean(authURL && authPath && appURL);
  return {
    enabled,
    authURL,
    authPath,
    appURL,
    loginURL(returnTo) {
      // VK_AUTH_PATH is used verbatim; only return_to is encoded.
      return authURL + '/auth/' + authPath + '/login?return_to=' + encodeURIComponent(returnTo);
    },
    tokenURL() {
      return authURL + '/auth/' + authPath + '/token';
    },
  };
}

const auth = loadAuth();

// --- App session + AUTHORIZATION (your responsibility) ----------------------
//
// The helpers below are deliberately simple. In a real app you would sign the
// cookie, use a JWT, or a server-side store. requireRole is where authorization
// lives — the platform never does this for you.
//
// Pods are ephemeral and often run in multiple replicas. In-memory sessions kept
// inside the app process are lost on restart/rollout and behave inconsistently
// after scale-up (each replica has its own memory). When REDIS_URL is linked,
// prefer server-side sessions there — all replicas share the same store, so login
// state stays consistent. Store only a random session id in the cookie; keep
// user_key/roles in Redis with a TTL (EXPIRE / SET ... EX) — never omit TTL on session keys.
// Otherwise use a signed JWT or Postgres-backed sessions — Redis is optional, not required.

function setSession(res, identity) {
  // DEMO ONLY: plain cookie with email. In production persist user_key (primary key)
  // in a signed cookie / JWT / server-side session so it cannot be forged.
  res.cookie(SESSION_COOKIE, identity.email || '', { httpOnly: true });
}

function currentUser(req) {
  const email = req.cookies?.[SESSION_COOKIE];
  if (!email) return null;
  // Demo restores email only; production should load user_key from your signed session.
  return { email };
}

async function exchangeCode(code) {
  const body = new URLSearchParams({ code });
  const resp = await fetch(auth.tokenURL(), {
    method: 'POST',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    body,
  });
  if (!resp.ok) throw new Error('token exchange status ' + resp.status);
  // { sub, email, name, picture, idp_id, idp_alias, idp_label, user_key }
  // user_key = "{idp_id}:{sub}" is unique across ALL IdPs the platform serves — use it (opaque) for
  // your user records and role assignments. sub alone is only unique per IdP; email is not an identifier.
  const identity = await resp.json();
  if (!identity.user_key) throw new Error('token response without user_key'); // never fall back to email / bare sub
  return identity;
}

function requireLogin(req, res, next) {
  if (!auth.enabled) {
    req.user = { email: 'local@dev' };
    return next();
  }

  const code = req.query.code;
  if (code) {
    exchangeCode(code)
      .then((user) => {
        console.log('sso: session started user_key=%s idp=%s', user.user_key, user.idp_label);
        setSession(res, user);
        res.redirect(302, auth.appURL + req.path);
      })
      .catch((err) => {
        console.error('sso: token exchange failed:', err.message);
        res.status(401).send('login failed');
      });
    return;
  }

  const user = currentUser(req);
  if (!user) {
    const returnTo = auth.appURL + req.originalUrl;
    console.log('sso: redirecting to login path=%s', req.path);
    return res.redirect(302, auth.loginURL(returnTo));
  }
  req.user = user;
  next();
}

function requireRole(role) {
  // AUTHORIZATION — your rules, not the platform's. Map identities to roles from your DB.
  return (req, res, next) => {
    if (!appHasRole(req.user, role)) { // e.g. look up req.user.user_key in your DB (never email / bare sub)
      console.warn('authz: forbidden role=%s email=%s', role, req.user?.email);
      return res.status(403).send('forbidden — your app decides authorization');
    }
    next();
  };
}

function appHasRole(user, role) {
  // Replace with a real lookup (DB table, tenant membership, etc.).
  // Returning true here just keeps the sample runnable.
  void user;
  void role;
  return true;
}

// --- Public vs gated UX (your product choice) --------------------------------
//
// APP_AUTH_MODE (user-set on your service env, not platform-injected):
//   landing (default) — "/" and "/chat" are public; "/app" requires SSO.
//   gate              — no anonymous pages except "/chat"; "/" sends unauthenticated users to login.
//
// /login  — starts platform SSO (return_to=/app). /logout — clears your session cookie.

function authMode() {
  return process.env.APP_AUTH_MODE === 'gate' ? 'gate' : 'landing';
}

function clearSession(res) {
  res.clearCookie(SESSION_COOKIE);
}

function loginRedirect(req, res) {
  if (!auth.enabled) return res.redirect(302, '/app');
  return res.redirect(302, auth.loginURL(auth.appURL + '/app'));
}

async function dashboardPayload(user) {
  const pg = await pingPostgres();
  const rd = await pingRedis();
  const df = await pingDragonfly();
  const mn = await pingMinIO();
  const sw = await smokeS3('SEAWEEDFS');
  const rf = await smokeS3('RUSTFS');
  console.log('app: user=%s postgres=%s redis=%s dragonfly=%s minio=%s seaweedfs=%s rustfs=%s', user?.email, pg, rd, df, mn, sw, rf);
  return {
    signed_in_as: user?.email,
    ai_model: aiCfg.model,
    ai_models: aiCfg.available,
    sso: ssoStatus(),
    postgres: pg,
    redis: rd,
    dragonfly: df,
    minio: mn,
    seaweedfs: sw,
    rustfs: rf,
    mail: mailStatus(),
    logout: '/logout',
  };
}

// =============================================================================
// 2) AI — platform AI gateway via injected virtual key
// =============================================================================
//
//   VK_LLM_API_KEY            — required virtual key (budget + rate capped)
//   VK_LLM_BASE_URL           — gateway URL (OpenAI-compatible client baseURL)
//   VK_AVAILABLE_LLM_MODELS   — optional JSON array, e.g. ["claude-sonnet","gpt-4o"]
//
// VK_AVAILABLE_LLM_MODELS is NOT required for AI to work, but when present it is
// the authoritative list of models this key may call. Pick from this list —
// hardcoding a model not in the array fails at the gateway.

function loadAIConfig() {
  const apiKey = process.env.VK_LLM_API_KEY || '';
  const baseURL = process.env.VK_LLM_BASE_URL || undefined;
  let model = process.env.VK_LLM_MODEL || '';
  let available = [];
  const raw = process.env.VK_AVAILABLE_LLM_MODELS || '';
  if (raw) {
    try {
      available = JSON.parse(raw);
    } catch {
      console.warn('VK_AVAILABLE_LLM_MODELS is not valid JSON — ignoring');
    }
  }
  if (available.length > 0) {
    if (!model || !available.includes(model)) {
      console.log('model %s not in %j — using %s', model, available, available[0]);
      model = available[0];
    }
  } else if (!model) {
    model = 'gpt-4o-mini';
  }
  const client = apiKey ? new OpenAI({ apiKey, baseURL }) : null;
  return { apiKey, model, available, client };
}

const aiCfg = loadAIConfig();

function resolveModel(requested, cfg) {
  const name = String(requested || '').trim();
  if (name) {
    if (!cfg.available.length || cfg.available.includes(name)) return name;
  }
  return cfg.model;
}

function chatModels(cfg) {
  return cfg.available.length ? cfg.available : [cfg.model];
}

function chatPageHTML(cfg) {
  const opts = chatModels(cfg)
    .map(m => `<option value="${m}"${m === cfg.model ? ' selected' : ''}>${m}</option>`)
    .join('');
  return `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>AI Chat</title>
<style>
body{font-family:system-ui,sans-serif;max-width:640px;margin:2rem auto;padding:0 1rem}
label{display:block;margin-top:1rem;font-weight:600}
select,textarea,button{font:inherit;width:100%;box-sizing:border-box}
textarea{min-height:5rem;margin-top:.25rem}
#out{white-space:pre-wrap;margin-top:1rem;padding:1rem;border:1px solid #ccc;border-radius:4px;min-height:3rem}
button{margin-top:.75rem;width:auto;padding:.5rem 1.25rem;cursor:pointer}
</style>
</head>
<body>
<h1>AI Chat</h1>
<p>No login required. Models come from <code>VK_AVAILABLE_LLM_MODELS</code> when the platform injects it.</p>
<label for="model">Model</label>
<select id="model">${opts}</select>
<label for="msg">Message</label>
<textarea id="msg" placeholder="Ask something…"></textarea>
<button id="send" type="button">Send</button>
<div id="out"></div>
<script>
const modelEl=document.getElementById("model");
const msgEl=document.getElementById("msg");
const outEl=document.getElementById("out");
const sendBtn=document.getElementById("send");
sendBtn.onclick=async()=>{
  const message=msgEl.value.trim();
  if(!message)return;
  outEl.textContent="…";
  sendBtn.disabled=true;
  try{
    const r=await fetch("/chat",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({message,model:modelEl.value})});
    const data=await r.json().catch(()=>({}));
    if(!r.ok){outEl.textContent=data.error||r.statusText;return;}
    outEl.textContent=(data.model?data.model+": ":"")+(data.reply||"");
  }catch(e){outEl.textContent=String(e);}
  finally{sendBtn.disabled=false;}
};
</script>
</body>
</html>`;
}

// =============================================================================
// 3) Postgres, Redis, MinIO — injected when components are linked
// =============================================================================
//
//   DATABASE_URL  — Postgres (SQL / durable records)
//
// Tables, columns, and seed INSERTs are owned by your app. Ship an in-app migration
// runner (e.g. Knex, Prisma Migrate) for initial schema + later ALTERs; run pending
// migrations on startup or entrypoint via DATABASE_URL. Optional seed data belongs in
// the same flow (idempotent INSERT … ON CONFLICT). Do not request cluster-external DB
// access — Postgres is in-cluster only; laptop/VPN/port-forward is not a supported
// migration workflow on VibeHub.
//
//   REDIS_URL     — Redis (shared sessions across replicas, survive restarts, cache)
//
// Redis keys never expire unless you set a TTL — use EXPIRE or SET ... EX on every
// session/cache key. Stale keys accumulate forever without TTL (a common oversight).
//
// Redis logical databases (db 0–15) isolate keyspaces — useful for tenant/session
// separation. Platform REDIS_URL uses db 0. Optional REDIS_DB_NUM (user-set on your
// service deployment env, not platform-injected) selects another db index.
//
//   MINIO_*       — MinIO (object storage — never ./uploads on container disk)
//
// MinIO env: MINIO_ENDPOINT, MINIO_PORT, MINIO_USE_SSL, MINIO_ACCESS_KEY,
// MINIO_SECRET_KEY, MINIO_BUCKET. Use S3-compatible clients for PutObject.

async function pingPostgres() {
  const dsn = process.env.DATABASE_URL;
  if (!dsn) return 'not linked';
  const client = new PgClient({ connectionString: dsn, connectionTimeoutMillis: 3000 });
  try {
    await client.connect();
    await client.query(`
      CREATE TABLE IF NOT EXISTS vibehub_smoke (
        id smallint PRIMARY KEY,
        note text NOT NULL,
        touched_at timestamptz NOT NULL
      )`);
    await client.query(`
      INSERT INTO vibehub_smoke (id, note, touched_at) VALUES (1, 'sample', now())
      ON CONFLICT (id) DO UPDATE SET note = EXCLUDED.note, touched_at = now()`);
    const { rows } = await client.query(`SELECT note FROM vibehub_smoke WHERE id = 1`);
    if (!rows[0] || rows[0].note !== 'sample') return 'error: unexpected smoke row';
    return 'ok (r/w)';
  } catch (err) {
    return 'error: ' + err.message;
  } finally {
    await client.end().catch(() => {});
  }
}

// A fresh client (and hostname resolution) is opened on every call, so a linked Redis/Dragonfly
// pod's restart — which changes that pod's IP, not this hostname — never leaves this smoke
// check holding a stale address.
async function smokeRedisKV(url, key) {
  // disableOfflineQueue: true — node-redis's default (false) queues commands sent while
  // disconnected instead of rejecting them, which is exactly the failure mode that hangs a
  // request forever if the connection drops mid-command; fail fast here instead.
  const client = createRedisClient({ url, socket: { connectTimeout: 3000 }, disableOfflineQueue: true });
  try {
    await client.connect();
    const val = new Date().toISOString();
    await client.set(key, val, { EX: 120 });
    const got = await client.get(key);
    if (got !== val) return 'error: smoke mismatch';
    return 'ok (r/w)';
  } catch (err) {
    return 'error: ' + err.message;
  } finally {
    await client.disconnect().catch(() => {});
  }
}

async function pingRedis() {
  const raw = process.env.REDIS_URL;
  if (!raw) return 'not linked';
  let url = raw;
  const dbNum = process.env.REDIS_DB_NUM;
  if (dbNum && !/\/\d+$/.test(url.replace(/\/$/, ''))) {
    url = url.replace(/\/?$/, '') + '/' + dbNum;
  }
  return smokeRedisKV(url, 'vibehub:smoke:redis');
}

async function pingDragonfly() {
  const raw = process.env.DRAGONFLY_URL;
  if (!raw) return 'not linked';
  return smokeRedisKV(raw, 'vibehub:smoke:dragonfly');
}

async function pingMinIO() {
  const host = process.env.MINIO_ENDPOINT;
  if (!host) return 'not linked';
  const port = process.env.MINIO_PORT || '9000';
  const scheme = (process.env.MINIO_USE_SSL || '').toLowerCase() === 'true' ? 'https' : 'http';
  const url = scheme + '://' + host + ':' + port + '/minio/health/live';
  try {
    const resp = await fetch(url, { signal: AbortSignal.timeout(3000) });
    if (!resp.ok) return 'error: status ' + resp.status;
  } catch (err) {
    return 'error: ' + err.message;
  }
  const bucket = process.env.MINIO_BUCKET;
  if (!bucket) return 'ok';
  // Upload example (npm install @aws-sdk/client-s3 or minio):
  //   const { S3Client, PutObjectCommand } = require('@aws-sdk/client-s3');
  //   const s3 = new S3Client({
  //     endpoint: scheme + '://' + host + ':' + port,
  //     region: 'us-east-1',
  //     credentials: {
  //       accessKeyId: process.env.MINIO_ACCESS_KEY,
  //       secretAccessKey: process.env.MINIO_SECRET_KEY,
  //     },
  //     forcePathStyle: true,
  //   });
  //   await s3.send(new PutObjectCommand({ Bucket: bucket, Key: 'uploads/' + filename, Body: data }));
  return 'ok (bucket=' + bucket + ')';
}

//   SEAWEEDFS_* / RUSTFS_* — SeaweedFS / RustFS object storage (S3 API)
//
// Same six keys as MinIO under a vendor prefix: <P>_ENDPOINT, <P>_PORT, <P>_USE_SSL,
// <P>_ACCESS_KEY, <P>_SECRET_KEY, <P>_BUCKET. Prefixes differ on purpose so several stores
// can be linked to one service. Real apps should use an S3 SDK (@aws-sdk/client-s3 with
// forcePathStyle: true, region 'us-east-1'); this smoke signs requests by hand (AWS SigV4)
// only to keep the sample dependency-free.
//
// Smoke: create the bucket if missing (RustFS does not create it; SeaweedFS does), then
// PUT and GET one small object under vibehub-smoke/. Path-style URLs — in-cluster DNS has
// no per-bucket virtual hosts.

function hmac(key, data) {
  return crypto.createHmac('sha256', key).update(data).digest();
}

function sha256Hex(data) {
  return crypto.createHash('sha256').update(data).digest('hex');
}

async function s3Request(cfg, method, path, body) {
  const payload = body || '';
  const amzDate = new Date().toISOString().replace(/[-:]/g, '').replace(/\.\d{3}/, '');
  const day = amzDate.slice(0, 8);
  const payloadHash = sha256Hex(payload);
  const canonical = [method, path, '', 'host:' + cfg.host, 'x-amz-content-sha256:' + payloadHash,
    'x-amz-date:' + amzDate, '', 'host;x-amz-content-sha256;x-amz-date', payloadHash].join('\n');
  const scope = day + '/us-east-1/s3/aws4_request';
  const toSign = ['AWS4-HMAC-SHA256', amzDate, scope, sha256Hex(canonical)].join('\n');
  const kSigning = hmac(hmac(hmac(hmac('AWS4' + cfg.secretKey, day), 'us-east-1'), 's3'), 'aws4_request');
  const signature = crypto.createHmac('sha256', kSigning).update(toSign).digest('hex');
  return fetch(cfg.baseURL + path, {
    method,
    body: method === 'GET' ? undefined : payload,
    signal: AbortSignal.timeout(5000),
    headers: {
      'x-amz-content-sha256': payloadHash,
      'x-amz-date': amzDate,
      Authorization: 'AWS4-HMAC-SHA256 Credential=' + cfg.accessKey + '/' + scope
        + ', SignedHeaders=host;x-amz-content-sha256;x-amz-date, Signature=' + signature,
    },
  });
}

async function smokeS3(prefix) {
  const env = (k) => process.env[prefix + '_' + k];
  const endpoint = env('ENDPOINT');
  if (!endpoint) return 'not linked';
  const port = env('PORT');
  const scheme = (env('USE_SSL') || '').toLowerCase() === 'true' ? 'https' : 'http';
  const host = port ? endpoint + ':' + port : endpoint;
  const cfg = { host, baseURL: scheme + '://' + host, accessKey: env('ACCESS_KEY'), secretKey: env('SECRET_KEY') };
  const bucket = env('BUCKET');
  try {
    // CreateBucket is idempotent here: 409 BucketAlreadyOwnedByYou counts as success.
    const mk = await s3Request(cfg, 'PUT', '/' + bucket);
    if (!mk.ok && mk.status !== 409) return 'error: create bucket status ' + mk.status;
    const key = '/' + bucket + '/vibehub-smoke/' + prefix.toLowerCase() + '.txt';
    const val = new Date().toISOString();
    const put = await s3Request(cfg, 'PUT', key, val);
    if (!put.ok) return 'error: put status ' + put.status;
    const get = await s3Request(cfg, 'GET', key);
    if (!get.ok) return 'error: get status ' + get.status;
    if ((await get.text()) !== val) return 'error: smoke mismatch';
    return 'ok (r/w)';
  } catch (err) {
    return 'error: ' + err.message;
  }
}

// =============================================================================
// 4) Mail — platform mail gateway via injected per-service credential
// =============================================================================
//
//   VK_MAIL_API_URL — cluster-internal endpoint to POST to (never the public
//                      API — this URL is not reachable from outside the cluster)
//   VK_MAIL_USER     — for future use; non-secret credential handle (not used for auth itself,
//                      carried for symmetry with the eventual SMTP wrapper)
//   VK_MAIL_TOKEN    — bearer secret; send as `Authorization: Bearer <token>`
//
// All three are injected together, or none at all — check VK_MAIL_TOKEN before
// using the others. The platform decides the sender identity and relay; this
// app only supplies recipients, subject, and body. There is no `from` field —
// supplying one would be rejected, not silently ignored.
//
// Minting happens automatically the first time an operator turns mail ON for
// this service (Settings → Mail) — there is no button in this app's own UI to
// request a credential; it is provisioned for you.

function mailStatus() {
  return process.env.VK_MAIL_TOKEN ? 'ok' : 'not linked';
}

async function sendMail(to, subject, text) {
  const apiUrl = process.env.VK_MAIL_API_URL;
  const token = process.env.VK_MAIL_TOKEN;
  if (!apiUrl || !token) {
    const err = new Error('mail disabled — VK_MAIL_TOKEN not set');
    err.status = 503;
    throw err;
  }
  const resp = await fetch(apiUrl, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Authorization: 'Bearer ' + token },
    body: JSON.stringify({ to, subject, text }),
  });
  if (resp.status !== 202) {
    const err = new Error('mail send failed: status ' + resp.status);
    err.status = 502;
    throw err;
  }
  const body = await resp.json();
  console.log('mail: queued queue_id=%s', body.data?.queue_id);
  return body.data;
}

function ssoStatus() {
  return auth.enabled ? 'enabled' : 'not linked';
}

async function componentStatus() {
  const [postgres, redis, dragonfly, minio, seaweedfs, rustfs] = await Promise.all([
    pingPostgres(), pingRedis(), pingDragonfly(), pingMinIO(), smokeS3('SEAWEEDFS'), smokeS3('RUSTFS'),
  ]);
  console.log('components: postgres=%s redis=%s dragonfly=%s minio=%s seaweedfs=%s rustfs=%s',
    postgres, redis, dragonfly, minio, seaweedfs, rustfs);
  return { postgres, redis, dragonfly, minio, seaweedfs, rustfs };
}

async function landingText() {
  const cs = await componentStatus();
  return (
    'Welcome — public landing page (no login required).\n'
    + `sso:      ${ssoStatus()}\n`
    + `postgres: ${cs.postgres}\n`
    + `redis:     ${cs.redis}\n`
    + `dragonfly: ${cs.dragonfly}\n`
    + `minio:    ${cs.minio}\n`
    + `seaweedfs: ${cs.seaweedfs}\n`
    + `rustfs:   ${cs.rustfs}\n`
    + `mail:     ${mailStatus()}\n`
    + 'AI chat: /chat\n'
    + 'Send a test mail: POST /mail/test {"to": "you@example.com"}\n'
    + 'Sign in: /login\n'
    + 'Set APP_AUTH_MODE=gate to require login before any page.\n'
  );
}

// =============================================================================
// Express app
// =============================================================================

const app = express();
app.use(express.json());
app.use(cookieParser());

// Register probes BEFORE auth — otherwise K8s readiness redirects to login.
app.get('/healthz', (_req, res) => res.send('ok'));
app.get('/readyz', (_req, res) => res.send('ok'));

app.get('/login', (req, res) => loginRedirect(req, res));

app.get('/logout', (req, res) => {
  const user = currentUser(req);
  if (user) console.log('sso: logout email=%s', user.email);
  clearSession(res);
  res.redirect(302, '/');
});

app.get('/', async (req, res) => {
  if (authMode() === 'gate') {
    return requireLogin(req, res, async () => {
      res.json(await dashboardPayload(req.user));
    });
  }
  if (currentUser(req)) return res.redirect(302, '/app');
  res.type('text/plain').send(await landingText());
});

app.get('/chat', (_req, res) => {
  res.type('html').send(chatPageHTML(aiCfg));
});

app.get('/app', requireLogin, async (req, res) => {
  res.json(await dashboardPayload(req.user));
});

app.post('/chat', async (req, res) => {
  if (!aiCfg.client) {
    return res.status(503).send('AI disabled — VK_LLM_API_KEY not set');
  }
  const msg = String(req.body?.message || '').trim();
  if (!msg) return res.status(400).send('message is required');
  const model = resolveModel(req.body?.model, aiCfg);

  try {
    const resp = await aiCfg.client.chat.completions.create({
      model,
      max_completion_tokens: 256,
      messages: [
        { role: 'system', content: 'You are a concise assistant.' },
        { role: 'user', content: msg },
      ],
    });
    const choice = resp.choices?.[0]?.message?.content || '';
    console.log('ai: completion model=%s tokens=%s', resp.model, resp.usage?.total_tokens || 0);
    res.json({
      model: resp.model,
      reply: choice,
      total_tokens: resp.usage?.total_tokens || 0,
    });
  } catch (err) {
    console.error('ai completion failed', err);
    res.status(502).send('AI request failed');
  }
});

app.post('/mail/test', async (req, res) => {
  const to = String(req.body?.to || '').trim();
  if (!to) return res.status(400).send('to is required');
  try {
    const data = await sendMail([to], 'VibeHub sample: test mail',
      'This is a test email sent via the platform mail gateway.');
    res.json({ data });
  } catch (err) {
    console.error('mail send failed', err);
    res.status(err.status || 502).send(err.message);
  }
});

const port = process.env.PORT || '3000';
const server = app.listen(Number(port), () => {
  console.log('listening on :%s (sso_enabled=%s, ai_enabled=%s, mail_enabled=%s)',
    port, auth.enabled, Boolean(aiCfg.apiKey), mailStatus() === 'ok');
});

// The platform sends SIGTERM before killing this pod (rollout, scale-down, restart) with a
// grace period, then force-kills it. Without this, in-flight requests are dropped on every
// deploy — server.close() stops accepting new connections and lets existing ones finish.
process.on('SIGTERM', () => {
  console.log('SIGTERM received, draining connections');
  server.close(() => process.exit(0));
  // server.close()'s callback never fires if a connection never closes (e.g. a stuck
  // keep-alive) — force exit after a bounded grace period instead of hanging until the
  // platform's SIGKILL.
  setTimeout(() => process.exit(1), 20000).unref();
});

// node index.js  — default PORT 3000 (node-20 skillset)
