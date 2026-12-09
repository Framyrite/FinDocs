"""Wire models for the PostgreSQL chat API."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StrictBool, model_validator
from pydantic.json_schema import SkipJsonSchema
from pydantic_core import PydanticCustomError

from app.api.v1.auth import Input, TextValue


class WorkspaceScope(Input):
    type: Literal["workspace"]


class DocumentsScope(Input):
    type: Literal["documents"]
    document_ids: list[UUID] = Field(min_length=1, max_length=100)

    @model_validator(mode="before")
    @classmethod
    def reject_empty_documents(cls, value):
        if isinstance(value, dict) and value.get("document_ids") in (None, []):
            raise PydanticCustomError("scope_empty", "Выбери хотя бы один документ.")
        return value


class FoldersScope(Input):
    type: Literal["folders"]
    folder_ids: list[UUID] = Field(min_length=1, max_length=20)
    include_subfolders: StrictBool

    @model_validator(mode="before")
    @classmethod
    def reject_empty_folders(cls, value):
        if isinstance(value, dict) and value.get("folder_ids") in (None, []):
            raise PydanticCustomError("scope_empty", "Выбери хотя бы одну папку.")
        return value


ScopeInput = Annotated[WorkspaceScope | DocumentsScope | FoldersScope, Field(discriminator="type")]


class Question(Input):
    client_message_id: UUID
    question: TextValue
    # A missing or null scope is rejected by the handler with scope_required.
    scope: ScopeInput | SkipJsonSchema[None] = None
    use_history: StrictBool
