-- FinDocs MVP 2.0 — миграция 0004_embeddings (инкремент γ).
-- Реестр embedding-моделей и векторы чанков. Требует: 0001_core и расширение vector (00_bootstrap).
-- Статус: эталон для Alembic (стек согласован, решение №8). HNSW-индексы НЕ создаются: точный поиск в пределах scope (ARCH §8.2).

SET ROLE findocs_owner;
SET search_path = findocs, public;

DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector') THEN
        RAISE EXCEPTION 'extension vector is required (run 00_bootstrap.sql as superuser)';
    END IF;
END $$;

CREATE TABLE embedding_models (
    id             smallint PRIMARY KEY,
    name           text NOT NULL,                 -- 'intfloat/multilingual-e5-small'
    revision       text NOT NULL,                 -- commit/тег; файлы проверяются по SHA-256 при установке
    provider       text NOT NULL CHECK (provider IN ('sentence_transformers', 'ollama', 'mock')),
    -- Белый список размерностей: SQL поиска выбирается из фиксированного набора, не строится из данных
    dimensions     smallint NOT NULL CHECK (dimensions IN (384, 768, 1024)),
    distance       text NOT NULL DEFAULT 'cosine' CHECK (distance = 'cosine'),
    query_prefix   text NOT NULL DEFAULT '',
    passage_prefix text NOT NULL DEFAULT '',
    -- candidate → building (бэкфилл) → active (ровно одна) → retired
    status         text NOT NULL DEFAULT 'candidate' CHECK (status IN ('candidate', 'building', 'active', 'retired')),
    activated_at   timestamptz,
    created_at     timestamptz NOT NULL DEFAULT now(),
    UNIQUE (name, revision)
);
CREATE UNIQUE INDEX embedding_models_one_active_uq   ON embedding_models ((true)) WHERE status = 'active';
CREATE UNIQUE INDEX embedding_models_one_building_uq ON embedding_models ((true)) WHERE status = 'building';

CREATE TABLE chunk_embeddings (
    workspace_id uuid NOT NULL,
    document_id  uuid NOT NULL,
    run_id       uuid NOT NULL,
    chunk_id     uuid NOT NULL,
    model_id     smallint NOT NULL REFERENCES embedding_models (id) ON DELETE RESTRICT,
    embedding    vector NOT NULL,
    created_at   timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (chunk_id, model_id),
    -- Вектор принадлежит реальному чанку того же пространства, документа и run
    CONSTRAINT chunk_embeddings_chunk_fk FOREIGN KEY (workspace_id, document_id, run_id, chunk_id)
        REFERENCES chunks (workspace_id, document_id, run_id, id) ON DELETE CASCADE
);
CREATE INDEX chunk_embeddings_scope_idx ON chunk_embeddings (model_id, run_id);

-- Размерность совпадает с моделью, вектор ненулевой (для косинуса). NaN/Inf pgvector не принимает сам.
CREATE FUNCTION trg_embeddings_valid() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = findocs, public, pg_catalog AS $$
DECLARE dims smallint;
BEGIN
    SELECT dimensions INTO dims FROM embedding_models WHERE id = NEW.model_id;
    IF vector_dims(NEW.embedding) <> dims THEN
        RAISE EXCEPTION 'embedding_dimension_mismatch' USING ERRCODE = '22023';
    END IF;
    IF vector_norm(NEW.embedding) = 0 THEN
        RAISE EXCEPTION 'embedding_zero_vector' USING ERRCODE = '22023';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER chunk_embeddings_valid BEFORE INSERT OR UPDATE ON chunk_embeddings
    FOR EACH ROW EXECUTE FUNCTION trg_embeddings_valid();

-- Переключение активной модели: только если покрыты ВСЕ чанки всех активных run.
-- Публикация run берёт FOR SHARE на строки моделей active/building, поэтому покрытие
-- не может измениться между проверкой и переключением.
CREATE FUNCTION activate_embedding_model(p_model smallint) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = findocs, pg_catalog AS $$
DECLARE missing bigint;
BEGIN
    PERFORM 1 FROM embedding_models WHERE status IN ('active', 'building') OR id = p_model FOR UPDATE;
    IF NOT EXISTS (SELECT 1 FROM embedding_models WHERE id = p_model AND status = 'building') THEN
        RAISE EXCEPTION 'model_not_building' USING ERRCODE = '22023';
    END IF;
    SELECT count(*) INTO missing
    FROM chunks c JOIN documents d ON d.active_run_id = c.run_id AND d.deleted_at IS NULL
    WHERE NOT EXISTS (SELECT 1 FROM chunk_embeddings e WHERE e.chunk_id = c.id AND e.model_id = p_model);
    IF missing > 0 THEN
        RAISE EXCEPTION 'model_coverage_incomplete' USING ERRCODE = '22023', DETAIL = missing::text;
    END IF;
    UPDATE embedding_models SET status = 'retired' WHERE status = 'active';
    UPDATE embedding_models SET status = 'active', activated_at = now() WHERE id = p_model;
END $$;
REVOKE ALL ON FUNCTION activate_embedding_model(smallint), trg_embeddings_valid() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION activate_embedding_model(smallint) TO findocs_worker;

ALTER TABLE chunk_embeddings ENABLE ROW LEVEL SECURITY;
CREATE POLICY e_select ON chunk_embeddings FOR SELECT TO findocs_app USING (app_is_member(workspace_id));

GRANT SELECT ON embedding_models, chunk_embeddings TO findocs_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON embedding_models, chunk_embeddings TO findocs_worker;

RESET ROLE;
