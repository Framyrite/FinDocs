"""Process TXT documents into blocks and overlapping chunks."""

from uuid import UUID, uuid5

from app.domain.processing import Anchor, ExtractedBlock, ExtractedChunk
from app.domain.processing import ProcessingResult as ProcessingResultV2

from .chunking import CHUNK_OVERLAP, CHUNK_SIZE, split_into_chunk_ranges, split_into_token_windows
from .errors import ContentTooLargeError, InvalidTxtContentError, TokenizerContractError
from .models import Chunk, DocumentBlock, ProcessingResult
from .tokenizer import TOKENIZER_SHA256, load_tokenizer
from .txt import decode_txt

MAX_EXTRACTED_CHARS = 5_000_000


def process_txt_v2(data: bytes, document_id: UUID) -> ProcessingResultV2:
    """Extract a TXT document for the v1 API pipeline without storage or HTTP."""
    text = decode_txt(data)
    if "\0" in text:
        raise InvalidTxtContentError("Файл повреждён или не читается.")
    if len(text) > MAX_EXTRACTED_CHARS:
        raise ContentTooLargeError("В документе слишком много текста.")

    try:
        windows = split_into_token_windows(text, load_tokenizer())
    except (RuntimeError, TokenizerContractError) as exc:
        raise TokenizerContractError("Не удалось обработать документ. Попробуйте позже.") from exc

    result = ProcessingResultV2(
        document_id=document_id,
        format="txt",
        extracted_text=text,
        blocks=(ExtractedBlock(0, "text", text, 0, len(text), Anchor(kind="txt")),),
        chunks=tuple(
            ExtractedChunk(
                position=position,
                block_position=0,
                content=text[window.start_char : window.end_char],
                start_char=window.start_char,
                end_char=window.end_char,
                token_count=window.token_count,
            )
            for position, window in enumerate(windows)
        ),
        page_count=None,
        warnings=(),
        parser_name="txt",
        parser_version="1",
        pipeline_version=1,
        tokenizer_sha256=TOKENIZER_SHA256,
        chunk_size=CHUNK_SIZE,
        chunk_overlap=CHUNK_OVERLAP,
    )
    result.validate()
    return result


def process_txt(
    data: bytes,
    document_id: UUID,
) -> ProcessingResult:
    """Decode TXT data and create deterministic blocks and chunks."""
    text = decode_txt(data)

    block_id = uuid5(document_id, "block:0")

    block = DocumentBlock(
        id=block_id,
        document_id=document_id,
        type="text",
        position=0,
        content=text,
        start_char=0,
        end_char=len(text),
    )

    tokenizer = load_tokenizer()
    ranges = split_into_chunk_ranges(text, tokenizer)

    chunks: list[Chunk] = []

    for position, (start_char, end_char) in enumerate(ranges):
        chunk = Chunk(
            id=uuid5(document_id, f"chunk:{position}"),
            document_id=document_id,
            block_id=block.id,
            position=position,
            content=block.content[start_char:end_char],
            start_char=start_char,
            end_char=end_char,
        )

        chunks.append(chunk)

    return ProcessingResult(
        document_id=document_id,
        blocks=[block],
        chunks=chunks,
    )
