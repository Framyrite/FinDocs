import asyncio

import pytest
from starlette.requests import Request

from app.api.alpha_http import ApiError
from app.api.v1.documents_http import UPLOAD_LIMITS, parse_document_upload


@pytest.mark.parametrize("fmt", ["txt", "pdf", "docx"])
def test_multipart_stops_reading_when_file_exceeds_format_limit(monkeypatch, fmt):
    monkeypatch.setitem(UPLOAD_LIMITS, fmt, 8)
    chunks = iter(
        (
            b'--part\r\nContent-Disposition: form-data; name="file"; filename="sample.'
            + fmt.encode()
            + b'"\r\n\r\n12345678',
            b"9",
        )
    )

    async def receive():
        chunk = next(chunks, None)
        assert chunk is not None, "upload read past the oversized file"
        return {"type": "http.request", "body": chunk, "more_body": True}

    request = Request(
        {"type": "http", "headers": [(b"content-type", b"multipart/form-data; boundary=part")]},
        receive,
    )
    with pytest.raises(ApiError) as error:
        asyncio.run(parse_document_upload(request))
    assert error.value.status == 413
    assert error.value.code == "file_too_large"


def test_invalid_multipart_uses_documented_validation_status():
    async def receive():
        raise AssertionError("request without a boundary must not be read")

    request = Request(
        {"type": "http", "headers": [(b"content-type", b"multipart/form-data")]}, receive
    )
    with pytest.raises(ApiError) as error:
        asyncio.run(parse_document_upload(request))
    assert error.value.status == 422
    assert error.value.code == "validation_error"
