"""Local-only probes for a single dedicated benchmark process."""

import json
import time
from contextlib import contextmanager
from threading import Event, Thread
from unittest.mock import patch
from urllib.request import ProxyHandler, build_opener

from app import metrics


@contextmanager
def stage_times(log):
    """Keep actual stage timings. Histograms alone cannot recover sample percentiles."""
    observe = metrics.observe

    @contextmanager
    def capture(metric):
        name = {metrics.generation: "generation", metrics.retrieval: "retrieval"}.get(metric)
        start = time.monotonic()
        status = 500
        try:
            with observe(metric):
                yield
            status = 200
        finally:
            if name:
                log(name, start, status)

    with patch.object(metrics, "observe", capture):
        yield


def ollama_info(cfg):
    if cfg.llm_provider != "ollama":
        return {}
    if cfg.ollama_base_url.host not in ("127.0.0.1", "localhost"):
        raise ValueError("the benchmark requires local Ollama")
    opener = build_opener(ProxyHandler({}))

    def get(path):
        url = str(cfg.ollama_base_url).rstrip("/") + "/api/" + path
        with opener.open(url, timeout=5) as reply:
            return json.load(reply)

    tag = cfg.llm_model
    model = next((m for m in get("tags")["models"] if m["name"].casefold() == tag.casefold()), None)
    if not model:
        raise ValueError("configured model not present in the local Ollama instance")
    return {
        "ollama_version": get("version")["version"],
        "model": tag,
        "digest": model["digest"],
        "initially_loaded": any(m["digest"] == model["digest"] for m in get("ps")["models"]),
    }


@contextmanager
def resource_samples(processes):
    """Measure peak RSS and CPU time per process tree. Never include argv, paths or PIDs."""
    import psutil

    done = Event()
    totals = {key: {"rss_peak_mib": 0.0, "cpu_seconds": 0.0, "samples": 0} for key in processes}
    last = {}

    def collect():
        for name, (proc, include_children) in processes.items():
            try:
                procs = [proc] + (proc.children(recursive=True) if include_children else [])
            except (psutil.Error, OSError):
                continue
            rss = 0
            for child in procs:
                try:
                    rss += child.memory_info().rss
                    cpu = child.cpu_times()
                except (psutil.Error, OSError):
                    continue
                key = (name, child)
                current = cpu.user + cpu.system
                totals[name]["cpu_seconds"] += max(0, current - last.get(key, current))
                last[key] = current
            values = totals[name]
            values["rss_peak_mib"] = max(values["rss_peak_mib"], rss / 2**20)
            values["samples"] += 1

    def sample():
        while not done.wait(0.25):
            collect()

    start = time.monotonic()
    collect()
    thread = Thread(target=sample, daemon=True)
    thread.start()
    try:
        yield totals
    finally:
        done.set()
        thread.join()
        collect()
        duration = time.monotonic() - start
        for values in totals.values():
            values["cpu_percent"] = round(100 * values["cpu_seconds"] / duration, 2)
