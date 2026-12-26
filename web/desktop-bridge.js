"use strict";
(() => {
    if (!window.chrome?.webview || location.protocol !== "file:") { return; }
    const pending = new Map();
    window.chrome.webview.addEventListener("message", event => {
        const message = event.data;
        if (!message || message.channel !== "line-archive" || !pending.has(message.id)) { return; }
        const request = pending.get(message.id);
        clearTimeout(request.iTimer);
        pending.delete(message.id);
        if (message.ok) { request.resolve(message.result); }
        else { request.reject(new Error(message.error || "本機操作失敗")); }
    });
    window.LINE_ARCHIVE_HOST = {
        call(strAction, payload = null) {
            return new Promise((resolve, reject) => {
                const strId = crypto.randomUUID();
                const iTimer = setTimeout(() => { pending.delete(strId); reject(new Error("本機服務回應逾時")); }, 110000);
                pending.set(strId, { resolve, reject, iTimer });
                window.chrome.webview.postMessage({ channel: "line-archive", id: strId, action: strAction, payload });
            });
        }
    };
})();
