# kb-web - Agent Instruction Guide

Welcome, Agent! This `GEMINI.md` file is the master instruction guide for the `kb-web` package. It outlines the package architecture, development standards, history, agent rules, and self-documentation workflow.

---

## Agent Initialization Rules

> [!IMPORTANT]
> **1. Understand Development Status on Initialization**
> Upon working in this repository, you MUST read and understand the current package status, past release iterations (v5 through v8), and architecture by reviewing this `GEMINI.md` file and `README.md`.
>
> **2. Public Documentation & Secrets Policy**
> This repository is **PUBLIC**. Never document or commit sensitive configuration details, private credentials, production tokens, or personal environment information.
>
> **3. Gated Pre-Commit & Build Verification**
> Before committing changes or submitting work for User Acceptance Testing (UAT), you MUST run pre-commit verification checks (`uv run pytest`, `uv run python build.py`) to guarantee that all unit tests pass and build artifacts compile cleanly. When running tests locally, ensure Gotify alerts are disabled to avoid spamming notification channels (by default, `kb_core.notifier.Gotify` is globally mocked in `tests/test_server.py`, but you can also unset `GOTIFY_URL` and `GOTIFY_TOKEN` in your shell environment).
>
> **4. Mandatory Self-Documentation Policy**
> Before completing any task iteration, feature addition, or bug fix, you MUST:
> - Document all user-facing and technical changes in `CHANGELOG.md` under the current version header.
> - Keep `README.md` updated with any CLI, service, configuration, or environment changes.
> - Update this `GEMINI.md` file if architecture, routes, or workflows evolve.
> - Log root causes and fixes using the `document-code-issue-and-fix` skill.
> - update local agent memories as needed;
>   - when encountering new information e.g. package caveats; deprication warnings, linter warnings, etc. by updating relevant documentation files. e.g. `avoid bare excepts or use ruff ignore comments '# noqa: E999'`,  `datetime.now()` is not timezone aware use `datetime.now(timezone.utc)` to avoid timezone warnings or linting errors. `os.urandom` should be used instead of `os.randint` for cryptographically secure random numbers.. etc.
>   - update
> **5. Strict Pre-Commit UI UAT & Artifact Verification**
> All UI modifications MUST undergo local User Acceptance Testing (UAT) before committing. You MUST:
> - Run template & theme verification (`ui-component-uat-check`).
> - Gather user feedback using interactive custom HTML forms (`collect-uat-feedback-and-create-issues`).
> - Automatically parse form JSON into actionable agent issues (`parse_uat_issues.py`).
> - Generate and commit VCS testing artifacts in `uat/reports/` (`generate-uat-testing-artifact`).
>
> **6. Production UI Naming & Terminology Standard**
> Never specify or copy verbatim conversational phrasing, internal developer jargon, or installed package branding (e.g. `tev1`, specific library feature tags, or casual chat phrasing like "ERP Grid") onto user-facing buttons, links, navigation, or headings in production code. Always normalize UI text into standard, professional, descriptive user labels (e.g., use "Reporting" instead of "ERP Grid", "Decision Gated" instead of "tev1 Decision Gated", "Article Profile" instead of "Engine Wiki Storage File", "Coding Assistant" instead of "Ollama Coding Agent"). Informal or verbatim conversational terms are strictly prohibited in production UI; if and only if helpful for locating elements during testing, such terms may be used in test descriptions, but production UI must always remain clean, intuitive, and normal.
>
> **7. Strict Configuration Transparency & Admin Exposure Rule**
> When a configuration value is needed or used in the application (such as batch sizes, classification limits, search top-k cutoffs, crawl depths, pagination counts, timeouts, or thresholds), it MUST NOT be hardcoded as an arbitrary hidden constant. It MUST be exposed to the Admin Portal (`/admin`), loaded into `config.py` or persisted in `SettingOllama`/`SettingExternal`, and documented for both the user and agents.

---

## Package Overview & Ecosystem Role

`kb-web` is the central web ingestion portal, PWA target, Chrome browser extension endpoint, and knowledge curation app in the `kb` (Knowledge-Base) suite. It enables users to:
1. **Ingest Web Content**: Ingest URLs via PWA share target, Chrome browser extension, or direct API endpoint (`/api/import/html`).
2. **AI Wiki & Tag Curation**: Clean and restructure scraped pages into clean markdown wiki entries with Ollama LLMs and assign curated tags.
3. **Vector & Semantic Search**: Index and search web knowledge using Qdrant vector database and EmbeddingGemma models.
4. **Virtual Sites & Links**: Group related ingested URLs into virtual domain portals and custom link collections.
5. **YouTube & Media Tools**: Extract metadata, transcripts, and video details using `yt-dlp` and `ffmpeg`.
6. **MCP & REST Endpoints**: Expose Model Context Protocol (MCP) server endpoints (`kb-web-mcp.service`) and standardized REST endpoints (`/api/articles`, `/api/videos`, `/api/sites`, `/api/tags`) for external AI agents and frontend consuming.
7. **Database View & Pagination**: Serve indexed web cards via pre-aggregated PostgreSQL view `vw_page_cards` with responsive UI pagination. Note: SQLite is being phased out in favor of PostgreSQL.
8. **In-Browser Workspaces & Python WASM**: Host persistent multi-file coding workspaces (`/workspaces`) with Monaco Editor, Pyodide Python WASM, sandboxed web preview, and ephemeral Ollama agent pairing.
9. **Full-Site Authentication & Hardening**: Protect all UI and REST endpoints behind session cookies or API keys, brute-force rate limiter on login, security headers, ZipSlip prevention, and default credential alerts.
10. **Agentic RAG & Tev1 Decision Scoring**: Multi-sub-agent retrieval engine (tag taxonomy search, vector chunk search, full-text lexical search) coupled with native `ollama.systemone` `tev1` multi-question decision gating (up to 64 questions per turn) to vet candidates and compile publication-grade research reports (`/reports/rag`, `kb-web-cli rag report`).
11. **Autonomous Server Worker & Auto-Curation**: Periodic async worker engine (`src/kb_web/worker.py`) that monitors the database for newly imported pages, curates missing AI wikis and tags one-by-one with graceful error handling, and provides extensible hook foundations for synthetic QA generation, RAG evaluation, and autonomous link crawling.
12. **Modular Server Jobs & Dedicated Agents**: Decoupled background job registry (`src/kb_web/worker.py` and `/api/jobs`, `/admin/jobs`) allowing independent scheduling intervals (`interval_minutes`), individual model bindings (LLM, embedding, decision models), toggle states, and on-demand trigger runs.
13. **Git Repository Web Ingestion**: Pull remote Git repositories directly from the web interface (`/import` tab 3), perform shallow clone analysis (`src/kb_web/repo_importer.py`), generate markdown directory trees, and index source code into the knowledge base (`POST /api/import/repo`).
14. **Model Evaluation Studio & Decision Calibration**: Top-level interactive evaluation portal (`/evals`) allowing comparative side-by-side model and prompt matrix testing, `d1`/`tev1` multi-question decision gating with 16k context window, per-model generation options, and prompt promotion to server instructions or custom agents.
15. **Autonomous Topic-Expert Custom Agents & Living Topic Wikis**: Autonomous topic agents with self-directed task queues, working memory observations (`agent_observations`), living markdown topic wikis with logical paths and citations (`/wiki/{agent_id}/{path}`), and dynamic canvas pages (`/pages/agent/{hash_id}`) supporting themed and raw rendering modes.
16. **Human-In-The-Loop (HITL) Python Kernel**: Strictly gated execution environment (`src/kb_web/python_kernel.py`) for agents executing Python in the project `.venv`, requiring explicit human review and interactive approval dialogs before execution.
17. **Perpetual Notification Center & History Portal**: Permanent record of ingestion notifications, agent alerts, and background tasks (`/notifications`), with server-side pagination, stage/status filters, and batch management.
18. **7-Tier Biological Taxonomy & AI Topic Governance**: Living hierarchical knowledge grounding based on 7 biological tiers (Kingdom = General Topic, Phylum/Class = 2-level Sub-Topics, Order/Family = Source Domain/Collection, Genus/Species = Unique Item Coordinates) coupled with a governance registry (`taxonomy_topics`), allowed topic constraints, approval/denial workflows, and automated reassignment queues.
19. **Taxonomical Fact Management & Atomic Context Mesh**: Dedicated portal (`/facts`) and CRUDS + search API (`/api/context-mesh/statements`, `/api/context-mesh/search`) for atomic declarative facts, equipped with LLM length condensation (`max_fact_char_count`, default 144), vector similarity deduplication (`fact_similarity_threshold`, 0.85), and automatic deletion of rejected facts.
20. **Steered Taxonomy Tree, Gating Governance & Personal VK Layer**: User-steered hierarchical taxonomy tree schema (`SteeredTaxonomyNode`) with per-node gating criteria, domain/source blacklists, and frozen tree enforcement; layer-by-layer guided decision classification (Kingdom -> Phylum -> Class); content lifecycle automation (auto-freeze vs. auto-refetch with Gotify push notifications); taxonomy reset/nuke endpoint (`/api/taxonomy/nuke`); one-click 'Core Only' worker pause controls (`/api/jobs/pause-non-core`); and curated nested personal VK (value-knowledge) context layer injected into agent prompts.
21. **Dynamic Knowledge Tree, Folder Graph & Bulk Relocation**: Flexible multi-level knowledge file-tree graph beyond rigid biology tiers; dynamic root and nested folder node creation (`+ Folder`, `add_node`) and recursive pruning (`delete_node`); direct permanent deletion of unwanted topics and subtopics (`/api/taxonomy/topics/delete`); and atomic bulk relocation of pages, notes, videos (`/api/taxonomy/items/bulk-move`) and context mesh statements (`/api/taxonomy/facts/bulk-move`) across tree coordinates.
22. **Obsidian Vault ZIP Export & Database-Backed Image Caching**: Export engine (`src/kb_web/obsidian_export.py`, `/admin/export/obsidian`, `kb-web-cli export-obsidian`) packaging articles and YouTube transcripts (excluding `note://` notes) into `_sources/<site>/<dot.joined.path>.md` and `articles/<collection>/<site>/<title>.md` with YAML frontmatter, Obsidian inline `#tags`, LLM title conflict resolution, and embedding nearest-neighbor backlinks; coupled with SHA-256 binary image caching (`CachedImage` / `src/kb_web/image_cache.py`), public `static/cached_images/` synchronization, import-time Markdown image rewriting, and lazy backfill on expanding Original Markdown (`POST /api/pages/cache-images`).
23. **Browser Extension v2 Companion, YouTube Cookie Sync & Pasted Text Import**: Multi-tab Manifest V3 browser companion (`browser_extension/popup.html`, `src/kb_web/routers/extension_api.py`) supporting instant converted Markdown & AI Wiki downloads, `localStorage` Chat backed by the `wiki_curation` Agent Configuration with active-tab JS / Pyodide WASM Python / downloadable file tools and prompt variable injection, upload history, FTS & RAG search across articles/videos/notes, bookmark sync to `/links`, and browser YouTube cookie sync (`youtube_cookies.txt`) for `yt-dlp`; plus direct Pasted Text Article ingestion (`POST /api/import/text`, `/import?tab=paste`) and clickable eye-toggle masking on all password/secret inputs.

---

## Local Agent Rules (`.agent/rules/`)

- [development_rules.md](file:///c:/Users/Will/Desktop/will_mono/remotes/kb-mono/remotes/kb-web/.agent/rules/development_rules.md): Monorepo spirit, vertical slices, SQLite/Pydantic, Typer CLI + daemons.
- [documentation_rules.md](file:///c:/Users/Will/Desktop/will_mono/remotes/kb-mono/remotes/kb-web/.agent/rules/documentation_rules.md): Self-documentation, changelog policies, and README sync.
- [python_coding_rules.md](file:///c:/Users/Will/Desktop/will_mono/remotes/kb-mono/remotes/kb-web/.agent/rules/python_coding_rules.md): FastAPI, Pydantic, Qdrant, Ollama, and test standards.
- [git_rules.md](file:///c:/Users/Will/Desktop/will_mono/remotes/kb-mono/remotes/kb-web/.agent/rules/git_rules.md): Git branching, commit formatting, and working tree standards.
- [uat_and_ui_testing_rules.md](file:///c:/Users/Will/Desktop/will_mono/remotes/kb-mono/remotes/kb-web/.agent/rules/uat_and_ui_testing_rules.md): Pre-commit UI UAT overview & testing artifact standard.
- [ui_component_uat_rules.md](file:///c:/Users/Will/Desktop/will_mono/remotes/kb-mono/remotes/kb-web/.agent/rules/ui_component_uat_rules.md): Strict UAT rules for Jinja2 templates, CSS, PWA & Extension UI.
- [vcs_testing_artifact_rules.md](file:///c:/Users/Will/Desktop/will_mono/remotes/kb-mono/remotes/kb-web/.agent/rules/vcs_testing_artifact_rules.md): VCS testing artifact generation and commit requirements (`uat/`).
- [custom_html_feedback_rules.md](file:///c:/Users/Will/Desktop/will_mono/remotes/kb-mono/remotes/kb-web/.agent/rules/custom_html_feedback_rules.md): Interactive HTML form feedback collection & issue parser workflow.
- [user_intent_rules.md](file:///c:/src/kb-web/.agents/rules/user_intent_rules.md): User intent primacy and mandatory multiple-choice disambiguation.

---

## Local Agent Skills (`.agent/skills/`)

- [collect-uat-feedback-and-create-issues](file:///c:/Users/Will/Desktop/will_mono/remotes/kb-mono/remotes/kb-web/.agent/skills/collect-uat-feedback-and-create-issues/SKILL.md): Generates interactive HTML feedback form, parses JSON form response into agent issues via `parse_uat_issues.py`.
- [generate-uat-testing-artifact](file:///c:/Users/Will/Desktop/will_mono/remotes/kb-mono/remotes/kb-web/.agent/skills/generate-uat-testing-artifact/SKILL.md): Generates VCS testing logs and reports in `uat/` via `generate_uat_report.py`.
- [ui-component-uat-check](file:///c:/Users/Will/Desktop/will_mono/remotes/kb-mono/remotes/kb-web/.agent/skills/ui-component-uat-check/SKILL.md): Pre-commit automated template & theme check via `verify_ui_templates.py`.
- [pre-commit-checks](file:///c:/Users/Will/Desktop/will_mono/remotes/kb-mono/remotes/kb-web/.agent/skills/pre-commit-checks/SKILL.md): Runs `uv sync`, `pytest`, `ruff`, and `build.py`.
- [document-code-issue-and-fix](file:///c:/Users/Will/Desktop/will_mono/remotes/kb-mono/remotes/kb-web/.agent/skills/document-code-issue-and-fix/SKILL.md): Formats changelog logs and bug fix records.
- [kb-web-browser-extension](file:///c:/Users/Will/Desktop/will_mono/remotes/kb-mono/remotes/kb-web/.agent/skills/kb-web-browser-extension/SKILL.md): Extension testing & configuration.
- [kb-web-service-management](file:///c:/Users/Will/Desktop/will_mono/remotes/kb-mono/remotes/kb-web/.agent/skills/kb-web-service-management/SKILL.md): Systemd service configuration.
- [gh-cli-operations](file:///c:/src/kb-web/.agents/skills/gh-cli-operations/SKILL.md): Guarded execution wrapper for GitHub CLI (`gh`) operations with observability, structured JSON logging, and safety dry-runs.
- [live-server-test](file:///c:/src/kb-web/.agents/skills/live-server-test/SKILL.md): Uses curl to test and audit site routes against a live running test/production server without executing admin operations.
- [code-review-issue-generator](file:///c:/src/kb-web/.agents/skills/code-review-issue-generator/SKILL.md): Generates interactive single-page HTML audit reports with dynamic charts, search, filters, and guarded GitHub issue creation scripts.

## Local Agent Memories
- [package_caveats.md](file:///c:/src/kb-web/.agents/memories/package_caveats.md) — Known quirks and gotchas for core dependencies (`yt-dlp`, `jinja2`, `sqlite3`/PostgreSQL, `monaco`, `hmac`).
- [github_cli_guardrails.md](file:///c:/src/kb-web/.agents/memories/github_cli_guardrails.md) — Safe patterns and guardrails for `gh` CLI invocations.

## Git Branching Strategy & Tiered Release Lifecycle

The repository enforces a strict 3-tier branch architecture:
1. `development`: The primary trunk branch for active day-to-day development.
   - All feature, bugfix, and sprint branches (`feature/...`, `fix/...`, `agent/...`) MUST branch off the latest `development` branch (`git checkout -b feature/... development`).
   - Pull requests for ongoing work are opened into `development` (`gh pr create --draft --base development`).
2. `production`: The pre-release staging and verified baseline branch.
   - Once features, test suites, and UAT pass all pre-commit verification checks (`uv run pytest`, `build.py`), verified increments are merged from `development` into `production`.
3. `master`: The stable long-term production release line.
   - Merged from `production` only when formal major releases are cut and deployed.

## Chat Turn Instructions

- Artifacts: All artifacts (`implementation_plan.md`, `walkthrough.md`, etc.) should always be saved in the `./.artifacts` folder in the root of the project.
 - a *subfolder* should be created for the specific action that is being taken; e.g. `/.artifacts/feature-001/` This should **match the git branch from the `development` branch that the feature or fix is being developed on**.
 - All files should be in **Markdown** format with clear headings and sections.
 - all user feedback for the given turn should be documented as `user_feedback.md` in the artifacts folder. This should be done **before** any code is changed or committed. If no feedback is received, then this file should still be created and documented as such.
 - **Implementation Plan Presentation**: You must ALWAYS present your implementation plan directly to the user in your response immediately after saving it in the artifacts folder, before asking for confirmation or proceeding to write code.

