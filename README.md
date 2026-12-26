CUCUMBER — Vercel + PostgreSQL

Файлы:
- main.py — Flask backend, заменяет Redis на PostgreSQL.
- requirements.txt — зависимости для Vercel.
- console.js — тот же интерфейс консоли, опрос игроков уменьшен с 2 до 10 секунд.

Установка:
1. Создайте PostgreSQL database через Vercel Marketplace (например, Neon) и подключите её к нужному Vercel Project.
2. В Environment Variables проекта добавьте DATABASE_URL — connection string из подключённой базы. Лучше использовать pooled connection string, если провайдер её предлагает.
3. Сохраните прежние API_KEY, FLASK_SECRET и CONSOLE_PASSWORD. ONLINE_TIMEOUT можно оставить равным 15.
4. Положите main.py в корень проекта как Python entrypoint (или замените содержимое текущего Python entrypoint, если он уже находится в другом месте).
5. Положите requirements.txt в корень проекта.
6. Замените существующий modulll/console.js файлом console.js из архива.
7. Сделайте Deploy.

При первом обращении backend автоматически создаст таблицы app_state, online_users и player_details.
Проверка подключения: откройте /health — ожидается {"success": true, "database": "ok"}.

Важно:
- Старые UPSTASH_REDIS_REST_URL и UPSTASH_REDIS_REST_TOKEN новому коду не нужны.
- Не удаляйте старую Upstash DB, пока не решите вопрос переноса старых записей.
- Новая PostgreSQL база начнёт с пустых таблиц; старые данные из Upstash автоматически не копируются.
- Не отправляйте DATABASE_URL, API_KEY, FLASK_SECRET или CONSOLE_PASSWORD в чат. Задавайте их только в Vercel Environment Variables.
- Это PostgreSQL, подключённый к Vercel-проекту, а не локальный файл внутри Vercel. Данные сохраняются в отдельной постоянной БД, а Python обращается к ней через DATABASE_URL.
