#!/bin/sh
set -eu

export FINDOCS_APP_PASSWORD="$(cat /run/secrets/app_password)"
export FINDOCS_WORKER_PASSWORD="$(cat /run/secrets/worker_password)"
export FINDOCS_MIGRATOR_PASSWORD="$(cat /run/secrets/migrator_password)"

psql -X -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<'SQL'
\getenv app FINDOCS_APP_PASSWORD
\getenv worker FINDOCS_WORKER_PASSWORD
\getenv migrator FINDOCS_MIGRATOR_PASSWORD
ALTER ROLE findocs_app PASSWORD :'app';
ALTER ROLE findocs_worker PASSWORD :'worker';
ALTER ROLE findocs_migrator PASSWORD :'migrator';
SQL
