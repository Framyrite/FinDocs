from __future__ import annotations

from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import DBAPIError

from app.domain.exceptions import ConflictError, NotFound, QuotaExceeded
from app.repositories.errors import translate_db_error


class PgInvitationRepository:
    """Приглашения обрабатываются в транзакции вызывающего UoW."""

    def __init__(self, conn: Connection) -> None:
        self._conn = conn

    def create(
        self,
        *,
        invitation_id: UUID,
        workspace_id: UUID,
        token_hash: bytes,
        role: str,
        invited_by: UUID,
        expires_at: datetime | timedelta,
    ) -> UUID:
        if len(token_hash) != 32 or role not in ("viewer", "editor"):
            raise ValueError("Invalid invitation")
        if isinstance(expires_at, timedelta):
            expires_at = self._conn.execute(text("SELECT now()")).scalar_one() + expires_at
        params = {
            "id": invitation_id,
            "ws": workspace_id,
            "token": token_hash,
            "role": role,
            "user": invited_by,
            "expires": expires_at,
        }
        workspace = self._conn.execute(
            text("SELECT kind, status FROM findocs.workspaces WHERE id = :ws FOR UPDATE"), params
        ).one_or_none()
        if workspace is None:
            raise NotFound("workspace_not_found")
        if workspace.kind != "shared":
            raise ConflictError("personal_workspace")
        if workspace.status != "active":
            raise ConflictError("workspace_archived")
        valid = self._conn.execute(
            text("SELECT :expires > now() AND :expires <= now() + interval '7 days'"), params
        ).scalar_one()
        if not valid:
            raise ValueError("Invitation expiry must be within seven days")
        count = self._conn.execute(
            text(
                "SELECT count(*) FROM findocs.workspace_invitations "
                "WHERE workspace_id = :ws AND status = 'pending' AND expires_at > now()"
            ),
            params,
        ).scalar_one()
        if count >= 50:
            raise ConflictError("invitation_limit_reached")
        try:
            self._conn.execute(
                text(
                    "INSERT INTO findocs.workspace_invitations "
                    "(id, workspace_id, token_hash, role, invited_by, expires_at) "
                    "VALUES (:id, :ws, :token, :role, :user, :expires)"
                ),
                params,
            )
        except DBAPIError as exc:
            translate_db_error(exc)
        return invitation_id

    def list_active(self, workspace_id: UUID):
        return self.list(workspace_id, active_only=True)

    def list(self, workspace_id: UUID, *, active_only: bool = False):
        rows = self._conn.execute(
            text("""
                SELECT i.id, i.role, i.invited_by, i.created_at, i.expires_at, i.accepted_by,
                       i.responded_at,
                       CASE WHEN i.status = 'pending' AND i.expires_at <= now()
                            THEN 'expired' ELSE i.status END AS status
                FROM findocs.workspace_invitations i
                JOIN findocs.workspaces w ON w.id = i.workspace_id
                WHERE i.workspace_id = :ws AND w.kind = 'shared'
                  AND w.status IN ('active', 'archived')
                  AND (NOT :active OR (i.status = 'pending' AND i.expires_at > now()))
                ORDER BY i.created_at DESC, i.id DESC
            """),
            {"ws": workspace_id, "active": active_only},
        ).mappings()
        return [dict(row) for row in rows]

    def revoke(self, workspace_id: UUID, invitation_id: UUID) -> None:
        params = {"ws": workspace_id, "id": invitation_id}
        workspace = self._conn.execute(
            text("""
                SELECT id FROM findocs.workspaces
                WHERE id = :ws AND kind = 'shared' AND status IN ('active', 'archived')
                  AND findocs.app_is_owner(id)
                FOR UPDATE
            """),
            params,
        ).scalar_one_or_none()
        if workspace is None:
            raise NotFound("invitation_not_found")
        revoked = self._conn.execute(
            text("""
                UPDATE findocs.workspace_invitations
                SET status = 'revoked', responded_at = now()
                WHERE id = :id AND workspace_id = :ws
                  AND status = 'pending' AND expires_at > now()
                RETURNING id
            """),
            params,
        ).scalar_one_or_none()
        if revoked is None:
            raise NotFound("invitation_not_found")

    def lookup(self, token_hash: bytes):
        row = (
            self._conn.execute(
                text("SELECT * FROM findocs.app_lookup_invitation(:token_hash)"),
                {"token_hash": token_hash},
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            raise NotFound("invitation_not_found")
        return dict(row)

    def accept(self, token_hash: bytes):
        try:
            return self._conn.execute(
                text("SELECT findocs.app_accept_invitation(:token_hash)"),
                {"token_hash": token_hash},
            ).scalar_one()
        except DBAPIError as exc:
            state = getattr(exc.orig, "sqlstate", None)
            if state == "P0002":
                raise NotFound("invitation_not_found") from exc
            if getattr(getattr(exc.orig, "diag", None), "constraint_name", None) == (
                "workspace_members_max_200"
            ):
                raise QuotaExceeded("member_limit_reached", limit=200, used=200) from exc
            if state == "23505" and "already_member" in str(exc.orig):
                raise ConflictError("already_member") from exc
            translate_db_error(exc)
