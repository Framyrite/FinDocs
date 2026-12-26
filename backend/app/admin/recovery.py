"""Offline orchestration. The storage layer owns all locks, receipts and replay SQL."""

import json
import os
import re
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy.engine import make_url

from app.admin.journal import atomic, sync_dir
from app.alpha_pg import REVISION
from app.domain.recovery import Pause
from app.retrieval.providers import sha256

TTL = 21600
FLAG = "restore_in_progress"


def command(*args, env=None, renew=None, timeout=3600):
    if args[0] == "restic":
        env = {
            k: v
            for k, v in os.environ.items()
            if k
            in {
                "PATH",
                "LANG",
                "TMPDIR",
                "RESTIC_CACHE_DIR",
                "RESTIC_REPOSITORY",
                "RESTIC_PASSWORD_FILE",
                "RESTIC_PASSWORD",
            }
        }
    with (
        tempfile.TemporaryFile() as output,
        subprocess.Popen(
            args, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.DEVNULL, env=env
        ) as proc,
    ):
        try:
            while True:
                interval = min(timeout, 60)
                try:
                    code = proc.wait(timeout=interval)
                    break
                except subprocess.TimeoutExpired:
                    timeout -= interval
                    if timeout <= 0:
                        raise TimeoutError("utility timeout") from None
                    if renew:
                        renew()
        finally:
            if proc.poll() is None:
                proc.kill()
        if code:
            raise RuntimeError(f"{args[0]} failed ({code})")
        output.seek(0)
        return output.read().decode()


def pg_env(url, role):
    # Credentials come from PGPASSFILE. No passwords in argv or child logs.
    url = make_url(url)
    return {
        **{
            k: v
            for k, v in os.environ.items()
            if k in {"PATH", "LANG", "PGPASSFILE", "PGSSLMODE", "PGSSLROOTCERT", "TMPDIR"}
        },
        "PGHOST": url.host or url.query.get("host", "localhost"),
        "PGPORT": str(url.port or url.query.get("port", "5432")),
        "PGUSER": role,
        "PGDATABASE": url.database,
        "PGCONNECT_TIMEOUT": "5",
    }


def revision(dump):
    data = command("pg_restore", "-a", "-t", "alembic_version", "-f", "-", dump)
    if data.splitlines().count(REVISION) != 1:
        raise ValueError("unexpected Alembic revision")
    return REVISION


@contextmanager
def paused(factory):
    with factory.begin_service() as u:
        rec = u.recovery
        pause = rec.pause_gc(uuid4(), TTL)
        try:
            yield rec, pause
        finally:
            if not rec.release(pause):
                raise RuntimeError("GC lease lost")


def backup(factory, url, blobs, archive, version):
    backup_id = uuid4()
    name = f"{backup_id}.manifest"
    with tempfile.TemporaryDirectory() as work, paused(factory) as (rec, pause):

        def renew():
            rec.renew(pause, TTL)

        dump = Path(work).resolve() / "db.dump"
        ws = blobs.resolve() / "ws"
        if not blobs.is_dir() or ws.is_symlink() or (blobs / FLAG).exists():
            raise ValueError("invalid blob volume")
        with rec.hold_snapshot(pause) as snap:
            command(
                "pg_dump",
                "-Fc",
                "-n",
                "findocs",
                "--snapshot=" + snap.exported_id,
                "-f",
                dump,
                env=pg_env(url, "findocs_backup"),
                renew=renew,
                timeout=TTL,
            )
            finished = datetime.now(UTC)
            rev = revision(dump)
            checksum = sha256(dump)
            result = command(
                "restic",
                "backup",
                "--json",
                "--tag",
                "findocs-pair",
                dump,
                *([ws] if ws.exists() else []),
                renew=renew,
                timeout=TTL,
            )
            (summary,) = [
                r for r in map(json.loads, result.splitlines()) if r["message_type"] == "summary"
            ]
            sid = summary["snapshot_id"]
            if not re.fullmatch("[a-f0-9]{64}", sid):
                raise ValueError("invalid restic ID")
        with archive.lock():
            checkpoint, point = archive.checkpoint(factory, rec, pause)
            lease = rec.renew(pause, TTL)
            manifest = {
                "format": 1,
                "backup_id": backup_id,
                "source_id": point.source_id,
                "db_snapshot": snap.db_snapshot,
                "db_snapshot_at": snap.db_snapshot_at,
                "dump_finished_at": finished,
                "dump_sha256": checksum,
                "restic_snapshot_id": sid,
                "alembic_revision": rev,
                "app_version": version,
                "checkpoint": checkpoint,
                "dump_path": str(dump.relative_to("/")),
                "ws_path": str(ws.relative_to("/")),
                "pause": asdict(lease),
            }
            atomic(archive.root / name, archive.seal(manifest, name))
    return name


def read_manifest(archive, name, version):
    name = str(name)
    if Path(name).name != name:
        raise ValueError("manifest must be a basename")
    data = archive.read((archive.root / name).read_bytes(), name)
    if (
        data["format"] != 1
        or str(UUID(data["backup_id"])) + ".manifest" != name
        or data["alembic_revision"] != REVISION
        or data["app_version"] != version
        or not re.fullmatch("[a-f0-9]{64}", data["restic_snapshot_id"])
        or not re.fullmatch("[a-f0-9]{64}", data["dump_sha256"])
    ):
        raise ValueError("incompatible manifest")
    for key in ("ws_path", "dump_path"):
        path = Path(data[key])
        if path.is_absolute() or ".." in path.parts or not path.name:
            raise ValueError("unsafe archive path")
    return data


def retention_plan(archive):
    """Plan against authenticated complete pairs, never against uncommitted restic snapshots."""
    pairs = []
    for path in archive.root.glob("*.manifest"):
        row = archive.read(path.read_bytes(), path.name)
        if row["format"] != 1 or path.name != str(UUID(row["backup_id"])) + ".manifest":
            raise ValueError("invalid backup pair")
        when = datetime.fromisoformat(row["db_snapshot_at"]).astimezone(UTC)
        pairs.append((when, path.name, row["restic_snapshot_id"]))
    days, weeks, keep, expired = set(), set(), [], []
    for when, name, sid in sorted(pairs, reverse=True):
        day = when.date()
        week = day.isocalendar()[:2]
        daily = len(days) < 14 and day not in days
        weekly = len(weeks) < 4 and week not in weeks
        if daily or weekly:
            keep.append(name)
        else:
            expired.append({"manifest": name, "restic_snapshot_id": sid})
        days.add(day)
        weeks.add(week)
    return {"keep": keep, "expired": expired}


@dataclass(frozen=True)
class WorkspaceKey:
    workspace_id: UUID


def _missing(path):
    # Permission and I/O errors must never trigger a database repair.
    try:
        path.lstat()
    except FileNotFoundError:
        return True
    return False


def verify(factory, root, *, repair=False):
    if not root.is_dir() or root.is_symlink():
        raise ValueError("invalid blob root")
    with factory.begin_service() as u:
        refs = list(u.recovery.storage_refs())
    errors = []
    originals = set()
    missing_originals = []
    missing = []
    for ref in refs:
        path = root / ref.key
        if not path.resolve().is_relative_to(root.resolve()) or path.is_symlink():
            raise ValueError("unsafe blob path")
        if _missing(path):
            errors.append(ref.kind + "_missing")
            if ref.kind == "original":
                missing_originals.append(ref)
            else:
                missing.append(ref)
        elif (
            not path.is_file()
            or path.stat().st_size != ref.size_bytes
            or sha256(path) != ref.sha256
        ):
            errors.append(ref.kind + "_corrupt")
        elif ref.kind == "original":
            originals.add(ref.document_id)
    if repair:
        for ref in missing_originals:
            with factory.begin_service() as u:
                if u.recovery.mark_original_missing(ref):
                    # Roll back if the file reappeared while waiting for the document lock.
                    path = root / ref.key
                    if _missing(path):
                        u.commit()
        for ref in missing:
            if ref.document_id not in originals:
                continue
            with factory.begin_service() as u:
                ctx = WorkspaceKey(UUID(Path(ref.key).parts[1]))
                doc = u.documents.get(ctx, ref.document_id)
                if doc.active_run_id == ref.run_id and doc.reprocess_state in (None, "failed"):
                    u.documents.request_reprocess(u, ctx, ref.document_id)
                    u.commit()
    known = {r.key for r in refs}
    extra = sum(
        p.is_file() and p.relative_to(root).as_posix() not in known
        for p in (root / "ws").rglob("*")
    )
    return {"checked": len(refs), "errors": errors, "unreferenced": extra}


def marker(data, url):
    db = make_url(url)
    if not re.fullmatch("findocs_restore_[a-z0-9_]{1,36}", db.database or ""):
        raise ValueError("invalid restore target")
    if (db.host and "host" in db.query) or (db.port and "port" in db.query):
        raise ValueError("ambiguous connection options")
    if set(db.query) - {"host", "port", "sslmode", "sslrootcert", "connect_timeout"}:
        raise ValueError("unsupported connection options")
    pg = pg_env(db, "findocs_backup")
    return json.dumps([data["backup_id"], db.database, pg["PGHOST"], pg["PGPORT"]]).encode()


def restore(archive, data, url, root, target):
    # createdb without IF NOT EXISTS is essential. Never restore over any existing database.
    if (
        not re.fullmatch("findocs_restore_[a-z0-9_]{1,36}", target)
        or make_url(url).database != target
    ):
        raise ValueError("require a new named test database")
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    atomic(root / FLAG, b"incomplete")
    complete = marker(data, url)
    archive.verified(UUID(data["source_id"]), data["checkpoint"])
    admin = pg_env(url, os.environ["FINDOCS_BOOTSTRAP_USER"])
    with tempfile.TemporaryDirectory(dir=root) as work:
        command(
            "restic",
            "restore",
            data["restic_snapshot_id"],
            "--verify",
            "--target",
            work,
            timeout=TTL,
        )
        dump = Path(work) / data["dump_path"]
        if sha256(dump) != data["dump_sha256"] or revision(dump) != data["alembic_revision"]:
            raise ValueError("dump mismatch")
        ws = Path(work) / data["ws_path"]
        if ws.exists():
            shutil.move(ws, root / "ws")
        command("createdb", "--maintenance-db=postgres", target, env=admin)
        script = Path(__file__).resolve().parents[3] / "database" / "00_bootstrap.sql"
        command("psql", "-X", "-v", "ON_ERROR_STOP=1", "-f", script, env=admin)
        # bootstrap owns the schema, so omit only CREATE SCHEMA from the archive TOC.
        toc = command("pg_restore", "-l", dump)
        listing = Path(work) / "toc"
        listing.write_text(
            "\n".join(line for line in toc.splitlines() if " SCHEMA - findocs " not in line) + "\n"
        )
        command(
            "pg_restore",
            "--exit-on-error",
            "--single-transaction",
            "--no-owner",
            "--role=findocs_owner",
            "-L",
            listing,
            "-d",
            target,
            dump,
            env=pg_env(url, "findocs_migrator"),
            timeout=TTL,
        )
    atomic(root / FLAG, complete)


def replay(factory, archive, data, root, *, open_service=False):
    flag = root / FLAG
    with archive.lock():
        with factory.begin_service() as u:
            url = u.conn.engine.url
            if flag.read_bytes() != marker(data, url):
                raise ValueError("wrong restore marker")
        current = command(
            "pg_dump", "-a", "-t", "findocs.alembic_version", env=pg_env(url, "findocs_backup")
        )
        if current.splitlines().count(data["alembic_revision"]) != 1:
            raise ValueError("restored database revision mismatch")
        point, events = archive.verified(UUID(data["source_id"]), data["checkpoint"])
        with factory.begin_service() as u:
            count = u.recovery.replay(data["db_snapshot"], point, events)
            u.commit()
        checks = verify(factory, root)
        if open_service:
            if checks["errors"]:
                raise RuntimeError("storage verification failed")
            saved = data["pause"]
            with factory.begin_service() as u:
                u.recovery.release(
                    Pause(
                        UUID(saved["owner"]), saved["fence"], datetime.fromisoformat(saved["until"])
                    )
                )
                u.recovery.rotate_source()
                u.commit()
            flag.unlink()
            sync_dir(root)
        return dict(
            applied=count,
            skipped=len(events) - count,
            uncertain_since=point.checked_at.isoformat(),
            **checks,
        )
