# <img src="assets/kb-web-icon.svg" width="48" height="48" valign="middle" style="margin-right: 10px;"/> kb-web

A standalone web application and CLI wrapper for the Knowledge Base (kb) ecosystem. It provides a FastAPI web portal for capturing and importing web pages, cleaning them using Ollama LLM agents, searching the archive, and streaming database exports.

## Core Features

- **Global Authentication & Site Security Guard**: Secures the entire web application behind admin password authentication. Unauthenticated requests are redirected with 303 to `/login?next={url}`. API and media endpoints require valid session cookies or API keys (`X-API-Key` or `Authorization: Bearer <key>`).
- **PWA Web Ingestion Target**: Registers as a share target on mobile and desktop web browsers, enabling authenticated quick clicks to ingest URLs directly.
- **Chrome Browser Extension Companion (v2)**: Multi-tab Manifest V3 extension (`browser_extension/`) supporting instant HTML-to-Markdown conversion & one-click Article/Wiki `.md` downloads, `localStorage`-cached AI Chat (using the Wiki Agent model config, custom system prompts, `{{selection}}`/`{{page_text}}` variable injection, active-tab JS execution, Pyodide WASM Python tools, and downloadable file generation), upload history, unified FTS & RAG search across articles/videos/notes, bookmark sync to `/links`, and browser YouTube cookie sync for `yt-dlp`.
- **Pasted Text Article Import**: Direct ingestion of pasted plain text or Markdown (`/import?tab=paste`, `POST /api/import/text`) as first-class Knowledge Base articles (`paste://local/<slug>-<hash>`) with automatic title derivation and background AI Wiki, tag, and vector curation.
- **AI Wiki Conversion**: Rewrites raw scraped web pages into clean, highly structured markdown wiki entries starting with H1 titles `# Title` using Ollama.
- **Tag Curation & Editing**: Automates tag generation through Ollama classification prompts and allows manual tag updates inside the UI.
- **Source Page Re-fetching with Version Snapshots**: Re-fetches the page URL. If successful, archives the current copy in `page_versions` and updates the latest page with the newly ingested content; otherwise, rolls back and retains the original page.
- **Secure Password & Credential Manager**: Allows logged-in administrators to change the passcode after verifying current credentials from the web UI, backed by constant-time verification.
- **Brute-Force Login Rate Limiting**: Sliding window rate limiter guarding `/login` against automated credential stuffing (5 failed attempts per 60s per IP triggers HTTP 429).
- **HTTP Security Headers & Path Hardening**: Injects `X-Content-Type-Options: nosniff`, `X-Frame-Options: SAMEORIGIN`, and strict referrer policies on all responses. Blocks ZipSlip archive extraction attacks and virtual filesystem traversal.
- **Interactive Action Triggers**: Supports 1-click Wiki, Tag, and source URL re-fetching / re-generation directly on the page view profile.
- **Administrative Settings Portal**: Prefills and updates Ollama hosts/models, system prompts, API keys, and Gotify details directly from the Web UI with default-credential warning banners.
- **Chunked WS Ingest**: Supports uploading JSON database backups over WebSockets.
- **JSON Streams**: Streams database records out as downloadable files.
- **Standardized REST API Suite**: High-performance JSON endpoints (`/api/articles`, `/api/videos`, `/api/sites`, `/api/tags`) for external AI agents and frontend consuming.
- **PostgreSQL & Database View Optimization**: Pre-aggregated database view (`vw_page_cards`) and indexes to eliminate latency and N+1 queries. Note: SQLite is being phased out in favor of PostgreSQL as the primary production engine.
- **Semantic RAG Chunk Search**: High-dimensional chunk vector search across articles, notes, and videos directly from the homepage with jump-link document anchor highlights.
- **Multi-Model Embeddings & Comparison**: Side-by-side vector model comparison explorer (`/similarity/compare`), background reindexing, and active model source toggling.
- **Article Chat & Conversations Hub**: Sliding interactive Ollama chat drawer on articles and global dashboard (`/conversations`) preserving persistent discussion threads.
- **Personal Knowledge Notes & Monaco Editor**: Note and code paste ingestion (`/notes`), directory tree grouping, integrated full-page Monaco Editor (`/notes/editor`), and Obsidian vault `.zip` mirroring. Background ingestion applies titling, tagging, and filtered URL extraction while skipping AI wiki generation.
- **Autonomous Category Taxonomy State Machine**: Self-organizing knowledge taxonomy (`/taxonomy`) powered by `tev1` decision gates and living category wiki docs. Features cold-start category creation, 10-item partitioning inner loops into sub-categories, container branches, and automated crawling (`crawl_and_classify_all`).
- **Centralized Agent Memory & Message Board**: Cross-agent message board (`/agents/board`) coordinating lifecycle events, decision rationales, and pipeline observations across all autonomous workers.
- **Admin Portal Tabbed Layout**: Ergonomic, 5-tab dashboard with persistent tab state across General, Prompts, Backups, Media, and Diagnostics.
- **Custom Report Builder & ERP Data Grid**: Multi-table data grid (`/reports`) with dynamic joins, filtering, saved views, and high-volume streaming exports in `.csv`, `.json`, and native Excel `.xlsx`.
- **In-Browser Replit-Lite Workspaces & Pyodide Python WASM**: Full browser-based coding studio (`/workspaces`) with persistent multi-file workspaces stored in the database, Monaco Editor, live Pyodide Python 3 WASM execution runtime, sandboxed HTML/JS preview with console log interceptor, ZIP archive bundling, and ephemeral Ollama coding agent with interactive diff review and merge.
- **Model Evaluation Studio & Calibration Suite**: Dedicated evaluation studio (`/evals`) for side-by-side comparative testing across models and prompts (Prompt & Model Matrix), structured multi-question decision gating (`d1` default with 16k context window and `tev1` via `client.systemone`), and embedding retrieval benchmarks before production worker agent deployment.
- **Taxonomical Fact Management & Context Mesh**: Dedicated portal (`/facts`) and CRUDS + search API (`/api/context-mesh/statements`, `/api/context-mesh/search`) for atomic declarative context statements. Features hybrid, semantic vector, and lexical search, strict character limits (`max_fact_char_count`, default 144) with LLM condensation, vector deduplication (`fact_similarity_threshold`, 0.85), and automatic database purge of rejected statements.
- **7-Tier Biological Taxonomy & Topic Governance**: Knowledge groundings organized via 7 biological tiers (Kingdom = General Topic, Phylum/Class = 2-tier Sub-Topics, Order/Family = Source/Theme, Genus/Species = Article Coordinates) with an interactive Topic Governance registry (`/taxonomy`), allowed topic enforcement, approval/denial actions, and auto-reassignment queues.
- **Steered Taxonomy Tree, Gating Governance & Personal VK Layer**: User-steered hierarchical taxonomy tree schema (`SteeredTaxonomyNode`) with per-node gating criteria, domain/source blacklists, and frozen tree boundaries; layer-by-layer guided decision classification (Kingdom -> Phylum -> Class); content lifecycle automation (auto-freeze vs. auto-refetch with Gotify push alerts); complete taxonomy reset/nuke (`/api/taxonomy/nuke`); one-click 'Core Only' worker pause controls (`/api/jobs/pause-non-core`); and curated nested personal VK (value-knowledge) context layer injected into agent prompts.

---

## Codebase Structure

- `src/kb_web/config.py`: Configuration class extending the base `kb_core` configuration to support LLM, API keys, and web UI variables.
- `src/kb_web/models_orm.py`: SQLAlchemy ORM models, pgvector type decorator, `TaxonomyCategory`, `TaxonomyItem`, `AgentMessage`, and `vw_page_cards` view schema.
- `src/kb_web/models.py`: Pydantic validation schemas (`ParsedUrl` and `HTMLPage`) representing stored pages.
- `src/kb_web/server.py`: FastAPI application routing, route guards, and background tasks.
- `src/kb_web/taxonomy_state_machine.py`: Autonomous ontology classifier, `tev1` decision gate, 10-item partitioning loop, and crawler.
- `src/kb_web/agent_memory.py`: Cross-agent memory engine, channel dispatcher, and metrics aggregator.
- `src/kb_web/agent_tools.py`: Workspace agent primitives (`create_file`, `read_file`, `edit_file`, `post_memory`).
- `src/kb_web/taxonomy/steered_tree.py`: User-steered hierarchical taxonomy tree schema (`SteeredTaxonomyNode`), per-node gating, blacklists, and lifecycle rules.
- `src/kb_web/context_mesh/personal_vk.py`: Curated nested personal VK (value-knowledge) context layer management, persistence, and prompt injection.
- `src/kb_web/routers/rest_api.py`: Public JSON REST API endpoints (`/api/articles`, `/api/videos`, `/api/sites`, `/api/tags`).
- `src/kb_web/routers/taxonomy.py`: Interactive taxonomy tree browser, 7-tier ontology, Topic Governance, Fact Management UI (`/facts`), and context mesh CRUDS & search API.
- `src/kb_web/routers/agent_board.py`: Agent memory board UI and REST endpoints.
- `src/kb_web/routers/pages.py`: Web UI page controller with pagination and virtual site indexing.
- `src/kb_web/routers/conversations.py`: Persistent article-level and global Ollama chat conversations.
- `src/kb_web/routers/embeddings.py`: Multi-model embedding management, reindexing, and side-by-side comparison.
- `src/kb_web/routers/notes.py`: Personal knowledge notes, code paste ingestion, and Obsidian vault archives.
- `src/kb_web/routers/reports.py`: Dynamic report builder, multi-table joins, and streaming data exports.
- `src/kb_web/routers/evals.py`: Model Evaluation Studio (`/evals`), matrix runner, `d1`/`tev1` decision gating, and embedding retrieval benchmarks.
- `src/kb_web/routers/workspaces.py`: Persistent in-browser IDE workspaces, starter templates, file sync, ZIP export, and Ollama agent integration.
- `src/kb_web/worker.py`: Modular Autonomous Background Server Worker engine and job runner registry (`ServerJob` and `AutonomousWorker`).
- `src/kb_web/routers/worker.py`: REST and Admin API endpoints for inspecting, configuring, and triggering individual server jobs (`/api/jobs`, `/admin/jobs`).
- `src/kb_web/repo_importer.py`: Git repository cloning and knowledge base ingestion engine (`rpr` devtul shallow clone, markdown file tree generator).
- `src/kb_web/maintenance_agent.py`: Automated website maintenance agent sidecar, diagnostic tools, and background daemon.
- `src/kb_web/routers/errors.py`: REST API for inspecting, searching, and diagnosing logged server error incidents.
- `src/kb_web/cli.py`: Typer command launcher.
- `src/kb_web/templates/`: Jinja2 templates for login, dashboard lists, configuration inputs, and profile views.
- `browser_extension/`: Source directory containing manifest, options menu, and background worker for Chrome imports.
- `kb-web.service`: Systemd service template for Linux deployments.

---

## Git Branching & Release Lifecycle

The repository uses a 3-tier branch architecture to guarantee stability and reliable releases:
1. **`development`**: Primary trunk branch for active day-to-day feature work.
   - All feature, bugfix, and sprint branches (`feature/...`, `fix/...`) branch off `development`.
   - Work is submitted via draft PRs targeting `development`.
2. **`production`**: Pre-release staging and verified production baseline.
   - Merged from `development` once all automated test suites, UI component checks, and UAT pass cleanly.
3. **`master`**: Long-term stable release line.
   - Merged from `production` when major, tagged milestone releases are cut.

---

## Security & Hardening Architecture

When deployed to public networks or the open internet, `kb-web` enforces multi-layer defense-in-depth security controls:

### 1. Global Full-Site Authentication Guard
All web views, media assets, personal notes, in-browser workspaces, and API endpoints are fully gated:
- **UI Web Routes**: Any unauthenticated request to UI endpoints (`/`, `/pages`, `/notes`, `/workspaces`, `/similarity/...`, `/reports`, `/collections`, etc.) is intercepted by middleware and redirected with HTTP `303 See Other` to `/login?next={requested_url}`.
- **REST & Internal APIs**: Unauthenticated calls to `/api/...` return HTTP `401 Unauthorized` with JSON error messages. Clients can authenticate using either a valid session cookie (`kb_session`) or an API key passed via `X-API-Key` or `Authorization: Bearer <key>`.
- **Media Asset Gating**: All files under `/media/...` require authentication, preventing unauthorized access to personal attachments and downloaded video files.
- **Public Allowlist**: Gated access is strictly exempted only for login flow and essential PWA resources: `/login`, `/logout`, `/favicon.ico`, `/icon.png`, `/manifest.json`, and `/sw.js`.

### 2. Session Cookies, Random Session Secret & Rate Limiting
- **Cryptographically Random Session Secret (SEC-05)**: Session token HMAC signing uses an independent, high-entropy 32-byte secret (`KB_SESSION_SECRET` or persisted in `settings_external`), fully decoupled from the administrative password.
- **Scrypt Salted Password Hashing (SEC-06)**: Passwords are protected using standard `hashlib.scrypt` with random 16-byte salts (`scrypt$<salt>$<hash>`), with seamless transparent migration from legacy plaintext upon successful login. Plaintext secrets are strictly redacted from `kb-web.json` backup exports.
- **Cookie Security**: Authentication session tokens (`kb_session`) are signed and set with `HttpOnly=True`, `SameSite=Lax`, and dynamically enabled `Secure=True` whenever HTTPS is detected directly or through reverse-proxy headers (`X-Forwarded-Proto: https`).
- **Brute-Force Rate Limiting & Proxy Verification (SEC-01)**: The `POST /login` endpoint employs an in-memory sliding-window rate limiter per client IP (max 5 failed attempts per 60s) and a global lockout ceiling (max 50 failed attempts per 60s across all clients). Forwarded proxy headers (`X-Forwarded-For`) are only evaluated if the connecting IP matches configured `trusted_proxies` (`KB_TRUSTED_PROXIES`), extracting the rightmost untrusted hop to eliminate spoofing attacks.
- **Fail-Closed Default Credentials (SEC-04)**: Public default API keys (`kb-secret-key`) are rejected by default with HTTP `401 Unauthorized` unless explicitly permitted for local development via `KB_ALLOW_INSECURE_DEFAULTS=1`. Persistent warning banners alert administrators in the UI if default factory credentials remain active.
- **Constant-Time Verification**: All password and API key checks utilize `hmac.compare_digest` to prevent side-channel timing attacks.

### 3. HTTP Security Headers & Stored XSS Sanitization (SEC-02)
Every HTTP response automatically includes enterprise security headers:
- `Content-Security-Policy`: Strict policy restricting script execution, style loading, and frame ancestors.
- `X-Content-Type-Options: nosniff` (prevents MIME-type sniffing).
- `X-Frame-Options: SAMEORIGIN` (prevents clickjacking attacks).
- `Referrer-Policy: strict-origin-when-cross-origin` (prevents URL parameter leakage across domains).
- `X-XSS-Protection: 1; mode=block`.
- **Stored Markdown/HTML Sanitization**: All rendered wiki and page markdown content passes through `nh3` (high-performance Rust-based HTML allowlist sanitizer) before Jinja2 template delivery, stripping `<script>`, `<iframe>`, inline event handlers (`onerror`, `onload`), and dangerous URI schemes (`javascript:`).

### 4. Git Ingestion & Path Traversal Safeguards (SEC-03)
- **Safe Git Subprocess Execution**: Remote repository cloning strictly validates URLs against an allowlist protocol schema (`https://`, `http://`, `ssh://`, `git@`), forbidding leading dashes (argument injection) and `file://` / local paths. Subprocesses execute with `shell=False` across all platforms and enforce `-c protocol.file.allow=never` with `--` argument delimiters.

- **Obsidian Vault Archives**: Zip file extractions under `/api/notes/upload-vault` sanitize all archive member paths against directory traversal (`..`) and enforce target path canonicalization before writing files to disk.
- **Virtual Workspaces**: Workspace file CRUD endpoints (`/api/workspaces/...`) enforce path component validation to disallow directory escapes outside the workspace context.

### 5. Default Credential Alerts
The application actively detects whether default development credentials (`admin123` or `kb-secret-key`) remain active, logging security warnings on server boot and rendering prominent dismissible alert banners in the Admin Portal.

### 6. High-Contrast Muted Neon Dark Mode
The web interface features an integrated site-wide theme engine with an interactive circular Moon/Sun toggle in the navigation bar. Supports:
- **Aesthetic**: Deep slate/obsidian palette (`#090e17` / `#111827`) with crisp high-contrast typography and muted neon accents (electric cyan, neon violet, emerald, amber, rose).
- **Persistence**: Persists preference across page visits via `localStorage` with zero-flash (`prefers-color-scheme`) theme loading.

### 7. Autonomous Agentic RAG Reports & Configurable Pipeline
Research queries trigger a multi-sub-agent retrieval pipeline (`/reports/rag` or `kb-web-cli rag report`):
- **Retrieval Sub-Agents**: Parallel searches across taxonomy tags, vector chunk similarity (`pgvector` / SQLite fallback), and lexical full-text.
- **Decision Gating Matrix**: Evaluates candidate quality and relevance using native `ollama.systemone` multi-question decision gating (up to 64 questions per turn).
- **Customizable & Persistent Pipeline**: Fully configurable from the RAG screen (toggles for each search engine, doc retrieval limits, candidate pool size, top sources to synthesize, similarity thresholds, and custom gating questions) with persistence in the database.
- **Synthesis & Export**: Top evidence sources are synthesized into a publication-grade research report with one-click export into Knowledge Base Notes.

### 8. Dynamic Knowledge Tree, Steered Governance & Bulk Relocation
The /taxonomy and /facts portals provide a dynamic, multi-tier knowledge graph and personal context mesh:
- **Hierarchical Knowledge File Tree**: Organizes articles, notes, videos, and atomic context mesh statements into flexible folder nodes and biological coordinates.
- **Dynamic Tree Building**: Add root or nested folders (+ Folder) with optional qualification gating questions and domain blacklists; prune branches (Delete Folder) with recursive child reassignments.
- **Direct Topic/Sub-Topic Deletion**: Instantly and permanently delete unwanted topics and subtopics from the Governance registry with automatic DB entity cleanup.
- **Bulk Item & Fact Relocation**: Multi-select library items or context mesh facts and relocate them to any folder in a single atomic transaction.
- **Nested Personal VK Context**: Curate personal value-knowledge context (/api/context-mesh/personal-vk) injected into agent and decision prompts.



---

## Configuration Settings

The application is configured using environment variables, or alternatively, by placing a configuration file at `~/.kb/configs/kb-web.json` (editable directly inside the Admin portal).

| Variable | Default Value | Description |
|---|---|---|
| `KB_PASSWORD` | `admin123` | Passcode protecting administrative pages and imports. |
| `KB_API_KEY` | `kb-secret-key` | Token required in headers for Chrome Extension posts. |
| `KB_OLLAMA_HOST` | `http://localhost:11434` | Endpoint pointing to the Ollama server. |
| `KB_OLLAMA_MODEL` | `gemma4:latest` | LLM model target for wiki entries and tags. |
| `GOTIFY_URL` | None | Gotify host server address. |
| `GOTIFY_TOKEN` | None | Gotify application token. |
| `KB_WIKI_PROMPT` | System prompt | Custom prompt template for LLM cleanups. |

---

## Local Development

### 1. Synchronize Dependencies
Sync your virtual environment using `uv`:
```bash
uv sync
```

### 2. Launch Local Server
Use the CLI to launch the FastAPI application in development mode:
```bash
uv run kb-web serve --port 8050 --reload
```

Then visit `http://localhost:8050/pages` to view the archive index or `http://localhost:8050/` to log in and import new URLs.

---

## Database & Media CLI Commands (`kb-web db`)

`kb-web` provides a dedicated `db` command suite for database migration, PostgreSQL replication, snapshot backups, and YouTube video management:

```bash
# Migrate legacy SQLite database to PostgreSQL (targets: 'dev', 'test', or 'live')
uv run kb-web db migrate-sqlite --target test

# Deploy Alembic migrations across targets ('dev', 'test', 'live', or 'all')
uv run kb-web db deploy --target all

# Rollback Alembic migrations across targets to a revision or relative step (default: -1)
uv run kb-web db rollback --target dev --revision -1

# Export point-in-time multi-table JSON database snapshot to ~/.kb/kb-web_backups/
uv run kb-web db snapshot --target live

# Sync live database snapshot directly into test database
uv run kb-web db sync-snapshot

# Setup PostgreSQL streaming logical publication and subscription
uv run kb-web db replication-setup

# Inspect PostgreSQL replication slots, publications, and subscription status
uv run kb-web db replication-status --target test

# Backup all local YouTube videos into a ZIP archive (strict max 2 archives retention)
uv run kb-web db backup-videos

# Restore YouTube videos from backup ZIP into ~/.kb/media/videos and re-index
uv run kb-web db restore-videos kb_videos_backup_20260908_120000.zip

# Re-scan ~/.kb/media/videos and associate video files with database records
uv run kb-web db reindex-videos
```

---

## CLI Client Station (kb-cli / kb-web-cli)

`kb-web` includes a standalone console tool `kb-web-cli` for managing the server remotely:

- **Installation**: `kb-web-cli install` (prompts for server URL and CLI API key generated from Admin Dashboard).
- **Remote Server Restart**: `kb-web-cli restart` (sends authenticated remote restart trigger and polls `/api/health` until restored).
- **View Server Logs**: `kb-web-cli logs --limit 100` (inspect server logs remotely; limit choice is saved locally).
- **Ingest URL**: `kb-web-cli import <url>`
- **Query RAG Agent**: `kb-web-cli query "<prompt>"`
- **List Items**: `kb-web-cli list`
- **Actions**: `kb-web-cli action <action> <url>`
- **Collections**: `kb-web-cli collections --list`
- **Tags**: `kb-web-cli tags --list`
- **Workspace Snapshots & Agent Harness**:
  - `kb-web-cli workspace snapshots <ws_id>`: List all tagged snapshots for a workspace.
  - `kb-web-cli workspace snapshot <ws_id> --tag v1.0.0 --desc "Stable release"`: Create an immutable tagged snapshot.
  - `kb-web-cli workspace freeze <ws_id> <snapshot_id>`: Freeze snapshot and publish directly as a Knowledge Base article (`workspace://`).
  - `kb-web-cli workspace agent <ws_id>`: Launch interactive terminal coding agent paired with native `ollama.systemone` `tev1` decision routing and file tool execution.
- **Autonomous Agentic RAG Reports**:
  - `kb-web-cli rag report "<query>"`: Run multi-sub-agent retrieval (taxonomy tags, vector embeddings, full-text) with `tev1` decision matrix vetting (up to 64 questions per turn) and synthesize publication-grade research reports. Supports `--purpose`, `--output`, `--model`, and `--save-notes`.
  - `kb-web-cli export-obsidian --output kb_obsidian_vault.zip`: Export all ingested articles and YouTube transcripts (excluding Obsidian notes) into a structured ZIP vault (`_sources/` + `articles/` with frontmatter, Obsidian tags, and nearest-neighbor backlinks).
  - `kb-cli status`: Verify connectivity and API key authentication against the running server.
  - `kb-cli obsidian config --vault <path> --sources-dir _sources --articles-dir reference/articles`: Configure local vault directory and subpaths, syncing settings to the server.
  - `kb-cli obsidian sync [--dry-run] [--delete-stale]`: Fetch a fresh Obsidian vault export from the server and unpack/sync changed files into the configured vault paths.

---

## Chrome Browser Extension Setup

To load the manual sync browser extension on your local machine:

1. Open your browser's extensions page (`chrome://extensions/` for Chrome).
2. Enable **Developer mode** using the toggle in the top-right corner.
3. Click **Load unpacked** in the top-left corner.
4. Select the directory `/srv/kb-web/browser_extension` (or local equivalent).
5. Open the Extension Options page to configure:
   - **FastAPI API Endpoint URL**: `http://localhost:8050/api/import/html`
   - **Ingestion API Key**: matching `KB_API_KEY` (default: `kb-secret-key`)
6. Click the extension toolbar icon on any webpage to sync its HTML content. The icon badge indicates status: "SYNC" (blue), "OK" (green), "ERR" (red).

---

## Running Automated Tests

Run the test suite to verify route parsing and model constraints:
```bash
uv run pytest
```

> [!NOTE]
> Gotify alerts are globally mocked during automated test runs via `tests/test_server.py` to prevent spamming notification channels. However, if you are running tests in an environment where you want to be completely sure no notifications leak, you should unset the `GOTIFY_URL` and `GOTIFY_TOKEN` environment variables:
> - **Windows (PowerShell)**: `$env:GOTIFY_URL=""; $env:GOTIFY_TOKEN=""`
> - **Linux/macOS**: `GOTIFY_URL="" GOTIFY_TOKEN="" uv run pytest`

---

## Production Linux Server Deployment (Git Flow)

This codebase is deployed on a Linux server by cloning the repository to `/srv/kb-web/`.

### External Dependencies
For full YouTube link metadata and transcript extraction support, the production server requires:
- **`ffmpeg`**: Required by `yt-dlp` to download, convert, and merge video streams correctly.
- **JavaScript Runtime (`deno` or `node.js`)**: Required by `yt-dlp` to execute YouTube signature scripts for media extraction.

The provided service installation script (`scripts/install_service.sh`) will automatically check for and attempt to install these packages system-wide if run with sudo.

### 1. Clone & Set Ownership
Ensure the repository is checked out at `/srv/kb-web` and owned by your system user:
```bash
# Clone or move the repository
sudo git clone <repo_url> /srv/kb-web
sudo chown -R will:will /srv/kb-web
```

### 2. Setup Virtual Environment & Install
Synchronize the virtual environment and dependencies using `uv`:
```bash
cd /srv/kb-web
uv sync
```

### 3. Scaffolding Environment Variables
Create the environment configuration file:
```bash
cat <<EOF > /srv/kb-web/.env
KB_PASSWORD=your_secure_password
KB_API_KEY=your_extension_auth_key
KB_OLLAMA_HOST=http://localhost:11434
# GOTIFY_URL=http://your-gotify-server
# GOTIFY_TOKEN=your-token
EOF
```

### 4. Configure Systemd Service
Copy the systemd configuration file and reload the daemon:
```bash
sudo cp /srv/kb-web/kb-web.service /etc/systemd/system/kb-web.service
sudo systemctl daemon-reload
```

### 5. Manage Service
Enable and start the daemon:
```bash
sudo systemctl enable --now kb-web

# To check logs or status
sudo systemctl status kb-web
sudo journalctl -u kb-web -f
```
