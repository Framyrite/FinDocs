-- Проверки 0004_embeddings: принадлежность векторов, размерность, переключение модели (B-01, B-04, T-09).
SET search_path = findocs, public;

SELECT t.mk_user('fay@example.com') AS fay \gset
SELECT t.mk_user('gil@example.com') AS gil \gset
SELECT t.personal_ws(:'fay') AS wf \gset
SELECT t.personal_ws(:'gil') AS wg \gset
SELECT t.mk_doc(:'wf') AS df \gset
SELECT t.mk_run(:'df', 'Зелёные облигации снижают стоимость заимствования') AS rf \gset
SELECT t.mk_doc(:'wg') AS dg \gset
SELECT t.mk_run(:'dg', 'Посторонний документ') AS rg \gset

INSERT INTO embedding_models (id, name, revision, provider, dimensions, query_prefix, passage_prefix, status)
VALUES (1, 'intfloat/multilingual-e5-small', 'test', 'mock', 384, 'query: ', 'passage: ', 'active'),
       (2, 'BAAI/bge-m3', 'test', 'mock', 1024, '', '', 'building');

-- Детерминированный тестовый вектор заданной размерности
CREATE FUNCTION t.vec(dims int, seed int) RETURNS vector LANGUAGE sql IMMUTABLE AS $$
    SELECT array_agg(((i * seed) % 7 + 1)::real ORDER BY i)::vector FROM generate_series(1, dims) i
$$;

SELECT t.expect_ok('вектор активной модели',
    format($$INSERT INTO chunk_embeddings VALUES (%L, %L, %L, %L, 1, t.vec(384, 3))$$, :'wf', :'df', :'rf', t.chunk_of(:'rf')));
SELECT t.expect_error('вектор с workspace_id чужого пространства (B-01)',
    format($$INSERT INTO chunk_embeddings VALUES (%L, %L, %L, %L, 2, t.vec(1024, 3))$$, :'wg', :'df', :'rf', t.chunk_of(:'rf')),
    'chunk_embeddings_chunk_fk');
SELECT t.expect_error('вектор с document_id другого документа',
    format($$INSERT INTO chunk_embeddings VALUES (%L, %L, %L, %L, 2, t.vec(1024, 3))$$, :'wf', :'dg', :'rf', t.chunk_of(:'rf')),
    'chunk_embeddings_chunk_fk');
SELECT t.expect_error('размерность не совпадает с моделью (T-09)',
    format($$INSERT INTO chunk_embeddings VALUES (%L, %L, %L, %L, 2, t.vec(384, 3))$$, :'wf', :'df', :'rf', t.chunk_of(:'rf')),
    'embedding_dimension_mismatch');
SELECT t.expect_error('нулевой вектор',
    format($$INSERT INTO chunk_embeddings VALUES (%L, %L, %L, %L, 2, array_fill(0::real, ARRAY[1024])::vector)$$, :'wf', :'df', :'rf', t.chunk_of(:'rf')),
    'embedding_zero_vector');
SELECT t.expect_error('NaN в векторе', $$SELECT '[NaN,1,2]'::vector$$, 'NaN not allowed');
SELECT t.expect_error('неподдерживаемая размерность модели',
    $$INSERT INTO embedding_models (id, name, revision, provider, dimensions) VALUES (3, 'x', 'r', 'mock', 512)$$, 'embedding_models_dimensions_check');
SELECT t.expect_error('вторая активная модель',
    $$INSERT INTO embedding_models (id, name, revision, provider, dimensions, status) VALUES (3, 'x', 'r', 'mock', 768, 'active')$$, 'embedding_models_one_active_uq');

-- Переключение: покрытие должно быть полным по всем активным run
SELECT t.expect_ok('бэкфилл модели 2: только документ fay',
    format($$INSERT INTO chunk_embeddings VALUES (%L, %L, %L, %L, 2, t.vec(1024, 5))$$, :'wf', :'df', :'rf', t.chunk_of(:'rf')));
SELECT t.expect_error('активация при неполном покрытии', $$SELECT activate_embedding_model(2::smallint)$$, 'model_coverage_incomplete');
SELECT t.expect_ok('бэкфилл модели 2: все оставшиеся чанки активных run (как задачи embed_backfill)',
    $$INSERT INTO chunk_embeddings (workspace_id, document_id, run_id, chunk_id, model_id, embedding)
      SELECT c.workspace_id, c.document_id, c.run_id, c.id, 2, t.vec(1024, 2)
      FROM chunks c JOIN documents d ON d.active_run_id = c.run_id AND d.deleted_at IS NULL
      WHERE NOT EXISTS (SELECT 1 FROM chunk_embeddings e WHERE e.chunk_id = c.id AND e.model_id = 2)$$);
SELECT t.expect_ok('активация при полном покрытии', $$SELECT activate_embedding_model(2::smallint)$$);
SELECT t.expect_eq('статусы моделей', (SELECT string_agg(id || ':' || status, ',' ORDER BY id) FROM embedding_models), '1:retired,2:active');

-- Векторный запрос: размерность из белого списка, фильтр по scope и модели
SELECT t.expect_eq('точный векторный поиск в пределах scope возвращает только документ из scope',
    (WITH scope AS (SELECT * FROM unnest(ARRAY[:'df']::uuid[], ARRAY[:'rf']::uuid[]) AS s(document_id, run_id))
     SELECT string_agg(e.document_id::text, ',')
     FROM chunk_embeddings e JOIN scope s ON s.document_id = e.document_id AND s.run_id = e.run_id
     WHERE e.model_id = 2 AND e.workspace_id = :'wf'),
    :'df');
SELECT t.expect_ok('оператор косинусного расстояния для 1024',
    format($$SELECT e.chunk_id, 1 - (e.embedding::vector(1024) <=> %L::vector(1024)) AS score
             FROM chunk_embeddings e WHERE e.model_id = 2 ORDER BY e.embedding::vector(1024) <=> %L::vector(1024), e.chunk_id LIMIT 30$$,
           t.vec(1024, 5)::text, t.vec(1024, 5)::text));
