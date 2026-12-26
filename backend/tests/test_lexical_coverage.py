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


def test_first_page_bibliographic_metadata_requires_single_scoped_document():
    texts = ["Вестник Академии. 2009. № 12.", "А. В. Иванов", "Статья об экономике."]
    kwargs = {"kinds": ["pdf"] * 3, "pages": [1] * 3, "positions": [0, 1, 2]}
    assert [
        m.index
        for m in rank_texts(
            "Кто является автором этой статьи?", texts, single_document=True, **kwargs
        )
    ] == [1]
    assert [
        m.index
        for m in rank_texts(
            "В каком журнале и в каком году опубликована статья?",
            texts,
            single_document=True,
            **kwargs,
        )
    ] == [0]
    assert not rank_texts(
        "Кто является автором этой статьи?",
        texts[:2],
        kinds=["pdf"] * 2,
        pages=[1, 1],
        positions=[0, 1],
    )
    assert not rank_texts(
        "Кто является автором этой статьи?",
        texts[:2],
        kinds=["pdf"] * 2,
        pages=[2, 2],
        positions=[0, 1],
        single_document=True,
    )
    assert not rank_texts(
        "Кто является автором этой статьи?",
        ["Вестник Академии. 2009.", "А. В. Иванов"],
        kinds=["pdf"] * 2,
        pages=[1, 1],
        positions=[0, 1],
        single_document=True,
    )


def test_bibliographic_intents_and_multi_topic_rejection():
    from app.retrieval.lexical import _bibliographic_matches

    texts = ["Вестник Академии. 2009. № 12.", "А. В. Иванов"]
    args = (texts, ["pdf", "pdf"], [1, 1], [0, 1])
    for query, index in [
        ("Назови автора статьи", 1),
        ("Где опубликована статья?", 0),
        ("В каком году вышла эта публикация?", 0),
        ("Как называется журнал?", 0),
    ]:
        assert [m.index for m in _bibliographic_matches(query, *args)] == [index]
    for query in [
        "Кто автор статьи и каковы выводы?",
        "Где опубликована статья Петрова?",
        "Кто автор статьи и в каком году она вышла?",
        "Кто автор статьи 15?",
    ]:
        assert not _bibliographic_matches(query, *args)


def test_ordinal_phrase_requires_specific_noun_and_unique_candidate():
    q = "Кто разработал первый автоматический компас?"
    assert rank_texts(q, ["Первый компас изготовил мастер."], single_document=True)
    assert not rank_texts(q, ["Первый результат получил мастер."], single_document=True)
    assert not rank_texts(
        q, ["Первый компас изготовил мастер.", "Первый компас описан здесь."], single_document=True
    )
    assert not rank_texts(
        "Кто разработал первый компас и когда?",
        ["Первый компас изготовил мастер."],
        single_document=True,
    )


def test_ordinal_chronology_requires_two_dates_near_phrase():
    q = "Какой хронологический период охватывает второй этап?"
    assert rank_texts(
        q,
        ["Второй этап продолжался с 1720 года до 1750 года."],
        kinds=["pdf"],
        single_document=True,
    )
    assert not rank_texts(
        q, ["Второй этап завершился в 1750 году."], kinds=["pdf"], single_document=True
    )


def test_ordinal_adjective_is_not_treated_as_target_noun():
    from app.retrieval.lexical import _ordinal_match

    assert not _ordinal_match(
        "Кто создал первый автоматический двигатель?",
        ["Первый автоматический прибор создал мастер."],
        None,
    )


def test_title_question_is_not_confused_with_author():
    from app.retrieval.lexical import _bibliographic_matches

    assert not _bibliographic_matches(
        "Как называется статья?",
        ["Вестник Академии. 2009. № 12.", "А. В. Иванов"],
        ["pdf", "pdf"],
        [1, 1],
        [0, 1],
    )


def test_ordinal_requires_context_and_respects_better_ordinary_results():
    cases = (
        (
            "Когда по договору аренды требуется первый платеж?",
            "Первый платеж по кредиту составляет 500 рублей",
        ),
        (
            "Какой срок поставки установлен на первый квартал?",
            "Первый квартал учебного года завершен",
        ),
    )
    for question, text in cases:
        assert not rank_texts(question, [text], single_document=True)
    matches = rank_texts(
        "Кто внедрил первый поточный конвейер?",
        ["Г. Форд, создав первый конвейер", "Форд внедрил первый поточный конвейер."],
        single_document=True,
    )
    assert matches[0].index == 1


def test_ordinal_preserves_supported_short_answers():
    assert rank_texts(
        "Кто внедрил первый поточный конвейер?",
        ["Г. Форд, создав первый конвейер"],
        single_document=True,
    )
    assert rank_texts(
        "Какой хронологический период охватывает первый период?",
        ["Первый период продолжался с 1720 года до 1750 года."],
        kinds=["pdf"],
        single_document=True,
    )


def test_sentence_prefix_lookup_preserves_exact_phrase_and_scope():
    question = (
        "Приведи дословно предложение из документа, которое начинается со слов "
        "„Размер резерва составляет“. Сохрани запись числа и валюты как в тексте."
    )
    other = "Размер страхового резерва составляет 800 рублей."
    relevant = "Проект «Иней». Размер резерва составляет 273 500 рублей."
    for single in (True, False):
        hits = rank_texts(question, [other, relevant], single_document=single)
        assert [hit.index for hit in hits] == [1]
    assert not rank_texts(question, [other])
    assert not rank_texts(question.replace("резерва", "кредита"), [relevant])
    assert not rank_texts(question.replace("документа", "документа №42"), [relevant])


def test_sentence_lookup_only_matches_opening_words_with_flexible_whitespace():
    question = "Найдите предложение, начинающееся со слов «План платежей». Сохраните запись даты."
    hits = rank_texts(question, ["См. также план платежей.", "План\u00a0платежей утверждён."])
    assert [hit.index for hit in hits] == [1]
