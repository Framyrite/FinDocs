-- Откат 0003_chats. ВНИМАНИЕ: удаляет историю чатов; на стенде с пользователями — только с бэкапом.
SET ROLE findocs_owner;
SET search_path = findocs, public;
DROP TRIGGER workspace_members_delete_chats ON workspace_members;
DROP TABLE message_sources, message_context_documents, chat_messages, chats;
DROP FUNCTION IF EXISTS app_owns_message(uuid), app_owns_chat(uuid), trg_members_delete_chats(), trg_chats_deletion_journal(),
    trg_sources_provenance(), trg_context_provenance(), trg_messages_reply_order();
RESET ROLE;
