"""
FastAPI Router powering the Browser Extension v2 Companion Popup & Tools.

Provides endpoints for:
- Immediate HTML-to-Markdown conversion + background curation (`/api/ext/import-page`)
- Fetching converted article Markdown & rendered AI Wiki for download (`/api/ext/page-markdown`)
- Unified FTS & semantic RAG search across articles, videos, and notes (`/api/ext/search`)
- Syncing browser bookmarks to `kb-web` links (`/api/ext/bookmarks/sync`)
- Syncing browser YouTube cookies into Netscape format for `yt-dlp` (`/api/ext/youtube/cookies`)
- Browser Chat backed by the `wiki_curation` Agent Configuration + browser tool protocol (`/api/ext/chat`)
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import logging
import os
import re
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from bs4 import BeautifulSoup  # type: ignore
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import or_

from ..base import (
    _get_ollama_client,
    config,
    db_session,
    is_request_authenticated,
)
from ..html_cleaner import extract_links_from_raw_html, html_to_clean_markdown
from ..models import HTMLImportPayload, HTMLPage, extract_youtube_video_id
from ..models_orm import (
    AgentConfiguration,
    ChunkEmbedding,
    FetchedPage,
    Link,
    Note,
    PageVersion,
    WikiVersion,
)
from ..utils import (
    cosine_similarity,
    fetch_youtube_video_page,
    get_active_embedding_model,
    serialize_page_for_db,
    utc_now_iso,
)
from .api import _curate_imported_html_page

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/ext", tags=["Browser Extension"])


def verify_ext_auth(request: Request) -> None:
    """Authenticates via X-API-Key, Bearer token, or active browser session cookie."""
    if is_request_authenticated(request):
        return
    raise HTTPException(status_code=401, detail="Unauthorized: Valid API key or session required.")


class BookmarkItem(BaseModel):
    url: str
    title: Optional[str] = None
    folder: Optional[str] = None


class BookmarkSyncPayload(BaseModel):
    bookmarks: List[BookmarkItem] = Field(default_factory=list)


class BrowserCookieItem(BaseModel):
    domain: str
    name: str
    value: str
    path: str = "/"
    secure: bool = False
    expirationDate: Optional[float] = None
    httpOnly: bool = False


class YouTubeCookiesPayload(BaseModel):
    cookies: List[BrowserCookieItem] = Field(default_factory=list)
    cookies_txt: Optional[str] = None


class ExtChatMessage(BaseModel):
    role: str
    content: str


class ExtChatRequest(BaseModel):
    messages: List[ExtChatMessage]
    system_prompt: Optional[str] = None
    model: Optional[str] = None
    allow_js_tool: bool = False
    allow_python_tool: bool = True
    allow_file_tool: bool = True


_KB_TOOL_BLOCK_RE = re.compile(r"```kb_tool\s*\n(.*?)\n```", re.DOTALL)


def _parse_tags(raw: Any) -> List[str]:
    if not raw:
        return []
    if isinstance(raw, list):
        return [str(x) for x in raw if x]
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return [str(x) for x in parsed if x]
        except Exception:
            return [t.strip() for t in raw.split(",") if t.strip()]
    return []


@router.post("/import-page", dependencies=[Depends(verify_ext_auth)])
def ext_import_page(
    payload: HTMLImportPayload,
    request: Request,
    background_tasks: BackgroundTasks,
) -> Dict[str, Any]:
    """Converts posted browser HTML to clean Markdown immediately, saves FetchedPage,
    schedules background wiki/tag/embedding curation, and returns the converted Markdown
    so the browser plugin can immediately download or inspect it.
    """
    url = (payload.url or "").strip()
    if not url:
        raise HTTPException(status_code=400, detail="URL is required.")

    html_content = payload.html_content or ""
    video_id = extract_youtube_video_id(url)
    page_data: Optional[HTMLPage] = None

    if video_id:
        try:
            page_data = fetch_youtube_video_page(url, video_id)
            if payload.title and (
                not page_data.title or page_data.title == f"YouTube Video {video_id}"
            ):
                page_data.title = payload.title
        except Exception as e:
            logger.warning(f"YouTube extraction fallback for {url}: {e}")
            page_data = None

    if not page_data:
        links = extract_links_from_raw_html(html_content, base_url=url)
        md_content = html_to_clean_markdown(html_content)
        soup = BeautifulSoup(html_content, "html5lib")
        title = (payload.title or "").strip()
        if not title and soup.title and soup.title.string:
            title = soup.title.string.strip()
        if not title:
            title = urlparse(url).netloc or url

        page_data = HTMLPage(
            url=url,
            title=title,
            html_content=html_content,
            md_content=md_content,
            links=links,
            html_content_hash=hashlib.sha256(html_content.encode("utf-8")).hexdigest(),
            md_content_hash=hashlib.sha256(md_content.encode("utf-8")).hexdigest(),
            fetched_at=utc_now_iso(),
            description=getattr(payload, "description", "") or "",
            keywords=[],
            tags=[],
        )

    base_url = str(request.base_url).rstrip("/")
    view_url = f"{base_url}/view/page?url={page_data.safe_url}"

    existing_wiki = ""
    with db_session() as session:
        existing = session.query(FetchedPage).filter_by(url=url).first()
        if existing:
            existing_wiki = existing.description or ""
            if existing.html_content_hash == page_data.html_content_hash and existing.md_content:
                latest_wv = (
                    session.query(WikiVersion)
                    .filter_by(url=url)
                    .order_by(WikiVersion.id.desc())
                    .first()
                )
                wiki_md = (latest_wv.wiki_content if latest_wv and latest_wv.wiki_content else None) or existing_wiki
                return {
                    "status": "success",
                    "unchanged": True,
                    "url": url,
                    "title": existing.title or page_data.title,
                    "md_content": existing.md_content,
                    "wiki_content": wiki_md or "",
                    "wiki_ready": bool(wiki_md and wiki_md.strip()),
                    "view_url": view_url,
                    "fetched_at": existing.fetched_at,
                }
            session.add(
                PageVersion(
                    url=existing.url,
                    title=existing.title,
                    html_content=existing.html_content,
                    md_content=existing.md_content,
                    links=existing.links,
                    html_content_hash=existing.html_content_hash,
                    md_content_hash=existing.md_content_hash,
                    fetched_at=existing.fetched_at,
                    description=existing.description,
                    keywords=existing.keywords,
                    tags=existing.tags,
                )
            )

        serialized, _ = serialize_page_for_db(page_data)
        if getattr(config, "cache_images_on_import", True) and page_data.md_content:
            try:
                from ..image_cache import cache_and_rewrite_markdown_images

                rewritten_md, cached_count = cache_and_rewrite_markdown_images(
                    page_data.md_content,
                    base_url=page_data.url,
                    session=session,
                    max_bytes=getattr(config, "image_cache_max_bytes", 10485760),
                    allow_internal=getattr(config, "allow_internal_urls", False),
                )
                if cached_count > 0:
                    page_data.md_content = rewritten_md
                    page_data.md_content_hash = hashlib.sha256(
                        rewritten_md.encode("utf-8")
                    ).hexdigest()
                    serialized["md_content"] = page_data.md_content
                    serialized["md_content_hash"] = page_data.md_content_hash
            except Exception:
                pass

        if existing:
            for k, v in serialized.items():
                setattr(existing, k, v)
        else:
            session.add(FetchedPage(**serialized))

    background_tasks.add_task(_curate_imported_html_page, page_data, view_url)

    return {
        "status": "success",
        "unchanged": False,
        "url": url,
        "title": page_data.title,
        "md_content": page_data.md_content or "",
        "wiki_content": page_data.description or "",
        "wiki_ready": bool(page_data.description and page_data.description.strip()),
        "view_url": view_url,
        "fetched_at": page_data.fetched_at,
    }


@router.get("/page-markdown", dependencies=[Depends(verify_ext_auth)])
def ext_get_page_markdown(url: str = Query(..., description="Target page or note URL")) -> Dict[str, Any]:
    """Retrieves both the raw/converted article Markdown and the AI-rendered Wiki Markdown."""
    target_url = url.strip()
    with db_session() as session:
        # Check Note table first if note://
        if target_url.startswith("note://"):
            note = session.query(Note).filter_by(url=target_url).first()
            if note:
                return {
                    "status": "ok",
                    "url": note.url,
                    "title": note.title or note.url,
                    "item_type": "notes",
                    "md_content": note.content or "",
                    "wiki_content": note.wiki_summary or note.content or "",
                    "wiki_ready": bool((note.wiki_summary or note.content or "").strip()),
                    "tags": _parse_tags(note.tags),
                    "fetched_at": note.updated_at or note.created_at or "",
                    "wiki_model": None,
                }

        page = session.query(FetchedPage).filter_by(url=target_url).first()
        if not page:
            note = session.query(Note).filter_by(url=target_url).first()
            if note:
                return {
                    "status": "ok",
                    "url": note.url,
                    "title": note.title or note.url,
                    "item_type": "notes",
                    "md_content": note.content or "",
                    "wiki_content": note.wiki_summary or note.content or "",
                    "wiki_ready": bool((note.wiki_summary or note.content or "").strip()),
                    "tags": _parse_tags(note.tags),
                    "fetched_at": note.updated_at or note.created_at or "",
                    "wiki_model": None,
                }
            raise HTTPException(status_code=404, detail=f"Item not found: {target_url}")

        latest_wv = (
            session.query(WikiVersion)
            .filter_by(url=target_url)
            .order_by(WikiVersion.id.desc())
            .first()
        )
        wiki_md = (
            (latest_wv.wiki_content if latest_wv and latest_wv.wiki_content else None)
            or page.description
            or ""
        )
        item_type = (
            "notes"
            if target_url.startswith("note://")
            else ("videos" if extract_youtube_video_id(target_url) else "articles")
        )
        return {
            "status": "ok",
            "url": page.url,
            "title": page.title or page.url,
            "item_type": item_type,
            "md_content": page.md_content or "",
            "wiki_content": wiki_md,
            "wiki_ready": bool(wiki_md.strip()),
            "tags": _parse_tags(page.tags),
            "fetched_at": page.fetched_at or "",
            "wiki_model": (latest_wv.model_name if latest_wv else None) or page.wiki_model,
        }


def _classify_url_type(url: str) -> str:
    if (url or "").startswith("note://"):
        return "notes"
    if extract_youtube_video_id(url or ""):
        return "videos"
    return "articles"


def _make_snippet(text_val: str, query: str, max_chars: int = 200) -> str:
    clean = re.sub(r"\s+", " ", (text_val or "").strip())
    if not clean:
        return ""
    low_q = (query or "").strip().lower()
    if low_q:
        idx = clean.lower().find(low_q)
        if idx != -1:
            start = max(0, idx - 60)
            end = min(len(clean), idx + max_chars - 60)
            prefix = "..." if start > 0 else ""
            suffix = "..." if end < len(clean) else ""
            return f"{prefix}{clean[start:end]}{suffix}"
    return clean[:max_chars] + ("..." if len(clean) > max_chars else "")


@router.get("/search", dependencies=[Depends(verify_ext_auth)])
def ext_search_items(
    q: str = Query("", description="Search query"),
    mode: str = Query("fts", pattern="^(fts|rag)$"),
    item_type: str = Query("all", pattern="^(all|articles|videos|notes)$"),
    limit: int = Query(20, ge=1, le=50),
) -> Dict[str, Any]:
    """Offers FTS (lexical) and RAG (semantic vector) search across articles, videos, and notes."""
    query_str = q.strip()
    results: List[Dict[str, Any]] = []

    with db_session() as session:
        if mode == "rag" and query_str:
            try:
                model_name = get_active_embedding_model(session)
                client = _get_ollama_client()
                prompt = (
                    f"search_query: {query_str}"
                    if ("gemma" in model_name or "nomic" in model_name)
                    else query_str
                )
                emb_resp = client.embeddings(model=model_name, prompt=prompt)
                q_vec = (
                    emb_resp.get("embedding")
                    if isinstance(emb_resp, dict)
                    else getattr(emb_resp, "embedding", None)
                )
                if q_vec:
                    chunks = (
                        session.query(ChunkEmbedding)
                        .filter(ChunkEmbedding.model_name == model_name)
                        .all()
                    )
                    best_by_url: Dict[str, Dict[str, Any]] = {}
                    for ch in chunks:
                        if not ch.source_id or not ch.chunk_vector:
                            continue
                        ctype = _classify_url_type(ch.source_id)
                        if item_type != "all" and ctype != item_type:
                            continue
                        vec = (
                            json.loads(ch.chunk_vector)
                            if isinstance(ch.chunk_vector, str)
                            else list(ch.chunk_vector)
                        )
                        score = cosine_similarity(q_vec, vec)
                        prev = best_by_url.get(ch.source_id)
                        if prev is None or score > prev["score"]:
                            best_by_url[ch.source_id] = {
                                "url": ch.source_id,
                                "title": ch.source_title or ch.source_id,
                                "item_type": ctype,
                                "score": round(float(score), 4),
                                "snippet": _make_snippet(ch.chunk_content or "", query_str),
                            }

                    ranked = sorted(best_by_url.values(), key=lambda x: x["score"], reverse=True)[:limit]
                    urls = [r["url"] for r in ranked]
                    pages_map = {
                        p.url: p
                        for p in session.query(FetchedPage).filter(FetchedPage.url.in_(urls)).all()
                    } if urls else {}
                    notes_map = {
                        n.url: n
                        for n in session.query(Note).filter(Note.url.in_(urls)).all()
                    } if urls else {}

                    for r in ranked:
                        u = r["url"]
                        if u in pages_map:
                            p = pages_map[u]
                            r["title"] = p.title or r["title"]
                            r["has_md"] = bool((p.md_content or "").strip())
                            r["has_wiki"] = bool((p.description or "").strip())
                            r["tags"] = _parse_tags(p.tags)
                            r["fetched_at"] = p.fetched_at or ""
                        elif u in notes_map:
                            n = notes_map[u]
                            r["title"] = n.title or r["title"]
                            r["has_md"] = bool((n.content or "").strip())
                            r["has_wiki"] = bool((n.wiki_summary or "").strip())
                            r["tags"] = _parse_tags(n.tags)
                            r["fetched_at"] = n.updated_at or n.created_at or ""
                        else:
                            r["has_md"] = True
                            r["has_wiki"] = False
                            r["tags"] = []
                            r["fetched_at"] = ""
                        results.append(r)

                    if results:
                        return {"status": "ok", "mode": "rag", "items": results}
            except Exception as e:
                logger.warning(f"Extension RAG search fallback to FTS: {e}")

        # FTS / Lexical Search across FetchedPage and Note
        like_pat = f"%{query_str}%" if query_str else "%"

        if item_type in ("all", "articles", "videos", "notes"):
            page_q = session.query(FetchedPage)
            if query_str:
                page_q = page_q.filter(
                    or_(
                        FetchedPage.title.ilike(like_pat),
                        FetchedPage.md_content.ilike(like_pat),
                        FetchedPage.description.ilike(like_pat),
                        FetchedPage.tags.ilike(like_pat),
                        FetchedPage.url.ilike(like_pat),
                    )
                )
            for p in page_q.order_by(FetchedPage.fetched_at.desc()).limit(limit * 2).all():
                ctype = _classify_url_type(p.url)
                if item_type != "all" and ctype != item_type:
                    continue
                results.append(
                    {
                        "url": p.url,
                        "title": p.title or p.url,
                        "item_type": ctype,
                        "score": None,
                        "snippet": _make_snippet(p.description or p.md_content or "", query_str),
                        "has_md": bool((p.md_content or "").strip()),
                        "has_wiki": bool((p.description or "").strip()),
                        "tags": _parse_tags(p.tags),
                        "fetched_at": p.fetched_at or "",
                    }
                )
                if len(results) >= limit:
                    break

        if item_type in ("all", "notes") and len(results) < limit:
            seen_urls = {r["url"] for r in results}
            note_q = session.query(Note)
            if query_str:
                note_q = note_q.filter(
                    or_(
                        Note.title.ilike(like_pat),
                        Note.content.ilike(like_pat),
                        Note.wiki_summary.ilike(like_pat),
                        Note.tags.ilike(like_pat),
                    )
                )
            for n in note_q.order_by(Note.id.desc()).limit(limit).all():
                if n.url in seen_urls:
                    continue
                results.append(
                    {
                        "url": n.url,
                        "title": n.title or n.url,
                        "item_type": "notes",
                        "score": None,
                        "snippet": _make_snippet(n.wiki_summary or n.content or "", query_str),
                        "has_md": bool((n.content or "").strip()),
                        "has_wiki": bool((n.wiki_summary or "").strip()),
                        "tags": _parse_tags(n.tags),
                        "fetched_at": n.updated_at or n.created_at or "",
                    }
                )
                if len(results) >= limit:
                    break

    return {"status": "ok", "mode": mode, "items": results[:limit]}


@router.post("/bookmarks/sync", dependencies=[Depends(verify_ext_auth)])
def ext_sync_bookmarks(payload: BookmarkSyncPayload) -> Dict[str, Any]:
    """Syncs selected browser bookmarks into kb-web `links`."""
    added = 0
    updated = 0
    skipped = 0
    now_iso = datetime.now(timezone.utc).isoformat()

    with db_session() as session:
        existing_map = {
            row.url: row for row in session.query(Link).all() if row.url
        }
        for bm in payload.bookmarks:
            raw_url = (bm.url or "").strip()
            if not raw_url or not raw_url.startswith(("http://", "https://")):
                skipped += 1
                continue
            title = (bm.title or "").strip() or urlparse(raw_url).netloc or raw_url
            folder_desc = (
                f"Bookmark Folder: {bm.folder.strip()}"
                if bm.folder and bm.folder.strip()
                else "Synced from Browser Extension"
            )
            if raw_url in existing_map:
                link_row = existing_map[raw_url]
                link_row.title = title
                if bm.folder and bm.folder.strip():
                    link_row.description = folder_desc
                updated += 1
            else:
                new_link = Link(
                    url=raw_url,
                    title=title,
                    description=folder_desc,
                    click_count=0,
                    created_at=now_iso,
                    last_clicked_at="",
                )
                session.add(new_link)
                existing_map[raw_url] = new_link
                added += 1

    return {
        "status": "success",
        "added": added,
        "updated": updated,
        "skipped": skipped,
        "total": added + updated,
    }


def _cookies_to_netscape(cookies: List[BrowserCookieItem]) -> str:
    lines = [
        "# Netscape HTTP Cookie File",
        "# Generated by kb-web Browser Extension for yt-dlp",
        "",
    ]
    for c in cookies:
        domain = (c.domain or "").strip()
        if not domain:
            continue
        include_subdomains = "TRUE" if domain.startswith(".") else "FALSE"
        path = (c.path or "/").strip() or "/"
        secure = "TRUE" if c.secure else "FALSE"
        expiry = str(int(c.expirationDate)) if c.expirationDate else "0"
        name = (c.name or "").replace("\t", "").replace("\n", "")
        value = (c.value or "").replace("\t", "").replace("\n", "")
        if not name:
            continue
        lines.append(
            f"{domain}\t{include_subdomains}\t{path}\t{secure}\t{expiry}\t{name}\t{value}"
        )
    return "\n".join(lines) + "\n"


@router.post("/youtube/cookies", dependencies=[Depends(verify_ext_auth)])
def ext_sync_youtube_cookies(payload: YouTubeCookiesPayload) -> Dict[str, Any]:
    """Saves browser YouTube cookies in Netscape format for `yt-dlp` authentication."""
    config.configs_dir.mkdir(parents=True, exist_ok=True)
    cookie_path = config.configs_dir / "youtube_cookies.txt"

    if payload.cookies_txt and payload.cookies_txt.strip():
        content = payload.cookies_txt.strip() + "\n"
        if not content.startswith("# Netscape HTTP Cookie File"):
            content = "# Netscape HTTP Cookie File\n" + content
        cookie_count = sum(
            1 for ln in content.splitlines() if ln.strip() and not ln.startswith("#")
        )
    elif payload.cookies:
        content = _cookies_to_netscape(payload.cookies)
        cookie_count = len(payload.cookies)
    else:
        raise HTTPException(status_code=400, detail="No YouTube cookies provided.")

    cookie_path.write_text(content, encoding="utf-8")
    try:
        os.chmod(cookie_path, 0o600)
    except Exception:
        pass

    updated_at = datetime.now(timezone.utc).isoformat()
    return {
        "status": "success",
        "cookie_count": cookie_count,
        "updated_at": updated_at,
    }


@router.get("/youtube/cookies/status", dependencies=[Depends(verify_ext_auth)])
def ext_youtube_cookies_status() -> Dict[str, Any]:
    """Returns metadata about the currently synced YouTube cookie file (never exposes values)."""
    cookie_path = config.configs_dir / "youtube_cookies.txt"
    if not cookie_path.exists() or not cookie_path.is_file():
        return {"configured": False, "cookie_count": 0, "updated_at": None}

    text = cookie_path.read_text(encoding="utf-8", errors="ignore")
    count = sum(1 for ln in text.splitlines() if ln.strip() and not ln.startswith("#"))
    mtime = datetime.fromtimestamp(cookie_path.stat().st_mtime, tz=timezone.utc).isoformat()
    return {
        "configured": count > 0,
        "cookie_count": count,
        "updated_at": mtime,
    }


def _load_wiki_agent_config() -> Dict[str, Any]:
    """Loads the `wiki_curation` AgentConfiguration, falling back to global Config."""
    default_cfg = {
        "model": config.ollama_model,
        "system_prompt": getattr(config, "article_chat_prompt", "") or config.wiki_prompt,
        "temperature": 0.2,
        "num_ctx": 8192,
        "num_predict": 4096,
        "top_p": 0.9,
        "top_k": 40,
        "thinking": bool(getattr(config, "ollama_think", False)),
    }
    try:
        with db_session() as session:
            agent = session.query(AgentConfiguration).filter_by(id="wiki_curation").first()
            if agent:
                default_cfg["model"] = agent.model or default_cfg["model"]
                default_cfg["temperature"] = (
                    float(agent.temperature) if agent.temperature is not None else 0.2
                )
                default_cfg["num_ctx"] = int(agent.num_ctx or 8192)
                default_cfg["num_predict"] = int(agent.num_predict or 4096)
                default_cfg["top_p"] = float(agent.top_p) if agent.top_p is not None else 0.9
                default_cfg["top_k"] = int(agent.top_k or 40)
                default_cfg["thinking"] = bool(agent.thinking)
    except Exception:
        pass
    return default_cfg


@router.get("/chat/config", dependencies=[Depends(verify_ext_auth)])
def ext_get_chat_config() -> Dict[str, Any]:
    """Returns the Wiki Agent model configuration and available Ollama models for the extension chat."""
    agent_cfg = _load_wiki_agent_config()
    available_models: List[str] = [agent_cfg["model"]]
    try:
        client = _get_ollama_client(timeout=10.0)
        models_resp = client.list()
        raw_models = (
            models_resp.get("models", [])
            if isinstance(models_resp, dict)
            else getattr(models_resp, "models", [])
        )
        for m in raw_models:
            m_name = m.get("name") or m.get("model") if isinstance(m, dict) else getattr(m, "model", None)
            if m_name and m_name not in available_models:
                available_models.append(m_name)
    except Exception:
        pass

    return {
        "status": "ok",
        "wiki_agent": agent_cfg,
        "available_models": available_models,
    }


def _build_tool_instructions(
    allow_js: bool, allow_python: bool, allow_file: bool
) -> str:
    tools_desc = []
    if allow_js:
        tools_desc.append(
            '- `execute_page_js`: Execute JavaScript inside the active browser tab and return the result.\n'
            '  Args: `{"code": "return document.querySelectorAll(\'h2\').length;"}`'
        )
    if allow_python:
        tools_desc.append(
            '- `run_wasm_python`: Execute Python 3 code in the browser WebAssembly (Pyodide) sandbox and capture stdout/result.\n'
            '  Args: `{"code": "import math\\nprint(round(math.pi, 4))"}`'
        )
    if allow_file:
        tools_desc.append(
            '- `create_download_file`: Generate a downloadable file for the user in the browser.\n'
            '  Args: `{"filename": "notes.md", "content": "# Notes\\n...", "mime_type": "text/markdown"}`'
        )
    if not tools_desc:
        return ""
    return (
        "\n\n### BROWSER AGENT TOOLS\n"
        "When you need to invoke a browser tool, emit a fenced `kb_tool` JSON block with `tool` and `args`, like:\n"
        "```kb_tool\n"
        '{"tool": "tool_name", "args": {...}}\n'
        "```\n"
        "Available tools:\n" + "\n".join(tools_desc)
    )


def _extract_tool_calls(text: str) -> List[Dict[str, Any]]:
    calls: List[Dict[str, Any]] = []
    for match in _KB_TOOL_BLOCK_RE.finditer(text or ""):
        raw_json = match.group(1).strip()
        try:
            obj = json.loads(raw_json)
            if isinstance(obj, dict) and "tool" in obj:
                calls.append(
                    {
                        "tool": str(obj["tool"]),
                        "args": obj.get("args") if isinstance(obj.get("args"), dict) else {},
                    }
                )
        except Exception:
            continue
    return calls


@router.post("/chat", dependencies=[Depends(verify_ext_auth)])
def ext_chat_completion(req: ExtChatRequest) -> Dict[str, Any]:
    """Executes a chat turn using the `wiki_curation` Agent Configuration, custom user
    system message, and browser tool-calling support.
    """
    agent_cfg = _load_wiki_agent_config()
    model_name = (req.model or "").strip() or agent_cfg["model"]

    base_system = (
        req.system_prompt.strip()
        if req.system_prompt and req.system_prompt.strip()
        else "You are the Knowledge Base Browser Companion Assistant. Provide clear, accurate, well-structured Markdown answers."
    )
    tool_suffix = _build_tool_instructions(
        allow_js=req.allow_js_tool,
        allow_python=req.allow_python_tool,
        allow_file=req.allow_file_tool,
    )
    full_system_prompt = base_system + tool_suffix

    ollama_messages: List[Dict[str, str]] = [{"role": "system", "content": full_system_prompt}]
    for m in req.messages:
        role = m.role if m.role in ("user", "assistant", "system") else "user"
        ollama_messages.append({"role": role, "content": m.content})

    client = _get_ollama_client()
    chat_kwargs: Dict[str, Any] = {
        "model": model_name,
        "messages": ollama_messages,
        "options": {
            "temperature": agent_cfg["temperature"],
            "num_ctx": agent_cfg["num_ctx"],
            "num_predict": agent_cfg["num_predict"],
            "top_p": agent_cfg["top_p"],
            "top_k": agent_cfg["top_k"],
        },
    }
    if agent_cfg.get("thinking"):
        chat_kwargs["think"] = True

    try:
        resp = client.chat(**chat_kwargs)
        reply = (
            resp.get("message", {}).get("content", "")
            if isinstance(resp, dict)
            else getattr(getattr(resp, "message", None), "content", "")
        )
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Model inference failed: {e}")

    tool_calls = _extract_tool_calls(reply)
    return {
        "status": "ok",
        "model": model_name,
        "reply": reply,
        "tool_calls": tool_calls,
    }
