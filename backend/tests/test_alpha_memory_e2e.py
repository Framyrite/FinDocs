import time
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.alpha_dev import create_memory_app
from app.core.alpha_config import AlphaSettings

ORIGIN = "http://localhost:5173"
PASSWORD = "синтетический пароль 82"


def register(client, email):
    response = client.post(
        "/api/v1/auth/register",
        json={"email": email, "display_name": "Тест", "password": PASSWORD},
        headers={"origin": ORIGIN},
    )
    assert response.status_code == 201, response.text
    assert "__Host-findocs_session=" in response.headers["set-cookie"]
    body = response.json()
    return body, {"origin": ORIGIN, "x-csrf-token": body["csrf_token"]}


def put_document(client, workspace, headers, text):
    response = client.post(
        workspace + "/documents", files={"file": ("тест.txt", text.encode())}, headers=headers
    )
    assert response.status_code == 202, response.text
    doc_url = workspace + "/documents/" + response.json()["id"]
    for _ in range(100):
        document = client.get(doc_url).json()
        if document["status"] == "ready":
            return doc_url, document
        time.sleep(0.02)
    pytest.fail(f"Processing did not complete: {document}")


def test_full_memory_vertical_and_isolation():
    app = create_memory_app(AlphaSettings(_env_file=None, llm_provider="mock"))
    with (
        TestClient(app, base_url="https://testserver") as first,
        TestClient(app, base_url="https://testserver") as second,
    ):
        user, headers = register(first, "one@example.test")
        another, _ = register(second, "two@example.test")
        workspace = f"/api/v1/workspaces/{user['personal_workspace_id']}"
        other = f"/api/v1/workspaces/{another['personal_workspace_id']}"
        assert first.get(other).status_code == 404
        assert first.get("/api/ready").status_code == 503
        assert (
            first.post(workspace + "/chats", json={}, headers={"origin": ORIGIN}).status_code == 403
        )

        text = "Ставка налога составляет 7%."
        doc_url, document = put_document(first, workspace, headers, text)
        _, unrelated = put_document(first, workspace, headers, "История средневековых городов.")
        assert second.get(doc_url + "/original").status_code == 404
        assert first.get(doc_url + "/original").content.decode() == text
        partial = first.get(doc_url + "/original", headers={"Range": "bytes=-3"})
        assert partial.status_code == 206 and partial.content == text.encode()[-3:]
        invalid = first.get(doc_url + "/original", headers={"Range": "bytes=-0"})
        assert invalid.status_code == 416
        assert invalid.json()["error"]["code"] == "range_not_satisfiable"

        response = first.post(workspace + "/chats", json={"title": "Мой чат"}, headers=headers)
        assert response.status_code == 201, response.text
        chat = workspace + "/chats/" + response.json()["id"]
        messages = chat + "/messages"
        question = {
            "client_message_id": str(uuid4()),
            "question": "Какова ставка налога?",
            "scope": {"type": "documents", "document_ids": [document["id"]]},
            "use_history": False,
        }
        response = first.post(messages, json=question, headers=headers)
        assert response.status_code == 201, response.text
        body = response.json()
        assert body["user_message"]["client_message_id"] == question["client_message_id"]
        assert body["user_message"]["id"] != question["client_message_id"]
        last_page = first.get(messages, params={"limit": 1}).json()
        user_page = first.get(
            messages, params={"limit": 1, "cursor": last_page["next_cursor"]}
        ).json()
        assert user_page["items"][0]["client_message_id"] == question["client_message_id"]
        assert last_page["items"][0]["reply_to_id"] == user_page["items"][0]["id"]
        assert body["chat"]["title"] == "Мой чат"
        assert body["chat"]["version"] == 3
        assert not body["chat"]["generating"]
        assistant = body["assistant_message"]
        assert assistant["status"] == "answered"
        (source,) = assistant["sources"]
        assert source["quote"] == text[source["start_char"] : source["end_char"]]
        source_url = f"{messages}/{assistant['id']}/sources/{source['id']}"
        assert first.get(source_url).status_code == 200
        assert first.post(messages, json=question, headers=headers).status_code == 200
        assert first.get(chat).json()["version"] == 3
        mismatch = first.post(messages, json=question | {"use_history": True}, headers=headers)
        assert mismatch.json()["error"]["code"] == "idempotency_mismatch"
        assert first.delete(doc_url, headers=headers).status_code == 204
        assert first.get(source_url).status_code == 410

        replay = first.post(messages, json=question, headers=headers).json()["assistant_message"]
        assert replay["redacted"] and not replay["sources"] and not replay["content"]
        new_question = question | {
            "client_message_id": str(uuid4()),
            "scope": {"type": "documents", "document_ids": [unrelated["id"]]},
            "use_history": True,
        }
        response = first.post(messages, json=new_question, headers=headers)
        assert response.status_code == 201, response.text
        assert response.json()["assistant_message"]["status"] == "insufficient_info"
        assert first.post("/api/v1/auth/logout", headers=headers).status_code == 204
        assert first.get(messages).status_code == 401


def test_reset_is_single_use_and_revokes_sessions():
    app = create_memory_app()
    with TestClient(app, base_url="https://testserver") as client:
        user, _ = register(client, "reset@example.test")
        token = app.state.auth_service.issue_recovery("reset@example.test", user["recovery_code"])
        payload = {"token": token, "new_password": "следующий надёжный пароль 43"}
        response = client.post(
            "/api/v1/auth/password/set", json=payload, headers={"origin": ORIGIN}
        )
        assert response.status_code == 200, response.text
        assert response.json()["recovery_code"] != user["recovery_code"]
        assert client.get("/api/v1/auth/me").status_code == 401
        assert (
            client.post(
                "/api/v1/auth/password/set", json=payload, headers={"origin": ORIGIN}
            ).status_code
            == 400
        )
        response = client.post(
            "/api/v1/auth/login",
            headers={"origin": ORIGIN},
            json={"email": "reset@example.test", "password": payload["new_password"]},
        )
        assert response.status_code == 200, response.text


def test_dev_backend_cannot_run_on_stand():
    with pytest.raises(ValueError, match="stand"):
        create_memory_app(AlphaSettings(env="stand"))


def test_reset_command_does_not_accept_stdin_in_stand():
    from io import StringIO

    from app.auth.recovery_cli import reset_password_command

    output, error = StringIO(), StringIO()
    args = ["--email", "USER@example.test", "--recovery-code-stdin"]
    calls = []

    def issue(email, code):
        calls.append((email, code))
        return "opaque"

    refusals = []
    common = {
        "issue_recovery": issue,
        "stdout": output,
        "stderr": error,
        "audit_refusal": lambda: refusals.append(True),
    }
    assert reset_password_command(args, env="stand", stdin=StringIO("secret\n"), **common) == 2
    assert reset_password_command(args, env="test", stdin=StringIO("  \n"), **common) == 1
    assert not calls and not output.getvalue()
    assert len(refusals) == 2
    assert reset_password_command(args, env="test", stdin=StringIO("secret\n"), **common) == 0
    assert calls == [("user@example.test", "secret")]
    assert output.getvalue() == "/set-password#token=opaque\n"


def test_document_deleted_during_generation_never_publishes():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from app.llm.mock import MockLLM

    started, release = Event(), Event()

    class SlowLLM:
        def generate(self, request):
            started.set()
            assert release.wait(5)
            return MockLLM().generate(request)

    with TestClient(create_memory_app(llm=SlowLLM()), base_url="https://testserver") as client:
        user, headers = register(client, "race@example.test")
        workspace = f"/api/v1/workspaces/{user['personal_workspace_id']}"
        doc_url, _ = put_document(client, workspace, headers, "Ставка налога составляет 7%.")
        chat = client.post(workspace + "/chats", json={}, headers=headers).json()
        url = f"{workspace}/chats/{chat['id']}/messages"
        question = {
            "client_message_id": str(uuid4()),
            "question": "Какова ставка налога?",
            "scope": {"type": "workspace"},
            "use_history": False,
        }

        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(client.post, url, json=question, headers=headers)
            try:
                assert started.wait(5)
                items = client.get(url).json()["items"]
                saved = items[-2]
                assert items[-1]["reply_to_id"] == saved["id"]
                restored = {
                    "client_message_id": saved["client_message_id"],
                    "question": saved["content"],
                    "scope": saved["scope"],
                    "use_history": saved["use_history"],
                }
                assert restored == question
                retry = client.post(url, json=restored, headers=headers)
                assert retry.status_code == 409
                assert retry.json()["error"]["code"] == "message_in_progress"
                assert client.delete(doc_url, headers=headers).status_code == 204
            finally:
                release.set()
            result = pending.result(timeout=5)
            assert result.status_code == 409
            assert result.json()["error"]["code"] == "context_changed"

        assistant = client.get(url).json()["items"][-1]
        assert assistant["generation_status"] == "failed"
        assert not assistant["content"] and not assistant["sources"]


def test_memory_question_with_filler_terms_finds_source():
    with TestClient(create_memory_app(), base_url="https://testserver") as client:
        user, headers = register(client, "university@example.test")
        workspace = f"/api/v1/workspaces/{user['personal_workspace_id']}"
        text = "Университет основан в 1990."
        _, document = put_document(client, workspace, headers, text)
        chat = client.post(workspace + "/chats", json={}, headers=headers).json()
        response = client.post(
            f"{workspace}/chats/{chat['id']}/messages",
            headers=headers,
            json={
                "client_message_id": str(uuid4()),
                "question": "В каком году основан университет?",
                "scope": {"type": "documents", "document_ids": [document["id"]]},
                "use_history": False,
            },
        )
        assert response.status_code == 201, response.text
        answer = response.json()["assistant_message"]
        assert answer["status"] == "answered"
        (source,) = answer["sources"]
        assert source["quote"] == text[source["start_char"] : source["end_char"]]


def test_memory_registration_uses_configured_password_blocklist(tmp_path):
    blocklist = tmp_path / "blocklist.txt"
    blocklist.write_text("long-compromised-password\n", encoding="utf-8")
    app = create_memory_app(AlphaSettings(_env_file=None, env="test", password_blocklist=blocklist))
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/auth/register",
            json={
                "email": "person@example.test",
                "display_name": "Test",
                "password": "long-compromised-password",
            },
            headers={"origin": ORIGIN},
        )
    assert response.status_code == 422
    assert response.json()["error"]["details"]["reason"] == "compromised"


def test_history_global_switch_and_single_preparation():
    from app.llm.mock import MockLLM

    class RecordingAdapter:
        def __init__(self):
            self.prepared = []
            self.generated = []

        def prepare_generation(self, request):
            self.prepared.append(request)
            return request

        def generate_prepared(self, request):
            self.generated.append(request)
            return MockLLM().generate(request)

    llm = RecordingAdapter()
    app = create_memory_app(
        AlphaSettings(_env_file=None, env="test", chat_history_turns=0), llm=llm
    )
    with TestClient(app, base_url="https://testserver") as client:
        user, headers = register(client, "nohistory@example.test")
        workspace = f"/api/v1/workspaces/{user['personal_workspace_id']}"
        doc, _ = put_document(client, workspace, headers, "Ставка налога составляет 7%.")
        chat = client.post(workspace + "/chats", headers=headers, json={}).json()["id"]
        for question in ("Какова ставка налога?", "Какая ставка налога?"):
            response = client.post(
                f"{workspace}/chats/{chat}/messages",
                headers=headers,
                json={
                    "client_message_id": str(uuid4()),
                    "question": question,
                    "scope": {"type": "documents", "document_ids": [doc.rsplit("/", 1)[-1]]},
                    "use_history": True,
                },
            )
            assert response.status_code == 201, response.text
        assert len(llm.prepared) == len(llm.generated) == 2
        assert all(a is b for a, b in zip(llm.prepared, llm.generated, strict=True))
        assert all(not request.history for request in llm.generated)


def test_memory_history_limit_one_keeps_only_most_recent_pair():
    from app.llm.mock import MockLLM

    class Recorder:
        def __init__(self):
            self.requests = []

        def generate(self, request):
            self.requests.append(request)
            return MockLLM().generate(request)

    adapter = Recorder()
    app = create_memory_app(
        AlphaSettings(_env_file=None, env="test", chat_history_turns=1), llm=adapter
    )
    with TestClient(app, base_url="https://testserver") as client:
        user, headers = register(client, "onehistory@example.test")
        workspace = f"/api/v1/workspaces/{user['personal_workspace_id']}"
        doc, _ = put_document(client, workspace, headers, "Ставка налога составляет 7%.")
        chat = client.post(workspace + "/chats", headers=headers, json={}).json()["id"]
        questions = (
            "Какова ставка налога?",
            "Какова ставка налога!",
            "Какова ставка налога?",
        )
        for question in questions:
            response = client.post(
                f"{workspace}/chats/{chat}/messages",
                headers=headers,
                json={
                    "client_message_id": str(uuid4()),
                    "question": question,
                    "scope": {"type": "documents", "document_ids": [doc.rsplit("/", 1)[-1]]},
                    "use_history": True,
                },
            )
            assert response.status_code == 201, response.text
            assert response.json()["assistant_message"]["status"] == "answered", (
                question,
                response.text,
            )
    assert len(adapter.requests) == 3
    assert not adapter.requests[0].history
    assert len(adapter.requests[1].history) == len(adapter.requests[2].history) == 1
    assert adapter.requests[2].history[0].question == questions[1]


def test_failed_message_retries_from_server_history():
    from app.llm.errors import LLMUnavailable
    from app.llm.mock import MockLLM

    class RetryLLM:
        failing = True

        def generate(self, request):
            if self.failing:
                raise LLMUnavailable("unavailable")
            return MockLLM().generate(request)

    llm = RetryLLM()
    with TestClient(create_memory_app(llm=llm), base_url="https://testserver") as client:
        user, headers = register(client, "recover@example.test")
        workspace = f"/api/v1/workspaces/{user['personal_workspace_id']}"
        put_document(client, workspace, headers, "The tax rate is seven percent.")
        chat = client.post(workspace + "/chats", json={}, headers=headers).json()
        messages = f"{workspace}/chats/{chat['id']}/messages"
        original = {
            "client_message_id": str(uuid4()),
            "question": "What is the tax rate?",
            "scope": {"type": "workspace"},
            "use_history": True,
        }
        assert client.post(messages, json=original, headers=headers).status_code == 503
        first_page = client.get(messages, params={"limit": 1}).json()
        saved_answer = first_page["items"][0]
        second_page = client.get(
            messages, params={"limit": 1, "cursor": first_page["next_cursor"]}
        ).json()
        saved = second_page["items"][0]
        assert saved_answer["generation_status"] == "failed"
        assert saved_answer["reply_to_id"] == saved["id"]
        restored = {
            "client_message_id": saved["client_message_id"],
            "question": saved["content"],
            "scope": saved["scope"],
            "use_history": saved["use_history"],
        }
        assert restored == original
        llm.failing = False
        response = client.post(messages, json=restored, headers=headers)
        assert response.status_code == 201
        assert response.json()["assistant_message"]["id"] == saved_answer["id"]
        assert len(client.get(messages).json()["items"]) == 2
