"""Stage 2 offline tests for empty-KB multi-document bootstrap, leases, concurrency & HTTP E2E."""

from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pymupdf as fitz
import pytest
from httpx import ASGITransport, AsyncClient
from industrial_rag.api import create_app
from industrial_rag.config import Settings
from industrial_rag.db.models import (
    Base,
    Document,
    DocumentStatus,
    KnowledgeBase,
    LifecycleTask,
    TaskType,
    UpdateJob,
    UpdateJobStatus,
    UpdateOperation,
    VectorIndexGeneration,
    VectorIndexGenerationStatus,
)
from industrial_rag.db.session import reset_for_testing
from industrial_rag.errors import AppError
from industrial_rag.lightrag_service import QueryResult
from industrial_rag.mineru_client import MinerUCancelledError
from industrial_rag.repositories.document_repository import (
    BOOTSTRAP_STAGED_INDEX_STATUS,
    DocumentRepository,
)
from industrial_rag.repositories.knowledge_base_repository import KnowledgeBaseRepository
from industrial_rag.repositories.task_repository import TaskRepository
from industrial_rag.repositories.update_job_repository import UpdateJobRepository
from industrial_rag.services.document_service import DocumentService
from industrial_rag.services.generation_artifacts import (
    generation_artifact_evidence,
    load_generation_manifest,
)
from industrial_rag.services.generation_content_fingerprint import stable_hash
from industrial_rag.services.handler_impls import (
    handle_rebuild,
    handle_reindex,
    handle_reparse,
)
from industrial_rag.services.incremental_update_service import IncrementalUpdateService
from industrial_rag.services.runtime_manager import KnowledgeBaseRuntimeManager
from industrial_rag.services.task_context import TaskExecutionContext
from industrial_rag.services.update_job_snapshot import (
    build_input_snapshot,
    resolve_job_config_snapshot,
)
from industrial_rag.services.validation_policy import CONTRACT_VERSION
from industrial_rag.storage_layout import (
    kb_parsed_attempt_root,
    resolve_generation_workspace,
    resolve_registered_pdf,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


def _pdf_bytes(text: str) -> bytes:
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), text)
    raw = doc.tobytes()
    doc.close()
    return raw


class _OfflineQdrant:
    def __init__(self, shared_store: dict[str, dict[str, Any]] | None = None) -> None:
        self.collections = shared_store if shared_store is not None else {}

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


class _OfflineLightRAG:
    def __init__(self, qdrant_store: dict[str, dict[str, Any]], settings: Settings) -> None:
        self._qdrant = _OfflineQdrant(qdrant_store)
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
        rel_id = f"{ent_a}->{ent_b}"
        rpid = _point_id(rel_id)
        self._qdrant.collections[rel_col][rpid] = models.PointStruct(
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
        statuses[doc_id] = {
            "status": "processed",
            "chunks_count": len(chunk_ids),
            "chunks_list": chunk_ids,
        }
        status_path.write_text(json.dumps(statuses, sort_keys=True), encoding="utf-8")


class _OfflineFrozenQueryRuntime:
    """Offline query runtime reading the active/candidate generation's frozen chunks."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._registry = None
        self.initialized = False

    def bind_chunk_registry(self, registry: Any) -> None:
        self._registry = registry

    async def initialize(self) -> None:
        self.initialized = True

    async def query(
        self,
        question: str,
        *,
        mode: str = "mix",
        history: list[dict[str, str]] | None = None,
        **_kw: Any,
    ) -> QueryResult:
        from industrial_rag.answer_grounding import AnswerPoint
        from industrial_rag.citation_formatter import Citation
        from industrial_rag.lightrag_service import INSUFFICIENT_EVIDENCE_MESSAGE

        workspace = Path(self.settings.working_dir)
        evidence = generation_artifact_evidence(
            workspace,
            expected_generation_id=self.settings.qdrant_generation,
        )
        records = [
            rec
            for rec in evidence.records
            if rec.get("document_name")
        ]
        # Negative questions receive insufficient_evidence without fabricated citations.
        if question.startswith("Negative "):
            return QueryResult(
                answer=INSUFFICIENT_EVIDENCE_MESSAGE,
                citations=(),
                mode=mode,
                answer_status="insufficient_evidence",
            )
        # Match record whose content contains marker from question.
        matched = None
        for rec in records:
            text = str(rec.get("content") or "")
            if question in text or any(
                line.strip() and line.strip() in question
                for line in text.splitlines()
            ):
                matched = rec
                break
        if matched is None:
            for rec in records:
                q_id = question.split(":")[0].strip()
                if q_id and q_id in str(rec.get("content") or ""):
                    matched = rec
                    break
        if matched is None and records:
            matched = records[0]
        if matched is None:
            return QueryResult(
                answer=INSUFFICIENT_EVIDENCE_MESSAGE,
                citations=(),
                mode=mode,
                answer_status="insufficient_evidence",
            )
        answer_text = f"Matched evidence on page {matched['page_start']} of {matched['document_name']}."
        page_num = int(matched.get("page_start") or 1)
        doc_name = str(matched["document_name"])
        chunk_id = str(matched["chunk_id"])
        return QueryResult(
            answer=answer_text,
            citations=(
                Citation(
                    source_file=doc_name,
                    page_number=page_num,
                    chunk_id=chunk_id,
                ),
            ),
            mode=mode,
            retrieval_chunk_ids=(chunk_id,),
            retrieval_meta=((chunk_id, doc_name, page_num),),
            answer_status="success",
            answer_points=(
                AnswerPoint(
                    point_id="claim_1",
                    content=answer_text,
                    evidence_ids=("E1",),
                    support_status="supported",
                ),
            ),
            citation_evidence_ids=("E1",),
        )

    async def close(self) -> None:
        self.initialized = False


@pytest.fixture
def isolated_env(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "bootstrap.db"
    data_root = tmp_path / "kb_data"
    data_root.mkdir(parents=True, exist_ok=True)
    db_url = f"sqlite+aiosqlite:///{db_path.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("KB_DATA_ROOT", str(data_root))
    monkeypatch.setenv("DASHSCOPE_API_KEY", "offline-test-key")
    monkeypatch.setenv("ADMIN_API_KEY", "test-admin-secret")
    reset_for_testing()
    qdrant_store: dict[str, dict[str, Any]] = {}
    settings = Settings(
        api_key="offline-test-key",
        working_dir=tmp_path / "workdir",
        vector_backend="qdrant",
        qdrant_url="http://qdrant.invalid",
        embedding_model="text-embedding-v3",
        embedding_dim=1024,
        llm_model="qwen-plus",
        validation_base_url="http://candidate.invalid",
        admin_api_key="test-admin-secret",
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
        kwargs.setdefault("lightrag_service_factory", lambda s: _OfflineLightRAG(qdrant_store, s))
        orig_init(self, session, **kwargs)

    monkeypatch.setattr(IncrementalUpdateService, "__init__", _patched_init)

    yield engine, factory, settings, qdrant_store, data_root, tmp_path

    reset_for_testing()


async def _init_schema_and_kb(engine, factory, *, kb_id: str | None = None) -> str:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with factory() as session:
        kb = await KnowledgeBaseRepository(session).create(
            name="bootstrap-test-kb",
            embedding_model="text-embedding-v3",
            embedding_dimension=1024,
        )
        if kb_id is not None:
            kb.id = kb_id
        await session.commit()
        return kb.id


def _build_two_manual_approved_suite(
    tmp_path: Path,
    *,
    docs_for_manifest: list[dict[str, Any]],
    chunks_by_doc_name: dict[str, list[dict[str, Any]]],
    monkeypatch,
    suite_id: str = "bootstrap-two-manuals",
) -> str:
    """Create a real 18+2 approved suite matching frozen manifest records (reverse order ok)."""
    root = tmp_path / "suites"
    suite_dir = root / suite_id
    suite_dir.mkdir(parents=True, exist_ok=True)
    questions: list[dict[str, Any]] = []
    # Split 18 positives cleanly: 9 from manual_a, 9 from manual_b across 3 topics (6 each).
    doc_names = list(dict.fromkeys(d["document_name"] for d in docs_for_manifest))
    assert len(doc_names) == 2
    by_name = {d["document_name"]: d for d in docs_for_manifest}
    for i in range(18):
        dname = doc_names[0] if i < 9 else doc_names[1]
        doc_meta = by_name[dname]
        rec = chunks_by_doc_name[dname][0]
        support = str(rec["content"]).splitlines()[i % 9]
        questions.append(
            {
                "id": f"Q{i + 1:02d}",
                "question": support,
                "expects_evidence": True,
                "fact_id": f"fact-{i + 1:02d}",
                "topic": f"topic-{i % 3}",
                "reference_fact": support,
                "authored_by": "engineer-a",
                "reviewed_by": "engineer-b",
                "reviewed_at": "2026-11-01T00:00:00Z",
                "approved": True,
                "expected_citations": [
                    {
                        "source_file": dname,
                        "page_number": int(rec.get("page_start") or 1),
                        "file_sha256": doc_meta["file_hash"],
                        "document_version": doc_meta["document_version"],
                        "chunk_id": str(rec["chunk_id"]),
                        "support_text": support,
                        "support_text_sha256": stable_hash(support),
                    }
                ],
            }
        )
    # checked_documents uses declared_documents from manifest
    for idx, kind in enumerate(("missing_detail", "unsupported_assertion")):
        questions.append(
            {
                "id": f"N{idx + 1}",
                "question": f"Negative question {idx + 1}: unlisted torque tolerance?",
                "expects_evidence": False,
                "expected_citations": [],
                "negative_kind": kind,
                "rationale": f"All pages inspected across both manuals; item {idx + 1} absent.",
                "checked_documents": docs_for_manifest,
                "authored_by": "engineer-a",
                "reviewed_by": "engineer-b",
                "reviewed_at": "2026-11-01T00:00:00Z",
                "approved": True,
            }
        )
    questions_path = suite_dir / "questions.jsonl"
    questions_path.write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in questions),
        encoding="utf-8",
    )
    manifest = {
        "contract": CONTRACT_VERSION,
        "suite_id": suite_id,
        "version": "1.0.0",
        "documents": docs_for_manifest,
    }
    (suite_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
    )
    package_sha = stable_hash(
        {
            "manifest": manifest,
            "questions_sha256": hashlib.sha256(questions_path.read_bytes()).hexdigest(),
        }
    )
    (root / "approved_suites.json").write_text(
        json.dumps(
            {
                "suites": [
                    {
                        "suite_id": suite_id,
                        "sha256": package_sha,
                        "approved_by": "independent-qa",
                        "approved_at": "2026-11-01T00:00:00Z",
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("industrial_rag.services.validation_policy.SUITES_ROOT", root)
    return package_sha


@pytest.mark.asyncio
async def test_stage_only_persistence_visibility_idempotency_and_uq_reuse(
    isolated_env,
) -> None:
    """stage_only persists uploaded/inactive/bootstrap_staged, reuses deleted hash safely, blocks active KBs."""
    engine, factory, settings, _qdrant, _data_root, _tmp = isolated_env
    kb_id = await _init_schema_and_kb(engine, factory)
    app = create_app()
    app.state.admin_api_key = "test-admin-secret"
    app.state.service_api_key = "test-service-secret"
    app.state.runtime_manager = KnowledgeBaseRuntimeManager(
        service_factory=lambda s: _OfflineFrozenQueryRuntime(s)
    )
    app.state.resolved_settings = settings
    headers = {"Authorization": "Bearer test-admin-secret"}

    pdf1 = _pdf_bytes("Manual One operational safety checklist.")
    pdf2 = _pdf_bytes("Manual Two maintenance procedure checklist.")
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            r1 = await client.post(
                f"/v1/knowledge-bases/{kb_id}/documents?stage_only=true",
                headers=headers,
                files={"file": ("manual1.pdf", pdf1, "application/pdf")},
            )
            assert r1.status_code == 202
            body1 = r1.json()
            assert body1["status"] == "staged"
            assert body1["job_id"] is None
            assert body1["staged"] is True
            assert body1["index_status"] == BOOTSTRAP_STAGED_INDEX_STATUS

            # Same SHA-256 stage_only is idempotent no_change
            r1_dup = await client.post(
                f"/v1/knowledge-bases/{kb_id}/documents?stage_only=true",
                headers=headers,
                files={"file": ("manual1.pdf", pdf1, "application/pdf")},
            )
            assert r1_dup.status_code == 202
            assert r1_dup.json()["status"] == "no_change"
            assert r1_dup.json()["document_id"] == body1["document_id"]

            r2 = await client.post(
                f"/v1/knowledge-bases/{kb_id}/documents?stage_only=true",
                headers=headers,
                files={"file": ("manual2.pdf", pdf2, "application/pdf")},
            )
            assert r2.status_code == 202
            doc2_id = r2.json()["document_id"]

            # GET /documents sees both staged docs; list_active_for_kb does not
            listed = await client.get(f"/v1/knowledge-bases/{kb_id}/documents", headers=headers)
            assert listed.status_code == 200
            assert listed.json()["total"] == 2
            assert {item["id"] for item in listed.json()["items"]} == {
                body1["document_id"],
                doc2_id,
            }

            async with factory() as session:
                repo = DocumentRepository(session)
                doc1 = await repo.get(body1["document_id"])
                assert doc1 is not None
                assert doc1.status == DocumentStatus.uploaded
                assert doc1.is_active is False
                assert doc1.parse_status == "pending"
                assert doc1.index_status == BOOTSTRAP_STAGED_INDEX_STATUS
                assert await repo.list_active_for_kb(kb_id) == []
                assert [d.id for d in await repo.list_bootstrap_staged_for_kb(kb_id)] == sorted(
                    [body1["document_id"], doc2_id]
                )
                # Ordinary reindex cannot see staged docs when empty
                with pytest.raises(AppError) as busy_err:
                    await IncrementalUpdateService(session).reindex_kb(kb_id)
                assert busy_err.value.status_code == 409
                assert busy_err.value.code == "knowledge_base_busy"

            # Delete staged doc2 cleanly without creating delete UpdateJob or disturbing doc1
            del_resp = await client.delete(
                f"/v1/knowledge-bases/{kb_id}/documents/{doc2_id}",
                headers=headers,
            )
            assert del_resp.status_code == 202
            assert del_resp.json()["job_id"] is None
            assert del_resp.json()["status"] == "deleted_staged"

            async with factory() as session:
                jobs = await UpdateJobRepository(session).list_by_kb(kb_id)
                assert jobs == []
                doc2 = await DocumentRepository(session).get(doc2_id)
                assert doc2 is not None and doc2.status == DocumentStatus.deleted

            # Re-staging same hash PDF revives the is_active=False row instead of hitting uq_kb_active_hash
            r2_re = await client.post(
                f"/v1/knowledge-bases/{kb_id}/documents?stage_only=true",
                headers=headers,
                files={"file": ("manual2.pdf", pdf2, "application/pdf")},
            )
            assert r2_re.status_code == 202
            assert r2_re.json()["status"] == "staged"
            assert r2_re.json()["document_id"] == doc2_id

            # Active KB rejects both stage_only=true and /generations/bootstrap
            async with factory() as session:
                active_gen = VectorIndexGeneration(
                    knowledge_base_id=kb_id,
                    backend="qdrant",
                    generation="g-active-1",
                    workspace_path=str(settings.working_dir / "active1"),
                    collections={"chunks": "c", "entities": "e", "relationships": "r"},
                    document_manifest_hash="m",
                    child_chunks_manifest_hash="ch",
                    embedding_config_hash="eh",
                    chunking_config_hash="ck",
                    status=VectorIndexGenerationStatus.active,
                    activated_at=datetime.now(tz=UTC),
                )
                session.add(active_gen)
                await session.flush()
                kb_row = await session.get(KnowledgeBase, kb_id)
                assert kb_row is not None
                kb_row.active_vector_generation_id = active_gen.id
                await session.commit()

            r_active_stage = await client.post(
                f"/v1/knowledge-bases/{kb_id}/documents?stage_only=true",
                headers=headers,
                files={"file": ("manual3.pdf", _pdf_bytes("Manual 3"), "application/pdf")},
            )
            assert r_active_stage.status_code == 409
            r_active_boot = await client.post(
                f"/v1/knowledge-bases/{kb_id}/generations/bootstrap",
                headers=headers,
                json={},
            )
            assert r_active_boot.status_code == 409
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_bootstrap_freezes_snapshot_without_override_and_preserves_legacy_digests(
    isolated_env,
) -> None:
    """Omitting candidate_config still freezes config+bindings+bootstrap flag; legacy snapshots stay untouched."""
    engine, factory, settings, _qdrant, _data_root, _tmp = isolated_env
    kb_id = await _init_schema_and_kb(engine, factory)
    try:
        # 1. Verify legacy None / v1 / v2 input_snapshot compatibility and bootstrap digest impact
        common = dict(
            operation="reindex",
            knowledge_base_id=kb_id,
            base_generation=None,
            configuration={"parser": "PyMuPDF"},
            document_bindings=[
                {"document_id": "d1", "version": 1, "source_hash": "a" * 64, "stored_file_name": "a.pdf"}
            ],
        )
        v1_snap = build_input_snapshot(**common)
        assert v1_snap["schema_version"] == 1
        assert "bootstrap" not in v1_snap
        v1_res = resolve_job_config_snapshot(
            type("J", (), {"checkpoint": {"input_snapshot": v1_snap}, "strategy_config_snapshot": None, "declared_strategy_hash": None})(),
            settings,
            object(),
        )
        assert v1_res.input_schema_mode == "v1"
        assert v1_res.is_bootstrap is False

        cfg_snap = {"config_schema_version": 2, "parse": {"parser_pipeline": "pymupdf_v1", "strict_parser_policy": "allow_fallback"}, "chunking": {"chunking_strategy": "pymupdf-v1", "chunking_version": "1", "parent_target_tokens": 1200, "parent_max_tokens": 1800, "child_target_tokens": 350, "child_min_tokens": 80, "child_max_tokens": 600, "child_overlap_tokens": 60, "table_aware_chunking": True}, "embedding": {"embedding_model": "text-embedding-v3", "embedding_dim": 1024}, "query": {"query_mode": "mix", "llm_model": "qwen-plus"}}
        v2_regular = build_input_snapshot(**common, strategy_config_snapshot=cfg_snap, bootstrap=False)
        v2_boot = build_input_snapshot(**common, strategy_config_snapshot=cfg_snap, bootstrap=True)
        assert v2_regular["schema_version"] == 2
        assert "bootstrap" not in v2_regular
        assert v2_boot["schema_version"] == 2
        assert v2_boot["bootstrap"] is True
        assert v2_boot["input_digest"] != v2_regular["input_digest"]

        # 2. Enqueue via bootstrap_kb with candidate_config=None -> still freezes config & bindings
        async with factory() as session:
            svc = IncrementalUpdateService(session)
            s1 = await svc.stage_document(
                kb_id, original_file_name="m1.pdf", content=_pdf_bytes("Bootstrap doc 1")
            )
            s2 = await svc.stage_document(
                kb_id, original_file_name="m2.pdf", content=_pdf_bytes("Bootstrap doc 2")
            )
            enq = await svc.bootstrap_kb(kb_id, candidate_config=None, execute=False)
            assert enq["status"] == "pending"
            job = await UpdateJobRepository(session).get(enq["job_id"])
            assert job is not None
            assert job.operation == UpdateOperation.reindex
            assert job.strategy_config_snapshot is not None
            assert job.declared_strategy_hash is not None
            kb = await session.get(KnowledgeBase, kb_id)
            resolved = resolve_job_config_snapshot(job, settings, kb)
            assert resolved.input_schema_mode == "v2"
            assert resolved.is_bootstrap is True
            assert resolved.strategy_config_snapshot == job.strategy_config_snapshot
            assert {b["document_id"] for b in resolved.document_bindings} == {
                s1["document_id"],
                s2["document_id"],
            }
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_staged_and_ready_gates_block_same_hash_upload_and_lifecycle_tasks(
    isolated_env,
) -> None:
    """Staged batch & ready candidate block ordinary upload (even same SHA-256), DocService & LifecycleTask."""
    engine, factory, settings, _qdrant, _data_root, _tmp = isolated_env
    kb_id = await _init_schema_and_kb(engine, factory)
    app = create_app()
    app.state.admin_api_key = "test-admin-secret"
    app.state.service_api_key = "test-service-secret"
    headers = {"Authorization": "Bearer test-admin-secret"}
    pdf1 = _pdf_bytes("Same sha upload check manual 1.")
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            staged = await client.post(
                f"/v1/knowledge-bases/{kb_id}/documents?stage_only=true",
                headers=headers,
                files={"file": ("m1.pdf", pdf1, "application/pdf")},
            )
            assert staged.status_code == 202
            doc1_id = staged.json()["document_id"]

            # Ordinary POST /documents with IDENTICAL SHA-256 must hit gate BEFORE dedup -> 409 knowledge_base_busy
            dup_upload = await client.post(
                f"/v1/knowledge-bases/{kb_id}/documents",
                headers=headers,
                files={"file": ("m1.pdf", pdf1, "application/pdf")},
            )
            assert dup_upload.status_code == 409
            assert dup_upload.json()["code"] == "knowledge_base_busy"

            # DocumentService & LifecycleTask paths are also blocked while staged docs exist
            async with factory() as session:
                with pytest.raises(AppError) as ds_err:
                    await DocumentService(session, settings=settings).upload(
                        kb_id, original_file_name="other.pdf", content=_pdf_bytes("Other pdf")
                    )
                assert ds_err.value.code == "knowledge_base_busy"
                for call in (
                    DocumentService(session, settings=settings).request_reparse(kb_id, doc1_id),
                    DocumentService(session, settings=settings).request_reindex(kb_id, doc1_id),
                    DocumentService(session, settings=settings).request_delete(kb_id, doc1_id),
                ):
                    with pytest.raises(AppError) as m_err:
                        await call
                    assert m_err.value.status_code == 409

                kb = await session.get(KnowledgeBase, kb_id)
                doc1 = await session.get(Document, doc1_id)
                assert kb is not None and doc1 is not None
                for ttype, handler in (
                    (TaskType.reparse, handle_reparse),
                    (TaskType.reindex, handle_reindex),
                    (TaskType.rebuild, handle_rebuild),
                ):
                    task = LifecycleTask(
                        knowledge_base_id=kb_id,
                        document_id=doc1_id if ttype != TaskType.rebuild else None,
                        task_type=ttype,
                        payload={"requested_by": "test"},
                    )
                    session.add(task)
                    await session.commit()
                    ctx = TaskExecutionContext(
                        task=task,
                        kb_repo=KnowledgeBaseRepository(session),
                        doc_repo=DocumentRepository(session),
                        task_repo=TaskRepository(session),
                        settings=settings,
                    )
                    res = await handler(ctx)
                    assert res.success is False
                    assert res.error_code == "knowledge_base_busy"

            # Simulate candidate entering ready while active is still None
            boot = await client.post(
                f"/v1/knowledge-bases/{kb_id}/generations/bootstrap",
                headers=headers,
                json={},
            )
            assert boot.status_code == 202
            boot_body = boot.json()
            cand_id = boot_body["candidate_generation_id"]
            job_id = boot_body["job_id"]
            async with factory() as session:
                gen = await session.get(VectorIndexGeneration, cand_id)
                job = await session.get(UpdateJob, job_id)
                assert gen is not None and job is not None
                gen.status = VectorIndexGenerationStatus.ready
                job.status = UpdateJobStatus.ready
                await session.commit()

            # Under ready protection (active=None), stage_only, upload, delete staged, duplicate bootstrap -> 409
            r_stage_ready = await client.post(
                f"/v1/knowledge-bases/{kb_id}/documents?stage_only=true",
                headers=headers,
                files={"file": ("m2.pdf", _pdf_bytes("Extra staged under ready"), "application/pdf")},
            )
            assert r_stage_ready.status_code == 409
            assert r_stage_ready.json()["code"] == "knowledge_base_busy"

            r_up_ready = await client.post(
                f"/v1/knowledge-bases/{kb_id}/documents",
                headers=headers,
                files={"file": ("m1.pdf", pdf1, "application/pdf")},
            )
            assert r_up_ready.status_code == 409
            assert r_up_ready.json()["code"] == "knowledge_base_busy"

            r_del_ready = await client.delete(
                f"/v1/knowledge-bases/{kb_id}/documents/{doc1_id}",
                headers=headers,
            )
            assert r_del_ready.status_code == 409
            assert r_del_ready.json()["code"] == "knowledge_base_busy"

            r_boot_ready = await client.post(
                f"/v1/knowledge-bases/{kb_id}/generations/bootstrap",
                headers=headers,
                json={},
            )
            assert r_boot_ready.status_code == 409
            assert r_boot_ready.json()["code"] == "knowledge_base_busy"

            # Cancel releases the ready blocker cleanly
            cancel_resp = await client.post(
                f"/v1/knowledge-bases/{kb_id}/update-jobs/{job_id}/cancel",
                headers=headers,
            )
            assert cancel_resp.status_code == 200
            r_stage_after_cancel = await client.post(
                f"/v1/knowledge-bases/{kb_id}/documents?stage_only=true",
                headers=headers,
                files={"file": ("m2.pdf", _pdf_bytes("Staged after cancel"), "application/pdf")},
            )
            assert r_stage_after_cancel.status_code == 202
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_bootstrap_resume_rejects_stale_or_changed_corpus_before_mutating_state(
    isolated_env,
) -> None:
    """Any corpus/file/competing/cancel mismatch causes 409 without mutating retry_count, status or candidate."""
    engine, factory, _settings, _qdrant, _data_root, _tmp = isolated_env
    kb_id = await _init_schema_and_kb(engine, factory)
    try:
        async with factory() as session:
            svc = IncrementalUpdateService(session)
            s1 = await svc.stage_document(
                kb_id, original_file_name="a.pdf", content=_pdf_bytes("Doc A")
            )
            s2 = await svc.stage_document(
                kb_id, original_file_name="b.pdf", content=_pdf_bytes("Doc B")
            )
            enq = await svc.bootstrap_kb(kb_id, execute=False)
            job_id = enq["job_id"]
            # Attach a prior failed candidate generation & set job to failed
            failed_gen = VectorIndexGeneration(
                knowledge_base_id=kb_id,
                backend="qdrant",
                generation="g-failed-prev",
                workspace_path="unused",
                collections={"chunks": "c1", "entities": "e1", "relationships": "r1"},
                document_manifest_hash="dm",
                child_chunks_manifest_hash="cm",
                embedding_config_hash="em",
                chunking_config_hash="ck",
                status=VectorIndexGenerationStatus.building,
            )
            session.add(failed_gen)
            await session.flush()
            job = await session.get(UpdateJob, job_id)
            assert job is not None
            job.status = UpdateJobStatus.failed
            job.candidate_generation_id = failed_gen.id
            job.retry_count = 1
            await session.commit()

            def _snapshot_invariant(j: UpdateJob, g: VectorIndexGeneration) -> tuple[int, UpdateJobStatus, str | None, VectorIndexGenerationStatus]:
                return (j.retry_count, j.status, j.candidate_generation_id, g.status)

            baseline = _snapshot_invariant(job, failed_gen)

            # Case 1: +1 extra staged document
            s3 = await svc.stage_document(
                kb_id, original_file_name="c.pdf", content=_pdf_bytes("Doc C extra")
            )
            with pytest.raises(AppError) as e1:
                await svc.resume_job(kb_id, job_id)
            assert e1.value.status_code == 409
            await session.refresh(job)
            await session.refresh(failed_gen)
            assert _snapshot_invariant(job, failed_gen) == baseline

            # Clean extra doc3 back -> Case 2: -1 staged document
            await svc.delete_document(kb_id, s3["document_id"])
            await svc.delete_document(kb_id, s2["document_id"])
            with pytest.raises(AppError) as e2:
                await svc.resume_job(kb_id, job_id)
            assert e2.value.status_code == 409
            await session.refresh(job)
            await session.refresh(failed_gen)
            assert _snapshot_invariant(job, failed_gen) == baseline

            # Restore s2 via replacement (version bumped to 2 -> binding version/hash mismatch)
            await svc.stage_document(
                kb_id, original_file_name="b.pdf", content=_pdf_bytes("Doc B replaced")
            )
            with pytest.raises(AppError) as e3:
                await svc.resume_job(kb_id, job_id)
            assert e3.value.status_code == 409
            await session.refresh(job)
            await session.refresh(failed_gen)
            assert _snapshot_invariant(job, failed_gen) == baseline

            # Reset s2 back to exact original version/hash via DB + verify disk PDF tamper check
            d2 = await session.get(Document, s2["document_id"])
            assert d2 is not None
            orig_b = _pdf_bytes("Doc B")
            d2.version = 1
            d2.file_hash = hashlib.sha256(orig_b).hexdigest()
            pdf_b_path = resolve_registered_pdf(
                d2.file_path, kb_id=kb_id, stored_file_name=d2.stored_file_name, file_hash=d2.file_hash
            )
            pdf_b_path.write_bytes(_pdf_bytes("Tampered bytes on disk!"))
            await session.commit()
            with pytest.raises(AppError) as e3_disk:
                await svc.resume_job(kb_id, job_id)
            assert e3_disk.value.status_code == 409
            await session.refresh(job)
            await session.refresh(failed_gen)
            assert _snapshot_invariant(job, failed_gen) == baseline
            # Restore valid PDF bytes
            pdf_b_path.write_bytes(orig_b)

            # Case 4: competing active job present
            competing = await UpdateJobRepository(session).create(
                knowledge_base_id=kb_id,
                operation=UpdateOperation.reindex,
                status=UpdateJobStatus.pending,
                created_by="rival",
            )
            await session.commit()
            with pytest.raises(AppError) as e4:
                await svc.resume_job(kb_id, job_id)
            assert e4.value.status_code == 409
            assert e4.value.code == "knowledge_base_busy"
            await session.refresh(job)
            await session.refresh(failed_gen)
            assert _snapshot_invariant(job, failed_gen) == baseline

            # Case 5: cancelled job cannot resume
            competing.status = UpdateJobStatus.cancelled
            job.status = UpdateJobStatus.cancelled
            await session.commit()
            cancelled_baseline = _snapshot_invariant(job, failed_gen)
            with pytest.raises(AppError) as e5:
                await svc.resume_job(kb_id, job_id)
            assert e5.value.status_code == 409
            await session.refresh(job)
            await session.refresh(failed_gen)
            assert _snapshot_invariant(job, failed_gen) == cancelled_baseline
            assert s1["document_id"]
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_two_independent_sessions_concurrency_upload_resume_and_bootstrap(
    isolated_env,
) -> None:
    """Two independent DB sessions serialize via KB lease: upload vs bootstrap, resume vs bootstrap, bootstrap vs bootstrap."""
    engine, factory, _settings, _qdrant, _data_root, _tmp = isolated_env
    kb_id = await _init_schema_and_kb(engine, factory)
    try:
        # Prepare staged corpus in its own session
        async with factory() as setup_session:
            svc = IncrementalUpdateService(setup_session)
            await svc.stage_document(kb_id, original_file_name="m1.pdf", content=_pdf_bytes("M1 conc"))
            await svc.stage_document(kb_id, original_file_name="m2.pdf", content=_pdf_bytes("M2 conc"))

        # 1) Two independent sessions: ordinary add_document vs bootstrap_kb
        # Synchronize via a gate inside parse so session A genuinely holds execution lease when session B attempts
        parse_entered = asyncio.Event()
        release_parse = asyncio.Event()

        async def _slow_parse(self, kb, doc, *, policy, chunker_config, artifact_dir=None, **_kw):
            parse_entered.set()
            await release_parse.wait()
            return await IncrementalUpdateService._parse_document_with_policy_orig(
                self, kb, doc, policy=policy, chunker_config=chunker_config, artifact_dir=artifact_dir, **_kw
            )

        IncrementalUpdateService._parse_document_with_policy_orig = IncrementalUpdateService._parse_document_with_policy

        async def _gated_parse(self, kb, doc, **kwargs):
            parse_entered.set()
            await asyncio.wait_for(release_parse.wait(), timeout=5.0)
            return await IncrementalUpdateService._parse_document_with_policy_orig(self, kb, doc, **kwargs)

        try:
            IncrementalUpdateService._parse_document_with_policy = _gated_parse

            async def _run_bootstrap_a():
                async with factory() as s_a:
                    return await IncrementalUpdateService(s_a).bootstrap_kb(kb_id)

            async def _run_upload_b():
                await asyncio.wait_for(parse_entered.wait(), timeout=5.0)
                async with factory() as s_b:
                    return await IncrementalUpdateService(s_b).add_document(
                        kb_id, original_file_name="m1.pdf", content=_pdf_bytes("M1 conc")
                    )

            task_a = asyncio.create_task(_run_bootstrap_a())
            task_b = asyncio.create_task(_run_upload_b())
            res_b = await asyncio.gather(task_b, return_exceptions=True)
            assert isinstance(res_b[0], AppError)
            assert res_b[0].status_code == 409
            assert res_b[0].code == "knowledge_base_busy"
            release_parse.set()
            boot_ok = await task_a
            assert boot_ok["status"] == "candidate_built"
        finally:
            IncrementalUpdateService._parse_document_with_policy = (
                IncrementalUpdateService._parse_document_with_policy_orig
            )
            delattr(IncrementalUpdateService, "_parse_document_with_policy_orig")

        # Cancel boot_ok job to clear KB for scenarios (2) & (3), keeping one failed job for resume test
        async with factory() as clean_session:
            job_id_1 = boot_ok["job_id"]
            j1 = await clean_session.get(UpdateJob, job_id_1)
            assert j1 is not None
            j1.status = UpdateJobStatus.failed
            j1.candidate_generation_id = None
            await clean_session.commit()

        # 2) Two independent sessions: old bootstrap resume_job vs new bootstrap_kb
        parse_entered.clear()
        release_parse.clear()
        IncrementalUpdateService._parse_document_with_policy_orig = IncrementalUpdateService._parse_document_with_policy

        async def _gated_parse2(self, kb, doc, **kwargs):
            parse_entered.set()
            await asyncio.wait_for(release_parse.wait(), timeout=5.0)
            return await IncrementalUpdateService._parse_document_with_policy_orig(self, kb, doc, **kwargs)

        try:
            IncrementalUpdateService._parse_document_with_policy = _gated_parse2

            async def _resume_a():
                async with factory() as s_a:
                    return await IncrementalUpdateService(s_a).resume_job(kb_id, job_id_1)

            async def _bootstrap_b():
                await asyncio.wait_for(parse_entered.wait(), timeout=5.0)
                async with factory() as s_b:
                    return await IncrementalUpdateService(s_b).bootstrap_kb(kb_id)

            res_a, res_b2 = await asyncio.gather(
                _resume_a(),
                _run_after_wait(parse_entered, release_parse, _bootstrap_b),
                return_exceptions=True,
            )
            assert not isinstance(res_a, Exception)
            assert isinstance(res_b2, AppError)
            assert res_b2.status_code == 409
            assert res_b2.code == "knowledge_base_busy"
        finally:
            IncrementalUpdateService._parse_document_with_policy = (
                IncrementalUpdateService._parse_document_with_policy_orig
            )
            delattr(IncrementalUpdateService, "_parse_document_with_policy_orig")

        # Cancel job_1 so scenario (3) tests two fresh concurrent bootstrap_kb sessions racing at the lease boundary
        async with factory() as clean_session:
            await IncrementalUpdateService(clean_session).cancel_job(kb_id, job_id_1)

        # 3) Two independent sessions calling bootstrap_kb concurrently
        async def _boot_race_1():
            async with factory() as s1:
                return await IncrementalUpdateService(s1).bootstrap_kb(kb_id)

        async def _boot_race_2():
            async with factory() as s2:
                return await IncrementalUpdateService(s2).bootstrap_kb(kb_id)

        outcomes = await asyncio.gather(_boot_race_1(), _boot_race_2(), return_exceptions=True)
        successes = [o for o in outcomes if not isinstance(o, Exception)]
        failures = [o for o in outcomes if isinstance(o, Exception)]
        assert len(successes) == 1
        assert len(failures) == 1
        assert isinstance(failures[0], AppError)
        assert failures[0].status_code == 409
        assert failures[0].code == "knowledge_base_busy"
        async with factory() as verify_session:
            active_jobs = [
                j
                for j in await UpdateJobRepository(verify_session).list_by_kb(kb_id)
                if j.status != UpdateJobStatus.cancelled
            ]
            assert len(active_jobs) == 1
            assert active_jobs[0].id == successes[0]["job_id"]
    finally:
        await engine.dispose()


async def _run_after_wait(entered: asyncio.Event, release: asyncio.Event, coro_fn):
    try:
        return await coro_fn()
    finally:
        release.set()


@pytest.mark.asyncio
async def test_bootstrap_attempt_artifacts_failure_cleanup_resume_replace_and_cancel(
    isolated_env,
    monkeypatch,
) -> None:
    """Verify per-doc attempt artifacts, full attempt cleanup on 2nd-doc failure & cancel, resume & replace recovery."""
    engine, factory, _settings, _qdrant, _data_root, _tmp = isolated_env
    kb_id = await _init_schema_and_kb(engine, factory)
    try:
        pdf1 = _pdf_bytes("First manual ok content.")
        pdf2_bad = _pdf_bytes("Second manual failing initially.")
        pdf2_good = _pdf_bytes("Second manual fixed content.")

        async with factory() as session:
            svc = IncrementalUpdateService(session)
            s1 = await svc.stage_document(kb_id, original_file_name="m1.pdf", content=pdf1)
            s2 = await svc.stage_document(kb_id, original_file_name="m2.pdf", content=pdf2_bad)
            doc1_id = s1["document_id"]
            doc2_id = s2["document_id"]

            # 1) 2nd-doc parse fails -> no candidate created, attempts/{job}/{attempt} deleted, staged rows/PDFs intact
            orig_parse = IncrementalUpdateService._parse_document_with_policy
            calls_seen: list[str] = []

            async def _fail_on_second(self, kb, doc, **kwargs):
                calls_seen.append(doc.id)
                if len(calls_seen) == 2:
                    raise RuntimeError("simulated second doc MinerU parse crash")
                return await orig_parse(self, kb, doc, **kwargs)

            monkeypatch.setattr(IncrementalUpdateService, "_parse_document_with_policy", _fail_on_second)
            with pytest.raises(RuntimeError, match="simulated second doc"):
                await svc.bootstrap_kb(kb_id)
            monkeypatch.setattr(IncrementalUpdateService, "_parse_document_with_policy", orig_parse)

            jobs = await UpdateJobRepository(session).list_by_kb(kb_id)
            assert len(jobs) == 1
            failed_job = jobs[0]
            assert failed_job.status == UpdateJobStatus.failed
            assert failed_job.candidate_generation_id is None
            assert (await session.execute(select(VectorIndexGeneration).where(VectorIndexGeneration.knowledge_base_id == kb_id))).scalars().all() == []
            assert not kb_parsed_attempt_root(kb_id, failed_job.id, failed_job.attempt).exists()
            for did in (doc1_id, doc2_id):
                d = await session.get(Document, did)
                assert d is not None
                assert d.status == DocumentStatus.uploaded
                assert d.is_active is False
                assert d.index_status == BOOTSTRAP_STAGED_INDEX_STATUS
                assert resolve_registered_pdf(
                    d.file_path, kb_id=kb_id, stored_file_name=d.stored_file_name, file_hash=d.file_hash
                ).is_file()

            # 2a) Transient failure with unchanged staged docs -> resume_job succeeds & registers both refs
            resumed = await svc.resume_job(kb_id, failed_job.id)
            assert resumed["status"] == "candidate_built"
            await session.refresh(failed_job)
            refs = (failed_job.checkpoint or {}).get("parsed_artifact_references") or {}
            assert set(refs) == {doc1_id, doc2_id}
            for did, ref in refs.items():
                assert ref["attempt"] == failed_job.attempt
                assert ref["document_id"] == did
                assert ref["job_id"] == failed_job.id

            # Cancel first candidate so we can also test cancel-mid-parse + replace-and-new-bootstrap
            await svc.cancel_job(kb_id, failed_job.id)

            # 2b) Mid-flight cancellation during 2nd doc parse
            async def _cancel_on_second(self, kb, doc, **kwargs):
                if doc.id == doc2_id:
                    raise MinerUCancelledError("cancelled during doc2 parse")
                return await orig_parse(self, kb, doc, **kwargs)

            monkeypatch.setattr(IncrementalUpdateService, "_parse_document_with_policy", _cancel_on_second)
            with pytest.raises(MinerUCancelledError):
                await svc.bootstrap_kb(kb_id)
            monkeypatch.setattr(IncrementalUpdateService, "_parse_document_with_policy", orig_parse)

            jobs = await UpdateJobRepository(session).list_by_kb(kb_id)
            cancelled_job = jobs[0]
            assert cancelled_job.status == UpdateJobStatus.cancelled
            assert cancelled_job.candidate_generation_id is None
            assert not kb_parsed_attempt_root(kb_id, cancelled_job.id, cancelled_job.attempt).exists()

            # 2c) Replace staged doc2 cleanly (delete + stage_only new) then run fresh bootstrap
            await svc.delete_document(kb_id, doc2_id)
            s2_new = await svc.stage_document(kb_id, original_file_name="m2_fixed.pdf", content=pdf2_good)
            built = await svc.bootstrap_kb(kb_id)
            assert built["status"] == "candidate_built"
            final_job = await UpdateJobRepository(session).get(built["job_id"])
            assert final_job is not None
            final_refs = (final_job.checkpoint or {}).get("parsed_artifact_references") or {}
            assert set(final_refs) == {doc1_id, s2_new["document_id"]}
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_public_http_bootstrap_e2e_original_g1_admission_reversed_suite_and_query_switch(
    isolated_env,
    monkeypatch,
) -> None:
    """Full public HTTP E2E without overriding resolve_validation_policy: single=BLOCKED, two+reversed=ADMITTED, query 503->200."""
    engine, factory, settings, _qdrant, _data_root, tmp_path = isolated_env
    kb_id = await _init_schema_and_kb(engine, factory)
    app = create_app()
    app.state.admin_api_key = "test-admin-secret"
    app.state.service_api_key = "test-service-secret"
    runtime_mgr = KnowledgeBaseRuntimeManager(
        service_factory=lambda s: _OfflineFrozenQueryRuntime(s)
    )
    app.state.runtime_manager = runtime_mgr
    app.state.resolved_settings = settings
    headers = {"Authorization": "Bearer test-admin-secret"}

    # Route CanonicalValidationRunner HTTP calls directly to the FastAPI app via ASGITransport
    def _asgi_async_client(**_kw):
        return httpx.AsyncClient(
            transport=ASGITransport(app=app),
            base_url=settings.validation_base_url,
        )

    monkeypatch.setattr(
        "industrial_rag.services.canonical_validation_runner.AsyncClient",
        _asgi_async_client,
    )

    manual_a_lines = [f"Q{i + 1:02d}: Pump pressure nominal limit is {100 + i} kPa." for i in range(9)]
    manual_b_lines = [f"Q{i + 10:02d}: Valve torque threshold is {200 + i} Nm." for i in range(9)]
    pdf_a = _pdf_bytes("\n".join(manual_a_lines))
    pdf_b = _pdf_bytes("\n".join(manual_b_lines))

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # Step A: Single-manual bootstrap still hits original G1 gate BLOCKED (13/18, INSUFFICIENT_ACCEPTANCE_DATA)
            s_only = await client.post(
                f"/v1/knowledge-bases/{kb_id}/documents?stage_only=true",
                headers=headers,
                files={"file": ("2196-ANSI-Manual-Chinese.pdf", _pdf_bytes("2196 only content."), "application/pdf")},
            )
            assert s_only.status_code == 202
            boot_single = await client.post(
                f"/v1/knowledge-bases/{kb_id}/generations/bootstrap",
                headers=headers,
                json={},
            )
            assert boot_single.status_code == 202
            single_gen_id = boot_single.json()["candidate_generation_id"]
            val_single = await client.post(
                f"/v1/knowledge-bases/{kb_id}/generations/{single_gen_id}/validate",
                headers=headers,
                json={},
            )
            assert val_single.status_code == 200
            val_single_body = val_single.json()
            assert val_single_body["passed"] is False
            assert val_single_body["outcome"] == "BLOCKED"
            assert val_single_body["admission"] == "INSUFFICIENT_ACCEPTANCE_DATA"
            assert val_single_body["gates"]["acceptance_data"]["detail"]["positive_count"] == 13
            # Cancel & delete single-manual test doc before full two-manual bootstrap
            await client.post(
                f"/v1/knowledge-bases/{kb_id}/update-jobs/{boot_single.json()['job_id']}/cancel",
                headers=headers,
            )
            await client.delete(
                f"/v1/knowledge-bases/{kb_id}/documents/{s_only.json()['document_id']}",
                headers=headers,
            )

            # Step B: Stage two manuals -> /generations/bootstrap
            st_a = await client.post(
                f"/v1/knowledge-bases/{kb_id}/documents?stage_only=true",
                headers=headers,
                files={"file": ("manual_a.pdf", pdf_a, "application/pdf")},
            )
            st_b = await client.post(
                f"/v1/knowledge-bases/{kb_id}/documents?stage_only=true",
                headers=headers,
                files={"file": ("manual_b.pdf", pdf_b, "application/pdf")},
            )
            assert st_a.status_code == 202 and st_b.status_code == 202
            doc_a_id = st_a.json()["document_id"]
            doc_b_id = st_b.json()["document_id"]

            boot = await client.post(
                f"/v1/knowledge-bases/{kb_id}/generations/bootstrap",
                headers=headers,
                json={},
            )
            assert boot.status_code == 202
            boot_body = boot.json()
            cand_id = boot_body["candidate_generation_id"]
            cand_token = boot_body["candidate_generation"]

            # Before Promote -> formal /query returns 503 INDEX_NOT_READY
            q_before = await client.post(
                f"/v1/knowledge-bases/{kb_id}/query",
                json={"query": manual_a_lines[0]},
            )
            assert q_before.status_code == 503
            assert q_before.json()["code"] == "INDEX_NOT_READY"

            # Inspect frozen manifest & build REVERSED-order approved suite
            async with factory() as session:
                gen = await session.get(VectorIndexGeneration, cand_id)
                assert gen is not None
                ws = resolve_generation_workspace(gen.workspace_path, kb_id=kb_id, generation=cand_token)
                manifest = load_generation_manifest(
                    ws,
                    expected_generation_id=cand_token,
                    expected_child_manifest_hash=gen.child_chunks_manifest_hash,
                )
                evidence = generation_artifact_evidence(
                    ws,
                    expected_generation_id=cand_token,
                    expected_child_manifest_hash=gen.child_chunks_manifest_hash,
                )
                manifest_docs = [
                    {
                        "document_name": d["document_name"],
                        "file_hash": d["file_hash"],
                        "document_version": d["document_version"],
                    }
                    for d in manifest.documents
                ]
                chunks_by_name: dict[str, list[dict[str, Any]]] = {}
                for rec in evidence.records:
                    chunks_by_name.setdefault(str(rec["document_name"]), []).append(rec)

            reversed_docs = list(reversed(manifest_docs))
            reversed_sha = _build_two_manual_approved_suite(
                tmp_path,
                docs_for_manifest=reversed_docs,
                chunks_by_doc_name=chunks_by_name,
                monkeypatch=monkeypatch,
                suite_id="two-manuals-reversed",
            )

            # Reversed-order approved suite passes original G1 thresholds & admission cleanly
            val_ok = await client.post(
                f"/v1/knowledge-bases/{kb_id}/generations/{cand_id}/validate",
                headers=headers,
                json={"suite_id": "two-manuals-reversed", "suite_sha256": reversed_sha},
            )
            assert val_ok.status_code == 200
            val_ok_body = val_ok.json()
            failed_gates = {
                k: v for k, v in val_ok_body["gates"].items() if not v.get("passed")
            }
            assert val_ok_body["passed"] is True, {
                "admission": val_ok_body.get("admission"),
                "failed_gates": failed_gates,
            }
            assert val_ok_body["outcome"] == "PASSED"
            assert val_ok_body["admission"] == "ADMITTED"

            # Tampering doc hash or version in approved suite still blocks with SUITE_CORPUS_CHANGED
            for idx_mod, mut_field in enumerate(("file_hash", "document_version")):
                bad_docs = [dict(d) for d in reversed_docs]
                if mut_field == "file_hash":
                    bad_docs[0]["file_hash"] = "f" * 64
                else:
                    bad_docs[0]["document_version"] = int(bad_docs[0]["document_version"]) + 9
                bad_sha = _build_two_manual_approved_suite(
                    tmp_path,
                    docs_for_manifest=bad_docs,
                    chunks_by_doc_name=chunks_by_name,
                    monkeypatch=monkeypatch,
                    suite_id=f"two-manuals-tamper-{idx_mod}",
                )
                val_bad = await client.post(
                    f"/v1/knowledge-bases/{kb_id}/generations/{cand_id}/validate",
                    headers=headers,
                    json={"suite_id": f"two-manuals-tamper-{idx_mod}", "suite_sha256": bad_sha},
                )
                assert val_bad.status_code == 200
                bad_body = val_bad.json()
                assert bad_body["passed"] is False
                assert bad_body["outcome"] == "BLOCKED"
                reasons = bad_body["gates"]["acceptance_data"]["detail"]["reasons"]
                assert "SUITE_CORPUS_CHANGED" in reasons

            # Re-validate with valid suite so candidate transitions back to ready before promote
            _build_two_manual_approved_suite(
                tmp_path,
                docs_for_manifest=reversed_docs,
                chunks_by_doc_name=chunks_by_name,
                monkeypatch=monkeypatch,
                suite_id="two-manuals-reversed",
            )
            val_final = await client.post(
                f"/v1/knowledge-bases/{kb_id}/generations/{cand_id}/validate",
                headers=headers,
                json={"suite_id": "two-manuals-reversed", "suite_sha256": reversed_sha},
            )
            assert val_final.status_code == 200 and val_final.json()["passed"] is True

            # Step C: Promote -> activates ONLY frozen bootstrap docs -> /query returns 200
            promoted = await client.post(
                f"/v1/knowledge-bases/{kb_id}/generations/{cand_id}/promote",
                headers=headers,
            )
            assert promoted.status_code == 200
            assert promoted.json()["status"] == "promoted"
            assert promoted.json()["active_generation_id"] == cand_id

            async with factory() as session:
                for did in (doc_a_id, doc_b_id):
                    d = await session.get(Document, did)
                    assert d is not None
                    assert d.is_active is True
                    assert d.status == DocumentStatus.indexed
                    assert d.index_status == "done"
                    assert d.parse_status == "done"
                old_deleted = await session.get(Document, s_only.json()["document_id"])
                assert old_deleted is not None and old_deleted.is_active is False

            q_after = await client.post(
                f"/v1/knowledge-bases/{kb_id}/query",
                json={"query": manual_a_lines[0]},
            )
            assert q_after.status_code == 200
            q_body = q_after.json()
            assert q_body["generation_id"] == cand_id
            assert q_body["citations"]
            assert q_body["citations"][0]["generation_id"] == cand_id
    finally:
        await runtime_mgr.close_all()
        await engine.dispose()


@pytest.mark.asyncio
async def test_two_independent_sessions_ordinary_resume_vs_bootstrap_both_orders(
    isolated_env,
) -> None:
    """Two independent DB sessions share the KB write lease for ordinary resume vs bootstrap in both orders."""
    engine, factory, _settings, _qdrant, _data_root, _tmp = isolated_env
    kb_id = await _init_schema_and_kb(engine, factory)
    try:
        # Prepare two staged bootstrap docs + an old interrupted ordinary add job with a valid source doc
        old_pdf = _pdf_bytes("Old ordinary interrupted manual content.")
        async with factory() as setup_session:
            svc = IncrementalUpdateService(setup_session)
            await svc.stage_document(kb_id, original_file_name="m1.pdf", content=_pdf_bytes("Boot M1"))
            await svc.stage_document(kb_id, original_file_name="m2.pdf", content=_pdf_bytes("Boot M2"))

            old_hash = hashlib.sha256(old_pdf).hexdigest()
            old_stored = f"old_ord_{old_hash[:8]}.pdf"
            from industrial_rag.storage_layout import document_stored_path

            old_path = document_stored_path(kb_id, old_stored)
            old_path.parent.mkdir(parents=True, exist_ok=True)
            old_path.write_bytes(old_pdf)
            old_doc = await DocumentRepository(setup_session).create(
                knowledge_base_id=kb_id,
                original_file_name="old_ord.pdf",
                logical_name="old_ord.pdf",
                stored_file_name=old_stored,
                file_path=str(old_path),
                file_hash=old_hash,
                file_size=len(old_pdf),
                status=DocumentStatus.uploaded,
                is_active=False,
                index_status="pending",
            )
            old_cand = VectorIndexGeneration(
                knowledge_base_id=kb_id,
                backend="qdrant",
                generation="g-old-ord",
                workspace_path="unused",
                collections={"chunks": "co", "entities": "eo", "relationships": "ro"},
                document_manifest_hash="dm",
                child_chunks_manifest_hash="cm",
                embedding_config_hash="em",
                chunking_config_hash="ck",
                status=VectorIndexGenerationStatus.building,
            )
            setup_session.add(old_cand)
            await setup_session.flush()
            old_job = await UpdateJobRepository(setup_session).create(
                knowledge_base_id=kb_id,
                operation=UpdateOperation.add,
                document_id=old_doc.id,
                candidate_generation_id=old_cand.id,
                status=UpdateJobStatus.failed,
                retry_count=1,
                created_by="prior-run",
            )
            old_job_id = old_job.id
            old_cand_id = old_cand.id
            await setup_session.commit()

        # Order A: new bootstrap wins first; concurrent old ordinary resume gets 409 without mutating state
        parse_entered = asyncio.Event()
        release_parse = asyncio.Event()
        IncrementalUpdateService._parse_document_with_policy_orig = (
            IncrementalUpdateService._parse_document_with_policy
        )

        async def _gated_parse_a(self, kb, doc, **kwargs):
            parse_entered.set()
            await asyncio.wait_for(release_parse.wait(), timeout=5.0)
            return await IncrementalUpdateService._parse_document_with_policy_orig(
                self, kb, doc, **kwargs
            )

        try:
            IncrementalUpdateService._parse_document_with_policy = _gated_parse_a

            async def _boot_a():
                async with factory() as s_a:
                    return await IncrementalUpdateService(s_a).bootstrap_kb(kb_id)

            async def _resume_b():
                await asyncio.wait_for(parse_entered.wait(), timeout=5.0)
                async with factory() as s_b:
                    return await IncrementalUpdateService(s_b).resume_job(kb_id, old_job_id)

            res_boot_a, res_resume_b = await asyncio.gather(
                _boot_a(),
                _run_after_wait(parse_entered, release_parse, _resume_b),
                return_exceptions=True,
            )
            assert not isinstance(res_boot_a, Exception)
            assert res_boot_a["status"] == "candidate_built"
            assert isinstance(res_resume_b, AppError)
            assert res_resume_b.status_code == 409
            assert res_resume_b.code == "knowledge_base_busy"
        finally:
            IncrementalUpdateService._parse_document_with_policy = (
                IncrementalUpdateService._parse_document_with_policy_orig
            )
            delattr(IncrementalUpdateService, "_parse_document_with_policy_orig")

        async with factory() as check_session:
            j_after = await check_session.get(UpdateJob, old_job_id)
            c_after = await check_session.get(VectorIndexGeneration, old_cand_id)
            assert j_after is not None and c_after is not None
            assert j_after.status == UpdateJobStatus.failed
            assert j_after.retry_count == 1
            assert j_after.candidate_generation_id == old_cand_id
            assert c_after.status == VectorIndexGenerationStatus.building

        # Also verify post-commit ready bootstrap job rejects ordinary resume inside lease without mutating state
        boot_job_id = res_boot_a["job_id"]
        async with factory() as cancel_session:
            await IncrementalUpdateService(cancel_session).cancel_job(kb_id, boot_job_id)

        # Order B: old ordinary resume wins first; concurrent new bootstrap gets 409 and no bootstrap job created
        parse_entered.clear()
        release_parse.clear()
        IncrementalUpdateService._parse_document_with_policy_orig = (
            IncrementalUpdateService._parse_document_with_policy
        )

        async def _gated_parse_b(self, kb, doc, **kwargs):
            parse_entered.set()
            await asyncio.wait_for(release_parse.wait(), timeout=5.0)
            return await IncrementalUpdateService._parse_document_with_policy_orig(
                self, kb, doc, **kwargs
            )

        try:
            IncrementalUpdateService._parse_document_with_policy = _gated_parse_b

            async def _resume_a2():
                async with factory() as s_a:
                    return await IncrementalUpdateService(s_a).resume_job(kb_id, old_job_id)

            async def _boot_b2():
                await asyncio.wait_for(parse_entered.wait(), timeout=5.0)
                async with factory() as s_b:
                    return await IncrementalUpdateService(s_b).bootstrap_kb(kb_id)

            res_resume_a2, res_boot_b2 = await asyncio.gather(
                _resume_a2(),
                _run_after_wait(parse_entered, release_parse, _boot_b2),
                return_exceptions=True,
            )
            assert not isinstance(res_resume_a2, Exception)
            assert res_resume_a2["status"] == "candidate_built"
            assert isinstance(res_boot_b2, AppError)
            assert res_boot_b2.status_code == 409
            assert res_boot_b2.code == "knowledge_base_busy"
        finally:
            IncrementalUpdateService._parse_document_with_policy = (
                IncrementalUpdateService._parse_document_with_policy_orig
            )
            delattr(IncrementalUpdateService, "_parse_document_with_policy_orig")

        async with factory() as verify_session:
            j_final = await verify_session.get(UpdateJob, old_job_id)
            assert j_final is not None
            assert j_final.retry_count == 2
            non_cancelled_boots = [
                j
                for j in await UpdateJobRepository(verify_session).list_by_kb(kb_id)
                if j.id != old_job_id and j.status != UpdateJobStatus.cancelled
            ]
            assert non_cancelled_boots == []
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_active_kb_with_ready_candidate_preserves_upload_reindex_and_lifecycle_behavior(
    isolated_env,
) -> None:
    """Active KB with an unpromoted ready candidate preserves no_change on duplicate upload, reindex & LifecycleTask."""
    engine, factory, settings, _qdrant, _data_root, _tmp = isolated_env
    kb_id = await _init_schema_and_kb(engine, factory)
    app = create_app()
    app.state.admin_api_key = "test-admin-secret"
    app.state.service_api_key = "test-service-secret"
    headers = {"Authorization": "Bearer test-admin-secret"}
    active_pdf = _pdf_bytes("Existing active KB manual v1.")
    cand2_pdf = _pdf_bytes("Second update producing ready candidate.")

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # 1) Establish an active KB with active_pdf
            b1 = await client.post(
                f"/v1/knowledge-bases/{kb_id}/documents",
                headers=headers,
                files={"file": ("active.pdf", active_pdf, "application/pdf")},
            )
            assert b1.status_code == 202
            g1_id = b1.json()["candidate_generation_id"]
            async with factory() as session:
                svc = IncrementalUpdateService(session)
                g1 = await session.get(VectorIndexGeneration, g1_id)
                j1 = await session.get(UpdateJob, b1.json()["job_id"])
                assert g1 is not None and j1 is not None
                g1.status = VectorIndexGenerationStatus.active
                g1.activated_at = datetime.now(tz=UTC)
                kb_row = await session.get(KnowledgeBase, kb_id)
                assert kb_row is not None
                kb_row.active_vector_generation_id = g1.id
                await svc._apply_document_state(j1, active_now=True, generation=g1)
                await svc._job_repo.mark_promoted(j1.id, approved_by="test")
                await session.commit()

            # 2) Build a second ordinary candidate and advance it to READY (not yet promoted)
            b2 = await client.post(
                f"/v1/knowledge-bases/{kb_id}/documents",
                headers=headers,
                files={"file": ("cand2.pdf", cand2_pdf, "application/pdf")},
            )
            assert b2.status_code == 202
            g2_id = b2.json()["candidate_generation_id"]
            j2_id = b2.json()["job_id"]
            async with factory() as session:
                g2 = await session.get(VectorIndexGeneration, g2_id)
                j2 = await session.get(UpdateJob, j2_id)
                assert g2 is not None and j2 is not None
                g2.status = VectorIndexGenerationStatus.ready
                j2.status = UpdateJobStatus.ready
                await session.commit()

            # 3) Duplicate upload of active_pdf while active KB has an ordinary ready candidate -> 202 no_change
            dup_resp = await client.post(
                f"/v1/knowledge-bases/{kb_id}/documents",
                headers=headers,
                files={"file": ("active.pdf", active_pdf, "application/pdf")},
            )
            assert dup_resp.status_code == 202
            assert dup_resp.json()["status"] == "no_change"
            assert dup_resp.json()["document_id"] == b1.json()["document_id"]

            # 4) Ordinary reindex, DocumentService, and LifecycleTask are NOT blocked by ordinary active-KB ready
            async with factory() as session:
                reidx = await IncrementalUpdateService(session).reindex_kb(kb_id, execute=False)
                assert reidx["status"] == "pending"
                reidx_job = await session.get(UpdateJob, reidx["job_id"])
                assert reidx_job is not None
                reidx_job.status = UpdateJobStatus.cancelled
                await session.commit()

                active_doc_id = b1.json()["document_id"]
                reparse_req = await DocumentService(session, settings=settings).request_reparse(
                    kb_id, active_doc_id
                )
                assert reparse_req["status"] == "pending"

                t_reparse = LifecycleTask(
                    knowledge_base_id=kb_id,
                    document_id=active_doc_id,
                    task_type=TaskType.reparse,
                    payload={"requested_by": "active-ready-check"},
                )
                session.add(t_reparse)
                await session.commit()
                orig_execute_job = IncrementalUpdateService.execute_job
                IncrementalUpdateService.execute_job = (
                    lambda _self, _kb, jid, **_kw: asyncio.sleep(
                        0, result={"status": "candidate_built", "candidate_generation_id": "g-stub", "job_id": jid}
                    )
                )
                try:
                    ctx_reparse = TaskExecutionContext(
                        task=t_reparse,
                        kb_repo=KnowledgeBaseRepository(session),
                        doc_repo=DocumentRepository(session),
                        task_repo=TaskRepository(session),
                        settings=settings,
                    )
                    res_lc = await handle_reparse(ctx_reparse)
                    assert res_lc.success is True
                finally:
                    IncrementalUpdateService.execute_job = orig_execute_job
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_g1_manifest_comparison_enforces_raw_types_and_duplicates(
    isolated_env,
    monkeypatch,
) -> None:
    """G1 manifest comparison normalizes order only: rejects float version 1.9 and duplicate mismatches while keeping reversed order ADMITTED."""
    engine, factory, settings, _qdrant, _data_root, tmp_path = isolated_env
    kb_id = await _init_schema_and_kb(engine, factory)
    app = create_app()
    app.state.admin_api_key = "test-admin-secret"
    app.state.service_api_key = "test-service-secret"
    runtime_mgr = KnowledgeBaseRuntimeManager(
        service_factory=lambda s: _OfflineFrozenQueryRuntime(s)
    )
    app.state.runtime_manager = runtime_mgr
    app.state.resolved_settings = settings
    headers = {"Authorization": "Bearer test-admin-secret"}

    monkeypatch.setattr(
        "industrial_rag.services.canonical_validation_runner.AsyncClient",
        lambda **_kw: httpx.AsyncClient(
            transport=ASGITransport(app=app),
            base_url=settings.validation_base_url,
        ),
    )

    manual_a_lines = [f"Q{i + 1:02d}: Pump pressure nominal limit is {100 + i} kPa." for i in range(9)]
    manual_b_lines = [f"Q{i + 10:02d}: Valve torque threshold is {200 + i} Nm." for i in range(9)]

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            st_a = await client.post(
                f"/v1/knowledge-bases/{kb_id}/documents?stage_only=true",
                headers=headers,
                files={"file": ("manual_a.pdf", _pdf_bytes("\n".join(manual_a_lines)), "application/pdf")},
            )
            st_b = await client.post(
                f"/v1/knowledge-bases/{kb_id}/documents?stage_only=true",
                headers=headers,
                files={"file": ("manual_b.pdf", _pdf_bytes("\n".join(manual_b_lines)), "application/pdf")},
            )
            assert st_a.status_code == 202 and st_b.status_code == 202

            boot = await client.post(
                f"/v1/knowledge-bases/{kb_id}/generations/bootstrap",
                headers=headers,
                json={},
            )
            assert boot.status_code == 202
            cand_id = boot.json()["candidate_generation_id"]
            cand_token = boot.json()["candidate_generation"]

            async with factory() as session:
                gen = await session.get(VectorIndexGeneration, cand_id)
                assert gen is not None
                ws = resolve_generation_workspace(gen.workspace_path, kb_id=kb_id, generation=cand_token)
                manifest = load_generation_manifest(
                    ws,
                    expected_generation_id=cand_token,
                    expected_child_manifest_hash=gen.child_chunks_manifest_hash,
                )
                evidence = generation_artifact_evidence(
                    ws,
                    expected_generation_id=cand_token,
                    expected_child_manifest_hash=gen.child_chunks_manifest_hash,
                )
                manifest_docs = [
                    {
                        "document_name": d["document_name"],
                        "file_hash": d["file_hash"],
                        "document_version": d["document_version"],
                    }
                    for d in manifest.documents
                ]
                chunks_by_name: dict[str, list[dict[str, Any]]] = {}
                for rec in evidence.records:
                    chunks_by_name.setdefault(str(rec["document_name"]), []).append(rec)

            # 1) Non-integer float version (1.9) must be rejected with SUITE_CORPUS_CHANGED
            float_docs = [dict(d) for d in manifest_docs]
            float_docs[0]["document_version"] = 1.9
            float_sha = _build_two_manual_approved_suite(
                tmp_path,
                docs_for_manifest=float_docs,
                chunks_by_doc_name=chunks_by_name,
                monkeypatch=monkeypatch,
                suite_id="two-manuals-float-version",
            )
            val_float = await client.post(
                f"/v1/knowledge-bases/{kb_id}/generations/{cand_id}/validate",
                headers=headers,
                json={"suite_id": "two-manuals-float-version", "suite_sha256": float_sha},
            )
            assert val_float.status_code == 200
            float_body = val_float.json()
            assert float_body["passed"] is False
            assert float_body["outcome"] == "BLOCKED"
            assert float_body["admission"] == "INSUFFICIENT_ACCEPTANCE_DATA"
            assert "SUITE_CORPUS_CHANGED" in float_body["gates"]["acceptance_data"]["detail"]["reasons"]

            # 2) Duplicate entry in declared_documents is preserved (not collapsed into a set) and rejected
            dup_docs = [dict(manifest_docs[0]), dict(manifest_docs[0]), dict(manifest_docs[1])]
            dup_sha = _build_two_manual_approved_suite(
                tmp_path,
                docs_for_manifest=dup_docs,
                chunks_by_doc_name=chunks_by_name,
                monkeypatch=monkeypatch,
                suite_id="two-manuals-duplicate-entry",
            )
            val_dup = await client.post(
                f"/v1/knowledge-bases/{kb_id}/generations/{cand_id}/validate",
                headers=headers,
                json={"suite_id": "two-manuals-duplicate-entry", "suite_sha256": dup_sha},
            )
            assert val_dup.status_code == 200
            dup_body = val_dup.json()
            assert dup_body["passed"] is False
            assert dup_body["outcome"] == "BLOCKED"
            assert "SUITE_CORPUS_CHANGED" in dup_body["gates"]["acceptance_data"]["detail"]["reasons"]

            # 3) Same exact corpus in REVERSED order still passes with original G1 thresholds
            rev_docs = list(reversed(manifest_docs))
            rev_sha = _build_two_manual_approved_suite(
                tmp_path,
                docs_for_manifest=rev_docs,
                chunks_by_doc_name=chunks_by_name,
                monkeypatch=monkeypatch,
                suite_id="two-manuals-reversed-valid",
            )
            val_rev = await client.post(
                f"/v1/knowledge-bases/{kb_id}/generations/{cand_id}/validate",
                headers=headers,
                json={"suite_id": "two-manuals-reversed-valid", "suite_sha256": rev_sha},
            )
            assert val_rev.status_code == 200
            rev_body = val_rev.json()
            assert rev_body["passed"] is True
            assert rev_body["outcome"] == "PASSED"
            assert rev_body["admission"] == "ADMITTED"
    finally:
        await runtime_mgr.close_all()
        await engine.dispose()
