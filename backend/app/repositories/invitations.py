from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import DBAPIError

from app.domain.exceptions import ConflictError, NotFound
from app.repositories.errors import translate_db_error


class PgInvitationRepository:
    """Приглашения обрабатываются в транзакции вызывающего UoW."""

    def __init__(self, conn: Connection) -> None:
        self._conn = conn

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
            if state == "23505" and "already_member" in str(exc.orig):
                raise ConflictError("already_member") from exc
            translate_db_error(exc)
