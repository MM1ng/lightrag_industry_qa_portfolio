"""Incremental knowledge-base updates with generation lifecycle (Phase 9).

One candidate generation is created per update operation (add / replace /
delete / reparse / reindex).  The candidate inherits unchanged documents from the active
generation by *copying* its workspace and Qdrant points (vectors are reused,
never recomputed for unchanged chunks).  Only the changed document is parsed,
chunked, embedded and indexed.  Promote/rollback are atomic pointer switches;
physical cleanup is never part of this flow.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import time
import uuid
from collections.abc import Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from qdrant_client import AsyncQdrantClient, models
from sqlalchemy.ext.asyncio import AsyncSession

from industrial_rag.config import INDEX_METADATA_FILENAME, Settings, write_storage_metadata
from industrial_rag.db.models import (
    ClaimedExecutionContext,
    DocumentStatus,
    KBStatus,
    ParsedArtifactReference,
    UpdateJobStatus,
    UpdateOperation,
    VectorIndexGenerationStatus,
)
from industrial_rag.errors import AppError, AppErrorCode
from industrial_rag.kb_runtime_settings import settings_for_generation
from industrial_rag.mineru_client import (
    MinerUCancelledError,
    MinerUClient,
    MinerUClientConfig,
    MinerULeaseLostError,
)
from industrial_rag.operational_metrics import operational_metrics
from industrial_rag.qdrant_graph_reader import (
    load_graph_from_qdrant,
    materialize_graphml,
)
from industrial_rag.repositories.document_repository import (
    BOOTSTRAP_STAGED_INDEX_STATUS,
    DocumentRepository,
)
from industrial_rag.repositories.knowledge_base_repository import (
    KnowledgeBaseRepository,
)
from industrial_rag.repositories.update_job_repository import UpdateJobRepository
from industrial_rag.repositories.validation_run_repository import ValidationRunRepository
from industrial_rag.repositories.vector_index_generation_repository import (
    VectorIndexGenerationRepository,
)
from industrial_rag.services.generation_artifacts import (
    GenerationArtifactError,
    extract_manifest_document_provenance,
    freeze_generation_child_chunks,
    generation_artifact_evidence,
    generation_retrieval_dir,
    load_generation_child_chunks,
    load_generation_manifest,
    load_generation_parent_records,
)
from industrial_rag.services.generation_config import (
    GenerationConfigIntegrityError,
    build_candidate_config_snapshot,
    declared_strategy_hash,
    resolve_generation_config,
)
from industrial_rag.services.generation_content_fingerprint import (
    GenerationContentFingerprintService,
)
from industrial_rag.services.generation_fingerprint_service import build_generation_fingerprint
from industrial_rag.services.kb_lease_service import KBLeaseService, LeaseHandle
from industrial_rag.services.mineru_parse_core import (
    ParsePolicy,
    parse_pdf_with_policy,
    verify_parsed_directory_provenance,
    write_parsed_artifacts,
)
from industrial_rag.services.update_job_snapshot import (
    build_input_snapshot,
    resolve_job_config_snapshot,
)
from industrial_rag.storage_layout import (
    document_stored_path,
    kb_parsed_attempt_root,
    kb_parsed_attempt_staging_dir,
    kb_parsed_documents_dir,
    kb_qdrant_generation_workspace,
    resolve_generation_workspace,
    resolve_registered_pdf,
)
from industrial_rag.structured_chunker import ChunkerConfig
from industrial_rag.vector_collections import CollectionNameResolver, VectorBackend

logger = logging.getLogger(__name__)
_ACTIVE_JOB_CANCEL_EVENTS: dict[str, asyncio.Event] = {}


def _signal_job_cancel(job_id: str) -> None:
    """Signal any in-process cancellation event bound to a running UpdateJob."""
    ev = _ACTIVE_JOB_CANCEL_EVENTS.get(job_id)
    if ev is not None:
        ev.set()


LIGHTRAG_CLOSE_TIMEOUT_SECONDS = 30.0
# Entity extraction is the slow half of an insert: every chunk costs one LLM
# round trip before the merge stage writes any entity.  A short ceiling cut the
# insert off between "chunks are durable" and "graph is merged", which left
# generations active with a completely empty graph.  Entity extraction costs one
# LLM round trip per chunk, so a 400+ chunk manual needs hours; the default is
# generous on purpose and can be tuned per deployment.
LIGHTRAG_INSERT_TIMEOUT_SECONDS = float(
    os.environ.get("LIGHTRAG_INSERT_TIMEOUT_SECONDS", "21600") or 21600
)

# ``ainsert`` reports success even when a document failed to extract, so the
# build re-checks the sidecar status and retries.  Chunk results already cached
# make a retry incremental, which is why a small number of attempts is enough.
_LIGHTRAG_INSERT_ATTEMPTS = max(
    1, int(os.environ.get("LIGHTRAG_INSERT_ATTEMPTS", "3") or 3)
)

MAX_UPLOAD_SIZE = 100 * 1024 * 1024
ALLOWED_EXTENSIONS = {".pdf"}
PDF_MAGIC = b"%PDF-"
_ATTEMPT_ARTIFACT_FILES = ("complete.json", "parent_chunks.jsonl", "child_chunks.jsonl")


def read_lightrag_doc_status(
    storage_root: Path, internal_doc_id: str
) -> tuple[str | None, str]:
    """Return LightRAG's own verdict for one document.

    ``ainsert`` swallows per-document extraction failures: it logs the error,
    marks the document ``failed`` in this sidecar file and returns normally.  A
    caller that only awaits the insert therefore believes the graph was merged
    when in fact the document contributed nothing but chunks.
    """
    path = storage_root / "kv_store_doc_status.json"
    if not path.is_file():
        return None, ""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None, ""
    record = data.get(internal_doc_id) if isinstance(data, dict) else None
    if not isinstance(record, dict):
        return None, ""
    return record.get("status"), str(record.get("error_msg") or "")


def finalize_timed_out_lightrag_status(
    storage_root: Path, internal_doc_id: str, *, expected_chunk_count: int
) -> bool:
    """Close LightRAG's sidecar status after a durable insert timeout.

    The timeout branch is allowed to converge only when the persisted status
    record proves that every expected chunk was registered.  The update is
    atomic and preserves all existing metadata, so a partial insert remains in
    ``processing`` and the caller can fail the candidate safely.
    """
    path = storage_root / "kv_store_doc_status.json"
    if expected_chunk_count <= 0 or not path.is_file():
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    record = data.get(internal_doc_id) if isinstance(data, dict) else None
    if not isinstance(record, dict) or record.get("status") != "processing":
        return False
    chunks = record.get("chunks_list")
    try:
        chunk_count = int(record.get("chunks_count", 0))
    except (TypeError, ValueError):
        chunk_count = -1
    complete = (
        chunk_count == expected_chunk_count
        and isinstance(chunks, list)
        and len(chunks) == expected_chunk_count
    )
    record["status"] = "processed" if complete else "failed"
    record["updated_at"] = datetime.now(UTC).isoformat()
    tmp_path = path.with_name(f".{path.name}.tmp")
    try:
        tmp_path.write_text(json.dumps(data, ensure_ascii=False, sort_keys=True), encoding="utf-8")
        tmp_path.replace(path)
    except OSError:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        return False
    return complete


def _attempt_artifact_digest(path: Path) -> str:
    digest = hashlib.sha256()
    files = list(_ATTEMPT_ARTIFACT_FILES)
    if (path / "parse_provenance.json").is_file():
        files.append("parse_provenance.json")
    for name in files:
        digest.update(name.encode("utf-8"))
        digest.update(b"\0")
        digest.update((path / name).read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def validate_attempt_parsed_artifact(reference: ParsedArtifactReference) -> Path:
    """Validate the closed C1B artifact contract before candidate consumption."""
    artifact_dir = Path(reference.artifact_path)
    if any(not (artifact_dir / name).is_file() for name in _ATTEMPT_ARTIFACT_FILES):
        raise RuntimeError("Attempt parsed artifact is incomplete")
    try:
        manifest = json.loads((artifact_dir / "complete.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise RuntimeError("Attempt parsed artifact manifest is invalid") from error
    if not isinstance(manifest, dict) or manifest.get("document_id") != reference.document_id:
        raise RuntimeError("Attempt parsed artifact manifest does not match reference")
    child_count = manifest.get("child_chunk_count")
    parent_count = manifest.get("parent_chunk_count")
    if type(child_count) is not int or type(parent_count) is not int:
        raise RuntimeError("Attempt parsed artifact manifest is invalid")
    actual_child_count = sum(
        bool(line.strip())
        for line in (artifact_dir / "child_chunks.jsonl").read_text(encoding="utf-8").splitlines()
    )
    actual_parent_count = sum(
        bool(line.strip())
        for line in (artifact_dir / "parent_chunks.jsonl").read_text(encoding="utf-8").splitlines()
    )
    if (child_count, parent_count) != (actual_child_count, actual_parent_count):
        raise RuntimeError("Attempt parsed artifact manifest counts do not match content")
    if reference.artifact_digest is None or _attempt_artifact_digest(artifact_dir) != reference.artifact_digest:
        raise RuntimeError("Attempt parsed artifact digest does not match reference")
    if (artifact_dir / "parse_provenance.json").is_file():
        from industrial_rag.parser_models import ChildChunk

        children = [
            ChildChunk.from_dict(json.loads(line))
            for line in (artifact_dir / "child_chunks.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        verify_parsed_directory_provenance(
            artifact_dir,
            children,
            require_provenance_for_non_pymupdf=True,
            forbid_strict_mineru_direct_activation=False,
            expected_document_id=reference.document_id,
        )
    return artifact_dir

# In-process per-KB lock registry so concurrent API requests serialize
# promote/rollback even though each request creates a fresh service instance.
_KB_LOCKS: dict[str, asyncio.Lock] = {}
_KB_LOCKS_GUARD = asyncio.Lock()


def _kb_lock(kb_id: str) -> asyncio.Lock:
    return _KB_LOCKS.setdefault(kb_id, asyncio.Lock())


def _utcnow() -> datetime:
    return datetime.now(tz=UTC)


def _sanitize_error(error: Exception) -> str:
    text = str(error) or error.__class__.__name__
    # Never persist local user directories or full stack traces.
    text = re.sub(r"[A-Za-z]:\\\\Users\\\\[^\\\\]+", "<USER_DIR>", text)
    text = re.sub(r"[A-Za-z]:/Users/[^/]+", "<USER_DIR>", text)
    return text[:1000]


def _point_id(value: str) -> str:
    """Deterministic Qdrant point id (same scheme as the storage adapter)."""
    return str(uuid.UUID(bytes=hashlib.sha256(value.encode("utf-8")).digest()[:16]))


class IncrementalUpdateService:
    """Orchestrates incremental document updates and generation lifecycle."""

    def __init__(
        self,
        session: AsyncSession,
        *,
        settings: Settings | None = None,
        runtime_manager: Any = None,
        qdrant_client_factory: Callable[[], AsyncQdrantClient] | None = None,
        lightrag_service_factory: Callable[[Any], Any] | None = None,
        mineru_client_factory: Callable[[MinerUClientConfig], MinerUClient] | None = None,
        clock: Callable[[], float] | None = None,
        cancel_event: asyncio.Event | None = None,
    ) -> None:
        self._session = session
        self._kb_repo = KnowledgeBaseRepository(session)
        self._doc_repo = DocumentRepository(session)
        self._generation_repo = VectorIndexGenerationRepository(session)
        self._job_repo = UpdateJobRepository(session)
        self._settings = settings or Settings.from_env()
        self._runtime_manager = runtime_manager
        self._qdrant_client_factory = qdrant_client_factory
        self._lightrag_service_factory = lightrag_service_factory
        self._mineru_client_factory = mineru_client_factory
        self._clock = clock
        self._cancel_event = cancel_event

    @staticmethod
    def _snapshot_document(document: Any) -> dict[str, Any]:
        return {
            "document_id": document.id,
            "version": document.version,
            "source_hash": document.file_hash,
            "stored_file_name": document.stored_file_name,
        }

    @staticmethod
    def _snapshot_configuration(kb: Any) -> dict[str, Any]:
        return {
            "parser": kb.parser_name,
            "parser_version": kb.parser_version,
            "chunking_strategy": kb.chunking_strategy,
            "chunking_version": kb.chunking_version,
            "embedding_model": kb.embedding_model,
            "embedding_dimension": kb.embedding_dimension,
        }

    @staticmethod
    def _snapshot_base(base: Any | None) -> dict[str, Any] | None:
        if base is None:
            return None
        return {"generation_id": base.id, "manifest_hash": base.document_manifest_hash}

    @asynccontextmanager
    async def _writer_lease(
        self,
        kb_id: str,
        *,
        actor: str | None,
        operation: str,
        ttl: timedelta,
        max_attempts: int = 20,
    ):
        service = KBLeaseService(self._session)
        handle = None
        for attempt in range(max_attempts):
            handle = await service.acquire(
                kb_id,
                owner=actor or "admin:local-dev",
                operation=operation,
                now=_utcnow(),
                ttl=ttl,
            )
            if handle is not None:
                break
            if attempt < max_attempts - 1:
                await asyncio.sleep(0.05)
        if handle is None:
            raise AppError(
                AppErrorCode.knowledge_base_busy,
                "知识库正在执行其他管理操作。",
                status_code=409,
            )
        try:
            yield handle
        except Exception:
            await self._session.rollback()
            raise
        finally:
            await service.release(handle)

    # ------------------------------------------------------------------
    # Document operations
    # ------------------------------------------------------------------

    def _derive_candidate_job_config(
        self,
        kb: Any,
        *,
        candidate_config: Mapping[str, Any] | None,
        require_snapshot: bool = False,
    ) -> tuple[dict[str, Any] | None, str | None]:
        if candidate_config is None and not require_snapshot:
            return None, None
        cfg_snapshot = build_candidate_config_snapshot(
            self._settings, kb, candidate_override=candidate_config
        )
        return cfg_snapshot, declared_strategy_hash(cfg_snapshot)

    async def _is_empty_kb_for_bootstrap(self, kb_id: str) -> bool:
        """空知识库判定：无 active 代际且无活跃文档。"""
        active = await self._generation_repo.get_active(kb_id)
        if active is not None:
            return False
        active_docs = await self._doc_repo.list_active_for_kb(kb_id)
        return len(active_docs) == 0

    async def _require_no_competing_job_or_ready(
        self, kb_id: str, *, exclude_job_id: str | None = None
    ) -> None:
        """阻止在活跃更新任务存在时写入或恢复；空库首批阶段额外保护未发布 ready 候选。"""
        active_job = await self._job_repo.find_active_for_kb(kb_id)
        if active_job is not None and active_job.id != exclude_job_id:
            raise AppError(
                AppErrorCode.knowledge_base_busy,
                "知识库已有进行中的增量更新任务",
                status_code=409,
            )
        if not await self._is_empty_kb_for_bootstrap(kb_id):
            return
        ready_job = await self._job_repo.find_ready_for_kb(kb_id)
        if ready_job is not None and ready_job.id != exclude_job_id:
            raise AppError(
                AppErrorCode.knowledge_base_busy,
                "知识库存在待发布的首批 ready 候选 Generation，请先 Promote 或 Cancel",
                status_code=409,
            )
        ready_gen = await self._generation_repo.find_ready_for_kb(kb_id)
        if ready_gen is not None:
            if exclude_job_id is not None:
                linked = await self._job_repo.find_by_candidate(ready_gen.id)
                if linked is not None and linked.id == exclude_job_id:
                    return
            raise AppError(
                AppErrorCode.knowledge_base_busy,
                "知识库存在待发布的首批 ready 候选 Generation，请先 Promote 或 Cancel",
                status_code=409,
            )

    async def _require_no_protected_bootstrap_or_ready(self, kb_id: str) -> None:
        """先于查重执行的首批保护门禁：仅针对空库拦截首批 ready 候选或在途 bootstrap 作业。"""
        if not await self._is_empty_kb_for_bootstrap(kb_id):
            return
        if (
            await self._job_repo.find_ready_for_kb(kb_id) is not None
            or await self._generation_repo.find_ready_for_kb(kb_id) is not None
        ):
            raise AppError(
                AppErrorCode.knowledge_base_busy,
                "空知识库存在待发布的首批 ready 候选 Generation，请先 Promote 或 Cancel",
                status_code=409,
            )
        active_job = await self._job_repo.find_active_for_kb(kb_id)
        if active_job is not None:
            ckpt = active_job.checkpoint if isinstance(active_job.checkpoint, Mapping) else {}
            input_snap = ckpt.get("input_snapshot") if isinstance(ckpt.get("input_snapshot"), Mapping) else {}
            if ckpt.get("bootstrap") or input_snap.get("bootstrap"):
                raise AppError(
                    AppErrorCode.knowledge_base_busy,
                    "知识库正在执行空库首批启动任务，请等待其完成或取消后再试",
                    status_code=409,
                )

    async def _require_not_empty_kb_bootstrap_blocked(self, kb_id: str) -> None:
        """空库已有暂存文档时，阻止普通上传等竞争写入口。"""
        if await self._is_empty_kb_for_bootstrap(kb_id):
            staged_docs = await self._doc_repo.list_bootstrap_staged_for_kb(kb_id)
            if staged_docs:
                raise AppError(
                    AppErrorCode.knowledge_base_busy,
                    "空知识库已有首批暂存文档，请通过 stage_only=true 与 POST /generations/bootstrap 启动或先删除暂存文档",
                    status_code=409,
                )

    async def _verify_bootstrap_bindings_current(
        self,
        kb_id: str,
        bindings: tuple[Mapping[str, Any], ...] | list[Mapping[str, Any]],
    ) -> list[Any]:
        """按冻结清单精确核验当前暂存文档集合、字段与磁盘 PDF 哈希。"""
        if not bindings:
            raise AppError(
                AppErrorCode.invalid_state_transition,
                "bootstrap 任务缺少冻结文档绑定清单",
                status_code=409,
            )
        staged_docs = await self._doc_repo.list_bootstrap_staged_for_kb(kb_id)
        bound_ids = [str(item.get("document_id") or "") for item in bindings]
        if any(not doc_id for doc_id in bound_ids) or len(set(bound_ids)) != len(bound_ids):
            raise AppError(
                AppErrorCode.invalid_state_transition,
                "bootstrap 文档绑定清单包含空 ID 或重复文档",
                status_code=409,
            )
        doc_by_id = {doc.id: doc for doc in staged_docs}
        if set(bound_ids) != set(doc_by_id):
            raise AppError(
                AppErrorCode.invalid_state_transition,
                "当前暂存文档集合已相对 bootstrap 快照发生变化，请重新发起 bootstrap",
                status_code=409,
            )
        ordered_docs: list[Any] = []
        for binding in bindings:
            doc_id = str(binding["document_id"])
            doc = doc_by_id[doc_id]
            if (
                doc.status != DocumentStatus.uploaded
                or doc.is_active
                or doc.index_status != BOOTSTRAP_STAGED_INDEX_STATUS
            ):
                raise AppError(
                    AppErrorCode.invalid_state_transition,
                    f"暂存文档 {doc_id} 当前状态不可恢复或执行 bootstrap",
                    status_code=409,
                )
            if (
                int(doc.version) != int(binding.get("version") or -1)
                or str(doc.file_hash) != str(binding.get("source_hash") or "")
                or str(doc.stored_file_name) != str(binding.get("stored_file_name") or "")
            ):
                raise AppError(
                    AppErrorCode.invalid_state_transition,
                    f"暂存文档 {doc_id} 版本、文件名或内容哈希已变化，拒绝沿用旧 bootstrap 快照",
                    status_code=409,
                )
            pdf_path = resolve_registered_pdf(
                doc.file_path,
                kb_id=kb_id,
                stored_file_name=doc.stored_file_name,
                file_hash=doc.file_hash,
            )
            if not pdf_path.is_file():
                raise AppError(
                    AppErrorCode.invalid_state_transition,
                    f"暂存文档 {doc_id} 的源 PDF 文件缺失",
                    status_code=409,
                )
            actual_sha = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
            if actual_sha != str(binding["source_hash"]):
                raise AppError(
                    AppErrorCode.invalid_state_transition,
                    f"暂存文档 {doc_id} 磁盘源 PDF 哈希与冻结绑定不符",
                    status_code=409,
                )
            ordered_docs.append(doc)
        return ordered_docs

    async def stage_document(
        self,
        kb_id: str,
        *,
        original_file_name: str,
        content: bytes,
        logical_name: str | None = None,
        mime_type: str = "application/pdf",
        created_by: str = "api",
    ) -> dict[str, Any]:
        """空知识库首批启动：仅暂存源 PDF 与持久化文档记录，不建任务也不触发解析/索引。"""
        await self._require_kb(kb_id)
        content_hash, _ = self._validate_file(original_file_name, content)
        async with self._writer_lease(
            kb_id,
            actor=created_by,
            operation="stage_document",
            ttl=timedelta(minutes=2),
            max_attempts=3,
        ):
            kb = await self._require_kb(kb_id)
            if not await self._is_empty_kb_for_bootstrap(kb_id):
                raise AppError(
                    AppErrorCode.invalid_state_transition,
                    "知识库已存在生效代际或活跃文档，不能使用 stage_only 暂存模式",
                    status_code=409,
                )
            await self._require_no_competing_job_or_ready(kb_id)
            existing = await self._doc_repo.find_by_hash_any(kb_id, content_hash)
            if (
                existing is not None
                and existing.status == DocumentStatus.uploaded
                and not existing.is_active
                and existing.index_status == BOOTSTRAP_STAGED_INDEX_STATUS
            ):
                return {
                    "status": "no_change",
                    "document_id": existing.id,
                    "knowledge_base_id": kb_id,
                    "operation": "stage",
                    "job_id": None,
                    "staged": True,
                    "index_status": existing.index_status,
                    "reason": "same content sha256 already staged for bootstrap",
                }
            safe_stem = re.sub(r"[^a-zA-Z0-9._-]", "_", Path(original_file_name).stem)
            stored_name = f"{safe_stem}_{content_hash[:8]}.pdf"
            stored_path = document_stored_path(kb_id, stored_name)
            stored_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = stored_path.with_suffix(".tmp")
            tmp_path.write_bytes(content)
            tmp_path.replace(stored_path)

            if existing is not None:
                # 复用历史上已删除/失败的同哈希 is_active=False 记录，避免 uq_kb_active_hash 唯一键冲突
                doc = await self._doc_repo.update(
                    existing.id,
                    original_file_name=original_file_name,
                    logical_name=logical_name or original_file_name,
                    source_type=mime_type or "application/pdf",
                    stored_file_name=stored_name,
                    file_path=str(stored_path),
                    file_hash=content_hash,
                    file_size=len(content),
                    mime_type=mime_type or "application/pdf",
                    parser_name=kb.parser_name,
                    parser_version=kb.parser_version,
                    chunking_strategy=kb.chunking_strategy,
                    chunking_version=kb.chunking_version,
                    version=int(existing.version) + 1,
                    status=DocumentStatus.uploaded,
                    is_active=False,
                    parse_status="pending",
                    index_status=BOOTSTRAP_STAGED_INDEX_STATUS,
                    page_count=None,
                    parent_chunk_count=0,
                    child_chunk_count=0,
                    last_error=None,
                    deleted_at=None,
                    indexed_at=None,
                )
            else:
                doc = await self._doc_repo.create(
                    knowledge_base_id=kb_id,
                    original_file_name=original_file_name,
                    logical_name=logical_name or original_file_name,
                    source_type=mime_type or "application/pdf",
                    stored_file_name=stored_name,
                    file_path=str(stored_path),
                    file_hash=content_hash,
                    file_size=len(content),
                    mime_type=mime_type or "application/pdf",
                    parser_name=kb.parser_name,
                    parser_version=kb.parser_version,
                    chunking_strategy=kb.chunking_strategy,
                    chunking_version=kb.chunking_version,
                    status=DocumentStatus.uploaded,
                    is_active=False,
                    parse_status="pending",
                    index_status=BOOTSTRAP_STAGED_INDEX_STATUS,
                )
            assert doc is not None
            await self._session.commit()
            return {
                "status": "staged",
                "document_id": doc.id,
                "knowledge_base_id": kb_id,
                "operation": "stage",
                "job_id": None,
                "staged": True,
                "index_status": BOOTSTRAP_STAGED_INDEX_STATUS,
            }

    async def bootstrap_kb(
        self,
        kb_id: str,
        *,
        candidate_config: Mapping[str, Any] | None = None,
        execute: bool = True,
        idempotency_key: str | None = None,
        request_id: str | None = None,
        trace_id: str | None = None,
        created_by: str = "api",
    ) -> dict[str, Any]:
        """将空知识库已暂存的首批文档一次冻结并构建为首个候选 Generation。"""
        await self._require_kb(kb_id)
        job_id: str | None = None
        async with self._writer_lease(
            kb_id,
            actor=created_by,
            operation="enqueue_bootstrap",
            ttl=timedelta(minutes=2),
            max_attempts=3,
        ):
            kb = await self._require_kb(kb_id)
            if idempotency_key:
                for prior in await self._job_repo.list_by_kb(kb_id, limit=50):
                    if (
                        prior.status != UpdateJobStatus.cancelled
                        and isinstance(prior.checkpoint, Mapping)
                        and prior.checkpoint.get("idempotency_key") == idempotency_key
                    ):
                        summary = self._job_summary(prior)
                        summary["idempotent"] = True
                        return summary
            if not await self._is_empty_kb_for_bootstrap(kb_id):
                raise AppError(
                    AppErrorCode.invalid_state_transition,
                    "知识库已有生效代际或活跃文档，请使用普通增量或 reindex 入口",
                    status_code=409,
                )
            await self._require_no_competing_job_or_ready(kb_id)
            staged_docs = await self._doc_repo.list_bootstrap_staged_for_kb(kb_id)
            if not staged_docs:
                raise AppError(
                    AppErrorCode.invalid_state_transition,
                    "空知识库尚未暂存任何文档，请先使用 stage_only=true 上传首批文档",
                    status_code=409,
                )
            bindings: list[dict[str, Any]] = []
            for doc in staged_docs:
                pdf_path = resolve_registered_pdf(
                    doc.file_path,
                    kb_id=kb_id,
                    stored_file_name=doc.stored_file_name,
                    file_hash=doc.file_hash,
                )
                if not pdf_path.is_file():
                    raise AppError(
                        AppErrorCode.invalid_state_transition,
                        f"暂存文档 {doc.id} 的源 PDF 文件缺失，无法启动构建",
                        status_code=409,
                    )
                if hashlib.sha256(pdf_path.read_bytes()).hexdigest() != doc.file_hash:
                    raise AppError(
                        AppErrorCode.invalid_state_transition,
                        f"暂存文档 {doc.id} 源 PDF 哈希校验失败，无法启动构建",
                        status_code=409,
                    )
                bindings.append(self._snapshot_document(doc))

            # 即使省略 candidate_config，也强制冻结有效策略与完整 document_bindings
            cfg_snapshot, cfg_hash = self._derive_candidate_job_config(
                kb, candidate_config=candidate_config, require_snapshot=True
            )
            input_snapshot = build_input_snapshot(
                operation="reindex",
                knowledge_base_id=kb_id,
                base_generation=None,
                configuration=self._snapshot_configuration(kb),
                document_bindings=bindings,
                strategy_config_snapshot=cfg_snapshot,
                bootstrap=True,
            )
            checkpoint: dict[str, Any] = {
                "stage": "pending",
                "input_snapshot": input_snapshot,
                "bootstrap": True,
            }
            if idempotency_key:
                checkpoint["idempotency_key"] = idempotency_key
            job = await self._job_repo.create(
                knowledge_base_id=kb_id,
                base_generation_id=None,
                operation=UpdateOperation.reindex,
                document_id=None,
                status=UpdateJobStatus.pending,
                request_id=request_id,
                trace_id=trace_id,
                created_by=created_by,
                strategy_config_snapshot=cfg_snapshot,
                declared_strategy_hash=cfg_hash,
                checkpoint=checkpoint,
            )
            await self._session.commit()
            job_id = job.id
        if not execute:
            return {
                "status": "pending",
                "operation": "bootstrap",
                "job_id": job_id,
                "knowledge_base_id": kb_id,
            }
        built = await self._execute_persisted_job(kb_id, job_id, actor=created_by)
        return {
            **built,
            "operation": "bootstrap",
        }

    async def add_document(
        self,
        kb_id: str,
        *,
        original_file_name: str,
        content: bytes,
        logical_name: str | None = None,
        mime_type: str = "application/pdf",
        candidate_config: Mapping[str, Any] | None = None,
        execute: bool = True,
        request_id: str | None = None,
        trace_id: str | None = None,
        created_by: str = "api",
    ) -> dict[str, Any]:
        await self._require_kb(kb_id)
        content_hash, _ = self._validate_file(original_file_name, content)
        job_id: str | None = None
        doc_id: str | None = None
        async with self._writer_lease(
            kb_id,
            actor=created_by,
            operation="enqueue_add_document",
            ttl=timedelta(minutes=2),
            max_attempts=3,
        ):
            kb = await self._require_kb(kb_id)
            # 先于 SHA-256 查重执行空库暂存批次、在途 bootstrap 与 ready 候选门禁
            await self._require_no_protected_bootstrap_or_ready(kb_id)
            await self._require_not_empty_kb_bootstrap_blocked(kb_id)
            existing = await self._doc_repo.find_by_hash(kb_id, content_hash)
            if existing is not None:
                return {
                    "status": "no_change",
                    "document_id": existing.id,
                    "knowledge_base_id": kb_id,
                    "reason": "same content sha256 already present in the knowledge base",
                }
            await self._require_no_competing_job_or_ready(kb_id)

            cfg_snapshot, cfg_hash = self._derive_candidate_job_config(
                kb, candidate_config=candidate_config
            )
            doc_parser_name = (
                "mineru_online"
                if (cfg_snapshot and cfg_snapshot["parse"]["parser_pipeline"] == "mineru_structured_v1")
                else kb.parser_name
            )
            safe_stem = re.sub(r"[^a-zA-Z0-9._-]", "_", Path(original_file_name).stem)
            stored_name = f"{safe_stem}_{content_hash[:8]}.pdf"
            stored_path = document_stored_path(kb_id, stored_name)
            doc = await self._doc_repo.create(
                knowledge_base_id=kb_id,
                original_file_name=original_file_name,
                logical_name=logical_name or original_file_name,
                source_type=mime_type or "application/pdf",
                stored_file_name=stored_name,
                file_path=str(stored_path),
                file_hash=content_hash,
                file_size=len(content),
                mime_type=mime_type or "application/pdf",
                parser_name=doc_parser_name,
                parser_version=kb.parser_version,
                chunking_strategy=(
                    cfg_snapshot["chunking"]["chunking_strategy"]
                    if cfg_snapshot is not None
                    else kb.chunking_strategy
                ),
                chunking_version=(
                    cfg_snapshot["chunking"]["chunking_version"]
                    if cfg_snapshot is not None
                    else kb.chunking_version
                ),
                status=DocumentStatus.uploaded,
            )
            stored_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = stored_path.with_suffix(".tmp")
            tmp_path.write_bytes(content)
            tmp_path.replace(stored_path)

            base = await self._generation_repo.get_active(kb_id)
            job = await self._job_repo.create(
                knowledge_base_id=kb_id,
                base_generation_id=base.id if base else None,
                operation=UpdateOperation.add,
                document_id=doc.id,
                old_content_sha256=None,
                new_content_sha256=content_hash,
                status=UpdateJobStatus.pending,
                request_id=request_id,
                trace_id=trace_id,
                created_by=created_by,
                strategy_config_snapshot=cfg_snapshot,
                declared_strategy_hash=cfg_hash,
                checkpoint={
                    "input_snapshot": build_input_snapshot(
                        operation="add",
                        knowledge_base_id=kb_id,
                        base_generation=self._snapshot_base(base),
                        configuration=self._snapshot_configuration(kb),
                        source=self._snapshot_document(doc),
                        strategy_config_snapshot=cfg_snapshot,
                    )
                },
            )
            await self._session.commit()
            job_id = job.id
            doc_id = doc.id
        if not execute:
            return {"status": "pending", "job_id": job_id, "document_id": doc_id, "knowledge_base_id": kb_id}
        return await self._execute_persisted_job(kb_id, job_id, actor=created_by)

    async def replace_document(
        self,
        kb_id: str,
        doc_id: str,
        *,
        content: bytes,
        original_file_name: str | None = None,
        mime_type: str = "application/pdf",
        candidate_config: Mapping[str, Any] | None = None,
        execute: bool = True,
        request_id: str | None = None,
        trace_id: str | None = None,
        created_by: str = "api",
    ) -> dict[str, Any]:
        await self._require_kb(kb_id)
        job_id: str | None = None
        new_doc_id: str | None = None
        old_doc_obj: Any = None
        async with self._writer_lease(
            kb_id,
            actor=created_by,
            operation="enqueue_replace_document",
            ttl=timedelta(minutes=2),
            max_attempts=3,
        ):
            kb = await self._require_kb(kb_id)
            original = await self._doc_repo.get_by_kb_and_id(kb_id, doc_id)
            if original is None:
                raise AppError(AppErrorCode.document_not_found, f"文档不存在: {doc_id}")
            await self._require_no_competing_job_or_ready(kb_id)
            await self._require_not_empty_kb_bootstrap_blocked(kb_id)
            if (
                original.status == DocumentStatus.uploaded
                and not original.is_active
                and original.index_status == BOOTSTRAP_STAGED_INDEX_STATUS
            ):
                raise AppError(
                    AppErrorCode.invalid_state_transition,
                    "暂存文档不支持直接 replace，请先删除后重新使用 stage_only=true 上传",
                    status_code=409,
                )
            old_doc = await self._resolve_active_version(kb_id, original)
            content_hash, _ = self._validate_file(
                original_file_name or old_doc.original_file_name, content
            )
            if content_hash == old_doc.file_hash:
                return {
                    "status": "no_change",
                    "document_id": doc_id,
                    "knowledge_base_id": kb_id,
                    "reason": "new content sha256 equals current document sha256",
                }

            cfg_snapshot, cfg_hash = self._derive_candidate_job_config(
                kb, candidate_config=candidate_config
            )
            file_name = original_file_name or old_doc.original_file_name
            safe_stem = re.sub(r"[^a-zA-Z0-9._-]", "_", Path(file_name).stem)
            stored_name = f"{safe_stem}_{content_hash[:8]}.pdf"
            stored_path = document_stored_path(kb_id, stored_name)
            new_doc = await self._doc_repo.create(
                knowledge_base_id=kb_id,
                original_file_name=file_name,
                logical_name=old_doc.logical_name or old_doc.original_file_name,
                source_type=mime_type or old_doc.source_type or "application/pdf",
                stored_file_name=stored_name,
                file_path=str(stored_path),
                file_hash=content_hash,
                file_size=len(content),
                mime_type=mime_type or "application/pdf",
                parser_name=(
                    "mineru_online"
                    if (cfg_snapshot and cfg_snapshot["parse"]["parser_pipeline"] == "mineru_structured_v1")
                    else kb.parser_name
                ),
                parser_version=kb.parser_version,
                chunking_strategy=(
                    cfg_snapshot["chunking"]["chunking_strategy"]
                    if cfg_snapshot is not None
                    else kb.chunking_strategy
                ),
                chunking_version=(
                    cfg_snapshot["chunking"]["chunking_version"]
                    if cfg_snapshot is not None
                    else kb.chunking_version
                ),
                version=old_doc.version + 1,
                status=DocumentStatus.uploaded,
            )
            stored_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = stored_path.with_suffix(".tmp")
            tmp_path.write_bytes(content)
            tmp_path.replace(stored_path)

            base = await self._generation_repo.get_active(kb_id)
            job = await self._job_repo.create(
                knowledge_base_id=kb_id,
                base_generation_id=base.id if base else None,
                operation=UpdateOperation.replace,
                document_id=new_doc.id,
                old_content_sha256=old_doc.file_hash,
                new_content_sha256=content_hash,
                status=UpdateJobStatus.pending,
                request_id=request_id,
                trace_id=trace_id,
                created_by=created_by,
                strategy_config_snapshot=cfg_snapshot,
                declared_strategy_hash=cfg_hash,
                metrics={"replaced_document_id": old_doc.id},
                checkpoint={
                    "input_snapshot": build_input_snapshot(
                        operation="replace",
                        knowledge_base_id=kb_id,
                        base_generation=self._snapshot_base(base),
                        configuration=self._snapshot_configuration(kb),
                        source=self._snapshot_document(new_doc),
                        target=self._snapshot_document(old_doc),
                        replacement=self._snapshot_document(new_doc),
                        strategy_config_snapshot=cfg_snapshot,
                    )
                },
            )
            await self._session.commit()
            job_id = job.id
            new_doc_id = new_doc.id
            old_doc_obj = old_doc
        if not execute:
            return {"status": "pending", "job_id": job_id, "document_id": new_doc_id, "knowledge_base_id": kb_id}
        return await self._execute_persisted_job(kb_id, job_id, old_doc=old_doc_obj, actor=created_by)

    async def reparse_document(
        self,
        kb_id: str,
        doc_id: str,
        *,
        candidate_config: Mapping[str, Any] | None = None,
        execute: bool = True,
        request_id: str | None = None,
        trace_id: str | None = None,
        created_by: str = "api",
    ) -> dict[str, Any]:
        """Enqueue (and optionally execute) an isolated reparse candidate without mutating active Document metadata."""
        await self._require_kb(kb_id)
        job_id: str | None = None
        target_doc_id: str | None = None
        async with self._writer_lease(
            kb_id,
            actor=created_by,
            operation="enqueue_reparse_document",
            ttl=timedelta(minutes=2),
            max_attempts=3,
        ):
            kb = await self._require_kb(kb_id)
            original = await self._doc_repo.get_by_kb_and_id(kb_id, doc_id)
            if original is None:
                raise AppError(AppErrorCode.document_not_found, f"文档不存在: {doc_id}")
            await self._require_no_competing_job_or_ready(kb_id)
            await self._require_not_empty_kb_bootstrap_blocked(kb_id)
            doc = await self._resolve_active_version(kb_id, original)
            cfg_snapshot, cfg_hash = self._derive_candidate_job_config(
                kb, candidate_config=candidate_config
            )
            base = await self._generation_repo.get_active(kb_id)
            job = await self._job_repo.create(
                knowledge_base_id=kb_id,
                base_generation_id=base.id if base else None,
                operation=UpdateOperation.reparse,
                document_id=doc.id,
                old_content_sha256=doc.file_hash,
                new_content_sha256=doc.file_hash,
                status=UpdateJobStatus.pending,
                request_id=request_id,
                trace_id=trace_id,
                created_by=created_by,
                strategy_config_snapshot=cfg_snapshot,
                declared_strategy_hash=cfg_hash,
                checkpoint={
                    "input_snapshot": build_input_snapshot(
                        operation="reparse",
                        knowledge_base_id=kb_id,
                        base_generation=self._snapshot_base(base),
                        configuration=self._snapshot_configuration(kb),
                        source=self._snapshot_document(doc),
                        target=self._snapshot_document(doc),
                        strategy_config_snapshot=cfg_snapshot,
                    )
                },
            )
            await self._session.commit()
            job_id = job.id
            target_doc_id = doc.id
        if not execute:
            return {"status": "pending", "job_id": job_id, "document_id": target_doc_id, "knowledge_base_id": kb_id}
        return await self._execute_persisted_job(kb_id, job_id, actor=created_by)

    async def reindex_kb(
        self,
        kb_id: str,
        *,
        candidate_config: Mapping[str, Any] | None = None,
        source_generation_id: str | None = None,
        execute: bool = True,
        request_id: str | None = None,
        trace_id: str | None = None,
        created_by: str = "api",
    ) -> dict[str, Any]:
        """Enqueue a reindex candidate (reuses active frozen chunks, or explicit archived source_generation_id)."""
        await self._require_kb(kb_id)
        job_id: str | None = None
        async with self._writer_lease(
            kb_id,
            actor=created_by,
            operation="enqueue_reindex_kb",
            ttl=timedelta(minutes=2),
            max_attempts=3,
        ):
            kb = await self._require_kb(kb_id)
            await self._require_no_competing_job_or_ready(kb_id)
            await self._require_not_empty_kb_bootstrap_blocked(kb_id)
            base = await self._generation_repo.get_active(kb_id)
            source_gen = base
            if source_generation_id is not None:
                source_gen = await self._generation_repo.get(source_generation_id)
                if source_gen is None or source_gen.knowledge_base_id != kb_id:
                    raise AppError(
                        AppErrorCode.generation_not_found,
                        f"源 Generation 不存在: {source_generation_id}",
                    )
                if source_gen.status not in (
                    VectorIndexGenerationStatus.archived,
                    VectorIndexGenerationStatus.active,
                ):
                    raise AppError(
                        AppErrorCode.generation_invalid_state,
                        f"仅允许从已上线的 archived/active Generation 溯源重发布（当前 {source_gen.status.value}）",
                        status_code=409,
                    )
                self._require_frozen_generation_snapshot(source_gen)
                bindings = [
                    {
                        "document_id": str(doc["document_id"]),
                        "version": int(doc["document_version"]),
                        "source_hash": str(doc["file_hash"]),
                        "stored_file_name": str(doc["document_name"]),
                    }
                    for doc in load_generation_manifest(
                        resolve_generation_workspace(
                            source_gen.workspace_path, kb_id=kb_id, generation=source_gen.generation
                        ),
                        expected_generation_id=source_gen.generation,
                        expected_child_manifest_hash=source_gen.child_chunks_manifest_hash,
                    ).documents
                ]
            else:
                bindings = [
                    self._snapshot_document(d)
                    for d in await self._doc_repo.list_active_for_kb(kb_id)
                ]

            if (
                source_generation_id is not None
                and source_gen is not None
                and getattr(source_gen, "strategy_config_snapshot", None) is not None
            ):
                from industrial_rag.services.generation_config import validate_config_snapshot

                merged_snap = validate_config_snapshot(source_gen.strategy_config_snapshot)
                if candidate_config is not None:
                    unknown = set(candidate_config.keys()) - {"config_schema_version", "parse", "chunking", "embedding", "query"}
                    if unknown:
                        raise AppError(
                            AppErrorCode.invalid_parameter,
                            f"unsupported candidate_config sections: {sorted(unknown)}",
                            status_code=400,
                        )
                    for sec in ("parse", "chunking", "embedding", "query"):
                        if sec in candidate_config and isinstance(candidate_config[sec], Mapping):
                            merged_snap[sec].update(candidate_config[sec])
                    merged_snap = validate_config_snapshot(merged_snap)
                cfg_snapshot = merged_snap
                cfg_hash = declared_strategy_hash(merged_snap)
            else:
                cfg_snapshot, cfg_hash = self._derive_candidate_job_config(
                    kb,
                    candidate_config=candidate_config,
                    require_snapshot=(source_generation_id is not None),
                )
            job = await self._job_repo.create(
                knowledge_base_id=kb_id,
                base_generation_id=base.id if base else None,
                operation=UpdateOperation.reindex,
                document_id=None,
                status=UpdateJobStatus.pending,
                request_id=request_id,
                trace_id=trace_id,
                created_by=created_by,
                strategy_config_snapshot=cfg_snapshot,
                declared_strategy_hash=cfg_hash,
                checkpoint={
                    "input_snapshot": build_input_snapshot(
                        operation="reindex",
                        knowledge_base_id=kb_id,
                        base_generation=self._snapshot_base(base),
                        configuration=self._snapshot_configuration(kb),
                        document_bindings=bindings,
                        strategy_config_snapshot=cfg_snapshot,
                        source_generation_id=source_generation_id,
                    )
                },
            )
            await self._session.commit()
            job_id = job.id
        if not execute:
            return {
                "status": "pending",
                "operation": "reindex",
                "job_id": job_id,
                "knowledge_base_id": kb_id,
                "source_generation_id": source_generation_id,
            }
        built = await self._execute_persisted_job(kb_id, job_id, actor=created_by)
        return {
            **built,
            "operation": "reindex",
            "source_generation_id": source_generation_id,
        }

    async def delete_document(
        self,
        kb_id: str,
        doc_id: str,
        *,
        request_id: str | None = None,
        trace_id: str | None = None,
        created_by: str = "api",
    ) -> dict[str, Any]:
        await self._require_kb(kb_id)
        job_id: str | None = None
        target_doc: Any = None
        async with self._writer_lease(
            kb_id,
            actor=created_by,
            operation="enqueue_delete_document",
            ttl=timedelta(minutes=2),
            max_attempts=3,
        ):
            kb = await self._require_kb(kb_id)
            original = await self._doc_repo.get_by_kb_and_id(kb_id, doc_id)
            if original is None:
                raise AppError(AppErrorCode.document_not_found, f"文档不存在: {doc_id}")
            await self._require_no_competing_job_or_ready(kb_id)
            if (
                original.status == DocumentStatus.uploaded
                and not original.is_active
                and original.index_status == BOOTSTRAP_STAGED_INDEX_STATUS
                and await self._is_empty_kb_for_bootstrap(kb_id)
            ):
                await self._doc_repo.update(
                    original.id,
                    status=DocumentStatus.deleted,
                    is_active=False,
                    index_status="deleted",
                    deleted_at=_utcnow(),
                )
                await self._session.commit()
                return {
                    "status": "deleted_staged",
                    "knowledge_base_id": kb_id,
                    "document_id": original.id,
                    "operation": "delete",
                    "job_id": None,
                }
            await self._require_not_empty_kb_bootstrap_blocked(kb_id)
            doc = await self._resolve_active_version(kb_id, original)
            base = await self._generation_repo.get_active(kb_id)
            job = await self._job_repo.create(
                knowledge_base_id=kb_id,
                base_generation_id=base.id if base else None,
                operation=UpdateOperation.delete,
                document_id=doc.id,
                old_content_sha256=doc.file_hash,
                new_content_sha256=None,
                status=UpdateJobStatus.pending,
                request_id=request_id,
                trace_id=trace_id,
                created_by=created_by,
                checkpoint={
                    "input_snapshot": build_input_snapshot(
                        operation="delete", knowledge_base_id=kb_id, base_generation=self._snapshot_base(base),
                        configuration=self._snapshot_configuration(kb),
                        target=self._snapshot_document(doc),
                    )
                },
            )
            await self._session.commit()
            job_id = job.id
            target_doc = doc
        return await self._execute_persisted_job(kb_id, job_id, old_doc=target_doc, actor=created_by)

    # ------------------------------------------------------------------
    # Generations
    # ------------------------------------------------------------------

    async def list_generations(self, kb_id: str) -> list[dict[str, Any]]:
        await self._require_kb(kb_id)
        generations = await self._generation_repo.list_for_kb(kb_id)
        return [self._generation_summary(g) for g in generations]

    async def get_generation(self, kb_id: str, generation_id: str) -> dict[str, Any]:
        await self._require_kb(kb_id)
        generation = await self._generation_repo.get(generation_id)
        if generation is None or generation.knowledge_base_id != kb_id:
            raise AppError(
                AppErrorCode.generation_not_found, f"Generation 不存在: {generation_id}"
            )
        return self._generation_summary(generation)

    async def validate_generation(
        self,
        kb_id: str,
        generation_id: str,
        *,
        approved_by: str | None = None,
        golden_runner: Any = None,
        suite_id: str | None = None,
        suite_sha256: str | None = None,
    ) -> dict[str, Any]:
        async with self._writer_lease(
            kb_id,
            actor=approved_by,
            operation="validate_generation",
            ttl=timedelta(hours=2),
        ):
            return await self._validate_generation_under_lease(
                kb_id,
                generation_id,
                approved_by=approved_by,
                golden_runner=golden_runner,
                suite_id=suite_id,
                suite_sha256=suite_sha256,
            )

    async def _validate_generation_under_lease(
        self,
        kb_id: str,
        generation_id: str,
        *,
        approved_by: str | None = None,
        golden_runner: Any = None,
        suite_id: str | None = None,
        suite_sha256: str | None = None,
    ) -> dict[str, Any]:
        await self._require_kb(kb_id)
        generation = await self._generation_repo.get(generation_id)
        if generation is None or generation.knowledge_base_id != kb_id:
            raise AppError(
                AppErrorCode.generation_not_found, f"Generation 不存在: {generation_id}"
            )
        if generation.status not in (
            VectorIndexGenerationStatus.building,
            VectorIndexGenerationStatus.ready,
            VectorIndexGenerationStatus.validating,
        ):
            raise AppError(
                AppErrorCode.generation_invalid_state,
                f"Generation 状态为 {generation.status.value}，无法执行验收",
                status_code=409,
            )
        generation.status = VectorIndexGenerationStatus.validating
        generation.validated_fingerprint = None
        generation.accepted_policy_snapshot = None
        await self._session.flush()

        from industrial_rag.services.generation_validation_service import (
            GenerationValidationService,
        )

        validator = GenerationValidationService(
            self._session,
            settings=self._settings,
            runtime_manager=self._runtime_manager,
            qdrant_client_factory=self._qdrant_client_factory,
        )
        report = await validator.validate(
            kb_id,
            generation,
            golden_runner=golden_runner,
            approved_by=approved_by,
            suite_id=suite_id,
            suite_sha256=suite_sha256,
        )
        operational_metrics.increment("validation_run_total")
        operational_metrics.increment(
            "validation_blocked_total" if report["outcome"] == "BLOCKED" else "validation_pass_total" if report["passed"] else "validation_fail_total"
        )
        job = await self._job_repo.find_by_candidate(generation_id)
        if report["outcome"] == "BLOCKED":
            generation.status = VectorIndexGenerationStatus.building
            generation.validated_fingerprint = None
            generation.accepted_policy_snapshot = None
            generation.last_error = "validation blocked: " + "; ".join(report["reason_codes"])
            if job is not None:
                job.result = {**(job.result or {}), "validation": report}
                job.status = UpdateJobStatus.building
                job.current_stage = "awaiting_validation"
        elif report["passed"]:
            generation.status = VectorIndexGenerationStatus.ready
            generation.last_error = None
            if job is not None:
                job.result = {**(job.result or {}), "validation": report}
                await self._job_repo.mark_ready(job.id)
        else:
            generation.status = VectorIndexGenerationStatus.failed
            generation.last_error = "validation failed: " + "; ".join(
                gate for gate, ok in report["gates"].items() if ok.get("status") != "PASS"
            )
            if job is not None:
                await self._job_repo.mark_failed(
                    job.id,
                    error_code="generation_validation_failed",
                    sanitized_error_message="validation failed",
                )
                if job.operation in {UpdateOperation.add, UpdateOperation.replace} and job.document_id:
                    failed_document = await self._doc_repo.get(job.document_id)
                    if failed_document is not None:
                        failed_document.status = DocumentStatus.failed
                        failed_document.is_active = False
        await self._session.commit()
        return {
            "generation_id": generation_id,
            "knowledge_base_id": kb_id,
            "passed": report["passed"],
            "outcome": report["outcome"],
            "applicability": report["applicability"],
            "admission": report["admission"],
            "gates": report["gates"],
            "report": report,
        }

    async def promote_generation(
        self,
        kb_id: str,
        generation_id: str,
        *,
        approved_by: str | None = None,
    ) -> dict[str, Any]:
        async with self._writer_lease(
            kb_id,
            actor=approved_by,
            operation="promote_generation",
            ttl=timedelta(minutes=2),
        ) as lease:
            return await self._promote_generation_under_lease(
                kb_id,
                generation_id,
                approved_by=approved_by,
                lease=lease,
            )

    async def _promote_generation_under_lease(
        self,
        kb_id: str,
        generation_id: str,
        *,
        approved_by: str | None = None,
        lease,
    ) -> dict[str, Any]:
        await self._require_kb(kb_id)
        async with _kb_lock(kb_id):
            generation = await self._generation_repo.get(generation_id)
            if generation is None or generation.knowledge_base_id != kb_id:
                raise AppError(
                    AppErrorCode.generation_not_found,
                    f"Generation 不存在: {generation_id}",
                )
            active = await self._generation_repo.get_active(kb_id)
            if active is not None and active.id == generation.id:
                job = await self._job_repo.find_by_candidate(generation.id)
                if job is not None:
                    await self._sync_active_knowledge_base_metadata(kb_id, generation, job)
                await self._session.commit()
                return {
                    "status": "already_active",
                    "idempotent": True,
                    "generation_id": generation_id,
                    "knowledge_base_id": kb_id,
                    "active_generation_id": generation_id,
                }
            if generation.status not in (
                VectorIndexGenerationStatus.ready,
            ):
                raise AppError(
                    AppErrorCode.generation_invalid_state,
                    f"只有验收通过的 Generation 才能发布（当前 {generation.status.value}）",
                    status_code=409,
                )
            job = await self._job_repo.find_by_candidate(generation_id)
            if job is None:
                raise AppError(
                    AppErrorCode.generation_invalid_state,
                    "Generation 没有关联的增量更新任务，无法发布",
                    status_code=409,
                )
            from industrial_rag.services.validation_gate_service import (
                ValidationGateService,
            )

            validation_run = await ValidationGateService(
                self._session,
                settings=self._settings,
                qdrant_client_factory=(
                    self._qdrant_client_factory or self._new_qdrant_client
                ),
            ).require_eligible(kb_id, generation)
            self._require_frozen_generation_snapshot(generation)
            now = _utcnow()
            switched = await KBLeaseService(self._session).switch_active_generation(
                lease,
                target_generation_id=generation.id,
                expected_active_generation_id=active.id if active else None,
                target_workspace_path=generation.workspace_path,
                now=now,
            )
            if not switched:
                raise AppError(
                    AppErrorCode.concurrent_promote,
                    "Active Generation 已被其他实例修改。",
                    status_code=409,
                )
            await self._apply_document_state(job, active_now=True, generation=generation)
            await self._sync_active_knowledge_base_metadata(kb_id, generation, job)
            await self._job_repo.mark_promoted(job.id, approved_by=approved_by)
            if self._runtime_manager is not None:
                await self._runtime_manager.close_runtime(kb_id)
            await self._session.commit()
            operational_metrics.increment("promote_total")
            return {
                "status": "promoted",
                "idempotent": False,
                "generation_id": generation_id,
                "knowledge_base_id": kb_id,
                "active_generation_id": generation_id,
                "previous_generation_id": active.id if active else None,
                "validation_run_id": validation_run.id,
            }

    async def rollback_generation(
        self,
        kb_id: str,
        target_generation_id: str,
        *,
        approved_by: str | None = None,
    ) -> dict[str, Any]:
        async with self._writer_lease(
            kb_id,
            actor=approved_by,
            operation="rollback_generation",
            ttl=timedelta(minutes=2),
        ) as lease:
            return await self._rollback_generation_under_lease(
                kb_id,
                target_generation_id,
                approved_by=approved_by,
                lease=lease,
            )

    async def _rollback_generation_under_lease(
        self,
        kb_id: str,
        target_generation_id: str,
        *,
        approved_by: str | None = None,
        lease,
    ) -> dict[str, Any]:
        await self._require_kb(kb_id)
        async with _kb_lock(kb_id):
            target = await self._generation_repo.get(target_generation_id)
            if target is None or target.knowledge_base_id != kb_id:
                raise AppError(
                    AppErrorCode.generation_not_found,
                    f"Generation 不存在: {target_generation_id}",
                )
            active = await self._generation_repo.get_active(kb_id)
            if active is not None and active.id == target.id:
                await self._session.commit()
                return {
                    "status": "already_active",
                    "idempotent": True,
                    "generation_id": target_generation_id,
                    "knowledge_base_id": kb_id,
                    "active_generation_id": target_generation_id,
                }
            # Never allow unpromoted `ready` candidates to bypass full Promote via rollback.
            if target.status != VectorIndexGenerationStatus.archived:
                raise AppError(
                    AppErrorCode.generation_invalid_state,
                    f"仅允许回滚到曾上线归档的 archived Generation（当前 {target.status.value}）",
                    status_code=409,
                )
            if target.activated_at is None:
                raise AppError(
                    AppErrorCode.generation_invalid_state,
                    "Generation 缺少曾上线激活时间证明（activated_at），无法执行应急回滚",
                    status_code=409,
                )
            self._require_frozen_generation_snapshot(target)
            now = _utcnow()
            latest_passed = await ValidationRunRepository(
                self._session
            ).latest_passed_any_age(target.id)
            if latest_passed is None:
                raise AppError(
                    AppErrorCode.generation_validation_required,
                    "Generation 缺少可验证的历史通过验收记录（ValidationRun），拒绝回滚。",
                    status_code=409,
                )
            current_fp = await GenerationContentFingerprintService(
                self._session,
                settings=self._settings,
                qdrant_client_factory=(
                    self._qdrant_client_factory or self._new_qdrant_client
                ),
            ).calculate(kb_id, target, measure_qdrant=True)
            if latest_passed.generation_manifest_hash != current_fp.generation_manifest_hash:
                raise AppError(
                    AppErrorCode.generation_validation_stale,
                    "回滚目标快照内容与历史通过验收证据不一致。",
                    status_code=409,
                )
            if (
                not latest_passed.qdrant_content_fingerprint
                or latest_passed.qdrant_content_fingerprint != current_fp.qdrant_content_fingerprint
            ):
                raise AppError(
                    AppErrorCode.generation_validation_stale,
                    "回滚目标向量库数据指纹与历史通过验收证据不一致。",
                    status_code=409,
                )
            validation_evidence_expired = False
            expires_at = latest_passed.expires_at
            if expires_at is not None:
                exp_utc = expires_at if expires_at.tzinfo is not None else expires_at.replace(tzinfo=UTC)
                validation_evidence_expired = exp_utc < now

            switched = await KBLeaseService(self._session).switch_active_generation(
                lease,
                target_generation_id=target.id,
                expected_active_generation_id=active.id if active else None,
                target_workspace_path=target.workspace_path,
                now=now,
                rollback=True,
            )
            if not switched:
                raise AppError(
                    AppErrorCode.concurrent_promote,
                    "Active Generation 已被其他实例修改。",
                    status_code=409,
                )
            job = await self._job_repo.find_by_candidate(target.id)
            await self._apply_document_state(job, active_now=True, generation=target)
            await self._sync_active_knowledge_base_metadata(kb_id, target, job)
            if job is not None:
                job.status = UpdateJobStatus.rolled_back
                job.approved_by = approved_by or "api"
            if self._runtime_manager is not None:
                await self._runtime_manager.close_runtime(kb_id)
            await self._session.commit()
            operational_metrics.increment("rollback_total")
            return {
                "status": "rolled_back",
                "generation_id": target_generation_id,
                "knowledge_base_id": kb_id,
                "active_generation_id": target_generation_id,
                "previous_generation_id": active.id if active else None,
                "rollback_mode": "emergency_archived",
                "validation_evidence_expired": validation_evidence_expired,
            }

    async def generation_diff(self, kb_id: str, generation_id: str) -> dict[str, Any]:
        await self._require_kb(kb_id)
        generation = await self._generation_repo.get(generation_id)
        if generation is None or generation.knowledge_base_id != kb_id:
            raise AppError(
                AppErrorCode.generation_not_found, f"Generation 不存在: {generation_id}"
            )
        active = await self._generation_repo.get_active(kb_id)
        job = await self._job_repo.find_by_candidate(generation_id)
        result: dict[str, Any] = {
            "knowledge_base_id": kb_id,
            "candidate_generation_id": generation_id,
            "candidate_generation": generation.generation,
            "active_generation_id": active.id if active else None,
            "active_generation": active.generation if active else None,
        }
        if job is not None:
            result["operation"] = job.operation.value
            result["document_id"] = job.document_id
            result["old_content_sha256"] = job.old_content_sha256
            result["new_content_sha256"] = job.new_content_sha256
            result["chunk_stats"] = (job.metrics or {}).get("chunk_stats")
            result["entity_relation_delta"] = (job.metrics or {}).get(
                "entity_relation_delta"
            )
            result["documents"] = (job.result or {}).get("documents") or []
        return result

    # ------------------------------------------------------------------
    # Jobs
    # ------------------------------------------------------------------

    async def get_job(self, kb_id: str, job_id: str) -> dict[str, Any]:
        await self._require_kb(kb_id)
        job = await self._job_repo.get_by_kb_and_id(kb_id, job_id)
        if job is None:
            raise AppError(AppErrorCode.update_job_not_found, f"更新任务不存在: {job_id}")
        return self._job_summary(job)

    async def execute_job(
        self,
        kb_id: str,
        job_id: str,
        *,
        actor: str | None = None,
    ) -> dict[str, Any]:
        """Build one pending UpdateJob into an isolated candidate generation.

        This is intentionally synchronous for LifecycleTask compatibility. It
        does not validate or promote the candidate; those remain explicit
        existing lifecycle operations.
        """
        await self._require_kb(kb_id)
        job = await self._job_repo.get_by_kb_and_id(kb_id, job_id)
        if job is None:
            raise AppError(AppErrorCode.update_job_not_found, f"更新任务不存在: {job_id}")
        if job.candidate_generation_id is not None:
            candidate = await self._generation_repo.get(job.candidate_generation_id)
            if candidate is not None and candidate.status in {
                VectorIndexGenerationStatus.building,
                VectorIndexGenerationStatus.validating,
                VectorIndexGenerationStatus.ready,
                VectorIndexGenerationStatus.active,
            }:
                if (
                    candidate.status == VectorIndexGenerationStatus.building
                    and job.current_stage != "awaiting_validation"
                ):
                    raise AppError(
                        AppErrorCode.invalid_state_transition,
                        "Candidate construction is incomplete; inspect or resume the job before reporting success.",
                        status_code=409,
                    )
                return {
                    "status": "candidate_built",
                    "idempotent": True,
                    "knowledge_base_id": kb_id,
                    "job_id": job.id,
                    "document_id": job.document_id,
                    "operation": job.operation.value,
                    "candidate_generation_id": candidate.id,
                    "candidate_generation": candidate.generation,
                }
        if job.status not in {
            UpdateJobStatus.pending,
            UpdateJobStatus.recovery_required,
        }:
            raise AppError(
                AppErrorCode.invalid_state_transition,
                f"更新任务状态为 {job.status.value}，无法构建候选 Generation",
                status_code=409,
            )
        return await self._execute_persisted_job(kb_id, job.id, actor=actor)

    async def resume_job(
        self,
        kb_id: str,
        job_id: str,
        *,
        actor: str | None = None,
    ) -> dict[str, Any]:
        """Resume an interrupted update job (pending/building with no ready
        candidate) after a service restart."""
        kb = await self._require_kb(kb_id)
        initial_job = await self._job_repo.get_by_kb_and_id(kb_id, job_id)
        if initial_job is None:
            raise AppError(AppErrorCode.update_job_not_found, f"更新任务不存在: {job_id}")
        resolved_cfg = resolve_job_config_snapshot(initial_job, self._settings, kb)
        old_doc = None
        async with self._writer_lease(
            kb_id,
            actor=actor,
            operation="resume_bootstrap_job" if resolved_cfg.is_bootstrap else "resume_update_job",
            ttl=timedelta(minutes=2),
            max_attempts=3,
        ):
            kb = await self._require_kb(kb_id)
            job = await self._job_repo.get_by_kb_and_id(kb_id, job_id)
            if job is None:
                raise AppError(AppErrorCode.update_job_not_found, f"更新任务不存在: {job_id}")
            await self._session.refresh(job)
            candidate = None
            if job.candidate_generation_id is not None:
                candidate = await self._generation_repo.get(job.candidate_generation_id)
                if candidate is not None:
                    await self._session.refresh(candidate)
            if job.status in (UpdateJobStatus.ready, UpdateJobStatus.promoted):
                return {"status": "already_complete", "job_id": job_id}
            if candidate is not None and candidate.status in (
                VectorIndexGenerationStatus.ready,
                VectorIndexGenerationStatus.active,
            ):
                return {"status": "already_complete", "job_id": job_id}

            resolved_cfg = resolve_job_config_snapshot(job, self._settings, kb)
            if resolved_cfg.is_bootstrap:
                if job.status == UpdateJobStatus.cancelled or job.cancel_requested_at is not None:
                    raise AppError(
                        AppErrorCode.invalid_state_transition,
                        "已取消的 bootstrap 任务不能恢复，请重新发起 POST /generations/bootstrap",
                        status_code=409,
                    )
                if job.status not in (
                    UpdateJobStatus.pending,
                    UpdateJobStatus.building,
                    UpdateJobStatus.failed,
                    UpdateJobStatus.recovery_required,
                ):
                    raise AppError(
                        AppErrorCode.invalid_state_transition,
                        f"bootstrap 任务当前状态为 {job.status.value}，无法恢复",
                        status_code=409,
                    )
                if not await self._is_empty_kb_for_bootstrap(kb_id):
                    raise AppError(
                        AppErrorCode.invalid_state_transition,
                        "知识库已有生效代际或活跃文档，无法恢复 bootstrap 任务",
                        status_code=409,
                    )
                await self._require_no_competing_job_or_ready(kb_id, exclude_job_id=job.id)
                await self._verify_bootstrap_bindings_current(
                    kb_id, resolved_cfg.document_bindings
                )
            else:
                await self._require_no_competing_job_or_ready(kb_id, exclude_job_id=job.id)
                if job.operation == UpdateOperation.replace:
                    replaced_id = (job.metrics or {}).get("replaced_document_id")
                    if replaced_id:
                        old_doc = await self._doc_repo.get(str(replaced_id))
                elif job.operation == UpdateOperation.delete and job.document_id:
                    old_doc = await self._doc_repo.get(job.document_id)

            if candidate is not None:
                candidate.status = VectorIndexGenerationStatus.failed
                candidate.last_error = "superseded by deterministic recovery rebuild"
            job.retry_count += 1
            job.status = UpdateJobStatus.recovery_required
            job.candidate_generation_id = None
            await self._session.commit()
        return await self._execute_persisted_job(
            kb_id,
            job_id,
            old_doc=old_doc,
            actor=actor,
        )

    async def _finalize_cancelled_job_under_lease(
        self,
        kb_id: str,
        job_id: str,
        *,
        actor: str | None = None,
    ) -> dict[str, Any]:
        job = await self._job_repo.get_by_kb_and_id(kb_id, job_id)
        if job is None:
            raise AppError(AppErrorCode.update_job_not_found, "更新任务不存在。")
        if job.status == UpdateJobStatus.cancelled:
            return {"status": "cancelled", "job_id": job_id, "idempotent": True}
        if job.status in {UpdateJobStatus.promoted, UpdateJobStatus.rolled_back}:
            raise AppError(
                AppErrorCode.invalid_state_transition,
                "已发布或已回滚的任务不能取消。",
                status_code=409,
            )
        job.status = UpdateJobStatus.cancelled
        job.current_stage = "cancelled"
        job.approved_by = actor or "admin:local-dev"
        job.cancel_requested_at = job.cancel_requested_at or _utcnow()
        job.finished_at = _utcnow()
        if job.attempt > 0 and re.fullmatch(r"[a-f0-9]{8,64}", job.id):
            attempt_root = kb_parsed_attempt_root(kb_id, job.id, job.attempt)
            if attempt_root.exists():
                shutil.rmtree(attempt_root, ignore_errors=True)
        if job.candidate_generation_id:
            candidate = await self._generation_repo.get(job.candidate_generation_id)
            if candidate is not None and candidate.status != VectorIndexGenerationStatus.active:
                candidate.status = VectorIndexGenerationStatus.failed
                candidate.last_error = "update job cancelled; retained for GC"
        if job.operation in {UpdateOperation.add, UpdateOperation.replace} and job.document_id:
            cancelled_document = await self._doc_repo.get(job.document_id)
            if cancelled_document is not None:
                cancelled_document.status = DocumentStatus.failed
                cancelled_document.is_active = False
        await self._session.commit()
        return {"status": "cancelled", "job_id": job_id, "idempotent": False}

    async def cancel_job(
        self,
        kb_id: str,
        job_id: str,
        *,
        actor: str | None = None,
    ) -> dict[str, Any]:
        await self._require_kb(kb_id)
        job = await self._job_repo.get_by_kb_and_id(kb_id, job_id)
        if job is None:
            raise AppError(AppErrorCode.update_job_not_found, "更新任务不存在。")
        if job.status == UpdateJobStatus.cancelled:
            return {"status": "cancelled", "job_id": job_id, "idempotent": True}
        if job.status in {UpdateJobStatus.promoted, UpdateJobStatus.rolled_back}:
            raise AppError(
                AppErrorCode.invalid_state_transition,
                "已发布或已回滚的任务不能取消。",
                status_code=409,
            )

        in_flight = job.status in {
            UpdateJobStatus.claimed,
            UpdateJobStatus.running,
            UpdateJobStatus.building,
            UpdateJobStatus.validating,
        }
        already_requested = job.cancel_requested_at is not None
        if in_flight:
            await self._job_repo.request_cancel(
                kb_id,
                job_id,
                actor=actor or "admin:local-dev",
                now=_utcnow(),
            )
            await self._session.commit()
        _signal_job_cancel(job_id)

        try:
            async with self._writer_lease(
                kb_id,
                actor=actor,
                operation="cancel_update_job",
                ttl=timedelta(minutes=2),
                max_attempts=4 if in_flight else 20,
            ):
                return await self._finalize_cancelled_job_under_lease(
                    kb_id, job_id, actor=actor
                )
        except AppError as exc:
            if in_flight and exc.code == AppErrorCode.knowledge_base_busy:
                return {
                    "status": "cancel_requested",
                    "job_id": job_id,
                    "idempotent": already_requested,
                }
            raise

    async def list_jobs(self, kb_id: str) -> list[dict[str, Any]]:
        await self._require_kb(kb_id)
        jobs = await self._job_repo.list_by_kb(kb_id)
        return [self._job_summary(j) for j in jobs]

    # ------------------------------------------------------------------
    # Candidate build
    # ------------------------------------------------------------------

    async def _execute_persisted_job(
        self,
        kb_id: str,
        job_id: str,
        *,
        old_doc: Any | None = None,
        actor: str | None = None,
    ) -> dict[str, Any]:
        job = await self._job_repo.get(job_id)
        if job is None:
            raise AppError(AppErrorCode.update_job_not_found, "更新任务不存在。")
        worker_id = f"sync:{actor or job.created_by}"[:100]
        async with self._writer_lease(
            kb_id,
            actor=worker_id,
            operation="update_job",
            ttl=timedelta(hours=2),
        ) as lease:
            claimed = await self._job_repo.claim_specific(
                job_id,
                worker_id=worker_id,
                lease_token=lease.lease_token,
                fencing_token=lease.fencing_token,
                now=_utcnow(),
                lease_expires_at=lease.expires_at,
            )
            if claimed is None:
                raise AppError(
                    AppErrorCode.invalid_state_transition,
                    "更新任务无法被当前 worker 领取。",
                    status_code=409,
                )
            raw_ckpt = claimed.checkpoint or {}
            raw_refs = raw_ckpt.get("parsed_artifact_references")
            parsed_refs: dict[str, ParsedArtifactReference] = {}
            if isinstance(raw_refs, dict):
                for ref_doc_id, raw_ref in raw_refs.items():
                    parsed_item = ParsedArtifactReference.from_checkpoint(raw_ref)
                    if parsed_item is not None and parsed_item.attempt == claimed.attempt:
                        parsed_refs[str(ref_doc_id)] = parsed_item
            context = ClaimedExecutionContext(
                job_id=claimed.id,
                knowledge_base_id=claimed.knowledge_base_id,
                attempt=claimed.attempt,
                worker_id=worker_id,
                lease_token=lease.lease_token,
                fencing_token=lease.fencing_token,
                lease_expires_at=lease.expires_at,
                parsed_artifact_reference=ParsedArtifactReference.from_checkpoint(
                    raw_ckpt.get("parsed_artifact_reference")
                )
                if (raw_ckpt.get("parsed_artifact_reference") or {}).get("attempt")
                == claimed.attempt
                else None,
                parsed_artifact_references=parsed_refs,
            )
            result = await self._run_job(kb_id, job_id, old_doc=old_doc, context=context)
            if not await KBLeaseService(self._session).is_current(lease, now=_utcnow()):
                await self._session.rollback()
                raise AppError(
                    AppErrorCode.knowledge_base_busy,
                    "更新任务租约已失效，结果未提交。",
                    status_code=409,
                )
            post_status, post_cancel_at = await self._job_repo.get_cancel_state(job_id)
            if post_status == UpdateJobStatus.cancelled or post_cancel_at is not None:
                await self._session.rollback()
                await self._finalize_cancelled_job_under_lease(kb_id, job_id, actor=actor)
                raise MinerUCancelledError("Update job cancelled before final commit")
            await self._session.commit()
            return result

    async def execute_claimed_job(
        self, context: ClaimedExecutionContext, *, old_doc: Any | None = None
    ) -> dict[str, Any]:
        """Consume an existing Worker claim without acquiring another claim.

        This is an integration boundary only; it starts no Worker or poller.
        The persisted job and KB lease are checked before candidate work.
        """
        job = await self._job_repo.get_by_kb_and_id(context.knowledge_base_id, context.job_id)
        if job is None or (job.worker_id, job.lease_token, job.fencing_token, job.attempt) != (
            context.worker_id, context.lease_token, context.fencing_token, context.attempt
        ):
            raise AppError(AppErrorCode.invalid_state_transition, "Update job claim is not current.", status_code=409)
        lease = LeaseHandle(
            kb_id=context.knowledge_base_id,
            owner=context.worker_id,
            lease_token=context.lease_token,
            fencing_token=context.fencing_token,
            expires_at=context.lease_expires_at,
        )
        if not await KBLeaseService(self._session).is_current(lease, now=_utcnow()):
            raise AppError(AppErrorCode.knowledge_base_busy, "Update job lease is not current.", status_code=409)
        return await self._run_job(context.knowledge_base_id, context.job_id, old_doc=old_doc, context=context)

    async def _run_job(
        self,
        kb_id: str,
        job_id: str,
        *,
        old_doc: Any | None = None,
        context: ClaimedExecutionContext | None = None,
    ) -> dict[str, Any]:
        """Build the candidate generation for one update job."""
        job = await self._job_repo.get(job_id)
        if job is None:
            raise RuntimeError(f"Update job {job_id} not found")
        kb = await self._kb_repo.get(kb_id)
        if kb is None:
            raise RuntimeError(f"Knowledge base {kb_id} not found")
        started = time.perf_counter()
        parsed_staging_dir: Path | None = None
        attempt_root: Path | None = None
        generation = None
        job_cancel_event = (
            self._cancel_event if self._cancel_event is not None else asyncio.Event()
        )
        _ACTIVE_JOB_CANCEL_EVENTS[job_id] = job_cancel_event
        try:
            async def _abort_check() -> None:
                if job_cancel_event.is_set():
                    raise MinerUCancelledError("Update job cancelled")
                status_now, cancel_at = await self._job_repo.get_cancel_state(job_id)
                if status_now == UpdateJobStatus.cancelled or cancel_at is not None:
                    job_cancel_event.set()
                    raise MinerUCancelledError("Update job cancelled in DB")
                if context is not None:
                    lease = LeaseHandle(
                        kb_id=context.knowledge_base_id,
                        owner=context.worker_id,
                        lease_token=context.lease_token,
                        fencing_token=context.fencing_token,
                        expires_at=context.lease_expires_at,
                    )
                    if not await KBLeaseService(self._session).is_current(lease, now=_utcnow()):
                        raise MinerULeaseLostError("Update job lease lost during parsing")

            init_status, init_cancel_at = await self._job_repo.get_cancel_state(job_id)
            if (
                job_cancel_event.is_set()
                or init_status == UpdateJobStatus.cancelled
                or init_cancel_at is not None
            ):
                job_cancel_event.set()
                raise MinerUCancelledError("Update job cancelled before execution")
            resolved_job_cfg = resolve_job_config_snapshot(job, self._settings, kb)
            candidate_cfg_snapshot = resolved_job_cfg.strategy_config_snapshot
            candidate_cfg_hash = resolved_job_cfg.declared_strategy_hash
            (
                effective_embedding_model,
                effective_embedding_dim,
            ) = self._resolve_candidate_embedding_config(kb, job, candidate_cfg_snapshot)
            source_generation = None
            if (
                job.operation == UpdateOperation.reindex
                and resolved_job_cfg.source_generation_id is not None
            ):
                source_generation = await self._generation_repo.get(
                    resolved_job_cfg.source_generation_id
                )
                if source_generation is None or source_generation.knowledge_base_id != kb_id:
                    raise RuntimeError(
                        f"Source generation {resolved_job_cfg.source_generation_id} not found"
                    )
                if source_generation.status not in (
                    VectorIndexGenerationStatus.archived,
                    VectorIndexGenerationStatus.active,
                ):
                    raise RuntimeError("Source generation must be archived or active")
                self._require_frozen_generation_snapshot(source_generation)

            active = await self._generation_repo.get_active(kb_id)
            if active is not None and job.operation != UpdateOperation.reindex:
                self._verify_incremental_embedding_compatibility(
                    kb_id=kb_id,
                    kb=kb,
                    job=job,
                    active=active,
                    candidate_cfg_snapshot=candidate_cfg_snapshot,
                    candidate_embedding=(effective_embedding_model, effective_embedding_dim),
                )

            stats = {
                "added_chunks": 0,
                "reused_chunks": 0,
                "invalidated_chunks": 0,
            }
            t_parse = t_embed = t_graph = 0.0

            bootstrap_docs: list[Any] | None = None
            bootstrap_fallback_dirs: dict[str, Path] = {}
            if resolved_job_cfg.is_bootstrap:
                if active is not None or not await self._is_empty_kb_for_bootstrap(kb_id):
                    raise AppError(
                        AppErrorCode.invalid_state_transition,
                        "知识库已存在生效代际或活跃文档，拒绝继续执行 bootstrap",
                        status_code=409,
                    )
                bootstrap_docs = await self._verify_bootstrap_bindings_current(
                    kb_id, resolved_job_cfg.document_bindings
                )
                parse_policy, chunker_cfg = self._resolve_parse_policy_and_chunker(
                    kb, candidate_cfg_snapshot
                )
                t0 = time.perf_counter()
                attempt_num = (
                    context.attempt
                    if context is not None
                    else max(1, int(getattr(job, "attempt", 0) or 1))
                )
                if attempt_root is None:
                    attempt_root = kb_parsed_attempt_root(kb_id, job.id, attempt_num)
                for bdoc in bootstrap_docs:
                    await _abort_check()
                    doc_staging_dir = kb_parsed_attempt_staging_dir(
                        kb_id,
                        context.job_id if context is not None else job_id,
                        attempt_num,
                        bdoc.id,
                    )
                    await self._parse_document_with_policy(
                        kb,
                        bdoc,
                        policy=parse_policy,
                        chunker_config=chunker_cfg,
                        artifact_dir=doc_staging_dir,
                        persist_document_metadata=False,
                        cancel_event=job_cancel_event,
                        abort_check=_abort_check,
                    )
                    await _abort_check()
                    if context is not None:
                        reference = ParsedArtifactReference(
                            job_id=context.job_id,
                            knowledge_base_id=context.knowledge_base_id,
                            attempt=context.attempt,
                            document_id=bdoc.id,
                            artifact_path=str(doc_staging_dir),
                            artifact_digest=_attempt_artifact_digest(doc_staging_dir),
                        )
                        registered = await self._job_repo.register_parsed_artifact_reference(
                            context.job_id,
                            worker_id=context.worker_id,
                            lease_token=context.lease_token,
                            fencing_token=context.fencing_token,
                            attempt=context.attempt,
                            reference=reference,
                            now=_utcnow(),
                            multi_document=True,
                        )
                        if not registered:
                            raise AppError(
                                AppErrorCode.knowledge_base_busy,
                                "Update job ownership changed before parsed artifact registration.",
                                status_code=409,
                            )
                        updated_refs = dict(context.parsed_artifact_references)
                        updated_refs[bdoc.id] = reference
                        context = replace(context, parsed_artifact_references=updated_refs)
                    else:
                        bootstrap_fallback_dirs[bdoc.id] = doc_staging_dir
                t_parse += time.perf_counter() - t0

            token = f"g{secrets.token_hex(12)}"
            candidate_workspace = kb_qdrant_generation_workspace(kb_id, token)
            collections = CollectionNameResolver(
                self._settings.qdrant_collection_prefix
            ).names_for(kb_id=kb_id, generation=token)
            generation = await self._generation_repo.create_shadow(
                knowledge_base_id=kb_id,
                backend=VectorBackend.qdrant.value,
                generation=token,
                workspace_path=str(candidate_workspace),
                collections=collections,
                document_manifest_hash="",
                child_chunks_manifest_hash=hashlib.sha256(
                    f"{job_id}:{token}".encode()
                ).hexdigest(),
                embedding_config_hash="",
                chunking_config_hash="",
                strategy_config_snapshot=candidate_cfg_snapshot,
                declared_strategy_hash=candidate_cfg_hash,
            )
            generation.status = VectorIndexGenerationStatus.building
            if context is None:
                await self._job_repo.mark_building(job_id, generation.id)
            else:
                bound = await self._job_repo.mark_building_fenced(
                    job_id,
                    worker_id=context.worker_id,
                    lease_token=context.lease_token,
                    fencing_token=context.fencing_token,
                    attempt=context.attempt,
                    candidate_generation_id=generation.id,
                    now=_utcnow(),
                )
                if not bound:
                    raise AppError(
                        AppErrorCode.invalid_state_transition,
                        "Update job claim is no longer current.",
                        status_code=409,
                    )
            await self._session.commit()
            # Candidate collections are always created up front (even when the
            # KB has no active generation yet) so namespaces are stable.
            ensure_embedding_dim = effective_embedding_dim
            ensure_client = self._new_qdrant_client()
            try:
                await self._ensure_collections(
                    ensure_client,
                    collections,
                    embedding_dim=ensure_embedding_dim,
                )
            finally:
                await ensure_client.close()

            # 1. Inherit unchanged content from the active generation.
            if active is not None and job.operation != UpdateOperation.reindex:
                t0 = time.perf_counter()
                reused = await self._inherit_active(
                    kb_id,
                    active,
                    generation,
                    candidate_workspace,
                    embedding_dim=ensure_embedding_dim,
                )
                stats["reused_chunks"] = reused
                t_graph += time.perf_counter() - t0

            # 2. Process the changed document.
            doc = (
                await self._doc_repo.get(job.document_id)
                if job.document_id is not None
                and job.operation != UpdateOperation.reindex
                else None
            )
            if job.operation == UpdateOperation.reparse:
                if doc is None:
                    raise RuntimeError("Reparse update job has no document")
                old_doc = doc
            removed_internal_ids: list[str] = []
            if job.operation in (
                UpdateOperation.add,
                UpdateOperation.replace,
                UpdateOperation.reparse,
            ) and doc is not None:
                t0 = time.perf_counter()
                attempt_root = (
                    kb_parsed_attempt_root(kb_id, context.job_id, context.attempt)
                    if context is not None else None
                )
                parsed_staging_dir = (
                    kb_parsed_attempt_staging_dir(kb_id, context.job_id, context.attempt, doc.id)
                    if context is not None else None
                )
                parse_policy, chunker_cfg = self._resolve_parse_policy_and_chunker(
                    kb, candidate_cfg_snapshot
                )

                parse_result = await self._parse_document_with_policy(
                    kb,
                    doc,
                    policy=parse_policy,
                    chunker_config=chunker_cfg,
                    artifact_dir=parsed_staging_dir,
                    persist_document_metadata=(
                        context is None and not (job.operation == UpdateOperation.reparse and doc.is_active)
                    ),
                    cancel_event=job_cancel_event,
                    abort_check=_abort_check,
                )
                t_parse += time.perf_counter() - t0
                if context is not None:
                    reference = ParsedArtifactReference(
                        job_id=context.job_id,
                        knowledge_base_id=context.knowledge_base_id,
                        attempt=context.attempt,
                        document_id=doc.id,
                        artifact_path=str(parsed_staging_dir),
                        artifact_digest=_attempt_artifact_digest(parsed_staging_dir),
                    )
                    registered = await self._job_repo.register_parsed_artifact_reference(
                        context.job_id,
                        worker_id=context.worker_id,
                        lease_token=context.lease_token,
                        fencing_token=context.fencing_token,
                        attempt=context.attempt,
                        reference=reference,
                        now=_utcnow(),
                    )
                    if not registered:
                        raise AppError(
                            AppErrorCode.knowledge_base_busy,
                            "Update job ownership changed before parsed artifact registration.",
                            status_code=409,
                        )
                    # Do NOT mutate user-visible metadata of an already active document during reparse.
                    if not (job.operation == UpdateOperation.reparse and doc.is_active):
                        metadata_written = await self._doc_repo.mark_parsed_fenced(
                            doc.id,
                            job_id=context.job_id,
                            knowledge_base_id=context.knowledge_base_id,
                            worker_id=context.worker_id,
                            lease_token=context.lease_token,
                            fencing_token=context.fencing_token,
                            attempt=context.attempt,
                            page_count=parse_result["page_count"],
                            parent_chunk_count=parse_result["parent_chunk_count"],
                            child_chunk_count=parse_result["child_chunk_count"],
                            now=_utcnow(),
                            parser_name=str(parse_result["parser_used"]),
                            parser_version=str(parse_result["parser_version"]),
                        )
                        if not metadata_written:
                            raise AppError(
                                AppErrorCode.knowledge_base_busy,
                                "Update job ownership changed before parsed metadata persistence.",
                                status_code=409,
                            )
                    context = replace(context, parsed_artifact_reference=reference)

            (
                snapshot_pairs,
                previous_children,
                snapshot_parents,
                doc_provenance,
            ) = await self._candidate_snapshot_pairs(
                kb_id=kb_id,
                active=active,
                source_generation=source_generation,
                job=job,
                changed_document=doc,
                old_document=old_doc,
                parsed_artifact_reference=(
                    context.parsed_artifact_reference if context is not None else None
                ),
                parsed_artifact_references=(
                    context.parsed_artifact_references if context is not None else None
                ),
                bootstrap_documents=bootstrap_docs,
                bootstrap_fallback_dirs=bootstrap_fallback_dirs or None,
            )
            snapshot = freeze_generation_child_chunks(
                candidate_workspace,
                generation_id=token,
                document_children=snapshot_pairs,
                document_parents=snapshot_parents,
                replace_existing=active is not None,
                document_provenance=doc_provenance,
                config_snapshot=candidate_cfg_snapshot,
                declared_strategy_hash=candidate_cfg_hash,
            )
            fingerprint = build_generation_fingerprint(
                kb,
                snapshot_pairs,
                config_snapshot=candidate_cfg_snapshot,
                embedding_model=effective_embedding_model,
                embedding_dim=effective_embedding_dim,
            )
            if snapshot.child_manifest_hash != fingerprint.child_chunks_manifest_hash:
                raise RuntimeError("candidate generation snapshot hash is not reproducible")
            generation.document_manifest_hash = fingerprint.document_manifest_hash
            generation.child_chunks_manifest_hash = fingerprint.child_chunks_manifest_hash
            generation.embedding_config_hash = fingerprint.embedding_config_hash
            generation.chunking_config_hash = fingerprint.chunking_config_hash
            generation.actual_provenance_hash = snapshot.actual_provenance_hash
            frozen_children = load_generation_child_chunks(
                candidate_workspace,
                expected_generation_id=token,
                expected_child_manifest_hash=generation.child_chunks_manifest_hash,
            )

            # Reindex must recreate vectors from the frozen input, including
            # when the active vector store has disappeared. Copying an empty
            # active collection is not a rebuild.
            if job.operation == UpdateOperation.reindex:
                t0 = time.perf_counter()
                documents = {document.id: document for document, _child in snapshot_pairs}
                for document in documents.values():
                    stats["added_chunks"] += await self._ingest_document(
                        kb,
                        generation,
                        candidate_workspace,
                        document,
                        children=[child for child in frozen_children if child.document_id == document.id],
                        embedding_model=effective_embedding_model,
                        embedding_dim=effective_embedding_dim,
                        persist_document_metadata=not resolved_job_cfg.is_bootstrap,
                    )
                t_embed += time.perf_counter() - t0

            if job.operation == UpdateOperation.reparse and old_doc is not None:
                t0 = time.perf_counter()
                removed_internal_ids = await self._remove_document_points(
                    kb_id,
                    generation,
                    candidate_workspace,
                    old_doc,
                    children=previous_children.get(old_doc.id, []),
                )
                stats["invalidated_chunks"] = len(removed_internal_ids)
                t_graph += time.perf_counter() - t0

            if job.operation in (
                UpdateOperation.add,
                UpdateOperation.replace,
                UpdateOperation.reparse,
            ) and doc is not None:
                t0 = time.perf_counter()
                added = await self._ingest_document(
                    kb,
                    generation,
                    candidate_workspace,
                    doc,
                    children=[child for child in frozen_children if child.document_id == doc.id],
                    embedding_model=effective_embedding_model,
                    embedding_dim=effective_embedding_dim,
                )
                stats["added_chunks"] = added
                t_embed += time.perf_counter() - t0

            if (
                job.operation in (UpdateOperation.replace, UpdateOperation.delete)
                and old_doc is not None
            ):
                t0 = time.perf_counter()
                removed_internal_ids = await self._remove_document_points(
                    kb_id,
                    generation,
                    candidate_workspace,
                    old_doc,
                    children=previous_children.get(old_doc.id, []),
                )
                stats["invalidated_chunks"] = len(removed_internal_ids)
                t_graph += time.perf_counter() - t0

            # Final consistency sweep: entity/relation references may use
            # different internal id encodings depending on the LightRAG build;
            # keep only references to chunks that exist in the candidate's
            # text-chunk store, removing any orphaned references precisely.
            self._sweep_orphan_references(candidate_workspace, generation)

            # 3. Counts (entity/relation delta).
            entity_relation_delta = await self._count_delta(
                kb_id, active, generation
            )
            if job.operation == UpdateOperation.reindex:
                actual = entity_relation_delta["candidate"]["chunks"]
                if actual != len(frozen_children):
                    raise RuntimeError(
                        f"Reindex candidate point count mismatch: expected {len(frozen_children)}, got {actual}"
                    )
            metrics = {
                "replaced_document_id": old_doc.id
                if job.operation == UpdateOperation.replace and old_doc is not None
                else None,
                "latencies": {
                    "parse_seconds": round(t_parse, 3),
                    "embedding_seconds": round(t_embed, 3),
                    "graph_seconds": round(t_graph, 3),
                    "validation_seconds": 0.0,
                    "total_seconds": round(time.perf_counter() - started, 3),
                },
                "chunk_stats": stats,
                "entity_relation_delta": entity_relation_delta,
            }
            if context is not None:
                await self._session.refresh(job)
            job.metrics = metrics
            republish_doc_ids = (
                {doc.id for doc, _ in snapshot_pairs}
                if (source_generation is not None or resolved_job_cfg.is_bootstrap)
                else None
            )
            job.result = {
                "documents": await self._document_state_snapshot(
                    kb_id, job, override_active_ids=republish_doc_ids
                ),
                "candidate_generation": token,
            }
            end_status, end_cancel_at = await self._job_repo.get_cancel_state(job_id)
            if (
                job_cancel_event.is_set()
                or end_status == UpdateJobStatus.cancelled
                or end_cancel_at is not None
            ):
                job_cancel_event.set()
                raise MinerUCancelledError("Update job cancelled before candidate publication")
            job.current_stage = "awaiting_validation"
            await self._session.flush()
            return {
                "status": "candidate_built",
                "knowledge_base_id": kb_id,
                "job_id": job_id,
                "document_id": job.document_id,
                "operation": job.operation.value,
                "candidate_generation_id": generation.id,
                "candidate_generation": token,
                "metrics": metrics,
            }
        except Exception as error:
            if parsed_staging_dir is not None and parsed_staging_dir.exists():
                shutil.rmtree(parsed_staging_dir, ignore_errors=True)
            if attempt_root is not None and attempt_root.exists():
                shutil.rmtree(attempt_root, ignore_errors=True)
            db_status, db_cancel_at = await self._job_repo.get_cancel_state(job_id)
            is_cancelled = (
                isinstance(error, MinerUCancelledError)
                or getattr(error, "error_code", None) == "MINERU_JOB_CANCELLED"
                or job_cancel_event.is_set()
                or db_status == UpdateJobStatus.cancelled
                or db_cancel_at is not None
            )
            if generation is not None and generation.status != VectorIndexGenerationStatus.active:
                generation.status = VectorIndexGenerationStatus.failed
                generation.last_error = (
                    "update job cancelled; retained for GC"
                    if is_cancelled
                    else _sanitize_error(error)[:450]
                )
            await self._session.flush()
            if context is not None:
                if is_cancelled:
                    ok = await self._job_repo.mark_cancelled_fenced(
                        job_id,
                        knowledge_base_id=context.knowledge_base_id,
                        worker_id=context.worker_id,
                        lease_token=context.lease_token,
                        fencing_token=context.fencing_token,
                        attempt=context.attempt,
                        actor=None,
                        now=_utcnow(),
                    )
                else:
                    ok = await self._job_repo.mark_failed_fenced(
                        job_id,
                        knowledge_base_id=context.knowledge_base_id,
                        worker_id=context.worker_id,
                        lease_token=context.lease_token,
                        fencing_token=context.fencing_token,
                        attempt=context.attempt,
                        error_code="build_failed",
                        sanitized_error_message=_sanitize_error(error),
                        now=_utcnow(),
                    )
                if not ok:
                    await self._session.rollback()
                    raise
            if job.operation in {UpdateOperation.add, UpdateOperation.replace} and job.document_id:
                failed_document = await self._doc_repo.get(job.document_id)
                if failed_document is not None:
                    failed_document.status = DocumentStatus.failed
                    failed_document.is_active = False
            if context is None:
                if is_cancelled:
                    job.status = UpdateJobStatus.cancelled
                    job.current_stage = "cancelled"
                    job.cancel_requested_at = job.cancel_requested_at or _utcnow()
                    job.error_code = "MINERU_JOB_CANCELLED"
                    job.sanitized_error_message = "Update job cancelled"
                    job.finished_at = _utcnow()
                else:
                    await self._job_repo.mark_failed(
                        job_id,
                        error_code="build_failed",
                        sanitized_error_message=_sanitize_error(error),
                    )
            await self._session.commit()
            raise
        finally:
            if _ACTIVE_JOB_CANCEL_EVENTS.get(job_id) is job_cancel_event:
                _ACTIVE_JOB_CANCEL_EVENTS.pop(job_id, None)

    def _resolve_candidate_embedding_config(
        self,
        kb: Any,
        job: Any,
        candidate_cfg_snapshot: Mapping[str, Any] | None,
    ) -> tuple[str, int]:
        """Resolve the candidate generation's authoritative embedding model and dimension."""
        raw_model: Any = None
        raw_dim: Any = None
        if candidate_cfg_snapshot is not None:
            emb_sec = candidate_cfg_snapshot.get("embedding") or {}
            raw_model = emb_sec.get("embedding_model")
            raw_dim = emb_sec.get("embedding_dim")
        else:
            ckpt = dict(getattr(job, "checkpoint", None) or {})
            input_snap = ckpt.get("input_snapshot")
            cfg_sec = (
                input_snap.get("configuration")
                if isinstance(input_snap, Mapping)
                else None
            )
            if (
                isinstance(cfg_sec, Mapping)
                and cfg_sec.get("embedding_model") is not None
                and cfg_sec.get("embedding_dimension") is not None
            ):
                raw_model = cfg_sec.get("embedding_model")
                raw_dim = cfg_sec.get("embedding_dimension")
            else:
                raw_model = getattr(kb, "embedding_model", None) or self._settings.embedding_model
                raw_dim = getattr(kb, "embedding_dimension", None) or self._settings.embedding_dim

        model = raw_model.strip() if isinstance(raw_model, str) else ""
        dim: int | None = None
        if not isinstance(raw_dim, bool):
            try:
                parsed_dim = int(raw_dim)
                if parsed_dim > 0:
                    dim = parsed_dim
            except (TypeError, ValueError):
                dim = None
        if not model or dim is None:
            raise AppError(
                AppErrorCode.generation_invalid_state,
                "候选代际缺少有效的 embedding 模型或维度配置，无法执行增量继承；"
                "请使用 reindex 路径从冻结切块重新生成整套向量。",
                status_code=409,
            )
        return model, dim

    def _verify_incremental_embedding_compatibility(
        self,
        *,
        kb_id: str,
        kb: Any,
        job: Any,
        active: Any,
        candidate_cfg_snapshot: Mapping[str, Any] | None,
        candidate_embedding: tuple[str, int] | None = None,
    ) -> tuple[str, int]:
        """Verify active vs candidate embedding model & dim before copying active vectors."""
        candidate_model, candidate_dim = (
            candidate_embedding
            if candidate_embedding is not None
            else self._resolve_candidate_embedding_config(kb, job, candidate_cfg_snapshot)
        )
        active_workspace = resolve_generation_workspace(
            active.workspace_path, kb_id=kb_id, generation=active.generation
        )
        manifest_path = generation_retrieval_dir(active_workspace) / "chunk_manifest.json"
        active_manifest = None
        if manifest_path.is_file():
            try:
                active_manifest = load_generation_manifest(
                    active_workspace,
                    expected_generation_id=active.generation,
                    expected_child_manifest_hash=getattr(active, "child_chunks_manifest_hash", None)
                    or None,
                )
            except GenerationArtifactError as exc:
                raise AppError(
                    AppErrorCode.generation_invalid_state,
                    f"无法读取或校验 active 代际切块清单以确认 embedding 兼容性（{exc}）；"
                    "请使用 reindex 路径从冻结切块重新生成整套向量。",
                    status_code=409,
                ) from exc

        try:
            resolved_active = resolve_generation_config(active, active_manifest)
        except GenerationConfigIntegrityError as exc:
            raise AppError(
                AppErrorCode.generation_invalid_state,
                f"active 代际冻结配置校验失败，无法确认 embedding 兼容性（{exc.message}）；"
                "请使用 reindex 路径从冻结切块重新生成整套向量。",
                status_code=409,
            ) from exc

        verified_active: tuple[str, int] | None = None
        if resolved_active.config_authenticated and resolved_active.snapshot is not None:
            emb_sec = resolved_active.snapshot.get("embedding") or {}
            act_model_raw = emb_sec.get("embedding_model")
            act_dim_raw = emb_sec.get("embedding_dim")
            if (
                not isinstance(act_model_raw, str)
                or not act_model_raw.strip()
                or isinstance(act_dim_raw, bool)
                or int(act_dim_raw or 0) <= 0
            ):
                raise AppError(
                    AppErrorCode.generation_invalid_state,
                    "active 代际冻结配置中的 embedding 模型或维度无效，无法确认增量继承兼容性；"
                    "请使用 reindex 路径从冻结切块重新生成整套向量。",
                    status_code=409,
                )
            verified_active = (act_model_raw.strip(), int(act_dim_raw))

        meta_path = active_workspace / INDEX_METADATA_FILENAME
        if meta_path.is_file():
            try:
                metadata = json.loads(meta_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise AppError(
                    AppErrorCode.generation_invalid_state,
                    f"active 工作区索引元数据 {INDEX_METADATA_FILENAME} 不可读（{exc}）；"
                    "请使用 reindex 路径从冻结切块重新生成整套向量。",
                    status_code=409,
                ) from exc
            if not isinstance(metadata, Mapping):
                raise AppError(
                    AppErrorCode.generation_invalid_state,
                    f"active 工作区索引元数据 {INDEX_METADATA_FILENAME} 格式非法；"
                    "请使用 reindex 路径从冻结切块重新生成整套向量。",
                    status_code=409,
                )
            meta_model = metadata.get("embedding_model")
            meta_dim = metadata.get("embedding_dim")
            if (
                not isinstance(meta_model, str)
                or not meta_model.strip()
                or isinstance(meta_dim, bool)
                or not isinstance(meta_dim, int)
                or meta_dim <= 0
            ):
                raise AppError(
                    AppErrorCode.generation_invalid_state,
                    f"active 工作区索引元数据 {INDEX_METADATA_FILENAME} 缺少有效 embedding_model/embedding_dim；"
                    "请使用 reindex 路径从冻结切块重新生成整套向量。",
                    status_code=409,
                )
            meta_pair = (meta_model.strip(), meta_dim)
            if verified_active is not None:
                if meta_pair != verified_active:
                    raise AppError(
                        AppErrorCode.generation_invalid_state,
                        "active 代际冻结配置与工作区索引元数据不一致，拒绝增量继承；"
                        "请使用 reindex 路径从冻结切块重新生成整套向量。",
                        status_code=409,
                    )
            else:
                legacy_meta_hash = hashlib.sha256(
                    json.dumps(
                        {"model": meta_pair[0], "dimension": meta_pair[1]},
                        ensure_ascii=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    ).encode("utf-8")
                ).hexdigest()
                recorded_hash = getattr(active, "embedding_config_hash", None)
                if recorded_hash and recorded_hash != legacy_meta_hash:
                    raise AppError(
                        AppErrorCode.generation_invalid_state,
                        "active 代际的 embedding_config_hash 与工作区索引元数据不一致，拒绝增量继承；"
                        "请使用 reindex 路径从冻结切块重新生成整套向量。",
                        status_code=409,
                    )
                verified_active = meta_pair

        if verified_active is None:
            expected_legacy_hash = hashlib.sha256(
                json.dumps(
                    {"model": candidate_model, "dimension": candidate_dim},
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest()
            recorded_hash = getattr(active, "embedding_config_hash", None)
            if recorded_hash == expected_legacy_hash:
                verified_active = (candidate_model, candidate_dim)
            else:
                raise AppError(
                    AppErrorCode.generation_invalid_state,
                    f"无法确认 active 代际与候选 embedding ({candidate_model}, dim={candidate_dim}) 兼容；"
                    "请使用现有 reindex 路径从冻结切块重新生成整套向量。",
                    status_code=409,
                )

        if verified_active != (candidate_model, candidate_dim):
            raise AppError(
                AppErrorCode.generation_invalid_state,
                f"增量继承被拒绝：active 代际 embedding ({verified_active[0]}, dim={verified_active[1]}) "
                f"与候选 ({candidate_model}, dim={candidate_dim}) 不一致，不能混用不同模型或维度的向量；"
                "请使用现有 reindex 路径从冻结切块重新生成整套向量。",
                status_code=409,
            )
        return candidate_model, candidate_dim

    async def _inherit_active(
        self,
        kb_id: str,
        active: Any,
        candidate: Any,
        candidate_workspace: Path,
        *,
        embedding_dim: int | None = None,
    ) -> int:
        """Copy the active workspace and all Qdrant points into the candidate.

        Vectors are copied point-by-point (same deterministic point ids), so
        unchanged chunks are never re-embedded.  Provenance fields are
        injected into every copied point payload.
        """
        active_workspace = resolve_generation_workspace(
            active.workspace_path, kb_id=kb_id, generation=active.generation
        )
        if active_workspace.is_dir() and active_workspace.exists():
            if candidate_workspace.exists():
                shutil.rmtree(candidate_workspace, ignore_errors=True)
            candidate_workspace.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(active_workspace, candidate_workspace)
        else:
            candidate_workspace.mkdir(parents=True, exist_ok=True)
        # The inherited workspace storage lives under the active generation's
        # token directory; re-home it to the candidate token so LightRAG loads
        # the copied kv_store files under the new generation identity.
        active_token_dir = candidate_workspace / f"qdrant-{active.generation}"
        candidate_token_dir = candidate_workspace / f"qdrant-{candidate.generation}"
        if active_token_dir.is_dir() and not candidate_token_dir.exists():
            active_token_dir.rename(candidate_token_dir)

        reused = 0
        if active.collections and active.status not in (
            VectorIndexGenerationStatus.failed,
            VectorIndexGenerationStatus.deleted,
        ):
            client = self._new_qdrant_client()
            try:
                await self._ensure_collections(
                    client,
                    candidate.collections,
                    embedding_dim=embedding_dim,
                )
                for namespace in ("chunks", "entities", "relationships"):
                    src = active.collections.get(namespace)
                    dst = candidate.collections[namespace]
                    if not src or not await client.collection_exists(src):
                        continue
                    offset = None
                    while True:
                        records, next_offset = await client.scroll(
                            collection_name=src,
                            limit=1000,
                            with_payload=True,
                            with_vectors=True,
                            offset=offset,
                        )
                        points = [
                            models.PointStruct(
                                id=record.id,
                                vector=record.vector,
                                payload={
                                    **(record.payload or {}),
                                    "kb_id": kb_id,
                                    "generation": candidate.generation,
                                },
                            )
                            for record in records
                        ]
                        if points:
                            await client.upsert(dst, points, wait=True)
                            if namespace == "chunks":
                                reused += len(points)
                        if next_offset is None:
                            break
                        offset = next_offset
            finally:
                await client.close()
        return reused

    async def _candidate_snapshot_pairs(
        self,
        *,
        kb_id: str,
        active: Any | None,
        job: Any,
        changed_document: Any | None,
        old_document: Any | None,
        parsed_artifact_reference: ParsedArtifactReference | None = None,
        parsed_artifact_references: Mapping[str, ParsedArtifactReference] | None = None,
        bootstrap_documents: list[Any] | None = None,
        bootstrap_fallback_dirs: Mapping[str, Path] | None = None,
        source_generation: Any | None = None,
    ) -> tuple[
        list[tuple[Any, Any]],
        dict[str, list[Any]],
        list[tuple[Any, Any]],
        dict[str, dict[str, object]],
    ]:
        """Build the candidate's complete ChildChunk input + provenance before LightRAG sees it.

        Unchanged documents come from the active (or explicit source_generation) frozen snapshot;
        only a newly parsed candidate document may be sourced from its claimed attempt.
        """
        from industrial_rag.services.parse_service import load_child_chunks, load_parent_chunks

        inherit_gen = source_generation if source_generation is not None else active
        previous_children: dict[str, list[Any]] = {}
        previous_parents: dict[str, list[dict[str, object]]] = {}
        inherited_provenance: dict[str, dict[str, object]] = {}

        if inherit_gen is not None:
            inherit_workspace = resolve_generation_workspace(
                inherit_gen.workspace_path, kb_id=kb_id, generation=inherit_gen.generation
            )
            inherit_evidence = generation_artifact_evidence(
                inherit_workspace,
                expected_generation_id=inherit_gen.generation,
                expected_child_manifest_hash=inherit_gen.child_chunks_manifest_hash,
            )
            inherit_children = load_generation_child_chunks(
                inherit_workspace,
                expected_generation_id=inherit_gen.generation,
                expected_child_manifest_hash=inherit_gen.child_chunks_manifest_hash,
            )
            for child in inherit_children:
                previous_children.setdefault(child.document_id, []).append(child)
            for parent in load_generation_parent_records(
                inherit_workspace,
                expected_generation_id=inherit_gen.generation,
                expected_child_manifest_hash=inherit_gen.child_chunks_manifest_hash,
            ):
                previous_parents.setdefault(str(parent["document_id"]), []).append(parent)
            for row in extract_manifest_document_provenance(
                inherit_evidence.manifest, inherit_evidence.records
            ):
                inherited_provenance[str(row["document_id"])] = row

        if bootstrap_documents is not None:
            documents = list(bootstrap_documents)
        elif source_generation is not None and job.operation == UpdateOperation.reindex:
            documents = []
            for doc_entry in inherit_evidence.manifest.documents:
                doc_id = str(doc_entry.get("document_id") or "")
                found = await self._doc_repo.get(doc_id)
                if found is None or found.knowledge_base_id != kb_id:
                    raise RuntimeError(f"Source generation document {doc_id} not found in KB")
                documents.append(found)
        else:
            active_documents = await self._doc_repo.list_active_for_kb(kb_id)
            documents = [
                document
                for document in active_documents
                if old_document is None or document.id != old_document.id
            ]
            if (
                changed_document is not None
                and job.operation in (
                    UpdateOperation.add,
                    UpdateOperation.replace,
                    UpdateOperation.reparse,
                )
                and all(document.id != changed_document.id for document in documents)
            ):
                documents.append(changed_document)

        pairs: list[tuple[Any, Any]] = []
        parent_pairs: list[tuple[Any, Any]] = []
        doc_provenance: dict[str, dict[str, object]] = {}
        for document in documents:
            if bootstrap_documents is not None:
                ref = (
                    parsed_artifact_references.get(document.id)
                    if parsed_artifact_references is not None
                    else None
                )
                if ref is not None:
                    if (
                        ref.knowledge_base_id != kb_id
                        or ref.document_id != document.id
                        or ref.job_id != job.id
                        or ref.attempt != job.attempt
                    ):
                        raise RuntimeError(
                            "Bootstrap attempt parsed artifact reference does not match candidate ownership"
                        )
                    parsed_dir = validate_attempt_parsed_artifact(ref)
                elif bootstrap_fallback_dirs and document.id in bootstrap_fallback_dirs:
                    parsed_dir = bootstrap_fallback_dirs[document.id]
                else:
                    raise RuntimeError(
                        f"Bootstrap candidate missing attempt-owned parsed artifact reference for {document.id}"
                    )
                children = self._load_attempt_child_chunks(parsed_dir)
                parents = self._load_attempt_parent_chunks(parsed_dir)
                prov_path = parsed_dir / "parse_provenance.json"
                if prov_path.is_file():
                    prov_data = json.loads(prov_path.read_text(encoding="utf-8"))
                    doc_provenance[document.id] = {
                        "parser_used": prov_data.get("parser_used"),
                        "parser_version": prov_data.get("parser_version"),
                        "fallback_occurred": bool(prov_data.get("fallback_occurred", False)),
                        "fallback_reason": prov_data.get("fallback_reason"),
                        "zip_source_format": prov_data.get("zip_source_format"),
                        "physical_page_count": prov_data.get("physical_page_count"),
                        "parsed_page_count": prov_data.get("parsed_page_count"),
                        "provenance_verified": True,
                    }
            elif changed_document is not None and document.id == changed_document.id:
                reference = parsed_artifact_reference
                if reference is None:
                    raise RuntimeError("Candidate build requires an attempt-owned parsed artifact reference")
                if (
                    reference.knowledge_base_id != kb_id
                    or reference.document_id != document.id
                    or reference.job_id != job.id
                    or reference.attempt != job.attempt
                ):
                    raise RuntimeError("Attempt parsed artifact reference does not match candidate ownership")
                parsed_dir = validate_attempt_parsed_artifact(reference)
                children = self._load_attempt_child_chunks(parsed_dir)
                parents = self._load_attempt_parent_chunks(parsed_dir)
                prov_path = parsed_dir / "parse_provenance.json"
                if prov_path.is_file():
                    prov_data = json.loads(prov_path.read_text(encoding="utf-8"))
                    doc_provenance[document.id] = {
                        "parser_used": prov_data.get("parser_used"),
                        "parser_version": prov_data.get("parser_version"),
                        "fallback_occurred": bool(prov_data.get("fallback_occurred", False)),
                        "fallback_reason": prov_data.get("fallback_reason"),
                        "zip_source_format": prov_data.get("zip_source_format"),
                        "physical_page_count": prov_data.get("physical_page_count"),
                        "parsed_page_count": prov_data.get("parsed_page_count"),
                        "provenance_verified": True,
                    }
            elif inherit_gen is not None:
                children = previous_children.get(document.id, [])
                parents = previous_parents.get(document.id, [])
                if document.id in inherited_provenance:
                    doc_provenance[document.id] = inherited_provenance[document.id]
            else:
                parsed_dir = kb_parsed_documents_dir(kb_id) / document.id
                children = load_child_chunks(parsed_dir)
                parents = load_parent_chunks(parsed_dir)
                prov_path = parsed_dir / "current" / "parse_provenance.json"
                if prov_path.is_file():
                    prov_data = json.loads(prov_path.read_text(encoding="utf-8"))
                    doc_provenance[document.id] = {
                        "parser_used": prov_data.get("parser_used"),
                        "parser_version": prov_data.get("parser_version"),
                        "fallback_occurred": bool(prov_data.get("fallback_occurred", False)),
                        "fallback_reason": prov_data.get("fallback_reason"),
                        "zip_source_format": prov_data.get("zip_source_format"),
                        "physical_page_count": prov_data.get("physical_page_count"),
                        "parsed_page_count": prov_data.get("parsed_page_count"),
                        "provenance_verified": True,
                    }
            if not children:
                raise RuntimeError(
                    f"No provable child snapshot available for candidate document {document.id}"
                )
            pairs.extend((document, child) for child in children)
            parent_pairs.extend((document, parent) for parent in parents)
        return pairs, previous_children, parent_pairs, doc_provenance

    @staticmethod
    def _load_attempt_child_chunks(parsed_dir: Path) -> list[Any]:
        from industrial_rag.parser_models import ChildChunk

        path = parsed_dir / "child_chunks.jsonl"
        if not path.is_file():
            return []
        return [
            ChildChunk.from_dict(json.loads(line))
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    @staticmethod
    def _load_attempt_parent_chunks(parsed_dir: Path) -> list[dict[str, object]]:
        path = parsed_dir / "parent_chunks.jsonl"
        if not path.is_file():
            return []
        return [
            dict(json.loads(line))
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def _resolve_parse_policy_and_chunker(
        self,
        kb: Any,
        candidate_cfg_snapshot: Mapping[str, Any] | None,
    ) -> tuple[ParsePolicy, ChunkerConfig]:
        if candidate_cfg_snapshot is not None:
            parse_sec = candidate_cfg_snapshot["parse"]
            chunk_sec = candidate_cfg_snapshot["chunking"]
            strict_policy = str(parse_sec["strict_parser_policy"])
            policy = ParsePolicy(
                parser_pipeline=str(parse_sec["parser_pipeline"]),
                strict_parser_policy=strict_policy,
                fallback_to_pymupdf=(strict_policy == "allow_fallback"),
            )
            cfg = ChunkerConfig(
                parent_target_tokens=int(chunk_sec["parent_target_tokens"]),
                parent_max_tokens=int(chunk_sec["parent_max_tokens"]),
                child_target_tokens=int(chunk_sec["child_target_tokens"]),
                child_min_tokens=int(chunk_sec["child_min_tokens"]),
                child_max_tokens=int(chunk_sec["child_max_tokens"]),
                child_overlap_tokens=int(chunk_sec["child_overlap_tokens"]),
                table_aware_chunking=bool(chunk_sec["table_aware_chunking"]),
                strategy=str(chunk_sec["chunking_strategy"]),
                version=str(chunk_sec["chunking_version"]),
            )
            return policy, cfg
        # Legacy / none / v1 snapshot: strictly stay on PyMuPDF baseline (never switch implicitly to MinerU).
        return (
            ParsePolicy(
                parser_pipeline="pymupdf_v1",
                strict_parser_policy="allow_fallback",
                fallback_to_pymupdf=True,
            ),
            ChunkerConfig(strategy="pymupdf-v1"),
        )

    async def _parse_document_with_policy(
        self,
        kb: Any,
        doc: Any,
        *,
        policy: ParsePolicy,
        chunker_config: ChunkerConfig,
        artifact_dir: Path | None = None,
        persist_document_metadata: bool = True,
        cancel_event: asyncio.Event | None = None,
        abort_check: Callable[[], Any] | None = None,
    ) -> dict[str, Any]:
        pdf_path = resolve_registered_pdf(
            doc.file_path, kb_id=kb.id,
            stored_file_name=doc.stored_file_name, file_hash=doc.file_hash,
        )
        parsed_doc_dir = kb_parsed_documents_dir(kb.id) / doc.id
        current_dir = artifact_dir or parsed_doc_dir / "current"
        unified = await parse_pdf_with_policy(
            pdf_path=pdf_path,
            source_file=doc.original_file_name,
            file_hash=doc.file_hash,
            settings=self._settings,
            policy=policy,
            staging_dir=current_dir,
            chunker_config=chunker_config,
            mineru_client_factory=self._mineru_client_factory,
            cancel_event=cancel_event if cancel_event is not None else self._cancel_event,
            abort_check=abort_check,
            clock=self._clock,
        )
        parents = list(unified.parents)
        children = list(unified.children)
        full_provenance = write_parsed_artifacts(
            current_dir,
            document_id=doc.id,
            source_pdf_sha256=doc.file_hash,
            parents=parents,
            children=children,
            provenance=unified.provenance,
        )
        if artifact_dir is not None:
            (current_dir / "complete.json").write_text(
                json.dumps(
                    {
                        "document_id": doc.id,
                        "child_chunk_count": len(children),
                        "parent_chunk_count": len(parents),
                        "parser_used": full_provenance["parser_used"],
                    },
                    sort_keys=True,
                ),
                encoding="utf-8",
            )
        page_count = unified.page_count
        if persist_document_metadata:
            await self._doc_repo.update(
                doc.id,
                page_count=page_count,
                parent_chunk_count=len(parents),
                child_chunk_count=len(children),
                parse_status="done",
                status=DocumentStatus.parsed,
                parser_name=str(full_provenance["parser_used"]),
                parser_version=str(full_provenance["parser_version"]),
                chunking_strategy=str(full_provenance["chunking_strategy"]),
                chunking_version=str(full_provenance["chunking_version"]),
            )
        return {
            "page_count": page_count,
            "child_chunk_count": len(children),
            "parent_chunk_count": len(parents),
            "parser_used": full_provenance["parser_used"],
            "parser_version": full_provenance["parser_version"],
            "provenance": full_provenance,
        }

    async def _parse_document_pymupdf(
        self,
        kb: Any,
        doc: Any,
        *,
        artifact_dir: Path | None = None,
        persist_document_metadata: bool = True,
    ) -> dict[str, Any]:
        policy, cfg = self._resolve_parse_policy_and_chunker(kb, None)
        return await self._parse_document_with_policy(
            kb,
            doc,
            policy=policy,
            chunker_config=cfg,
            artifact_dir=artifact_dir,
            persist_document_metadata=persist_document_metadata,
        )

    async def _ingest_document(
        self,
        kb: Any,
        generation: Any,
        candidate_workspace: Path,
        doc: Any,
        *,
        children: list[Any] | None = None,
        embedding_model: str | None = None,
        embedding_dim: int | None = None,
        persist_document_metadata: bool = True,
    ) -> int:
        from industrial_rag.citation_formatter import Citation, encode_chunk_header
        from industrial_rag.lightrag_service import LightRAGService
        if children is None:
            raise RuntimeError("LightRAG ingestion requires a frozen generation child snapshot")
        if not children:
            raise RuntimeError(f"No child chunks for document {doc.id}")
        settings, _strategy_fp, _config_authenticated = settings_for_generation(
            self._settings,
            kb,
            generation,
            working_dir=candidate_workspace,
        )
        if embedding_model is not None or embedding_dim is not None:
            settings = replace(
                settings,
                embedding_model=embedding_model if embedding_model is not None else settings.embedding_model,
                embedding_dim=int(embedding_dim) if embedding_dim is not None else settings.embedding_dim,
            )
        # The candidate already contains its frozen parsed/snapshot inputs, so
        # mark this attempt-owned workspace before LightRAG applies its legacy
        # storage compatibility guard.  This is metadata only; the candidate
        # input and embedding configuration remain immutable.
        write_storage_metadata(
            candidate_workspace,
            settings.embedding_model,
            settings.embedding_dim,
        )
        if settings.vector_workspace:
            (candidate_workspace / settings.vector_workspace).mkdir(
                parents=True,
                exist_ok=True,
            )
        for child in children:
            if child.page_start is None or child.page_start < 1:
                raise RuntimeError(
                    f"Cannot ingest child chunk without positive page_start: {child.chunk_id}"
                )
        boundary = "\n\n<<<INDUSTRIAL_RAG_CHUNK_BOUNDARY>>>\n\n"
        parts = [
            (
                f"{encode_chunk_header(Citation(doc.original_file_name, child.page_start, child.chunk_id))}\n"
                f"[来源：{doc.original_file_name}，第{child.page_start}页，"
                f"章节：{child.section_title or '未识别章节'}]\n"
                f"[parent_chunk_id：{child.parent_chunk_id}]\n"
                f"{child.embedding_content or child.content}"
            )
            for child in children
        ]
        identity = hashlib.sha256(
            "\n".join(child.chunk_id for child in children).encode("utf-8")
        ).hexdigest()[:20]
        # Ingestion writes chunks and graph edges before candidate validation; it
        # never runs hybrid query retrieval and must not require a runtime chunk
        # registry even when the frozen candidate enables sparse retrieval.
        ingest_settings = replace(settings, sparse_retrieval_enabled=False)
        service = (
            self._lightrag_service_factory(ingest_settings)
            if self._lightrag_service_factory is not None
            else LightRAGService(ingest_settings)
        )
        await service.initialize()
        try:
            # The candidate inherited the active generation's document registry,
            # which still lists this document as processed.  LightRAG treats a
            # re-insert with the same id/content as a duplicate and skips the
            # whole pipeline — including entity extraction — so the graph would
            # stay exactly as empty as the generation we are trying to repair.
            storage_root = (
                candidate_workspace / settings.vector_workspace
                if settings.vector_workspace
                else candidate_workspace
            )
            await self._purge_workspace_references(
                storage_root, set(), internal_doc_id=f"kb-{identity}"
            )
            for attempt in range(1, _LIGHTRAG_INSERT_ATTEMPTS + 1):
                # Re-purging on every attempt is deliberate: LightRAG would
                # otherwise treat the retried document as a duplicate and skip
                # the pipeline again.  Chunk-level LLM cache keeps the retry
                # cheap — only the chunks that never finished are re-extracted.
                await self._purge_workspace_references(
                    storage_root, set(), internal_doc_id=f"kb-{identity}"
                )
                insert_task = asyncio.create_task(
                    service._backend.ainsert(
                        input=[boundary.join(parts)],
                        ids=[f"kb-{identity}"],
                        file_paths=[doc.original_file_name],
                        split_by_character=boundary,
                        split_by_character_only=True,
                    )
                )
                done, _pending = await asyncio.wait(
                    {insert_task}, timeout=LIGHTRAG_INSERT_TIMEOUT_SECONDS
                )
                if not done:
                    insert_task.cancel()
                    try:
                        await insert_task
                    except asyncio.CancelledError:
                        pass
                    # Do not fall back to "chunks are durable, carry on".  A timed-out
                    # insert stops before the merge stage, so the generation would be
                    # promoted with an empty knowledge graph and every query would
                    # silently degrade to vector-only retrieval.
                    raise RuntimeError(
                        "LightRAG insert exceeded "
                        f"{LIGHTRAG_INSERT_TIMEOUT_SECONDS:.0f}s before entity extraction "
                        "finished; the candidate generation was discarded so an empty "
                        "knowledge graph cannot be promoted. Raise "
                        "LIGHTRAG_INSERT_TIMEOUT_SECONDS for large documents."
                    )
                await insert_task
                status, detail = read_lightrag_doc_status(storage_root, f"kb-{identity}")
                if status == "processed":
                    break
                if attempt == _LIGHTRAG_INSERT_ATTEMPTS:
                    raise RuntimeError(
                        f"LightRAG left {doc.original_file_name} in status {status!r} "
                        f"after {attempt} attempt(s): {detail or 'no error message'}; "
                        "the candidate generation was discarded instead of being "
                        "promoted with a partially extracted document"
                    )
                logger.warning(
                    "LightRAG did not finish %s (status=%s: %s); retrying insert "
                    "(attempt %d/%d)",
                    doc.original_file_name,
                    status,
                    detail or "no error message",
                    attempt + 1,
                    _LIGHTRAG_INSERT_ATTEMPTS,
                )
            entity_count, relationship_count = await self._verify_candidate_graph(generation)
            logger.info(
                "Candidate generation %s graph: %d entities, %d relationships",
                generation.generation,
                entity_count,
                relationship_count,
            )
            if getattr(generation, "backend", None) == VectorBackend.qdrant.value:
                # Qdrant holds entities/relationships in vector collections only;
                # LightRAG's query path traverses the graph through its GraphML
                # storage.  Materialise that file from the collections we just
                # verified, otherwise every ``mix`` query degrades to vectors.
                materialised = await self._materialise_graph_file(settings, storage_root)
                logger.info(
                    "Materialised graph structure for %s at %s",
                    generation.generation,
                    materialised,
                )
        finally:
            try:
                await asyncio.wait_for(
                    service.close(), timeout=LIGHTRAG_CLOSE_TIMEOUT_SECONDS
                )
            except TimeoutError:
                logger.warning(
                    "LightRAG close exceeded %.0fs after finalized storage; continuing",
                    LIGHTRAG_CLOSE_TIMEOUT_SECONDS,
                )
        if persist_document_metadata:
            await self._doc_repo.update(
                doc.id,
                index_status="done",
                status=DocumentStatus.indexed,
                indexed_at=_utcnow(),
            )
        return len(children)

    async def _materialise_graph_file(self, settings: Any, storage_root: Path) -> Path:
        """Write the generation's graph projection next to its workspace."""
        # Reuse the instance's client (which tests replace with a fake) instead of
        # letting the reader open its own connection to settings.qdrant_url.
        client = self._new_qdrant_client()
        try:
            graph, _ = await load_graph_from_qdrant(settings, client=client)
        finally:
            close = getattr(client, "close", None)
            if close is not None:
                with contextlib.suppress(Exception):
                    await close()
        if graph.number_of_nodes() == 0:
            raise RuntimeError(
                "Index health: refusing to materialise an empty graph file"
            )
        return materialize_graphml(graph, storage_root)

    async def _verify_candidate_graph(self, generation: Any) -> tuple[int, int]:
        """Prove the candidate actually contains entities and relationships.

        A chunk-only candidate answers from vectors alone, so promotion must be
        refused instead of silently shipping an empty graph.  Nano generations
        keep their graph in a workspace file and are checked elsewhere.
        """
        collections = generation.collections or {}
        entities_name = collections.get("entities")
        relationships_name = collections.get("relationships")
        if not entities_name or not relationships_name:
            if getattr(generation, "backend", None) != VectorBackend.qdrant.value:
                return 0, 0
            raise RuntimeError(
                "Index health: candidate generation has no entity/relationship "
                "collections; the graph was never provisioned"
            )
        client = self._new_qdrant_client()
        try:
            entities = (await client.count(collection_name=entities_name, exact=True)).count
            relationships = (
                await client.count(collection_name=relationships_name, exact=True)
            ).count
        finally:
            await client.close()
        if entities == 0 or relationships == 0:
            raise RuntimeError(
                "Index health: candidate knowledge graph is empty "
                f"(entities={entities}, relationships={relationships}); "
                "the generation was discarded instead of being promoted without a graph"
            )
        return entities, relationships

    async def _candidate_chunks_are_durable(
        self, collection_name: str, internal_ids: list[str]
    ) -> bool:
        if not internal_ids:
            return False
        client = self._new_qdrant_client()
        try:
            result = await client.count(
                collection_name=collection_name,
                count_filter=models.Filter(
                    must=[
                        models.FieldCondition(
                            key="id",
                            match=models.MatchAny(any=internal_ids),
                        )
                    ]
                ),
                exact=True,
            )
            return result.count == len(internal_ids)
        finally:
            await client.close()

    async def _remove_document_points(
        self,
        kb_id: str,
        generation: Any,
        candidate_workspace: Path,
        doc: Any,
        *,
        children: list[Any] | None = None,
    ) -> list[str]:
        if children is None:
            raise RuntimeError("removal requires the prior generation child snapshot")
        identity = ""
        internal_ids: list[str] = []
        if children:
            identity = hashlib.sha256(
                "\n".join(child.chunk_id for child in children).encode("utf-8")
            ).hexdigest()[:20]
            # LightRAG formats chunk ordinals with three-digit zero padding.
            internal_ids = [
                f"kb-{identity}-chunk-{i:03d}" for i in range(len(children))
            ]
        elif doc.child_chunk_count:
            # Fallback for old parsed docs with a recorded count but no artifacts.
            # Recompute the identity from the stored file hash is not possible,
            # so this path is intentionally conservative: nothing is removed
            # blindly; validation will flag stale content if any remains.
            internal_ids = []
        removed = set(internal_ids)
        if not removed:
            return []

        client = self._new_qdrant_client()
        try:
            names = generation.collections or {}
            storage_root = (
                candidate_workspace / f"qdrant-{generation.generation}"
                if (candidate_workspace / f"qdrant-{generation.generation}").is_dir()
                else candidate_workspace
            )
            await self._purge_workspace_references(
                storage_root,
                removed,
                internal_doc_id=f"kb-{identity}",
            )
            if names.get("chunks"):
                await client.delete(
                    names["chunks"],
                    models.PointIdsList(
                        points=[_point_id(i) for i in sorted(removed)]
                    ),
                    wait=True,
                )
            # Entity/relation points reference chunks through a ``<SEP>``-joined
            # ``source_id`` payload.  Remove only the invalidated chunk from the
            # reference; drop the point entirely when nothing remains.
            for namespace in ("entities", "relationships"):
                collection = names.get(namespace)
                if not collection:
                    continue
                offset = None
                while True:
                    records, next_offset = await client.scroll(
                        collection_name=collection,
                        limit=1000,
                        with_payload=True,
                        with_vectors=True,
                        offset=offset,
                    )
                    point_ids: list[str] = []
                    updates: list[models.PointStruct] = []
                    for record in records:
                        payload = dict(record.payload or {})
                        source = str(payload.get("source_id") or "")
                        parts = [part for part in source.split("<SEP>") if part]
                        remaining = [part for part in parts if part not in removed]
                        if len(remaining) == len(parts):
                            continue
                        if not remaining:
                            point_ids.append(record.id)
                            continue
                        payload["source_id"] = "<SEP>".join(remaining)
                        file_parts = str(payload.get("file_path") or "").split("<SEP>")
                        payload["file_path"] = "<SEP>".join(
                            part for part in file_parts if part and part != doc.original_file_name
                        )
                        updates.append(
                            models.PointStruct(
                                id=record.id,
                                vector=record.vector,
                                payload=payload,
                            )
                        )
                    if point_ids:
                        await client.delete(
                            collection,
                            models.PointIdsList(points=point_ids),
                            wait=True,
                        )
                    if updates:
                        await client.upsert(collection, updates, wait=True)
                    if next_offset is None:
                        break
                    offset = next_offset
        finally:
            await client.close()
        return list(removed)

    async def _purge_workspace_references(
        self,
        storage_root: Path,
        removed_chunk_ids: set[str],
        *,
        internal_doc_id: str,
    ) -> None:
        """Remove deleted chunk/doc/entity/relation entries from candidate kv_store."""
        for name in (
            "kv_store_text_chunks.json",
            "kv_store_entity_chunks.json",
            "kv_store_relation_chunks.json",
            "kv_store_full_docs.json",
            "kv_store_full_entities.json",
            "kv_store_full_relations.json",
            "kv_store_doc_status.json",
        ):
            path = storage_root / name
            if not path.is_file():
                continue
            data = json.loads(path.read_text(encoding="utf-8"))
            if name == "kv_store_text_chunks.json":
                data = {k: v for k, v in data.items() if k not in removed_chunk_ids}
            elif name in (
                "kv_store_entity_chunks.json",
                "kv_store_relation_chunks.json",
            ):
                data = {
                    k: v
                    for k, v in data.items()
                    if not (
                        isinstance(v, dict)
                        and set(v.get("chunk_ids") or []) & removed_chunk_ids
                    )
                }
            elif name in (
                "kv_store_full_docs.json",
                "kv_store_doc_status.json",
                "kv_store_full_entities.json",
                "kv_store_full_relations.json",
            ):
                data = {k: v for k, v in data.items() if k != internal_doc_id}
            path.write_text(
                json.dumps(data, ensure_ascii=False, sort_keys=True),
                encoding="utf-8",
            )

    def _sweep_orphan_references(self, candidate_workspace: Path, generation: Any) -> None:
        """Drop entity/relation references to chunks absent from the candidate
        text-chunk store (keeps the graph consistent after replace/delete)."""
        storage_root = (
            candidate_workspace / f"qdrant-{generation.generation}"
            if (candidate_workspace / f"qdrant-{generation.generation}").is_dir()
            else candidate_workspace
        )
        text_path = storage_root / "kv_store_text_chunks.json"
        if not text_path.is_file():
            return
        try:
            text_keys = set(json.loads(text_path.read_text(encoding="utf-8")).keys())
        except Exception:
            return
        for name in (
            "kv_store_entity_chunks.json",
            "kv_store_relation_chunks.json",
        ):
            path = storage_root / name
            if not path.is_file():
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                continue
            kept = {
                key: value
                for key, value in data.items()
                if isinstance(value, dict)
                and set(value.get("chunk_ids") or []) <= text_keys
            }
            if len(kept) != len(data):
                path.write_text(
                    json.dumps(kept, ensure_ascii=False, sort_keys=True),
                    encoding="utf-8",
                )
        # The copied graph was built from the replaced document's state.  Drop
        # it so the next runtime rebuilds the graph from the corrected Qdrant
        # entity/relation points (whose source_id references were updated to
        # the candidate generation only).
        graph = storage_root / "graph_chunk_entity_relation.graphml"
        if graph.is_file():
            try:
                graph.unlink()
            except OSError:
                pass

    async def _count_delta(
        self,
        kb_id: str,
        active: Any,
        candidate: Any,
    ) -> dict[str, Any]:
        client = self._new_qdrant_client()
        try:
            async def counts(names: dict[str, str] | None) -> dict[str, int]:
                out = {}
                for ns in ("chunks", "entities", "relationships"):
                    if names and names.get(ns) and await client.collection_exists(names[ns]):
                        out[ns] = (await client.count(names[ns], exact=True)).count
                    else:
                        out[ns] = 0
                return out

            active_counts = await counts(active.collections if active else None)
            candidate_counts = await counts(candidate.collections)
            return {
                "active": active_counts,
                "candidate": candidate_counts,
                "delta": {
                    ns: candidate_counts[ns] - active_counts[ns]
                    for ns in ("chunks", "entities", "relationships")
                },
            }
        finally:
            await client.close()

    async def _ensure_collections(
        self,
        client: AsyncQdrantClient,
        names: dict[str, str],
        *,
        embedding_dim: int | None = None,
    ) -> None:
        target_dim = int(embedding_dim or self._settings.embedding_dim)
        for name in names.values():
            if await client.collection_exists(name):
                continue
            await client.create_collection(
                collection_name=name,
                vectors_config=models.VectorParams(
                    size=target_dim,
                    distance=models.Distance.COSINE,
                ),
            )

    def _new_qdrant_client(self) -> AsyncQdrantClient:
        """Return a client the caller owns and must close.

        Every call site wraps the returned client in ``try/finally: close()``, so
        ``qdrant_client_factory`` **must return a newly created client**, not a
        shared singleton -- closing a shared client would break other callers.
        Tests that inject a fake should therefore return a fresh fake per call
        (``lambda: FakeQdrant()``) rather than one long-lived instance.
        """
        if self._qdrant_client_factory is not None:
            return self._qdrant_client_factory()
        return AsyncQdrantClient(
            url=self._settings.qdrant_url, api_key=self._settings.qdrant_api_key
        )

    # ------------------------------------------------------------------
    # Document state helpers
    # ------------------------------------------------------------------

    async def _apply_document_state(
        self,
        job: Any,
        *,
        active_now: bool,
        generation: Any | None = None,
    ) -> None:
        """Reflect the promoted/rolled-back generation's document set and metadata in DB rows."""
        snapshot = (job.result or {}).get("documents") or [] if job is not None else []
        kb_id = (
            job.knowledge_base_id
            if job is not None
            else str(getattr(generation, "knowledge_base_id", ""))
        )
        per_doc_meta: dict[str, dict[str, Any]] = {}
        gen_active_ids: set[str] = set()
        if generation is not None:
            workspace = resolve_generation_workspace(
                generation.workspace_path, kb_id=kb_id, generation=generation.generation
            )
            evidence = generation_artifact_evidence(
                workspace,
                expected_generation_id=generation.generation,
                expected_child_manifest_hash=generation.child_chunks_manifest_hash,
            )
            prov_by_doc = {
                str(row["document_id"]): row
                for row in extract_manifest_document_provenance(evidence.manifest, evidence.records)
            }
            for doc_binding in evidence.manifest.documents:
                doc_id = str(doc_binding.get("document_id") or "")
                if doc_id:
                    gen_active_ids.add(doc_id)
                    prov = prov_by_doc.get(doc_id, {})
                    doc_records = [r for r in evidence.records if str(r.get("document_id") or "") == doc_id]
                    doc_parents = [
                        p
                        for p in evidence.parent_records
                        if str(p.get("document_id") or "") == doc_id
                    ]
                    max_page = max(
                        (
                            int(r.get("page_end") or r.get("page_start"))
                            for r in doc_records
                            if r.get("page_end") or r.get("page_start")
                        ),
                        default=0,
                    )
                    phys_pages = prov.get("physical_page_count")
                    page_count = int(phys_pages) if isinstance(phys_pages, int) and phys_pages > 0 else max_page
                    parser_label = (
                        str(prov.get("parser_used"))
                        if prov.get("provenance_verified")
                        else str(prov.get("legacy_parser_label") or (doc_records[0].get("parser") if doc_records else "PyMuPDF"))
                    )
                    parser_ver = (
                        prov.get("parser_version")
                        if prov.get("provenance_verified")
                        else (doc_records[0].get("parser_version") if doc_records else None)
                    )
                    chunking_strategy = str(doc_records[0].get("chunking_strategy") or "") if doc_records else None
                    chunking_version = str(doc_records[0].get("chunking_version") or "") if doc_records else None
                    meta: dict[str, Any] = {
                        "child_chunk_count": len(doc_records),
                        "parent_chunk_count": len(doc_parents),
                        "parser_name": parser_label,
                        "parser_version": parser_ver,
                        "parse_status": "done",
                    }
                    if page_count > 0:
                        meta["page_count"] = page_count
                    if chunking_strategy:
                        meta["chunking_strategy"] = chunking_strategy
                    if chunking_version:
                        meta["chunking_version"] = chunking_version
                    per_doc_meta[doc_id] = meta

        active_ids = (
            {
                entry["document_id"]
                for entry in snapshot
                if entry.get("is_active") and entry.get("document_id")
            }
            if snapshot
            else gen_active_ids
        )
        source_is_republish = (
            job is not None
            and job.operation == UpdateOperation.reindex
            and bool((job.checkpoint or {}).get("input_snapshot", {}).get("source_generation_id"))
        )
        is_bootstrap_job = (
            job is not None
            and job.operation == UpdateOperation.reindex
            and bool(
                (job.checkpoint or {}).get("input_snapshot", {}).get("bootstrap")
                or (job.checkpoint or {}).get("bootstrap")
            )
        )
        if gen_active_ids and (source_is_republish or is_bootstrap_job):
            if is_bootstrap_job:
                bound = (job.checkpoint or {}).get("input_snapshot", {}).get("document_bindings") or []
                bound_ids = {str(b.get("document_id") or "") for b in bound if isinstance(b, Mapping)}
                if bound_ids and gen_active_ids != bound_ids:
                    raise AppError(
                        AppErrorCode.generation_invalid_state,
                        "bootstrap 候选代际激活清单与冻结 document_bindings 不一致",
                        status_code=409,
                    )
            active_ids = gen_active_ids

        docs = await self._doc_repo.list_by_kb(kb_id, include_deleted=True)
        now = _utcnow()
        # 先停用再激活，避免同一 file_hash 在 is_active=True/False 切换瞬间触犯 uq_kb_active_hash
        for doc in docs:
            if doc.id not in active_ids:
                await self._doc_repo.update(
                    doc.id,
                    is_active=False,
                    status=DocumentStatus.deleted,
                )
        for doc in docs:
            if doc.id in active_ids:
                update_fields: dict[str, Any] = {
                    "is_active": True,
                    "status": DocumentStatus.indexed,
                    "index_status": "done",
                    "indexed_at": doc.indexed_at or now,
                }
                if doc.id in per_doc_meta:
                    update_fields.update(per_doc_meta[doc.id])
                await self._doc_repo.update(doc.id, **update_fields)

    async def _sync_active_knowledge_base_metadata(
        self, kb_id: str, generation: Any, job: Any
    ) -> None:
        """Keep UI readiness metadata aligned with the promoted generation."""
        children = load_generation_child_chunks(
            resolve_generation_workspace(
                generation.workspace_path, kb_id=kb_id, generation=generation.generation
            ),
            expected_generation_id=generation.generation,
            expected_child_manifest_hash=generation.child_chunks_manifest_hash,
        )
        active_document_ids = {
            str(getattr(child, "document_id", ""))
            for child in children
            if getattr(child, "document_id", None)
        }
        active_document_count = len(active_document_ids)
        await self._kb_repo.update(
            kb_id,
            vector_backend=generation.backend,
            workspace_path=generation.workspace_path,
            document_count=active_document_count,
            active_document_count=active_document_count,
            chunk_count=len(children),
        )

    async def _document_state_snapshot(
        self,
        kb_id: str,
        job: Any,
        *,
        override_active_ids: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        docs = await self._doc_repo.list_by_kb(kb_id, include_deleted=True)
        rows: list[dict[str, Any]] = []
        for d in docs:
            if override_active_ids is not None:
                effective_active = d.id in override_active_ids
            else:
                effective_active = d.is_active and d.status != DocumentStatus.deleted
                # An add/reparse candidate owns the changed document even while its
                # persisted row is still in an intermediate parse/index status.
                # Otherwise a successful Promote can apply the candidate snapshot
                # with the new document marked inactive and hide it from the KB.
                if (
                    job.operation in {
                        UpdateOperation.add,
                        UpdateOperation.reparse,
                    }
                    and d.id == job.document_id
                ):
                    effective_active = True
                if job.operation == UpdateOperation.delete and d.id == job.document_id:
                    effective_active = False
                if job.operation == UpdateOperation.replace and d.id == job.document_id:
                    effective_active = True
                replaced_id = (job.metrics or {}).get("replaced_document_id")
                if (
                    job.operation == UpdateOperation.replace
                    and replaced_id
                    and d.id == replaced_id
                ):
                    effective_active = False
            rows.append(
                {
                "document_id": d.id,
                "logical_name": d.logical_name or d.original_file_name,
                "version": d.version,
                "content_sha256": d.file_hash,
                "is_active": effective_active,
            }
            )
        return rows

    def _manifest_hash(self, docs: list[Any]) -> str:
        payload = [
            f"{d.id}:{d.file_hash}:{d.version}:{d.is_active}"
            for d in sorted(docs, key=lambda d: d.id)
        ]
        return hashlib.sha256("\n".join(payload).encode("utf-8")).hexdigest()

    @staticmethod
    def _require_frozen_generation_snapshot(generation: Any) -> None:
        from industrial_rag.services.generation_artifacts import (
            GenerationArtifactError,
            load_generation_manifest,
        )

        try:
            load_generation_manifest(
                resolve_generation_workspace(
                    generation.workspace_path,
                    kb_id=generation.knowledge_base_id,
                    generation=generation.generation,
                ),
                expected_generation_id=generation.generation,
                expected_child_manifest_hash=generation.child_chunks_manifest_hash,
            )
        except GenerationArtifactError as error:
            raise AppError(
                AppErrorCode.generation_invalid_state,
                "Generation 的冻结检索快照不可验证。",
                status_code=409,
            ) from error

    async def _resolve_active_version(self, kb_id: str, doc: Any) -> Any:
        """Return the active row of the same logical document (by identity)."""
        from sqlalchemy import select

        from industrial_rag.db.models import Document

        logical = doc.logical_name or doc.original_file_name
        statement = (
            select(Document)
            .where(
                Document.knowledge_base_id == kb_id,
                Document.is_active == True,  # noqa: E712
                Document.status != DocumentStatus.deleted,
                (
                    (Document.logical_name == logical)
                    | (Document.original_file_name == logical)
                ),
            )
            .order_by(Document.version.desc())
            .limit(1)
        )
        result = await self._session.execute(statement)
        return result.scalars().first() or doc

    # ------------------------------------------------------------------
    # Shared helpers
    # ------------------------------------------------------------------

    async def _require_kb(self, kb_id: str) -> Any:
        kb = await self._kb_repo.get(kb_id)
        if kb is None:
            raise AppError(AppErrorCode.knowledge_base_not_found, f"知识库不存在: {kb_id}")
        if kb.status in (KBStatus.deleting, KBStatus.deleted):
            raise AppError(
                AppErrorCode.invalid_state_transition,
                "知识库正在删除或已删除",
                status_code=409,
            )
        return kb

    def _validate_file(self, file_name: str, content: bytes) -> tuple[str, str]:
        ext = Path(file_name).suffix.lower()
        if ext not in ALLOWED_EXTENSIONS:
            raise AppError(
                AppErrorCode.unsupported_file_type,
                f"不支持的文件类型: {ext}，仅支持 PDF",
                status_code=415,
            )
        if not content:
            raise AppError(AppErrorCode.empty_file, "上传的文件为空", status_code=422)
        if len(content) > MAX_UPLOAD_SIZE:
            raise AppError(
                AppErrorCode.file_too_large,
                f"文件过大: {len(content)} bytes (上限 {MAX_UPLOAD_SIZE})",
                status_code=413,
            )
        if not content.startswith(PDF_MAGIC):
            raise AppError(AppErrorCode.invalid_pdf, "不是有效的 PDF 文件", status_code=422)
        return hashlib.sha256(content).hexdigest(), ext

    def _generation_summary(self, generation: Any) -> dict[str, Any]:
        return {
            "id": generation.id,
            "knowledge_base_id": generation.knowledge_base_id,
            "generation": generation.generation,
            "status": generation.status.value,
            "backend": generation.backend,
            "collections": generation.collections,
            "created_at": generation.created_at.isoformat() if generation.created_at else None,
            "activated_at": generation.activated_at.isoformat() if generation.activated_at else None,
            "last_error": generation.last_error,
        }

    def _job_summary(self, job: Any) -> dict[str, Any]:
        return {
            "job_id": job.id,
            "knowledge_base_id": job.knowledge_base_id,
            "base_generation_id": job.base_generation_id,
            "candidate_generation_id": job.candidate_generation_id,
            "operation": job.operation.value,
            "document_id": job.document_id,
            "old_content_sha256": job.old_content_sha256,
            "new_content_sha256": job.new_content_sha256,
            "status": job.status.value,
            "current_stage": job.current_stage,
            "retry_count": job.retry_count,
            "error_code": job.error_code,
            "sanitized_error_message": job.sanitized_error_message,
            "started_at": job.started_at.isoformat() if job.started_at else None,
            "finished_at": job.finished_at.isoformat() if job.finished_at else None,
            "created_by": job.created_by,
            "approved_by": job.approved_by,
            "metrics": job.metrics,
            "result": job.result,
        }
