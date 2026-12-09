"""Keep the Alpha application services independent of the HTTP layer."""

import ast
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.alpha_pg import create_postgres_app
from app.core.alpha_config import AlphaSettings
from app.services.errors import ServiceError


def test_services_do_not_import_http_modules():
    root = Path(__file__).resolve().parents[1] / "app" / "services"
    for path in root.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [name.name for name in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            else:
                continue
            assert all(
                not (name == prefix or name.startswith(prefix + "."))
                for name in names
                for prefix in ("app.api", "fastapi", "starlette")
            ), (path.name, node.lineno, names)


@pytest.mark.parametrize(
    ("code", "status"),
    [
        ("workspace_not_found", 404),
        ("forbidden", 403),
        ("workspace_archived", 409),
        ("format_mismatch", 415),
        ("empty_file", 422),
        ("file_too_large", 413),
        ("validation_error", 422),
        ("scope_required", 422),
        ("scope_empty", 422),
        ("question_too_long", 422),
        ("idempotency_mismatch", 422),
        ("message_in_progress", 409),
        ("chat_archived", 409),
        ("chat_busy", 409),
        ("context_changed", 409),
        ("too_many_requests", 429),
        ("llm_unavailable", 503),
        ("llm_timeout", 504),
        ("service_unavailable", 503),
    ],
)
def test_service_error_is_translated_at_http_boundary(tmp_path, code, status):
    settings = AlphaSettings(
        _env_file=None,
        env="test",
        database_url="postgresql+psycopg://user:pass@localhost/db",
        cursor_secret="test-secret",
        blob_dir=tmp_path,
        min_free_disk_gb=0,
    )
    app = create_postgres_app(settings)

    @app.get("/api/test-service-error")
    def failure():
        raise ServiceError(code, "safe message", details={"test": 1}, retry_after=5)

    with TestClient(app) as client:
        response = client.get("/api/test-service-error")
    assert response.status_code == status
    assert response.json()["error"]["code"] == code
    assert response.json()["error"]["details"] == {"test": 1}
    assert response.json()["error"]["request_id"] == response.headers["x-request-id"]
    assert response.headers["retry-after"] == "5"


def test_chat_service_accepts_application_command_without_http_objects():
    import inspect

    from app.services.chat_generation import AskCommand, ask_question

    parameters = inspect.signature(ask_question).parameters
    assert "command" in parameters
    assert "request" not in parameters and "response" not in parameters
    assert set(AskCommand.__dataclass_fields__) == {
        "user_id",
        "workspace_id",
        "chat_id",
        "client_message_id",
        "question",
        "scope",
        "use_history",
    }


def test_mutating_alpha_and_beta_operations_document_body_limit_errors(tmp_path):
    import yaml

    settings = AlphaSettings(
        _env_file=None,
        env="test",
        database_url="postgresql+psycopg://user:pass@localhost/db",
        cursor_secret="test-secret",
        blob_dir=tmp_path,
        min_free_disk_gb=0,
    )
    generated = create_postgres_app(settings).openapi()["paths"]
    contract_path = Path(__file__).resolve().parents[2] / "docs/mvp2.0/openapi.yaml"
    contract = yaml.safe_load(contract_path.read_text(encoding="utf-8"))["paths"]
    for path, methods in generated.items():
        if not path.startswith("/api/v1/"):
            continue
        for method in ("post", "put", "patch", "delete"):
            if method not in methods:
                continue
            statuses = {"413"} if method == "delete" else {"413", "415"}
            assert statuses <= methods[method]["responses"].keys(), (path, method)
            assert statuses <= contract[path.removeprefix("/api")][method]["responses"].keys(), (
                path,
                method,
            )
