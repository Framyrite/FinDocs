"""Authenticated keyset cursors scoped to a specific API query."""

import base64
import binascii
import hashlib
import hmac
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from app.api.alpha_http import ApiError

CURSOR_TTL = timedelta(hours=24)
MAX_TOKEN_LENGTH = 4096


@dataclass(frozen=True, slots=True)
class CursorKey:
    sort_value: str | int | datetime
    id: UUID


@dataclass(frozen=True, slots=True)
class CursorBinding:
    route: str
    workspace_id: UUID
    filter_hash: str
    sort: str
    order: str

    def payload(self) -> list[str]:
        return [self.route, str(self.workspace_id), self.filter_hash, self.sort, self.order]


def encode_cursor(key: CursorKey, binding: CursorBinding, secret: bytes, *, now: datetime) -> str:
    value = key.sort_value
    kind = (
        "timestamp"
        if isinstance(value, datetime)
        else "integer"
        if isinstance(value, int)
        else "text"
    )
    if not secret:
        raise ValueError("Требуется секрет подписи курсора.")
    if isinstance(value, datetime):
        if value.utcoffset() is None:
            raise ValueError("Дата курсора должна содержать часовой пояс.")
        value = value.astimezone(UTC).isoformat()

    payload = json.dumps(
        [1, int(now.timestamp()), binding.payload(), kind, value, str(key.id)],
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode()
    signature = hmac.digest(secret, payload, hashlib.sha256)
    return base64.urlsafe_b64encode(signature + payload).rstrip(b"=").decode("ascii")


def decode_cursor(token: str, binding: CursorBinding, secret: bytes, *, now: datetime) -> CursorKey:
    if not secret:
        raise ValueError("Требуется секрет подписи курсора.")
    try:
        if not token or len(token) > MAX_TOKEN_LENGTH:
            raise ValueError
        encoded = token.encode("ascii")
        data = base64.b64decode(encoded + b"=" * (-len(encoded) % 4), b"-_", validate=True)
        if base64.urlsafe_b64encode(data).rstrip(b"=") != encoded:
            raise ValueError
        signature, payload = data[:32], data[32:]
        if not hmac.compare_digest(signature, hmac.digest(secret, payload, hashlib.sha256)):
            raise ValueError
        version, issued, scope, kind, value, raw_id = json.loads(payload)
        age = int(now.timestamp()) - issued
        if version != 1 or scope != binding.payload() or not 0 <= age <= CURSOR_TTL.total_seconds():
            raise ValueError
        match kind, value:
            case "timestamp", str() as timestamp:
                value = datetime.fromisoformat(timestamp)
                if value.utcoffset() is None:
                    raise ValueError
            case "integer", int() if type(value) is int:
                pass
            case "text", str():
                pass
            case _:
                raise ValueError
        return CursorKey(value, UUID(raw_id))
    except (ValueError, TypeError, AttributeError, binascii.Error) as exc:
        raise ApiError(400, "invalid_cursor", "Курсор недействителен.") from exc
