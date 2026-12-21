from __future__ import annotations

import hashlib
import os
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier
from uuid import uuid4

import pytest
from account_isolation import isolated_accounts
from sqlalchemy import text

from app.domain.exceptions import ConflictError
from app.repositories.db import create_db_engine
from app.repositories.uow import UnitOfWorkFactory


def _sha256(val: str) -> bytes:
    return hashlib.sha256(val.encode("utf-8")).digest()


@pytest.fixture(scope="module")
def uow_factory() -> Iterator[UnitOfWorkFactory]:
    require_db = os.environ.get("FINDOCS_REQUIRE_DB_TESTS") == "1"
    db_url = os.environ.get("FINDOCS_TEST_APP_DATABASE_URL")
    if not db_url:
        if require_db:
            pytest.fail("FINDOCS_TEST_APP_DATABASE_URL must be set when FINDOCS_REQUIRE_DB_TESTS=1")
        pytest.skip("FINDOCS_TEST_APP_DATABASE_URL is not set")
    engine = create_db_engine(db_url, pool_size=2, max_overflow=2)
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:
        engine.dispose()
        if require_db or db_url:
            pytest.fail(f"PostgreSQL connection failed: {exc}")
        pytest.skip(f"PostgreSQL unavailable: {exc}")
    yield UnitOfWorkFactory(engine)
    engine.dispose()


def test_user_lifecycle_and_email_uniqueness(uow_factory: UnitOfWorkFactory) -> None:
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

    with uow_factory.begin() as uow:
        found = uow.users.get_by_email(email.upper())
        assert found is not None and found.id == uid
        uow.users.update_display_name(uid, "Артём Д.")
        uow.users.update_password(uid, "argon2id$new")
        uow.users.set_recovery_code(uid, _sha256("ZZZZ-2222-3333-4444-5555"))
        deleted = uow.users.soft_delete(uid)
        uow.commit()

    assert deleted.status == "deleted"
    assert deleted.email == f"deleted+{uid}@invalid"
    assert deleted.password_hash == "!"
    assert deleted.recovery_code_hash is None


def test_pool_reuse_resets_rls_context() -> None:
    db_url = os.environ.get("FINDOCS_TEST_APP_DATABASE_URL")
    if not db_url:
        pytest.skip("FINDOCS_TEST_APP_DATABASE_URL is not set")
    engine = create_db_engine(db_url, pool_size=1, max_overflow=0)
    try:
        factory = UnitOfWorkFactory(engine)
        u1, u2 = uuid4(), uuid4()

        with factory.begin(u1) as uow:
            pid1 = uow.conn.execute(text("SELECT pg_backend_pid()")).scalar_one()
            ctx1 = uow.conn.execute(
                text("SELECT current_setting('findocs.user_id', true)")
            ).scalar_one()
            assert ctx1 == str(u1)

        with factory.begin(u2) as uow:
            pid2 = uow.conn.execute(text("SELECT pg_backend_pid()")).scalar_one()
            ctx2 = uow.conn.execute(
                text("SELECT current_setting('findocs.user_id', true)")
            ).scalar_one()
            assert pid2 == pid1
            assert ctx2 == str(u2)

        with factory.begin(None) as uow:
            pid3 = uow.conn.execute(text("SELECT pg_backend_pid()")).scalar_one()
            ctx3 = uow.conn.execute(
                text("SELECT nullif(current_setting('findocs.user_id', true), '')")
            ).scalar_one()
            assert pid3 == pid1
            assert ctx3 is None
    finally:
        engine.dispose()


def test_sessions_limit_touch_revoke_and_concurrency(
    uow_factory: UnitOfWorkFactory,
) -> None:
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

    # Конкурентное создание сессий двумя потоками при лимите 5
    barrier = Barrier(2)

    def _create_batch(prefix: str) -> None:
        barrier.wait()
        for i in range(5):
            with uow_factory.begin() as uow:
                uow.sessions.create(
                    session_id=uuid4(),
                    user_id=uid,
                    token_hash=_sha256(f"{prefix}-{uid}-{i}"),
                    csrf_token_hash=_sha256(f"csrf-{prefix}-{uid}-{i}"),
                    idle_expires_at=now + timedelta(hours=12),
                    expires_at=now + timedelta(days=7),
                    user_agent="pytest-concurrent",
                    ip_prefix="127.0.0.1",
                    now=now + timedelta(seconds=i),
                    max_active_sessions=5,
                )
                uow.commit()

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_create_batch, "t1")
        f2 = pool.submit(_create_batch, "t2")
        f1.result()
        f2.result()

    with uow_factory.begin() as uow:
        active = uow.sessions.list_active(uid, now=now + timedelta(minutes=1))
        assert len(active) == 5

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
                now=now + timedelta(seconds=100 + i),
                max_active_sessions=50,
            )
            last_tok = tok
            last_sid = sid
        uow.commit()

    with uow_factory.begin() as uow:
        active = uow.sessions.list_active(uid, now=now + timedelta(minutes=5))
        assert len(active) == 50
        found = uow.sessions.get_active_by_token_hash(last_tok, now=now + timedelta(minutes=5))
        assert found is not None and found.id == last_sid

        assert not uow.sessions.touch(
            last_sid,
            now=now + timedelta(minutes=4),
            new_idle_expires_at=now + timedelta(hours=12, minutes=4),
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


def test_one_time_tokens_and_throttle(uow_factory: UnitOfWorkFactory) -> None:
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


def test_session_limit_revokes_oldest_created_with_deterministic_tie(uow_factory):
    uid = uuid4()
    current = datetime.now(UTC)
    ids = sorted([uuid4(), uuid4(), uuid4()])
    with uow_factory.begin() as uow:
        uow.users.create_with_personal_workspace(
            user_id=uid,
            workspace_id=uuid4(),
            email=f"order-{uid}@example.test",
            password_hash="argon2id$demo",
            recovery_code_hash=_sha256("code"),
            display_name="Сессии",
            now=current,
        )
        for index, sid in enumerate(reversed(ids)):
            uow.sessions.create(
                session_id=sid,
                user_id=uid,
                token_hash=_sha256(f"token-{uid}-{index}"),
                csrf_token_hash=_sha256(f"csrf-{uid}-{index}"),
                idle_expires_at=current + timedelta(hours=12),
                expires_at=current + timedelta(days=7),
                user_agent=None,
                ip_prefix=None,
                now=current,
                max_active_sessions=3,
            )
        uow.conn.execute(
            text("UPDATE findocs.auth_sessions SET last_seen_at=:seen WHERE id=:id"),
            {"seen": current + timedelta(minutes=5), "id": ids[0]},
        )
        uow.sessions.create(
            session_id=uuid4(),
            user_id=uid,
            token_hash=_sha256(f"new-{uid}"),
            csrf_token_hash=_sha256(f"new-csrf-{uid}"),
            idle_expires_at=current + timedelta(hours=12),
            expires_at=current + timedelta(days=7),
            user_agent=None,
            ip_prefix=None,
            now=current + timedelta(minutes=6),
            max_active_sessions=3,
        )
        revoked = (
            uow.conn.execute(
                text(
                    "SELECT id FROM findocs.auth_sessions WHERE user_id=:uid "
                    "AND revoked_at IS NOT NULL"
                ),
                {"uid": uid},
            )
            .scalars()
            .all()
        )
        assert revoked == [ids[0]]
        uow.commit()


def test_account_cleanup_preserves_existing_users_on_failure(uow_factory):
    def register():
        uid = uuid4()
        with uow_factory.begin() as uow:
            uow.users.create_with_personal_workspace(
                user_id=uid,
                workspace_id=uuid4(),
                email=f"{uid}@example.test",
                password_hash="test",
                recovery_code_hash=_sha256(str(uid)),
                display_name="Test",
            )
            uow.commit()
        return uid

    existing = register()
    with (
        pytest.raises(RuntimeError, match="simulated failure"),
        isolated_accounts(os.environ["FINDOCS_TEST_APP_DATABASE_URL"]),
    ):
        temporary = register()
        raise RuntimeError("simulated failure")
    with uow_factory.begin() as uow:
        assert uow.users.get_by_id(existing).status == "active"
        assert uow.users.get_by_id(temporary).status == "deleted"
