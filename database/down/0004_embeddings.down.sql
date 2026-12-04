-- Откат 0004_embeddings. Векторы пересчитываемы, данные пользователей не теряются.
SET ROLE findocs_owner;
SET search_path = findocs, public;
DROP TABLE chunk_embeddings;
DROP TABLE embedding_models;
DROP FUNCTION activate_embedding_model(smallint);
DROP FUNCTION trg_embeddings_valid();
RESET ROLE;
