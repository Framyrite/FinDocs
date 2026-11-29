from __future__ import annotations

import hashlib
import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import text

from app.domain.exceptions import ConflictError
from app.repositories.db import AuthUnitOfWorkFactory, create_db_engine


def _sha256(val: str) -> bytes:
    return hashlib.sha256(val.encode("utf-8")).digest()


@pytest.fixture(scope="module")
def uow_factory() -> Iterator[AuthUnitOfWorkFactory]:
    db_url = os.environ.get("FINDOCS_TEST_APP_DATABASE_URL")
    if not db_url:
        pytest.skip("FINDOCS_TEST_APP_DATABASE_URL is not set")
    engine = create_db_engine(db_url)
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:
        engine.dispose()
        pytest.skip(f"PostgreSQL unavailable: {exc}")
    yield AuthUnitOfWorkFactory(engine)
    engine.dispose()


def test_user_lifecycle_and_email_uniqueness(uow_factory: AuthUnitOfWorkFactory) -> None:
    email = f"user-{uuid4().hex[:8]}@findocs.example"
    uid = uuid4()
    ws_id = uuid4()
    now = datetime.now(UTC)

    with uow_factory.begin() as uow:
        created = uow.users.create_with_personal_workspace(
            user_id=uid,
            workspace_id=ws_id,
            email=email,
            password_hash="argon2id$demo",
            recovery_code_hash=_sha256("K7QM-2XRT-9WHE-4NPA-C8VD"),
            display_name="Артём",
            now=now,
        )
        uow.commit()

    assert created.user.id == uid
    assert created.personal_workspace_id == ws_id

    # Дубликат email в другом регистре (citext) -> email_taken
    with pytest.raises(ConflictError) as exc_info, uow_factory.begin() as uow:
        uow.users.create_with_personal_workspace(
            user_id=uuid4(),
            workspace_id=uuid4(),
            email=email.upper(),
            password_hash="argon2id$demo",
            recovery_code_hash=_sha256("AAAA-BBBB-CCCC-DDDD-EEEE"),
            display_name="Дубль",
            now=now,
        )
    assert exc_info.value.code == "email_taken"

    # Обновление имени, пароля, кода и soft_delete
    with uow_factory.begin() as uow:
        found = uow.users.get_by_email(email.upper())
        assert found is not None and found.id == uid
        uow.users.update_display_name(uid, "Артём Д.")
        uow.users.update_password(uid, "argon2id$new")
        uow.users.set_recovery_code(uid, _sha256("ZZZZ-2222-3333-4444-5555"))
        deleted = uow.users.soft_delete(uid)
        uow.commit()

    assert deleted.status == "deleted"
    assert deleted.password_hash == "!"
    assert deleted.recovery_code_hash is None


def test_sessions_limit_touch_and_revoke(uow_factory: AuthUnitOfWorkFactory) -> None:
    uid = uuid4()
    ws_id = uuid4()
    now = datetime.now(UTC)

    with uow_factory.begin() as uow:
        uow.users.create_with_personal_workspace(
            user_id=uid,
            workspace_id=ws_id,
            email=f"sess-{uuid4().hex[:8]}@findocs.example",
            password_hash="argon2id$demo",
            recovery_code_hash=_sha256("K7QM-2XRT-9WHE-4NPA-C8VD"),
            display_name="Сессии",
            now=now,
        )
        uow.commit()

    # Создаём 51 сессию — активных должно остаться ровно 50
    last_tok = b""
    last_sid = uuid4()
    with uow_factory.begin() as uow:
        for i in range(51):
            sid = uuid4()
            tok = _sha256(f"tok-{uid}-{i}")
            uow.sessions.create(
                session_id=sid,
                user_id=uid,
                token_hash=tok,
                csrf_token_hash=_sha256(f"csrf-{uid}-{i}"),
                idle_expires_at=now + timedelta(hours=12),
                expires_at=now + timedelta(days=7),
                user_agent="pytest",
                ip_prefix="127.0.0.1",
                now=now + timedelta(seconds=i),
                max_active_sessions=50,
            )
            last_tok = tok
            last_sid = sid
        uow.commit()

    with uow_factory.begin() as uow:
        active = uow.sessions.list_active(uid, now=now + timedelta(minutes=1))
        assert len(active) == 50
        found = uow.sessions.get_active_by_token_hash(last_tok, now=now + timedelta(minutes=1))
        assert found is not None and found.id == last_sid

        # Раньше 5 минут touch не срабатывает, после 5 минут — срабатывает
        assert not uow.sessions.touch(
            last_sid,
            now=now + timedelta(minutes=2),
            new_idle_expires_at=now + timedelta(hours=12, minutes=2),
        )
        assert uow.sessions.touch(
            last_sid,
            now=now + timedelta(minutes=10),
            new_idle_expires_at=now + timedelta(hours=12, minutes=10),
        )
        revoked_count = uow.sessions.revoke_all_for_user(
            uid,
            reason="password_changed",
            now=now + timedelta(minutes=11),
            except_session_id=last_sid,
        )
        assert revoked_count == 49
        uow.commit()


def test_one_time_tokens_and_throttle(uow_factory: AuthUnitOfWorkFactory) -> None:
    uid = uuid4()
    now = datetime.now(UTC)
    tok1 = _sha256(f"ott-1-{uid}")
    tok2 = _sha256(f"ott-2-{uid}")
    throttle_key = f"login:email:{uuid4().hex}"

    with uow_factory.begin() as uow:
        uow.users.create_with_personal_workspace(
            user_id=uid,
            workspace_id=uuid4(),
            email=f"tok-{uuid4().hex[:8]}@findocs.example",
            password_hash="argon2id$demo",
            recovery_code_hash=_sha256("K7QM-2XRT-9WHE-4NPA-C8VD"),
            display_name="Токены",
            now=now,
        )
        uow.tokens.issue(
            token_id=uuid4(),
            user_id=uid,
            purpose="password_reset",
            token_hash=tok1,
            issued_via="admin_cli",
            issued_by="artyom",
            expires_at=now + timedelta(minutes=15),
            now=now,
        )
        # Выпуск второго токена отзывает первый
        uow.tokens.issue(
            token_id=uuid4(),
            user_id=uid,
            purpose="password_reset",
            token_hash=tok2,
            issued_via="admin_cli",
            issued_by="artyom",
            expires_at=now + timedelta(minutes=15),
            now=now + timedelta(seconds=1),
        )
        t_plus_2 = now + timedelta(seconds=2)
        t_plus_3 = now + timedelta(seconds=3)
        assert uow.tokens.consume(tok1, purpose="password_reset", now=t_plus_2) is None
        consumed = uow.tokens.consume(tok2, purpose="password_reset", now=t_plus_2)
        assert consumed is not None and consumed.user_id == uid
        assert uow.tokens.consume(tok2, purpose="password_reset", now=t_plus_3) is None

        # Throttle: 3 попытки -> блокировка
        for _ in range(2):
            st = uow.throttle.register_attempt(
                throttle_key, now=now, window_seconds=60, max_attempts=3, lock_seconds=300
            )
            assert not st.is_locked(now)
        st3 = uow.throttle.register_attempt(
            throttle_key, now=now, window_seconds=60, max_attempts=3, lock_seconds=300
        )
        assert st3.is_locked(now)
        uow.throttle.reset(throttle_key)
        assert uow.throttle.get_state(throttle_key) is None
        uow.commit()
