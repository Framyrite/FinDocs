"""Local access to a dedicated PostgreSQL legacy workspace."""

from ipaddress import ip_address

from fastapi import Request
from sqlalchemy import text

from app.api.alpha_http import ApiError
from app.api.v1.security import ActiveSession


def database_owner(factory, mode):
    with factory.begin() as uow:
        row = uow.conn.execute(
            text("SELECT mode, owner_id FROM findocs.runtime_mode WHERE singleton")
        ).one()
        if row.mode != mode:
            raise ValueError("Режим приложения не совпадает с маркером отдельной БД.")
        if mode == "legacy_single_user":
            valid = uow.conn.execute(
                text(
                    "SELECT count(*) = 1 AND bool_and(is_system AND status='active' "
                    "AND id=:owner) FROM findocs.users"
                ),
                {"owner": row.owner_id},
            ).scalar_one()
            if not valid:
                raise ValueError("Legacy-БД должна содержать только служебного владельца.")
        return row.owner_id


def legacy_guard(owner, allowed_origins):
    async def guard(request: Request):
        try:
            local = request.client is not None and ip_address(request.client.host).is_loopback
        except ValueError:
            local = False
        if not local:
            raise ApiError(403, "forbidden", "Legacy доступен только локально.")
        if request.method not in ("GET", "HEAD"):
            origins = request.headers.getlist("origin")
            if origins and (len(origins) != 1 or origins[0] not in allowed_origins):
                raise ApiError(403, "origin_not_allowed", "Источник запроса не разрешён.")
        request.state.session = ActiveSession(owner, b"")

    return guard
