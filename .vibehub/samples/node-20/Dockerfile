FROM node:20-alpine AS deps
WORKDIR /app
COPY package*.json ./
RUN npm ci --omit=dev --ignore-scripts

FROM node:20-alpine AS runner
WORKDIR /app
ENV NODE_ENV=production
# Harden runtime via shared script (build context = repo root; .vibehub seeded at provision).
USER root
COPY .vibehub/samples/_shared/node-alpine-harden.sh /tmp/vibehub-node-alpine-harden.sh
RUN sh /tmp/vibehub-node-alpine-harden.sh && rm /tmp/vibehub-node-alpine-harden.sh
# node:20-alpine ships a non-root `node` user at uid 1000 — reuse it (do not adduser -u 1000).
USER node
COPY --from=deps --chown=node:node /app/node_modules ./node_modules
COPY --chown=node:node . .
EXPOSE 3000
HEALTHCHECK --interval=30s --timeout=3s \
  CMD node -e "require('http').get('http://localhost:3000/healthz',(r)=>process.exit(r.statusCode===200?0:1))"
CMD ["node", "index.js"]
