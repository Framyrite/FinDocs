-- Политика удаления (решения №1, №4, №5; доработки 4–5 ревью): editor удаляет только свои документы,
-- обход через папки и смену автора невозможен; обезличенный пользователь остаётся автором;
-- журнал удалений позволяет точно определить удаления после снимка БД.
SET search_path = findocs, public;

SELECT t.mk_user('own@example.com')  AS o \gset
SELECT t.mk_user('ed1@example.com')  AS e1 \gset
SELECT t.mk_user('ed2@example.com')  AS e2 \gset
SELECT t.mk_shared(:'o', 'Удаления') AS w \gset
SELECT t.add_member(:'w', :'e1', 'editor');
SELECT t.add_member(:'w', :'e2', 'editor');
SELECT t.mk_folder(:'w', NULL, 'Общая папка') AS f \gset
SELECT t.mk_doc(:'w', :'f', 'e1.txt', :'e1') AS doc_e1 \gset
SELECT t.mk_doc(:'w', NULL, 'e2.txt', :'e2') AS doc_e2 \gset
SELECT t.mk_doc(:'w', NULL, 'e2b.txt', :'e2') AS doc_e2b \gset

-- ---------- editor: только свои ----------
SELECT t.expect_ok_as('editor удаляет свой документ', :'e2',
    format($$UPDATE documents SET deleted_at = now(), folder_id = NULL WHERE id = %L$$, :'doc_e2'));
SELECT t.expect_error_as('editor не удаляет чужой документ', :'e2',
    format($$UPDATE documents SET deleted_at = now(), folder_id = NULL WHERE id = %L$$, :'doc_e1'), 'document_delete_forbidden');
SELECT t.expect_error_as('editor не присваивает себе чужой документ', :'e2',
    format($$UPDATE documents SET uploaded_by = %L WHERE id = %L$$, :'e2', :'doc_e1'), 'document_uploader_immutable');
SELECT t.expect_ok_as('editor переименовывает и перемещает чужой документ (разрешено решением №1)', :'e2',
    format($$UPDATE documents SET filename = 'переименован.txt', folder_id = NULL WHERE id = %L$$, :'doc_e1'));
SELECT t.expect_ok_as('editor возвращает документ в папку', :'e2',
    format($$UPDATE documents SET folder_id = %L WHERE id = %L$$, :'f', :'doc_e1'));
-- Обход через папки: удалить папку с чужим документом нельзя ни прямо, ни каскадом
SELECT t.expect_error_as('editor не удаляет папку с чужим документом', :'e2',
    format($$DELETE FROM folders WHERE id = %L$$, :'f'), 'documents_folder_same_ws|foreign key');
SELECT t.expect_ok_as('owner удаляет документ editor', :'o',
    format($$UPDATE documents SET deleted_at = now(), folder_id = NULL WHERE id = %L$$, :'doc_e1'));
SELECT t.expect_ok_as('пустую папку удалить можно', :'e2', format($$DELETE FROM folders WHERE id = %L$$, :'f'));
SELECT t.expect_error_as('восстановление удалённого документа запрещено', :'o',
    format($$UPDATE documents SET deleted_at = NULL WHERE id = %L$$, :'doc_e1'), 'document_undelete_forbidden|row-level security');

-- ---------- Удалённый аккаунт остаётся автором («Удалённый пользователь») ----------
SELECT t.expect_ok('обезличивание пользователя, на которого ссылаются документы и пространства',
    format($$UPDATE users SET status = 'deleted', deleted_at = now(), password_hash = '!', recovery_code_hash = NULL,
             email = 'deleted+' || id || '@invalid', display_name = 'Удалённый пользователь' WHERE id = %L$$, :'e2'));
SELECT t.expect_eq('ссылка на автора сохранена', (SELECT uploaded_by::text FROM documents WHERE id = :'doc_e2b'), :'e2');
SELECT t.expect_error('у удалённого пользователя не может быть кода восстановления',
    format($$UPDATE users SET recovery_code_hash = sha256('x') WHERE id = %L$$, :'e2'), 'users_deleted_unusable');
SELECT t.expect_ok_as('документ удалённого автора удаляет только owner', :'o',
    format($$UPDATE documents SET deleted_at = now() WHERE id = %L$$, :'doc_e2b'));

-- ---------- Журнал удалений и точка повторного применения ----------
INSERT INTO deletion_journal (entity_type, entity_id, workspace_id, action) VALUES ('document', :'doc_e2', :'w', 'soft_deleted');
-- Снимок «бэкапа» берётся здесь: всё, что зафиксировано до него, в снимке видно
SELECT pg_current_snapshot()::text AS snap \gset
INSERT INTO deletion_journal (entity_type, entity_id, workspace_id, action) VALUES ('document', :'doc_e1', :'w', 'soft_deleted');
SELECT t.expect_eq('повторно применяются только удаления, не видимые в снимке БД',
    (SELECT string_agg(entity_id::text, ',') FROM deletion_journal
     WHERE NOT pg_visible_in_snapshot(txid, :'snap'::pg_snapshot)), :'doc_e1');
SELECT t.expect_error_as('API не читает журнал удалений', :'o', 'SELECT * FROM deletion_journal', 'permission denied');
