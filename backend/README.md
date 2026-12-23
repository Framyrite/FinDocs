# FinDocs Backend

Backend FinDocs предоставляет API для работы с пользователями, рабочими пространствами, документами, чатами и источниками ответов.

Основная версия — MVP 2.0 Alpha/Beta.

## Документация

- [Инструкции для AI-агентов](AGENTS.md)
- [Архитектура и история backend](../docs/context/BACKEND.md)
- [Текущее состояние](../docs/context/STATUS.md)
- [Контекст базы данных](../docs/context/DATABASE.md)
- [Архитектурные решения](../docs/context/DECISIONS.md)
- [API Contracts](../docs/mvp2.0/mvp2.0_contracts.md)
- [OpenAPI](../docs/mvp2.0/openapi.yaml)
- [Security and QA](../docs/mvp2.0/security-qa.md)

## Стек

- Python 3.12.
- FastAPI.
- Pydantic.
- SQLAlchemy 2.
- psycopg 3.
- Alembic.
- PostgreSQL 16.
- Argon2id.
- tokenizers.
- pypdf.
- pdfplumber.
- python-docx.
- httpx.
- Ollama / MockLLM.
- pytest.
- Ruff.

Точные версии определяются requirements.txt и requirements-dev.txt.

## Архитектура

Backend развивается как модульный монолит.

Основные компоненты:

- HTTP API.
- Прикладные сервисы.
- Репозитории PostgreSQL.
- UnitOfWork.
- BlobStorage.
- Worker.
- Document processing.
- Retrieval.
- LLMAdapter.
- Формирование и проверка источников.

API и worker запускаются отдельными процессами.

PostgreSQL используется для транзакционного хранения данных и очереди фоновых задач.

BlobStorage хранит оригиналы документов и файловые результаты обработки.

## Структура

| Путь | Назначение |
|---|---|
| app/ | Основной Python-пакет |
| app/api/ | HTTP endpoints |
| app/services/ | Прикладные сервисы |
| app/repositories/ | Репозитории и хранение |
| app/processing/ | Обработка документов |
| app/retrieval/ | Поиск по документам |
| app/chat/ | Формирование контекста и источников |
| app/llm/ | Адаптеры языковых моделей |
| app/worker.py | Фоновый worker |
| app/alpha_pg.py | PostgreSQL-приложение MVP 2.0 |
| app/alpha_dev.py | In-memory dev/test приложение |
| app/main.py | Историческая точка входа MVP 1.0 |
| alembic/ | Миграции |
| tests/ | Backend-тесты |

Точное расположение модулей определяется актуальным кодом.

## Установка

Рекомендуемый вариант — общий скрипт установки из корня репозитория.

macOS / Linux:

```bash
./scripts/setup.sh
```

Windows PowerShell:

```powershell
.\scripts\setup.ps1
```

Скрипты создают корневую .venv, устанавливают зависимости и скачивают закреплённый токенизатор.

Активация окружения из корня:

```bash
source .venv/bin/activate
```

Windows:

```powershell
.\.venv\Scripts\Activate.ps1
```

Ручная установка Python-зависимостей из корня:

```bash
python -m pip install -r backend/requirements-dev.txt
python -m pip check
```

Для обработки документов необходим закреплённый tokenizer.json:

models/multilingual-e5-small/tokenizer.json

Используйте скрипт установки для загрузки и проверки SHA-256.

Токенизатор не является реализованным embeddings pipeline.

## Конфигурация

Основной локальный файл:

backend/.env

Пример:

backend/.env.example

Приоритет настроек приложения:

1. Переменные окружения.
2. Локальный .env.
3. Значения по умолчанию.

Alembic отдельно читает FINDOCS_DATABASE_URL из окружения процесса.

Не храните реальные секреты в Git.

### Основные настройки MVP 2.0

| Переменная | Назначение |
|---|---|
| FINDOCS_ENV | dev, test или stand |
| FINDOCS_AUTH_MODE | Режим аутентификации |
| FINDOCS_REGISTRATION_MODE | Открытая или закрытая регистрация |
| FINDOCS_DATABASE_URL | Подключение API или мигратора |
| FINDOCS_WORKER_DATABASE_URL | Подключение worker |
| FINDOCS_CURSOR_SECRET | Секрет курсоров |
| FINDOCS_BLOB_DIR | Каталог файлового хранилища |
| FINDOCS_ALLOWED_ORIGINS | Разрешённые Origin |
| FINDOCS_TRUSTED_PROXIES | Доверенные прокси |
| FINDOCS_PASSWORD_BLOCKLIST | Локальный список слабых паролей |
| FINDOCS_MIN_FREE_DISK_GB | Минимальное свободное место |
| FINDOCS_LLM_PROVIDER | mock или ollama |
| FINDOCS_OLLAMA_BASE_URL | Адрес Ollama |
| FINDOCS_LLM_MODEL | Тег языковой модели |

Полный набор настроек и допустимые значения проверяйте в коде конфигурации.

### Пример локального окружения

Пример для PostgreSQL API и frontend через HTTPS:

```dotenv
FINDOCS_ENV=dev
FINDOCS_AUTH_MODE=accounts
FINDOCS_REGISTRATION_MODE=open
FINDOCS_DEBUG=false

FINDOCS_DATABASE_URL=postgresql+psycopg://findocs_app:APP_PASSWORD@127.0.0.1:5432/findocs
FINDOCS_WORKER_DATABASE_URL=postgresql+psycopg://findocs_worker:WORKER_PASSWORD@127.0.0.1:5432/findocs

FINDOCS_CURSOR_SECRET=REPLACE_WITH_RANDOM_SECRET
FINDOCS_BLOB_DIR=./blobs

FINDOCS_ALLOWED_ORIGINS=["https://localhost:5173"]
FINDOCS_TRUSTED_PROXIES=["127.0.0.1/32"]

FINDOCS_LLM_PROVIDER=mock
FINDOCS_OLLAMA_BASE_URL=http://127.0.0.1:11434
FINDOCS_LLM_MODEL=qwen3.5:4b-q4_K_M
```

Замените APP_PASSWORD, WORKER_PASSWORD и секрет курсоров реальными локальными значениями.

При наличии специальных символов в паролях используйте корректное URL-кодирование DSN.

API и worker должны использовать один каталог BlobStorage.

Для генерации случайного секрета:

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

## PostgreSQL

Из корня репозитория:

```bash
docker compose up -d db
docker compose ps
```

Корневой Docker Compose запускает только PostgreSQL.

При первой инициализации тома выполняется database/00_bootstrap.sql.

Bootstrap создаёт необходимые роли, схему и расширения.

Пароли прикладных ролей необходимо настроить отдельно.

### Роли

| Роль | Назначение |
|---|---|
| findocs_owner | Владелец объектов схемы |
| findocs_migrator | Миграции |
| findocs_app | API |
| findocs_worker | Фоновые задачи |
| findocs_backup | Резервное копирование |

API не должен работать под superuser, owner или worker.

Для локальной настройки паролей откройте psql от администратора PostgreSQL.

При стандартной конфигурации:

```bash
docker compose exec db psql -U postgres -d findocs
```

В интерактивном psql:

```text
\password findocs_app
\password findocs_worker
\password findocs_migrator
\q
```

При изменённой конфигурации используйте соответствующего администратора и имя БД.

Подробности: [Database README](../database/README.md).

## Миграции

Миграции выполняются под findocs_migrator.

Из каталога backend с активной .venv:

```bash
FINDOCS_DATABASE_URL='postgresql+psycopg://findocs_migrator:MIGRATOR_PASSWORD@127.0.0.1:5432/findocs' \
  python -m alembic upgrade head
```

Замените MIGRATOR_PASSWORD реальным локальным паролем.

Для Windows PowerShell:

```powershell
$env:FINDOCS_DATABASE_URL = "postgresql+psycopg://findocs_migrator:MIGRATOR_PASSWORD@127.0.0.1:5432/findocs"

python -m alembic upgrade head

Remove-Item Env:FINDOCS_DATABASE_URL
```

Не оставляйте DSN мигратора в окружении API.

Для проверки текущей ревизии используйте alembic current с подключением мигратора.

Для проверки ожидаемой ревизии:

```bash
python -m alembic heads
```

Последняя известная ревизия на 19.12.2026:

0016_recovery_replay

Актуальное состояние определяется историей Alembic.

Ревизия 0013 применяет SQL-эталон 0004_embeddings и расширяет его реестром Gamma.

### Интеграция A8 с M13

[Контракты](app/domain/embeddings.py) доступны через `uow.embeddings`.
В коротком сервисном UoW получите `profiles()`, версию документа и активный run.
Закройте UoW до инференса. В новом UoW вызовите `publish_run` с `PublishGuard`
и матрицей `embeddings[model_id][i]` в порядке чанков. При `RegistryChanged`
откатите UoW, перечитайте профили и рассчитайте недостающие векторы.
Для `embed_backfill` разделяйте `missing_chunks` и `write_backfill` так же.
Поиск `fts` и `vector` выполняйте в новом пользовательском UoW с закреплённым
в T1 scope. Права и доступность всех пар проверяются в запросе поиска.
При `context_changed` не подставляйте текущую версию вместо закреплённой.

До подключения M13 оставьте реестр пустым. Для каждого файла
`tests/test_a8_*.py` с `FINDOCS_A8_DISPOSABLE=1` используйте отдельную
одноразовую БД. Тесты меняют глобальный реестр моделей.

### Интеграция A9 и мониторинга

Используйте `UnitOfWorkFactory.begin_service()` с подключением `findocs_worker`.
Один вызов `uow.monitoring.queue_stats()` возвращает три показателя. В `depth`
входят отложенные задачи. Возраст учитывает только наступившие сроки.
В `failed_by_code` попадают окончательные ошибки, неизвестные коды объединены в `unknown`.

[Операции восстановления](app/domain/recovery.py) доступны через `uow.recovery`.
Изменения журнала и replay требуют явного `uow.commit()`. Пауза работает
на отдельных соединениях и фиксируется независимо от вызывающего UoW.

1. Вызовите `pause_gc(owner, 21600)`, продлевайте через `renew` до истечения срока.
   Внутри `hold_snapshot(pause)` передайте `exported_id` в
   `pg_dump -Fc --snapshot` с ролью `findocs_backup`. Дождитесь завершения дампа.
   Сохраните `source_id`, `db_snapshot` и `db_snapshot_at` в manifest.
   Снимайте копию blobs при действующей паузе. Прежде чем публиковать manifest,
   проверьте контрольные суммы и аренду. В `finally` вызовите `release(pause)`.
   При потере аренды комплект нельзя публиковать.
2. Слушайте `LISTEN findocs_deletions`. Дополнительно раз в минуту выбирайте
   `list_unexported()` без ограничения по минимальному ID. Запишите события
   через [event_to_json](app/repositories/recovery_journal.py) по возрастанию
   ID, UTF-8 и LF после каждой строки. После долговечной записи сверяйте SHA-256
   фактических байтов с `event_batch_sha256`. Передавайте `mark_exported(ids, receipt_sha256)`
   только проверенный хеш. Старый вызов без подтверждения больше не поддерживается.
3. Для контрольной точки откройте новый снимок после выгрузки. Пока он открыт,
   передайте в `verify_export(snapshot, inventory)` хеши всех сохранённых событий
   текущего поколения, включая уже подтверждённые. Хеш записи — `event_sha256`
   без LF. Сохраняйте перечень и Checkpoint вне БД в доверенном хранилище.
   Проверьте конфликты повторных ID до построения словаря. Требуются свободные
   соединения для UoW, держателя снимка и проверяющей транзакции.
4. На закрытом стенде проверьте manifest, восстановите БД и файлы.
   Передайте в `replay(db_snapshot, checkpoint, events)` снимок из manifest,
   доверенную более позднюю контрольную точку и **весь её перечень** событий,
   прочитанный через `event_from_json`. Фильтрацию видимости выполняет PostgreSQL.
   Подтвердите транзакцию. Повтор тем же набором должен вернуть 0.
   Неоднозначные события без txid требуют ручной проверки. Непроверенный хвост
   после checkpoint остаётся окном возможных потерь. При доступном источнике
   довыгрузите остаток и переснимите checkpoint перед восстановлением.
5. Сверьте каждый результат `storage_refs()` с фактическим файлом по размеру и SHA-256.
   Не удаляйте лишние файлы при проверке. При ошибках оставьте сервис закрытым.
   После успешного replay и сверки вызовите `rotate_source()` и зафиксируйте новое
   поколение до запуска записи. Проверьте оставшуюся паузу GC из дампа.

Внешнее хранилище журнала, restic, публикация manifest и проверка байтов файлов
относятся к инструментам резервного копирования. Для тестов смены поколения
используйте `FINDOCS_A9_DISPOSABLE=1` только на отдельной тестовой БД.

### Обновление существующей БД

Перед значимыми миграциями:

- Остановите несовместимые процессы приложения.
- Проверьте текущую ревизию.
- Подготовьте резервную копию.
- Проверьте миграцию на тестовой копии.
- Выполните upgrade.
- Проверьте целостность данных и готовность API.

Ревизия 0010_beta_alpha_merge объединяет исторические ветки Alpha и Beta.

Не переписывайте историю применённых миграций.

Не используйте downgrade на рабочих данных без проверки последствий.

Для исторического возврата именно к Beta 0009_deleted_memberships предусмотрен отдельный порядок отката обеих веток:

```bash
alembic downgrade 0009_deleted_memberships
alembic downgrade '0005_alpha_retention@-1'
alembic current
```

Этот сценарий допустим только после проверки на копии базы и подготовки восстановления.

## Запуск API

Из каталога backend с активной .venv и настроенным .env:

```bash
python -m uvicorn app.alpha_pg:create_postgres_app \
  --factory \
  --host 127.0.0.1 \
  --port 8000 \
  --workers 1 \
  --no-proxy-headers \
  --no-access-log
```

Windows PowerShell:

```powershell
python -m uvicorn app.alpha_pg:create_postgres_app --factory --host 127.0.0.1 --port 8000 --workers 1 --no-proxy-headers --no-access-log
```

Основной API:

/api/v1

Проверка готовности:

http://127.0.0.1:8000/api/ready

При работе через frontend используйте HTTPS-прокси.

## Запуск worker

В отдельном терминале из backend:

```bash
python -m app.worker
```

Worker должен использовать:

- FINDOCS_WORKER_DATABASE_URL.
- Тот же BlobStorage, что и API.
- Совместимую версию кода.
- Доступный токенизатор.

Для стенда используется Linux-контейнер.

Поддержка локального Windows storage/worker развивалась в PR #32.

Linux остаётся предпочтительным окружением для воспроизведения ограничений ресурсов парсера.

Готовность API не гарантирует, что worker работает.

## Ollama

Для реальной генерации необходимо установить Ollama и загрузить выбранную модель.

Пример модели, использованной в QA:

```bash
ollama pull qwen3.5:4b-q4_K_M
ollama list
```

Настройки:

```dotenv
FINDOCS_LLM_PROVIDER=ollama
FINDOCS_OLLAMA_BASE_URL=http://127.0.0.1:11434
FINDOCS_LLM_MODEL=qwen3.5:4b-q4_K_M
```

Для детерминированной разработки без Ollama:

```dotenv
FINDOCS_LLM_PROVIDER=mock
```

MockLLM не заменяет проверку качества реальной модели.

Тексты документов и вопросы передаются настроенному серверу Ollama. Не подключайте внешний сервер без согласования требований приватности.

## Восстановление пароля

Административная команда из backend:

```bash
python -m app.alpha_pg reset-password --email user@example.test
```

Используется подключение worker.

Recovery code вводится интерактивно.

Не передавайте код через аргументы, переменные окружения, файлы или логи.

Команда должна выполняться из учётной записи конкретного оператора для корректной атрибуции аудита.

Подробные требования определяются ADR-024.

## Обработка документов

Поддерживаются:

- TXT.
- PDF с текстовым слоем.
- DOCX.

Обработка выполняется worker.

Основной жизненный цикл:

1. Валидация и загрузка.
2. Резервирование BlobStorage.
3. Создание документа и фоновой задачи.
4. Извлечение текста.
5. Формирование блоков и чанков.
6. Публикация processing run.
7. Доступность документа для поиска.

Парсинг выполняется в отдельном процессе.

Ограничения ресурсов дочернего процесса не являются полноценной песочницей безопасности.

OCR не реализован.

## Retrieval и генерация

Текущий алгоритм — lexical retrieval.

Основная последовательность:

1. Проверка пользователя и workspace.
2. Проверка разрешённого scope.
3. Получение допустимых чанков.
4. Ранжирование.
5. Формирование контекста.
6. Вызов LLM.
7. Проверка и формирование источников.
8. Сохранение результата.

Чаты используют T1/T2 и идемпотентность.

При недостатке информации возможен отказ до вызова LLM.

Embeddings, FTS и hybrid retrieval относятся к Gamma.

## Предпросмотр

Backend Beta поддерживает API предпросмотра, скачивание оригинала и работу с версиями обработки.

Источники должны ссылаться на соответствующий processing run.

Нельзя заменять историческую цитату текстом другой версии документа.

Точные параметры endpoints определяются OpenAPI.

## Командный стенд

Командный HTTPS-стенд использует:

- PostgreSQL.
- Миграции.
- API.
- Worker.
- Ollama.
- Caddy.
- Отдельные Docker volumes.

Конфигурация:

[compose.stand.yml](../compose.stand.yml)

Основная инструкция:

[Командный стенд FinDocs](../deploy/stand/README.md)

В ней описаны:

- Подготовка локальных секретов.
- Настройка password blocklist.
- Загрузка модели Ollama.
- Запуск контейнеров.
- Проверка миграций.
- Настройка доверия сертификату Caddy.
- Создание тестовых аккаунтов.
- Smoke-тесты.
- Диагностика и перезапуск.

Адрес по умолчанию:

https://findocs.localhost:8443

Стенд использует закрытую регистрацию.

Секреты и пользовательские данные
не должны попадать в Git.

Открытие публичного доступа требует
отдельного согласования и проверки безопасности.

Инструкции развёртывания поддерживаются
в deploy/stand/README.md.

## Тестирование

Все Python-команды выполняются из backend с активной корневой .venv.

### Общая регрессия

```bash
FINDOCS_LLM_PROVIDER=mock PYTHONPATH=.. python -m pytest tests/ ../tests/ -q
```

PowerShell:

```powershell
$env:FINDOCS_LLM_PROVIDER = "mock"
$env:PYTHONPATH = ".."
python -m pytest tests/ ../tests/ -q
```

### PostgreSQL E2E

```bash
PYTHONPATH=.. python -m pytest tests/test_alpha_postgres_e2e.py -q
```

Для выполнения PostgreSQL-тестов необходима отдельная тестовая БД с соответствующими ролями и настройками.

Для тестов, где worker забирает задачи из общей очереди, используйте
`@pytest.mark.usefixtures("isolated_worker_queue")`. В модульной фикстуре
оберните создание и обработку задач в `with isolate_existing_jobs(engine):`
с движком worker. Блокируются только задачи, существовавшие при входе.
Запускайте тесты последовательно или выделяйте отдельную БД каждому
параллельному процессу. Не подключайте к ней фоновый worker.

При заданном `FINDOCS_TEST_APP_DATABASE_URL` фикстура `release_test_accounts`
после каждого модуля освобождает места в лимите регистрации через
`PgUserRepository.soft_delete`. Создавайте пользователей через
`create_with_personal_workspace`, чтобы фикстура учла их ID. Если тест
вставляет пользователя напрямую через SQL, откатывайте транзакцию.
Записи со статусом `deleted` и связанные данные остаются в тестовой БД.
Фикстура не освобождает места, занятые до запуска или после аварийного
завершения процесса pytest без выполнения teardown.

Используйте актуальный backend workflow как источник конфигурации тестового окружения.

Не используйте рабочую БД.

Пропущенные PostgreSQL-тесты не считаются успешно выполненными.

### Статические проверки

```bash
python -m ruff check . ../tests/
python -m ruff format --check . ../tests/
python -m pip check
```

### SQL-проверки

Из корня:

```bash
./database/run_tests.sh --docker
```

## In-memory режим

Для отдельных dev/test сценариев сохраняется:

```bash
FINDOCS_ENV=dev FINDOCS_AUTH_MODE=accounts \
  python -m uvicorn app.alpha_dev:app \
  --host 127.0.0.1 \
  --port 8000 \
  --workers 1 \
  --no-proxy-headers \
  --no-access-log
```

Тест:

```bash
PYTHONPATH=.. python -m pytest tests/test_alpha_memory_e2e.py -q
```

Этот режим не является постоянным хранилищем.

Перезапуск удаляет in-memory состояние.

Проверка /api/ready может возвращать 503 из-за отсутствия PostgreSQL и постоянного хранилища.

## Legacy MVP 1.0

Историческая файловая реализация сохраняется для совместимости до согласованного удаления legacy.

Точка входа:

app.main:app

Исторические endpoints:

- /documents
- /chat/ask

Не используйте их для новой функциональности MVP 2.0.

История разработки:

[BACKEND.md](../docs/context/BACKEND.md)

## Безопасность

- Проверяйте права доступа на сервере.
- Не полагайтесь только на RLS.
- Не расширяйте scope автоматически.
- Не передавайте секреты в логи.
- Не записывайте содержимое пользовательских документов в обычные логи.
- Не удерживайте длительные транзакции во время вызова LLM.
- Проверяйте fencing фоновых задач.
- Сохраняйте точность цитат и координат.
- Не отключайте проверки ради успешного CI.

## Известные ограничения

- Векторный поиск и embeddings pipeline не завершены.
- OCR отсутствует.
- Качество retrieval зависит от структуры извлечённого текста.
- Корректная цитата не гарантирует правильность всего ответа LLM.
- Полноценная публичная эксплуатация не подтверждена.

Актуальные дефекты и результаты проверок:

- [STATUS](../docs/context/STATUS.md)
- [QA](../docs/context/QA.md)
