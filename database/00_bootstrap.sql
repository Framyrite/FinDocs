-- FinDocs MVP 2.0 — bootstrap кластера/БД. Выполняет администратор PostgreSQL (superuser)
-- ОДИН РАЗ на окружение, ДО Alembic. Не является миграцией Alembic: роли — объекты кластера.
-- Идемпотентен. Пароли ролей задаются отдельно: ALTER ROLE ... PASSWORD '...' (не хранить в git).
--
-- Запуск: psql -v ON_ERROR_STOP=1 -d <db> -f 00_bootstrap.sql

-- 1. Роли ---------------------------------------------------------------------
DO $$
BEGIN
    -- Владелец схемы и всех объектов. Не логинится. Владелец таблиц обходит RLS,
    -- поэтому под ним работают только миграции и SECURITY DEFINER-функции.
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'findocs_owner') THEN
        CREATE ROLE findocs_owner NOLOGIN;
    END IF;
    -- Миграции (alembic): логинится и делает SET ROLE findocs_owner.
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'findocs_migrator') THEN
        CREATE ROLE findocs_migrator LOGIN NOINHERIT;
    END IF;
    -- API (пользовательские запросы). Подчиняется RLS. Без DDL.
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'findocs_app') THEN
        CREATE ROLE findocs_app LOGIN NOBYPASSRLS;
    END IF;
    -- Worker и админ-CLI: обработка, purge, GC по всем пространствам. Отдельный DSN,
    -- никогда не используется процессом API.
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'findocs_worker') THEN
        CREATE ROLE findocs_worker LOGIN BYPASSRLS;
    END IF;
    -- Резервное копирование: pg_dump с включённым RLS требует BYPASSRLS
    -- (pg_read_all_data сам по себе RLS не обходит).
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'findocs_backup') THEN
        CREATE ROLE findocs_backup LOGIN BYPASSRLS;
    END IF;
END $$;

GRANT findocs_owner TO findocs_migrator;
GRANT pg_read_all_data TO findocs_backup;
ALTER ROLE findocs_backup SET default_transaction_read_only = on;

-- 2. Схемы --------------------------------------------------------------------
-- Никто, кроме владельца, не создаёт объекты в используемых схемах
-- (защита SECURITY DEFINER-функций от подмены объектов через search_path).
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
CREATE SCHEMA IF NOT EXISTS findocs AUTHORIZATION findocs_owner;
REVOKE ALL ON SCHEMA findocs FROM PUBLIC;
GRANT USAGE ON SCHEMA findocs TO findocs_app, findocs_worker, findocs_backup;

DO $$
BEGIN
    EXECUTE format('REVOKE ALL ON DATABASE %I FROM PUBLIC', current_database());
    EXECUTE format('GRANT CONNECT, TEMPORARY ON DATABASE %I TO findocs_owner, findocs_migrator, findocs_app, findocs_worker, findocs_backup', current_database());
END $$;

ALTER ROLE findocs_owner    SET search_path = findocs, public;
ALTER ROLE findocs_migrator SET search_path = findocs, public;
ALTER ROLE findocs_app      SET search_path = findocs, public;
ALTER ROLE findocs_worker   SET search_path = findocs, public;
ALTER ROLE findocs_backup   SET search_path = findocs, public;

-- 3. Расширения (требуют superuser) ---------------------------------------------
-- Типы расширений живут в public; объекты приложения — в схеме findocs.
CREATE EXTENSION IF NOT EXISTS citext WITH SCHEMA public;
-- vector нужен только с миграции 0004, но создаётся здесь, т.к. требует superuser.
CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public;
