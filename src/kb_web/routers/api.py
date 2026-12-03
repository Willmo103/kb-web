"""
FastAPI Router for extension/external programmatic imports.
"""

import hashlib
import json
import logging
from urllib.parse import urlparse, urljoin
from typing import Optional, List, Dict, Any
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Query
from pydantic import BaseModel
from html2text import HTML2Text
from bs4 import BeautifulSoup  # type: ignore

from ..base import (
    config,
    _jinja_env,
    _get_ollama_client,
    is_request_authenticated,
    verify_api_key,
    db_session,
)
from ..models import HTMLPage, HTMLImportPayload, extract_youtube_video_id
from ..models_orm import Collection, CollectionItem, FetchedPage, PageVersion, WikiVersion
from ..html_cleaner import html_to_clean_markdown, extract_links_from_raw_html
from ..utils import (
    extract_wiki_content,
    extract_tags_content,
    save_youtube_metadata_helper,
    update_article_embedding,
    serialize_page_for_db,
    fetch_youtube_video_page,
    generate_gemma_embeddings_for_page,
)
from ..gotify import post_to_gotify

logger = logging.getLogger(__name__)
router = APIRouter()


def _curate_imported_html_page(page_data: HTMLPage, view_url: str) -> None:
    """Runs LLM wiki generation, tag extraction, and embedding indexing with
    graceful timeout/error handling so an Ollama timeout never loses the saved page.
    """
    client = _get_ollama_client()
    wiki_entry = None
    tags = None

    if not page_data.description:
        try:
            wiki_entry = extract_wiki_content(page_data, config, client)
            if wiki_entry:
                page_data.description = wiki_entry
                if wiki_entry.strip().startswith("#"):
                    first_line = wiki_entry.strip().split("\n")[0]
                    page_data.title = first_line.replace("#", "").strip()
        except Exception as e:
            logger.warning(f"Wiki extraction failed/timed out for {page_data.url} (will retry via worker): {e}")

    if not page_data.tags:
        try:
            tags = extract_tags_content(page_data, config, client)
            if tags:
                page_data.tags = tags
        except Exception as e:
            logger.warning(f"Tag extraction failed/timed out for {page_data.url} (will retry via worker): {e}")

    serialized, creator = serialize_page_for_db(page_data)
    try:
        with db_session() as session:
            page = session.query(FetchedPage).filter_by(url=page_data.url).first()
            if page:
                if wiki_entry:
                    page.description = serialized.get("description")
                    page.title = serialized.get("title")
                    page.wiki_model = serialized.get("wiki_model")
                    session.add(
                        WikiVersion(
                            url=page_data.url,
                            title=page.title,
                            wiki_content=wiki_entry,
                            model_name=serialized.get("wiki_model") or config.ollama_model,
                            created_at=datetime_now_str(),
                        )
                    )
                if tags:
                    page.tags = serialized.get("tags")
            else:
                session.add(FetchedPage(**serialized))
    except Exception as e:
        logger.error(f"Failed updating curated fields for {page_data.url}: {e}")

    for fn_name, fn in (
        ("save_youtube_metadata_helper", lambda: save_youtube_metadata_helper(None, page_data.url, creator)),
        ("update_article_embedding", lambda: update_article_embedding(None, page_data.url, config, client)),
        ("generate_gemma_embeddings_for_page", lambda: generate_gemma_embeddings_for_page(None, page_data.url, config, client)),
    ):
        try:
            fn()
        except Exception as e:
            logger.warning(f"{fn_name} failed for {page_data.url}: {e}")

    try:
        post_to_gotify(config, _jinja_env, page_data, view_url)
    except Exception as e:
        logger.warning(f"Gotify notification failed for {page_data.url}: {e}")


@router.post(
    "/api/import/html", dependencies=[Depends(verify_api_key)], response_model=None
)
def handle_html_import(
    payload: HTMLImportPayload,
    request: Request,
    background_tasks: BackgroundTasks,
) -> dict:
    """Accepts raw HTML posts directly from browser extensions and processes them."""
    try:
        url = payload.url
        html_content = payload.html_content
        video_id = extract_youtube_video_id(url)

        page_data = None
        if video_id:
            try:
                page_data = fetch_youtube_video_page(url, video_id)
                if (
                    not page_data.title
                    or page_data.title == f"YouTube Video {video_id}"
                ):
                    if payload.title:
                        page_data.title = payload.title
            except Exception as e:
                print(
                    f"Failed to fetch YouTube page content, falling back to raw payload: {e}"
                )
                page_data = None

        if not page_data:
            # 1. Extract ALL links from raw untouched HTML BEFORE removing nav or boilerplate tags
            links = extract_links_from_raw_html(html_content, base_url=url)

            # 2. Convert to clean Markdown using boilerplate stripper
            md_content = html_to_clean_markdown(html_content)

            soup = BeautifulSoup(html_content, "html5lib")
            title = payload.title
            if not title and soup.title:
                title = soup.title.string
            if not title:
                title = urlparse(url).netloc or url

            page_data = HTMLPage(
                url=url,
                title=title,
                html_content=html_content,
                md_content=md_content,
                links=links,
                html_content_hash=hashlib.sha256(
                    html_content.encode("utf-8")
                ).hexdigest(),
                md_content_hash=hashlib.sha256(md_content.encode("utf-8")).hexdigest(),
                fetched_at=datetime_now_str(),
                description="",
                keywords=[],
                tags=[],
            )
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Failed to parse page HTML: {e}")

    base_url = str(request.base_url).rstrip("/")
    view_url = f"{base_url}/view/page?url={page_data.safe_url}"

    try:
        with db_session() as session:
            existing = session.query(FetchedPage).filter_by(url=url).first()
            if existing:
                if existing.html_content_hash == page_data.html_content_hash:
                    return {
                        "status": "success",
                        "message": "Content unchanged. Skipping ingestion.",
                        "url": url,
                        "title": existing.title or page_data.title,
                        "md_content": existing.md_content or page_data.md_content,
                        "wiki_content": existing.description or "",
                        "view_url": view_url,
                    }
                else:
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
    except Exception:
        pass

    serialized, creator = serialize_page_for_db(page_data)
    with db_session() as session:
        if getattr(config, "cache_images_on_import", True) and page_data.md_content:
            try:
                from ..image_cache import cache_and_rewrite_markdown_images

                rewritten_md, cached_img_count = cache_and_rewrite_markdown_images(
                    page_data.md_content,
                    base_url=page_data.url,
                    session=session,
                    max_bytes=getattr(config, "image_cache_max_bytes", 10485760),
                    allow_internal=getattr(config, "allow_internal_urls", False),
                )
                if cached_img_count > 0:
                    page_data.md_content = rewritten_md
                    page_data.md_content_hash = hashlib.sha256(
                        rewritten_md.encode("utf-8")
                    ).hexdigest()
                    serialized["md_content"] = page_data.md_content
                    serialized["md_content_hash"] = page_data.md_content_hash
            except Exception:
                pass

        page = session.query(FetchedPage).filter_by(url=page_data.url).first()
        if page:
            for k, v in serialized.items():
                setattr(page, k, v)
        else:
            session.add(FetchedPage(**serialized))

    background_tasks.add_task(_curate_imported_html_page, page_data, view_url)

    return {
        "status": "success",
        "url": url,
        "title": page_data.title,
        "md_content": page_data.md_content,
        "view_url": view_url,
    }


@router.post(
    "/api/import/page", dependencies=[Depends(verify_api_key)], response_model=None
)
def handle_page_import(
    payload: HTMLPage,
    request: Request,
    background_tasks: BackgroundTasks,
) -> dict:
    """Accepts full HTMLPage Pydantic payloads (e.g. from kb-rss) and processes/saves them."""
    video_id = extract_youtube_video_id(payload.url)
    if video_id:
        try:
            yt_page = fetch_youtube_video_page(payload.url, video_id)
            payload.html_content = yt_page.html_content
            payload.md_content = yt_page.md_content
            payload.title = yt_page.title or payload.title
            payload.creator = yt_page.creator
        except Exception as e:
            print(
                f"Failed to fetch YouTube page content for import/page, falling back: {e}"
            )

    if not payload.title:
        title = payload.url
        soup = BeautifulSoup(payload.html_content, "html5lib")
        if soup.title:
            title = soup.title.string
        if not title:
            title = urlparse(payload.url).netloc or payload.url
        payload.title = title

    base_url = str(request.base_url).rstrip("/")
    view_url = f"{base_url}/view/page?url={payload.safe_url}"

    try:
        with db_session() as session:
            existing = session.query(FetchedPage).filter_by(url=payload.url).first()
            if existing:
                if existing.html_content_hash == payload.html_content_hash:
                    return {
                        "status": "success",
                        "message": "Content unchanged. Skipping ingestion.",
                        "url": payload.url,
                        "view_url": view_url,
                    }
                else:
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
    except Exception:
        pass

    serialized, creator = serialize_page_for_db(payload)
    with db_session() as session:
        page = session.query(FetchedPage).filter_by(url=payload.url).first()
        if page:
            for k, v in serialized.items():
                setattr(page, k, v)
        else:
            session.add(FetchedPage(**serialized))

    background_tasks.add_task(_curate_imported_html_page, payload, view_url)

    return {"status": "success", "url": payload.url, "view_url": view_url}


class PastedTextImportPayload(BaseModel):
    text: str
    title: Optional[str] = None
    source_url: Optional[str] = None
    collection_id: Optional[str | int] = None
    new_collection_title: Optional[str] = None
    tags: Optional[List[str]] = None


def _derive_pasted_article_title_and_url(
    raw_text: str,
    explicit_title: Optional[str] = None,
    explicit_url: Optional[str] = None,
) -> tuple[str, str]:
    """Derives a clean title and canonical `paste://local/<slug>-<hash>` URL for pasted text."""
    import re

    title = (explicit_title or "").strip()
    if not title:
        for line in raw_text.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            if stripped.startswith("#"):
                title = stripped.lstrip("#").strip()
            else:
                title = stripped[:90]
            if title:
                break
    if not title:
        title = "Pasted Article"

    custom_url = (explicit_url or "").strip()
    if custom_url and custom_url.startswith(("http://", "https://", "paste://")):
        canonical_url = custom_url
    else:
        slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:48] or "article"
        digest = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()[:8]
        canonical_url = f"paste://local/{slug}-{digest}"

    return title, canonical_url


def ingest_pasted_text_article(
    raw_text: str,
    request: Request,
    background_tasks: BackgroundTasks,
    title: Optional[str] = None,
    source_url: Optional[str] = None,
    collection_id: Optional[str | int] = None,
    new_collection_title: Optional[str] = None,
    tags: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Ingests pasted plain text or Markdown directly as a first-class Article (`FetchedPage`)."""
    import html as html_lib
    import re
    from datetime import datetime, timezone
    from ..config import DEFAULT_RAG_SYSTEM_PROMPT, DEFAULT_TAXONOMY_SYSTEM_PROMPT

    cleaned_text = (raw_text or "").strip()
    if not cleaned_text:
        raise HTTPException(status_code=400, detail="Pasted text content cannot be empty.")

    resolved_title, canonical_url = _derive_pasted_article_title_and_url(
        cleaned_text, explicit_title=title, explicit_url=source_url
    )

    extracted_links = list(
        dict.fromkeys(re.findall(r"https?://[^\s)\]>\"']+", cleaned_text))
    )
    escaped_body = html_lib.escape(cleaned_text)
    synthetic_html = (
        f"<html><head><title>{html_lib.escape(resolved_title)}</title></head>"
        f"<body><article><h1>{html_lib.escape(resolved_title)}</h1>"
        f"<pre>{escaped_body}</pre></article></body></html>"
    )
    now_iso = datetime.now(timezone.utc).isoformat()

    resolved_col_id: Optional[int] = None
    with db_session() as session:
        if new_collection_title and str(new_collection_title).strip():
            col_title = str(new_collection_title).strip()
            col = session.query(Collection).filter_by(title=col_title).first()
            if not col:
                col = Collection(
                    title=col_title,
                    visibility="private",
                    rag_system_prompt=DEFAULT_RAG_SYSTEM_PROMPT,
                    taxonomy_system_prompt=DEFAULT_TAXONOMY_SYSTEM_PROMPT,
                    general_system_context="{}",
                    created_at=now_iso,
                )
                session.add(col)
                session.flush()
            resolved_col_id = col.id
        elif collection_id is not None and str(collection_id).strip().isdigit():
            resolved_col_id = int(str(collection_id).strip())

    page_data = HTMLPage(
        url=canonical_url,
        title=resolved_title,
        html_content=synthetic_html,
        md_content=cleaned_text,
        links=extracted_links,
        html_content_hash=hashlib.sha256(synthetic_html.encode("utf-8")).hexdigest(),
        md_content_hash=hashlib.sha256(cleaned_text.encode("utf-8")).hexdigest(),
        fetched_at=now_iso,
        description="",
        keywords=[],
        tags=tags or [],
        collection_id=resolved_col_id,
    )

    base_url = str(request.base_url).rstrip("/")
    view_url = f"{base_url}/view/page?url={page_data.safe_url}"

    serialized, _ = serialize_page_for_db(page_data)
    with db_session() as session:
        if getattr(config, "cache_images_on_import", True) and page_data.md_content:
            try:
                from ..image_cache import cache_and_rewrite_markdown_images

                rewritten_md, cached_img_count = cache_and_rewrite_markdown_images(
                    page_data.md_content,
                    base_url=canonical_url if canonical_url.startswith("http") else "",
                    session=session,
                    max_bytes=getattr(config, "image_cache_max_bytes", 10485760),
                    allow_internal=getattr(config, "allow_internal_urls", False),
                )
                if cached_img_count > 0:
                    page_data.md_content = rewritten_md
                    page_data.md_content_hash = hashlib.sha256(
                        rewritten_md.encode("utf-8")
                    ).hexdigest()
                    serialized["md_content"] = page_data.md_content
                    serialized["md_content_hash"] = page_data.md_content_hash
            except Exception:
                pass

        existing = session.query(FetchedPage).filter_by(url=canonical_url).first()
        if existing:
            if existing.md_content_hash != page_data.md_content_hash:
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
            for k, v in serialized.items():
                setattr(existing, k, v)
        else:
            session.add(FetchedPage(**serialized))

        if resolved_col_id:
            existing_ci = (
                session.query(CollectionItem)
                .filter_by(collection_id=resolved_col_id, source_id=canonical_url)
                .first()
            )
            if not existing_ci:
                session.add(
                    CollectionItem(
                        collection_id=resolved_col_id,
                        source_type="articles",
                        source_id=canonical_url,
                        item_note="",
                        item_order=0,
                        added_at=now_iso,
                    )
                )

    background_tasks.add_task(_curate_imported_html_page, page_data, view_url)

    return {
        "status": "success",
        "url": canonical_url,
        "title": resolved_title,
        "view_url": view_url,
    }


@router.post("/api/import/text", response_model=None)
def handle_pasted_text_api_import(
    payload: PastedTextImportPayload,
    request: Request,
    background_tasks: BackgroundTasks,
) -> Dict[str, Any]:
    """JSON endpoint to import pasted plain text or Markdown as a first-class Article."""
    if not is_request_authenticated(request):
        raise HTTPException(status_code=401, detail="Unauthorized: Authentication required.")
    return ingest_pasted_text_article(
        raw_text=payload.text,
        request=request,
        background_tasks=background_tasks,
        title=payload.title,
        source_url=payload.source_url,
        collection_id=payload.collection_id,
        new_collection_title=payload.new_collection_title,
        tags=payload.tags,
    )


def datetime_now_str() -> str:
    from datetime import datetime

    return datetime.now().isoformat()


@router.get("/api/notifications")
def get_ingestion_notifications(
    limit: int = Query(30, ge=1, le=500),
    offset: int = Query(0, ge=0),
    stage: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    is_read: Optional[bool] = Query(None),
    search: Optional[str] = Query(None),
) -> dict:
    """Returns background ingestion notifications with pagination, filters, and total/unread counts."""
    from ..models_orm import IngestionNotification, FetchedPage
    from sqlalchemy import or_
    import re

    with db_session() as session:
        query = session.query(IngestionNotification)
        if stage:
            query = query.filter(IngestionNotification.stage == stage)
        if status:
            query = query.filter(IngestionNotification.status == status)
        if is_read is not None:
            query = query.filter(IngestionNotification.read == (1 if is_read else 0))
        if search:
            term = f"%{search}%"
            query = query.filter(
                or_(
                    IngestionNotification.message.ilike(term),
                    IngestionNotification.title.ilike(term),
                    IngestionNotification.url.ilike(term),
                    IngestionNotification.stage.ilike(term),
                )
            )

        total_count = query.count()
        notifs = (
            query.order_by(IngestionNotification.id.desc())
            .offset(offset)
            .limit(limit)
            .all()
        )
        unread_count = (
            session.query(IngestionNotification)
            .filter_by(read=0)
            .count()
        )
        url_list = [n.url for n in notifs if n.url]
        existing_urls = set()
        if url_list:
            pages = (
                session.query(FetchedPage.url)
                .filter(FetchedPage.url.in_(url_list))
                .all()
            )
            existing_urls = {p[0] for p in pages}

        items = []
        for n in notifs:
            resolved_page_id = None
            if n.url and n.url in existing_urls:
                resolved_page_id = n.url
            elif n.details and "page_id=" in n.details:
                m = re.search(r"page_id=([^\s,;&]+)", n.details)
                if m:
                    resolved_page_id = m.group(1)

            items.append(
                {
                    "id": n.id,
                    "task_id": n.task_id,
                    "url": n.url,
                    "title": n.title,
                    "stage": n.stage,
                    "status": n.status,
                    "message": n.message,
                    "details": n.details,
                    "created_at": n.created_at,
                    "read": n.read,
                    "is_read": bool(n.read),
                    "page_id": resolved_page_id,
                }
            )
        return {
            "status": "success",
            "total_count": total_count,
            "unread_count": unread_count,
            "offset": offset,
            "limit": limit,
            "notifications": items,
        }


@router.delete("/api/notifications/{notification_id}")
def delete_single_notification(notification_id: int) -> dict:
    """Permanently deletes a single notification by ID."""
    from ..models_orm import IngestionNotification

    with db_session() as session:
        notif = session.query(IngestionNotification).filter_by(id=notification_id).first()
        if not notif:
            raise HTTPException(status_code=404, detail="Notification not found")
        session.delete(notif)
        session.commit()
    return {"status": "success", "deleted_id": notification_id}


@router.patch("/api/notifications/{notification_id}/read")
def toggle_notification_read(notification_id: int, is_read: bool = True) -> dict:
    """Marks a single notification as read or unread."""
    from ..models_orm import IngestionNotification

    with db_session() as session:
        notif = session.query(IngestionNotification).filter_by(id=notification_id).first()
        if not notif:
            raise HTTPException(status_code=404, detail="Notification not found")
        notif.read = 1 if is_read else 0
        session.commit()
    return {"status": "success", "id": notification_id, "is_read": is_read}


@router.delete("/api/notifications")
def delete_notifications_batch(
    payload: Optional[Dict[str, Any]] = None,
    ids: Optional[str] = Query(None, description="Comma-separated list of notification IDs to delete"),
    read_only: bool = Query(False, description="If true, delete all read notifications"),
) -> dict:
    """Batch deletes notifications by ID list, read status, or filter criteria."""
    from ..models_orm import IngestionNotification

    with db_session() as session:
        id_list = []
        if payload and "ids" in payload and isinstance(payload["ids"], list):
            id_list.extend(payload["ids"])
        elif ids:
            try:
                id_list.extend([int(x.strip()) for x in ids.split(",") if x.strip()])
            except ValueError:
                raise HTTPException(status_code=400, detail="Invalid ID list format")

        if id_list:
            deleted = session.query(IngestionNotification).filter(IngestionNotification.id.in_(id_list)).delete(synchronize_session=False)
            session.commit()
            return {"status": "success", "deleted_count": deleted}
        elif read_only:
            deleted = session.query(IngestionNotification).filter_by(read=1).delete(synchronize_session=False)
            session.commit()
            return {"status": "success", "deleted_count": deleted}
        else:
            raise HTTPException(status_code=400, detail="Must provide ids or set read_only=True")


@router.post("/api/notifications/read")
def mark_notifications_read() -> dict:
    """Marks all unread notifications as read."""
    from ..models_orm import IngestionNotification

    with db_session() as session:
        session.query(IngestionNotification).filter_by(read=0).update({"read": 1})
        session.commit()
    return {"status": "success", "message": "Marked all as read"}


@router.post("/api/notifications/clear")
def clear_all_notifications() -> dict:
    """Clears all stored notifications."""
    from ..models_orm import IngestionNotification

    with db_session() as session:
        session.query(IngestionNotification).delete()
        session.commit()
    return {"status": "success", "message": "Cleared all notifications"}
