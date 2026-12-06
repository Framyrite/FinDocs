from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from app.api.alpha_http import ApiError
from app.api.v1.cursors import CursorBinding, CursorKey, decode_cursor, encode_cursor
from app.chat.alpha_requests import Scope, ScopeInputError, normalize_question

NOW = datetime(2026, 11, 28, 15, 59, 3, 452123, tzinfo=UTC)
SECRET = b"cursor-testing-key"


@pytest.mark.parametrize("value", [5, "название.txt", NOW])
def test_cursor_round_trips_supported_sort_keys(value):
    binding = CursorBinding("listDocuments", uuid4(), "filter-hash", "created_at", "desc")
    key = CursorKey(value, uuid4())
    encoded = encode_cursor(key, binding, SECRET, now=NOW)
    assert decode_cursor(encoded, binding, SECRET, now=NOW) == key


def test_cursor_rejects_tampering_other_scopes_and_expiry():
    binding = CursorBinding("listDocuments", uuid4(), "filter-hash", "created_at", "desc")
    encoded = encode_cursor(CursorKey(NOW, uuid4()), binding, SECRET, now=NOW)
    tampered = ("A" if encoded[0] != "A" else "B") + encoded[1:]
    changed_queries = [
        replace(binding, workspace_id=uuid4()),
        replace(binding, route="listMessages"),
        replace(binding, filter_hash="different-filter"),
        replace(binding, sort="filename"),
        replace(binding, order="asc"),
    ]
    for token, query, time in [
        (tampered, binding, NOW),
        (encoded, binding, NOW + timedelta(days=1, seconds=1)),
        *((encoded, query, NOW) for query in changed_queries),
    ]:
        with pytest.raises(ApiError) as err:
            decode_cursor(token, query, SECRET, now=time)
        assert (err.value.status, err.value.code) == (400, "invalid_cursor")


def test_question_fingerprint_uses_normalized_scope_and_history():
    first, second = uuid4(), uuid4()
    unordered = Scope("documents", (second, first, second))
    ordered = Scope("documents", tuple(sorted((first, second))))
    request = normalize_question("  Вопрос?  ", unordered, True)
    assert request.scope == ordered
    assert request.fingerprint() == normalize_question("Вопрос?", ordered, True).fingerprint()
    assert request.fingerprint() != normalize_question("Вопрос?", ordered, False).fingerprint()
    assert (
        request.fingerprint()
        != normalize_question("Вопрос?", Scope("workspace"), True).fingerprint()
    )


@pytest.mark.parametrize(
    ("scope", "code"), [(None, "scope_required"), (Scope("documents"), "scope_empty")]
)
def test_missing_or_empty_scope_is_rejected_as_a_whole(scope, code):
    with pytest.raises(ScopeInputError) as err:
        normalize_question("Вопрос?", scope, False)
    assert err.value.code == code


def test_history_dependencies_drop_unused_turns_but_keep_the_search_turn():
    from app.chat.alpha_requests import history_dependencies
    from app.llm.generation import HistoryTurn

    old, used, omitted = uuid4(), uuid4(), uuid4()
    search = HistoryTurn("Уточняющий вопрос", "Первый ответ")
    retained = HistoryTurn("Другой вопрос", "Документ в промпте")
    excluded = HistoryTurn("Лишний вопрос", "Документ вне промпта")
    items = [(search, (old,)), (retained, (used,)), (excluded, (omitted,))]
    assert history_dependencies(items, (retained,), used_for_search=True) == {old, used}
    assert history_dependencies(items, (retained,), used_for_search=False) == {used}


def test_folder_scope_normalizes_and_binds_fingerprint_to_recursion():
    first, second = uuid4(), uuid4()
    unordered = Scope("folders", folder_ids=(second, first, second), include_subfolders=True)
    ordered = Scope("folders", folder_ids=tuple(sorted((first, second))), include_subfolders=True)
    no_children = Scope(
        "folders", folder_ids=tuple(sorted((first, second))), include_subfolders=False
    )
    request = normalize_question("Вопрос?", unordered, True)
    assert request.scope == ordered
    assert request.fingerprint() == normalize_question("Вопрос?", ordered, True).fingerprint()
    assert request.fingerprint() != normalize_question("Вопрос?", no_children, True).fingerprint()
    with pytest.raises(ScopeInputError) as error:
        normalize_question("Вопрос?", Scope("folders"), True)
    assert error.value.code == "scope_empty"
