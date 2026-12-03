"""Tests for Browser Extension v2 APIs, YouTube cookie sync, Chat tools, and UI secret masking."""

import json
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from kb_web.base import COOKIE_NAME, config, db_session, generate_session_token
from kb_web.models_orm import (
    ChunkEmbedding,
    CliApiKey,
    FetchedPage,
    Link,
    Note,
    WikiVersion,
)
from kb_web.server import app
from kb_web.utils import get_youtube_cookiefile


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture
def admin_client():
    token = generate_session_token(time.time() + 3600)
    return TestClient(app, cookies={COOKIE_NAME: token})


@pytest.fixture(autouse=True)
def cleanup_ext_v2_test_data():
    test_key = "ext-v2-test-api-key-999"
    test_urls = [
        "https://ext-v2.example.com/post-1",
        "https://www.youtube.com/watch?v=extVid12345",
        "note://ext-v2-note-1",
        "https://bookmark-sync.example.com/bm1",
        "https://bookmark-sync.example.com/bm2",
    ]
    with db_session() as session:
        session.add(CliApiKey(key=test_key, name="Ext v2 Test Key"))
        session.commit()

    cookie_file = config.configs_dir / "youtube_cookies.txt"
    had_existing_cookie = cookie_file.exists()
    old_cookie_bytes = cookie_file.read_bytes() if had_existing_cookie else None

    yield test_key

    if had_existing_cookie and old_cookie_bytes is not None:
        cookie_file.write_bytes(old_cookie_bytes)
    elif cookie_file.exists():
        cookie_file.unlink()

    with db_session() as session:
        session.query(ChunkEmbedding).filter(ChunkEmbedding.source_id.in_(test_urls)).delete(
            synchronize_session=False
        )
        session.query(WikiVersion).filter(WikiVersion.url.in_(test_urls)).delete(
            synchronize_session=False
        )
        session.query(FetchedPage).filter(FetchedPage.url.in_(test_urls)).delete(
            synchronize_session=False
        )
        session.query(Note).filter(Note.url.in_(test_urls)).delete(
            synchronize_session=False
        )
        session.query(Link).filter(Link.url.in_(test_urls)).delete(
            synchronize_session=False
        )
        session.query(CliApiKey).filter_by(key=test_key).delete(
            synchronize_session=False
        )
        session.commit()


def test_ext_import_immediate_markdown_and_wiki_download(client, cleanup_ext_v2_test_data):
    api_key = cleanup_ext_v2_test_data
    url = "https://ext-v2.example.com/post-1"
    html = (
        "<html><head><title>Ext V2 Article</title></head>"
        "<body><article><h1>Ext V2 Heading</h1><p>Immediate markdown body paragraph for testing.</p></article></body></html>"
    )

    with patch("kb_web.routers.api.extract_wiki_content", return_value="# Ext V2 Wiki\n\nSynthesized wiki body."), patch(
        "kb_web.routers.api.extract_tags_content", return_value=["ext", "markdown"]
    ), patch("kb_web.routers.api.update_article_embedding"), patch(
        "kb_web.routers.api.generate_gemma_embeddings_for_page"
    ), patch("kb_web.routers.api.post_to_gotify"):
        resp = client.post(
            "/api/ext/import-page",
            headers={"X-API-Key": api_key},
            json={"url": url, "title": "Ext V2 Article", "html_content": html},
        )

    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "success"
    # Converted markdown is returned immediately in the import response
    assert "Immediate markdown body paragraph" in data["md_content"]

    # Retrieve both article markdown and rendered wiki via /api/ext/page-markdown
    md_resp = client.get(
        "/api/ext/page-markdown",
        params={"url": url},
        headers={"X-API-Key": api_key},
    )
    assert md_resp.status_code == 200
    md_data = md_resp.json()
    assert "Immediate markdown body paragraph" in md_data["md_content"]
    assert "Synthesized wiki body." in md_data["wiki_content"]
    assert md_data["wiki_ready"] is True


def test_ext_search_fts_and_rag_across_articles_videos_notes(client, cleanup_ext_v2_test_data):
    api_key = cleanup_ext_v2_test_data
    art_url = "https://ext-v2.example.com/post-1"
    vid_url = "https://www.youtube.com/watch?v=extVid12345"
    note_url = "note://ext-v2-note-1"

    with db_session() as session:
        session.add(
            FetchedPage(
                url=art_url,
                title="Quantum Lattice Guide",
                md_content="UniqueKeywordAlpha999 article markdown.",
                description="Quantum wiki summary.",
                fetched_at="2026-12-02T10:00:00Z",
            )
        )
        session.add(
            FetchedPage(
                url=vid_url,
                title="Quantum Video Lecture",
                md_content="UniqueKeywordAlpha999 video transcript.",
                description="Video wiki digest.",
                fetched_at="2026-12-02T10:05:00Z",
            )
        )
        session.add(
            Note(
                url=note_url,
                title="Quantum Personal Note",
                content="UniqueKeywordAlpha999 note markdown.",
                wiki_summary="Note summary.",
                created_at="2026-12-02T10:10:00Z",
                updated_at="2026-12-02T10:10:00Z",
            )
        )
        session.add(
            ChunkEmbedding(
                source_type="articles",
                source_id=art_url,
                source_title="Quantum Lattice Guide",
                chunk_number=0,
                chunk_content="Quantum lattice vector passage.",
                chunk_vector=json.dumps([1.0, 0.0, 0.0]),
                model_name="test-emb-model",
                created_at="2026-12-02T10:00:00Z",
            )
        )
        session.commit()

    # 1. FTS search returns article, video, and note
    fts_resp = client.get(
        "/api/ext/search",
        params={"q": "UniqueKeywordAlpha999", "mode": "fts", "item_type": "all"},
        headers={"X-API-Key": api_key},
    )
    assert fts_resp.status_code == 200
    items = fts_resp.json()["items"]
    found_types = {i["item_type"] for i in items}
    assert {"articles", "videos", "notes"}.issubset(found_types)

    # 2. RAG semantic search
    mock_ollama = MagicMock()
    mock_ollama.embeddings.return_value = {"embedding": [0.99, 0.01, 0.0]}
    with patch("kb_web.routers.extension_api.get_active_embedding_model", return_value="test-emb-model"), patch(
        "kb_web.routers.extension_api._get_ollama_client", return_value=mock_ollama
    ):
        rag_resp = client.get(
            "/api/ext/search",
            params={"q": "quantum lattice", "mode": "rag", "item_type": "articles"},
            headers={"X-API-Key": api_key},
        )
    assert rag_resp.status_code == 200
    rag_items = rag_resp.json()["items"]
    assert any(i["url"] == art_url for i in rag_items)


def test_ext_bookmarks_sync_and_youtube_cookies_sync(client, cleanup_ext_v2_test_data):
    api_key = cleanup_ext_v2_test_data
    # 1. Sync Bookmarks
    bm_resp = client.post(
        "/api/ext/bookmarks/sync",
        headers={"X-API-Key": api_key},
        json={
            "bookmarks": [
                {"url": "https://bookmark-sync.example.com/bm1", "title": "BM One", "folder": "Dev/Docs"},
                {"url": "https://bookmark-sync.example.com/bm2", "title": "BM Two", "folder": ""},
            ]
        },
    )
    assert bm_resp.status_code == 200
    assert bm_resp.json()["added"] == 2

    with db_session() as session:
        l1 = session.query(Link).filter_by(url="https://bookmark-sync.example.com/bm1").first()
        assert l1 is not None
        assert l1.title == "BM One"
        assert "Dev/Docs" in l1.description

    # 2. Sync YouTube Cookies for yt-dlp
    ck_resp = client.post(
        "/api/ext/youtube/cookies",
        headers={"X-API-Key": api_key},
        json={
            "cookies": [
                {
                    "domain": ".youtube.com",
                    "name": "SAPISID",
                    "value": "dummy_cookie_val",
                    "path": "/",
                    "secure": True,
                    "expirationDate": 1999999999,
                }
            ]
        },
    )
    assert ck_resp.status_code == 200
    assert ck_resp.json()["cookie_count"] == 1

    cookie_path = get_youtube_cookiefile(config)
    assert cookie_path is not None
    assert Path(cookie_path).exists()
    content = Path(cookie_path).read_text(encoding="utf-8")
    assert "# Netscape HTTP Cookie File" in content
    assert ".youtube.com\tTRUE\t/\tTRUE\t1999999999\tSAPISID\tdummy_cookie_val" in content

    st_resp = client.get("/api/ext/youtube/cookies/status", headers={"X-API-Key": api_key})
    assert st_resp.status_code == 200
    assert st_resp.json()["configured"] is True


def test_ext_chat_wiki_agent_and_tool_parsing(client, cleanup_ext_v2_test_data):
    api_key = cleanup_ext_v2_test_data
    cfg_resp = client.get("/api/ext/chat/config", headers={"X-API-Key": api_key})
    assert cfg_resp.status_code == 200
    assert "wiki_agent" in cfg_resp.json()

    fake_reply = (
        "Here is your generated summary file:\n"
        "```kb_tool\n"
        '{"tool": "create_download_file", "args": {"filename": "notes.md", "content": "# Hello"}}\n'
        "```"
    )
    mock_ollama = MagicMock()
    mock_ollama.chat.return_value = {"message": {"content": fake_reply}}

    with patch("kb_web.routers.extension_api._get_ollama_client", return_value=mock_ollama):
        chat_resp = client.post(
            "/api/ext/chat",
            headers={"X-API-Key": api_key},
            json={
                "messages": [{"role": "user", "content": "Create a markdown file"}],
                "system_prompt": "Custom user system prompt",
                "allow_js_tool": True,
                "allow_python_tool": True,
                "allow_file_tool": True,
            },
        )
    assert chat_resp.status_code == 200
    cdata = chat_resp.json()
    assert len(cdata["tool_calls"]) == 1
    assert cdata["tool_calls"][0]["tool"] == "create_download_file"
    assert cdata["tool_calls"][0]["args"]["filename"] == "notes.md"


def test_password_and_sensitive_inputs_masked_with_eye_toggle(client, admin_client):
    # 1. Login page
    login_html = client.get("/login").text
    assert 'type="password" id="password"' in login_html
    assert "password-eye-toggle" in login_html

    # 2. Admin portal sensitive inputs masked with eye toggles
    admin_html = admin_client.get("/admin").text
    for field_id in ("api_key", "gotify_token", "qdrant_api_key", "current_password", "new_password"):
        assert f'type="password"' in admin_html
        assert f"toggleSecretInput('{field_id}'" in admin_html

    # 3. Manifest & popup files valid
    manifest_path = Path(__file__).resolve().parent.parent / "browser_extension" / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["action"]["default_popup"] == "popup.html"
    assert {"bookmarks", "cookies", "downloads"}.issubset(set(manifest["permissions"]))
