(() => {
    "use strict";

    const $ = (id) => document.getElementById(id);

    const clientList = $("clientList");
    const clientCount = $("clientCount");
    const playerSearch = $("playerSearch");
    const selectedName = $("selectedName");
    const sendButton = $("sendButton");
    const sendAll = $("sendAll");
    const messageInput = $("message");
    const commandInput = $("command");
    const enabledInput = $("enabled");
    const logList = $("logList");
    const detailsButton = $("detailsButton");
    const detailsPanel = $("detailsPanel");
    const detailsContent = $("detailsContent");

    let clients = [];
    let selectedId = null;
    let sending = false;
    let loadingPlayers = false;
    let loadingDetails = false;

    function addLog(message, error = false, duration = null) {
        const item = document.createElement("div");
        item.className = error ? "log-item error" : "log-item";
        const suffix = duration === null ? "" : ` (${Math.round(duration)} ms)`;
        item.textContent = `${new Date().toLocaleTimeString()} · ${message}${suffix}`;
        logList.prepend(item);

        while (logList.children.length > 30) {
            logList.lastElementChild.remove();
        }
    }

    async function apiFetch(url, options = {}) {
        const response = await fetch(url, {
            cache: "no-store",
            credentials: "same-origin",
            ...options
        });
    
        const text = await response.text();
    
        let result;
    
        try {
            result = JSON.parse(text);
        } catch {
            throw new Error(
                `HTTP ${response.status}: ${text.slice(0, 500)}`
            );
        }
    
        if (!response.ok || result.success === false) {
            throw new Error(result.error || `HTTP ${response.status}`);
        }
    
        return result;
    }

    function renderClients() {
        clientList.replaceChildren();

        if (!clients.length) {
            clientCount.textContent = "0 online";
            const empty = document.createElement("div");
            empty.className = "empty";
            empty.textContent = "Нет подключённых игроков.";
            clientList.append(empty);
            selectedId = null;
            selectedName.textContent = "Никто не выбран";
            sendButton.disabled = true;
            detailsButton.disabled = true;
            detailsPanel.classList.remove("open");
            return;
        }

        if (!clients.some((user) => user.UserId === selectedId)) {
            selectedId = null;
        }

        const search = playerSearch.value.toLowerCase().trim();
        const filtered = clients.filter((user) =>
            String(user.Name || "").toLowerCase().startsWith(search) ||
            String(user.DisplayName || "").toLowerCase().startsWith(search)
        );

        clientCount.textContent = `${filtered.length} / ${clients.length} online`;

        if (!filtered.length) {
            const empty = document.createElement("div");
            empty.className = "empty";
            empty.textContent = "Игрок не найден.";
            clientList.append(empty);
        }

        for (const user of filtered) {
            const button = document.createElement("button");
            button.className = "client" + (user.UserId === selectedId ? " selected" : "");
            button.type = "button";

            const name = document.createElement("span");
            name.className = "client-name";
            name.textContent = `${user.DisplayName} (${user.Name})`;

            const id = document.createElement("span");
            id.className = "client-id";
            id.textContent = `UserId: ${user.UserId}`;

            button.append(name, id);
            button.addEventListener("click", () => {
                selectedId = user.UserId;
                detailsPanel.classList.remove("open");
                detailsContent.textContent = "Нажми кнопку, чтобы загрузить данные.";
                renderClients();
            });
            clientList.append(button);
        }

        const selected = clients.find((user) => user.UserId === selectedId);
        selectedName.textContent = selected
            ? `${selected.DisplayName} · ${selected.Name}`
            : "Выбери игрока слева";

        sendButton.disabled = !selected || sending;
        detailsButton.disabled = !selected || loadingDetails;
    }

    async function updatePlayers() {
        if (loadingPlayers || document.hidden) return;
        loadingPlayers = true;

        try {
            const started = performance.now();
            const result = await apiFetch("/Console_2347_CUCU/data");
            clients = Array.isArray(result.users) ? result.users : [];
            renderClients();
            // Не засоряем лог успешным обновлением каждые 2 секунды.
        } catch (error) {
            addLog(`Не удалось получить список игроков: ${error.message}`, true);
        } finally {
            loadingPlayers = false;
        }
    }

    async function updateToggle() {
        try {
            const result = await apiFetch("/Console_2347_CUCU/state");
            enabledInput.checked = result.deistvenosti === true;
        } catch (error) {
            addLog(`Не удалось получить состояние deistvenosti: ${error.message}`, true);
        }
    }

    async function sendMessage(target) {
        if (sending) return;

        const txt = messageInput.value.trim();
        const command = commandInput.value.trim();

        if (!txt) return addLog("Напиши текст сообщения.", true);
        if (!command) return addLog("Укажи command.", true);
        if (target === null && !clients.length) {
            return addLog("Нет подключённых игроков.", true);
        }

        sending = true;
        sendButton.disabled = true;
        sendAll.disabled = true;
        const started = performance.now();

        try {
            const result = await apiFetch("/Console_2347_CUCU/send", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                    target_id: target,
                    command,
                    txt,
                    deistvenosti: enabledInput.checked
                })
            });

            addLog(
                target === null
                    ? "Сообщение отправлено всем."
                    : `Сообщение отправлено: ${result.name}`,
                false,
                performance.now() - started
            );
            messageInput.value = "";
        } catch (error) {
            addLog(error.message, true, performance.now() - started);
        } finally {
            sending = false;
            sendAll.disabled = false;
            renderClients();
        }
    }

    async function showDetails() {
        if (selectedId === null || loadingDetails) return;

        loadingDetails = true;
        detailsButton.disabled = true;
        detailsPanel.classList.add("open");
        detailsContent.textContent = "Загрузка...";

        try {
            const result = await apiFetch(
                `/Console_2347_CUCU/player/${encodeURIComponent(selectedId)}`
            );

            detailsContent.replaceChildren();

            const details = result.details || {};
            const selected = clients.find((user) => String(user.UserId) === String(selectedId)) || {};
            const userId = details.UserId || selected.UserId || selectedId;

            const addDetail = (key, value, isLink = false) => {
                const row = document.createElement("div");
                row.className = "detail-row";
                const label = document.createElement("div");
                label.className = "detail-key";
                label.textContent = key;
                let content;
                if (isLink) {
                    content = document.createElement("a");
                    content.href = `https://www.roblox.com/users/${encodeURIComponent(userId)}/profile`;
                    content.target = "_blank";
                    content.rel = "noopener noreferrer";
                    content.textContent = "Открыть профиль ↗";
                } else {
                    content = document.createElement("div");
                    content.textContent = value === undefined || value === null || value === "" ? "—" : String(value);
                }
                content.className = "detail-value";
                row.append(label, content);
                detailsContent.append(row);
            };

            addDetail("DisplayName", details.DisplayName || selected.DisplayName || "—");
            addDetail("UserId", userId);
            addDetail("Game", details.Game);
            addDetail("Профиль Roblox", null, true);
            addDetail("Executor", details.Executor);
            addDetail("DOP1", details.DOP1);
            addDetail("DOP2", details.DOP2);
        } catch (error) {
            detailsContent.textContent = error.message;
            addLog(`Не удалось загрузить дополнительные данные: ${error.message}`, true);
        } finally {
            loadingDetails = false;
            detailsButton.disabled = selectedId === null;
        }
    }

    playerSearch.addEventListener("input", renderClients);
    sendButton.addEventListener("click", () => {
        if (selectedId !== null) sendMessage(selectedId);
    });
    sendAll.addEventListener("click", () => sendMessage(null));
    detailsButton.addEventListener("click", showDetails);

    enabledInput.addEventListener("change", async () => {
        const value = enabledInput.checked;
        enabledInput.disabled = true;

        try {
            const result = await apiFetch("/Console_2347_CUCU/toggle", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ deistvenosti: value })
            });
            addLog(`deistvenosti = ${result.deistvenosti}`);
        } catch (error) {
            enabledInput.checked = !value;
            addLog(`Ошибка сохранения deistvenosti: ${error.message}`, true);
        } finally {
            enabledInput.disabled = false;
        }
    });

    updateToggle();
    updatePlayers();
    window.setInterval(updatePlayers, 2000);

    document.addEventListener("visibilitychange", () => {
        if (!document.hidden) updatePlayers();
    });
})();
