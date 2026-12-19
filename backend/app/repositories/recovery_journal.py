"""Recovery journal serialization and source-side access."""

import hashlib
import json
import re
from dataclasses import asdict
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import text

from app.domain.recovery import Checkpoint, Event


def _json_value(value):
    if isinstance(value, datetime):
        if value.tzinfo is None:
            raise ValueError("naive timestamp in journal")
        return value.astimezone(UTC).isoformat().replace("+00:00", "Z")
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, dict):
        return {key: _json_value(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_json_value(item) for item in value]
    return value


def event_to_json(event: Event) -> str:
    data = asdict(event)
    # PostgreSQL JSONB preserves the timezone used by the writer for delete_after.
    deadline = data["details"].get("delete_after")
    if isinstance(deadline, str):
        data["details"]["delete_after"] = datetime.fromisoformat(deadline)
    data["id"] = str(event.id)
    data["txid"] = str(event.txid) if event.txid is not None else None
    return json.dumps(
        _json_value(data),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def event_sha256(event: Event) -> str:
    return hashlib.sha256(event_to_json(event).encode("utf-8")).hexdigest()


class JournalMixin:
    @property
    def source_id(self):
        return self.conn.execute(
            text("SELECT source_id FROM findocs.recovery_source WHERE singleton")
        ).scalar_one()

    def rotate_source(self):
        return self.conn.execute(
            text(
                "UPDATE findocs.recovery_source SET source_id = gen_random_uuid() "
                "WHERE singleton RETURNING source_id"
            )
        ).scalar_one()

    def list_unexported(self, limit=100):
        if limit <= 0:
            raise ValueError("limit must be positive")
        rows = self.conn.execute(
            text("""
            SELECT source_id, id, txid::text AS txid, entity_type, entity_id,
                   workspace_id, action, entity_version, occurred_at, details
              FROM findocs.deletion_journal WHERE exported_at IS NULL
             ORDER BY id LIMIT :limit
        """),
            {"limit": limit},
        ).mappings()
        return tuple(_event_from_row(row) for row in rows)

    def mark_exported(self, ids, receipt_sha256):
        ids = list(ids)
        if len(set(ids)) != len(ids):
            raise ValueError("duplicate journal IDs")
        if not ids:
            return 0
        rows = (
            self.conn.execute(
                text("""
            SELECT source_id, id, txid::text AS txid, entity_type, entity_id,
                   workspace_id, action, entity_version, occurred_at, details
              FROM findocs.deletion_journal WHERE id = ANY(:ids)
             ORDER BY id FOR UPDATE
        """),
                {"ids": ids},
            )
            .mappings()
            .all()
        )
        if len(rows) != len(ids):
            raise ValueError("journal IDs not found")
        events = tuple(_event_from_row(row) for row in rows)
        if event_batch_sha256(events) != receipt_sha256:
            raise ValueError("receipt hash mismatch")
        result = self.conn.execute(
            text("""
            UPDATE findocs.deletion_journal SET exported_at = clock_timestamp()
             WHERE id = ANY(:ids) AND exported_at IS NULL
        """),
            {"ids": ids},
        )
        return result.rowcount

    def verify_export(self, snapshot, inventory):
        if not re.fullmatch(r"[0-9A-Fa-f]+-[0-9A-Fa-f]+-[0-9]+", snapshot.exported_id):
            raise ValueError("invalid exported snapshot identifier")
        inventory_sha256(inventory)
        with self.engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn:  # noqa: SIM117
            with conn.begin():
                conn.exec_driver_sql("SET TRANSACTION READ ONLY")
                conn.exec_driver_sql("SET TRANSACTION SNAPSHOT '" + snapshot.exported_id + "'")
                current = conn.execute(text("SELECT pg_current_snapshot()::text")).scalar_one()
                if current != snapshot.db_snapshot:
                    raise ValueError("snapshot mismatch")
                source = conn.execute(
                    text("SELECT source_id FROM findocs.recovery_source WHERE singleton")
                ).scalar_one()
                rows = conn.execute(
                    text("""
                    SELECT source_id, id, txid::text AS txid, entity_type, entity_id,
                           workspace_id, action, entity_version, occurred_at, details
                      FROM findocs.deletion_journal WHERE source_id = :source ORDER BY id
                """),
                    {"source": source},
                ).mappings()
                actual = {row["id"]: event_sha256(_event_from_row(row)) for row in rows}
                if actual != dict(inventory):
                    raise ValueError("journal inventory mismatch")
                checked_at = conn.execute(text("SELECT clock_timestamp()")).scalar_one()
                return Checkpoint(
                    source_id=source,
                    snapshot=current,
                    checked_at=checked_at,
                    count=len(actual),
                    inventory_sha256=inventory_sha256(actual),
                )


def _event_from_row(row):
    return Event(**{**row, "txid": int(row["txid"]) if row["txid"] is not None else None})


def event_batch_sha256(events):
    """Hash the durable JSONL bytes, including one LF per event, sorted by ID."""
    payload = "".join(event_to_json(event) + "\n" for event in sorted(events, key=lambda e: e.id))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def event_from_json(line: str) -> Event:
    data = json.loads(
        line,
        object_pairs_hook=_unique_pairs,
        parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value)),
    )
    expected = {
        "source_id",
        "id",
        "txid",
        "entity_type",
        "entity_id",
        "workspace_id",
        "action",
        "entity_version",
        "occurred_at",
        "details",
    }
    if not isinstance(data, dict) or set(data) != expected:
        raise ValueError("invalid journal record fields")
    for key in ("id", "txid"):
        value = data[key]
        if value is None and key == "txid":
            continue
        if (
            not isinstance(value, str)
            or not value.isascii()
            or not value.isdecimal()
            or str(int(value)) != value
        ):
            raise ValueError(f"invalid journal {key}")
        data[key] = int(value)
    if data["id"] <= 0 or (data["txid"] is not None and data["txid"] <= 0):
        raise ValueError("invalid journal identifier")
    if data["source_id"] is None or data["entity_id"] is None:
        raise ValueError("missing journal identity")
    if data["entity_type"] not in {"document", "workspace", "user", "chat", "membership"}:
        raise ValueError("invalid entity type")
    if data["action"] not in {
        "soft_deleted",
        "pending_deletion",
        "restored",
        "purged",
        "anonymized",
        "deleted",
        "removed",
    }:
        raise ValueError("invalid journal action")
    version = data["entity_version"]
    if version is not None and (type(version) is not int or version <= 0):
        raise ValueError("invalid entity version")
    for key in ("source_id", "entity_id", "workspace_id"):
        if data[key] is not None:
            data[key] = UUID(data[key])
    data["occurred_at"] = datetime.fromisoformat(data["occurred_at"].replace("Z", "+00:00"))
    if data["occurred_at"].utcoffset() is None or not isinstance(data["details"], dict):
        raise ValueError("invalid journal record")
    return Event(**data)


def inventory_sha256(inventory):
    entries = []
    for key, digest in sorted(inventory.items()):
        if (
            not isinstance(key, int)
            or isinstance(key, bool)
            or key <= 0
            or not isinstance(digest, str)
            or len(digest) != 64
            or any(c not in "0123456789abcdef" for c in digest)
        ):
            raise ValueError("invalid inventory")
        entries.append({"id": str(key), "sha256": digest})
    value = json.dumps(entries, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(value.encode("utf-8")).hexdigest()
