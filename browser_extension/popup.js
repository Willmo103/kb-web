// KB Web Companion v2 Popup Controller
const STORAGE_KEYS = {
  HISTORY: "kb_ext_upload_history",
  CHAT_MESSAGES: "kb_ext_chat_history",
  CHAT_SETTINGS: "kb_ext_chat_settings",
  AUTO_DL_MD: "kb_ext_auto_download_md",
};

let activeTab = null;
let currentIngestRecord = null;
let wikiPollTimer = null;
let allBookmarks = [];
let wasmPendingMap = new Map();

// Listen for Pyodide WASM responses from sandbox.html
window.addEventListener("message", (event) => {
  const msg = event.data;
  if (!msg || msg.type !== "WASM_PYTHON_RESULT") return;
  const resolver = wasmPendingMap.get(msg.requestId);
  if (resolver) {
    wasmPendingMap.delete(msg.requestId);
    resolver(msg);
  }
});

document.addEventListener("DOMContentLoaded", async () => {
  bindTabs();
  bindSecretEyes();
  await initSettingsAndConnection();
  await detectActiveTab();
  initIngestTab();
  await initChatTab();
  renderHistoryList();
  initSearchTab();
  initSyncTab();
});

// ========================
// Helpers & Storage
// ========================
function resolveServerOrigin(rawEndpoint) {
  const raw = (rawEndpoint || "http://localhost:8050").trim().replace(/\/+$/, "");
  return raw.replace(/\/api\/(ext\/import-page|import\/html)$/, "");
}

async function getApiCredentials() {
  const data = await chrome.storage.sync.get(["apiEndpoint", "apiKey"]);
  return {
    baseUrl: resolveServerOrigin(data.apiEndpoint),
    apiKey: (data.apiKey || "").trim(),
  };
}

async function apiFetch(path, options = {}) {
  const { baseUrl, apiKey } = await getApiCredentials();
  const headers = Object.assign(
    { "X-API-Key": apiKey },
    options.headers || {}
  );
  if (options.body && typeof options.body === "string" && !headers["Content-Type"]) {
    headers["Content-Type"] = "application/json";
  }
  const resp = await fetch(`${baseUrl}${path}`, Object.assign({}, options, { headers }));
  return resp;
}

function sanitizeFilename(name, fallback = "document") {
  const clean = (name || "")
    .replace(/[\\/*?:"<>|\r\n\t]+/g, " ")
    .replace(/\s+/g, " ")
    .trim()
    .slice(0, 110);
  return clean || fallback;
}

function triggerFileDownload(filename, content, mimeType = "text/markdown;charset=utf-8") {
  const blob = new Blob([content || ""], { type: mimeType });
  const blobUrl = URL.createObjectURL(blob);
  const safeName = filename.includes(".") ? filename : `${filename}.md`;
  if (chrome.downloads && chrome.downloads.download) {
    chrome.downloads.download({
      url: blobUrl,
      filename: safeName,
      saveAs: false,
    }, () => {
      setTimeout(() => URL.revokeObjectURL(blobUrl), 5000);
    });
  } else {
    const a = document.createElement("a");
    a.href = blobUrl;
    a.download = safeName;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(blobUrl), 5000);
  }
}

function getUploadHistory() {
  try {
    return JSON.parse(localStorage.getItem(STORAGE_KEYS.HISTORY) || "[]");
  } catch {
    return [];
  }
}

function saveUploadHistory(items) {
  localStorage.setItem(STORAGE_KEYS.HISTORY, JSON.stringify(items.slice(0, 200)));
}

function upsertHistoryEntry(entry) {
  const list = getUploadHistory().filter((x) => x.url !== entry.url);
  list.unshift(entry);
  saveUploadHistory(list);
  renderHistoryList();
}

// ========================
// Tabs & Eye Toggles
// ========================
function bindTabs() {
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = btn.dataset.tab;
      document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b === btn));
      document.querySelectorAll(".pane").forEach((p) => p.classList.toggle("active", p.id === `pane-${target}`));
      if (target === "history") renderHistoryList();
      if (target === "sync") {
        loadBrowserBookmarks();
        refreshYtCookieStatus();
      }
    });
  });
}

function bindSecretEyes() {
  const eye = document.getElementById("eyeCfgApiKey");
  const inp = document.getElementById("cfgApiKey");
  if (eye && inp) {
    eye.addEventListener("click", () => {
      const isHidden = inp.type === "password";
      inp.type = isHidden ? "text" : "password";
      eye.textContent = isHidden ? "🙈" : "👁️";
    });
  }
}

async function initSettingsAndConnection() {
  const { baseUrl, apiKey } = await getApiCredentials();
  document.getElementById("cfgEndpoint").value = baseUrl;
  document.getElementById("cfgApiKey").value = apiKey;

  document.getElementById("btnSaveCfg").addEventListener("click", async () => {
    const newUrl = resolveServerOrigin(document.getElementById("cfgEndpoint").value);
    const newKey = document.getElementById("cfgApiKey").value.trim();
    await chrome.storage.sync.set({ apiEndpoint: newUrl, apiKey: newKey });
    const st = document.getElementById("cfgStatus");
    st.className = "status-line ok";
    st.textContent = "Settings saved!";
    await checkServerStatus();
  });

  document.getElementById("btnTestCfg").addEventListener("click", async () => {
    const ok = await checkServerStatus();
    const st = document.getElementById("cfgStatus");
    st.className = ok ? "status-line ok" : "status-line err";
    st.textContent = ok ? "Authenticated with KB server!" : "Connection or API key failed.";
  });

  await checkServerStatus();
}

async function checkServerStatus() {
  const pill = document.getElementById("connPill");
  try {
    const resp = await apiFetch("/api/ext/youtube/cookies/status");
    if (resp.ok) {
      pill.textContent = "Connected";
      pill.className = "conn-pill ok";
      return true;
    }
    pill.textContent = `Auth ${resp.status}`;
    pill.className = "conn-pill";
    return false;
  } catch {
    pill.textContent = "Offline";
    pill.className = "conn-pill";
    return false;
  }
}

// ========================
// Tab 1: Ingest & Download
// ========================
async function detectActiveTab() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  activeTab = tab || null;
  const titleEl = document.getElementById("activeTabTitle");
  const urlEl = document.getElementById("activeTabUrl");
  if (activeTab && activeTab.url) {
    titleEl.textContent = activeTab.title || "Untitled Tab";
    urlEl.textContent = activeTab.url;
    if (activeTab.url.startsWith("http")) {
      await checkExistingPageOnServer(activeTab.url);
    }
  } else {
    titleEl.textContent = "No HTTP page active";
  }
}

async function checkExistingPageOnServer(url) {
  try {
    const resp = await apiFetch(`/api/ext/page-markdown?url=${encodeURIComponent(url)}`);
    if (!resp.ok) return;
    const data = await resp.json();
    currentIngestRecord = data;
    updateIngestDownloadButtons(data);
  } catch {
    // Ignore if not yet ingested
  }
}

function updateIngestDownloadButtons(record) {
  const btnArt = document.getElementById("btnDownloadArticle");
  const btnWiki = document.getElementById("btnDownloadWiki");
  const preview = document.getElementById("mdPreviewBox");
  const pollStatus = document.getElementById("wikiPollStatus");

  const hasMd = Boolean(record && record.md_content && record.md_content.trim());
  const hasWiki = Boolean(record && record.wiki_ready && record.wiki_content && record.wiki_content.trim());

  btnArt.disabled = !hasMd;
  btnWiki.disabled = !hasWiki;

  if (hasMd) {
    preview.textContent = record.md_content;
  }
  if (hasWiki) {
    pollStatus.textContent = "✅ Both Converted Article Markdown and AI Wiki are ready for download.";
    if (wikiPollTimer) {
      clearInterval(wikiPollTimer);
      wikiPollTimer = null;
    }
  } else if (hasMd) {
    pollStatus.textContent = "⏳ Article Markdown ready! AI Wiki is generating on server...";
  }
}

function startWikiPolling(url) {
  if (wikiPollTimer) clearInterval(wikiPollTimer);
  let attempts = 0;
  wikiPollTimer = setInterval(async () => {
    attempts += 1;
    if (attempts > 40) {
      clearInterval(wikiPollTimer);
      wikiPollTimer = null;
      return;
    }
    try {
      const resp = await apiFetch(`/api/ext/page-markdown?url=${encodeURIComponent(url)}`);
      if (!resp.ok) return;
      const data = await resp.json();
      currentIngestRecord = data;
      updateIngestDownloadButtons(data);
      if (data.wiki_ready) {
        upsertHistoryEntry({
          url: data.url,
          title: data.title,
          uploaded_at: new Date().toISOString(),
          wiki_ready: true,
        });
      }
    } catch {
      // Ignore transient poll errors
    }
  }, 3000);
}

function initIngestTab() {
  const autoChk = document.getElementById("autoDownloadMd");
  autoChk.checked = localStorage.getItem(STORAGE_KEYS.AUTO_DL_MD) !== "0";
  autoChk.addEventListener("change", () => {
    localStorage.setItem(STORAGE_KEYS.AUTO_DL_MD, autoChk.checked ? "1" : "0");
  });

  document.getElementById("btnIngestNow").addEventListener("click", async () => {
    const st = document.getElementById("ingestStatus");
    if (!activeTab || !activeTab.url || !activeTab.url.startsWith("http")) {
      st.className = "status-line err";
      st.textContent = "Active tab must be an http/https webpage.";
      return;
    }

    const btn = document.getElementById("btnIngestNow");
    btn.disabled = true;
    st.className = "status-line";
    st.textContent = "Extracting DOM & converting to clean Markdown...";

    try {
      const inj = await chrome.scripting.executeScript({
        target: { tabId: activeTab.id },
        func: () => document.documentElement.outerHTML,
      });
      const htmlContent = inj && inj[0] ? inj[0].result : "";

      const resp = await apiFetch("/api/ext/import-page", {
        method: "POST",
        body: JSON.stringify({
          url: activeTab.url,
          title: activeTab.title || "",
          html_content: htmlContent,
        }),
      });

      if (!resp.ok) {
        const errText = await resp.text();
        throw new Error(`HTTP ${resp.status}: ${errText}`);
      }

      const data = await resp.json();
      currentIngestRecord = data;
      updateIngestDownloadButtons(data);

      upsertHistoryEntry({
        url: data.url,
        title: data.title || activeTab.title || data.url,
        uploaded_at: data.fetched_at || new Date().toISOString(),
        wiki_ready: Boolean(data.wiki_ready),
      });

      st.className = "status-line ok";
      st.textContent = "Posted & converted to Markdown!";

      if (autoChk.checked && data.md_content) {
        const fname = `${sanitizeFilename(data.title, "article")}.article.md`;
        triggerFileDownload(fname, data.md_content);
      }

      if (!data.wiki_ready) {
        startWikiPolling(data.url);
      }
    } catch (err) {
      st.className = "status-line err";
      st.textContent = `Ingest failed: ${err.message}`;
    } finally {
      btn.disabled = false;
    }
  });

  document.getElementById("btnDownloadArticle").addEventListener("click", () => {
    if (!currentIngestRecord || !currentIngestRecord.md_content) return;
    const fname = `${sanitizeFilename(currentIngestRecord.title, "article")}.article.md`;
    triggerFileDownload(fname, currentIngestRecord.md_content);
  });

  document.getElementById("btnDownloadWiki").addEventListener("click", () => {
    if (!currentIngestRecord || !currentIngestRecord.wiki_content) return;
    const fname = `${sanitizeFilename(currentIngestRecord.title, "wiki")}.wiki.md`;
    triggerFileDownload(fname, currentIngestRecord.wiki_content);
  });
}

// ========================
// Shared Remote Download Helper (History & Search)
// ========================
async function downloadRemoteItem(url, kind = "article", btnEl = null) {
  const origLabel = btnEl ? btnEl.textContent : "";
  if (btnEl) {
    btnEl.disabled = true;
    btnEl.textContent = "...";
  }
  try {
    const resp = await apiFetch(`/api/ext/page-markdown?url=${encodeURIComponent(url)}`);
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const data = await resp.json();
    if (kind === "wiki") {
      if (!data.wiki_content || !data.wiki_content.trim()) {
        alert("AI Wiki is still generating or empty for this item.");
        return;
      }
      triggerFileDownload(`${sanitizeFilename(data.title, "wiki")}.wiki.md`, data.wiki_content);
    } else {
      const content = data.md_content || data.wiki_content || "";
      if (!content.trim()) {
        alert("No Markdown content found for this item.");
        return;
      }
      triggerFileDownload(`${sanitizeFilename(data.title, "article")}.article.md`, content);
    }
  } catch (err) {
    alert(`Download failed: ${err.message}`);
  } finally {
    if (btnEl) {
      btnEl.disabled = false;
      btnEl.textContent = origLabel;
    }
  }
}

// ========================
// Tab 3: Upload History
// ========================
function renderHistoryList() {
  const container = document.getElementById("historyList");
  const clearBtn = document.getElementById("btnClearHistory");
  if (!clearBtn.dataset.bound) {
    clearBtn.dataset.bound = "1";
    clearBtn.addEventListener("click", () => {
      localStorage.removeItem(STORAGE_KEYS.HISTORY);
      renderHistoryList();
    });
  }

  const items = getUploadHistory();
  container.innerHTML = "";
  if (!items.length) {
    container.innerHTML = `<div style="color: var(--muted); text-align: center; padding: 20px;">No pages uploaded via the plugin yet.</div>`;
    return;
  }

  items.forEach((item) => {
    const card = document.createElement("div");
    card.className = "item-card";

    const title = document.createElement("div");
    title.className = "item-title";
    title.textContent = item.title || item.url;

    const meta = document.createElement("div");
    meta.className = "item-meta";
    meta.innerHTML = `<span>${(item.uploaded_at || "").slice(0, 19).replace("T", " ")}</span>`;

    const actions = document.createElement("div");
    actions.className = "row";

    const btnArt = document.createElement("button");
    btnArt.className = "btn btn-emerald";
    btnArt.style.flex = "1";
    btnArt.textContent = "⬇️ Download Article";
    btnArt.addEventListener("click", () => downloadRemoteItem(item.url, "article", btnArt));

    const btnWiki = document.createElement("button");
    btnWiki.className = "btn btn-primary";
    btnWiki.style.flex = "1";
    btnWiki.textContent = "⬇️ Download Wiki";
    btnWiki.addEventListener("click", () => downloadRemoteItem(item.url, "wiki", btnWiki));

    const btnOpen = document.createElement("button");
    btnOpen.className = "btn btn-ghost";
    btnOpen.textContent = "↗️";
    btnOpen.title = "Open in KB Web";
    btnOpen.addEventListener("click", async () => {
      const { baseUrl } = await getApiCredentials();
      chrome.tabs.create({ url: `${baseUrl}/view/page?url=${encodeURIComponent(item.url)}` });
    });

    actions.append(btnArt, btnWiki, btnOpen);
    card.append(title, meta, actions);
    container.appendChild(card);
  });
}

// ========================
// Tab 4: FTS & RAG Search
// ========================
function initSearchTab() {
  const input = document.getElementById("searchInput");
  const btn = document.getElementById("btnRunSearch");
  btn.addEventListener("click", executeExtSearch);
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") executeExtSearch();
  });
}

async function executeExtSearch() {
  const q = document.getElementById("searchInput").value.trim();
  const mode = document.getElementById("searchMode").value;
  const itemType = document.getElementById("searchType").value;
  const st = document.getElementById("searchStatus");
  const container = document.getElementById("searchResults");

  st.className = "status-line";
  st.textContent = `Running ${mode.toUpperCase()} search...`;
  container.innerHTML = "";

  try {
    const resp = await apiFetch(
      `/api/ext/search?q=${encodeURIComponent(q)}&mode=${encodeURIComponent(mode)}&item_type=${encodeURIComponent(itemType)}&limit=20`
    );
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const data = await resp.json();
    const items = data.items || [];
    st.className = "status-line ok";
    st.textContent = `Found ${items.length} result(s) (${data.mode.toUpperCase()}).`;

    items.forEach((item) => {
      const card = document.createElement("div");
      card.className = "item-card";

      const head = document.createElement("div");
      head.className = "row";
      head.style.justifyContent = "space-between";

      const t = document.createElement("div");
      t.className = "item-title";
      t.textContent = item.title;

      const badge = document.createElement("span");
      badge.className = "badge";
      badge.textContent = item.score !== null && item.score !== undefined
        ? `${item.item_type} · ${item.score}`
        : item.item_type;

      head.append(t, badge);

      const snip = document.createElement("div");
      snip.style.fontSize = "11px";
      snip.style.color = "var(--muted)";
      snip.textContent = item.snippet || item.url;

      const actions = document.createElement("div");
      actions.className = "row";

      const btnArt = document.createElement("button");
      btnArt.className = "btn btn-emerald";
      btnArt.style.flex = "1";
      btnArt.textContent = "⬇️ Article (.md)";
      btnArt.disabled = !item.has_md;
      btnArt.addEventListener("click", () => downloadRemoteItem(item.url, "article", btnArt));

      const btnWiki = document.createElement("button");
      btnWiki.className = "btn btn-primary";
      btnWiki.style.flex = "1";
      btnWiki.textContent = "⬇️ Wiki (.md)";
      btnWiki.disabled = !item.has_wiki;
      btnWiki.addEventListener("click", () => downloadRemoteItem(item.url, "wiki", btnWiki));

      actions.append(btnArt, btnWiki);
      card.append(head, snip, actions);
      container.appendChild(card);
    });
  } catch (err) {
    st.className = "status-line err";
    st.textContent = `Search error: ${err.message}`;
  }
}

// ========================
// Tab 2: Chat + Tools + Variables
// ========================
function getChatHistory() {
  try {
    return JSON.parse(localStorage.getItem(STORAGE_KEYS.CHAT_MESSAGES) || "[]");
  } catch {
    return [];
  }
}

function saveChatHistory(msgs) {
  localStorage.setItem(STORAGE_KEYS.CHAT_MESSAGES, JSON.stringify(msgs.slice(-60)));
}

function getChatSettings() {
  try {
    return JSON.parse(localStorage.getItem(STORAGE_KEYS.CHAT_SETTINGS) || "{}");
  } catch {
    return {};
  }
}

function saveChatSettings(cfg) {
  localStorage.setItem(STORAGE_KEYS.CHAT_SETTINGS, JSON.stringify(cfg));
}

async function capturePageVariables() {
  const vars = {
    url: activeTab && activeTab.url ? activeTab.url : "",
    title: activeTab && activeTab.title ? activeTab.title : "",
    selection: "",
    page_text: "",
    page_markdown: currentIngestRecord && currentIngestRecord.md_content ? currentIngestRecord.md_content : "",
  };
  if (activeTab && activeTab.id && activeTab.url && activeTab.url.startsWith("http")) {
    try {
      const inj = await chrome.scripting.executeScript({
        target: { tabId: activeTab.id },
        func: () => ({
          selection: window.getSelection ? window.getSelection().toString() : "",
          pageText: document.body ? document.body.innerText.slice(0, 12000) : "",
        }),
      });
      if (inj && inj[0] && inj[0].result) {
        vars.selection = inj[0].result.selection || "";
        vars.page_text = inj[0].result.pageText || "";
      }
    } catch {
      // Ignore restricted tab
    }
  }
  if (!vars.page_markdown && vars.page_text) {
    vars.page_markdown = vars.page_text;
  }
  return vars;
}

function interpolateVariables(template, vars) {
  if (!template) return "";
  return template
    .replace(/\{\{\s*url\s*\}\}/gi, vars.url || "")
    .replace(/\{\{\s*title\s*\}\}/gi, vars.title || "")
    .replace(/\{\{\s*selection\s*\}\}/gi, vars.selection || "(no text selected)")
    .replace(/\{\{\s*page_text\s*\}\}/gi, vars.page_text || "")
    .replace(/\{\{\s*page_markdown\s*\}\}/gi, vars.page_markdown || "");
}

async function executeTabJsTool(code) {
  if (!activeTab || !activeTab.id) return "Error: No active browser tab.";
  try {
    const inj = await chrome.scripting.executeScript({
      target: { tabId: activeTab.id },
      func: (jsSource) => {
        try {
          const fn = new Function(jsSource);
          const out = fn();
          return { ok: true, result: typeof out === "object" ? JSON.stringify(out, null, 2) : String(out) };
        } catch (err) {
          return { ok: false, error: err && err.message ? err.message : String(err) };
        }
      },
      args: [code],
    });
    const res = inj && inj[0] ? inj[0].result : null;
    if (!res) return "No output returned.";
    return res.ok ? res.result : `JS Error: ${res.error}`;
  } catch (err) {
    return `Execution blocked: ${err.message}`;
  }
}

function executeWasmPythonTool(code) {
  return new Promise((resolve) => {
    const frame = document.getElementById("wasmSandboxFrame");
    if (!frame || !frame.contentWindow) {
      resolve("Error: WASM Python sandbox frame unavailable.");
      return;
    }
    const requestId = `py_${Date.now()}_${Math.random().toString(36).slice(2)}`;
    const timer = setTimeout(() => {
      wasmPendingMap.delete(requestId);
      resolve("Timeout: WASM Python execution exceeded 30s.");
    }, 30000);

    wasmPendingMap.set(requestId, (msg) => {
      clearTimeout(timer);
      if (!msg.ok) {
        resolve(`Python Error: ${msg.error}`);
      } else {
        const parts = [];
        if (msg.stdout) parts.push(msg.stdout);
        if (msg.stderr) parts.push(`stderr: ${msg.stderr}`);
        if (msg.result) parts.push(`=> ${msg.result}`);
        resolve(parts.join("\n") || "(completed with no output)");
      }
    });

    frame.contentWindow.postMessage({ type: "RUN_WASM_PYTHON", requestId, code }, "*");
  });
}

function renderChatMessages() {
  const box = document.getElementById("chatMessages");
  const history = getChatHistory();
  box.innerHTML = "";
  if (!history.length) {
    box.innerHTML = `<div style="color: var(--muted); font-size: 11px; text-align: center; margin-top: 40px;">
      Chat history lives locally in your browser.<br/>Use variable chips above to inject active tab context, run JS or WASM Python, or ask the agent to generate downloadable files.
    </div>`;
    return;
  }

  history.forEach((m) => {
    const div = document.createElement("div");
    div.className = `msg ${m.role === "user" ? "user" : m.role === "tool" ? "tool" : "assistant"}`;
    div.textContent = m.display || m.content;

    if (m.fileDownload) {
      const dlBtn = document.createElement("button");
      dlBtn.className = "btn btn-emerald";
      dlBtn.style.marginTop = "6px";
      dlBtn.textContent = `⬇️ Download ${m.fileDownload.filename}`;
      dlBtn.addEventListener("click", () => {
        triggerFileDownload(
          m.fileDownload.filename,
          m.fileDownload.content,
          m.fileDownload.mimeType || "text/plain;charset=utf-8"
        );
      });
      div.appendChild(document.createElement("br"));
      div.appendChild(dlBtn);
    }
    box.appendChild(div);
  });
  box.scrollTop = box.scrollHeight;
}

async function initChatTab() {
  const drawer = document.getElementById("chatConfigDrawer");
  document.getElementById("btnToggleChatCfg").addEventListener("click", () => {
    drawer.style.display = drawer.style.display === "none" ? "flex" : "none";
  });

  document.getElementById("btnClearChat").addEventListener("click", () => {
    localStorage.removeItem(STORAGE_KEYS.CHAT_MESSAGES);
    renderChatMessages();
  });

  const savedCfg = getChatSettings();
  const sysInput = document.getElementById("chatSystemPrompt");
  const modelSelect = document.getElementById("chatModelSelect");
  const chkJs = document.getElementById("chkAllowJs");
  const chkPy = document.getElementById("chkAllowPython");
  const chkFile = document.getElementById("chkAllowFile");

  sysInput.value = savedCfg.systemPrompt || "";
  chkJs.checked = Boolean(savedCfg.allowJs);
  chkPy.checked = savedCfg.allowPython !== false;
  chkFile.checked = savedCfg.allowFile !== false;

  const persistCfg = () => {
    saveChatSettings({
      model: modelSelect.value,
      systemPrompt: sysInput.value,
      allowJs: chkJs.checked,
      allowPython: chkPy.checked,
      allowFile: chkFile.checked,
    });
    document.getElementById("chatModelBadge").textContent = `Model: ${modelSelect.value || "Wiki Agent"}`;
  };
  [sysInput, modelSelect, chkJs, chkPy, chkFile].forEach((el) => el.addEventListener("change", persistCfg));

  // Load Wiki Agent model config from server
  try {
    const resp = await apiFetch("/api/ext/chat/config");
    if (resp.ok) {
      const data = await resp.json();
      const models = data.available_models || [];
      const defaultModel = (data.wiki_agent && data.wiki_agent.model) || "";
      modelSelect.innerHTML = "";
      models.forEach((m) => {
        const opt = document.createElement("option");
        opt.value = m;
        opt.textContent = m === defaultModel ? `${m} (Wiki Agent)` : m;
        modelSelect.appendChild(opt);
      });
      modelSelect.value = savedCfg.model && models.includes(savedCfg.model) ? savedCfg.model : defaultModel;
      document.getElementById("chatModelBadge").textContent = `Model: ${modelSelect.value || "Wiki Agent"}`;
    }
  } catch {
    // Offline fallback
  }

  // Variable chips
  document.querySelectorAll(".chip[data-var]").forEach((chip) => {
    chip.addEventListener("click", () => {
      const chatInput = document.getElementById("chatInput");
      const token = chip.dataset.var;
      const start = chatInput.selectionStart || chatInput.value.length;
      chatInput.value = chatInput.value.slice(0, start) + token + chatInput.value.slice(start);
      chatInput.focus();
    });
  });

  document.getElementById("btnSendChat").addEventListener("click", sendChatTurn);
  document.getElementById("chatInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      sendChatTurn();
    }
  });

  renderChatMessages();
}

async function sendChatTurn() {
  const input = document.getElementById("chatInput");
  const rawPrompt = input.value.trim();
  if (!rawPrompt) return;
  input.value = "";

  const btn = document.getElementById("btnSendChat");
  btn.disabled = true;

  const vars = await capturePageVariables();
  const expandedPrompt = interpolateVariables(rawPrompt, vars);
  const cfg = getChatSettings();
  const expandedSystem = interpolateVariables(cfg.systemPrompt || "", vars);

  const history = getChatHistory();
  history.push({ role: "user", content: expandedPrompt, display: rawPrompt });
  saveChatHistory(history);
  renderChatMessages();

  await runAssistantLoop(history, expandedSystem, cfg, 0);
  btn.disabled = false;
}

async function runAssistantLoop(history, systemPrompt, cfg, depth) {
  if (depth > 3) return;
  try {
    const apiMessages = history.map((m) => ({
      role: m.role === "tool" ? "user" : m.role,
      content: m.content,
    }));
    const resp = await apiFetch("/api/ext/chat", {
      method: "POST",
      body: JSON.stringify({
        messages: apiMessages,
        system_prompt: systemPrompt || null,
        model: cfg.model || null,
        allow_js_tool: Boolean(cfg.allowJs),
        allow_python_tool: cfg.allowPython !== false,
        allow_file_tool: cfg.allowFile !== false,
      }),
    });
    if (!resp.ok) {
      const errText = await resp.text();
      history.push({ role: "assistant", content: `Error: HTTP ${resp.status} - ${errText}` });
      saveChatHistory(history);
      renderChatMessages();
      return;
    }

    const data = await resp.json();
    const reply = data.reply || "";
    const toolCalls = data.tool_calls || [];

    let fileDownloadMeta = null;
    const followUpOutputs = [];

    for (const call of toolCalls) {
      const tName = call.tool;
      const args = call.args || {};
      if (tName === "create_download_file" && cfg.allowFile !== false) {
        const fname = sanitizeFilename(args.filename || "agent_output.md", "agent_output.md");
        const content = String(args.content || "");
        const mimeType = String(args.mime_type || "text/markdown;charset=utf-8");
        fileDownloadMeta = { filename: fname, content, mimeType };
        triggerFileDownload(fname, content, mimeType);
      } else if (tName === "execute_page_js" && cfg.allowJs) {
        const jsOut = await executeTabJsTool(String(args.code || ""));
        followUpOutputs.push(`[Tool execute_page_js output]:\n${jsOut}`);
      } else if (tName === "run_wasm_python" && cfg.allowPython !== false) {
        const pyOut = await executeWasmPythonTool(String(args.code || ""));
        followUpOutputs.push(`[Tool run_wasm_python output]:\n${pyOut}`);
      }
    }

    history.push({
      role: "assistant",
      content: reply,
      fileDownload: fileDownloadMeta,
    });
    saveChatHistory(history);
    renderChatMessages();

    if (followUpOutputs.length > 0) {
      const combinedToolMsg = followUpOutputs.join("\n\n");
      history.push({
        role: "tool",
        content: combinedToolMsg,
        display: combinedToolMsg,
      });
      saveChatHistory(history);
      renderChatMessages();
      await runAssistantLoop(history, systemPrompt, cfg, depth + 1);
    }
  } catch (err) {
    history.push({ role: "assistant", content: `Chat failed: ${err.message}` });
    saveChatHistory(history);
    renderChatMessages();
  }
}

// ========================
// Tab 5: Sync (Bookmarks + YouTube Cookies)
// ========================
function initSyncTab() {
  document.getElementById("bmFilter").addEventListener("input", renderBookmarkList);
  document.getElementById("btnBmAll").addEventListener("click", () => {
    document.querySelectorAll(".bm-chk").forEach((c) => (c.checked = true));
  });
  document.getElementById("btnBmNone").addEventListener("click", () => {
    document.querySelectorAll(".bm-chk").forEach((c) => (c.checked = false));
  });

  document.getElementById("btnSyncSelectedBm").addEventListener("click", async () => {
    const selected = [];
    document.querySelectorAll(".bm-chk:checked").forEach((chk) => {
      const idx = Number(chk.dataset.idx);
      if (allBookmarks[idx]) selected.push(allBookmarks[idx]);
    });
    await syncBookmarksToServer(selected);
  });

  document.getElementById("btnSyncAllBm").addEventListener("click", async () => {
    await syncBookmarksToServer(allBookmarks);
  });

  document.getElementById("btnSyncYtCookies").addEventListener("click", syncYouTubeCookies);
}

async function loadBrowserBookmarks() {
  if (!chrome.bookmarks || !chrome.bookmarks.getTree) return;
  const tree = await chrome.bookmarks.getTree();
  const flat = [];
  function walk(nodes, folderPath) {
    for (const n of nodes) {
      if (n.url && n.url.startsWith("http")) {
        flat.push({ url: n.url, title: n.title || n.url, folder: folderPath });
      }
      if (n.children && n.children.length) {
        const nextFolder = n.title ? (folderPath ? `${folderPath}/${n.title}` : n.title) : folderPath;
        walk(n.children, nextFolder);
      }
    }
  }
  walk(tree, "");
  allBookmarks = flat;
  renderBookmarkList();
}

function renderBookmarkList() {
  const filter = (document.getElementById("bmFilter").value || "").toLowerCase().trim();
  const box = document.getElementById("bmList");
  box.innerHTML = "";
  const matched = allBookmarks
    .map((b, idx) => ({ ...b, idx }))
    .filter(
      (b) =>
        !filter ||
        b.title.toLowerCase().includes(filter) ||
        b.url.toLowerCase().includes(filter) ||
        (b.folder || "").toLowerCase().includes(filter)
    );

  if (!matched.length) {
    box.innerHTML = `<div style="color: var(--muted);">No matching bookmarks.</div>`;
    return;
  }

  matched.slice(0, 250).forEach((b) => {
    const lbl = document.createElement("label");
    lbl.className = "bm-row";
    const chk = document.createElement("input");
    chk.type = "checkbox";
    chk.className = "bm-chk";
    chk.dataset.idx = String(b.idx);
    chk.checked = true;
    const span = document.createElement("span");
    span.title = `${b.folder ? `[${b.folder}] ` : ""}${b.title} (${b.url})`;
    span.textContent = `${b.folder ? `[${b.folder}] ` : ""}${b.title}`;
    lbl.append(chk, span);
    box.appendChild(lbl);
  });
}

async function syncBookmarksToServer(bookmarks) {
  const st = document.getElementById("bmSyncStatus");
  if (!bookmarks.length) {
    st.className = "status-line err";
    st.textContent = "Select at least one bookmark to sync.";
    return;
  }
  st.className = "status-line";
  st.textContent = `Syncing ${bookmarks.length} bookmark(s)...`;
  try {
    const resp = await apiFetch("/api/ext/bookmarks/sync", {
      method: "POST",
      body: JSON.stringify({ bookmarks }),
    });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const data = await resp.json();
    st.className = "status-line ok";
    st.textContent = `Synced! Added: ${data.added}, Updated: ${data.updated}.`;
  } catch (err) {
    st.className = "status-line err";
    st.textContent = `Sync failed: ${err.message}`;
  }
}

async function refreshYtCookieStatus() {
  const el = document.getElementById("ytCookieStatus");
  try {
    const resp = await apiFetch("/api/ext/youtube/cookies/status");
    if (!resp.ok) return;
    const data = await resp.json();
    if (data.configured) {
      el.textContent = `✅ Server has ${data.cookie_count} YouTube cookies (updated ${(data.updated_at || "").slice(0, 19).replace("T", " ")}).`;
      el.style.color = "#34d399";
    } else {
      el.textContent = "No YouTube cookies synced on server yet.";
      el.style.color = "var(--muted)";
    }
  } catch {
    el.textContent = "Unable to check server cookie status.";
  }
}

async function syncYouTubeCookies() {
  const el = document.getElementById("ytCookieStatus");
  if (!chrome.cookies || !chrome.cookies.getAll) {
    el.textContent = "Cookies permission unavailable.";
    return;
  }
  el.textContent = "Reading browser YouTube cookies...";
  try {
    const ytCookies = await chrome.cookies.getAll({ domain: "youtube.com" });
    const googleCookies = await chrome.cookies.getAll({ domain: "google.com" });
    const combined = [...ytCookies, ...googleCookies].map((c) => ({
      domain: c.domain,
      name: c.name,
      value: c.value,
      path: c.path || "/",
      secure: Boolean(c.secure),
      expirationDate: c.expirationDate || 0,
      httpOnly: Boolean(c.httpOnly),
    }));

    if (!combined.length) {
      el.style.color = "#f87171";
      el.textContent = "No YouTube cookies found in this browser profile (are you signed into YouTube?).";
      return;
    }

    const resp = await apiFetch("/api/ext/youtube/cookies", {
      method: "POST",
      body: JSON.stringify({ cookies: combined }),
    });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const data = await resp.json();
    el.style.color = "#34d399";
    el.textContent = `✅ Synced ${data.cookie_count} cookies to yt-dlp!`;
  } catch (err) {
    el.style.color = "#f87171";
    el.textContent = `Cookie sync failed: ${err.message}`;
  }
}
