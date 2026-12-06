"""Persistence-independent processing data from contract section 14.5."""

from dataclasses import dataclass
from typing import Literal
from uuid import UUID

type DocumentFormat = Literal["txt", "pdf", "docx"]
type BlockType = Literal["text", "paragraph", "heading", "list_item", "table_row"]


@dataclass(frozen=True, slots=True)
class Anchor:
    kind: DocumentFormat
    page: int | None = None
    paragraph: int | None = None
    section: tuple[str, ...] = ()
    table: int | None = None
    row: int | None = None
    heading_level: int | None = None


@dataclass(frozen=True, slots=True)
class ExtractedBlock:
    position: int
    block_type: BlockType
    content: str
    start_char: int
    end_char: int
    anchor: Anchor


@dataclass(frozen=True, slots=True)
class ExtractedChunk:
    position: int
    block_position: int
    content: str
    start_char: int
    end_char: int
    token_count: int


@dataclass(frozen=True, slots=True)
class DocumentWarning:
    code: Literal["pages_without_text", "content_truncated", "unsupported_elements_skipped"]
    pages: tuple[int, ...] = ()


@dataclass(frozen=True, slots=True)
class ProcessingResult:
    document_id: UUID
    format: DocumentFormat
    extracted_text: str
    blocks: tuple[ExtractedBlock, ...]
    chunks: tuple[ExtractedChunk, ...]
    page_count: int | None
    warnings: tuple[DocumentWarning, ...]
    parser_name: str
    parser_version: str
    pipeline_version: int
    tokenizer_sha256: str
    chunk_size: int
    chunk_overlap: int

    def validate(self) -> None:
        """Reject inconsistent processing results before publication."""
        if self.format not in ("txt", "pdf", "docx"):
            raise ValueError("Неизвестный формат документа.")
        if not self.blocks or not self.chunks or not self.extracted_text.strip():
            raise ValueError("В результате обработки должны быть текст, блоки и чанки.")
        if self.format == "pdf":
            if self.page_count is None or self.page_count < 1:
                raise ValueError("Результат PDF должен содержать число страниц.")
        elif self.page_count is not None:
            raise ValueError("Число страниц применяется только к PDF.")
        if self.format == "txt" and (
            len(self.blocks) != 1
            or self.blocks[0].block_type != "text"
            or self.blocks[0].start_char != 0
            or self.blocks[0].end_char != len(self.extracted_text)
            or self.warnings
        ):
            raise ValueError("TXT должен иметь один текстовый блок без предупреждений.")
        if (
            not self.parser_name.strip()
            or not self.parser_version.strip()
            or self.pipeline_version < 1
            or not 0 <= self.chunk_overlap < self.chunk_size
            or len(self.tokenizer_sha256) != 64
            or set(self.tokenizer_sha256) - set("0123456789abcdef")
        ):
            raise ValueError("Некорректные метаданные обработки.")

        for position, block in enumerate(self.blocks):
            if block.position != position:
                raise ValueError("Позиции блоков должны идти подряд.")
            if block.anchor.kind != self.format or (
                self.format == "txt" and block.anchor != Anchor(kind="txt")
            ):
                raise ValueError("Якорь блока не соответствует формату.")
            if not 0 <= block.start_char < block.end_char <= len(self.extracted_text):
                raise ValueError("Координаты блока выходят за пределы текста.")
            if block.content != self.extracted_text[block.start_char : block.end_char]:
                raise ValueError("Содержимое блока не совпадает с извлечённым текстом.")

        for position, chunk in enumerate(self.chunks):
            if chunk.position != position or not 0 <= chunk.block_position < len(self.blocks):
                raise ValueError("Некорректная позиция чанка или его блока.")
            block = self.blocks[chunk.block_position]
            if not block.start_char <= chunk.start_char < chunk.end_char <= block.end_char:
                raise ValueError("Координаты чанка выходят за пределы блока.")
            if chunk.content != self.extracted_text[chunk.start_char : chunk.end_char]:
                raise ValueError("Содержимое чанка не совпадает с извлечённым текстом.")
            if not 0 < chunk.token_count <= self.chunk_size:
                raise ValueError("Некорректное число токенов в чанке.")
