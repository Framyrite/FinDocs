"""Extract PDF and DOCX text in the bounded processing subprocess."""

from io import BytesIO
from pathlib import PurePosixPath
from statistics import median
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


def _pdf_column_groups(lines, width, boxes, body_size):
    """Find repeated wide gaps in body text and preserve column reading order."""

    if width <= 0 or not body_size:
        return [], set()
    intervals = []
    for index, line in enumerate(lines):
        chars = sorted((c for c in line["chars"] if c["text"].strip()), key=lambda c: c["x0"])
        size = median([c["size"] for c in chars] or [0])
        if size >= max(body_size * 1.25, body_size + 2):
            continue
        if any(line["top"] < y1 and line["bottom"] > y0 for _, y0, _, y1 in boxes):
            continue
        for left, right in zip(chars, chars[1:], strict=False):
            lo, hi = left["x1"], right["x0"]
            if hi - lo >= max(5, body_size * 0.8):
                lo, hi = max(lo, width * 0.4), min(hi, width * 0.6)
                if lo < hi:
                    intervals.append((lo, hi, index))
    points = []
    for lo, hi, index in intervals:
        points.extend(((lo, 1, index), (hi, -1, index)))
    active = set()
    best_count = 0
    midpoint = 0
    for x, kind, index in sorted(points, key=lambda p: (p[0], p[1])):
        if kind == 1:
            active.add(index)
            if len(active) > best_count:
                best_count, midpoint = len(active), x
        else:
            active.discard(index)
    best = {index for lo, hi, index in intervals if lo <= midpoint < hi}
    groups = []
    grouped_ids = set()
    start = 0
    while start < len(lines):
        if start not in best:
            start += 1
            continue
        end = start + 1
        while end < len(lines) and end in best:
            if any(
                lines[end - 1]["bottom"] <= y1 and lines[end]["top"] >= y0 for _, y0, _, y1 in boxes
            ):
                break
            end += 1
        if end - start >= 4:
            columns = [[], []]
            for line in lines[start:end]:
                # pdfplumber inserts spaces in line text even when the glyph
                # list contains none. Split the exact text, never re-extract it.
                chars = [c for c in line["chars"] if c["text"].strip()]
                content = line["text"]
                if "".join(c["text"] for c in chars) != "".join(content.split()):
                    break
                left = [c for c in chars if c["x1"] <= midpoint]
                if not left or chars[: len(left)] != left:
                    break
                count = sum(len(c["text"]) for c in left)
                offsets = [i for i, char in enumerate(content) if not char.isspace()]
                if count >= len(offsets):
                    break
                cut = offsets[count]
                columns[0].append(content[:cut].rstrip())
                columns[1].append(content[cut:])
            else:
                grouped_ids.update(id(line) for line in lines[start:end])
                groups.append((lines[start]["top"], lines[end - 1]["bottom"], columns))
        start = end
    return groups, grouped_ids


def _pdf_page_items(page, number):
    tables = sorted(page.find_tables(), key=lambda table: (table.bbox[1], table.bbox[0]))

    def outside_tables(char):
        x = (char["x0"] + char["x1"]) / 2
        y = (char["top"] + char["bottom"]) / 2
        return not any(x0 <= x <= x1 and y0 <= y <= y1 for x0, y0, x1, y1 in boxes)

    boxes = [table.bbox for table in tables]
    text_page = page.filter(outside_tables) if tables else page
    lines = text_page.extract_text_lines(return_chars=True)
    sizes = [char["size"] for line in lines for char in line["chars"] if char["text"].strip()]
    body_size = median(sizes) if sizes else 0
    column_groups, grouped_ids = _pdf_column_groups(lines, page.width, boxes, body_size)
    events = [
        (line["top"], line["x0"], "line", line) for line in lines if id(line) not in grouped_ids
    ]
    for top, bottom, columns in column_groups:
        events.append((top, 0, "columns", (bottom, columns)))
    events.extend(
        (table.bbox[1], table.bbox[0], "table", (index, table))
        for index, table in enumerate(tables, 1)
    )
    anchor = Anchor("pdf", page=number)
    paragraph = []
    previous_bottom = None

    for top, _, kind, payload in sorted(events, key=lambda event: event[:2]):
        line_size = 0
        if kind == "line":
            line_size = median(
                [char["size"] for char in payload["chars"] if char["text"].strip()] or [0]
            )
        heading = kind == "line" and line_size >= max(body_size * 1.25, body_size + 2)
        separated = previous_bottom is not None and top - previous_bottom > body_size * 0.7
        if paragraph and (kind in {"table", "columns"} or heading or separated):
            yield "paragraph", "\n".join(paragraph), anchor
            paragraph.clear()
        if kind == "columns":
            previous_bottom, columns = payload
            for column in columns:
                if column:
                    yield "paragraph", "\n".join(column), anchor
        elif kind == "table":
            table_index, table = payload
            rows = table.extract()
            headers = [str(cell or "").strip() for cell in rows[0]] if rows else []
            labels = bool(headers) and all(headers) and len(set(headers)) == len(headers)
            for row_index, row in enumerate(rows, 1):
                cells = [str(cell or "").strip() for cell in row]
                if not any(cells):
                    continue
                serialized = (
                    " | ".join(f"{key}: {value}" for key, value in zip(headers, cells, strict=True))
                    if labels and row_index > 1 and len(cells) == len(headers)
                    else " | ".join(cells)
                )
                yield (
                    "table_row",
                    serialized,
                    Anchor("pdf", page=number, table=table_index, row=row_index),
                )
            previous_bottom = None
        elif heading:
            yield "heading", payload["text"], anchor
            previous_bottom = payload["bottom"]
        else:
            paragraph.append(payload["text"])
            previous_bottom = payload["bottom"]
    if paragraph:
        yield "paragraph", "\n".join(paragraph), anchor


def process_pdf(data: bytes, document_id: UUID) -> ProcessingResult:
    import pdfplumber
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
        has_images = False
        with pdfplumber.open(BytesIO(data)) as pdf:
            for number, page in enumerate(pdf.pages, 1):
                page_items = list(_pdf_page_items(page, number))
                if not page_items:
                    blank.append(number)
                    has_images |= bool(page.images)
                for item in page_items:
                    size += len(item[1]) + 2
                    if size > MAX_EXTRACTED_CHARS:
                        raise ContentTooLargeError
                    items.append(item)
                page.close()
        if not items:
            if has_images:
                raise OfficeDocumentError("pdf_no_text_layer")
            raise EmptyDocumentError
    except (
        pypdf.errors.PyPdfError,
        pdfplumber.utils.exceptions.PdfminerException,
        ValueError,
        KeyError,
    ) as exc:
        if isinstance(exc, OfficeDocumentError):
            raise
        raise OfficeDocumentError("document_corrupted") from exc
    warnings = (DocumentWarning("pages_without_text", tuple(blank)),) if blank else ()
    return _make_result(
        document_id,
        "pdf",
        "pdfplumber",
        pdfplumber.__version__,
        items,
        pages=count,
        warnings=warnings,
    )


def _docx_cell_text(cell) -> str:
    from docx.table import Table

    pieces = []
    for item in cell.iter_inner_content():
        if isinstance(item, Table):
            for row in item.rows:
                cells = [_docx_cell_text(child) for child in row.cells]
                if any(cell.strip() for cell in cells):
                    pieces.append(" | ".join(cells))
        elif item.text.strip():
            pieces.append(item.text.strip())
    return " ".join(piece for piece in pieces if piece)


def process_docx(data: bytes, document_id: UUID) -> ProcessingResult:
    import docx
    from docx.opc.constants import RELATIONSHIP_TYPE as RT
    from docx.table import Table
    from lxml.etree import XMLSyntaxError

    inspect_docx(data)
    try:
        document = docx.Document(BytesIO(data))
        skipped_relations = {RT.HEADER, RT.FOOTER, RT.FOOTNOTES, RT.ENDNOTES, RT.COMMENTS}
        skipped_elements = document.element.xpath(
            ".//w:drawing | .//w:pict | .//w:object | .//w:txbxContent"
        )
        warnings = ()
        if skipped_elements or any(
            relation.reltype in skipped_relations for relation in document.part.rels.values()
        ):
            warnings = (DocumentWarning("unsupported_elements_skipped"),)
        items = []
        headings: list[tuple[int, str]] = []
        paragraph = table = 0
        for element in document.iter_inner_content():
            if isinstance(element, Table):
                table += 1
                headers = (
                    [_docx_cell_text(cell) for cell in element.rows[0].cells]
                    if element.rows
                    else []
                )
                labels = bool(headers) and all(headers) and len(set(headers)) == len(headers)
                for index, row in enumerate(element.rows, 1):
                    cells = [_docx_cell_text(cell) for cell in row.cells]
                    if not any(cell.strip() for cell in cells):
                        continue
                    content = (
                        " | ".join(
                            f"{key}: {value}" for key, value in zip(headers, cells, strict=True)
                        )
                        if labels and index > 1 and len(cells) == len(headers)
                        else " | ".join(cells)
                    )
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
            level = next(
                (
                    style.removeprefix(prefix)
                    for prefix in ("Heading ", "Заголовок ")
                    if style.startswith(prefix)
                ),
                "",
            )
            depth = None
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
                        "docx",
                        paragraph=paragraph,
                        section=tuple(title for _, title in headings),
                        heading_level=depth,
                    ),
                )
            )
    except (XMLSyntaxError, ValueError, KeyError, BadZipFile) as exc:
        raise OfficeDocumentError("document_corrupted") from exc
    return _make_result(
        document_id, "docx", "python-docx", docx.__version__, items, warnings=warnings
    )
