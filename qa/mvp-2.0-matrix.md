# Матрица приёмки Backend Alpha & Beta (FinDocs MVP 2.0)

- **Ветка / коммит `main`:** `994a406c2c77a420a1b9b4834c67849c95c06c63`
- **Дата:** 2026-12-11
- **Исполнитель:** Артём Дмитриенко (QA / DevOps)

> Обозначения: `PASS` — подтверждено автотестом или ручным прогоном в рамках текущей приёмки; `FAIL` — выявлен дефект при проверке; `NOT RUN` — сценарий не прогонялся в полном объёме в текущем цикле.

| Сценарий / диапазон | Описание | Статус | Подтверждение / примечание |
|---|---|---|---|
| `AUTH-01..12` | Регистрация, вход, сессии, CSRF, `me`, `logout` | `PASS` | `test_auth_repositories.py`, `test_alpha_postgres_e2e.py` |
| `AUTH-13..18` | Сброс пароля, отзыв сессий, throttle/lockout | `PASS` | `test_auth_reset_session_regressions.py`, `test_memory_login_throttle.py`, `test_alpha_postgres_e2e.py` |
| `AUTH-19..21` | Удаление аккаунта, очистка персонального workspace | `PASS` | `test_alpha_postgres_e2e.py` (`test_delete_account_removes_membership_in_pending_workspace`) |
| `WS-01..06` | Личный/общий workspace, архивация, переименование | `PASS` | `test_workspace_repository.py`, `test_alpha_postgres_e2e.py` |
| `WS-07..10` | Приглашения, 4 роли RBAC (`owner/editor/viewer/stranger`), передача прав | `PASS` | `test_qa_alpha_beta_gaps.py` (`test_rbac_four_roles_matrix_on_shared_workspace`), `test_alpha_postgres_e2e.py` |
| `FLD-01..08` | Папки (до 3 уровней), перенос, циклы, гонка версий | `PASS` | `test_qa_alpha_beta_gaps.py` (`test_concurrent_folder_version_conflict_and_range_boundaries`), `test_alpha_postgres_e2e.py` |
| `DEL-01..06` | Soft-delete, restore, purge, deletion_journal | `PASS` | `test_alpha_postgres_e2e.py`, `test_postgres_transactions.py`, `test_retention_postgres.py` |
| `DOC-01..14` | Загрузка, валидация, квоты, ENOSPC/507, TXT/DOCX/PDF | `PASS` | `test_a2_storage.py`, `test_document_upload_stream.py`, `test_docx_review_regressions.py`, `test_alpha_postgres_e2e.py` |
| `DOC-15..20` | Скачивание оригинала, `Range` (`206`/`416`), reprocess, удаление | `PASS` | `test_qa_alpha_beta_gaps.py`, `test_alpha_postgres_e2e.py` |
| `SRC-01` | Структура источников и цитат в ответе | `PASS` | `test_alpha_postgres_e2e.py`, `test_chat_sources.py` |
| `SRC-02` | 20 вопросов с координатами по `pdf_text.pdf` и `just_text_docx.docx` (`qwen3.5:4b-q4_K_M`) | `FAIL` | `6/20` в строгом прогоне без подбора формулировок (`2/10` PDF, `4/10` DOCX; см. `DEF-01` и раздел 3.1 отчёта) |
| `SRC-03..07` | Ссылки на источник, `410` после удаления, координаты `pdf`/`docx` | `PASS` | `test_alpha_postgres_e2e.py`, `test_chat_sources.py` |
| `PRV-06..08` | Предпросмотр, блоки, ревизии `run_id`, `superseded`, `preview_run_expired` | `PASS` | `test_alpha_postgres_e2e.py` |
| `CHAT-01..08` | Создание/архивация/удаление чатов, пагинация, идемпотентность | `PASS` | `test_a5_chats_scope.py`, `test_alpha_postgres_e2e.py` |
| `CHAT-11..16` | Параллельная генерация (`chat_busy`), сбой LLM, `use_history` | `PASS` | `test_alpha_postgres_e2e.py`, `test_alpha_workspace_security.py` |
| `RAG-05..09` | Ограниченный scope, `insufficient_info`, защита от инъекций | `PASS` | `test_alpha_generation.py`, `test_alpha_postgres_e2e.py`, `MVP1-INSUFF`/`MVP1-INJ` |
| `RAG-14` | Лексический поиск с фильтрацией стоп-слов | `PASS` | `test_lexical_retrieval.py`, `test_alpha_postgres_e2e.py` (`test_postgres_question_with_filler_terms_finds_source`) |
| `RAG-15` | Исторический регресс-набор MVP 1.0 (19/20 сценариев `D01..D04`, `P01..P03`, `N01..N03`, `I01..I02`, `Q01..Q03`, `T01..T04`) | `NOT RUN` | В MVP 2.0 прогнаны только 2 контрольные проверки (`MVP1-INSUFF`, `MVP1-INJ`); полный набор из 19–20 сценариев не запускался |
| `SEC-01..18` | RLS в PostgreSQL, изоляция пула (`RESET findocs.user_id`), аудит, RBAC | `PASS` | `database/tests/40_rls.sql`, `60_pool_context.sql`, `test_qa_alpha_beta_gaps.py` (`create_db_engine`) |
| `SEC-19..20` | OpenAPI-контракт и схемы фикстур (`23` фикстуры + `1` проверка манифеста = `24` теста) | `PASS` | `check_openapi_contract.py --require-through beta` (`53/54`), `test_contract_fixtures.py` (`24/24`) |
| `SEC-21` | Аудит уязвимостей зависимостей (`pip-audit`) | `FAIL` | CI `Security QA / pip-audit` выявил 6 CVE в 3 пакетах (`opentelemetry-api`, `dnspython`, `pytest` — см. `DEF-03`) |
| `SEC-22..24` | Секреты (`gitleaks`), HTTPS-прокси Caddy (`502/503/504`, санитизация логов) | `PASS` | `Security QA / gitleaks`, `./deploy/stand/check-proxy-errors.sh` |
| `REL-01..04` | Очередь задач, retry/recovery, GC, воркер | `PASS` | `test_a3_jobs_gc.py`, `test_postgres_transactions.py`, `test_worker_sweep_recovery.py`, `test_alpha_postgres_e2e.py` |
