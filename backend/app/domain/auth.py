from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol
from uuid import UUID

UserStatus = Literal["active", "disabled", "deleted"]
TokenPurpose = Literal["password_reset"]
TokenIssuedVia = Literal["admin_cli", "email"]
RevokeReason = Literal[
    "logout",
    "logout_all",
    "password_changed",
    "password_reset",
    "admin",
    "user_disabled",
    "user_deleted",
]


@dataclass(frozen=True)
class UserRecord:
    id: UUID
    email: str
    password_hash: str
    password_changed_at: datetime
    recovery_code_hash: bytes | None
    recovery_code_set_at: datetime | None
    display_name: str
    status: UserStatus
    is_system: bool
    created_at: datetime
    updated_at: datetime
    deleted_at: datetime | None


@dataclass(frozen=True)
class CreatedUserWithWorkspace:
    user: UserRecord
    personal_workspace_id: UUID


@dataclass(frozen=True)
class AuthSessionRecord:
    id: UUID
    user_id: UUID
    token_hash: bytes
    csrf_token_hash: bytes
    created_at: datetime
    last_seen_at: datetime
    idle_expires_at: datetime
    expires_at: datetime
    revoked_at: datetime | None
    revoke_reason: RevokeReason | None
    user_agent: str | None
    ip_prefix: str | None


@dataclass(frozen=True)
class OneTimeTokenRecord:
    id: UUID
    user_id: UUID
    purpose: TokenPurpose
    token_hash: bytes
    issued_via: TokenIssuedVia
    issued_by: str
    created_at: datetime
    expires_at: datetime
    consumed_at: datetime | None
    revoked_at: datetime | None


@dataclass(frozen=True)
class ThrottleState:
    key: str
    window_start: datetime
    attempts: int
    locked_until: datetime | None

    def is_locked(self, now: datetime) -> bool:
        return self.locked_until is not None and self.locked_until > now


class UserRepository(Protocol):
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
    ) -> CreatedUserWithWorkspace: ...

    def get_by_id(self, user_id: UUID) -> UserRecord | None: ...

    def get_by_email(self, email: str) -> UserRecord | None: ...

    def update_display_name(self, user_id: UUID, display_name: str) -> UserRecord: ...

    def update_password(self, user_id: UUID, password_hash: str) -> UserRecord: ...

    def set_recovery_code(self, user_id: UUID, recovery_code_hash: bytes) -> UserRecord: ...

    def set_status(self, user_id: UUID, status: Literal["active", "disabled"]) -> UserRecord: ...

    def soft_delete(self, user_id: UUID) -> UserRecord: ...


class SessionRepository(Protocol):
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
    ) -> AuthSessionRecord: ...

    def get_active_by_token_hash(
        self,
        token_hash: bytes,
        *,
        now: datetime,
    ) -> AuthSessionRecord | None: ...

    def is_expired_or_revoked(self, token_hash: bytes, *, now: datetime) -> bool: ...

    def touch(
        self,
        session_id: UUID,
        *,
        now: datetime,
        new_idle_expires_at: datetime,
        min_interval_seconds: int = 300,
    ) -> bool: ...

    def list_active(self, user_id: UUID, *, now: datetime) -> tuple[AuthSessionRecord, ...]: ...

    def revoke(
        self,
        session_id: UUID,
        *,
        user_id: UUID,
        reason: RevokeReason,
        now: datetime,
    ) -> bool: ...

    def revoke_all_for_user(
        self,
        user_id: UUID,
        *,
        reason: RevokeReason,
        now: datetime,
        except_session_id: UUID | None = None,
    ) -> int: ...


class TokenRepository(Protocol):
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
    ) -> OneTimeTokenRecord: ...

    def consume(
        self,
        token_hash: bytes,
        *,
        purpose: TokenPurpose,
        now: datetime,
    ) -> OneTimeTokenRecord | None: ...


class ThrottleRepository(Protocol):
    def register_attempt(
        self,
        key: str,
        *,
        now: datetime,
        window_seconds: int,
        max_attempts: int,
        lock_seconds: int,
    ) -> ThrottleState: ...

    def get_state(self, key: str) -> ThrottleState | None: ...

    def reset(self, key: str) -> None: ...
