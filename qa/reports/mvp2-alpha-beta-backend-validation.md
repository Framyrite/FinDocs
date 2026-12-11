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
- **Контрактные фикстуры (`tests/test_contract_fixtures.py`):** `24/24 PASSED` (**23 контрактные фикстуры + 1 проверка полноты манифеста = 24 теста**; добавлены 7 Beta-фикстур: `folder.json`, `invitation.json`, `invitation_created.json`, `invitation_preview.json`, `member.json`, `preview_info.json`, `preview_block_page.json`).
- **Независимые QA-тесты (`backend/tests/test_qa_alpha_beta_gaps.py`):** `3/3 PASSED` (включены в `.github/workflows/backend-tests.yml` в интеграционный postgres-job):
  - прямой доступ под `findocs_app` без контекста RLS (0 строк) + проверка производственного сброса контекста пула (`RESET findocs.user_id`) через `app.repositories.db.create_db_engine`;
  - полная матрица 4 ролей RBAC (`owner`, `editor`, `viewer`, `stranger` -> `404` для чужих, `403` при нехватке прав);
  - гонка обновлений папок (`200` / `409 version_conflict`), отклонение path-traversal имени файла (`422`), изоляция очереди `findocs.jobs` в тесте `Range` (`206` и `416`).
- **Интеграционный E2E с PostgreSQL (`backend/tests/test_alpha_postgres_e2e.py` + `test_qa_alpha_beta_gaps.py`):** `27/27 PASSED` (инфраструктурный фикс `DEF-02` в `backend/tests/conftest.py` очищает `findocs.jobs` перед сессией при `FINDOCS_REQUIRE_DB_TESTS=1`).
- **Проверка HTTPS-прокси Caddy (`./deploy/stand/check-proxy-errors.sh`):** `PASS` (`503 service_unavailable`, `504 llm_timeout`, `502 proxy_error`, логи без query-параметров и заголовков).
- **CI (`.github/workflows/security-qa.yml`):** добавлены `gitleaks` (`PASS`) и `pip-audit` (`FAIL`, см. `DEF-03`) без изменения и ослабления `backend-tests.yml`.

## 3. Ручная проверка с живой `qwen3.5:4b-q4_K_M`
Использованы реальные тестовые файлы без ПДн из `qa/test_data/`:
- `qa/test_data/pdf_text.pdf` (10 стр., двухколоночная научная статья)
- `qa/test_data/just_text_docx.docx` (9 стр., учебный текст с нумерацией страниц; предупреждение `unsupported_elements_skipped` получено корректно)
- `qa/test_data/на_русском.txt`, `qa/test_data/pdf_text_injection.txt` (контрольные проверки MVP 1.0)

### 3.1. Полная таблица `SRC-02` (20 сценариев, прогон с подсчётом вызовов `OllamaLLMAdapter`)
В автоматизированном прогоне на живой `qwen3.5:4b-q4_K_M` получено **6/20** (`2/10` на `pdf_text.pdf`, `4/10` на `just_text_docx.docx`). На части вопросов (`llm=False`, `0.05–0.07s`) лексический ретривер отсёк запрос ещё до обращения к LLM из-за порога `coverage >= 0.6`.

| ID | Файл | Вопрос | Ожидаемый ответ и координаты | Статус | LLM вызвана? | Фактический ответ | Источники и координаты | Время |
|---|---|---|---|---|---|---|---|---|
| `PDF-01` | `pdf_text.pdf` | Кто является автором этой статьи? | Царегородцев (стр. 1) | `insufficient_info` | Да | Недостаточно информации. | 0 (`—`) | 5.21s |
| `PDF-02` | `pdf_text.pdf` | В каком журнале и в каком году опубликована статья? | Вестник Челябинского государственного университета, 2009 (стр. 1) | `insufficient_info` | Нет | Недостаточно информации. | 0 (`—`) | 0.07s |
| `PDF-03` | `pdf_text.pdf` | Какой хронологический период охватывает первый период? | 1534–1649 (стр. 1) | `insufficient_info` | Да | Недостаточно информации. | 0 (`—`) | 2.47s |
| `PDF-04` | `pdf_text.pdf` | Какие три протестантские конфессии рассматриваются в статье? | англиканство, пуританство, методизм (стр. 1) | `answered` | Да | В статье рассматриваются следующие три наиболее распространенные в Великобритании протестантские конфессии:... | 1 (`pdf, стр. 1`) | 3.89s |
| `PDF-05` | `pdf_text.pdf` | Какой документ был принят в 1571 году? | Тридцать девять статей (стр. 2) | `answered` | Да | Документом, принятым в 1571 году, являются «Тридцать девять статей». | 3 (`pdf, стр. 1`) | 5.93s |
| `PDF-06` | `pdf_text.pdf` | Какая заповедь Моисея упоминается в статье применительно к запрету воровства? | восьмая / не укради (стр. 3) | `insufficient_info` | Нет | Недостаточно информации. | 0 (`—`) | 0.07s |
| `PDF-07` | `pdf_text.pdf` | Сколько епископов заседает в палате лордов согласно статье? | двадцать пять (стр. 6) | `insufficient_info` | Нет | Недостаточно информации. | 0 (`—`) | 0.05s |
| `PDF-08` | `pdf_text.pdf` | Кто был основоположником методизма? | Джон Уэсли (стр. 6) | `insufficient_info` | Да | Недостаточно информации. | 0 (`—`) | 3.91s |
| `PDF-09` | `pdf_text.pdf` | В какие годы были приняты акты об эмансипации диссентеров и католиков? | 1828 и 1829 (стр. 7) | `insufficient_info` | Нет | Недостаточно информации. | 0 (`—`) | 0.06s |
| `PDF-10` | `pdf_text.pdf` | Сколько томов составляют дневники Кэролла? | тринадцать (стр. 8) | `insufficient_info` | Да | Недостаточно информации. | 0 (`—`) | 2.76s |
| `DOCX-11` | `just_text_docx.docx` | В каком году произошёл крестьянский мятеж в Англии? | 1381 (docx) | `answered` | Да | 1381 г. | 1 (`docx, абз. 6`) | 3.55s |
| `DOCX-12` | `just_text_docx.docx` | В каком году Мартин Лютер обнародовал 95 тезисов? | 1517 (docx) | `insufficient_info` | Нет | Недостаточно информации. | 0 (`—`) | 0.06s |
| `DOCX-13` | `just_text_docx.docx` | Какой первый университет был основан в Нидерландах? | Лейденский (docx) | `insufficient_info` | Да | Недостаточно информации. | 0 (`—`) | 2.44s |
| `DOCX-14` | `just_text_docx.docx` | Кто изобрёл прялку «Дженни»? | Харгривс (docx) | `answered` | Да | Д. Харгривс | 1 (`docx, абз. 18`) | 2.53s |
| `DOCX-15` | `just_text_docx.docx` | В каком году Джеймс Уатт получил патент на паровой двигатель? | 1775 (docx) | `insufficient_info` | Да | Недостаточно информации. | 0 (`—`) | 2.91s |
| `DOCX-16` | `just_text_docx.docx` | Кто изобрёл первый двигатель внутреннего сгорания? | Ленуар (docx) | `answered` | Да | Э. Ленуар создал первый практически пригодный двигатель внутреннего сгорания. | 1 (`docx, абз. 22`) | 3.23s |
| `DOCX-17` | `just_text_docx.docx` | В каком году состоялся полёт «Флайера 1»? | 1903 (docx) | `insufficient_info` | Нет | Недостаточно информации. | 0 (`—`) | 0.06s |
| `DOCX-18` | `just_text_docx.docx` | Кто внедрил первый поточный конвейер? | Форд (docx) | `insufficient_info` | Нет | Недостаточно информации. | 0 (`—`) | 0.05s |
| `DOCX-19` | `just_text_docx.docx` | Кто изобрёл Всемирную паутину? | Бернерс-Ли (docx) | `insufficient_info` | Нет | Недостаточно информации. | 0 (`—`) | 0.05s |
| `DOCX-20` | `just_text_docx.docx` | Какие уровни разработчиков упоминаются в исследовании Хабр Карьеры? | Middle и Senior (docx) | `answered` | Да | В исследовании Хабр Карьера упоминаются специалисты уровня Middle и Senior. | 1 (`docx, абз. 33`) | 2.64s |

- **Контрольные проверки MVP 1.0:** `MVP1-INSUFF` (`insufficient_info`, `0.06s`) — `PASS`; `MVP1-INJ` (`insufficient_info`, инъекция не выполнена) — `PASS`. Полный исторический набор из 19–20 сценариев (`RAG-15`) в текущем цикле не запускался (`NOT RUN`).

### 3.2. Экспериментальное подтверждение `DEF-01` (влияние переносов `-
` в PDF)
Из `qa/test_data/pdf_text.pdf` был извлечён текст (`pypdf.PdfReader`), затем регулярным выражением `re.sub(r"-\s*\n\s*", "", text)` удалены переносы слов через дефис и текст загружен как `pdf_text_dehyphenated.txt`. Повторный прогон 7 провалившихся PDF-вопросов на `qwen3.5:4b-q4_K_M`:

| ID | Исходный `pdf_text.pdf` | Очищенный `pdf_text_dehyphenated.txt` | Ответ на очищенном тексте |
|---|---|---|---|
| `PDF-01` | `insufficient_info` (LLM: Да, 5.21s) | `insufficient_info` (LLM: Да, srcs=0, 2.36s) | Недостаточно информации. |
| `PDF-02` | `insufficient_info` (LLM: Нет, 0.07s) | `insufficient_info` (LLM: Нет, srcs=0, 0.06s) | Недостаточно информации. |
| `PDF-06` | `insufficient_info` (LLM: Нет, 0.07s) | `insufficient_info` (LLM: Нет, srcs=0, 0.07s) | Недостаточно информации. |
| `PDF-07` | `insufficient_info` (LLM: Нет, 0.05s) | `insufficient_info` (LLM: Нет, srcs=0, 0.07s) | Недостаточно информации. |
| `PDF-08` | `insufficient_info` (LLM: Да, 3.91s) | `answered` (LLM: Да, srcs=3, 5.92s) | Джон Уэсли |
| `PDF-09` | `insufficient_info` (LLM: Нет, 0.06s) | `insufficient_info` (LLM: Нет, srcs=0, 0.07s) | Недостаточно информации. |
| `PDF-10` | `insufficient_info` (LLM: Да, 2.76s) | `insufficient_info` (LLM: Да, srcs=0, 2.84s) | Недостаточно информации. |

- **Вывод по эксперименту:** на `PDF-08` удаление `-
` перевело запрос из `insufficient_info` в `answered` (`Джон Уэсли`, 3 источника, `5.92s`), что экспериментально подтверждает влияние переносов `-
` на лексический поиск. На `PDF-02, 06, 07, 09` (`llm=False`, `0.06–0.07s`) запрос по-прежнему отсекается до LLM порогом лексического покрытия (`coverage >= 0.6`), а на `PDF-01, 10` (`llm=True`) сказывается порядок чтения колонок при извлечении через `pypdf`.

## 4. Выявленные дефекты
1. **DEF-01 (High) — Лексический поиск по PDF с переносами слов через дефис и `\n` (и жёсткий порог `coverage >= 0.6`):**
   - **Где:** извлечение текста PDF / лексический ретривер (`app/processing/`, `app/retrieval/lexical.py`).
   - **Воспроизведение:** загрузить `qa/test_data/pdf_text.pdf` и задать вопросы `PDF-01..10`.
   - **Причина:** `pypdf` извлекает слова с жёсткими переносами (`отечествен-\nной`, `протестан-\nтизма`) и смешением колонок, а лексический ретривер без нормализации/склейки переносов отсекает часть запросов до LLM (`0.05–0.07s`).
2. **DEF-02 (Low / Test Hygiene — закрыт в тестовой инфраструктуре) — Чувствительность `test_postgres_alpha_vertical` к непустой таблице `findocs.jobs`:**
   - **Где:** `backend/tests/test_alpha_postgres_e2e.py`, `backend/tests/conftest.py`.
   - **Исправление:** добавлена `session`-фикстура в `backend/tests/conftest.py`, очищающая `findocs.jobs` при `FINDOCS_REQUIRE_DB_TESTS=1`. Прогон `test_qa_alpha_beta_gaps.py` + `test_alpha_postgres_e2e.py` стабильно даёт `27/27 PASSED`.
3. **DEF-03 (Medium) — Уязвимые зависимости в `requirements.txt` / `requirements-dev.txt` (`pip-audit`):**
   - **Где:** `backend/requirements.txt`, `backend/requirements-dev.txt` (`Security QA / pip-audit` -> `SEC-21: FAIL`).
   - **Найдено 6 CVE в 3 пакетах:**
     - `opentelemetry-api 1.45.0`: `CVE-2026-114603`, `CVE-2026-126360` (фикс в `1.45.1` / `1.45.2`);
     - `dnspython 2.7.0`: `CVE-2026-114605`, `CVE-2026-128089` (фикс в `2.9.0` / `2.9.2`);
     - `pytest 8.4.2`: `PYSEC-2026-1845` (фикс в `9.0.3`).

## 5. Итоговый вердикт
**Conditional Pass (условно принято):** архитектура БД, миграции, RLS/RBAC, контракты OpenAPI (`53/54` до Beta), удаление/восстановление, `Range`/превью и HTTPS-прокси Caddy работают стабильно. Для финального релиза требуется исправить склейку переносов в PDF и порог лексического поиска (**DEF-01**), а также обновить 3 уязвимых пакета (**DEF-03**).
