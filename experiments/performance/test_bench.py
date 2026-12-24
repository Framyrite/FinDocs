from types import SimpleNamespace

import pytest
from experiments.performance.bench import run, summarize


def test_percentiles_keep_timeouts_and_rejections():
    rows = [{"op": "query", "ms": i, "status": code} for i, code in enumerate([200, 429, 0], 1)]
    assert list(summarize(rows)) == [
        {"op": "query", "n": 3, "p50": 2, "p95": 3, "errors": 2, "limited": 1}
    ]


def test_refuse_non_test_database(monkeypatch):
    for role in ("APP", "WORKER"):
        monkeypatch.setenv(
            f"FINDOCS_TEST_{role}_DATABASE_URL",
            f"postgresql://findocs_{role.lower()}@localhost/findocs",
        )
    with pytest.raises(SystemExit):
        run(SimpleNamespace(disposable="findocs"))
