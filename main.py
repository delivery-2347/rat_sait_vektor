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

    now = time.time()
    old = redis_command("HGET", "cucumber:online_users", str(user_id))

    joined_at = now

    if old:
        try:
            old_data = json.loads(old)
            joined_at = old_data.get("JoinedAt", now)
        except (ValueError, TypeError):
            pass

    item = {
        "UserId": user_id,
        "Name": name,
        "DisplayName": display_name,
        "LastSeen": now,
        "JoinedAt": joined_at,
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
                if value is not True:
                    return jsonify({"success": False, "error": "deistvenosti is always enabled"}), 400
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
            or fields.get("deistvenosti") is not True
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
        "deistvenosti": True,
    })
    save_data(current)

    # TTL вместо threading.Timer: Vercel может завершить функцию сразу после ответа.
    redis_command("SET", "cucumber:message_active", "1", "EX", 3)

    return jsonify({"success": True, "name": name})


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
CONSOLE_HTML = '\n<!DOCTYPE html>\n<html lang="ru">\n<head>\n<meta charset="UTF-8">\n<meta name="viewport" content="width=device-width, initial-scale=1">\n<title>Roblox Control</title>\n<style>\n:root {\n    color-scheme: dark;\n    --bg:#080a09;\n    --panel:#101411;\n    --line:#26342b;\n    --text:#edf5ef;\n    --muted:#84958a;\n    --green:#3ecf8e;\n    --soft:rgba(62,207,142,.11);\n    --red:#ff7777;\n}\n* { box-sizing:border-box; }\nbody {\n    margin:0;\n    min-height:100vh;\n    padding:32px 18px;\n    background:radial-gradient(ellipse at top,#122018 0,var(--bg) 48%);\n    color:var(--text);\n    font:14px/1.5 Arial,sans-serif;\n}\nbutton,input,textarea { font:inherit; }\n.wrap { width:min(1050px,100%); margin:auto; }\n.top {\n    display:flex;\n    justify-content:space-between;\n    align-items:center;\n    gap:16px;\n    margin-bottom:22px;\n}\n.brand { display:flex; align-items:center; gap:12px; }\n.logo {\n    width:42px;height:42px;\n    display:grid;place-items:center;\n    border:1px solid #315440;\n    border-radius:12px;\n    background:var(--soft);\n    color:var(--green);\n    font-size:20px;\n}\nh1 { margin:0;font-size:19px; }\n.sub,.muted { color:var(--muted);font-size:12px; }\n.pill {\n    padding:7px 11px;\n    border:1px solid var(--line);\n    border-radius:999px;\n    color:var(--muted);\n}\n.online { color:var(--green); }\n.grid {\n    display:grid;\n    grid-template-columns:310px minmax(0,1fr);\n    gap:16px;\n}\n.panel {\n    border:1px solid var(--line);\n    border-radius:15px;\n    background:linear-gradient(160deg,#121914,#0c100d);\n    overflow:hidden;\n}\n.panel-head {\n    display:flex;\n    justify-content:space-between;\n    align-items:center;\n    padding:16px 17px;\n    border-bottom:1px solid var(--line);\n}\n.panel-head h2 { margin:0;font-size:13px; }\n.count { color:var(--muted);font-size:12px; }\n.client-list { padding:9px;min-height:235px; }\n.client {\n    display:block;width:100%;\n    text-align:left;\n    cursor:pointer;\n    padding:12px;margin-bottom:7px;\n    border:1px solid transparent;\n    border-radius:10px;\n    color:var(--text);\n    background:transparent;\n}\n.client:hover { background:#ffffff08;border-color:var(--line); }\n.client.selected { background:var(--soft);border-color:#2c6947; }\n.client-name { display:block;font-weight:600;overflow-wrap:anywhere; }\n.client-id { display:block;color:var(--muted);font-size:11px;margin-top:3px; }\n.empty { padding:25px 13px;text-align:center;color:var(--muted); }\n.right-body { padding:18px; }\n.selected-label { color:var(--muted);font-size:12px; }\n.selected-name { min-height:28px;margin-top:3px;font-size:18px;font-weight:650; }\n.help { margin:6px 0 18px;color:var(--muted);font-size:12px; }\nlabel { display:block;margin:12px 0 7px;color:#b7c5bb;font-size:12px; }\ninput,textarea {\n    display:block;width:100%;\n    padding:12px 13px;\n    border:1px solid var(--line);\n    border-radius:10px;\n    outline:none;\n    color:var(--text);\n    background:#0b100d;\n}\ntextarea { min-height:115px;resize:vertical; }\ninput:focus,textarea:focus {\n    border-color:#387a53;\n    box-shadow:0 0 0 3px rgba(62,207,142,.08);\n}\n.actions { display:flex;flex-wrap:wrap;gap:9px;margin-top:12px; }\n.send {\n    padding:10px 16px;\n    border:1px solid #34764f;\n    border-radius:9px;\n    background:var(--soft);\n    color:var(--green);\n    font-weight:650;\n    cursor:pointer;\n}\n.send:hover { background:rgba(62,207,142,.17); }\n.send:disabled { opacity:.4;cursor:not-allowed; }\n.send-all { border-color:#526b5a;color:#c4d8ca; }\n.toggle {\n    display:flex;align-items:center;gap:9px;\n    margin-top:13px;color:#b7c5bb;font-size:12px;\n}\n.toggle input { width:16px;height:16px;accent-color:var(--green); }\n.log { margin-top:18px;border-top:1px solid var(--line);padding-top:14px; }\n.log-title { color:var(--muted);font-size:11px;text-transform:uppercase; }\n.log-list { display:grid;gap:7px;margin-top:9px;max-height:180px;overflow:auto; }\n.log-item { padding:8px 10px;border-radius:8px;background:#ffffff06;color:#c0cec4;font-size:12px;overflow-wrap:anywhere; }\n.log-item.error { color:var(--red); }\n.foot { margin-top:14px;color:#6f8075;text-align:center;font-size:11px; }\n.login {\n    max-width:400px;margin:70px auto;\n    padding:25px;border:1px solid var(--line);\n    border-radius:15px;background:var(--panel);\n}\n@media(max-width:720px) {\n    body { padding:20px 12px; }\n    .grid { grid-template-columns:1fr; }\n    .client-list { min-height:100px; }\n}\n</style>\n</head>\n<body>\n<div class="wrap">\n\n<header class="top">\n    <div class="brand">\n        <div class="logo">⌘</div>\n        <div>\n            <h1>Roblox Control</h1>\n            <div class="sub">CUCUMBER Administration</div>\n        </div>\n    </div>\n    <div class="pill online">● kill or load or set_fps if all then get or kill or load or set_fps</div>\n</header>\n\n{% if not authenticated %}\n\n<div class="login">\n    <h2>Authentication</h2>\n    <p class="sub">Enter administrator password</p>\n    <form method="POST">\n        <input type="password" name="password"\n               placeholder="Password" required>\n        <button class="send" style="width:100%;margin-top:10px">\n            LOGIN →\n        </button>\n    </form>\n    {% if error %}\n    <p style="color:#ff7777">{{ error }}</p>\n    {% endif %}\n</div>\n\n{% else %}\n\n<div class="grid">\n    <section class="panel">\n        <div class="panel-head">\n            <h2>Подключённые игроки</h2>\n            <span class="count" id="clientCount">0 online</span>\n        </div>\n        <div class="client-list" id="clientList">\n            <div class="empty">Ожидание игроков...</div>\n        </div>\n    </section>\n\n    <section class="panel">\n        <div class="panel-head">\n            <h2>Отправка сообщения</h2>\n            <span class="count">TEXT</span>\n        </div>\n\n        <div class="right-body">\n            <div class="selected-label">Выбранный игрок</div>\n            <div class="selected-name" id="selectedName">\n                Никто не выбран\n            </div>\n            <div class="help">\n                Сообщение будет отправлено выбранному игроку.\n            </div>\n\n            <label for="command">Command</label>\n            <input id="command" maxlength="50" value="kill or load or set_fps if all then get or kill or load or set_fps">\n\n            <label for="message">Текст сообщения</label>\n            <textarea id="message" maxlength="500"\n                placeholder="Напиши сообщение..."></textarea>\n\n            <label class="toggle">\n                <input type="checkbox" id="enabled" checked disabled>\n                deistvenosti\n            </label>\n\n            <div class="actions">\n                <button class="send" id="sendButton" disabled>\n                    Отправить\n                </button>\n                <button class="send send-all" id="sendAll">\n                    Всем\n                </button>\n            </div>\n\n            <div class="log">\n                <div class="log-title">События</div>\n                <div class="log-list" id="logList">\n                    <div class="log-item">Панель готова.</div>\n                </div>\n            </div>\n        </div>\n    </section>\n</div>\n\n<div class="foot">\n    CUCUMBER CONSOLE · Local administration panel\n</div>\n\n<script>\nconst clientList = document.getElementById("clientList");\nconst clientCount = document.getElementById("clientCount");\nconst selectedName = document.getElementById("selectedName");\nconst sendButton = document.getElementById("sendButton");\nconst sendAll = document.getElementById("sendAll");\nconst messageInput = document.getElementById("message");\nconst commandInput = document.getElementById("command");\nconst enabledInput = document.getElementById("enabled");\nconst logList = document.getElementById("logList");\n\nlet clients = [];\nlet selectedId = null;\nlet sending = false;\n\nfunction addLog(text, error = false) {\n    const item = document.createElement("div");\n    item.className = error ? "log-item error" : "log-item";\n    item.textContent = new Date().toLocaleTimeString() + " · " + text;\n    logList.prepend(item);\n\n    while (logList.children.length > 30)\n        logList.lastElementChild.remove();\n}\n\nfunction renderClients() {\n    clientCount.textContent = clients.length + " online";\n    clientList.replaceChildren();\n\n    if (!clients.length) {\n        clientList.innerHTML =\n            \'<div class="empty">Нет подключённых игроков.</div>\';\n        selectedId = null;\n        selectedName.textContent = "Никто не выбран";\n        sendButton.disabled = true;\n        return;\n    }\n\n    if (!clients.some(x => x.UserId === selectedId))\n        selectedId = null;\n\n    for (const user of clients) {\n        const button = document.createElement("button");\n        button.className = "client" +\n            (user.UserId === selectedId ? " selected" : "");\n\n        const name = document.createElement("span");\n        name.className = "client-name";\n        name.textContent = user.DisplayName + " (" + user.Name + ")";\n\n        const id = document.createElement("span");\n        id.className = "client-id";\n        id.textContent = "UserId: " + user.UserId;\n\n        button.append(name, id);\n\n        button.onclick = () => {\n            selectedId = user.UserId;\n            renderClients();\n        };\n\n        clientList.append(button);\n    }\n\n    const selected = clients.find(x => x.UserId === selectedId);\n    selectedName.textContent = selected\n        ? selected.DisplayName + " · " + selected.Name\n        : "Выбери игрока слева";\n\n    sendButton.disabled = !selected || sending;\n}\n\nasync function updatePlayers() {\n    try {\n        const response = await fetch("/Console_2347_CUCU/data");\n        if (!response.ok) throw new Error("Request failed");\n\n        const result = await response.json();\n        clients = Array.isArray(result.users) ? result.users : [];\n        renderClients();\n\n    } catch (error) {\n        addLog("Не удалось получить список игроков.", true);\n    }\n}\n\nasync function sendMessage(target) {\n    if (sending) return;\n\n    const text = messageInput.value.trim();\n    const command = commandInput.value.trim();\n\n    if (!text) {\n        addLog("Напиши текст сообщения.", true);\n        return;\n    }\n\n    if (!command) {\n        addLog("Укажи command.", true);\n        return;\n    }\n\n    if (target === null && !clients.length) {\n        addLog("Нет подключённых игроков.", true);\n        return;\n    }\n\n    sending = true;\n    sendButton.disabled = true;\n    sendAll.disabled = true;\n\n    try {\n        const response = await fetch("/Console_2347_CUCU/send", {\n            method: "POST",\n            headers: {"Content-Type": "application/json"},\n            body: JSON.stringify({\n                target_id: target,\n                command: command,\n                txt: text,\n                deistvenosti: enabledInput.checked\n            })\n        });\n\n        const result = await response.json();\n\n        if (!response.ok || !result.success)\n            throw new Error(result.error || "Send failed");\n\n        addLog(\n            target === null\n                ? "Сообщение отправлено всем."\n                : "Сообщение отправлено: " + result.name\n        );\n\n        messageInput.value = "";\n\n    } catch (error) {\n        addLog(error.message, true);\n    } finally {\n        sending = false;\n        sendAll.disabled = false;\n        renderClients();\n    }\n}\n\nsendButton.onclick = () => {\n    if (selectedId !== null)\n        sendMessage(selectedId);\n};\n\nsendAll.onclick = () => sendMessage(null);\n\nupdatePlayers();\nsetInterval(updatePlayers, 2000);\n</script>\n\n{% endif %}\n</div>\n</body>\n</html>\n'
