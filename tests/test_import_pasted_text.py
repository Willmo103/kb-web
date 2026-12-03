"""Tests for Issue #134: Importing pasted plain text or Markdown as an Article."""

import time
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from kb_web.base import COOKIE_NAME, db_session, generate_session_token
from kb_web.models_orm import CliApiKey, Collection, CollectionItem, FetchedPage, WikiVersion
from kb_web.server import app


@pytest.fixture
def auth_client():
    token = generate_session_token(time.time() + 3600)
    return TestClient(app, cookies={COOKIE_NAME: token})


@pytest.fixture(autouse=True)
def cleanup_pasted_text_test_data():
    test_key = "paste-test-api-key-134"
    with db_session() as session:
        session.add(CliApiKey(key=test_key, name="Issue 134 Key"))
        session.commit()
    yield test_key
    with db_session() as session:
        pasted_urls = [
            r.url
            for r in session.query(FetchedPage.url)
            .filter(FetchedPage.url.like("paste://local/%"))
            .all()
        ]
        if pasted_urls:
            session.query(WikiVersion).filter(WikiVersion.url.in_(pasted_urls)).delete(
                synchronize_session=False
            )
            session.query(CollectionItem).filter(CollectionItem.source_id.in_(pasted_urls)).delete(
                synchronize_session=False
            )
            session.query(FetchedPage).filter(FetchedPage.url.in_(pasted_urls)).delete(
                synchronize_session=False
            )
        session.query(Collection).filter(Collection.title == "PastedTestCol134").delete(
            synchronize_session=False
        )
        session.query(CliApiKey).filter_by(key=test_key).delete(synchronize_session=False)
        session.commit()


def test_api_import_pasted_text_creates_article_and_curates_wiki(cleanup_pasted_text_test_data):
    api_key = cleanup_pasted_text_test_data
    raw_client = TestClient(app)

    pasted_md = (
        "# Distributed Consensus Notes\n\n"
        "Paxos and Raft achieve fault-tolerant state machine replication across nodes.\n"
        "Reference: https://raft.github.io/"
    )

    with patch("kb_web.routers.api.extract_wiki_content", return_value="# Distributed Consensus Notes\n\nClean wiki digest."), patch(
        "kb_web.routers.api.extract_tags_content", return_value=["consensus", "raft"]
    ), patch("kb_web.routers.api.update_article_embedding"), patch(
        "kb_web.routers.api.generate_gemma_embeddings_for_page"
    ), patch("kb_web.routers.api.post_to_gotify"):
        resp = raw_client.post(
            "/api/import/text",
            headers={"X-API-Key": api_key},
            json={
                "text": pasted_md,
                "new_collection_title": "PastedTestCol134",
            },
        )

    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "success"
    assert data["url"].startswith("paste://local/distributed-consensus-notes-")
    assert not data["url"].startswith("note://")

    with db_session() as session:
        page = session.query(FetchedPage).filter_by(url=data["url"]).first()
        assert page is not None
        assert page.title == "Distributed Consensus Notes"
        assert "Paxos and Raft" in page.md_content
        assert "Clean wiki digest." in (page.description or "")


def test_form_import_pasted_text_and_ui_tab(auth_client):
    ui_resp = auth_client.get("/import")
    assert ui_resp.status_code == 200
    assert 'id="tabPasteBtn"' in ui_resp.text
    assert 'action="/import/text"' in ui_resp.text

    with patch("kb_web.routers.api.extract_wiki_content", return_value="# Form Pasted Title\n\nForm wiki."), patch(
        "kb_web.routers.api.extract_tags_content", return_value=["pasted"]
    ), patch("kb_web.routers.api.update_article_embedding"), patch(
        "kb_web.routers.api.generate_gemma_embeddings_for_page"
    ), patch("kb_web.routers.api.post_to_gotify"):
        form_resp = auth_client.post(
            "/import/text",
            data={
                "title": "Form Pasted Title",
                "text": "Plain text body pasted directly via web form.",
            },
            follow_redirects=False,
        )

    assert form_resp.status_code == 303
    assert "/view/page?url=paste%3A%2F%2Flocal%2Fform-pasted-title-" in form_resp.headers["location"]
