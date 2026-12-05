from __future__ import annotations

import hashlib
import os
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import text

from app.domain.exceptions import (
    ConflictError,
    IntegrityViolation,
    NotFound,
    QuotaExceeded,
    VersionConflict,
)
from app.repositories.db import create_db_engine
from app.repositories.uow import UnitOfWorkFactory


@pytest.fixture(scope="module")
def uow_factory() -> Iterator[UnitOfWorkFactory]:
    url = os.environ.get("FINDOCS_TEST_APP_DATABASE_URL")
    if not url:
        if os.environ.get("FINDOCS_REQUIRE_DB_TESTS") == "1":
            pytest.fail("FINDOCS_TEST_APP_DATABASE_URL is required")
        pytest.skip("PostgreSQL integration database is not configured")
    engine = create_db_engine(url)
    yield UnitOfWorkFactory(engine)
    engine.dispose()


def _user(factory: UnitOfWorkFactory):
    user_id = uuid4()
    with factory.begin() as uow:
        uow.users.create_with_personal_workspace(
            user_id=user_id,
            workspace_id=uuid4(),
            email=f"{user_id}@findocs.example",
            password_hash="test-hash",
            recovery_code_hash=b"x" * 32,
            display_name="Test",
        )
        uow.commit()
    return user_id


def test_create_shared_and_rls(uow_factory: UnitOfWorkFactory) -> None:
    owner, outsider, workspace_id = _user(uow_factory), _user(uow_factory), uuid4()
    with uow_factory.begin(owner) as uow:
        assert (
            uow.workspaces.create_shared(workspace_id=workspace_id, owner_id=owner, name="Команда")
            == workspace_id
        )
        uow.commit()
    with uow_factory.begin(owner) as uow:
        row = uow.conn.execute(
            text("""
            SELECT w.name, w.kind, w.status, m.role, u.document_count, u.storage_bytes
            FROM findocs.workspaces w
            JOIN findocs.workspace_members m ON m.workspace_id = w.id
            JOIN findocs.workspace_usage u ON u.workspace_id = w.id
            WHERE w.id = :id AND m.user_id = :owner
        """),
            {"id": workspace_id, "owner": owner},
        ).one()
        assert tuple(row) == ("Команда", "shared", "active", "owner", 0, 0)
    with uow_factory.begin(outsider) as uow:
        assert (
            uow.conn.execute(
                text("SELECT id FROM findocs.workspaces WHERE id = :id"), {"id": workspace_id}
            ).first()
            is None
        )


def test_shared_creation_rolls_back(uow_factory: UnitOfWorkFactory) -> None:
    owner, workspace_id = _user(uow_factory), uuid4()
    with uow_factory.begin(owner) as uow:
        uow.workspaces.create_shared(workspace_id=workspace_id, owner_id=owner, name="Временно")
    with uow_factory.begin(owner) as uow:
        assert (
            uow.conn.execute(
                text("SELECT id FROM findocs.workspaces WHERE id = :id"), {"id": workspace_id}
            ).first()
            is None
        )


def test_cannot_create_for_different_owner(uow_factory: UnitOfWorkFactory) -> None:
    owner, other = _user(uow_factory), _user(uow_factory)
    with pytest.raises(IntegrityViolation), uow_factory.begin(owner) as uow:
        uow.workspaces.create_shared(workspace_id=uuid4(), owner_id=other, name="Чужое")


def test_transfer_ownership_and_missing_member(uow_factory: UnitOfWorkFactory) -> None:
    owner, member, workspace_id = _user(uow_factory), _user(uow_factory), uuid4()
    with uow_factory.begin(owner) as uow:
        uow.workspaces.create_shared(workspace_id=workspace_id, owner_id=owner, name="Команда")
        uow.conn.execute(
            text(
                "INSERT INTO findocs.workspace_members (workspace_id, user_id, role) "
                "VALUES (:ws, :uid, 'viewer')"
            ),
            {"ws": workspace_id, "uid": member},
        )
        uow.commit()
    with pytest.raises(NotFound), uow_factory.begin(owner) as uow:
        uow.workspaces.transfer_ownership(workspace_id=workspace_id, new_owner_id=uuid4())
    with uow_factory.begin(owner) as uow:
        uow.workspaces.transfer_ownership(workspace_id=workspace_id, new_owner_id=member)
        uow.commit()
    with uow_factory.begin(member) as uow:
        roles = dict(
            uow.conn.execute(
                text(
                    "SELECT user_id, role FROM findocs.workspace_members WHERE workspace_id = :ws"
                ),
                {"ws": workspace_id},
            ).all()
        )
        assert roles == {owner: "editor", member: "owner"}
    with pytest.raises(IntegrityViolation), uow_factory.begin(owner) as uow:
        uow.workspaces.transfer_ownership(workspace_id=workspace_id, new_owner_id=owner)


def test_concurrent_transfers_keep_one_owner(uow_factory: UnitOfWorkFactory) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    owner, first, second = _user(uow_factory), _user(uow_factory), _user(uow_factory)
    workspace_id = uuid4()
    with uow_factory.begin(owner) as uow:
        uow.workspaces.create_shared(workspace_id=workspace_id, owner_id=owner, name="Команда")
        for member in (first, second):
            uow.conn.execute(
                text(
                    "INSERT INTO findocs.workspace_members (workspace_id, user_id, role) "
                    "VALUES (:ws, :uid, 'viewer')"
                ),
                {"ws": workspace_id, "uid": member},
            )
        uow.commit()
    barrier = Barrier(2)

    def transfer(member):
        try:
            with uow_factory.begin(owner) as uow:
                barrier.wait(timeout=10)
                uow.workspaces.transfer_ownership(workspace_id=workspace_id, new_owner_id=member)
                uow.commit()
            return True
        except IntegrityViolation:
            return False

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(transfer, (first, second)))
    assert sorted(results) == [False, True]
    winner = first if results[0] else second
    with uow_factory.begin(winner) as uow:
        owners = (
            uow.conn.execute(
                text(
                    "SELECT user_id FROM findocs.workspace_members "
                    "WHERE workspace_id = :ws AND role = 'owner'"
                ),
                {"ws": workspace_id},
            )
            .scalars()
            .all()
        )
        assert owners == [winner]


def test_rename_workspace_checks_version_and_visibility(uow_factory: UnitOfWorkFactory) -> None:
    owner, outsider, workspace_id = _user(uow_factory), _user(uow_factory), uuid4()
    with uow_factory.begin(owner) as uow:
        uow.workspaces.create_shared(workspace_id=workspace_id, owner_id=owner, name="Первое")
        uow.commit()
    with uow_factory.begin(owner) as uow:
        assert uow.workspaces.rename(workspace_id=workspace_id, version=1, name="Второе") == 2
        uow.commit()
    with pytest.raises(VersionConflict) as error, uow_factory.begin(owner) as uow:
        uow.workspaces.rename(workspace_id=workspace_id, version=1, name="Устаревшее")
    assert error.value.current_version == 2
    with pytest.raises(NotFound), uow_factory.begin(outsider) as uow:
        uow.workspaces.rename(workspace_id=workspace_id, version=2, name="Чужое")
    with uow_factory.begin(owner) as uow:
        uow.conn.execute(
            text(
                "UPDATE findocs.workspaces SET status = 'archived', "
                "archived_at = now() WHERE id = :id"
            ),
            {"id": workspace_id},
        )
        uow.commit()
    with pytest.raises(ConflictError) as error, uow_factory.begin(owner) as uow:
        uow.workspaces.rename(workspace_id=workspace_id, version=2, name="Архив")
    assert error.value.code == "workspace_archived"


def test_invitation_lookup_accept_and_reuse(uow_factory: UnitOfWorkFactory) -> None:
    import hashlib

    owner, member, workspace_id = _user(uow_factory), _user(uow_factory), uuid4()
    token_hash = hashlib.sha256(uuid4().bytes).digest()
    with uow_factory.begin(owner) as uow:
        uow.workspaces.create_shared(workspace_id=workspace_id, owner_id=owner, name="Команда")
        from datetime import UTC, datetime, timedelta

        uow.invitations.create(
            invitation_id=uuid4(),
            workspace_id=workspace_id,
            token_hash=token_hash,
            role="viewer",
            invited_by=owner,
            expires_at=datetime.now(UTC) + timedelta(days=1),
        )
        uow.commit()
    revoked_hash = hashlib.sha256(uuid4().bytes).digest()
    with uow_factory.begin(owner) as uow:
        revoked_id = uow.invitations.create(
            invitation_id=uuid4(),
            workspace_id=workspace_id,
            token_hash=revoked_hash,
            role="editor",
            invited_by=owner,
            expires_at=datetime.now(UTC) + timedelta(days=1),
        )
        uow.invitations.revoke(workspace_id, revoked_id)
        listed = {row["id"]: row for row in uow.invitations.list(workspace_id)}
        assert listed[revoked_id]["status"] == "revoked"
        assert "token_hash" not in listed[revoked_id]
        uow.commit()
    with pytest.raises(NotFound), uow_factory.begin(member) as uow:
        uow.invitations.accept(revoked_hash)
    with uow_factory.begin(member) as uow:
        assert uow.invitations.lookup(token_hash)["role"] == "viewer"
        assert uow.invitations.accept(token_hash) == workspace_id
        uow.commit()
    with pytest.raises(NotFound), uow_factory.begin(member) as uow:
        uow.invitations.accept(token_hash)
    with uow_factory.begin(member) as uow:
        role = uow.conn.execute(
            text(
                "SELECT role FROM findocs.workspace_members WHERE workspace_id=:ws AND user_id=:uid"
            ),
            {"ws": workspace_id, "uid": member},
        ).scalar_one()
        assert role == "viewer"


def test_concurrent_invitations_cannot_exceed_member_limit(uow_factory: UnitOfWorkFactory) -> None:
    owner = _user(uow_factory)
    existing = [_user(uow_factory) for _ in range(198)]
    candidates = [_user(uow_factory) for _ in range(2)]
    tokens = [hashlib.sha256(uuid4().bytes).digest() for _ in candidates]
    workspace_id = uuid4()
    with uow_factory.begin(owner) as uow:
        uow.workspaces.create_shared(workspace_id=workspace_id, owner_id=owner, name="Limit")
        uow.conn.execute(
            text("""
                INSERT INTO findocs.workspace_members (workspace_id, user_id, role)
                SELECT :ws, candidate, 'viewer' FROM unnest(CAST(:users AS uuid[])) AS candidate
            """),
            {"ws": workspace_id, "users": existing},
        )
        for token in tokens:
            uow.invitations.create(
                invitation_id=uuid4(),
                workspace_id=workspace_id,
                token_hash=token,
                role="viewer",
                invited_by=owner,
                expires_at=datetime.now(UTC) + timedelta(days=1),
            )
        uow.commit()
    barrier = Barrier(2)

    def accept(details):
        user, token = details
        try:
            with uow_factory.begin(user) as uow:
                barrier.wait(timeout=10)
                uow.invitations.accept(token)
                uow.commit()
            return "accepted"
        except QuotaExceeded as exc:
            assert exc.limit == 200 and exc.used == 200
            return exc.code

    with ThreadPoolExecutor(max_workers=2) as executor:
        assert sorted(executor.map(accept, zip(candidates, tokens, strict=True))) == [
            "accepted",
            "member_limit_reached",
        ]
    with uow_factory.begin(owner) as uow:
        assert len(uow.workspaces.members(workspace_id)) == 200
        assert len(uow.invitations.list_active(workspace_id)) == 1


def test_workspace_limit_is_atomic(uow_factory: UnitOfWorkFactory) -> None:
    owner = _user(uow_factory)
    with uow_factory.begin(owner) as uow:
        for _ in range(98):
            uow.workspaces.create_shared(workspace_id=uuid4(), owner_id=owner, name="Quota")
        uow.commit()
    barrier = Barrier(2)

    def create(_):
        try:
            with uow_factory.begin(owner) as uow:
                barrier.wait(timeout=10)
                uow.workspaces.create_shared(workspace_id=uuid4(), owner_id=owner, name="Last")
                uow.commit()
            return "ok"
        except QuotaExceeded as exc:
            assert (exc.code, exc.limit) == ("workspace_limit_reached", 100)
            return "limit"

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(create, range(2))) == ["limit", "ok"]
    with uow_factory.begin(owner) as uow:
        from app.repositories.workspace_access import workspace_rows

        assert len(workspace_rows(uow, owner)) == 100


def test_owner_role_errors_match_contract(uow_factory: UnitOfWorkFactory) -> None:
    owner, ws = _user(uow_factory), uuid4()
    with uow_factory.begin(owner) as uow:
        uow.workspaces.create_shared(workspace_id=ws, owner_id=owner, name="Owner")
        uow.commit()
    for operation, code in (
        (lambda repo: repo.change_member_role(ws, owner, "viewer"), "cannot_change_owner_role"),
        (lambda repo: repo.remove_member(ws, owner), "cannot_remove_owner"),
        (lambda repo: repo.remove_member(ws, owner, leave=True), "ownership_transfer_required"),
    ):
        with pytest.raises(ConflictError) as err, uow_factory.begin(owner) as uow:
            operation(uow.workspaces)
        assert err.value.code == code


def test_role_change_waits_for_content_transaction(uow_factory: UnitOfWorkFactory) -> None:
    from concurrent.futures import TimeoutError

    from app.services.errors import ServiceError
    from app.services.workspace_access import require_workspace

    owner, editor, ws = _user(uow_factory), _user(uow_factory), uuid4()
    with uow_factory.begin(owner) as uow:
        uow.workspaces.create_shared(workspace_id=ws, owner_id=owner, name="Role")
        uow.conn.execute(
            text(
                "INSERT INTO findocs.workspace_members (workspace_id, user_id, role) "
                "VALUES (:ws, :user, 'editor')"
            ),
            {"ws": ws, "user": editor},
        )
        uow.commit()

    def downgrade():
        with uow_factory.begin(owner) as uow:
            uow.workspaces.change_member_role(ws, editor, "viewer")
            uow.commit()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with uow_factory.begin(editor) as uow:
            require_workspace(uow, editor, ws, action="document.write")
            future = pool.submit(downgrade)
            with pytest.raises(TimeoutError):
                future.result(timeout=0.3)
            uow.commit()
        future.result(timeout=10)
    with uow_factory.begin(editor) as uow:
        with pytest.raises(ServiceError) as err:
            require_workspace(uow, editor, ws, action="document.write")
        assert err.value.code == "forbidden"


def test_account_deletion_and_role_change_do_not_deadlock(uow_factory: UnitOfWorkFactory) -> None:
    from concurrent.futures import TimeoutError

    owner, member, ws = _user(uow_factory), _user(uow_factory), uuid4()
    with uow_factory.begin(owner) as uow:
        uow.workspaces.create_shared(workspace_id=ws, owner_id=owner, name="Deletion")
        uow.conn.execute(
            text(
                "INSERT INTO findocs.workspace_members (workspace_id, user_id, role) "
                "VALUES (:ws, :user, 'editor')"
            ),
            {"ws": ws, "user": member},
        )
        uow.commit()

    def change():
        try:
            with uow_factory.begin(owner) as uow:
                uow.workspaces.change_member_role(ws, member, "viewer")
                uow.commit()
            return "changed"
        except NotFound:
            return "removed"

    with ThreadPoolExecutor(max_workers=1) as pool:
        with uow_factory.begin(member) as uow:
            uow.conn.execute(
                text("SELECT id FROM findocs.users WHERE id=:id FOR UPDATE"), {"id": member}
            )
            future = pool.submit(change)
            with pytest.raises(TimeoutError):
                future.result(timeout=0.3)
            uow.users.delete_account(uow, member)
            uow.commit()
        assert future.result(timeout=10) == "removed"


def test_create_and_accept_share_workspace_limit(uow_factory: UnitOfWorkFactory) -> None:
    member, inviter, ws = _user(uow_factory), _user(uow_factory), uuid4()
    token = hashlib.sha256(uuid4().bytes).digest()
    with uow_factory.begin(member) as uow:
        for _ in range(98):
            uow.workspaces.create_shared(workspace_id=uuid4(), owner_id=member, name="Quota")
        uow.commit()
    with uow_factory.begin(inviter) as uow:
        uow.workspaces.create_shared(workspace_id=ws, owner_id=inviter, name="Invited")
        uow.invitations.create(
            invitation_id=uuid4(),
            workspace_id=ws,
            token_hash=token,
            role="viewer",
            invited_by=inviter,
            expires_at=datetime.now(UTC) + timedelta(days=1),
        )
        uow.commit()
    barrier = Barrier(2)

    def run(kind):
        try:
            with uow_factory.begin(member) as uow:
                barrier.wait(timeout=10)
                if kind == "create":
                    uow.workspaces.create_shared(workspace_id=uuid4(), owner_id=member, name="Last")
                else:
                    uow.invitations.accept(token)
                uow.commit()
            return kind, "ok"
        except QuotaExceeded as exc:
            assert (exc.code, exc.limit) == ("workspace_limit_reached", 100)
            return kind, "limit"

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = dict(pool.map(run, ("create", "accept")))
    assert sorted(results.values()) == ["limit", "ok"]
    with uow_factory.begin(inviter) as uow:
        assert len(uow.invitations.list_active(ws)) == (results["accept"] == "limit")


def test_concurrent_reciprocal_ownership_transfers(uow_factory: UnitOfWorkFactory) -> None:
    from threading import Lock, get_ident

    from sqlalchemy import event

    first, second = _user(uow_factory), _user(uow_factory)
    first_ws, second_ws = uuid4(), uuid4()
    for owner, member, workspace in ((first, second, first_ws), (second, first, second_ws)):
        with uow_factory.begin(owner) as uow:
            uow.workspaces.create_shared(workspace_id=workspace, owner_id=owner, name="Reciprocal")
            uow.conn.execute(
                text(
                    "INSERT INTO findocs.workspace_members (workspace_id, user_id, role) "
                    "VALUES (:ws, :user, 'editor')"
                ),
                {"ws": workspace, "user": member},
            )
            uow.commit()
    barrier = Barrier(2)
    observed = {}
    guard = Lock()

    def record_first_lock(_conn, _cursor, statement, params, _context, _executemany):
        if "findocs.lock_membership_user" not in statement and not (
            "FROM findocs.users WHERE id" in statement and "FOR UPDATE" in statement
        ):
            return
        with guard:
            observed.setdefault(get_ident(), params["user"])

    def transfer(args):
        owner, target, workspace = args
        with uow_factory.begin(owner) as uow:
            barrier.wait(timeout=10)
            uow.workspaces.lock_transfer_users(workspace, target)
            uow.conn.execute(
                text("SELECT id FROM findocs.users WHERE id = :user FOR UPDATE"), {"user": owner}
            )
            uow.workspaces.transfer_versioned(workspace, target, 1)
            uow.commit()

    engine = uow_factory._app_engine
    event.listen(engine, "before_cursor_execute", record_first_lock)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [
                pool.submit(transfer, args)
                for args in ((first, second, first_ws), (second, first, second_ws))
            ]
            for future in futures:
                future.result(timeout=15)
    finally:
        event.remove(engine, "before_cursor_execute", record_first_lock)
    assert len(observed) == 2
    assert set(observed.values()) == {min(first, second)}
    for owner, workspace in ((second, first_ws), (first, second_ws)):
        with uow_factory.begin(owner) as uow:
            assert uow.workspaces.members(workspace, user_id=owner)[0]["role"] == "owner"
