// VibeHub integration sample — public landing (Next.js 15 App Router).
//
// Next.js splits the same five integrations as the Go/Node single-file samples across
// routes and lib/ helpers. Copy the FULL tree (app/, lib/, middleware.ts, package.json,
// next.config.ts, tsconfig.json, Dockerfile) before your first platform build.
//
//   app/app/page.tsx        — SSO-gated dashboard (?code= exchange + session cookie)
//   app/api/chat/route.ts   — AI gateway proxy (VK_LLM_*)
//   app/api/mail/route.ts   — mail gateway proxy (VK_MAIL_*)
//   app/chat/ChatForm.tsx   — public chat UI (relative fetch — no NEXT_PUBLIC_* hostname)
//   middleware.ts           — APP_AUTH_MODE=gate (login required except /chat + probes)
//   lib/auth.ts             — VK_AUTH_* loginURL / tokenURL / exchangeCode
//   lib/components.ts       — DATABASE_URL / REDIS_URL / DRAGONFLY_URL / MINIO_* / SEAWEEDFS_* / RUSTFS_* checks
//   lib/mail.ts             — VK_MAIL_* mail send helper
//
// Five platform integrations:
//   1) SSO login via the platform auth proxy   — VK_AUTH_URL, VK_AUTH_PATH, VK_APP_URL
//   2) AI chat via the platform AI gateway      — VK_LLM_API_KEY, VK_LLM_BASE_URL, VK_AVAILABLE_LLM_MODELS
//   3) Postgres + Redis + Dragonfly + object storage — DATABASE_URL, REDIS_URL, DRAGONFLY_URL,
//      MINIO_*, SEAWEEDFS_*, RUSTFS_*
//   4) Mail via the platform mail gateway       — VK_MAIL_API_URL, VK_MAIL_USER, VK_MAIL_TOKEN
//
// GOLDEN RULE: every VK_*, DATABASE_URL, REDIS_URL, DRAGONFLY_URL, MINIO_*, SEAWEEDFS_* and RUSTFS_*
// value is INJECTED BY THE
// PLATFORM at deploy time. Never hardcode or commit them. Read VK_APP_URL from process.env
// at runtime — do NOT bake the FQDN into NEXT_PUBLIC_* at build time (forces image rebuild).
//
// APP_AUTH_MODE (your env var, not platform-injected):
//   landing — "/" and "/chat" stay public; "/app" enforces login in page code.
//   gate    — middleware.ts redirects unauthenticated users except /chat, probes, /login.
//
// DEBUGGING — console.log / console.warn / console.error to stdout (never log secrets).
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

import Link from 'next/link';
import { redirect } from 'next/navigation';
import { authMode, loadAuth, ssoStatus } from '@/lib/auth';
import { chatModels, loadAIConfig } from '@/lib/ai';
import { componentStatus } from '@/lib/components';
import { mailStatus } from '@/lib/mail';
import { getSessionUser } from '@/lib/session';

export default async function LandingPage() {
  const auth = loadAuth();
  const user = await getSessionUser();
  const mode = authMode();

  // Logged-in users skip the marketing landing — same pattern as Go/Node "/app" redirect.
  if (user && (mode === 'gate' || mode === 'landing')) {
    redirect('/app');
  }

  const cs = await componentStatus();
  const aiCfg = loadAIConfig();
  const models = chatModels(aiCfg);

  const status = {
    auth_mode: mode,
    sso: ssoStatus(auth),
    ai: aiCfg.client ? 'enabled' : 'not linked',
    ai_model: aiCfg.model,
    ai_models: models,
    postgres: cs.postgres,
    redis: cs.redis,
    dragonfly: cs.dragonfly,
    minio: cs.minio,
    seaweedfs: cs.seaweedfs,
    rustfs: cs.rustfs,
    mail: mailStatus(),
    routes: {
      landing: '/',
      chat: '/chat',
      dashboard: '/app',
      login: '/login',
      logout: '/logout',
      healthz: '/healthz',
      readyz: '/readyz',
      mail_test: 'POST /api/mail (body: { "to": "you@example.com" })',
    },
  };

  return (
    <main style={{ maxWidth: 720, margin: '2rem auto', padding: '0 1rem', lineHeight: 1.5 }}>
      <h1>VibeHub integration sample</h1>
      <p>
        Public landing page — no login required when <code>APP_AUTH_MODE=landing</code>.
        Component pings and SSO wiring status are shown below (same contract as the Go and Node samples).
      </p>

      <section style={{ marginTop: '1.5rem' }}>
        <h2 style={{ fontSize: '1.1rem', marginBottom: '0.5rem' }}>Platform status</h2>
        <pre
          style={{
            padding: '1rem',
            border: '1px solid #ccc',
            borderRadius: 4,
            overflowX: 'auto',
            fontSize: '0.9rem',
          }}
        >
          {JSON.stringify(status, null, 2)}
        </pre>
      </section>

      <section style={{ marginTop: '1.5rem' }}>
        <h2 style={{ fontSize: '1.1rem', marginBottom: '0.5rem' }}>Try the routes</h2>
        <ul>
          <li>
            <Link href="/chat">/chat</Link> — public AI chat (model picker from{' '}
            <code>VK_AVAILABLE_LLM_MODELS</code>)
          </li>
          <li>
            <Link href="/app">/app</Link> — protected dashboard (SSO redirect when auth is linked)
          </li>
          <li>
            <Link href="/login">/login</Link> — platform SSO hand-off (<code>return_to</code> must stay under{' '}
            <code>VK_APP_URL</code>)
          </li>
        </ul>
      </section>

      <p style={{ marginTop: '1.5rem', fontSize: '0.9rem', color: '#555' }}>
        Set <code>APP_AUTH_MODE=gate</code> to require login before any page except <code>/chat</code>, probes, and{' '}
        <code>/login</code>. See <code>middleware.ts</code> and <code>app/app/page.tsx</code> for the full SSO flow.
      </p>
    </main>
  );
}
