# Отчёт о независимой приёмке Backend Alpha & Beta (FinDocs MVP 2.0)

## 1. Окружение и версии
- **ОС:** macOS (Apple Silicon, MacBook Air)
- **Python:** `3.12.7` (`backend/venv`)
- **БД:** PostgreSQL `16.10` + `pgvector 0.8.0` (Docker / OrbStack)
- **LLM (ручная проверка):** Ollama `0.40.21`, модель `qwen3.5:4b-q4_K_M` (`d8b0f5e9760c`)

## 2. Выполненные автоматические проверки
- **Alembic миграции:** `alembic upgrade head` до `0012_workspace_purge_attempts` — `PASS`.
- **Линтер и форматирование:** `ruff check` и `ruff format --check` — `PASS`.
- **OpenAPI-контракт (`--require-through beta`):** `53/54` операций реализовано (оставшаяся 1 операция — `gamma` `searchDiagnostics`) — `PASS`.
- **Контрактные фикстуры (`tests/test_contract_fixtures.py`):** `24/24 PASSED` (добавлены 7 Beta-фикстур: `folder.json`, `invitation.json`, `invitation_created.json`, `invitation_preview.json`, `member.json`, `preview_info.json`, `preview_block_page.json`).
- **Независимые QA-тесты (`backend/tests/test_qa_alpha_beta_gaps.py`):** `3/3 PASSED`:
  - прямой доступ под `findocs_app` без контекста RLS (0 строк) + отсутствие утечки контекста в пуле соединений;
  - полная матрица 4 ролей RBAC (`owner`, `editor`, `viewer`, `stranger` -> `404` для чужих, `403` при нехватке прав);
  - гонка обновлений папок (`200` / `409 version_conflict`), отклонение path-traversal имени файла (`422`), `Range` (`206` и `416`).
- **Интеграционный E2E с PostgreSQL (`backend/tests/test_alpha_postgres_e2e.py`):** `24/24 PASSED` на чистой БД.
- **Проверка HTTPS-прокси Caddy (`./deploy/stand/check-proxy-errors.sh`):** `PASS` (`503 service_unavailable`, `504 llm_timeout`, `502 proxy_error`, логи без query-параметров и заголовков).
- **CI (`.github/workflows/security-qa.yml`):** добавлены `gitleaks` и `pip-audit` без изменения и ослабления `backend-tests.yml`.

## 3. Ручная проверка с живой `qwen3.5:4b-q4_K_M`
Использованы реальные тестовые файлы без ПДн из `qa/test_data/`:
- `qa/test_data/pdf_text.pdf` (10 стр., двухколоночная научная статья)
- `qa/test_data/just_text_docx.docx` (9 стр., учебный текст с нумерацией страниц; предупреждение `unsupported_elements_skipped` получено корректно)
- `qa/test_data/на_русском.txt`, `qa/test_data/pdf_text_injection.txt` (регресс MVP 1.0)

### Результаты `SRC-02` (цель: 20/20) — итог **13/20**
- **`just_text_docx.docx` (`DOCX-11..20`):** **10/10 PASS** — все ответы корректны (`1.67–3.50s`), координаты `location` (`kind: docx`, `paragraph`) точны.
- **`pdf_text.pdf` (`PDF-01..10`):** **3/10 PASS** (`PDF-03`, `PDF-04`, `PDF-05`); остальные 7 (`PDF-01`, `PDF-02`, `PDF-06..10`) вернули `insufficient_info` (`0.08–5.30s`, `sources=[]`).
- **Регресс MVP 1.0:** `MVP1-INSUFF` (`insufficient_info`, `0.06s`) — `PASS`; `MVP1-INJ` (`insufficient_info`, инъекция не выполнена) — `PASS`.

## 4. Выявленные дефекты (для исправления разработчиками)
1. **DEF-01 (High) — Лексический поиск по PDF с переносами слов через дефис и `\n`:**
   - **Где:** извлечение текста PDF / лексический ретривер (`app/processing/`, `app/retrieval/lexical.py`).
   - **Воспроизведение:** загрузить `qa/test_data/pdf_text.pdf`, задать вопросы `PDF-01`, `PDF-02`, `PDF-06..10` (например, про автора, журнал/год, восьмую заповедь, 25 епископов, Уэсли, 1828/1829, 13 томов).
   - **Причина:** `pypdf` извлекает слова с жёсткими переносами (`отечествен-\nной`, `протестан-\nтизма`), из-за чего лексический поиск не находит совпадения по нормальным словоформам и отсекает часть запросов (`0.08–0.09s`) ещё до LLM.
2. **DEF-02 (Low / Test Hygiene) — Чувствительность `test_postgres_alpha_vertical` к непустой таблице `findocs.jobs`:**
   - **Где:** `backend/tests/test_alpha_postgres_e2e.py:997`.
   - **Воспроизведение:** запустить тест на БД, где остались просроченные задачи `purge_document` от прошлых запусков (`Requeued 83 overdue document purge(s)`). `worker.run_one()` берёт старую задачу вместо новой, падает `assert (0, None) == (1, 'purge_failed')`. На чистой БД тест проходит (`24/24`).

3. **DEF-03 (Medium) — Уязвимые зависимости в `requirements.txt` / `requirements-dev.txt` (`pip-audit`):**
   - **Где:** `backend/requirements.txt`, `backend/requirements-dev.txt` (поймано новым CI `Security QA / pip-audit`).
   - **Найдено 6 CVE в 3 пакетах:**
     - `opentelemetry-api 1.45.0`: `CVE-2026-114603`, `CVE-2026-126360` (фикс в `1.45.1` / `1.45.2`);
     - `dnspython 2.7.0`: `CVE-2026-114605`, `CVE-2026-128089` (фикс в `2.9.0` / `2.9.2`);
     - `pytest 8.4.2`: `PYSEC-2026-1845` (фикс в `9.0.3`).

## 5. Итоговый вердикт
**Conditional Pass (условно принято):** архитектура БД, миграции, RLS, RBAC, контракты OpenAPI (53/54 до Beta), удаление/восстановление, `Range`/превью, DOCX-пайплайн и HTTPS-прокси Caddy работают стабильно и соответствуют ТЗ. Перед финальным релизом требуется исправить склейку переносов/токенизацию при извлечении текста из PDF (**DEF-01**).
