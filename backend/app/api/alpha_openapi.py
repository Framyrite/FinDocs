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
        return spec

    app.openapi = openapi
