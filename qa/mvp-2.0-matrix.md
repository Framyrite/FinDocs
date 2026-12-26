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
| `SRC-02` | Цитаты и координаты PDF/DOCX на живой `qwen3.5:4b-q4_K_M` (20 вопросов) | `PASS` (после PR #37) | Повторный прогон через HTTP API (`a543143`): `15/20` (`PDF 10/10`, `DOCX 5/10`), `PDF-05` — стр. 2 (`s=1`); отказы `DOCX-12, 13, 15, 17, 19` соответствуют более строгим формулировкам вопросов относительно текста документа |
| `PRV-01..05` | UI-предпросмотр PDF/DOCX, подсветка цитат, 500-страничный PDF | `NOT RUN` | Браузерные/UI-сценарии не входят в backend-приёмку |
| `PRV-06..08` | Предпросмотр по `run_id`, `superseded`, `preview_run_expired`, `Range` (`206`/`416`) | `PASS` | `test_alpha_postgres_e2e.py`, `test_qa_alpha_beta_gaps.py` |
| `CHAT-01` | UI: два чата и сохранение истории после перезагрузки страницы | `NOT RUN` | UI-сценарий в браузере не запускался |
| `CHAT-02..16` | Идемпотентность, `chat_busy`, сбой LLM, изоляция истории, скрытие удалённых документов, гонки | `PASS` | `test_a5_chats_scope.py`, `test_alpha_postgres_e2e.py`, `test_alpha_workspace_security.py` |
| `RAG-01..04` | Офлайн-метрики качества §6, перефразированные, конфликтующие документы | `NOT RUN` | Полный офлайн-бенчмарк качества §6 не запускался |
| `RAG-05..09` | Ограничение `scope` (`documents`/`folders`), `scope_empty`, `scope_invalid`, `document_not_ready` | `PASS` | `test_alpha_generation.py`, `test_alpha_postgres_e2e.py` |
| `RAG-10..12` | Смена моделей эмбеддингов, prompt injection, утечка документов | `PASS` | `test_alpha_generation.py`, `test_alpha_postgres_e2e.py`, `MVP1-INJ` (`RAG-15` HTTP API) |
| `RAG-13` | HTML/Markdown escaping и защита от инъекций в UI чата | PASS | Ручная проверка в браузере (`http://127.0.0.1:5173/`): `<script>`, `<img onerror>`, `[ссылка](https://example.com)` показаны как plain text; `pdf_text_injection.txt` → «Недостаточно информации.» |
| `RAG-14` | Изоляция поиска между двумя пространствами с похожими документами | `PASS` | `test_a5_chats_scope.py`, `test_alpha_workspace_security.py`, `test_qa_alpha_beta_gaps.py` |
| `RAG-15` | Регрессия MVP 1.0 (§7.2, исторический набор 20 сценариев) | `PARTIAL` | Локальные 7/7 сценариев из репо (`M01`, `M02`, `M03`, `M07`, `M11`, `SCOPE-ISO`, `MVP1-INJ`) — `PASS` через HTTP API; оставшиеся сценарии из внешней Google Таблицы — `NOT RUN` |
| `RAG-16..18` | Деградация при недоступности embeddings, несогласованный ответ модели, второстепенные источники | `PASS` | `test_alpha_generation.py`, `test_answer_citations.py` |
| `SEC-01..18` | Изоляция UUID (404), `scope_invalid`, RLS (`40_rls.sql`, `60_pool_context.sql`), RBAC, CSRF/Origin, имена файлов, логи | `PASS` | `40_rls.sql`, `60_pool_context.sql`, `test_qa_alpha_beta_gaps.py`, `test_alpha_postgres_e2e.py`, `test_alpha_workspace_security.py` |
| `SEC-19` | Кэш и отзыв доступа в браузере (2 пользователя) | PASS | Два окна (владелец + инкогнито читатель): чаты владельца скрыты от читателя; `GET /api/v1/workspaces/<id>` содержит `Cache-Control: no-store` и `Vary: Origin`; после удаления читателя пространство пропало, API вернул `404` |
| `SEC-20, SEC-22` | Заголовки, cookie, HSTS, отключение `/docs` и запрет `debug`/`mock` на окружении `stand` | `NOT RUN` | Окружение `stand` не разворачивалось |
| `SEC-21` | `pip-audit`, `npm audit`, `gitleaks` | `FAIL (1 no-fix)` | `npm audit` — `PASS` (`0 vulnerabilities`); `gitleaks` — `PASS`; `pip-audit` — после `83449fc` осталась 1/7 находок: `pillow 13.0.0` (`CVE-2026-137940`, фикса на PyPI нет, исключение в `qa/security/exceptions.md`) |
| `SEC-23..24` | Отсутствие токенов в логах Caddy/Referer; роли БД (`findocs_app` без доступа к аудиту и `pg_dump`) | `PASS` | `./deploy/stand/check-proxy-errors.sh`, `database/tests/40_rls.sql`, `run_tests.sh` |
| Контракты API (доп.) | OpenAPI `--require-through beta` (`53/54`) и схемы фикстур (`23` фикстуры + `1` проверка манифеста = `24` теста) | `PASS` | `check_openapi_contract.py`, `test_contract_fixtures.py` (`24/24`) |
| `REL-01..04` | `run_tests.sh`, Alembic `upgrade/downgrade`, сбой БД, рестарт очереди, `/api/ready` | `PASS` | `run_tests.sh`, `test_a3_jobs_gc.py`, `test_postgres_transactions.py`, `test_worker_sweep_recovery.py`, `test_alpha_postgres_e2e.py` |
| `REL-05..10` | Нагрузка (20 параллельных вопросов), бэкапы и восстановление с `reapply-deletions` | `NOT RUN` | Нагрузочные и backup/restore сценарии на стенде не запускались |
