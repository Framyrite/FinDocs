from app.retrieval.lexical import rank_texts


def test_source_phrases_and_interrogatives_do_not_hide_relevant_text():
    assert rank_texts(
        "Какая заповедь Моисея упоминается в статье применительно к запрету воровства?",
        ["Восьмая заповедь Моисея касается запрета воровства."],
    )
    assert rank_texts(
        "Сколько епископов заседает в палате лордов согласно статье?",
        ["Двадцать пять епископов входят в палату лордов."],
    )


def test_source_phrase_alone_does_not_match():
    assert not rank_texts("Какая упоминается в статье?", ["В статье упоминается история."])


def test_named_entity_guard_still_applies_to_fallback():
    assert not rank_texts(
        "Какая политика London касается торговли промышленности и экономики?",
        ["Политика торговли и промышленности была изменена."],
    )


def test_source_number_and_non_interrogative_words_are_preserved():
    from app.retrieval.lexical import QUERY_SOURCE_PHRASES

    assert QUERY_SOURCE_PHRASES.sub("", "согласно статье 15") == "согласно статье 15"
    assert QUERY_SOURCE_PHRASES.sub("", "упоминается в статье 10") == "упоминается в статье 10"
    assert rank_texts("Какое скольжение поверхности?", ["Скольжение поверхности."])


def test_pdf_tie_prefers_exact_number_not_substring():
    matches = rank_texts(
        "реформы документ 1571", ["реформы документ 21571", "реформы 1571"], kinds=["pdf", "pdf"]
    )
    assert [match.index for match in matches] == [1, 0]


def test_existing_strict_match_is_preserved():
    matches = rank_texts(
        "Какие реформы церкви были приняты?",
        ["Какие реформы церкви приняты.", "Реформы церкви приняты."],
    )
    assert matches[0].index == 0


def test_expansion_requires_numbers_names_and_acronyms():
    for question in (
        "Какая комиссия банка 2025?",
        "Какая комиссия банка London?",
        "Какая комиссия банка HSBC?",
    ):
        assert not rank_texts(question, ["Комиссия банка 2024"])
    assert rank_texts("Какая комиссия банка 2025?", ["Комиссия банка 2025"])


def test_numeric_query_without_formats_does_not_crash():
    rank_texts("Какая комиссия банка 2025?", ["Комиссия банка 2024"])
