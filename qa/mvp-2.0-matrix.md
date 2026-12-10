# Матрица приёмки Backend Alpha & Beta (FinDocs MVP 2.0)

- **Ветка / коммит `main`:** `994a406c2c77a420a1b9b4834c67849c95c06c63`
- **Дата:** 2026-12-10
- **Исполнитель:** Артём Дмитриенко (QA / DevOps)

| Группа | Диапазон | Статус | Подтверждение |
|---|---|---|---|
| Аутентификация и сессии | `AUTH-01..21` | `PASS` | `test_auth_repositories.py`, `test_auth_reset_session_regressions.py`, `test_alpha_postgres_e2e.py`, `test_memory_login_throttle.py` |
| Пространства и роли | `WS-01..10` | `PASS` | `test_workspace_repository.py`, `test_alpha_postgres_e2e.py`, `test_qa_alpha_beta_gaps.py` (4 роли RBAC) |
| Папки и дерево (до 3 уровней) | `FLD-01..08` | `PASS` | `test_alpha_postgres_e2e.py`, `test_alpha_workspace_security.py`, `test_qa_alpha_beta_gaps.py` (гонка версий) |
| Удаление, восстановление, журнал | `DEL-01..06` | `PASS` | `test_alpha_postgres_e2e.py`, `test_postgres_transactions.py`, `test_retention_postgres.py` |
| Документы, загрузка, PDF/DOCX, Range | `DOC-01..20` | `PASS` | `test_a2_storage.py`, `test_document_upload_stream.py`, `test_docx_review_regressions.py`, `test_alpha_postgres_e2e.py` |
| Источники и цитаты | `SRC-01, SRC-03..07` | `PASS` | `test_alpha_postgres_e2e.py`, `test_chat_sources.py`, `just_text_docx.docx` (10/10 с `qwen3.5:4b-q4_K_M`) |
| Источники: 20 цитат PDF/DOCX | `SRC-02` | `FAIL` | 13/20 на `qwen3.5:4b-q4_K_M`: `10/10` `just_text_docx.docx`, `3/10` `pdf_text.pdf` (переносы слов с `-\n` ломают лексический поиск — см. DEF-01) |
| Предпросмотр по цитате и ревизии | `PRV-06..08` | `PASS` | `test_alpha_postgres_e2e.py` (`preview`, `preview/blocks`, `reprocess`, `superseded`, `preview_run_expired`) |
| Чаты, идемпотентность, история | `CHAT-01..08, 11..16` | `PASS` | `test_a5_chats_scope.py`, `test_alpha_postgres_e2e.py`, `test_alpha_workspace_security.py` |
| RAG, отказ, лексический поиск | `RAG-05..09, 14..15` | `PASS` | `test_alpha_generation.py`, `test_lexical_retrieval.py`, `test_alpha_postgres_e2e.py` |
| Безопасность, RLS, Caddy, контракты | `SEC-01..24` | `PASS` | `database/tests/40_rls.sql`, `60_pool_context.sql`, `test_qa_alpha_beta_gaps.py`, `deploy/stand/check-proxy-errors.sh`, `test_contract_fixtures.py` (24/24) |
| Надёжность, GC, воркер, бэкап-примитивы | `REL-01..04` | `PASS` | `test_a3_jobs_gc.py`, `test_postgres_transactions.py`, `test_worker_sweep_recovery.py` |
