"""Build Alpha citations from the model's verified evidence."""

import re
from collections.abc import Mapping
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

from app.llm.generation import (
    NUMERIC_FACT,
    GenerationRequest,
    GenerationResult,
    validate_generation_result,
)


class TxtLocation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["txt"]
    start_char: int = Field(ge=0)
    end_char: int = Field(ge=1)


class AlphaSource(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    document_id: UUID
    filename: str
    format: Literal["txt", "pdf", "docx"]
    run_id: UUID
    block_id: UUID
    chunk_id: UUID
    start_char: int = Field(ge=0)
    end_char: int = Field(gt=0)
    quote: str
    location: TxtLocation
    location_label: str
    availability: Literal["available"]


def _narrow_title_sources(
    request: GenerationRequest, checked: GenerationResult, sources: list[AlphaSource]
) -> tuple[AlphaSource, ...]:
    """Narrow only an unambiguous single-title answer within one document run."""
    original = tuple(sources)
    if len(sources) < 2 or len({(s.document_id, s.run_id) for s in sources}) != 1:
        return original
    answer = checked.answer.casefold().strip()
    matches = list(re.finditer(r"«([^«»]+)»", answer))
    if len(matches) != 1 or answer.count("«") != 1 or answer.count("»") != 1:
        return original
    match = matches[0]
    title = match.group(1).strip()
    if len(title) < 6 or len(re.findall(r"[^\W_]+", title)) < 2:
        return original
    frame = answer[: match.start()] + " " + answer[match.end() :]
    # Compound questions and assertions need their complete evidence set.
    if request.question.count("?") > 1 or re.search(r"[;:!?]", frame.rstrip(".!?")):
        return original

    def words(text: str) -> set[str]:
        return set(re.findall(r"[^\W_]+", text.casefold()))

    frame_words = words(frame)
    question_words = words(request.question)
    if (frame_words | question_words) & {"не", "нет", "ни", "и", "или", "либо", "но", "однако"}:
        return original
    copulas = {"это", "является", "являются", "был", "была", "было", "были", "есть"}
    if any(
        word not in question_words
        and word not in copulas
        and not (len(word) >= 5 and any(w[:5] == word[:5] for w in question_words))
        for word in frame_words
    ):
        return original
    matching = [
        source
        for source in sources
        if re.search(r"(?<!\w)" + re.escape(title) + r"(?!\w)", source.quote.casefold())
    ]
    if not matching or len(matching) == len(sources):
        return original
    matched_ids = {source.chunk_id for source in matching}
    fragment_ids = tuple(
        fragment.fragment_id
        for fragment in request.fragments
        if fragment.fragment_id in checked.used_fragments and fragment.chunk.chunk_id in matched_ids
    )
    narrowed = validate_generation_result(
        request, GenerationResult(checked.supported, checked.answer, fragment_ids)
    )
    question_checked = validate_generation_result(
        request, GenerationResult(checked.supported, request.question, fragment_ids)
    )
    return (
        tuple(matching) if narrowed.used_fragments and question_checked.used_fragments else original
    )


def build_alpha_sources(
    request: GenerationRequest,
    result: GenerationResult,
    extracted_by_run: Mapping[UUID, str],
    filenames: Mapping[UUID, str],
) -> tuple[AlphaSource, ...]:
    """Check all used fragments against their original runs before issuing citations."""
    checked = validate_generation_result(request, result)
    used = set(checked.used_fragments)
    sources = []
    boundaries_by_run: dict[UUID, set[int]] = {}
    for fragment in request.fragments:
        if fragment.fragment_id not in used:
            continue

        chunk = fragment.chunk
        extracted = extracted_by_run.get(chunk.run_id)
        filename = filenames.get(chunk.document_id)
        if (
            filename is None
            or extracted is None
            or not 0 <= chunk.start_char < chunk.end_char <= len(extracted)
            or chunk.content != extracted[chunk.start_char : chunk.end_char]
        ):
            return ()

        boundaries_by_run.setdefault(chunk.run_id, set()).update((chunk.start_char, chunk.end_char))

        sources.append(
            AlphaSource(
                id=uuid4(),
                document_id=chunk.document_id,
                filename=filename,
                format=chunk.anchor.kind,
                run_id=chunk.run_id,
                block_id=chunk.block_id,
                chunk_id=chunk.chunk_id,
                start_char=chunk.start_char,
                end_char=chunk.end_char,
                quote=chunk.content,
                location=TxtLocation(
                    kind="txt", start_char=chunk.start_char, end_char=chunk.end_char
                ),
                location_label=f"символы {chunk.start_char}–{chunk.end_char}",
                availability="available",
            )
        )
    for run_id, boundaries in boundaries_by_run.items():
        last_boundary = max(boundaries)
        for match in NUMERIC_FACT.finditer(extracted_by_run[run_id]):
            if match.start() >= last_boundary:
                break
            if any(match.start() < boundary < match.end() for boundary in boundaries):
                return ()
    return _narrow_title_sources(request, checked, sources)
