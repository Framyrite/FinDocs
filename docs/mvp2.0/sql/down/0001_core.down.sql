-- Откат 0001_core (только пустое/тестовое окружение). Роли, схема и расширения — в 00_bootstrap, не откатываются.
SET ROLE findocs_owner;
SET search_path = findocs, public;
DROP TABLE deletion_journal, audit_events, jobs, chunks, document_blocks, processing_runs, documents,
           maintenance_flags, blob_objects, folders, workspace_members, workspace_usage, workspaces, users CASCADE;
DROP FUNCTION app_transfer_ownership(uuid, uuid), app_can_bootstrap(uuid), app_is_owner(uuid),
    app_can_write(uuid), app_is_member(uuid),
    trg_runs_active_not_superseded(), trg_documents_delete_guard(), trg_documents_active_run_valid(), trg_runs_complete(),
    trg_chunks_within_block(), trg_folders_depth_consistent(), trg_folders_tree_guard(),
    trg_workspaces_personal_lifecycle(), trg_users_personal_required(), trg_members_personal_guard(),
    trg_workspaces_owner_required(), trg_members_owner_required(), assert_workspace_has_owner(uuid),
    app_current_user_id(), fts_or_query(text);
RESET ROLE;
