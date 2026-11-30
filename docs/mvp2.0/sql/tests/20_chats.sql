-- Проверки 0003_chats: связи сообщений, идемпотентность, одна генерация, fencing, происхождение источников.
-- Покрывает B-01 (reply_to, message_sources), B-06, B-07 (частично), B-09 (чаты при исключении).
SET search_path = findocs, public;

SELECT t.mk_user('dan@example.com')  AS dan \gset
SELECT t.mk_user('eve@example.com')  AS eve \gset
SELECT t.mk_shared(:'dan', 'Проект') AS ws \gset
SELECT t.add_member(:'ws', :'eve', 'editor');
SELECT t.mk_doc(:'ws', NULL, 'report.txt') AS d \gset
SELECT t.mk_run(:'d', 'В июле 2007 года ЕИБ выпустил облигации объёмом 600 миллионов евро.') AS r \gset
SELECT t.mk_doc(:'ws', NULL, 'other.txt') AS d2 \gset
SELECT t.mk_run(:'d2', 'Другой документ без нужных фактов.') AS r2 \gset
SELECT t.mk_chat(:'ws', :'dan') AS c1 \gset
SELECT t.mk_chat(:'ws', :'dan') AS c2 \gset
SELECT t.mk_exchange(:'c1', 'Когда ЕИБ выпустил облигации?') AS a1 \gset
SELECT id AS q1 FROM chat_messages WHERE chat_id = :'c1' AND role = 'user' \gset
-- Вопрос без ответа в чате c1 (для проверки ссылки из другого чата)
INSERT INTO chat_messages (id, workspace_id, chat_id, seq, role, content, client_message_id, request_fingerprint, scope, use_history)
VALUES ('66666666-6666-4666-8666-666666666666', :'ws', :'c1', 100, 'user', 'Открытый вопрос', gen_random_uuid(), sha256('o'), '{"type":"workspace"}', true);

-- ---------- Связи сообщений ----------
SELECT t.expect_error('ответ на сообщение другого чата (B-01)',
    format($$INSERT INTO chat_messages (id, workspace_id, chat_id, seq, role, content, reply_to_id, generation_status, answer_status)
             VALUES (gen_random_uuid(), %L, %L, 101, 'assistant', 'x', '66666666-6666-4666-8666-666666666666', 'completed', 'answered')$$, :'ws', :'c2'),
    'chat_messages_reply_fk');
SELECT t.expect_error('ответ на ответ ассистента',
    format($$INSERT INTO chat_messages (id, workspace_id, chat_id, seq, role, content, reply_to_id, generation_status, answer_status)
             VALUES (gen_random_uuid(), %L, %L, 3, 'assistant', 'x', %L, 'completed', 'answered')$$, :'ws', :'c1', :'a1'),
    'reply_order_invalid');
SELECT t.expect_error('второй ответ на тот же вопрос',
    format($$INSERT INTO chat_messages (id, workspace_id, chat_id, seq, role, content, reply_to_id, generation_status, answer_status)
             VALUES (gen_random_uuid(), %L, %L, 2, 'assistant', 'x', %L, 'completed', 'answered')$$, :'ws', :'c1', :'q1'),
    'chat_messages_seq_uq|chat_messages_one_reply_uq');
SELECT t.expect_error('дубль client_message_id в чате',
    format($$INSERT INTO chat_messages (id, workspace_id, chat_id, seq, role, content, client_message_id, request_fingerprint, scope, use_history)
             SELECT gen_random_uuid(), workspace_id, chat_id, 10, 'user', 'q', client_message_id, request_fingerprint, scope, true
             FROM chat_messages WHERE id = %L$$, :'q1'),
    'chat_messages_idem_uq');
SELECT t.expect_error('вопрос без fingerprint',
    format($$INSERT INTO chat_messages (id, workspace_id, chat_id, seq, role, content, client_message_id, scope, use_history)
             VALUES (gen_random_uuid(), %L, %L, 10, 'user', 'q', gen_random_uuid(), '{}', true)$$, :'ws', :'c1'),
    'chat_messages_user_fields');
SELECT t.expect_error('failed без кода ошибки',
    format($$UPDATE chat_messages SET generation_status = 'failed', answer_status = NULL WHERE id = %L$$, :'a1'),
    'chat_messages_generation_states');

-- ---------- Одна генерация на чат и fencing (B-06) ----------
SELECT gen_random_uuid() AS att1 \gset
SELECT t.expect_ok('T1: вопрос + pending-ответ с токеном попытки',
    format($$INSERT INTO chat_messages (id, workspace_id, chat_id, seq, role, content, client_message_id, request_fingerprint, scope, use_history)
             VALUES ('11111111-1111-4111-8111-111111111111', %L, %L, 3, 'user', 'А сумма?', '22222222-2222-4222-8222-222222222222', sha256('fp'), '{"type":"workspace"}', true);
             INSERT INTO chat_messages (id, workspace_id, chat_id, seq, role, content, reply_to_id, generation_status, generation_attempt, generation_started_at)
             VALUES ('33333333-3333-4333-8333-333333333333', %L, %L, 4, 'assistant', '', '11111111-1111-4111-8111-111111111111', 'pending', %L, now())$$,
           :'ws', :'c1', :'ws', :'c1', :'att1'));
SELECT t.expect_error('вторая параллельная генерация в том же чате',
    format($$INSERT INTO chat_messages (id, workspace_id, chat_id, seq, role, content, client_message_id, request_fingerprint, scope, use_history)
             VALUES ('44444444-4444-4444-8444-444444444444', %L, %L, 5, 'user', 'q', gen_random_uuid(), sha256('x'), '{}', true);
             INSERT INTO chat_messages (id, workspace_id, chat_id, seq, role, content, reply_to_id, generation_status, generation_attempt, generation_started_at)
             VALUES (gen_random_uuid(), %L, %L, 6, 'assistant', '', '44444444-4444-4444-8444-444444444444', 'pending', gen_random_uuid(), now())$$,
           :'ws', :'c1', :'ws', :'c1'),
    'chat_messages_one_pending_uq');
-- Sweeper признал попытку зависшей; затем клиент повторил → новая попытка att2
SELECT gen_random_uuid() AS att2 \gset
SELECT t.expect_ok('sweeper: pending → failed', $$UPDATE chat_messages SET generation_status = 'failed', generation_attempt = NULL,
    error_code = 'generation_interrupted' WHERE id = '33333333-3333-4333-8333-333333333333'$$);
SELECT t.expect_ok('retry: новая попытка того же ответа',
    format($$UPDATE chat_messages SET generation_status = 'pending', generation_attempt = %L, generation_started_at = now(), error_code = NULL
             WHERE id = '33333333-3333-4333-8333-333333333333' AND generation_status = 'failed'$$, :'att2'));
-- Запоздавшая первая попытка пытается сохранить результат: условие по токену не выполняется
SELECT t.expect_eq('T2 устаревшей попытки не изменяет строку',
    t.affected(format($$UPDATE chat_messages SET generation_status = 'completed', generation_attempt = NULL, answer_status = 'answered', content = 'stale'
                WHERE id = '33333333-3333-4333-8333-333333333333' AND generation_attempt = %L AND generation_status = 'pending'$$, :'att1')), '0');
SELECT t.expect_eq('T2 актуальной попытки сохраняет результат',
    t.affected(format($$UPDATE chat_messages SET generation_status = 'completed', generation_attempt = NULL, answer_status = 'answered', content = 'fresh'
                WHERE id = '33333333-3333-4333-8333-333333333333' AND generation_attempt = %L AND generation_status = 'pending'$$, :'att2')), '1');

-- ---------- Контекст и источники (B-01, B-07) ----------
SELECT t.expect_error('контекст: run другого документа',
    format($$INSERT INTO message_context_documents VALUES (%L, %L, %L, %L)$$, :'ws', :'a1', :'d', :'r2'),
    'context_provenance_invalid');
SELECT t.expect_error('контекст: к вопросу пользователя',
    format($$INSERT INTO message_context_documents VALUES (%L, %L, %L, %L)$$, :'ws', :'q1', :'d', :'r'),
    'context_provenance_invalid');
SELECT t.expect_ok('контекст ответа: документ d',
    format($$INSERT INTO message_context_documents VALUES (%L, %L, %L, %L)$$, :'ws', :'a1', :'d', :'r'));

SELECT t.expect_error('источник из документа вне контекста ответа',
    format($$INSERT INTO message_sources (id, workspace_id, message_id, position, document_id, run_id, block_id, chunk_id, filename_snapshot, format, quote, start_char, end_char, anchor, retriever)
             VALUES (gen_random_uuid(), %L, %L, 0, %L, %L, %L, %L, 'other.txt', 'txt', 'Другой', 0, 6, '{"kind":"txt"}', 'lexical')$$,
           :'ws', :'a1', :'d2', :'r2', t.block_of(:'r2'), t.chunk_of(:'r2')),
    'source_provenance_invalid');
SELECT t.expect_error('цитата не совпадает с текстом блока',
    format($$INSERT INTO message_sources (id, workspace_id, message_id, position, document_id, run_id, block_id, chunk_id, filename_snapshot, format, quote, start_char, end_char, anchor, retriever)
             VALUES (gen_random_uuid(), %L, %L, 0, %L, %L, %L, %L, 'report.txt', 'txt', 'В августе 2007', 0, 14, '{"kind":"txt"}', 'lexical')$$,
           :'ws', :'a1', :'d', :'r', t.block_of(:'r'), t.chunk_of(:'r')),
    'source_provenance_invalid');
SELECT t.expect_error('чанк другого документа при верном блоке',
    format($$INSERT INTO message_sources (id, workspace_id, message_id, position, document_id, run_id, block_id, chunk_id, filename_snapshot, format, quote, start_char, end_char, anchor, retriever)
             VALUES (gen_random_uuid(), %L, %L, 0, %L, %L, %L, %L, 'report.txt', 'txt', 'В июле 2007', 0, 11, '{"kind":"txt"}', 'lexical')$$,
           :'ws', :'a1', :'d', :'r', t.block_of(:'r'), t.chunk_of(:'r2')),
    'source_provenance_invalid');
SELECT t.expect_ok('корректный источник',
    format($$INSERT INTO message_sources (id, workspace_id, message_id, position, document_id, run_id, block_id, chunk_id, filename_snapshot, format, quote, start_char, end_char, anchor, retriever)
             VALUES ('55555555-5555-4555-8555-555555555555', %L, %L, 0, %L, %L, %L, %L, 'report.txt', 'txt', 'В июле 2007 года ЕИБ', 0, 20, '{"kind":"txt"}', 'lexical')$$,
           :'ws', :'a1', :'d', :'r', t.block_of(:'r'), t.chunk_of(:'r')));
SELECT t.expect_error('происхождение источника неизменяемо',
    format($$UPDATE message_sources SET document_id = %L WHERE id = '55555555-5555-4555-8555-555555555555'$$, :'d2'), 'source_immutable');
SELECT t.expect_error('цитату нельзя заменить на другой текст',
    $$UPDATE message_sources SET quote = 'подмена' WHERE id = '55555555-5555-4555-8555-555555555555'$$, 'source_immutable');

-- Удаление документа: снимок переживает purge, цитата и текст ответа редактируются
SELECT t.expect_ok('soft delete документа', format($$UPDATE documents SET deleted_at = now() WHERE id = %L$$, :'d'));
SELECT t.expect_error('источник из уже удалённого документа',
    format($$INSERT INTO message_sources (id, workspace_id, message_id, position, document_id, run_id, block_id, chunk_id, filename_snapshot, format, quote, start_char, end_char, anchor, retriever)
             VALUES (gen_random_uuid(), %L, %L, 1, %L, %L, %L, %L, 'report.txt', 'txt', 'В июле', 0, 6, '{"kind":"txt"}', 'lexical')$$,
           :'ws', :'a1', :'d', :'r', t.block_of(:'r'), t.chunk_of(:'r')),
    'source_provenance_invalid');
SELECT t.expect_ok('purge: редактирование ответов с этим документом в контексте и удаление документа',
    format($$UPDATE message_sources SET quote = '', redacted_at = now() WHERE document_id = %L;
             UPDATE chat_messages SET content = '', content_redacted_at = now()
               WHERE id IN (SELECT message_id FROM message_context_documents WHERE document_id = %L);
             UPDATE workspace_usage SET document_count = document_count WHERE workspace_id = %L;
             DELETE FROM documents WHERE id = %L;
             UPDATE blob_objects SET state = 'deleting', not_before = now() + interval '1 day'
               WHERE storage_key LIKE 'ws/%%/doc/' || %L || '/%%'$$, :'d', :'d', :'ws', :'d', :'d'));
SELECT t.expect_eq('снимок источника сохранён, цитата стёрта',
    (SELECT count(*) || '/' || max(quote) || '/' || bool_and(redacted_at IS NOT NULL) FROM message_sources WHERE id = '55555555-5555-4555-8555-555555555555'), '1//true');
SELECT t.expect_eq('текст ответа отредактирован', (SELECT content || '/' || (content_redacted_at IS NOT NULL) FROM chat_messages WHERE id = :'a1'), '/true');

-- ---------- Исключение участника удаляет его чаты атомарно (B-07 п.5, B-09) ----------
SELECT t.mk_chat(:'ws', :'eve') AS ce \gset
SELECT t.mk_exchange(:'ce', 'Вопрос Евы') AS ae \gset
SELECT t.expect_ok('исключение участника', format($$DELETE FROM workspace_members WHERE workspace_id = %L AND user_id = %L$$, :'ws', :'eve'));
SELECT t.expect_eq('чаты исключённого удалены', (SELECT count(*)::text FROM chats WHERE owner_id = :'eve' AND workspace_id = :'ws'), '0');
SELECT t.expect_ok('повторное вступление', format($$SELECT t.add_member(%L, %L, 'viewer')$$, :'ws', :'eve'));
SELECT t.expect_eq('после повторного вступления старых чатов нет', (SELECT count(*)::text FROM chats WHERE owner_id = :'eve'), '0');
