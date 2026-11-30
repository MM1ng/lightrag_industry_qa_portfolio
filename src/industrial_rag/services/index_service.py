"""Explicit vector-backend migration indexing with generation activation."""

from __future__ import annotations

import hashlib
import json
import logging
import secrets
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from industrial_rag.config import Settings
from industrial_rag.errors import AppError, AppErrorCode
from industrial_rag.kb_runtime_settings import settings_for_knowledge_base
from industrial_rag.repositories.document_repository import DocumentRepository
from industrial_rag.repositories.knowledge_base_repository import KnowledgeBaseRepository
from industrial_rag.repositories.task_repository import TaskRepository
from industrial_rag.repositories.vector_index_generation_repository import (
    VectorIndexGenerationRepository,
)
from industrial_rag.services.generation_artifacts import (
    freeze_generation_child_chunks,
    load_generation_child_chunks,
)
from industrial_rag.services.generation_fingerprint_service import build_generation_fingerprint
from industrial_rag.services.mineru_parse_core import (
    ParsePipelineError,
    verify_parsed_directory_provenance,
)
from industrial_rag.services.parse_service import load_child_chunks, load_parent_chunks
from industrial_rag.services.qdrant_collection_service import QdrantCollectionService
from industrial_rag.storage_layout import (
    kb_nano_workspace,
    kb_parsed_dir,
    kb_qdrant_generation_workspace,
)
from industrial_rag.vector_collections import CollectionNameResolver, VectorBackend

logger = logging.getLogger(__name__)


class IndexService:
    """Build and activate an explicitly requested backend migration generation."""

    def __init__(
        self,
        session: AsyncSession,
        *,
        settings: Settings | None = None,
        runtime_manager: Any = None,
    ) -> None:
        self._session = session
        self._kb_repo = KnowledgeBaseRepository(session)
        self._doc_repo = DocumentRepository(session)
        self._task_repo = TaskRepository(session)
        self._generation_repo = VectorIndexGenerationRepository(session)
        self._settings = settings
        self._runtime_manager = runtime_manager

    async def index_knowledge_base(
        self,
        kb_id: str,
        task_id: str,
        *,
        target_backend: VectorBackend | None = None,
    ) -> dict[str, Any]:
        if target_backend is None:
            raise RuntimeError(
                "IndexService requires an explicit backend migration target; "
                "document lifecycle updates must use UpdateJob"
            )
        kb = await self._kb_repo.get(kb_id)
        if kb is None:
            raise RuntimeError(f"KnowledgeBase {kb_id} not found")
        active_docs = await self._doc_repo.list_active_for_kb(kb_id)
        if not active_docs:
            raise RuntimeError(f"KB {kb_id} has no active documents")
        await self._task_repo.update(task_id, current_stage="collecting_docs", progress=0.05)
        settings = self._settings or Settings.from_env()
        selected_backend = target_backend or VectorBackend(kb.vector_backend)

        if str(getattr(kb, "parser_name", "PyMuPDF") or "PyMuPDF").lower() in {
            "mineru",
            "mineru_online",
            "mineru_structured_v1",
        }:
            raise AppError(
                AppErrorCode.generation_invalid_state,
                "strict_candidate_requires_update_job: MinerU parsing must be promoted via UpdateJob",
                status_code=409,
            )

        all_children: list[tuple[Any, Any]] = []
        all_parents: list[tuple[Any, Any]] = []
        for doc in active_docs:
            parsed_dir = kb_parsed_dir(kb_id) / "documents" / doc.id
            children = load_child_chunks(parsed_dir)
            if not children:
                logger.warning("No child chunks for doc=%s, skipping", doc.id)
            else:
                try:
                    verify_parsed_directory_provenance(
                        parsed_dir / "current",
                        children,
                        require_provenance_for_non_pymupdf=True,
                        forbid_strict_mineru_direct_activation=True,
                        expected_document_id=doc.id,
                        expected_file_hash=doc.file_hash,
                    )
                except ParsePipelineError as exc:
                    raise AppError(
                        AppErrorCode.generation_invalid_state,
                        f"{exc.error_code}: {exc}",
                        status_code=409,
                    ) from exc
            all_children.extend((doc, child) for child in children)
            all_parents.extend((doc, parent) for parent in load_parent_chunks(parsed_dir))
        if not all_children:
            raise RuntimeError("No child chunks found for any active document")

        fingerprint = build_generation_fingerprint(kb, all_children)
        generation_name = (
            f"g{secrets.token_hex(12)}"
            if selected_backend is VectorBackend.qdrant
            else f"n{secrets.token_hex(12)}"
        )
        canonical_nano_workspace = kb_nano_workspace(kb_id)
        if selected_backend is VectorBackend.qdrant:
            shadow_workspace = kb_qdrant_generation_workspace(kb_id, generation_name)
            collections: dict[str, str] | None = CollectionNameResolver(
                settings.qdrant_collection_prefix
            ).names_for(kb_id=kb_id, generation=generation_name)
        else:
            shadow_workspace = canonical_nano_workspace.parent / f"shadow-{generation_name}" / "workspace"
            collections = None

        record = await self._generation_repo.create_shadow(
            knowledge_base_id=kb_id,
            backend=selected_backend.value,
            generation=generation_name,
            workspace_path=str(shadow_workspace),
            collections=collections,
            document_manifest_hash=fingerprint.document_manifest_hash,
            child_chunks_manifest_hash=fingerprint.child_chunks_manifest_hash,
            embedding_config_hash=fingerprint.embedding_config_hash,
            chunking_config_hash=fingerprint.chunking_config_hash,
            created_by_task_id=task_id,
        )
        if shadow_workspace.exists():
            shutil.rmtree(shadow_workspace, ignore_errors=True)
        shadow_workspace.mkdir(parents=True, exist_ok=True)
        snapshot = freeze_generation_child_chunks(
            shadow_workspace,
            generation_id=generation_name,
            document_children=all_children,
            document_parents=all_parents,
        )
        if snapshot.child_manifest_hash != fingerprint.child_chunks_manifest_hash:
            raise RuntimeError("generation snapshot hash does not match its persisted fingerprint")
        frozen_children = load_generation_child_chunks(
            shadow_workspace,
            expected_generation_id=generation_name,
            expected_child_manifest_hash=record.child_chunks_manifest_hash,
        )
        all_children = [
            (document, child)
            for document in active_docs
            for child in frozen_children
            if child.document_id == document.id
        ]
        kb_settings = settings_for_knowledge_base(
            settings,
            kb,
            backend=selected_backend,
            generation=generation_name,
            working_dir=shadow_workspace,
        )
        try:
            await self._task_repo.update(task_id, current_stage="indexing", progress=0.20)
            from industrial_rag.citation_formatter import Citation, encode_chunk_header
            from industrial_rag.lightrag_service import LightRAGService

            boundary = "\n\n<<<INDUSTRIAL_RAG_CHUNK_BOUNDARY>>>\n\n"
            rendered_by_doc: list[tuple[Any, list[str]]] = []
            for doc in active_docs:
                doc_children = [child for _, child in all_children if _.id == doc.id]
                for child in doc_children:
                    if child.page_start is None or child.page_start < 1:
                        raise RuntimeError(
                            f"Cannot ingest child chunk without positive page_start: {child.chunk_id}"
                        )
                parts = [
                    (
                        f"{encode_chunk_header(Citation(doc.original_file_name, child.page_start, child.chunk_id))}\n"
                        f"[来源：{doc.original_file_name}，第{child.page_start}页，"
                        f"章节：{child.section_title or '未识别章节'}]\n"
                        f"[parent_chunk_id：{child.parent_chunk_id}]\n"
                        f"{child.embedding_content or child.content}"
                    )
                    for child in doc_children
                ]
                if parts:
                    rendered_by_doc.append((doc, parts))
            inputs = [boundary.join(parts) for _, parts in rendered_by_doc]
            identities = [
                hashlib.sha256(
                    "\n".join(
                        child.chunk_id for _, child in all_children if _.id == doc.id
                    ).encode("utf-8")
                ).hexdigest()[:20]
                for doc, _ in rendered_by_doc
            ]
            service = LightRAGService(kb_settings)
            await service.initialize()
            try:
                await self._task_repo.update(task_id, current_stage="ingesting", progress=0.30)
                await service._backend.ainsert(
                    input=inputs,
                    ids=[f"kb-{identity}" for identity in identities],
                    file_paths=[doc.original_file_name for doc, _ in rendered_by_doc],
                    split_by_character=boundary,
                    split_by_character_only=True,
                )
            finally:
                await service.close()

            await self._health_verify(
                kb_id,
                shadow_workspace,
                len(active_docs),
                backend=selected_backend,
                workspace_token=kb_settings.vector_workspace,
            )
            if selected_backend is VectorBackend.qdrant:
                collections = QdrantCollectionService(kb_settings)
                qdrant_chunks = await collections.verify_generation(
                    expected_chunks=len(all_children)
                )
                entity_count, relationship_count = await collections.verify_graph()
            else:
                qdrant_chunks = 0
                entity_count, relationship_count = self._verify_nano_graph(
                    shadow_workspace, kb_settings.vector_workspace
                )

            if selected_backend is VectorBackend.nano:
                backup = canonical_nano_workspace.parent / f"backup-{generation_name}"
                if backup.exists():
                    shutil.rmtree(backup, ignore_errors=True)
                if canonical_nano_workspace.exists():
                    canonical_nano_workspace.rename(backup)
                shadow_workspace.rename(canonical_nano_workspace)
                shadow_workspace = canonical_nano_workspace
                await self._generation_repo.update_workspace_path(record, str(shadow_workspace))
                if backup.exists():
                    shutil.rmtree(backup, ignore_errors=True)

            if self._runtime_manager is not None:
                await self._runtime_manager.close_runtime(kb_id)
            from industrial_rag.services.generation_artifacts import load_generation_manifest

            load_generation_manifest(
                shadow_workspace,
                expected_generation_id=generation_name,
                expected_child_manifest_hash=record.child_chunks_manifest_hash,
            )
            await self._generation_repo.activate(record)
            storage_root = (
                shadow_workspace / kb_settings.vector_workspace
                if kb_settings.vector_workspace
                else shadow_workspace
            )
            doc_status_path = storage_root / "kv_store_doc_status.json"
            chunk_count = qdrant_chunks
            if doc_status_path.is_file():
                statuses = json.loads(doc_status_path.read_text(encoding="utf-8"))
                chunk_count = max(
                    chunk_count,
                    sum(v.get("chunks_count", 0) for v in statuses.values() if isinstance(v, dict)),
                )
            await self._kb_repo.update(
                kb_id,
                active_document_count=len(active_docs),
                document_count=len(active_docs),
                chunk_count=chunk_count,
                vector_backend=selected_backend.value,
                active_vector_generation_id=record.id,
                workspace_path=str(canonical_nano_workspace),
                status="ready",
                updated_at=datetime.now(tz=UTC),
            )
            for doc in active_docs:
                await self._doc_repo.update(
                    doc.id, index_status="done", status="indexed", indexed_at=datetime.now(tz=UTC)
                )
            return {
                "kb_id": kb_id,
                "active_docs": len(active_docs),
                "chunks": chunk_count,
                "entities": entity_count,
                "relationships": relationship_count,
                "backend": selected_backend.value,
                "generation": generation_name,
                "generation_id": record.id,
            }
        except Exception as error:
            await self._generation_repo.mark_failed(record, str(error))
            if selected_backend is VectorBackend.qdrant:
                try:
                    await QdrantCollectionService(kb_settings).delete_generation()
                except Exception:
                    logger.exception("Failed to clean Qdrant shadow kb=%s", kb_id)
            if shadow_workspace.exists():
                shutil.rmtree(shadow_workspace, ignore_errors=True)
            raise

    @staticmethod
    def _verify_nano_graph(workspace: Path, workspace_token: str | None) -> tuple[int, int]:
        """Reject a Nano generation whose graph file holds no entities.

        Nano keeps the graph in a GraphML file rather than Qdrant collections,
        so the only cheap proof that extraction ran is a non-empty node set.
        """
        storage_root = workspace / workspace_token if workspace_token else workspace
        graph_file = storage_root / "graph_chunk_entity_relation.graphml"
        if not graph_file.is_file():
            raise RuntimeError(
                "Index health: knowledge graph file is missing "
                f"({graph_file}); re-index the documents so entity extraction can write it"
            )
        with graph_file.open(encoding="utf-8", errors="ignore") as handle:
            nodes = 0
            edges = 0
            for line in handle:
                if "<node " in line:
                    nodes += 1
                elif "<edge " in line:
                    edges += 1
        if nodes == 0:
            raise RuntimeError(
                "Index health: knowledge graph is empty (0 entities); "
                "re-index the documents so entity extraction can write the graph"
            )
        return nodes, edges

    async def _health_verify(
        self,
        kb_id: str,
        workspace: Path,
        expected_docs: int,
        *,
        backend: VectorBackend,
        workspace_token: str | None = None,
    ) -> None:
        marker = workspace / "industrial_rag_index.json"
        storage_root = workspace / workspace_token if workspace_token else workspace
        doc_status = storage_root / "kv_store_doc_status.json"
        if not marker.is_file():
            raise RuntimeError(f"Index health: required storage missing in {workspace}")
        if backend is VectorBackend.nano:
            # Nano stores chunk payloads as workspace JSON; Qdrant stores them in
            # Qdrant collections and is verified separately via verify_generation().
            text_chunks = storage_root / "kv_store_text_chunks.json"
            if not text_chunks.is_file():
                raise RuntimeError(f"Index health: required storage missing in {workspace}")
            chunks = json.loads(text_chunks.read_text(encoding="utf-8"))
            if not chunks:
                raise RuntimeError("Index health: zero text chunks produced")
            headers = sum(
                1
                for value in chunks.values()
                if isinstance(value, dict) and "INDUSTRIAL_RAG_SOURCE" in value.get("content", "")
            )
            if headers == 0:
                raise RuntimeError("Index health: no source headers found in chunks")
        if doc_status.is_file():
            statuses = json.loads(doc_status.read_text(encoding="utf-8"))
            processed = sum(
                1
                for value in statuses.values()
                if isinstance(value, dict) and value.get("status") == "processed"
            )
            logger.info("Index health kb=%s: %d/%d documents processed", kb_id, processed, expected_docs)
