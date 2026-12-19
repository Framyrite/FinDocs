import hashlib
import json
from datetime import datetime, timedelta, timezone
from uuid import UUID

import pytest

from app.domain.recovery import Event
from app.repositories.recovery_journal import (
    event_batch_sha256,
    event_from_json,
    event_sha256,
    event_to_json,
    inventory_sha256,
)


@pytest.fixture
def event():
    return Event(
        source_id=UUID("00000000-0000-4000-8000-000000000001"),
        id=42,
        txid=9007199254740993,
        entity_type="workspace",
        entity_id=UUID("00000000-0000-4000-8000-000000000002"),
        workspace_id=UUID("00000000-0000-4000-8000-000000000002"),
        action="pending_deletion",
        entity_version=7,
        occurred_at=datetime(2026, 12, 7, 13, tzinfo=timezone(timedelta(hours=3))),
        details={"z": {"b": 2, "a": 1}, "delete_after": "2026-12-14T10:00:00Z"},
    )


def test_event_roundtrip_and_wire_format(event):
    encoded = event_to_json(event)
    record = json.loads(encoded)
    assert record["id"] == "42"
    assert record["txid"] == "9007199254740993"
    assert record["occurred_at"] == "2026-12-07T10:00:00Z"
    assert '"z":{"a":1,"b":2}' in encoded
    assert event_from_json(encoded) == event
    assert event_sha256(event) == hashlib.sha256(encoded.encode()).hexdigest()
    assert event_batch_sha256([event]) == hashlib.sha256((encoded + "\n").encode()).hexdigest()


def test_bad_wire_id_rejected(event):
    data = json.loads(event_to_json(event))
    for value in (42, "042", "-1"):
        data["id"] = value
        with pytest.raises(ValueError):
            event_from_json(json.dumps(data))


def test_inventory_order_and_validation():
    digest = "a" * 64
    payload = '[{"id":"2","sha256":"' + digest + '"},{"id":"10","sha256":"' + digest + '"}]'
    assert inventory_sha256({10: digest, 2: digest}) == hashlib.sha256(payload.encode()).hexdigest()
    with pytest.raises(ValueError):
        inventory_sha256({1: "bad"})


def test_naive_timestamp_rejected(event):
    from dataclasses import replace

    with pytest.raises(ValueError):
        event_to_json(replace(event, occurred_at=datetime(2026, 1, 1)))


def test_deadline_has_one_canonical_timezone(event):
    from dataclasses import replace

    local = replace(event, details={**event.details, "delete_after": "2026-12-14T13:00:00+03:00"})
    assert event_sha256(event) == event_sha256(local)
    assert event_from_json(event_to_json(local)) == event
