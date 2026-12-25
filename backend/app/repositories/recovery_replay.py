"""Transactional replay on a closed restore target, using a trusted external checkpoint."""

from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import text

from app.domain.recovery import Checkpoint, Event
from app.repositories.auth import PgUserRepository
from app.repositories.documents import PgDocumentRepository
from app.repositories.recovery_journal import event_sha256, inventory_sha256

_ACTIONS = {
    "user": {"anonymized"},
    "workspace": {"pending_deletion", "restored", "purged"},
    "membership": {"removed"},
    "document": {"soft_deleted"},
    "chat": {"deleted"},
}


def _deadline(event):
    value = event.details.get("delete_after")
    if not isinstance(value, str):
        raise ValueError("missing workspace deadline")
    due = datetime.fromisoformat(value)
    if due.utcoffset() is None:
        raise ValueError("ambiguous workspace deadline")
    return due


def _latest(events):
    """Resolve all conflicts before executing any destructive statement."""
    latest = {}
    seen = {}
    for e in events:
        if e.action not in _ACTIONS.get(e.entity_type, ()):
            raise ValueError("invalid entity/action")
        if e.entity_type != "user" and e.workspace_id is None:
            raise ValueError("missing workspace identity")
        if e.entity_type == "workspace" and (
            e.entity_id != e.workspace_id or e.entity_version is None
        ):
            raise ValueError("ambiguous workspace event")
        if e.entity_version is not None and e.entity_version < 1:
            raise ValueError("invalid version")
        deadline = _deadline(e) if e.action == "pending_deletion" else None
        key = (e.entity_type, e.entity_id, e.workspace_id)
        state = (e.action, deadline)
        if seen.setdefault((key, e.entity_version), state) != state:
            raise ValueError("conflicting states for the same version")
        old = latest.get(key)
        if old is not None:
            if old.action == "purged" or e.action == "purged":
                purge, other = (old, e) if old.action == "purged" else (e, old)
                if other.action != "purged" and other.entity_version >= purge.entity_version:
                    raise ValueError("workspace changed after purge")
            if (old.entity_version or 0) >= (e.entity_version or 0):
                continue
        latest[key] = e
    # Personal workspace deletion requires the user to be anonymized first.
    return sorted(latest.values(), key=lambda e: (list(_ACTIONS).index(e.entity_type), e.entity_id))


class ReplayMixin:
    def replay(self, db_snapshot: str, checkpoint: Checkpoint, events: Sequence[Event]) -> int:
        """Count newly recorded events. Caller commits the enclosing service UoW."""
        # Append-only export may be retried after a crash before mark_exported.
        inventory = {}
        unique = {}
        for event in events:
            digest = event_sha256(event)
            if inventory.setdefault(event.id, digest) != digest:
                raise ValueError("conflicting duplicate journal event")
            unique[event.id] = event
        events = tuple(unique.values())
        if (
            len(events) != checkpoint.count
            or inventory_sha256(inventory) != checkpoint.inventory_sha256
            or any(e.id <= 0 or e.source_id != checkpoint.source_id for e in events)
        ):
            raise ValueError("checkpoint inventory mismatch")
        if any(e.txid is None or e.txid <= 0 for e in events):
            raise ValueError("historical event requires manual review")
        with self.conn.begin_nested():
            source = self.conn.scalar(
                text("SELECT source_id FROM findocs.recovery_source WHERE singleton FOR UPDATE")
            )
            if checkpoint.source_id != source:
                raise ValueError("wrong source generation")
            snapshots = {
                "backup": db_snapshot,
                "point": checkpoint.snapshot,
                "txids": [str(e.txid) for e in events],
            }
            if not self.conn.scalar(
                text("""
                SELECT pg_snapshot_xmax(CAST(:backup AS pg_snapshot))
                    <= pg_snapshot_xmax(CAST(:point AS pg_snapshot))
                    AND NOT EXISTS (
                        SELECT 1 FROM pg_snapshot_xip(CAST(:point AS pg_snapshot)) AS x(txid)
                        WHERE pg_visible_in_snapshot(x.txid, CAST(:backup AS pg_snapshot))
                    )
            """),
                snapshots,
            ):
                raise ValueError("checkpoint predates backup")
            visibility = self.conn.execute(
                text("""
                SELECT pg_visible_in_snapshot(x::xid8,CAST(:backup AS pg_snapshot)) AS included,
                       pg_visible_in_snapshot(x::xid8,CAST(:point AS pg_snapshot)) AS confirmed
                FROM unnest(CAST(:txids AS text[])) WITH ORDINALITY AS t(x,i) ORDER BY i
            """),
                snapshots,
            )
            selected = []
            for e, v in zip(events, visibility, strict=True):
                if not v.confirmed:
                    raise ValueError("event outside checkpoint")
                if not v.included:
                    selected.append(e)
            latest = _latest(selected)
            new = set()
            for e in selected:
                params = {"source": source, "id": e.id, "digest": inventory[e.id]}
                inserted = self.conn.scalar(
                    text("""
                    INSERT INTO findocs.replayed_events(source_id,event_id,digest)
                    VALUES (:source,:id,:digest) ON CONFLICT DO NOTHING RETURNING true
                """),
                    params,
                )
                if inserted:
                    new.add(e.id)
                elif not self.conn.scalar(
                    text("""
                    SELECT digest=:digest FROM findocs.replayed_events
                    WHERE source_id=:source AND event_id=:id
                """),
                    params,
                ):
                    raise ValueError("event identity reused with different content")
            self.conn.execute(text("SET LOCAL findocs.replaying='on'"))
            for e in latest:
                if e.id in new:
                    self._apply_event(e)
            self.conn.execute(text("SET LOCAL findocs.replaying='off'"))
            return len(new)

    def _apply_event(self, e):
        p = {"id": e.entity_id, "ws": e.workspace_id, "version": e.entity_version}
        if e.entity_type == "workspace":
            self._workspace(e, p)
        elif e.entity_type == "user":
            self._anonymize(e, p)
        elif e.entity_type == "membership":
            role = self.conn.scalar(
                text("""
                SELECT role FROM findocs.workspace_members
                WHERE workspace_id=:ws AND user_id=:id FOR UPDATE
            """),
                p,
            )
            if role == "owner":
                raise ValueError("cannot revoke last owner without ownership history")
            self.conn.execute(
                text("""
                DELETE FROM findocs.workspace_members WHERE workspace_id=:ws AND user_id=:id
            """),
                p,
            )
        else:
            table = {"document": "documents", "chat": "chats"}[e.entity_type]
            row = self.conn.execute(
                text(f"SELECT * FROM findocs.{table} WHERE id=:id FOR UPDATE"), p
            ).one_or_none()
            if row is None:
                return
            if row.workspace_id != e.workspace_id:
                raise ValueError("entity workspace mismatch")
            if e.entity_version is not None and row.version > e.entity_version:
                return
            if e.entity_type == "chat":
                self.conn.execute(text("DELETE FROM findocs.chats WHERE id=:id"), p)
            elif row.deleted_at is None:
                PgDocumentRepository(self.conn)._soft_delete(e.workspace_id, e.entity_id)
                self.conn.execute(
                    text("""
                    UPDATE findocs.documents SET version=greatest(version,:version),
                        deleted_at=:at WHERE id=:id
                """),
                    p | {"at": e.occurred_at},
                )

    def _anonymize(self, e, p):
        status = self.conn.scalar(
            text("SELECT status FROM findocs.users WHERE id=:id FOR UPDATE"), p
        )
        if status is None:
            return
        if status != "deleted":
            PgUserRepository(self.conn).soft_delete(e.entity_id)
        self.conn.execute(text("UPDATE findocs.users SET email_verified_at=NULL WHERE id=:id"), p)
        self.conn.execute(text("DELETE FROM findocs.auth_sessions WHERE user_id=:id"), p)
        self.conn.execute(text("DELETE FROM findocs.one_time_tokens WHERE user_id=:id"), p)
        self.conn.execute(text("DELETE FROM findocs.chats WHERE owner_id=:id"), p)
        self.conn.execute(
            text("""
            DELETE FROM findocs.workspace_members WHERE user_id=:id AND role<>'owner'
        """),
            p,
        )

    def _workspace(self, e, p):
        row = self.conn.execute(
            text("""
            SELECT version, status, delete_after FROM findocs.workspaces WHERE id=:id FOR UPDATE
        """),
            p,
        ).one_or_none()
        if row is None or row.version > e.entity_version:
            return
        due = _deadline(e) if e.action == "pending_deletion" else None
        status = "active" if e.action == "restored" else "pending_deletion"
        if row.version == e.entity_version and (row.status != status or row.delete_after != due):
            raise ValueError("workspace conflicts with restored version")
        purge = e.action == "purged" or (
            due is not None
            and self.conn.scalar(text("SELECT clock_timestamp()>=:due"), {"due": due})
        )
        p.update(purge=purge, due=due, status=status)
        self.conn.execute(
            text("""
            UPDATE findocs.jobs SET status='cancelled',cancel_requested=true,
                lease_token=NULL,lease_until=NULL,locked_by=NULL,finished_at=now(),updated_at=now()
            WHERE workspace_id=:ws AND status IN ('queued','running')
                AND (kind='purge_workspace' OR :purge)
        """),
            p,
        )
        if purge:
            self.conn.execute(
                text("""
                UPDATE findocs.blob_objects SET state='deleting',
                    not_before=now()+interval '24 hours',
                    updated_at=now() WHERE workspace_id=:ws
            """),
                p,
            )
            self.conn.execute(
                text("UPDATE findocs.documents SET folder_id=NULL WHERE workspace_id=:ws"), p
            )
            self.conn.execute(text("DELETE FROM findocs.workspaces WHERE id=:ws"), p)
            return
        self.conn.execute(
            text("""
            UPDATE findocs.workspaces SET status=:status,delete_after=:due,
                version=:version,archived_at=NULL,updated_at=now() WHERE id=:ws
        """),
            p,
        )
        if due is not None:
            self.conn.execute(
                text("""
                INSERT INTO findocs.jobs
                    (id,kind,dedup_key,workspace_id,payload,run_after,max_attempts)
                VALUES (gen_random_uuid(),'purge_workspace',:key,:ws,
                    jsonb_build_object('version',CAST(:version AS integer)),:due,5)
            """),
                p | {"key": f"purge_ws:{e.entity_id}:{e.entity_version}"},
            )
