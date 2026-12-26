import asyncio
from dataclasses import replace
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from prometheus_client import generate_latest
from test_a8_embeddings import MODEL, V

from app import metrics
from app.alpha_pg import create_postgres_app
from app.core.alpha_config import AlphaSettings
from app.domain.chats import ResolvedScope, ScopeDocument, WorkspaceScope
from app.domain.common import AccessContext
from app.domain.exceptions import IntegrityViolation
from app.domain.gamma_contracts import EmbeddingError, RetrievedChunk
from app.domain.processing import Anchor
from app.retrieval.gamma import GammaRetriever, prepare, rrf
from app.retrieval.providers import Providers, checked_vector
from app.services.chat_generation import GenerationLimit
from app.services.errors import ServiceError


@pytest.fixture
def providers():
    service = Providers(AlphaSettings(_env_file=None, env="test", embedding_provider="mock"))
    yield service
    service.close()


def test_mock_rejected_on_stand():
    with pytest.raises(ValueError, match="MockEmbedding"):
        AlphaSettings(_env_file=None, env="stand", embedding_provider="mock")


def test_input_limits_and_prefix(providers):
    model = providers.get(replace(MODEL, max_batch=2, max_tokens=5, query_prefix="query: "))
    assert model.embed_documents([]) == ()
    docs = model.embed_documents(["a", "b"])
    assert docs[0] == model.embed_documents(["a"])[0] and docs[0] != docs[1]
    assert model.embed_query("a b") == model.embed_documents(["query: a b"])[0]
    for code, fn in [
        ("empty_input", lambda: model.embed_query(" ")),
        ("batch_too_large", lambda: model.embed_documents(["x"] * 3)),
        ("input_too_long", lambda: model.embed_query("a b c")),
    ]:
        with pytest.raises(EmbeddingError, match=code):
            fn()


@pytest.mark.parametrize(
    "bad",
    [
        V[:-1],
        (0.0,) * 384,
        (1e-50,) * 384,
        (float("inf"),) * 384,
        (float("nan"),) * 384,
        (1e40,) * 384,
        (1.0,) * 384,
    ],
)
def test_bad_vectors(bad):
    with pytest.raises(EmbeddingError, match="invalid_output"):
        checked_vector(bad, MODEL)


@pytest.mark.parametrize("rows", [[], [(1, V)], [(0, V), (1, V)]])
def test_malformed_batch(providers, rows):
    provider = providers.get(MODEL)
    provider.encoder = SimpleNamespace(tokens=lambda t: 1, encode=lambda texts: rows)
    with pytest.raises(EmbeddingError, match="invalid_output"):
        provider.embed_query("x")


def test_late_result_does_not_free_slot(providers):
    started, finish = Event(), Event()

    def encode(texts):
        started.set()
        finish.wait(3)
        return [(0, V)]

    model = providers.get(replace(MODEL, timeout_ms=50))
    model.encoder = SimpleNamespace(tokens=lambda t: 2, encode=encode)
    try:
        with pytest.raises(EmbeddingError, match="timeout"):
            model.embed_query("x")
        assert started.is_set()
        with pytest.raises(EmbeddingError, match="timeout"):
            providers.get(replace(MODEL, model_id=2, timeout_ms=10)).embed_query("x")
    finally:
        finish.set()


@pytest.fixture
def scope():
    from datetime import UTC, datetime

    doc = ScopeDocument(uuid4(), uuid4(), "name", "txt")
    return ResolvedScope(uuid4(), WorkspaceScope(), (doc,), 1, datetime.now(UTC))


def hit(scope, n):
    doc = scope.documents[0]
    return RetrievedChunk(
        UUID(int=n),
        uuid4(),
        doc.document_id,
        doc.run_id,
        n,
        "text",
        0,
        4,
        Anchor("txt"),
        0.5,
        n,
        "fts",
    )


def test_fusion_tie_and_empty_branch(scope):
    a, b = hit(scope, 1), hit(scope, 2)
    result = rrf((b, a), (a, b))
    assert [r.chunk_id for r in result] == [a.chunk_id, b.chunk_id]
    assert result[0].score == result[1].score == 1 / 61 + 1 / 62
    assert rrf((), (a,))[0].rank == 1
    assert not rrf((), ())


@pytest.mark.parametrize("code", ["unavailable", "timeout", "input_too_long"])
def test_degradation_and_vector_error(scope, code):
    providers = Mock()
    providers.get.return_value.embed_query.side_effect = EmbeddingError(code)
    p = prepare(providers, "hybrid", "q", scope, MODEL)
    ctx = AccessContext(uuid4(), scope.workspace_id, "editor", "active")
    u = Mock()
    u.embeddings.fts.return_value = (hit(scope, 1),)
    before = metrics.degraded._value.get()
    result = GammaRetriever().search(u, ctx, "q", scope, 3, prepared=p)
    assert result.degraded and result.retriever == "fts" and result.embedding_model_id is None
    assert metrics.degraded._value.get() == before + 1
    u.embeddings.fts.assert_called_once_with(ctx, scope, "q", 3)
    u.embeddings.vector.assert_not_called()
    with pytest.raises(ServiceError) as error:
        prepare(providers, "vector", "q", scope, MODEL)
    assert error.value.code == (
        "validation_error" if code == "input_too_long" else "service_unavailable"
    )


def test_bad_profile_cannot_degrade(scope):
    providers = Mock()
    providers.get.return_value.embed_query.return_value = [0.0]
    with pytest.raises(ServiceError) as error:
        prepare(providers, "hybrid", "q", scope, MODEL)
    assert error.value.code == "service_unavailable"


def test_reject_mismatch_foreign_neighbors_and_sql_failure(scope, providers):
    u = Mock()
    p = prepare(providers, "hybrid", "q", scope, MODEL)
    ctx = AccessContext(uuid4(), scope.workspace_id, "owner", "active")
    search = GammaRetriever().search
    for bad in (
        replace(p, text="other"),
        replace(p, model_id=2),
        replace(p, scope=replace(scope, workspace_id=uuid4())),
    ):
        with pytest.raises(IntegrityViolation):
            search(u, ctx, "q", scope, 3, prepared=bad)
    assert u.mock_calls == []
    u.embeddings.fts.return_value = (hit(scope, 1),)
    u.embeddings.vector.return_value = ()
    u.processing.chunks_for_scope.return_value = (replace(hit(scope, 2), run_id=uuid4()),)
    with pytest.raises(IntegrityViolation):
        search(u, ctx, "q", scope, 3, prepared=p)
    u.embeddings.vector.side_effect = RuntimeError("database down")
    with pytest.raises(RuntimeError):
        search(u, ctx, "q", scope, 3, prepared=p)


def test_metrics_isolated(tmp_path, monkeypatch):
    cfg = AlphaSettings(
        _env_file=None,
        env="test",
        blob_dir=tmp_path,
        cursor_secret="tmp",
        database_url="postgresql+psycopg://findocs_app@localhost/test",
    )
    with TestClient(create_postgres_app(cfg)) as c:
        assert c.get("/metrics").status_code == 404
        assert c.post(f"/api/v1/workspaces/{uuid4()}/search").status_code == 404
        assert c.get("/api/health?secret=hidden").status_code == 200
        assert c.get("/api/v1/secret-uuid").status_code == 404
        report = generate_latest(metrics.registry)
        assert b"http_request_duration_seconds_bucket" in report
        assert b"secret-uuid" not in report and b"hidden" not in report
        monkeypatch.setattr(metrics.requests, "labels", Mock(side_effect=RuntimeError))
        assert c.get("/api/health").status_code == 200
        (tmp_path / "restore_in_progress").touch()
        assert c.get("/api/ready").status_code == 503
        assert c.get("/api/v1/auth/me").status_code == 503
    factory = Mock()
    factory.begin_service.side_effect = RuntimeError("private data")
    assert list(metrics.WorkerGauges(factory, tmp_path).collect())[0].samples[0].value == 0


def test_generation_admission_releases_after_failure():
    async def run():
        limit = GenerationLimit(1)
        user = uuid4()
        async with limit.slot(user):
            with pytest.raises(ServiceError) as err:
                async with limit.slot(user):
                    pytest.fail("over limit")
            assert err.value.code == "too_many_requests" and err.value.retry_after == 5
        with pytest.raises(ValueError):
            async with limit.slot(uuid4()):
                raise ValueError
        assert not limit.active and not limit.shared.locked()

    asyncio.run(run())


def test_job_labels_bounded_and_non_blocking(monkeypatch):
    marker = f"synthetic-{uuid4()}"
    metrics.failed_job("unknown_kind", marker)
    value = metrics.registry.get_sample_value(
        "jobs_failed_total", labels={"kind": "unknown", "error_code": "unknown"}
    )
    assert value >= 1
    assert marker.encode() not in generate_latest(metrics.registry)
    monkeypatch.setattr(metrics.failures, "labels", Mock(side_effect=RuntimeError))
    metrics.failed_job("process_document", "processing_failed")


def test_diagnostics_permissions(monkeypatch):
    from app.services.workspace_access import require_workspace

    user, ws = uuid4(), uuid4()
    for role in ("viewer", "editor", "owner"):
        monkeypatch.setattr(
            "app.services.workspace_access.workspace_rows",
            Mock(return_value=[{"my_role": role, "status": "archived"}]),
        )
        if role == "viewer":
            with pytest.raises(ServiceError, match="прав"):
                require_workspace(None, user, ws, action="search.diagnostics")
        else:
            assert require_workspace(None, user, ws, action="search.diagnostics").workspace_id == ws


def test_diagnostics_can_retrieve_ten_lexical_hits():
    from app.retrieval.lexical import rank_texts

    rows = ["Срок возврата книги составляет 14 дней."] * 12
    question = "Какой срок возврата книги?"
    assert len(rank_texts(question, rows)) == 3
    assert len(rank_texts(question, rows, top_k=10)) == 10
