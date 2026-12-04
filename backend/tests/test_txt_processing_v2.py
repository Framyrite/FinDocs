from dataclasses import replace
from uuid import uuid4

import pytest

from app.domain.processing import Anchor
from app.processing import (
    ContentTooLargeError,
    TokenizerContractError,
    process_txt,
    process_txt_v2,
    processor,
)


def test_v2_retains_original_coordinates_and_legacy_chunk_ranges():
    text = "Привет 🙂\r\n e\u0301  " * 200
    data = b"\xef\xbb\xbf" + text.encode()
    document_id = uuid4()

    result = process_txt_v2(data, document_id)
    legacy = process_txt(data, document_id)

    assert result.extracted_text == text
    assert result.blocks[0].anchor == Anchor(kind="txt")
    assert result.document_id == document_id
    assert result.page_count is None
    assert result.warnings == ()
    assert result.chunk_size == 350
    assert result.chunk_overlap == 50
    assert len(result.chunks) > 1
    assert [(c.start_char, c.end_char, c.content) for c in result.chunks] == [
        (c.start_char, c.end_char, c.content) for c in legacy.chunks
    ]
    assert all(chunk.token_count == 350 for chunk in result.chunks[:-1])
    assert 50 < result.chunks[-1].token_count <= 350


def test_v2_rejects_invalid_chunk_before_publication():
    result = process_txt_v2("Привет".encode(), uuid4())
    (chunk,) = result.chunks
    for invalid in (
        replace(chunk, end_char=100),
        replace(chunk, token_count=0),
        replace(chunk, block_position=-1),
        replace(chunk, content="Неверная цитата"),
    ):
        with pytest.raises(ValueError):
            replace(result, chunks=(invalid,)).validate()


def test_v2_counts_unicode_characters_before_tokenizing(monkeypatch):
    monkeypatch.setattr(processor, "MAX_EXTRACTED_CHARS", 1)
    assert process_txt_v2("🙂".encode(), uuid4()).extracted_text == "🙂"
    with pytest.raises(ContentTooLargeError, match="слишком много текста"):
        process_txt_v2("🙂я".encode(), uuid4())


def test_v2_localizes_tokenizer_loading_error(monkeypatch):
    def fail():
        raise RuntimeError("/private/model/tokenizer.json")

    monkeypatch.setattr(processor, "load_tokenizer", fail)
    with pytest.raises(TokenizerContractError) as raised:
        process_txt_v2(b"valid", uuid4())
    assert str(raised.value) == "Не удалось обработать документ. Попробуйте позже."
