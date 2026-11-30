-- FinDocs MVP 2.0 — миграция 0001_core (инкремент α).
-- Пользователи, пространства, участники, папки, документы, обработка (runs/blocks/chunks),
-- учёт файлов (blob_objects), очередь задач, аудит + RLS и права для этих таблиц.
-- Эталон для Alembic-ревизии 0001: Alembic переносит этот SQL (op.execute) без изменения смысла.
-- Требует: 00_bootstrap.sql. Статус: эталон для Alembic (стек согласован, решение №8).

SET ROLE findocs_owner;
SET search_path = findocs, public;

-- =============================================================================
-- 0. Контекст пользователя для RLS и служебные функции
-- =============================================================================

-- user_id задаёт приложение В КАЖДОЙ транзакции: SELECT set_config('findocs.user_id', $1, true).
-- Нет контекста → NULL → все политики ложны (fail closed).
CREATE FUNCTION app_current_user_id() RETURNS uuid
LANGUAGE sql STABLE SET search_path = pg_catalog AS $$
    SELECT nullif(current_setting('findocs.user_id', true), '')::uuid
$$;

-- =============================================================================
-- 1. Пользователи
-- =============================================================================

CREATE TABLE users (
    id                  uuid PRIMARY KEY,
    email               citext NOT NULL CHECK (char_length(email) <= 254),
    email_verified_at   timestamptz,
    password_hash       text NOT NULL,                       -- argon2id PHC; '!' = вход невозможен
    password_changed_at timestamptz NOT NULL DEFAULT now(),
    -- Код восстановления: выдаётся один раз при регистрации, хранится как SHA-256.
    -- Нужен администратору для сброса пароля без опоры на неподтверждённый email.
    recovery_code_hash  bytea CHECK (octet_length(recovery_code_hash) = 32),
    recovery_code_set_at timestamptz,
    display_name        text NOT NULL CHECK (char_length(display_name) BETWEEN 1 AND 100),
    status              text NOT NULL DEFAULT 'active'
                        CHECK (status IN ('active', 'disabled', 'deleted')),
    is_system           boolean NOT NULL DEFAULT false,      -- служебный владелец legacy-режима
    created_at          timestamptz NOT NULL DEFAULT now(),
    updated_at          timestamptz NOT NULL DEFAULT now(),
    deleted_at          timestamptz,
    CONSTRAINT users_deleted_consistent CHECK ((status = 'deleted') = (deleted_at IS NOT NULL)),
    -- Удалённый пользователь — обезличенная запись: на неё продолжают ссылаться документы, папки,
    -- пространства и аудит («Удалённый пользователь»), войти под ней невозможно.
    CONSTRAINT users_deleted_unusable CHECK (status <> 'deleted' OR (password_hash = '!' AND recovery_code_hash IS NULL))
);
CREATE UNIQUE INDEX users_email_uq ON users (email) WHERE status <> 'deleted';

-- =============================================================================
-- 2. Пространства и участники
-- =============================================================================

CREATE TABLE workspaces (
    id                uuid PRIMARY KEY,
    name              text NOT NULL CHECK (char_length(btrim(name)) BETWEEN 1 AND 100),
    kind              text NOT NULL CHECK (kind IN ('personal', 'shared')),
    personal_owner_id uuid REFERENCES users (id) ON DELETE RESTRICT,
    status            text NOT NULL DEFAULT 'active'
                      CHECK (status IN ('active', 'archived', 'pending_deletion')),
    created_by        uuid NOT NULL REFERENCES users (id) ON DELETE RESTRICT,
    created_at        timestamptz NOT NULL DEFAULT now(),
    updated_at        timestamptz NOT NULL DEFAULT now(),
    archived_at       timestamptz,
    delete_after      timestamptz,
    version           integer NOT NULL DEFAULT 1 CHECK (version > 0),
    CONSTRAINT workspaces_personal_owner CHECK ((kind = 'personal') = (personal_owner_id IS NOT NULL)),
    CONSTRAINT workspaces_personal_creator CHECK (kind = 'shared' OR created_by = personal_owner_id),
    CONSTRAINT workspaces_personal_not_archived CHECK (kind = 'shared' OR status <> 'archived'),
    CONSTRAINT workspaces_archived_consistent CHECK ((status = 'archived') = (archived_at IS NOT NULL)),
    CONSTRAINT workspaces_deletion_consistent CHECK ((status = 'pending_deletion') = (delete_after IS NOT NULL))
);
CREATE UNIQUE INDEX workspaces_one_personal_uq ON workspaces (personal_owner_id) WHERE kind = 'personal';

-- Счётчики квот: отдельная строка, чтобы editor мог атомарно резервировать место,
-- не получая UPDATE на сами workspaces.
CREATE TABLE workspace_usage (
    workspace_id   uuid PRIMARY KEY REFERENCES workspaces (id) ON DELETE CASCADE,
    document_count integer NOT NULL DEFAULT 0 CHECK (document_count >= 0),
    storage_bytes  bigint  NOT NULL DEFAULT 0 CHECK (storage_bytes >= 0)
);

CREATE TABLE workspace_members (
    workspace_id uuid NOT NULL REFERENCES workspaces (id) ON DELETE CASCADE,
    user_id      uuid NOT NULL REFERENCES users (id) ON DELETE RESTRICT,
    role         text NOT NULL CHECK (role IN ('owner', 'editor', 'viewer')),
    added_by     uuid REFERENCES users (id) ON DELETE RESTRICT,
    created_at   timestamptz NOT NULL DEFAULT now(),
    updated_at   timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (workspace_id, user_id)
);
CREATE INDEX workspace_members_user_idx ON workspace_members (user_id);
CREATE UNIQUE INDEX workspace_members_one_owner_uq ON workspace_members (workspace_id) WHERE role = 'owner';

-- --- Инварианты пространства (SECURITY DEFINER: видят все строки независимо от RLS) ---

CREATE FUNCTION assert_workspace_has_owner(ws uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = findocs, pg_catalog AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM workspaces WHERE id = ws)
       AND NOT EXISTS (SELECT 1 FROM workspace_members WHERE workspace_id = ws AND role = 'owner') THEN
        RAISE EXCEPTION 'workspace_without_owner' USING ERRCODE = '23514', DETAIL = ws::text;
    END IF;
END $$;

CREATE FUNCTION trg_members_owner_required() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = findocs, pg_catalog AS $$
BEGIN
    IF TG_OP IN ('UPDATE', 'DELETE') THEN PERFORM assert_workspace_has_owner(OLD.workspace_id); END IF;
    IF TG_OP IN ('INSERT', 'UPDATE') THEN PERFORM assert_workspace_has_owner(NEW.workspace_id); END IF;
    RETURN NULL;
END $$;

CREATE FUNCTION trg_workspaces_owner_required() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = findocs, pg_catalog AS $$
BEGIN
    PERFORM assert_workspace_has_owner(NEW.id);
    RETURN NULL;
END $$;

CREATE CONSTRAINT TRIGGER workspace_members_owner_required
    AFTER INSERT OR UPDATE OR DELETE ON workspace_members
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION trg_members_owner_required();
CREATE CONSTRAINT TRIGGER workspaces_owner_required
    AFTER INSERT ON workspaces
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION trg_workspaces_owner_required();

-- Личное пространство: единственный участник = personal_owner_id с ролью owner.
CREATE FUNCTION trg_members_personal_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = findocs, pg_catalog AS $$
DECLARE ws workspaces%ROWTYPE;
BEGIN
    SELECT * INTO ws FROM workspaces WHERE id = NEW.workspace_id;
    IF ws.kind = 'personal' AND (NEW.user_id <> ws.personal_owner_id OR NEW.role <> 'owner') THEN
        RAISE EXCEPTION 'personal_workspace_single_owner' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER workspace_members_personal_guard
    BEFORE INSERT OR UPDATE ON workspace_members
    FOR EACH ROW EXECUTE FUNCTION trg_members_personal_guard();

-- Активный пользователь обязан иметь личное пространство (проверка в конце транзакции регистрации).
CREATE FUNCTION trg_users_personal_required() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = findocs, pg_catalog AS $$
BEGIN
    IF NEW.status <> 'deleted' AND NOT EXISTS (
        SELECT 1 FROM workspaces WHERE personal_owner_id = NEW.id AND kind = 'personal') THEN
        RAISE EXCEPTION 'user_without_personal_workspace' USING ERRCODE = '23514', DETAIL = NEW.id::text;
    END IF;
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER users_personal_required
    AFTER INSERT ON users DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION trg_users_personal_required();

-- Личное пространство переводится в pending_deletion только при удалении аккаунта.
CREATE FUNCTION trg_workspaces_personal_lifecycle() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = findocs, pg_catalog AS $$
BEGIN
    IF NEW.kind <> OLD.kind OR NEW.personal_owner_id IS DISTINCT FROM OLD.personal_owner_id THEN
        RAISE EXCEPTION 'workspace_kind_immutable' USING ERRCODE = '23514';
    END IF;
    IF NEW.kind = 'personal' AND NEW.status = 'pending_deletion' AND OLD.status <> 'pending_deletion'
       AND NOT EXISTS (SELECT 1 FROM users WHERE id = NEW.personal_owner_id AND status = 'deleted') THEN
        RAISE EXCEPTION 'personal_workspace_requires_account_deletion' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER workspaces_personal_lifecycle
    BEFORE UPDATE ON workspaces FOR EACH ROW EXECUTE FUNCTION trg_workspaces_personal_lifecycle();

-- =============================================================================
-- 3. Папки
-- =============================================================================

CREATE TABLE folders (
    id           uuid PRIMARY KEY,
    workspace_id uuid NOT NULL REFERENCES workspaces (id) ON DELETE CASCADE,
    parent_id    uuid,
    name         text NOT NULL CHECK (char_length(btrim(name)) BETWEEN 1 AND 100
                                      AND name !~ '[\x00-\x1F\x7F/\\]'),
    depth        smallint NOT NULL DEFAULT 1 CHECK (depth BETWEEN 1 AND 3),
    created_by   uuid REFERENCES users (id) ON DELETE RESTRICT,
    created_at   timestamptz NOT NULL DEFAULT now(),
    updated_at   timestamptz NOT NULL DEFAULT now(),
    version      integer NOT NULL DEFAULT 1 CHECK (version > 0),
    CONSTRAINT folders_ws_id_uq UNIQUE (workspace_id, id),
    CONSTRAINT folders_not_self_parent CHECK (parent_id IS DISTINCT FROM id),
    CONSTRAINT folders_parent_same_ws FOREIGN KEY (workspace_id, parent_id)
        REFERENCES folders (workspace_id, id) ON DELETE RESTRICT
);
CREATE UNIQUE INDEX folders_name_in_parent_uq ON folders (workspace_id, parent_id, lower(name)) NULLS NOT DISTINCT;
CREATE INDEX folders_parent_idx ON folders (workspace_id, parent_id);

-- Любое изменение структуры дерева сериализуется блокировкой строки пространства:
-- два одновременных перемещения в одном пространстве не могут образовать цикл.
CREATE FUNCTION trg_folders_tree_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = findocs, pg_catalog AS $$
DECLARE parent_depth smallint;
BEGIN
    PERFORM 1 FROM workspaces WHERE id = NEW.workspace_id FOR UPDATE;
    IF NEW.parent_id IS NULL THEN
        NEW.depth := 1;
        RETURN NEW;
    END IF;
    IF TG_OP = 'UPDATE' AND EXISTS (
        WITH RECURSIVE up AS (
            SELECT id, parent_id FROM folders WHERE id = NEW.parent_id
            UNION ALL
            SELECT f.id, f.parent_id FROM folders f JOIN up ON f.id = up.parent_id
        ) SELECT 1 FROM up WHERE id = NEW.id) THEN
        RAISE EXCEPTION 'folder_cycle' USING ERRCODE = '23514';
    END IF;
    SELECT depth INTO parent_depth FROM folders WHERE id = NEW.parent_id;
    NEW.depth := COALESCE(parent_depth, 0) + 1;
    RETURN NEW;
END $$;
CREATE TRIGGER folders_tree_guard
    BEFORE INSERT OR UPDATE OF parent_id ON folders
    FOR EACH ROW EXECUTE FUNCTION trg_folders_tree_guard();

-- Глубина каждой затронутой папки и её детей согласована к концу транзакции
-- (сервис пересчитывает depth потомков в той же транзакции, что и перемещение).
CREATE FUNCTION trg_folders_depth_consistent() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = findocs, pg_catalog AS $$
DECLARE cur folders%ROWTYPE;
BEGIN
    SELECT * INTO cur FROM folders WHERE id = NEW.id;
    IF NOT FOUND THEN RETURN NULL; END IF;
    IF cur.depth <> COALESCE((SELECT depth FROM folders WHERE id = cur.parent_id), 0) + 1
       OR EXISTS (SELECT 1 FROM folders c WHERE c.parent_id = cur.id AND c.depth <> cur.depth + 1) THEN
        RAISE EXCEPTION 'folder_depth_inconsistent' USING ERRCODE = '23514', DETAIL = cur.id::text;
    END IF;
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER folders_depth_consistent
    AFTER INSERT OR UPDATE ON folders DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION trg_folders_depth_consistent();

-- =============================================================================
-- 4. Учёт файлов в BlobStorage (durable-записи для GC и согласованности с БД)
-- =============================================================================

CREATE TABLE blob_objects (
    storage_key  text PRIMARY KEY
                 CHECK (storage_key ~ '^ws/[0-9a-f-]{36}/doc/[0-9a-f-]{36}/(original|runs/[0-9a-f-]{36}/extracted\.txt)$'),
    workspace_id uuid NOT NULL,                  -- без FK: запись должна пережить purge пространства
    kind         text NOT NULL CHECK (kind IN ('original', 'extracted_text')),
    state        text NOT NULL CHECK (state IN ('pending', 'committed', 'deleting')),
    size_bytes   bigint CHECK (size_bytes >= 0),
    sha256       bytea CHECK (octet_length(sha256) = 32),
    not_before   timestamptz,                    -- pending: срок жизни незавершённой записи; deleting: grace
    attempts     smallint NOT NULL DEFAULT 0,
    last_error   text,
    created_at   timestamptz NOT NULL DEFAULT now(),
    updated_at   timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT blob_objects_committed_has_hash CHECK (state <> 'committed' OR (sha256 IS NOT NULL AND size_bytes IS NOT NULL)),
    CONSTRAINT blob_objects_timer CHECK (state = 'committed' OR not_before IS NOT NULL)
);
CREATE INDEX blob_objects_gc_idx ON blob_objects (not_before) WHERE state IN ('pending', 'deleting');

-- Служебные флаги (пауза GC на время бэкапа и т. п.)
CREATE TABLE maintenance_flags (
    name       text PRIMARY KEY CHECK (name IN ('gc_paused')),
    until      timestamptz NOT NULL,
    set_by     text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

-- =============================================================================
-- 5. Документы и обработка
-- =============================================================================

CREATE TABLE documents (
    id                   uuid PRIMARY KEY,                -- uuid4 приложения; legacy UUID сохраняются
    workspace_id         uuid NOT NULL REFERENCES workspaces (id) ON DELETE CASCADE,
    folder_id            uuid,
    uploaded_by          uuid NOT NULL REFERENCES users (id) ON DELETE RESTRICT,  -- неизменяем; определяет право editor на удаление
    filename             text NOT NULL CHECK (char_length(filename) BETWEEN 1 AND 255
                                              AND filename !~ '[\x00-\x1F\x7F]'),
    format               text NOT NULL CHECK (format IN ('txt', 'pdf', 'docx')),
    size_bytes           bigint NOT NULL CHECK (size_bytes > 0),
    sha256               bytea NOT NULL CHECK (octet_length(sha256) = 32),
    storage_key          text NOT NULL UNIQUE REFERENCES blob_objects (storage_key) ON DELETE RESTRICT,
    -- Статус первичной обработки и доступности для поиска (значения v0.2):
    --   uploaded/processing — активного run ещё нет; ready — есть активный run; error — первичная обработка не удалась.
    status               text NOT NULL DEFAULT 'uploaded'
                         CHECK (status IN ('uploaded', 'processing', 'ready', 'error')),
    error_code           text,
    -- Повторная обработка не снимает ready: поиск идёт по старому active_run_id.
    reprocess_state      text CHECK (reprocess_state IN ('queued', 'running', 'failed')),
    reprocess_error_code text,
    warnings             jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(warnings) = 'array'),
    page_count           integer CHECK (page_count >= 0),
    active_run_id        uuid,
    created_at           timestamptz NOT NULL DEFAULT now(),
    updated_at           timestamptz NOT NULL DEFAULT now(),
    deleted_at           timestamptz,
    version              integer NOT NULL DEFAULT 1 CHECK (version > 0),
    CONSTRAINT documents_ws_id_uq UNIQUE (workspace_id, id),
    CONSTRAINT documents_folder_same_ws FOREIGN KEY (workspace_id, folder_id)
        REFERENCES folders (workspace_id, id) ON DELETE RESTRICT,
    CONSTRAINT documents_error_consistent CHECK ((status = 'error') = (error_code IS NOT NULL)),
    CONSTRAINT documents_ready_iff_run CHECK ((status = 'ready') = (active_run_id IS NOT NULL)),
    CONSTRAINT documents_reprocess_only_ready CHECK (reprocess_state IS NULL OR status = 'ready'),
    CONSTRAINT documents_reprocess_error CHECK ((reprocess_state = 'failed') = (reprocess_error_code IS NOT NULL)),
    CONSTRAINT documents_deleted_detached CHECK (deleted_at IS NULL OR folder_id IS NULL)
);
CREATE INDEX documents_ws_created_idx  ON documents (workspace_id, created_at DESC, id DESC) WHERE deleted_at IS NULL;
CREATE INDEX documents_ws_filename_idx ON documents (workspace_id, lower(filename), id) WHERE deleted_at IS NULL;
CREATE INDEX documents_ws_folder_idx   ON documents (workspace_id, folder_id) WHERE deleted_at IS NULL;
CREATE INDEX documents_ws_status_idx   ON documents (workspace_id, status) WHERE deleted_at IS NULL;

-- Удаление документа: editor удаляет только загруженные им, owner — любые (решение №1).
-- Защита от обхода: автор загрузки неизменяем. Проверка действует для запросов с контекстом
-- пользователя (роль API); worker и purge работают без контекста.
CREATE FUNCTION trg_documents_delete_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = findocs, pg_catalog AS $$
DECLARE me uuid := app_current_user_id();
BEGIN
    IF NEW.uploaded_by IS DISTINCT FROM OLD.uploaded_by THEN
        RAISE EXCEPTION 'document_uploader_immutable' USING ERRCODE = '23514';
    END IF;
    IF me IS NOT NULL AND OLD.deleted_at IS NULL AND NEW.deleted_at IS NOT NULL
       AND NEW.uploaded_by <> me AND NOT app_is_owner(NEW.workspace_id) THEN
        RAISE EXCEPTION 'document_delete_forbidden' USING ERRCODE = '42501';
    END IF;
    IF OLD.deleted_at IS NOT NULL AND NEW.deleted_at IS NULL THEN
        RAISE EXCEPTION 'document_undelete_forbidden' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER documents_delete_guard BEFORE UPDATE ON documents
    FOR EACH ROW EXECUTE FUNCTION trg_documents_delete_guard();

-- Run создаётся ТОЛЬКО в транзакции публикации результата, вместе со всеми блоками и чанками.
-- Незавершённых run в БД не бывает; неудачная попытка оставляет лишь job.last_error_code.
CREATE TABLE processing_runs (
    id                 uuid PRIMARY KEY,
    workspace_id       uuid NOT NULL,
    document_id        uuid NOT NULL,
    job_id             uuid NOT NULL,
    job_attempt        smallint NOT NULL,
    status             text NOT NULL DEFAULT 'succeeded' CHECK (status IN ('succeeded', 'superseded')),
    parser_name        text NOT NULL,             -- 'txt-utf8' | 'pdfplumber' | 'python-docx'
    parser_version     text NOT NULL,
    pipeline_version   integer NOT NULL CHECK (pipeline_version > 0),
    tokenizer_sha256   text NOT NULL,
    chunk_size         integer NOT NULL,
    chunk_overlap      integer NOT NULL,
    chunk_count        integer NOT NULL CHECK (chunk_count > 0),
    extracted_text_key text NOT NULL REFERENCES blob_objects (storage_key) ON DELETE RESTRICT,
    extracted_sha256   bytea NOT NULL CHECK (octet_length(extracted_sha256) = 32),
    stats              jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at         timestamptz NOT NULL DEFAULT now(),
    superseded_at      timestamptz,
    CONSTRAINT processing_runs_doc_fk FOREIGN KEY (workspace_id, document_id)
        REFERENCES documents (workspace_id, id) ON DELETE CASCADE,
    CONSTRAINT processing_runs_key_uq UNIQUE (workspace_id, document_id, id),
    CONSTRAINT processing_runs_attempt_uq UNIQUE (job_id, job_attempt),
    CONSTRAINT processing_runs_superseded_consistent CHECK ((status = 'superseded') = (superseded_at IS NOT NULL))
);
CREATE INDEX processing_runs_doc_idx ON processing_runs (document_id, created_at DESC);

CREATE TABLE document_blocks (
    id           uuid PRIMARY KEY,                 -- UUID5(run_id, position)
    workspace_id uuid NOT NULL,
    document_id  uuid NOT NULL,
    run_id       uuid NOT NULL,
    position     integer NOT NULL CHECK (position >= 0),
    block_type   text NOT NULL CHECK (block_type IN ('text', 'paragraph', 'heading', 'list_item', 'table_row')),
    content      text NOT NULL,
    start_char   integer NOT NULL CHECK (start_char >= 0),
    end_char     integer NOT NULL,
    anchor       jsonb NOT NULL CHECK (anchor ? 'kind'),
    CONSTRAINT document_blocks_range CHECK (end_char > start_char AND char_length(content) = end_char - start_char),
    CONSTRAINT document_blocks_run_fk FOREIGN KEY (workspace_id, document_id, run_id)
        REFERENCES processing_runs (workspace_id, document_id, id) ON DELETE CASCADE,
    CONSTRAINT document_blocks_key_uq UNIQUE (workspace_id, document_id, run_id, id),
    CONSTRAINT document_blocks_pos_uq UNIQUE (run_id, position)
);

CREATE TABLE chunks (
    id           uuid PRIMARY KEY,                 -- UUID5(run_id, position)
    workspace_id uuid NOT NULL,
    document_id  uuid NOT NULL,
    run_id       uuid NOT NULL,
    block_id     uuid NOT NULL,
    position     integer NOT NULL CHECK (position >= 0),
    content      text NOT NULL,
    start_char   integer NOT NULL CHECK (start_char >= 0),
    end_char     integer NOT NULL,
    token_count  integer NOT NULL CHECK (token_count > 0),
    anchor       jsonb NOT NULL CHECK (anchor ? 'kind'),
    tsv          tsvector GENERATED ALWAYS AS (to_tsvector('russian', content)) STORED,
    CONSTRAINT chunks_range CHECK (end_char > start_char AND char_length(content) = end_char - start_char),
    -- Блок обязан принадлежать тому же run, документу и пространству
    CONSTRAINT chunks_block_fk FOREIGN KEY (workspace_id, document_id, run_id, block_id)
        REFERENCES document_blocks (workspace_id, document_id, run_id, id) ON DELETE CASCADE,
    CONSTRAINT chunks_key_uq UNIQUE (workspace_id, document_id, run_id, id),
    CONSTRAINT chunks_pos_uq UNIQUE (run_id, position)
);
CREATE INDEX chunks_run_idx ON chunks (run_id);
CREATE INDEX chunks_tsv_idx ON chunks USING gin (tsv);

-- Безопасное построение OR-запроса FTS из текста вопроса: лексемы получает сам PostgreSQL,
-- синтаксис tsquery из пользовательского текста не собирается. NULL = нет значимых слов.
CREATE FUNCTION fts_or_query(question text) RETURNS tsquery
LANGUAGE plpgsql IMMUTABLE STRICT SET search_path = pg_catalog AS $$
DECLARE q tsquery; lex text;
BEGIN
    FOR lex IN SELECT lexeme FROM unnest(to_tsvector('russian', left(question, 2000))) LIMIT 64 LOOP
        q := CASE WHEN q IS NULL THEN plainto_tsquery('simple', lex) ELSE q || plainto_tsquery('simple', lex) END;
    END LOOP;
    RETURN q;
END $$;

-- Содержимое чанка = подстрока его блока в тех же координатах извлечённого текста
CREATE FUNCTION trg_chunks_within_block() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = findocs, pg_catalog AS $$
DECLARE b document_blocks%ROWTYPE;
BEGIN
    SELECT * INTO b FROM document_blocks WHERE id = NEW.block_id;
    IF NEW.start_char < b.start_char OR NEW.end_char > b.end_char
       OR substr(b.content, NEW.start_char - b.start_char + 1, NEW.end_char - NEW.start_char) <> NEW.content THEN
        RAISE EXCEPTION 'chunk_outside_block' USING ERRCODE = '23514', DETAIL = NEW.id::text;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER chunks_within_block BEFORE INSERT OR UPDATE ON chunks
    FOR EACH ROW EXECUTE FUNCTION trg_chunks_within_block();

-- Run полон: число чанков совпадает с заявленным (проверка в конце транзакции публикации)
CREATE FUNCTION trg_runs_complete() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = findocs, pg_catalog AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM processing_runs WHERE id = NEW.id)
       AND (SELECT count(*) FROM chunks WHERE run_id = NEW.id) <> NEW.chunk_count THEN
        RAISE EXCEPTION 'run_incomplete' USING ERRCODE = '23514', DETAIL = NEW.id::text;
    END IF;
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER processing_runs_complete
    AFTER INSERT ON processing_runs DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION trg_runs_complete();

-- active_run_id указывает на succeeded-run этого же документа и пространства
CREATE FUNCTION trg_documents_active_run_valid() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = findocs, pg_catalog AS $$
DECLARE d documents%ROWTYPE;
BEGIN
    SELECT * INTO d FROM documents WHERE id = NEW.id;
    IF FOUND AND d.active_run_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM processing_runs r
        WHERE r.id = d.active_run_id AND r.document_id = d.id
          AND r.workspace_id = d.workspace_id AND r.status = 'succeeded') THEN
        RAISE EXCEPTION 'active_run_invalid' USING ERRCODE = '23503', DETAIL = d.id::text;
    END IF;
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER documents_active_run_valid
    AFTER INSERT OR UPDATE OF active_run_id ON documents DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION trg_documents_active_run_valid();

-- Активный run нельзя пометить superseded
CREATE FUNCTION trg_runs_active_not_superseded() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = findocs, pg_catalog AS $$
BEGIN
    IF NEW.status = 'superseded' AND EXISTS (SELECT 1 FROM documents WHERE active_run_id = NEW.id) THEN
        RAISE EXCEPTION 'active_run_superseded' USING ERRCODE = '23514', DETAIL = NEW.id::text;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER processing_runs_active_guard BEFORE UPDATE OF status ON processing_runs
    FOR EACH ROW EXECUTE FUNCTION trg_runs_active_not_superseded();

-- =============================================================================
-- 6. Очередь задач
-- =============================================================================

CREATE TABLE jobs (
    id               uuid PRIMARY KEY,
    kind             text NOT NULL CHECK (kind IN ('process_document', 'embed_backfill',
                                                   'purge_document', 'purge_workspace')),
    dedup_key        text NOT NULL,             -- 'process:<doc>', 'embed:<model>:<doc>', 'purge_doc:<doc>', 'purge_ws:<ws>'
    workspace_id     uuid,                      -- без FK: purge переживает удаление строк
    document_id      uuid,
    payload          jsonb NOT NULL DEFAULT '{}'::jsonb,
    status           text NOT NULL DEFAULT 'queued'
                     CHECK (status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')),
    attempts         smallint NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    max_attempts     smallint NOT NULL DEFAULT 3 CHECK (max_attempts BETWEEN 1 AND 10),
    run_after        timestamptz NOT NULL DEFAULT now(),
    lease_token      uuid,                      -- fencing token текущей попытки
    lease_until      timestamptz,
    locked_by        text,
    cancel_requested boolean NOT NULL DEFAULT false,
    last_error_code  text,
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now(),
    finished_at      timestamptz,
    CONSTRAINT jobs_lease_consistent CHECK ((status = 'running') = (lease_token IS NOT NULL AND lease_until IS NOT NULL))
);
CREATE UNIQUE INDEX jobs_active_dedup_uq ON jobs (dedup_key) WHERE status IN ('queued', 'running');
CREATE INDEX jobs_pick_idx  ON jobs (run_after) WHERE status = 'queued';
CREATE INDEX jobs_lease_idx ON jobs (lease_until) WHERE status = 'running';

-- =============================================================================
-- 7. Аудит
-- =============================================================================

CREATE TABLE audit_events (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    occurred_at   timestamptz NOT NULL DEFAULT now(),
    actor_user_id uuid,
    workspace_id  uuid,
    action        text NOT NULL CHECK (action ~ '^[a-z_]+\.[a-z_]+$'),
    target_type   text,
    target_id     uuid,
    outcome       text NOT NULL CHECK (outcome IN ('success', 'denied', 'error')),
    request_id    text CHECK (char_length(request_id) <= 64),
    ip_prefix     inet,
    meta          jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (octet_length(meta::text) <= 2048)
);
CREATE INDEX audit_events_ws_time_idx    ON audit_events (workspace_id, occurred_at DESC);
CREATE INDEX audit_events_actor_time_idx ON audit_events (actor_user_id, occurred_at DESC);

-- =============================================================================
-- 7a. Журнал удалений (для повторного применения после восстановления из бэкапа)
-- =============================================================================
-- Пишется в ТОЙ ЖЕ транзакции, что и удаление. txid позволяет точно определить, какие удаления
-- не попали в снимок БД (pg_visible_in_snapshot). Worker непрерывно выгружает журнал во внешнее
-- хранилище, независимое от бэкапов БД (ARCH §13.5).
CREATE TABLE deletion_journal (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    txid         xid8 NOT NULL DEFAULT pg_current_xact_id(),
    occurred_at  timestamptz NOT NULL DEFAULT now(),
    entity_type  text NOT NULL CHECK (entity_type IN ('document', 'workspace', 'user', 'chat', 'membership')),
    entity_id    uuid NOT NULL,
    workspace_id uuid,
    action       text NOT NULL CHECK (action IN ('soft_deleted', 'pending_deletion', 'restored', 'purged',
                                                 'anonymized', 'deleted', 'removed')),
    exported_at  timestamptz
);
CREATE INDEX deletion_journal_export_idx ON deletion_journal (id) WHERE exported_at IS NULL;

-- =============================================================================
-- 8. RLS: функции доступа
-- =============================================================================
-- Гарантия RLS (см. ARCH §5.5): изоляция строк по членству в пространстве для чтения И записи,
-- запрет записи в неактивное пространство, приватность чатов. Различия viewer/editor/owner
-- НЕ обеспечиваются RLS (кроме управления участниками) — их проверяет AccessService.

CREATE FUNCTION app_is_member(ws uuid) RETURNS boolean      -- чтение содержимого: active | archived
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = findocs, pg_catalog AS $$
    SELECT EXISTS (SELECT 1 FROM workspace_members m JOIN workspaces w ON w.id = m.workspace_id
                   WHERE m.workspace_id = ws AND m.user_id = app_current_user_id()
                     AND w.status IN ('active', 'archived'))
$$;
CREATE FUNCTION app_can_write(ws uuid) RETURNS boolean      -- запись содержимого: только active
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = findocs, pg_catalog AS $$
    SELECT EXISTS (SELECT 1 FROM workspace_members m JOIN workspaces w ON w.id = m.workspace_id
                   WHERE m.workspace_id = ws AND m.user_id = app_current_user_id()
                     AND w.status = 'active')
$$;
CREATE FUNCTION app_is_owner(ws uuid) RETURNS boolean       -- управление: любой статус (нужно для restore)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = findocs, pg_catalog AS $$
    SELECT EXISTS (SELECT 1 FROM workspace_members
                   WHERE workspace_id = ws AND user_id = app_current_user_id() AND role = 'owner')
$$;
-- Первичное создание пространства его автором (регистрация / новое общее пространство)
CREATE FUNCTION app_can_bootstrap(ws uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = findocs, pg_catalog AS $$
    SELECT EXISTS (SELECT 1 FROM workspaces WHERE id = ws AND created_by = app_current_user_id())
       AND NOT EXISTS (SELECT 1 FROM workspace_members WHERE workspace_id = ws)
$$;

-- Передача владения — атомарно и только владельцем общего пространства
CREATE FUNCTION app_transfer_ownership(ws uuid, new_owner uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = findocs, pg_catalog AS $$
DECLARE me uuid := app_current_user_id();
BEGIN
    PERFORM 1 FROM workspaces WHERE id = ws AND kind = 'shared' AND status IN ('active', 'archived') FOR UPDATE;
    IF NOT FOUND OR NOT app_is_owner(ws) THEN
        RAISE EXCEPTION 'forbidden' USING ERRCODE = '42501';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM workspace_members m JOIN users u ON u.id = m.user_id
                   WHERE m.workspace_id = ws AND m.user_id = new_owner AND u.status = 'active'
                     AND new_owner <> me) THEN
        RAISE EXCEPTION 'member_not_found' USING ERRCODE = 'P0002';
    END IF;
    UPDATE workspace_members SET role = 'editor', updated_at = now() WHERE workspace_id = ws AND user_id = me;
    UPDATE workspace_members SET role = 'owner',  updated_at = now() WHERE workspace_id = ws AND user_id = new_owner;
END $$;

REVOKE ALL ON FUNCTION app_current_user_id(), app_is_member(uuid), app_can_write(uuid), app_is_owner(uuid),
                       app_can_bootstrap(uuid), app_transfer_ownership(uuid, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app_current_user_id(), app_is_member(uuid), app_can_write(uuid), app_is_owner(uuid),
                          app_can_bootstrap(uuid), app_transfer_ownership(uuid, uuid) TO findocs_app;
GRANT EXECUTE ON FUNCTION app_current_user_id() TO findocs_worker;
REVOKE ALL ON FUNCTION fts_or_query(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION fts_or_query(text) TO findocs_app, findocs_worker;
-- Триггерные функции не вызываются напрямую
REVOKE ALL ON FUNCTION assert_workspace_has_owner(uuid), trg_members_owner_required(), trg_workspaces_owner_required(),
    trg_members_personal_guard(), trg_users_personal_required(), trg_workspaces_personal_lifecycle(),
    trg_folders_tree_guard(), trg_folders_depth_consistent(), trg_chunks_within_block(), trg_runs_complete(),
    trg_documents_active_run_valid(), trg_runs_active_not_superseded(), trg_documents_delete_guard() FROM PUBLIC;

-- =============================================================================
-- 9. RLS: политики
-- =============================================================================

ALTER TABLE workspaces        ENABLE ROW LEVEL SECURITY;
ALTER TABLE workspace_usage   ENABLE ROW LEVEL SECURITY;
ALTER TABLE workspace_members ENABLE ROW LEVEL SECURITY;
ALTER TABLE folders           ENABLE ROW LEVEL SECURITY;
ALTER TABLE documents         ENABLE ROW LEVEL SECURITY;
ALTER TABLE processing_runs   ENABLE ROW LEVEL SECURITY;
ALTER TABLE document_blocks   ENABLE ROW LEVEL SECURITY;
ALTER TABLE chunks            ENABLE ROW LEVEL SECURITY;
ALTER TABLE blob_objects      ENABLE ROW LEVEL SECURITY;
ALTER TABLE jobs              ENABLE ROW LEVEL SECURITY;

-- workspaces: участник видит; владелец видит и в pending_deletion (для restore)
CREATE POLICY ws_select ON workspaces FOR SELECT TO findocs_app USING (app_is_member(id) OR app_is_owner(id));
CREATE POLICY ws_insert ON workspaces FOR INSERT TO findocs_app WITH CHECK (created_by = app_current_user_id());
CREATE POLICY ws_update ON workspaces FOR UPDATE TO findocs_app USING (app_is_owner(id)) WITH CHECK (app_is_owner(id));

CREATE POLICY usage_select ON workspace_usage FOR SELECT TO findocs_app USING (app_is_member(workspace_id));
CREATE POLICY usage_insert ON workspace_usage FOR INSERT TO findocs_app WITH CHECK (app_can_bootstrap(workspace_id) OR app_is_owner(workspace_id));
CREATE POLICY usage_update ON workspace_usage FOR UPDATE TO findocs_app
    USING (app_can_write(workspace_id)) WITH CHECK (app_can_write(workspace_id));

-- members: видят участники; добавляет владелец или автор при создании пространства;
-- меняет владелец; удаляет владелец или сам участник (выход)
CREATE POLICY m_select ON workspace_members FOR SELECT TO findocs_app
    USING (app_is_member(workspace_id) OR app_is_owner(workspace_id) OR user_id = app_current_user_id());
CREATE POLICY m_insert ON workspace_members FOR INSERT TO findocs_app
    WITH CHECK (app_is_owner(workspace_id)
                OR (app_can_bootstrap(workspace_id) AND user_id = app_current_user_id() AND role = 'owner'));
CREATE POLICY m_update ON workspace_members FOR UPDATE TO findocs_app
    USING (app_is_owner(workspace_id)) WITH CHECK (app_is_owner(workspace_id));
CREATE POLICY m_delete ON workspace_members FOR DELETE TO findocs_app
    USING (app_is_owner(workspace_id) OR user_id = app_current_user_id());

-- Содержимое пространства: чтение — участник; запись — участник активного пространства
CREATE POLICY f_select ON folders FOR SELECT TO findocs_app USING (app_is_member(workspace_id));
CREATE POLICY f_write  ON folders FOR ALL    TO findocs_app USING (app_can_write(workspace_id)) WITH CHECK (app_can_write(workspace_id));
CREATE POLICY d_select ON documents FOR SELECT TO findocs_app USING (app_is_member(workspace_id));
CREATE POLICY d_write  ON documents FOR ALL    TO findocs_app USING (app_can_write(workspace_id)) WITH CHECK (app_can_write(workspace_id));
-- Результаты обработки пишет только worker; API читает
CREATE POLICY r_select ON processing_runs FOR SELECT TO findocs_app USING (app_is_member(workspace_id));
CREATE POLICY b_select ON document_blocks FOR SELECT TO findocs_app USING (app_is_member(workspace_id));
CREATE POLICY c_select ON chunks          FOR SELECT TO findocs_app USING (app_is_member(workspace_id));
-- Загрузка: API создаёт pending-запись файла и задачу; GC и обработку ведёт worker
CREATE POLICY bo_select ON blob_objects FOR SELECT TO findocs_app USING (app_is_member(workspace_id));
CREATE POLICY bo_write  ON blob_objects FOR ALL    TO findocs_app USING (app_can_write(workspace_id)) WITH CHECK (app_can_write(workspace_id));
CREATE POLICY j_select  ON jobs FOR SELECT TO findocs_app USING (app_is_member(workspace_id));
CREATE POLICY j_write   ON jobs FOR ALL    TO findocs_app USING (app_can_write(workspace_id)) WITH CHECK (app_can_write(workspace_id));

-- =============================================================================
-- 10. Права ролей
-- =============================================================================

GRANT SELECT, INSERT, UPDATE         ON users             TO findocs_app;   -- без RLS: pre-auth поиск по email; защищает сервис
GRANT SELECT, INSERT, UPDATE         ON workspaces        TO findocs_app;
GRANT SELECT, INSERT, UPDATE         ON workspace_usage   TO findocs_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON workspace_members TO findocs_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON folders           TO findocs_app;
GRANT SELECT, INSERT, UPDATE         ON documents         TO findocs_app;   -- удаление документа = soft delete (UPDATE)
GRANT SELECT                         ON processing_runs, document_blocks, chunks TO findocs_app;
GRANT SELECT, INSERT, UPDATE         ON blob_objects      TO findocs_app;
GRANT SELECT, INSERT, UPDATE         ON jobs              TO findocs_app;
GRANT INSERT                         ON audit_events      TO findocs_app;   -- только запись, без чтения и изменения
GRANT INSERT                         ON deletion_journal  TO findocs_app;   -- только запись
GRANT SELECT                         ON maintenance_flags TO findocs_app;

GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA findocs TO findocs_worker;

RESET ROLE;
