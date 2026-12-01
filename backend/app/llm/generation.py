"""Alpha generation input, output, and validation (contract section 14.10)."""

import re
from dataclasses import dataclass, replace
from typing import Literal, Protocol

from app.domain.retrieval import RetrievedChunk
from app.retrieval.lexical import normalize_stems

MAX_SOURCES = 10
NUMERIC_FACT = re.compile(
    r"(?<!\w)(?:[€₽$]\s*)?[+−-]?\d+(?:[.,/:–-]\d+|[ \u00a0\u202f]\d{3}(?!\d))*"
    r"(?:\s*[%€₽$]|\s+(?:руб(?:л(?:ей|я|ь))?\.?|евро|доллар(?:ов|а)?)\b)?",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class ContextFragment:
    fragment_id: str
    chunk: RetrievedChunk
    label: str


def bounded_fragments(
    fragments: tuple[ContextFragment, ...], query: str
) -> tuple[ContextFragment, ...]:
    """Choose one relevant, exact span per retrieved chunk before model generation."""
    terms = set(normalize_stems(query))
    result = []
    for fragment in fragments:
        chunk = fragment.chunk
        if len(chunk.content) <= 4000:
            windows = [(0, len(chunk.content))]
        else:
            windows = [
                (start, min(start + 4000, len(chunk.content)))
                for start in range(0, len(chunk.content), 3500)
            ]
            windows.sort(
                key=lambda span: -len(
                    terms & set(normalize_stems(chunk.content[span[0] : span[1]]))
                )
            )
        start, end = windows[0]
        result.append(
            ContextFragment(
                f"F{len(result) + 1}",
                replace(
                    chunk,
                    content=chunk.content[start:end],
                    start_char=chunk.start_char + start,
                    end_char=chunk.start_char + end,
                ),
                fragment.label,
            )
        )
    return tuple(result)


@dataclass(frozen=True, slots=True)
class HistoryTurn:
    question: str
    answer: str


@dataclass(frozen=True, slots=True)
class GenerationRequest:
    question: str
    fragments: tuple[ContextFragment, ...]
    history: tuple[HistoryTurn, ...] = ()
    allow_partial: bool = False


@dataclass(frozen=True, slots=True)
class GenerationResult:
    supported: Literal["full", "partial", "none"]
    answer: str
    used_fragments: tuple[str, ...]


class LLMAdapter(Protocol):
    def generate(self, request: GenerationRequest) -> GenerationResult: ...


INSUFFICIENT = GenerationResult("none", "", ())


def validate_generation_result(
    request: GenerationRequest, result: GenerationResult
) -> GenerationResult:
    """Discard answers that use unknown evidence or introduce numeric facts."""
    fragment_by_id = {fragment.fragment_id: fragment for fragment in request.fragments}
    used = tuple(dict.fromkeys(result.used_fragments))
    answer = result.answer.strip()
    if (
        len(fragment_by_id) != len(request.fragments)
        or result.supported == "none"
        or (result.supported == "partial" and not request.allow_partial)
        or not answer
        or not 1 <= len(used) <= MAX_SOURCES
        or any(fragment_id not in fragment_by_id for fragment_id in used)
    ):
        return INSUFFICIENT

    def facts(text: str) -> set[str]:
        return {
            re.sub(r"\s+", "", match.group().casefold()).replace("−", "-")
            for match in NUMERIC_FACT.finditer(text)
        }

    supported_facts = set().union(*(facts(fragment_by_id[key].chunk.content) for key in used))
    if not facts(answer) <= supported_facts:
        return INSUFFICIENT
    return GenerationResult(result.supported, answer, used)
