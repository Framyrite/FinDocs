"""HTTP rules shared by the Alpha document backends."""

import re
import unicodedata

from python_multipart.multipart import parse_options_header
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.requests import Request

from app.api.alpha_http import ApiError

MAX_TXT_MB = 10
MAX_TXT_BYTES = MAX_TXT_MB * 1024**2


def txt_too_large() -> ApiError:
    return ApiError(
        413,
        "file_too_large",
        "Размер файла превышает 10 МиБ.",
        details={"max_size_mb": MAX_TXT_MB},
    )


UPLOAD_LIMITS = {"txt": MAX_TXT_BYTES, "pdf": 50 * 1024**2, "docx": 20 * 1024**2}
MAX_UPLOAD_BODY = max(UPLOAD_LIMITS.values()) + 1024**2


def upload_too_large(max_bytes: int) -> ApiError:
    if max_bytes == MAX_TXT_BYTES:
        return txt_too_large()
    limit = max_bytes // 1024**2
    return ApiError(
        413,
        "file_too_large",
        f"Размер файла превышает {limit} МиБ.",
        details={"max_size_mb": limit},
    )


def upload_filename(raw: str) -> tuple[str, str, int]:
    name = unicodedata.normalize("NFC", raw.strip())
    if not 1 <= len(name) <= 255 or not name.isprintable() or "/" in name or chr(92) in name:
        raise ApiError(422, "validation_error", "Некорректное имя файла.")
    fmt = name.rpartition(".")[2].casefold()
    if fmt not in UPLOAD_LIMITS or "." not in name:
        raise ApiError(415, "unsupported_format", "Загрузи TXT, PDF или DOCX.")
    return name, fmt, UPLOAD_LIMITS[fmt]


class DocumentMultipartParser(MultiPartParser):
    def on_headers_finished(self) -> None:
        super().on_headers_finished()
        self.file_bytes = 0
        part = self._current_part
        if part.file is not None:
            if part.field_name != "file":
                raise MultiPartException("Unexpected file field.")
            _, _, self.file_limit = upload_filename(part.file.filename or "")

    def on_part_data(self, data: bytes, start: int, end: int) -> None:
        if self._current_part.file is not None:
            self.file_bytes += end - start
            if self.file_bytes > self.file_limit:
                raise upload_too_large(self.file_limit)
        super().on_part_data(data, start, end)


async def limit_upload_stream(request: Request):
    remaining = MAX_UPLOAD_BODY
    async for chunk in request.stream():
        if len(chunk) > remaining:
            if remaining:
                yield chunk[:remaining]
            raise ApiError(413, "payload_too_large", "Размер запроса превышает допустимый предел.")
        remaining -= len(chunk)
        yield chunk


async def parse_document_upload(request: Request) -> None:
    content_type, _ = parse_options_header(request.headers.get("content-type"))
    if content_type != b"multipart/form-data":
        return
    parser = DocumentMultipartParser(
        request.headers, limit_upload_stream(request), max_files=1, max_fields=8
    )
    try:
        # Keep FastAPI's native File/Form validation, schema and upload cleanup.
        request._form = await parser.parse()
    except MultiPartException as exc:
        raise ApiError(
            422,
            "validation_error",
            "Некорректная multipart-форма.",
            details={"fields": [{"path": "body.file", "reason": "invalid_multipart"}]},
        ) from exc


def original_range(requested: str, size: int) -> tuple[int, int]:
    match = re.fullmatch(r"bytes=([0-9]{0,20})-([0-9]{0,20})", requested)
    if match and any(match.groups()):
        first, last = match.groups()
        start = int(first) if first else max(0, size - int(last))
        end = min(size, int(last) + 1) if first and last else size
        if 0 <= start < end <= size:
            return start, end
    raise ApiError(
        416,
        "range_not_satisfiable",
        "Диапазон недоступен.",
        headers={"Content-Range": f"bytes */{size}"},
    )
