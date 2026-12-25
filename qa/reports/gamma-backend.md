# Backend Gamma · передача на ревью 26.12.2026

Повторная проверка перед PR на `b919e7f` — 549 passed, 134 skipped, Ruff без замечаний. Восстановление с проверкой порчи файла заняло 2,52 с. Schemathesis повторно подтвердил 105 ответов по 53 операциям. Добавлен [прогон с отдельным worker и реальным E5-small](gamma-performance-baseline.md). После #36 ветка main обновилась до `a543143`, изменился только frontend/package-lock.json. F4 вошёл в #34, отдельного подтверждения отсутствия legacy-потребителей от Анны пока нет.

Локальная ветка `feat/mvp2-gamma-rag` от [main после PR #36](https://github.com/Framyrite/FinDocs/commit/64c704fc5789d1740befd6badb7b7225f422f942). Схема 0016_recovery_replay. [Контракты Gamma](../../docs/mvp2.0/gamma-contracts.md), OpenAPI, миграции, роли и release gate Beta не изменялись. В репозитории чата добавлено только чтение существующего поля meta. Старые запросы и миграции A8/A9 остаются в зоне владельца БД.

| Изменение | Результат |
|---|---|
| `2def824` | [Локальный прототип и замер E5-small](embedding-models-research.md) |
| `ee15053` | [JSON-логи, метрики, замеры на 50 и 500 документах](gamma-performance-baseline.md) |
| `33510e9` | Подключение M13 к worker и чату, диагностика, ограничение генераций, проверки CI. Сюда входят проверки флага восстановления в API и worker |
| `e155db2` | Общий admin CLI для профилей и A9, [восстановление](gamma-backup-restore.md), [инструкция](../../deploy/backup/README.md) |

Коммиты составляют одну последовательность. Для проверки всей функциональности нужен её конец. Рекомендуемые проверяющие — Максим по A8/A9, правам и поведению лимитов, Влад по контрактам и архитектуре. Независимые Q2 и G7 остаются за Артёмом. Перед публикацией meta проверить строгий клиент с Аней.

## Запуск M13

Из backend в окружении Python 3.12. Нужны штатная PostgreSQL БД с pgvector, миграциями head, секретами, токенизатором обработки и общим томом blobs. Для реального режима и на API, и на worker установите `python -m pip install -r requirements.txt -r requirements-embeddings.txt`. Базовый образ stand не содержит torch и весов, для запуска в нём понадобится отдельная сборка с этими зависимостями и read-only mount каталога моделей. Стандартный запуск lexical сохранён.

1. Подготовьте [локальный снимок](../../experiments/embeddings/README.md) по пути `/mnt/models/1`, сверьте хеши. Задайте `FINDOCS_EMBEDDING_DIR=/mnt/models`, `FINDOCS_EMBEDDING_PROVIDER=sentence_transformers`, `HF_HUB_OFFLINE=1`. По умолчанию одно вычисление на процесс (`FINDOCS_EMBEDDING_CONCURRENCY`). `mock` доступен только для dev/test и профилей mock.
2. Запустите worker с `FINDOCS_WORKER_DATABASE_URL` под findocs_worker через `python -m app.worker`. Для CLI используйте ту же роль в отдельной оболочке. Выберите свободный ID, здесь 1. В каталоге профиля не должно быть кэшей и ссылок.

```sh
python -m app.admin register --model 1 --name intfloat/multilingual-e5-small --revision 614241f622f53c4eeff9890bdc4f31cfecc418b3
python -m app.admin embed_backfill --model 1
python -m app.admin missing_count --model 1
# После обработки очереди и missing=0
python -m app.admin activate --model 1
```

3. При сбое building доступна команда `python -m app.admin cancel_build --model 1`. Новый профиль требует нового ID. `reindex --model N` вызывает тот же start_build для зарегистрированного кандидата. `python -m app.admin reindex --pipeline-version 1` ставит reprocess активных run по текущему пайплайну. Другие версии не реализованы. Повтор при уже поставленных задачах не создаёт дубли. Предыдущий ready остаётся видимым до публикации. После активации можно включить `FINDOCS_EMBEDDINGS_REQUIRED=true` на worker для запрета публикации при пустом реестре. Сохраняйте файлы retired минимум 24 часа.
4. На API используйте findocs_app, один процесс uvicorn с `--no-access-log`. Задайте `FINDOCS_RETRIEVER=lexical` (по умолчанию), `fts`, `vector` или `hybrid`. Ручной откат — сменить настройку на lexical и перезапустить API. В гибриде ветви получают минимум 30 кандидатов, RRF с константой 60, приоритет положительных попаданий, совпадение разрешается по chunk_id. Диагностика исключает соседей. Ошибка доступности или таймаут адаптера, превышение длины в hybrid дают FTS в том же scope и degraded=true. У vector нет подмены. Ошибки SQL и неверный выход модели не считаются допустимой деградацией. partial отключён.
5. Только в dev/test c accounts и `FINDOCS_SEARCH_DIAGNOSTICS=true` вызывайте `POST /api/v1/workspaces/{workspace_id}/search` с действующей сессией, Origin и CSRF. Пример тела

```json
{"query":"Какой срок возврата книги?","scope":{"type":"workspace"},"retriever":"hybrid","top_k":10}
```

Диагностика доступна editor и owner, включая архивные пространства. Режимы используют зафиксированные пары документа и run. В публичной meta видны лишь retriever и degraded. Переигрывание и история возвращают сохранённые значения, скрытые ответы их не содержат. Действующий `FINDOCS_LLM_MAX_CONCURRENCY` ограничивает глобальное исполнение и одновременно ожидающие или исполняемые генерации одного пользователя в процессе. Превышение даёт 429 с Retry-After. Проверки повтора и занятости чата выполняются раньше.

## Проверки автора

Из backend после подготовки зависимостей и токенизатора по workflow

```sh
python -m pip check
python -m ruff check . ../tests ../experiments
python -m ruff format --check . ../tests ../experiments
PYTHONPATH=.. python -m pytest tests/ ../tests/ ../experiments/ -q
# Каждая следующая команда на отдельной чистой мигрированной БД с тестовыми URL app и worker
FINDOCS_M13_DISPOSABLE=1 python -m pytest -q tests/test_m13_postgres.py
FINDOCS_M13_DISPOSABLE=1 FINDOCS_M13_MODEL_ROOT=/mnt/models HF_HUB_OFFLINE=1 python -m pytest -q tests/test_m13_postgres.py
```

- Ruff и pip check прошли. Основной набор 546 passed, 134 skipped. Тяжёлые сценарии проверялись отдельно, наборы могут пересекаться.
- PostgreSQL 18.6, pgvector 0.8.2, 109 проверок регрессии Alpha/Beta и репозиториев и 35 проверок A8/A9. M13 с mock и с E5-small прошёл по одному полному сценарию с backfill, активацией, TXT/PDF/DOCX, похожим документом второго пространства, всеми режимами поиска, таймаутом, неверным вектором, повтором, цитатой и скрытием. В отдельной пробе CLI missing=0, первая переиндексация поставила 4 задачи, вторая пропустила все 4.
- Проверка обязательных операций и oasdiff 1.11.7 прошли для 53 операций по умолчанию и 54 с флагом диагностики. Schemathesis по Beta — 53 операции, 105/105 по схеме и статусу. Это локальные проверки, не результаты GitHub Actions. Проверки нагрузочного скрипта и фикстур добавлены в CI, настоящий инференс туда не включён.
- Пара backup/restore проверена локально. Для original_missing доступно обнаружение и блокировка, нужен метод A9 для перевода готового документа в error. Подробности и ограничения в отдельных отчётах выше.

## M14 и M15

В базе `64c704f` нет независимого набора Q2 и зафиксированного split. После получения набора от Артёма сначала снять lexical, с Максимом согласовать пороги, до первого hybrid зафиксировать разбиение 40/60. Контрольную часть не использовать для настройки. Модель и окончательный retriever не выбраны. Синтетические данные исследования не служат контрольным набором.

Инвентаризация M15 на том же SHA

| Место | Что проверить перед отключением |
|---|---|
| `frontend/src/api/client.ts`, клиенты документов и чатов | Основные запросы идут через v1. Нужны проверка строгого клиента с meta и подтверждение Ани об отсутствии legacy-потребителей |
| `scripts/setup.sh:56`, `qa/demo/demo_runbook.md:6` | Остались прямые инструкции запуска app.main:app |
| `backend/app/main.py`, `documents/repository.py`, `legacy_init.py`, `legacy.py` | Локальный runtime использует LocalFileDocumentRepository. Проверка режима БД из legacy.py нужна API и worker |
| `tests/test_smoke.py`, `tests/test_api_documents.py`, `backend/tests/test_documents_api.py`, `test_chat_api.py`, `test_document_repository.py` и связанные регрессии | Прямые пользователи старого приложения и файлового хранилища. Разделить исторические и действующие проверки перед удалением |
| README, compose.stand.yml, deploy/stand | Основной stand запускает app.alpha_pg, worker и миграции. Сохранить общие парсеры, логику цитат, health и ready. Отдельно проверить резервный сценарий demo |

Legacy не удалялся. Повторить поиск по `app.main`, `LocalFileDocumentRepository`, `legacy_init`, `legacy_single_user` и старым URL после F4. Не переносить данные MVP 1.0.
