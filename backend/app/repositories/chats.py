from __future__ import annotations

import json
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.engine import Connection, Row
from sqlalchemy.exc import DBAPIError

from app.domain.chats import (
    ChatRecord,
    CompleteOutcome,
    DocumentsScope,
    FoldersScope,
    GenerationOutput,
    GenerationTicket,
    HistoryPair,
    MessageView,
    Scope,
    SourceView,
    StoredExchange,
    WorkspaceScope,
)
from app.domain.common import UNSET, AccessContext, CursorKey, Page, Unset
from app.domain.exceptions import ConflictError, NotFound, VersionConflict
from app.domain.processing import Anchor
from app.repositories.errors import translate_db_error


def _scope_to_dict(scope: Scope) -> dict[str, Any]:
    if isinstance(scope, WorkspaceScope):
        return {"type": "workspace"}
    if isinstance(scope, FoldersScope):
        return {
            "type": "folders",
            "folder_ids": [str(f) for f in scope.folder_ids],
            "include_subfolders": scope.include_subfolders,
        }
    if isinstance(scope, DocumentsScope):
        return {
            "type": "documents",
            "document_ids": [str(d) for d in scope.document_ids],
        }
    raise ValueError(f"Unsupported scope: {scope!r}")


def _anchor_from_json(raw: dict[str, Any]) -> Anchor:
    return Anchor(
        kind=raw["kind"],
        page=raw.get("page"),
        paragraph=raw.get("paragraph"),
        section=tuple(raw.get("section", ())),
        table=raw.get("table"),
        row=raw.get("row"),
    )


class PgChatRepository:
    def __init__(self, conn: Connection) -> None:
        self._conn = conn

    def create_chat(
        self,
        uow: Any,
        ctx: AccessContext,
        *,
        chat_id: UUID,
        title: str = "Новый чат",
        title_source: Literal["default", "user"] = "default",
    ) -> ChatRecord:
        now = datetime.now(UTC)
        try:
            row = self._conn.execute(
                text(
                    """
                    INSERT INTO findocs.chats (
                        id, workspace_id, owner_id, title, title_source, status,
                        next_seq, created_at, updated_at, version
                    ) VALUES (
                        :id, :ws, :owner, :title, :title_source, 'active',
                        1, :now, :now, 1
                    )
                    RETURNING *, false AS generating
                    """
                ),
                {
                    "id": chat_id,
                    "ws": ctx.workspace_id,
                    "owner": ctx.user_id,
                    "title": title,
                    "title_source": title_source,
                    "now": now,
                },
            ).one()
        except DBAPIError as exc:
            translate_db_error(exc)
        return self._row_to_chat(row)

    def lock_for_replay(self, ctx: AccessContext, chat_id: UUID) -> None:
        row = self._conn.execute(
            text("""SELECT id FROM findocs.chats
                    WHERE id=:id AND workspace_id=:ws AND owner_id=:owner FOR UPDATE"""),
            {"id": chat_id, "ws": ctx.workspace_id, "owner": ctx.user_id},
        ).one_or_none()
        if row is None:
            raise NotFound("chat_not_found", "Чат не найден.")

    def set_auto_title(self, chat_id: UUID, title: str) -> None:
        self._conn.execute(
            text("""UPDATE findocs.chats SET title=:title, title_source='auto'
                    WHERE id=:id AND title_source='default'"""),
            {"id": chat_id, "title": title},
        )

    def get_chat(self, uow: Any, ctx: AccessContext, chat_id: UUID) -> ChatRecord:
        row = self._conn.execute(
            text(
                """
                SELECT c.*,
                       EXISTS(
                           SELECT 1 FROM findocs.chat_messages m
                           WHERE m.chat_id = c.id AND m.generation_status = 'pending'
                       ) AS generating
                FROM findocs.chats c
                WHERE c.id = :cid AND c.workspace_id = :ws AND c.owner_id = :owner
                """
            ),
            {"cid": chat_id, "ws": ctx.workspace_id, "owner": ctx.user_id},
        ).one_or_none()
        if row is None:
            raise NotFound("chat_not_found", "Чат не найден.")
        return self._row_to_chat(row)

    def list_chats(
        self,
        uow: Any,
        ctx: AccessContext,
        *,
        q: str | None = None,
        status: Literal["active", "archived"] | None = None,
        limit: int = 50,
        after: CursorKey | None = None,
    ) -> Page[ChatRecord]:
        where = ["c.workspace_id = :ws", "c.owner_id = :owner"]
        params: dict[str, Any] = {
            "ws": ctx.workspace_id,
            "owner": ctx.user_id,
            "limit": limit + 1,
        }
        if q:
            escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            where.append("c.title ILIKE :q ESCAPE '\\'")
            params["q"] = f"%{escaped}%"
        if status is not None:
            where.append("c.status = :status")
            params["status"] = status
        if after is not None:
            where.append(
                "(COALESCE(c.last_message_at, c.created_at), c.id) < (:after_ts, :after_id)"
            )
            params["after_ts"] = after.sort_value
            params["after_id"] = after.id

        rows = self._conn.execute(
            text(
                f"""
                SELECT c.*,
                       EXISTS(
                           SELECT 1 FROM findocs.chat_messages m
                           WHERE m.chat_id = c.id AND m.generation_status = 'pending'
                       ) AS generating
                FROM findocs.chats c
                WHERE {" AND ".join(where)}
                ORDER BY COALESCE(c.last_message_at, c.created_at) DESC, c.id DESC
                LIMIT :limit
                """
            ),
            params,
        ).all()
        has_more = len(rows) > limit
        items = tuple(self._row_to_chat(r) for r in rows[:limit])
        next_key: CursorKey | None = None
        if has_more and items:
            last = items[-1]
            next_key = CursorKey(
                sort_value=last.last_message_at or last.created_at,
                id=last.id,
            )
        return Page(items=items, next_key=next_key, total=None)

    def update_chat(
        self,
        uow: Any,
        ctx: AccessContext,
        chat_id: UUID,
        version: int,
        *,
        title: str | Unset = UNSET,
        status: Literal["active", "archived"] | Unset = UNSET,
    ) -> ChatRecord:
        sets = ["updated_at = :now", "version = version + 1"]
        params: dict[str, Any] = {
            "cid": chat_id,
            "ws": ctx.workspace_id,
            "owner": ctx.user_id,
            "version": version,
            "now": datetime.now(UTC),
        }
        if not isinstance(title, Unset):
            sets.extend(["title = :title", "title_source = 'user'"])
            params["title"] = title
        if not isinstance(status, Unset):
            sets.append("status = :status")
            params["status"] = status

        try:
            row = self._conn.execute(
                text(
                    f"UPDATE findocs.chats SET {', '.join(sets)} "
                    "WHERE id = :cid AND workspace_id = :ws AND owner_id = :owner "
                    "AND version = :version RETURNING id"
                ),
                params,
            ).one_or_none()
        except DBAPIError as exc:
            translate_db_error(exc)

        if row is None:
            cur = self._conn.execute(
                text(
                    "SELECT version FROM findocs.chats "
                    "WHERE id = :cid AND workspace_id = :ws AND owner_id = :owner"
                ),
                {"cid": chat_id, "ws": ctx.workspace_id, "owner": ctx.user_id},
            ).one_or_none()
            if cur is None:
                raise NotFound("chat_not_found", "Чат не найден.")
            raise VersionConflict(current_version=cur.version)
        return self.get_chat(uow, ctx, chat_id)

    def delete_chat(self, uow: Any, ctx: AccessContext, chat_id: UUID) -> None:
        try:
            row = self._conn.execute(
                text(
                    "DELETE FROM findocs.chats "
                    "WHERE id = :cid AND workspace_id = :ws AND owner_id = :owner RETURNING id"
                ),
                {"cid": chat_id, "ws": ctx.workspace_id, "owner": ctx.user_id},
            ).one_or_none()
            if row is None:
                raise NotFound("chat_not_found", "Чат не найден.")
        except DBAPIError as exc:
            translate_db_error(exc)

    @staticmethod
    def _row_to_chat(row: Row[Any]) -> ChatRecord:
        return ChatRecord(
            id=row.id,
            workspace_id=row.workspace_id,
            owner_id=row.owner_id,
            title=row.title,
            title_source=row.title_source,
            status=row.status,
            generating=bool(row.generating),
            created_at=row.created_at,
            updated_at=row.updated_at,
            last_message_at=row.last_message_at,
            version=row.version,
        )

    def _load_sources_for_messages(self, msg_ids: list[UUID]) -> dict[UUID, tuple[SourceView, ...]]:
        if not msg_ids:
            return {}
        rows = self._conn.execute(
            text(
                """
                SELECT s.*, d.active_run_id, d.deleted_at AS doc_deleted_at
                FROM findocs.message_sources s
                LEFT JOIN findocs.documents d ON d.id = s.document_id
                WHERE s.message_id = ANY(:mids)
                ORDER BY s.message_id, s.position ASC
                """
            ),
            {"mids": msg_ids},
        ).all()
        grouped: dict[UUID, list[SourceView]] = {}
        for r in rows:
            if r.redacted_at is not None or r.doc_deleted_at is not None:
                continue
            avail = "available" if r.active_run_id == r.run_id else "reprocessed"
            grouped.setdefault(r.message_id, []).append(
                SourceView(
                    id=r.id,
                    document_id=r.document_id,
                    filename=r.filename_snapshot,
                    format=r.format,
                    run_id=r.run_id,
                    block_id=r.block_id,
                    chunk_id=r.chunk_id,
                    start_char=r.start_char,
                    end_char=r.end_char,
                    quote=r.quote,
                    anchor=_anchor_from_json(r.anchor),
                    availability=avail,
                )
            )
        return {k: tuple(v) for k, v in grouped.items()}

    def _redacted_message_ids(self, msg_ids: list[UUID]) -> set[UUID]:
        if not msg_ids:
            return set()
        rows = self._conn.execute(
            text(
                """
                SELECT DISTINCT mcd.message_id
                FROM findocs.message_context_documents mcd
                LEFT JOIN findocs.documents d ON d.id = mcd.document_id
                WHERE mcd.message_id = ANY(:mids)
                  AND (d.id IS NULL OR d.deleted_at IS NOT NULL)
                """
            ),
            {"mids": msg_ids},
        ).scalars()
        return set(rows)

    def _rows_to_messages(self, rows: list[Row[Any]]) -> list[MessageView]:
        a_ids = [r.id for r in rows if r.role == "assistant"]
        redacted_ids = self._redacted_message_ids(a_ids)
        sources_map = self._load_sources_for_messages(
            [mid for mid in a_ids if mid not in redacted_ids]
        )
        out: list[MessageView] = []
        for r in rows:
            if r.role == "user":
                out.append(
                    MessageView(
                        id=r.id,
                        seq=r.seq,
                        role="user",
                        content=r.content,
                        created_at=r.created_at,
                        updated_at=r.updated_at,
                        scope=r.scope,
                        client_message_id=r.client_message_id,
                        use_history=r.use_history,
                    )
                )
            else:
                is_redacted = r.content_redacted_at is not None or r.id in redacted_ids
                out.append(
                    MessageView(
                        id=r.id,
                        seq=r.seq,
                        role="assistant",
                        content="" if is_redacted else r.content,
                        created_at=r.created_at,
                        updated_at=r.updated_at,
                        reply_to_id=r.reply_to_id,
                        generation_status=r.generation_status,
                        answer_status=r.answer_status,
                        redacted=is_redacted,
                        error_code=r.error_code,
                        sources=() if is_redacted else sources_map.get(r.id, ()),
                        meta=r.meta
                        if not is_redacted and r.generation_status == "completed"
                        else None,
                    )
                )
        return out

    def find_by_client_id(
        self, uow: Any, ctx: AccessContext, chat_id: UUID, client_message_id: UUID
    ) -> StoredExchange | None:
        u_row = self._conn.execute(
            text(
                """
                SELECT m.* FROM findocs.chat_messages m
                JOIN findocs.chats c ON c.id = m.chat_id
                WHERE m.chat_id = :cid AND m.workspace_id = :ws AND c.owner_id = :owner
                  AND m.role = 'user' AND m.client_message_id = :cmid
                """
            ),
            {
                "cid": chat_id,
                "ws": ctx.workspace_id,
                "owner": ctx.user_id,
                "cmid": client_message_id,
            },
        ).one_or_none()
        if u_row is None:
            return None
        a_row = self._conn.execute(
            text(
                """
                SELECT * FROM findocs.chat_messages
                WHERE chat_id = :cid AND reply_to_id = :uid AND role = 'assistant'
                """
            ),
            {"cid": chat_id, "uid": u_row.id},
        ).one()
        msgs = self._rows_to_messages([u_row, a_row])
        return StoredExchange(
            user_message=msgs[0],
            assistant_message=msgs[1],
            request_fingerprint=bytes(u_row.request_fingerprint),
        )

    def begin_generation(
        self,
        uow: Any,
        ctx: AccessContext,
        chat_id: UUID,
        client_message_id: UUID,
        question: str,
        scope: Scope,
        use_history: bool,
        fingerprint: bytes,
    ) -> GenerationTicket:
        now = datetime.now(UTC)
        chat_row = self._conn.execute(
            text(
                "SELECT id, status, next_seq FROM findocs.chats "
                "WHERE id = :cid AND workspace_id = :ws AND owner_id = :owner FOR UPDATE"
            ),
            {"cid": chat_id, "ws": ctx.workspace_id, "owner": ctx.user_id},
        ).one_or_none()
        if chat_row is None:
            raise NotFound("chat_not_found", "Чат не найден.")
        if chat_row.status == "archived":
            raise ConflictError("chat_archived", "Чат архивирован.")

        pending = self._conn.execute(
            text(
                "SELECT 1 FROM findocs.chat_messages "
                "WHERE chat_id = :cid AND generation_status = 'pending'"
            ),
            {"cid": chat_id},
        ).one_or_none()
        if pending is not None:
            raise ConflictError("chat_busy", "В чате уже генерируется ответ.")

        seq = int(chat_row.next_seq)
        u_id = uuid4()
        a_id = uuid4()
        attempt = uuid4()

        try:
            self._conn.execute(
                text(
                    """
                    INSERT INTO findocs.chat_messages (
                        id, workspace_id, chat_id, seq, role, content,
                        client_message_id, request_fingerprint, scope, use_history,
                        created_at, updated_at
                    ) VALUES (
                        :id, :ws, :cid, :seq, 'user', :content,
                        :cmid, :fp, CAST(:scope AS jsonb), :use_history,
                        :now, :now
                    )
                    """
                ),
                {
                    "id": u_id,
                    "ws": ctx.workspace_id,
                    "cid": chat_id,
                    "seq": seq,
                    "content": question,
                    "cmid": client_message_id,
                    "fp": fingerprint,
                    "scope": json.dumps(_scope_to_dict(scope)),
                    "use_history": use_history,
                    "now": now,
                },
            )
            self._conn.execute(
                text(
                    """
                    INSERT INTO findocs.chat_messages (
                        id, workspace_id, chat_id, seq, role, content,
                        reply_to_id, generation_status, generation_attempt, generation_started_at,
                        created_at, updated_at
                    ) VALUES (
                        :id, :ws, :cid, :seq, 'assistant', '',
                        :reply_to, 'pending', :attempt, :now,
                        :now, :now
                    )
                    """
                ),
                {
                    "id": a_id,
                    "ws": ctx.workspace_id,
                    "cid": chat_id,
                    "seq": seq + 1,
                    "reply_to": u_id,
                    "attempt": attempt,
                    "now": now,
                },
            )
            self._conn.execute(
                text(
                    "UPDATE findocs.chats SET next_seq = :next_seq, updated_at = :now, "
                    "last_message_at = :now, version = version + 1 WHERE id = :cid"
                ),
                {"next_seq": seq + 2, "now": now, "cid": chat_id},
            )
        except DBAPIError as exc:
            translate_db_error(exc)

        return GenerationTicket(
            user_message_id=u_id,
            assistant_message_id=a_id,
            seq=seq,
            attempt=attempt,
            is_retry=False,
        )

    def retry_generation(
        self, uow: Any, ctx: AccessContext, chat_id: UUID, client_message_id: UUID
    ) -> GenerationTicket:
        now = datetime.now(UTC)
        chat_row = self._conn.execute(
            text(
                "SELECT id, status FROM findocs.chats "
                "WHERE id = :cid AND workspace_id = :ws AND owner_id = :owner FOR UPDATE"
            ),
            {"cid": chat_id, "ws": ctx.workspace_id, "owner": ctx.user_id},
        ).one_or_none()
        if chat_row is None:
            raise NotFound("chat_not_found", "Чат не найден.")
        if chat_row.status == "archived":
            raise ConflictError("chat_archived", "Чат архивирован.")

        pending = self._conn.execute(
            text(
                "SELECT 1 FROM findocs.chat_messages "
                "WHERE chat_id = :cid AND generation_status = 'pending'"
            ),
            {"cid": chat_id},
        ).one_or_none()
        if pending is not None:
            raise ConflictError("chat_busy", "В чате уже генерируется ответ.")

        pair = self._conn.execute(
            text(
                """
                SELECT u.id AS uid, u.seq AS seq, a.id AS aid, a.generation_status
                FROM findocs.chat_messages u
                JOIN findocs.chat_messages a ON a.reply_to_id = u.id AND a.role = 'assistant'
                WHERE u.chat_id = :cid AND u.workspace_id = :ws
                  AND u.role = 'user' AND u.client_message_id = :cmid
                FOR UPDATE OF a
                """
            ),
            {"cid": chat_id, "ws": ctx.workspace_id, "cmid": client_message_id},
        ).one_or_none()
        if pair is None:
            raise NotFound("message_not_found", "Сообщение не найдено.")
        if pair.generation_status != "failed":
            raise ConflictError("retry_not_allowed", "Повтор возможен только для failed-ответа.")

        attempt = uuid4()
        self._conn.execute(
            text(
                """
                UPDATE findocs.chat_messages
                SET generation_status = 'pending',
                    generation_attempt = :attempt,
                    generation_started_at = :now,
                    error_code = NULL,
                    updated_at = :now
                WHERE id = :aid
                """
            ),
            {"attempt": attempt, "now": now, "aid": pair.aid},
        )
        self._touch_generation_chat(chat_id, now)
        return GenerationTicket(
            user_message_id=pair.uid,
            assistant_message_id=pair.aid,
            seq=pair.seq,
            attempt=attempt,
            is_retry=True,
        )

    def history_candidates(
        self, uow: Any, ctx: AccessContext, chat_id: UUID, before_seq: int, limit: int = 2
    ) -> tuple[HistoryPair, ...]:
        rows = self._conn.execute(
            text(
                """
                SELECT u.content AS question, a.content AS answer, a.id AS aid
                FROM findocs.chat_messages a
                JOIN findocs.chat_messages u ON u.id = a.reply_to_id
                JOIN findocs.chats c ON c.id = a.chat_id
                WHERE a.chat_id = :cid
                  AND a.workspace_id = :ws
                  AND c.owner_id = :owner
                  AND a.role = 'assistant'
                  AND a.seq < :before_seq
                  AND a.generation_status = 'completed'
                  AND a.answer_status IN ('answered', 'partial')
                  AND a.content_redacted_at IS NULL
                  AND NOT EXISTS (
                      SELECT 1 FROM findocs.message_context_documents mcd
                      LEFT JOIN findocs.documents d ON d.id = mcd.document_id
                      WHERE mcd.message_id = a.id
                        AND (d.id IS NULL OR d.deleted_at IS NOT NULL)
                  )
                ORDER BY a.seq DESC
                LIMIT :limit
                """
            ),
            {
                "cid": chat_id,
                "ws": ctx.workspace_id,
                "owner": ctx.user_id,
                "before_seq": before_seq,
                "limit": limit,
            },
        ).all()
        if not rows:
            return ()

        a_ids = [r.aid for r in rows]
        ctx_rows = self._conn.execute(
            text(
                "SELECT message_id, document_id FROM findocs.message_context_documents "
                "WHERE message_id = ANY(:aids)"
            ),
            {"aids": a_ids},
        ).all()
        ctx_map: dict[UUID, list[UUID]] = {}
        for cr in ctx_rows:
            ctx_map.setdefault(cr.message_id, []).append(cr.document_id)

        return tuple(
            HistoryPair(
                question=r.question,
                answer=r.answer,
                context_document_ids=tuple(ctx_map.get(r.aid, ())),
            )
            for r in reversed(rows)
        )

    def complete_generation(
        self, uow: Any, ctx: AccessContext, ticket: GenerationTicket, output: GenerationOutput
    ) -> CompleteOutcome:
        now = datetime.now(UTC)
        ctx_doc_ids = sorted({d.document_id for d in output.context}, key=str)

        if ctx_doc_ids:
            alive_ids = set(
                self._conn.execute(
                    text(
                        """
                        SELECT id FROM findocs.documents
                        WHERE workspace_id = :ws AND id = ANY(:ids) AND deleted_at IS NULL
                        ORDER BY id
                        FOR SHARE
                        """
                    ),
                    {"ws": ctx.workspace_id, "ids": ctx_doc_ids},
                ).scalars()
            )
            if len(alive_ids) != len(ctx_doc_ids):
                chat_id = self._lock_generation_chat(ticket)
                if chat_id is None:
                    return CompleteOutcome.STALE
                res = self._conn.execute(
                    text(
                        """
                        UPDATE findocs.chat_messages
                        SET generation_status = 'failed',
                            generation_attempt = NULL,
                            answer_status = NULL,
                            error_code = 'context_changed',
                            content = '',
                            updated_at = :now
                        WHERE id = :aid
                          AND generation_status = 'pending'
                          AND generation_attempt = :attempt
                        """
                    ),
                    {"aid": ticket.assistant_message_id, "attempt": ticket.attempt, "now": now},
                )
                if res.rowcount:
                    self._touch_generation_chat(chat_id, now)
                return (
                    CompleteOutcome.STALE if res.rowcount == 0 else CompleteOutcome.CONTEXT_CHANGED
                )

        try:
            chat_row = self._conn.execute(
                text(
                    """
                    SELECT id FROM findocs.chats
                    WHERE id = (SELECT chat_id FROM findocs.chat_messages WHERE id = :aid)
                    FOR UPDATE
                    """
                ),
                {"aid": ticket.assistant_message_id},
            ).one_or_none()
            if chat_row is None:
                return CompleteOutcome.STALE

            row = self._conn.execute(
                text(
                    """
                    UPDATE findocs.chat_messages
                    SET generation_status = 'completed',
                        generation_attempt = NULL,
                        answer_status = :ans_status,
                        error_code = NULL,
                        content = :content,
                        meta = CAST(:meta AS jsonb),
                        updated_at = :now
                    WHERE id = :aid
                      AND generation_status = 'pending'
                      AND generation_attempt = :attempt
                    RETURNING chat_id
                    """
                ),
                {
                    "ans_status": output.answer_status,
                    "content": output.content,
                    "meta": json.dumps(dict(output.meta)),
                    "now": now,
                    "aid": ticket.assistant_message_id,
                    "attempt": ticket.attempt,
                },
            ).one_or_none()
            if row is None:
                return CompleteOutcome.STALE

            if output.context:
                self._conn.execute(
                    text(
                        """
                        INSERT INTO findocs.message_context_documents (
                            workspace_id, message_id, document_id, run_id
                        ) VALUES (:ws, :mid, :doc_id, :run_id)
                        """
                    ),
                    [
                        {
                            "ws": ctx.workspace_id,
                            "mid": ticket.assistant_message_id,
                            "doc_id": d.document_id,
                            "run_id": d.run_id,
                        }
                        for d in output.context
                    ],
                )

            if output.sources:
                self._conn.execute(
                    text(
                        """
                        INSERT INTO findocs.message_sources (
                            id, workspace_id, message_id, position, document_id, run_id,
                            block_id, chunk_id, filename_snapshot, format, quote,
                            start_char, end_char, anchor, retriever, score
                        ) VALUES (
                            :id, :ws, :mid, :pos, :doc_id, :run_id,
                            :block_id, :chunk_id, :fname, :fmt, :quote,
                            :start_char, :end_char, CAST(:anchor AS jsonb), :retriever, :score
                        )
                        """
                    ),
                    [
                        {
                            "id": s.id,
                            "ws": ctx.workspace_id,
                            "mid": ticket.assistant_message_id,
                            "pos": idx,
                            "doc_id": s.document_id,
                            "run_id": s.run_id,
                            "block_id": s.block_id,
                            "chunk_id": s.chunk_id,
                            "fname": s.filename_snapshot,
                            "fmt": s.format,
                            "quote": s.quote,
                            "start_char": s.start_char,
                            "end_char": s.end_char,
                            "anchor": json.dumps(asdict(s.anchor)),
                            "retriever": s.retriever,
                            "score": s.score,
                        }
                        for idx, s in enumerate(output.sources)
                    ],
                )

            self._conn.execute(
                text(
                    "UPDATE findocs.chats SET last_message_at = :now, updated_at = :now, "
                    "version = version + 1 "
                    "WHERE id = :cid"
                ),
                {"now": now, "cid": row.chat_id},
            )
        except DBAPIError as exc:
            translate_db_error(exc)

        return CompleteOutcome.STORED

    def _lock_generation_chat(self, ticket: GenerationTicket) -> UUID | None:
        return self._conn.execute(
            text("""
                SELECT id FROM findocs.chats
                WHERE id = (SELECT chat_id FROM findocs.chat_messages WHERE id = :aid)
                FOR UPDATE
            """),
            {"aid": ticket.assistant_message_id},
        ).scalar_one_or_none()

    def _touch_generation_chat(self, chat_id: UUID, now: datetime) -> None:
        self._conn.execute(
            text(
                "UPDATE findocs.chats SET updated_at = :now, version = version + 1 WHERE id = :cid"
            ),
            {"cid": chat_id, "now": now},
        )

    def fail_generation(
        self, uow: Any, ctx: AccessContext, ticket: GenerationTicket, error_code: str
    ) -> CompleteOutcome:
        now = datetime.now(UTC)
        chat_id = self._lock_generation_chat(ticket)
        if chat_id is None:
            return CompleteOutcome.STALE
        res = self._conn.execute(
            text(
                """
                UPDATE findocs.chat_messages
                SET generation_status = 'failed',
                    generation_attempt = NULL,
                    answer_status = NULL,
                    error_code = :err,
                    content = '',
                    updated_at = :now
                WHERE id = :aid
                  AND generation_status = 'pending'
                  AND generation_attempt = :attempt
                """
            ),
            {
                "err": error_code,
                "now": now,
                "aid": ticket.assistant_message_id,
                "attempt": ticket.attempt,
            },
        )
        if res.rowcount:
            self._touch_generation_chat(chat_id, now)
        return CompleteOutcome.STALE if res.rowcount == 0 else CompleteOutcome.STORED

    def list_messages(
        self, uow: Any, ctx: AccessContext, chat_id: UUID, limit: int, before: CursorKey | None
    ) -> Page[MessageView]:
        self.get_chat(uow, ctx, chat_id)
        where = ["m.chat_id = :cid", "m.workspace_id = :ws", "c.owner_id = :owner"]
        params: dict[str, Any] = {
            "cid": chat_id,
            "ws": ctx.workspace_id,
            "owner": ctx.user_id,
            "limit": limit + 1,
        }
        if before is not None:
            where.append("m.seq < :before_seq")
            params["before_seq"] = before.sort_value

        rows = self._conn.execute(
            text(
                f"SELECT m.* FROM findocs.chat_messages m "
                "JOIN findocs.chats c ON c.id = m.chat_id "
                f"WHERE {' AND '.join(where)} "
                "ORDER BY m.seq DESC LIMIT :limit"
            ),
            params,
        ).all()
        has_more = len(rows) > limit
        page_rows = list(reversed(rows[:limit]))
        items = tuple(self._rows_to_messages(page_rows))
        next_key = (
            CursorKey(sort_value=items[0].seq, id=items[0].id) if has_more and items else None
        )
        return Page(items=items, next_key=next_key, total=None)

    def source_context(self, source: SourceView) -> dict[str, str] | None:
        row = self._conn.execute(
            text("""
                SELECT b.position,
                    (SELECT content FROM findocs.document_blocks
                     WHERE run_id = b.run_id AND position < b.position
                     ORDER BY position DESC LIMIT 1) AS before,
                    (SELECT content FROM findocs.document_blocks
                     WHERE run_id = b.run_id AND position > b.position
                     ORDER BY position LIMIT 1) AS after
                FROM findocs.document_blocks b
                WHERE b.id = :block AND b.run_id = :run AND b.document_id = :doc
            """),
            {"block": source.block_id, "run": source.run_id, "doc": source.document_id},
        ).one_or_none()
        if row is None:
            return None
        return {"before": (row.before or "")[-1500:], "after": (row.after or "")[:1500]}

    def get_source(
        self, uow: Any, ctx: AccessContext, chat_id: UUID, message_id: UUID, source_id: UUID
    ) -> SourceView:
        row = self._conn.execute(
            text(
                """
                SELECT s.*, m.content_redacted_at, d.active_run_id, d.deleted_at AS doc_deleted_at
                FROM findocs.message_sources s
                JOIN findocs.chat_messages m ON m.id = s.message_id
                JOIN findocs.chats c ON c.id = m.chat_id
                LEFT JOIN findocs.documents d ON d.id = s.document_id
                WHERE s.id = :sid
                  AND s.message_id = :mid
                  AND m.chat_id = :cid
                  AND m.workspace_id = :ws
                  AND c.owner_id = :owner
                """
            ),
            {
                "sid": source_id,
                "mid": message_id,
                "cid": chat_id,
                "ws": ctx.workspace_id,
                "owner": ctx.user_id,
            },
        ).one_or_none()
        if row is None:
            raise NotFound("source_not_found", "Источник не найден.")
        if (
            row.content_redacted_at is not None
            or row.redacted_at is not None
            or row.doc_deleted_at is not None
            or row.message_id in self._redacted_message_ids([row.message_id])
        ):
            raise NotFound("source_unavailable", "Источник скрыт после удаления документа.")
        avail = "available" if row.active_run_id == row.run_id else "reprocessed"
        return SourceView(
            id=row.id,
            document_id=row.document_id,
            filename=row.filename_snapshot,
            format=row.format,
            run_id=row.run_id,
            block_id=row.block_id,
            chunk_id=row.chunk_id,
            start_char=row.start_char,
            end_char=row.end_char,
            quote=row.quote,
            anchor=_anchor_from_json(row.anchor),
            availability=avail,
        )
