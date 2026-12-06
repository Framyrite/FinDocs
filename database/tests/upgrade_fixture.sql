\set ON_ERROR_STOP on
\ir 00_harness.sql
SET search_path = findocs, public;
SELECT t.mk_user('migration-owner@example.test') AS owner \gset
SELECT t.mk_user('migration-member@example.test') AS member \gset
SELECT t.mk_shared(:'owner', 'migration workspace') AS ws \gset
SELECT t.add_member(:'ws', :'member', 'editor');
SELECT t.mk_doc(:'ws', NULL, 'migration.txt') AS doc \gset
SELECT t.mk_run(:'doc', 'Migration content') AS run \gset
SELECT t.mk_chat(:'ws', :'owner') AS chat \gset
SELECT t.mk_exchange(:'chat', 'Migration question') AS answer \gset
INSERT INTO message_context_documents VALUES (:'ws', :'answer', :'doc', :'run');
INSERT INTO message_sources (id, workspace_id, message_id, position, document_id, run_id, block_id, chunk_id, filename_snapshot, format, quote, start_char, end_char, anchor, retriever)
VALUES (gen_random_uuid(), :'ws', :'answer', 0, :'doc', :'run', t.block_of(:'run'), t.chunk_of(:'run'), 'migration.txt', 'txt', 'Migration', 0, 9, '{"kind":"txt"}', 'lexical');
CREATE TABLE public.migration_fixture AS
SELECT :'owner'::uuid AS owner_id, :'member'::uuid AS member_id, :'ws'::uuid AS workspace_id,
       :'doc'::uuid AS document_id, :'run'::uuid AS run_id, :'chat'::uuid AS chat_id,
       :'answer'::uuid AS answer_id;
