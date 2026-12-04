-- Тестовая обвязка: проверки и фикстуры. Выполняется суперпользователем на ОДНОРАЗОВОЙ БД.
-- Каждая проверка — отдельный оператор: ошибка утверждения прерывает прогон (ON_ERROR_STOP=1).

DROP SCHEMA IF EXISTS t CASCADE;
CREATE SCHEMA t;
SET search_path = findocs, public;

-- Ожидаем ошибку, текст которой совпадает с шаблоном. Отложенные ограничения проверяются сразу.
CREATE FUNCTION t.expect_error(label text, stmt text, pattern text) RETURNS void
LANGUAGE plpgsql SET search_path = findocs, public AS $$
DECLARE msg text;
BEGIN
    BEGIN
        EXECUTE stmt;
        SET CONSTRAINTS ALL IMMEDIATE;
        RAISE EXCEPTION 'NO_ERROR_RAISED';
    EXCEPTION WHEN OTHERS THEN
        msg := SQLERRM;
    END;
    IF msg = 'NO_ERROR_RAISED' THEN
        RAISE EXCEPTION 'FAIL [%]: ожидалась ошибка ~ "%", но оператор выполнен', label, pattern;
    ELSIF msg !~ pattern THEN
        RAISE EXCEPTION 'FAIL [%]: ожидалась ошибка ~ "%", получено: %', label, pattern, msg;
    END IF;
    RAISE NOTICE 'ok  %', label;
END $$;

-- Ожидаем успех; изменения сохраняются
CREATE FUNCTION t.expect_ok(label text, stmt text) RETURNS void
LANGUAGE plpgsql SET search_path = findocs, public AS $$
BEGIN
    EXECUTE stmt;
    SET CONSTRAINTS ALL IMMEDIATE;
    SET CONSTRAINTS ALL DEFERRED;
    RAISE NOTICE 'ok  %', label;
EXCEPTION WHEN OTHERS THEN
    RAISE EXCEPTION 'FAIL [%]: неожиданная ошибка: %', label, SQLERRM;
END $$;

CREATE FUNCTION t.expect_eq(label text, actual text, expected text) RETURNS void
LANGUAGE plpgsql AS $$
BEGIN
    IF actual IS DISTINCT FROM expected THEN
        RAISE EXCEPTION 'FAIL [%]: ожидалось %, получено %', label, expected, actual;
    END IF;
    RAISE NOTICE 'ok  %', label;
END $$;

-- Выполнить запрос от имени findocs_app с контекстом пользователя; вернуть число строк
CREATE FUNCTION t.count_as(uid uuid, query text) RETURNS bigint
LANGUAGE plpgsql AS $$
DECLARE n bigint;
BEGIN
    SET LOCAL ROLE findocs_app;
    PERFORM set_config('findocs.user_id', COALESCE(uid::text, ''), true);
    EXECUTE format('SELECT count(*) FROM (%s) s', query) INTO n;
    PERFORM set_config('findocs.user_id', '', true);
    RESET ROLE;
    RETURN n;
END $$;

CREATE FUNCTION t.expect_error_as(label text, uid uuid, stmt text, pattern text) RETURNS void
LANGUAGE plpgsql AS $$
BEGIN
    PERFORM t.expect_error(label,
        format('SET LOCAL ROLE findocs_app; SELECT set_config(''findocs.user_id'', %L, true); %s', uid::text, stmt),
        pattern);
    RESET ROLE;
END $$;

CREATE FUNCTION t.expect_ok_as(label text, uid uuid, stmt text) RETURNS void
LANGUAGE plpgsql AS $$
BEGIN
    PERFORM t.expect_ok(label,
        format('SET LOCAL ROLE findocs_app; SELECT set_config(''findocs.user_id'', %L, true); %s', uid::text, stmt));
    PERFORM set_config('findocs.user_id', '', true);
    RESET ROLE;
END $$;

-- ---------- Фикстуры ----------

-- Пользователь + личное пространство + членство owner + счётчики (как транзакция регистрации)
CREATE FUNCTION t.mk_user(email text) RETURNS uuid
LANGUAGE plpgsql SET search_path = findocs, public AS $$
DECLARE u uuid := gen_random_uuid(); ws uuid := gen_random_uuid();
BEGIN
    INSERT INTO users (id, email, password_hash, display_name) VALUES (u, email, 'hash', split_part(email, '@', 1));
    INSERT INTO workspaces (id, name, kind, personal_owner_id, created_by) VALUES (ws, 'Личное', 'personal', u, u);
    INSERT INTO workspace_members (workspace_id, user_id, role) VALUES (ws, u, 'owner');
    INSERT INTO workspace_usage (workspace_id) VALUES (ws);
    RETURN u;
END $$;

CREATE FUNCTION t.personal_ws(u uuid) RETURNS uuid LANGUAGE sql SET search_path = findocs AS $$
    SELECT id FROM workspaces WHERE personal_owner_id = u
$$;

CREATE FUNCTION t.mk_shared(owner uuid, name text DEFAULT 'Общее') RETURNS uuid
LANGUAGE plpgsql SET search_path = findocs, public AS $$
DECLARE ws uuid := gen_random_uuid();
BEGIN
    INSERT INTO workspaces (id, name, kind, created_by) VALUES (ws, name, 'shared', owner);
    INSERT INTO workspace_members (workspace_id, user_id, role) VALUES (ws, owner, 'owner');
    INSERT INTO workspace_usage (workspace_id) VALUES (ws);
    RETURN ws;
END $$;

CREATE FUNCTION t.add_member(ws uuid, u uuid, r text) RETURNS void
LANGUAGE sql SET search_path = findocs AS $$
    INSERT INTO workspace_members (workspace_id, user_id, role) VALUES (ws, u, r)
$$;

CREATE FUNCTION t.mk_folder(ws uuid, parent uuid, name text) RETURNS uuid
LANGUAGE plpgsql SET search_path = findocs, public AS $$
DECLARE f uuid := gen_random_uuid();
BEGIN
    INSERT INTO folders (id, workspace_id, parent_id, name) VALUES (f, ws, parent, name);
    RETURN f;
END $$;

-- Документ со committed-оригиналом в статусе uploaded
CREATE FUNCTION t.mk_doc(ws uuid, folder uuid DEFAULT NULL, fname text DEFAULT 'doc.txt', uploader uuid DEFAULT NULL) RETURNS uuid
LANGUAGE plpgsql SET search_path = findocs, public AS $$
DECLARE d uuid := gen_random_uuid(); k text;
BEGIN
    uploader := COALESCE(uploader, (SELECT created_by FROM workspaces WHERE id = ws));
    k := format('ws/%s/doc/%s/original', ws, d);
    INSERT INTO blob_objects (storage_key, workspace_id, kind, state, size_bytes, sha256)
    VALUES (k, ws, 'original', 'committed', 10, sha256(d::text::bytea));
    INSERT INTO documents (id, workspace_id, folder_id, uploaded_by, filename, format, size_bytes, sha256, storage_key)
    VALUES (d, ws, folder, uploader, fname, 'txt', 10, sha256(d::text::bytea), k);
    RETURN d;
END $$;

-- Публикация run: один блок с текстом, один чанк = весь блок; документ → ready
CREATE FUNCTION t.mk_run(d uuid, body text) RETURNS uuid
LANGUAGE plpgsql SET search_path = findocs, public AS $$
DECLARE r uuid := gen_random_uuid(); b uuid := gen_random_uuid(); ws uuid; k text;
BEGIN
    SELECT workspace_id INTO ws FROM documents WHERE id = d;
    k := format('ws/%s/doc/%s/runs/%s/extracted.txt', ws, d, r);
    INSERT INTO blob_objects (storage_key, workspace_id, kind, state, size_bytes, sha256)
    VALUES (k, ws, 'extracted_text', 'committed', octet_length(body), sha256(convert_to(body, 'UTF8')));
    INSERT INTO processing_runs (id, workspace_id, document_id, job_id, job_attempt, parser_name, parser_version,
        pipeline_version, tokenizer_sha256, chunk_size, chunk_overlap, chunk_count, extracted_text_key, extracted_sha256)
    VALUES (r, ws, d, gen_random_uuid(), 1, 'txt-utf8', '1', 2, 'sha', 350, 50, 1, k, sha256(convert_to(body, 'UTF8')));
    INSERT INTO document_blocks (id, workspace_id, document_id, run_id, position, block_type, content, start_char, end_char, anchor)
    VALUES (b, ws, d, r, 0, 'text', body, 0, char_length(body), '{"kind":"txt"}');
    INSERT INTO chunks (id, workspace_id, document_id, run_id, block_id, position, content, start_char, end_char, token_count, anchor)
    VALUES (gen_random_uuid(), ws, d, r, b, 0, body, 0, char_length(body), 5, '{"kind":"txt"}');
    UPDATE documents SET status = 'ready', active_run_id = r WHERE id = d;
    RETURN r;
END $$;

CREATE FUNCTION t.block_of(r uuid) RETURNS uuid LANGUAGE sql SET search_path = findocs AS $$
    SELECT id FROM document_blocks WHERE run_id = r ORDER BY position LIMIT 1 $$;
CREATE FUNCTION t.chunk_of(r uuid) RETURNS uuid LANGUAGE sql SET search_path = findocs AS $$
    SELECT id FROM chunks WHERE run_id = r ORDER BY position LIMIT 1 $$;

CREATE FUNCTION t.mk_chat(ws uuid, owner uuid) RETURNS uuid
LANGUAGE plpgsql SET search_path = findocs, public AS $$
DECLARE c uuid := gen_random_uuid();
BEGIN
    INSERT INTO chats (id, workspace_id, owner_id) VALUES (c, ws, owner);
    RETURN c;
END $$;

-- Пара сообщений: вопрос + завершённый ответ; возвращает id ответа
CREATE FUNCTION t.mk_exchange(c uuid, question text DEFAULT 'q') RETURNS uuid
LANGUAGE plpgsql SET search_path = findocs, public AS $$
DECLARE ws uuid; s integer; q uuid := gen_random_uuid(); a uuid := gen_random_uuid();
BEGIN
    UPDATE chats SET next_seq = next_seq + 2 WHERE id = c RETURNING workspace_id, next_seq - 2 INTO ws, s;
    INSERT INTO chat_messages (id, workspace_id, chat_id, seq, role, content, client_message_id,
                               request_fingerprint, scope, use_history)
    VALUES (q, ws, c, s, 'user', question, gen_random_uuid(), sha256(convert_to(question, 'UTF8')),
            '{"type":"workspace"}', true);
    INSERT INTO chat_messages (id, workspace_id, chat_id, seq, role, content, reply_to_id, generation_status, answer_status)
    VALUES (a, ws, c, s + 1, 'assistant', 'answer', q, 'completed', 'answered');
    RETURN a;
END $$;

-- Run, заявляющий 2 чанка при фактическом 1 (должен быть отклонён в конце транзакции)
CREATE FUNCTION t.mk_incomplete_run(d uuid) RETURNS void
LANGUAGE plpgsql SET search_path = findocs, public AS $$
DECLARE r uuid := gen_random_uuid(); b uuid := gen_random_uuid(); ws uuid; k text;
BEGIN
    SELECT workspace_id INTO ws FROM documents WHERE id = d;
    k := format('ws/%s/doc/%s/runs/%s/extracted.txt', ws, d, r);
    INSERT INTO blob_objects (storage_key, workspace_id, kind, state, size_bytes, sha256)
    VALUES (k, ws, 'extracted_text', 'committed', 3, sha256('abc'));
    INSERT INTO processing_runs (id, workspace_id, document_id, job_id, job_attempt, parser_name, parser_version,
        pipeline_version, tokenizer_sha256, chunk_size, chunk_overlap, chunk_count, extracted_text_key, extracted_sha256)
    VALUES (r, ws, d, gen_random_uuid(), 1, 'txt-utf8', '1', 2, 'sha', 350, 50, 2, k, sha256('abc'));
    INSERT INTO document_blocks (id, workspace_id, document_id, run_id, position, block_type, content, start_char, end_char, anchor)
    VALUES (b, ws, d, r, 0, 'text', 'abc', 0, 3, '{"kind":"txt"}');
    INSERT INTO chunks (id, workspace_id, document_id, run_id, block_id, position, content, start_char, end_char, token_count, anchor)
    VALUES (gen_random_uuid(), ws, d, r, b, 0, 'abc', 0, 3, 1, '{"kind":"txt"}');
END $$;

-- Переобработка: публикация нового run и пометка старого superseded в одной транзакции
CREATE FUNCTION t.reprocess(d uuid, body text) RETURNS uuid
LANGUAGE plpgsql SET search_path = findocs, public AS $$
DECLARE old uuid; nr uuid;
BEGIN
    SELECT active_run_id INTO old FROM documents WHERE id = d;
    nr := t.mk_run(d, body);
    UPDATE processing_runs SET status = 'superseded', superseded_at = now() WHERE id = old;
    UPDATE documents SET reprocess_state = NULL WHERE id = d;
    RETURN nr;
END $$;

-- Число строк, затронутых оператором (для проверок условных UPDATE с fencing token)
CREATE FUNCTION t.affected(stmt text) RETURNS text
LANGUAGE plpgsql SET search_path = findocs, public AS $$
DECLARE n bigint;
BEGIN
    EXECUTE stmt;
    GET DIAGNOSTICS n = ROW_COUNT;
    RETURN n::text;
END $$;

CREATE FUNCTION t.affected_as(uid uuid, stmt text) RETURNS text
LANGUAGE plpgsql AS $$
DECLARE n bigint;
BEGIN
    SET LOCAL ROLE findocs_app;
    PERFORM set_config('findocs.user_id', COALESCE(uid::text, ''), true);
    EXECUTE stmt;
    GET DIAGNOSTICS n = ROW_COUNT;
    PERFORM set_config('findocs.user_id', '', true);
    RESET ROLE;
    RETURN n::text;
END $$;
