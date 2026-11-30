"""Cross-layer Alpha regression with real RLS, blobs, and worker fencing."""

import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from uuid import uuid4

import pytest
import yaml
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
from referencing import Registry
from referencing.jsonschema import DRAFT202012

from app.alpha_pg import create_postgres_app
from app.api.v1.pg_auth import PgAuth
from app.core.alpha_config import AlphaSettings
from app.llm.mock import MockLLM
from app.repositories.blobs import LocalBlobStorage
from app.repositories.db import create_db_engine
from app.repositories.uow import UnitOfWorkFactory
from app.worker import Worker

APP_DSN = os.getenv("FINDOCS_TEST_APP_DATABASE_URL")
WORKER_DSN = os.getenv("FINDOCS_TEST_WORKER_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not APP_DSN or not WORKER_DSN, reason="PostgreSQL test DSNs required"
)


def assert_contract_response(response, method, path):
    contract_path = Path(__file__).resolve().parents[2] / "docs/mvp2.0/openapi.yaml"
    contract = yaml.safe_load(contract_path.read_text(encoding="utf-8"))
    uri = "https://findocs.test/openapi.yaml"
    registry = Registry().with_resource(uri, DRAFT202012.create_resource(contract))
    pointer = path.replace("~", "~0").replace("/", "~1")
    ref = f"{uri}#/paths/{pointer}/{method}/responses/{response.status_code}"
    response_contract = registry.resolver().lookup(ref).contents
    if "$ref" in response_contract:
        ref = uri + response_contract["$ref"]
        response_contract = registry.resolver().lookup(ref).contents
    if "application/json" in response_contract.get("content", {}):
        Draft202012Validator(
            {"$ref": ref + "/content/application~1json/schema"},
            registry=registry,
        ).validate(response.json())


def test_postgres_alpha_vertical(tmp_path):
    password = "синтетический пароль 82"
    origin = {"origin": "http://localhost:5173"}
    settings = AlphaSettings(
        env="test",
        database_url=APP_DSN,
        worker_database_url=WORKER_DSN,
        cursor_secret="ephemeral-test-cursor-secret",
        blob_dir=tmp_path / "blobs",
        max_users=500,
    )
    engine = create_db_engine(WORKER_DSN)
    worker = Worker(UnitOfWorkFactory(engine, engine), LocalBlobStorage(settings.blob_dir))
    email = f"alpha-{uuid4()}@example.test"

    started, release = Event(), Event()

    class HeldLLM:
        def generate(self, request):
            started.set()
            assert release.wait(5)
            return MockLLM().generate(request)

    def client(llm=None):
        return TestClient(
            create_postgres_app(settings, llm=llm),
            base_url="https://testserver",
            client=(f"10.{uuid4().int % 256}.{uuid4().int % 256}.1", 55000),
        )

    try:
        with client(HeldLLM()) as http, client() as another:
            ready = http.get("/api/ready")
            assert ready.status_code == 200, ready.text
            assert_contract_response(ready, "get", "/ready")
            for index, browser in enumerate((http, another)):
                response = browser.post(
                    "/api/v1/auth/register",
                    headers=origin,
                    json={
                        "email": email if index == 0 else f"alpha-{uuid4()}@example.test",
                        "display_name": "Тест",
                        "password": password,
                    },
                )
                assert response.status_code == 201, response.text
                assert_contract_response(response, "post", "/v1/auth/register")
                if index == 0:
                    account = response.json()
            workspace = f"/api/v1/workspaces/{account['personal_workspace_id']}"
            headers = origin | {"x-csrf-token": account["csrf_token"]}
            assert http.get("/api/v1/auth/me").status_code == 200
            assert another.get(workspace).status_code == 404
            data = "Ставка налога составляет 7%."
            response = http.post(
                workspace + "/documents",
                headers=headers,
                files={"file": ("sample.txt", data.encode())},
            )
            assert response.status_code == 202, response.text
            assert_contract_response(response, "post", "/v1/workspaces/{workspace_id}/documents")
            document = response.json()["id"]
            doc_url = f"{workspace}/documents/{document}"
            for _ in range(10):
                worker.run_one()
                if http.get(doc_url).json()["status"] == "ready":
                    break
            assert http.get(doc_url).json()["status"] == "ready"
            assert http.get(doc_url + "/original").content.decode() == data
            partial = http.get(doc_url + "/original", headers={"Range": "bytes=0-4"})
            assert partial.status_code == 206 and partial.content == data.encode()[:5]
            assert (
                http.get(doc_url + "/original", headers={"Range": "bytes=999-"}).status_code == 416
            )
            response = http.post(workspace + "/chats", headers=headers, json={"title": "Ставка"})
            assert response.status_code == 201, response.text
            chat = f"{workspace}/chats/{response.json()['id']}"
            assert response.json()["title_source"] == "user"
            assert_contract_response(response, "post", "/v1/workspaces/{workspace_id}/chats")
            messages = f"{chat}/messages"
            question = {
                "client_message_id": str(uuid4()),
                "question": "Какова ставка налога?",
                "scope": {"type": "documents", "document_ids": [document]},
                "use_history": False,
            }
            with ThreadPoolExecutor(max_workers=1) as pool:
                pending = pool.submit(http.post, messages, headers=headers, json=question)
                try:
                    assert started.wait(5)
                    repeat = http.post(messages, headers=headers, json=question)
                    assert repeat.status_code == 409
                    assert repeat.json()["error"]["code"] == "message_in_progress"
                    changed = http.post(
                        messages, headers=headers, json=question | {"use_history": True}
                    )
                    assert changed.status_code == 422
                    assert changed.json()["error"]["code"] == "idempotency_mismatch"
                finally:
                    release.set()
                response = pending.result(timeout=5)
            assert response.status_code == 201, response.text
            answer = response.json()["assistant_message"]
            assert_contract_response(
                response, "post", "/v1/workspaces/{workspace_id}/chats/{chat_id}/messages"
            )
            assert answer["status"] == "answered"
            auto = http.post(workspace + "/chats", headers=headers, json={}).json()
            auto_response = http.post(
                f"{workspace}/chats/{auto['id']}/messages",
                headers=headers,
                json=question,
            )
            assert auto_response.status_code == 201
            assert auto_response.json()["chat"]["title_source"] == "auto"
            assert auto_response.json()["chat"]["title"] == question["question"]
            (source,) = answer["sources"]
            assert source["quote"] == data[source["start_char"] : source["end_char"]]
            source_url = f"{messages}/{answer['id']}/sources/{source['id']}"
            assert http.get(source_url).status_code == 200
            assert_contract_response(
                http.get(source_url),
                "get",
                "/v1/workspaces/{workspace_id}/chats/{chat_id}/messages/{message_id}/sources/{source_id}",
            )
            assert http.post(messages, headers=headers, json=question).status_code == 200
            assert http.delete(doc_url, headers=headers).status_code == 204
            assert http.get(source_url).status_code == 410
            assert worker.run_one()
            worker.sweep(90)
            assert http.get(source_url).status_code == 410
            assert http.post(messages, headers=headers, json=question).json()["assistant_message"][
                "redacted"
            ]
            assert http.post("/api/v1/auth/logout", headers=headers).status_code == 204

        with client() as restarted:
            signed = restarted.post(
                "/api/v1/auth/login", headers=origin, json={"email": email, "password": password}
            )
            assert signed.status_code == 200, signed.text
            assert_contract_response(signed, "post", "/v1/auth/login")
            assert restarted.get(messages).json()["items"][-1]["redacted"]
            admin = PgAuth(UnitOfWorkFactory(engine, engine), settings)
            token = admin.issue_recovery(email, account["recovery_code"])
            reset = {"token": token, "new_password": "другой синтетический пароль 82"}
            changed = restarted.post("/api/v1/auth/password/set", headers=origin, json=reset)
            assert changed.status_code == 200, changed.text
            assert restarted.get(messages).status_code == 401
            assert (
                restarted.post("/api/v1/auth/password/set", headers=origin, json=reset).status_code
                == 400
            )
    finally:
        engine.dispose()
