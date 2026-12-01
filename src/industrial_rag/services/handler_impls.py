"""Built-in handler implementations — REAL parse/index/rebuild execution.

All handlers now call real services (ParseService, IndexService, RebuildService,
CleanupService).  No stub handlers remain.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

from industrial_rag.db.models import DocumentStatus, TaskType, UpdateOperation
from industrial_rag.repositories.document_repository import BOOTSTRAP_STAGED_INDEX_STATUS
from industrial_rag.repositories.update_job_repository import UpdateJobRepository
from industrial_rag.repositories.vector_index_generation_repository import (
    VectorIndexGenerationRepository,
)
from industrial_rag.services.cleanup_service import KnowledgeBaseCleanupService
from industrial_rag.services.generation_fingerprint_service import build_generation_fingerprint
from industrial_rag.services.kb_lease_service import KBLeaseService
from industrial_rag.services.task_context import TaskExecutionContext, TaskExecutionResult
from industrial_rag.services.task_handlers import register_handler
from industrial_rag.services.update_job_snapshot import (
    build_input_snapshot,
    snapshot_base,
    snapshot_configuration,
    snapshot_document,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# KB delete
# ---------------------------------------------------------------------------


@register_handler(TaskType.delete_knowledge_base)
async def handle_delete_knowledge_base(ctx: TaskExecutionContext) -> TaskExecutionResult:
    """Execute KB delete: close runtime, clean directories, mark deleted."""
    try:
        cleanup = KnowledgeBaseCleanupService(
            ctx.task_repo._session,
            runtime_manager=ctx.runtime_manager,
            delete_source_files=ctx.delete_source_files,
        )
        await cleanup.execute(ctx.task.knowledge_base_id, ctx.task.id)
        return TaskExecutionResult(success=True, result={"action": "kb_deleted"})
    except Exception as exc:
        return TaskExecutionResult(
            success=False,
            error_code="kb_delete_failed",
            error_message=str(exc)[:500],
        )


# ---------------------------------------------------------------------------
# Document delete
# ---------------------------------------------------------------------------


@register_handler(TaskType.delete_document)
async def handle_delete_document(ctx: TaskExecutionContext) -> TaskExecutionResult:
    """Soft-delete document then trigger KB rebuild."""
    try:
        await ctx.update_progress(0.0, "deleting_document")
        doc_id = ctx.task.document_id
        if doc_id:
            await ctx.doc_repo.soft_delete(doc_id)
        await ctx.update_progress(1.0, "document_deleted")
        return TaskExecutionResult(
            success=True,
            result={"action": "document_soft_deleted", "document_id": doc_id},
        )
    except Exception as exc:
        return TaskExecutionResult(
            success=False,
            error_code="document_delete_failed",
            error_message=str(exc)[:500],
        )


# ---------------------------------------------------------------------------
# Parse — REAL PyMuPDF parse with artifact generation
# ---------------------------------------------------------------------------


@register_handler(TaskType.parse)
async def handle_parse(ctx: TaskExecutionContext) -> TaskExecutionResult:
    """Real PDF parsing via PyMuPDF → ParsedBlock → ParentChunk → ChildChunk."""
    try:
        await ctx.update_progress(0.0, "starting_parse")
        doc_id = ctx.task.document_id
        kb_id = ctx.task.knowledge_base_id
        if doc_id is None:
            return TaskExecutionResult(
                success=False, error_code="parse_no_document",
                error_message="Parse task has no document_id",
            )
        doc = await ctx.doc_repo.get(doc_id)
        if doc is None:
            return TaskExecutionResult(
                success=False, error_code="document_not_found",
                error_message=f"Document {doc_id} not found",
            )

        # Mark parsing
        await ctx.doc_repo.update(doc_id, parse_status="parsing", status="parsing")
        await ctx.update_progress(0.10, "parsing")

        from industrial_rag.services.parse_service import ParseService
        from industrial_rag.storage_layout import kb_parsed_dir

        parsed_base = kb_parsed_dir(kb_id) / "documents" / doc_id
        svc = ParseService(ctx.task_repo._session)
        manifest = await svc.parse_document(
            kb_id, doc_id, ctx.task.id, parsed_base=parsed_base,
        )

        # Mark parsed
        await ctx.doc_repo.update(doc_id, status="parsed", parse_status="done")
        await ctx.kb_repo.update(
            kb_id,
            document_count=(
                await ctx.doc_repo.count_by_kb(kb_id, active_only=True)
            ),
        )
        await ctx.update_progress(1.0, "parse_done")

        # Auto-create follow-up index/rebuild task
        from industrial_rag.services.ingestion_pipeline import IngestionPipeline

        pipeline = IngestionPipeline(
            ctx.task_repo._session, runtime_manager=ctx.runtime_manager,
        )
        follow_up_id = await pipeline.on_parse_succeeded(kb_id, doc_id, manifest)

        return TaskExecutionResult(
            success=True,
            result={
                "action": "document_parsed",
                "document_id": doc_id,
                "manifest": manifest,
                "follow_up_task_id": follow_up_id,
            },
        )
    except Exception as exc:
        if doc_id:
            await ctx.doc_repo.update(doc_id, parse_status="failed", last_error=str(exc)[:500])
        # Notify pipeline that parse failed (no index task created)
        from industrial_rag.services.ingestion_pipeline import IngestionPipeline

        pipeline = IngestionPipeline(ctx.task_repo._session)
        await pipeline.on_parse_failed(kb_id, doc_id, str(exc))
        return TaskExecutionResult(
            success=False, error_code="parse_failed", error_message=str(exc)[:500],
        )


# ---------------------------------------------------------------------------
# Legacy document index / rebuild compatibility
# ---------------------------------------------------------------------------


@register_handler(TaskType.rebuild)
async def handle_rebuild(ctx: TaskExecutionContext) -> TaskExecutionResult:
    """Adapt legacy document rebuild tasks to the UpdateJob lifecycle."""
    payload = ctx.task.payload or {}
    if payload.get("trigger") == "document_delete":
        return await _create_update_job_from_document_task(
            ctx,
            operation=UpdateOperation.delete,
        )
    operation = (
        UpdateOperation.add
        if payload.get("trigger") == "parse_completed" and ctx.task.document_id
        else UpdateOperation.reindex
    )
    return await _create_and_execute_update_job_from_document_task(
        ctx,
        operation=operation,
    )


@register_handler(TaskType.migrate_to_qdrant)
async def handle_migrate_to_qdrant(ctx: TaskExecutionContext) -> TaskExecutionResult:
    """Build a verified Qdrant shadow generation from existing ChildChunks."""
    try:
        await ctx.update_progress(0.0, "starting_qdrant_migration")
        from industrial_rag.services.index_service import IndexService
        from industrial_rag.vector_collections import VectorBackend

        result = await IndexService(
            ctx.task_repo._session,
            settings=ctx.settings,
            runtime_manager=ctx.runtime_manager,
        ).index_knowledge_base(
            ctx.task.knowledge_base_id,
            ctx.task.id,
            target_backend=VectorBackend.qdrant,
        )
        await ctx.update_progress(1.0, "qdrant_migration_done")
        return TaskExecutionResult(success=True, result=result)
    except Exception as exc:
        return TaskExecutionResult(
            success=False,
            error_code="qdrant_migration_failed",
            error_message=str(exc)[:500],
        )


@register_handler(TaskType.rollback_to_nano)
async def handle_rollback_to_nano(ctx: TaskExecutionContext) -> TaskExecutionResult:
    """Activate Nano only when its immutable input fingerprint still matches the KB."""
    try:
        from industrial_rag.db.models import VectorIndexGenerationStatus
        from industrial_rag.repositories.vector_index_generation_repository import (
            VectorIndexGenerationRepository,
        )
        from industrial_rag.services.generation_artifacts import (
            load_generation_child_chunks,
            load_generation_manifest,
        )

        kb = await ctx.kb_repo.get(ctx.task.knowledge_base_id)
        if kb is None:
            return TaskExecutionResult(False, "knowledge_base_not_found", "知识库不存在")
        generations = await VectorIndexGenerationRepository(ctx.task_repo._session).list_for_kb(kb.id)
        nano = next(
            (
                generation
                for generation in generations
                if generation.backend == "nano" and generation.status in {
                    VectorIndexGenerationStatus.active,
                    VectorIndexGenerationStatus.retired,
                }
            ),
            None,
        )
        if nano is None:
            return TaskExecutionResult(False, "nano_generation_missing", "没有可回滚的 Nano generation")
        manifest = load_generation_manifest(
            Path(nano.workspace_path),
            expected_generation_id=nano.generation,
            expected_child_manifest_hash=nano.child_chunks_manifest_hash,
        )
        documents = {
            document.id: document
            for document in await ctx.doc_repo.list_by_kb(kb.id, include_deleted=True)
        }
        bindings = {str(binding["document_id"]): binding for binding in manifest.documents}
        if set(documents) & set(bindings) != set(bindings):
            return TaskExecutionResult(False, "nano_generation_stale", "Nano generation 缺少绑定文档")
        for document_id, binding in bindings.items():
            document = documents[document_id]
            if (
                int(document.version) != int(binding["document_version"])
                or str(document.file_hash) != str(binding["file_hash"])
                or str(document.original_file_name) != str(binding["document_name"])
            ):
                return TaskExecutionResult(False, "nano_generation_stale", "Nano generation 文档绑定不一致")
        document_children = [
            (documents[child.document_id], child)
            for child in load_generation_child_chunks(
                Path(nano.workspace_path),
                expected_generation_id=nano.generation,
                expected_child_manifest_hash=nano.child_chunks_manifest_hash,
            )
        ]
        fingerprint = build_generation_fingerprint(kb, document_children)
        if (
            nano.document_manifest_hash != fingerprint.document_manifest_hash
            or nano.child_chunks_manifest_hash != fingerprint.child_chunks_manifest_hash
            or nano.embedding_config_hash != fingerprint.embedding_config_hash
            or nano.chunking_config_hash != fingerprint.chunking_config_hash
        ):
            return TaskExecutionResult(
                False,
                "nano_generation_stale",
                "Nano workspace 与当前有效知识库不一致；拒绝陈旧回滚",
            )
        if ctx.runtime_manager is not None:
            await ctx.runtime_manager.close_runtime(kb.id)
        await VectorIndexGenerationRepository(ctx.task_repo._session).activate(nano)
        await ctx.kb_repo.update(kb.id, vector_backend="nano", active_vector_generation_id=nano.id)
        return TaskExecutionResult(
            success=True,
            result={"backend": "nano", "generation": nano.generation, "generation_id": nano.id},
        )
    except Exception as exc:
        return TaskExecutionResult(False, "nano_rollback_failed", str(exc)[:500])


@register_handler(TaskType.index)
async def handle_index(ctx: TaskExecutionContext) -> TaskExecutionResult:
    """Adapt legacy document index tasks to the UpdateJob lifecycle."""
    return await _create_and_execute_update_job_from_document_task(
        ctx,
        operation=(
            UpdateOperation.add if ctx.task.document_id else UpdateOperation.reindex
        ),
    )


# ---------------------------------------------------------------------------
# Reparse — re-parse without losing old artifacts on failure
# ---------------------------------------------------------------------------


async def _create_update_job_from_document_task(
    ctx: TaskExecutionContext,
    *,
    operation: UpdateOperation,
) -> TaskExecutionResult:
    """Adapt one legacy document task into a pending UpdateJob.

    Candidate construction is delegated to IncrementalUpdateService by the
    caller. Validation and promotion remain separate lifecycle stages.
    """
    payload = ctx.task.payload or {}
    document_id = (
        str(payload["deleted_document_id"])
        if operation is UpdateOperation.delete and payload.get("deleted_document_id")
        else ctx.task.document_id
    )
    if operation is UpdateOperation.reparse and document_id is None:
        return TaskExecutionResult(
            success=False,
            error_code="reparse_no_document",
            error_message="Reparse task has no document_id",
        )
    document = await ctx.doc_repo.get(document_id) if document_id is not None else None
    if document_id is not None and document is None:
        return TaskExecutionResult(
            success=False,
            error_code="document_not_found",
            error_message=f"Document {document_id} not found",
        )

    job_repository = UpdateJobRepository(ctx.task_repo._session)
    payload = dict(payload)
    job_id = payload.get("update_job_id")
    if isinstance(job_id, str):
        existing = await job_repository.get_by_kb_and_id(
            ctx.task.knowledge_base_id, job_id
        )
        if existing is not None and existing.operation is operation:
            await ctx.update_progress(1.0, "update_job_created")
            return TaskExecutionResult(
                success=True,
                result={
                    "action": "update_job_created",
                    "update_job_id": existing.id,
                    "operation": existing.operation.value,
                    "document_id": existing.document_id,
                    "idempotent": True,
                },
            )

    knowledge_base = await ctx.kb_repo.get(ctx.task.knowledge_base_id)
    if knowledge_base is None:
        return TaskExecutionResult(
            success=False,
            error_code="knowledge_base_not_found",
            error_message=f"Knowledge base {ctx.task.knowledge_base_id} not found",
        )
    lease_svc = KBLeaseService(ctx.task_repo._session)
    lease = await lease_svc.acquire(
        knowledge_base.id,
        owner=f"lifecycle_task:{ctx.task.id}",
        operation=f"enqueue_{operation.value}",
        now=datetime.now(tz=UTC),
        ttl=timedelta(minutes=2),
    )
    if lease is None:
        return TaskExecutionResult(
            success=False,
            error_code="knowledge_base_busy",
            error_message="知识库正在执行其他管理操作",
        )
    try:
        gen_repo = VectorIndexGenerationRepository(ctx.task_repo._session)
        if await job_repository.find_active_for_kb(knowledge_base.id) is not None:
            return TaskExecutionResult(
                success=False,
                error_code="knowledge_base_busy",
                error_message="知识库已有进行中的增量更新任务",
            )
        active_generation = await gen_repo.get_active(knowledge_base.id)
        is_empty_kb = (
            active_generation is None
            and not await ctx.doc_repo.list_active_for_kb(knowledge_base.id)
        )
        if is_empty_kb and (
            await job_repository.find_ready_for_kb(knowledge_base.id) is not None
            or await gen_repo.find_ready_for_kb(knowledge_base.id) is not None
        ):
            return TaskExecutionResult(
                success=False,
                error_code="knowledge_base_busy",
                error_message="空知识库存在待发布的首批 ready 候选 Generation，请先 Promote 或 Cancel",
            )
        if is_empty_kb and await ctx.doc_repo.list_bootstrap_staged_for_kb(knowledge_base.id):
            return TaskExecutionResult(
                success=False,
                error_code="knowledge_base_busy",
                error_message="空知识库存在首批暂存文档，请通过 bootstrap 入口构建首候选",
            )
        if (
            document is not None
            and document.status == DocumentStatus.uploaded
            and not document.is_active
            and document.index_status == BOOTSTRAP_STAGED_INDEX_STATUS
        ):
            return TaskExecutionResult(
                success=False,
                error_code="invalid_state_transition",
                error_message="首批暂存文档不支持通过 LifecycleTask 触发单文档增量任务",
            )

        from industrial_rag.config import Settings
        from industrial_rag.services.generation_config import (
            build_candidate_config_snapshot,
            declared_strategy_hash,
            validate_config_snapshot,
        )

        cfg_snapshot: dict[str, object] | None = None
        cfg_hash: str | None = None
        raw_frozen_snap = payload.get("strategy_config_snapshot")
        if raw_frozen_snap is not None:
            cfg_snapshot = validate_config_snapshot(raw_frozen_snap)
            cfg_hash = declared_strategy_hash(cfg_snapshot)
            recorded_hash = payload.get("declared_strategy_hash")
            if recorded_hash is not None and recorded_hash != cfg_hash:
                return TaskExecutionResult(
                    success=False,
                    error_code="invalid_strategy_snapshot",
                    error_message="Task declared_strategy_hash disagrees with strategy_config_snapshot",
                )
        elif payload.get("candidate_config") is not None:
            cfg_snapshot = build_candidate_config_snapshot(
                Settings.from_env(),
                knowledge_base,
                candidate_override=payload["candidate_config"],
            )
            cfg_hash = declared_strategy_hash(cfg_snapshot)

        if operation is UpdateOperation.reparse:
            assert document is not None
            input_snapshot = build_input_snapshot(
                operation=operation.value,
                knowledge_base_id=knowledge_base.id,
                base_generation=snapshot_base(active_generation),
                configuration=snapshot_configuration(knowledge_base),
                source=snapshot_document(document),
                target=snapshot_document(document),
                strategy_config_snapshot=cfg_snapshot,
            )
        elif operation is UpdateOperation.reindex:
            input_snapshot = build_input_snapshot(
                operation=operation.value,
                knowledge_base_id=knowledge_base.id,
                base_generation=snapshot_base(active_generation),
                configuration=snapshot_configuration(knowledge_base),
                document_bindings=[
                    snapshot_document(active_document)
                    for active_document in await ctx.doc_repo.list_active_for_kb(knowledge_base.id)
                ],
                strategy_config_snapshot=cfg_snapshot,
            )
        else:
            input_snapshot = None
        job = await job_repository.create(
            knowledge_base_id=knowledge_base.id,
            base_generation_id=knowledge_base.active_vector_generation_id,
            operation=operation,
            document_id=document_id,
            created_by=f"lifecycle_task:{ctx.task.id}",
            strategy_config_snapshot=cfg_snapshot,
            declared_strategy_hash=cfg_hash,
            checkpoint={"input_snapshot": input_snapshot} if input_snapshot is not None else None,
        )
        payload["update_job_id"] = job.id
        await ctx.task_repo.update(ctx.task.id, payload=payload)
        await ctx.task_repo._session.commit()
    except Exception:
        await ctx.task_repo._session.rollback()
        raise
    finally:
        await lease_svc.release(lease)
    await ctx.update_progress(1.0, "update_job_created")
    return TaskExecutionResult(
        success=True,
        result={
            "action": "update_job_created",
            "update_job_id": job.id,
            "operation": job.operation.value,
            "document_id": job.document_id,
            "idempotent": False,
        },
    )


async def _create_and_execute_update_job_from_document_task(
    ctx: TaskExecutionContext,
    *,
    operation: UpdateOperation,
) -> TaskExecutionResult:
    """Create or recover an UpdateJob, then build its candidate generation."""
    created = await _create_update_job_from_document_task(ctx, operation=operation)
    if not created.success or created.result is None:
        return created

    from industrial_rag.services.incremental_update_service import (
        IncrementalUpdateService,
    )

    job_id = str(created.result["update_job_id"])
    try:
        candidate = await IncrementalUpdateService(
            ctx.task_repo._session,
            settings=ctx.settings,
            runtime_manager=ctx.runtime_manager,
        ).execute_job(
            ctx.task.knowledge_base_id,
            job_id,
            actor=f"lifecycle_task:{ctx.task.id}",
        )
    except Exception as exc:
        return TaskExecutionResult(
            success=False,
            error_code="update_job_execution_failed",
            error_message=str(exc)[:500],
        )

    await ctx.update_progress(1.0, "candidate_built")
    return TaskExecutionResult(
        success=True,
        result={
            **created.result,
            "action": "candidate_built",
            "candidate_generation_id": candidate["candidate_generation_id"],
            "candidate_generation": candidate.get("candidate_generation"),
            "idempotent": candidate.get("idempotent", False),
        },
    )


@register_handler(TaskType.reparse)
async def handle_reparse(ctx: TaskExecutionContext) -> TaskExecutionResult:
    """Build a reparse candidate without touching active generation state."""
    return await _create_and_execute_update_job_from_document_task(
        ctx, operation=UpdateOperation.reparse
    )


# ---------------------------------------------------------------------------
# Reindex — full KB rebuild (same as rebuild handler)
# ---------------------------------------------------------------------------


@register_handler(TaskType.reindex)
async def handle_reindex(ctx: TaskExecutionContext) -> TaskExecutionResult:
    """Build a reindex candidate without touching active generation state."""
    return await _create_and_execute_update_job_from_document_task(
        ctx, operation=UpdateOperation.reindex
    )
