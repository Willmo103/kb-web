# Consolidated Roadmap Rollup: Symbolic Repo Indexing & Unified Node Graph (#129, #130, #132)

This issue consolidates the remaining architectural milestones from **#129**, **#130**, and **#132**, documenting all completed foundations and the remaining implementation steps.

---

## 1. Completed Foundations (v0.5.12 – v0.5.16)

### A. Git Repository Ingestion & Directory Tree Indexing (Foundation for #129 & #130)
- Implemented shallow Git repository cloning and Markdown synthesis in `src/kb_web/repo_importer.py` (`POST /api/import/repo`, `/import?tab=repo`, and `kb-cli import-repo`).
- Generates structured repository overviews with commit history tables, ASCII directory trees, file filtering (`match` / `exclude` globs), and dense `ChunkEmbedding` vector indexing for RAG retrieval.

### B. Dynamic Knowledge Tree, Equal-Node Folder Graph & Bulk Placement (Phase 1 of #132)
- Replaced rigid biological tier assumptions with an equal-node hierarchical folder graph (`SteeredTaxonomyNode` in `src/kb_web/taxonomy/steered_tree.py` and `src/kb_web/taxonomy/engine.py`).
- Added interactive node creation (`+ Folder`), editing (`POST /api/taxonomy/topics/edit`), recursive pruning (`delete_node`), per-node qualification criteria, and domain blacklists.
- Added the **Library Imports & Placement** portal (`GET /api/taxonomy/library-items`) on `/taxonomy` with live search, preview/filtering, and atomic bulk relocation of articles/videos/notes (`POST /api/taxonomy/items/bulk-move`) and Context Mesh facts (`POST /api/taxonomy/facts/bulk-move`).
- Resolved all prerequisite Context Mesh & Topic Governance issues (**#122 – #128**): `/facts` CRUDS portal, vector similarity deduplication (`0.85`), decoupled `worker_job_executions` tracking, permanent deletion of rejected facts, 144-char LLM condensation (`MAX_FACT_CHAR_COUNT`), and allowed-topic governance.

---

## 2. Remaining Steps (Deferred Roadmap)

### Track 1: Symbolic Code Parsing & YAML Info Cards (from #129 & #130)
- [ ] **Persistent Managed Repo Storage**: Maintain cloned repositories in a dedicated managed workspace directory supporting incremental `git fetch` updates.
- [ ] **AST & Symbol-Level Code Decomposition (#129)**:
  - Separate executable source code parsing from prose documentation (`README.md` / `docs/`).
  - Parse modules, classes, functions, and call references via AST/reflection into `CodeSymbolicChunk` records.
  - Generate concise (300–400 char) structured YAML info cards (`$id`, `$refs.$repo`, `$refs.$module`, `$refs.$file`, `$refs.usages`, `doc`, line-mapped `source`) linked across symbols.
- [ ] **Master Repo-Level YAML Manifest (#130)**:
  - Generate top-level repository YAML manifests capturing VCS metadata (`$url`, `$owner`, contributors, branch heads, PR/commit summaries) and per-file SHA-256 / line-count manifests.

### Track 2: Relational Node Graph Table & Collection Phase-Out (Phase 2 of #132)
- [ ] **Dedicated Relational `nodes` Table Migration**:
  - Introduce a first-class relational `nodes` table (`id`, `parent_id` FK, sibling join links, `metadata` JSONB, and polymorphic item associations) superseding JSON-serialized tree storage.
- [ ] **Collection Deprecation & Migration**:
  - Provide a one-click migration mapping existing `Collection` and `CollectionItem` records into top-level graph nodes.
  - Phase out legacy `/collections` routes once all workflows (RAG scoping, Obsidian export grouping, and taxonomy routing) operate natively over graph node paths.
