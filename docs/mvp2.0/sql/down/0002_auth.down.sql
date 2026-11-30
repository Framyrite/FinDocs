-- Откат 0002_auth. Удаляет сессии, токены и приглашения.
SET ROLE findocs_owner;
SET search_path = findocs, public;
DROP TABLE workspace_invitations, auth_throttle, one_time_tokens, auth_sessions;
DROP FUNCTION app_lookup_invitation(bytea), app_accept_invitation(bytea), trg_invitations_shared_only();
RESET ROLE;
