# Матрица приёмки Backend Alpha & Beta (FinDocs MVP 2.0)

- **Ветка / коммит `main`:** `994a406c2c77a420a1b9b4834c67849c95c06c63`
- **Дата:** 2026-12-14
- **Исполнитель:** Артём Дмитриенко (QA / DevOps)
- **Эталон идентификаторов:** `docs/mvp2.0/security-qa.md`

> Обозначения: `PASS` — подтверждено автотестом или ручным прогоном в текущем цикле; `FAIL` — выявлен дефект; `NOT RUN` — сценарий не запускался (или требует UI/стенда/нагрузки).

| Сценарий / диапазон | Описание (по `security-qa.md`) | Статус | Подтверждение / примечание |
|---|---|---|---|
| `AUTH-01..12, 14..21` | Регистрация, вход, сессии, CSRF, сброс пароля, удаление аккаунта, CLI `--recovery-code-stdin` | `PASS` | `test_auth_repositories.py`, `test_auth_reset_session_regressions.py`, `test_alpha_postgres_e2e.py`, `test_alpha_memory_e2e.py`, `test_memory_login_throttle.py` |
| `AUTH-13` | Нагрузка: параллельно 20 входов (Argon2id) и `/api/health < 1 с` | `NOT RUN` | Нагрузочный прогон на 20 параллельных Argon2id-входов не выполнялся |
| `WS-01..10` | Личный/общий workspace, приглашения, 4 роли RBAC, исключение, передача прав, purge | `PASS` | `test_workspace_repository.py`, `test_alpha_postgres_e2e.py`, `test_qa_alpha_beta_gaps.py`, `test_postgres_transactions.py` |
| `FLD-01..08` | Папки (до 3 уровней), циклы, поддеревья, регистр имён, гонка версий | `PASS` | `test_qa_alpha_beta_gaps.py`, `test_alpha_postgres_e2e.py`, `test_alpha_workspace_security.py` |
| `DEL-01..06` | Удаление своих/чужих документов, триггеры, `uploaded_by`, `can_delete` | `PASS` | `test_alpha_postgres_e2e.py`, `test_postgres_transactions.py`, `test_retention_postgres.py` |
| `DOC-01..02, 04..12, 14..20` | Загрузка, TXT/PDF/DOCX, скан/битый, zip-бомба, XXE, макросы, квоты/507, reprocess | `PASS` | `test_a2_storage.py`, `test_document_upload_stream.py`, `test_docx_review_regressions.py`, `test_alpha_postgres_e2e.py`, `test_qa_alpha_beta_gaps.py` |
| `DOC-03, DOC-13` | PDF с таблицами (`location.table`), таймаут/OOM парсера | `NOT RUN` | Ручная проверка табличного PDF и лимитов памяти парсера не запускалась |
| `SRC-01, SRC-03..07` | Индексы цитат, Unicode, `410` после удаления, `reprocessed`, триггеры БД | `PASS` | `test_alpha_postgres_e2e.py`, `test_chat_sources.py` |
| `SRC-02` | Ручная сверка 20 цитат PDF и DOCX с оригиналами (`qwen3.5:4b-q4_K_M`) | `FAIL` | `6/20` в статусе `answered` (`2/10` PDF, `4/10` DOCX), но по ответу и координатам точны **`5/20`** (`PDF-05` указал `стр. 1` вместо `стр. 2`; см. `DEF-01`) |
| `PRV-01..05` | UI-предпросмотр PDF/DOCX, подсветка цитат, 500-страничный PDF | `NOT RUN` | Браузерные/UI-сценарии не входят в backend-приёмку |
| `PRV-06..08` | Предпросмотр по `run_id`, `superseded`, `preview_run_expired`, `Range` (`206`/`416`) | `PASS` | `test_alpha_postgres_e2e.py`, `test_qa_alpha_beta_gaps.py` |
| `CHAT-01` | UI: два чата и сохранение истории после перезагрузки страницы | `NOT RUN` | UI-сценарий в браузере не запускался |
| `CHAT-02..16` | Идемпотентность, `chat_busy`, сбой LLM, изоляция истории, скрытие удалённых документов, гонки | `PASS` | `test_a5_chats_scope.py`, `test_alpha_postgres_e2e.py`, `test_alpha_workspace_security.py` |
| `RAG-01..04` | Офлайн-метрики качества §6, перефразированные, конфликтующие документы | `NOT RUN` | Полный офлайн-бенчмарк качества §6 не запускался |
| `RAG-05..09` | Ограничение `scope` (`documents`/`folders`), `scope_empty`, `scope_invalid`, `document_not_ready` | `PASS` | `test_alpha_generation.py`, `test_alpha_postgres_e2e.py` |
| `RAG-10..13` | Смена моделей эмбеддингов, prompt injection, утечка документов, экранирование HTML | `PASS` | `test_alpha_generation.py`, `test_alpha_postgres_e2e.py`, `MVP1-INJ` (`RAG-13` в UI — `NOT RUN`) |
| `RAG-14` | Изоляция поиска между двумя пространствами с похожими документами | `PASS` | `test_a5_chats_scope.py`, `test_alpha_workspace_security.py`, `test_qa_alpha_beta_gaps.py` |
| `RAG-15` | Регрессия MVP 1.0 (§7.2, исторический набор 19/20 сценариев) | `NOT RUN` | В MVP 2.0 прогнаны только 2 контрольные проверки (`MVP1-INSUFF`, `MVP1-INJ`) |
| `RAG-16..18` | Деградация при недоступности embeddings, несогласованный ответ модели, второстепенные источники | `PASS` | `test_alpha_generation.py`, `test_answer_citations.py` |
| `SEC-01..18` | Изоляция UUID (404), `scope_invalid`, RLS (`40_rls.sql`, `60_pool_context.sql`), RBAC, CSRF/Origin, имена файлов, логи | `PASS` | `40_rls.sql`, `60_pool_context.sql`, `test_qa_alpha_beta_gaps.py`, `test_alpha_postgres_e2e.py`, `test_alpha_workspace_security.py` |
| `SEC-19` | После исключения: кэш браузера, старые ссылки на цитаты/оригиналы -> `404`, `Cache-Control: no-store` | `NOT RUN` | На уровне API проверены `no-store` (`test_alpha_http.py`) и `404` (`test_alpha_postgres_e2e.py`), но сквозная проверка кэша браузера не проводилась |
| `SEC-20, SEC-22` | Заголовки, cookie, HSTS, отключение `/docs` и запрет `debug`/`mock` на окружении `stand` | `NOT RUN` | Окружение `stand` не разворачивалось |
| `SEC-21` | `pip-audit`, `npm audit`, `gitleaks` | `FAIL` | `Security QA / pip-audit` выявил 6 CVE в 3 пакетах (`opentelemetry-api`, `dnspython`, `pytest` — `DEF-03`); `gitleaks` — `PASS`; `npm audit` — `NOT RUN` |
| `SEC-23..24` | Отсутствие токенов в логах Caddy/Referer; роли БД (`findocs_app` без доступа к аудиту и `pg_dump`) | `PASS` | `./deploy/stand/check-proxy-errors.sh`, `database/tests/40_rls.sql`, `run_tests.sh` |
| Контракты API (доп.) | OpenAPI `--require-through beta` (`53/54`) и схемы фикстур (`23` фикстуры + `1` проверка манифеста = `24` теста) | `PASS` | `check_openapi_contract.py`, `test_contract_fixtures.py` (`24/24`) |
| `REL-01..04` | `run_tests.sh`, Alembic `upgrade/downgrade`, сбой БД, рестарт очереди, `/api/ready` | `PASS` | `run_tests.sh`, `test_a3_jobs_gc.py`, `test_postgres_transactions.py`, `test_worker_sweep_recovery.py`, `test_alpha_postgres_e2e.py` |
| `REL-05..10` | Нагрузка (20 параллельных вопросов), бэкапы и восстановление с `reapply-deletions` | `NOT RUN` | Нагрузочные и backup/restore сценарии на стенде не запускались |
