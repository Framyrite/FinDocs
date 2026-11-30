"""Configuration for the Alpha application and its worker."""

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
    allowed_origins: tuple[str, ...] = ("http://localhost:5173", "http://127.0.0.1:5173")
    trusted_proxies: tuple[str, ...] = ()
    cursor_secret: SecretStr | None = None
    argon2_max_concurrency: int = Field(default=2, ge=1)
    registration_mode: Literal["open", "closed"] = "open"
    max_users: int = Field(default=50, ge=1)
    max_storage_bytes: int = Field(default=1024**3, ge=1)
    llm_max_concurrency: int = Field(default=1, ge=1)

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

    @model_validator(mode="after")
    def validate_environment(self) -> "AlphaSettings":
        if self.env == "stand" and self.auth_mode == "legacy_single_user":
            raise ValueError("Режим legacy_single_user разрешён только в dev/test.")
        return self
