"""Configuration for the Alpha application and its worker."""

from ipaddress import ip_network
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator

from app.core.config import BACKEND_DIR, Settings


class AlphaSettings(Settings):
    auth_mode: Literal["accounts", "legacy_single_user"] = "accounts"
    database_url: SecretStr | None = None
    worker_database_url: SecretStr | None = None
    blob_dir: Path = BACKEND_DIR / "blobs"
    min_free_disk_gb: int = Field(default=5, ge=0)
    allowed_origins: tuple[str, ...] = ("http://localhost:5173", "http://127.0.0.1:5173")
    trusted_proxies: tuple[str, ...] = ()
    password_blocklist: Path | None = None
    cursor_secret: SecretStr | None = None
    argon2_max_concurrency: int = Field(default=2, ge=1)
    registration_mode: Literal["open", "closed"] = "open"
    workspace_delete_days: int = Field(default=7, ge=1)
    metrics_port: int = Field(default=0, ge=0, le=65535)
    max_users: int = Field(default=50, ge=1)
    max_storage_bytes: int = Field(default=1024**3, ge=1)
    llm_max_concurrency: int = Field(default=1, ge=1)
    chat_history_turns: int = Field(default=2, ge=0, le=2)
    retriever: Literal["lexical", "fts", "vector", "hybrid"] = "lexical"
    search_diagnostics: bool = False
    embedding_provider: Literal["sentence_transformers", "mock"] = "sentence_transformers"
    embedding_dir: Path = BACKEND_DIR / "models" / "gamma"
    embedding_concurrency: int = Field(default=1, ge=1, le=8)
    embeddings_required: bool = False

    @field_validator("allowed_origins")
    @classmethod
    def validate_allowed_origins(cls, origins: tuple[str, ...]) -> tuple[str, ...]:
        for origin in origins:
            parts = urlsplit(origin)
            if (
                not origin.isascii()
                or any(c.isspace() for c in origin)
                or "*" in origin
                or parts.scheme not in ("http", "https")
                or not parts.hostname
                or parts.username is not None
                or origin != f"{parts.scheme}://{parts.netloc}"
                or parts.port == 0
            ):
                raise ValueError("FINDOCS_ALLOWED_ORIGINS принимает только точные HTTP(S) origin.")
        return origins

    @field_validator("trusted_proxies")
    @classmethod
    def validate_trusted_proxies(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        for value in values:
            network = ip_network(value, strict=False)
            if network.prefixlen == 0:
                raise ValueError("Нельзя доверять всем узлам как proxy.")
        return values

    @model_validator(mode="after")
    def validate_environment(self) -> "AlphaSettings":
        if self.env == "stand" and self.embedding_provider == "mock":
            raise ValueError("MockEmbedding доступен только в dev/test.")
        if self.max_txt_size_mb != 10:
            raise ValueError("Alpha поддерживает только FINDOCS_MAX_TXT_SIZE_MB=10.")
        if self.auth_mode == "legacy_single_user" and self.trusted_proxies:
            raise ValueError("Legacy запускается напрямую без trusted_proxies.")
        if self.env == "stand" and self.auth_mode == "legacy_single_user":
            raise ValueError("Режим legacy_single_user разрешён только в dev/test.")
        if self.env == "stand" and (
            self.debug
            or self.llm_provider == "mock"
            or self.registration_mode == "open"
            or not self.allowed_origins
            or any(not origin.startswith("https://") for origin in self.allowed_origins)
            or not self.cursor_secret
            or not self.cursor_secret.get_secret_value().strip()
            or self.password_blocklist is None
            or not self.password_blocklist.is_file()
        ):
            raise ValueError(
                "stand требует HTTPS, Ollama, закрытую регистрацию, секрет курсоров, "
                "файл слабых паролей и отключённый debug."
            )
        return self
