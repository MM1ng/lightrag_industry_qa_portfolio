"""Offline regressions for sparse-enabled Bootstrap ingest, query validation & trace passthrough."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pymupdf as fitz
import pytest
from httpx import ASGITransport, AsyncClient
from industrial_rag.api import create_app
from industrial_rag.config import Settings
from industrial_rag.db.models import (
    Base,
    KnowledgeBase,
    UpdateJob,
    UpdateJobStatus,
    VectorIndexGeneration,
    VectorIndexGenerationStatus,
)
from industrial_rag.db.session import reset_for_testing
from industrial_rag.lightrag_service import (
    LightRAGService,
)
from industrial_rag.repositories.knowledge_base_repository import KnowledgeBaseRepository
from industrial_rag.routers.admin_diagnostics import RetrievalResultResponse
from industrial_rag.runtime_chunk_hydration import ChunkRegistry, UnresolvedChunkIdError
from industrial_rag.services.generation_artifacts import (
    GenerationArtifactError,
    generation_artifact_evidence,
    generation_retrieval_dir,
    load_generation_manifest,
)
from industrial_rag.services.incremental_update_service import (
    IncrementalUpdateService,
    _point_id,
)
from industrial_rag.services.lexical_retrieval import BM25Index
from industrial_rag.services.runtime_manager import KnowledgeBaseRuntimeManager
from industrial_rag.storage_layout import resolve_generation_workspace
from industrial_rag.vector_collections import CollectionNameResolver
from qdrant_client import models
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


def _pdf_bytes(pages: list[str]) -> bytes:
    doc = fitz.open()
    for text in pages:
        page = doc.new_page()
        page.insert_text((72, 72), text)
    raw = doc.tobytes()
    doc.close()
    return raw


class _OfflineQdrant:
    def __init__(self, shared_store: dict[str, dict[str, Any]]) -> None:
        self.collections = shared_store

    async def collection_exists(self, name: str) -> bool:
        return name in self.collections

    async def create_collection(self, collection_name: str, **_kw) -> None:
        self.collections.setdefault(collection_name, {})

    async def create_payload_index(self, **_kw) -> None:
        pass

    async def count(self, collection_name: str, exact: bool = True, count_filter=None):
        pts = self.collections.get(collection_name, {})
        return type("C", (), {"count": len(pts)})()

    async def scroll(self, collection_name: str, **_kw):
        pts = list(self.collections.get(collection_name, {}).values())
        return pts, None

    async def upsert(self, collection_name: str, points, **_kw) -> None:
        bucket = self.collections.setdefault(collection_name, {})
        for p in points:
            bucket[str(p.id)] = p

    async def delete(self, collection_name: str, points_selector, **_kw) -> None:
        bucket = self.collections.get(collection_name, {})
        for pid in getattr(points_selector, "points", []):
            bucket.pop(str(pid), None)

    async def close(self) -> None:
        pass


class _OfflineOfficialBackend:
    """Backend double plugged beneath real LightRAGService.initialize()/query()."""

    def __init__(
        self,
        settings: Settings,
        qdrant_store: dict[str, dict[str, Any]],
        captured_backend_settings: list[Settings],
    ) -> None:
        self._settings = settings
        self._qdrant_store = qdrant_store
        captured_backend_settings.append(settings)

    async def initialize_storages(self) -> None:
        return None

    async def finalize_storages(self) -> None:
        return None

    async def ainsert(
        self,
        *,
        input: list[str],
        ids: list[str],
        file_paths: list[str],
        split_by_character: str,
        **_kw: Any,
    ) -> None:
        root = Path(self._settings.working_dir)
        if self._settings.vector_workspace:
            root = root / self._settings.vector_workspace
        root.mkdir(parents=True, exist_ok=True)
        names = CollectionNameResolver(self._settings.qdrant_collection_prefix).names_for(
            kb_id=self._settings.qdrant_kb_id or "kb",
            generation=self._settings.qdrant_generation or "g",
        )
        chunks_col = names["chunks"]
        ent_col = names["entities"]
        rel_col = names["relationships"]
        for c in (chunks_col, ent_col, rel_col):
            self._qdrant_store.setdefault(c, {})

        doc_id = ids[0]
        parts = [part.strip() for part in input[0].split(split_by_character) if part.strip()]
        chunk_ids: list[str] = []
        chunks_bucket = self._qdrant_store[chunks_col]
        for idx, part in enumerate(parts):
            m = re.search(r"\bchunk=([^\s\]]+)", part)
            cid = m.group(1) if m else f"{doc_id}-chunk-{idx:03d}"
            chunk_ids.append(cid)
            pid = _point_id(cid)
            chunks_bucket[pid] = models.PointStruct(
                id=pid,
                vector=[0.1, 0.2],
                payload={
                    "id": cid,
                    "child_chunk_id": cid,
                    "content": part,
                    "generation": self._settings.qdrant_generation,
                    "kb_id": self._settings.qdrant_kb_id,
                    "document_id": doc_id,
                },
            )

        ent_a = f"{doc_id}-ent-a"
        ent_b = f"{doc_id}-ent-b"
        for ename in (ent_a, ent_b):
            epid = _point_id(ename)
            self._qdrant_store[ent_col][epid] = models.PointStruct(
                id=epid,
                vector=[0.1, 0.2],
                payload={
                    "id": ename,
                    "entity_name": ename,
                    "content": f"{ename}\nentity",
                    "source_id": chunk_ids[0],
                    "file_path": file_paths[0] if file_paths else "manual.pdf",
                    "kb_id": self._settings.qdrant_kb_id,
                    "generation": self._settings.qdrant_generation,
                },
            )
        rel_id = f"{ent_a}->{ent_b}"
        rpid = _point_id(rel_id)
        self._qdrant_store[rel_col][rpid] = models.PointStruct(
            id=rpid,
            vector=[0.1, 0.2],
            payload={
                "id": rel_id,
                "src_id": ent_a,
                "tgt_id": ent_b,
                "content": f"{ent_a}->{ent_b}",
                "source_id": chunk_ids[0],
                "file_path": file_paths[0] if file_paths else "manual.pdf",
                "kb_id": self._settings.qdrant_kb_id,
                "generation": self._settings.qdrant_generation,
            },
        )
        status_path = root / "kv_store_doc_status.json"
        statuses = (
            json.loads(status_path.read_text(encoding="utf-8")) if status_path.is_file() else {}
        )
        statuses[doc_id] = {
            "status": "processed",
            "chunks_count": len(chunk_ids),
            "chunks_list": chunk_ids,
        }
        status_path.write_text(json.dumps(statuses, sort_keys=True), encoding="utf-8")

    async def aquery_data(self, _question: str, _options: Any = None, *, param: Any = None) -> dict[str, Any]:
        # Intentionally return Page 1 (an unrelated safety chunk) as the dense hit
        # so sparse BM25 + RRF must surface Page 2 alongside Page 1 when sparse_retrieval_enabled=True.
        names = CollectionNameResolver(self._settings.qdrant_collection_prefix).names_for(
            kb_id=self._settings.qdrant_kb_id or "kb",
            generation=self._settings.qdrant_generation or "g",
        )
        pts = list(self._qdrant_store.get(names["chunks"], {}).values())
        dense_pts = [
            pt
            for pt in pts
            if isinstance(pt.payload, dict) and "precautions" in str(pt.payload.get("content") or "")
        ] or pts[:1]
        rows = [
            {"child_chunk_id": str(pt.payload.get("child_chunk_id")), "score": 0.9 - idx * 0.1}
            for idx, pt in enumerate(dense_pts[:1])
            if isinstance(pt.payload, dict) and pt.payload.get("child_chunk_id")
        ]
        return {"data": {"chunks": rows, "references": []}}

    async def generate(self, question: str, context: str, system_prompt: str, **_kw: Any) -> str:
        m = re.search(
            r"Source\s+(S\d+)\s*\ndocument_name=.*?\nchild_chunk_id=.*?\ngeneration_id=.*?\ncontent=(.*?)(?=\n\nSource S\d+|\Z)",
            system_prompt,
            re.DOTALL,
        )
        if m:
            return json.dumps(
                {
                    "status": "success",
                    "answer_points": [{"text": m.group(2).strip()[:120], "source_ids": [m.group(1)]}],
                    "unresolved_requirement_ids": [],
                },
                ensure_ascii=False,
            )
        return "轴承温度不得超过85℃ [manual.pdf，第1页]。"


@pytest.fixture
def bootstrap_real_init_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = tmp_path / "sparse_boot.db"
    data_root = tmp_path / "kb_data"
    data_root.mkdir(parents=True, exist_ok=True)
    db_url = f"sqlite+aiosqlite:///{db_path.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("KB_DATA_ROOT", str(data_root))
    monkeypatch.setenv("DASHSCOPE_API_KEY", "offline-test-key")
    monkeypatch.setenv("ADMIN_API_KEY", "test-admin-secret-0123456789abcdef")
    monkeypatch.setenv("SERVICE_API_KEY", "test-service-secret-0123456789abcdef")
    monkeypatch.setenv("VECTOR_BACKEND", "nano")
    monkeypatch.setenv("QA_SPARSE_RETRIEVAL_ENABLED", "false")
    reset_for_testing()

    qdrant_store: dict[str, dict[str, Any]] = {}
    captured_backend_settings: list[Settings] = []

    settings = Settings(
        api_key="offline-test-key",
        service_api_key="test-service-secret-0123456789abcdef",
        admin_api_key="test-admin-secret-0123456789abcdef",
        working_dir=tmp_path / "nano_cold",
        vector_backend="nano",
        qdrant_url="http://127.0.0.1:26333",
        qdrant_collection_prefix="test_sparse_iso",
        embedding_model="text-embedding-v4",
        embedding_dim=1024,
        llm_model="kimi-k2.6",
        sparse_retrieval_enabled=False,
        structured_citation_output_enabled=True,
        validation_base_url="http://candidate.invalid",
        validation_artifact_dir=tmp_path / "validation_artifacts",
    )

    engine = create_async_engine(db_url, echo=False, connect_args={"timeout": 30})
    factory = async_sessionmaker(engine, expire_on_commit=False)

    monkeypatch.setattr(
        IncrementalUpdateService,
        "_new_qdrant_client",
        lambda _self: _OfflineQdrant(qdrant_store),
    )
    orig_init = IncrementalUpdateService.__init__

    def _patched_init(self, session, **kwargs):
        kwargs.setdefault("settings", settings)
        kwargs.setdefault("qdrant_client_factory", lambda: _OfflineQdrant(qdrant_store))
        # Deliberately omit lightrag_service_factory so real LightRAGService & initialize() run.
        orig_init(self, session, **kwargs)

    monkeypatch.setattr(IncrementalUpdateService, "__init__", _patched_init)
    monkeypatch.setattr(
        "industrial_rag.lightrag_service.build_official_backend",
        lambda s, **_kw: _OfflineOfficialBackend(s, qdrant_store, captured_backend_settings),
    )

    yield engine, factory, settings, qdrant_store, captured_backend_settings, tmp_path

    reset_for_testing()


async def _init_kb(engine, factory) -> str:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with factory() as session:
        kb = await KnowledgeBaseRepository(session).create(
            name="sparse-boot-test-kb",
            embedding_model="text-embedding-v4",
            embedding_dimension=1024,
        )
        await session.commit()
        return kb.id


def _configured_app(settings: Settings):
    app = create_app(settings=settings)
    app.state.runtime_manager = KnowledgeBaseRuntimeManager()
    app.state.resolved_settings = settings
    app.state.admin_api_key = settings.admin_api_key
    app.state.service_api_key = settings.service_api_key
    return app


@pytest.mark.asyncio
async def test_public_bootstrap_sparse_true_through_real_initialize_and_trace(
    bootstrap_real_init_env,
) -> None:
    """Bootstrap with sparse=true succeeds via ingest sparse=False copy while frozen candidate keeps sparse=true and trace passes ranks through."""
    engine, factory, settings, _qdrant, captured_backend_settings, _tmp = bootstrap_real_init_env
    kb_id = await _init_kb(engine, factory)
    app = _configured_app(settings)
    headers = {"Authorization": f"Bearer {settings.admin_api_key}"}

    page1_pad = " ".join(["General lifting and transport safety precautions for equipment handling."] * 15)
    page2_pad = " ".join(["Industrial centrifugal pump maintenance inspection guideline paragraph."] * 12)
    pdf = _pdf_bytes(
        [
            f"Page 1: General lifting and transport safety precautions for pump handling. {page1_pad}",
            f"Page 2: Pump 2196-R maximum bearing temperature limit is 85 C measured outside the bearing housing. {page2_pad}",
        ]
    )

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            st = await client.post(
                f"/v1/knowledge-bases/{kb_id}/documents?stage_only=true",
                headers=headers,
                files={"file": ("manual.pdf", pdf, "application/pdf")},
            )
            assert st.status_code == 202

            boot = await client.post(
                f"/v1/knowledge-bases/{kb_id}/generations/bootstrap",
                headers=headers,
                json={
                    "execute": True,
                    "candidate_config": {
                        "parse": {"parser_pipeline": "pymupdf_v1"},
                        "chunking": {"chunking_strategy": "pymupdf-v1", "chunking_version": "0.1.0"},
                        "query": {"sparse_retrieval_enabled": True},
                    },
                },
            )
            assert boot.status_code == 202, boot.text
            boot_body = boot.json()
            assert boot_body["status"] == "candidate_built"
            job_id = boot_body["job_id"]
            cand_id = boot_body["candidate_generation_id"]
            cand_token = boot_body["candidate_generation"]

            # Ingest backend must have seen sparse_retrieval_enabled=False
            assert captured_backend_settings
            assert all(s.sparse_retrieval_enabled is False for s in captured_backend_settings)

            async with factory() as session:
                gen = await session.get(VectorIndexGeneration, cand_id)
                job = await session.get(UpdateJob, job_id)
                assert gen is not None and job is not None
                assert gen.status == VectorIndexGenerationStatus.building
                assert job.status == UpdateJobStatus.building
                assert job.current_stage == "awaiting_validation"
                assert gen.strategy_config_snapshot["query"]["sparse_retrieval_enabled"] is True

                ws = resolve_generation_workspace(gen.workspace_path, kb_id=kb_id, generation=cand_token)
                manifest = load_generation_manifest(
                    ws,
                    expected_generation_id=cand_token,
                    expected_child_manifest_hash=gen.child_chunks_manifest_hash,
                )
                assert manifest.config_snapshot["query"]["sparse_retrieval_enabled"] is True
                evidence = generation_artifact_evidence(
                    ws,
                    expected_generation_id=cand_token,
                    expected_child_manifest_hash=gen.child_chunks_manifest_hash,
                )
                assert (generation_retrieval_dir(ws) / "lexical_index.json").is_file()
                assert evidence.manifest.child_manifest_hash == gen.child_chunks_manifest_hash

                # Enter validation state identically to IncrementalUpdateService.validate_generation
                gen.status = VectorIndexGenerationStatus.validating
                await session.commit()

            # Candidate query goes through real RuntimeManager + bind_chunk_registry + LightRAGService.initialize()
            q_resp = await client.post(
                f"/v1/knowledge-bases/{kb_id}/generations/{cand_id}/query",
                headers=headers,
                json={"query": "What is the Pump 2196-R maximum bearing temperature limit?"},
            )
            assert q_resp.status_code == 200, q_resp.text
            q_body = q_resp.json()
            assert q_body["citations"]
            assert any(c["page"] == 2 for c in q_body["citations"])

            # Runtime backend during query received frozen sparse_retrieval_enabled=True
            assert captured_backend_settings[-1].sparse_retrieval_enabled is True
            runtime = next(iter(app.state.runtime_manager._runtimes.values()))
            assert runtime._svc._sparse_index is not None

            # Admin diagnostics endpoint preserves sparse/RRF/dense ranks & selection flags
            tr_resp = await client.get(
                f"/v1/admin/diagnostics/requests/{q_body['request_id']}/retrieval-trace",
                headers=headers,
            )
            assert tr_resp.status_code == 200, tr_resp.text
            tr_body = tr_resp.json()
            initial = tr_body["initial_results"]
            assert initial
            assert any(row["retrieval_source"] == "rrf" for row in initial)
            assert any(row["sparse_rank"] is not None and row["sparse_score"] is not None for row in initial)
            assert any(row["rrf_rank"] is not None and row["rrf_score"] is not None for row in initial)
            by_page = {row["page_number"]: row for row in initial}
            assert 1 in by_page and 2 in by_page
            assert by_page[1]["dense_rank"] == 1
            assert by_page[1]["dense_score"] == 0.9
            assert by_page[1]["sparse_rank"] is None
            assert by_page[1]["rrf_rank"] is not None
            assert by_page[2]["sparse_rank"] == 1
            assert by_page[2]["rrf_rank"] is not None
            assert all(isinstance(row["selected"], bool) for row in initial)
    finally:
        await app.state.runtime_manager.close_all()
        await engine.dispose()


@pytest.mark.asyncio
async def test_sparse_query_rejects_missing_or_mismatched_lexical_index(
    bootstrap_real_init_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Query runtime with sparse=true strictly refuses missing or mismatched lexical_index.json without silent downgrade."""
    engine, factory, settings, _qdrant, _captured, _tmp = bootstrap_real_init_env
    kb_id = await _init_kb(engine, factory)
    app = _configured_app(settings)
    headers = {"Authorization": f"Bearer {settings.admin_api_key}"}
    pdf = _pdf_bytes(
        [
            "Page 1: Pump 2196-R general overview and installation rules.",
            "Page 2: Pump 2196-R bearing temperature limit is 85 C.",
        ]
    )

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            st = await client.post(
                f"/v1/knowledge-bases/{kb_id}/documents?stage_only=true",
                headers=headers,
                files={"file": ("manual.pdf", pdf, "application/pdf")},
            )
            assert st.status_code == 202
            boot = await client.post(
                f"/v1/knowledge-bases/{kb_id}/generations/bootstrap",
                headers=headers,
                json={
                    "execute": True,
                    "candidate_config": {
                        "parse": {"parser_pipeline": "pymupdf_v1"},
                        "chunking": {"chunking_strategy": "pymupdf-v1", "chunking_version": "0.1.0"},
                        "query": {"sparse_retrieval_enabled": True},
                    },
                },
            )
            assert boot.status_code == 202
            cand_id = boot.json()["candidate_generation_id"]
            cand_token = boot.json()["candidate_generation"]

            async with factory() as session:
                gen = await session.get(VectorIndexGeneration, cand_id)
                assert gen is not None
                gen.status = VectorIndexGenerationStatus.validating
                await session.commit()
                ws = resolve_generation_workspace(gen.workspace_path, kb_id=kb_id, generation=cand_token)
                lex_path = generation_retrieval_dir(ws) / "lexical_index.json"
                original_bytes = lex_path.read_bytes()

                # 1) Mismatched child_manifest_hash in lexical_index.json -> rejected
                lex_payload = json.loads(original_bytes.decode("utf-8"))
                lex_payload["child_manifest_hash"] = "0" * 64
                lex_path.write_text(json.dumps(lex_payload, ensure_ascii=False), encoding="utf-8")

                q_mismatch = await client.post(
                    f"/v1/knowledge-bases/{kb_id}/generations/{cand_id}/query",
                    headers=headers,
                    json={"query": "bearing temperature limit"},
                )
                assert q_mismatch.status_code == 409
                assert q_mismatch.json()["code"] == "generation_invalid_state"

                # Direct unit check of LightRAGService.initialize() mismatch guard
                from industrial_rag.kb_runtime_settings import settings_for_generation

                kb = await session.get(KnowledgeBase, kb_id)
                q_settings, _, _ = settings_for_generation(settings, kb, gen, working_dir=ws)
                reg = ChunkRegistry.from_records(
                    [{"chunk_id": "c1", "document_id": "d1", "document_name": "manual.pdf", "page_start": 1, "content": "ok"}],
                    source="test",
                )
                svc = LightRAGService(q_settings, chunk_registry=reg)
                with pytest.raises(GenerationArtifactError, match="lexical index"):
                    await svc.initialize()

                # Direct defense-in-depth RuntimeError check on valid lexical_index.json vs different manifest hash
                lex_path.write_bytes(original_bytes)
                fake_artifact = type(
                    "Artifact",
                    (),
                    {"manifest": type("Manifest", (), {"child_manifest_hash": "f" * 64})()},
                )()
                with monkeypatch.context() as mp:
                    mp.setattr(
                        "industrial_rag.lightrag_service.generation_artifact_evidence",
                        lambda *_a, **_k: fake_artifact,
                    )
                    svc_direct = LightRAGService(q_settings, chunk_registry=reg)
                    with pytest.raises(RuntimeError, match="Sparse lexical index does not match generation snapshot"):
                        await svc_direct.initialize()

                # 2) Missing lexical_index.json -> rejected
                lex_path.unlink()
                q_missing = await client.post(
                    f"/v1/knowledge-bases/{kb_id}/generations/{cand_id}/query",
                    headers=headers,
                    json={"query": "bearing temperature limit"},
                )
                assert q_missing.status_code == 409
                assert q_missing.json()["code"] == "generation_invalid_state"
                svc_missing = LightRAGService(q_settings, chunk_registry=reg)
                with pytest.raises(GenerationArtifactError, match="missing"):
                    await svc_missing.initialize()
    finally:
        await app.state.runtime_manager.close_all()
        await engine.dispose()


@pytest.mark.asyncio
async def test_public_bootstrap_sparse_false_regression_preserves_existing_path(
    bootstrap_real_init_env,
) -> None:
    """Existing sparse=false bootstrap and query still work through real LightRAGService.initialize() with no sparse index."""
    engine, factory, settings, _qdrant, _captured, _tmp = bootstrap_real_init_env
    kb_id = await _init_kb(engine, factory)
    app = _configured_app(settings)
    headers = {"Authorization": f"Bearer {settings.admin_api_key}"}
    pdf = _pdf_bytes(["Pump 2196-R maximum bearing temperature limit is 85 C."])

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            st = await client.post(
                f"/v1/knowledge-bases/{kb_id}/documents?stage_only=true",
                headers=headers,
                files={"file": ("manual.pdf", pdf, "application/pdf")},
            )
            assert st.status_code == 202
            boot = await client.post(
                f"/v1/knowledge-bases/{kb_id}/generations/bootstrap",
                headers=headers,
                json={
                    "execute": True,
                    "candidate_config": {
                        "parse": {"parser_pipeline": "pymupdf_v1"},
                        "chunking": {"chunking_strategy": "pymupdf-v1", "chunking_version": "0.1.0"},
                        "query": {"sparse_retrieval_enabled": False},
                    },
                },
            )
            assert boot.status_code == 202
            cand_id = boot.json()["candidate_generation_id"]
            async with factory() as session:
                gen = await session.get(VectorIndexGeneration, cand_id)
                assert gen is not None
                gen.status = VectorIndexGenerationStatus.validating
                await session.commit()
            q_resp = await client.post(
                f"/v1/knowledge-bases/{kb_id}/generations/{cand_id}/query",
                headers=headers,
                json={"query": "What is the Pump 2196-R bearing temperature limit?"},
            )
            assert q_resp.status_code == 200
            runtime = next(iter(app.state.runtime_manager._runtimes.values()))
            assert runtime._svc._sparse_index is None

            tr_resp = await client.get(
                f"/v1/admin/diagnostics/requests/{q_resp.json()['request_id']}/retrieval-trace",
                headers=headers,
            )
            assert tr_resp.status_code == 200
            row0 = tr_resp.json()["initial_results"][0]
            assert row0["sparse_rank"] is None
            assert row0["rrf_rank"] is None
    finally:
        await app.state.runtime_manager.close_all()
        await engine.dispose()


@pytest.mark.asyncio
async def test_fused_trace_passthrough_preserves_order_and_ranks(tmp_path: Path) -> None:
    """Real LightRAGService.query() bridges canonical dense chunks into RRF, deduplicates overlaps, and preserves ranks."""
    settings = Settings(
        api_key="test-key",
        working_dir=tmp_path,
        sparse_retrieval_enabled=True,
        enable_llm_cache=False,
    )
    reg = ChunkRegistry.from_records(
        [
            {
                "chunk_id": "c-dense-only",
                "document_id": "d1",
                "document_name": "manual.pdf",
                "page_start": 1,
                "content": "通用搬运安全警告说明。",
            },
            {
                "chunk_id": "c-both",
                "document_id": "d1",
                "document_name": "manual.pdf",
                "page_start": 2,
                "content": "轴承温度不得超过85℃（在轴承支架外测量）alphatag。",
            },
            {
                "chunk_id": "c-sparse-only",
                "document_id": "d1",
                "document_name": "manual.pdf",
                "page_start": 3,
                "content": "联轴器同轴度每隔90度测量一次 alphatag。",
            },
        ],
        source="test",
    )

    class _FakeBackend:
        async def aquery_data(self, _q: str, _options=None, *, param=None):
            return {
                "data": {
                    "chunks": [
                        {"child_chunk_id": "c-dense-only", "score": 0.91},
                        {"child_chunk_id": "c-both", "score": 0.72},
                    ],
                    "references": [],
                }
            }

        async def generate(self, *_args, **_kw) -> str:
            return "轴承温度不得超过85℃ [manual.pdf，第2页]。"

    svc = LightRAGService(settings)
    svc._initialized = True
    svc._backend = _FakeBackend()
    svc._chunk_registry = reg
    svc._sparse_index = BM25Index(
        postings={
            "alphatag": {"c-sparse-only": 4, "c-both": 1},
            "轴承温度": {"c-both": 1},
        },
        document_lengths={"c-dense-only": 6, "c-both": 6, "c-sparse-only": 6},
    )

    result = await svc.query("alphatag")
    trace = result.retrieval_trace
    assert trace is not None
    payload = trace.to_payload()
    initial = payload["initial_results"]
    assert len(initial) == 3
    assert [item["chunk_id"] for item in initial] == ["c-both", "c-dense-only", "c-sparse-only"]

    by_id = {item["chunk_id"]: item for item in initial}
    # Dual-hit chunk emitted once with both contributions
    assert by_id["c-both"]["retrieval_source"] == "rrf"
    assert by_id["c-both"]["dense_rank"] == 2
    assert by_id["c-both"]["dense_score"] == 0.72
    assert by_id["c-both"]["sparse_rank"] == 2
    assert by_id["c-both"]["sparse_score"] is not None
    assert by_id["c-both"]["rrf_rank"] == 1
    assert by_id["c-both"]["rrf_score"] == pytest.approx(1.0 / 62 + 1.0 / 62)

    # Dense-only chunk enters fusion cleanly
    assert by_id["c-dense-only"]["dense_rank"] == 1
    assert by_id["c-dense-only"]["dense_score"] == 0.91
    assert by_id["c-dense-only"]["sparse_rank"] is None
    assert by_id["c-dense-only"]["rrf_score"] == pytest.approx(1.0 / 61)

    # Sparse-only chunk enters fusion cleanly
    assert by_id["c-sparse-only"]["dense_rank"] is None
    assert by_id["c-sparse-only"]["sparse_rank"] == 1
    assert by_id["c-sparse-only"]["sparse_score"] is not None
    assert by_id["c-sparse-only"]["rrf_score"] == pytest.approx(1.0 / 61)

    validated = [RetrievalResultResponse.model_validate(item) for item in initial]
    assert [v.rrf_rank for v in validated] == [1, 2, 3]
    assert validated[0].dense_rank == 2 and validated[0].sparse_rank == 2
    assert validated[1].dense_rank == 1 and validated[1].sparse_rank is None
    assert validated[2].dense_rank is None and validated[2].sparse_rank == 1


@pytest.mark.asyncio
async def test_fused_query_still_rejects_unregistered_dense_chunk(tmp_path: Path) -> None:
    """Bridging canonical dense hits into RRF must still refuse unregistered child IDs via ChunkRegistry."""
    settings = Settings(
        api_key="test-key",
        working_dir=tmp_path,
        sparse_retrieval_enabled=True,
        enable_llm_cache=False,
    )
    reg = ChunkRegistry.from_records(
        [
            {
                "chunk_id": "c-known",
                "document_id": "d1",
                "document_name": "manual.pdf",
                "page_start": 1,
                "content": "泵手册正文内容。",
            }
        ],
        source="test",
    )

    class _UnregisteredBackend:
        async def aquery_data(self, _q: str, _options=None, *, param=None):
            return {"data": {"chunks": [{"child_chunk_id": "c-unregistered", "score": 0.99}], "references": []}}

        async def generate(self, *_args, **_kw) -> str:
            return "不应生成。"

    svc = LightRAGService(settings)
    svc._initialized = True
    svc._backend = _UnregisteredBackend()
    svc._chunk_registry = reg
    svc._sparse_index = BM25Index(postings={"泵": {"c-known": 1}}, document_lengths={"c-known": 4})

    with pytest.raises(UnresolvedChunkIdError, match="c-unregistered"):
        await svc.query("泵")
