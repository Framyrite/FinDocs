import json
from dataclasses import replace
from uuid import uuid4

import httpx
import pytest

from app.chat.alpha_sources import build_alpha_sources
from app.core.config import Settings
from app.domain.processing import Anchor
from app.domain.retrieval import RetrievedChunk
from app.llm.errors import LLMTimeout, LLMUnavailable
from app.llm.generation import (
    INSUFFICIENT,
    ContextFragment,
    GenerationRequest,
    GenerationResult,
    HistoryTurn,
)
from app.llm.mock import MockLLM
from app.llm.ollama import OllamaLLMAdapter


@pytest.fixture
def generation_request():
    text = "🙂 Ставка 7%, сумма 1 000 ₽ на 12.10.2026."
    chunk = RetrievedChunk(
        chunk_id=uuid4(),
        block_id=uuid4(),
        document_id=uuid4(),
        run_id=uuid4(),
        position=0,
        content=text,
        start_char=2,
        end_char=2 + len(text),
        anchor=Anchor("txt"),
        score=1.0,
        rank=1,
        retriever="lexical",
    )
    return GenerationRequest(
        "Какова\nдоля?",
        (ContextFragment("F1", chunk, "Решение.txt"),),
        (HistoryTurn("Доля?", "9%"),),
    )


def ollama_reply(body):
    def handler(request):
        payload = json.loads(request.content)
        assert request.url.path == "/api/chat"
        assert payload["keep_alive"] == "5m"
        context = json.loads(payload["messages"][1]["content"])
        assert [*context] == ["history", "fragments", "question"]
        assert context["fragments"][0]["id"] == "F1"
        assert "\n" in context["question"]
        return httpx.Response(
            200, json={"done": True, "message": {"role": "assistant", "content": json.dumps(body)}}
        )

    return OllamaLLMAdapter(Settings(), transport=httpx.MockTransport(handler))


@pytest.mark.parametrize(
    ("status", "answer", "used"),
    [
        ("full", "Доля 7%.", ["F9"]),
        ("full", "Доля 7%.\0", ["F1"]),
        ("full", "Доля 9%.", ["F1"]),
        ("full", "Дата 10.12.2026.", ["F1"]),
        ("full", "Сумма 1 000 €.", ["F1"]),
        ("partial", "Доля 7%.", ["F1"]),
    ],
)
def test_ollama_refuses_unknown_ids_and_unproven_facts(generation_request, status, answer, used):
    adapter = ollama_reply({"supported": status, "answer": answer, "used_fragments": used})
    assert adapter.generate(generation_request) == INSUFFICIENT


@pytest.mark.parametrize(
    ("source", "answer", "supported"),
    [
        ("1 января 2027 года", "1 января 2027", "full"),
        ("1 января 2027 года", "01.01.2027", "full"),
        ("01.02.2027", "2027-02-01", "full"),
        ("01.02.2027", "02.01.2027", "none"),
        ("1 января 2027 года", "01.01.2028", "none"),
        ("30.02.2027", "2027-02-30", "none"),
    ],
)
def test_ollama_compares_calendar_dates_across_formats(
    generation_request, source, answer, supported
):
    (fragment,) = generation_request.fragments
    content = f"Дата лекции: {source}."
    chunk = replace(
        fragment.chunk,
        content=content,
        end_char=fragment.chunk.start_char + len(content),
    )
    request = replace(generation_request, fragments=(replace(fragment, chunk=chunk),))
    adapter = ollama_reply(
        {"supported": "full", "answer": f"Лекция состоится {answer}.", "used_fragments": ["F1"]}
    )
    assert adapter.generate(request).supported == supported


def test_ollama_and_mock_generate_verifiable_run_citations(generation_request):
    chunk = generation_request.fragments[0].chunk
    original = "x " + chunk.content
    adapter = ollama_reply(
        {"supported": "full", "answer": "Ставка 7%.", "used_fragments": ["F1", "F1"]}
    )
    assert adapter.generate(generation_request) == GenerationResult("full", "Ставка 7%.", ("F1",))

    for generator in (adapter, MockLLM()):
        result = generator.generate(generation_request)
        names = {chunk.document_id: "source.txt"}
        (source,) = build_alpha_sources(generation_request, result, {chunk.run_id: original}, names)
        assert source.quote == original[source.start_char : source.end_char]
        assert source.location.start_char == source.start_char
        assert source.run_id == chunk.run_id
        assert source.id.version == 4
        assert len(source.model_dump()) == 13
        assert not build_alpha_sources(generation_request, result, {uuid4(): original}, names)
        assert not build_alpha_sources(generation_request, result, {chunk.run_id: "wrong"}, names)


def test_bad_model_format_and_timeout_are_distinct_from_refusal(generation_request):
    invalid = ollama_reply({"supported": True, "answer": "7%", "used_fragments": ["F1"]})
    with pytest.raises(LLMUnavailable):
        invalid.generate(generation_request)

    def time_out(request):
        raise httpx.ReadTimeout("Ollama timed out", request=request)

    adapter = OllamaLLMAdapter(Settings(), transport=httpx.MockTransport(time_out))
    with pytest.raises(LLMTimeout):
        adapter.generate(generation_request)

    assert adapter.generate(replace(generation_request, fragments=())) == INSUFFICIENT


def test_alpha_budget_chooses_short_evidence_and_preserves_its_offsets(generation_request):
    first = generation_request.fragments[0]
    long = "текст " * 5000
    oversized = replace(
        first,
        fragment_id="F0",
        chunk=replace(first.chunk, content=long, end_char=first.chunk.start_char + len(long)),
    )
    adapter = OllamaLLMAdapter(Settings(llm_context_tokens=1100, llm_max_output_tokens=100))
    trimmed = adapter.prepare_generation(replace(generation_request, fragments=(oversized, first)))
    assert trimmed.fragments == (first,)
    partial = adapter.prepare_generation(replace(generation_request, fragments=(oversized,)))
    (fragment,) = partial.fragments
    assert fragment.chunk.content == long[: fragment.chunk.end_char - fragment.chunk.start_char]


def test_long_evidence_is_bounded_and_keeps_relevant_tail_coordinates(generation_request):
    from app.llm.generation import bounded_fragments

    fragment = generation_request.fragments[0]
    content = "длинныйтекст " * 400 + " ставка 7 процентов"
    chunk = replace(
        fragment.chunk, content=content, end_char=fragment.chunk.start_char + len(content)
    )
    second_chunk = replace(
        fragment.chunk, chunk_id=uuid4(), content="ставка 8", start_char=0, end_char=len("ставка 8")
    )
    second = replace(fragment, fragment_id="F2", chunk=second_chunk)
    parts = bounded_fragments((replace(fragment, chunk=chunk), second), "ставка")
    assert len(parts) == 2
    assert parts[1].chunk == second_chunk
    assert "ставка" in parts[0].chunk.content
    assert len({part.fragment_id for part in parts}) == len(parts)
    original = "x " + content
    assert len(parts[0].chunk.content) <= 4000
    assert parts[0].chunk.content == original[parts[0].chunk.start_char : parts[0].chunk.end_char]
    request = replace(generation_request, fragments=parts)
    result = GenerationResult("full", "ставка 7 процентов", (parts[0].fragment_id,))
    (source,) = build_alpha_sources(
        request, result, {chunk.run_id: original}, {chunk.document_id: "source.txt"}
    )
    assert source.quote == original[source.start_char : source.end_char]
    assert len(source.quote) <= 4000


def test_boundaries_do_not_expose_partial_words_or_numeric_facts(generation_request):
    from app.llm.generation import bounded_fragments, safe_span, validate_generation_result

    start, end = safe_span("слово 12 000 рублей конец", 9, 12)
    assert start == end
    fragment = generation_request.fragments[0]
    content = "а " * 1999 + "12000 " + "б " * 2000
    chunk = replace(
        fragment.chunk, content=content, end_char=fragment.chunk.start_char + len(content)
    )
    (bounded,) = bounded_fragments((replace(fragment, chunk=chunk),), "а")
    assert bounded.chunk.content == content[: bounded.chunk.end_char - chunk.start_char]
    assert len(bounded.chunk.content) <= 4000
    request = replace(generation_request, fragments=(bounded,))
    assert (
        validate_generation_result(request, GenerationResult("full", "12", ("F1",))) == INSUFFICIENT
    )
    start, end = safe_span("текст 12000 после", 8, 17)
    assert "12000" not in "текст 12000 после"[start:end]


def test_ordered_list_markers_are_not_numeric_facts(generation_request):
    from app.llm.generation import validate_generation_result

    first = generation_request.fragments[0]
    content = "Первый пункт и второй пункт. Сумма 12 рублей."
    chunk = replace(first.chunk, content=content, end_char=first.chunk.start_char + len(content))
    request = replace(generation_request, fragments=(replace(first, chunk=chunk),))
    result = GenerationResult("full", "1. Первый пункт\n2. Второй пункт", ("F1",))
    assert validate_generation_result(request, result) == result
    assert (
        validate_generation_result(request, replace(result, answer="1. Сумма 13 рублей"))
        == INSUFFICIENT
    )
    assert (
        validate_generation_result(request, replace(result, answer="1. 2026 год")) == INSUFFICIENT
    )
    assert validate_generation_result(request, replace(result, answer="12. мая")) == INSUFFICIENT


def test_ollama_prefix_does_not_clip_numeric_fact(generation_request):
    first = generation_request.fragments[0]
    adapter = OllamaLLMAdapter(Settings(llm_context_tokens=1100, llm_max_output_tokens=100))
    content = "а " * 5000
    chunk = replace(first.chunk, content=content, end_char=first.chunk.start_char + len(content))
    request = replace(generation_request, fragments=(replace(first, chunk=chunk),))
    (part,) = adapter.prepare_generation(request).fragments
    boundary = len(part.chunk.content)
    content = "а " * (boundary // 2 - 1) + "12000000000000000000" + " б" * 5000
    chunk = replace(chunk, content=content, end_char=chunk.start_char + len(content))
    request = replace(request, fragments=(replace(first, chunk=chunk),))
    (part,) = adapter.prepare_generation(request).fragments
    assert part.chunk.content == content[: part.chunk.end_char - chunk.start_char]
    assert "12000000000000000000" not in part.chunk.content
    assert not part.chunk.content[-1:].isdigit()


def test_consecutive_dates_are_not_list_markers(generation_request):
    from app.llm.generation import validate_generation_result

    for answer in (
        "12. мая\n13. июня",
        "1. мая\n2. июня",
        "1. May\n2. June",
        "1. Первый пункт\n2) Второй пункт",
    ):
        assert (
            validate_generation_result(
                generation_request, GenerationResult("full", answer, ("F1",))
            )
            == INSUFFICIENT
        )


def test_empty_safe_spans_remain_inside_window_and_are_dropped(generation_request):
    from app.llm.generation import bounded_fragments, safe_span

    text = "1" * 9000
    start, end = safe_span(text, 3500, 7500)
    assert 3500 <= start <= end <= 7500
    chunk = generation_request.fragments[0].chunk
    chunk = replace(chunk, content=text, end_char=chunk.start_char + len(text))
    assert bounded_fragments((replace(generation_request.fragments[0], chunk=chunk),), "") == ()


@pytest.mark.parametrize(
    "fact", ["12 тысяч рублей", "12 million dollars", "12 марта 2025", "12 Mar. 2025"]
)
def test_textual_amounts_and_dates_are_atomic(generation_request, fact):
    from app.llm.generation import safe_span, validate_generation_result

    text = "Факт " + fact + " конец"
    for boundary in (len("Факт 12"), len("Факт ") + len(fact) - 1):
        start, end = safe_span(text, 0, boundary)
        assert text[start:end] == "Факт "
        start, end = safe_span(text, boundary, len(text))
        assert text[start:end] == " конец"
    fragment = generation_request.fragments[0]
    chunk = replace(fragment.chunk, content=text, end_char=fragment.chunk.start_char + len(text))
    request = replace(generation_request, fragments=(replace(fragment, chunk=chunk),))
    full = GenerationResult("full", fact, ("F1",))
    assert validate_generation_result(request, full) == full
    assert validate_generation_result(request, replace(full, answer="12")) == INSUFFICIENT


def test_abbreviated_dates_are_not_list_markers(generation_request):
    from app.llm.generation import validate_generation_result

    for answer in ("1. янв. 2025\n2. фев. 2025", "1. Jan. 2025\n2. Feb. 2025"):
        assert (
            validate_generation_result(
                generation_request, GenerationResult("full", answer, ("F1",))
            )
            == INSUFFICIENT
        )


def test_citation_rejects_chunk_boundaries_inside_original_facts(generation_request):
    fragment = generation_request.fragments[0]
    result = GenerationResult("full", "12", ("F1",))
    for original, start, end in (
        ("Сумма 12 тысяч рублей", 0, 8),
        ("Сумма 12000", 6, 8),
        ("Дата 12 марта 2025", 5, 7),
        ("Сумма 12000", 8, 11),
    ):
        chunk = replace(fragment.chunk, content=original[start:end], start_char=start, end_char=end)
        request = replace(generation_request, fragments=(replace(fragment, chunk=chunk),))
        assert not build_alpha_sources(
            request,
            replace(result, answer=chunk.content),
            {chunk.run_id: original},
            {chunk.document_id: "source.txt"},
        )

    original = "предисловие ставка 12%"
    start = 3
    chunk = replace(
        fragment.chunk, content=original[start:], start_char=start, end_char=len(original)
    )
    request = replace(generation_request, fragments=(replace(fragment, chunk=chunk),))
    assert build_alpha_sources(
        request,
        replace(result, answer="12%"),
        {chunk.run_id: original},
        {chunk.document_id: "source.txt"},
    )


@pytest.mark.parametrize("fact", ["12 процентов", "12 процента", "12 percent", "12 per cent"])
def test_percent_words_are_atomic_and_equivalent_to_symbol(generation_request, fact):
    from app.llm.generation import safe_span, validate_generation_result

    text = "Ставка " + fact
    start, end = safe_span(text, 0, len("Ставка 12"))
    assert text[start:end] == "Ставка "
    fragment = generation_request.fragments[0]
    chunk = replace(fragment.chunk, content=text, end_char=fragment.chunk.start_char + len(text))
    request = replace(generation_request, fragments=(replace(fragment, chunk=chunk),))
    result = GenerationResult("full", "12%", ("F1",))
    assert validate_generation_result(request, result) == result
    assert validate_generation_result(request, replace(result, answer="12")) == INSUFFICIENT
    chunk = replace(chunk, content="Ставка 12%", end_char=chunk.start_char + len("Ставка 12%"))
    request = replace(request, fragments=(replace(fragment, chunk=chunk),))
    assert validate_generation_result(request, replace(result, answer=fact)) == replace(
        result, answer=fact
    )


def test_real_tokenizer_partial_number_cannot_be_cited(generation_request):
    from app.llm.generation import validate_generation_result
    from app.processing.chunking import split_into_chunk_ranges
    from app.processing.tokenizer import load_tokenizer

    tokenizer = load_tokenizer()
    for count in range(335, 351):
        original = "слово " * count + "сумма 12345678 рублей"
        number_start = original.index("12345678")
        candidates = [
            (start, end)
            for start, end in split_into_chunk_ranges(original, tokenizer)
            if number_start < end < number_start + 8
        ]
        if candidates:
            break
    assert candidates
    start, end = candidates[0]
    fragment = generation_request.fragments[0]
    chunk = replace(fragment.chunk, content=original[start:end], start_char=start, end_char=end)
    request = replace(generation_request, fragments=(replace(fragment, chunk=chunk),))
    result = GenerationResult("full", original[number_start:end], ("F1",))
    assert validate_generation_result(request, result) == result
    assert not build_alpha_sources(
        request, result, {chunk.run_id: original}, {chunk.document_id: "source.txt"}
    )


def test_bridge_supports_adapter_implementing_only_alpha_protocol(generation_request):
    from app.llm.generation import AlphaAdapterBridge, GenerationResult

    class NewAdapter:
        def prepare_generation(self, request):
            return request

        def generate_prepared(self, request):
            return GenerationResult("none", "", ())

    adapter = AlphaAdapterBridge(NewAdapter())
    prepared = adapter.prepare_generation(generation_request)
    assert adapter.generate_prepared(prepared).supported == "none"


def test_ruble_sentence_period_does_not_change_amount_or_quote(generation_request):
    text = "Размер резерва составляет 273 500 рублей. Срок — 17 мая 2028 года."
    part = generation_request.fragments[0]
    chunk = replace(part.chunk, content=text, start_char=0, end_char=len(text))
    request = replace(generation_request, fragments=(replace(part, chunk=chunk),))

    def sources(answer):
        return build_alpha_sources(
            request,
            GenerationResult("full", answer, ("F1",)),
            {chunk.run_id: text},
            {chunk.document_id: "reserve.txt"},
        )

    assert not sources("273 501 рублей")
    assert not sources("273 500 евро")
    assert not sources("273 500 тысяч рублей")
    assert sources("273 500 рублей")[0].quote == text
    assert sources("273 500 рублей.")[0].quote == text
