"""One private registry per process. Only the worker samples shared DB gauges."""

import json
import logging
import shutil
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from time import monotonic
from uuid import UUID

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, start_http_server

registry = CollectorRegistry()
requests = Counter("http_requests", "Requests", ["route", "method", "status"], registry=registry)
latency = Histogram(
    "http_request_duration_seconds",
    "Time until response headers",
    ["route", "method", "status"],
    registry=registry,
)
retrieval = Histogram(
    "retrieval_duration_seconds", "Including query preparation", ["result"], registry=registry
)
generation = Histogram("llm_duration_seconds", "Generation", ["result"], registry=registry)
inconsistent = Counter("llm_inconsistent", "Invalid model outputs", registry=registry)
degraded = Counter("retrieval_degraded", "Hybrid fallback", registry=registry)
failures = Counter("jobs_failed", "Final worker errors", ["kind", "error_code"], registry=registry)
lag = Gauge(
    "deletion_journal_export_lag_seconds", "Oldest known pending deletion", registry=registry
)
export_ok = Gauge("deletion_journal_export_ok", "Last delivery successful", registry=registry)


def event(logger, level, code, request_id=None):
    data = {
        "ts": datetime.now(UTC).isoformat(),
        "level": logging.getLevelName(level),
        "error_code": code,
    }
    if request_id:
        data["request_id"] = request_id
    with suppress(Exception):
        logger.log(level, json.dumps(data))


def failed_job(kind, code):
    from app.repositories.monitoring import _CODES

    if kind not in {"process_document", "embed_backfill", "purge_document", "purge_workspace"}:
        kind = "unknown"
    with suppress(Exception):
        failures.labels(kind, code if code in _CODES else "unknown").inc()


def increment(counter):
    with suppress(Exception):
        counter.inc()


@contextmanager
def observe(metric):
    start = monotonic()
    result = "error"
    try:
        yield
        result = "ok"
    finally:
        with suppress(Exception):
            metric.labels(result).observe(monotonic() - start)


def record_http(request, status, seconds):
    route = getattr(request.scope.get("route"), "path", "<unmatched>")
    method = (
        request.method
        if request.method in {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
        else "OTHER"
    )
    codes = f"{status // 100}xx" if 100 <= status < 600 else "other"
    with suppress(Exception):
        requests.labels(route, method, codes).inc()
        latency.labels(route, method, codes).observe(seconds)
    session = getattr(request.state, "session", None)
    fields = {
        "ts": datetime.now(UTC).isoformat(),
        "level": "INFO",
        "request_id": request.state.request_id,
        "route": route,
        "method": method,
        "status": status,
        "duration_ms": round(seconds * 1000, 2),
        "user_id": getattr(session, "user_id", None),
        "workspace_id": request.path_params.get("workspace_id"),
        "error_code": getattr(request.state, "error_code", None),
    }
    # Never include an unvalidated path parameter.
    if not isinstance(fields["workspace_id"], UUID):
        fields.pop("workspace_id")
    with suppress(Exception):
        logging.getLogger("uvicorn.error.findocs").info(json.dumps(fields, default=str))


class WorkerGauges:
    def __init__(self, factory, root):
        self.factory, self.root = factory, root

    def collect(self):
        from prometheus_client.core import GaugeMetricFamily

        try:
            with self.factory.begin_service() as uow:
                stats = uow.monitoring.queue_stats()
            free = shutil.disk_usage(self.root).free
        except Exception:
            yield GaugeMetricFamily("worker_sample_ok", "Worker sample available", value=0)
            return
        yield GaugeMetricFamily("worker_sample_ok", "Worker sample available", value=1)
        yield GaugeMetricFamily("disk_free_bytes", "Blob volume free space", value=free)
        yield GaugeMetricFamily("queue_depth", "Queued including delayed", value=stats.depth)
        yield GaugeMetricFamily(
            "oldest_job_age_seconds", "Oldest runnable", value=stats.oldest_wait_seconds
        )
        errors = GaugeMetricFamily(
            "queue_failed", "Current terminal failures", labels=["error_code"]
        )
        for code, count in stats.failed_by_code.items():
            errors.add_metric([code], count)
        yield errors


@contextmanager
def scrape(port, collector=None):
    server = None
    if port:
        try:
            if collector:
                registry.register(collector)
            server, _ = start_http_server(port, addr="127.0.0.1", registry=registry)
        except Exception:
            logging.getLogger(__name__).warning("metrics_unavailable")
    try:
        yield
    finally:
        if server:
            server.shutdown()
            server.server_close()
        if port and collector:
            with suppress(KeyError):
                registry.unregister(collector)
