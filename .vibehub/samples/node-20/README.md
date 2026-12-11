# Skillset `node-20`

**Port:** `3000` · **Entry:** `index.js` · **Index:** [../README.md](../README.md)

Copy `index.js`, `package.json`, `package-lock.json`, and root `Dockerfile` before the first platform build.

**Lock file:** `package-lock.json` pins every dependency; the Dockerfile installs only from it (`npm ci`). After adding or upgrading a package (`npm install <pkg>`), commit the updated lock file in the same change.

## Dependencies

`express cookie-parser openai pg redis`

## Local run

```bash
npm ci
npm start
# or: node index.js
```

Default listen port **3000** (`PORT` env).

## AI Workspace live preview (M51)

Ships a root `package.json` (`main` → `index.js`, `"start": "node index.js"`) so the
`workspace-node` golden image can `npm install` and start the sample without a `"dev"`
script. Entrypoint order: Next.js (`npx next dev -H 0.0.0.0 -p 3000`) → `npm run dev` →
`npm start` → `main` / bare `index.js`.

**Vite gotcha:** the entrypoint always reserves `:3000` for its own preview bridge
and starts your `"dev"` script with `PORT=3001` (`WS_APP_PORT`), expecting the app
to bind that port. Plain Node/Express reads `process.env.PORT` automatically, but
Vite does not — a `vite.config` with a hardcoded `server.port` (or none, which
defaults to `5173`) will either collide with the bridge or never be reached by it.
If you put Vite in front of this sample, read the port from env instead:

```ts
const port = Number(process.env.PORT) || 3000;
export default defineConfig({
  server: { host: true, port, strictPort: true },
  preview: { host: true, port, strictPort: true },
});
```

## FQDN / public URL (do not break at build time)

This sample reads `VK_APP_URL` from `process.env` when the server handles redirects and SSO — never at `docker build`. If you add a SPA bundler (Vite, webpack) in front of Express, do **not** pass the public hostname via build-time env (`VITE_*`, `DefinePlugin`, etc.). Browser calls to your own API should stay **relative** (`/chat`, `/api/…`) so a new FQDN only needs redeploy + updated platform env, not a new image.

## Files

| File | Role |
|------|------|
| `index.js` | Annotated platform reference |
| `package.json` | `main` + `start` + runtime deps for local / AI Workspace |
| `Dockerfile` | Multi-stage Node 20, `EXPOSE 3000`, `/healthz`, runtime OS patch + npm CLI removed |

## Image scan hardening

The runtime stage runs `apk upgrade` and removes the npm CLI bundled with `node:20-alpine`. Production only needs `node` to run `index.js` — npm's bundled tar/glob/sigstore deps are unused and often flagged by image-scan in audit mode.
