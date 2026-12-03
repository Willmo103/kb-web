// Background service worker: provides right-click Context Menu quick-ingest
// while toolbar icon opens the multi-tab KB Web Companion popup.

chrome.runtime.onInstalled.addListener(() => {
    chrome.contextMenus.create({
        id: "kb-send-page",
        title: "Send Current Page to KB Web",
        contexts: ["page"]
    });
});

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
    if (info.menuItemId !== "kb-send-page" || !tab || !tab.id) return;
    if (!tab.url || !tab.url.startsWith("http")) {
        showBadge("ERR", "#EF4444");
        return;
    }

    showBadge("SYNC", "#4F46E5");
    try {
        const injection = await chrome.scripting.executeScript({
            target: { tabId: tab.id },
            func: () => document.documentElement.outerHTML
        });
        if (!injection || !injection[0]) {
            showBadge("ERR", "#EF4444");
            return;
        }

        const settings = await chrome.storage.sync.get(["apiEndpoint", "apiKey"]);
        const baseUrl = resolveServerOrigin(settings.apiEndpoint);
        const apiKey = (settings.apiKey || "").trim();

        const response = await fetch(`${baseUrl}/api/ext/import-page`, {
            method: "POST",
            headers: {
                "Content-Type": "application/json",
                "X-API-Key": apiKey
            },
            body: JSON.stringify({
                url: tab.url,
                html_content: injection[0].result,
                title: tab.title
            })
        });

        if (response.ok) {
            showBadge("OK", "#10B981");
        } else {
            showBadge("ERR", "#EF4444");
        }
    } catch (err) {
        console.error("Background ingest failed:", err);
        showBadge("ERR", "#EF4444");
    }
});

function resolveServerOrigin(rawEndpoint) {
    const raw = (rawEndpoint || "http://localhost:8050").trim().replace(/\/+$/, "");
    return raw.replace(/\/api\/(ext\/import-page|import\/html)$/, "");
}

function showBadge(text, color) {
    chrome.action.setBadgeText({ text });
    chrome.action.setBadgeBackgroundColor({ color });
    setTimeout(() => {
        chrome.action.setBadgeText({ text: "" });
    }, 2500);
}
