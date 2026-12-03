# User Feedback: Browser Extension v2, Sensitive Input Masking, Issues #122-#132 Rollup & Issue #134

## Request Context
- **Date**: 2026-12-02
- **Branch**: `feature/browser-extension-v2-and-sensitive-inputs` (followed by `feature/issue-134-import-pasted-text`)
- **Directives**:
  1. Browser Extension v2:
     - Immediately download converted markdown from a posted browser page once converted.
     - Multi-tab popup modal: Chat tab, Upload History tab, FTS & RAG Search tab (articles/videos/notes with markdown/wiki download), Ingest tab (`download-article` and `download-wiki` buttons), Sync & Tools tab.
     - Sync any or all browser bookmarks as links on `kb-web`.
     - Sync browser YouTube cookies for `yt-dlp` downloader.
     - Browser-cached (`localStorage`) Chat interface using Wiki Agent model config + custom system prompt, prompt variable injection (`{{selection}}`, `{{url}}`, `{{title}}`, `{{page_text}}`, `{{page_markdown}}`), active-tab JS execution tool, sandboxed WASM Python tool (Pyodide), and downloadable file creation tool.
  2. Application Updates:
     - Mask all passwords and sensitive inputs (`login.j2.html`, `admin.j2.html`, `browser_extension/`) with a clickable eye span toggle to view plaintext.
     - Update and close resolved issues `#122`–`#132`, rolling up pending issues into a single consolidated issue.
     - Complete Issue `#134` (`import pasted text`) in a dedicated feature branch and merge.
