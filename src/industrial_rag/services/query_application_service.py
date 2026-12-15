"""Shared Active and explicit-Generation query application boundary."""

from __future__ import annotations

import asyncio
import inspect
import time
from collections.abc import Callable
from dataclasses import dataclass, replace

from sqlalchemy.ext.asyncio import AsyncSession

from industrial_rag.config import Settings
from industrial_rag.conversation.query_rewriter import (
    QueryRewriter,
    build_openai_query_rewrite_provider,
)
from industrial_rag.db.models import KBStatus, VectorIndexGenerationStatus
from industrial_rag.errors import AppError, AppErrorCode
from industrial_rag.kb_runtime_settings import settings_for_generation
from industrial_rag.lightrag_service import QueryResult
from industrial_rag.operational_metrics import operational_metrics
from industrial_rag.repositories.document_repository import DocumentRepository
from industrial_rag.repositories.knowledge_base_repository import (
    KnowledgeBaseRepository,
)
from industrial_rag.repositories.update_job_repository import UpdateJobRepository
from industrial_rag.repositories.vector_index_generation_repository import (
    VectorIndexGenerationRepository,
)
from industrial_rag.safety_policy import evaluate_input
from industrial_rag.services.generation_artifacts import (
    DEFAULT_ARTIFACT_RESOLVER,
    GenerationArtifactError,
    GenerationArtifactResolver,
    load_generation_manifest,
)
from industrial_rag.storage_layout import resolve_generation_workspace


@dataclass(frozen=True, slots=True)
class GenerationQueryResult:
    generation_id: str
    generation_name: str
    generation_epoch: int
    result: QueryResult
    citation_document_ids: dict[str, str]


def _remaining_timeout_budget(
    deadline: float,
    total_budget: float,
    *,
    message: str = "问答请求超时，请稍后重试。",
) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise AppError(
            AppErrorCode.qa_timeout,
            message,
            status_code=504,
            details={"timeout_seconds": total_budget},
        )
    return remaining


async def _run_query_with_timeout(
    runtime,
    question: str,
    *,
    retrieval_query: str | None = None,
    mode: str,
    top_k: int,
    chunk_top_k: int,
    timeout_seconds: float,
    enable_thinking: bool | None = None,
    on_delta: Callable[[str], None] | None = None,
    on_thinking: Callable[[str], None] | None = None,
    query_intent: str | None = None,
    rewrite_target_products: tuple[str, ...] = (),
    retrieve_only: bool = False,
) -> QueryResult:
    """Execute one runtime query under a hard deadline.

    Without a deadline a stalled upstream model call holds the runtime query
    lock indefinitely and serialises every later request in the same process.
    """

    query_kwargs: dict[str, object] = {
        "mode": mode,
        "top_k": top_k,
        "chunk_top_k": chunk_top_k,
    }
    if retrieval_query and retrieval_query != question:
        query_kwargs["retrieval_query"] = retrieval_query
    if enable_thinking is not None:
        query_kwargs["enable_thinking"] = enable_thinking
    if on_delta is not None:
        # Runtimes that predate streaming keep their original call shape.
        query_kwargs["on_delta"] = on_delta
    if on_thinking is not None:
        query_kwargs["on_thinking"] = on_thinking
    if query_intent is not None:
        query_kwargs["query_intent"] = query_intent
    if rewrite_target_products:
        query_kwargs["rewrite_target_products"] = rewrite_target_products
    if retrieve_only:
        query_kwargs["retrieve_only"] = True
    sig = inspect.signature(runtime.query)
    accepts_varkw = any(
        param.kind is inspect.Parameter.VAR_KEYWORD
        for param in sig.parameters.values()
    )
    filtered_kwargs = (
        query_kwargs
        if accepts_varkw
        else {k: v for k, v in query_kwargs.items() if k in sig.parameters}
    )
    try:
        async with asyncio.timeout(timeout_seconds):
            return await runtime.query(question, **filtered_kwargs)
    except TimeoutError as error:
        raise AppError(
            AppErrorCode.qa_timeout,
            "问答请求超时，请稍后重试。",
            status_code=504,
            details={"timeout_seconds": timeout_seconds},
        ) from error


class QueryApplicationService:
    """Resolve trusted generation metadata before consulting process-local cache."""

    def __init__(
        self,
        session: AsyncSession,
        *,
        base_settings: Settings,
        runtime_manager,
        query_rewriter: QueryRewriter | None = None,
        artifact_resolver: GenerationArtifactResolver | None = None,
    ) -> None:
        self._session = session
        self._base_settings = base_settings
        self._runtime_manager = runtime_manager
        self._query_rewriter = query_rewriter or QueryRewriter(
            provider=build_openai_query_rewrite_provider(base_settings)
        )
        self._artifact_resolver = artifact_resolver or DEFAULT_ARTIFACT_RESOLVER
        self._kb_repository = KnowledgeBaseRepository(session)
        self._generation_repository = VectorIndexGenerationRepository(session)
        self._document_repository = DocumentRepository(session)
        self._job_repository = UpdateJobRepository(session)

    async def query_active(
        self,
        kb_id: str,
        question: str,
        *,
        history: list[dict[str, str]] | None = None,
        enable_thinking: bool | None = None,
        retrieval_mode: str | None = None,
        on_delta: Callable[[str], None] | None = None,
        on_thinking: Callable[[str], None] | None = None,
    ) -> GenerationQueryResult:
        request_started = time.monotonic()
        total_budget = float(self._base_settings.qa_request_timeout_seconds)
        deadline = request_started + total_budget
        try:
            async with asyncio.timeout(_remaining_timeout_budget(deadline, total_budget)):
                kb = await self._require_kb(kb_id)
        except TimeoutError as error:
            raise AppError(
                AppErrorCode.qa_timeout,
                "问答请求超时，请稍后重试。",
                status_code=504,
                details={"timeout_seconds": total_budget},
            ) from error
        if kb.active_vector_generation_id is None:
            raise AppError(AppErrorCode.index_not_ready, "知识库没有 Active Generation")
        return await self._query(
            kb,
            kb.active_vector_generation_id,
            question,
            history=history,
            enable_thinking=enable_thinking,
            retrieval_mode=retrieval_mode,
            on_delta=on_delta,
            on_thinking=on_thinking,
            deadline=deadline,
            request_started=request_started,
        )

    async def query_generation(
        self,
        kb_id: str,
        generation_id: str,
        question: str,
        *,
        history: list[dict[str, str]] | None = None,
        disable_llm_cache: bool = False,
        enable_thinking: bool | None = None,
        retrieval_mode: str | None = None,
        on_delta: Callable[[str], None] | None = None,
        on_thinking: Callable[[str], None] | None = None,
    ) -> GenerationQueryResult:
        request_started = time.monotonic()
        total_budget = float(self._base_settings.qa_request_timeout_seconds)
        deadline = request_started + total_budget
        try:
            async with asyncio.timeout(_remaining_timeout_budget(deadline, total_budget)):
                kb = await self._require_kb(kb_id)
        except TimeoutError as error:
            raise AppError(
                AppErrorCode.qa_timeout,
                "问答请求超时，请稍后重试。",
                status_code=504,
                details={"timeout_seconds": total_budget},
            ) from error
        return await self._query(
            kb,
            generation_id,
            question,
            history=history,
            disable_llm_cache=disable_llm_cache,
            enable_thinking=enable_thinking,
            retrieval_mode=retrieval_mode,
            on_delta=on_delta,
            on_thinking=on_thinking,
            deadline=deadline,
            request_started=request_started,
        )

    async def retrieve_active(
        self,
        kb_id: str,
        question: str,
        *,
        retrieval_mode: str | None = None,
        top_k: int | None = None,
    ) -> GenerationQueryResult:
        """Execute retrieval and evidence selection only (skip LLM generation) for external RAG integrations."""
        request_started = time.monotonic()
        total_budget = float(self._base_settings.qa_request_timeout_seconds)
        deadline = request_started + total_budget
        try:
            async with asyncio.timeout(_remaining_timeout_budget(deadline, total_budget)):
                kb = await self._require_kb(kb_id)
        except TimeoutError as error:
            raise AppError(
                AppErrorCode.qa_timeout,
                "检索请求超时，请稍后重试。",
                status_code=504,
                details={"timeout_seconds": total_budget},
            ) from error
        if kb.active_vector_generation_id is None:
            raise AppError(AppErrorCode.index_not_ready, "知识库没有 Active Generation")
        return await self._query(
            kb,
            kb.active_vector_generation_id,
            question,
            retrieval_mode=retrieval_mode,
            top_k=top_k,
            retrieve_only=True,
            deadline=deadline,
            request_started=request_started,
        )

    async def _query(
        self,
        kb,
        generation_id: str,
        question: str,
        *,
        history: list[dict[str, str]] | None = None,
        disable_llm_cache: bool = False,
        enable_thinking: bool | None = None,
        retrieval_mode: str | None = None,
        top_k: int | None = None,
        on_delta: Callable[[str], None] | None = None,
        on_thinking: Callable[[str], None] | None = None,
        retrieve_only: bool = False,
        deadline: float | None = None,
        request_started: float | None = None,
    ) -> GenerationQueryResult:
        if request_started is None or deadline is None:
            request_started = time.monotonic()
            total_budget = float(self._base_settings.qa_request_timeout_seconds)
            deadline = request_started + total_budget
        else:
            total_budget = max(0.0, deadline - request_started)
        try:
            async with asyncio.timeout(_remaining_timeout_budget(deadline, total_budget)):
                generation = await self._generation_repository.get(generation_id)
        except TimeoutError as error:
            raise AppError(
                AppErrorCode.qa_timeout,
                "问答请求超时，请稍后重试。",
                status_code=504,
                details={"timeout_seconds": total_budget},
            ) from error
        if generation is None or generation.knowledge_base_id != kb.id:
            raise AppError(
                AppErrorCode.generation_not_found,
                "Generation 不存在。",
                status_code=404,
            )
        if generation.status in {
            VectorIndexGenerationStatus.building,
            VectorIndexGenerationStatus.failed,
            VectorIndexGenerationStatus.deleted,
        }:
            raise AppError(
                AppErrorCode.generation_invalid_state,
                "Generation 当前不可查询。",
                status_code=409,
            )
        # Use the same mounted workspace for both the verified snapshot and the
        # LightRAG runtime. The persisted path may belong to another host.
        workspace = resolve_generation_workspace(
            generation.workspace_path,
            kb_id=kb.id,
            generation=generation.generation,
        )
        document_summaries: dict[str, str] = {}
        try:
            if hasattr(self._artifact_resolver, "resolve_manifest_registry_and_summaries"):
                manifest, chunk_registry, document_summaries = (
                    self._artifact_resolver.resolve_manifest_registry_and_summaries(
                        workspace,
                        expected_generation_id=generation.generation,
                        expected_child_manifest_hash=generation.child_chunks_manifest_hash,
                    )
                )
            elif hasattr(self._artifact_resolver, "resolve_manifest_and_registry"):
                manifest, chunk_registry = self._artifact_resolver.resolve_manifest_and_registry(
                    workspace,
                    expected_generation_id=generation.generation,
                    expected_child_manifest_hash=generation.child_chunks_manifest_hash,
                )
            else:
                manifest = load_generation_manifest(
                    workspace,
                    expected_generation_id=generation.generation,
                    expected_child_manifest_hash=generation.child_chunks_manifest_hash,
                )
                chunk_registry = self._artifact_resolver.resolve_registry(
                    workspace,
                    expected_generation_id=generation.generation,
                    expected_child_manifest_hash=generation.child_chunks_manifest_hash,
                )
        except GenerationArtifactError as error:
            raise AppError(
                AppErrorCode.generation_invalid_state,
                "Generation 的冻结检索快照不可验证。",
                status_code=409,
            ) from error
        # Citation identity must come from the immutable generation snapshot.
        # The update-job document snapshot can intentionally describe a failed
        # predecessor as inactive while its replacement candidate is still the
        # source of truth for validation.
        citation_document_ids = {
            str(doc["document_name"]): str(doc["document_id"])
            for doc in (getattr(manifest, "documents", ()) or ())
            if isinstance(doc, dict) and doc.get("document_name") and doc.get("document_id")
        }
        if not citation_document_ids:
            citation_document_ids = {
                str(record.document_name): str(record.document_id)
                for record in chunk_registry.context_records(
                    knowledge_base_id=kb.id,
                    generation_id=generation.id,
                ).values()
                if record.document_name and record.document_id
            }
        remaining_before_rewrite = _remaining_timeout_budget(deadline, total_budget)
        rewrite_budget = min(15.0, remaining_before_rewrite)
        rw_sig = inspect.signature(self._query_rewriter.rewrite)
        rw_accepts_varkw = any(
            param.kind is inspect.Parameter.VAR_KEYWORD
            for param in rw_sig.parameters.values()
        )
        rw_accepts_docs = "document_names" in rw_sig.parameters or rw_accepts_varkw
        rw_accepts_summaries = "document_summaries" in rw_sig.parameters or rw_accepts_varkw
        rw_kwargs: dict[str, object] = {}
        if rw_accepts_docs:
            rw_kwargs["document_names"] = sorted(citation_document_ids)
        if rw_accepts_summaries and document_summaries:
            rw_kwargs["document_summaries"] = document_summaries
        try:
            async with asyncio.timeout(rewrite_budget):
                rewrite = await self._query_rewriter.rewrite(question, history, **rw_kwargs)
        except TimeoutError as error:
            raise AppError(
                AppErrorCode.qa_timeout,
                "查询理解超时，请稍后重试。",
                status_code=504,
                details={"timeout_seconds": rewrite_budget},
            ) from error
        rewrite_details = rewrite.to_trace()
        if rewrite.status == "ambiguous":
            raise AppError(
                AppErrorCode.query_rewrite_ambiguous,
                "当前问题存在多个可能的指代对象，请明确设备或对象后重试。",
                status_code=422,
                details=rewrite_details,
            )
        standalone_question = rewrite.standalone_query or question
        retrieval_question = getattr(rewrite, "search_query", None) or standalone_question
        if rewrite.status == "failed" and rewrite.history_dependent:
            raise AppError(
                AppErrorCode.query_rewrite_failed,
                "当前问题依赖会话上下文，但无法安全改写，请补充明确的设备或对象。",
                status_code=422,
                details=rewrite_details,
            )
        for query_to_check in dict.fromkeys((standalone_question, retrieval_question)):
            safety = evaluate_input(query_to_check)
            if not safety.allowed:
                raise AppError(
                    "SAFETY_POLICY_BLOCKED",
                    "改写后的查询未通过安全策略。",
                    status_code=403,
                    details={
                        **rewrite_details,
                        "safety_policy_id": safety.policy_id,
                        "safety_matched_rule": safety.matched_rule,
                    },
                )
        settings, strategy_fingerprint, _config_authenticated = settings_for_generation(
            self._base_settings,
            kb,
            generation,
            manifest=manifest,
            working_dir=workspace,
            disable_llm_cache=disable_llm_cache,
        )
        runtime_role = (
            "candidate_validation"
            if (disable_llm_cache or generation.id != kb.active_vector_generation_id)
            else "active"
        )
        runtime_kwargs: dict[str, object] = {"chunk_registry": chunk_registry}
        sig = inspect.signature(self._runtime_manager.get_runtime)
        accepts_varkw = any(
            param.kind is inspect.Parameter.VAR_KEYWORD
            for param in sig.parameters.values()
        )
        if accepts_varkw or "strategy_fingerprint" in sig.parameters:
            runtime_kwargs["strategy_fingerprint"] = strategy_fingerprint
        if accepts_varkw or "runtime_role" in sig.parameters:
            runtime_kwargs["runtime_role"] = runtime_role
        strategy_total = float(settings.qa_request_timeout_seconds)
        effective_budget = min(total_budget, strategy_total)
        effective_deadline = min(deadline, request_started + strategy_total)
        try:
            async with asyncio.timeout(
                _remaining_timeout_budget(effective_deadline, effective_budget)
            ):
                runtime = await self._runtime_manager.get_runtime(
                    kb.id,
                    settings,
                    **runtime_kwargs,
                )
        except TimeoutError as error:
            raise AppError(
                AppErrorCode.qa_timeout,
                "问答请求超时，请稍后重试。",
                status_code=504,
                details={"timeout_seconds": effective_budget},
            ) from error
        operational_metrics.set(f"active_generation.{kb.id}", generation.id)
        remaining_for_runtime = _remaining_timeout_budget(effective_deadline, effective_budget)
        result = await _run_query_with_timeout(
            runtime,
            standalone_question,
            retrieval_query=retrieval_question,
            mode=retrieval_mode or settings.phase10b_query_mode,
            top_k=max(int(top_k or 0), int(settings.phase10b_top_k)),
            chunk_top_k=settings.phase10b_chunk_top_k,
            timeout_seconds=remaining_for_runtime,
            enable_thinking=enable_thinking,
            on_delta=on_delta,
            on_thinking=on_thinking,
            query_intent=getattr(rewrite, "intent", None),
            rewrite_target_products=tuple(getattr(rewrite, "target_products", ()) or ()),
            retrieve_only=retrieve_only,
        )
        try:
            async with asyncio.timeout(
                _remaining_timeout_budget(effective_deadline, effective_budget)
            ):
                document_ids = await self._citation_document_ids(
                    kb.id, generation, snapshot_ids=citation_document_ids
                )
        except TimeoutError as error:
            raise AppError(
                AppErrorCode.qa_timeout,
                "问答请求超时，请稍后重试。",
                status_code=504,
                details={"timeout_seconds": effective_budget},
            ) from error
        if result.retrieval_trace is not None:
            trace = result.retrieval_trace.with_query_rewrite(
                rewrite,
                retrieval_query=(
                    result.retrieval_trace.retrieval_query
                    or result.retrieval_trace.normalized_query
                ),
            )
            result = replace(
                result,
                retrieval_trace=trace.with_document_ids(document_ids),
            )
        return GenerationQueryResult(
            generation_id=generation.id,
            generation_name=generation.generation,
            generation_epoch=int(kb.generation_epoch or 0),
            result=result,
            citation_document_ids=document_ids,
        )

    async def _citation_document_ids(
        self,
        kb_id: str,
        generation,
        *,
        snapshot_ids: dict[str, str] | None = None,
    ) -> dict[str, str]:
        mapping: dict[str, str] = dict(snapshot_ids or {})
        job = await self._job_repository.find_by_candidate(generation.id)
        snapshot = (job.result or {}).get("documents", []) if job is not None else []
        for entry in snapshot:
            if entry.get("logical_name") and entry.get("document_id"):
                mapping[str(entry["logical_name"])] = str(entry["document_id"])
        docs = await self._document_repository.list_by_kb(kb_id, include_deleted=True)
        for doc in sorted(docs, key=lambda item: (item.version, item.created_at)):
            if snapshot and doc.id not in {str(item.get("document_id")) for item in snapshot if item.get("is_active")} and doc.id not in set(mapping.values()):
                continue
            mapping[doc.original_file_name] = doc.id
            if doc.logical_name:
                mapping[doc.logical_name] = doc.id
        return mapping

    async def _require_kb(self, kb_id: str):
        kb = await self._kb_repository.get(kb_id)
        if kb is None or kb.status in {KBStatus.deleting, KBStatus.deleted}:
            raise AppError(
                AppErrorCode.knowledge_base_not_found,
                "知识库不存在。",
                status_code=404,
            )
        return kb
