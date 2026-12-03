# Implementation Plan: Issue #134 — Import Pasted Text as an Article

## 1. Objective
Provide a first-class ingestion workflow allowing users (via the Web Portal `/import` UI and JSON/Form API) to paste raw plain text or Markdown and import it directly as a full Knowledge Base **Article** (`FetchedPage` with `paste://<slug>-<hash>` or custom reference URL).

## 2. Changes
1. **Backend Ingestion Helper & API (`src/kb_web/routers/api.py`, `src/kb_web/routers/admin.py`)**:
   - Add `PastedTextImportPayload` and `ingest_pasted_text_article(...)` in `src/kb_web/routers/api.py`:
     - Auto-derives article title from explicit `title`, leading Markdown `# Heading`, or first non-empty line.
     - Assigns canonical `paste://local/<slug>-<sha256[:8]>` URI (or explicit `source_url` if supplied) so `urlparse(url).netloc` resolves cleanly to `local` (for site grouping and Obsidian exports) while remaining distinct from `note://` notes.
     - Extracts embedded URLs (`http://` / `https://`), caches external Markdown images if enabled, persists `FetchedPage` (and `WikiVersion` during background curation), associates optional `Collection` / `CollectionItem`, and schedules `_curate_imported_html_page` in `BackgroundTasks`.
   - Expose `POST /api/import/text` (JSON API, authenticated via session cookie or `X-API-Key`) in `src/kb_web/routers/api.py`.
   - Expose `POST /import/text` (HTML Form handler redirecting `303` to `/view/page?url=...`) in `src/kb_web/routers/admin.py`.
2. **Import Portal UI (`src/kb_web/templates/url_import.j2.html`)**:
   - Add **📝 Paste Text** tab (`tabPasteBtn` / `pasteIngestView`) with Title (optional), Source Reference URL (optional), Pasted Content textarea, Collection selector / New Collection input, and submit button.
3. **Tests (`tests/test_import_pasted_text.py`)**:
   - Test `POST /api/import/text` (with session auth and `X-API-Key`), `POST /import/text` form redirect, automatic title & `paste://local/...` URI generation, collection linking, wiki/tag background curation, and UI tab rendering.
