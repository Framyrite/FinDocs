"""Build Alpha TXT citations from the model's verified evidence."""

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
    end_char: int = Field(gt=0)


class AlphaSource(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    document_id: UUID
    filename: str
    format: Literal["txt"]
    run_id: UUID
    block_id: UUID
    chunk_id: UUID
    start_char: int = Field(ge=0)
    end_char: int = Field(gt=0)
    quote: str
    location: TxtLocation
    location_label: str
    availability: Literal["available"]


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
            chunk.anchor.kind != "txt"
            or filename is None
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
                format="txt",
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
    return tuple(sources)
