# Командный стенд FinDocs

Стенд запускается с Docker Compose из корня репозитория. Caddy доступен на
`https://findocs.localhost:8443`. PostgreSQL, API и Ollama работают во внутренней
сети. Для API, worker и миграций используются разные роли PostgreSQL.

Понадобятся Docker Desktop, свободное место для образов и модели Ollama, а также
совместимый с политикой проекта список слабых паролей. Используйте отдельное
окружение для публичного размещения.

## Первый запуск

Создайте локальный каталог секретов. При повторном запуске используйте те же
секреты: PostgreSQL применяет скрипты инициализации только на пустом томе.

```sh
umask 077
mkdir -p .stand-secrets
chmod 700 .stand-secrets
for name in postgres_password app_password worker_password migrator_password cursor_secret; do
    if [ ! -s ".stand-secrets/$name" ]; then
        openssl rand -hex 32 > ".stand-secrets/$name"
        chmod 444 ".stand-secrets/$name"
    fi
done
```

Поместите в `.stand-secrets/password_blocklist` UTF-8 список как минимум из
100 000 разных непустых строк и выставьте режим `0444` для чтения из контейнера.
Каталог `.stand-secrets` доступен только текущему пользователю. Пароли в строках
подключения должны быть URL-безопасными, как значения из команды выше.

Скачайте модель в отдельном контейнере с доступом к сети. Во время загрузки
остановите основной контейнер Ollama, если он запущен.

```sh
docker compose -f compose.stand.yml run --rm model-download
docker compose -f compose.stand.yml up -d --build
docker compose -f compose.stand.yml ps -a
./deploy/stand/smoke.sh
```

Мигратор должен завершиться с кодом 0. Для проверки с браузером экспортируйте
сертификат локального центра Caddy и добавьте его в доверенные сертификаты
своей системы по правилам команды. Скрипт проверки доверяет этому сертификату
только на время запуска.

```sh
docker compose -f compose.stand.yml exec -T caddy \
    cat /data/caddy/pki/authorities/local/root.crt > /tmp/findocs-stand-ca.pem
```

По умолчанию используется Ollama `0.40.21` и `qwen3.5:4b-q4_K_M`. Если модель
меняется, задайте одно значение `STAND_MODEL` для скачивания и запуска. Если
порт занят, задайте `STAND_PORT` для запуска и smoke. На macOS Ollama в Docker
проверяется в режиме CPU. Регистрация через HTTP закрыта.

## Тестовый аккаунт

После запуска стенда оператор может создать аккаунт из терминала:

```sh
docker compose -f compose.stand.yml run --rm worker \
    create-stand-account --email tester@example.test --name "Тестировщик"
```

Команда дважды запросит пароль скрытым вводом и выведет код восстановления.
Передайте пароль и код владельцу аккаунта по защищённому каналу.

## Перезапуск и диагностика

```sh
docker compose -f compose.stand.yml restart api worker caddy
./deploy/stand/smoke.sh
docker compose -f compose.stand.yml logs --tail=80 db migrate api worker caddy ollama
docker compose -f compose.stand.yml down
```

`down` сохраняет тома. При обновлении используйте `up -d --build` и проверьте
успешный запуск мигратора. При ошибке готовности проверьте состояние БД,
результат миграций, доступ к тому файлов и наличие модели в `ollama list`.

Отдельная проверка ошибок Caddy запускается командой
`./deploy/stand/check-proxy-errors.sh`. Она проверяет JSON при недоступном
upstream (502) и сохранение ответов API 503 и 504, включая идентификатор запроса.
Проверка создаёт временную Docker-сеть и контейнеры, не используя данные стенда.
Журнал доступа Caddy включает метод, путь без query string, статус и время запроса.
Заголовки и тела запросов и ответов в журнал доступа не записываются.

Скрипт проверяет инфраструктуру. Для приёмки продукта отдельно прогоняются
сценарии Beta из `docs/mvp2.0/security-qa.md` с командными аккаунтами.
