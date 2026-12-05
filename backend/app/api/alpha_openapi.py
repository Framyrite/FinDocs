"""Describe the Alpha session cookie in FastAPI's generated OpenAPI."""

from fastapi import FastAPI

from app.api.v1.security import SESSION_COOKIE


def configure_alpha_openapi(app: FastAPI, *, accounts: bool) -> None:
    if not accounts:
        return
    generate = app.openapi

    def openapi():
        spec = generate()
        spec.setdefault("components", {}).setdefault("securitySchemes", {})["session"] = {
            "type": "apiKey",
            "in": "cookie",
            "name": SESSION_COOKIE,
        }
        spec["security"] = [{"session": []}]
        for path, methods in spec.get("paths", {}).items():
            if not path.startswith("/api/v1/"):
                continue
            for method in ("post", "put", "patch", "delete"):
                if method not in methods:
                    continue
                responses = methods[method].setdefault("responses", {})
                statuses = ("413",) if method == "delete" else ("413", "415")
                for status in statuses:
                    responses.setdefault(
                        status,
                        {
                            "description": "Тело запроса отклонено",
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/ErrorResponse"}
                                }
                            },
                        },
                    )
        return spec

    app.openapi = openapi
