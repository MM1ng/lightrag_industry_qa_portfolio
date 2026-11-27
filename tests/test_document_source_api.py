from __future__ import annotations

import asyncio
import os
import threading

import pytest
from httpx import ASGITransport, AsyncClient
from industrial_rag.api import create_app
from industrial_rag.db.models import (
    Document,
    DocumentStatus,
    KBStatus,
    KnowledgeBase,
    VectorIndexGeneration,
    VectorIndexGenerationStatus,
)
from industrial_rag.db.session import get_session_factory, init_db, reset_for_testing


@pytest.fixture(scope="session", autouse=True)
def _isolated_test_db(tmp_path_factory):
    db_path = tmp_path_factory.mktemp("source_api_db") / "test.db"
    os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{db_path.as_posix()}"
    reset_for_testing()
    yield
    os.environ.pop("DATABASE_URL", None)
    reset_for_testing()


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


@pytest.fixture(autouse=True)
def _db():
    reset_for_testing()

    async def _init():
        await init_db(drop_all=True)

    _run(_init())
    yield
    _run(_init())


async def _client() -> AsyncClient:
    app = create_app()
    app.state.service_api_key = None
    app.state.runtime = None
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


def _write_pdf(path, *, pages: int) -> None:
    import fitz

    document = fitz.open()
    try:
        for index in range(pages):
            page = document.new_page()
            page.insert_text((72, 72), f"page {index + 1}")
        document.save(path)
    finally:
        document.close()


async def _seed_source(
    tmp_path, *, page_count: int | None = 3, file_exists: bool = True, kb_id: str = "kb-source"
):
    source_path = tmp_path / "manual.pdf"
    if file_exists:
        _write_pdf(source_path, pages=page_count or 3)
    async with get_session_factory()() as session:
        kb = KnowledgeBase(
            id=kb_id,
            name="Source KB",
            status=KBStatus.ready,
            workspace_path=str(tmp_path / "workspace"),
            upload_path=str(tmp_path / "uploads"),
            parsed_path=str(tmp_path / "parsed"),
            document_count=1,
            active_document_count=1,
        )
        generation = VectorIndexGeneration(
            id="gen-active",
            knowledge_base_id=kb.id,
            backend="nano",
            generation="G001",
            status=VectorIndexGenerationStatus.active,
            workspace_path=str(tmp_path / "workspace" / "G001"),
            document_manifest_hash="doc-hash",
            child_chunks_manifest_hash="chunk-hash",
            embedding_config_hash="embed-hash",
            chunking_config_hash="chunking-hash",
        )
        doc = Document(
            id="doc-source",
            knowledge_base_id=kb.id,
            original_file_name="manual.pdf",
            stored_file_name="manual.pdf",
            file_path=str(source_path),
            file_hash="hash",
            file_size=source_path.stat().st_size if file_exists else 0,
            mime_type="application/pdf",
            version=2,
            status=DocumentStatus.indexed,
            is_active=True,
            parse_status="succeeded",
            index_status="succeeded",
            page_count=page_count,
        )
        session.add_all([kb, generation, doc])
        kb.active_vector_generation_id = generation.id
        await session.commit()
    return {"kb_id": kb_id, "doc_id": "doc-source", "generation_id": "gen-active"}


def test_document_source_returns_public_metadata_and_source_url(tmp_path):
    async def _test():
        ids = await _seed_source(tmp_path)
        async with await _client() as client:
            response = await client.get(
                f"/v1/knowledge-bases/{ids['kb_id']}/documents/{ids['doc_id']}/source",
                params={
                    "page": 2,
                    "generation_id": ids["generation_id"],
                    "evidence_id": "E1",
                    "excerpt": "确认入口阀门已打开。",
                },
            )
        assert response.status_code == 200
        body = response.json()
        assert body["document_id"] == ids["doc_id"]
        assert body["document_name"] == "manual.pdf"
        assert body["document_version"] == 2
        assert body["generation_id"] == ids["generation_id"]
        assert body["page"] == 2
        assert body["excerpt"] == "确认入口阀门已打开。"
        assert body["source_available"] is True
        assert "/source-file" in body["source_url"]
        assert "file_path" not in body

    _run(_test())


def test_document_source_file_returns_only_the_requested_page(tmp_path):
    async def _test():
        ids = await _seed_source(tmp_path)
        async with await _client() as client:
            response = await client.get(
                f"/v1/knowledge-bases/{ids['kb_id']}/documents/{ids['doc_id']}/source-file",
                params={"page": 2, "generation_id": ids["generation_id"]},
            )
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("application/pdf")

        import fitz

        pdf = fitz.open(stream=response.content, filetype="pdf")
        try:
            assert pdf.page_count == 1
            assert "page 2" in pdf.load_page(0).get_text()
        finally:
            pdf.close()

    _run(_test())


def test_document_source_reports_missing_document(tmp_path):
    async def _test():
        ids = await _seed_source(tmp_path)
        async with await _client() as client:
            response = await client.get(
                f"/v1/knowledge-bases/{ids['kb_id']}/documents/missing/source",
                params={"page": 1},
            )
        assert response.status_code == 404
        assert response.json()["code"] == "SOURCE_DOCUMENT_NOT_FOUND"

    _run(_test())


def test_document_source_rejects_cross_generation(tmp_path):
    async def _test():
        ids = await _seed_source(tmp_path)
        async with get_session_factory()() as session:
            session.add(
                KnowledgeBase(
                    id="kb-other",
                    name="Other KB",
                    status=KBStatus.ready,
                    workspace_path=str(tmp_path / "other"),
                    upload_path=str(tmp_path / "other-upload"),
                    parsed_path=str(tmp_path / "other-parsed"),
                )
            )
            session.add(
                VectorIndexGeneration(
                    id="gen-other",
                    knowledge_base_id="kb-other",
                    backend="nano",
                    generation="G002",
                    status=VectorIndexGenerationStatus.active,
                    workspace_path=str(tmp_path / "other" / "G002"),
                    document_manifest_hash="doc-hash",
                    child_chunks_manifest_hash="chunk-hash",
                    embedding_config_hash="embed-hash",
                    chunking_config_hash="chunking-hash",
                )
            )
            await session.commit()
        async with await _client() as client:
            response = await client.get(
                f"/v1/knowledge-bases/{ids['kb_id']}/documents/{ids['doc_id']}/source",
                params={"page": 1, "generation_id": "gen-other"},
            )
        assert response.status_code == 403
        assert response.json()["code"] == "SOURCE_FORBIDDEN"

    _run(_test())


def test_document_source_rejects_non_active_generation_in_same_knowledge_base(tmp_path):
    async def _test():
        ids = await _seed_source(tmp_path)
        async with get_session_factory()() as session:
            session.add(
                VectorIndexGeneration(
                    id="gen-old",
                    knowledge_base_id=ids["kb_id"],
                    backend="nano",
                    generation="G000",
                    status=VectorIndexGenerationStatus.active,
                    workspace_path=str(tmp_path / "workspace" / "G000"),
                    document_manifest_hash="old-doc-hash",
                    child_chunks_manifest_hash="old-chunk-hash",
                    embedding_config_hash="old-embed-hash",
                    chunking_config_hash="old-chunking-hash",
                )
            )
            await session.commit()
        async with await _client() as client:
            response = await client.get(
                f"/v1/knowledge-bases/{ids['kb_id']}/documents/{ids['doc_id']}/source",
                params={"page": 1, "generation_id": "gen-old"},
            )
        assert response.status_code == 403
        assert response.json()["code"] == "SOURCE_FORBIDDEN"

    _run(_test())


def test_document_source_rejects_invalid_page(tmp_path):
    async def _test():
        ids = await _seed_source(tmp_path, page_count=2)
        async with await _client() as client:
            response = await client.get(
                f"/v1/knowledge-bases/{ids['kb_id']}/documents/{ids['doc_id']}/source",
                params={"page": 9, "generation_id": ids["generation_id"]},
            )
        assert response.status_code == 404
        assert response.json()["code"] == "SOURCE_PAGE_NOT_FOUND"

    _run(_test())


def test_document_source_rejects_page_when_stored_page_count_is_missing(tmp_path):
    async def _test():
        ids = await _seed_source(tmp_path, page_count=None)
        import fitz

        pdf = fitz.open()
        pdf.new_page()
        pdf.save(tmp_path / "manual.pdf")
        pdf.close()
        async with await _client() as client:
            response = await client.get(
                f"/v1/knowledge-bases/{ids['kb_id']}/documents/{ids['doc_id']}/source-file",
                params={"page": 2, "generation_id": ids["generation_id"]},
            )
        assert response.status_code == 404
        assert response.json()["code"] == "SOURCE_PAGE_NOT_FOUND"

    _run(_test())


def test_document_source_preserves_excerpt_when_file_unavailable(tmp_path):
    async def _test():
        ids = await _seed_source(tmp_path, file_exists=False)
        async with await _client() as client:
            response = await client.get(
                f"/v1/knowledge-bases/{ids['kb_id']}/documents/{ids['doc_id']}/source",
                params={"page": 1, "excerpt": "保留的摘录"},
            )
        assert response.status_code == 200
        body = response.json()
        assert body["source_available"] is False
        assert body["source_url"] is None
        assert body["excerpt"] == "保留的摘录"
        assert body["unavailable_reason"] == "当前无法打开原文，已保留引用摘录供核验。"

    _run(_test())


def test_page_context_reads_pdf_off_event_loop_thread(tmp_path, monkeypatch):
    """``fitz.open`` for the page excerpt must not run on the event loop."""
    from industrial_rag.routers import documents as documents_router

    observed = []
    original = documents_router._pdf_page_text

    def _recording(path, page):
        observed.append(threading.current_thread())
        return original(path, page)

    monkeypatch.setattr(documents_router, "_pdf_page_text", _recording)

    async def _test():
        ids = await _seed_source(tmp_path)
        async with await _client() as client:
            return await client.get(
                f"/v1/knowledge-bases/{ids['kb_id']}/documents/{ids['doc_id']}/source",
                params={"page": 2},
            )

    response = _run(_test())

    assert response.status_code == 200
    assert "page 2" in response.json()["page_context"]
    assert observed, "_pdf_page_text was never called"
    assert [thread.name for thread in observed if thread is threading.main_thread()] == []


def test_citation_reads_mounted_pdf_and_returns_same_origin_single_page(tmp_path, monkeypatch):
    kb_id = "a" * 32
    root = tmp_path / "kb-mount"
    monkeypatch.setenv("KB_DATA_ROOT", str(root))
    uploads = root / kb_id / "uploads"
    uploads.mkdir(parents=True)
    _write_pdf(uploads / "manual.pdf", pages=3)

    async def _test():
        ids = await _seed_source(tmp_path, page_count=None, file_exists=False, kb_id=kb_id)
        route = f"/v1/knowledge-bases/{kb_id}/documents/{ids['doc_id']}"
        citation = {"page": 2, "generation_id": ids["generation_id"], "evidence_id": "a&b"}
        app = create_app()
        app.state.admin_api_key = "citation-test-admin"
        app.state.service_api_key = "citation-test-service"
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            metadata = await client.get(f"{route}/source", params=citation)
            assert metadata.status_code == 200
            payload = metadata.json()
            assert payload["source_available"] is True
            assert "page 2" in payload["page_context"]
            assert payload["source_url"].startswith(f"{route}/source-file?")
            assert "evidence_id=a%26b" in payload["source_url"]

            file_response = await client.get(payload["source_url"])
            assert file_response.status_code == 200
            assert file_response.headers["content-disposition"].startswith("inline;")
            assert file_response.headers["cache-control"] == "private, no-store"

            import fitz

            with fitz.open(stream=file_response.content, filetype="pdf") as pdf:
                assert pdf.page_count == 1
                assert "page 2" in pdf.load_page(0).get_text()
            assert (await client.get(f"{route}/source-file?page=2")).status_code == 404
            assert (
                await client.get(f"{route}/source-file?page=2&generation_id=wrong")
            ).status_code == 403
            assert (await client.get(f"{route}/preview?page=2")).status_code == 401

    _run(_test())


def test_admin_preview_uses_mounted_pdf_and_physical_page_count(tmp_path, monkeypatch):
    kb_id = "a" * 32
    root = tmp_path / "kb-mount"
    monkeypatch.setenv("KB_DATA_ROOT", str(root))
    uploads = root / kb_id / "uploads"
    uploads.mkdir(parents=True)
    _write_pdf(uploads / "manual.pdf", pages=4)

    async def _test():
        ids = await _seed_source(tmp_path, page_count=3, file_exists=False, kb_id=kb_id)
        app = create_app()
        app.state.admin_api_key = "preview-test-admin"
        app.state.service_api_key = "preview-test-service"
        app.state.allow_insecure_local_dev = False
        url = f"/v1/knowledge-bases/{kb_id}/documents/{ids['doc_id']}/preview"
        headers = {"Authorization": "Bearer preview-test-admin"}
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            anonymous = await client.get(url)
            service = await client.get(url, headers={"Authorization": "Bearer preview-test-service"})
            page = await client.get(url, params={"page": 4}, headers=headers)
            beyond = await client.get(url, params={"page": 5}, headers=headers)
            other_kb = await client.get(url.replace(kb_id, "b" * 32), headers=headers)

        assert anonymous.status_code == 401
        assert service.status_code == 403
        assert page.status_code == 200
        assert page.content.startswith(b"\x89PNG\r\n\x1a\n")
        assert page.headers["content-type"] == "image/png"
        assert page.headers["X-PDF-Page-Count"] == "4"
        assert page.headers["Cache-Control"] == "private, no-store"
        assert beyond.status_code == 404
        assert beyond.json()["code"] == "PREVIEW_PAGE_NOT_FOUND"
        assert other_kb.status_code == 404

    _run(_test())
