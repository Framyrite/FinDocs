"""Authenticated fixtures for the Alpha live contract checks."""

import os
from uuid import uuid4

import requests
import schemathesis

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
