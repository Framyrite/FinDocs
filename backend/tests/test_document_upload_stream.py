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


def test_beta_upload_body_limit_allows_pdf_and_caps_all_multipart_bytes():
    from app.api.alpha_http import MAX_MULTIPART_BYTES, BodyLimitMiddleware
    from app.api.v1.documents_http import MAX_UPLOAD_BODY

    assert MAX_MULTIPART_BYTES == MAX_UPLOAD_BODY == 51 * 1024**2

    async def exercise(count):
        seen = 0
        sent = []
        scope = {
            "type": "http",
            "method": "POST",
            "path": "/api/v1/workspaces/id/documents",
            "headers": [(b"content-type", b"multipart/form-data; boundary=part")],
            "state": {"request_id": "test-request"},
        }

        async def receive():
            nonlocal seen
            seen += 1
            return {"type": "http.request", "body": b"x" * (1024**2), "more_body": seen < count}

        async def send(message):
            sent.append(message)

        async def app(_scope, inner_receive, inner_send):
            from starlette.formparsers import MultiPartException

            try:
                while (await inner_receive()).get("more_body"):
                    pass
                status = 200
            except MultiPartException:
                status = 422
            await inner_send({"type": "http.response.start", "status": status, "headers": []})
            await inner_send({"type": "http.response.body", "body": b""})

        await BodyLimitMiddleware(app)(scope, receive, send)
        return seen, sent[0]["status"]

    assert asyncio.run(exercise(12)) == (12, 200)
    assert asyncio.run(exercise(52)) == (52, 413)
