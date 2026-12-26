import json
import os
import time
import secrets
from functools import wraps

import psycopg2
from contextlib import contextmanager
from flask import (
    Flask, request, jsonify, session, render_template_string,
    redirect, send_from_directory
)

app = Flask(__name__)

# Секреты и DATABASE_URL задаются в Vercel → Settings → Environment Variables.
API_KEY = os.environ.get("API_KEY", "")
FLASK_SECRET = os.environ.get("FLASK_SECRET", "")
CONSOLE_PASSWORD = os.environ.get("CONSOLE_PASSWORD", "")
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
TIMEOUT = float(os.environ.get("ONLINE_TIMEOUT", "15"))

if not FLASK_SECRET:
    raise RuntimeError("Missing FLASK_SECRET environment variable")
if not API_KEY:
    raise RuntimeError("Missing API_KEY environment variable")
if not CONSOLE_PASSWORD:
    raise RuntimeError("Missing CONSOLE_PASSWORD environment variable")
if not DATABASE_URL:
    raise RuntimeError("Missing DATABASE_URL environment variable")

app.secret_key = FLASK_SECRET
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SECURE=True,
    SESSION_COOKIE_SAMESITE="Lax",
    PERMANENT_SESSION_LIFETIME=60 * 60 * 12,
)


_DB_READY = False

DEFAULT_DATA = [{
    "data": {
        "txt": "",
        "komu": "",
        "command": "",
        "deistvenosti": True,
    }
}]


def init_database():
    """Создаёт таблицы один раз на каждый холодный запуск Vercel."""
    global _DB_READY
    if _DB_READY:
        return

    conn = psycopg2.connect(DATABASE_URL, connect_timeout=8, sslmode="require")
    try:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS app_state (
                    id SMALLINT PRIMARY KEY CHECK (id = 1),
                    data_json TEXT NOT NULL,
                    message_active_until DOUBLE PRECISION
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS online_users (
                    user_id BIGINT PRIMARY KEY,
                    name TEXT NOT NULL,
                    display_name TEXT NOT NULL,
                    last_seen DOUBLE PRECISION NOT NULL,
                    joined_at DOUBLE PRECISION NOT NULL
                )
            """)
            cur.execute("""
                CREATE INDEX IF NOT EXISTS idx_online_users_last_seen
                ON online_users (last_seen)
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS player_details (
                    user_id BIGINT PRIMARY KEY,
                    details_json TEXT NOT NULL
                )
            """)
            cur.execute(
                """
                INSERT INTO app_state (id, data_json, message_active_until)
                VALUES (1, %s, NULL)
                ON CONFLICT (id) DO NOTHING
                """,
                (json.dumps(DEFAULT_DATA, ensure_ascii=False, separators=(",", ":")),),
            )
        conn.commit()
        _DB_READY = True
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


@contextmanager
def database():
    """Открывает и гарантированно закрывает короткое соединение."""
    init_database()
    conn = psycopg2.connect(DATABASE_URL, connect_timeout=8, sslmode="require")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def get_data_state():
    with database() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT data_json, message_active_until FROM app_state WHERE id = 1"
            )
            row = cur.fetchone()
            if row is None:
                raw = json.dumps(DEFAULT_DATA, ensure_ascii=False, separators=(",", ":"))
                cur.execute(
                    """
                    INSERT INTO app_state (id, data_json, message_active_until)
                    VALUES (1, %s, NULL)
                    ON CONFLICT (id) DO NOTHING
                    """,
                    (raw,),
                )
                return json.loads(raw), False

            data = json.loads(row[0])
            active_until = row[1]
            active = active_until is not None and float(active_until) > time.time()

            if not active:
                fields = data[0]["data"]
                if any(fields.get(key) for key in ("txt", "komu", "command")):
                    fields.update({"txt": "", "komu": "", "command": ""})
                    cur.execute(
                        "UPDATE app_state SET data_json = %s WHERE id = 1",
                        (json.dumps(data, ensure_ascii=False, separators=(",", ":")),),
                    )
            return data, active


def get_data():
    return get_data_state()[0]


def save_data(data, message_active_for=None):
    encoded = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    with database() as conn:
        with conn.cursor() as cur:
            if message_active_for is None:
                cur.execute(
                    "UPDATE app_state SET data_json = %s WHERE id = 1",
                    (encoded,),
                )
            else:
                cur.execute(
                    """
                    UPDATE app_state
                    SET data_json = %s, message_active_until = %s
                    WHERE id = 1
                    """,
                    (encoded, time.time() + float(message_active_for)),
                )

def api_key_required():
    supplied = request.headers.get("X-API-Key") or request.args.get("key", "")
    return bool(API_KEY) and secrets.compare_digest(str(supplied), API_KEY)


def console_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not session.get("console_auth"):
            return jsonify({"success": False, "error": "Unauthorized"}), 401
        return fn(*args, **kwargs)
    return wrapper



def read_online_users():
    now = time.time()
    cutoff = now - TIMEOUT

    with database() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT user_id, name, display_name, last_seen, joined_at
                FROM online_users
                WHERE last_seen >= %s
                ORDER BY joined_at DESC
                """,
                (cutoff,),
            )
            rows = cur.fetchall()
            cur.execute("DELETE FROM online_users WHERE last_seen < %s", (cutoff,))

    return [
        {
            "UserId": int(row[0]),
            "Name": row[1],
            "DisplayName": row[2],
            "LastSeen": float(row[3]),
            "JoinedAt": float(row[4]),
        }
        for row in rows
    ]


def save_player_details_once(user_id, name, display_name, all_data):
    """Сохраняет базовые и дополнительные поля игрока."""
    if not isinstance(all_data, dict):
        return False

    with database() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT details_json FROM player_details WHERE user_id = %s",
                (user_id,),
            )
            row = cur.fetchone()

            try:
                details = json.loads(row[0]) if row else {}
                if not isinstance(details, dict):
                    details = {}
            except (TypeError, json.JSONDecodeError):
                details = {}

            details.update({
                "UserId": user_id,
                "Name": name,
                "DisplayName": display_name,
            })

            for field in ("Game", "Executor", "DOP1", "DOP2"):
                value = all_data.get(field)
                if value is not None and isinstance(value, (str, int, float, bool)):
                    value = str(value)[:100]
                    if value != "":
                        details[field] = value

            encoded = json.dumps(details, ensure_ascii=False, separators=(",", ":"))
            cur.execute(
                """
                INSERT INTO player_details (user_id, details_json)
                VALUES (%s, %s)
                ON CONFLICT (user_id)
                DO UPDATE SET details_json = EXCLUDED.details_json
                """,
                (user_id, encoded),
            )
    return True


@app.route("/modulll/<path:filename>")
def serve_modulll(filename):
    base_dir = os.path.dirname(os.path.abspath(__file__))
    modulll_dir = os.path.join(base_dir, "modulll")
    mimetype = "application/javascript" if filename.lower().endswith(".js") else "text/plain"
    return send_from_directory(modulll_dir, filename, mimetype=mimetype)


@app.get("/")
def home():
    return jsonify([{"posol": "nahui"}])


@app.post("/api/online")
def heartbeat():
    data = request.get_json(silent=True) or {}
    user_id = data.get("UserId")
    name = data.get("Name")
    display_name = data.get("DisplayName")

    if (
        not isinstance(user_id, int)
        or isinstance(user_id, bool)
        or not isinstance(name, str)
        or not isinstance(display_name, str)
        or not name
        or len(name) > 50
        or len(display_name) > 50
    ):
        return jsonify({"success": False, "error": "Invalid data"}), 400

    item = {
        "UserId": user_id,
        "Name": name,
        "DisplayName": display_name,
        "LastSeen": time.time(),
    }

    now = time.time()
    with database() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO online_users
                    (user_id, name, display_name, last_seen, joined_at)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (user_id) DO UPDATE SET
                    name = EXCLUDED.name,
                    display_name = EXCLUDED.display_name,
                    last_seen = EXCLUDED.last_seen
                """,
                (user_id, name, display_name, now, now),
            )

    # ALL дополняет сохранённые поля и может присылаться повторно.
    if "ALL" in data:
        save_player_details_once(user_id, name, display_name, data["ALL"])

    return jsonify({"success": True})


@app.get("/online")
def get_online():
    users = read_online_users()
    return jsonify({"online": len(users), "users": users})


@app.route("/api/data_PLR", methods=["GET", "POST", "PATCH"])
def data_plr():
    if not api_key_required():
        return jsonify({"success": False, "error": "Invalid API key"}), 401

    if request.method == "GET":
        data, active = get_data_state()

        return app.response_class(
            response=json.dumps(data, ensure_ascii=False),
            status=200,
            mimetype="application/json",
        )

    incoming = request.get_json(silent=True)

    if request.method == "PATCH":
        if not isinstance(incoming, dict) or not isinstance(incoming.get("data"), dict):
            return jsonify({"success": False, "error": "Expected data object"}), 400

        fields = incoming["data"]
        allowed = {"txt", "komu", "command", "deistvenosti"}
        if not fields or not set(fields).issubset(allowed):
            return jsonify({"success": False, "error": "Invalid fields"}), 400

        for key, value in fields.items():
            if key == "deistvenosti":
                if not isinstance(value, bool):
                    return jsonify({"success": False, "error": "deistvenosti must be boolean"}), 400
            elif not isinstance(value, str):
                return jsonify({"success": False, "error": f"{key} must be string"}), 400

        current = get_data()
        current[0]["data"].update(fields)
        save_data(current)
        return jsonify({"success": True, "message": "Data patched"})

    if not isinstance(incoming, list):
        return jsonify({"success": False, "error": "Expected JSON array"}), 400

    for item in incoming:
        if not isinstance(item, dict) or not isinstance(item.get("data"), dict):
            return jsonify({"success": False, "error": "Invalid item structure"}), 400
        fields = item["data"]
        if (
            not isinstance(fields.get("txt"), str)
            or not isinstance(fields.get("komu"), str)
            or not isinstance(fields.get("command"), str)
            or not isinstance(fields.get("deistvenosti"), bool)
        ):
            return jsonify({"success": False, "error": "Invalid data fields"}), 400

    save_data(incoming)
    return jsonify({"success": True, "message": "Data updated", "count": len(incoming)})


@app.route("/Console_2347_CUCU", methods=["GET", "POST"])
def console():
    error = None
    if request.method == "POST":
        password = request.form.get("password", "")
        if secrets.compare_digest(password, CONSOLE_PASSWORD):
            session.clear()
            session["console_auth"] = True
            session.permanent = True
            return redirect("/Console_2347_CUCU")
        error = "Incorrect password"

    return render_template_string(
        CONSOLE_HTML,
        authenticated=session.get("console_auth", False),
        error=error,
    )


@app.get("/Console_2347_CUCU/data")
@console_required
def console_data():
    try:
        users = read_online_users()

        return jsonify({
            "success": True,
            "online": len(users),
            "users": users
        })

    except Exception as exc:
        app.logger.exception("CONSOLE DATA ERROR")

        return jsonify({
            "success": False,
            "error": str(exc)
        }), 500



@app.get("/Console_2347_CUCU/player/<int:user_id>")
@console_required
def console_player_details(user_id):
    with database() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT details_json FROM player_details WHERE user_id = %s",
                (user_id,),
            )
            row = cur.fetchone()

    details = {}
    if row:
        try:
            details = json.loads(row[0])
            if not isinstance(details, dict):
                details = {}
        except (TypeError, json.JSONDecodeError):
            return jsonify({"success": False, "error": "Invalid stored details"}), 500

    # Базовые поля берём из списка онлайн, даже если ALL ещё не пришёл.
    for user in read_online_users():
        if int(user.get("UserId", -1)) == user_id:
            details.setdefault("UserId", user_id)
            details.setdefault("Name", user.get("Name", ""))
            details.setdefault("DisplayName", user.get("DisplayName", ""))
            break

    if not details:
        return jsonify({"success": True, "found": False, "details": None})

    details.setdefault("UserId", user_id)
    return jsonify({"success": True, "found": True, "details": details})

@app.post("/Console_2347_CUCU/send")
@console_required
def console_send():
    data = request.get_json(silent=True) or {}
    target_id = data.get("target_id")
    command = data.get("command")
    txt = data.get("txt")
    deistvenosti = data.get("deistvenosti")

    if (
        (target_id is not None and (
            not isinstance(target_id, int) or isinstance(target_id, bool)
        ))
        or not isinstance(command, str)
        or not isinstance(txt, str)
        or not isinstance(deistvenosti, bool)
        or not command.strip()
        or not txt.strip()
        or len(command) > 50
        or len(txt) > 500
    ):
        return jsonify({"success": False, "error": "Invalid data"}), 400

    name = "all"
    if target_id is not None:
        users = read_online_users()
        user = next((x for x in users if x["UserId"] == target_id), None)
        if user is None:
            return jsonify({"success": False, "error": "Player is offline"}), 404
        name = user["Name"]

    current = get_data()
    current[0]["data"].update({
        "txt": txt,
        "komu": name,
        "command": command.strip(),
        "deistvenosti": deistvenosti,
    })

    # Сообщение и время его активности сохраняются в одной транзакции.
    save_data(current, message_active_for=3)

    return jsonify({"success": True, "name": name})


@app.post("/Console_2347_CUCU/toggle")
@console_required
def console_toggle():
    incoming = request.get_json(silent=True) or {}
    value = incoming.get("deistvenosti")

    if not isinstance(value, bool):
        return jsonify({
            "success": False,
            "error": "deistvenosti must be boolean"
        }), 400

    data = get_data()
    data[0]["data"]["deistvenosti"] = value
    save_data(data)

    return jsonify({"success": True, "deistvenosti": value})


@app.get("/Console_2347_CUCU/state")
@console_required
def console_state():
    data = get_data()
    return jsonify({
        "deistvenosti": data[0]["data"].get("deistvenosti", True)
    })


@app.get("/Console_2347_CUCU/logout")
def console_logout():
    session.clear()
    return redirect("/Console_2347_CUCU")


@app.get("/health")
def health():
    with database() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1")
            cur.fetchone()
    return jsonify({"success": True, "database": "ok"})


CONSOLE_HTML = """
<!DOCTYPE html>
<html lang="ru">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>Roblox Control</title>
    <style>
        :root {
            color-scheme: dark;
            --bg: #080a09;
            --panel: #101411;
            --line: #26342b;
            --text: #edf5ef;
            --muted: #84958a;
            --green: #3ecf8e;
            --soft: rgba(62, 207, 142, .11);
            --red: #ff7777;
        }
        * { box-sizing: border-box; }
        body {
            margin: 0; min-height: 100vh; padding: 32px 18px;
            background: radial-gradient(ellipse at top, #122018 0, var(--bg) 48%);
            color: var(--text); font: 14px/1.5 Arial, sans-serif;
        }
        button, input, textarea { font: inherit; }
        .wrap { width: min(1050px, 100%); margin: auto; }
        .top {
            display: flex; justify-content: space-between; align-items: center;
            gap: 16px; margin-bottom: 22px;
        }
        .brand { display: flex; align-items: center; gap: 12px; }
        .logo {
            width: 42px; height: 42px; display: grid; place-items: center;
            border: 1px solid #315440; border-radius: 12px;
            background: var(--soft); color: var(--green); font-size: 20px;
        }
        h1 { margin: 0; font-size: 19px; }
        .sub, .muted { color: var(--muted); font-size: 12px; }
        .pill {
            padding: 7px 11px; border: 1px solid var(--line);
            border-radius: 999px; color: var(--muted);
        }
        .online { color: var(--green); }
        .grid { display: grid; grid-template-columns: 310px minmax(0, 1fr); gap: 16px; }
        .panel {
            border: 1px solid var(--line); border-radius: 15px;
            background: linear-gradient(160deg, #121914, #0c100d); overflow: hidden;
        }
        .panel-head {
            display: flex; justify-content: space-between; align-items: center;
            padding: 16px 17px; border-bottom: 1px solid var(--line);
        }
        .panel-head h2 { margin: 0; font-size: 13px; }
        .count { color: var(--muted); font-size: 12px; }
        .client-list { padding: 9px; min-height: 235px; }
        .client {
            display: block; width: 100%; text-align: left; cursor: pointer;
            padding: 12px; margin-bottom: 7px; border: 1px solid transparent;
            border-radius: 10px; color: var(--text); background: transparent;
        }
        .client:hover { background: #ffffff08; border-color: var(--line); }
        .client.selected { background: var(--soft); border-color: #2c6947; }
        .client-name { display: block; font-weight: 600; overflow-wrap: anywhere; }
        .client-id { display: block; color: var(--muted); font-size: 11px; margin-top: 3px; }
        .empty { padding: 25px 13px; text-align: center; color: var(--muted); }
        .right-body { padding: 18px; }
        .selected-label { color: var(--muted); font-size: 12px; }
        .selected-name { min-height: 28px; margin-top: 3px; font-size: 18px; font-weight: 650; }
        .help { margin: 6px 0 18px; color: var(--muted); font-size: 12px; }
        label { display: block; margin: 12px 0 7px; color: #b7c5bb; font-size: 12px; }
        input, textarea {
            display: block; width: 100%; padding: 12px 13px;
            border: 1px solid var(--line); border-radius: 10px;
            outline: none; color: var(--text); background: #0b100d;
        }
        textarea { min-height: 115px; resize: vertical; }
        input:focus, textarea:focus {
            border-color: #387a53; box-shadow: 0 0 0 3px rgba(62, 207, 142, .08);
        }
        .actions { display: flex; flex-wrap: wrap; gap: 9px; margin-top: 12px; }
        .send {
            padding: 10px 16px; border: 1px solid #34764f; border-radius: 9px;
            background: var(--soft); color: var(--green); font-weight: 650; cursor: pointer;
        }
        .send:hover { background: rgba(62, 207, 142, .17); }
        .send:disabled { opacity: .4; cursor: not-allowed; }
        .send-all { border-color: #526b5a; color: #c4d8ca; }
        .toggle { display: flex; align-items: center; gap: 9px; margin-top: 13px; color: #b7c5bb; font-size: 12px; }
        .toggle input { width: 16px; height: 16px; margin: 0; accent-color: var(--green); }
        .log { margin-top: 18px; border-top: 1px solid var(--line); padding-top: 14px; }
        .log-title { color: var(--muted); font-size: 11px; text-transform: uppercase; }
        .log-list { display: grid; gap: 7px; margin-top: 9px; max-height: 180px; overflow: auto; }
        .log-item { padding: 8px 10px; border-radius: 8px; background: #ffffff06; color: #c0cec4; font-size: 12px; overflow-wrap: anywhere; }
        .log-item.error { color: var(--red); }
        .foot { margin-top: 14px; color: #6f8075; text-align: center; font-size: 11px; }
        .login { max-width: 400px; margin: 70px auto; padding: 25px; border: 1px solid var(--line); border-radius: 15px; background: var(--panel); }
        .details {
            display: none; margin-top: 14px; padding: 13px;
            border: 1px solid var(--line); border-radius: 10px; background: #0b100d;
        }
        .details.open { display: block; }
        .details h3 { margin: 0 0 10px; font-size: 13px; }
        .detail-row { display: grid; grid-template-columns: 105px minmax(0,1fr); gap: 10px; padding: 6px 0; border-top: 1px solid #ffffff0b; font-size: 12px; }
        .detail-key { color: var(--muted); }
        .detail-value { overflow-wrap: anywhere; white-space: pre-wrap; }
        @media (max-width: 720px) {
            body { padding: 20px 12px; }
            .grid { grid-template-columns: 1fr; }
            .client-list { min-height: 100px; }
            .top { align-items: flex-start; flex-direction: column; }
        }
    </style>
    {% if authenticated %}
    <script src="/modulll/console.js" defer></script>
    {% endif %}
</head>
<body>
<div class="wrap">
    <header class="top">
        <div class="brand">
            <div class="logo">⌘</div>
            <div>
                <h1>Roblox Control</h1>
                <div class="sub">CUCUMBER Administration</div>
            </div>
        </div>
        <div class="pill online">● kill or load or set_fps if all then get or kill or load or set_fps</div>
    </header>

    {% if not authenticated %}
    <div class="login">
        <h2>Authentication</h2>
        <p class="sub">Enter administrator password</p>
        <form method="POST">
            <input type="password" name="password" placeholder="Password" required>
            <button class="send" style="width:100%;margin-top:10px">LOGIN →</button>
        </form>
        {% if error %}<p style="color:#ff7777">{{ error }}</p>{% endif %}
    </div>
    {% else %}
    <div class="grid">
        <section class="panel">
            <div class="panel-head">
                <input type="text" id="playerSearch" placeholder="Поиск игрока..." autocomplete="off" style="margin:0; width:75%;">
                <span class="count" id="clientCount">0 online</span>
            </div>
            <div class="client-list" id="clientList">
                <div class="empty">Ожидание игроков...</div>
            </div>
        </section>

        <section class="panel">
            <div class="panel-head">
                <h2>Отправка сообщения</h2>
                <span class="count">TEXT</span>
            </div>
            <div class="right-body">
                <div class="selected-label">Выбранный игрок</div>
                <div class="selected-name" id="selectedName">Никто не выбран</div>
                <div class="help">Сообщение будет отправлено выбранному игроку.</div>

                <div class="actions" style="margin:0 0 12px">
                    <button class="send" id="detailsButton" disabled>Дополнительный контент</button>
                </div>
                <div class="details" id="detailsPanel">
                    <h3>Дополнительная информация</h3>
                    <div id="detailsContent" class="muted">Выбери игрока.</div>
                </div>

                <label for="command">Command</label>
                <input id="command" maxlength="50" value="kill or load or set_fps if all then get or kill or load or set_fps">
                <label for="message">Текст сообщения</label>
                <textarea id="message" maxlength="500" placeholder="Напиши сообщение..."></textarea>

                <label class="toggle">
                    <input type="checkbox" id="enabled" checked>
                    deistvenosti
                </label>

                <div class="actions">
                    <button class="send" id="sendButton" disabled>Отправить</button>
                    <button class="send send-all" id="sendAll">Всем</button>
                </div>

                <div class="log">
                    <div class="log-title">События</div>
                    <div class="log-list" id="logList">
                        <div class="log-item">Панель готова.</div>
                    </div>
                </div>
            </div>
        </section>
    </div>
    <div class="foot">CUCUMBER CONSOLE · Local administration panel</div>
    {% endif %}
</div>
</body>
</html>
"""


if __name__ == "__main__":
    app.run()
