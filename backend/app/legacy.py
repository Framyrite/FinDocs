"""Local access to a dedicated PostgreSQL legacy workspace."""

import re
from contextlib import contextmanager
from ipaddress import ip_address

from fastapi import Request
from sqlalchemy import text

from app.api.alpha_http import ApiError
from app.api.v1.security import ActiveSession
from app.repositories.db import database_probe_budget


def validate_database_owner(uow, mode):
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


@contextmanager
def database_probe_transaction(factory):
    with database_probe_budget(), factory.begin() as uow:
        uow.conn.execute(text("SET LOCAL statement_timeout = '2s'"))
        yield uow


def database_owner(factory, mode):
    with database_probe_transaction(factory) as uow:
        return validate_database_owner(uow, mode)


def legacy_guard(owner, allowed_origins, *, resolve_owner=None):
    async def guard(request: Request):
        try:
            local = request.client is not None and ip_address(request.client.host).is_loopback
        except ValueError:
            local = False
        hosts = request.headers.getlist("host")
        if len(hosts) != 1:
            local = False
        else:
            host = hosts[0].lower()
            # Accept only explicit loopback authorities, optionally with a port.

            local = local and bool(
                re.fullmatch(r"(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]{1,5})?", host)
            )
        if not local:
            raise ApiError(403, "forbidden", "Legacy доступен только локально.")
        if request.method not in ("GET", "HEAD"):
            origins = request.headers.getlist("origin")
            if origins and (len(origins) != 1 or origins[0] not in allowed_origins):
                raise ApiError(403, "origin_not_allowed", "Источник запроса не разрешён.")
        checked_owner = await resolve_owner() if resolve_owner else owner
        request.state.session = ActiveSession(checked_owner, b"")

    return guard
