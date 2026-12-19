SET LOCAL search_path = findocs, public;
DROP FUNCTION activate_embedding_model(smallint);
REVOKE INSERT, UPDATE, DELETE ON embedding_models, chunk_embeddings FROM findocs_worker;

ALTER TABLE embedding_models
    DROP CONSTRAINT embedding_models_name_revision_key,
    ADD digest text NOT NULL CHECK (digest ~ '^[0-9a-f]{64}$'),
    ADD tokenizer_sha256 text NOT NULL CHECK (tokenizer_sha256 ~ '^[0-9a-f]{64}$'),
    ADD preprocessing_version text NOT NULL,
    ADD pooling text NOT NULL,
    ADD normalize boolean NOT NULL,
    ADD max_tokens integer NOT NULL CHECK (max_tokens > 0),
    ADD max_batch integer NOT NULL CHECK (max_batch > 0),
    ADD timeout_ms integer NOT NULL CHECK (timeout_ms > 0),
    ADD retired_at timestamptz,
    ADD UNIQUE (name, revision, digest);

GRANT INSERT (id,name,revision,digest,dimensions,provider,tokenizer_sha256,
    preprocessing_version,query_prefix,passage_prefix,pooling,normalize,max_tokens,
    max_batch,timeout_ms,distance) ON embedding_models TO findocs_worker;
GRANT INSERT ON chunk_embeddings TO findocs_worker;

CREATE TABLE embedding_registry (
    singleton boolean PRIMARY KEY CHECK (singleton),
    epoch bigint NOT NULL DEFAULT 0
);
INSERT INTO embedding_registry VALUES (true,0);
GRANT SELECT ON embedding_registry TO findocs_app, findocs_worker;

CREATE FUNCTION lock_registry() RETURNS bigint LANGUAGE sql SECURITY DEFINER
SET search_path = pg_catalog, findocs, pg_temp AS $$
    SELECT epoch FROM embedding_registry FOR SHARE
$$;

CREATE OR REPLACE FUNCTION trg_embeddings_valid() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, findocs, pg_temp AS $$
DECLARE m embedding_models%ROWTYPE;
BEGIN
    PERFORM lock_registry();
    SELECT * INTO STRICT m FROM embedding_models WHERE id = NEW.model_id;
    IF m.status NOT IN ('active','building') OR public.vector_dims(NEW.embedding) <> m.dimensions
       OR public.vector_norm(NEW.embedding) <= 0
       OR (m.normalize AND abs(public.vector_norm(NEW.embedding) - 1) > 0.001) THEN
        RAISE EXCEPTION 'invalid_embedding' USING ERRCODE = '22023';
    END IF;
    RETURN NEW;
END $$;

-- Also fence direct changes to the set of runs covered by activation.
CREATE FUNCTION check_run_coverage() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, findocs, pg_temp AS $$
BEGIN
    IF NEW.deleted_at IS NULL AND NEW.active_run_id IS NOT NULL THEN
        PERFORM lock_registry();
        IF EXISTS (
            SELECT FROM chunks c CROSS JOIN embedding_models m
            WHERE c.run_id = NEW.active_run_id AND m.status IN ('active','building')
            AND NOT EXISTS (SELECT FROM chunk_embeddings e
                WHERE e.chunk_id = c.id AND e.model_id = m.id)
        ) THEN
            RAISE EXCEPTION 'run_coverage_incomplete' USING ERRCODE = '23514';
        END IF;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER gamma_coverage BEFORE INSERT OR UPDATE OF active_run_id, deleted_at
ON documents FOR EACH ROW EXECUTE FUNCTION check_run_coverage();

CREATE FUNCTION transition_model(mid smallint, action text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, findocs, pg_temp AS $$
DECLARE state text;
BEGIN
    IF current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'registry_requires_read_committed';
    END IF;
    PERFORM FROM embedding_registry FOR UPDATE;
    SELECT status INTO STRICT state FROM embedding_models WHERE id = mid;
    IF action = 'start' AND state IN ('candidate','building') THEN
        IF state = 'candidate' THEN
            UPDATE embedding_models SET status = 'building' WHERE id = mid;
        END IF;
        INSERT INTO jobs(id,kind,dedup_key,workspace_id,document_id,payload)
        SELECT gen_random_uuid(),'embed_backfill','embed:' || mid || ':' || d.active_run_id,
            d.workspace_id,d.id,jsonb_build_object('model_id',mid,'run_id',d.active_run_id)
        FROM documents d WHERE d.deleted_at IS NULL AND EXISTS (
            SELECT FROM chunks c WHERE c.run_id=d.active_run_id
            AND NOT EXISTS (SELECT FROM chunk_embeddings e WHERE e.chunk_id=c.id AND e.model_id=mid)
        ) ON CONFLICT (dedup_key) WHERE status IN ('queued','running') DO NOTHING;
        IF state = 'building' THEN RETURN; END IF;
    ELSIF action = 'activate' AND state = 'building' THEN
        IF EXISTS (
            SELECT FROM documents d JOIN chunks c ON c.run_id=d.active_run_id
            WHERE d.deleted_at IS NULL AND NOT EXISTS (
                SELECT FROM chunk_embeddings e WHERE e.chunk_id=c.id AND e.model_id=mid)
        ) THEN
            RAISE EXCEPTION 'model_coverage_incomplete' USING ERRCODE = '22023';
        END IF;
        UPDATE embedding_models SET status='retired', retired_at=clock_timestamp()
            WHERE status='active';
        UPDATE embedding_models SET status='active', activated_at=clock_timestamp() WHERE id=mid;
    ELSIF action = 'cancel' AND state = 'building' THEN
        UPDATE embedding_models SET status='retired', retired_at=clock_timestamp() WHERE id=mid;
    ELSE
        RAISE EXCEPTION 'invalid_model_transition' USING ERRCODE = '22023';
    END IF;
    IF action IN ('cancel','activate') THEN
        UPDATE jobs SET status=CASE WHEN action='activate' AND NOT cancel_requested
                THEN 'succeeded' ELSE 'cancelled' END,
            cancel_requested=(cancel_requested OR action='cancel'), lease_token=NULL,
            lease_until=NULL, locked_by=NULL, finished_at=clock_timestamp(),updated_at=clock_timestamp()
        WHERE kind='embed_backfill' AND status IN ('queued','running')
            AND payload->>'model_id'=mid::text;
    END IF;
    UPDATE embedding_registry SET epoch=epoch+1;
END $$;

CREATE FUNCTION cleanup_retired(batch integer) RETURNS integer LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, findocs, pg_temp AS $$
DECLARE removed integer;
BEGIN
    IF batch IS NULL OR batch < 1 THEN RAISE EXCEPTION 'invalid_batch'; END IF;
    DELETE FROM chunk_embeddings WHERE (chunk_id,model_id) IN (
        SELECT e.chunk_id,e.model_id FROM chunk_embeddings e JOIN embedding_models m ON m.id=e.model_id
        WHERE m.status='retired' AND m.retired_at <= now()-interval '24 hours'
        ORDER BY e.model_id,e.chunk_id LIMIT batch FOR UPDATE OF e SKIP LOCKED
    );
    GET DIAGNOSTICS removed = ROW_COUNT;
    RETURN removed;
END $$;
REVOKE ALL ON FUNCTION lock_registry(), check_run_coverage(), transition_model(smallint,text),
    cleanup_retired(integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lock_registry(), transition_model(smallint,text),
    cleanup_retired(integer) TO findocs_worker;
