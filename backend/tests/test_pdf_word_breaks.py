from uuid import uuid4

from app.domain.processing import Anchor
from app.domain.retrieval import RetrievedChunk
from app.llm.generation import ContextFragment, bounded_fragments
from app.retrieval.lexical import rank_texts


def test_pdf_break_search_is_scoped_and_preserves_score():
    text = "про-\nтестантизма истории"
    assert rank_texts("протестантизма", [text], kinds=["pdf"])
    assert not rank_texts("протестантизма", [text], kinds=["txt"])
    assert rank_texts("протестантизма", ["про-\nтестантизма"], kinds=["pdf"])
    assert not rank_texts("протестантизма", ["про-тестантизма"], kinds=["pdf"])
    assert not rank_texts("протестантизма", ["про-\nТестантизма"], kinds=["pdf"])
    assert not rank_texts("истории", ["ис\nтории"], kinds=["pdf"])
    match = rank_texts("протестантизма", [text], kinds=["pdf"])[0]
    assert match.match_count == 1


def test_bounded_fragment_is_exact_original_slice():
    text = "пусто " * 800 + "про-\nтестантизма" + " конец" * 800
    ids = [uuid4() for _ in range(4)]
    chunk = RetrievedChunk(
        *ids, 0, text, 10, 10 + len(text), Anchor("pdf", page=1), 1, 1, "lexical"
    )
    fragment = bounded_fragments((ContextFragment("F1", chunk, "pdf"),), "протестантизма")[0]
    assert "про-\nтестантизма" in fragment.chunk.content
    assert (
        fragment.chunk.content
        == text[fragment.chunk.start_char - 10 : fragment.chunk.end_char - 10]
    )


def test_pdf_word_break_variants_remain_local():
    assert not rank_texts("периода", ["пе-", "риода"], kinds=["pdf", "pdf"])
    assert not rank_texts("периода", ["пе-\nриода"], kinds=["docx"])
    assert not rank_texts("периода", ["пе-\n\nриода"], kinds=["pdf"])
    assert rank_texts("периода", ["Пе-\r\n  риода"], kinds=["pdf"])
    assert rank_texts("юго-запад", ["юго-\nзапад"], kinds=["pdf"])[0].coverage == 1
    assert rank_texts("истории", ["истории пе-\nриода"], kinds=["pdf"])[0].match_count == 1
