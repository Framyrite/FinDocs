"""Explicit Alpha entry point for a single-process, disposable dev/test environment."""

import asyncio
import secrets
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.alpha import create_alpha_app
from app.api.v1.auth import build_auth_routes
from app.api.v1.memory_chats import MemoryChats, build_chat_routes
from app.api.v1.memory_documents import MemoryDocuments, build_document_routes
from app.auth.alpha import AuthService, MemoryAuthRepository
from app.core.alpha_config import AlphaSettings
from app.llm.mock import MockLLM
from app.llm.ollama import OllamaLLMAdapter


def create_memory_app(settings: AlphaSettings | None = None, *, llm=None) -> FastAPI:
    config = AlphaSettings() if settings is None else settings
    if config.env not in ("dev", "test") or config.auth_mode != "accounts":
        raise ValueError("Хранилище в памяти доступно только для аккаунтов в dev/test.")
    auth = AuthService(
        MemoryAuthRepository(),
        config.argon2_max_concurrency,
        registration_open=config.registration_mode == "open",
        max_users=config.max_users,
        environment=config.env,
        password_blocklist=config.password_blocklist,
    )
    documents = MemoryDocuments(
        auth,
        max_count=config.max_documents,
        max_bytes=1024**3,
        secret=config.cursor_secret.get_secret_value().encode()
        if config.cursor_secret
        else secrets.token_bytes(32),
    )
    if llm is None:
        llm = OllamaLLMAdapter(config) if config.llm_provider == "ollama" else MockLLM()
    chats = MemoryChats(documents, llm, history_turns=config.chat_history_turns)

    @asynccontextmanager
    async def lifespan(_application):
        try:
            yield
        finally:
            tasks = list(documents.tasks)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    application = create_alpha_app(
        config,
        resolve_session=auth.resolve,
        lifespan=lifespan,
        routes=(
            build_auth_routes(auth),
            build_document_routes(documents, on_delete=chats.delete_document_context),
            build_chat_routes(chats),
        ),
    )
    application.state.auth_service = auth

    return application


app = create_memory_app()
