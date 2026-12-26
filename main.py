import json
import os
import time
import secrets
from functools import wraps

import requests
from flask import Flask, request, jsonify, session, render_template_string, redirect, send_from_directory

app = Flask(__name__)

# Все секреты задаются в Vercel → Settings → Environment Variables.
API_KEY = os.environ.get("API_KEY", "")
FLASK_SECRET = os.environ.get("FLASK_SECRET", "")
CONSOLE_PASSWORD = os.environ.get("CONSOLE_PASSWORD", "")
REDIS_URL = os.environ.get("UPSTASH_REDIS_REST_URL", "").rstrip("/")
REDIS_TOKEN = os.environ.get("UPSTASH_REDIS_REST_TOKEN", "")
TIMEOUT = float(os.environ.get("ONLINE_TIMEOUT", "15"))

if not FLASK_SECRET:
    raise RuntimeError("Missing FLASK_SECRET environment variable")
if not API_KEY:
    raise RuntimeError("Missing API_KEY environment variable")
if not CONSOLE_PASSWORD:
    raise RuntimeError("Missing CONSOLE_PASSWORD environment variable")
if not REDIS_URL or not REDIS_TOKEN:
    raise RuntimeError("Missing Upstash Redis environment variables")

app.secret_key = FLASK_SECRET
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SECURE=True,
    SESSION_COOKIE_SAMESITE="Lax",
    PERMANENT_SESSION_LIFETIME=60 * 60 * 12,
)

# Redis REST API: данные хранятся вне Vercel Function и переживают её перезапуски.
def redis_command(*args):
    try:
        response = requests.post(
            REDIS_URL,
            headers={
                "Authorization": f"Bearer {REDIS_TOKEN}",
                "Content-Type": "application/json",
            },
            json=list(args),
            timeout=8,
        )
        response.raise_for_status()
        payload = response.json()
        if payload.get("error"):
            raise RuntimeError(payload["error"])
        return payload.get("result")
    except requests.RequestException as exc:
        raise RuntimeError("Redis connection failed") from exc


def get_data():
    raw = redis_command("GET", "cucumber:data_plr")
    if raw is None:
        initial = [{
            "data": {
                "txt": "",
                "komu": "",
                "command": "",
                "deistvenosti": True,
            }
        }]
        redis_command("SET", "cucumber:data_plr", json.dumps(initial, ensure_ascii=False))
        return initial
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    return json.loads(raw)


def save_data(data):
    redis_command(
        "SET",
        "cucumber:data_plr",
        json.dumps(data, ensure_ascii=False, separators=(",", ":")),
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
    raw = redis_command("HGETALL", "cucumber:online_users") or []
    users = {}

    # Upstash Redis REST returns HGETALL as [field, value, ...].
    if isinstance(raw, dict):
        pairs = raw.items()
    else:
        pairs = zip(raw[0::2], raw[1::2])

    now = time.time()
    expired = []
    for user_id, value in pairs:
        try:
            item = json.loads(value)
            if now - float(item["LastSeen"]) <= TIMEOUT:
                users[str(user_id)] = item
            else:
                expired.append(str(user_id))
        except (ValueError, TypeError, KeyError, json.JSONDecodeError):
            expired.append(str(user_id))

    if expired:
        redis_command("HDEL", "cucumber:online_users", *expired)

    return sorted(
        users.values(),
        key=lambda x: x.get("JoinedAt", x["LastSeen"]),
        reverse=True
    )

@app.route('/modulll/<path:filename>')
def serve_modulll(filename):
    base_dir = os.path.dirname(os.path.abspath(__file__))
    modulll_dir = os.path.join(base_dir, 'modulll')
    return send_from_directory(modulll_dir, filename, mimetype='text/plain')

@app.get("/")
def home():
    # Главная страница намеренно показывает только этот JSON.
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
    redis_command(
        "HSET",
        "cucumber:online_users",
        str(user_id),
        json.dumps(item, ensure_ascii=False),
    )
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
        # Сообщение активно 3 секунды. После истечения срока текстовые поля
        # очищаются при чтении; deistvenosti сохраняется.
        data = get_data()
        active = redis_command("GET", "cucumber:message_active")
        if not active:
            data[0]["data"].update({"txt": "", "komu": "", "command": ""})
            save_data(data)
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
    users = read_online_users()
    return jsonify({"online": len(users), "users": users})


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
    save_data(current)

    # TTL вместо threading.Timer: Vercel может завершить функцию сразу после ответа.
    redis_command("SET", "cucumber:message_active", "1", "EX", 3)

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

    return jsonify({
        "success": True,
        "deistvenosti": value
    })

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
    # Не возвращает секреты или Redis credentials.
    redis_command("PING")
    return jsonify({"success": True})


# Вставленная ниже HTML-панель использует только серверные маршруты.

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

        * {
            box-sizing: border-box;
        }

        body {
            margin: 0;
            min-height: 100vh;
            padding: 32px 18px;
            background: radial-gradient(
                ellipse at top,
                #122018 0,
                var(--bg) 48%
            );
            color: var(--text);
            font: 14px/1.5 Arial, sans-serif;
        }

        button, input, textarea {
            font: inherit;
        }

        .wrap {
            width: min(1050px, 100%);
            margin: auto;
        }

        .top {
            display: flex;
            justify-content: space-between;
            align-items: center;
            gap: 16px;
            margin-bottom: 22px;
        }

        .brand {
            display: flex;
            align-items: center;
            gap: 12px;
        }

        .logo {
            width: 42px;
            height: 42px;
            display: grid;
            place-items: center;
            border: 1px solid #315440;
            border-radius: 12px;
            background: var(--soft);
            color: var(--green);
            font-size: 20px;
        }

        h1 {
            margin: 0;
            font-size: 19px;
        }

        .sub, .muted {
            color: var(--muted);
            font-size: 12px;
        }

        .pill {
            padding: 7px 11px;
            border: 1px solid var(--line);
            border-radius: 999px;
            color: var(--muted);
        }

        .online {
            color: var(--green);
        }

        .grid {
            display: grid;
            grid-template-columns: 310px minmax(0, 1fr);
            gap: 16px;
        }

        .panel {
            border: 1px solid var(--line);
            border-radius: 15px;
            background: linear-gradient(160deg, #121914, #0c100d);
            overflow: hidden;
        }

        .panel-head {
            display: flex;
            justify-content: space-between;
            align-items: center;
            padding: 16px 17px;
            border-bottom: 1px solid var(--line);
        }

        .panel-head h2 {
            margin: 0;
            font-size: 13px;
        }

        .count {
            color: var(--muted);
            font-size: 12px;
        }

        .client-list {
            padding: 9px;
            min-height: 235px;
        }

        .client {
            display: block;
            width: 100%;
            text-align: left;
            cursor: pointer;
            padding: 12px;
            margin-bottom: 7px;
            border: 1px solid transparent;
            border-radius: 10px;
            color: var(--text);
            background: transparent;
        }

        .client:hover {
            background: #ffffff08;
            border-color: var(--line);
        }

        .client.selected {
            background: var(--soft);
            border-color: #2c6947;
        }

        .client-name {
            display: block;
            font-weight: 600;
            overflow-wrap: anywhere;
        }

        .client-id {
            display: block;
            color: var(--muted);
            font-size: 11px;
            margin-top: 3px;
        }

        .empty {
            padding: 25px 13px;
            text-align: center;
            color: var(--muted);
        }

        .right-body {
            padding: 18px;
        }

        .selected-label {
            color: var(--muted);
            font-size: 12px;
        }

        .selected-name {
            min-height: 28px;
            margin-top: 3px;
            font-size: 18px;
            font-weight: 650;
        }

        .help {
            margin: 6px 0 18px;
            color: var(--muted);
            font-size: 12px;
        }

        label {
            display: block;
            margin: 12px 0 7px;
            color: #b7c5bb;
            font-size: 12px;
        }

        input, textarea {
            display: block;
            width: 100%;
            padding: 12px 13px;
            border: 1px solid var(--line);
            border-radius: 10px;
            outline: none;
            color: var(--text);
            background: #0b100d;
        }

        textarea {
            min-height: 115px;
            resize: vertical;
        }

        input:focus, textarea:focus {
            border-color: #387a53;
            box-shadow: 0 0 0 3px rgba(62, 207, 142, .08);
        }

        .actions {
            display: flex;
            flex-wrap: wrap;
            gap: 9px;
            margin-top: 12px;
        }

        .send {
            padding: 10px 16px;
            border: 1px solid #34764f;
            border-radius: 9px;
            background: var(--soft);
            color: var(--green);
            font-weight: 650;
            cursor: pointer;
        }

        .send:hover {
            background: rgba(62, 207, 142, .17);
        }

        .send:disabled {
            opacity: .4;
            cursor: not-allowed;
        }

        .send-all {
            border-color: #526b5a;
            color: #c4d8ca;
        }

        .toggle {
            display: flex;
            align-items: center;
            gap: 9px;
            margin-top: 13px;
            color: #b7c5bb;
            font-size: 12px;
        }

        .toggle input {
            width: 16px;
            height: 16px;
            margin: 0;
            accent-color: var(--green);
        }

        .log {
            margin-top: 18px;
            border-top: 1px solid var(--line);
            padding-top: 14px;
        }

        .log-title {
            color: var(--muted);
            font-size: 11px;
            text-transform: uppercase;
        }

        .log-list {
            display: grid;
            gap: 7px;
            margin-top: 9px;
            max-height: 180px;
            overflow: auto;
        }

        .log-item {
            padding: 8px 10px;
            border-radius: 8px;
            background: #ffffff06;
            color: #c0cec4;
            font-size: 12px;
            overflow-wrap: anywhere;
        }

        .log-item.error {
            color: var(--red);
        }

        .foot {
            margin-top: 14px;
            color: #6f8075;
            text-align: center;
            font-size: 11px;
        }

        .login {
            max-width: 400px;
            margin: 70px auto;
            padding: 25px;
            border: 1px solid var(--line);
            border-radius: 15px;
            background: var(--panel);
        }

        @media (max-width: 720px) {
            body {
                padding: 20px 12px;
            }

            .grid {
                grid-template-columns: 1fr;
            }

            .client-list {
                min-height: 100px;
            }
        }
    </style>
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

        <div class="pill online">
            ● kill or load or set_fps if all then get or kill or load or set_fps
        </div>
    </header>

    {% if not authenticated %}

    <div class="login">
        <h2>Authentication</h2>
        <p class="sub">Enter administrator password</p>

        <form method="POST">
            <input
                type="password"
                name="password"
                placeholder="Password"
                required
            >

            <button class="send" style="width:100%;margin-top:10px">
                LOGIN →
            </button>
        </form>

        {% if error %}
            <p style="color:#ff7777">{{ error }}</p>
        {% endif %}
    </div>

    {% else %}

    <div class="grid">

        <section class="panel">
            <div class="panel-head">
                <input
                    type="text"
                    id="playerSearch"
                    placeholder="Поиск игрока..."
                    autocomplete="off"
                    style="margin:0; width:75%;"
                >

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

                <div class="selected-name" id="selectedName">
                    Никто не выбран
                </div>

                <div class="help">
                    Сообщение будет отправлено выбранному игроку.
                </div>

                <label for="command">Command</label>

                <input
                    id="command"
                    maxlength="50"
                    value="kill or load or set_fps if all then get or kill or load or set_fps"
                >

                <label for="message">Текст сообщения</label>

                <textarea
                    id="message"
                    maxlength="500"
                    placeholder="Напиши сообщение..."
                ></textarea>

                <label class="toggle">
                    <input type="checkbox" id="enabled" checked>
                    deistvenosti
                </label>

                <div class="actions">
                    <button class="send" id="sendButton" disabled>
                        Отправить
                    </button>

                    <button class="send send-all" id="sendAll">
                        Всем
                    </button>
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

    <div class="foot">
        CUCUMBER CONSOLE · Local administration panel
    </div>

    <script>
        const clientList = document.getElementById("clientList");
        const clientCount = document.getElementById("clientCount");
        const playerSearch = document.getElementById("playerSearch");

        playerSearch.addEventListener("input", renderClients);
        const selectedName = document.getElementById("selectedName");

        const sendButton = document.getElementById("sendButton");
        const sendAll = document.getElementById("sendAll");

        const messageInput = document.getElementById("message");
        const commandInput = document.getElementById("command");
        const enabledInput = document.getElementById("enabled");

        enabledInput.addEventListener("change", async () => {
            const value = enabledInput.checked;

            enabledInput.disabled = true;

            try {
                const response = await fetch(
                    "/Console_2347_CUCU/toggle",
                    {
                        method: "POST",
                        headers: {
                            "Content-Type": "application/json"
                        },
                        body: JSON.stringify({
                            deistvenosti: value
                        })
                    }
                );

                const result = await response.json();

                if (!response.ok || !result.success) {
                    throw new Error("Save failed");
                }

                addLog("deistvenosti = " + result.deistvenosti);

            } catch (error) {
                enabledInput.checked = !value;
                addLog("Ошибка сохранения deistvenosti.", true);

            } finally {
                enabledInput.disabled = false;
            }
        });

        const logList = document.getElementById("logList");

        let clients = [];
        let selectedId = null;
        let sending = false;

        function addLog(text, error = false) {
            const item = document.createElement("div");

            item.className = error
                ? "log-item error"
                : "log-item";

            item.textContent =
                new Date().toLocaleTimeString() + " · " + text;

            logList.prepend(item);

            while (logList.children.length > 30) {
                logList.lastElementChild.remove();
            }
        }

        async function updateToggle() {
            try {
                const response = await fetch(
                    "/Console_2347_CUCU/state"
                );

                if (!response.ok) {
                    throw new Error("State request failed");
                }

                const result = await response.json();

                enabledInput.checked =
                    result.deistvenosti === true;

            } catch (error) {
                addLog(
                    "Не удалось получить состояние deistvenosti.",
                    true
                );
            }
        }

        function renderClients() {
            clientList.replaceChildren();
        
            if (!clients.length) {
                clientCount.textContent = "0 online";
        
                clientList.innerHTML =
                    '<div class="empty">Нет подключённых игроков.</div>';
        
                selectedId = null;
                selectedName.textContent = "Никто не выбран";
                sendButton.disabled = true;
        
                return;
            }
        
            if (!clients.some(x => x.UserId === selectedId)) {
                selectedId = null;
            }
        
            const search = playerSearch.value.toLowerCase().trim();
        
            const filteredClients = clients.filter(user =>
                user.Name.toLowerCase().startsWith(search) ||
                user.DisplayName.toLowerCase().startsWith(search)
            );
        
            clientCount.textContent =
                filteredClients.length + " / " + clients.length + " online";
        
            if (!filteredClients.length) {
                clientList.innerHTML =
                    '<div class="empty">Игрок не найден.</div>';
            }
        
            for (const user of filteredClients) {
                const button = document.createElement("button");
        
                button.className = "client" +
                    (user.UserId === selectedId ? " selected" : "");
        
                const name = document.createElement("span");
                name.className = "client-name";
                name.textContent =
                    user.DisplayName + " (" + user.Name + ")";
        
                const id = document.createElement("span");
                id.className = "client-id";
                id.textContent = "UserId: " + user.UserId;
        
                button.append(name, id);
        
                button.onclick = () => {
                    selectedId = user.UserId;
                    renderClients();
                };
        
                clientList.append(button);
            }
        
            const selected = clients.find(
                x => x.UserId === selectedId
            );
        
            selectedName.textContent = selected
                ? selected.DisplayName + " · " + selected.Name
                : "Выбери игрока слева";
        
            sendButton.disabled = !selected || sending;
        }

        async function updatePlayers() {
            try {
                const response = await fetch(
                    "/Console_2347_CUCU/data"
                );

                if (!response.ok) {
                    throw new Error("Request failed");
                }

                const result = await response.json();

                clients = Array.isArray(result.users)
                    ? result.users
                    : [];

                renderClients();

            } catch (error) {
                addLog(
                    "Не удалось получить список игроков.",
                    true
                );
            }
        }

        async function sendMessage(target) {
            if (sending) return;

            const text = messageInput.value.trim();
            const command = commandInput.value.trim();

            if (!text) {
                addLog("Напиши текст сообщения.", true);
                return;
            }

            if (!command) {
                addLog("Укажи command.", true);
                return;
            }

            if (target === null && !clients.length) {
                addLog("Нет подключённых игроков.", true);
                return;
            }

            sending = true;

            sendButton.disabled = true;
            sendAll.disabled = true;

            try {
                const response = await fetch(
                    "/Console_2347_CUCU/send",
                    {
                        method: "POST",

                        headers: {
                            "Content-Type": "application/json"
                        },

                        body: JSON.stringify({
                            target_id: target,
                            command: command,
                            txt: text,
                            deistvenosti: enabledInput.checked
                        })
                    }
                );

                const result = await response.json();

                if (!response.ok || !result.success) {
                    throw new Error(
                        result.error || "Send failed"
                    );
                }

                addLog(
                    target === null
                        ? "Сообщение отправлено всем."
                        : "Сообщение отправлено: " + result.name
                );

                messageInput.value = "";

            } catch (error) {
                addLog(error.message, true);

            } finally {
                sending = false;

                sendAll.disabled = false;

                renderClients();
            }
        }

        sendButton.onclick = () => {
            if (selectedId !== null) {
                sendMessage(selectedId);
            }
        };

        sendAll.onclick = () => {
            sendMessage(null);
        };

        updateToggle();
        updatePlayers();

        setInterval(updatePlayers, 2000);
    </script>

    {% endif %}

</div>
</body>
</html>
"""

