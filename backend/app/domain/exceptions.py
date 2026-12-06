from __future__ import annotations

from uuid import UUID


class StorageLayerError(Exception):
    """Базовое исключение слоя хранения."""

    def __init__(self, code: str, message: str = "", *, details: dict | None = None) -> None:
        self.details = details or {}
        self.code = code
        super().__init__(message or code)


class NotFound(StorageLayerError):
    """Запись не найдена или скрыта политикой RLS."""


class VersionConflict(StorageLayerError):
    """Условное обновление по version затронуло 0 строк."""

    def __init__(
        self,
        code: str = "version_conflict",
        current_version: int | None = None,
        message: str = "",
    ) -> None:
        self.current_version = current_version
        super().__init__(code, message)


class ConflictError(StorageLayerError):
    """Предсказуемый конфликт данных (email_taken, already_member и т.д.)."""


class OwnershipTransferRequired(ConflictError):
    def __init__(self, workspace_ids: tuple[UUID, ...]) -> None:
        self.workspace_ids = workspace_ids
        super().__init__("ownership_transfer_required")


class QuotaExceeded(StorageLayerError):
    """Превышена квота документов или места в пространстве."""

    def __init__(
        self,
        code: str,
        limit: int,
        used: int,
        message: str = "",
    ) -> None:
        self.limit = limit
        self.used = used
        super().__init__(code, message)


class Forbidden(StorageLayerError):
    """Операция запрещена для текущего участника."""


class DeleteForbidden(StorageLayerError):
    """Удаление запрещено политикой/триггером БД."""


class LeaseLost(StorageLayerError):
    """Worker потерял аренду задачи."""


class IntegrityViolation(StorageLayerError):
    """Неожиданное нарушение ограничения или триггера БД."""

    def __init__(self, constraint: str, message: str = "") -> None:
        self.constraint = constraint
        super().__init__("integrity_violation", message or constraint)


class StorageUnavailable(StorageLayerError):
    """БД или файловое хранилище временно недоступны."""


class InsufficientStorage(StorageUnavailable):
    """На томе файлового хранилища недостаточно места."""


class BlobTooLarge(StorageLayerError):
    """Превышен максимально допустимый размер файла."""
