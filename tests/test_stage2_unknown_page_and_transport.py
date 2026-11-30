"""Stage 2 offline tests for unknown-page citation defense & in-flight streaming deadline/cancel."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

import httpx
import pymupdf as fitz
import pytest
from industrial_rag.config import Settings
from industrial_rag.db.models import (
    Base,
    Document,
    DocumentStatus,
    KBStatus,
    KnowledgeBase,
    UpdateJob,
    UpdateJobStatus,
    VectorIndexGeneration,
    VectorIndexGenerationStatus,
)
from industrial_rag.lightrag_service import LightRAGService, _fused_evidence_payload
from industrial_rag.mineru_client import (
    MinerUCancelledError,
    MinerUClient,
    MinerUClientConfig,
    MinerULocalIOError,
    MinerUTimeoutError,
)
from industrial_rag.runtime_chunk_hydration import ChunkRegistry
from industrial_rag.services.lexical_retrieval import BM25Index
from industrial_rag.services.mineru_parse_core import ParsePipelineError, ParsePolicy
from industrial_rag.services.parse_service import ParseService
from industrial_rag.services.rrf_fusion import FusedCandidate, RRFContribution
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


def _simple_pdf_bytes(text: str = "Fallback PyMuPDF Page 1 Content.") -> bytes:
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), text)
    data = doc.tobytes()
    doc.close()
    return data


# ---------------------------------------------------------------------------
# 1. Unknown page never forges Page 1 across fused query, hydration, & ingest
# ---------------------------------------------------------------------------


def test_fused_evidence_payload_and_hydration_never_forge_page_1() -> None:
    reg = ChunkRegistry.from_records(
        [
            {
                "chunk_id": "c-unk",
                "document_id": "doc-1",
                "document_name": "manual.pdf",
                "page_start": None,
                "content": "未知页码历史块内容。",
            },
            {
                "chunk_id": "c-p29",
                "document_id": "doc-1",
                "document_name": "manual.pdf",
                "page_start": 29,
                "content": "第29页填料环安装说明。",
            },
            {
                "chunk_id": "c-p1",
                "document_id": "doc-1",
                "document_name": "manual.pdf",
                "page_start": 1,
                "content": "第1页真实安全说明。",
            },
        ],
        source="test",
    )

    fused = [
        FusedCandidate(
            child_chunk_id="c-unk",
            rrf_rank=1,
            rrf_score=0.03,
            contributions=(RRFContribution(source="sparse", original_rank=1, original_score=1.0),),
        ),
        FusedCandidate(
            child_chunk_id="c-p29",
            rrf_rank=2,
            rrf_score=0.02,
            contributions=(RRFContribution(source="sparse", original_rank=2, original_score=0.9),),
        ),
    ]
    payload = _fused_evidence_payload(fused, reg)
    rows = {r["chunk_id"]: r for r in payload["data"]["chunks"]}
    assert rows["c-unk"]["page_start"] is None
    assert rows["c-unk"]["file_path"] is None
    assert rows["c-p29"]["page_start"] == 29

    ctx = reg.context_records(knowledge_base_id="kb1", generation_id="g1")
    assert ctx["c-unk"].page_start is None
    assert ctx["c-p29"].page_start == 29

    hydrated = reg.hydrate_lightrag_evidence(
        {"data": {"chunks": [{"child_chunk_id": "c-unk"}, {"child_chunk_id": "c-p1"}], "references": []}}
    )
    hrows = {r["chunk_id"]: r for r in hydrated["data"]["chunks"]}
    assert hrows["c-unk"]["page_start"] is None
    assert hrows["c-unk"]["file_path"] is None
    assert hrows["c-p1"]["page_start"] == 1


@pytest.mark.asyncio
async def test_lightrag_service_fused_query_unknown_page_and_real_page1(tmp_path: Path) -> None:
    """Real LightRAGService.query(sparse_retrieval_enabled=True) -> line 1011 _fused_evidence_payload."""
    settings = Settings(
        api_key="test-key",
        working_dir=tmp_path,
        sparse_retrieval_enabled=True,
        enable_llm_cache=False,
    )
    reg = ChunkRegistry.from_records(
        [
            {
                "chunk_id": "c-unknown",
                "document_id": "d1",
                "document_name": "manual.pdf",
                "page_start": None,
                "content": "填料环安装通用未知页说明 alpha_token。",
            },
            {
                "chunk_id": "c-p1",
                "document_id": "d1",
                "document_name": "manual.pdf",
                "page_start": 1,
                "content": "安全警示真实首页说明 alpha_token。",
            },
            {
                "chunk_id": "c-p29",
                "document_id": "d1",
                "document_name": "manual.pdf",
                "page_start": 29,
                "content": "第29页填料环与水封环接头错开90度 alpha_token。",
            },
        ],
        source="test",
    )

    class _FakeBackend:
        def __init__(self, ids_to_return: list[str]) -> None:
            self._ids = ids_to_return

        async def aquery_data(self, _q: str, _options=None, *, param=None):
            return {
                "data": {
                    "chunks": [{"child_chunk_id": cid} for cid in self._ids],
                    "references": [],
                }
            }

        async def generate(self, *_args, **_kw) -> str:
            return "应将填料环接头错开90度 [manual.pdf，第29页]。"

    # Case A: unknown + p.29 -> only page 29 cited, NO page 1 fabricated
    svc_a = LightRAGService(settings)
    svc_a._initialized = True
    svc_a._backend = _FakeBackend(["c-unknown", "c-p29"])
    svc_a._chunk_registry = reg
    svc_a._sparse_index = BM25Index(
        postings={"alpha": {"c-unknown": 2, "c-p29": 1}},
        document_lengths={"c-unknown": 5, "c-p29": 5},
    )
    res_a = await svc_a.query("alpha 填料环")
    assert [(c.source_file, c.page_number) for c in res_a.citations] == [("manual.pdf", 29)]
    trace_a = res_a.retrieval_trace
    assert trace_a is not None
    assert all(page != 1 for _f, page, _cid in res_a.retrieval_meta)
    assert all(item.page_number != 1 for item in trace_a.initial_results)

    # Case B: unknown + real p.1 + p.29 -> real p.1 and p.29 preserved, c-unknown never generates numbered citation
    svc_b = LightRAGService(settings)
    svc_b._initialized = True
    svc_b._backend = _FakeBackend(["c-unknown", "c-p1", "c-p29"])
    svc_b._chunk_registry = reg
    svc_b._sparse_index = BM25Index(
        postings={"alpha": {"c-unknown": 3, "c-p1": 2, "c-p29": 1}},
        document_lengths={"c-unknown": 5, "c-p1": 5, "c-p29": 5},
    )
    res_b = await svc_b.query("alpha 安全警示 填料环")
    assert res_b.retrieval_trace is not None
    retrieved_ids = {item.chunk_id for item in res_b.retrieval_trace.initial_results}
    assert "c-p1" in retrieved_ids and "c-p29" in retrieved_ids
    assert "c-unknown" not in retrieved_ids
    assert [(c.source_file, c.page_number) for c in res_b.citations] == [
        ("manual.pdf", 1),
        ("manual.pdf", 29),
    ]


# ---------------------------------------------------------------------------
# 2. Slow stream in-flight deadline, in-flight cancellation, log redaction & cleanup
# ---------------------------------------------------------------------------


class _SlowChunkStream(httpx.AsyncByteStream):
    def __init__(self, *, chunks: int = 20, delay: float = 0.05, cancel_after: int | None = None, cancel_event: asyncio.Event | None = None) -> None:
        self._chunks = chunks
        self._delay = delay
        self._cancel_after = cancel_after
        self._cancel_event = cancel_event
        self.closed = False

    async def __aiter__(self):
        for idx in range(self._chunks):
            if self._cancel_after is not None and idx == self._cancel_after and self._cancel_event is not None:
                self._cancel_event.set()
            await asyncio.sleep(self._delay)
            yield b"0123456789abcdef"

    async def aclose(self) -> None:
        self.closed = True


@pytest.mark.asyncio
async def test_slow_stream_aborted_by_overall_deadline_and_cleans_part_files(tmp_path: Path) -> None:
    stream = _SlowChunkStream(chunks=30, delay=0.05)  # 1.5s total; never hits per-read 10s timeout

    def handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=stream)

    cfg = MinerUClientConfig(api_key="muc-secret-key-xyz", request_timeout=10.0, task_timeout=0.2)
    transport = httpx.MockTransport(handler)
    client = MinerUClient(cfg, cdn_transport=transport)
    out_dir = tmp_path / "dl"
    loop_deadline = client._clock() + 0.2
    with pytest.raises(MinerUTimeoutError) as caught:
        await client.download_result(
            "https://cdn.example.com/archive.zip?Signature=SECRET_SIG_TOKEN&Expires=999",
            output_dir=out_dir,
            deadline=loop_deadline,
        )
    assert caught.value.error_code == "MINERU_TASK_DEADLINE_EXCEEDED"
    assert "SECRET_SIG_TOKEN" not in str(caught.value)
    assert stream.closed is True
    assert list(out_dir.glob("*.part")) == []
    assert list(out_dir.glob("*.zip")) == []


@pytest.mark.asyncio
async def test_slow_stream_aborted_in_flight_by_cancel_event(tmp_path: Path) -> None:
    cancel_event = asyncio.Event()
    stream = _SlowChunkStream(chunks=30, delay=0.05, cancel_after=2, cancel_event=cancel_event)

    def handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=stream)

    cfg = MinerUClientConfig(api_key="muc-secret-key-xyz", request_timeout=10.0, task_timeout=10.0)
    client = MinerUClient(cfg, cdn_transport=httpx.MockTransport(handler))
    out_dir = tmp_path / "dl_cancel"
    with pytest.raises(MinerUCancelledError) as caught:
        await client.download_result(
            "https://cdn.example.com/res.zip?token=SECRET_URL_TOK",
            output_dir=out_dir,
            cancel_event=cancel_event,
        )
    assert caught.value.error_code == "MINERU_JOB_CANCELLED"
    assert "SECRET_URL_TOK" not in str(caught.value)
    assert stream.closed is True
    assert list(out_dir.glob("*.part")) == []


@pytest.mark.asyncio
async def test_parse_service_distinguishes_failed_strict_mineru_vs_normal_fallback_and_redacts_logs(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    db_path = tmp_path / "p.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    pdf_path = tmp_path / "manual.pdf"
    pdf_bytes = _simple_pdf_bytes("Normal fallback physical page one content.")
    pdf_path.write_bytes(pdf_bytes)

    def failing_stream_factory(cfg: MinerUClientConfig) -> MinerUClient:
        slow_stream = _SlowChunkStream(chunks=20, delay=0.05)

        def handler(req: httpx.Request) -> httpx.Response:
            if req.url.path == "/api/v4/file-urls/batch":
                return httpx.Response(
                    200,
                    json={
                        "data": {
                            "batch_id": "b-slow",
                            "file_urls": ["https://up.test/u.pdf?X-Amz-Signature=RAW_SECRET_SIG"],
                        }
                    },
                )
            if req.method == "PUT":
                return httpx.Response(200)
            if "/api/v4/extract-results/batch/" in req.url.path:
                return httpx.Response(
                    200,
                    json={
                        "data": {
                            "extract_result": [
                                {
                                    "state": "done",
                                    "full_zip_url": "https://cdn.test/a.zip?Signature=RAW_DL_SIG",
                                }
                            ]
                        }
                    },
                )
            return httpx.Response(200, stream=slow_stream)

        tr = httpx.MockTransport(handler)
        return MinerUClient(cfg, transport=tr, cdn_transport=tr)

    async with factory() as session:
        kb = KnowledgeBase(
            id="k" * 32,
            name="kb",
            status=KBStatus.ready,
            workspace_path=str(tmp_path / "ws"),
            upload_path=str(tmp_path / "up"),
            parsed_path=str(tmp_path / "p"),
        )
        doc = Document(
            id="d" * 32,
            knowledge_base_id=kb.id,
            original_file_name="manual.pdf",
            stored_file_name="manual.pdf",
            file_path=str(pdf_path),
            file_hash="a" * 64,
            file_size=len(pdf_bytes),
            status=DocumentStatus.uploaded,
            parser_name="mineru_online",
        )
        session.add_all([kb, doc])
        await session.commit()

        parsed_base = tmp_path / "parsed" / doc.id
        settings = Settings(
            api_key="k",
            working_dir=tmp_path / "wd",
            mineru_enabled=True,
            mineru_api_key="muc-top-secret-999",
            mineru_request_timeout=10.0,
            mineru_task_timeout=0.2,
            mineru_fallback_to_pymupdf=True,
        )

        with caplog.at_level(logging.DEBUG):
            # 1) Strict policy -> fails closed, zero artifacts published to current/
            with pytest.raises(ParsePipelineError) as strict_err:
                await ParseService(session).parse_document(
                    kb.id,
                    doc.id,
                    "t-strict",
                    parsed_base=parsed_base,
                    settings=settings,
                    parse_policy=ParsePolicy(
                        parser_pipeline="mineru_structured_v1",
                        strict_parser_policy="mineru_only",
                        fallback_to_pymupdf=False,
                    ),
                    mineru_client_factory=failing_stream_factory,
                )
            assert strict_err.value.error_code == "MINERU_TASK_DEADLINE_EXCEEDED"
            assert not (parsed_base / "current").exists()
            assert list(parsed_base.glob("parse-*")) == []

            # 2) Normal policy with explicit fallback -> cleans MinerU failure & publishes PyMuPDF fallback
            manifest = await ParseService(session).parse_document(
                kb.id,
                doc.id,
                "t-fallback",
                parsed_base=parsed_base,
                settings=settings,
                parse_policy=ParsePolicy(
                    parser_pipeline="mineru_structured_v1",
                    strict_parser_policy="allow_fallback",
                    fallback_to_pymupdf=True,
                ),
                mineru_client_factory=failing_stream_factory,
            )
            await session.commit()
            assert manifest["parser_used"] == "PyMuPDF"
            assert manifest["fallback_occurred"] is True
            assert manifest["fallback_reason"] == "MINERU_TASK_DEADLINE_EXCEEDED"
            assert (parsed_base / "current" / "child_chunks.jsonl").is_file()
            assert not (parsed_base / "current" / "_mineru_work").exists()

    logs_joined = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "muc-top-secret-999" not in logs_joined
    assert "RAW_SECRET_SIG" not in logs_joined
    assert "RAW_DL_SIG" not in logs_joined


@pytest.mark.asyncio
async def test_download_result_classifies_local_io_errors_as_mineru_local_io_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"PK\x03\x04dummy-zip-payload")

    cfg = MinerUClientConfig(api_key="muc-secret-io", request_timeout=5.0, task_timeout=5.0)
    client = MinerUClient(cfg, cdn_transport=httpx.MockTransport(handler))
    out_dir = tmp_path / "dl_io"
    out_dir.mkdir(parents=True, exist_ok=True)

    orig_open = Path.open

    def fail_part_open(self: Path, *args, **kwargs):
        if self.suffix == ".part":
            raise OSError(2, "Simulated Windows 260-char path failure", str(self))
        return orig_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", fail_part_open)
    with pytest.raises(MinerULocalIOError) as io_err:
        await client.download_result(
            "https://cdn.example.com/res.zip?Signature=SECRET_SIG",
            output_dir=out_dir,
        )
    assert io_err.value.error_code == "MINERU_LOCAL_IO_ERROR"
    assert "SECRET_SIG" not in str(io_err.value)
    assert list(out_dir.glob("*.part")) == []

    # Verify parse_pdf_with_policy preserves MINERU_LOCAL_IO_ERROR rather than classifying as upstream HTTP error
    pdf_path = tmp_path / "io_sample.pdf"
    pdf_bytes = _simple_pdf_bytes("Local IO classification test.")
    pdf_path.write_bytes(pdf_bytes)

    def io_fail_factory(cfg_in: MinerUClientConfig) -> MinerUClient:
        def h(req: httpx.Request) -> httpx.Response:
            if req.url.path == "/api/v4/file-urls/batch":
                return httpx.Response(200, json={"data": {"batch_id": "b1", "file_urls": ["https://up.test/u.pdf"]}})
            if req.method == "PUT":
                return httpx.Response(200)
            if "/api/v4/extract-results/batch/" in req.url.path:
                return httpx.Response(200, json={"data": {"extract_result": [{"state": "done", "full_zip_url": "https://cdn.test/out.zip"}]}})
            return httpx.Response(200, content=b"zip-bytes")

        tr = httpx.MockTransport(h)
        return MinerUClient(cfg_in, transport=tr, cdn_transport=tr)

    from industrial_rag.services.mineru_parse_core import parse_pdf_with_policy

    with pytest.raises(ParsePipelineError) as pipe_err:
        await parse_pdf_with_policy(
            pdf_path=pdf_path,
            source_file="io_sample.pdf",
            file_hash="a" * 64,
            settings=Settings(api_key="k", working_dir=tmp_path / "wd_io", mineru_enabled=True, mineru_api_key="muc-io"),
            policy=ParsePolicy(parser_pipeline="mineru_structured_v1", strict_parser_policy="mineru_only", fallback_to_pymupdf=False),
            staging_dir=tmp_path / "staging_io",
            mineru_client_factory=io_fail_factory,
        )
    assert pipe_err.value.error_code == "MINERU_LOCAL_IO_ERROR"


@pytest.mark.asyncio
async def test_concurrent_http_cancel_route_aborts_inflight_slow_stream_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from industrial_rag.api import create_app
    from industrial_rag.db.session import get_session_factory, init_db, reset_for_testing
    from industrial_rag.services.incremental_update_service import IncrementalUpdateService
    from industrial_rag.storage_layout import kb_parsed_attempt_staging_dir

    monkeypatch.setenv("KB_DATA_ROOT", str(tmp_path / "kb_root"))
    db_path = tmp_path / "cancel_route.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_path.as_posix()}")
    admin_key = "stage2-admin-cancel-key-0123456789"
    service_key = "stage2-service-cancel-key-01234567"
    monkeypatch.setenv("DASHSCOPE_API_KEY", "offline-key")
    monkeypatch.setenv("ADMIN_API_KEY", admin_key)
    monkeypatch.setenv("SERVICE_API_KEY", service_key)
    monkeypatch.setenv("VECTOR_BACKEND", "qdrant")
    monkeypatch.setenv("QDRANT_URL", "http://qdrant.invalid")
    reset_for_testing()
    await init_db()
    factory = get_session_factory()

    stream_started = asyncio.Event()

    class _SignalingSlowStream(httpx.AsyncByteStream):
        def __init__(self) -> None:
            self.closed = False

        async def __aiter__(self):
            for idx in range(80):
                if idx == 1:
                    stream_started.set()
                await asyncio.sleep(0.05)
                yield b"0123456789abcdef"

        async def aclose(self) -> None:
            self.closed = True

    slow_stream = _SignalingSlowStream()

    def make_slow_client(cfg: MinerUClientConfig) -> MinerUClient:
        def handler(req: httpx.Request) -> httpx.Response:
            if req.url.path == "/api/v4/file-urls/batch":
                return httpx.Response(200, json={"data": {"batch_id": "b-canc", "file_urls": ["https://up.test/u.pdf"]}})
            if req.method == "PUT":
                return httpx.Response(200)
            if "/api/v4/extract-results/batch/" in req.url.path:
                return httpx.Response(200, json={"data": {"extract_result": [{"state": "done", "full_zip_url": "https://cdn.test/slow.zip"}]}})
            return httpx.Response(200, stream=slow_stream)

        tr = httpx.MockTransport(handler)
        return MinerUClient(cfg, transport=tr, cdn_transport=tr)

    class _DummyQdrant:
        async def collection_exists(self, _name):
            return False

        async def create_collection(self, **_kw):
            pass

        async def create_payload_index(self, **_kw):
            pass

        async def scroll(self, **_kw):
            return [], None

        async def upsert(self, **_kw):
            pass

        async def count(self, **_kw):
            return type("C", (), {"count": 0})()

        async def close(self):
            pass

    kb_id = "c" * 32
    g0_id = "0" * 32
    build_settings = Settings(
        api_key="k",
        working_dir=tmp_path / "wd_c",
        vector_backend="qdrant",
        qdrant_url="http://qdrant.invalid",
        mineru_enabled=True,
        mineru_api_key="muc-cancel-secret",
        mineru_request_timeout=10.0,
        mineru_task_timeout=10.0,
    )
    async with factory() as seed_session:
        from industrial_rag.services.generation_config import (
            build_candidate_config_snapshot,
            declared_strategy_hash,
        )

        kb = KnowledgeBase(
            id=kb_id,
            name="cancel-kb",
            status=KBStatus.ready,
            workspace_path=str(tmp_path / "ws0"),
            upload_path=str(tmp_path / "up0"),
            parsed_path=str(tmp_path / "p0"),
            vector_backend="qdrant",
            active_vector_generation_id=g0_id,
        )
        g0_cfg = build_candidate_config_snapshot(build_settings, kb)
        g0 = VectorIndexGeneration(
            id=g0_id,
            knowledge_base_id=kb_id,
            backend="qdrant",
            generation="g00000000001",
            status=VectorIndexGenerationStatus.active,
            workspace_path=str(tmp_path / "ws0"),
            document_manifest_hash="1" * 64,
            child_chunks_manifest_hash="2" * 64,
            embedding_config_hash="3" * 64,
            chunking_config_hash="4" * 64,
            strategy_config_snapshot=g0_cfg,
            declared_strategy_hash=declared_strategy_hash(g0_cfg),
        )
        seed_session.add_all([kb, g0])
        await seed_session.commit()

    async with factory() as build_session:
        svc = IncrementalUpdateService(
            build_session,
            settings=build_settings,
            qdrant_client_factory=lambda: _DummyQdrant(),
            mineru_client_factory=make_slow_client,
        )
        enqueued = await svc.add_document(
            kb_id,
            original_file_name="slow.pdf",
            content=_simple_pdf_bytes("Concurrent cancel route test."),
            candidate_config={
                "parse": {
                    "parser_pipeline": "mineru_structured_v1",
                    "strict_parser_policy": "mineru_only",
                    "strict_parser_scope": "all_documents",
                }
            },
            execute=False,
        )
        job_id = enqueued["job_id"]
        doc_id = enqueued["document_id"]

        app = create_app(
            settings=Settings.from_mapping(
                {
                    "DASHSCOPE_API_KEY": "offline-key",
                    "ADMIN_API_KEY": admin_key,
                    "SERVICE_API_KEY": service_key,
                    "VECTOR_BACKEND": "qdrant",
                    "QDRANT_URL": "http://qdrant.invalid",
                }
            )
        )
        async with app.router.lifespan_context(app):
            build_task = asyncio.create_task(svc.execute_job(kb_id, job_id))
            wait_stream_task = asyncio.create_task(stream_started.wait())
            done, _pending = await asyncio.wait(
                {build_task, wait_stream_task},
                timeout=5.0,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if not wait_stream_task.done():
                wait_stream_task.cancel()
            if build_task in done:
                await build_task  # surface any unexpected early build failure immediately
            assert stream_started.is_set(), "Slow stream did not start within timeout"

            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as api_client:
                cancel_resp = await api_client.post(
                    f"/v1/knowledge-bases/{kb_id}/update-jobs/{job_id}/cancel",
                    headers={"Authorization": f"Bearer {admin_key}"},
                )
            assert cancel_resp.status_code == 200, cancel_resp.text
            assert cancel_resp.json()["status"] in {"cancel_requested", "cancelled"}

            with pytest.raises((ParsePipelineError, MinerUCancelledError)):
                await build_task

    assert slow_stream.closed is True
    assert not kb_parsed_attempt_staging_dir(kb_id, job_id, 1, doc_id).exists()

    async with factory() as verify_session:
        job_after = await verify_session.get(UpdateJob, job_id)
        kb_after = await verify_session.get(KnowledgeBase, kb_id)
        assert job_after is not None
        assert job_after.status == UpdateJobStatus.cancelled
        assert job_after.cancel_requested_at is not None
        assert kb_after is not None
        assert kb_after.active_vector_generation_id == g0_id
        assert job_after.candidate_generation_id is not None
        cand_after = await verify_session.get(VectorIndexGeneration, job_after.candidate_generation_id)
        assert cand_after is not None
        assert cand_after.status == VectorIndexGenerationStatus.failed

    reset_for_testing()


@pytest.mark.asyncio
async def test_download_result_aborts_while_waiting_for_response_headers_on_cancel(
    tmp_path: Path,
) -> None:
    request_started = asyncio.Event()
    release_server = asyncio.Event()
    cancel_event = asyncio.Event()
    server_cancelled_before_release = False

    async def stalled_header_handler(_req: httpx.Request) -> httpx.Response:
        nonlocal server_cancelled_before_release
        request_started.set()
        try:
            await release_server.wait()
        except asyncio.CancelledError:
            server_cancelled_before_release = not release_server.is_set()
            raise
        return httpx.Response(200, content=b"should-never-arrive")

    cfg = MinerUClientConfig(api_key="muc-hdr-cancel", request_timeout=10.0, task_timeout=10.0)
    client = MinerUClient(cfg, cdn_transport=httpx.MockTransport(stalled_header_handler))
    out_dir = tmp_path / "hdr_cancel"

    download_task = asyncio.create_task(
        client.download_result(
            "https://cdn.example.com/archive.zip?Signature=HDR_CANCEL_SIG",
            output_dir=out_dir,
            cancel_event=cancel_event,
        )
    )
    await asyncio.wait_for(request_started.wait(), timeout=2.0)
    cancel_event.set()
    with pytest.raises(MinerUCancelledError) as caught:
        await asyncio.wait_for(download_task, timeout=2.0)

    assert not release_server.is_set()
    assert server_cancelled_before_release is True
    assert caught.value.error_code == "MINERU_JOB_CANCELLED"
    assert "HDR_CANCEL_SIG" not in str(caught.value)
    assert list(out_dir.glob("*.part")) == []
    assert list(out_dir.glob("*.zip")) == []
    release_server.set()


@pytest.mark.asyncio
async def test_download_result_aborts_while_waiting_for_response_headers_on_deadline(
    tmp_path: Path,
) -> None:
    request_started = asyncio.Event()
    release_server = asyncio.Event()
    server_cancelled_before_release = False

    async def stalled_header_handler(_req: httpx.Request) -> httpx.Response:
        nonlocal server_cancelled_before_release
        request_started.set()
        try:
            await release_server.wait()
        except asyncio.CancelledError:
            server_cancelled_before_release = not release_server.is_set()
            raise
        return httpx.Response(200, content=b"should-never-arrive")

    cfg = MinerUClientConfig(api_key="muc-hdr-timeout", request_timeout=10.0, task_timeout=0.2)
    client = MinerUClient(cfg, cdn_transport=httpx.MockTransport(stalled_header_handler))
    out_dir = tmp_path / "hdr_timeout"
    deadline = client._clock() + 0.2

    with pytest.raises(MinerUTimeoutError) as caught:
        await asyncio.wait_for(
            client.download_result(
                "https://cdn.example.com/archive.zip?Signature=HDR_TIMEOUT_SIG",
                output_dir=out_dir,
                deadline=deadline,
            ),
            timeout=2.0,
        )

    assert request_started.is_set()
    assert not release_server.is_set()
    assert server_cancelled_before_release is True
    assert caught.value.error_code == "MINERU_TASK_DEADLINE_EXCEEDED"
    assert "HDR_TIMEOUT_SIG" not in str(caught.value)
    assert list(out_dir.glob("*.part")) == []
    assert list(out_dir.glob("*.zip")) == []
    release_server.set()


@pytest.mark.asyncio
@pytest.mark.parametrize("with_cancel_event", [True, False])
async def test_download_result_direct_task_cancel_drains_underlying_header_request(
    tmp_path: Path, with_cancel_event: bool
) -> None:
    request_started = asyncio.Event()
    release_server = asyncio.Event()
    underlying_request_exited = False

    async def stalled_header_handler(_req: httpx.Request) -> httpx.Response:
        nonlocal underlying_request_exited
        request_started.set()
        try:
            await release_server.wait()
        except asyncio.CancelledError:
            underlying_request_exited = not release_server.is_set()
            raise
        return httpx.Response(200, content=b"should-never-arrive")

    cfg = MinerUClientConfig(api_key="muc-task-cancel", request_timeout=10.0, task_timeout=10.0)
    client = MinerUClient(cfg, cdn_transport=httpx.MockTransport(stalled_header_handler))
    out_dir = tmp_path / f"direct_cancel_{int(with_cancel_event)}"
    cancel_event = asyncio.Event() if with_cancel_event else None

    download_task = asyncio.create_task(
        client.download_result(
            "https://cdn.example.com/archive.zip?Signature=DIRECT_TASK_CANCEL",
            output_dir=out_dir,
            cancel_event=cancel_event,
        )
    )
    await asyncio.wait_for(request_started.wait(), timeout=2.0)
    download_task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(download_task, timeout=2.0)

    assert not release_server.is_set()
    assert underlying_request_exited is True
    assert list(out_dir.glob("*.part")) == []
    assert list(out_dir.glob("*.zip")) == []
    release_server.set()
