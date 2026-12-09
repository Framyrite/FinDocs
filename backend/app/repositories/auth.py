from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Connection, Row
from sqlalchemy.exc import DBAPIError

from app.domain.auth import (
    AuthSessionRecord,
    CreatedUserWithWorkspace,
    OneTimeTokenRecord,
    RevokeReason,
    ThrottleState,
    TokenIssuedVia,
    TokenPurpose,
    UserRecord,
)
from app.domain.exceptions import NotFound, OwnershipTransferRequired
from app.repositories.errors import translate_db_error


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _to_bytes(val: Any) -> bytes | None:
    if val is None:
        return None
    return bytes(val)


def _row_to_user(row: Row[Any]) -> UserRecord:
    return UserRecord(
        id=row.id,
        email=str(row.email),
        password_hash=row.password_hash,
        password_changed_at=row.password_changed_at,
        recovery_code_hash=_to_bytes(row.recovery_code_hash),
        recovery_code_set_at=row.recovery_code_set_at,
        display_name=row.display_name,
        status=row.status,
        is_system=row.is_system,
        created_at=row.created_at,
        updated_at=row.updated_at,
        deleted_at=row.deleted_at,
    )


def _row_to_session(row: Row[Any]) -> AuthSessionRecord:
    return AuthSessionRecord(
        id=row.id,
        user_id=row.user_id,
        token_hash=bytes(row.token_hash),
        csrf_token_hash=bytes(row.csrf_token_hash),
        created_at=row.created_at,
        last_seen_at=row.last_seen_at,
        idle_expires_at=row.idle_expires_at,
        expires_at=row.expires_at,
        revoked_at=row.revoked_at,
        revoke_reason=row.revoke_reason,
        user_agent=row.user_agent,
        ip_prefix=str(row.ip_prefix) if row.ip_prefix is not None else None,
    )


def _row_to_token(row: Row[Any]) -> OneTimeTokenRecord:
    return OneTimeTokenRecord(
        id=row.id,
        user_id=row.user_id,
        purpose=row.purpose,
        token_hash=bytes(row.token_hash),
        issued_via=row.issued_via,
        issued_by=row.issued_by,
        created_at=row.created_at,
        expires_at=row.expires_at,
        consumed_at=row.consumed_at,
        revoked_at=row.revoked_at,
    )


class PgUserRepository:
    def __init__(self, conn: Connection) -> None:
        self._conn = conn

    def create_with_personal_workspace(
        self,
        *,
        user_id: UUID,
        workspace_id: UUID,
        email: str,
        password_hash: str,
        recovery_code_hash: bytes,
        display_name: str,
        workspace_name: str = "Личное пространство",
        now: datetime | None = None,
    ) -> CreatedUserWithWorkspace:
        ts = now or _utcnow()
        try:
            user_row = self._conn.execute(
                text(
                    """
                    INSERT INTO findocs.users (
                        id, email, password_hash, password_changed_at,
                        recovery_code_hash, recovery_code_set_at,
                        display_name, status, is_system, created_at, updated_at
                    ) VALUES (
                        :id, :email, :password_hash, :ts,
                        :recovery_code_hash, :ts,
                        :display_name, 'active', false, :ts, :ts
                    )
                    RETURNING *
                    """
                ),
                {
                    "id": user_id,
                    "email": email,
                    "password_hash": password_hash,
                    "recovery_code_hash": recovery_code_hash,
                    "display_name": display_name,
                    "ts": ts,
                },
            ).one()

            self._conn.execute(
                text("SELECT set_config('findocs.user_id', :uid, true)"),
                {"uid": str(user_id)},
            )

            self._conn.execute(
                text(
                    """
                    INSERT INTO findocs.workspaces (
                        id, name, kind, personal_owner_id, status,
                        created_by, created_at, updated_at, version
                    ) VALUES (
                        :ws_id, :ws_name, 'personal', :uid, 'active',
                        :uid, :ts, :ts, 1
                    )
                    """
                ),
                {"ws_id": workspace_id, "ws_name": workspace_name, "uid": user_id, "ts": ts},
            )

            self._conn.execute(
                text("INSERT INTO findocs.workspace_usage (workspace_id) VALUES (:ws_id)"),
                {"ws_id": workspace_id},
            )

            self._conn.execute(
                text(
                    """
                    INSERT INTO findocs.workspace_members (
                        workspace_id, user_id, role, added_by, created_at, updated_at
                    ) VALUES (:ws_id, :uid, 'owner', :uid, :ts, :ts)
                    """
                ),
                {"ws_id": workspace_id, "uid": user_id, "ts": ts},
            )
        except DBAPIError as exc:
            translate_db_error(exc)

        return CreatedUserWithWorkspace(
            user=_row_to_user(user_row),
            personal_workspace_id=workspace_id,
        )

    def get_by_id(self, user_id: UUID) -> UserRecord | None:
        try:
            row = self._conn.execute(
                text("SELECT * FROM findocs.users WHERE id = :id"),
                {"id": user_id},
            ).one_or_none()
        except DBAPIError as exc:
            translate_db_error(exc)
        return _row_to_user(row) if row is not None else None

    def get_by_email(self, email: str) -> UserRecord | None:
        try:
            row = self._conn.execute(
                text("SELECT * FROM findocs.users WHERE email = :email AND status <> 'deleted'"),
                {"email": email},
            ).one_or_none()
        except DBAPIError as exc:
            translate_db_error(exc)
        return _row_to_user(row) if row is not None else None

    def update_display_name(self, user_id: UUID, display_name: str) -> UserRecord:
        try:
            row = self._conn.execute(
                text(
                    """
                    UPDATE findocs.users
                    SET display_name = :display_name, updated_at = :ts
                    WHERE id = :id AND status <> 'deleted'
                    RETURNING *
                    """
                ),
                {"id": user_id, "display_name": display_name, "ts": _utcnow()},
            ).one_or_none()
        except DBAPIError as exc:
            translate_db_error(exc)
        if row is None:
            raise NotFound("user_not_found", "Пользователь не найден.")
        return _row_to_user(row)

    def update_password(self, user_id: UUID, password_hash: str) -> UserRecord:
        ts = _utcnow()
        try:
            row = self._conn.execute(
                text(
                    """
                    UPDATE findocs.users
                    SET password_hash = :password_hash,
                        password_changed_at = :ts,
                        updated_at = :ts
                    WHERE id = :id AND status <> 'deleted'
                    RETURNING *
                    """
                ),
                {"id": user_id, "password_hash": password_hash, "ts": ts},
            ).one_or_none()
        except DBAPIError as exc:
            translate_db_error(exc)
        if row is None:
            raise NotFound("user_not_found", "Пользователь не найден.")
        return _row_to_user(row)

    def set_recovery_code(self, user_id: UUID, recovery_code_hash: bytes) -> UserRecord:
        ts = _utcnow()
        try:
            row = self._conn.execute(
                text(
                    """
                    UPDATE findocs.users
                    SET recovery_code_hash = :rc_hash,
                        recovery_code_set_at = :ts,
                        updated_at = :ts
                    WHERE id = :id AND status <> 'deleted'
                    RETURNING *
                    """
                ),
                {"id": user_id, "rc_hash": recovery_code_hash, "ts": ts},
            ).one_or_none()
        except DBAPIError as exc:
            translate_db_error(exc)
        if row is None:
            raise NotFound("user_not_found", "Пользователь не найден.")
        return _row_to_user(row)

    def set_status(self, user_id: UUID, status: Literal["active", "disabled"]) -> UserRecord:
        ts = _utcnow()
        try:
            row = self._conn.execute(
                text(
                    """
                    UPDATE findocs.users
                    SET status = :status, updated_at = :ts
                    WHERE id = :id AND status <> 'deleted'
                    RETURNING *
                    """
                ),
                {"id": user_id, "status": status, "ts": ts},
            ).one_or_none()
        except DBAPIError as exc:
            translate_db_error(exc)
        if row is None:
            raise NotFound("user_not_found", "Пользователь не найден.")
        return _row_to_user(row)

    def delete_account(self, uow, user_id: UUID) -> None:
        params = {"user": user_id}
        owned = (
            self._conn.execute(
                text("""
                SELECT w.id FROM findocs.workspaces w
                JOIN findocs.workspace_members m ON m.workspace_id = w.id
                WHERE w.kind = 'shared' AND m.user_id = :user AND m.role = 'owner'
                ORDER BY w.id
            """),
                params,
            )
            .scalars()
            .all()
        )
        if owned:
            raise OwnershipTransferRequired(tuple(owned))

        personal = self._conn.execute(
            text("""
                SELECT id, version FROM findocs.workspaces
                WHERE kind = 'personal' AND personal_owner_id = :user AND status = 'active'
                FOR UPDATE
            """),
            params,
        ).one()
        params |= {"workspace": personal.id, "version": personal.version + 1}
        self._conn.execute(
            text("""
                WITH removed AS (
                    DELETE FROM findocs.workspace_members m
                    WHERE m.user_id = :user AND m.workspace_id <> :workspace
                      AND m.role <> 'owner'
                    RETURNING m.workspace_id
                )
                INSERT INTO findocs.deletion_journal (entity_type, entity_id, workspace_id, action)
                SELECT 'membership', :user, workspace_id, 'removed' FROM removed
            """),
            params,
        )
        self._conn.execute(
            text("DELETE FROM findocs.chats WHERE workspace_id = :workspace AND owner_id = :user"),
            params,
        )
        self._conn.execute(text("DELETE FROM findocs.auth_sessions WHERE user_id = :user"), params)
        self._conn.execute(
            text("DELETE FROM findocs.one_time_tokens WHERE user_id = :user"), params
        )
        uow.jobs.enqueue(
            uow,
            "purge_workspace",
            f"purge_ws:{personal.id}:{params['version']}",
            workspace_id=personal.id,
            document_id=None,
            payload={"version": params["version"]},
        )
        self.soft_delete(user_id)
        self._conn.execute(
            text("UPDATE findocs.users SET email_verified_at = NULL WHERE id = :user"), params
        )
        self._conn.execute(
            text("""
                UPDATE findocs.workspaces SET status = 'pending_deletion', delete_after = now(),
                    updated_at = now(), version = :version
                WHERE id = :workspace
            """),
            params,
        )
        self._conn.execute(
            text("""
                INSERT INTO findocs.deletion_journal (entity_type, entity_id, workspace_id, action)
                VALUES ('user', :user, NULL, 'anonymized'),
                       ('workspace', :workspace, :workspace, 'pending_deletion')
            """),
            params,
        )

    def soft_delete(self, user_id: UUID) -> UserRecord:
        ts = _utcnow()
        anon_email = f"deleted+{user_id}@invalid"
        try:
            row = self._conn.execute(
                text(
                    """
                    UPDATE findocs.users
                    SET status = 'deleted',
                        email = :anon_email,
                        deleted_at = :ts,
                        updated_at = :ts,
                        password_hash = '!',
                        recovery_code_hash = NULL,
                        recovery_code_set_at = NULL,
                        display_name = 'Удалённый пользователь'
                    WHERE id = :id AND status <> 'deleted'
                    RETURNING *
                    """
                ),
                {"id": user_id, "anon_email": anon_email, "ts": ts},
            ).one_or_none()
        except DBAPIError as exc:
            translate_db_error(exc)
        if row is None:
            raise NotFound("user_not_found", "Пользователь не найден.")
        return _row_to_user(row)


class PgSessionRepository:
    def __init__(self, conn: Connection) -> None:
        self._conn = conn

    def create(
        self,
        *,
        session_id: UUID,
        user_id: UUID,
        token_hash: bytes,
        csrf_token_hash: bytes,
        idle_expires_at: datetime,
        expires_at: datetime,
        user_agent: str | None,
        ip_prefix: str | None,
        now: datetime,
        max_active_sessions: int = 50,
    ) -> AuthSessionRecord:
        try:
            # Сериализуем создание сессий конкретного пользователя по строке users.
            locked = self._conn.execute(
                text(
                    "SELECT id FROM findocs.users WHERE id = :uid AND status = 'active' FOR UPDATE"
                ),
                {"uid": user_id},
            ).one_or_none()
            if locked is None:
                raise NotFound("user_not_found", "Пользователь не найден или отключён.")

            active_ids = list(
                self._conn.execute(
                    text(
                        """
                        SELECT id FROM findocs.auth_sessions
                        WHERE user_id = :uid
                          AND revoked_at IS NULL
                          AND expires_at > :now
                          AND idle_expires_at > :now
                        ORDER BY created_at ASC, id ASC
                        FOR UPDATE
                        """
                    ),
                    {"uid": user_id, "now": now},
                ).scalars()
            )
            excess = len(active_ids) - (max_active_sessions - 1)
            if excess > 0:
                to_revoke = active_ids[:excess]
                self._conn.execute(
                    text(
                        """
                        UPDATE findocs.auth_sessions
                        SET revoked_at = :now, revoke_reason = 'logout'
                        WHERE id = ANY(:ids) AND revoked_at IS NULL
                        """
                    ),
                    {"now": now, "ids": to_revoke},
                )

            row = self._conn.execute(
                text(
                    """
                    INSERT INTO findocs.auth_sessions (
                        id, user_id, token_hash, csrf_token_hash,
                        created_at, last_seen_at, idle_expires_at, expires_at,
                        user_agent, ip_prefix
                    ) VALUES (
                        :id, :uid, :token_hash, :csrf_hash,
                        :now, :now, :idle_exp, :exp,
                        :ua, CAST(:ip_prefix AS inet)
                    )
                    RETURNING *
                    """
                ),
                {
                    "id": session_id,
                    "uid": user_id,
                    "token_hash": token_hash,
                    "csrf_hash": csrf_token_hash,
                    "now": now,
                    "idle_exp": idle_expires_at,
                    "exp": expires_at,
                    "ua": user_agent[:256] if user_agent else None,
                    "ip_prefix": ip_prefix,
                },
            ).one()
        except DBAPIError as exc:
            translate_db_error(exc)
        return _row_to_session(row)

    def get_active_by_token_hash(
        self,
        token_hash: bytes,
        *,
        now: datetime,
    ) -> AuthSessionRecord | None:
        try:
            row = self._conn.execute(
                text(
                    """
                    SELECT s.*
                    FROM findocs.auth_sessions s
                    JOIN findocs.users u ON u.id = s.user_id
                    WHERE s.token_hash = :token_hash
                      AND s.revoked_at IS NULL
                      AND s.expires_at > :now
                      AND s.idle_expires_at > :now
                      AND u.status = 'active'
                    """
                ),
                {"token_hash": token_hash, "now": now},
            ).one_or_none()
        except DBAPIError as exc:
            translate_db_error(exc)
        return _row_to_session(row) if row is not None else None

    def is_expired_or_revoked(self, token_hash: bytes, *, now: datetime) -> bool:
        try:
            return self._conn.execute(
                text("""
                    SELECT EXISTS (
                        SELECT 1 FROM findocs.auth_sessions
                        WHERE token_hash = :hash AND (
                            revoked_at IS NOT NULL OR expires_at <= :now OR idle_expires_at <= :now
                        )
                    )
                    """),
                {"hash": token_hash, "now": now},
            ).scalar_one()
        except DBAPIError as exc:
            translate_db_error(exc)

    def touch(
        self,
        session_id: UUID,
        *,
        now: datetime,
        new_idle_expires_at: datetime,
        min_interval_seconds: int = 300,
    ) -> bool:
        cutoff = now - timedelta(seconds=min_interval_seconds)
        try:
            result = self._conn.execute(
                text(
                    """
                    UPDATE findocs.auth_sessions
                    SET last_seen_at = :now,
                        idle_expires_at = LEAST(expires_at, :new_idle)
                    WHERE id = :sid
                      AND revoked_at IS NULL
                      AND expires_at > :now
                      AND idle_expires_at > :now
                      AND last_seen_at <= :cutoff
                    """
                ),
                {
                    "sid": session_id,
                    "now": now,
                    "new_idle": new_idle_expires_at,
                    "cutoff": cutoff,
                },
            )
        except DBAPIError as exc:
            translate_db_error(exc)
        return result.rowcount > 0

    def list_active(self, user_id: UUID, *, now: datetime) -> tuple[AuthSessionRecord, ...]:
        try:
            rows = self._conn.execute(
                text(
                    """
                    SELECT * FROM findocs.auth_sessions
                    WHERE user_id = :uid
                      AND revoked_at IS NULL
                      AND expires_at > :now
                      AND idle_expires_at > :now
                    ORDER BY last_seen_at DESC, created_at DESC
                    """
                ),
                {"uid": user_id, "now": now},
            ).all()
        except DBAPIError as exc:
            translate_db_error(exc)
        return tuple(_row_to_session(r) for r in rows)

    def revoke(
        self,
        session_id: UUID,
        *,
        user_id: UUID,
        reason: RevokeReason,
        now: datetime,
    ) -> bool:
        try:
            result = self._conn.execute(
                text(
                    """
                    UPDATE findocs.auth_sessions
                    SET revoked_at = :now, revoke_reason = :reason
                    WHERE id = :sid AND user_id = :uid AND revoked_at IS NULL
                    """
                ),
                {"sid": session_id, "uid": user_id, "reason": reason, "now": now},
            )
        except DBAPIError as exc:
            translate_db_error(exc)
        return result.rowcount > 0

    def revoke_all_for_user(
        self,
        user_id: UUID,
        *,
        reason: RevokeReason,
        now: datetime,
        except_session_id: UUID | None = None,
    ) -> int:
        try:
            if except_session_id is not None:
                result = self._conn.execute(
                    text(
                        """
                        UPDATE findocs.auth_sessions
                        SET revoked_at = :now, revoke_reason = :reason
                        WHERE user_id = :uid AND revoked_at IS NULL AND id <> :except_id
                        """
                    ),
                    {"uid": user_id, "reason": reason, "now": now, "except_id": except_session_id},
                )
            else:
                result = self._conn.execute(
                    text(
                        """
                        UPDATE findocs.auth_sessions
                        SET revoked_at = :now, revoke_reason = :reason
                        WHERE user_id = :uid AND revoked_at IS NULL
                        """
                    ),
                    {"uid": user_id, "reason": reason, "now": now},
                )
        except DBAPIError as exc:
            translate_db_error(exc)
        return int(result.rowcount or 0)


class PgTokenRepository:
    def __init__(self, conn: Connection) -> None:
        self._conn = conn

    def issue(
        self,
        *,
        token_id: UUID,
        user_id: UUID,
        purpose: TokenPurpose,
        token_hash: bytes,
        issued_via: TokenIssuedVia,
        issued_by: str,
        expires_at: datetime,
        now: datetime,
    ) -> OneTimeTokenRecord:
        try:
            self._conn.execute(
                text(
                    """
                    UPDATE findocs.one_time_tokens
                    SET revoked_at = :now
                    WHERE user_id = :uid
                      AND purpose = :purpose
                      AND consumed_at IS NULL
                      AND revoked_at IS NULL
                    """
                ),
                {"uid": user_id, "purpose": purpose, "now": now},
            )
            row = self._conn.execute(
                text(
                    """
                    INSERT INTO findocs.one_time_tokens (
                        id, user_id, purpose, token_hash,
                        issued_via, issued_by, created_at, expires_at
                    ) VALUES (
                        :id, :uid, :purpose, :token_hash,
                        :issued_via, :issued_by, :now, :expires_at
                    )
                    RETURNING *
                    """
                ),
                {
                    "id": token_id,
                    "uid": user_id,
                    "purpose": purpose,
                    "token_hash": token_hash,
                    "issued_via": issued_via,
                    "issued_by": issued_by,
                    "now": now,
                    "expires_at": expires_at,
                },
            ).one()
        except DBAPIError as exc:
            translate_db_error(exc)
        return _row_to_token(row)

    def consume(
        self,
        token_hash: bytes,
        *,
        purpose: TokenPurpose,
        now: datetime,
    ) -> OneTimeTokenRecord | None:
        try:
            row = self._conn.execute(
                text(
                    """
                    UPDATE findocs.one_time_tokens
                    SET consumed_at = :now
                    WHERE token_hash = :token_hash
                      AND purpose = :purpose
                      AND consumed_at IS NULL
                      AND revoked_at IS NULL
                      AND expires_at > :now
                    RETURNING *
                    """
                ),
                {"token_hash": token_hash, "purpose": purpose, "now": now},
            ).one_or_none()
        except DBAPIError as exc:
            translate_db_error(exc)
        return _row_to_token(row) if row is not None else None


class PgThrottleRepository:
    def __init__(self, conn: Connection) -> None:
        self._conn = conn

    def register_attempt(
        self,
        key: str,
        *,
        now: datetime,
        window_seconds: int,
        max_attempts: int,
        lock_seconds: int,
    ) -> ThrottleState:
        window_cutoff = now - timedelta(seconds=window_seconds)
        lock_until = now + timedelta(seconds=lock_seconds)
        initial_lock = lock_until if max_attempts <= 1 else None
        try:
            row = self._conn.execute(
                text(
                    """
                    INSERT INTO findocs.auth_throttle (key, window_start, attempts, locked_until)
                    VALUES (:key, :now, 1, :initial_lock)
                    ON CONFLICT (key) DO UPDATE SET
                        window_start = CASE
                            WHEN findocs.auth_throttle.locked_until IS NOT NULL
                                 AND findocs.auth_throttle.locked_until > :now
                                THEN findocs.auth_throttle.window_start
                            WHEN findocs.auth_throttle.window_start <= :window_cutoff
                                THEN :now
                            ELSE findocs.auth_throttle.window_start
                        END,
                        attempts = CASE
                            WHEN findocs.auth_throttle.locked_until IS NOT NULL
                                 AND findocs.auth_throttle.locked_until > :now
                                THEN findocs.auth_throttle.attempts
                            WHEN findocs.auth_throttle.window_start <= :window_cutoff
                                THEN 1
                            ELSE findocs.auth_throttle.attempts + 1
                        END,
                        locked_until = CASE
                            WHEN findocs.auth_throttle.locked_until IS NOT NULL
                                 AND findocs.auth_throttle.locked_until > :now
                                THEN findocs.auth_throttle.locked_until
                            WHEN findocs.auth_throttle.window_start <= :window_cutoff
                                THEN CAST(:initial_lock AS timestamptz)
                            WHEN findocs.auth_throttle.attempts + 1 >= :max_attempts
                                THEN CAST(:lock_until AS timestamptz)
                            ELSE NULL
                        END
                    RETURNING key, window_start, attempts, locked_until
                    """
                ),
                {
                    "key": key,
                    "now": now,
                    "window_cutoff": window_cutoff,
                    "max_attempts": max_attempts,
                    "lock_until": lock_until,
                    "initial_lock": initial_lock,
                },
            ).one()
        except DBAPIError as exc:
            translate_db_error(exc)
        return ThrottleState(
            key=row.key,
            window_start=row.window_start,
            attempts=row.attempts,
            locked_until=row.locked_until,
        )

    def get_state(self, key: str) -> ThrottleState | None:
        try:
            row = self._conn.execute(
                text(
                    """
                    SELECT key, window_start, attempts, locked_until
                    FROM findocs.auth_throttle
                    WHERE key = :key
                    """
                ),
                {"key": key},
            ).one_or_none()
        except DBAPIError as exc:
            translate_db_error(exc)
        if row is None:
            return None
        return ThrottleState(
            key=row.key,
            window_start=row.window_start,
            attempts=row.attempts,
            locked_until=row.locked_until,
        )

    def reset(self, key: str) -> None:
        try:
            self._conn.execute(
                text("DELETE FROM findocs.auth_throttle WHERE key = :key"),
                {"key": key},
            )
        except DBAPIError as exc:
            translate_db_error(exc)
