from dataclasses import replace
from uuid import uuid4

from app.chat.alpha_sources import build_alpha_sources
from app.domain.processing import Anchor
from app.domain.retrieval import RetrievedChunk
from app.llm.generation import ContextFragment, GenerationRequest, GenerationResult


def make_fragments(texts):
    doc, run = uuid4(), uuid4()
    original = "\n".join(texts)
    fragments = []
    for i, text in enumerate(texts):
        start = original.index(text)
        chunk = RetrievedChunk(
            uuid4(),
            uuid4(),
            doc,
            run,
            i,
            text,
            start,
            start + len(text),
            Anchor("pdf"),
            1.0,
            i + 1,
            "lexical",
        )
        fragments.append(ContextFragment(f"F{i}", chunk, "source.pdf"))
    return doc, run, original, fragments


def test_selects_unique_quoted_evidence_without_dropping_other_documents():
    texts = ("История документа в 1571 году.", "В 1571 году приняты Тридцать девять статей.")
    doc, run, original, fragments = make_fragments(texts)
    request = GenerationRequest("Какой документ был принят в 1571 году?", tuple(fragments))
    result = GenerationResult(
        "full", "Документом, принятым в 1571 году, являются «Тридцать девять статей».", ("F0", "F1")
    )
    sources = build_alpha_sources(request, result, {run: original}, {doc: "source.pdf"})
    assert [s.quote for s in sources] == [texts[1]]
    other = uuid4()
    fragments[0] = replace(fragments[0], chunk=replace(fragments[0].chunk, document_id=other))
    sources = build_alpha_sources(
        replace(request, fragments=tuple(fragments)),
        result,
        {run: original},
        {doc: "source.pdf", other: "other.pdf"},
    )
    assert len(sources) == 2


def test_title_filter_keeps_all_confirming_fragments_and_ambiguous_answers():
    texts = (
        "В 1571 году обсуждались документы.",
        "В 1571 году приняты Тридцать девять статей.",
        "Тридцать девять статей приняты в 1571 году.",
    )
    doc, run, original, fragments = make_fragments(texts)
    question = "Какой документ был принят в 1571 году?"
    request = GenerationRequest(question, tuple(fragments))

    def sources(answer, req=request):
        result = GenerationResult("full", answer, ("F0", "F1", "F2"))
        return build_alpha_sources(req, result, {run: original}, {doc: "source.pdf"})

    assert [s.quote for s in sources("Это «Тридцать девять статей».")] == list(texts[1:])
    for answer in (
        "Да.",
        "Не «Тридцать девять статей».",
        "«Тридцать девять статей» и другие документы.",
        "«Тридцать девять статей», но обсуждались документы.",
        "«Тридцать девять статей» и «другой документ».",
    ):
        assert len(sources(answer)) == 3
    assert (
        len(
            sources(
                "Это «Тридцать девять статей».", replace(request, question=question + " Почему?")
            )
        )
        == 3
    )


def test_title_filter_preserves_sources_if_number_would_be_lost():
    texts = ("Документ принят в 1571 году.", "Тридцать девять статей.")
    doc, run, original, fragments = make_fragments(texts)
    request = GenerationRequest("Какой документ принят в 1571 году?", tuple(fragments))
    result = GenerationResult(
        "full", "Документ принят в 1571 году «Тридцать девять статей».", ("F0", "F1")
    )
    assert len(build_alpha_sources(request, result, {run: original}, {doc: "source.pdf"})) == 2

    result = GenerationResult("full", "«Тридцать девять статей».", ("F0", "F1"))
    assert len(build_alpha_sources(request, result, {run: original}, {doc: "source.pdf"})) == 2
