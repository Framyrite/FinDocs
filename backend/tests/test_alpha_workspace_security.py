"""Exercise every Alpha GET workspace operation with actual foreign resources."""

import os
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.engine import Engine

from app.alpha_pg import create_postgres_app
from app.api.v1.postgres import WORKSPACE_ACTIONS
from app.core.alpha_config import AlphaSettings
from app.repositories.blobs import LocalBlobStorage
from app.repositories.db import create_db_engine
from app.repositories.uow import UnitOfWorkFactory
from app.worker import Worker

APP_DSN = os.getenv("FINDOCS_TEST_APP_DATABASE_URL")
WORKER_DSN = os.getenv("FINDOCS_TEST_WORKER_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not APP_DSN or not WORKER_DSN, reason="PostgreSQL test DSNs required"
)

READ_OPERATIONS = (
    "getWorkspace",
    "listDocuments",
    "getDocument",
    "downloadOriginal",
    "listChats",
    "getChat",
    "listMessages",
    "getSource",
)


@pytest.fixture(scope="module")
def resources(tmp_path_factory):
    root = tmp_path_factory.mktemp("workspace-security")
    settings = AlphaSettings(
        _env_file=None,
        env="test",
        database_url=APP_DSN,
        worker_database_url=WORKER_DSN,
        cursor_secret="security-test-secret",
        blob_dir=root,
        min_free_disk_gb=0,
        max_users=500,
    )
    engine = create_db_engine(WORKER_DSN)
    worker = Worker(UnitOfWorkFactory(engine, engine), LocalBlobStorage(root))
    app = create_postgres_app(settings)
    origin = {"origin": "http://localhost:5173"}
    peer = uuid4().int
    address = f"10.{peer % 256}.{(peer // 256) % 256}."
    try:
        with (
            TestClient(app, base_url="https://testserver", client=(address + "1", 1234)) as owner,
            TestClient(app, base_url="https://testserver", client=(address + "2", 1234)) as foreign,
            TestClient(app, base_url="https://testserver", client=(address + "3", 1234)) as guest,
        ):
            accounts = []
            for client in (owner, foreign):
                result = client.post(
                    "/api/v1/auth/register",
                    headers=origin,
                    json={
                        "email": f"{uuid4()}@example.test",
                        "display_name": "Test",
                        "password": "synthetic-long-password-82",
                    },
                )
                assert result.status_code == 201, result.text
                accounts.append(result.json())
            workspace = f"/api/v1/workspaces/{accounts[0]['personal_workspace_id']}"
            headers = origin | {"x-csrf-token": accounts[0]["csrf_token"]}
            uploaded = owner.post(
                workspace + "/documents",
                headers=headers,
                files={
                    "file": ("test.txt", "Ставка налога составляет 7%.".encode()),
                },
            )
            assert uploaded.status_code == 202, uploaded.text
            doc = workspace + "/documents/" + uploaded.json()["id"]
            for _ in range(50):
                worker.run_one()
                if owner.get(doc).json()["status"] == "ready":
                    break
            assert owner.get(doc).json()["status"] == "ready"
            response = owner.post(workspace + "/chats", headers=headers, json={})
            assert response.status_code == 201, response.text
            chat = workspace + "/chats/" + response.json()["id"]
            messages = chat + "/messages"
            answer = owner.post(
                messages,
                headers=headers,
                json={
                    "client_message_id": str(uuid4()),
                    "question": "Какова ставка налога?",
                    "scope": {"type": "workspace"},
                    "use_history": False,
                },
            )
            assert answer.status_code == 201, answer.text
            message = answer.json()["assistant_message"]
            assert message["sources"]
            source = messages + f"/{message['id']}/sources/{message['sources'][0]['id']}"
            paths = {
                "getWorkspace": workspace,
                "listDocuments": workspace + "/documents",
                "getDocument": doc,
                "downloadOriginal": doc + "/original",
                "listChats": workspace + "/chats",
                "getChat": chat,
                "listMessages": messages,
                "getSource": source,
            }
            yield (
                app,
                owner,
                foreign,
                guest,
                paths,
                settings,
                str(accounts[1]["personal_workspace_id"]),
            )
    finally:
        engine.dispose()


@pytest.mark.parametrize("operation", READ_OPERATIONS)
def test_workspace_read_never_exposes_foreign_resources(resources, operation):
    _, owner, foreign, guest, paths, _, _ = resources
    assert owner.get(paths[operation]).status_code == 200
    response = foreign.get(paths[operation])
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "workspace_not_found"
    assert guest.get(paths[operation]).status_code == 401


def test_read_operations_are_all_covered(resources):
    app, *_ = resources
    actual = {
        methods["get"]["operationId"]
        for path, methods in app.openapi()["paths"].items()
        if "{workspace_id}" in path and "get" in methods
    }
    assert actual == set(READ_OPERATIONS)
    assert actual <= WORKSPACE_ACTIONS.keys()


@pytest.mark.parametrize("operation", READ_OPERATIONS)
def test_workspace_read_checks_access_once(resources, operation):
    _, owner, _, _, paths, _, _ = resources
    queries = []

    def observe(_conn, _cursor, statement, _params, _ctx, _many):
        if "FROM findocs.workspaces w" in statement and "workspace_usage" in statement:
            queries.append(statement)

    event.listen(Engine, "before_cursor_execute", observe)
    try:
        assert owner.get(paths[operation]).status_code == 200
    finally:
        event.remove(Engine, "before_cursor_execute", observe)
    assert len(queries) == 1


def test_pg_history_disabled_and_context_prepared_once(resources):
    from app.api.v1.auth import CSRF_COOKIE
    from app.llm.mock import MockLLM

    class Recorder:
        def __init__(self):
            self.prepared = []
            self.generated = []

        def prepare_generation(self, request):
            self.prepared.append(request)
            return request

        def generate_prepared(self, request):
            self.generated.append(request)
            return MockLLM().generate(request)

    _, owner, _, _, paths, settings, _ = resources
    recorder = Recorder()
    configured = settings.model_copy(update={"chat_history_turns": 0})
    with TestClient(
        create_postgres_app(configured, llm=recorder), base_url="https://testserver"
    ) as client:
        client.cookies.update(owner.cookies)
        headers = {"origin": "http://localhost:5173", "x-csrf-token": client.cookies[CSRF_COOKIE]}
        workspace = paths["getWorkspace"]
        created = client.post(workspace + "/chats", headers=headers, json={})
        assert created.status_code == 201, created.text
        messages = workspace + "/chats/" + created.json()["id"] + "/messages"
        for question in ("Какова ставка налога?", "Какая ставка налога?"):
            response = client.post(
                messages,
                headers=headers,
                json={
                    "client_message_id": str(uuid4()),
                    "question": question,
                    "scope": {"type": "workspace"},
                    "use_history": True,
                },
            )
            assert response.status_code == 201, response.text
            assert response.json()["assistant_message"]["sources"]
    assert len(recorder.prepared) == len(recorder.generated) == 2
    assert all(a is b for a, b in zip(recorder.prepared, recorder.generated, strict=True))
    assert all(not request.history for request in recorder.generated)


@pytest.mark.parametrize(
    "operation", ("getDocument", "downloadOriginal", "getChat", "listMessages", "getSource")
)
def test_foreign_resource_id_under_own_workspace_is_hidden(resources, operation):
    _, _, foreign, _, paths, _, foreign_workspace = resources
    foreign_url = paths[operation].replace(
        paths["getWorkspace"], f"/api/v1/workspaces/{foreign_workspace}", 1
    )
    assert foreign.get(foreign_url).status_code == 404


def test_sec13_public_openapi_operations_match_guard_allowlist(resources):
    from app.api.v1.security import GUEST_POST_PATHS, PUBLIC_GET_PATHS

    app, *_ = resources
    spec = app.openapi()
    public = {
        (method.upper(), path)
        for path, methods in spec["paths"].items()
        for method, operation in methods.items()
        if isinstance(operation, dict) and operation.get("security") == []
    }
    expected = {("GET", path) for path in PUBLIC_GET_PATHS} | {
        ("POST", path) for path in GUEST_POST_PATHS
    }
    assert public == expected


def test_pg_history_limit_one_keeps_only_most_recent_pair(resources):
    from app.api.v1.auth import CSRF_COOKIE
    from app.llm.mock import MockLLM

    class Recorder:
        def __init__(self):
            self.requests = []

        def generate(self, request):
            self.requests.append(request)
            return MockLLM().generate(request)

    _, owner, _, _, paths, settings, _ = resources
    adapter = Recorder()
    configured = settings.model_copy(update={"chat_history_turns": 1})
    with TestClient(
        create_postgres_app(configured, llm=adapter), base_url="https://testserver"
    ) as client:
        client.cookies.update(owner.cookies)
        headers = {"origin": "http://localhost:5173", "x-csrf-token": client.cookies[CSRF_COOKIE]}
        workspace = paths["getWorkspace"]
        created = client.post(workspace + "/chats", headers=headers, json={})
        assert created.status_code == 201, created.text
        messages = workspace + "/chats/" + created.json()["id"] + "/messages"
        questions = (
            "Какова ставка налога?",
            "Какова ставка налога!",
            "Какова ставка налога?",
        )
        for question in questions:
            response = client.post(
                messages,
                headers=headers,
                json={
                    "client_message_id": str(uuid4()),
                    "question": question,
                    "scope": {"type": "workspace"},
                    "use_history": True,
                },
            )
            assert response.status_code == 201, response.text
            assert response.json()["assistant_message"]["status"] == "answered"
    assert len(adapter.requests) == 3
    assert not adapter.requests[0].history
    assert len(adapter.requests[1].history) == len(adapter.requests[2].history) == 1
    assert adapter.requests[2].history[0].question == questions[1]
