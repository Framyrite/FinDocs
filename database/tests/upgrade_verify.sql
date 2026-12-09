\set ON_ERROR_STOP on
DO $$
BEGIN
 IF NOT EXISTS (
    SELECT 1 FROM public.migration_fixture f
    JOIN findocs.users owner ON owner.id = f.owner_id AND owner.email = 'migration-owner@example.test'
    JOIN findocs.users member ON member.id = f.member_id AND member.email = 'migration-member@example.test'
    JOIN findocs.workspaces w ON w.id = f.workspace_id AND w.name = 'migration workspace'
    JOIN findocs.workspace_members m ON m.workspace_id = w.id AND m.user_id = member.id AND m.role = 'editor'
    JOIN findocs.documents d ON d.id = f.document_id AND d.workspace_id = w.id AND d.filename = 'migration.txt' AND d.active_run_id = f.run_id
    JOIN findocs.processing_runs r ON r.id = f.run_id AND r.document_id = d.id
    JOIN findocs.document_blocks b ON b.run_id = r.id AND b.content = 'Migration content'
    JOIN findocs.chunks k ON k.block_id = b.id AND k.run_id = r.id
    JOIN findocs.chats c ON c.id = f.chat_id AND c.workspace_id = w.id AND c.owner_id = owner.id
    JOIN findocs.chat_messages a ON a.id = f.answer_id AND a.chat_id = c.id AND a.content = 'answer'
    JOIN findocs.message_sources s ON s.message_id = a.id AND s.document_id = d.id AND s.run_id = r.id AND s.chunk_id = k.id AND s.quote = 'Migration'
 ) THEN RAISE EXCEPTION 'migration fixture or relationships were not preserved'; END IF;
END $$;
