FROM node:20-alpine AS deps
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --omit=dev --ignore-scripts

FROM node:20-alpine AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --ignore-scripts
COPY . .
ENV NEXT_TELEMETRY_DISABLED=1
RUN npm run build

FROM node:20-alpine AS runner
WORKDIR /app
ENV NODE_ENV=production
ENV NEXT_TELEMETRY_DISABLED=1
ENV PORT=3000
ENV HOSTNAME=0.0.0.0
# Harden runtime via shared script (build context = repo root; .vibehub seeded at provision).
USER root
COPY .vibehub/samples/_shared/node-alpine-harden.sh /tmp/vibehub-node-alpine-harden.sh
RUN sh /tmp/vibehub-node-alpine-harden.sh && rm /tmp/vibehub-node-alpine-harden.sh
# node:20-alpine ships a non-root `node` user at uid 1000 — reuse it (do not adduser -u 1000).
USER node
COPY --from=build --chown=node:node /app/public ./public
COPY --from=build --chown=node:node /app/.next/standalone ./
COPY --from=build --chown=node:node /app/.next/static ./.next/static
EXPOSE 3000
HEALTHCHECK --interval=30s --timeout=3s \
  CMD node -e "require('http').get('http://localhost:3000/healthz',(r)=>process.exit(r.statusCode===200?0:1))"
CMD ["node", "server.js"]
