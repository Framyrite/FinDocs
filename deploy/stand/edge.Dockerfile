FROM node:24-alpine AS frontend
WORKDIR /site
COPY frontend/package.json frontend/package-lock.json ./
COPY frontend/tools/api-types/package.json ./tools/api-types/package.json
# Keep the locked versions and integrity hashes, use the primary registry in Docker.
# npm can skip a failed optional download even when Vite needs the native binding.
RUN --mount=type=cache,target=/root/.npm,sharing=locked \
    set -eu; \
    sed -i 's|https://registry.npmmirror.com/|https://registry.npmjs.org/|g' package-lock.json; \
    install_frontend() { \
        npm ci --include=optional --no-audit --no-fund --fetch-retries=1 --prefer-offline \
            && node -e "require('lightningcss'); require('rolldown')"; \
    }; \
    install_frontend || install_frontend
COPY frontend/ .
COPY docs/mvp2.0/openapi.yaml /docs/mvp2.0/openapi.yaml
COPY qa/contracts/fixtures/session.json qa/contracts/fixtures/auth_response.json qa/contracts/fixtures/error_response.json qa/contracts/fixtures/recovery_code_response.json /qa/contracts/fixtures/
RUN VITE_USE_MOCK=false VITE_API_BASE_URL=/api npm run build
FROM caddy:2.10.2-alpine
COPY --from=frontend /site/dist /srv/www
COPY deploy/stand/Caddyfile /etc/caddy/Caddyfile
