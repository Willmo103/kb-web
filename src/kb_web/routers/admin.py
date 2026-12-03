"""
FastAPI Router for administrative controls, configuration updates, and maintenance triggers.
"""

import os
import json
import logging
import time
import shutil
import subprocess
import threading
import httpx
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field
from urllib.parse import unquote_plus, quote_plus, urlparse
from fastapi.responses import Response
from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse, FileResponse

from ..base import (
    config,
    _jinja_env,
    _get_ollama_client,
    COOKIE_NAME,
    verify_session_token,
    verify_auth,
    db_session,
)
from ..models import HTMLPage
from ..models_orm import (
    Base,
    FetchedPage,
    PageVersion,
    WikiVersion,
    Note,
    YouTubeVideo,
    ArticleEmbedding,
    TitleEmbedding,
    VideoEmbedding,
    ChunkEmbedding,
    Collection,
    CollectionItem,
    CollectionAction,
    Link,
    AgentPrompt,
    CliApiKey,
    RegisteredClient,
    SystemLog,
    SettingExternal,
)
from sqlalchemy import or_, func
from ..utils import (
    fetch_url,
    extract_first_url,
    extract_wiki_content,
    extract_tags_content,
    save_youtube_metadata_helper,
    update_article_embedding,
    serialize_page_for_db,
    extract_youtube_video_id,
    generate_gemma_embeddings_for_page,  # noqa: F401
)
from ..gotify import post_to_gotify

from bs4 import BeautifulSoup  # type: ignore

router = APIRouter()


logger = logging.getLogger("kb_web")

# --- Background Tasks Routine ---


def run_bulk_description_maintenance() -> None:
    """Loops through historical page captures in batches, prompting Ollama to rewrite pages lacking proper descriptions."""
    client = _get_ollama_client()
    with db_session() as session:
        candidate_urls = [
            r[0]
            for r in session.query(FetchedPage.url)
            .filter(
                (FetchedPage.description.is_(None))
                | (FetchedPage.description == "")
                | (FetchedPage.description.like("%AI Processing skipped%"))
            )
            .all()
        ]

    logger.info(f"Found {len(candidate_urls)} page(s) requiring description maintenance.")
    for url in candidate_urls:
        try:
            with db_session() as session:
                row = session.query(FetchedPage).filter_by(url=url).first()
                if not row:
                    continue
                p_dict = {col.name: getattr(row, col.name) for col in row.__table__.columns}
                for fld in ("links", "keywords", "tags"):
                    if p_dict.get(fld):
                        try:
                            p_dict[fld] = json.loads(p_dict[fld])
                        except Exception:
                            p_dict[fld] = []
                    else:
                        p_dict[fld] = []
                page_obj = HTMLPage(**p_dict)
                logger.info(f"Running maintenance extraction for: {page_obj.url}")
                wiki_text = extract_wiki_content(page_obj, config, client)
                row.description = wiki_text
                session.commit()
        except Exception as e:
            logger.error(f"Failed background processing for {url}: {e}", exc_info=True)
            continue


def run_bulk_embedding_maintenance() -> None:
    """Loops through fetched pages, generating embeddings in discrete batches for any that are missing."""
    client = _get_ollama_client()
    with db_session() as session:
        all_urls = [r[0] for r in session.query(FetchedPage.url).all()]

    logger.info(f"Checking embedding status for {len(all_urls)} page(s).")
    for url in all_urls:
        try:
            with db_session() as session:
                art_emb = session.query(ArticleEmbedding).filter_by(url=url).first()
                tit_emb = session.query(TitleEmbedding).filter_by(url=url).first()
                needs_update = not art_emb or not tit_emb

            if needs_update:
                logger.info(f"Updating missing embeddings for: {url}")
                update_article_embedding(None, url, config, client)
        except Exception as e:
            logger.error(f"Failed embedding generation for {url}: {e}", exc_info=True)
            continue


# --- Router Endpoints ---


@router.get("/import", response_class=HTMLResponse, dependencies=[Depends(verify_auth)])
def get_import_url_page() -> HTMLResponse:
    """Serves the primary admin entry page where URL import strings can be submitted."""
    with db_session() as session:
        collections = [
            {col.name: getattr(c, col.name) for col in c.__table__.columns}
            for c in session.query(Collection).all()
        ]
    template = _jinja_env.get_template("url_import.j2.html")
    return HTMLResponse(content=template.render(is_admin=True, collections=collections, config=config))


@router.get(
    "/import/shared-url", dependencies=[Depends(verify_auth)], response_model=None
)
def handle_incoming_mobile_share(
    request: Request,
    url: Optional[str] = Query(None),
    text: Optional[str] = Query(None),
) -> RedirectResponse | HTMLResponse:
    """Filters incoming share targets from mobile actions and displays a prefilled import form."""
    target_link = url or text
    if not target_link:
        return RedirectResponse(url="/import")

    target_link = extract_first_url(target_link)

    with db_session() as session:
        collections = [
            {col.name: getattr(c, col.name) for col in c.__table__.columns}
            for c in session.query(Collection).all()
        ]

    template = _jinja_env.get_template("url_import.j2.html")
    return HTMLResponse(
        content=template.render(
            prefilled_url=target_link, is_admin=True, collections=collections, config=config
        )
    )


@router.post("/import/url", dependencies=[Depends(verify_auth)], response_model=None)
async def handle_url_import(
    request: Request,
    background_tasks: BackgroundTasks,
    url: str = Form(...),
    collection_id: Optional[str] = Form(None),
    new_collection_title: Optional[str] = Form(None),
    download_video: Optional[str] = Form(None),
) -> RedirectResponse:
    """Dispatches resilient background ingestion without blocking the user on a loading page."""
    import uuid
    from ..pipeline import run_ingest_pipeline_background

    cleaned_url = extract_first_url(url)
    if not cleaned_url:
        return RedirectResponse(
            url="/import?error=Please+provide+a+valid+HTTP+or+HTTPS+URL.",
            status_code=303,
        )

    task_id = f"task_{uuid.uuid4().hex[:8]}"

    # Add background ingestion task
    background_tasks.add_task(
        run_ingest_pipeline_background,
        raw_url=cleaned_url,
        collection_id=collection_id,
        new_collection_title=new_collection_title,
        download_video=download_video,
        task_id=task_id,
    )

    encoded_target = quote_plus(cleaned_url)
    success_msg = quote_plus(
        "Import started in background. Content is being fetched and processed."
    )
    return RedirectResponse(
        url=f"/view/page?url={encoded_target}&msg={success_msg}",
        status_code=303,
    )


@router.post("/import/text", dependencies=[Depends(verify_auth)], response_model=None)
async def handle_pasted_text_form_import(
    request: Request,
    background_tasks: BackgroundTasks,
    text: str = Form(...),
    title: Optional[str] = Form(None),
    source_url: Optional[str] = Form(None),
    collection_id: Optional[str] = Form(None),
    new_collection_title: Optional[str] = Form(None),
) -> RedirectResponse:
    """Form endpoint importing pasted plain text or Markdown directly as a first-class Article."""
    from .api import ingest_pasted_text_article

    if not text or not text.strip():
        return RedirectResponse(
            url="/import?tab=paste&error=Pasted+text+content+cannot+be+empty.",
            status_code=303,
        )

    res = ingest_pasted_text_article(
        raw_text=text,
        request=request,
        background_tasks=background_tasks,
        title=title,
        source_url=source_url,
        collection_id=collection_id,
        new_collection_title=new_collection_title,
    )
    encoded_target = quote_plus(res["url"])
    success_msg = quote_plus("Pasted text imported as article. AI Wiki and tags are curating in the background.")
    return RedirectResponse(
        url=f"/view/page?url={encoded_target}&msg={success_msg}",
        status_code=303,
    )


# --- Interactive Link Discovery & Crawl API Endpoints ---


class DiscoverRequest(BaseModel):
    url: str
    same_domain: bool = True
    max_links: int = Field(default=250, ge=1, le=500)


class AiFilterRequest(BaseModel):
    seed_url: str
    page_title: str
    links: list[dict]
    custom_instructions: Optional[str] = None


class EnqueueCrawlRequest(BaseModel):
    urls: list[str]
    collection_id: Optional[int] = None
    new_collection_title: Optional[str] = None


@router.post("/api/crawl/discover", dependencies=[Depends(verify_auth)])
def api_crawl_discover(payload: DiscoverRequest) -> dict:
    """Extracts, normalizes, and filters hyperlinks from a seed URL, marking already ingested pages."""
    from ..crawler import extract_candidate_links

    try:
        data = extract_candidate_links(
            payload.url, same_domain=payload.same_domain, max_links=payload.max_links
        )
        return {"status": "success", **data}
    except Exception as e:
        logger.error(f"Error in crawl discovery for {payload.url}: {e}", exc_info=True)
        return {"status": "error", "message": str(e)}


@router.post("/api/crawl/ai-filter", dependencies=[Depends(verify_auth)])
def api_crawl_ai_filter(payload: AiFilterRequest) -> dict:
    """Uses LLM with structured JSON output to prioritize documentation/articles and filter noise."""
    from ..crawler import ai_curate_candidate_links

    try:
        curated = ai_curate_candidate_links(
            payload.seed_url,
            payload.page_title,
            payload.links,
            custom_instructions=payload.custom_instructions,
        )
        return {"status": "success", **curated}
    except Exception as e:
        logger.error(f"Error in AI crawl curation: {e}", exc_info=True)
        return {"status": "error", "message": str(e)}


@router.post("/api/crawl/enqueue", dependencies=[Depends(verify_auth)])
def api_crawl_enqueue(
    payload: EnqueueCrawlRequest,
    background_tasks: BackgroundTasks,
) -> dict:
    """Dispatches a background worker to sequentially scrape and ingest the selected URLs."""
    from ..crawler import run_batch_crawl_ingestion

    if not payload.urls:
        return {"status": "error", "message": "No URLs provided to enqueue."}

    background_tasks.add_task(
        run_batch_crawl_ingestion,
        payload.urls,
        collection_id=payload.collection_id,
        new_collection_title=payload.new_collection_title,
        config_obj=config,
    )
    return {
        "status": "success",
        "message": f"Enqueued {len(payload.urls)} page(s) for background scraping.",
        "enqueued_count": len(payload.urls),
    }


@router.get("/admin", response_class=HTMLResponse, dependencies=[Depends(verify_auth)])
def get_admin_dashboard(msg: Optional[str] = Query(None)) -> HTMLResponse:
    """Serves the admin page containing DB backups, imports, and maintenance triggers."""
    count = 0
    wiki_prompts_history = []
    youtube_prompts_history = []
    cli_keys = []
    registered_clients = []

    with db_session() as session:
        count = (
            session.query(func.count(FetchedPage.url))
            .filter(
                or_(
                    FetchedPage.description.is_(None),
                    FetchedPage.description == "",
                    FetchedPage.description.like("%AI Processing skipped%"),
                )
            )
            .scalar()
            or 0
        )

        all_prompts = config.get_all_prompts()
        prompts_history = {}
        try:
            for p_meta in all_prompts:
                p_type = p_meta["id"]
                try:
                    prompts_history[p_type] = [
                        {col.name: getattr(p, col.name) for col in p.__table__.columns}
                        for p in session.query(AgentPrompt)
                        .filter_by(prompt_type=p_type)
                        .order_by(AgentPrompt.version.desc())
                        .all()
                    ]
                except Exception as inner_e:
                    logger.error(f"Failed to fetch prompt history for {p_type}: {inner_e}")
                    prompts_history[p_type] = []
        except Exception as e:
            logger.error(f"Failed to fetch prompt history: {e}")

        wiki_prompts_history = prompts_history.get("wiki_prompt", [])
        youtube_prompts_history = prompts_history.get("youtube_wiki_prompt", [])

        try:
            cli_keys = [
                {col.name: getattr(k, col.name) for col in k.__table__.columns}
                for k in session.query(CliApiKey).order_by(CliApiKey.created_at.desc()).all()
            ]
        except Exception as e:
            print(f"Failed to fetch CLI keys: {e}")

        try:
            registered_clients = [
                {col.name: getattr(c, col.name) for col in c.__table__.columns}
                for c in session.query(RegisteredClient)
                .order_by(RegisteredClient.registered_at.desc())
                .all()
            ]
        except Exception as e:
            print(f"Failed to fetch registered clients: {e}")

    # Enumerate local JSON database backups
    backups = []
    try:
        config.backups_dir.mkdir(parents=True, exist_ok=True)
        for f in config.backups_dir.glob("*.json"):
            st = f.stat()
            backups.append({
                "filename": f.name,
                "size_mb": round(st.st_size / (1024 * 1024), 2),
                "created_at": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
            })
        backups.sort(key=lambda x: x["created_at"], reverse=True)
    except Exception as e:
        print(f"Failed to list local backups: {e}")

    # Enumerate local YouTube video backups and count on disk
    video_backups = []
    video_files_count = 0
    try:
        from ..video_manager import list_video_backups, get_media_dir
        video_backups = list_video_backups(config)
        media_dir = get_media_dir(config)
        video_files_count = len([
            f for f in media_dir.iterdir()
            if f.is_file() and f.suffix.lower() in {".mp4", ".webm", ".mkv", ".m4v"}
        ])
    except Exception as e:
        print(f"Failed to list video backups: {e}")

    worker_status = None
    try:
        from ..worker import autonomous_worker

        worker_status = autonomous_worker.get_status()
    except Exception as e:
        print(f"Failed to retrieve worker status: {e}")

    agent_configs = []
    try:
        from ..agent_config import list_agent_configs
        agent_configs = list_agent_configs()
    except Exception as e:
        logger.warning(f"Failed to retrieve agent configs: {e}")

    template = _jinja_env.get_template("admin.j2.html")
    return HTMLResponse(
        content=template.render(
            unprocessed_count=count,
            completion_message=msg,
            config=config,
            is_admin=True,
            is_default_password=config.is_default_password,
            is_default_api_key=config.is_default_api_key,
            all_prompts=all_prompts,
            prompts_history=prompts_history,
            wiki_prompts_history=wiki_prompts_history,
            youtube_prompts_history=youtube_prompts_history,
            cli_keys=cli_keys,
            registered_clients=registered_clients,
            backups=backups,
            video_backups=video_backups,
            video_files_count=video_files_count,
            worker_status=worker_status,
            agent_configs=agent_configs,
        )
    )


class AgentConfigUpdateRequest(BaseModel):
    name: Optional[str] = None
    category: Optional[str] = None
    model: Optional[str] = None
    call_type: Optional[str] = None
    system_prompt: Optional[str] = None
    user_prompt_template: Optional[str] = None
    thinking: Optional[bool] = None
    temperature: Optional[float] = None
    num_predict: Optional[int] = None
    num_ctx: Optional[int] = None
    top_p: Optional[float] = None
    top_k: Optional[int] = None
    tools: Optional[List[str]] = None
    enabled: Optional[bool] = None
    extra_options: Optional[Dict[str, Any]] = None


class CreateAgentRequest(BaseModel):
    id: str = Field(..., min_length=2, max_length=64)
    name: str = Field(..., min_length=2)
    category: str = Field("custom", min_length=2)
    call_type: str = Field("llm", description="'llm' or 'decision'")
    model: str = Field(..., min_length=1)
    system_prompt: Optional[str] = ""
    user_prompt_template: Optional[str] = ""
    num_ctx: Optional[int] = 8192
    temperature: Optional[float] = 0.2
    num_predict: Optional[int] = 2048
    top_p: Optional[float] = 0.9
    top_k: Optional[int] = 40
    tools: Optional[List[str]] = Field(default_factory=list)
    extra_options: Optional[Dict[str, Any]] = Field(default_factory=dict)


class AgentTestRunRequest(BaseModel):
    sample_data: Dict[str, Any] = Field(default_factory=dict)


@router.get("/api/admin/agents", dependencies=[Depends(verify_auth)])
def api_get_agent_configs() -> dict:
    """Returns all configured agents and their full parameter profiles."""
    from ..agent_config import list_agent_configs
    return {"status": "success", "agents": list_agent_configs()}


@router.post("/api/admin/agents/create", dependencies=[Depends(verify_auth)])
def api_create_agent_config(payload: CreateAgentRequest) -> dict:
    """Creates a new custom worker agent in draft mode."""
    from ..agent_config import get_agent_config, save_agent_config
    # Normalize ID
    clean_id = payload.id.strip().lower().replace(" ", "_")
    existing = get_agent_config(clean_id)
    if existing:
        raise HTTPException(status_code=400, detail=f"Agent with ID '{clean_id}' already exists")

    agent_data = {
        "name": payload.name,
        "category": payload.category,
        "call_type": payload.call_type,
        "model": payload.model,
        "system_prompt": payload.system_prompt if payload.call_type != "decision" else "",
        "user_prompt_template": payload.user_prompt_template,
        "num_ctx": payload.num_ctx or 8192,
        "temperature": payload.temperature if payload.call_type != "decision" else None,
        "num_predict": payload.num_predict if payload.call_type != "decision" else None,
        "top_p": payload.top_p if payload.call_type != "decision" else None,
        "top_k": payload.top_k if payload.call_type != "decision" else None,
        "tools": payload.tools if payload.call_type != "decision" else [],
        "extra_options": payload.extra_options or {},
        "enabled": 1,
        "is_published": 0,
        "version": 1,
    }
    created = save_agent_config(clean_id, agent_data)
    return {"status": "success", "agent": created}


@router.get("/api/admin/agents/{agent_id}", dependencies=[Depends(verify_auth)])
def api_get_single_agent_config(agent_id: str) -> dict:
    """Returns a single agent configuration."""
    from ..agent_config import get_agent_config
    cfg = get_agent_config(agent_id)
    if not cfg:
        raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found")
    return {"status": "success", "agent": cfg}


@router.post("/api/admin/agents/{agent_id}", dependencies=[Depends(verify_auth)])
def api_update_agent_config(agent_id: str, payload: AgentConfigUpdateRequest) -> dict:
    """Updates any or all parameters for an agent."""
    from ..agent_config import save_agent_config
    update_data = {k: v for k, v in payload.dict().items() if v is not None}
    res = save_agent_config(agent_id, update_data)
    if not res:
        raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found")
    return {"status": "success", "agent": res}


@router.delete("/api/admin/agents/{agent_id}", dependencies=[Depends(verify_auth)])
def api_delete_agent_config(agent_id: str) -> dict:
    """Deletes an agent configuration."""
    from ..agent_config import delete_agent_config
    success = delete_agent_config(agent_id)
    if not success:
        raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found or could not be deleted")
    return {"status": "success", "message": f"Agent '{agent_id}' successfully deleted"}


@router.post("/api/admin/agents/{agent_id}/publish", dependencies=[Depends(verify_auth)])
def api_publish_agent_config(agent_id: str) -> dict:
    """Publishes a frozen snapshot commit of the agent configuration, incrementing its version."""
    from ..agent_config import publish_agent_config
    try:
        updated = publish_agent_config(agent_id)
        return {"status": "success", "agent": updated}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/api/admin/agents/{agent_id}/test-run", dependencies=[Depends(verify_auth)])
def api_test_run_agent(agent_id: str, payload: AgentTestRunRequest) -> dict:
    """Runs a draft or published agent on sample input data to preview outputs before publishing."""
    from ..agent_config import test_run_agent_config
    try:
        sample_data = payload.sample_data or {
            "title": "Sample Knowledge Base Article",
            "url": "https://example.com/test-article",
            "md_content": "This is test markdown content to verify the agent's prompt template and model responses.",
            "description": "Test article description for worker agent evaluation.",
        }
        result = test_run_agent_config(agent_id, sample_data)
        return result
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


class UpdatePromptRequest(BaseModel):
    prompt_id: str
    prompt_text: Optional[str] = None
    reset_default: bool = False


@router.get("/api/config/prompts", dependencies=[Depends(verify_auth)])
def api_get_prompts() -> dict:
    """Returns the list of all configurable system prompts, their current values, defaults, and descriptions."""
    return {
        "status": "success",
        "prompts": config.get_all_prompts(),
    }


@router.post("/api/config/prompts", dependencies=[Depends(verify_auth)])
def api_update_prompt(payload: UpdatePromptRequest) -> dict:
    """Updates a system prompt or resets it to its default value."""
    all_prompts = {p["id"]: p for p in config.get_all_prompts()}
    if payload.prompt_id not in all_prompts:
        raise HTTPException(status_code=400, detail=f"Invalid prompt ID '{payload.prompt_id}'")

    if payload.reset_default:
        default_val = all_prompts[payload.prompt_id]["default"]
        setattr(config, payload.prompt_id, default_val)
        config.save()
        updated_prompt = next(p for p in config.get_all_prompts() if p["id"] == payload.prompt_id)
        return {
            "status": "success",
            "message": f"Prompt '{payload.prompt_id}' reset to default.",
            "prompt": updated_prompt,
        }

    if payload.prompt_text is None:
        raise HTTPException(status_code=400, detail="Missing 'prompt_text' in request body.")

    setattr(config, payload.prompt_id, payload.prompt_text)
    config.save()
    updated_prompt = next(p for p in config.get_all_prompts() if p["id"] == payload.prompt_id)
    return {
        "status": "success",
        "message": f"Prompt '{payload.prompt_id}' updated successfully.",
        "prompt": updated_prompt,
    }


@router.post("/admin/prompts/set-head", dependencies=[Depends(verify_auth)])
def set_prompt_head(
    prompt_id: int = Form(...),
    prompt_type: str = Form(...),
) -> RedirectResponse:
    """Sets a specific historical version of a system prompt as the current active HEAD prompt."""
    try:
        with db_session() as session:
            # 1. Update is_head = 0 for all prompts of this type
            session.query(AgentPrompt).filter_by(prompt_type=prompt_type).update({"is_head": 0})
            # 2. Update is_head = 1 for the target prompt id
            target = session.query(AgentPrompt).filter_by(id=prompt_id).first()
            if target:
                target.is_head = 1
                session.flush()

                # 3. Retrieve the prompt text and sync with the active Config attributes
                if hasattr(config, f"_{prompt_type}"):
                    setattr(config, f"_{prompt_type}", target.prompt_text)
                elif hasattr(config, prompt_type):
                    setattr(config, prompt_type, target.prompt_text)
                config.save()

        return RedirectResponse(
            url=f"/admin?msg=Selected+prompt+version+successfully+restored+as+active+HEAD.&target_prompt={prompt_type}#tab-prompts",
            status_code=303,
        )
    except Exception as e:
        return RedirectResponse(
            url=f"/admin?msg=Error+restoring+prompt+version:+{quote_plus(str(e))}#tab-prompts",
            status_code=303,
        )


@router.post("/admin/config", dependencies=[Depends(verify_auth)], response_model=None)
def handle_config_update(
    ollama_host: str = Form(...),
    ollama_model: str = Form(...),
    ollama_embedding_model: str = Form(...),
    api_key: str = Form(None),
    gotify_url: str = Form(None),
    gotify_token: str = Form(None),
    qdrant_host_url: str = Form(None),
    qdrant_api_key: str = Form(None),
    wiki_prompt: Optional[str] = Form(None),
    youtube_wiki_prompt: Optional[str] = Form(None),
    max_input_length: int = Form(20000),
    ollama_think: bool = Form(False),
    taxonomy_batch_limit: Optional[int] = Form(None),
    rag_search_top_k: Optional[int] = Form(None),
    similarity_threshold: Optional[float] = Form(None),
    ollama_timeout: Optional[int] = Form(None),
    notifications_poll_interval_seconds: Optional[int] = Form(None),
    page_cards_per_page: Optional[int] = Form(None),
    crawler_default_max_pages: Optional[int] = Form(None),
    repo_import_default_depth: Optional[int] = Form(None),
    youtube_download_format: Optional[str] = Form(None),
    trusted_proxies: Optional[str] = Form(None),
    max_fact_char_count: Optional[int] = Form(None),
    fact_similarity_threshold: Optional[float] = Form(None),
    allowed_topics: Optional[str] = Form(None),
) -> RedirectResponse:
    """Saves updated server settings (Ollama, Gotify, Qdrant, operational thresholds, and media download format) to config."""
    config.ollama_host = ollama_host
    config.ollama_model = ollama_model
    config.ollama_embedding_model = ollama_embedding_model
    try:
        with db_session() as session:
            ext_setting = session.query(SettingExternal).filter_by(key="active_embedding_model").first()
            if ext_setting:
                ext_setting.value = ollama_embedding_model
            else:
                session.add(SettingExternal(key="active_embedding_model", value=ollama_embedding_model))
            session.commit()
    except Exception:
        pass
    config.api_key = api_key
    config.gotify_url = gotify_url or None
    config.gotify_token = gotify_token or None
    config.qdrant_host_url = qdrant_host_url or None
    config.qdrant_api_key = qdrant_api_key or None
    if wiki_prompt is not None:
        config.wiki_prompt = wiki_prompt
    if youtube_wiki_prompt is not None:
        config.youtube_wiki_prompt = youtube_wiki_prompt
    config.max_input_length = max_input_length
    config.ollama_think = ollama_think
    if taxonomy_batch_limit is not None:
        config.taxonomy_batch_limit = taxonomy_batch_limit
    if rag_search_top_k is not None:
        config.rag_search_top_k = rag_search_top_k
    if similarity_threshold is not None:
        config.similarity_threshold = similarity_threshold
    if ollama_timeout is not None:
        config.ollama_timeout = ollama_timeout
    if notifications_poll_interval_seconds is not None:
        config.notifications_poll_interval_seconds = notifications_poll_interval_seconds
    if page_cards_per_page is not None:
        config.page_cards_per_page = page_cards_per_page
    if crawler_default_max_pages is not None:
        config.crawler_default_max_pages = crawler_default_max_pages
    if repo_import_default_depth is not None:
        config.repo_import_default_depth = repo_import_default_depth
    if youtube_download_format is not None and youtube_download_format.strip():
        config.youtube_download_format = youtube_download_format.strip()
    if trusted_proxies is not None and trusted_proxies.strip():
        config.trusted_proxies = trusted_proxies.strip()
    if max_fact_char_count is not None:
        config.max_fact_char_count = max_fact_char_count
    if fact_similarity_threshold is not None:
        config.fact_similarity_threshold = fact_similarity_threshold
    if allowed_topics is not None and allowed_topics.strip():
        config.allowed_topics = allowed_topics.strip()
    config.save()

    return RedirectResponse(
        url="/admin?msg=Configurations+successfully+saved+and+reloaded.",
        status_code=303,
    )


@router.post("/admin/test-gotify", dependencies=[Depends(verify_auth)])
def test_gotify(
    gotify_url: str = Form(...), gotify_token: str = Form(...)
) -> dict:
    """Sends a test validation notification to the specified Gotify server."""
    if not gotify_url or not gotify_token:
        return {"status": "error", "message": "Missing Gotify configuration URL/Token."}

    payload = {
        "title": "KB Web Core Connection Test",
        "message": f"Successfully connected Gotify integration at {datetime.now().isoformat()}",
        "priority": 5,
    }
    url_target = gotify_url.rstrip("/") + "/message"
    headers = {"X-Gotify-Key": gotify_token}
    try:
        res = httpx.post(url_target, headers=headers, json=payload, timeout=10.0)
        res.raise_for_status()
        return {"status": "success", "message": "Notification successfully sent."}
    except Exception as e:
        return {
            "status": "error",
            "message": f"Gotify notification delivery failed: {str(e)}",
        }


@router.post("/admin/test-ollama", dependencies=[Depends(verify_auth)])
def test_ollama() -> dict:
    """Queries the Ollama server validation tags endpoint to verify connectivity."""
    client = _get_ollama_client()
    try:
        models_data = client.list()
        model_names = [m.model for m in models_data.models]
        return {
            "status": "success",
            "message": f"Successfully connected to Ollama server. Available models: {', '.join(model_names[:5])}",
        }
    except Exception as e:
        return {
            "status": "error",
            "message": f"Failed to connect to Ollama server: {str(e)}",
        }


@router.post(
    "/admin/regenerate/wiki", dependencies=[Depends(verify_auth)], response_model=None
)
def handle_regenerate_wiki(
    url: Optional[str] = Query(None),
    form_url: Optional[str] = Form(None, alias="url"),
    model: Optional[str] = Form(None),
    steering_instructions: Optional[str] = Form(None),
) -> RedirectResponse:
    """Triggers the Ollama wiki page re-generation process for a page with optional model and steering."""
    target_url = form_url or url
    if not target_url:
        raise HTTPException(status_code=400, detail="Target URL required.")
    decoded_url = unquote_plus(target_url)
    with db_session() as session:
        page = session.query(FetchedPage).filter_by(url=decoded_url).first()
        if not page:
            raise HTTPException(status_code=404, detail="Ingested page profile missing.")
        if getattr(page, "is_frozen", 0):
            return RedirectResponse(
                url=f"/view/page?url={quote_plus(decoded_url)}&error=Item+is+frozen+and+immutable+to+modifications.",
                status_code=303,
            )

        # Archive the existing wiki before overwriting, if wiki_content existed
        existing_wiki = page.description or ""
        if existing_wiki.strip():
            session.add(
                WikiVersion(
                    url=page.url,
                    title=page.title,
                    wiki_content=existing_wiki,
                    model_name=getattr(page, "wiki_model", None),
                    steering_instructions=None,
                    created_at=datetime.now(timezone.utc).isoformat(),
                )
            )

        p_dict = {col.name: getattr(page, col.name) for col in page.__table__.columns}
        for fld in ("links", "keywords", "tags"):
            if p_dict.get(fld):
                try:
                    p_dict[fld] = json.loads(p_dict[fld])
                except Exception:
                    p_dict[fld] = []
            else:
                p_dict[fld] = []
        page_obj = HTMLPage(**p_dict)

        client = _get_ollama_client()
        chosen_model = (model or "").strip() or getattr(config, "ollama_model", "gemma4:latest")
        clean_steering = (steering_instructions or "").strip() or None

        wiki_entry = extract_wiki_content(
            page_obj,
            config,
            client,
            model=chosen_model,
            steering_instructions=clean_steering,
        )

        title = page_obj.title or page_obj.url
        if wiki_entry.strip().startswith("#"):
            first_line = wiki_entry.strip().split("\n")[0]
            title = first_line.replace("#", "").strip()

        page.description = wiki_entry
        page.title = title
        page.wiki_model = chosen_model

    update_article_embedding(None, decoded_url, config, client)
    return RedirectResponse(
        url=f"/view/page?url={quote_plus(decoded_url)}&msg=Wiki+successfully+regenerated+with+{quote_plus(chosen_model)}.",
        status_code=303,
    )


@router.post(
    "/admin/wiki/restore", dependencies=[Depends(verify_auth)], response_model=None
)
def handle_restore_wiki(
    url: str = Form(...),
    version_id: int = Form(...),
) -> RedirectResponse:
    """Restores a historical wiki version, archiving the current one first."""
    decoded_url = unquote_plus(url)
    with db_session() as session:
        page = session.query(FetchedPage).filter_by(url=decoded_url).first()
        if not page:
            raise HTTPException(status_code=404, detail="Ingested page profile missing.")
        if getattr(page, "is_frozen", 0):
            return RedirectResponse(
                url=f"/view/page?url={quote_plus(decoded_url)}&error=Item+is+frozen+and+immutable+to+modifications.",
                status_code=303,
            )

        wiki_version = session.query(WikiVersion).filter_by(id=version_id, url=decoded_url).first()
        if not wiki_version:
            raise HTTPException(status_code=404, detail="Wiki version not found.")

        # Archive current description if present
        if page.description and page.description.strip():
            session.add(
                WikiVersion(
                    url=page.url,
                    title=page.title,
                    wiki_content=page.description,
                    model_name=getattr(page, "wiki_model", None),
                    steering_instructions=None,
                    created_at=datetime.now(timezone.utc).isoformat(),
                )
            )

        page.description = wiki_version.wiki_content
        if wiki_version.title:
            page.title = wiki_version.title
        page.wiki_model = wiki_version.model_name

    client = _get_ollama_client()
    update_article_embedding(None, decoded_url, config, client)
    return RedirectResponse(
        url=f"/view/page?url={quote_plus(decoded_url)}&msg=Wiki+version+restored+successfully.",
        status_code=303,
    )


@router.post(
    "/admin/regenerate/youtube-metadata",
    dependencies=[Depends(verify_auth)],
    response_model=None,
)
def handle_regenerate_youtube_metadata(url: str = Query(...)) -> RedirectResponse:
    """Triggers re-fetching and updating YouTube video metadata for a page."""
    decoded_url = unquote_plus(url)
    with db_session() as session:
        v_check = session.query(YouTubeVideo).filter_by(url=decoded_url).first()
        p_check = session.query(FetchedPage).filter_by(url=decoded_url).first()
        if (v_check and getattr(v_check, "is_frozen", 0)) or (p_check and getattr(p_check, "is_frozen", 0)):
            return RedirectResponse(
                url=f"/view/page?url={quote_plus(decoded_url)}&error=Item+is+frozen+and+immutable+to+modifications.",
                status_code=303,
            )
    video_id = extract_youtube_video_id(decoded_url)
    if not video_id:
        return RedirectResponse(
            url=f"/view/page?url={quote_plus(decoded_url)}&error=Not+a+valid+YouTube+video+URL.",
            status_code=303,
        )

    try:
        save_youtube_metadata_helper(None, decoded_url, force_fetch=True)
    except Exception as e:
        return RedirectResponse(
            url=f"/view/page?url={quote_plus(decoded_url)}&error=Failed+to+regenerate+video+metadata:+{quote_plus(str(e))}",
            status_code=303,
        )

    return RedirectResponse(
        url=f"/view/page?url={quote_plus(decoded_url)}&msg=YouTube+metadata+successfully+regenerated.",
        status_code=303,
    )


@router.post(
    "/admin/regenerate/tags", dependencies=[Depends(verify_auth)], response_model=None
)
def handle_regenerate_tags(url: str = Query(...)) -> RedirectResponse:
    """Triggers the Ollama tags extraction routine for a page."""
    decoded_url = unquote_plus(url)
    with db_session() as session:
        page = session.query(FetchedPage).filter_by(url=decoded_url).first()
        if not page:
            raise HTTPException(status_code=404, detail="Ingested page profile missing.")
        if getattr(page, "is_frozen", 0):
            return RedirectResponse(
                url=f"/view/page?url={quote_plus(decoded_url)}&error=Item+is+frozen+and+immutable+to+modifications.",
                status_code=303,
            )

        p_dict = {col.name: getattr(page, col.name) for col in page.__table__.columns}
        for fld in ("links", "keywords", "tags"):
            if p_dict.get(fld):
                try:
                    p_dict[fld] = json.loads(p_dict[fld])
                except Exception:
                    p_dict[fld] = []
            else:
                p_dict[fld] = []
        page_obj = HTMLPage(**p_dict)

        client = _get_ollama_client()
        tags = extract_tags_content(page_obj, config, client)
        page.tags = json.dumps(tags)

    update_article_embedding(None, decoded_url, config, client)
    return RedirectResponse(
        url=f"/view/page?url={quote_plus(decoded_url)}", status_code=303
    )


@router.post(
    "/admin/update/tags", dependencies=[Depends(verify_auth)], response_model=None
)
def handle_update_tags(
    url: str = Form(...), tags_csv: str = Form(...)
) -> RedirectResponse:
    """Receives manually configured tags list from UI form and logs to database."""
    client = _get_ollama_client()
    tags = [t.strip().lower() for t in tags_csv.split(",") if t.strip()]
    with db_session() as session:
        page = session.query(FetchedPage).filter_by(url=url).first()
        if page:
            if getattr(page, "is_frozen", 0):
                return RedirectResponse(
                    url=f"/view/page?url={quote_plus(url)}&error=Item+is+frozen+and+immutable+to+modifications.",
                    status_code=303,
                )
            page.tags = json.dumps(tags)
    update_article_embedding(None, url, config, client)
    return RedirectResponse(url=f"/view/page?url={quote_plus(url)}", status_code=303)


@router.post(
    "/admin/refetch/page", dependencies=[Depends(verify_auth)], response_model=None
)
def handle_refetch_page(
    request: Request,
    url: str = Query(...),
) -> RedirectResponse:
    """Re-fetches the page URL. If successful, archives the current version and updates."""
    decoded_url = unquote_plus(url)
    with db_session() as session:
        p_check = session.query(FetchedPage).filter_by(url=decoded_url).first()
        if p_check and getattr(p_check, "is_frozen", 0):
            return RedirectResponse(
                url=f"/view/page?url={quote_plus(decoded_url)}&error=Item+is+frozen+and+immutable+to+modifications.",
                status_code=303,
            )
    try:
        page_data = fetch_url(decoded_url)
    except Exception as e:
        print(f"Administrative Refetch Failure: {e}")
        return RedirectResponse(
            url=f"/view/page?url={quote_plus(decoded_url)}&error=Failed+to+re-fetch+source+page:+{quote_plus(str(e))}",
            status_code=303,
        )

    # Archive the old page data into page_versions if it existed
    try:
        with db_session() as session:
            current_row = session.query(FetchedPage).filter_by(url=decoded_url).first()
            if current_row:
                session.add(
                    PageVersion(
                        url=current_row.url,
                        title=current_row.title,
                        html_content=current_row.html_content,
                        md_content=current_row.md_content,
                        links=current_row.links,
                        html_content_hash=current_row.html_content_hash,
                        md_content_hash=current_row.md_content_hash,
                        fetched_at=current_row.fetched_at,
                        description=current_row.description,
                        keywords=current_row.keywords,
                        tags=current_row.tags,
                    )
                )
                if current_row.description and current_row.description.strip():
                    session.add(
                        WikiVersion(
                            url=current_row.url,
                            title=current_row.title,
                            wiki_content=current_row.description,
                            model_name=getattr(current_row, "wiki_model", None),
                            steering_instructions=None,
                            created_at=datetime.now(timezone.utc).isoformat(),
                        )
                    )
    except Exception as exc:
        print(f"Failed to archive version: {exc}")

    client = _get_ollama_client()
    wiki_entry = extract_wiki_content(page_data, config, client)
    page_data.description = wiki_entry

    title = decoded_url
    soup = BeautifulSoup(page_data.html_content, "html5lib")
    if soup.title:
        title = soup.title.string
    if not title:
        title = urlparse(decoded_url).netloc or decoded_url

    if wiki_entry.strip().startswith("#"):
        first_line = wiki_entry.strip().split("\n")[0]
        title = first_line.replace("#", "").strip()

    page_data.title = title
    tags = extract_tags_content(page_data, config, client)
    page_data.tags = tags

    # Retain collection_id on refetch if it was set
    try:
        with db_session() as session:
            current_row = session.query(FetchedPage).filter_by(url=decoded_url).first()
            if current_row:
                page_data.collection_id = current_row.collection_id
    except Exception:
        pass

    serialized, creator = serialize_page_for_db(page_data)
    refetch_model = getattr(config, "ollama_model", "gemma4:latest")
    serialized["wiki_model"] = refetch_model
    with db_session() as session:
        page = session.query(FetchedPage).filter_by(url=decoded_url).first()
        if page:
            for k, v in serialized.items():
                setattr(page, k, v)
        else:
            session.add(FetchedPage(**serialized))

    save_youtube_metadata_helper(None, decoded_url, creator)
    update_article_embedding(None, decoded_url, config, client)

    base_url = str(request.base_url).rstrip("/")
    view_url = f"{base_url}/view/page?url={page_data.safe_url}"
    post_to_gotify(config, _jinja_env, page_data, view_url)

    return RedirectResponse(
        url=f"/view/page?url={quote_plus(decoded_url)}&msg=Source+page+successfully+re-fetched+and+new+version+created.",
        status_code=303,
    )


@router.post(
    "/admin/freeze/page", dependencies=[Depends(verify_auth)], response_model=None
)
async def handle_freeze_page(
    request: Request,
    url: Optional[str] = Query(None),
) -> RedirectResponse:
    """Toggles freeze status of an ingested page."""
    target_url = url
    if not target_url:
        form = await request.form()
        target_url = form.get("url")
    if not target_url:
        raise HTTPException(status_code=400, detail="Page URL required")
    decoded_url = unquote_plus(str(target_url))
    with db_session() as session:
        page = session.query(FetchedPage).filter_by(url=decoded_url).first()
        if not page:
            raise HTTPException(status_code=404, detail="Page not found")
        page.is_frozen = 0 if getattr(page, "is_frozen", 0) else 1
        new_state = page.is_frozen
        video = session.query(YouTubeVideo).filter_by(url=decoded_url).first()
        if video:
            video.is_frozen = new_state
        if decoded_url.startswith("note://"):
            note = session.query(Note).filter_by(url=decoded_url).first()
            if note:
                note.is_frozen = new_state
        session.commit()
    msg = "Item frozen and made immutable." if new_state else "Item unfrozen."
    return RedirectResponse(
        url=f"/view/page?url={quote_plus(decoded_url)}&msg={quote_plus(msg)}",
        status_code=303,
    )


@router.post("/api/pages/{url_path:path}/freeze", dependencies=[Depends(verify_auth)])
def api_toggle_freeze_page(url_path: str):
    """Programmatic API to toggle freeze state on a page."""
    decoded_url = unquote_plus(url_path)
    with db_session() as session:
        page = session.query(FetchedPage).filter_by(url=decoded_url).first()
        if not page:
            raise HTTPException(status_code=404, detail="Page not found")
        page.is_frozen = 0 if getattr(page, "is_frozen", 0) else 1
        new_state = page.is_frozen
        video = session.query(YouTubeVideo).filter_by(url=decoded_url).first()
        if video:
            video.is_frozen = new_state
        if decoded_url.startswith("note://"):
            note = session.query(Note).filter_by(url=decoded_url).first()
            if note:
                note.is_frozen = new_state
        session.commit()
    return {"status": "success", "url": decoded_url, "is_frozen": new_state}



@router.post(
    "/admin/delete/page", dependencies=[Depends(verify_auth)], response_model=None
)
def handle_delete_page(url: str = Form(...)) -> RedirectResponse:
    """Deletes an ingested page profile and all its archived versions, embeddings,
    videos, and collection references cleanly from the database using cascade deletion.
    """
    raw_url = url.strip()
    decoded_url = unquote_plus(raw_url).strip()
    urls_to_remove = list({raw_url, decoded_url})

    try:
        with db_session() as session:
            for u in urls_to_remove:
                # 1. Child embeddings and chunks
                session.query(ArticleEmbedding).filter_by(url=u).delete()
                session.query(TitleEmbedding).filter_by(url=u).delete()
                session.query(VideoEmbedding).filter_by(url=u).delete()
                session.query(ChunkEmbedding).filter_by(source_id=u).delete()

                # 2. Collections and actions
                session.query(CollectionItem).filter_by(source_id=u).delete()
                session.query(CollectionAction).filter_by(source_id=u).delete()

                # 3. YouTube video records (both by URL and by extracted video ID)
                vid_id = extract_youtube_video_id(u)
                if vid_id:
                    session.query(YouTubeVideo).filter(
                        or_(YouTubeVideo.url == u, YouTubeVideo.video_id == vid_id)
                    ).delete()
                else:
                    session.query(YouTubeVideo).filter_by(url=u).delete()

                # 4. Archived versions and links
                session.query(PageVersion).filter_by(url=u).delete()
                session.query(WikiVersion).filter_by(url=u).delete()
                session.query(Link).filter_by(url=u).delete()

                # 5. Finally delete the parent page record
                session.query(FetchedPage).filter_by(url=u).delete()

        print(
            f"Administrative Delete: Removed {raw_url} and all associated records from database."
        )
        return RedirectResponse(
            url=f"/?msg={quote_plus('Entry successfully deleted.')}",
            status_code=303,
        )
    except Exception as err:
        print(f"Administrative Delete Error for {raw_url}: {err}")
        return RedirectResponse(
            url=f"/?error={quote_plus(f'Failed to delete entry: {err}')}",
            status_code=303,
        )


@router.post("/admin/trigger-describe", dependencies=[Depends(verify_auth)])
def trigger_bulk_description(background_tasks: BackgroundTasks) -> RedirectResponse:
    """Initiates an asynchronous background job processing pages missing LLM descriptions."""
    background_tasks.add_task(run_bulk_description_maintenance)
    return RedirectResponse(
        url="/admin?msg=Background+AI+maintenance+processing+loop+successfully+initiated.",
        status_code=303,
    )


@router.post("/admin/trigger-embeddings", dependencies=[Depends(verify_auth)])
def trigger_bulk_embeddings(background_tasks: BackgroundTasks) -> RedirectResponse:
    """Initiates an asynchronous background job generating missing article embeddings."""
    background_tasks.add_task(run_bulk_embedding_maintenance)
    return RedirectResponse(
        url="/admin?msg=Background+embedding+generation+loop+successfully+initiated.",
        status_code=303,
    )


@router.get("/admin/export", dependencies=[Depends(verify_auth)], response_model=None)
def export_database() -> FileResponse:
    """Generates a full database backup JSON file, saves it locally to Config.backups_dir, and returns it for download."""
    config.backups_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    dest_file = config.backups_dir / f"kb_backup_{ts}.json"

    from ..scripts.db_snapshot import create_database_snapshot
    create_database_snapshot(target="default", config=config, out_path=dest_file)

    return FileResponse(
        path=dest_file,
        filename=dest_file.name,
        media_type="application/json",
        headers={"Content-Disposition": f"attachment; filename={dest_file.name}"},
    )


@router.get("/admin/export/obsidian", dependencies=[Depends(verify_auth)], response_model=None)
def export_obsidian_vault() -> Response:
    """Exports all ingested articles and YouTube transcripts (excluding Obsidian notes)
    into a structured ZIP vault containing `_sources/` and `articles/` with frontmatter,
    Obsidian tags, and nearest-neighbor backlinks.
    """
    from ..obsidian_export import build_obsidian_vault_zip

    with db_session() as session:
        zip_bytes = build_obsidian_vault_zip(session=session, config=config)

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"kb_obsidian_vault_{ts}.zip"
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@router.post("/admin/backups/create", dependencies=[Depends(verify_auth)])
def create_local_backup() -> RedirectResponse:
    """Creates a local database JSON backup file in Config.backups_dir."""
    try:
        config.backups_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        dest_file = config.backups_dir / f"kb_backup_{ts}.json"
        from ..scripts.db_snapshot import create_database_snapshot
        create_database_snapshot(target="default", config=config, out_path=dest_file)
        return RedirectResponse(
            url=f"/admin?msg=Backup+{quote_plus(dest_file.name)}+successfully+created+on+server.",
            status_code=303,
        )
    except Exception as e:
        return RedirectResponse(
            url=f"/admin?msg=Failed+to+create+backup:+{quote_plus(str(e))}",
            status_code=303,
        )


@router.get("/admin/backups/download/{filename}", dependencies=[Depends(verify_auth)], response_model=None)
def download_local_backup(filename: str) -> FileResponse:
    """Downloads a local database backup JSON from Config.backups_dir."""
    safe_name = os.path.basename(filename)
    target = config.backups_dir / safe_name
    if not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail="Backup file not found on server.")
    return FileResponse(
        path=target,
        filename=safe_name,
        media_type="application/json",
        headers={"Content-Disposition": f"attachment; filename={safe_name}"},
    )


@router.post("/admin/backups/restore", dependencies=[Depends(verify_auth)])
def restore_local_backup(filename: str = Form(...)) -> RedirectResponse:
    """Restores database contents from a local JSON backup in Config.backups_dir."""
    try:
        safe_name = os.path.basename(filename)
        target = config.backups_dir / safe_name
        if not target.exists() or not target.is_file():
            raise HTTPException(status_code=404, detail="Selected backup file not found.")

        from ..scripts.db_snapshot import restore_database_snapshot
        stats = restore_database_snapshot(target, target="default", config=config)
        total = sum(stats.values())
        return RedirectResponse(
            url=f"/admin?msg=Successfully+restored+{total}+records+from+{quote_plus(safe_name)}.",
            status_code=303,
        )
    except Exception as e:
        return RedirectResponse(
            url=f"/admin?msg=Failed+to+restore+backup:+{quote_plus(str(e))}",
            status_code=303,
        )


@router.post("/admin/backups/delete/{filename}", dependencies=[Depends(verify_auth)])
def delete_local_backup(filename: str) -> RedirectResponse:
    """Deletes a local backup JSON from Config.backups_dir."""
    try:
        safe_name = os.path.basename(filename)
        target = config.backups_dir / safe_name
        if target.exists() and target.is_file():
            target.unlink()
        return RedirectResponse(
            url=f"/admin?msg=Backup+file+{quote_plus(safe_name)}+deleted.",
            status_code=303,
        )
    except Exception as e:
        return RedirectResponse(
            url=f"/admin?msg=Failed+to+delete+backup:+{quote_plus(str(e))}",
            status_code=303,
        )


@router.post("/admin/backups/upload", dependencies=[Depends(verify_auth)])
async def upload_local_backup(
    file: UploadFile = File(...), restore_now: bool = Form(False)
) -> RedirectResponse:
    """Uploads a backup JSON file to Config.backups_dir and optionally restores it immediately."""
    try:
        config.backups_dir.mkdir(parents=True, exist_ok=True)
        safe_name = os.path.basename(file.filename or f"kb_backup_upload_{int(time.time())}.json")
        dest = config.backups_dir / safe_name
        content = await file.read()
        with open(dest, "wb") as f:
            f.write(content)

        msg = f"Backup+{quote_plus(safe_name)}+successfully+uploaded."
        if restore_now:
            from ..scripts.db_snapshot import restore_database_snapshot
            stats = restore_database_snapshot(dest, target="default", config=config)
            total = sum(stats.values())
            msg += f"+Restored+{total}+records."

        return RedirectResponse(url=f"/admin?msg={msg}", status_code=303)
    except Exception as e:
        return RedirectResponse(
            url=f"/admin?msg=Upload+failed:+{quote_plus(str(e))}",
            status_code=303,
        )


# --- Video Media Backup Routes ---


@router.post("/admin/backups/videos/create", dependencies=[Depends(verify_auth)])
def create_video_backup() -> RedirectResponse:
    """Creates a local ZIP backup of all videos in media/videos (retaining max 2 backups)."""
    try:
        from ..video_manager import create_video_backup_zip
        archive = create_video_backup_zip(config, max_backups=2)
        if archive and archive.exists():
            return RedirectResponse(
                url=f"/admin?msg=Video+backup+{quote_plus(archive.name)}+created+successfully.",
                status_code=303,
            )
        return RedirectResponse(
            url="/admin?msg=No+videos+found+to+backup.",
            status_code=303,
        )
    except Exception as e:
        return RedirectResponse(
            url=f"/admin?msg=Failed+to+create+video+backup:+{quote_plus(str(e))}",
            status_code=303,
        )


@router.get("/admin/backups/videos/download/{filename}", dependencies=[Depends(verify_auth)], response_model=None)
def download_video_backup(filename: str) -> FileResponse:
    """Downloads a video ZIP backup file from Config.backups_dir."""
    safe_name = os.path.basename(filename)
    target = config.backups_dir / safe_name
    if not target.exists() or not target.is_file() or not safe_name.startswith("kb_videos_backup_"):
        raise HTTPException(status_code=404, detail="Video backup archive not found.")
    return FileResponse(
        path=target,
        filename=safe_name,
        media_type="application/zip",
        headers={"Content-Disposition": f"attachment; filename={safe_name}"},
    )


@router.post("/admin/backups/videos/restore", dependencies=[Depends(verify_auth)])
def restore_video_backup(filename: str = Form(...)) -> RedirectResponse:
    """Restores videos from a ZIP backup and updates database index."""
    try:
        safe_name = os.path.basename(filename)
        from ..video_manager import restore_video_backup_zip
        target = config.backups_dir / safe_name
        count = restore_video_backup_zip(target, config=config)
        return RedirectResponse(
            url=f"/admin?msg=Successfully+restored+{count}+videos+from+{quote_plus(safe_name)}.",
            status_code=303,
        )
    except Exception as e:
        return RedirectResponse(
            url=f"/admin?msg=Failed+to+restore+videos:+{quote_plus(str(e))}",
            status_code=303,
        )


@router.post("/admin/backups/videos/delete/{filename}", dependencies=[Depends(verify_auth)])
def delete_video_backup(filename: str) -> RedirectResponse:
    """Deletes a video ZIP backup archive."""
    try:
        from ..video_manager import delete_video_backup_zip
        delete_video_backup_zip(filename, config=config)
        return RedirectResponse(
            url=f"/admin?msg=Video+backup+{quote_plus(filename)}+deleted.",
            status_code=303,
        )
    except Exception as e:
        return RedirectResponse(
            url=f"/admin?msg=Failed+to+delete+video+backup:+{quote_plus(str(e))}",
            status_code=303,
        )


@router.post("/admin/backups/videos/reindex", dependencies=[Depends(verify_auth)])
def reindex_videos_action() -> RedirectResponse:
    """Re-scans media/videos and updates youtube_videos.local_path in the database."""
    try:
        from ..video_manager import index_local_videos
        res = index_local_videos(config=config)
        return RedirectResponse(
            url=f"/admin?msg=Indexed+{res['indexed_count']}+local+videos+({res['total_files']}+files+found).",
            status_code=303,
        )
    except Exception as e:
        return RedirectResponse(
            url=f"/admin?msg=Failed+to+reindex+videos:+{quote_plus(str(e))}",
            status_code=303,
        )


@router.get("/admin/ws/import", response_class=HTMLResponse)
def websocket_import_diagnostic_fallback() -> HTMLResponse:
    """Diagnostic fallback for reverse proxies dropping the WebSocket Upgrade header."""
    return HTMLResponse(
        content="""
        <html>
        <head>
            <title>WebSocket Import Endpoint</title>
            <style>
                body { font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; padding: 3rem; line-height: 1.6; max-width: 650px; margin: auto; }
                .box { background: #f9fafb; border: 1px solid #e5e7eb; border-radius: 8px; padding: 1.5rem; margin-top: 1rem; }
                code { background: #e5e7eb; padding: 0.2rem 0.4rem; border-radius: 4px; font-size: 0.9em; }
                .btn { display: inline-block; background: #4f46e5; color: white; padding: 0.6rem 1.2rem; border-radius: 6px; text-decoration: none; margin-top: 1rem; font-weight: 500; }
            </style>
        </head>
        <body>
            <h2>WebSocket Import Endpoint Notice</h2>
            <p>This endpoint (<code>/admin/ws/import</code>) is designed for WebSocket connections (<code>ws://</code> or <code>wss://</code>).</p>
            <div class="box">
                <p><strong>Why did you see this page?</strong></p>
                <p>Your connection reached the server as a regular HTTP <code>GET</code> request. This typically happens when a reverse proxy (such as Nginx, Traefik, or Cloudflare) does not forward the <code>Upgrade: websocket</code> and <code>Connection: Upgrade</code> headers.</p>
                <p>You can use the direct <strong>HTTP File Upload</strong> or <strong>Local Server Backups</strong> on the Admin dashboard without needing WebSockets.</p>
            </div>
            <a href="/admin" class="btn">&larr; Return to Admin Dashboard</a>
        </body>
        </html>
        """,
        status_code=200,
    )


@router.websocket("/admin/ws/import")
async def websocket_import(websocket: WebSocket) -> None:
    """Accepts chunks of JSON file imports over a WebSocket connection."""
    await websocket.accept()

    token = websocket.cookies.get(COOKIE_NAME)
    is_valid = bool(token and verify_session_token(token))

    if not is_valid:
        await websocket.send_text("AUTH_FAILED")
        await websocket.close(code=1008)
        return

    try:
        data_chunks = []
        while True:
            chunk = await websocket.receive_text()
            if chunk == "EOF":
                break
            data_chunks.append(chunk)

        full_json = "".join(data_chunks)
        data = json.loads(full_json)

        success_count = 0

        if isinstance(data, dict):
            # Full database multi-table backup
            with db_session() as session:
                for mapper in Base.registry.mappers:
                    model_cls = mapper.class_
                    table_name = model_cls.__tablename__

                    if table_name in data and data[table_name]:
                        raw_rows = data[table_name]
                        for r in raw_rows:
                            clean_r = {}
                            for k, v in r.items():
                                if isinstance(v, str):
                                    v = v.replace("\x00", "")
                                if isinstance(v, str) and v.startswith("hex:"):
                                    try:
                                        clean_r[k] = bytes.fromhex(v[4:])
                                    except ValueError:
                                        clean_r[k] = v
                                elif isinstance(v, str) and (k.endswith("embedding") or k.endswith("vector")):
                                    if v.startswith("[") and v.endswith("]"):
                                        try:
                                            clean_r[k] = json.loads(v)
                                        except Exception:
                                            clean_r[k] = v
                                    else:
                                        clean_r[k] = v
                                else:
                                    clean_r[k] = v

                            if model_cls in (ArticleEmbedding, TitleEmbedding, YouTubeVideo, VideoEmbedding):
                                url_val = clean_r.get("url")
                                if url_val:
                                    parent = session.query(FetchedPage).filter_by(url=url_val).first()
                                    if not parent:
                                        # Skip orphaned child record for already-deleted parent page
                                        continue

                            pks = [c.name for c in model_cls.__table__.primary_key.columns]
                            pk_vals = {pk: clean_r[pk] for pk in pks if pk in clean_r}

                            try:
                                existing = None
                                if len(pk_vals) == len(pks):
                                    existing = session.query(model_cls).filter_by(**pk_vals).first()

                                if existing:
                                    for k, v in clean_r.items():
                                        setattr(existing, k, v)
                                else:
                                    session.add(model_cls(**clean_r))
                                success_count += 1
                            except Exception as err:
                                print(f"WS Import Error in {table_name}: {err}")

                from sqlalchemy import text
                if session.bind and "postgresql" in str(session.bind.url):
                    for mapper in Base.registry.mappers:
                        m_cls = mapper.class_
                        t_name = m_cls.__tablename__
                        pks = [c.name for c in m_cls.__table__.primary_key.columns]
                        if pks and len(pks) == 1:
                            col_obj = m_cls.__table__.columns[pks[0]]
                            if hasattr(col_obj.type, "python_type") and col_obj.type.python_type is int:
                                try:
                                    session.execute(
                                        text(
                                            f"SELECT setval(pg_get_serial_sequence('{t_name}', '{pks[0]}'), "
                                            f"COALESCE((SELECT MAX({pks[0]}) FROM {t_name}), 1));"
                                        )
                                    )
                                except Exception:
                                    pass

                from ..video_manager import index_local_videos
                index_local_videos(config)

            msg = f"SUCCESS: Restored database. Imported {success_count} total records across tables."
        elif isinstance(data, list):
            # Legacy fetched_pages list format
            with db_session() as session:
                for record in data:
                    try:
                        page_obj = HTMLPage(**record)
                        serialized, creator = serialize_page_for_db(page_obj)

                        page = session.query(FetchedPage).filter_by(url=page_obj.url).first()
                        if page:
                            for k, v in serialized.items():
                                setattr(page, k, v)
                        else:
                            session.add(FetchedPage(**serialized))

                        if creator:
                            save_youtube_metadata_helper(None, page_obj.url, creator)
                        success_count += 1
                    except Exception as e:
                        print(
                            f"Skipping record {record.get('url')} due to validation error: {e}"
                        )
            msg = (
                f"SUCCESS: Imported {success_count} legacy records into fetched_pages."
            )
        else:
            msg = "ERROR: Unsupported import file format."

        await websocket.send_text(msg)
        await websocket.close()

    except WebSocketDisconnect:
        print("Client disconnected during upload.")
    except Exception as e:
        try:
            await websocket.send_text(f"ERROR: {str(e)}")
            await websocket.close(code=1011)
        except Exception:
            pass


@router.get(
    "/admin/logs", response_class=HTMLResponse, dependencies=[Depends(verify_auth)]
)
def get_logs_view(
    request: Request, limit: Optional[int] = Query(None, ge=1, le=10000)
) -> HTMLResponse:
    """Renders the tail end of the application server database logs (most recent first)."""
    if limit is None:
        cookie_limit = request.cookies.get("log_limit")
        if cookie_limit:
            try:
                limit = int(cookie_limit)
            except ValueError:
                limit = 100
        else:
            limit = 100

    log_content = ""
    try:
        with db_session() as session:
            rows = session.query(SystemLog).order_by(SystemLog.id.desc()).limit(limit).all()

            lines = []
            for r in rows:
                ts = r.timestamp or ""
                lvl = r.level or "INFO"
                mod = r.module or "root"
                msg = r.message or ""
                tb = r.traceback or ""

                line = f"[{ts}] {lvl} in {mod}: {msg}"
                if tb:
                    line += f"\n{tb}"
                lines.append(line)
            log_content = "\n".join(lines)
    except Exception as e:
        log_content = f"Error reading logs from database: {e}"

    incidents = []
    try:
        from ..models_orm import ServerErrorLog
        with db_session() as session:
            err_rows = (
                session.query(ServerErrorLog)
                .order_by(ServerErrorLog.id.desc())
                .limit(50)
                .all()
            )
            for er in err_rows:
                incidents.append({
                    "id": er.id,
                    "timestamp": er.timestamp,
                    "error_type": er.error_type,
                    "error_message": er.error_message,
                    "stack_trace": er.stack_trace,
                    "request_method": er.request_method,
                    "request_url": er.request_url,
                    "client_ip": er.client_ip,
                    "agent_feedback": er.agent_feedback,
                    "status": er.status,
                })
    except Exception as e:
        logger.error(f"Error fetching server error incidents: {e}")

    template = _jinja_env.get_template("logs.j2.html")
    response = HTMLResponse(
        content=template.render(
            log_content=log_content,
            incidents=incidents,
            is_admin=True,
            limit=limit,
        )
    )
    response.set_cookie("log_limit", str(limit), max_age=31536000, path="/")
    return response


@router.get("/admin/logs/download", dependencies=[Depends(verify_auth)])
def download_logs(
    request: Request, limit: Optional[int] = Query(None, ge=1, le=10000)
) -> StreamingResponse:
    """Streams the database logs as a downloadable text file (most recent first)."""
    if limit is None:
        cookie_limit = request.cookies.get("log_limit")
        if cookie_limit:
            try:
                limit = int(cookie_limit)
            except ValueError:
                limit = 100
        else:
            limit = 100

    def generate_logs():
        try:
            with db_session() as session:
                rows = session.query(SystemLog).order_by(SystemLog.id.desc()).limit(limit).all()
                for r in rows:
                    ts = r.timestamp or ""
                    lvl = r.level or "INFO"
                    mod = r.module or "root"
                    msg = r.message or ""
                    tb = r.traceback or ""

                    line = f"[{ts}] {lvl} in {mod}: {msg}\n"
                    if tb:
                        line += f"{tb}\n"
                    yield line
        except Exception as e:
            yield f"Error reading logs from database: {e}"

    return StreamingResponse(
        generate_logs(),
        media_type="text/plain",
        headers={
            "Content-Disposition": f"attachment; filename=kb_web_logs_{limit}.txt"
        },
    )


@router.post("/admin/cli/keys/create", dependencies=[Depends(verify_auth)])
def admin_create_cli_key(name: str = Form(...)) -> RedirectResponse:
    import uuid

    new_key = str(uuid.uuid4()).replace("-", "")
    try:
        with db_session() as session:
            session.add(
                CliApiKey(
                    key=new_key,
                    name=name,
                    created_at=datetime.now().isoformat(),
                )
            )
        return RedirectResponse(
            url="/admin?msg=New+CLI+API+Key+generated.", status_code=303
        )
    except Exception as e:
        return RedirectResponse(
            url=f"/admin?msg=Error+generating+key:+{str(e)}", status_code=303
        )


@router.post("/admin/cli/keys/delete", dependencies=[Depends(verify_auth)])
def admin_delete_cli_key(key: str = Form(...)) -> RedirectResponse:
    try:
        with db_session() as session:
            session.query(CliApiKey).filter_by(key=key).delete()
        return RedirectResponse(url="/admin?msg=CLI+API+Key+revoked.", status_code=303)
    except Exception as e:
        return RedirectResponse(
            url=f"/admin?msg=Error+revoking+key:+{str(e)}", status_code=303
        )


@router.post("/admin/cli/clients/delete", dependencies=[Depends(verify_auth)])
def admin_delete_cli_client(computer_name: str = Form(...)) -> RedirectResponse:
    try:
        with db_session() as session:
            session.query(RegisteredClient).filter_by(computer_name=computer_name).delete()
        return RedirectResponse(
            url="/admin?msg=Registered+CLI+client+removed.", status_code=303
        )
    except Exception as e:
        return RedirectResponse(
            url=f"/admin?msg=Error+removing+client:+{str(e)}", status_code=303
        )


class ServerRestartRequest(BaseModel):
    pull_git: bool = False


@router.post("/admin/server/restart", dependencies=[Depends(verify_auth)])
async def admin_server_restart(
    request: Request, payload: Optional[ServerRestartRequest] = None
) -> dict:
    """Restarts the kb-web application service, optionally pulling latest git changes and syncing packages first."""
    pull_git = False
    if payload:
        pull_git = payload.pull_git
    else:
        try:
            body = await request.json()
            pull_git = bool(body.get("pull_git", False))
        except Exception:
            pass

    logs = []
    # 1. Pull latest git changes and sync if requested
    if pull_git:
        try:
            logger.info("Executing git pull before server restart...")
            git_res = subprocess.run(
                ["git", "pull"],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            out_str = (git_res.stdout.strip() + "\n" + git_res.stderr.strip()).strip()
            logs.append(f"git pull: {out_str}")
            if git_res.returncode != 0:
                logger.error(f"git pull failed with code {git_res.returncode}: {out_str}")
                return {
                    "status": "error",
                    "message": f"Git pull failed: {out_str}",
                    "logs": logs,
                }
        except Exception as ge:
            logger.error(f"git pull exception: {ge}", exc_info=True)
            return {
                "status": "error",
                "message": f"Git pull execution error: {str(ge)}",
                "logs": logs,
            }

        try:
            logger.info("Executing uv sync after git pull...")
            sync_res = subprocess.run(
                ["uv", "sync"],
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
            sync_out = (sync_res.stdout.strip() + "\n" + sync_res.stderr.strip()).strip()
            logs.append(f"uv sync: {sync_out}")
            if sync_res.returncode != 0:
                logger.error(f"uv sync failed with code {sync_res.returncode}: {sync_out}")
                return {
                    "status": "error",
                    "message": f"uv sync failed: {sync_out}",
                    "logs": logs,
                }
        except Exception as se:
            logger.error(f"uv sync exception: {se}", exc_info=True)
            return {
                "status": "error",
                "message": f"uv sync execution error: {str(se)}",
                "logs": logs,
            }

    # 2. Trigger service restart in detached background thread
    has_systemctl = shutil.which("systemctl") is not None
    if has_systemctl:
        def _service_restart_task():
            time.sleep(1.2)
            logger.info("Dispatching systemctl restart for kb-web service...")
            try:
                res = subprocess.run(
                    ["sudo", "systemctl", "restart", "kb-web.service"],
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
                if res.returncode != 0:
                    logger.warning("kb-web.service restart failed, attempting kb-web-test.service...")
                    subprocess.run(
                        ["sudo", "systemctl", "restart", "kb-web-test.service"],
                        capture_output=True,
                        text=True,
                        timeout=30,
                        check=False,
                    )
            except Exception as re:
                logger.error(f"Error during systemctl restart dispatch: {re}", exc_info=True)

        threading.Thread(target=_service_restart_task, daemon=True).start()
        msg = "Server restart initiated. Service will reload shortly."
    else:
        logs.append("systemctl not found in environment (local/dev mode). Simulated restart complete.")
        msg = "Development environment detected. Restart action completed successfully."

    return {
        "status": "success",
        "message": msg,
        "pull_git": pull_git,
        "logs": logs,
    }
