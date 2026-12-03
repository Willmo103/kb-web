# Implementation Plan: Browser Extension v2, Sensitive Input Masking & Issue Lifecycle

## 1. Backend Extension API & YouTube Cookie Integration
- **`src/kb_web/routers/extension_api.py`** (mounted in `server.py` with CORS headers supporting browser extension origins and `X-API-Key` / session auth):
  - `POST /api/ext/import-page`: Converts raw HTML to clean Markdown immediately, caches images if enabled, saves `FetchedPage`, triggers background LLM wiki/tag curation, and returns `md_content` + `title` immediately for instant download. (Also enrich `POST /api/import/html` with `md_content` and `title`.)
  - `GET /api/ext/page-markdown`: Returns `md_content`, `wiki_content` (latest `WikiVersion` or `FetchedPage.description`), `wiki_ready`, `title`, and `tags` for any article, video, or `note://` URL.
  - `GET /api/ext/search`: Supports `mode=fts` (lexical search across `FetchedPage` articles/videos and `Note` items) and `mode=rag` (semantic `ChunkEmbedding` vector search + lexical fallback) with `type=all|articles|videos|notes`.
  - `POST /api/ext/bookmarks/sync`: Batch upserts selected browser bookmarks into `links` (`Link` ORM model).
  - `POST /api/ext/youtube/cookies` & `GET /api/ext/youtube/cookies/status`: Converts uploaded Chrome/Firefox YouTube cookies into Netscape cookie format at `~/.kb/configs/youtube_cookies.txt` (`0o600` permissions).
  - `GET /api/ext/chat/config` & `POST /api/ext/chat`: Exposes the Wiki Agent model & default prompt, and executes chat turns with structured tool-call instructions (`execute_page_js`, `run_wasm_python`, `create_download_file`).
- **`src/kb_web/utils.py`**:
  - Add `get_youtube_cookiefile(config_obj)` helper checking `configs_dir / "youtube_cookies.txt"` and automatically attach `"cookiefile"` to `yt-dlp` options in `fetch_youtube_video_page`, `save_youtube_metadata_helper`, `download_youtube_video`, and `download_youtube_audio`.
- **`src/kb_web/server.py`**:
  - Add `CORSMiddleware` allowing `X-API-Key` and `Content-Type` so Manifest V3 extension popups (`chrome-extension://` / `moz-extension://`) can call all `/api/ext/*` and `/api/*` endpoints cleanly.

## 2. Multi-Tab Browser Extension (`browser_extension/`)
- **`manifest.json`**: Upgrade to v2.0 with `popup.html`, permissions (`activeTab`, `scripting`, `storage`, `bookmarks`, `cookies`, `downloads`), and `sandbox` (`sandbox.html` for WASM Python / Pyodide).
- **`popup.html` / `popup.css` / `popup.js`**:
  - **Ingest Tab**: One-click page upload, auto-download converted Markdown toggle, instant `Download Article (.md)` & `Download Wiki (.md)` buttons with live wiki readiness polling.
  - **Chat Tab**: `localStorage`-persisted conversation history, Wiki Agent model & custom system prompt config, variable chips (`{{selection}}`, `{{url}}`, `{{title}}`, `{{page_text}}`, `{{page_markdown}}`), active-tab JS execution (`chrome.scripting.executeScript`), WASM Python execution via `sandbox.html` (Pyodide), and agent file-generation download cards.
  - **History Tab**: `localStorage`-persisted list of uploaded URLs with `Download Article` and `Download Wiki` buttons.
  - **Search Tab**: Unified FTS & RAG search across articles, videos, and notes with one-click Markdown and Wiki downloads.
  - **Sync & Settings Tab**: Interactive bookmark tree selector (`Select All` / individual / folder filter) syncing to `kb-web` `/links`, one-click YouTube cookie sync to `yt-dlp`, and server/API key settings with eye-toggle masking.
- **`sandbox.html` / `sandbox.js`**: Sandboxed WASM Python runner loading Pyodide on demand to execute agent Python code safely in the browser and return stdout/result via `postMessage`.

## 3. Password & Sensitive Input Eye Toggles
- Convert plaintext secret inputs (`api_key`, `gotify_token`, `qdrant_api_key` in `admin.j2.html`) to `type="password"` and add clickable eye toggle spans (`👁️`) across `login.j2.html`, `admin.j2.html` (`api_key`, `gotify_token`, `qdrant_api_key`, `current_password`, `new_password`, and CLI API keys), `browser_extension/options.html`, and `browser_extension/popup.html`.

## 4. GitHub Issue Triage (`#122`–`#132`) & Issue `#134`
- Close resolved issues `#122`–`#128` with implementation references, roll up pending `#129`, `#130`, `#132` into one consolidated roadmap issue, and implement `#134` (`import pasted text`) on branch `feature/issue-134-import-pasted-text`.
