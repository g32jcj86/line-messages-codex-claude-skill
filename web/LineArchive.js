"use strict";

(() => {
    const PAGE = 160;
    const state = { data: null, strChatId: "", strMode: "chats", strFilter: "all", strChatQuery: "", strMessageQuery: "", iHit: 0, hits: [], isSyncing: false, gallery: [], iImage: 0 };
    let pageRequest = 0, listRequest = 0;
    let searchTimer = 0, listTimer = 0;
    let isLoading = false, isPaging = false;
    let visibleChats = null;
    async function queryChats() {
        const request = ++listRequest;
        const query = state.strChatQuery, mode = state.strMode;
        if (!query && mode === "chats") { visibleChats = null; renderChats(); return; }
        try {
            const result = await hostCall("viewer_chats", { query, mode });
            if (request !== listRequest) { return; }
            visibleChats = result.map(chat => ({ ...chat, messages: findChat(chat.chat_id)?.messages }));
            renderChats();
        } catch (error) { if (request === listRequest) { toast(error.message || "查詢失敗，請重試"); } }
    }
    // isQuiet：背景更新，保留目前畫面，內容沒變就不重畫。
    async function queryMessages(offset = 0, focus = null, isQuiet = false) {
        const chat = currentChat();
        if (!chat || (isQuiet && isPaging)) { return; }
        const request = isQuiet ? pageRequest : ++pageRequest;
        const query = state.strMessageQuery, mode = state.strMode;
        const container = byId("messages");
        if (!isQuiet) {
            isPaging = true;
            state.hits = [];
            byId("previousHit").disabled = byId("nextHit").disabled = true;
            byId("chatTitle").textContent = chat.name;
            setAvatar(byId("headerAvatar"), chat.name, chat.avatar);
            byId("chatSubtitle").textContent = "已保存 " + savedCount(chat).toLocaleString() + " 則";
            renderProgress();
            byId("searchCount").textContent = query ? "正在搜尋全部紀錄…" : "";
            container.replaceChildren(make("div", "list-empty", "正在讀取紀錄…"));
        }
        try {
            const page = await hostCall("viewer_messages", { chat_id: chat.chat_id, query, mode, offset, limit: PAGE, ceiling: offset ? chat.page?.ceiling : null });
            if (request !== pageRequest) { return; }
            if (isQuiet && JSON.stringify(page.messages) === JSON.stringify(chat.messages)) { return; }
            const isAtBottom = container.scrollHeight - container.scrollTop - container.clientHeight < 40;
            chat.messages = page.messages;
            chat.page = page;
            if (!isQuiet) { state.iHit = focus === "last" ? Math.max(0, page.messages.length - 1) : 0; }
            renderConversation(isQuiet ? isAtBottom : offset === 0 && !query);
            if (!isQuiet && query && state.hits.length) { moveHit(0); }
            if (!byId("infoPanel").hidden) { renderInfo(); }
        } catch (error) {
            if (request !== pageRequest || isQuiet) { return; }
            const retry = make("button", "load-older", "讀取失敗，按此重試");
            retry.addEventListener("click", () => queryMessages(offset, focus));
            container.replaceChildren(retry);
            toast(error.message || "讀取失敗");
        } finally { if (!isQuiet && request === pageRequest) { isPaging = false; } }
    }
    const COLORS = ["", "tone-1", "tone-2", "tone-3"];
    const EVENTS = { content_changed: "觀察到內容變更", revision_changed: "來源修訂編號變動，未觀察到文字差異", source_missing: "本機來源已找不到此訊息（原因未確認）", source_reappeared: "本機來源重新出現", unsent_confirmed: "來源明確標示訊息已收回" };
    let iToastTimer = 0;
    let liveProgress = null;
    let progressPending = false;
    let fileTypes = [];
    function mergeProgressChats() {
        if (!state.data) { return; }
        for (const item of liveProgress?.chat_progress || []) {
            if (!state.data.chats.some(chat => chat.chat_id === item.chat_id)) {
                state.data.chats.push({ chat_id: item.chat_id, name: item.name, type: item.type || state.data.catalog?.find(entry => entry.name === item.name)?.type || 'personal',
                    tracking: true, latestTime: 0, local_count: item.saved || 0 });
            }
        }
    }
    const STAGES = { waiting: "等待同步", messages: "匯入訊息", reconcile: "核對歷史", media: "處理圖片與附件", export: "整理畫面", complete: "同步完成", failed: "同步失敗，稍後重試" };
    function savedCount(chat) {
        const item = liveProgress?.chat_progress?.find(entry => entry.chat_id === chat.chat_id);
        return item?.saved ?? chat.local_count;
    }
    function fillProgress(node, item) {
        node.replaceChildren();
        if (!item) { node.hidden = true; return; }
        node.hidden = false;
        const total = item.total;
        const processed = Math.max(0, Number(item.processed) || 0);
        let text = STAGES[item.stage] || "準備同步";
        if (item.stage === "messages" && Number.isFinite(total)) {
            const percent = total > 0 ? Math.min(100, processed / total * 100) : 0;
            text += " · 本次 " + processed.toLocaleString() + " / " + total.toLocaleString() + " 則（" + percent.toFixed(1) + "%）";
            node.append(make("span", "", text));
            const bar = make("progress"); bar.max = 100; bar.value = percent;
            bar.setAttribute("aria-label", "本次訊息匯入進度"); node.append(bar);
        } else { node.append(make("span", "", text)); }
        node.append(make("small", "", "已保存 " + (Number(item.saved) || 0).toLocaleString() + " 則"));
    }
    function renderProgress() {
        const entries = liveProgress?.chat_progress || [];
        document.querySelectorAll(".chat-progress").forEach(node => fillProgress(node, entries.find(item => item.chat_id === node.dataset.chatId)));
        const item = entries.find(entry => entry.chat_id === state.strChatId);
        fillProgress(byId("chatProgress"), item);
        if (item && currentChat()) { byId("chatSubtitle").textContent = "已保存 " + savedCount(currentChat()).toLocaleString() + " 則"; }
    }
    async function refreshProgress() {
        if (!window.LINE_ARCHIVE_HOST_READY || progressPending) { return; }
        progressPending = true;
        try {
            const progress = await hostCall("get_progress");
            if (progress.updated_at_ms === liveProgress?.updated_at_ms) { return; }
            liveProgress = progress;
            if (progress.state === "running") { loadData(); }
            if (!state.data) { return; }
            mergeProgressChats();
            renderChats();
            renderProgress();
            renderStatus();
        } catch (_) { /* A temporary read failure must not erase existing records. */ }
        finally { progressPending = false; }
    }

    function byId(strId) { return document.getElementById(strId); }
    function make(strTag, strClass = "", strText = "") {
        const node = document.createElement(strTag);
        if (strClass) { node.className = strClass; }
        if (strText) { node.textContent = strText; }
        return node;
    }
    function findChat(strChatId) { return state.data?.chats.find(chat => chat.chat_id === strChatId); }
    function currentChat() { return findChat(state.strChatId); }
    function formatTime(iTimestamp, hasDate = false) {
        if (!iTimestamp) { return "尚無紀錄"; }
        return new Intl.DateTimeFormat("zh-TW", { timeZone: "Asia/Taipei", ...(hasDate ? { year: "numeric", month: "2-digit", day: "2-digit" } : {}), hour: "2-digit", minute: "2-digit", hour12: false }).format(new Date(iTimestamp));
    }
    function formatDate(iTimestamp) {
        return new Intl.DateTimeFormat("zh-TW", { timeZone: "Asia/Taipei", year: "numeric", month: "long", day: "numeric", weekday: "short" }).format(new Date(iTimestamp || 0));
    }
    function initials(strName) { return Array.from(strName || "?").slice(0, 2).join(""); }
    function setAvatar(node, strName, strPath) {
        node.replaceChildren(document.createTextNode(initials(strName)));
        if (typeof strPath !== "string" || !/^data\/avatars\/[a-f0-9]{64}\.(png|jpg|gif|webp)$/i.test(strPath)) { return; }
        const image = make("img", "avatar-image");
        image.src = "../" + strPath;
        image.alt = strName || "大頭照";
        image.addEventListener("error", () => image.remove());
        node.append(image);
    }
    function renderCatalog() {
        const list = byId("catalogList");
        list.replaceChildren();
        const strQuery = byId("catalogSearch").value.trim().toLocaleLowerCase();
        const selected = new Set(splitNames(byId("settingNames").value));
        const catalog = state.data.catalog || state.data.chats;
        const counts = new Map();
        catalog.forEach(item => counts.set(item.name, (counts.get(item.name) || 0) + 1));
        catalog.filter(item => !strQuery || item.name.toLocaleLowerCase().includes(strQuery)).forEach(item => {
            const label = make("label", "catalog-option");
            const input = make("input");
            input.type = "checkbox";
            input.checked = selected.has(item.name);
            input.disabled = counts.get(item.name) > 1;
            input.addEventListener("change", () => {
                const names = new Set(splitNames(byId("settingNames").value));
                if (input.checked) { names.add(item.name); } else { names.delete(item.name); }
                byId("settingNames").value = [...names].join("\n");
            });
            label.append(input, make("span", "", item.name + (input.disabled ? "（同名，需先在 LINE 區分名稱）" : "")));
            list.append(label);
        });
        if (!list.children.length) { list.append(make("p", "field-help", "沒有符合的可選對象；請先同步更新名稱清單。")); }
    }
    const fileExtensions = () => splitNames(byId("settingFiles").value.toLowerCase()).map(strName => strName.replace(/^[*.]+/, "")).filter(Boolean);
    function renderFileTypes() {
        const selected = new Set(fileExtensions());
        byId("fileTypeList").replaceChildren(...fileTypes.map(([strType, iCount]) => {
            const label = make("label", "catalog-option"), input = make("input");
            input.type = "checkbox";
            input.checked = selected.has(strType);
            input.addEventListener("change", () => {
                const types = new Set(fileExtensions());
                if (input.checked) { types.add(strType); } else { types.delete(strType); }
                byId("settingFiles").value = [...types].join(", ");
            });
            label.append(input, make("span", "", strType + "（" + iCount + " 個）"));
            return label;
        }));
    }
    function applyIcons() {
        function icon(strKind) {
            const image = make("img", "ui-icon");
            image.src = "assets/icons/" + strKind + ".png";
            image.alt = "";
            image.setAttribute("aria-hidden", "true");
            return image;
        }
        [["[data-mode='chats'] .icon", "chat"], ["[data-mode='images'] .icon", "image"], ["[data-mode='changes'] .icon", "history"], ["#settingsButton .icon", "settings"], ["#syncButton", "refresh"], ["#conversationSearchButton", "search"], ["#infoButton", "info"], [".search-box > span", "search"], ["#previousHit", "up"], ["#nextHit", "down"], [".empty-logo", "app"]].forEach(([strSelector, strKind]) => {
            const node = document.querySelector(strSelector);
            if (node) { node.replaceChildren(icon(strKind)); }
        });
        document.querySelectorAll(".icon-button[data-close-dialog], #closeSearch, #closeInfo").forEach(node => node.replaceChildren(icon("close")));
        document.querySelector(".brand").replaceChildren(icon("app"), make("span", "", "LOCAL"));
        byId("jumpLatest").replaceChildren(icon("down"));
    }
    function messageText(message) {
        if (message.state === "unsent") { return "已收回的訊息"; }
        if (message.kind === 14) { return "[檔案] " + (message.fileName || "未提供檔名"); }
        if (message.text) { return message.text; }
        if (message.kind === 2 && message.video?.state === "too_long") { return "[影片超過 15 秒]"; }
        return ({ 1: "[圖片]", 2: "[影片]", 3: "[語音]", 7: "[貼圖]", 14: "[檔案]" })[message.kind] || "[其他訊息]";
    }
    function searchableText(message) { return messageText(message) + "\n" + (message.ocrText || ""); }
    function toast(strText) {
        byId("toast").textContent = strText;
        byId("toast").hidden = false;
        clearTimeout(iToastTimer);
        iToastTimer = setTimeout(() => { byId("toast").hidden = true; }, 6000);
    }
    function putHighlighted(node, strText, strQuery) {
        const strValue = String(strText || "");
        const strNeedle = strQuery.trim().toLocaleLowerCase();
        if (!strNeedle) { node.append(document.createTextNode(strValue)); return; }
        const strLower = strValue.toLocaleLowerCase();
        let iPosition = 0;
        let iMatch = strLower.indexOf(strNeedle);
        while (iMatch >= 0) {
            node.append(document.createTextNode(strValue.slice(iPosition, iMatch)));
            node.append(make("mark", "", strValue.slice(iMatch, iMatch + strNeedle.length)));
            iPosition = iMatch + strNeedle.length;
            iMatch = strLower.indexOf(strNeedle, iPosition);
        }
        node.append(document.createTextNode(strValue.slice(iPosition)));
    }
    function putLinkedText(node, strText, strQuery) {
        const strValue = String(strText || "");
        const matches = strValue.matchAll(/https?:\/\/[^\s<>"，。！？、；：）」』】》]+/gi);
        let iPosition = 0;
        for (const match of matches) {
            const strUrl = match[0].replace(/[.,!?;:]+$/g, "");
            putHighlighted(node, strValue.slice(iPosition, match.index), strQuery);
            let isAllowed = false;
            try {
                const parsed = new URL(strUrl);
                isAllowed = ["http:", "https:"].includes(parsed.protocol) && Boolean(parsed.hostname) && !parsed.username && !parsed.password && !strUrl.includes("\\");
            } catch { /* 無效網址保留為一般文字。 */ }
            if (isAllowed) {
                const link = make("a", "message-link");
                link.href = strUrl;
                link.rel = "noopener noreferrer";
                link.title = "使用預設瀏覽器開啟，開啟前會提示確認";
                putHighlighted(link, strUrl, strQuery);
                link.addEventListener("click", async event => {
                    event.preventDefault();
                    try { await hostCall("open_external", { url: strUrl }); }
                    catch (error) { toast(error.message || "無法開啟外部網站"); }
                });
                node.append(link);
            } else { putHighlighted(node, strUrl, strQuery); }
            iPosition = match.index + strUrl.length;
        }
        putHighlighted(node, strValue.slice(iPosition), strQuery);
    }
    function emojiImage(strPath, strAlt, strClass = "inline-emoji") {
        if (typeof strPath !== "string" || !/^data\/emojis\/[a-f0-9]{64}\.(png|jpg|gif|webp)$/.test(strPath)) { return null; }
        const image = make("img", strClass);
        image.src = "../" + strPath;
        image.alt = strAlt;
        image.title = strAlt;
        image.addEventListener("error", () => image.replaceWith(document.createTextNode(strAlt)));
        return image;
    }
    function putEmojiText(node, strText, strQuery, emojis = [], hasLinks = true) {
        const strValue = String(strText || "");
        const append = hasLinks ? putLinkedText : putHighlighted;
        let iPosition = 0;
        for (const item of [...emojis].sort((first, second) => first.start - second.start)) {
            if (!Number.isSafeInteger(item.start) || !Number.isSafeInteger(item.end) || item.start < iPosition || item.end <= item.start || item.end > strValue.length || item.alt !== strValue.slice(item.start, item.end)) { continue; }
            const image = emojiImage(item.path, item.alt);
            if (!image) { continue; }
            append(node, strValue.slice(iPosition, item.start), strQuery);
            node.append(image);
            iPosition = item.end;
        }
        append(node, strValue.slice(iPosition), strQuery);
    }
    async function loadData(isManual = false) {
        // 前一次載入還沒回來就等它，不重新開始。
        if (isLoading) { return; }
        isLoading = true;
        try {
            const data = await hostCall("viewer_bootstrap");
            const isFirst = !state.data;
            data.chats.forEach(chat => {
                const old = findChat(chat.chat_id);
                chat.messages = old?.messages;
                chat.page = old?.page;
            });
            state.data = data;
            liveProgress = data.status;
            mergeProgressChats();
            if (!currentChat()) { state.strChatId = data.chats[0]?.chat_id || ""; }
            renderStatus();
            queryChats();
            const offset = currentChat()?.page?.offset || 0;
            if (isFirst) { queryMessages(); }
            else if (!offset && !state.strMessageQuery && currentChat()?.page) { queryMessages(0, null, true); }
            if (isManual) { toast("已重新載入本機紀錄"); }
        } catch (error) {
            toast(error.message || "無法讀取本機紀錄，請重試");
            if (!state.data) {
                const retry = make("button", "load-older", "無法讀取紀錄，按此重試");
                retry.addEventListener("click", () => loadData());
                byId("chatList").replaceChildren(retry);
            }
        } finally { isLoading = false; }
    }
    function renderStatus() {
        const status = liveProgress || state.data.status;
        const isWarning = ["retrying", "paused"].includes(status.state);
        byId("syncLight").classList.toggle("warning", isWarning);
        byId("syncTitle").textContent = (state.isSyncing || status.state === "syncing") ? "正在同步本機 LINE…已保存的內容可先查看" : status.state === "retrying" ? "同步未完成 · 顯示已保存資料" : status.state === "paused" ? "背景記錄已暫停" : "已同步";
        byId("syncTime").textContent = formatTime(status.updated_at_ms, true);
    }
    function renderChats() {
        if (!state.data) { return; }
        const list = byId("chatList");
        list.replaceChildren();
        const strQuery = state.strChatQuery.toLocaleLowerCase();
        const chats = (visibleChats || state.data.chats).filter(chat => {
            const isGroup = ["group", "multi", "open"].includes(chat.type);
            return state.strFilter === "all" || (state.strFilter === "group") === isGroup;
        });
        byId("chatCount").textContent = String(state.data.chats.length);
        chats.forEach((chat, iIndex) => {
            const button = make("button", "chat-row" + (chat.chat_id === state.strChatId ? " selected" : ""));
            button.setAttribute("role", "option");
            button.setAttribute("aria-selected", String(chat.chat_id === state.strChatId));
            button.setAttribute("aria-label", chat.name);
            const avatar = make("span", "avatar " + COLORS[iIndex % COLORS.length], initials(chat.name));
            setAvatar(avatar, chat.name, chat.avatar);
            const copy = make("span", "chat-row-copy");
            const top = make("span", "chat-row-top");
            top.append(make("strong", "", chat.name), make("time", "", chat.latestTime ? new Intl.DateTimeFormat("zh-TW", { month: "2-digit", day: "2-digit", timeZone: "Asia/Taipei" }).format(new Date(chat.latestTime)) : ""));
            const loaded = chat.messages || [];
            const recent = (strQuery && loaded.find(message => searchableText(message).toLocaleLowerCase().includes(strQuery))) || loaded[loaded.length - 1] || chat.last || { text: "尚無訊息", emojis: [] };
            const preview = make("span", "preview");
            const isOCR = strQuery && !messageText(recent).toLocaleLowerCase().includes(strQuery) && (recent.ocrText || "").toLocaleLowerCase().includes(strQuery);
            const strPreview = isOCR ? "[OCR] " + recent.ocrText : messageText(recent);
            const iMatch = strQuery ? strPreview.toLocaleLowerCase().indexOf(strQuery) : -1;
            const iStart = Math.max(0, iMatch - 12);
            const iPrefix = iStart ? 1 : 0;
            const emojis = isOCR ? [] : (recent.emojis || []).filter(item => item.start >= iStart && item.end <= iStart + 100).map(item => ({ ...item, start: item.start - iStart + iPrefix, end: item.end - iStart + iPrefix }));
            putEmojiText(preview, (iStart ? "…" : "") + strPreview.slice(iStart, iStart + 100), state.strChatQuery, emojis, false);
            copy.append(top, preview);
            const metadata = make("span", "row-meta");
            metadata.append(make("span", "tracking-pill" + (chat.tracking ? "" : " paused"), chat.tracking ? "● 記錄中" : "○ 已停止追蹤"), make("span", "", savedCount(chat).toLocaleString() + " 則本機紀錄"));
            if (strQuery) { metadata.append(make("span", "chat-match-count", (chat.matchCount || 0).toLocaleString() + " 筆符合")); }
            copy.append(metadata);
            const progress = make("span", "chat-progress"); progress.dataset.chatId = chat.chat_id;
            fillProgress(progress, liveProgress?.chat_progress?.find(item => item.chat_id === chat.chat_id));
            copy.append(progress);
            button.append(avatar, copy);
            button.addEventListener("click", () => selectChat(chat.chat_id));
            list.append(button);
        });
        if (!chats.length) { list.append(make("div", "list-empty", "找不到符合的已記錄對話")); }
    }
    function selectChat(strChatId) {
        state.strChatId = strChatId;
        state.strMessageQuery = state.strChatQuery;
        byId("messageSearch").value = state.strMessageQuery;
        byId("conversationSearchBar").hidden = !state.strMessageQuery;
        renderChats();
        queryMessages();
    }
    function safeImagePath(strPath) {
        return typeof strPath === "string" && /^data\/images\/[a-f0-9]{64}\.(png|jpg|jpeg|gif|webp)$/i.test(strPath) ? strPath : "";
    }
    function bestImage(message) { return message.images.find(image => image.isCurrent !== false && image.role === "original_image") || message.images.find(image => image.isCurrent !== false) || message.images[0]; }
    function showImage() {
        const entry = state.gallery[state.iImage];
        if (!entry) { return; }
        byId("fullImage").src = "../" + safeImagePath(entry.image.path);
        byId("imageCaption").textContent = formatTime(entry.message.time, true) + (entry.image.role === "original_image" ? "" : " · 只有縮圖，在電腦版 LINE 點開這張圖就會補上原圖");
        byId("imageCounter").textContent = (state.iImage + 1) + " / " + state.gallery.length;
        byId("previousImage").disabled = state.iImage === 0;
        byId("nextImage").disabled = state.iImage === state.gallery.length - 1;
    }
    function moveImage(iDelta) {
        state.iImage = Math.max(0, Math.min(state.gallery.length - 1, state.iImage + iDelta));
        showImage();
    }
    function openImage(message, image) {
        if (!safeImagePath(image.path)) { return; }
        state.gallery = (currentChat()?.messages || []).filter(item => item.state !== "unsent" && bestImage(item)).map(item => ({ message: item, image: bestImage(item) }));
        let iIndex = state.gallery.findIndex(entry => entry.message.id === message.id);
        if (iIndex < 0) {
            state.gallery.push({ message, image });
            state.gallery.sort((a, b) => (a.message.time || 0) - (b.message.time || 0));
            iIndex = state.gallery.findIndex(entry => entry.message.id === message.id);
        } else { state.gallery[iIndex] = { message, image }; }
        state.iImage = iIndex;
        showImage();
        if (!byId("imageDialog").open) { byId("imageDialog").showModal(); }
    }
    function addMessage(container, message) {
        const hasHit = state.strMessageQuery && searchableText(message).toLocaleLowerCase().includes(state.strMessageQuery.toLocaleLowerCase());
        const row = make("div", "message-row" + (message.isSelf === true ? " own" : "") + (hasHit ? " highlight" : ""));
        row.dataset.messageId = message.id;
        const body = make("div", "message-body");
        if (message.isSelf !== true) {
            const avatar = make("span", "avatar message-avatar");
            setAvatar(avatar, message.sender, message.avatar);
            row.append(avatar);
            body.append(make("div", "message-sender", message.sender || "發話者未辨識"));
        }
        const line = make("div", "bubble-line");
        const bubble = make("div", "bubble");
        if (message.state === "unsent") {
            bubble.classList.add("notice-bubble");
            bubble.textContent = "此訊息已收回";
        } else if (message.kind === 2 && message.video?.path && /^data\/videos\/[a-f0-9]{64}\.(mp4|webm)$/i.test(message.video.path)) {
            const video = make("video", "message-video");
            video.src = "../" + message.video.path;
            video.controls = true;
            video.preload = "metadata";
            bubble.append(video);
        } else if (message.kind === 7 && typeof message.sticker === "string" && /^data\/stickers\/[a-f0-9]{64}\.(png|jpg|gif|webp)$/i.test(message.sticker)) {
            bubble.classList.add("sticker-bubble");
            const sticker = make("img", "sticker-image");
            sticker.src = "../" + message.sticker;
            sticker.alt = "已保存的 LINE 貼圖";
            sticker.loading = "lazy";
            bubble.append(sticker);
        } else if ((message.kind === 1 || message.kind === 14) && bestImage(message)) {
            const image = bestImage(message);
            const strPath = safeImagePath(image.path);
            bubble.classList.add("image-bubble");
            const picture = make("img", "message-image");
            picture.src = "../" + strPath;
            picture.alt = image.role === "original_image" ? "已保存的原圖" : "已保存的縮圖";
            picture.loading = "lazy";
            picture.tabIndex = 0;
            picture.addEventListener("click", () => openImage(message, image));
            picture.addEventListener("keydown", event => { if (event.key === "Enter") { openImage(message, image); } });
            bubble.append(picture);
        } else {
            putEmojiText(bubble, messageText(message), state.strMessageQuery, message.emojis || []);
            if (message.hasFile) {
                const open = make("button", "message-state-label", "開啟所在資料夾");
                open.addEventListener("click", () => hostCall("show_file", { message_id: message.id }).catch(error => toast(error.message)));
                bubble.append(make("br"), open);
            }
        }
        line.append(bubble, make("time", "message-time", formatTime(message.time)));
        body.append(line);
        if (message.reactions?.length) {
            const reactions = make("div", "message-reactions");
            message.reactions.forEach(item => {
                const chip = make("span", "reaction-chip");
                const strLabel = item.text || "表情回應";
                chip.title = strLabel + " · " + item.count + " 人";
                chip.append(emojiImage(item.path, strLabel, "reaction-emoji") || document.createTextNode(strLabel));
                if (item.count > 1) { chip.append(make("small", "", String(item.count))); }
                reactions.append(chip);
            });
            body.append(reactions);
        }
        if (message.ocrText) {
            const details = make("details", "ocr-text");
            details.append(make("summary", "", "OCR"));
            const words = make("div");
            putLinkedText(words, message.ocrText, state.strMessageQuery);
            details.append(words);
            if (hasHit && message.ocrText.toLocaleLowerCase().includes(state.strMessageQuery.toLocaleLowerCase())) { details.open = true; }
            body.append(details);
        }
        if (message.state !== "normal" || message.version > 1) {
            const note = make("div", "message-note");
            const strNote = message.state === "unsent" ? "已收回" : message.state === "source_missing" ? "來源缺漏" : message.state === "revision_observed" ? "來源修訂" : "已修改";
            const badge = make("button", "message-state-label", strNote);
            badge.addEventListener("click", () => openHistory(message));
            note.append(badge);
            body.append(note);
        }
        row.append(body);
        container.append(row);
    }
    function renderConversation(isJumpLatest) {
        const chat = currentChat();
        const page = chat.page;
        const container = byId("messages");
        const iOldTop = container.scrollTop;
        byId("rangeLabel").textContent = formatTime(chat.messages[0]?.time, true).split(" ")[0] + " — " + formatTime(chat.latestTime, true).split(" ")[0];
        container.replaceChildren();
        state.hits = state.strMessageQuery ? chat.messages.filter(message => searchableText(message).toLocaleLowerCase().includes(state.strMessageQuery.toLocaleLowerCase())) : [];
        state.iHit = Math.max(0, Math.min(state.iHit, state.hits.length - 1));
        byId("searchCount").textContent = !state.strMessageQuery ? "" : page.total ? "第 " + (page.total - page.offset - page.messages.length + state.iHit + 1) + " / 共 " + page.total.toLocaleString() + " 筆" : "0 / 0 筆";
        const navigation = make("div", "page-navigation");
        if (page.hasMore) {
            const older = make("button", "load-older", "↑ 較早一頁");
            older.addEventListener("click", () => queryMessages(page.offset + PAGE)); navigation.append(older);
        }
        navigation.append(make("span", "", "第 " + (Math.floor(page.offset / PAGE) + 1) + " 頁 · 共 " + page.total.toLocaleString() + (state.strMessageQuery ? " 筆符合" : " 則")));
        if (page.offset > 0) {
            const newer = make("button", "load-newer", "較新一頁 ↓");
            newer.addEventListener("click", () => queryMessages(Math.max(0, page.offset - PAGE))); navigation.append(newer);
        }
        container.append(navigation);
        byId("previousHit").disabled = byId("nextHit").disabled = page.total < 2;
        if (state.strMode === "images") {
            const gallery = make("div", "gallery");
            chat.messages.forEach(message => {
                const image = bestImage(message);
                const button = make("button", "gallery-card");
                button.dataset.messageId = message.id;
                const picture = make("img");
                picture.src = "../" + safeImagePath(image.path);
                picture.alt = "已保存的聊天圖片";
                picture.loading = "lazy";
                button.append(picture, make("small", "", formatTime(message.time, true) + " · " + (image.role === "original_image" ? "原圖" : "縮圖") + (message.state === "unsent" ? " · 收回前留存" : "")));
                button.addEventListener("click", () => openImage(message, image));
                gallery.append(button);
            });
            container.append(gallery.childElementCount ? gallery : make("div", "list-empty", "此對話尚未保存圖片"));
        } else {
            let strPreviousDate = "";
            chat.messages.forEach(message => {
                const strDate = formatDate(message.time);
                if (strDate !== strPreviousDate) {
                    const marker = make("div", "date-marker");
                    marker.append(make("span", "", strDate));
                    container.append(marker);
                    strPreviousDate = strDate;
                }
                addMessage(container, message);
            });
            if (state.hits.length) {
                const strFocusedId = state.hits[state.iHit].id;
                Array.from(container.querySelectorAll(".message-row")).find(row => row.dataset.messageId === strFocusedId)?.classList.add("focused");
            }
            if (!chat.messages.length) { container.append(make("div", "list-empty", state.strMode === "changes" ? "目前沒有觀察到的訊息異動。開始記錄前的修改無法回溯。" : "沒有符合的訊息")); }
        }
        if (state.strMode === "images" && state.hits.length) {
            const strFocusedId = state.hits[state.iHit].id;
            Array.from(container.querySelectorAll(".gallery-card")).find(row => row.dataset.messageId === strFocusedId)?.classList.add("focused");
        }
        container.scrollTop = isJumpLatest ? container.scrollHeight : iOldTop;
    }
    function moveHit(iStep) {
        if (!state.hits.length) { return; }
        if (iStep) {
            const page = currentChat().page;
            if (state.iHit + iStep < 0) {
                queryMessages(page.hasMore ? page.offset + PAGE : 0, "last");
                return;
            }
            if (state.iHit + iStep >= state.hits.length) {
                queryMessages(page.offset > 0 ? Math.max(0, page.offset - PAGE) : Math.floor((page.total - 1) / PAGE) * PAGE);
                return;
            }
        }
        state.iHit = (state.iHit + iStep + state.hits.length) % state.hits.length;
        const message = state.hits[state.iHit];
        renderConversation(false);
        const row = Array.from(byId("messages").querySelectorAll(".message-row, .gallery-card")).find(node => node.dataset.messageId === message.id);
        if (row) { row.classList.add("focused"); row.scrollIntoView({ block: "center" }); }
    }
    function openHistory(message) {
        const content = byId("historyContent");
        content.replaceChildren();
        message.versions.forEach(version => {
            const card = make("section", "version-card");
            const words = make("p");
            putEmojiText(words, version.text || (version.kind === 1 ? "[圖片訊息]" : message.state === "unsent" ? "[此版本未取得收回前原文]" : "[非文字訊息]"), "", version.emojis || []);
            card.append(make("header", "", "版本 " + version.version + " · 觀察於 " + formatTime(version.observedAt, true)), words);
            content.append(card);
        });
        message.events.forEach(event => content.append(make("div", "event-entry", formatTime(event.time, true) + "　" + (EVENTS[event.type] || "狀態更新"))));
        message.images.forEach(image => {
            const button = make("button", "secondary-button", "檢視已保存" + (image.role === "original_image" ? "原圖" : "縮圖"));
            button.addEventListener("click", () => openImage(message, image));
            content.append(button);
        });
        byId("historyDialog").showModal();
    }
    function renderInfo() {
        const chat = currentChat();
        if (!chat?.page) { return; }
        const content = byId("infoContent");
        content.replaceChildren();
        const details = make("dl");
        [["對話名稱", chat.name], ["記錄狀態", chat.tracking ? "自動追蹤中" : "已停止追蹤"], ["已保存訊息", savedCount(chat).toLocaleString() + " 則"], ["本頁圖片訊息", String(chat.messages.filter(message => bestImage(message)).length) + " 則"], ["最近核對", formatTime(chat.synced_at, true)], ["本頁變更紀錄", String(chat.messages.filter(message => message.version > 1 || message.state !== "normal").length) + " 則"]].forEach(([strLabel, strValue]) => { details.append(make("dt", "", strLabel), make("dd", "", strValue)); });
        content.append(details);
    }
    function hostCall(strAction, payload = null) {
        return window.LINE_ARCHIVE_HOST.call(strAction, payload);
    }
    async function syncNow() {
        if (state.isSyncing) { return; }
        state.isSyncing = true;
        renderStatus();
        try {
            const result = await hostCall("sync_now");
            loadData(true);
            toast(result.state === "synced" ? "同步完成" : result.message || "同步未完成");
        } catch (error) { toast(error.message || "無法要求同步"); }
        finally { state.isSyncing = false; renderStatus(); }
    }
    function showSettings() {
        const settings = state.data?.settings || {};
        byId("settingKeywords").value = (settings.keywords || []).join("\n");
        byId("settingNames").value = (settings.names || []).join("\n");
        byId("settingInterval").value = String(settings.pollSeconds || 3600);
        byId("settingEnabled").checked = settings.enabled !== false;
        byId("settingImages").checked = settings.saveImages !== false;
        byId("settingOCR").checked = settings.ocrEnabled !== false;
        byId("settingsError").textContent = "";
        byId("catalogSearch").value = "";
        renderCatalog();
        byId("settingFiles").value = (settings.fileExtensions || []).join(", ");
        renderFileTypes();
        hostCall("file_types").then(types => { fileTypes = types; renderFileTypes(); }).catch(() => {});
        byId("settingsDialog").showModal();
    }
    function splitNames(strText) { return [...new Set(strText.split(/[\n,，]+/).map(strName => strName.trim()).filter(Boolean))]; }
    async function saveSettings(event) {
        event.preventDefault();
        const keywords = splitNames(byId("settingKeywords").value);
        const names = splitNames(byId("settingNames").value);
        if (keywords.length > 100 || names.length > 100 || [...keywords, ...names].some(strName => strName.length > 128)) { byId("settingsError").textContent = "每項設定最多 100 個名稱，每個名稱最長 128 字。"; return; }
        byId("saveSettings").disabled = true;
        try {
            state.isSyncing = true;
            renderStatus();
            const result = await hostCall("save_settings", { enabled: byId("settingEnabled").checked, chat_names: names, chat_name_keywords: keywords, poll_seconds: Number(byId("settingInterval").value), save_images: byId("settingImages").checked, ocr_enabled: byId("settingOCR").checked, file_extensions: [...new Set(fileExtensions())] });
            byId("settingsDialog").close();
            loadData(true);
            toast(result.sync?.state === "synced" ? "已儲存並同步" : result.sync?.state === "queued" ? "設定已儲存，正在背景同步；資料較多時需要一些時間" : "設定已儲存");
        } catch (error) { byId("settingsError").textContent = error.message || "無法儲存設定"; }

        finally { byId("saveSettings").disabled = false; state.isSyncing = false; renderStatus(); }
    }
    if (!window.LINE_ARCHIVE_HOST) { byId("app").replaceChildren(make("div", "list-empty", "請用「LINE 本機聊天紀錄」捷徑開啟。")); return; }
    applyIcons();
    byId("catalogSearch").addEventListener("input", renderCatalog);
    byId("settingNames").addEventListener("input", renderCatalog);
    byId("settingFiles").addEventListener("input", renderFileTypes);
    window.addEventListener("archive-host-ready", () => { window.LINE_ARCHIVE_HOST_READY = true; refreshProgress(); loadData(); });
    byId("chatSearch").addEventListener("input", event => {
        state.strChatQuery = event.target.value.trim();
        clearTimeout(listTimer);
        listTimer = setTimeout(queryChats, 250);
    });
    document.querySelectorAll("[data-filter]").forEach(button => button.addEventListener("click", () => {
        state.strFilter = button.dataset.filter;
        document.querySelectorAll("[data-filter]").forEach(item => item.classList.toggle("active", item === button));
        renderChats();
    }));
    document.querySelectorAll("[data-mode]").forEach(button => button.addEventListener("click", () => {
        state.strMode = button.dataset.mode;
        document.querySelectorAll("[data-mode]").forEach(item => item.classList.toggle("active", item === button));
        state.iHit = 0;
        if (state.strChatQuery) {
            state.strMessageQuery = state.strChatQuery;
            byId("messageSearch").value = state.strChatQuery;
            byId("conversationSearchBar").hidden = false;
        }
        byId("chatSearch").placeholder = state.strMode === "images" ? "搜尋圖片／OCR" : state.strMode === "changes" ? "搜尋異動紀錄" : "搜尋對象、群組或訊息";
        queryChats();
        queryMessages();
    }));

    byId("syncButton").addEventListener("click", syncNow);
    byId("previousImage").addEventListener("click", () => moveImage(-1));
    byId("nextImage").addEventListener("click", () => moveImage(1));
    document.addEventListener("keydown", event => {
        if (!byId("imageDialog").open) { return; }
        if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
            event.preventDefault();
            moveImage(event.key === "ArrowLeft" ? -1 : 1);
        }
    });
    byId("settingsButton").addEventListener("click", showSettings);
    byId("settingsForm").addEventListener("submit", saveSettings);
    document.querySelectorAll("[data-close-dialog]").forEach(button => button.addEventListener("click", () => button.closest("dialog").close()));
    byId("conversationSearchButton").addEventListener("click", () => { byId("conversationSearchBar").hidden = false; byId("messageSearch").focus(); });
    byId("messageSearch").addEventListener("input", event => { state.strMessageQuery = event.target.value.trim(); clearTimeout(searchTimer); searchTimer = setTimeout(queryMessages, 250); });
    byId("messageSearch").addEventListener("keydown", event => { if (event.key === "Enter") { moveHit(event.shiftKey ? -1 : 1); } });
    byId("previousHit").addEventListener("click", () => moveHit(-1));
    byId("nextHit").addEventListener("click", () => moveHit(1));
    byId("closeSearch").addEventListener("click", () => { byId("conversationSearchBar").hidden = true; state.strMessageQuery = ""; byId("messageSearch").value = ""; queryMessages(); });
    byId("jumpLatest").addEventListener("click", () => { if (currentChat()?.page?.offset > 0) { queryMessages(); } else { byId("messages").scrollTop = byId("messages").scrollHeight; } });
    byId("infoButton").addEventListener("click", () => { byId("infoPanel").hidden = !byId("infoPanel").hidden; renderInfo(); });
    byId("closeInfo").addEventListener("click", () => { byId("infoPanel").hidden = true; });
    document.addEventListener("keydown", event => { if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "f") { event.preventDefault(); byId("chatSearch").focus(); } });
    setInterval(refreshProgress, 2000);
})();
