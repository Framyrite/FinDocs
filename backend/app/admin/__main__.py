"""python -m app.admin --help"""

import argparse
import json
import logging
import os
import time
from pathlib import Path
from uuid import UUID

from sqlalchemy.engine import make_url

from app import metrics
from app.admin.journal import Journal
from app.admin.recovery import (
    WorkspaceKey,
    backup,
    paused,
    read_manifest,
    replay,
    restore,
    retention_plan,
    verify,
)
from app.core.alpha_config import AlphaSettings
from app.domain.exceptions import ConflictError
from app.repositories.db import create_db_engine
from app.repositories.uow import UnitOfWorkFactory
from app.retrieval.providers import profile


def arguments():
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="action", required=True)
    register = sub.add_parser("register")
    register.add_argument("--model", type=int, required=True)
    register.add_argument("--name", required=True)
    register.add_argument("--revision", required=True)
    for action in ("embed_backfill", "activate", "cancel_build", "missing_count"):
        sub.add_parser(action).add_argument("--model", type=int, required=True)
    reindex = sub.add_parser("reindex").add_mutually_exclusive_group(required=True)
    reindex.add_argument("--model", type=int)
    reindex.add_argument("--pipeline-version", type=int, choices=[1])
    sub.add_parser("backup")
    sub.add_parser("retention-plan")
    export = sub.add_parser("export-deletions")
    export.add_argument("--from-db", action="store_true", required=True)
    export.add_argument("--watch", action="store_true")
    reset = sub.add_parser("restore")
    reset.add_argument("--manifest", required=True)
    reset.add_argument("--new-test-database", required=True)
    apply = sub.add_parser("reapply-deletions")
    apply.add_argument("--manifest", required=True)
    apply.add_argument("--open-service", action="store_true")
    check = sub.add_parser("verify-storage").add_mutually_exclusive_group(required=True)
    check.add_argument("--check", action="store_true")
    check.add_argument("--repair", action="store_true")
    return p.parse_args()


def reprocess(factory):
    with factory.begin_service() as u:
        refs = [r for r in u.recovery.storage_refs() if r.run_id]
    queued = 0
    for ref in refs:
        key = WorkspaceKey(UUID(ref.key.split("/")[1]))
        try:
            with factory.begin_service() as u:
                doc = u.documents.get(key, ref.document_id)
                if doc.active_run_id == ref.run_id and doc.reprocess_state in (None, "failed"):
                    u.documents.request_reprocess(u, key, doc.id)
                    u.commit()
                    queued += 1
        except ConflictError as exc:
            if exc.code != "document_processing":
                raise
    return {"queued": queued, "skipped": len(refs) - queued}


def models(factory, cfg, args):
    if args.action == "reindex" and args.pipeline_version:
        return reprocess(factory)
    mid = args.model
    if not 1 <= mid <= 32767:
        raise ValueError("invalid model id")
    if args.action == "register":
        spec = profile(cfg.embedding_dir / str(mid), mid, args.name, args.revision)
    with factory.begin_service() as u:
        if args.action == "register":
            u.embeddings.register(spec)
        elif args.action in ("reindex", "embed_backfill"):
            u.embeddings.start_build(mid)
        elif args.action == "activate":
            u.embeddings.activate(mid)
        elif args.action == "cancel_build":
            u.embeddings.cancel_build(mid)
        result = {"model_id": mid, "missing": u.embeddings.missing_count(mid)}
        u.commit()
        return result


def export(factory, archive):
    with archive.lock(), paused(factory) as (rec, pause):
        name, point = archive.checkpoint(factory, rec, pause)
    return {"checkpoint": name, "count": point.count}


def watch(engine, factory, archive):
    while True:
        try:
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
                conn.exec_driver_sql("LISTEN findocs_deletions")
                while True:
                    with archive.lock():
                        archive.drain(factory)
                    export(factory, archive)
                    notifications = conn.connection.driver_connection.notifies(
                        timeout=60, stop_after=1
                    )
                    next(notifications, None)
                    notifications.close()
        except Exception:
            metrics.export_ok.set(0)
            metrics.event(logging.getLogger(__name__), logging.WARNING, "journal_export_failed")
            time.sleep(5)


def execute(factory, engine, cfg, args, url):
    action = args.action
    if action in ("backup", "verify-storage", "restore", "reapply-deletions") and (
        "FINDOCS_BLOB_DIR" not in os.environ or not cfg.blob_dir.is_absolute()
    ):
        raise ValueError("set an explicit absolute blob root")
    if action == "verify-storage":
        return verify(factory, cfg.blob_dir, repair=args.repair)
    if action not in (
        "retention-plan",
        "backup",
        "export-deletions",
        "restore",
        "reapply-deletions",
    ):
        return models(factory, cfg, args)
    archive = Journal(
        Path(os.environ["FINDOCS_ARCHIVE_DIR"]),
        Path(os.environ["FINDOCS_ARCHIVE_KEY_FILE"]).read_bytes(),
    )
    if action == "retention-plan":
        with archive.lock():
            return retention_plan(archive)
    if action == "export-deletions":
        if args.watch:
            with metrics.scrape(cfg.metrics_port):
                watch(engine, factory, archive)
        return export(factory, archive)
    version = os.environ["FINDOCS_APP_VERSION"].strip()
    if not version:
        raise ValueError("require application version")
    if action == "backup":
        return {"manifest": backup(factory, url, cfg.blob_dir, archive, version)}
    data = read_manifest(archive, args.manifest, version)
    if action == "restore":
        restore(archive, data, url, cfg.blob_dir, args.new_test_database)
        return {"restore_in_progress": True}
    return replay(factory, archive, data, cfg.blob_dir, open_service=args.open_service)


def main():
    args = arguments()
    os.umask(0o077)
    logging.basicConfig(format="%(message)s")
    cfg = AlphaSettings()
    url = cfg.worker_database_url.get_secret_value()
    if make_url(url).username != "findocs_worker":
        raise SystemExit("Require the worker connection")
    engine = create_db_engine(url)
    try:
        result = execute(UnitOfWorkFactory(engine, engine), engine, cfg, args, url)
        print(json.dumps(result))
        if result.get("errors"):
            raise SystemExit(1)
    finally:
        engine.dispose()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        raise SystemExit("Admin operation failed: " + type(exc).__name__) from None
