"""Extract PDF and DOCX text in the bounded processing subprocess."""

from io import BytesIO
from pathlib import PurePosixPath
from uuid import UUID
from zipfile import BadZipFile, ZipFile

from app.domain.processing import (
    Anchor,
    BlockType,
    DocumentWarning,
    ExtractedBlock,
    ExtractedChunk,
    ProcessingResult,
)

from .chunking import CHUNK_OVERLAP, CHUNK_SIZE, split_into_token_windows
from .errors import ContentTooLargeError, EmptyDocumentError
from .processor import MAX_EXTRACTED_CHARS
from .tokenizer import TOKENIZER_SHA256, load_tokenizer

MAX_PDF_PAGES = 500
MAX_ZIP_ENTRIES = 2000
MAX_ZIP_BYTES = 200 * 1024**2
MAX_COMPRESSION_RATIO = 100


class OfficeDocumentError(ValueError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def inspect_docx(data: bytes):
    """Validate the ZIP directory without unpacking or writing any entries."""
    try:
        with ZipFile(BytesIO(data)) as archive:
            entries = archive.infolist()
    except BadZipFile as exc:
        raise OfficeDocumentError("document_corrupted") from exc
    if len(entries) > MAX_ZIP_ENTRIES or sum(e.file_size for e in entries) > MAX_ZIP_BYTES:
        raise OfficeDocumentError("archive_too_large")
    seen = set()
    for entry in entries:
        name = entry.filename
        path = PurePosixPath(name.replace(chr(92), "/"))
        if path.is_absolute() or ".." in path.parts or ":" in name or name in seen:
            raise OfficeDocumentError("document_corrupted")
        seen.add(name)
        if path.name.casefold() == "vbaproject.bin":
            raise OfficeDocumentError("docx_macros")
        if entry.flag_bits & 1:
            raise OfficeDocumentError("document_corrupted")
        if entry.file_size > MAX_COMPRESSION_RATIO * max(1, entry.compress_size):
            raise OfficeDocumentError("archive_too_large")
    if not {"[Content_Types].xml", "word/document.xml"} <= seen:
        raise OfficeDocumentError("document_corrupted")


def _make_result(document_id, fmt, parser, version, items, *, pages=None, warnings=()):
    tokenizer = load_tokenizer()
    blocks = []
    chunks = []
    parts = []
    offset = 0
    for kind, content, anchor in items:
        content = content.replace("\0", "")
        if not content.strip():
            continue
        if offset + len(content) > MAX_EXTRACTED_CHARS:
            raise ContentTooLargeError
        position = len(blocks)
        blocks.append(
            ExtractedBlock(position, kind, content, offset, offset + len(content), anchor)
        )
        parts.append(content)
        for window in split_into_token_windows(content, tokenizer):
            chunks.append(
                ExtractedChunk(
                    len(chunks),
                    position,
                    content[window.start_char : window.end_char],
                    offset + window.start_char,
                    offset + window.end_char,
                    window.token_count,
                )
            )
        offset += len(content) + 2
    if not chunks:
        raise EmptyDocumentError
    result = ProcessingResult(
        document_id,
        fmt,
        "\n\n".join(parts),
        tuple(blocks),
        tuple(chunks),
        pages,
        warnings,
        parser,
        version,
        1,
        TOKENIZER_SHA256,
        CHUNK_SIZE,
        CHUNK_OVERLAP,
    )
    result.validate()
    return result


def process_pdf(data: bytes, document_id: UUID) -> ProcessingResult:
    import pypdf

    try:
        reader = pypdf.PdfReader(BytesIO(data))
        if reader.is_encrypted:
            raise OfficeDocumentError("pdf_encrypted")
        count = len(reader.pages)
        if count > MAX_PDF_PAGES:
            raise OfficeDocumentError("too_many_pages")
        items, blank = [], []
        size = 0
        for number, page in enumerate(reader.pages, 1):
            content = page.extract_text()
            if not content.strip():
                blank.append(number)
                continue
            size += len(content)
            if size > MAX_EXTRACTED_CHARS:
                raise ContentTooLargeError
            items.append(("text", content, Anchor("pdf", page=number)))
        if not items:
            if any(page.images for page in reader.pages):
                raise OfficeDocumentError("pdf_no_text_layer")
            raise EmptyDocumentError
    except (pypdf.errors.PyPdfError, ValueError, KeyError) as exc:
        if isinstance(exc, OfficeDocumentError):
            raise
        raise OfficeDocumentError("document_corrupted") from exc
    warnings = (DocumentWarning("pages_without_text", tuple(blank)),) if blank else ()
    return _make_result(
        document_id,
        "pdf",
        "pypdf",
        pypdf.__version__,
        items,
        pages=count,
        warnings=warnings,
    )


def process_docx(data: bytes, document_id: UUID) -> ProcessingResult:
    import docx
    from docx.table import Table
    from lxml.etree import XMLSyntaxError

    inspect_docx(data)
    try:
        document = docx.Document(BytesIO(data))
        items = []
        headings: list[tuple[int, str]] = []
        paragraph = table = 0
        for element in document.iter_inner_content():
            if isinstance(element, Table):
                table += 1
                for index, row in enumerate(element.rows, 1):
                    content = "\t".join(cell.text for cell in row.cells)
                    section = tuple(title for _, title in headings)
                    items.append(
                        (
                            "table_row",
                            content,
                            Anchor("docx", section=section, table=table, row=index),
                        )
                    )
                continue
            paragraph += 1
            style = element.style.name if element.style else ""
            content = element.text
            kind: BlockType = "paragraph"
            level = style.removeprefix("Heading ") if style.startswith("Heading ") else ""
            if content.strip() and (style == "Title" or level in "123456789" and len(level) == 1):
                depth = int(level) if level else 1
                headings = [(number, title) for number, title in headings if number < depth]
                headings.append((depth, content.strip()[:200]))
                kind = "heading"
            elif style.startswith("List ") or (
                element._p.pPr is not None and element._p.pPr.numPr is not None
            ):
                kind = "list_item"
            items.append(
                (
                    kind,
                    content,
                    Anchor(
                        "docx", paragraph=paragraph, section=tuple(title for _, title in headings)
                    ),
                )
            )
    except (XMLSyntaxError, ValueError, KeyError, BadZipFile) as exc:
        raise OfficeDocumentError("document_corrupted") from exc
    return _make_result(document_id, "docx", "python-docx", docx.__version__, items)
