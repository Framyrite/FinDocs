# SQL-эталон FinDocs MVP 2.0

Воспроизводимая проверка целевой схемы PostgreSQL из `architecture2.0.md` §5. Это **эталон для Alembic**, а не замена миграциям: каждая ревизия Alembic переносит соответствующий файл без изменения смысла, а тесты отсюда переносятся в pytest (integration) или запускаются как есть в CI.

| Файл | Что это | Кто выполняет | Инкремент |
|---|---|---|---|
| `00_bootstrap.sql` | роли, схема `findocs`, права на БД, расширения `citext` и `vector` | администратор PostgreSQL (superuser), один раз на окружение | до α |
| `0001_core.sql` | пользователи (с кодом восстановления), пространства, участники, папки, документы (правило удаления editor), runs/blocks/chunks, `blob_objects`, `jobs`, аудит, журнал удалений + RLS | `alembic upgrade` (роль `findocs_migrator` → `SET ROLE findocs_owner`) | α |
| `0002_auth.sql` | сессии, одноразовые токены, throttle, приглашения + RLS | Alembic | α |
| `0003_chats.sql` | чаты, сообщения, контекст и источники ответа + RLS | Alembic | α |
| `0004_embeddings.sql` | реестр embedding-моделей, векторы + RLS | Alembic | γ |
| `down/*.down.sql` | откат каждой миграции | Alembic `downgrade` | — |
| `tests/*.sql` | 186 проверок: негативные связи, инварианты, гонки с fencing, RLS под ролью приложения, политика удаления, журнал удалений, пул соединений | `run_tests.sh` | — |
| `run_tests.sh` | создаёт одноразовую БД, накатывает миграции по порядку и после каждой гоняет её тесты; проверяет `pg_dump`/`pg_restore` под ролью бэкапа и откат | разработчик, CI | — |

## Запуск

```bash
# Одноразовый контейнер с целевой версией (нужны docker и psql/pg_dump ≥ 16 на хосте)
./docs/mvp2.0/sql/run_tests.sh --docker

# Либо против своего PostgreSQL 16 + pgvector, под суперпользователем (создаст и удалит БД findocs_sqlcheck)
PGHOST=localhost PGUSER=postgres PGPASSWORD=... ./docs/mvp2.0/sql/run_tests.sh
```

Ожидаемый итог — строка `ALL SQL CHECKS PASSED`. Любая неудачная проверка печатает `FAIL [название]` и завершает скрипт с ненулевым кодом.

## Что проверено и на чём

Прогон 28.11.2026: **PostgreSQL 16.15 + pgvector 0.6.0** — все проверки пройдены, включая дамп/восстановление и откат.
Целевая версия — **pgvector 0.8.0** (`pgvector/pgvector:0.8.0-pg16`). Схема не использует возможностей, которых нет в 0.6 (HNSW и `iterative_scan` не создаются, см. ARCH §8.2), но прогон на целевом образе **обязателен** в PR A1 (Артём): выполнить `./run_tests.sh --docker`, затем закрепить digest образа:

```bash
docker pull pgvector/pgvector:0.8.0-pg16
docker inspect --format '{{index .RepoDigests 0}}' pgvector/pgvector:0.8.0-pg16
# результат вписать в FINDOCS_PG_IMAGE, compose-файлы и CI
```

## Соглашения для переноса в Alembic

- Ревизия начинается с `SET ROLE findocs_owner`; объекты создаются в схеме `findocs`.
- RLS, политики и `GRANT` для таблицы — **в той же ревизии**, что и таблица.
- `SECURITY DEFINER`-функции: владелец `findocs_owner`, `SET search_path = findocs, pg_catalog`, `REVOKE ALL ... FROM PUBLIC`, явный `GRANT EXECUTE` нужной роли.
- Приложение не использует `INSERT ... RETURNING` для `workspaces` при создании (строка ещё не видна по RLS до появления членства) — идентификаторы генерирует само.
- Каждая транзакция API начинается с `SELECT set_config('findocs.user_id', :uid, true)`; пул при возврате соединения выполняет `RESET findocs.user_id` (тест `60_pool_context.sql`).
