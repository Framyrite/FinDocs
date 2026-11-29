from __future__ import annotations

from typing import NoReturn

from sqlalchemy.exc import DBAPIError, OperationalError

from app.domain.exceptions import (
    ConflictError,
    IntegrityViolation,
    StorageLayerError,
    StorageUnavailable,
)

CONSTRAINT_MAP: dict[str, tuple[type[StorageLayerError], str]] = {
    "users_email_uq": (ConflictError, "email_taken"),
    "auth_sessions_token_hash_key": (ConflictError, "session_token_collision"),
    "one_time_tokens_token_hash_key": (ConflictError, "token_collision"),
    "one_time_tokens_one_live_uq": (ConflictError, "live_token_exists"),
}

_UNAVAILABLE_SQLSTATES = frozenset({"08000", "08003", "08006", "57P01", "57P02", "57P03"})


def translate_db_error(exc: DBAPIError) -> NoReturn:
    """Переводит ошибку PostgreSQL/SQLAlchemy в доменное исключение."""
    orig = getattr(exc, "orig", None)
    sqlstate = getattr(orig, "sqlstate", None)
    diag = getattr(orig, "diag", None)
    constraint = getattr(diag, "constraint_name", None) if diag is not None else None

    if isinstance(exc, OperationalError) or sqlstate in _UNAVAILABLE_SQLSTATES:
        raise StorageUnavailable("db_unavailable", "База данных временно недоступна.") from exc

    if constraint and constraint in CONSTRAINT_MAP:
        err_cls, code = CONSTRAINT_MAP[constraint]
        raise err_cls(code, f"Нарушено ограничение {constraint}") from exc

    raise IntegrityViolation(
        constraint or sqlstate or "unknown",
        f"Неожиданная ошибка БД (sqlstate={sqlstate}, constraint={constraint})",
    ) from exc
