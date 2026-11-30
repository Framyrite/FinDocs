"""Private subprocess entry point for bounded TXT processing."""

import json
import sys
from dataclasses import asdict
from uuid import UUID

from app.processing import (
    ContentTooLargeError,
    EmptyDocumentError,
    InvalidTxtEncodingError,
    process_txt_v2,
)


def main():
    if sys.platform == "linux":
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (1024**3, 1024**3))
        resource.setrlimit(resource.RLIMIT_CPU, (35, 40))
        resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))
        resource.setrlimit(resource.RLIMIT_FSIZE, (64 * 1024 * 1024, 64 * 1024 * 1024))
    try:
        result = process_txt_v2(sys.stdin.buffer.read(), UUID(sys.argv[1]))
    except (InvalidTxtEncodingError, EmptyDocumentError, ContentTooLargeError) as exc:
        json.dump({"error": type(exc).__name__}, sys.stdout)
    else:
        json.dump({"result": asdict(result)}, sys.stdout, ensure_ascii=False, default=str)


if __name__ == "__main__":
    main()
