"""One fresh DB per run, same convention as test_a8_embeddings."""

import os
from io import BytesIO
from pathlib import Path
from uuid import uuid4

import pytest
from docx import Document
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from test_a8_embeddings import MODEL

from app.alpha_pg import create_postgres_app
from app.core.alpha_config import AlphaSettings
from app.domain.gamma_contracts import EmbeddingError
from app.repositories.blobs import LocalBlobStorage
from app.repositories.db import create_db_engine
from app.repositories.uow import UnitOfWorkFactory
from app.retrieval.providers import Provider, profile
from app.worker import Worker


def office_documents():
    doc = Document()
    doc.add_paragraph("Срок возврата книги составляет 30 дней.")
    buffer = BytesIO()
    doc.save(buffer)
    yield "docx", buffer.getvalue()
    pdf = PdfWriter()
    page = pdf.add_blank_page(width=400, height=200)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
    )
    content = DecodedStreamObject()
    content.set_data(b"BT /F1 14 Tf 10 150 Td (Return books in 30 days.) Tj ET")
    page.replace_contents(content)
    buffer = BytesIO()
    pdf.write(buffer)
    yield "pdf", buffer.getvalue()


@pytest.mark.skipif(os.getenv("FINDOCS_M13_DISPOSABLE") != "1", reason="disposable M13 DB only")
def test_worker_search_and_chat(tmp_path, monkeypatch):
    root = os.getenv("FINDOCS_M13_MODEL_ROOT")
    spec = (
        profile(
            Path(root) / "1",
            1,
            "intfloat/multilingual-e5-small",
            "614241f622f53c4eeff9890bdc4f31cfecc418b3",
        )
        if root
        else MODEL
    )
    cfg = AlphaSettings(
        _env_file=None,
        env="test",
        database_url=os.environ["FINDOCS_TEST_APP_DATABASE_URL"],
        cursor_secret="ephemeral-test-secret",
        blob_dir=tmp_path,
        embedding_provider=spec.provider,
        embedding_dir=Path(root or tmp_path),
        retriever="hybrid",
        search_diagnostics=True,
    )
    engine = create_db_engine(os.environ["FINDOCS_TEST_WORKER_DATABASE_URL"])
    factory = UnitOfWorkFactory(engine, engine)
    worker = Worker(factory, LocalBlobStorage(tmp_path), cfg)
    with TestClient(create_postgres_app(cfg), base_url="https://testserver") as c:
        c.headers["origin"] = "http://localhost:5173"
        assert c.post(f"/api/v1/workspaces/{uuid4()}/search", json={}).status_code == 401
        r = c.post(
            "/api/v1/auth/register",
            json={
                "email": f"{uuid4()}@example.test",
                "password": "синтетический пароль 82",
                "display_name": "Иван",
            },
        )
        assert r.status_code == 201
        c.headers["x-csrf-token"] = r.json()["csrf_token"]
        ws = "/api/v1/workspaces/" + r.json()["personal_workspace_id"]

        def upload(space=ws, fmt="txt", payload=None):
            response = c.post(
                space + "/documents",
                files={
                    "file": (
                        f"{uuid4()}.{fmt}",
                        payload or "Срок возврата книги составляет 14 дней.".encode(),
                    )
                },
            )
            assert response.status_code == 202
            assert worker.run_one()
            doc = response.json()["id"]
            assert c.get(space + "/documents/" + doc).json()["status"] == "ready"
            return doc

        doc = upload()
        scope = {"type": "documents", "document_ids": [doc]}
        q = "Какой срок возврата книги?"

        def search(mode, expected=200, selection=scope):
            resp = c.post(ws + "/search", json={"query": q, "scope": selection, "retriever": mode})
            assert resp.status_code == expected, resp.text
            return resp.json()

        assert search("hybrid") == search("fts") | {"degraded": True}
        assert (
            c.post(
                f"/api/v1/workspaces/{uuid4()}/search",
                json={"query": q, "scope": scope, "retriever": "hybrid"},
            ).status_code
            == 404
        )
        search("vector", 503)
        search("fts", 422, {"type": "documents", "document_ids": [doc, str(uuid4())]})
        with factory.begin_service() as u:
            u.embeddings.register(spec)
            u.embeddings.start_build(1)
            u.commit()
        assert worker.run_one()
        upload()
        with factory.begin_service() as u:
            assert u.embeddings.missing_count(1) == 0
            u.embeddings.activate(1)
            u.commit()
        second = c.post("/api/v1/workspaces", json={"name": "Другая библиотека"}).json()
        space = "/api/v1/workspaces/" + second["id"]
        foreign = upload(space)
        search("hybrid", 422, {"type": "documents", "document_ids": [doc, foreign]})
        for fmt, data in office_documents():
            doc_id = upload(space, fmt, data)
            res = c.post(
                space + "/search",
                json={
                    "query": "Return books",
                    "scope": {"type": "documents", "document_ids": [doc_id]},
                    "retriever": "vector",
                },
            )
            assert res.status_code == 200 and res.json()["items"][0]["document_id"] == doc_id
        for mode in ("lexical", "fts", "vector", "hybrid"):
            result = search(mode)
            assert result["retriever"] == mode and not result["degraded"]
            assert [r["document_id"] for r in result["items"]] == [doc]
        chat = c.post(ws + "/chats", json={}).json()["id"]
        messages = f"{ws}/chats/{chat}/messages"
        body = {
            "question": q,
            "scope": scope,
            "use_history": False,
            "client_message_id": str(uuid4()),
        }
        answer = c.post(messages, json=body)
        assert answer.status_code == 201, answer.text
        assistant = answer.json()["assistant_message"]
        assert assistant["meta"] == {"retriever": "hybrid", "degraded": False}
        assert assistant["sources"][0]["run_id"] == result["items"][0]["run_id"]
        assert c.post(messages, json=body).json()["assistant_message"] == assistant
        assert c.get(messages).json()["items"][-1] == assistant

        def unavailable(*args):
            raise EmbeddingError("timeout")

        with monkeypatch.context() as m:
            m.setattr(Provider, "embed_query", unavailable)
            assert search("hybrid") == search("fts") | {"degraded": True}
            again = body | {"client_message_id": str(uuid4())}
            downgraded = c.post(messages, json=again).json()["assistant_message"]
            assert downgraded["meta"] == {"retriever": "fts", "degraded": True}
            failed = body | {"client_message_id": str(uuid4())}
            m.setattr(Provider, "embed_query", lambda *_: (0.0,))
            error = c.post(messages, json=failed)
            assert (
                error.status_code == 503
                and error.json()["error"]["details"]["assistant_message_id"]
            )
        assert c.post(messages, json=again).json()["assistant_message"] == downgraded
        assert (
            c.post(messages, json=failed).json()["assistant_message"]["meta"] == assistant["meta"]
        )
        assert c.delete(ws + "/documents/" + doc).is_success
        hidden = c.get(messages).json()["items"][-1]
        assert hidden["redacted"] and not hidden["sources"] and "meta" not in hidden
    worker.providers.close()
    engine.dispose()
