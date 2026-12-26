"""Durable, authenticated A9 journal on a private append-only volume."""

import base64
import json
import os
from contextlib import contextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app import metrics
from app.domain.recovery import Checkpoint
from app.repositories.recovery_journal import (
    event_batch_sha256,
    event_from_json,
    event_sha256,
    event_to_json,
    inventory_sha256,
)


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic(path, data):
    tmp = path.with_name(f".{uuid4()}")
    with tmp.open("xb") as file:
        file.write(data)
        file.flush()
        os.fsync(file.fileno())
    os.replace(tmp, path)
    sync_dir(path.parent)


class Journal:
    def __init__(self, root: Path, key: bytes):
        if not root.is_dir() or len(key) != 32:
            raise ValueError("private archive or key missing")
        self.root = root
        self.cipher = AESGCM(key)

    @contextmanager
    def lock(self):
        import fcntl

        with (self.root / ".lock").open("a") as file:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield

    def seal(self, data, kind):
        nonce = os.urandom(12)
        payload = json.dumps(data, default=str, sort_keys=True, separators=(",", ":")).encode()
        raw = nonce + self.cipher.encrypt(nonce, payload, kind.encode())
        return json.dumps({"v": 1, "encrypted": base64.b64encode(raw).decode()}).encode() + b"\n"

    def read(self, line, kind):
        obj = json.loads(line)
        if set(obj) != {"v", "encrypted"} or obj["v"] != 1:
            raise ValueError("journal version")
        raw = base64.b64decode(obj["encrypted"], validate=True)
        return json.loads(self.cipher.decrypt(raw[:12], raw[12:], kind.encode()))

    def events(self, source):
        records = {}
        for path in sorted((self.root / "deletions").glob("*.jsonl")):
            with path.open("rb") as file:
                for line in file:
                    if not line.endswith(b"\n"):
                        raise ValueError("incomplete segment")
                    record = self.read(line, "deletion")
                    event = event_from_json(record["event"])
                    if event_sha256(event) != record["sha256"]:
                        raise ValueError("corrupt event")
                    if event.source_id == source and records.setdefault(event.id, event) != event:
                        raise ValueError("conflicting duplicate")
        return records

    def append(self, events):
        folder = self.root / "deletions"
        folder.mkdir(exist_ok=True, mode=0o700)
        sync_dir(self.root)
        path = folder / (datetime.now(UTC).date().isoformat() + ".jsonl")
        with path.open("ab") as file:
            for e in events:
                file.write(
                    self.seal({"event": event_to_json(e), "sha256": event_sha256(e)}, "deletion")
                )
            file.flush()
            os.fsync(file.fileno())
        sync_dir(folder)
        # Re-read durable bytes. Retries after a crash before mark_exported deduplicate by identity.
        durable = {src: self.events(src) for src in {e.source_id for e in events}}
        return event_batch_sha256([durable[e.source_id][e.id] for e in events])

    def drain(self, factory):
        while True:
            with factory.begin_service() as u:
                batch = u.recovery.list_unexported(500)
            if not batch:
                return
            oldest = min(e.occurred_at for e in batch)
            metrics.lag.set(max(0, (datetime.now(UTC) - oldest).total_seconds()))
            if (datetime.now(UTC) - oldest).total_seconds() > 300:
                import logging

                metrics.event(logging.getLogger(__name__), logging.WARNING, "journal_lag_exceeded")
            receipt = self.append(batch)
            with factory.begin_service() as u:
                u.recovery.mark_exported([e.id for e in batch], receipt)
                u.commit()

    def checkpoint(self, factory, recovery, pause):
        for _ in range(5):
            self.drain(factory)
            source = recovery.source_id
            with recovery.hold_snapshot(pause) as snap:
                rows = self.events(source)
                inventory = {k: event_sha256(v) for k, v in rows.items()}
                try:
                    point = recovery.verify_export(snap, inventory)
                except ValueError as exc:
                    if str(exc) == "journal inventory mismatch":
                        continue
                    raise
            if point.source_id != source:
                raise ValueError("source changed")
            name = f"checkpoint-{source}-{point.checked_at.timestamp():.6f}.json"
            atomic(
                self.root / name,
                self.seal({"checkpoint": asdict(point), "inventory": inventory}, name),
            )
            metrics.lag.set(0)
            metrics.export_ok.set(1)
            return name, point
        raise ValueError("journal incomplete")

    def verified(self, source, minimum):
        names = sorted(p.name for p in self.root.glob(f"checkpoint-{source}-*.json"))
        if minimum not in names:
            raise ValueError("missing checkpoint")
        rows = self.events(source)
        for name in {minimum, names[-1]}:
            payload = self.read((self.root / name).read_bytes(), name)
            data = payload["checkpoint"]
            data["checked_at"] = datetime.fromisoformat(data["checked_at"])
            data["source_id"] = UUID(data["source_id"])
            point = Checkpoint(**data)
            inv = {int(i): h for i, h in payload["inventory"].items()}
            if (
                source != point.source_id
                or len(inv) != point.count
                or inventory_sha256(inv) != point.inventory_sha256
                or any(k not in rows or event_sha256(rows[k]) != v for k, v in inv.items())
            ):
                raise ValueError("invalid checkpoint")
            if name == names[-1]:
                latest = point
        if latest.count != len(rows):
            raise ValueError("unconfirmed journal tail")
        return latest, tuple(rows.values())
