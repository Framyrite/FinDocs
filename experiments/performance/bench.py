"""Disposable, local ASGI+PostgreSQL baseline. No live HTTP target."""

import argparse
import io
import json
import math
import os
import re
import secrets
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from statistics import median
from threading import Barrier
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy.engine import make_url

from app import metrics
from app.alpha_pg import create_postgres_app
from app.core.alpha_config import AlphaSettings
from app.repositories.blobs import LocalBlobStorage
from app.repositories.db import create_db_engine
from app.repositories.uow import UnitOfWorkFactory
from app.worker import Worker

if __package__:
    from .instrumentation import ollama_info, resource_samples, stage_times
else:
    from instrumentation import ollama_info, resource_samples, stage_times


def sample(i, pages=1):
    from docx import Document
    from reportlab.pdfgen.canvas import Canvas

    fmt = ("txt", "pdf", "docx")[i % 3]
    text = f"Course {i}. Library: return books within 14 days."
    if fmt == "txt":
        return fmt, "\n".join([text] * pages).encode()
    out = io.BytesIO()
    if fmt == "pdf":
        c = Canvas(out)
        for n in range(pages):
            c.drawString(40, 700, text if pages == 1 else f"{text} Page {n + 1}")
            c.showPage()
        c.save()
    else:
        doc = Document()
        for n in range(pages):
            if n:
                doc.add_page_break()
            doc.add_paragraph(text)
        doc.save(out)
    return fmt, out.getvalue()


def summarize(rows):
    for name in sorted({r["op"] for r in rows}):
        matched = [r for r in rows if r["op"] == name]
        times = sorted(r["ms"] for r in matched)
        yield {
            "op": name,
            "n": len(times),
            "p50": median(times),
            "p95": times[math.ceil(0.95 * len(times)) - 1],
            "errors": sum(not 200 <= r["status"] < 300 for r in matched),
            "limited": sum(r["status"] == 429 for r in matched),
        }


def stop_worker(child):
    if child.poll() is None:
        child.terminate()
        try:
            child.wait(timeout=10)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()


def run(args):
    app_url = os.environ["FINDOCS_TEST_APP_DATABASE_URL"]
    worker_url = os.environ["FINDOCS_TEST_WORKER_DATABASE_URL"]
    urls = [make_url(u) for u in (app_url, worker_url)]
    if not re.fullmatch("findocs_bench_[a-z0-9_]+", args.disposable) or not all(
        u.database == args.disposable
        and set(u.query) <= {"host", "port"}
        and u.host in (None, "localhost", "127.0.0.1")
        and str(u.query.get("host", "/")).startswith("/")
        for u in urls
    ):
        raise SystemExit("Require the same explicit local disposable DB")
    if [u.username for u in urls] != ["findocs_app", "findocs_worker"] or any(
        (u.host, u.port, u.query) != (urls[0].host, urls[0].port, urls[0].query) for u in urls
    ):
        raise SystemExit("Require the standard roles on the same host")
    import psutil

    cfg = AlphaSettings(
        _env_file=None,
        env="test",
        database_url=app_url,
        worker_database_url=worker_url,
        blob_dir=args.out / "blobs",
        cursor_secret=secrets.token_urlsafe(),
        llm_provider=args.llm,
        retriever=args.mode,
        auth_mode="accounts",
        metrics_port=0,
    )
    if args.repeats < 1:
        raise ValueError("repeats must be positive")
    model = ollama_info(cfg)
    args.out.mkdir(parents=True, exist_ok=False)
    rows = []
    proc = psutil.Process()
    proc.cpu_percent()
    started = time.monotonic()

    def log(op, t, status, **extra):
        rows.append(dict(op=op, ms=round(1000 * (time.monotonic() - t), 3), status=status, **extra))

    def call(c, op, method, path, **kwargs):
        t = time.monotonic()
        try:
            r = c.request(method, path, **kwargs)
        except Exception as exc:
            log(op, t, 0, kind=type(exc).__name__)
            raise
        extra = {}
        if op.startswith("answer_") and r.is_success:
            answer = r.json()["assistant_message"]
            extra.update(
                sources=len(answer["sources"]),
                degraded=answer.get("meta", {}).get("degraded", False),
            )
        log(op, t, r.status_code, **extra)
        return r

    with ExitStack() as stack:
        engine = create_db_engine(worker_url)
        stack.callback(engine.dispose)
        factory = UnitOfWorkFactory(engine, engine)
        processes = {}
        if args.worker_process:
            child_env = {k: v for k, v in os.environ.items() if not k.startswith("FINDOCS_")}
            child_env.update(
                FINDOCS_ENV="test",
                FINDOCS_BLOB_DIR=str(cfg.blob_dir.resolve()),
                FINDOCS_WORKER_DATABASE_URL=worker_url,
                FINDOCS_EMBEDDING_DIR=str(cfg.embedding_dir.resolve()),
                FINDOCS_EMBEDDING_PROVIDER=cfg.embedding_provider,
                FINDOCS_METRICS_PORT="0",
            )
            child = subprocess.Popen([sys.executable, "-m", "app.worker"], env=child_env)
            stack.callback(stop_worker, child)
            processes["worker"] = (psutil.Process(child.pid), True)
            processes["api"] = (proc, False)
            worker = None
        else:
            worker = Worker(factory, LocalBlobStorage(cfg.blob_dir), cfg)
            stack.callback(worker.providers.close)
            processes["api_worker"] = (proc, True)
        if args.ollama_pid:
            server_proc = psutil.Process(args.ollama_pid)
            if args.llm != "ollama" or server_proc.name().lower() != "ollama":
                raise ValueError("expected a dedicated Ollama process")
            processes["ollama"] = (server_proc, True)
        resources = stack.enter_context(resource_samples(processes))
        stack.enter_context(stage_times(log))
        app = create_postgres_app(cfg)
        server = stack.enter_context(TestClient(app, base_url="https://testserver"))
        users = []
        try:
            for _ in range(5):
                c = TestClient(
                    app, base_url="https://testserver", headers={"Origin": "http://localhost:5173"}
                )
                c.portal = server.portal
                stack.callback(c.close)
                password = secrets.token_urlsafe(24)
                r = call(
                    c,
                    "register",
                    "POST",
                    "/api/v1/auth/register",
                    json={
                        "email": f"load-{uuid4()}@example.test",
                        "display_name": "Bench",
                        "password": password,
                    },
                )
                r.raise_for_status()
                c.headers["x-csrf-token"] = r.json()["csrf_token"]
                ws = "/api/v1/workspaces/" + r.json()["personal_workspace_id"]
                stack.callback(
                    call, c, "cleanup", "DELETE", "/api/v1/users/me", json={"password": password}
                )
                chat = call(c, "create", "POST", ws + "/chats", json={}).json()["id"]
                users.append((c, ws, ws + "/chats/" + chat + "/messages"))
            targets = {}
            for i in range(5 if args.rel05 else args.count):
                k = i % 5
                c, ws, _ = users[k]
                fmt, payload = sample(i, args.pages)
                t = time.monotonic()
                r = call(
                    c,
                    "upload",
                    "POST",
                    ws + "/documents",
                    files={"file": (f"sample{i}.{fmt}", payload)},
                )
                if r.status_code == 429:
                    time.sleep(int(r.headers.get("retry-after", 60)) + 1)
                    r = call(
                        c,
                        "retry",
                        "POST",
                        ws + "/documents",
                        files={"file": (f"sample{i}.{fmt}", payload)},
                    )
                r.raise_for_status()
                doc = ws + "/documents/" + r.json()["id"]
                with factory.begin_service() as u:
                    queue = u.monitoring.queue_stats()
                state = "timeout"
                while time.monotonic() - t < 240:
                    if worker:
                        worker.run_one()
                    elif child.poll() is not None:
                        raise RuntimeError("standalone worker exited")
                    state = c.get(doc).json()["status"]
                    if state in ("ready", "error"):
                        break
                    time.sleep(0.1)
                log(
                    "ready_" + fmt,
                    t,
                    200 if state == "ready" else 500,
                    bytes=len(payload),
                    pages=args.pages if fmt == "pdf" else None,
                    depth=queue.depth,
                    age=queue.oldest_wait_seconds,
                )
                if state != "ready":
                    raise RuntimeError("processing failed")
                targets.setdefault(k, doc)

            def session(k, phase):
                c, ws, messages = users[k]
                page = call(
                    c, "list", "GET", ws + "/documents", params={"limit": 5, "status": "ready"}
                )
                if cursor := page.json().get("next_cursor"):
                    call(
                        c,
                        "cursor",
                        "GET",
                        ws + "/documents",
                        params={"limit": 5, "status": "ready", "cursor": cursor},
                    )
                call(c, "preview", "GET", targets[k] + "/preview")
                call(
                    c,
                    phase,
                    "POST",
                    messages,
                    json={
                        "client_message_id": str(uuid4()),
                        "question": "When must I return library books?",
                        "scope": {"type": "workspace"},
                        "use_history": False,
                    },
                )

            if args.rel05:
                # Distinct chats isolate the per-user limiter from the per-chat lock.
                c, ws, _ = users[0]
                chats = [
                    ws
                    + "/chats/"
                    + call(c, "create", "POST", ws + "/chats", json={}).json()["id"]
                    + "/messages"
                    for _ in range(20)
                ]
                barrier = Barrier(23, timeout=30)

                def load(i):
                    k = 0 if i < 20 else i - 19
                    client, space, messages = users[k]
                    barrier.wait()
                    if i == 22:
                        return call(
                            client,
                            "parallel_upload",
                            "POST",
                            space + "/documents",
                            files={"file": ("parallel.txt", b"Extra synthetic upload")},
                        )
                    return call(
                        client,
                        "same_user" if k == 0 else "other_user",
                        "POST",
                        chats[i] if k == 0 else messages,
                        json={
                            "client_message_id": str(uuid4()),
                            "question": "When must I return library books?",
                            "scope": {"type": "workspace"},
                            "use_history": False,
                        },
                    )

                with ThreadPoolExecutor(max_workers=23) as pool:
                    list(pool.map(load, range(23)))
                return

            with ThreadPoolExecutor(max_workers=5) as pool:
                for n in (1, 3, 5):
                    for rep in range(args.repeats + 1):
                        phase = f"answer_{n}_" + ("warm" if rep else "first")
                        list(pool.map(lambda i, phase=phase: session(i, phase), range(n)))
        finally:
            stack.close()
            result = {
                "resources": resources,
                "model": model,
                "seconds": time.monotonic() - started,
                "mode": args.mode,
                "llm": args.llm,
                "rss_mb": proc.memory_info().rss / 2**20,
                "cpu_percent": proc.cpu_percent(),
                "summary": list(summarize(rows)),
                "samples": rows,
                "stages": {
                    s.name + str(s.labels): s.value
                    for m in metrics.registry.collect()
                    for s in m.samples
                    if s.name.endswith(("_sum", "_count")) and not s.name.startswith("http")
                },
            }
            (args.out / "samples.json").write_text(json.dumps(result, indent=2))
            print(result["summary"])


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--disposable", required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument(
        "--rel05",
        action="store_true",
        help="20+2 questions and one parallel upload, 5 seed documents",
    )
    p.add_argument("--count", type=int, choices=(50, 500), default=50)
    p.add_argument("--repeats", type=int, default=3)
    p.add_argument("--pages", type=int, choices=range(1, 21), default=1)
    p.add_argument("--worker-process", action="store_true")
    p.add_argument("--ollama-pid", type=int)
    p.add_argument("--llm", choices=("mock", "ollama"), default="mock")
    p.add_argument("--mode", choices=("lexical", "fts", "vector", "hybrid"), default="lexical")
    run(p.parse_args())
