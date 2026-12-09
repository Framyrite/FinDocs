#!/bin/sh
set -eu

case "$1" in
    migrate)
        export FINDOCS_DATABASE_URL="postgresql+psycopg://findocs_migrator:$(cat /run/secrets/migrator_password)@db/findocs"
        exec alembic upgrade head
        ;;
    api)
        export FINDOCS_DATABASE_URL="postgresql+psycopg://findocs_app:$(cat /run/secrets/app_password)@db/findocs"
        export FINDOCS_CURSOR_SECRET="$(cat /run/secrets/cursor_secret)"
        exec uvicorn app.alpha_pg:create_postgres_app --factory --host 0.0.0.0 --port 8000 \
            --workers 1 --no-access-log --proxy-headers --forwarded-allow-ips "$FINDOCS_EDGE_IP"
        ;;
    worker)
        export FINDOCS_WORKER_DATABASE_URL="postgresql+psycopg://findocs_worker:$(cat /run/secrets/worker_password)@db/findocs"
        export FINDOCS_CURSOR_SECRET="$(cat /run/secrets/cursor_secret)"
        exec python -m app.worker
        ;;
    create-stand-account)
        export FINDOCS_WORKER_DATABASE_URL="postgresql+psycopg://findocs_worker:$(cat /run/secrets/worker_password)@db/findocs"
        export FINDOCS_CURSOR_SECRET="$(cat /run/secrets/cursor_secret)"
        exec python -m app.alpha_pg "$@"
        ;;
    *) exit 64 ;;
esac
