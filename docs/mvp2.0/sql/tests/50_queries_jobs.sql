-- Эталонные запросы сервисов и их проверки: очередь с fencing (B-05), квоты (B-10), токены и throttle (B-03),
-- FTS (T-09), пул соединений и контекст RLS (B-02).
SET search_path = findocs, public;

SELECT t.mk_user('hal@example.com') AS h \gset
SELECT t.personal_ws(:'h') AS wh \gset
SELECT t.mk_doc(:'wh') AS dh \gset
INSERT INTO jobs (id, kind, dedup_key, workspace_id, document_id)
VALUES ('77777777-7777-4777-8777-777777777777', 'process_document', 'process:' || :'dh', :'wh', :'dh');
-- Изоляция теста: задачи из предыдущих файлов не должны попасть под захват
UPDATE jobs SET status = 'cancelled', finished_at = now() WHERE status = 'queued' AND id <> '77777777-7777-4777-8777-777777777777';

-- ---------- Очередь: захват, heartbeat, аренда, fencing ----------
-- Захват (worker A)
WITH x AS (
    UPDATE jobs SET status = 'running', attempts = attempts + 1, lease_token = gen_random_uuid(),
                    lease_until = now() + interval '10 minutes', locked_by = 'worker-a', updated_at = now()
    WHERE id = (SELECT id FROM jobs WHERE status = 'queued' AND run_after <= now()
                ORDER BY run_after, id FOR UPDATE SKIP LOCKED LIMIT 1)
    RETURNING lease_token)
SELECT lease_token AS tok_a FROM x \gset
SELECT t.expect_eq('heartbeat действующей попытки',
    t.affected(format($$UPDATE jobs SET lease_until = now() + interval '10 minutes' WHERE id = '77777777-7777-4777-8777-777777777777'
                       AND lease_token = %L AND status = 'running'$$, :'tok_a')), '1');
-- Аренда истекла; reaper возвращает задачу в очередь с backoff
UPDATE jobs SET lease_until = now() - interval '1 second' WHERE id = '77777777-7777-4777-8777-777777777777';
SELECT t.expect_eq('reaper возвращает просроченную задачу',
    t.affected($$UPDATE jobs SET status = CASE WHEN attempts >= max_attempts THEN 'failed' ELSE 'queued' END,
                    lease_token = NULL, lease_until = NULL, locked_by = NULL,
                    run_after = now() + (interval '30 seconds' * power(4, attempts - 1)),
                    last_error_code = 'lease_expired', updated_at = now()
                 WHERE status = 'running' AND lease_until < now()$$), '1');
UPDATE jobs SET run_after = now() WHERE id = '77777777-7777-4777-8777-777777777777';
-- Захват (worker B)
WITH x AS (
    UPDATE jobs SET status = 'running', attempts = attempts + 1, lease_token = gen_random_uuid(),
                    lease_until = now() + interval '10 minutes', locked_by = 'worker-b', updated_at = now()
    WHERE id = (SELECT id FROM jobs WHERE status = 'queued' AND run_after <= now()
                ORDER BY run_after, id FOR UPDATE SKIP LOCKED LIMIT 1)
    RETURNING lease_token, attempts)
SELECT lease_token AS tok_b, attempts AS att_b FROM x \gset
SELECT t.expect_eq('вторая попытка получила номер 2', :'att_b', '2');
-- Публикация результата начинается с проверки владения попыткой (в той же транзакции)
SELECT t.expect_eq('устаревший worker A не проходит проверку владения',
    t.affected(format($$SELECT 1 FROM jobs WHERE id = '77777777-7777-4777-8777-777777777777' AND lease_token = %L
                       AND status = 'running' AND lease_until > now() FOR UPDATE$$, :'tok_a')), '0');
SELECT t.expect_eq('heartbeat устаревшего worker A не продлевает аренду',
    t.affected(format($$UPDATE jobs SET lease_until = now() + interval '10 minutes' WHERE id = '77777777-7777-4777-8777-777777777777'
                       AND lease_token = %L AND status = 'running'$$, :'tok_a')), '0');
SELECT t.expect_eq('актуальный worker B проходит проверку владения',
    t.affected(format($$SELECT 1 FROM jobs WHERE id = '77777777-7777-4777-8777-777777777777' AND lease_token = %L
                       AND status = 'running' AND lease_until > now() FOR UPDATE$$, :'tok_b')), '1');
SELECT t.expect_ok('публикация worker B: run + ready + job succeeded в одной транзакции',
    format($$SELECT t.mk_run(%L, 'Текст документа');
             UPDATE jobs SET status = 'succeeded', lease_token = NULL, lease_until = NULL, finished_at = now()
             WHERE id = '77777777-7777-4777-8777-777777777777' AND lease_token = %L$$, :'dh', :'tok_b'));
SELECT t.expect_eq('после успеха можно поставить новую задачу того же вида',
    t.affected(format($$INSERT INTO jobs (id, kind, dedup_key, workspace_id, document_id, payload)
                       VALUES (gen_random_uuid(), 'process_document', 'process:%s', %L, %L, '{"mode":"reprocess"}')$$, :'dh', :'wh', :'dh')), '1');

-- ---------- Квоты: атомарное резервирование (B-10) ----------
UPDATE workspace_usage SET document_count = 499, storage_bytes = 2147483000 WHERE workspace_id = :'wh';
SELECT t.expect_eq('резерв в пределах квоты',
    t.affected(format($$UPDATE workspace_usage SET document_count = document_count + 1, storage_bytes = storage_bytes + 600
                       WHERE workspace_id = %L AND document_count + 1 <= 500 AND storage_bytes + 600 <= 2147483648$$, :'wh')), '1');
SELECT t.expect_eq('резерв сверх квоты документов отклонён (0 строк → 409)',
    t.affected(format($$UPDATE workspace_usage SET document_count = document_count + 1, storage_bytes = storage_bytes + 1
                       WHERE workspace_id = %L AND document_count + 1 <= 500 AND storage_bytes + 1 <= 2147483648$$, :'wh')), '0');

-- ---------- Одноразовые токены (B-03 п.4) ----------
INSERT INTO one_time_tokens (id, user_id, purpose, token_hash, issued_via, issued_by, expires_at)
VALUES (gen_random_uuid(), :'h', 'password_reset', sha256('reset-1'), 'admin_cli', 'admin', now() + interval '30 minutes');
SELECT t.expect_error('второй живой токен той же цели без отзыва первого',
    format($$INSERT INTO one_time_tokens (id, user_id, purpose, token_hash, issued_via, issued_by, expires_at)
             VALUES (gen_random_uuid(), %L, 'password_reset', sha256('reset-2'), 'admin_cli', 'admin', now() + interval '30 minutes')$$, :'h'),
    'one_time_tokens_one_live_uq');
SELECT t.expect_ok('выпуск нового токена отзывает старый в той же транзакции',
    format($$UPDATE one_time_tokens SET revoked_at = now() WHERE user_id = %L AND purpose = 'password_reset' AND consumed_at IS NULL AND revoked_at IS NULL;
             INSERT INTO one_time_tokens (id, user_id, purpose, token_hash, issued_via, issued_by, expires_at)
             VALUES (gen_random_uuid(), %L, 'password_reset', sha256('reset-2'), 'admin_cli', 'admin', now() + interval '30 minutes')$$, :'h', :'h'));
SELECT t.expect_eq('отозванный токен не потребляется',
    t.affected($$UPDATE one_time_tokens SET consumed_at = now() WHERE token_hash = sha256('reset-1')
                 AND consumed_at IS NULL AND revoked_at IS NULL AND expires_at > now()$$), '0');
SELECT t.expect_eq('действующий токен потребляется один раз',
    t.affected($$UPDATE one_time_tokens SET consumed_at = now() WHERE token_hash = sha256('reset-2')
                 AND consumed_at IS NULL AND revoked_at IS NULL AND expires_at > now()$$), '1');
SELECT t.expect_eq('повторное потребление невозможно',
    t.affected($$UPDATE one_time_tokens SET consumed_at = now() WHERE token_hash = sha256('reset-2')
                 AND consumed_at IS NULL AND revoked_at IS NULL AND expires_at > now()$$), '0');

-- ---------- Throttle: атомарный UPSERT для пары email+IP (B-03 п.6) ----------
CREATE FUNCTION t.hit(k text) RETURNS text LANGUAGE sql SET search_path = findocs AS $$
    INSERT INTO auth_throttle AS a (key, window_start, attempts) VALUES (k, now(), 1)
    ON CONFLICT (key) DO UPDATE SET
        attempts     = CASE WHEN a.window_start < now() - interval '15 minutes' THEN 1 ELSE a.attempts + 1 END,
        window_start = CASE WHEN a.window_start < now() - interval '15 minutes' THEN now() ELSE a.window_start END,
        locked_until = CASE WHEN (CASE WHEN a.window_start < now() - interval '15 minutes' THEN 1 ELSE a.attempts + 1 END) >= 5
                            THEN now() + interval '15 minutes' ELSE a.locked_until END
    RETURNING attempts || ':' || (locked_until IS NOT NULL)
$$;
SELECT t.hit('login:pair:e1:10.0.0.0/24'), t.hit('login:pair:e1:10.0.0.0/24'), t.hit('login:pair:e1:10.0.0.0/24'), t.hit('login:pair:e1:10.0.0.0/24');
SELECT t.expect_eq('5-я неудача блокирует пару', t.hit('login:pair:e1:10.0.0.0/24'), '5:true');
SELECT t.expect_eq('другой IP-префикс не заблокирован', t.hit('login:pair:e1:10.0.1.0/24'), '1:false');

-- ---------- FTS: безопасное построение запроса (T-09) ----------
SELECT t.expect_eq('операторы tsquery в тексте не ломают запрос',
    (fts_or_query($$облигации & | ! :* ( ) '' \ ЕИБ$$) IS NOT NULL)::text, 'true');
SELECT t.expect_eq('морфология: «облигациях» находит «облигации»',
    (to_tsvector('russian', 'выпустил облигации') @@ fts_or_query('в каких облигациях'))::text, 'true');
SELECT t.expect_eq('только стоп-слова → NULL (FTS-ветка пропускается)', (fts_or_query('и в на') IS NULL)::text, 'true');

-- ---------- GC файлов уважает паузу на время бэкапа (B-10) ----------
INSERT INTO maintenance_flags (name, until, set_by) VALUES ('gc_paused', now() + interval '1 hour', 'backup');
SELECT t.expect_eq('при паузе GC ничего не выбирает',
    (SELECT count(*)::text FROM blob_objects b
     WHERE b.state IN ('pending', 'deleting') AND b.not_before < now()
       AND NOT EXISTS (SELECT 1 FROM maintenance_flags f WHERE f.name = 'gc_paused' AND f.until > now())), '0');
