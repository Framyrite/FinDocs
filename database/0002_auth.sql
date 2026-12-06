-- FinDocs MVP 2.0 — миграция 0002_auth (инкремент α).
-- Сессии, одноразовые токены сброса пароля, throttle, приглашения в пространства.
-- Требует: 0001_core. Статус: эталон для Alembic (стек согласован, решение №8).

SET ROLE findocs_owner;
SET search_path = findocs, public;

CREATE TABLE auth_sessions (
    id              uuid PRIMARY KEY,
    user_id         uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    token_hash      bytea NOT NULL UNIQUE CHECK (octet_length(token_hash) = 32),  -- SHA-256(256-битный токен)
    csrf_token_hash bytea NOT NULL CHECK (octet_length(csrf_token_hash) = 32),
    created_at      timestamptz NOT NULL DEFAULT now(),
    last_seen_at    timestamptz NOT NULL DEFAULT now(),
    idle_expires_at timestamptz NOT NULL,
    expires_at      timestamptz NOT NULL,
    revoked_at      timestamptz,
    revoke_reason   text CHECK (revoke_reason IN ('logout', 'logout_all', 'password_changed', 'password_reset',
                                                  'admin', 'user_disabled', 'user_deleted')),
    user_agent      text CHECK (char_length(user_agent) <= 256),
    ip_prefix       inet,
    CONSTRAINT auth_sessions_revoked_consistent CHECK ((revoked_at IS NULL) = (revoke_reason IS NULL))
);
CREATE INDEX auth_sessions_user_active_idx ON auth_sessions (user_id) WHERE revoked_at IS NULL;
CREATE INDEX auth_sessions_expires_idx ON auth_sessions (expires_at);

-- Одноразовые токены. Выпуск нового токена той же цели отзывает предыдущие неиспользованные.
CREATE TABLE one_time_tokens (
    id          uuid PRIMARY KEY,
    user_id     uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    purpose     text NOT NULL CHECK (purpose IN ('password_reset')),   -- расширяемо: подтверждение email после подключения SMTP
    token_hash  bytea NOT NULL UNIQUE CHECK (octet_length(token_hash) = 32),
    issued_via  text NOT NULL CHECK (issued_via IN ('admin_cli', 'email')),
    issued_by   text NOT NULL,                       -- оператор CLI или 'system'
    created_at  timestamptz NOT NULL DEFAULT now(),
    expires_at  timestamptz NOT NULL,
    consumed_at timestamptz,
    revoked_at  timestamptz
);
CREATE UNIQUE INDEX one_time_tokens_one_live_uq ON one_time_tokens (user_id, purpose)
    WHERE consumed_at IS NULL AND revoked_at IS NULL;

-- Счётчики попыток. Ключи: 'login:pair:<sha256(email)>:<ip_prefix>', 'login:email:<sha256(email)>',
-- 'register:ip:<ip_prefix>', 'token:ip:<ip_prefix>'. Обновление — одним атомарным UPSERT (ARCH §6.3).
CREATE TABLE auth_throttle (
    key          text PRIMARY KEY CHECK (char_length(key) <= 200),
    window_start timestamptz NOT NULL,
    attempts     integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    locked_until timestamptz
);

-- Приглашение в общее пространство: одноразовая ссылка с токеном (в URL-фрагменте, не в пути).
CREATE TABLE workspace_invitations (
    id           uuid PRIMARY KEY,
    workspace_id uuid NOT NULL REFERENCES workspaces (id) ON DELETE CASCADE,
    token_hash   bytea NOT NULL UNIQUE CHECK (octet_length(token_hash) = 32),
    role         text NOT NULL CHECK (role IN ('editor', 'viewer')),
    invited_by   uuid REFERENCES users (id) ON DELETE RESTRICT,
    status       text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'accepted', 'revoked', 'expired')),
    accepted_by  uuid REFERENCES users (id) ON DELETE RESTRICT,
    created_at   timestamptz NOT NULL DEFAULT now(),
    expires_at   timestamptz NOT NULL,
    responded_at timestamptz,
    CONSTRAINT invitations_accept_consistent CHECK ((status = 'accepted') = (accepted_by IS NOT NULL))
);
CREATE INDEX workspace_invitations_ws_idx ON workspace_invitations (workspace_id) WHERE status = 'pending';

CREATE FUNCTION trg_invitations_shared_only() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = findocs, pg_catalog AS $$
BEGIN
    IF (SELECT kind FROM workspaces WHERE id = NEW.workspace_id) <> 'shared' THEN
        RAISE EXCEPTION 'personal_workspace' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER workspace_invitations_shared_only BEFORE INSERT ON workspace_invitations
    FOR EACH ROW EXECUTE FUNCTION trg_invitations_shared_only();

-- Принятие приглашения: атомарно потребляет токен и создаёт членство.
-- Роль берётся из приглашения, не из запроса. Возвращает workspace_id.
CREATE FUNCTION app_accept_invitation(p_token_hash bytea) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = findocs, pg_catalog AS $$
DECLARE
    me  uuid := app_current_user_id();
    inv workspace_invitations%ROWTYPE;
BEGIN
    IF me IS NULL OR NOT EXISTS (SELECT 1 FROM users WHERE id = me AND status = 'active') THEN
        RAISE EXCEPTION 'unauthenticated' USING ERRCODE = '42501';
    END IF;
    SELECT i.* INTO inv FROM workspace_invitations i
    JOIN workspaces w ON w.id = i.workspace_id
    WHERE i.token_hash = p_token_hash AND i.status = 'pending' AND i.expires_at > now()
      AND w.status = 'active' AND w.kind = 'shared'
    FOR UPDATE OF i;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'invitation_not_found' USING ERRCODE = 'P0002';
    END IF;
    IF EXISTS (SELECT 1 FROM workspace_members WHERE workspace_id = inv.workspace_id AND user_id = me) THEN
        RAISE EXCEPTION 'already_member' USING ERRCODE = '23505';
    END IF;
    INSERT INTO workspace_members (workspace_id, user_id, role, added_by)
    VALUES (inv.workspace_id, me, inv.role, inv.invited_by);
    UPDATE workspace_invitations SET status = 'accepted', accepted_by = me, responded_at = now() WHERE id = inv.id;
    RETURN inv.workspace_id;
END $$;

REVOKE ALL ON FUNCTION app_accept_invitation(bytea), trg_invitations_shared_only() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app_accept_invitation(bytea) TO findocs_app;

ALTER TABLE workspace_invitations ENABLE ROW LEVEL SECURITY;
-- Видят и создают/отзывают только владельцы. Приглашённый пользователь (ещё не участник)
-- получает минимальные данные через app_lookup_invitation и принимает через app_accept_invitation.
CREATE POLICY inv_owner ON workspace_invitations FOR ALL TO findocs_app
    USING (app_is_owner(workspace_id)) WITH CHECK (app_is_owner(workspace_id));

-- Предпросмотр приглашения по токену без членства: только минимальные поля
CREATE FUNCTION app_lookup_invitation(p_token_hash bytea)
RETURNS TABLE (workspace_name text, role text, expires_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = findocs, pg_catalog AS $$
    SELECT w.name, i.role, i.expires_at
    FROM workspace_invitations i JOIN workspaces w ON w.id = i.workspace_id
    WHERE i.token_hash = p_token_hash AND i.status = 'pending' AND i.expires_at > now()
      AND w.status = 'active' AND w.kind = 'shared' AND app_current_user_id() IS NOT NULL
$$;
REVOKE ALL ON FUNCTION app_lookup_invitation(bytea) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app_lookup_invitation(bytea) TO findocs_app;

-- auth-таблицы без RLS: поиск сессии/токена выполняется до установления пользователя.
GRANT SELECT, INSERT, UPDATE, DELETE ON auth_sessions, one_time_tokens, auth_throttle TO findocs_app;
GRANT SELECT, INSERT, UPDATE         ON workspace_invitations TO findocs_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON auth_sessions, one_time_tokens, auth_throttle, workspace_invitations TO findocs_worker;

RESET ROLE;
