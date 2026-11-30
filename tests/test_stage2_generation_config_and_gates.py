"""Stage 2 offline tests for IndexService gates, UpdateJob snapshots, config freeze & rollback/republish."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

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
    UpdateOperation,
    VectorIndexGeneration,
    VectorIndexGenerationStatus,
)
from industrial_rag.db.session import get_session_factory, init_db, reset_for_testing
from industrial_rag.errors import AppError
from industrial_rag.lightrag_service import QueryResult
from industrial_rag.mineru_client import MinerUClient, MinerUClientConfig
from industrial_rag.parser_models import BlockType, ParsedBlock
from industrial_rag.production_config import ProductionQASettings
from industrial_rag.repositories.validation_run_repository import ValidationRunRepository
from industrial_rag.services.generation_artifacts import (
    GenerationArtifactError,
    extract_manifest_document_provenance,
    freeze_generation_child_chunks,
    load_generation_manifest,
)
from industrial_rag.services.generation_config import (
    GenerationConfigIntegrityError,
    build_candidate_config_snapshot,
    resolve_generation_config,
)
from industrial_rag.services.incremental_update_service import IncrementalUpdateService
from industrial_rag.services.index_service import IndexService
from industrial_rag.services.query_application_service import QueryApplicationService
from industrial_rag.services.runtime_manager import KnowledgeBaseRuntimeManager
from industrial_rag.services.update_job_snapshot import resolve_job_config_snapshot
from industrial_rag.storage_layout import (
    kb_parsed_attempt_staging_dir,
    kb_parsed_documents_dir,
)
from industrial_rag.structured_chunker import build_parent_child_chunks
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from g1_test_support import passing_records


def _pdf_bytes(text: str) -> bytes:
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), text)
    raw = doc.tobytes()
    doc.close()
    return raw


def _make_mineru_zip(text: str) -> bytes:
    buf = BytesIO()
    with ZipFile(buf, "w") as zf:
        zf.writestr(
            "structured_content.json",
            json.dumps(
                {"pages": [{"page_idx": 0, "blocks": [{"type": "text", "content": text}]}]},
                ensure_ascii=False,
            ),
        )
    return buf.getvalue()


class _FakeQdrant:
    def __init__(self) -> None:
        self.collections: dict[str, dict[str, object]] = {}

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


class _FakeLightRAG:
    def __init__(self, qdrant: _FakeQdrant, settings: Settings) -> None:
        self._qdrant = qdrant
        self._settings = settings
        self._backend = self

    async def initialize(self) -> None:
        pass

    async def close(self) -> None:
        pass

    async def ainsert(self, *, input, ids, file_paths, split_by_character, **_kw) -> None:
        from industrial_rag.services.incremental_update_service import _point_id
        from industrial_rag.vector_collections import CollectionNameResolver
        from qdrant_client import models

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
            self._qdrant.collections.setdefault(c, {})
        doc_id = ids[0]
        parts = [part.strip() for part in input[0].split(split_by_character) if part.strip()]
        status_path = root / "kv_store_doc_status.json"
        statuses = json.loads(status_path.read_text(encoding="utf-8")) if status_path.is_file() else {}
        chunk_ids = []
        for idx, part in enumerate(parts):
            cid = f"{doc_id}-chunk-{idx:03d}"
            chunk_ids.append(cid)
            pid = _point_id(cid)
            self._qdrant.collections[chunks_col][pid] = models.PointStruct(
                id=pid,
                vector=[0.1, 0.2],
                payload={
                    "id": cid,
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
            self._qdrant.collections[ent_col][epid] = models.PointStruct(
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
        rel_id = f"{doc_id}-rel"
        rpid = _point_id(rel_id)
        self._qdrant.collections[rel_col][rpid] = models.PointStruct(
            id=rpid,
            vector=[0.1, 0.2],
            payload={
                "id": rel_id,
                "src_id": ent_a,
                "tgt_id": ent_b,
                "content": "relates_to\tedge",
                "source_id": chunk_ids[0],
                "file_path": file_paths[0] if file_paths else "manual.pdf",
                "kb_id": self._settings.qdrant_kb_id,
                "generation": self._settings.qdrant_generation,
            },
        )
        statuses[doc_id] = {
            "status": "processed",
            "chunks_count": len(parts),
            "chunks_list": chunk_ids,
        }
        status_path.write_text(json.dumps(statuses), encoding="utf-8")


# ---------------------------------------------------------------------------
# 1. IndexService pre-activation guard (strict MinerU, missing provenance, hash conflict)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_index_service_blocks_strict_mineru_and_missing_provenance_before_workspace_touch(
    tmp_path: Path, monkeypatch
) -> None:
    from g1_test_support import stub_lifecycle_policy

    stub_lifecycle_policy(monkeypatch)
    monkeypatch.setenv("KB_DATA_ROOT", str(tmp_path / "kb_root"))
    db_path = tmp_path / "idx.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_path.as_posix()}")
    reset_for_testing()
    await init_db()
    factory = get_session_factory()

    kb_id = "a" * 32
    doc_id = "d" * 32
    g0_id = "c" * 32
    old_ws = tmp_path / "kb_root" / kb_id / "nano" / "workspace"
    old_ws.mkdir(parents=True, exist_ok=True)
    sentinel = old_ws / "sentinel.txt"
    sentinel.write_text("do-not-overwrite-me", encoding="utf-8")
    sentinel_sha = hashlib.sha256(sentinel.read_bytes()).hexdigest()

    async with factory() as session:
        kb = KnowledgeBase(
            id=kb_id,
            name="idx-guard",
            status=KBStatus.ready,
            workspace_path=str(old_ws),
            upload_path=str(tmp_path / "up"),
            parsed_path=str(tmp_path / "p"),
            vector_backend="nano",
            active_vector_generation_id=g0_id,
        )
        g0 = VectorIndexGeneration(
            id=g0_id,
            knowledge_base_id=kb_id,
            backend="nano",
            generation="n-old",
            status=VectorIndexGenerationStatus.active,
            workspace_path=str(old_ws),
            document_manifest_hash="1" * 64,
            child_chunks_manifest_hash="2" * 64,
            embedding_config_hash="3" * 64,
            chunking_config_hash="4" * 64,
        )
        doc = Document(
            id=doc_id,
            knowledge_base_id=kb_id,
            original_file_name="manual.pdf",
            stored_file_name="manual.pdf",
            file_path=str(tmp_path / "manual.pdf"),
            file_hash="h" * 64,
            status=DocumentStatus.parsed,
            is_active=True,
        )
        session.add_all([kb, g0, doc])
        await session.commit()

        # Write non-PyMuPDF child chunks WITHOUT parse_provenance.json (deleted marker bypass attempt)
        parsed_dir = kb_parsed_documents_dir(kb_id) / doc_id / "current"
        parsed_dir.mkdir(parents=True, exist_ok=True)
        _, children = build_parent_child_chunks(
            [ParsedBlock(block_id="b1", block_type=BlockType.paragraph, text="测试。", page_number=1, parser="mineru_online")],
            "manual.pdf",
            parser="mineru_online",
            parser_version="mineru-v4-structured",
        )
        (parsed_dir / "child_chunks.jsonl").write_text(
            json.dumps(children[0].to_dict(), ensure_ascii=False, default=str) + "\n",
            encoding="utf-8",
        )

        # Guard rejects missing provenance on non-PyMuPDF artifacts
        with pytest.raises(AppError) as err1:
            await IndexService(session).index_knowledge_base(kb_id, "t1", target_backend="nano")  # type: ignore[arg-type]
        assert err1.value.status_code == 409
        assert "PROVENANCE_MISSING" in err1.value.message

        # Also reject explicit strict MinerU provenance file
        child_sha = hashlib.sha256(
            json.dumps(children[0].to_dict(), ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()
        (parsed_dir / "parse_provenance.json").write_text(
            json.dumps(
                {
                    "provenance_schema_version": 1,
                    "document_id": doc_id,
                    "source_pdf_sha256": doc.file_hash,
                    "parser_used": "mineru_online",
                    "strict_parser_policy": "mineru_only",
                    "child_chunk_count": 1,
                    "child_chunks_sha256": child_sha,
                }
            ),
            encoding="utf-8",
        )
        with pytest.raises(AppError) as err2:
            await IndexService(session).index_knowledge_base(kb_id, "t2", target_backend="nano")  # type: ignore[arg-type]
        assert err2.value.status_code == 409
        assert "STRICT_CANDIDATE_REQUIRES_UPDATE_JOB" in err2.value.message

        # Assert active pointer, workspace sentinel & generation status untouched, no shadow dirs
        kb_after = await session.get(KnowledgeBase, kb_id)
        g0_after = await session.get(VectorIndexGeneration, g0_id)
        assert kb_after.active_vector_generation_id == g0_id
        assert g0_after.status == VectorIndexGenerationStatus.active
        assert hashlib.sha256(sentinel.read_bytes()).hexdigest() == sentinel_sha
        assert list((old_ws.parent).glob("shadow-*")) == []

    reset_for_testing()


# ---------------------------------------------------------------------------
# 2. UpdateJob three-state input_snapshot, active reparse isolation & metadata sync on promote/rollback
# ---------------------------------------------------------------------------


def test_update_job_snapshot_three_states_and_mismatch_rejection(tmp_path: Path) -> None:
    settings = Settings(api_key="k", working_dir=tmp_path)
    kb = KnowledgeBase(id="k" * 32, name="kb", workspace_path="", upload_path="", parsed_path="")

    # State 1: None (legacy handler_impls:390 path)
    r_none = resolve_job_config_snapshot(
        UpdateJob(knowledge_base_id=kb.id, operation=UpdateOperation.reindex, checkpoint=None),
        settings,
        kb,
    )
    assert r_none.input_schema_mode == "none"
    assert r_none.strategy_config_snapshot is None

    # State 2: v1
    r_v1 = resolve_job_config_snapshot(
        UpdateJob(
            knowledge_base_id=kb.id,
            operation=UpdateOperation.add,
            checkpoint={"input_snapshot": {"schema_version": 1, "operation": "add"}},
        ),
        settings,
        kb,
    )
    assert r_v1.input_schema_mode == "v1"
    assert r_v1.strategy_config_snapshot is None

    # State 3: v2 consistent vs mismatched derived DB column
    snap = build_candidate_config_snapshot(settings, kb)
    bad_job = UpdateJob(
        knowledge_base_id=kb.id,
        operation=UpdateOperation.add,
        checkpoint={"input_snapshot": {"schema_version": 2, "operation": "add", "strategy_config_snapshot": snap}},
        declared_strategy_hash="0" * 64,
    )
    with pytest.raises(ValueError, match="disagrees"):
        resolve_job_config_snapshot(bad_job, settings, kb)


# ---------------------------------------------------------------------------
# 3. End-to-end frozen config consumption, model fallback drift, dual hashes, cache isolation,
#    archived/ready rollback guard & archived republish
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_frozen_config_lifecycle_drift_guard_hashes_rollback_and_republish(
    tmp_path: Path, monkeypatch
) -> None:
    from g1_test_support import stub_lifecycle_policy

    stub_lifecycle_policy(monkeypatch)
    monkeypatch.setenv("KB_DATA_ROOT", str(tmp_path / "kb_root"))
    db_path = tmp_path / "life.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_path.as_posix()}")
    reset_for_testing()
    await init_db()
    factory = get_session_factory()
    qdrant = _FakeQdrant()

    def make_mineru_factory(zip_payload: bytes, *, should_fail: bool = False):
        def _factory(cfg: MinerUClientConfig) -> MinerUClient:
            def handler(req: httpx.Request) -> httpx.Response:
                if should_fail:
                    return httpx.Response(500)
                if req.url.path == "/api/v4/file-urls/batch":
                    return httpx.Response(200, json={"data": {"batch_id": "b1", "file_urls": ["https://up.test/u.pdf"]}})
                if req.method == "PUT":
                    return httpx.Response(200)
                if "/api/v4/extract-results/batch/" in req.url.path:
                    return httpx.Response(200, json={"data": {"extract_result": [{"state": "done", "full_zip_url": "https://cdn.test/a.zip"}]}})
                return httpx.Response(200, content=zip_payload)

            tr = httpx.MockTransport(handler)
            return MinerUClient(cfg, transport=tr, cdn_transport=tr)

        return _factory

    # Recording runtime to assert exact active vs candidate_validation isolation and frozen query settings
    created_runtimes: list[dict] = []

    class _RecordingRuntime:
        def __init__(self, runtime_settings: Settings) -> None:
            self.settings = runtime_settings
            self.initialized = False
            self.closed = False
            self.registry = None
            created_runtimes.append({"settings": runtime_settings, "obj": self})

        def bind_chunk_registry(self, registry) -> None:
            self.registry = registry

        async def initialize(self) -> None:
            self.initialized = True

        async def close(self) -> None:
            self.initialized = False
            self.closed = True

        async def query(self, question: str, *, mode: str, **_kw):
            return QueryResult(
                answer=f"model={self.settings.llm_model}|fallback={self.settings.llm_fallback_models}|mode={mode}|cache={self.settings.enable_llm_cache}",
                citations=(),
                mode=mode,
            )

    runtime_mgr = KnowledgeBaseRuntimeManager(service_factory=_RecordingRuntime)

    async def _passing_runner(kb_id, gen):
        return {
            "results": passing_records(gen.id),
            "http_success_rate": 1.0,
            "trace_complete_rate": 1.0,
            "negative_unsupported_answer_rate": 0.0,
            "no_5xx": True,
            "fabricated_citation": 0,
            "secret_leak": 0,
            "old_document_references": 0,
            "citation_traceability": True,
            "golden_subset_regression": True,
            "add_specific": True,
            "replace_specific": True,
            "delete_specific": True,
        }

    # Base settings with M1 + fallback M2
    base_settings_a = Settings(
        api_key="k",
        working_dir=tmp_path / "wd",
        vector_backend="qdrant",
        qdrant_url="http://qdrant.invalid",
        llm_model="kimi-k2.6",
        llm_fallback_models=("qwen-plus",),
        model_fallback_enabled=True,
        phase10b_query_mode="mix",
        phase10b_top_k=12,
        phase10b_chunk_top_k=20,
        mineru_enabled=True,
        mineru_api_key="muc-secret-1",
        validation_artifact_dir=tmp_path / "val_artifacts",
    )

    # Confirm default QA_LOCKED invariant remains untouched
    assert ProductionQASettings().parser_pipeline == "pymupdf_standard_adapter"

    async with factory() as session:
        kb_id = "b" * 32
        kb = KnowledgeBase(
            id=kb_id,
            name="cfg-kb",
            status=KBStatus.ready,
            workspace_path=str(tmp_path / "kb_ws"),
            upload_path=str(tmp_path / "kb_up"),
            parsed_path=str(tmp_path / "kb_p"),
            vector_backend="qdrant",
        )
        session.add(kb)
        await session.commit()

        # Enqueue G1 (PyMuPDF + config A) with execute=False, simulate env drift before worker runs!
        svc_enqueue = IncrementalUpdateService(
            session,
            settings=base_settings_a,
            runtime_manager=runtime_mgr,
            qdrant_client_factory=lambda: qdrant,
            lightrag_service_factory=lambda s: _FakeLightRAG(qdrant, s),
        )
        enqueued = await svc_enqueue.add_document(
            kb.id,
            original_file_name="manual1.pdf",
            content=_pdf_bytes("P01 PyMuPDF base text."),
            candidate_config={
                "parse": {
                    "parser_pipeline": "pymupdf_v1",
                    "strict_parser_policy": "allow_fallback",
                    "strict_parser_scope": "all_documents",
                }
            },
            execute=False,
        )
        job1_id = enqueued["job_id"]
        doc1_id = enqueued["document_id"]

        # Simulate process env drift to M3 + M4 AFTER enqueue!
        drifted_settings = Settings(
            api_key="k",
            working_dir=tmp_path / "wd",
            vector_backend="qdrant",
            qdrant_url="http://qdrant.invalid",
            llm_model="qwen3.6-plus",
            llm_fallback_models=("qwen3.6-flash",),
            model_fallback_enabled=False,
            phase10b_query_mode="local",
            phase10b_top_k=5,
            phase10b_chunk_top_k=6,
            mineru_enabled=True,
            mineru_api_key="muc-secret-1",
            validation_artifact_dir=tmp_path / "val_artifacts",
        )
        svc_drifted = IncrementalUpdateService(
            session,
            settings=drifted_settings,
            runtime_manager=runtime_mgr,
            qdrant_client_factory=lambda: qdrant,
            lightrag_service_factory=lambda s: _FakeLightRAG(qdrant, s),
        )
        build1 = await svc_drifted.execute_job(kb.id, job1_id)
        g1_id = build1["candidate_generation_id"]

        # Validate & Promote G1 even with drifted process settings -> succeeds & records frozen llm_model!
        val1 = await svc_drifted.validate_generation(kb.id, g1_id, golden_runner=_passing_runner)
        assert val1["passed"] is True
        await svc_drifted.promote_generation(kb.id, g1_id)

        # Formal query on active G1 uses frozen M1+M2 & mix, ignoring drifted env!
        res_q1 = await QueryApplicationService(
            session, base_settings=drifted_settings, runtime_manager=runtime_mgr
        ).query_active(kb.id, "test q1")
        assert "model=kimi-k2.6|fallback=('qwen-plus',)|mode=mix|cache=True" in res_q1.result.answer
        active_rt_before = [r for r in created_runtimes if r["settings"].enable_llm_cache is True][-1]["obj"]
        assert active_rt_before.closed is False

        # Active doc reparse failure leaves Document indexed/PyMuPDF & cleans staging
        from industrial_rag.services.mineru_parse_core import ParsePipelineError

        svc_mineru_fail = IncrementalUpdateService(
            session,
            settings=base_settings_a,
            runtime_manager=runtime_mgr,
            qdrant_client_factory=lambda: qdrant,
            lightrag_service_factory=lambda s: _FakeLightRAG(qdrant, s),
            mineru_client_factory=make_mineru_factory(b"", should_fail=True),
        )
        with pytest.raises(ParsePipelineError):
            await svc_mineru_fail.reparse_document(
                kb.id,
                doc1_id,
                candidate_config={
                    "parse": {
                        "parser_pipeline": "mineru_structured_v1",
                        "strict_parser_policy": "mineru_only",
                        "strict_parser_scope": "all_documents",
                    }
                },
            )
        doc_after_fail = await session.get(Document, doc1_id)
        assert doc_after_fail.status == DocumentStatus.indexed
        assert doc_after_fail.parser_name == "PyMuPDF"
        assert not (kb_parsed_attempt_staging_dir(kb.id, doc1_id, 1, doc1_id)).exists()

        # Succeeding MinerU reparse -> candidate G2
        svc_mineru_ok = IncrementalUpdateService(
            session,
            settings=base_settings_a,
            runtime_manager=runtime_mgr,
            qdrant_client_factory=lambda: qdrant,
            lightrag_service_factory=lambda s: _FakeLightRAG(qdrant, s),
            mineru_client_factory=make_mineru_factory(_make_mineru_zip("MinerU第1页精确正文。")),
        )
        build2 = await svc_mineru_ok.reparse_document(
            kb.id,
            doc1_id,
            candidate_config={
                "parse": {
                    "parser_pipeline": "mineru_structured_v1",
                    "strict_parser_policy": "mineru_only",
                    "strict_parser_scope": "all_documents",
                }
            },
        )
        g2_id = build2["candidate_generation_id"]

        # While G2 is building/ready before Promote, active doc D1 STILL shows PyMuPDF
        doc_before_promote = await session.get(Document, doc1_id)
        assert doc_before_promote.parser_name == "PyMuPDF"
        assert doc_before_promote.status == DocumentStatus.indexed

        # Validate G2 (with disable_llm_cache=True) MUST NOT evict active_rt_before!
        val2 = await svc_mineru_ok.validate_generation(kb.id, g2_id, golden_runner=_passing_runner)
        assert val2["passed"] is True, {k: v for k, v in val2["gates"].items() if not v.get("passed")}
        q_val = await QueryApplicationService(
            session, base_settings=base_settings_a, runtime_manager=runtime_mgr
        ).query_generation(kb.id, g2_id, "validate candidate", disable_llm_cache=True)
        assert "cache=False" in q_val.result.answer
        assert active_rt_before.closed is False

        # Test #1 CRITICAL REJECT ASSERTION: unpromoted `ready` candidate with expired validation MUST fail rollback!
        # Expire G2's ValidationRun TTL and try rollback_generation(G2) -> must return 409, G1 stays active!
        run_repo = ValidationRunRepository(session)
        g2_run = await run_repo.latest_passed_any_age(g2_id)
        assert g2_run is not None
        g2_run.expires_at = datetime.now(UTC) - timedelta(hours=1)
        await session.commit()
        with pytest.raises(AppError) as ready_rb_err:
            await svc_mineru_ok.rollback_generation(kb_id, g2_id)
        assert ready_rb_err.value.status_code == 409
        kb_still_g1 = await session.get(KnowledgeBase, kb_id)
        assert kb_still_g1.active_vector_generation_id == g1_id

        # Re-validate G2 freshly and Promote G2 -> G1 becomes archived, doc1 updated to mineru_online
        val2_re = await svc_mineru_ok.validate_generation(kb_id, g2_id, golden_runner=_passing_runner)
        assert val2_re["passed"] is True
        await svc_mineru_ok.promote_generation(kb_id, g2_id)
        doc_after_promote = await session.get(Document, doc1_id)
        assert doc_after_promote.parser_name == "mineru_online"

        # Archived G1 cannot be directly validated or promoted
        with pytest.raises(AppError) as arch_val_err:
            await svc_mineru_ok.validate_generation(kb_id, g1_id, golden_runner=_passing_runner)
        assert arch_val_err.value.status_code == 409
        with pytest.raises(AppError) as arch_pro_err:
            await svc_mineru_ok.promote_generation(kb_id, g1_id)
        assert arch_pro_err.value.status_code == 409

        # Expire G1's ValidationRun TTL -> emergency rollback to archived G1 succeeds with expired flag,
        # and restores Document metadata back to PyMuPDF!
        g1_run = await run_repo.latest_passed_any_age(g1_id)
        assert g1_run is not None
        g1_run.expires_at = datetime.now(UTC) - timedelta(hours=2)
        await session.commit()

        rb_res = await svc_mineru_ok.rollback_generation(kb_id, g1_id)
        assert rb_res["status"] == "rolled_back"
        assert rb_res["validation_evidence_expired"] is True
        doc_after_rb = await session.get(Document, doc1_id)
        assert doc_after_rb.parser_name == "PyMuPDF"

        # Forward republish from archived G2 via new UpdateJob(source_generation_id=g2_id) -> preserves manifest hash & requires fresh Validate -> Promote
        repub_build = await svc_mineru_ok.reindex_kb(kb_id, source_generation_id=g2_id)
        g3_id = repub_build["candidate_generation_id"]
        g2_obj = await session.get(VectorIndexGeneration, g2_id)
        g3_obj = await session.get(VectorIndexGeneration, g3_id)
        assert g3_obj.child_chunks_manifest_hash == g2_obj.child_chunks_manifest_hash
        with pytest.raises(AppError) as need_val_err:
            await svc_mineru_ok.promote_generation(kb_id, g3_id)
        assert need_val_err.value.status_code == 409
        val3 = await svc_mineru_ok.validate_generation(kb_id, g3_id, golden_runner=_passing_runner)
        assert val3["passed"] is True
        await svc_mineru_ok.promote_generation(kb_id, g3_id)
        assert (await session.get(KnowledgeBase, kb_id)).active_vector_generation_id == g3_id

    await runtime_mgr.close_all()
    reset_for_testing()


@pytest.mark.asyncio
async def test_legacy_v2_unknown_provenance_config_integrity_and_dual_hashes(tmp_path: Path) -> None:
    # 1) Legacy v2 snapshot without provenance_schema_version: readable, untouched on disk, parser_used="unknown"
    legacy_ws = tmp_path / "legacy_v2"
    doc_stub = type("D", (), {"id": "doc-legacy", "version": 1, "file_hash": "lh1", "original_file_name": "old.pdf"})()
    _, legacy_children = build_parent_child_chunks(
        [ParsedBlock(block_id="b1", block_type=BlockType.paragraph, text="历史内容。", page_number=1)],
        "old.pdf",
    )
    freeze_generation_child_chunks(
        legacy_ws,
        generation_id="g-leg",
        document_children=[(doc_stub, c) for c in legacy_children],
    )
    from industrial_rag.services.generation_artifacts import generation_artifact_evidence

    mf_path = legacy_ws / "retrieval" / "chunk_manifest.json"
    before_bytes = mf_path.read_bytes()
    evidence_leg = generation_artifact_evidence(legacy_ws)
    manifest = evidence_leg.manifest
    prov = extract_manifest_document_provenance(manifest, evidence_leg.records)
    assert prov[0]["parser_used"] == "unknown"
    assert prov[0]["provenance_verified"] is False
    assert prov[0]["legacy_parser_label"] == "PyMuPDF"
    assert mf_path.read_bytes() == before_bytes  # frozen bytes never rewritten

    # Legacy generation config never authenticates via QA_LOCKED matching
    leg_gen = VectorIndexGeneration(
        id="c" * 32,
        knowledge_base_id="a" * 32,
        backend="qdrant",
        generation="g-leg",
        status=VectorIndexGenerationStatus.active,
        workspace_path=str(legacy_ws),
        document_manifest_hash="1" * 64,
        child_chunks_manifest_hash=manifest.child_manifest_hash,
        embedding_config_hash="2" * 64,
        chunking_config_hash="3" * 64,
    )
    resolved_leg = resolve_generation_config(leg_gen, manifest)
    assert resolved_leg.config_authenticated is False
    assert resolved_leg.provenance_mode == "legacy"

    # 2) New generation missing one side (DB present, manifest missing) refuses downgrade to legacy!
    settings = Settings(api_key="k", working_dir=tmp_path)
    kb = KnowledgeBase(id="a" * 32, name="kb", workspace_path="", upload_path="", parsed_path="")
    cfg_snap = build_candidate_config_snapshot(settings, kb)
    from industrial_rag.services.generation_config import declared_strategy_hash

    new_gen = VectorIndexGeneration(
        id="d" * 32,
        knowledge_base_id="a" * 32,
        backend="qdrant",
        generation="g-leg",
        status=VectorIndexGenerationStatus.active,
        workspace_path=str(legacy_ws),
        document_manifest_hash="1" * 64,
        child_chunks_manifest_hash=manifest.child_manifest_hash,
        embedding_config_hash="2" * 64,
        chunking_config_hash="3" * 64,
        strategy_config_snapshot=cfg_snap,
        declared_strategy_hash=declared_strategy_hash(cfg_snap),
    )
    with pytest.raises(GenerationConfigIntegrityError):
        resolve_generation_config(new_gen, manifest)

    # 3) Declared strategy hash stable while actual_provenance_hash changes upon PyMuPDF fallback
    ws_mineru = tmp_path / "ws_mineru"
    ws_fallback = tmp_path / "ws_fallback"
    mf_mineru = freeze_generation_child_chunks(
        ws_mineru,
        generation_id="g-min",
        document_children=[(doc_stub, c) for c in legacy_children],
        document_provenance={"doc-legacy": {"parser_used": "mineru_online", "fallback_occurred": False, "provenance_verified": True}},
        config_snapshot=cfg_snap,
        declared_strategy_hash=declared_strategy_hash(cfg_snap),
    )
    mf_fallback = freeze_generation_child_chunks(
        ws_fallback,
        generation_id="g-fb",
        document_children=[(doc_stub, c) for c in legacy_children],
        document_provenance={"doc-legacy": {"parser_used": "PyMuPDF", "fallback_occurred": True, "fallback_reason": "MINERU_TASK_DEADLINE_EXCEEDED", "provenance_verified": True}},
        config_snapshot=cfg_snap,
        declared_strategy_hash=declared_strategy_hash(cfg_snap),
    )
    assert mf_mineru.declared_strategy_hash == mf_fallback.declared_strategy_hash
    assert mf_mineru.actual_provenance_hash != mf_fallback.actual_provenance_hash

    # Verify schema-v1 legacy workspace still requires explicit migration (no silent upgrade)
    v1_ws = tmp_path / "v1_ws"
    (v1_ws / "retrieval").mkdir(parents=True, exist_ok=True)
    (v1_ws / "retrieval" / "chunk_manifest.json").write_text(
        json.dumps({"generation_id": "g-v1", "schema_version": 1, "count": 0, "child_manifest_hash": "0" * 64, "documents": [], "created_at": "2026-01-01T00:00:00Z"}),
        encoding="utf-8",
    )
    with pytest.raises(GenerationArtifactError, match="explicit lexical artifact migration"):
        load_generation_manifest(v1_ws)

    # Strict all_documents Promote gate rejects mixed/legacy-inherited generation where inherited doc is unverified
    from industrial_rag.services.validation_gate_service import ValidationGateService

    strict_cfg = build_candidate_config_snapshot(
        settings,
        kb,
        candidate_override={
            "parse": {
                "parser_pipeline": "mineru_structured_v1",
                "strict_parser_policy": "mineru_only",
                "strict_parser_scope": "all_documents",
            }
        },
    )
    mixed_ws = tmp_path / "mixed_strict_ws"
    doc_new_stub = type("D", (), {"id": "doc-new", "version": 1, "file_hash": "nh1", "original_file_name": "new.pdf"})()
    _, new_children = build_parent_child_chunks(
        [ParsedBlock(block_id="b2", block_type=BlockType.paragraph, text="新文档内容。", page_number=1, parser="mineru_online")],
        "new.pdf",
        parser="mineru_online",
        parser_version="mineru-v4-structured",
    )
    mixed_mf = freeze_generation_child_chunks(
        mixed_ws,
        generation_id="g-mix",
        document_children=[
            (doc_stub, legacy_children[0]),
            (doc_new_stub, new_children[0]),
        ],
        document_provenance={
            "doc-legacy": {"parser_used": "unknown", "provenance_verified": False},
            "doc-new": {"parser_used": "mineru_online", "fallback_occurred": False, "provenance_verified": True},
        },
        config_snapshot=strict_cfg,
        declared_strategy_hash=declared_strategy_hash(strict_cfg),
    )
    db_mix_path = tmp_path / "mix_gate.db"
    mix_engine = create_async_engine(f"sqlite+aiosqlite:///{db_mix_path.as_posix()}")
    async with mix_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    mix_factory = async_sessionmaker(mix_engine, expire_on_commit=False)
    fq = _FakeQdrant()
    async with mix_factory() as msession:
        from industrial_rag.services import validation_policy
        from industrial_rag.services.golden_set_policy import RUNNER_VERSION, load_canonical_policy
        from industrial_rag.services.validation_policy import REQUIRED_GATES

        mkb_id, mgen_id = "e" * 32, "f" * 32
        msession.add(
            KnowledgeBase(
                id=mkb_id,
                name="mix",
                workspace_path=str(mixed_ws),
                upload_path=str(tmp_path / "mup"),
                parsed_path=str(tmp_path / "mp"),
                vector_backend="qdrant",
            )
        )
        mgen = VectorIndexGeneration(
            id=mgen_id,
            knowledge_base_id=mkb_id,
            backend="qdrant",
            generation="g-mix",
            status=VectorIndexGenerationStatus.ready,
            workspace_path=str(mixed_ws),
            collections={"chunks": "chunks-gmix"},
            document_manifest_hash="1" * 64,
            child_chunks_manifest_hash=mixed_mf.child_manifest_hash,
            embedding_config_hash="2" * 64,
            chunking_config_hash="3" * 64,
            strategy_config_snapshot=strict_cfg,
            declared_strategy_hash=declared_strategy_hash(strict_cfg),
        )
        msession.add(mgen)
        await msession.flush()
        fq.collections["chunks-gmix"] = {}
        from g1_test_support import stub_lifecycle_policy

        mp = pytest.MonkeyPatch()
        stub_lifecycle_policy(mp)
        try:
            pol = load_canonical_policy()
            res_pol = await validation_policy.resolve_validation_policy(msession, mkb_id, mgen)
            mgen.accepted_policy_snapshot = res_pol.snapshot
            art = tmp_path / "mix_run.jsonl"
            summary = {
                "passed": True,
                "outcome": "PASSED",
                "policy_snapshot": res_pol.snapshot,
                "gates": {name: {"status": "PASS", "passed": True} for name in REQUIRED_GATES},
            }
            from industrial_rag.services.canonical_validation_runner import (
                write_validation_artifact,
            )

            write_validation_artifact(art, [{"schema": "g1-validation-v1", "summary": summary}, *passing_records(mgen_id)])
            run = await ValidationRunRepository(msession).create(
                knowledge_base_id=mkb_id,
                generation_id=mgen_id,
                golden_set_version=pol.version,
                golden_set_sha256=pol.source_sha256,
                runner_version=RUNNER_VERSION,
                policy_snapshot=res_pol.snapshot,
                validation_policy_fingerprint=res_pol.fingerprint,
                effective_questions_sha256=res_pol.snapshot["effective_questions_sha256"],
                app_git_commit="abc",
                configured_model=settings.llm_model,
                strategy_fingerprint=declared_strategy_hash(strict_cfg),
                generation_manifest_hash="1" * 64,
                qdrant_content_fingerprint="1" * 64,
                document_registry_fingerprint="1" * 64,
                generation_content_epoch=0,
                actor="test",
                expires_at=datetime.now(UTC) + timedelta(minutes=10),
            )
            await ValidationRunRepository(msession).finalize(
                run.id,
                passed=True,
                metrics={},
                artifact_path=str(art),
                artifact_sha256=hashlib.sha256(art.read_bytes()).hexdigest(),
                finished_at=datetime.now(UTC),
            )
            await msession.commit()
            with pytest.raises(AppError) as mix_err:
                await ValidationGateService(
                    msession,
                    settings=Settings(api_key="k", working_dir=tmp_path, vector_backend="qdrant", qdrant_url="http://qdrant.invalid"),
                    qdrant_client_factory=lambda: fq,
                ).require_eligible(mkb_id, mgen)
            assert mix_err.value.status_code == 409
            assert "parser_provenance_mismatch" in mix_err.value.message
            assert "doc-legacy" in mix_err.value.message
        finally:
            mp.undo()
    await mix_engine.dispose()


# ---------------------------------------------------------------------------
# 4. P1 #2: Zero drift for fallback policy & embedding dims/model on build/query
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_frozen_fallback_and_embedding_config_do_not_drift_during_build(
    tmp_path: Path, monkeypatch
) -> None:
    from industrial_rag.services.mineru_parse_core import ParsePipelineError

    monkeypatch.setenv("KB_DATA_ROOT", str(tmp_path / "kb_root"))
    db_path = tmp_path / "drift_build.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_path.as_posix()}")
    reset_for_testing()
    await init_db()
    factory = get_session_factory()
    qdrant = _FakeQdrant()

    created_collection_dims: list[tuple[str, int]] = []
    ingest_settings_seen: list[Settings] = []

    class _TrackingQdrant(_FakeQdrant):
        async def create_collection(self, collection_name: str, **kw) -> None:
            vectors_cfg = kw.get("vectors_config")
            if vectors_cfg is not None and hasattr(vectors_cfg, "size"):
                created_collection_dims.append((collection_name, int(vectors_cfg.size)))
            await super().create_collection(collection_name, **kw)

    class _TrackingLightRAG(_FakeLightRAG):
        def __init__(self, qd: _FakeQdrant, st: Settings) -> None:
            super().__init__(qd, st)
            ingest_settings_seen.append(st)

    tracking_qdrant = _TrackingQdrant()

    def failing_mineru_factory(cfg: MinerUClientConfig) -> MinerUClient:
        tr = httpx.MockTransport(lambda _req: httpx.Response(500))
        return MinerUClient(cfg, transport=tr, cdn_transport=tr)

    async with factory() as session:
        kb_id = "1" * 32
        kb = KnowledgeBase(
            id=kb_id,
            name="drift-kb",
            status=KBStatus.ready,
            workspace_path=str(tmp_path / "ws"),
            upload_path=str(tmp_path / "up"),
            parsed_path=str(tmp_path / "p"),
            vector_backend="qdrant",
            embedding_model="text-embedding-v4",
            embedding_dimension=1024,
        )
        session.add(kb)
        await session.commit()

        # Enqueue with strict fallback=False (omitting explicit strict_parser_policy so snapshot freezes mineru_fallback_to_pymupdf=False)
        enqueue_strict_settings = Settings(
            api_key="k",
            working_dir=tmp_path / "wd1",
            vector_backend="qdrant",
            qdrant_url="http://qdrant.invalid",
            embedding_model="text-embedding-v4",
            embedding_dim=1024,
            chunk_token_size=1200,
            llm_model="kimi-k2.6",
            mineru_enabled=True,
            mineru_api_key="muc-strict",
            mineru_fallback_to_pymupdf=False,
        )
        enq_strict = await IncrementalUpdateService(
            session,
            settings=enqueue_strict_settings,
            qdrant_client_factory=lambda: tracking_qdrant,
            lightrag_service_factory=lambda s: _TrackingLightRAG(tracking_qdrant, s),
            mineru_client_factory=failing_mineru_factory,
        ).add_document(
            kb_id,
            original_file_name="strict_doc.pdf",
            content=_pdf_bytes("Strict candidate text."),
            candidate_config={"parse": {"parser_pipeline": "mineru_structured_v1"}},
            execute=False,
        )
        job_strict = await session.get(UpdateJob, enq_strict["job_id"])
        assert job_strict.strategy_config_snapshot["parse"]["strict_parser_policy"] == "mineru_only"

        # Now flip process mineru_fallback_to_pymupdf=True AND mutate embedding_dim=2048 -> must STILL fail closed without PyMuPDF fallback!
        drifted_worker_settings = Settings(
            api_key="k",
            working_dir=tmp_path / "wd_drift",
            vector_backend="qdrant",
            qdrant_url="http://qdrant.invalid",
            embedding_model="drifted-emb-env",
            embedding_dim=2048,
            chunk_token_size=4096,
            llm_model="drifted-llm-env",
            mineru_enabled=True,
            mineru_api_key="muc-strict",
            mineru_fallback_to_pymupdf=True,
        )
        with pytest.raises(ParsePipelineError):
            await IncrementalUpdateService(
                session,
                settings=drifted_worker_settings,
                qdrant_client_factory=lambda: tracking_qdrant,
                lightrag_service_factory=lambda s: _TrackingLightRAG(tracking_qdrant, s),
                mineru_client_factory=failing_mineru_factory,
            ).execute_job(kb_id, enq_strict["job_id"])

        # Clear failed doc/job and test the reverse direction: enqueued allow_fallback=True + 1024-dim frozen
        # while drifted worker sets mineru_fallback_to_pymupdf=False AND mutates DB KB embedding_model/dim + process env!
        enq_allow = await IncrementalUpdateService(
            session,
            settings=enqueue_strict_settings,
            qdrant_client_factory=lambda: tracking_qdrant,
            lightrag_service_factory=lambda s: _TrackingLightRAG(tracking_qdrant, s),
            mineru_client_factory=failing_mineru_factory,
        ).add_document(
            kb_id,
            original_file_name="fallback_doc.pdf",
            content=_pdf_bytes("Fallback candidate frozen embedding test."),
            candidate_config={
                "parse": {
                    "parser_pipeline": "mineru_structured_v1",
                    "strict_parser_policy": "allow_fallback",
                }
            },
            execute=False,
        )
        # Mutate BOTH DB KB embedding columns and worker process mineru_fallback_to_pymupdf=False & embedding_dim=2048
        kb_row = await session.get(KnowledgeBase, kb_id)
        kb_row.embedding_model = "mutated-kb-emb"
        kb_row.embedding_dimension = 2048
        await session.commit()

        worker_no_fallback_drifted = Settings(
            api_key="k",
            working_dir=tmp_path / "wd_drift2",
            vector_backend="qdrant",
            qdrant_url="http://qdrant.invalid",
            embedding_model="mutated-proc-emb",
            embedding_dim=2048,
            chunk_token_size=999,
            llm_model="mutated-proc-llm",
            mineru_enabled=True,
            mineru_api_key="muc-strict",
            mineru_fallback_to_pymupdf=False,
        )
        created_collection_dims.clear()
        ingest_settings_seen.clear()
        built = await IncrementalUpdateService(
            session,
            settings=worker_no_fallback_drifted,
            qdrant_client_factory=lambda: tracking_qdrant,
            lightrag_service_factory=lambda s: _TrackingLightRAG(tracking_qdrant, s),
            mineru_client_factory=failing_mineru_factory,
        ).execute_job(kb_id, enq_allow["job_id"])
        assert built["status"] == "candidate_built"
        # Collections created with frozen 1024 dim, NOT drifted 2048!
        assert created_collection_dims and all(dim == 1024 for _name, dim in created_collection_dims)
        # Vector ingest used frozen embedding/chunk/llm settings from snapshot!
        assert len(ingest_settings_seen) == 1
        assert ingest_settings_seen[0].embedding_model == "text-embedding-v4"
        assert ingest_settings_seen[0].embedding_dim == 1024
        assert ingest_settings_seen[0].chunk_token_size == 1200
        assert ingest_settings_seen[0].llm_model == "kimi-k2.6"

    _ = qdrant
    reset_for_testing()


# ---------------------------------------------------------------------------
# 5. P1 #3 & #5: Real management HTTP routes (/reparse, /republish, /rollback)
#    plus strict rollback evidence binding & Qdrant content fingerprint check
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_management_routes_reparse_republish_and_rollback_evidence_gates(
    tmp_path: Path, monkeypatch
) -> None:
    from industrial_rag.api import create_app
    from industrial_rag.db.models import LifecycleTask
    from industrial_rag.repositories.document_repository import DocumentRepository
    from industrial_rag.repositories.knowledge_base_repository import KnowledgeBaseRepository
    from industrial_rag.repositories.task_repository import TaskRepository
    from industrial_rag.services import canonical_validation_runner as cvr_mod
    from industrial_rag.services import incremental_update_service as ius_mod
    from industrial_rag.services.handler_impls import handle_reparse
    from industrial_rag.services.task_context import TaskExecutionContext

    from g1_test_support import stub_lifecycle_policy

    stub_lifecycle_policy(monkeypatch)
    monkeypatch.setenv("KB_DATA_ROOT", str(tmp_path / "kb_root"))
    db_path = tmp_path / "mgmt.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_path.as_posix()}")
    admin_key = "mgmt-admin-token-0123456789abcdef"
    service_key = "mgmt-service-token-0123456789abcd"
    monkeypatch.setenv("DASHSCOPE_API_KEY", "offline-key")
    monkeypatch.setenv("ADMIN_API_KEY", admin_key)
    monkeypatch.setenv("SERVICE_API_KEY", service_key)
    monkeypatch.setenv("VECTOR_BACKEND", "qdrant")
    monkeypatch.setenv("QDRANT_URL", "http://qdrant.invalid")
    monkeypatch.setenv("MINERU_ENABLED", "true")
    monkeypatch.setenv("MINERU_API_KEY", "muc-route-secret")
    monkeypatch.setenv("VALIDATION_ARTIFACT_DIR", str(tmp_path / "val_artifacts"))
    reset_for_testing()
    await init_db()
    factory = get_session_factory()

    qdrant = _FakeQdrant()

    def make_mineru_ok(cfg: MinerUClientConfig) -> MinerUClient:
        zip_bytes = _make_mineru_zip("管理入口严格 MinerU 重解析第1页正文。")

        def handler(req: httpx.Request) -> httpx.Response:
            if req.url.path == "/api/v4/file-urls/batch":
                return httpx.Response(200, json={"data": {"batch_id": "b-rt", "file_urls": ["https://up.test/u.pdf"]}})
            if req.method == "PUT":
                return httpx.Response(200)
            if "/api/v4/extract-results/batch/" in req.url.path:
                return httpx.Response(200, json={"data": {"extract_result": [{"state": "done", "full_zip_url": "https://cdn.test/rt.zip"}]}})
            return httpx.Response(200, content=zip_bytes)

        tr = httpx.MockTransport(handler)
        return MinerUClient(cfg, transport=tr, cdn_transport=tr)

    orig_ius_init = ius_mod.IncrementalUpdateService.__init__

    def _patched_ius_init(self, session, *, settings=None, **kwargs):
        kwargs.setdefault("qdrant_client_factory", lambda: qdrant)
        kwargs.setdefault("lightrag_service_factory", lambda s: _FakeLightRAG(qdrant, s))
        kwargs.setdefault("mineru_client_factory", make_mineru_ok)
        orig_ius_init(self, session, settings=settings, **kwargs)

    monkeypatch.setattr(ius_mod.IncrementalUpdateService, "__init__", _patched_ius_init)

    async def _fake_runner_call(self, kb_id, gen):
        return {"results": passing_records(gen.id)}

    monkeypatch.setattr(cvr_mod.CanonicalValidationRunner, "__call__", _fake_runner_call)

    # Seed KB + G1 active PyMuPDF generation via service
    async with factory() as seed_session:
        kb_id = "2" * 32
        seed_session.add(
            KnowledgeBase(
                id=kb_id,
                name="mgmt-kb",
                status=KBStatus.ready,
                workspace_path=str(tmp_path / "ws"),
                upload_path=str(tmp_path / "up"),
                parsed_path=str(tmp_path / "p"),
                vector_backend="qdrant",
            )
        )
        await seed_session.commit()
        svc_seed = ius_mod.IncrementalUpdateService(seed_session)
        b1 = await svc_seed.add_document(
            kb_id,
            original_file_name="pump.pdf",
            content=_pdf_bytes("Initial PyMuPDF manual text."),
            candidate_config={"parse": {"parser_pipeline": "pymupdf_v1", "strict_parser_policy": "allow_fallback"}},
        )
        g1_id = b1["candidate_generation_id"]
        doc1_id = b1["document_id"]
        v1 = await svc_seed.validate_generation(kb_id, g1_id)
        assert v1["passed"] is True
        await svc_seed.promote_generation(kb_id, g1_id)

    app = create_app()
    admin_hdrs = {"Authorization": f"Bearer {admin_key}"}
    service_hdrs = {"Authorization": f"Bearer {service_key}"}

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client,
    ):
        # 1) P1 #3: Call real HTTP POST /documents/{doc1_id}/reparse with strict MinerU candidate_config
        reparse_resp = await client.post(
            f"/v1/knowledge-bases/{kb_id}/documents/{doc1_id}/reparse",
            json={
                "candidate_config": {
                    "parse": {
                        "parser_pipeline": "mineru_structured_v1",
                        "strict_parser_policy": "mineru_only",
                        "strict_parser_scope": "all_documents",
                    }
                }
            },
            headers=admin_hdrs,
        )
        assert reparse_resp.status_code == 202, reparse_resp.text
        task_id = reparse_resp.json()["task_id"]

        # Execute the queued LifecycleTask through handler_impls (verifying v2 snapshot propagation & UpdateJob build)
        async with factory() as worker_session:
            task = await worker_session.get(LifecycleTask, task_id)
            assert task is not None
            res = await handle_reparse(
                TaskExecutionContext(
                    task=task,
                    kb_repo=KnowledgeBaseRepository(worker_session),
                    doc_repo=DocumentRepository(worker_session),
                    task_repo=TaskRepository(worker_session),
                    settings=Settings.from_env(),
                )
            )
            assert res.success is True, res.error_message
            g2_id = str(res.result["candidate_generation_id"])
            reparse_job_id = str(res.result["update_job_id"])
            reparse_job = await worker_session.get(UpdateJob, reparse_job_id)
            assert reparse_job.strategy_config_snapshot["parse"]["strict_parser_policy"] == "mineru_only"
            assert (reparse_job.checkpoint or {}).get("input_snapshot", {}).get("schema_version") == 2

        # Validate & Promote G2 via real HTTP routes
        val_g2_resp = await client.post(
            f"/v1/knowledge-bases/{kb_id}/generations/{g2_id}/validate",
            headers=admin_hdrs,
        )
        assert val_g2_resp.status_code == 200 and val_g2_resp.json()["passed"] is True, val_g2_resp.text
        pro_g2_resp = await client.post(
            f"/v1/knowledge-bases/{kb_id}/generations/{g2_id}/promote",
            headers=admin_hdrs,
        )
        assert pro_g2_resp.status_code == 200, pro_g2_resp.text

        # Now G1 is archived with activated_at != None and a passed ValidationRun.
        # P1 #5 Assertion A: Mutating Qdrant points of archived G1 MUST make rollback fail with 409!
        async with factory() as check_session:
            g1_obj = await check_session.get(VectorIndexGeneration, g1_id)
            g1_chunks_col = (g1_obj.collections or {})["chunks"]
            saved_g1_points = dict(qdrant.collections[g1_chunks_col])
            qdrant.collections[g1_chunks_col].clear()  # Simulate Qdrant vector data drift/loss

        rb_drift_resp = await client.post(
            f"/v1/knowledge-bases/{kb_id}/generations/{g1_id}/rollback",
            headers=admin_hdrs,
        )
        assert rb_drift_resp.status_code == 409, rb_drift_resp.text

        # Restore exact Qdrant data & P1 #5 Assertion B: Expire G1's ValidationRun -> HTTP rollback returns 200 AND preserves validation_evidence_expired=True!
        qdrant.collections[g1_chunks_col] = saved_g1_points
        async with factory() as exp_session:
            g1_run = await ValidationRunRepository(exp_session).latest_passed_any_age(g1_id)
            assert g1_run is not None
            g1_run_id = g1_run.id
            g1_run.expires_at = datetime.now(UTC) - timedelta(hours=3)
            await exp_session.commit()

        rb_ok_resp = await client.post(
            f"/v1/knowledge-bases/{kb_id}/generations/{g1_id}/rollback",
            headers=admin_hdrs,
        )
        assert rb_ok_resp.status_code == 200, rb_ok_resp.text
        rb_json = rb_ok_resp.json()
        assert rb_json["rollback_mode"] == "emergency_archived"
        assert rb_json["validation_evidence_expired"] is True
        assert rb_json["active_generation_id"] == g1_id

        # P1 #3: Service role forbidden on /republish -> 403; Admin POST /generations/{g2_id}/republish -> 202 -> Validate -> Promote!
        forb_repub = await client.post(
            f"/v1/knowledge-bases/{kb_id}/generations/{g2_id}/republish",
            headers=service_hdrs,
        )
        assert forb_repub.status_code == 403

        repub_resp = await client.post(
            f"/v1/knowledge-bases/{kb_id}/generations/{g2_id}/republish",
            headers=admin_hdrs,
        )
        assert repub_resp.status_code == 202, repub_resp.text
        repub_data = repub_resp.json()
        assert repub_data["operation"] == "reindex"
        assert repub_data["source_generation_id"] == g2_id
        g3_id = repub_data["candidate_generation_id"]
        assert g3_id and g3_id != g2_id

        # Validate & Promote G3 via HTTP
        assert (await client.post(f"/v1/knowledge-bases/{kb_id}/generations/{g3_id}/validate", headers=admin_hdrs)).status_code == 200
        assert (await client.post(f"/v1/knowledge-bases/{kb_id}/generations/{g3_id}/promote", headers=admin_hdrs)).status_code == 200

        # P1 #5 Assertion C: Archived G1 now has activated_at, validated_fingerprint, and synthetic created_by_task_id,
        # but if its ValidationRun row is deleted/missing -> rollback_generation MUST reject 409!
        async with factory() as no_run_session:
            from industrial_rag.db.models import ValidationRun
            from sqlalchemy import delete as sa_delete

            g1_row = await no_run_session.get(VectorIndexGeneration, g1_id)
            g1_row.validated_fingerprint = "nonempty-fp"
            g1_row.created_by_task_id = "legacy-task-id"
            await no_run_session.execute(sa_delete(ValidationRun).where(ValidationRun.id == g1_run_id))
            await no_run_session.commit()

        rb_norun_resp = await client.post(
            f"/v1/knowledge-bases/{kb_id}/generations/{g1_id}/rollback",
            headers=admin_hdrs,
        )
        assert rb_norun_resp.status_code == 409, rb_norun_resp.text
        async with factory() as final_session:
            assert (await final_session.get(KnowledgeBase, kb_id)).active_vector_generation_id == g3_id

    reset_for_testing()


@pytest.mark.asyncio
async def test_incremental_inheritance_blocks_embedding_model_mismatch_and_allows_compatible(
    tmp_path: Path, monkeypatch
) -> None:
    """Reject incremental vector inheritance across different embedding models even with same dim."""
    from g1_test_support import stub_lifecycle_policy

    stub_lifecycle_policy(monkeypatch)
    monkeypatch.setenv("KB_DATA_ROOT", str(tmp_path / "kb_root"))
    db_path = tmp_path / "emb_inherit_guard.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_path.as_posix()}")
    reset_for_testing()
    await init_db()
    factory = get_session_factory()

    class _AuditQdrant(_FakeQdrant):
        def __init__(self) -> None:
            super().__init__()
            self.create_calls: list[str] = []
            self.scroll_calls: list[str] = []
            self.upsert_calls: list[str] = []

        async def create_collection(self, collection_name: str, **kw) -> None:
            self.create_calls.append(collection_name)
            await super().create_collection(collection_name, **kw)

        async def scroll(self, collection_name: str, **kw):
            self.scroll_calls.append(collection_name)
            return await super().scroll(collection_name, **kw)

        async def upsert(self, collection_name: str, points, **kw) -> None:
            self.upsert_calls.append(collection_name)
            await super().upsert(collection_name, points, **kw)

    audit_qdrant = _AuditQdrant()
    ingested_docs: list[tuple[str, str]] = []

    class _AuditLightRAG(_FakeLightRAG):
        async def ainsert(self, *, input, ids, file_paths, split_by_character, **kw) -> None:
            ingested_docs.append((str(file_paths[0]), self._settings.embedding_model))
            await super().ainsert(
                input=input,
                ids=ids,
                file_paths=file_paths,
                split_by_character=split_by_character,
                **kw,
            )

    base_settings = Settings(
        api_key="k",
        working_dir=tmp_path / "wd_emb",
        vector_backend="qdrant",
        qdrant_url="http://qdrant.invalid",
        embedding_model="text-embedding-v4",
        embedding_dim=1024,
        chunk_token_size=1200,
    )

    async def _pass_runner(_kb, generation) -> dict[str, object]:
        return {
            "citation_traceability": True,
            "golden_subset_regression": True,
            "add_specific": True,
            "replace_specific": True,
            "delete_specific": True,
            "http_success_rate": 1.0,
            "trace_complete_rate": 1.0,
            "negative_unsupported_answer_rate": 0.0,
            "no_5xx": True,
            "fabricated_citation": 0,
            "secret_leak": 0,
            "old_document_references": 0,
            "results": passing_records(generation.id),
        }

    async with factory() as session:
        kb_id = "e" * 32
        kb = KnowledgeBase(
            id=kb_id,
            name="emb-guard-kb",
            status=KBStatus.ready,
            workspace_path=str(tmp_path / "ws"),
            upload_path=str(tmp_path / "up"),
            parsed_path=str(tmp_path / "p"),
            vector_backend="qdrant",
            embedding_model="text-embedding-v4",
            embedding_dimension=1024,
        )
        session.add(kb)
        await session.commit()

        svc = IncrementalUpdateService(
            session,
            settings=base_settings,
            qdrant_client_factory=lambda: audit_qdrant,
            lightrag_service_factory=lambda s: _AuditLightRAG(audit_qdrant, s),
        )
        b1 = await svc.add_document(
            kb_id,
            original_file_name="doc1.pdf",
            content=_pdf_bytes("Active unchanged document page 1."),
        )
        g1_id = b1["candidate_generation_id"]
        doc1_id = b1["document_id"]
        val1 = await svc.validate_generation(kb_id, g1_id, golden_runner=_pass_runner)
        assert val1["passed"] is True
        await svc.promote_generation(kb_id, g1_id)

        g1 = await session.get(VectorIndexGeneration, g1_id)
        assert g1 is not None and g1.collections is not None
        g1_cols = dict(g1.collections)
        g1_points_before = {
            ns: dict(audit_qdrant.collections.get(col, {})) for ns, col in g1_cols.items()
        }
        assert all(g1_points_before[ns] for ns in ("chunks", "entities", "relationships"))
        g1_ws = Path(g1.workspace_path)
        g1_files_before = sorted(p.relative_to(g1_ws).as_posix() for p in g1_ws.rglob("*") if p.is_file())
        known_collections_before = set(audit_qdrant.collections.keys())

        # 1) Reject incremental add when candidate uses a DIFFERENT embedding model with the SAME dimension
        audit_qdrant.create_calls.clear()
        audit_qdrant.scroll_calls.clear()
        audit_qdrant.upsert_calls.clear()
        ingested_docs.clear()

        with pytest.raises(AppError) as mismatch_err:
            await svc.add_document(
                kb_id,
                original_file_name="doc2.pdf",
                content=_pdf_bytes("New document requesting different embedding model."),
                candidate_config={
                    "embedding": {
                        "embedding_model": "text-embedding-v3",
                        "embedding_dim": 1024,
                    }
                },
            )
        assert mismatch_err.value.status_code == 409
        assert "reindex" in mismatch_err.value.message.lower()
        assert audit_qdrant.create_calls == []
        assert audit_qdrant.scroll_calls == []
        assert audit_qdrant.upsert_calls == []
        assert ingested_docs == []
        assert set(audit_qdrant.collections.keys()) == known_collections_before

        kb_after_reject = await session.get(KnowledgeBase, kb_id)
        g1_after_reject = await session.get(VectorIndexGeneration, g1_id)
        doc1_after_reject = await session.get(Document, doc1_id)
        assert kb_after_reject is not None and kb_after_reject.active_vector_generation_id == g1_id
        assert g1_after_reject is not None and g1_after_reject.status == VectorIndexGenerationStatus.active
        assert doc1_after_reject is not None and doc1_after_reject.is_active is True
        for ns, col in g1_cols.items():
            assert dict(audit_qdrant.collections.get(col, {})) == g1_points_before[ns]
        assert sorted(p.relative_to(g1_ws).as_posix() for p in g1_ws.rglob("*") if p.is_file()) == g1_files_before

        # 2) Same embedding model & dimension MUST still allow incremental inheritance of doc1
        audit_qdrant.create_calls.clear()
        audit_qdrant.scroll_calls.clear()
        audit_qdrant.upsert_calls.clear()
        ingested_docs.clear()

        b_ok = await svc.add_document(
            kb_id,
            original_file_name="doc3.pdf",
            content=_pdf_bytes("Compatible incremental document page 1."),
            candidate_config={
                "embedding": {
                    "embedding_model": "text-embedding-v4",
                    "embedding_dim": 1024,
                }
            },
        )
        assert b_ok["status"] == "candidate_built"
        assert b_ok["metrics"]["chunk_stats"]["reused_chunks"] >= 1
        assert b_ok["metrics"]["chunk_stats"]["added_chunks"] >= 1
        assert ingested_docs == [("doc3.pdf", "text-embedding-v4")]
        assert any(col in g1_cols.values() for col in audit_qdrant.scroll_calls)
        assert audit_qdrant.upsert_calls

        cand = await session.get(VectorIndexGeneration, b_ok["candidate_generation_id"])
        assert cand is not None and cand.collections is not None
        cand_chunks = audit_qdrant.collections.get(cand.collections["chunks"], {})
        assert len(cand_chunks) >= 2
        cand_contents = " ".join(str(pt.payload.get("content") or "") for pt in cand_chunks.values())
        assert "Active unchanged document page 1." in cand_contents
        assert "Compatible incremental document page 1." in cand_contents

        # 3) Active generation without verifiable embedding metadata also rejects BEFORE copying vectors
        kb2_id = "f" * 32
        g_unverified_id = "u" * 32
        unverified_col = "ira_unverified_chunks"
        audit_qdrant.collections[unverified_col] = {"p0": "dummy-vector"}
        kb2 = KnowledgeBase(
            id=kb2_id,
            name="emb-unverified-kb",
            status=KBStatus.ready,
            workspace_path=str(tmp_path / "ws2"),
            upload_path=str(tmp_path / "up2"),
            parsed_path=str(tmp_path / "p2"),
            vector_backend="qdrant",
            embedding_model="text-embedding-v4",
            embedding_dimension=1024,
            active_vector_generation_id=g_unverified_id,
        )
        g_unverified = VectorIndexGeneration(
            id=g_unverified_id,
            knowledge_base_id=kb2_id,
            backend="qdrant",
            generation="gunverified01",
            status=VectorIndexGenerationStatus.active,
            workspace_path=str(tmp_path / "ws2_gen"),
            collections={"chunks": unverified_col},
            document_manifest_hash="1" * 64,
            child_chunks_manifest_hash="2" * 64,
            embedding_config_hash="0" * 64,
            chunking_config_hash="4" * 64,
        )
        session.add_all([kb2, g_unverified])
        await session.commit()

        audit_qdrant.create_calls.clear()
        audit_qdrant.scroll_calls.clear()
        audit_qdrant.upsert_calls.clear()
        with pytest.raises(AppError) as unv_err:
            await svc.add_document(
                kb2_id,
                original_file_name="doc4.pdf",
                content=_pdf_bytes("Should reject unverified active embedding provenance."),
            )
        assert unv_err.value.status_code == 409
        assert "reindex" in unv_err.value.message.lower()
        assert audit_qdrant.create_calls == []
        assert audit_qdrant.scroll_calls == []
        assert audit_qdrant.upsert_calls == []

    reset_for_testing()


@pytest.mark.asyncio
async def test_v1_job_uses_enqueued_embedding_consistently_after_kb_mutation(
    tmp_path: Path, monkeypatch
) -> None:
    """v1 UpdateJob must preserve enqueued A/1024 through build, candidate/validate query, & active query."""
    from industrial_rag.config import INDEX_METADATA_FILENAME, check_storage_compatibility
    from industrial_rag.kb_runtime_settings import settings_for_generation

    from g1_test_support import stub_lifecycle_policy

    stub_lifecycle_policy(monkeypatch)
    monkeypatch.setenv("KB_DATA_ROOT", str(tmp_path / "kb_root"))
    db_path = tmp_path / "v1_enqueued_emb.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_path.as_posix()}")
    reset_for_testing()
    await init_db()
    factory = get_session_factory()

    created_dims: list[tuple[str, int]] = []
    ingested_calls: list[tuple[str, str, int]] = []

    class _V1AuditQdrant(_FakeQdrant):
        async def create_collection(self, collection_name: str, **kw) -> None:
            vectors_cfg = kw.get("vectors_config")
            if vectors_cfg is not None and hasattr(vectors_cfg, "size"):
                created_dims.append((collection_name, int(vectors_cfg.size)))
            await super().create_collection(collection_name, **kw)

    audit_qdrant = _V1AuditQdrant()

    class _V1AuditLightRAG(_FakeLightRAG):
        async def ainsert(self, *, input, ids, file_paths, split_by_character, **kw) -> None:
            ingested_calls.append(
                (str(file_paths[0]), self._settings.embedding_model, int(self._settings.embedding_dim))
            )
            await super().ainsert(
                input=input,
                ids=ids,
                file_paths=file_paths,
                split_by_character=split_by_character,
                **kw,
            )

    base_settings = Settings(
        api_key="k",
        working_dir=tmp_path / "wd_v1",
        vector_backend="qdrant",
        qdrant_url="http://qdrant.invalid",
        embedding_model="model-a",
        embedding_dim=1024,
        chunk_token_size=1200,
    )

    async def _pass_runner(_kb, generation) -> dict[str, object]:
        return {
            "citation_traceability": True,
            "golden_subset_regression": True,
            "add_specific": True,
            "replace_specific": True,
            "delete_specific": True,
            "http_success_rate": 1.0,
            "trace_complete_rate": 1.0,
            "negative_unsupported_answer_rate": 0.0,
            "no_5xx": True,
            "fabricated_citation": 0,
            "secret_leak": 0,
            "old_document_references": 0,
            "results": passing_records(generation.id),
        }

    async with factory() as session:
        kb_id = "9" * 32
        kb = KnowledgeBase(
            id=kb_id,
            name="v1-consistency-kb",
            status=KBStatus.ready,
            workspace_path=str(tmp_path / "ws_v1"),
            upload_path=str(tmp_path / "up_v1"),
            parsed_path=str(tmp_path / "p_v1"),
            vector_backend="qdrant",
            embedding_model="model-a",
            embedding_dimension=1024,
        )
        session.add(kb)
        await session.commit()

        svc = IncrementalUpdateService(
            session,
            settings=base_settings,
            qdrant_client_factory=lambda: audit_qdrant,
            lightrag_service_factory=lambda s: _V1AuditLightRAG(audit_qdrant, s),
        )
        # Active generation g1 built with model-a / 1024 and at least one unchanged doc
        b1 = await svc.add_document(
            kb_id,
            original_file_name="doc1.pdf",
            content=_pdf_bytes("Active doc1 content for v1 consistency test."),
        )
        g1_id = b1["candidate_generation_id"]
        val1 = await svc.validate_generation(kb_id, g1_id, golden_runner=_pass_runner)
        assert val1["passed"] is True
        await svc.promote_generation(kb_id, g1_id)

        # Enqueue a v1 UpdateJob recording model-a / 1024 in checkpoint["input_snapshot"]
        enq_v1 = await svc.add_document(
            kb_id,
            original_file_name="doc2.pdf",
            content=_pdf_bytes("New doc2 queued under v1 model-a."),
            execute=False,
        )
        job_id = enq_v1["job_id"]
        v1_job = await session.get(UpdateJob, job_id)
        assert v1_job is not None
        assert v1_job.strategy_config_snapshot is None
        input_snap = (v1_job.checkpoint or {}).get("input_snapshot") or {}
        assert input_snap.get("schema_version") == 1
        assert input_snap.get("configuration", {}).get("embedding_model") == "model-a"
        assert input_snap.get("configuration", {}).get("embedding_dimension") == 1024

        # Mutate KB embedding_model to model-b (same dim 1024) BEFORE executing v1_job
        kb_row = await session.get(KnowledgeBase, kb_id)
        assert kb_row is not None
        kb_row.embedding_model = "model-b"
        kb_row.embedding_dimension = 1024
        await session.commit()

        created_dims.clear()
        ingested_calls.clear()
        drifted_worker = IncrementalUpdateService(
            session,
            settings=Settings(
                api_key="k",
                working_dir=tmp_path / "wd_v1_worker",
                vector_backend="qdrant",
                qdrant_url="http://qdrant.invalid",
                embedding_model="model-b",
                embedding_dim=1024,
            ),
            qdrant_client_factory=lambda: audit_qdrant,
            lightrag_service_factory=lambda s: _V1AuditLightRAG(audit_qdrant, s),
        )
        res = await drifted_worker.execute_job(kb_id, job_id)
        assert res["status"] == "candidate_built"
        assert res["metrics"]["chunk_stats"]["reused_chunks"] >= 1
        assert created_dims and all(dim == 1024 for _name, dim in created_dims)
        assert ingested_calls == [("doc2.pdf", "model-a", 1024)]

        cand = await session.get(VectorIndexGeneration, res["candidate_generation_id"])
        g1 = await session.get(VectorIndexGeneration, g1_id)
        assert cand is not None and g1 is not None
        expected_a_hash = hashlib.sha256(
            json.dumps(
                {"model": "model-a", "dimension": 1024},
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        assert cand.embedding_config_hash == expected_a_hash
        assert g1.embedding_config_hash == expected_a_hash
        cand_meta = json.loads((Path(cand.workspace_path) / INDEX_METADATA_FILENAME).read_text(encoding="utf-8"))
        assert cand_meta == {"embedding_model": "model-a", "embedding_dim": 1024}

        # Active g1 remains intact and serves normally
        kb_after = await session.get(KnowledgeBase, kb_id)
        assert kb_after is not None and kb_after.active_vector_generation_id == g1_id
        assert g1.status == VectorIndexGenerationStatus.active

        # Verify query-side settings resolution & real check_storage_compatibility while KB has model-b
        drifted_query_settings = Settings(
            api_key="k",
            working_dir=tmp_path / "wd_v1_query",
            vector_backend="qdrant",
            qdrant_url="http://qdrant.invalid",
            embedding_model="model-b",
            embedding_dim=1024,
            validation_artifact_dir=tmp_path / "val_v1_artifacts",
        )
        direct_settings, direct_fp, direct_auth = settings_for_generation(
            drifted_query_settings, kb_after, cand
        )
        assert direct_settings.embedding_model == "model-a"
        assert direct_settings.embedding_dim == 1024
        assert direct_fp is None
        assert direct_auth is False

        query_events: list[dict[str, object]] = []

        class _CompatCheckedQueryRuntime:
            def __init__(self, rt_settings: Settings) -> None:
                self.settings = rt_settings
                self.initialized = False
                self._registry = None

            def bind_chunk_registry(self, registry) -> None:
                self._registry = registry

            async def initialize(self) -> None:
                check_storage_compatibility(
                    self.settings.working_dir,
                    self.settings.embedding_model,
                    self.settings.embedding_dim,
                )
                self.initialized = True

            async def query(self, question: str, *, mode: str = "mix", **_kw) -> QueryResult:
                query_events.append(
                    {
                        "question": question,
                        "generation": self.settings.qdrant_generation,
                        "embedding_model": self.settings.embedding_model,
                        "embedding_dim": self.settings.embedding_dim,
                        "enable_llm_cache": self.settings.enable_llm_cache,
                    }
                )
                return QueryResult(
                    answer=f"emb={self.settings.embedding_model}|dim={self.settings.embedding_dim}|cache={self.settings.enable_llm_cache}",
                    citations=(),
                    mode=mode,
                )

            async def close(self) -> None:
                self.initialized = False

        runtime_mgr = KnowledgeBaseRuntimeManager(
            service_factory=lambda s: _CompatCheckedQueryRuntime(s)
        )
        try:
            drifted_validate_svc = IncrementalUpdateService(
                session,
                settings=drifted_query_settings,
                runtime_manager=runtime_mgr,
                qdrant_client_factory=lambda: audit_qdrant,
                lightrag_service_factory=lambda s: _V1AuditLightRAG(audit_qdrant, s),
            )

            async def _validate_with_real_candidate_query(
                val_kb_id: str, val_gen
            ) -> dict[str, object]:
                val_q = await QueryApplicationService(
                    session,
                    base_settings=drifted_query_settings,
                    runtime_manager=runtime_mgr,
                ).query_generation(
                    val_kb_id,
                    val_gen.id,
                    "v1 candidate validate query",
                    disable_llm_cache=True,
                )
                assert "emb=model-a|dim=1024|cache=False" in val_q.result.answer
                return await _pass_runner(val_kb_id, val_gen)

            # Validate candidate query -> uses model-a / 1024 and passes check_storage_compatibility
            val2 = await drifted_validate_svc.validate_generation(
                kb_id,
                cand.id,
                golden_runner=_validate_with_real_candidate_query,
            )
            assert val2["passed"] is True

            # Ready candidate query -> uses model-a / 1024
            ready_q = await QueryApplicationService(
                session,
                base_settings=drifted_query_settings,
                runtime_manager=runtime_mgr,
            ).query_generation(kb_id, cand.id, "v1 ready candidate query")
            assert "emb=model-a|dim=1024|cache=True" in ready_q.result.answer

            # Promote -> formal active query uses model-a / 1024 even though KB has model-b
            await drifted_validate_svc.promote_generation(kb_id, cand.id)
            kb_promoted = await session.get(KnowledgeBase, kb_id)
            assert kb_promoted is not None and kb_promoted.active_vector_generation_id == cand.id
            active_q = await QueryApplicationService(
                session,
                base_settings=drifted_query_settings,
                runtime_manager=runtime_mgr,
            ).query_active(kb_id, "v1 formal active query")
            assert active_q.generation_id == cand.id
            assert "emb=model-a|dim=1024|cache=True" in active_q.result.answer
            assert len(query_events) == 3
            assert all(
                ev["embedding_model"] == "model-a" and ev["embedding_dim"] == 1024
                for ev in query_events
            )

            # Evict cached runtime, then test conflicting and missing embedding metadata evidence
            await runtime_mgr.close_all()
            cand_meta_path = Path(cand.workspace_path) / INDEX_METADATA_FILENAME
            saved_meta_text = cand_meta_path.read_text(encoding="utf-8")

            cand_meta_path.write_text(
                json.dumps({"embedding_model": "model-c", "embedding_dim": 1024}),
                encoding="utf-8",
            )
            with pytest.raises(GenerationConfigIntegrityError):
                await QueryApplicationService(
                    session,
                    base_settings=drifted_query_settings,
                    runtime_manager=runtime_mgr,
                ).query_active(kb_id, "conflicting metadata query")

            cand_meta_path.unlink()
            with pytest.raises(GenerationConfigIntegrityError):
                await QueryApplicationService(
                    session,
                    base_settings=drifted_query_settings,
                    runtime_manager=runtime_mgr,
                ).query_active(kb_id, "missing metadata query")

            cand_meta_path.write_bytes(b"\xff\xfe\x00invalid-utf8")
            with pytest.raises(GenerationConfigIntegrityError) as bad_utf8_err:
                await QueryApplicationService(
                    session,
                    base_settings=drifted_query_settings,
                    runtime_manager=runtime_mgr,
                ).query_active(kb_id, "invalid utf8 metadata query")
            assert bad_utf8_err.value.status_code == 409

            cand_meta_path.write_text(saved_meta_text, encoding="utf-8")
        finally:
            await runtime_mgr.close_all()

    reset_for_testing()
