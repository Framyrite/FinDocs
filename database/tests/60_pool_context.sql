-- Контекст RLS на переиспользуемом соединении пула (B-02): set_config(..., true) живёт только
-- до конца транзакции; следующая транзакция без установки контекста не видит данных (fail closed).
SET search_path = findocs, public;
SELECT t.mk_user('pool@example.com') AS p \gset
SELECT t.mk_doc(t.personal_ws(:'p')) AS pd \gset

-- Транзакция 1 на «соединении из пула»: контекст установлен
BEGIN;
SET LOCAL ROLE findocs_app;
SELECT set_config('findocs.user_id', :'p', true) \g /dev/null
SELECT count(*) AS seen_in_tx FROM documents WHERE id = :'pd' \gset
COMMIT;
SELECT t.expect_eq('в транзакции с контекстом документ виден', :'seen_in_tx', '1');

-- Транзакция 2 на том же соединении: контекст не устанавливался
BEGIN;
SET LOCAL ROLE findocs_app;
SELECT count(*) AS seen_after FROM documents \gset
SELECT coalesce(current_setting('findocs.user_id', true), '') AS ctx_after \gset
COMMIT;
SELECT t.expect_eq('следующая транзакция без контекста ничего не видит', :'seen_after', '0');
SELECT t.expect_eq('локальный контекст сброшен', :'ctx_after', '');

-- Ошибочная установка на уровне сессии (is_local=false) «протекает» — поэтому пул обязан
-- выполнять RESET findocs.user_id при возврате соединения (событие checkin в SQLAlchemy).
SELECT set_config('findocs.user_id', :'p', false) \g /dev/null
RESET findocs.user_id;
BEGIN;
SET LOCAL ROLE findocs_app;
SELECT count(*) AS seen_after_reset FROM documents \gset
COMMIT;
SELECT t.expect_eq('после RESET при checkin данных не видно', :'seen_after_reset', '0');
