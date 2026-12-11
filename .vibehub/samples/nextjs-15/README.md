# Skillset `nextjs-15`

**Port:** `3000` · **Entry:** `app/page.tsx` · **Index:** [../README.md](../README.md)

Copy the full app tree (`app/`, `lib/`, `middleware.ts`, `package.json`, `package-lock.json`, `next.config.ts`, `tsconfig.json`) and root `Dockerfile` before the first platform build.

## Dependencies

`next react react-dom openai pg redis` — `package.json` pins `overrides` for `postcss`, `sharp`, `nanoid`, and `source-map-js` so transitive SCA stays clean in `.vibehub/samples/`.

## Local run

```bash
npm install
npm run dev
```

Default listen port **3000** (`PORT` env). Production image uses Next.js `output: 'standalone'` — see `Dockerfile`.

## FQDN / public URL (do not break at build time)

Next.js often tempts teams to set `NEXT_PUBLIC_APP_URL` or `NEXT_PUBLIC_API_URL` before `next build`. Those values are **frozen into the client bundle** — changing FQDN then forces a **new docker build**. This sample avoids that:

- **Server** routes and `lib/auth.ts` read `VK_APP_URL` from `process.env` at runtime.
- **Client** code uses relative `fetch('/api/chat')` — no public hostname in the browser bundle.
- **Dockerfile** has no `ARG`/`ENV` hostname before `RUN npm run build`.

If you add `NEXT_PUBLIC_*` for your own features, expect FQDN changes to require rebuild unless you serve config from a runtime API instead.

## Files

| Path | Role |
|------|------|
| `app/page.tsx` | Public landing (component status) |
| `app/chat/page.tsx` | Public AI chat UI |
| `app/app/page.tsx` | SSO-gated dashboard |
| `app/api/chat/route.ts` | AI gateway proxy |
| `app/api/mail/route.ts` | Mail gateway proxy |
| `app/healthz/route.ts` | Liveness probe (no auth) |
| `app/readyz/route.ts` | Readiness probe (no auth) |
| `lib/auth.ts` | Platform SSO helpers |
| `lib/ai.ts` | `VK_LLM_*` client |
| `lib/components.ts` | Postgres / Redis / Dragonfly / MinIO checks + SeaweedFS / RustFS S3 write→read smoke |
| `lib/mail.ts` | `VK_MAIL_*` send helper |
| `middleware.ts` | Optional `APP_AUTH_MODE=gate` |
| `Dockerfile` | Multi-stage Next 15 standalone, `EXPOSE 3000`, runtime OS patch + npm CLI removed |

## Image scan hardening

The runtime stage runs `apk upgrade` (Alpine OS CVEs such as OpenSSL) and removes the npm CLI bundled with `node:20-alpine`. Standalone mode only needs the `node` binary at runtime — npm's bundled dependencies are a common source of image-scan noise in audit mode.
