FROM node:24-alpine AS frontend
WORKDIR /site
COPY frontend/package.json frontend/package-lock.json ./
# Keep the locked versions and integrity hashes, use the primary registry in Docker.
RUN sed -i 's|https://registry.npmmirror.com/|https://registry.npmjs.org/|g' package-lock.json \
    && npm ci --no-audit --no-fund --fetch-retries=1
COPY frontend/ .
RUN VITE_USE_MOCK=false VITE_API_BASE_URL=/api npm run build
FROM caddy:2.10.2-alpine
COPY --from=frontend /site/dist /srv/www
COPY deploy/stand/Caddyfile /etc/caddy/Caddyfile
