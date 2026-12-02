"""HTTP rules shared by the Alpha document backends."""

import re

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
