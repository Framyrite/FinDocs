"""Gamma v1 examples from the contract package, checked against OpenAPI and FastAPI."""

from pathlib import Path

import pytest
import yaml
from jsonschema import Draft202012Validator as Validator
from pydantic import ValidationError

from app.api.v1.responses import AssistantMessage
from app.domain.gamma_contracts import EmbeddingError

api = yaml.safe_load((Path(__file__).resolve().parents[2] / "docs/mvp2.0/openapi.yaml").read_text())
schemas = api["components"]["schemas"]


def refs(node):
    if isinstance(node, dict):
        if "$ref" in node:
            assert node["$ref"].startswith("#/")
            obj = api
            for key in node["$ref"][2:].split("/"):
                obj = obj[key]
        for child in node.values():
            refs(child)
    elif isinstance(node, list):
        for child in node:
            refs(child)


def test_openapi_refs_and_schemas():
    refs(api)
    for schema in schemas.values():
        Validator.check_schema(schema)


def valid(name, body, expected=True):
    validator = Validator({"components": api["components"], "$ref": "#/components/schemas/" + name})
    errors = list(validator.iter_errors(body))
    assert (not errors) == expected, (name, body, errors)
    if name == "AssistantMessage":
        if expected:
            assert AssistantMessage.model_validate(body).model_dump(mode="json") == body
        else:
            with pytest.raises(ValidationError):
                AssistantMessage.model_validate(body)


def test_gamma_examples():
    uid = "01234567-0000-4000-8000-012345678901"
    ts = "2026-12-07T10:00:00Z"
    msg = {
        "id": uid,
        "seq": 2,
        "role": "assistant",
        "reply_to_id": uid,
        "generation_status": "completed",
        "status": "insufficient_info",
        "content": "Недостаточно информации.",
        "redacted": False,
        "error": None,
        "sources": [],
        "created_at": ts,
        "updated_at": ts,
    }
    meta = {"retriever": "fts", "degraded": True}
    valid("AssistantMessage", msg)
    valid("AssistantMessage", dict(msg, meta=None), False)
    valid("AssistantMessage", dict(msg, meta=dict(meta, retriever="hybrid")), False)
    valid("AssistantMessage", dict(msg, meta=meta))
    valid("AssistantMessage", dict(msg, meta=meta, redacted=True, content=""), False)
    valid("AssistantMessage", dict(msg, meta=meta, generation_status="pending", status=None), False)
    valid("AssistantMessage", dict(msg, meta=dict(meta, model_id=1)), False)
    valid("AssistantMessage", dict(msg, status="partial"), False)
    valid("AssistantMessage", dict(msg, status="partial", redacted=True, content=""))
    result = dict(meta, embedding_model=None, items=[])
    valid("SearchResult", result)
    valid("SearchResult", dict(result, retriever="lexical"), False)
    valid("SearchResult", dict(result, vector=[1]), False)
    valid("SearchResult", dict(result, embedding_model="e5"), False)
    valid("SearchResult", dict(result, retriever="hybrid", degraded=False), False)
    valid("SearchResult", dict(result, retriever="hybrid", degraded=False, embedding_model="e5"))
    assert EmbeddingError("timeout").retryable and not EmbeddingError("invalid_output").retryable
