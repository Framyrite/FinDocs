"""Publish the Alpha contract's response schemas on the FastAPI operations."""

from copy import deepcopy
from functools import lru_cache
from pathlib import Path

import yaml
from fastapi import FastAPI

CONTRACT_PATH = Path(__file__).resolve().parents[3] / "docs" / "mvp2.0" / "openapi.yaml"


def configure_alpha_openapi(app: FastAPI, *, accounts: bool) -> None:
    generate = app.openapi

    @lru_cache(maxsize=1)
    def openapi():
        spec = deepcopy(generate())
        contract = yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8"))
        if accounts:
            spec["security"] = contract["security"]
        components = spec.setdefault("components", {})
        for section in ("schemas", "responses", "headers", "securitySchemes"):
            # Preserve the models backing FastAPI's request parsing.
            components[section] = contract["components"].get(section, {}) | components.get(
                section, {}
            )
        # Request-model names can collide with contract response references.
        schemas = components["schemas"]
        shared = {"WorkspaceScope", "FoldersScope", "DocumentsScope"}
        aliases = {
            name: f"Contract{name}"
            for name, schema in contract["components"]["schemas"].items()
            if name not in shared and schemas[name] != schema
        }

        refs = {
            f"#/components/schemas/{name}": f"#/components/schemas/{alias}"
            for name, alias in aliases.items()
        }

        def contract_refs(obj):
            if isinstance(obj, dict):
                schema = {key: contract_refs(value) for key, value in obj.items()}
                if isinstance(schema.get("const"), str):
                    schema.setdefault("type", "string")
                return schema
            if isinstance(obj, list):
                return [contract_refs(item) for item in obj]
            if isinstance(obj, str):
                return refs.get(obj, obj)
            return obj

        for name, schema in contract["components"]["schemas"].items():
            if name not in shared:
                schemas[aliases.get(name, name)] = contract_refs(schema)
        components["responses"] = contract_refs(components["responses"])
        for path, methods in spec["paths"].items():
            declared = contract["paths"].get(path.removeprefix("/api"), {})
            for method, operation in methods.items():
                if method not in declared:
                    continue
                actual = operation["responses"]
                expected = declared[method]["responses"]
                # Keep the actual success codes so the coverage check still inspects the router.
                operation["responses"] = {
                    status: contract_refs(response)
                    for status, response in expected.items()
                    if not status.startswith("2") or status in actual
                } | {
                    status: response
                    for status, response in actual.items()
                    if status not in expected
                }
                if "422" in actual and "422" not in expected:
                    operation["responses"]["422"] = {"$ref": "#/components/responses/Validation"}
                if "security" in declared[method]:
                    operation["security"] = declared[method]["security"]
        return spec

    app.openapi = openapi
