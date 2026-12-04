"""Authenticated fixtures for the Alpha live contract checks."""

import os
import time
from uuid import uuid4

import requests
import schemathesis
from sqlalchemy import text

from app.repositories.blobs import LocalBlobStorage
from app.repositories.db import create_db_engine
from app.repositories.uow import UnitOfWorkFactory
from app.worker import Worker

BASE = os.environ.get("FINDOCS_CONTRACT_BASE_URL", "http://127.0.0.1:8010/api")
ORIGIN = "http://localhost:5173"
EMAIL = f"contract-{uuid4()}@example.test"
PASSWORD = "синтетический пароль 82"


def post(path, **kwargs):
    response = requests.post(BASE + path, headers={"Origin": ORIGIN}, timeout=15, **kwargs)
    response.raise_for_status()
    return response


account = post(
    "/v1/auth/register",
    json={"email": EMAIL, "display_name": "Тест", "password": PASSWORD},
)
workspace_id = account.json()["personal_workspace_id"]
worker_engine = create_db_engine(os.environ["FINDOCS_WORKER_DATABASE_URL"])
worker = Worker(
    UnitOfWorkFactory(worker_engine, worker_engine),
    LocalBlobStorage(os.environ["FINDOCS_BLOB_DIR"]),
)
ready_document = None


def get_ready_document(headers):
    global ready_document
    if ready_document is None:
        document = requests.post(
            BASE + f"/v1/workspaces/{workspace_id}/documents",
            headers=headers,
            files={"file": ("sample.txt", "Ставка налога составляет 7%.".encode())},
            timeout=15,
        )
        document.raise_for_status()
        document_id = document.json()["id"]
        with worker_engine.begin() as conn:
            conn.execute(
                text(
                    "UPDATE findocs.jobs SET run_after = now() - interval '100 years' "
                    "WHERE document_id = :document AND status = 'queued'"
                ),
                {"document": document_id},
            )
        for _ in range(60):
            worker.run_one()
            status = requests.get(
                BASE + f"/v1/workspaces/{workspace_id}/documents/{document_id}",
                headers=headers,
                timeout=15,
            )
            status.raise_for_status()
            if status.json()["status"] == "ready":
                ready_document = document_id
                break
            if status.json()["status"] == "error":
                raise RuntimeError(
                    f"Document fixture processing failed: {status.json()['error_code']}"
                )
            time.sleep(0.1)
        else:
            raise RuntimeError("Document fixture did not become ready")
    return ready_document


@schemathesis.hook
def before_call(context, case):
    login = post("/v1/auth/login", json={"email": EMAIL, "password": PASSWORD})
    token = login.cookies.get("__Host-findocs_session")
    csrf = login.json()["csrf_token"]
    case.headers = dict(case.headers or {}) | {"Origin": ORIGIN, "X-CSRF-Token": csrf}
    case.cookies = dict(case.cookies or {}) | {
        "__Host-findocs_session": token,
        "findocs_csrf": csrf,
    }
    params = case.path_parameters or {}
    if "workspace_id" in params:
        params["workspace_id"] = workspace_id
    headers = {
        "Origin": ORIGIN,
        "X-CSRF-Token": csrf,
        "Cookie": f"__Host-findocs_session={token}; findocs_csrf={csrf}",
    }
    if "session_id" in params:
        sessions = requests.get(BASE + "/v1/auth/sessions", headers=headers, timeout=15)
        sessions.raise_for_status()
        params["session_id"] = next(
            item["id"] for item in sessions.json()["items"] if item["current"]
        )
    if "document_id" in params:
        document = requests.post(
            BASE + f"/v1/workspaces/{workspace_id}/documents",
            headers=headers,
            files={"file": ("sample.txt", b"Contract test document.")},
            timeout=15,
        )
        document.raise_for_status()
        params["document_id"] = document.json()["id"]
    if "chat_id" in params:
        chat = requests.post(
            BASE + f"/v1/workspaces/{workspace_id}/chats",
            headers=headers,
            json={},
            timeout=15,
        )
        chat.raise_for_status()
        params["chat_id"] = chat.json()["id"]
    operation_id = case.operation.definition.raw.get("operationId")
    if operation_id in ("askQuestion", "getSource"):
        document_id = get_ready_document(headers)
        question = {
            "client_message_id": str(uuid4()),
            "question": "Какова ставка налога?",
            "scope": {"type": "documents", "document_ids": [document_id]},
            "use_history": False,
        }
        if operation_id == "askQuestion":
            case.body = question
        else:
            answer = requests.post(
                BASE + f"/v1/workspaces/{workspace_id}/chats/{params['chat_id']}/messages",
                headers=headers,
                json=question,
                timeout=30,
            )
            answer.raise_for_status()
            message = answer.json()["assistant_message"]
            if message["status"] != "answered" or not message["sources"]:
                raise RuntimeError("Contract fixture did not produce an answer with a source")
            params["message_id"] = message["id"]
            params["source_id"] = message["sources"][0]["id"]


@schemathesis.hook
def after_call(context, case, response):
    operation_id = case.operation.definition.raw.get("operationId")
    if operation_id in ("askQuestion", "getSource") and response.status_code not in (200, 201):
        raise AssertionError(f"{operation_id} fixture returned {response.status_code}")
