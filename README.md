# CUCUMBER Roblox Control — Vercel

## Маршруты
- `/` → `[{"posol":"nahui"}]`
- `POST /api/online` → heartbeat Roblox
- `GET /online` → список активных игроков
- `/api/data_PLR` → защищённый API данных (GET/POST/PATCH)
- `/Console_2347_CUCU` → админ-панель с паролем
- `/health` → проверка Redis без вывода секретов

## Upstash Redis
Создай Redis database через Vercel Marketplace, подключи её к проекту и возьми REST URL и REST Token.

## Environment Variables
В Vercel → Project → Settings → Environment Variables добавь:
- `API_KEY` — API-ключ для `/api/data_PLR`
- `FLASK_SECRET` — отдельный секрет Flask-сессий
- `CONSOLE_PASSWORD` — пароль админ-панели
- `UPSTASH_REDIS_REST_URL` — REST URL Upstash
- `UPSTASH_REDIS_REST_TOKEN` — REST token Upstash
- `ONLINE_TIMEOUT` — необязательно, по умолчанию 15 секунд

Добавь переменные для нужных сред и сделай новый Deploy после изменений.

## Deploy
Импортируй папку проекта в Vercel и нажми Deploy. Flask автоматически определяется по `requirements.txt` и `main.py`.

## Проверка
- `/` — JSON `[{"posol":"nahui"}]`
- `/health` — `{"success":true}`
- `/Console_2347_CUCU` — вход в панель
- `/online` — список игроков

## Roblox
Замени базовый адрес сервера на домен Vercel:
- heartbeat: `https://ТВОЙ-ДОМЕН/api/online`
- список: `https://ТВОЙ-ДОМЕН/online`
- data API: `https://ТВОЙ-ДОМЕН/api/data_PLR`

Для `/api/data_PLR` отправляй `X-API-Key` со значением `API_KEY`.

## Безопасность
- Реальные ключи и пароли не записывай в `main.py`, HTML, JavaScript, Roblox GUI или публичный репозиторий.
- Не публикуй `.env`; он добавлен в `.gitignore`.
- Ключ, встроенный в распространяемый Roblox-клиент, технически можно извлечь из клиента. Для полностью недоверенных клиентов потребуется отдельная схема авторизации.
- Пароль панели и Redis token не отправляются в HTML.
- Данные хранятся в Redis, а не в локальном SQLite. Фоновые потоки и `threading.Timer` не используются.
