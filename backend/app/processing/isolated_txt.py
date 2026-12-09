"""Private subprocess entry point for bounded TXT processing."""

import json
import sys
from dataclasses import asdict
from uuid import UUID

MEMORY_LIMIT_EXIT_CODE = 70


def apply_linux_limits() -> None:
    if sys.platform != "linux":
        return

    import resource

    resource.setrlimit(resource.RLIMIT_AS, (1024**3, 1024**3))
    seconds = {"pdf": 180, "docx": 60}.get(sys.argv[2] if len(sys.argv) > 2 else "txt", 40)
    resource.setrlimit(resource.RLIMIT_CPU, (seconds - 5, seconds))
    resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))
    resource.setrlimit(resource.RLIMIT_FSIZE, (64 * 1024 * 1024, 64 * 1024 * 1024))


def parse_input():
    from app.processing import (
        ContentTooLargeError,
        EmptyDocumentError,
        InvalidTxtContentError,
        InvalidTxtEncodingError,
        process_txt_v2,
    )
    from app.processing.office import OfficeDocumentError, process_docx, process_pdf

    fmt = sys.argv[2] if len(sys.argv) > 2 else "txt"
    parser = {"txt": process_txt_v2, "pdf": process_pdf, "docx": process_docx}[fmt]
    try:
        result = parser(sys.stdin.buffer.read(), UUID(sys.argv[1]))
    except OfficeDocumentError as exc:
        json.dump({"document_error": exc.code}, sys.stdout)
    except (
        InvalidTxtEncodingError,
        InvalidTxtContentError,
        EmptyDocumentError,
        ContentTooLargeError,
    ) as exc:
        json.dump({"error": type(exc).__name__}, sys.stdout)
    else:
        json.dump({"result": asdict(result)}, sys.stdout, ensure_ascii=False, default=str)


def main() -> int:
    apply_linux_limits()
    try:
        parse_input()
    except MemoryError:
        return MEMORY_LIMIT_EXIT_CODE
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
