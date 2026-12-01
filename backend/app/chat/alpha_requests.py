"""Normalization shared between chat retries and scope resolution."""

import hashlib
import json
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from app.llm.generation import HistoryTurn


class ScopeInputError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class Scope:
    type: Literal["workspace", "documents"]
    document_ids: tuple[UUID, ...] = ()

    def normalized(self) -> "Scope":
        if self.type == "workspace" and not self.document_ids:
            return self
        if self.type != "documents":
            raise ScopeInputError("validation_error", "Недопустимый тип области поиска.")
        if not self.document_ids:
            raise ScopeInputError("scope_empty", "Выбери хотя бы один документ.")
        if len(self.document_ids) > 100:
            raise ScopeInputError("validation_error", "Можно выбрать до 100 документов.")
        return Scope("documents", tuple(sorted(set(self.document_ids))))

    def json_value(self) -> dict[str, str | list[str]]:
        if self.type == "workspace":
            return {"type": "workspace"}
        return {"type": "documents", "document_ids": [str(item) for item in self.document_ids]}


@dataclass(frozen=True, slots=True)
class NormalizedQuestion:
    question: str
    scope: Scope
    use_history: bool

    def fingerprint(self) -> bytes:
        payload = {
            "question": self.question,
            "scope": self.scope.json_value(),
            "use_history": self.use_history,
        }
        canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        return hashlib.sha256(canonical.encode()).digest()


def normalize_question(question: str, scope: Scope | None, use_history: bool) -> NormalizedQuestion:
    question = question.strip()
    if len(question) > 2000:
        raise ScopeInputError("question_too_long", "Вопрос длиннее 2000 символов.")
    if not question or type(use_history) is not bool:
        raise ScopeInputError("validation_error", "Некорректные параметры вопроса.")
    if scope is None:
        raise ScopeInputError("scope_required", "Выбери область поиска.")
    return NormalizedQuestion(question, scope.normalized(), use_history)


def history_dependencies(
    history: list[tuple[HistoryTurn, tuple[UUID, ...] | set[UUID]]],
    prompt_turns: tuple[HistoryTurn, ...],
    *,
    used_for_search: bool,
) -> set[UUID]:
    """Record the turns actually sent or used to expand the search question."""
    return {
        document_id
        for index, (turn, documents) in enumerate(history)
        if (index == 0 and used_for_search) or any(turn is retained for retained in prompt_turns)
        for document_id in documents
    }
