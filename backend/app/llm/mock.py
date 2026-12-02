"""Deterministic mock adapter for grounded demonstration answers."""

from typing import overload

from app.llm.adapter import LLMAdapter
from app.llm.generation import (
    INSUFFICIENT,
    MAX_SOURCES,
    GenerationRequest,
    GenerationResult,
    validate_generation_result,
)

MOCK_HEADER = "[MOCK] Найдены фрагменты по ключевым словам вопроса:"


class MockLLM(LLMAdapter):
    """Format supplied citations without generating new information."""

    @overload
    def generate(self, question: str, context: str) -> str: ...

    @overload
    def generate(self, question: GenerationRequest) -> GenerationResult: ...

    def generate(
        self, question: str | GenerationRequest, context: str | None = None
    ) -> str | GenerationResult:
        if isinstance(question, GenerationRequest):
            fragments = question.fragments[:MAX_SOURCES]
            if not fragments:
                return INSUFFICIENT
            return validate_generation_result(
                question,
                GenerationResult(
                    "full",
                    "\n".join(fragment.chunk.content for fragment in fragments),
                    tuple(fragment.fragment_id for fragment in fragments),
                ),
            )

        if not isinstance(question, str) or not isinstance(context, str):
            raise TypeError("question and context must be strings")

        if not question.strip():
            raise ValueError("question must not be empty")

        quotes = [line for line in context.split("\n") if line]

        lines = [MOCK_HEADER]

        for number, quote in enumerate(quotes, start=1):
            lines.append(f"{number}. «{quote}»")

        return "\n".join(lines)
