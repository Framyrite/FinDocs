#!/usr/bin/env bash
# Воспроизводимая проверка SQL-схемы FinDocs MVP 2.0.
set -euo pipefail
cd "$(dirname "$0")"

IMAGE="${FINDOCS_PG_IMAGE:-pgvector/pgvector:0.8.0-pg16@sha256:a132765ec351c65111b5b675928a3a0515a466a40f97277329db8b8209ad8bc9}"
DB=findocs_sqlcheck

PG_DUMP=(pg_dump)
PG_RESTORE=(pg_restore)

if [[ "${1:-}" == "--docker" ]]; then
  NAME="findocs-sqlcheck-$$"
  docker run -d --rm --name "$NAME" -e POSTGRES_PASSWORD=sqlcheck -p 127.0.0.1::5432 "$IMAGE" >/dev/null
  trap 'docker stop "$NAME" >/dev/null' EXIT
  export PGHOST=127.0.0.1 PGUSER=postgres PGPASSWORD=sqlcheck
  export PGPORT="$(docker port "$NAME" 5432/tcp | head -1 | sed 's/.*://')"
  for _ in $(seq 1 30); do pg_isready -q && break; sleep 1; done
  sleep 2
  PG_DUMP=(docker exec -e PGPASSWORD=sqlcheck "$NAME" pg_dump -U postgres)
  PG_RESTORE=(docker exec -e PGPASSWORD=sqlcheck "$NAME" pg_restore -U postgres)
fi

PSQL=(psql -X -q -v ON_ERROR_STOP=1 --no-psqlrc)
run() {
  local out
  if ! out=$("${PSQL[@]}" -d "$DB" "$@" 2>&1); then
    echo "--- $*"; echo "$out" | grep -E 'ok  |ERROR|FAIL|CONTEXT' | sed 's/^psql:[^ ]* //;s/NOTICE:  //'; echo "FAILED"; exit 1
  fi
  local n; n=$(echo "$out" | grep -c 'NOTICE:  ok' || true)
  if [[ "$n" -eq 0 ]]; then echo "--- $* : применено"; else echo "--- $* : $n проверок ok"; fi
}

"${PSQL[@]}" -d postgres -c "DROP DATABASE IF EXISTS $DB" -c "CREATE DATABASE $DB"
echo "server: $("${PSQL[@]}" -d "$DB" -Atc 'SHOW server_version')"
"${PSQL[@]}" -d "$DB" -f 00_bootstrap.sql 2>/dev/null
"${PSQL[@]}" -d "$DB" -f 00_bootstrap.sql 2>/dev/null
echo "pgvector: $("${PSQL[@]}" -d "$DB" -Atc "SELECT extversion FROM pg_extension WHERE extname='vector'")"

run -f 0001_core.sql
run -f tests/00_harness.sql -f tests/10_core_integrity.sql
run -f 0002_auth.sql
run -f 0003_chats.sql
run -f tests/00_harness.sql -f tests/20_chats.sql
run -f 0004_embeddings.sql
run -f tests/00_harness.sql -f tests/30_embeddings.sql
run -f tests/00_harness.sql -f tests/40_rls.sql -f tests/45_delete_policy.sql -f tests/50_queries_jobs.sql -f tests/60_pool_context.sql

echo "--- pg_dump под findocs_backup"
"${PG_DUMP[@]}" --no-password -d "$DB" --role=findocs_backup -n findocs -Fc -f "/tmp/$DB.dump"
"${PSQL[@]}" -d postgres -c "DROP DATABASE IF EXISTS ${DB}_restore" -c "CREATE DATABASE ${DB}_restore"
"${PSQL[@]}" -d "${DB}_restore" -f 00_bootstrap.sql 2>/dev/null
"${PSQL[@]}" -d "${DB}_restore" -c "DROP SCHEMA findocs"
"${PG_RESTORE[@]}" --no-password -d "${DB}_restore" --exit-on-error "/tmp/$DB.dump"
A=$("${PSQL[@]}" -d "$DB" -Atc "SELECT (SELECT count(*) FROM findocs.documents)||'/'||(SELECT count(*) FROM findocs.chunks)||'/'||(SELECT count(*) FROM findocs.chat_messages)")
B=$("${PSQL[@]}" -d "${DB}_restore" -Atc "SELECT (SELECT count(*) FROM findocs.documents)||'/'||(SELECT count(*) FROM findocs.chunks)||'/'||(SELECT count(*) FROM findocs.chat_messages)")
[[ "$A" == "$B" ]] && echo "ok  восстановление: документы/чанки/сообщения совпадают ($A)" || { echo "FAIL восстановление: $A != $B"; exit 1; }
if "${PG_DUMP[@]}" --no-password -d "$DB" --role=findocs_app -n findocs -Fc -f "/tmp/$DB.app.dump" 2>/dev/null; then
  echo "FAIL pg_dump под findocs_app не должен проходить"; exit 1
else
  echo "ok  pg_dump под findocs_app отклонён (RLS/права)"
fi
"${PSQL[@]}" -d postgres -c "DROP DATABASE ${DB}_restore"

echo "--- down → up"
PGOPTIONS="-c client_min_messages=warning" "${PSQL[@]}" -d "$DB" -c "DROP SCHEMA t CASCADE"
for f in 0004_embeddings 0003_chats 0002_auth 0001_core; do "${PSQL[@]}" -d "$DB" -f "down/$f.down.sql"; done
for f in 0001_core 0002_auth 0003_chats 0004_embeddings; do "${PSQL[@]}" -d "$DB" -f "$f.sql"; done
echo "ok  down/up"

"${PSQL[@]}" -d postgres -c "DROP DATABASE $DB"
echo "ALL SQL CHECKS PASSED"
