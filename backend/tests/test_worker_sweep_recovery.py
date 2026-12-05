from unittest.mock import Mock

from app.worker import run_iteration


def test_failed_sweep_does_not_stop_queue(monkeypatch):
    monkeypatch.setattr("app.worker.time.monotonic", lambda: 100.0)
    worker = Mock()
    worker.sweep.side_effect = RuntimeError("maintenance failed")
    worker.run_one.return_value = True

    next_sweep = run_iteration(worker, 30, 0)
    assert next_sweep == 160.0
    worker.run_one.assert_called_once_with()

    run_iteration(worker, 30, next_sweep)
    assert worker.sweep.call_count == 1
    assert worker.run_one.call_count == 2


def test_failed_job_preserves_sweep_schedule(monkeypatch):
    monkeypatch.setattr("app.worker.time.monotonic", lambda: 100.0)
    monkeypatch.setattr("app.worker.time.sleep", lambda _: None)
    worker = Mock()
    worker.run_one.side_effect = RuntimeError("queue failed")

    next_sweep = run_iteration(worker, 30, 0)
    run_iteration(worker, 30, next_sweep)

    assert next_sweep == 160.0
    assert worker.sweep.call_count == 1
    assert worker.run_one.call_count == 2


def test_maintenance_failure_does_not_block_independent_tasks(monkeypatch, caplog):
    from app.worker import Worker

    worker = Worker(Mock(), Mock())
    worker.reap = Mock()
    worker.retention = Mock(side_effect=RuntimeError("private document text"))
    worker.recover_chats = Mock()
    gc = Mock()
    monkeypatch.setattr("app.worker.BlobGarbageCollector", lambda: gc)
    worker.sweep(90)
    worker.reap.assert_called_once()
    worker.recover_chats.assert_called_once_with(90)
    gc.cleanup_batch.assert_called_once()
    assert "RuntimeError" in caplog.text
    assert "private document text" not in caplog.text
