-- FinDocs MVP 2.0 — миграция 0003_chats (инкремент α: полный сценарий «документ → вопрос → цитата»).
-- Приватные чаты, сообщения с идемпотентностью и fencing генерации, контекст и источники ответа.
-- Требует: 0001_core. Статус: эталон для Alembic (стек согласован, решение №8).

SET ROLE findocs_owner;
SET search_path = findocs, public;

CREATE TABLE chats (
    id              uuid PRIMARY KEY,
    workspace_id    uuid NOT NULL REFERENCES workspaces (id) ON DELETE CASCADE,
    owner_id        uuid NOT NULL REFERENCES users (id) ON DELETE RESTRICT,
    title           text NOT NULL DEFAULT 'Новый чат' CHECK (char_length(title) BETWEEN 1 AND 120),
    title_source    text NOT NULL DEFAULT 'default' CHECK (title_source IN ('default', 'auto', 'user')),
    status          text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'archived')),
    next_seq        integer NOT NULL DEFAULT 1 CHECK (next_seq > 0),
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now(),
    last_message_at timestamptz,
    version         integer NOT NULL DEFAULT 1 CHECK (version > 0),
    CONSTRAINT chats_ws_id_uq UNIQUE (workspace_id, id)
);
-- Сортировка списка: COALESCE(last_message_at, created_at) DESC, id DESC
CREATE INDEX chats_list_idx ON chats (workspace_id, owner_id, status, (COALESCE(last_message_at, created_at)) DESC, id DESC);

CREATE TABLE chat_messages (
    id                    uuid PRIMARY KEY,
    workspace_id          uuid NOT NULL,
    chat_id               uuid NOT NULL,
    seq                   integer NOT NULL CHECK (seq > 0),
    role                  text NOT NULL CHECK (role IN ('user', 'assistant')),
    content               text NOT NULL CHECK (char_length(content) <= 20000),
    content_redacted_at   timestamptz,
    -- user
    client_message_id     uuid,
    request_fingerprint   bytea CHECK (octet_length(request_fingerprint) = 32),  -- SHA-256 канонического запроса
    scope                 jsonb,
    use_history           boolean,
    -- assistant
    reply_to_id           uuid,
    generation_status     text CHECK (generation_status IN ('pending', 'completed', 'failed')),
    generation_attempt    uuid,                    -- fencing token текущей попытки генерации
    generation_started_at timestamptz,
    answer_status         text CHECK (answer_status IN ('answered', 'partial', 'insufficient_info')),
    error_code            text,
    meta                  jsonb NOT NULL DEFAULT '{}'::jsonb,  -- llm_model, retriever, embedding_model, latency_ms, degraded
    created_at            timestamptz NOT NULL DEFAULT now(),
    updated_at            timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT chat_messages_chat_fk FOREIGN KEY (workspace_id, chat_id)
        REFERENCES chats (workspace_id, id) ON DELETE CASCADE,
    CONSTRAINT chat_messages_key_uq UNIQUE (workspace_id, chat_id, id),
    CONSTRAINT chat_messages_ws_id_uq UNIQUE (workspace_id, id),
    CONSTRAINT chat_messages_seq_uq UNIQUE (chat_id, seq),
    -- Ответ ссылается только на сообщение того же чата и пространства
    CONSTRAINT chat_messages_reply_fk FOREIGN KEY (workspace_id, chat_id, reply_to_id)
        REFERENCES chat_messages (workspace_id, chat_id, id) ON DELETE CASCADE,
    CONSTRAINT chat_messages_redaction CHECK (content_redacted_at IS NULL OR content = ''),
    CONSTRAINT chat_messages_user_fields CHECK (role <> 'user' OR (
        client_message_id IS NOT NULL AND request_fingerprint IS NOT NULL AND scope IS NOT NULL
        AND use_history IS NOT NULL AND reply_to_id IS NULL AND generation_status IS NULL
        AND generation_attempt IS NULL AND answer_status IS NULL AND error_code IS NULL)),
    CONSTRAINT chat_messages_assistant_fields CHECK (role <> 'assistant' OR (
        client_message_id IS NULL AND request_fingerprint IS NULL AND scope IS NULL AND use_history IS NULL
        AND reply_to_id IS NOT NULL AND generation_status IS NOT NULL)),
    CONSTRAINT chat_messages_generation_states CHECK (
           generation_status IS NULL
        OR (generation_status = 'pending'   AND generation_attempt IS NOT NULL AND generation_started_at IS NOT NULL
                                            AND answer_status IS NULL AND error_code IS NULL)
        OR (generation_status = 'completed' AND generation_attempt IS NULL AND answer_status IS NOT NULL AND error_code IS NULL)
        OR (generation_status = 'failed'    AND generation_attempt IS NULL AND answer_status IS NULL AND error_code IS NOT NULL))
);
CREATE UNIQUE INDEX chat_messages_idem_uq     ON chat_messages (chat_id, client_message_id) WHERE role = 'user';
CREATE UNIQUE INDEX chat_messages_one_reply_uq ON chat_messages (reply_to_id) WHERE role = 'assistant';
-- Не более одной генерации в чате одновременно
CREATE UNIQUE INDEX chat_messages_one_pending_uq ON chat_messages (chat_id) WHERE generation_status = 'pending';
CREATE INDEX chat_messages_pending_age_idx ON chat_messages (generation_started_at) WHERE generation_status = 'pending';

-- Ответ: целевое сообщение — вопрос пользователя, ответ идёт следующим по seq
CREATE FUNCTION trg_messages_reply_order() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = findocs, pg_catalog AS $$
DECLARE q chat_messages%ROWTYPE;
BEGIN
    IF NEW.role = 'assistant' THEN
        SELECT * INTO q FROM chat_messages WHERE id = NEW.reply_to_id;
        IF q.role <> 'user' OR NEW.seq <> q.seq + 1 THEN
            RAISE EXCEPTION 'reply_order_invalid' USING ERRCODE = '23514';
        END IF;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER chat_messages_reply_order BEFORE INSERT OR UPDATE OF reply_to_id, seq ON chat_messages
    FOR EACH ROW EXECUTE FUNCTION trg_messages_reply_order();

-- Документы, фрагменты которых были переданы LLM (а не только показаны как источники).
-- Нужны для перепроверки в T2, отбора истории и редактирования ответа при удалении документа.
CREATE TABLE message_context_documents (
    workspace_id uuid NOT NULL,
    message_id   uuid NOT NULL,
    document_id  uuid NOT NULL,                -- без FK: переживает purge документа
    run_id       uuid NOT NULL,
    PRIMARY KEY (message_id, document_id),
    CONSTRAINT mcd_message_fk FOREIGN KEY (workspace_id, message_id)
        REFERENCES chat_messages (workspace_id, id) ON DELETE CASCADE
);
CREATE INDEX message_context_documents_doc_idx ON message_context_documents (document_id);

CREATE TABLE message_sources (
    id                uuid PRIMARY KEY,
    workspace_id      uuid NOT NULL,
    message_id        uuid NOT NULL,
    position          smallint NOT NULL CHECK (position >= 0),
    document_id       uuid NOT NULL,           -- без FK: снимок переживает purge (происхождение проверено при вставке)
    run_id            uuid NOT NULL,
    block_id          uuid NOT NULL,
    chunk_id          uuid NOT NULL,
    filename_snapshot text NOT NULL,
    format            text NOT NULL CHECK (format IN ('txt', 'pdf', 'docx')),
    quote             text NOT NULL CHECK (char_length(quote) <= 4000),
    start_char        integer NOT NULL CHECK (start_char >= 0),
    end_char          integer NOT NULL,
    anchor            jsonb NOT NULL CHECK (anchor ? 'kind'),
    retriever         text NOT NULL CHECK (retriever IN ('lexical', 'fts', 'vector', 'hybrid')),
    score             real,
    redacted_at       timestamptz,
    CONSTRAINT message_sources_msg_fk FOREIGN KEY (workspace_id, message_id)
        REFERENCES chat_messages (workspace_id, id) ON DELETE CASCADE,
    CONSTRAINT message_sources_pos_uq UNIQUE (message_id, position),
    CONSTRAINT message_sources_range CHECK (end_char > start_char),
    CONSTRAINT message_sources_redaction CHECK (redacted_at IS NULL OR quote = '')
);
CREATE INDEX message_sources_document_idx ON message_sources (document_id);

-- Происхождение проверяется при создании: ответ ассистента, реальный блок/чанк того же
-- пространства, документа и run, документ не удалён и входит в контекст ответа,
-- цитата — точная подстрока блока в координатах извлечённого текста.
CREATE FUNCTION trg_context_provenance() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = findocs, pg_catalog AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM chat_messages WHERE id = NEW.message_id AND role = 'assistant')
       OR NOT EXISTS (SELECT 1 FROM processing_runs r JOIN documents d ON d.id = r.document_id
                      WHERE r.id = NEW.run_id AND r.document_id = NEW.document_id
                        AND r.workspace_id = NEW.workspace_id AND d.deleted_at IS NULL) THEN
        RAISE EXCEPTION 'context_provenance_invalid' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER message_context_documents_provenance BEFORE INSERT ON message_context_documents
    FOR EACH ROW EXECUTE FUNCTION trg_context_provenance();

CREATE FUNCTION trg_sources_provenance() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = findocs, pg_catalog AS $$
DECLARE b document_blocks%ROWTYPE;
BEGIN
    IF TG_OP = 'UPDATE' THEN
        IF (NEW.workspace_id, NEW.message_id, NEW.document_id, NEW.run_id, NEW.block_id, NEW.chunk_id,
            NEW.start_char, NEW.end_char) IS DISTINCT FROM
           (OLD.workspace_id, OLD.message_id, OLD.document_id, OLD.run_id, OLD.block_id, OLD.chunk_id,
            OLD.start_char, OLD.end_char)
           OR (NEW.quote <> OLD.quote AND NEW.redacted_at IS NULL) THEN
            RAISE EXCEPTION 'source_immutable' USING ERRCODE = '23514';
        END IF;
        RETURN NEW;
    END IF;
    SELECT bl.* INTO b
    FROM document_blocks bl
    JOIN chunks c ON c.block_id = bl.id AND c.id = NEW.chunk_id
                 AND c.run_id = NEW.run_id AND c.document_id = NEW.document_id AND c.workspace_id = NEW.workspace_id
    JOIN documents d ON d.id = NEW.document_id AND d.deleted_at IS NULL
    WHERE bl.id = NEW.block_id;
    IF NOT FOUND
       OR NOT EXISTS (SELECT 1 FROM message_context_documents
                      WHERE message_id = NEW.message_id AND document_id = NEW.document_id AND run_id = NEW.run_id)
       OR NEW.start_char < b.start_char OR NEW.end_char > b.end_char
       OR substr(b.content, NEW.start_char - b.start_char + 1, NEW.end_char - NEW.start_char) <> NEW.quote THEN
        RAISE EXCEPTION 'source_provenance_invalid' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER message_sources_provenance BEFORE INSERT OR UPDATE ON message_sources
    FOR EACH ROW EXECUTE FUNCTION trg_sources_provenance();

-- Исключение/выход участника атомарно удаляет его приватные чаты в этом пространстве.
-- Повторное вступление начинается с чистого листа; асинхронного purge чатов нет — гонки нет.
CREATE FUNCTION trg_members_delete_chats() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = findocs, pg_catalog AS $$
BEGIN
    DELETE FROM chats WHERE workspace_id = OLD.workspace_id AND owner_id = OLD.user_id;
    RETURN NULL;
END $$;
CREATE TRIGGER workspace_members_delete_chats AFTER DELETE ON workspace_members
    FOR EACH ROW EXECUTE FUNCTION trg_members_delete_chats();

CREATE FUNCTION trg_chats_deletion_journal() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = findocs, pg_catalog AS $$
BEGIN
    INSERT INTO deletion_journal (entity_type, entity_id, workspace_id, action)
    VALUES ('chat', OLD.id, OLD.workspace_id, 'deleted');
    RETURN NULL;
END $$;
CREATE TRIGGER chats_deletion_journal AFTER DELETE ON chats
    FOR EACH ROW EXECUTE FUNCTION trg_chats_deletion_journal();

-- RLS ---------------------------------------------------------------------------
CREATE FUNCTION app_owns_chat(c uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = findocs, pg_catalog AS $$
    SELECT EXISTS (SELECT 1 FROM chats WHERE id = c AND owner_id = app_current_user_id()
                   AND app_is_member(workspace_id))
$$;
CREATE FUNCTION app_owns_message(m uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = findocs, pg_catalog AS $$
    SELECT EXISTS (SELECT 1 FROM chat_messages cm JOIN chats c ON c.id = cm.chat_id
                   WHERE cm.id = m AND c.owner_id = app_current_user_id() AND app_is_member(c.workspace_id))
$$;
REVOKE ALL ON FUNCTION app_owns_chat(uuid), app_owns_message(uuid), trg_messages_reply_order(),
    trg_context_provenance(), trg_sources_provenance(), trg_members_delete_chats(), trg_chats_deletion_journal() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app_owns_chat(uuid), app_owns_message(uuid) TO findocs_app;

ALTER TABLE chats                     ENABLE ROW LEVEL SECURITY;
ALTER TABLE chat_messages             ENABLE ROW LEVEL SECURITY;
ALTER TABLE message_context_documents ENABLE ROW LEVEL SECURITY;
ALTER TABLE message_sources           ENABLE ROW LEVEL SECURITY;

-- Чат видит и меняет только его автор, пока он участник; новые записи — только в активном пространстве
CREATE POLICY ch_select ON chats FOR SELECT TO findocs_app
    USING (owner_id = app_current_user_id() AND app_is_member(workspace_id));
CREATE POLICY ch_insert ON chats FOR INSERT TO findocs_app
    WITH CHECK (owner_id = app_current_user_id() AND app_can_write(workspace_id));
CREATE POLICY ch_update ON chats FOR UPDATE TO findocs_app
    USING (owner_id = app_current_user_id() AND app_can_write(workspace_id))
    WITH CHECK (owner_id = app_current_user_id() AND app_can_write(workspace_id));
CREATE POLICY ch_delete ON chats FOR DELETE TO findocs_app
    USING (owner_id = app_current_user_id() AND app_is_member(workspace_id));

CREATE POLICY cm_select ON chat_messages FOR SELECT TO findocs_app USING (app_owns_chat(chat_id));
CREATE POLICY cm_write  ON chat_messages FOR INSERT TO findocs_app
    WITH CHECK (app_owns_chat(chat_id) AND app_can_write(workspace_id));
CREATE POLICY cm_update ON chat_messages FOR UPDATE TO findocs_app
    USING (app_owns_chat(chat_id) AND app_can_write(workspace_id))
    WITH CHECK (app_owns_chat(chat_id) AND app_can_write(workspace_id));

CREATE POLICY mcd_select ON message_context_documents FOR SELECT TO findocs_app USING (app_owns_message(message_id));
CREATE POLICY mcd_insert ON message_context_documents FOR INSERT TO findocs_app
    WITH CHECK (app_owns_message(message_id) AND app_can_write(workspace_id));
CREATE POLICY ms_select ON message_sources FOR SELECT TO findocs_app USING (app_owns_message(message_id));
CREATE POLICY ms_insert ON message_sources FOR INSERT TO findocs_app
    WITH CHECK (app_owns_message(message_id) AND app_can_write(workspace_id));

GRANT SELECT, INSERT, UPDATE, DELETE ON chats TO findocs_app;
GRANT SELECT, INSERT, UPDATE         ON chat_messages TO findocs_app;
GRANT SELECT, INSERT                 ON message_context_documents, message_sources TO findocs_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON chats, chat_messages, message_context_documents, message_sources TO findocs_worker;

RESET ROLE;
