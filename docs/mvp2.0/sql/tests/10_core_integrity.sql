-- Проверки 0001_core: целостность связей, инварианты пространств, папок, документов и обработки.
-- Покрывает замечания ревью B-01, B-04, B-09, T-01, T-02.
SET search_path = findocs, public;

-- ---------- Пользователи и пространства ----------
SELECT t.mk_user('alice@example.com') AS alice \gset
SELECT t.mk_user('bob@example.com')   AS bob   \gset
SELECT t.mk_user('carol@example.com') AS carol \gset
SELECT t.personal_ws(:'alice') AS ws_a \gset
SELECT t.mk_shared(:'alice', 'Курс') AS ws_s \gset

SELECT t.expect_error('user без личного пространства',
    $$INSERT INTO users (id, email, password_hash, display_name) VALUES (gen_random_uuid(), 'x@example.com', 'h', 'x')$$,
    'user_without_personal_workspace');
SELECT t.expect_error('email уникален без учёта регистра',
    $$SELECT t.mk_user('ALICE@example.com')$$, 'users_email_uq');
SELECT t.expect_error('пространство без владельца',
    format($$INSERT INTO workspaces (id, name, kind, created_by) VALUES (gen_random_uuid(), 'X', 'shared', %L)$$, :'alice'),
    'workspace_without_owner');
SELECT t.expect_error('второй владелец',
    format($$SELECT t.add_member(%L, %L, 'owner')$$, :'ws_s', :'bob'), 'workspace_members_one_owner_uq');
SELECT t.expect_error('удаление единственного владельца',
    format($$DELETE FROM workspace_members WHERE workspace_id = %L$$, :'ws_s'), 'workspace_without_owner');
SELECT t.expect_error('понижение единственного владельца',
    format($$UPDATE workspace_members SET role = 'editor' WHERE workspace_id = %L$$, :'ws_s'), 'workspace_without_owner');
SELECT t.expect_error('второй участник личного пространства',
    format($$SELECT t.add_member(%L, %L, 'viewer')$$, :'ws_a', :'bob'), 'personal_workspace_single_owner');
SELECT t.expect_error('второе личное пространство',
    format($$INSERT INTO workspaces (id, name, kind, personal_owner_id, created_by) VALUES (gen_random_uuid(), 'L2', 'personal', %L, %L)$$, :'alice', :'alice'),
    'workspaces_one_personal_uq');
SELECT t.expect_error('личное пространство нельзя архивировать',
    format($$UPDATE workspaces SET status = 'archived', archived_at = now() WHERE id = %L$$, :'ws_a'),
    'workspaces_personal_not_archived');
SELECT t.expect_error('личное → pending_deletion без удаления аккаунта',
    format($$UPDATE workspaces SET status = 'pending_deletion', delete_after = now() WHERE id = %L$$, :'ws_a'),
    'personal_workspace_requires_account_deletion');
SELECT t.expect_error('тип пространства неизменяем',
    format($$UPDATE workspaces SET kind = 'shared', personal_owner_id = NULL WHERE id = %L$$, :'ws_a'),
    'workspace_kind_immutable');
SELECT t.expect_ok('участники общего пространства',
    format($$SELECT t.add_member(%L, %L, 'editor'); SELECT t.add_member(%L, %L, 'viewer')$$, :'ws_s', :'bob', :'ws_s', :'carol'));

-- ---------- Папки ----------
SELECT t.mk_folder(:'ws_s', NULL, 'Лекции') AS f1 \gset
SELECT t.mk_folder(:'ws_s', :'f1', 'Неделя 1') AS f2 \gset
SELECT t.mk_folder(:'ws_s', :'f2', 'Задачи') AS f3 \gset
SELECT t.mk_folder(:'ws_s', NULL, 'Архив') AS g1 \gset
SELECT t.mk_folder(:'ws_s', :'g1', 'Старое') AS g2 \gset
SELECT t.mk_folder(:'ws_a', NULL, 'Личная папка') AS fa \gset

SELECT t.expect_error('глубина 4', format($$SELECT t.mk_folder(%L, %L, 'Слишком глубоко')$$, :'ws_s', :'f3'), 'folders_depth_check');
SELECT t.expect_error('цикл папок', format($$UPDATE folders SET parent_id = %L WHERE id = %L$$, :'f3', :'f1'), 'folder_cycle');
SELECT t.expect_error('родитель из другого пространства', format($$SELECT t.mk_folder(%L, %L, 'X')$$, :'ws_s', :'fa'), 'folders_parent_same_ws');
SELECT t.expect_error('имя папки уникально в родителе (регистр)', format($$SELECT t.mk_folder(%L, NULL, 'лекции')$$, :'ws_s'), 'folders_name_in_parent_uq');
SELECT t.expect_error('несогласованная depth', format($$UPDATE folders SET depth = 3 WHERE id = %L$$, :'g2'), 'folder_depth_inconsistent');
SELECT t.expect_error('перенос поддерева, после которого потомок глубже 3',
    format($$UPDATE folders SET parent_id = %L WHERE id = %L$$, :'g2', :'f2'), 'folder_depth_inconsistent|folders_depth_check');
SELECT t.expect_error('перенос поддерева без пересчёта depth потомков',
    format($$UPDATE folders SET parent_id = %L WHERE id = %L$$, :'f1', :'g1'), 'folder_depth_inconsistent');
SELECT t.expect_ok('перенос поддерева с пересчётом depth потомков (как делает сервис)',
    format($$UPDATE folders SET parent_id = %L WHERE id = %L; UPDATE folders SET depth = 3 WHERE id = %L$$, :'f1', :'g1', :'g2'));
SELECT t.expect_eq('глубины после переноса', (SELECT string_agg(name || '=' || depth, ',' ORDER BY name) FROM folders WHERE workspace_id = :'ws_s'),
    'Архив=2,Задачи=3,Лекции=1,Неделя 1=2,Старое=3');

-- ---------- Документы, blobs, обработка ----------
SELECT t.mk_doc(:'ws_s', :'f1') AS d1 \gset
SELECT t.mk_doc(:'ws_a') AS da \gset

SELECT t.expect_error('документ в папке чужого пространства', format($$SELECT t.mk_doc(%L, %L)$$, :'ws_a', :'f1'), 'documents_folder_same_ws');
SELECT t.expect_error('ключ blob неканонический (T-01)',
    format($$INSERT INTO blob_objects (storage_key, workspace_id, kind, state, not_before) VALUES ('ws/../etc/passwd', %L, 'original', 'pending', now())$$, :'ws_s'),
    'blob_objects_storage_key_check');
SELECT t.expect_error('документ без записи blob',
    format($$INSERT INTO documents (id, workspace_id, uploaded_by, filename, format, size_bytes, sha256, storage_key) VALUES (gen_random_uuid(), %L, %L, 'a.txt', 'txt', 1, sha256('x'), 'ws/%s/doc/%s/original')$$, :'ws_s', :'alice', :'ws_s', gen_random_uuid()),
    'documents_storage_key_fkey');
SELECT t.expect_error('ready без run', format($$UPDATE documents SET status = 'ready' WHERE id = %L$$, :'d1'), 'documents_ready_iff_run');

SELECT t.mk_run(:'d1', 'Европейский инвестиционный банк выпустил климатические облигации в июле 2007 года') AS r1 \gset
SELECT t.mk_run(:'da', 'Личный конспект') AS ra \gset

SELECT t.expect_error('блок с workspace_id чужого пространства (B-01)',
    format($$INSERT INTO document_blocks (id, workspace_id, document_id, run_id, position, block_type, content, start_char, end_char, anchor)
             VALUES (gen_random_uuid(), %L, %L, %L, 5, 'text', 'abc', 0, 3, '{"kind":"txt"}')$$, :'ws_a', :'d1', :'r1'),
    'document_blocks_run_fk');
SELECT t.expect_error('чанк ссылается на блок другого run (B-01)',
    format($$INSERT INTO chunks (id, workspace_id, document_id, run_id, block_id, position, content, start_char, end_char, token_count, anchor)
             VALUES (gen_random_uuid(), %L, %L, %L, %L, 9, 'Личный', 0, 6, 1, '{"kind":"txt"}')$$, :'ws_s', :'d1', :'r1', t.block_of(:'ra')),
    'chunks_block_fk');
SELECT t.expect_error('чанк не совпадает с текстом блока',
    format($$INSERT INTO chunks (id, workspace_id, document_id, run_id, block_id, position, content, start_char, end_char, token_count, anchor)
             VALUES (gen_random_uuid(), %L, %L, %L, %L, 9, 'Подделка', 0, 8, 1, '{"kind":"txt"}')$$, :'ws_s', :'d1', :'r1', t.block_of(:'r1')),
    'chunk_outside_block');
SELECT t.expect_error('активный run другого документа',
    format($$UPDATE documents SET active_run_id = %L WHERE id = %L$$, :'ra', :'d1'), 'active_run_invalid');
SELECT t.expect_error('активный run нельзя пометить superseded',
    format($$UPDATE processing_runs SET status = 'superseded', superseded_at = now() WHERE id = %L$$, :'r1'), 'active_run_superseded');
SELECT t.expect_error('неполный run (chunk_count не совпадает)',
    format($$SELECT t.mk_incomplete_run(%L)$$, :'d1'), 'run_incomplete');
SELECT t.expect_error('удалённый документ не может оставаться в папке',
    format($$UPDATE documents SET deleted_at = now() WHERE id = %L$$, :'d1'), 'documents_deleted_detached');

-- Переобработка: новый run публикуется атомарно, старый становится superseded; поиск всё время видит ready
SELECT t.expect_ok('переобработка: reprocess_state при ready',
    format($$UPDATE documents SET reprocess_state = 'running' WHERE id = %L$$, :'d1'));
SELECT t.expect_ok('публикация нового run и переключение (старый → superseded)',
    format($$SELECT t.reprocess(%L, 'Новая версия текста')$$, :'d1'));
SELECT t.expect_eq('после переобработки документ ready, superseded 1',
    (SELECT status || '/' || (SELECT count(*) FROM processing_runs WHERE document_id = :'d1' AND status = 'superseded') FROM documents WHERE id = :'d1'),
    'ready/1');
SELECT t.expect_error('reprocess_state только для ready',
    format($$UPDATE documents SET reprocess_state = 'queued' WHERE id = %L$$, (SELECT t.mk_doc(:'ws_s'))), 'documents_reprocess_only_ready');

-- ---------- Очередь: дедупликация ----------
SELECT t.expect_ok('задача обработки',
    format($$INSERT INTO jobs (id, kind, dedup_key, workspace_id, document_id) VALUES (gen_random_uuid(), 'process_document', 'process:%s', %L, %L)$$, :'d1', :'ws_s', :'d1'));
SELECT t.expect_error('дубль активной задачи (T-02)',
    format($$INSERT INTO jobs (id, kind, dedup_key, workspace_id, document_id) VALUES (gen_random_uuid(), 'process_document', 'process:%s', %L, %L)$$, :'d1', :'ws_s', :'d1'),
    'jobs_active_dedup_uq');
SELECT t.expect_ok('purge пространства без document_id дедуплицируется по ключу',
    format($$INSERT INTO jobs (id, kind, dedup_key, workspace_id) VALUES (gen_random_uuid(), 'purge_workspace', 'purge_ws:%s', %L)$$, :'ws_s', :'ws_s'));
SELECT t.expect_error('второй purge того же пространства',
    format($$INSERT INTO jobs (id, kind, dedup_key, workspace_id) VALUES (gen_random_uuid(), 'purge_workspace', 'purge_ws:%s', %L)$$, :'ws_s', :'ws_s'),
    'jobs_active_dedup_uq');
SELECT t.expect_error('running без fencing token',
    $$INSERT INTO jobs (id, kind, dedup_key, status) VALUES (gen_random_uuid(), 'process_document', 'process:x', 'running')$$,
    'jobs_lease_consistent');
