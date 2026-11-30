-- Проверки RLS под реальной ролью findocs_app (B-02, B-03 п.2, B-09).
-- ВАЖНО: тесты проверяют, что пользователь Б с СОБСТВЕННЫМ контекстом не получает строки А.
-- Подстановка чужого user_id в доверенный контекст закономерно даёт права А — от этого защищает
-- аутентификация, а не RLS (см. security-qa.md, SEC-10).
SET search_path = findocs, public;

SELECT t.mk_user('owner@example.com')  AS a \gset
SELECT t.mk_user('editor@example.com') AS b \gset
SELECT t.mk_user('viewer@example.com') AS v \gset
SELECT t.mk_user('outsider@example.com') AS c \gset
SELECT t.mk_shared(:'a', 'Команда') AS s \gset
SELECT t.add_member(:'s', :'b', 'editor');
SELECT t.add_member(:'s', :'v', 'viewer');
SELECT t.mk_doc(:'s', NULL, 'team.txt') AS ds \gset
SELECT t.mk_run(:'ds', 'Секретный факт команды: ставка 7,5 процента') AS rs \gset
SELECT t.mk_doc(t.personal_ws(:'c'), NULL, 'mine.txt') AS dc \gset
SELECT t.mk_run(:'dc', 'Личный документ постороннего') AS rc \gset
SELECT t.mk_chat(:'s', :'a') AS chat_a \gset
SELECT t.mk_chat(:'s', :'b') AS chat_b \gset
SELECT t.mk_exchange(:'chat_a', 'Какая ставка?') AS ans_a \gset
INSERT INTO message_context_documents VALUES (:'s', :'ans_a', :'ds', :'rs');
INSERT INTO message_sources (id, workspace_id, message_id, position, document_id, run_id, block_id, chunk_id,
    filename_snapshot, format, quote, start_char, end_char, anchor, retriever)
VALUES (gen_random_uuid(), :'s', :'ans_a', 0, :'ds', :'rs', t.block_of(:'rs'), t.chunk_of(:'rs'),
    'team.txt', 'txt', 'Секретный факт команды', 0, 22, '{"kind":"txt"}', 'lexical');

-- ---------- Чтение: изоляция пространств ----------
SELECT t.expect_eq('участник видит документ пространства',      t.count_as(:'a', 'SELECT 1 FROM documents WHERE id = ''' || :'ds' || '''')::text, '1');
SELECT t.expect_eq('посторонний не видит документы',             t.count_as(:'c', 'SELECT 1 FROM documents WHERE workspace_id = ''' || :'s' || '''')::text, '0');
SELECT t.expect_eq('посторонний не видит чанки',                 t.count_as(:'c', 'SELECT 1 FROM chunks WHERE workspace_id = ''' || :'s' || '''')::text, '0');
SELECT t.expect_eq('посторонний не видит runs и блоки',          t.count_as(:'c', 'SELECT 1 FROM processing_runs UNION ALL SELECT 1 FROM document_blocks WHERE workspace_id = ''' || :'s' || '''')::text, '1');
SELECT t.expect_eq('посторонний видит только своё пространство', t.count_as(:'c', 'SELECT 1 FROM workspaces')::text, '1');
SELECT t.expect_eq('посторонний не видит участников',            t.count_as(:'c', 'SELECT 1 FROM workspace_members WHERE workspace_id = ''' || :'s' || '''')::text, '0');
SELECT t.expect_eq('FTS постороннего по чужому слову пуст',
    t.count_as(:'c', 'SELECT 1 FROM chunks WHERE tsv @@ fts_or_query(''секретный ставка'')')::text, '0');

-- ---------- Приватность чатов внутри одного пространства (B-02) ----------
SELECT t.expect_eq('автор видит свой чат',                  t.count_as(:'a', 'SELECT 1 FROM chats WHERE id = ''' || :'chat_a' || '''')::text, '1');
SELECT t.expect_eq('другой участник не видит чужой чат',    t.count_as(:'b', 'SELECT 1 FROM chats WHERE id = ''' || :'chat_a' || '''')::text, '0');
SELECT t.expect_eq('другой участник не видит сообщения',    t.count_as(:'b', 'SELECT 1 FROM chat_messages WHERE chat_id = ''' || :'chat_a' || '''')::text, '0');
SELECT t.expect_eq('другой участник не видит источники чужого чата', t.count_as(:'b', 'SELECT 1 FROM message_sources')::text, '0');
SELECT t.expect_eq('другой участник не видит контекст чужого ответа', t.count_as(:'b', 'SELECT 1 FROM message_context_documents')::text, '0');
SELECT t.expect_eq('владелец пространства не видит чат editor', t.count_as(:'a', 'SELECT 1 FROM chats WHERE id = ''' || :'chat_b' || '''')::text, '0');

-- ---------- Отсутствие контекста — fail closed ----------
SELECT t.expect_eq('без контекста: документы',  t.count_as(NULL, 'SELECT 1 FROM documents')::text, '0');
SELECT t.expect_eq('без контекста: чанки',      t.count_as(NULL, 'SELECT 1 FROM chunks')::text, '0');
SELECT t.expect_eq('без контекста: источники',  t.count_as(NULL, 'SELECT 1 FROM message_sources')::text, '0');
SELECT t.expect_eq('без контекста: пространства', t.count_as(NULL, 'SELECT 1 FROM workspaces')::text, '0');

-- ---------- Запись: изоляция ----------
SELECT t.expect_error_as('посторонний не создаёт папку в чужом пространстве', :'c',
    format($$INSERT INTO folders (id, workspace_id, name) VALUES (gen_random_uuid(), %L, 'X')$$, :'s'), 'row-level security');
SELECT t.expect_eq('посторонний не меняет чужой документ',
    t.affected_as(:'c', format($$UPDATE documents SET filename = 'hacked.txt' WHERE id = %L$$, :'ds')), '0');
SELECT t.expect_error_as('нельзя перенести свой документ в чужое пространство', :'c',
    format($$UPDATE documents SET workspace_id = %L WHERE id = %L$$, :'s', :'dc'), 'row-level security|documents_folder_same_ws|foreign key');
SELECT t.expect_error_as('нельзя создать чат от имени другого пользователя', :'b',
    format($$INSERT INTO chats (id, workspace_id, owner_id) VALUES (gen_random_uuid(), %L, %L)$$, :'s', :'a'), 'row-level security');
SELECT t.expect_error_as('нельзя писать сообщения в чужой чат', :'b',
    format($$INSERT INTO chat_messages (id, workspace_id, chat_id, seq, role, content, client_message_id, request_fingerprint, scope, use_history)
             VALUES (gen_random_uuid(), %L, %L, 50, 'user', 'q', gen_random_uuid(), sha256('q'), '{}', true)$$, :'s', :'chat_a'), 'row-level security');
SELECT t.expect_error_as('посторонний не встраивается владельцем через bootstrap', :'c',
    format($$INSERT INTO workspace_members (workspace_id, user_id, role) VALUES (%L, %L, 'owner')$$, :'s', :'c'), 'row-level security');
SELECT t.expect_error_as('API не пишет результаты обработки', :'a',
    format($$DELETE FROM chunks WHERE run_id = %L$$, :'rs'), 'permission denied');
SELECT t.expect_error_as('API не удаляет документы физически', :'a',
    format($$DELETE FROM documents WHERE id = %L$$, :'ds'), 'permission denied');
SELECT t.expect_error_as('API не читает аудит', :'a', 'SELECT * FROM audit_events', 'permission denied');
SELECT t.expect_ok_as('API пишет аудит', :'a',
    $$INSERT INTO audit_events (action, outcome, meta) VALUES ('auth.login', 'success', '{}')$$);
-- Граница гарантий: роли внутри пространства RLS не различает — это делает AccessService
SELECT t.expect_ok_as('RLS допускает запись viewer (роль проверяет сервис, не RLS)', :'v',
    format($$INSERT INTO folders (id, workspace_id, name) VALUES (gen_random_uuid(), %L, 'Папка viewer')$$, :'s'));

-- ---------- Регистрация под ролью приложения (bootstrap) ----------
SELECT gen_random_uuid() AS nu \gset
SELECT gen_random_uuid() AS nws \gset
SELECT t.expect_ok_as('регистрация: пользователь + личное пространство + owner', :'nu',
    format($$INSERT INTO users (id, email, password_hash, display_name) VALUES (%L, 'new@example.com', 'h', 'Новый');
             INSERT INTO workspaces (id, name, kind, personal_owner_id, created_by) VALUES (%L, 'Личное', 'personal', %L, %L);
             INSERT INTO workspace_members (workspace_id, user_id, role) VALUES (%L, %L, 'owner');
             INSERT INTO workspace_usage (workspace_id) VALUES (%L)$$, :'nu', :'nws', :'nu', :'nu', :'nws', :'nu', :'nws'));

-- ---------- Приглашения (0002) ----------
SELECT t.expect_error_as('посторонний не создаёт приглашение', :'c',
    format($$INSERT INTO workspace_invitations (id, workspace_id, token_hash, role, expires_at) VALUES (gen_random_uuid(), %L, sha256('tok1'), 'viewer', now() + interval '7 days')$$, :'s'),
    'row-level security');
SELECT t.expect_error_as('editor не создаёт приглашение', :'b',
    format($$INSERT INTO workspace_invitations (id, workspace_id, token_hash, role, expires_at) VALUES (gen_random_uuid(), %L, sha256('tok1'), 'viewer', now() + interval '7 days')$$, :'s'),
    'row-level security');
SELECT t.expect_error_as('приглашение в личное пространство', :'c',
    format($$INSERT INTO workspace_invitations (id, workspace_id, token_hash, role, expires_at) VALUES (gen_random_uuid(), %L, sha256('tok0'), 'viewer', now() + interval '7 days')$$, t.personal_ws(:'c')),
    'personal_workspace');
SELECT t.expect_ok_as('владелец создаёт приглашение', :'a',
    format($$INSERT INTO workspace_invitations (id, workspace_id, token_hash, role, invited_by, expires_at) VALUES (gen_random_uuid(), %L, sha256('tok1'), 'viewer', %L, now() + interval '7 days')$$, :'s', :'a'));
SELECT t.expect_eq('приглашённый видит только минимальные данные приглашения',
    t.count_as(:'c', $$SELECT * FROM app_lookup_invitation(sha256('tok1'))$$)::text, '1');
SELECT t.expect_eq('приглашённый не видит строку приглашения напрямую', t.count_as(:'c', 'SELECT 1 FROM workspace_invitations')::text, '0');
SELECT t.expect_error_as('принятие без контекста пользователя', NULL, $$SELECT app_accept_invitation(sha256('tok1'))$$, 'unauthenticated');
SELECT t.expect_ok_as('принятие приглашения', :'c', $$SELECT app_accept_invitation(sha256('tok1'))$$);
SELECT t.expect_eq('роль из приглашения', (SELECT role FROM workspace_members WHERE workspace_id = :'s' AND user_id = :'c'), 'viewer');
SELECT t.expect_error_as('повторное использование токена', :'b', $$SELECT app_accept_invitation(sha256('tok1'))$$, 'invitation_not_found');
SELECT t.expect_eq('после вступления видит документ', t.count_as(:'c', 'SELECT 1 FROM documents WHERE id = ''' || :'ds' || '''')::text, '1');
SELECT t.expect_ok_as('выход из пространства', :'c',
    format($$DELETE FROM workspace_members WHERE workspace_id = %L AND user_id = %L$$, :'s', :'c'));
SELECT t.expect_eq('участник не исключает другого', t.affected_as(:'v', format($$DELETE FROM workspace_members WHERE workspace_id = %L AND user_id = %L$$, :'s', :'b')), '0');

-- ---------- Архив и удаление пространства (B-09) ----------
SELECT t.expect_eq('editor не меняет пространство', t.affected_as(:'b', format($$UPDATE workspaces SET name = 'X' WHERE id = %L$$, :'s')), '0');
SELECT t.expect_ok_as('владелец архивирует', :'a', format($$UPDATE workspaces SET status = 'archived', archived_at = now() WHERE id = %L$$, :'s'));
SELECT t.expect_eq('архив: чтение доступно', t.count_as(:'b', 'SELECT 1 FROM documents WHERE id = ''' || :'ds' || '''')::text, '1');
SELECT t.expect_error_as('архив: запись запрещена', :'b',
    format($$INSERT INTO folders (id, workspace_id, name) VALUES (gen_random_uuid(), %L, 'Новая')$$, :'s'), 'row-level security');
SELECT t.expect_error_as('архив: новый чат запрещён', :'b',
    format($$INSERT INTO chats (id, workspace_id, owner_id) VALUES (gen_random_uuid(), %L, %L)$$, :'s', :'b'), 'row-level security');
SELECT t.expect_ok_as('владелец ставит на удаление', :'a',
    format($$UPDATE workspaces SET status = 'pending_deletion', archived_at = NULL, delete_after = now() + interval '7 days' WHERE id = %L$$, :'s'));
SELECT t.expect_eq('pending_deletion: участник не видит пространство', t.count_as(:'b', 'SELECT 1 FROM workspaces WHERE id = ''' || :'s' || '''')::text, '0');
SELECT t.expect_eq('pending_deletion: участник не видит документы', t.count_as(:'b', 'SELECT 1 FROM documents WHERE workspace_id = ''' || :'s' || '''')::text, '0');
SELECT t.expect_eq('pending_deletion: владелец видит строку пространства', t.count_as(:'a', 'SELECT 1 FROM workspaces WHERE id = ''' || :'s' || '''')::text, '1');
SELECT t.expect_eq('pending_deletion: владелец не видит содержимое', t.count_as(:'a', 'SELECT 1 FROM documents WHERE workspace_id = ''' || :'s' || '''')::text, '0');
SELECT t.expect_ok_as('владелец восстанавливает', :'a',
    format($$UPDATE workspaces SET status = 'active', delete_after = NULL WHERE id = %L$$, :'s'));
SELECT t.expect_eq('после восстановления участник снова видит документ', t.count_as(:'b', 'SELECT 1 FROM documents WHERE id = ''' || :'ds' || '''')::text, '1');

-- ---------- Передача владения ----------
SELECT t.expect_error_as('не-владелец не передаёт владение', :'b', format($$SELECT app_transfer_ownership(%L, %L)$$, :'s', :'b'), 'forbidden');
SELECT t.expect_error_as('нельзя передать личное пространство', :'c', format($$SELECT app_transfer_ownership(%L, %L)$$, t.personal_ws(:'c'), :'a'), 'forbidden');
SELECT t.expect_ok_as('владелец передаёт владение editor', :'a', format($$SELECT app_transfer_ownership(%L, %L)$$, :'s', :'b'));
SELECT t.expect_eq('владелец сменился', (SELECT string_agg(role, ',' ORDER BY role) FROM workspace_members WHERE workspace_id = :'s' AND user_id IN (:'a', :'b')), 'editor,owner');

-- ---------- Служебные роли ----------
SET ROLE findocs_worker;
SELECT (count(*) >= 2)::text AS worker_sees FROM documents \gset
RESET ROLE;
SELECT t.expect_eq('worker видит все документы (BYPASSRLS, отдельный DSN)', :'worker_sees', 'true');
SELECT t.expect_error_as('API не активирует embedding-модель', :'a', $$SELECT activate_embedding_model(1::smallint)$$, 'permission denied');
