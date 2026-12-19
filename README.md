# FinDocs

FinDocs — многопользовательское веб-приложение для работы с документами и получения ответов на вопросы по их содержимому.

Система использует архитектуру RAG: находит релевантные фрагменты документов, передаёт их языковой модели и формирует ответ с проверяемыми источниками.

Основной принцип: при недостатке подтверждённой информации система должна возвращать обоснованный отказ, а не выдумывать сведения.

Проект предназначен для локального использования и закрытого командного тестирования.

## Состояние проекта

FinDocs находится на этапе разработки MVP 2.0.

По состоянию на 19.12.2026:

| Направление | Состояние |
|---|---|
| MVP 1.0 | Завершён |
| Backend и Database Alpha | Интегрированы |
| Backend и Database Beta | Интегрированы |
| Frontend Alpha F1–F4 | Интегрирован |
| Frontend Beta F5–F8 | Интеграция не подтверждена |
| Независимая QA-проверка Alpha/Beta | В процессе |
| Gamma | Запланирован |

Актуальное состояние, открытые дефекты и ближайшие задачи: [STATUS.md](docs/context/STATUS.md).

Интеграция отдельных компонентов не означает завершённую приёмку всего этапа.

## Возможности

### Реализованный backend

- Регистрация и аутентификация пользователей.
- Cookie-сессии, CSRF и восстановление пароля.
- Личные и общие рабочие пространства.
- Участники, приглашения и роли.
- Иерархические папки.
- Загрузка TXT, PDF с текстовым слоем и DOCX.
- Фоновая обработка документов.
- Версионирование результатов обработки.
- Lexical retrieval.
- Генерация ответов через Ollama или MockLLM.
- Приватные чаты и история сообщений.
- Проверяемые цитаты и источники.
- API предпросмотра и скачивания оригиналов.
- Управляемое удаление данных.
- PostgreSQL и Row-Level Security.

### Реализованный frontend Alpha

- Регистрация и вход.
- Восстановление пароля.
- Личная библиотека документов.
- Загрузка и удаление TXT.
- Чаты, история и источники.
- Управление аккаунтом и сессиями.

Frontend Beta развивается отдельно.

### Запланировано

- Завершение frontend Beta.
- Сквозная приёмка Alpha и Beta.
- Embeddings pipeline.
- Эксперименты с FTS, vector и hybrid retrieval.
- Резервное копирование и восстановление.
- Итоговая стабилизация MVP 2.0.

OCR и полноценное распознавание сканов не входят в текущий объём проекта.

## Архитектура

FinDocs развивается как модульный монолит с отдельным worker.

```mermaid
flowchart TD
    U[Пользователь] --> F[React Frontend]
    F --> A[FastAPI Backend]
    A --> P[(PostgreSQL)]
    A --> B[BlobStorage]
    A --> L[Ollama / MockLLM]
    W[Worker] --> P
    W --> B
```

На командном стенде Caddy обеспечивает HTTPS, раздачу frontend и проксирование API.

PostgreSQL хранит метаданные, аккаунты, документы, чаты и очередь задач.

BlobStorage хранит оригиналы документов и файловые результаты обработки.

Worker выполняет обработку документов, фоновые операции удаления и обслуживание данных.

## Технологический стек

| Компонент | Технологии |
|---|---|
| Backend | Python 3.12, FastAPI, Pydantic |
| Frontend | React, TypeScript, Vite |
| Database | PostgreSQL 16, SQLAlchemy 2, psycopg 3 |
| Миграции | Alembic |
| Безопасность | Argon2id, cookie-сессии, CSRF, RLS |
| Обработка документов | pypdf, pdfplumber, python-docx |
| Retrieval | Lexical retrieval |
| LLM | Ollama, MockLLM |
| Инфраструктура | Docker Compose, Caddy |
| Тестирование | pytest, Vitest, SQL checks |
| CI | GitHub Actions |

Точные версии зависимостей определяются файлами requirements, package.json, package-lock.json и конфигурацией CI.

Расширение pgvector и токенизатор multilingual-e5-small не означают, что векторный поиск уже реализован.

## Подготовка окружения

Необходимые инструменты:

- Git.
- Python 3.12.
- Node.js 22.12+; CI использует Node.js 24.
- npm.
- Docker с Docker Compose.
- curl для Unix-скрипта установки.
- Ollama для реальной генерации ответов.
- Локальный доверенный HTTPS-сертификат для frontend с настоящей авторизацией.

### macOS / Linux

Из корня репозитория:

```bash
./scripts/setup.sh
```

### Windows PowerShell

```powershell
.\scripts\setup.ps1
```

Скрипты установки:

- Создают корневую .venv.
- Устанавливают Python-зависимости.
- Устанавливают frontend-зависимости через npm ci.
- Скачивают закреплённый токенизатор с проверкой SHA-256.
- Создают отсутствующие локальные .env из примеров.
- Не перезаписывают существующие .env.

Ollama, веса языковой модели, PostgreSQL, миграции и HTTPS требуют отдельной подготовки.

Исторические команды запуска legacy backend, выводимые скриптом установки, не являются инструкцией запуска MVP 2.0.

## Режимы запуска

### 1. Локальная разработка MVP 2.0

Основные компоненты:

1. PostgreSQL.
2. Миграции Alembic.
3. Backend API.
4. Worker.
5. Frontend через Vite с HTTPS.
6. Ollama или серверный MockLLM.

Запуск PostgreSQL из корня:

```bash
docker compose up -d db
```

Корневой docker-compose.yml запускает только БД.

Необходимо отдельно настроить роли, подключения, миграции, общий каталог BlobStorage и параметры приложения.

Подробные инструкции:

- [Backend](backend/README.md)
- [Frontend](frontend/README.md)
- [Database](database/README.md)

Для полноценной работы с документами должны быть запущены API и worker.

### 2. Frontend mock

Для разработки интерфейса без настоящего backend:

```dotenv
VITE_USE_MOCK=true
VITE_API_BASE_URL=/api
```

Настройки размещаются в frontend/.env.development.local.

Запуск из frontend:

```bash
npm run dev
```

Mock не воспроизводит полноценную серверную безопасность, PostgreSQL и весь функционал MVP 2.0.

Frontend mock и серверный MockLLM — независимые механизмы.

### 3. Командный HTTPS-стенд

Стенд включает:

- PostgreSQL.
- Миграции.
- API.
- Worker.
- Ollama.
- Caddy.

Адрес по умолчанию:

https://findocs.localhost:8443

Конфигурация:

[compose.stand.yml](compose.stand.yml)

Полная инструкция по подготовке секретов,
загрузке модели, запуску, настройке HTTPS,
созданию тестовых аккаунтов и диагностике:

[Командный стенд FinDocs](deploy/stand/README.md)

Стенд использует закрытую регистрацию
и привязку внешнего порта к localhost.

Не публикуйте его в интернете без отдельной
проверки безопасности.

### 4. Legacy MVP 1.0

Историческая однопользовательская реализация временно сохраняется.

Она не является основным режимом разработки MVP 2.0.

Перенос пользовательских данных MVP 1.0 не предусмотрен.

## API

Основной API MVP 2.0:

`/api/v1`

Источники контрактов:

- [API Contracts](docs/mvp2.0/mvp2.0_contracts.md)
- [OpenAPI](docs/mvp2.0/openapi.yaml)

Frontend использует TypeScript-типы, сгенерированные из OpenAPI.

При изменении контракта необходимо согласованно обновлять backend, OpenAPI, frontend-типы, фикстуры и тесты.

## Проверки

### Backend

Из каталога backend с активной корневой .venv:

```bash
python -m ruff check . ../tests/
python -m ruff format --check . ../tests/
python -m pip check
FINDOCS_LLM_PROVIDER=mock PYTHONPATH=.. python -m pytest tests/ ../tests/ -q
```

Для PostgreSQL integration tests требуется отдельная подготовленная тестовая БД.

### Frontend

Из каталога frontend:

```bash
npm ci
npm run api:check
npm run lint
npm run build
npm test -- --run
npm audit --audit-level=moderate
```

### SQL

Из корня репозитория:

```bash
./database/run_tests.sh --docker
```

Требования к SQL-проверкам описаны в database/README.md.

### Общие проверки

```bash
./scripts/check.sh
```

Windows:

```powershell
.\scripts\check.ps1
```

Общие скрипты не заменяют полный набор PostgreSQL, security, E2E и QA-проверок.

Актуальные результаты CI:

https://github.com/Framyrite/FinDocs/actions

## Структура репозитория

| Путь | Назначение |
|---|---|
| backend/app/ | Backend API, сервисы, репозитории и worker |
| backend/alembic/ | Миграции PostgreSQL |
| backend/tests/ | Backend-тесты |
| frontend/src/ | React-интерфейс и тесты |
| database/ | SQL-эталон, bootstrap и проверки |
| qa/ | Контрактные фикстуры, тестовые данные и QA-отчёты |
| tests/ | Дополнительные тесты проекта |
| scripts/ | Установка и локальные проверки |
| deploy/ | Конфигурация развёртывания |
| docs/mvp2.0/ | Требования, архитектура, контракты и ADR |
| docs/context/ | Накопленный проектный контекст |
| .github/workflows/ | GitHub Actions |

## Документация

### Практические инструкции

- [Backend README](backend/README.md)
- [Frontend README](frontend/README.md)
- [Database README](database/README.md)
- [QA README](qa/README.md)

### Проектный контекст

- [PROJECT](docs/context/PROJECT.md) — проект и команда.
- [STATUS](docs/context/STATUS.md) — текущее состояние.
- [BACKEND](docs/context/BACKEND.md) — серверная архитектура.
- [FRONTEND](docs/context/FRONTEND.md) — интерфейс.
- [DATABASE](docs/context/DATABASE.md) — модель хранения.
- [QA](docs/context/QA.md) — история проверок.
- [DECISIONS](docs/context/DECISIONS.md) — архитектурные решения.
- [ROADMAP](docs/context/ROADMAP.md) — план развития.

### Первичные требования MVP 2.0

- [Product Requirements](docs/mvp2.0/product-requirements.md)
- [Architecture](docs/mvp2.0/architecture2.0.md)
- [API Contracts](docs/mvp2.0/mvp2.0_contracts.md)
- [OpenAPI](docs/mvp2.0/openapi.yaml)
- [Architecture Decisions](docs/mvp2.0/decisions.md)
- [Security and QA](docs/mvp2.0/security-qa.md)

Документы предыдущих версий сохраняются как исторические материалы.

Контекстные документы не заменяют актуальный код и первичные требования.

## Работа с AI-агентами

Основная точка входа:

[AGENTS.md](AGENTS.md)

Актуальное состояние:

[STATUS.md](docs/context/STATUS.md)

Дополнительный контекст загружается выборочно в зависимости от задачи.

Локальные инструкции:

- [Backend AGENTS](backend/AGENTS.md)
- [Frontend AGENTS](frontend/AGENTS.md)
- [Database AGENTS](database/AGENTS.md)
- [QA AGENTS](qa/AGENTS.md)

Не требуется загружать всю документацию при каждом запросе.

## Команда

| Участник | Ответственность |
|---|---|
| Максим Рябов (Framyrite) | Руководитель проекта, аналитика, backend |
| Владислав Логинов (crucifiedshepherd) | Архитектура и техническое ревью |
| Иван Фролов (lxskx) | Backend |
| Анна Жакова (channhoo) | Frontend |
| Артём Дмитриенко (akortee) | QA, DevOps и слой хранения |

Фактическое авторство изменений определяется историей Git.

## Разработка и безопасность

- Основная ветка — main.
- Функциональные изменения выполняются в тематических ветках и PR.
- Перед интеграцией необходимы соответствующие проверки и ревью.
- Изменения контрактов согласовываются отдельно.
- Значимые изменения сопровождаются обновлением документации.
- Не добавляйте в Git секреты, локальные .env, пользовательские документы, приватные ключи и данные PostgreSQL.
- Не отключайте проверки безопасности ради успешного CI.
- Не используйте рабочую БД для разрушительных тестов.

FinDocs не заявляет готовность к публичной production-эксплуатации.
