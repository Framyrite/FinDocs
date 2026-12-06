"""Normalization shared between chat retries and scope resolution."""

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from app.llm.generation import HistoryTurn
from app.retrieval.lexical import normalize_stems

HISTORY_REFERENCE = re.compile(
    r"\b(?:него|нее|нему|ней|них|ними|это|этот|эта|эти|этого|этой|этом|"
    r"этим|этих|такой|такая|такое|такие|вышеупомянут\w*|предыдущ\w*|"
    r"it|its|they|them|their|that|those|previous)\b"
)


class ScopeInputError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class Scope:
    type: Literal["workspace", "documents", "folders"]
    document_ids: tuple[UUID, ...] = ()
    folder_ids: tuple[UUID, ...] = ()
    include_subfolders: bool = True

    def normalized(self) -> "Scope":
        if self.type == "workspace" and not self.document_ids and not self.folder_ids:
            return self
        if self.type == "documents" and not self.folder_ids:
            if not self.document_ids:
                raise ScopeInputError("scope_empty", "Выбери хотя бы один документ.")
            if len(self.document_ids) > 100:
                raise ScopeInputError("validation_error", "Можно выбрать до 100 документов.")
            return Scope("documents", tuple(sorted(set(self.document_ids))))
        if self.type == "folders" and not self.document_ids:
            if not self.folder_ids:
                raise ScopeInputError("scope_empty", "Выбери хотя бы одну папку.")
            if len(self.folder_ids) > 20 or type(self.include_subfolders) is not bool:
                raise ScopeInputError("validation_error", "Некорректная область папок.")
            return Scope(
                "folders",
                folder_ids=tuple(sorted(set(self.folder_ids))),
                include_subfolders=self.include_subfolders,
            )
        raise ScopeInputError("validation_error", "Недопустимый тип области поиска.")

    def json_value(self) -> dict:
        if self.type == "workspace":
            return {"type": "workspace"}
        if self.type == "folders":
            return {
                "type": "folders",
                "folder_ids": [str(item) for item in self.folder_ids],
                "include_subfolders": self.include_subfolders,
            }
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


def should_expand_search(question: str) -> bool:
    if len(set(normalize_stems(question))) < 6:
        return True
    return HISTORY_REFERENCE.search(question.casefold().replace("ё", "е")) is not None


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
