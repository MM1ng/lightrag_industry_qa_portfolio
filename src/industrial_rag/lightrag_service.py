"""Small service around the verified official LightRAG 1.5.4 async API."""

from __future__ import annotations

import hashlib
import inspect
import logging
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import partial
from typing import Any, Literal, Protocol, cast

from industrial_rag.answer_grounding import (
    AnswerPoint,
    GroundedAnswer,
    GroundingAudit,
    _unverified_identifiers,
    build_answer_plan,
    build_non_generation_audit,
    classify_question_type,
)
from industrial_rag.citation_formatter import (
    Citation,
    collect_citations,
    encode_chunk_header,
    encode_source_ref,
    is_provenance_only_fragment,
    strip_provenance_metadata,
)
from industrial_rag.conditional_completion import plan_conditional_completion
from industrial_rag.config import (
    SUPPORTED_QUERY_MODES,
    Settings,
    check_storage_compatibility,
    write_storage_metadata,
)
from industrial_rag.conversation.query_rewriter import search_query_preserves_constraints
from industrial_rag.document_parser import DocumentChunk
from industrial_rag.evidence_answer_schema import EvidenceRef, StructuredAnswerPoint
from industrial_rag.evidence_completion import ContextRecord
from industrial_rag.evidence_policy import (
    EvidenceCandidate,
    _tokens,
    candidate_supports_recovery,
    select_evidence,
    select_partial_evidence,
)
from industrial_rag.kb_runtime_settings import serving_policy_fingerprint
from industrial_rag.post_retrieval_recovery import evaluate_post_retrieval_recovery
from industrial_rag.query_normalization import NormalizationResult, normalize_query
from industrial_rag.retrieval_trace import (
    GROUNDING_AUDIT_TRACE_VERSION,
    RUNTIME_LINEAGE_TRACE_VERSION,
    TRACE_VERSION,
    RetrievalExecutionTrace,
    RetrievalTraceItem,
    SelectedEvidenceTrace,
    feature_flag_retrieval_config,
)
from industrial_rag.runtime_chunk_hydration import ChunkRegistry
from industrial_rag.services.generation_artifacts import (
    generation_artifact_evidence,
    generation_retrieval_dir,
)
from industrial_rag.services.lexical_retrieval import BM25Index, load_lexical_index
from industrial_rag.services.manual_retrieval import ManualRetriever
from industrial_rag.services.procedure_retrieval import (
    ProcedureGraph,
    build_procedure_graph,
    complete_linked_after_rerank,
    expand_with_procedures,
    extract_document_bm25_prefixes,
    is_toc_chunk,
)
from industrial_rag.services.reranker_runtime import (
    RerankerRuntime,
    RerankProvider,
    build_dashscope_rerank_provider,
)
from industrial_rag.services.retrieval_fusion import HybridRetriever
from industrial_rag.services.rrf_fusion import FusedCandidate
from industrial_rag.structured_citation_output import (
    RenderedComparisonCell,
    RenderedComparisonRow,
    RenderedComparisonTable,
    RequirementRegistry,
    SourceRegistry,
    StructuredCitationDecision,
    condition_links_supported,
    render_public_citation_numbers,
    validate_structured_citation_output,
)
from industrial_rag.structured_generation_policy import validate_answer_points
from industrial_rag.supplemental_retrieval_policy import run_supplemental_retrieval
from industrial_rag.supplemental_retrieval_policy import (
    supplemental_query_sha256 as hash_supplemental_query,
)
from industrial_rag.vector_collections import VectorBackend

QueryMode = Literal["mix", "hybrid", "local", "global", "naive"]
INSUFFICIENT_EVIDENCE_MESSAGE = "手册中未检索到充分依据，无法可靠回答该问题。"
logger = logging.getLogger(__name__)
_SYSTEM_PROMPT_BASE = (
    "你是超聚变产品技术文档助手，面向超聚变服务器、AI 算力集群、液冷方案、超融合、操作系统及智能运维软件等技术资料提供准确、严谨的问答服务。"
    "只能依据检索到的手册内容回答；"
    f"依据不足时必须原样回答：{INSUFFICIENT_EVIDENCE_MESSAGE} "
    "严禁依据外部常识猜测、补写未提及的型号/参数/兼容性，或编造文件名和页码。"
    "当检索到的证据为英文白皮书或规格书时，需准确忠实于原文并用简体中文作答，专业术语与型号/协议/标准编号保留英文原文。\n\n"
)
_SELECTED_CONTEXT_LABEL = "以下是已筛选的手册证据：\n"
_CHUNK_BOUNDARY = "\n\n<<<INDUSTRIAL_RAG_CHUNK_BOUNDARY>>>\n\n"


def _bounded_content_excerpt(value: object, *, limit: int = 240) -> str:
    """Keep a small factual excerpt while removing internal source headers."""

    lines: list[str] = []
    for raw_line in str(value or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("[来源") or line.startswith("[parent_chunk_id"):
            continue
        line = strip_provenance_metadata(line)
        if line and not is_provenance_only_fragment(line):
            lines.append(line)
    return " ".join(lines)[:limit]


@dataclass(frozen=True, slots=True)
class QueryOptions:
    mode: QueryMode
    top_k: int = 12
    chunk_top_k: int = 20
    enable_rerank: bool = False


@dataclass(frozen=True, slots=True)
class QueryResult:
    answer: str
    citations: tuple[Citation, ...]
    mode: QueryMode
    retrieval_chunk_ids: tuple[str, ...] = ()
    retrieval_meta: tuple[tuple[str, str, int], ...] = ()
    retrieval_trace: RetrievalExecutionTrace | None = None
    answer_status: Literal["success", "partial_answer", "insufficient_evidence", "safety_blocked"] = "success"
    answer_points: tuple[AnswerPoint, ...] = ()
    grounding_failure_categories: tuple[str, ...] = ()
    citation_evidence_ids: tuple[str, ...] = ()
    unresolved_requirements: tuple[str, ...] = ()
    thinking_content: str | None = None
    thinking_ms: int | None = None
    retrieved_records: tuple[dict[str, Any], ...] = ()
    comparison_table: RenderedComparisonTable | None = None


class LightRAGBackend(Protocol):
    async def initialize_storages(self) -> None: ...

    async def finalize_storages(self) -> None: ...

    async def ainsert(self, input: list[str], **kwargs: object) -> str: ...

    async def get_track_status(self, track_id: str) -> dict[str, str]: ...

    async def aquery_data(self, query: str, param: QueryOptions) -> dict[str, object]: ...

    async def generate(
        self,
        question: str,
        context: str,
        system_prompt: str,
        *,
        response_format: dict[str, str] | None = None,
        enable_thinking: bool | None = None,
        on_delta: Callable[[str], None] | None = None,
        on_thinking: Callable[[str], None] | None = None,
    ) -> str: ...


class _OfficialBackend:
    def __init__(
        self,
        rag: Any,
        query_param_type: type[Any],
        llm_model_func: Callable[..., Awaitable[str]],
    ) -> None:
        self._rag = rag
        self._query_param_type = query_param_type
        self._llm_model_func = llm_model_func

    def _param(self, value: QueryOptions) -> Any:
        return self._query_param_type(
            mode=value.mode,
            top_k=value.top_k,
            chunk_top_k=value.chunk_top_k,
            enable_rerank=value.enable_rerank,
        )

    async def initialize_storages(self) -> None:
        await self._rag.initialize_storages()

    async def finalize_storages(self) -> None:
        await self._rag.finalize_storages()

    async def ainsert(self, input: list[str], **kwargs: object) -> str:
        return cast(str, await self._rag.ainsert(input=input, **kwargs))

    async def get_track_status(self, track_id: str) -> dict[str, str]:
        documents = await self._rag.aget_docs_by_track_id(track_id)
        return {
            doc_id: str(getattr(document.status, "value", document.status)).casefold()
            for doc_id, document in documents.items()
        }

    async def aquery_data(self, query: str, param: QueryOptions) -> dict[str, object]:
        return cast(dict[str, object], await self._rag.aquery_data(query, self._param(param)))

    async def generate(
        self,
        question: str,
        context: str,
        system_prompt: str,
        *,
        response_format: dict[str, str] | None = None,
        enable_thinking: bool | None = None,
        on_delta: Callable[[str], None] | None = None,
        on_thinking: Callable[[str], None] | None = None,
    ) -> str:
        """Generate one answer.

        When ``on_delta`` or ``on_thinking`` is provided the upstream model is
        asked to stream and every fragment is reported as it arrives.  The
        validated answer is still built from the complete text: citation
        grounding needs the whole answer, so the fragments are a preview, not
        the result.
        """
        options: dict[str, Any] = {"response_format": response_format} if response_format else {}
        if enable_thinking is not None:
            options["enable_thinking"] = enable_thinking
        if on_thinking is not None:
            options["on_thinking"] = on_thinking
        if on_delta is None and on_thinking is None:
            result = await self._llm_model_func(question, system_prompt=system_prompt, **options)
            if not isinstance(result, str):
                raise RuntimeError("LightRAG LLM returned a streaming response unexpectedly")
            return result
        stream = await self._llm_model_func(
            question, system_prompt=system_prompt, stream=True, **options
        )
        if isinstance(stream, str):
            if stream and on_delta is not None:
                on_delta(stream)
            return stream
        pieces: list[str] = []
        async for chunk in stream:
            text = chunk if isinstance(chunk, str) else ""
            if text:
                pieces.append(text)
                if on_delta is not None:
                    on_delta(text)
        return "".join(pieces)


def _register_project_qdrant_storage() -> None:
    """Register the project storage before LightRAG validates its backend name."""
    from lightrag.kg import STORAGE_ENV_REQUIREMENTS, STORAGE_IMPLEMENTATIONS, STORAGES

    storage_name = "PhysicalQdrantVectorDBStorage"
    implementations = STORAGE_IMPLEMENTATIONS["VECTOR_STORAGE"]["implementations"]
    if storage_name not in implementations:
        implementations.append(storage_name)
    STORAGES[storage_name] = "industrial_rag.physical_qdrant_storage"
    STORAGE_ENV_REQUIREMENTS[storage_name] = []


def build_official_backend(
    settings: Settings,
    *,
    llm_model_func: Callable[..., Awaitable[str]] | None = None,
) -> LightRAGBackend:
    """Build against the locally installed HKUDS LightRAG API, with explicit 1024 dimensions.

    ``llm_model_func`` is an optional caller-supplied LLM implementation used
    by experiments that must record usage and enforce a single fixed model.
    When omitted, the built-in model chain is used (respecting
    ``settings.model_fallback_enabled``).
    """

    try:
        from lightrag import LightRAG, QueryParam
        from lightrag.llm.openai import openai_complete_if_cache, openai_embed
        from lightrag.utils import EmbeddingFunc
    except ImportError as error:
        raise RuntimeError("未安装官方 lightrag-hku；请按 requirements.txt 安装依赖") from error

    if settings.vector_backend is VectorBackend.qdrant:
        _register_project_qdrant_storage()
        if settings.qdrant_generation is None:
            raise ValueError("Qdrant backend requires an active generation")

    if llm_model_func is None:
        active_model_index = 0

        async def llm_model_func(
            prompt: str,
            system_prompt: str | None = None,
            history_messages: list[dict[str, Any]] | None = None,
            **kwargs: Any,
        ) -> Any:
            nonlocal active_model_index
            kwargs.pop("model", None)
            on_thinking_cb = kwargs.pop("on_thinking", None)
            requested_thinking = kwargs.pop("enable_thinking", None)
            effective_thinking = (
                settings.llm_enable_thinking
                if requested_thinking is None
                else requested_thinking
            )
            if effective_thinking is not None:
                # DashScope compatible-mode takes this as an extra body field.
                # Hybrid-reasoning models otherwise spend the completion budget
                # on ``reasoning_content`` and can return an empty answer.
                extra_body = dict(kwargs.get("extra_body") or {})
                extra_body["enable_thinking"] = effective_thinking
                kwargs["extra_body"] = extra_body
            configured_models = (
                settings.llm_models
                if settings.model_fallback_enabled
                else (settings.llm_model,)
            )
            if kwargs.get("stream") and on_thinking_cb is not None:
                from openai import AsyncOpenAI

                messages: list[dict[str, str]] = []
                if system_prompt:
                    messages.append({"role": "system", "content": system_prompt})
                if history_messages:
                    messages.extend(history_messages)
                messages.append({"role": "user", "content": prompt})
                client = AsyncOpenAI(api_key=settings.api_key, base_url=settings.llm_base_url)
                for model_index in range(active_model_index, len(configured_models)):
                    model = configured_models[model_index]
                    create_kwargs: dict[str, Any] = {
                        "model": model,
                        "messages": messages,
                        "stream": True,
                    }
                    if kwargs.get("response_format"):
                        create_kwargs["response_format"] = kwargs["response_format"]
                    if kwargs.get("extra_body"):
                        create_kwargs["extra_body"] = kwargs["extra_body"]
                    try:
                        raw_stream = await client.chat.completions.create(**create_kwargs)
                    except Exception as error:
                        if (
                            not _is_model_failover_error(error)
                            or model_index == len(configured_models) - 1
                        ):
                            raise
                        logger.warning(
                            "DashScope model %s unavailable; trying configured fallback model.",
                            model,
                        )
                        continue
                    active_model_index = model_index

                    async def _iter_content(stream_obj: Any = raw_stream) -> AsyncIterator[str]:
                        async for chunk in stream_obj:
                            choices = getattr(chunk, "choices", None) or ()
                            if not choices:
                                continue
                            delta = choices[0].delta
                            rc = getattr(delta, "reasoning_content", None)
                            if isinstance(rc, str) and rc:
                                on_thinking_cb(rc)
                            cc = getattr(delta, "content", None)
                            if isinstance(cc, str) and cc:
                                yield cc

                    return _iter_content()
                raise RuntimeError("所有配置的 DashScope 模型均不可用")
            for model_index in range(active_model_index, len(configured_models)):
                model = configured_models[model_index]
                try:
                    response = await openai_complete_if_cache(
                        model=model,
                        prompt=prompt,
                        system_prompt=system_prompt,
                        history_messages=history_messages or [],
                        base_url=settings.llm_base_url,
                        api_key=settings.api_key,
                        **kwargs,
                    )
                except Exception as error:
                    if (
                        not _is_model_failover_error(error)
                        or model_index == len(configured_models) - 1
                    ):
                        raise
                    logger.warning(
                        "DashScope model %s unavailable; trying configured fallback model.",
                        model,
                    )
                    continue
                active_model_index = model_index
                return response
            raise RuntimeError("所有配置的 DashScope 模型均不可用")

    embedding_func = EmbeddingFunc(
        embedding_dim=settings.embedding_dim,
        max_token_size=8192,
        func=partial(
            openai_embed.func,
            model=settings.embedding_model,
            base_url=settings.llm_base_url,
            api_key=settings.api_key,
        ),
        send_dimensions=True,
        model_name=settings.embedding_model,
        supports_asymmetric=True,
    )
    rag = LightRAG(
        working_dir=str(settings.working_dir),
        llm_model_func=llm_model_func,
        llm_model_name=settings.llm_model,
        embedding_func=embedding_func,
        chunk_token_size=settings.chunk_token_size,
        llm_model_max_async=settings.llm_max_async,
        enable_llm_cache=settings.enable_llm_cache,
        enable_content_headings=True,
        entity_extract_max_gleaning=0,
        entity_extract_max_records=12,
        entity_extract_max_entities=12,
        max_parallel_insert=1,
        vector_storage=(
            "PhysicalQdrantVectorDBStorage"
            if settings.vector_backend is VectorBackend.qdrant
            else "NanoVectorDBStorage"
        ),
        workspace=settings.vector_workspace or "",
        vector_db_storage_cls_kwargs=(
            {
                "qdrant_collection_prefix": settings.qdrant_collection_prefix,
                "qdrant_generation": settings.qdrant_generation,
                "qdrant_kb_id": settings.qdrant_kb_id,
                "qdrant_url": settings.qdrant_url,
                "qdrant_api_key": settings.qdrant_api_key,
            }
            if settings.vector_backend is VectorBackend.qdrant
            else {}
        ),
    )
    return _OfficialBackend(rag, QueryParam, llm_model_func)


def _is_model_failover_error(error: Exception) -> bool:
    """Limit automatic model changes to provider capacity/availability failures."""

    status_code = getattr(error, "status_code", None)
    if status_code == 429:
        return True
    message = str(error).casefold()
    return any(
        marker in message
        for marker in (
            "quota",
            "rate limit",
            "rate_limit",
            "too many requests",
            "model unavailable",
            "model not available",
            "model does not exist",
            "model_not_found",
        )
    )


def _selected_context(selected: Sequence[EvidenceCandidate]) -> str:
    return "\n\n".join(
        f"{encode_chunk_header(candidate.citation)}\n{candidate.text}" for candidate in selected
    )


def _extract_retrieved(evidence: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract retrieved chunk identities from a LightRAG evidence payload."""
    data = evidence.get("data", {}) if isinstance(evidence, dict) else {}
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, int, str]] = set()
    for field in ("chunks", "references"):
        values = data.get(field, []) if isinstance(data, dict) else []
        if not isinstance(values, list):
            continue
        for value in values:
            if not isinstance(value, dict):
                continue
            citations = collect_citations({"data": {"references": [], "chunks": [value]}})
            if not citations:
                continue
            citation = citations[0]
            identity = (citation.source_file, citation.page_number, citation.chunk_id)
            if identity in seen:
                continue
            seen.add(identity)
            score = value.get("score")
            if score is None:
                score = value.get("distance")
            retrieval_source = value.get("retrieval_source")
            if not isinstance(retrieval_source, str) or not retrieval_source.strip():
                retrieval_source = "lightrag_mix_unspecified"
            section_path = value.get("section_path", ())
            if not isinstance(section_path, (list, tuple)):
                section_path = ()
            out.append(
                {
                    "file": citation.source_file,
                    "page": citation.page_number,
                    "chunk_id": citation.chunk_id,
                    "score": score if isinstance(score, (int, float)) else None,
                    "rank": len(out) + 1,
                    "retrieval_source": retrieval_source,
                    "section_path": tuple(str(part) for part in section_path if str(part)),
                    "content": value.get("content") if isinstance(value.get("content"), str) else "",
                    "dense_rank": value.get("dense_rank"),
                    "dense_score": value.get("dense_score"),
                    "sparse_rank": value.get("sparse_rank"),
                    "sparse_score": value.get("sparse_score"),
                    "rrf_rank": value.get("rrf_rank"),
                    "rrf_score": value.get("rrf_score"),
                    "reranked_rank": value.get("reranked_rank"),
                    "reranked_score": value.get("reranked_score"),
                }
            )
    return out


def _dense_candidates_for_rrf(
    dense_payload: dict[str, Any],
    registry: ChunkRegistry | None,
) -> list[dict[str, Any]]:
    """Adapt hydrated LightRAG hits into canonical RRF inputs verified against ``registry``."""
    if registry is None:
        return []
    rows: list[dict[str, Any]] = []
    for item in _extract_retrieved(dense_payload):
        child_chunk_id = str(item.get("chunk_id") or "").strip()
        if child_chunk_id and registry.record_for_chunk(child_chunk_id) is not None:
            rows.append({"child_chunk_id": child_chunk_id, "score": item.get("score")})
    return rows


def _fused_evidence_payload(
    fused: Sequence[Any],
    registry: ChunkRegistry | None,
    *,
    rerank_scores: Mapping[str, tuple[int, float]] | None = None,
    content_overrides: Mapping[str, str] | None = None,
    page_overrides: Mapping[str, tuple[str, int]] | None = None,
) -> dict[str, Any]:
    """Adapt RRF candidates back to the existing evidence payload contract."""
    if registry is None:
        return {"data": {"chunks": [], "references": []}}
    rows: list[dict[str, Any]] = []
    for candidate in fused:
        override_meta = (page_overrides or {}).get(candidate.child_chunk_id)
        source_cid = override_meta[0] if override_meta is not None else candidate.child_chunk_id
        record = registry.record_for_chunk(source_cid)
        if record is None:
            continue
        document_name = str(record.get("document_name") or "")
        raw_page = record.get("page_start")
        page_number = (
            int(raw_page)
            if raw_page is not None and not isinstance(raw_page, bool) and int(raw_page) >= 1
            else None
        )
        if override_meta is not None:
            req_page = int(override_meta[1])
            rec_start = int(record.get("page_start") or 0)
            rec_end = int(record.get("page_end") or rec_start)
            sf = (record.get("metadata") or {}).get("source_fragments") or {}
            if req_page >= 1 and ((rec_start <= req_page <= rec_end) or (str(req_page) in sf)):
                page_number = req_page
        contributions = {item.source: item for item in candidate.contributions}
        dense = contributions.get("lightrag")
        sparse = contributions.get("sparse")
        rerank = (rerank_scores or {}).get(candidate.child_chunk_id)
        file_path = (
            encode_source_ref(Citation(document_name, page_number, candidate.child_chunk_id))
            if page_number is not None and document_name
            else None
        )
        rows.append(
            {
                "child_chunk_id": candidate.child_chunk_id,
                "chunk_id": candidate.child_chunk_id,
                "source_chunk_id": source_cid,
                "document_id": str(record.get("document_id") or ""),
                "document_name": document_name,
                "page_start": page_number,
                "section_path": tuple(str(item) for item in record.get("section_path", ()) or ()),
                "content": (content_overrides or {}).get(candidate.child_chunk_id)
                or str(record.get("content") or ""),
                "file_path": file_path,
                "score": candidate.rrf_score,
                "retrieval_source": "rrf",
                "rrf_rank": candidate.rrf_rank,
                "rrf_score": candidate.rrf_score,
                "dense_rank": dense.original_rank if dense else None,
                "dense_score": dense.original_score if dense else None,
                "sparse_rank": sparse.original_rank if sparse else None,
                "sparse_score": sparse.original_score if sparse else None,
                "rerank_score": rerank[1] if rerank else None,
                "reranked_rank": rerank[0] if rerank else None,
                "reranked_score": rerank[1] if rerank else None,
            }
        )
    return {"data": {"chunks": rows, "references": []}}


def _build_retrieval_trace(
    *,
    original_query: str,
    normalized_query: str,
    options: QueryOptions,
    retrieved: list[dict[str, Any]],
    selected: Sequence[EvidenceCandidate],
    cited: Sequence[Citation],
    normalization_ms: float,
    retrieval_ms: float,
    evidence_selection_ms: float,
    feature_flags: Sequence[tuple[str, object]] = (),
    normalization: NormalizationResult | None = None,
    answer_plan: Sequence[AnswerPoint] = (),
    grounding_audit: GroundingAudit | None = None,
    completion_candidates: Sequence[dict[str, object]] = (),
    completed_evidence: Sequence[dict[str, object]] = (),
    completion_applied: bool = False,
    coverage_requirements: Sequence[str] = (),
    coverage_before: Sequence[str] = (),
    coverage_after: Sequence[str] = (),
    completion_triggered: bool = False,
    accepted_completion: Sequence[dict[str, object]] = (),
    completion_context_order: Sequence[str] = (),
    completion_sent_to_provider: bool = False,
    completion_bound_answer_points: Sequence[str] = (),
    completion_bound_claims: Sequence[str] = (),
    completion_drop_reasons: Sequence[str] = (),
    coverage_requirement_ids: Sequence[str] = (),
    coverage_funnel_stage: str = "initial",
    supplemental_retrieval_triggered: bool = False,
    supplemental_query_text: str | None = None,
    supplemental_query_sha256: str | None = None,
    supplemental_query_different_from_normalized: bool = False,
    supplemental_candidates: Sequence[dict[str, object]] = (),
    supplemental_accepted: Sequence[dict[str, object]] = (),
    supplemental_rejected: Sequence[dict[str, object]] = (),
    provider_evidence_ids: Sequence[str] = (),
    generated_answer_points: Sequence[str] = (),
    rejected_answer_points: Sequence[str] = (),
    support_validation_reason_codes: Sequence[str] = (),
    final_answer_point_ids: Sequence[str] = (),
    unresolved_requirement_ids: Sequence[str] = (),
    provider_primary_evidence_ids: Sequence[str] = (),
    provider_completed_evidence_ids: Sequence[str] = (),
    provider_supplemental_evidence_ids: Sequence[str] = (),
    provider_context_order: Sequence[str] = (),
    provider_contexts: Sequence[str] = (),
    provider_context_sha256: str | None = None,
    provider_evidence_count: int = 0,
    provider_context_truncated: bool = False,
    provider_context_token_estimate: int | None = None,
    backend_second_query_called: bool = False,
    coverage_after_parent_adjacent: Sequence[str] = (),
    selected_coverage: Sequence[str] = (),
    generated_coverage: Sequence[str] = (),
    grounding_retained_coverage: Sequence[str] = (),
    grounding_answer_point_identity: Sequence[str] = (),
    grounding_support_candidate_ids: Sequence[dict[str, object]] = (),
    grounding_retained_answer_points: Sequence[str] = (),
    grounding_removed_answer_points: Sequence[str] = (),
    grounding_removal_reasons: Sequence[dict[str, object]] = (),
    grounding_false_negative_diagnostics: Sequence[dict[str, object]] = (),
    unsupported_assertion_audit: Sequence[dict[str, object]] = (),
    structured_citation_flag: bool = False,
    json_mode_enabled: bool = False,
    source_registry_count: int = 0,
    source_registry_sha256: str | None = None,
    requirement_registry_count: int = 0,
    requirement_registry_sha256: str | None = None,
    provider_raw_response_sha256: str | None = None,
    parsed_structured_output_sha256: str | None = None,
    structured_output_valid: bool = False,
    structured_citation_fallback: bool = False,
    structured_citation_fallback_mode: str | None = None,
    structured_citation_fallback_reason: str | None = None,
    backend_generate_call_count: int = 0,
    rerank_enabled: bool = False,
    rerank_provider: str | None = None,
    rerank_latency_ms: float = 0.0,
    rerank_candidate_count: int = 0,
    rerank_final_count: int = 0,
    rerank_fallback_reason: str | None = None,
    retrieval_query: str | None = None,
    rerank_applied: bool = False,
    rerank_ms: float = 0.0,
    rerank_trace_candidates: Sequence[Mapping[str, Any]] = (),
    rerank_mode: str = "always",
    rerank_trigger_reason: str | None = None,
    serving_policy_fingerprint: str | None = None,
) -> RetrievalExecutionTrace:
    selected_identities = {
        (item.citation.source_file, item.citation.page_number, item.citation.chunk_id)
        for item in selected
    }
    cited_identities = {
        (item.source_file, item.page_number, item.chunk_id) for item in cited
    }
    question_terms = _tokens(normalized_query)
    initial_results: list[RetrievalTraceItem] = []
    ranks_by_identity: dict[tuple[str, int, str], int] = {}
    for item in retrieved:
        identity = (item["file"], item["page"], item["chunk_id"])
        ranks_by_identity[identity] = item["rank"]
        candidate_terms = _tokens(item["content"])
        initial_results.append(
            RetrievalTraceItem(
                initial_rank=item["rank"],
                initial_score=item["score"],
                retrieval_source=item["retrieval_source"],
                document_id=None,
                document_name=item["file"],
                page_number=item["page"],
                chunk_id=item["chunk_id"],
                section_path=item["section_path"],
                matched_terms=tuple(sorted(question_terms & candidate_terms)),
                used_for_answer=identity in selected_identities,
                cited_in_answer=identity in cited_identities,
                content_excerpt=_bounded_content_excerpt(item.get("content") or ""),
                dense_rank=item.get("dense_rank"),
                dense_score=item.get("dense_score"),
                sparse_rank=item.get("sparse_rank"),
                sparse_score=item.get("sparse_score"),
                rrf_rank=item.get("rrf_rank"),
                rrf_score=item.get("rrf_score"),
                reranked_rank=item.get("reranked_rank"),
                reranked_score=item.get("reranked_score"),
                selected=identity in selected_identities,
                rejected_reason=None if identity in selected_identities else "evidence_not_selected",
            )
        )
    reranked_rank_by_identity: dict[tuple[str, int, str], int] = {}
    reranked_items: list[RetrievalTraceItem] = []
    if rerank_applied and rerank_trace_candidates:
        for idx, cand in enumerate(rerank_trace_candidates, start=1):
            cits = collect_citations({"data": {"references": [], "chunks": [dict(cand)]}})
            if not cits:
                continue
            cit = cits[0]
            cid = cit.chunk_id
            identity = (cit.source_file, cit.page_number, cid)
            rr_rank = int(cand.get("rerank_rank") or idx)
            reranked_rank_by_identity[identity] = rr_rank
            rr_score = (
                float(cand["rerank_score"])
                if isinstance(cand.get("rerank_score"), (int, float))
                and not isinstance(cand.get("rerank_score"), bool)
                else None
            )
            reranked_items.append(
                RetrievalTraceItem(
                    initial_rank=ranks_by_identity.get(identity, idx),
                    initial_score=(
                        float(cand["score"])
                        if isinstance(cand.get("score"), (int, float))
                        and not isinstance(cand.get("score"), bool)
                        else None
                    ),
                    retrieval_source=str(cand.get("retrieval_source") or "rerank"),
                    document_id=(str(cand["document_id"]) if cand.get("document_id") else None),
                    document_name=cit.source_file,
                    page_number=cit.page_number,
                    chunk_id=cid,
                    section_path=tuple(str(x) for x in (cand.get("section_path") or ())),
                    matched_terms=tuple(sorted(question_terms & _tokens(str(cand.get("content") or "")))),
                    reranked_rank=rr_rank,
                    reranked_score=rr_score,
                    used_for_answer=identity in selected_identities,
                    cited_in_answer=identity in cited_identities,
                    selected=identity in selected_identities,
                )
            )
    final_selected = tuple(
        SelectedEvidenceTrace(
            final_rank=final_rank,
            chunk_id=item.citation.chunk_id,
            document_id=None,
            document_name=item.citation.source_file,
            page_number=item.citation.page_number,
            initial_rank=ranks_by_identity.get(
                (item.citation.source_file, item.citation.page_number, item.citation.chunk_id)
            ),
            reranked_rank=reranked_rank_by_identity.get(
                (item.citation.source_file, item.citation.page_number, item.citation.chunk_id)
            ),
            used_for_answer=True,
            cited_in_answer=(
                item.citation.source_file,
                item.citation.page_number,
                item.citation.chunk_id,
            )
            in cited_identities,
        )
        for final_rank, item in enumerate(selected, start=1)
    )
    return RetrievalExecutionTrace(
        # Keep the Phase 10A trace contract for callers that have not enabled
        # the runtime grounding/audit pipeline.  The 10B-3J lineage version is
        # emitted only for the real audited query path, where the provider
        # boundary fields are meaningful rather than synthetic defaults.
        trace_version=(
            RUNTIME_LINEAGE_TRACE_VERSION
            if grounding_audit is not None and (provider_evidence_ids or coverage_requirements)
            else (GROUNDING_AUDIT_TRACE_VERSION if grounding_audit is not None else TRACE_VERSION)
        ),
        original_query=original_query,
        normalized_query=normalized_query,
        retrieval_query=retrieval_query or normalized_query,
        retrieval_config=(
            ("mode", options.mode),
            ("top_k", options.top_k),
            ("chunk_top_k", options.chunk_top_k),
            ("rerank_enabled", options.enable_rerank),
            *feature_flags,
        ),
        initial_results=tuple(initial_results),
        rerank_applied=rerank_applied,
        reranked_results=tuple(reranked_items),
        final_selected_chunks=final_selected,
        selected_chunk_ids=tuple(item.chunk_id for item in final_selected),
        normalization_ms=normalization_ms,
        retrieval_ms=retrieval_ms,
        rerank_ms=rerank_ms,
        evidence_selection_ms=evidence_selection_ms,
        rerank_enabled=rerank_enabled,
        rerank_provider=rerank_provider,
        rerank_latency_ms=rerank_latency_ms,
        rerank_candidate_count=rerank_candidate_count,
        rerank_final_count=rerank_final_count,
        rerank_fallback_reason=rerank_fallback_reason,
        rerank_mode=rerank_mode,
        rerank_trigger_reason=rerank_trigger_reason,
        serving_policy_fingerprint=serving_policy_fingerprint,
        feature_flags=tuple(feature_flags),
        detected_model=normalization.detected_model if normalization else None,
        detected_component=normalization.detected_component if normalization else None,
        detected_parameter=normalization.detected_parameter if normalization else None,
        added_aliases=normalization.added_aliases if normalization else (),
        answer_plan=tuple(item.to_payload() for item in answer_plan),
        grounding_audit=(grounding_audit.to_payload() if grounding_audit is not None else None),
        completion_applied=completion_applied,
        completion_candidates=tuple(completion_candidates),
        completed_evidence=tuple(completed_evidence),
        coverage_requirements=tuple(coverage_requirements),
        coverage_before=tuple(coverage_before),
        coverage_after=tuple(coverage_after),
        completion_triggered=completion_triggered,
        accepted_completion=tuple(accepted_completion),
        completion_context_order=tuple(completion_context_order),
        completion_sent_to_provider=completion_sent_to_provider,
        completion_bound_answer_points=tuple(completion_bound_answer_points),
        completion_bound_claims=tuple(completion_bound_claims),
        completion_drop_reasons=tuple(completion_drop_reasons),
        coverage_requirement_ids=tuple(coverage_requirement_ids),
        coverage_funnel_stage=coverage_funnel_stage,
        supplemental_retrieval_triggered=supplemental_retrieval_triggered,
        supplemental_query_text=supplemental_query_text,
        supplemental_query_sha256=supplemental_query_sha256,
        original_query_sha256=hashlib.sha256(original_query.encode("utf-8")).hexdigest(),
        normalized_query_sha256=hashlib.sha256(normalized_query.encode("utf-8")).hexdigest(),
        supplemental_query_different_from_normalized=supplemental_query_different_from_normalized,
        supplemental_candidates=tuple(supplemental_candidates),
        supplemental_accepted=tuple(supplemental_accepted),
        supplemental_rejected=tuple(supplemental_rejected),
        provider_evidence_ids=tuple(provider_evidence_ids),
        provider_primary_evidence_ids=tuple(provider_primary_evidence_ids),
        provider_completed_evidence_ids=tuple(provider_completed_evidence_ids),
        provider_supplemental_evidence_ids=tuple(provider_supplemental_evidence_ids),
        provider_context_order=tuple(provider_context_order),
        provider_contexts=tuple(provider_contexts),
        provider_context_sha256=provider_context_sha256,
        provider_evidence_count=provider_evidence_count,
        provider_context_truncated=provider_context_truncated,
        provider_context_token_estimate=provider_context_token_estimate,
        backend_second_query_called=backend_second_query_called,
        structured_citation_flag=structured_citation_flag,
        json_mode_enabled=json_mode_enabled,
        source_registry_count=source_registry_count,
        source_registry_sha256=source_registry_sha256,
        requirement_registry_count=requirement_registry_count,
        requirement_registry_sha256=requirement_registry_sha256,
        provider_raw_response_sha256=provider_raw_response_sha256,
        parsed_structured_output_sha256=parsed_structured_output_sha256,
        structured_output_valid=structured_output_valid,
        structured_citation_fallback=structured_citation_fallback,
        structured_citation_fallback_mode=structured_citation_fallback_mode,
        structured_citation_fallback_reason=structured_citation_fallback_reason,
        backend_generate_call_count=backend_generate_call_count,
        coverage_after_parent_adjacent=tuple(coverage_after_parent_adjacent),
        selected_coverage=tuple(selected_coverage),
        generated_coverage=tuple(generated_coverage),
        grounding_retained_coverage=tuple(grounding_retained_coverage),
        grounding_answer_point_identity=tuple(grounding_answer_point_identity),
        grounding_support_candidate_ids=tuple(grounding_support_candidate_ids),
        grounding_retained_answer_points=tuple(grounding_retained_answer_points),
        grounding_removed_answer_points=tuple(grounding_removed_answer_points),
        grounding_removal_reasons=tuple(grounding_removal_reasons),
        grounding_false_negative_diagnostics=tuple(grounding_false_negative_diagnostics),
        unsupported_assertion_audit=tuple(unsupported_assertion_audit),
        generated_answer_points=tuple(generated_answer_points),
        rejected_answer_points=tuple(rejected_answer_points),
        support_validation_reason_codes=tuple(support_validation_reason_codes),
        final_answer_point_ids=tuple(final_answer_point_ids),
        unresolved_requirement_ids=tuple(unresolved_requirement_ids),
    )


def _generation_system_prompt(context: str) -> str:
    return _SYSTEM_PROMPT_BASE + _SELECTED_CONTEXT_LABEL + context


def _unsupported_assertion_audit(
    grounded: GroundedAnswer | None,
    candidates: Sequence[EvidenceCandidate],
) -> tuple[dict[str, object], ...]:
    """Record answer points asserting identifiers their evidence never contains.

    This is observation only.  It does not drop points, change the status or
    alter citations — enforcement needs a semantic (not token-overlap) judgement,
    because the current gate cannot tell a faithful paraphrase from an invented
    qualifier: "保持充足的汽蚀余量" scores 0.50 against "确保始终有足够的有效汽蚀余量"
    while "(DNS标准结构)" scores 0.90 against evidence that never mentions DNS.

    The operator measures real-world frequency here first; only then is it safe
    to decide whether a paid semantic check per answer is worth its latency.
    """

    if grounded is None or not candidates:
        return ()
    # Judge against the whole selected evidence pool, not one citation at a time:
    # an answer legitimately synthesises several chunks, so a term present in any
    # selected chunk is supported (e.g. "SUMMIT 手册规定…" where the cited page-14
    # snippet lacks the brand name but another selected page-14 chunk carries it).
    pooled = "\n".join(candidate.text for candidate in candidates)
    audit: list[dict[str, object]] = []
    for point in grounded.answer_points:
        unverified = _unverified_identifiers(point.content, pooled)
        if unverified:
            audit.append(
                {
                    "point_id": point.point_id,
                    "unverified_identifiers": sorted(unverified)[:10],
                    "evidence_ids": list(point.evidence_ids),
                }
            )
    return tuple(audit)


_COMPARISON_QUESTION_RE = re.compile(
    r"对比|比较|区别|差异|不同|对照|优缺点|相比|\bvs\.?\b|\bversus\b|\bcompare\b|\bdifference\b|\bdiffer\b",
    re.IGNORECASE,
)


def _is_comparison_question(question: str) -> bool:
    """判断用户问题是否为多型号或多方案对比类问题。"""
    return bool(_COMPARISON_QUESTION_RE.search(question or ""))


def _structured_citation_system_prompt(
    registry: SourceRegistry,
    requirements: RequirementRegistry,
    *,
    catalog_mode: bool = False,
    comparison_mode: bool = False,
) -> str:
    """Build the exact child-only provider context for structured citations."""

    sources = "\n\n".join(
        "\n".join(
            (
                f"Source {entry.source_id}",
                f"document_name={entry.evidence.document_name}",
                f"child_chunk_id={entry.evidence.chunk_id}",
                f"generation_id={entry.evidence.generation_id}",
                f"content={entry.evidence.text}",
            )
        )
        for entry in registry.entries
    )
    unresolved = ", ".join(
        f"{entry.requirement_id}:{entry.label}" for entry in requirements.entries
    ) or "(none)"
    return (
        _SYSTEM_PROMPT_BASE
        + "请只输出合法JSON，不要输出Markdown代码块或其他文字。\n"
        + (
            "只能使用下列 Source ID；不要输出数据库 Chunk ID。每条 answer_point 至少绑定 1 个真实 Source ID（按产品线/类别归纳时可绑定该类对应的多个不同 Source ID）。\n"
            if catalog_mode
            else "只能使用下列 Source ID；不要输出数据库 Chunk ID。每个 answer_point 必须有 1 到 2 个不同 source_ids。\n"
        )
        + "Source 足够时不要添加第二个；没有直接证据的答案点不要输出。\n"
        # The strict "no direct evidence -> no point" rule alone made the model
        # return zero answer points whenever the evidence was fragmented (parts
        # tables, troubleshooting rows), even though those rows did answer the
        # question.  Measured on the packing-seal question: 4 of 5 identical
        # calls returned an empty answer_points list, while the same evidence
        # answered normally without the JSON contract.  State the positive
        # obligation explicitly so partial evidence is used instead of skipped.
        + "只要 Source 直接回答了所问的事实，就必须输出答案点，即使证据只覆盖问题的一部分。\n"
        + "证据来自规格参数表、配置清单、故障排查表或零散条目时，也要据此准确归纳作答，不要因为格式零散而拒绝。\n"
        + "Source 与问题完全无关，或只有主题相关而没有回答所问事实时，输出空的 answer_points 并标记 insufficient_evidence。\n"
        + "参数与规格结论要明确注明适用产品型号或文档、精确数值、原单位及原文明确绑定的前提条件（如满配、典型负载、可选配置或不同供电平面）。"
        + "若表格或原文未标明单位，必须逐字保留原始数值写法，严禁自行补写或换算未出现的单位。"
        + "若原文仅写泛称或规格形态（如仅写“支持8GPU模组”而未列具体芯片型号），必须逐字保留原文表述，严禁外推或补写未出现的具体型号。"
        + "同一段或同一表格中不同条目、工况和型号的参数各自归属原句，不得混用或移作其他型号/参数的适用条件。"
        + "当原文分别说明上限和基准规格时，拆成两条独立结论。"
        + "题目中预设的数值、型号或能力可能有误，只写文档核实的值或事实与指标，不重复或附和未证实的猜测。"
        + "不要把章节里相邻的标准、选配或限定条件附加到没有该限定的参数句。"
        + "涉及多款超聚变产品对比或多份文档时，按产品型号或文档分别回答，不混用规格条件。缺少某项依据时，只填写未解决项，不把检索缺失说成产品不支持或文档未规定；"
        + "只有当某项 Requirement 完全缺少证据或仍有子问题未被现有 Source 直接回答时才列入 unresolved_requirement_ids，已被现有 Source 完整回答的 Requirement 不要列入。\n"
        + "若有答案点且有未解决项，使用 partial_answer；没有答案点时使用 insufficient_evidence。\n"
        + (
            "当前为跨文档产品盘点/列举类问题：请根据多份 Source 中实际出现的产品名称、型号与定位，按类别或型号逐项归纳作答，并明确说明基于当前知识库已收录文档整理；每条答案点绑定对应的全部相关 Source ID，不要因为单条 Source 未汇总全部产品而拒答。"
            "若问题询问'有几个/有几款/有多少种'，不得因原文未给出公司官方总数而输出空 answer_points 或拒答；必须明确说明'根据当前知识库已收录文档，共涉及以下几款产品或方案'，并逐项列出具体产品型号与说明、绑定对应 Source ID。\n"
            if catalog_mode
            else ""
        )
        + (
            "当前为多型号/多方案对比类问题：请在输出 JSON 中同时补充可选字段 comparison_table，以便前端渲染直观的对比表格：\n"
            "\"comparison_table\":{\"columns\":[\"对比维度\",\"对象A\",\"对象B\"],\"rows\":[{\"dimension\":\"维度名称\",\"cells\":[{\"text\":\"对象A精确参数或定位\",\"source_ids\":[\"S1\"]},{\"text\":\"对象B精确参数或定位\",\"source_ids\":[\"S2\"]}]}]}\n"
            "对比表强制规则：(1) 第 1 列为对比维度名称，其余各列分别对应一个待对比产品/方案；"
            "(2) 每个单元格只写对应产品在 Source 中核实的事实与原单位，并严格绑定该产品的 source_ids，严禁跨型号混用参数；"
            "(3) 若某产品在 Source 中未提及该维度，对应单元格必须写 \"—\" 且 source_ids 设为 []；"
            "(4) answer_points 仍需保留 1-2 条核心对比摘要（同样绑定 source_ids），避免逐行重复表格内容。\n"
            if comparison_mode and not catalog_mode
            else ""
        )
        + "输出格式：{\"status\":\"success|partial_answer|insufficient_evidence\",\"answer_points\":[{\"text\":\"...\",\"source_ids\":[\"S1\"]}],\"unresolved_requirement_ids\":[\"R1\"]}\n"
        + f"当前 Requirement IDs：{unresolved}\n\n"
        + "以下是可直接公开引用的 Child Sources：\n"
        + sources
    )


def _phase10b3i_trace_flags(settings: Settings) -> tuple[tuple[str, object], ...]:
    return feature_flag_retrieval_config(
        settings.phase10b3i_feature_flags,
        settings.phase10b3i_config_sha256,
        include_metadata=True,
    )


class LightRAGService:
    def __init__(
        self,
        settings: Settings,
        *,
        backend: LightRAGBackend | None = None,
        chunk_registry: ChunkRegistry | None = None,
        reranker_provider: RerankProvider | None = None,
    ) -> None:
        self.settings = settings
        self._backend: LightRAGBackend | None = backend
        self._chunk_registry = chunk_registry
        self._manual_retriever: ManualRetriever | None = None
        self._scope_filter: ManualRetriever | None = None
        self._sparse_index: BM25Index | None = None
        self._procedure_graph: ProcedureGraph | None = None
        provider_name = "custom"
        effective_reranker = reranker_provider
        if effective_reranker is None and self.settings.reranker_enabled and self.settings.api_key:
            effective_reranker = build_dashscope_rerank_provider(
                api_key=self.settings.api_key,
                model=self.settings.reranker_model,
                endpoint=self.settings.reranker_endpoint,
                timeout_seconds=self.settings.reranker_timeout_seconds,
            )
            provider_name = f"dashscope-{self.settings.reranker_model}"
        self._reranker = RerankerRuntime(
            provider=effective_reranker,
            timeout_seconds=self.settings.reranker_timeout_seconds,
            provider_name=provider_name,
        )
        self._initialized = False
        self._backend_started = False

    def bind_chunk_registry(self, registry: ChunkRegistry) -> None:
        """Bind the verified generation snapshot before runtime initialization."""
        if self._initialized:
            raise RuntimeError("cannot replace a chunk registry on an initialized runtime")
        self._chunk_registry = registry

    async def initialize(self) -> None:
        check_storage_compatibility(
            self.settings.working_dir,
            self.settings.embedding_model,
            self.settings.embedding_dim,
        )
        if self._backend is None:
            self._backend = build_official_backend(self.settings)
        self._backend_started = True
        await self._backend.initialize_storages()
        if self._chunk_registry is not None and self.settings.structured_citation_output_enabled:
            self._manual_retriever = ManualRetriever(self._chunk_registry)
        if self._chunk_registry is not None:
            self._scope_filter = self._manual_retriever or ManualRetriever(self._chunk_registry)
        if self.settings.sparse_retrieval_enabled:
            if self._chunk_registry is None or not self.settings.qdrant_generation:
                raise RuntimeError("Sparse retrieval requires a generation chunk registry")
            artifact = generation_artifact_evidence(
                self.settings.working_dir,
                expected_generation_id=self.settings.qdrant_generation,
            )
            lexical_payload = (
                generation_retrieval_dir(self.settings.working_dir) / "lexical_index.json"
            ).read_bytes()
            lexical = load_lexical_index(lexical_payload)
            if lexical.child_manifest_hash != artifact.manifest.child_manifest_hash:
                raise RuntimeError("Sparse lexical index does not match generation snapshot")
            if self.settings.bm25_doc_prefix_enabled:
                all_recs = self._chunk_registry.all_records()
                prefixes = extract_document_bm25_prefixes(all_recs)
                self._sparse_index = BM25Index.from_records(
                    [
                        {
                            "chunk_id": str(rec["chunk_id"]),
                            "content": (
                                f"{prefixes.get(str(rec.get('document_name') or ''), '')}\n"
                                f"{rec.get('content') or ''}"
                            ).strip(),
                        }
                        for rec in all_recs
                    ]
                )
            else:
                self._sparse_index = BM25Index.from_artifact(lexical)
        if self.settings.procedure_retrieval_enabled and self._chunk_registry is not None:
            self._procedure_graph = build_procedure_graph(self._chunk_registry.all_records())
        write_storage_metadata(
            self.settings.working_dir,
            self.settings.embedding_model,
            self.settings.embedding_dim,
        )
        self._initialized = True

    async def close(self) -> None:
        if self._initialized or self._backend_started:
            backend = self._backend
            self._initialized = False
            self._backend_started = False
            if backend is not None:
                await backend.finalize_storages()

    def _dedup_rerank_pool(
        self,
        raw_rows: Sequence[Mapping[str, Any]],
        *,
        limit: int,
        round_robin_by_doc: bool = False,
    ) -> list[dict[str, Any]]:
        normalized_rows: list[dict[str, Any]] = []
        seen: set[str] = set()
        for row in raw_rows:
            cid = str(row.get("child_chunk_id") or row.get("chunk_id") or "").strip()
            if not cid or cid in seen:
                continue
            seen.add(cid)
            content = str(row.get("content") or "")
            if not content and self._chunk_registry is not None:
                rec = self._chunk_registry.record_for_chunk(cid)
                if rec:
                    content = str(rec.get("content") or "")
            if not content:
                continue
            normalized_rows.append({**dict(row), "child_chunk_id": cid, "content": content})
        if not round_robin_by_doc:
            return normalized_rows[:limit]
        buckets: dict[str, list[dict[str, Any]]] = {}
        for item in normalized_rows:
            doc_key = str(
                item.get("document_id") or item.get("document_name") or item.get("file_path") or "_default"
            )
            buckets.setdefault(doc_key, []).append(item)
        pool: list[dict[str, Any]] = []
        indices = {k: 0 for k in buckets}
        doc_keys = list(buckets)
        while len(pool) < limit:
            progressed = False
            for doc_key in doc_keys:
                idx = indices[doc_key]
                bucket = buckets[doc_key]
                if idx < len(bucket):
                    pool.append(bucket[idx])
                    indices[doc_key] = idx + 1
                    progressed = True
                    if len(pool) >= limit:
                        break
            if not progressed:
                break
        return pool

    def _should_retry_recovery_rerank(
        self,
        semantic_question: str,
        pool: Sequence[Mapping[str, Any]],
        *,
        scoped: Any = None,
    ) -> bool:
        effective_q = semantic_question
        if scoped is not None and self._manual_retriever is not None:
            effective_q = self._manual_retriever.strip_scope_aliases(semantic_question) or semantic_question
        q_tokens = _tokens(effective_q)
        if not q_tokens:
            return False
        for row in pool:
            content = str(row.get("content") or "")
            cits = collect_citations({"data": {"references": [], "chunks": [dict(row)]}})
            if cits:
                raw_dr = row.get("dense_rank")
                dense_rank = (
                    int(raw_dr)
                    if isinstance(raw_dr, int) and not isinstance(raw_dr, bool) and raw_dr > 0
                    else None
                )
                cand = EvidenceCandidate(citation=cits[0], text=content, rank=0, dense_rank=dense_rank)
                if candidate_supports_recovery(effective_q, cand):
                    return True
        return False

    async def _conditional_rerank(
        self,
        *,
        semantic_question: str,
        retrieval_query: str,
        options: QueryOptions,
        evidence: dict[str, Any],
        scoped: Any,
        decision: Any,
        fused: Sequence[Any],
    ) -> tuple[Any, Any, dict[str, Any], Any, str]:
        def _scoped_dense_rows(rows: list[Mapping[str, Any]], scope_obj: Any) -> list[Mapping[str, Any]]:
            if scope_obj is None:
                return rows
            excluded_ids = set(getattr(scope_obj, "excluded_doc_ids", ()) or ())
            excluded_names = set(getattr(scope_obj, "excluded_doc_names", ()) or ())
            scoped_names = set(getattr(scope_obj, "names", ()) or ())
            if not scoped_names:
                return []
            scoped_doc_ids = {
                str(cand.get("document_id") or "").strip()
                for cand in (getattr(scope_obj, "candidates", ()) or ())
                if isinstance(cand, Mapping) and str(cand.get("document_id") or "").strip()
            }
            filtered: list[Mapping[str, Any]] = []
            for row in rows:
                doc_id = str(row.get("document_id") or "").strip()
                doc_name = str(row.get("document_name") or "").strip()
                if not doc_name:
                    cits = collect_citations({"data": {"references": [], "chunks": [dict(row)]}})
                    if cits:
                        doc_name = cits[0].source_file
                if (doc_id and doc_id in excluded_ids) or (doc_name and doc_name in excluded_names):
                    continue
                if doc_id and doc_id in scoped_doc_ids:
                    filtered.append(row)
                    continue
                if doc_name in scoped_names:
                    filtered.append(row)
            return filtered

        rerank_result = None
        if scoped is not None and self._manual_retriever is not None and scoped.overview_kind is not None:
            return scoped, decision, evidence, None, f"skipped_{scoped.overview_kind}"
        if (
            self._manual_retriever is not None
            and scoped is not None
            and scoped.overview_kind is None
            and decision.allowed
        ):
            if len(scoped.names) >= 2:
                trigger_reason = "scoped_multi_manual"
            elif "、" in retrieval_query or "、" in semantic_question:
                trigger_reason = "scoped_multi_subtopic"
            elif len(scoped.candidates) >= 4 and len(decision.selected) < 2:
                trigger_reason = "scoped_sparse_selection"
            else:
                return scoped, decision, evidence, None, "skipped_simple_scoped"
            dense_chunks = _scoped_dense_rows(
                [
                    row
                    for row in (evidence.get("data", {}).get("chunks") or [])
                    if isinstance(row, Mapping)
                ],
                scoped,
            )
            if len(scoped.names) >= 2:
                scoped_pool = self._dedup_rerank_pool(
                    scoped.candidates, limit=16, round_robin_by_doc=True
                )
                seen_pool_ids = {item["child_chunk_id"] for item in scoped_pool}
                if len(scoped_pool) < 16:
                    extra = self._dedup_rerank_pool(
                        [row for row in dense_chunks if str(row.get("child_chunk_id") or row.get("chunk_id") or "") not in seen_pool_ids],
                        limit=16 - len(scoped_pool),
                    )
                    scoped_pool.extend(extra)
                rerank_pool = scoped_pool
            else:
                rerank_pool = self._dedup_rerank_pool([*scoped.candidates, *dense_chunks], limit=16)
            if not rerank_pool:
                return scoped, decision, evidence, None, "skipped_empty_pool"
            rerank_result = await self._reranker.rerank(
                retrieval_query, rerank_pool, limit=len(rerank_pool)
            )
            if rerank_result.fallback_reason is not None:
                return scoped, decision, evidence, rerank_result, f"{trigger_reason}_fallback"
            scoped_scores = {
                str(item["child_chunk_id"]): float(item["rerank_score"])
                for item in rerank_result.candidates
                if "rerank_score" in item
            }
            if scoped_scores:
                scoped = self._manual_retriever.search(
                    retrieval_query,
                    evidence,
                    rerank_scores=scoped_scores,
                    semantic_question=semantic_question,
                )
                decision = scoped.decision
            return scoped, decision, evidence, rerank_result, trigger_reason

        if not decision.allowed:
            excluded_ids, excluded_names = (
                self._scope_filter.excluded_documents(semantic_question)
                if self._scope_filter is not None
                else (frozenset(), frozenset())
            )
            raw_dense = [
                row
                for row in (evidence.get("data", {}).get("chunks") or [])
                if isinstance(row, Mapping)
            ]
            if excluded_ids or excluded_names:
                filtered_payload = ManualRetriever.filter_excluded_payload(
                    excluded_ids, excluded_names, {"data": {"chunks": raw_dense}}
                )
                raw_dense = filtered_payload.get("data", {}).get("chunks") or []
            dense_chunks = _scoped_dense_rows(raw_dense, scoped) if scoped is not None else raw_dense
            raw_pool: list[Mapping[str, Any]] = []
            if scoped is not None:
                raw_pool.extend(scoped.candidates)
            raw_pool.extend(dense_chunks)
            if scoped is None and not raw_pool and fused and self._chunk_registry is not None:
                for cand in fused:
                    rec = self._chunk_registry.record_for_chunk(cand.child_chunk_id)
                    if rec is not None and not (
                        (str(rec.get("document_id") or "") in excluded_ids)
                        or (str(rec.get("document_name") or "") in excluded_names)
                    ):
                        raw_pool.append(rec)
            rerank_pool = self._dedup_rerank_pool(raw_pool, limit=max(options.top_k, 16))
            if not rerank_pool or not self._should_retry_recovery_rerank(
                semantic_question, rerank_pool, scoped=scoped
            ):
                return scoped, decision, evidence, None, "skipped_negative_recovery"
            rerank_result = await self._reranker.rerank(
                retrieval_query,
                rerank_pool,
                limit=min(options.top_k, len(rerank_pool)),
            )
            if rerank_result.fallback_reason is not None:
                return scoped, decision, evidence, rerank_result, "recovery_rerank_fallback"
            recovery_scores = {
                str(item["child_chunk_id"]): float(item["rerank_score"])
                for item in rerank_result.candidates
                if "rerank_score" in item
            }
            if recovery_scores:
                if scoped is not None and self._manual_retriever is not None:
                    scoped = self._manual_retriever.search(
                        retrieval_query,
                        evidence,
                        rerank_scores=recovery_scores,
                        semantic_question=semantic_question,
                    )
                    decision = scoped.decision
                else:
                    score_by_id = dict(recovery_scores)
                    scored_dense = [
                        (
                            {**dict(row), "rerank_score": score_by_id.get(cid)}
                            if cid in score_by_id
                            else dict(row)
                        )
                        for row in dense_chunks
                        for cid in [str(row.get("child_chunk_id") or row.get("chunk_id") or "")]
                    ]
                    evidence = {
                        **evidence,
                        "data": {**(evidence.get("data") or {}), "chunks": scored_dense},
                    }
                    decision = select_evidence(
                        semantic_question,
                        evidence,
                        diversify=self.settings.evidence_selection_diversity_enabled,
                    )
            return scoped, decision, evidence, rerank_result, "recovery_rerank"
        return scoped, decision, evidence, None, "skipped_unscoped_admitted"

    async def ingest(self, chunks: Sequence[DocumentChunk]) -> str:
        if not self._initialized:
            raise RuntimeError("LightRAG 尚未初始化")
        if not chunks:
            raise ValueError("没有可导入的文档块")
        by_source: dict[str, list[DocumentChunk]] = {}
        for chunk in chunks:
            by_source.setdefault(chunk.source_file, []).append(chunk)
        last_track_id = ""
        for source_file, source_chunks in by_source.items():
            rendered_chunks: list[str] = []
            for chunk in source_chunks:
                section = chunk.section_title or "未识别章节"
                citation = Citation(chunk.source_file, chunk.page_number, chunk.chunk_id)
                rendered_chunks.append(
                    f"{encode_chunk_header(citation)}\n"
                    f"[来源：{chunk.source_file}，第{chunk.page_number}页，章节：{section}]\n"
                    f"{chunk.text}"
                )
            identity = hashlib.sha256(
                "\n".join(chunk.chunk_id for chunk in source_chunks).encode("utf-8")
            ).hexdigest()[:20]
            last_track_id = await self._backend.ainsert(
                input=[_CHUNK_BOUNDARY.join(rendered_chunks)],
                ids=[f"manual-{identity}"],
                file_paths=[source_file],
                split_by_character=_CHUNK_BOUNDARY,
                split_by_character_only=True,
            )
            statuses = await self._backend.get_track_status(last_track_id)
            if not statuses or not all(
                s == "processed" or doc_id.startswith("dup-") for doc_id, s in statuses.items()
            ):
                raise RuntimeError(
                    f"手册 {source_file} 导入失败，LightRAG 状态: {statuses or 'missing'}"
                )
        return last_track_id

    async def query(
        self,
        question: str,
        *,
        retrieval_query: str | None = None,
        mode: QueryMode = "mix",
        top_k: int = 12,
        chunk_top_k: int = 20,
        enable_thinking: bool | None = None,
        on_delta: Callable[[str], None] | None = None,
        on_thinking: Callable[[str], None] | None = None,
        query_intent: str | None = None,
        rewrite_target_products: Sequence[str] = (),
        retrieve_only: bool = False,
    ) -> QueryResult:
        if not self._initialized:
            raise RuntimeError("LightRAG 尚未初始化")
        if mode not in SUPPORTED_QUERY_MODES:
            raise ValueError(f"不支持的查询模式: {mode}")
        normalization_started = time.perf_counter()
        normalization = (
            normalize_query(question)
            if self.settings.query_normalization_enabled
            else NormalizationResult(
                original_query=question,
                normalized_query=question.strip(),
                detected_model=None,
                detected_component=None,
                detected_parameter=None,
                added_aliases=(),
            )
        )
        normalized_question = normalization.normalized_query
        raw_retrieval = (retrieval_query or "").strip() or question.strip()
        scope_docs = self._scope_filter.document_names if self._scope_filter is not None else ()
        if raw_retrieval != question.strip() and not search_query_preserves_constraints(
            question, raw_retrieval, document_names=scope_docs
        ):
            raw_retrieval = question.strip()
        if raw_retrieval == question.strip():
            normalized_retrieval_question = normalized_question
        else:
            retrieval_norm = (
                normalize_query(raw_retrieval)
                if self.settings.query_normalization_enabled
                else NormalizationResult(
                    original_query=raw_retrieval,
                    normalized_query=raw_retrieval,
                    detected_model=None,
                    detected_component=None,
                    detected_parameter=None,
                    added_aliases=(),
                )
            )
            normalized_retrieval_question = retrieval_norm.normalized_query or normalized_question
        normalization_ms = (time.perf_counter() - normalization_started) * 1000
        if not normalized_question:
            raise ValueError("问题不能为空")
        options = QueryOptions(mode=mode, top_k=top_k, chunk_top_k=chunk_top_k)
        retrieval_started = time.perf_counter()
        rerank_result = None
        rerank_scores: dict[str, tuple[int, float]] = {}
        fused: tuple[FusedCandidate, ...] = ()
        rerank_trigger_reason: str | None = "off"
        catalog_scoped = (
            self._manual_retriever.search_catalog(
                normalized_question,
                query_intent=query_intent,
                target_products=rewrite_target_products,
                retrieval_query=normalized_retrieval_question,
            )
            if self._manual_retriever is not None
            and query_intent in ("catalog_overview", "catalog_topic")
            else None
        )
        if catalog_scoped is not None:
            evidence = {"data": {"chunks": list(catalog_scoped.candidates), "references": []}}
            scoped = catalog_scoped
            decision = catalog_scoped.decision
            rerank_trigger_reason = f"skipped_{catalog_scoped.overview_kind}"
        else:
            if self._sparse_index is None:
                evidence = await self._backend.aquery_data(normalized_retrieval_question, options)
                if self._chunk_registry is not None:
                    evidence = self._chunk_registry.hydrate_lightrag_evidence(evidence)
            else:
                async def dense_retriever(_query: str) -> list[dict[str, Any]]:
                    dense_payload = await self._backend.aquery_data(normalized_retrieval_question, options)
                    if self._chunk_registry is not None:
                        dense_payload = self._chunk_registry.hydrate_lightrag_evidence(dense_payload)
                    return _dense_candidates_for_rrf(dense_payload, self._chunk_registry)

                toc_penalty_fn = None
                if self.settings.toc_penalty_enabled and self._chunk_registry is not None:
                    registry_ref = self._chunk_registry

                    def toc_penalty_fn(chunk_id: str) -> bool:
                        rec = registry_ref.record_for_chunk(chunk_id)
                        return is_toc_chunk(rec) if rec is not None else False

                fusion_top_k = max(options.chunk_top_k, self.settings.sparse_top_k)
                fused = await HybridRetriever(
                    dense_retriever=dense_retriever,
                    sparse_index=self._sparse_index,
                    rrf_k=self.settings.rrf_k,
                    toc_penalty_fn=toc_penalty_fn,
                ).retrieve(
                    normalized_retrieval_question,
                    top_k=fusion_top_k,
                )
                fused_by_id = {candidate.child_chunk_id: candidate for candidate in fused}
                content_overrides: dict[str, str] = {}
                page_overrides: dict[str, tuple[str, int]] = {}
                expanded_rows_by_id: dict[str, dict[str, Any]] = {}
                if self._procedure_graph is not None and self._chunk_registry is not None and fused:
                    records_map = {
                        str(rec["chunk_id"]): rec for rec in self._chunk_registry.all_records()
                    }
                    exp_rows, content_overrides = expand_with_procedures(
                        [
                            {
                                "child_chunk_id": candidate.child_chunk_id,
                                "rank": candidate.rrf_rank,
                                "rrf_score": candidate.rrf_score,
                            }
                            for candidate in fused
                        ],
                        records_map,
                        self._procedure_graph,
                        limit=fusion_top_k,
                        max_linked_pages=self.settings.procedure_max_linked_pages,
                        replace_anchor=True,
                    )
                    expanded_fused: list[FusedCandidate] = []
                    for row in exp_rows:
                        cid = str(row["child_chunk_id"])
                        src_cid = str(row.get("source_chunk_id") or cid)
                        row_page = row.get("page_start")
                        if row_page is not None and (cid != src_cid or "source_chunk_id" in row):
                            page_overrides[cid] = (src_cid, int(row_page))
                        orig = fused_by_id.get(cid)
                        expanded_fused.append(
                            FusedCandidate(
                                child_chunk_id=cid,
                                rrf_score=(
                                    orig.rrf_score
                                    if orig is not None
                                    else float(row.get("base_score") or 0.0)
                                ),
                                rrf_rank=int(row["rank"]),
                                contributions=orig.contributions if orig is not None else (),
                            )
                        )
                        expanded_rows_by_id[cid] = row
                    fused = tuple(expanded_fused)
                    fused_by_id = {candidate.child_chunk_id: candidate for candidate in fused}

                if (
                    self.settings.reranker_enabled
                    and self.settings.reranker_mode == "always"
                    and fused
                ):
                    always_excl_ids, always_excl_names = (
                        self._scope_filter.excluded_documents(normalized_question)
                        if self._scope_filter is not None
                        else (frozenset(), frozenset())
                    )
                    rerank_candidates = []
                    for candidate in fused:
                        src_cid = page_overrides.get(
                            candidate.child_chunk_id, (candidate.child_chunk_id, 0)
                        )[0]
                        record = (
                            self._chunk_registry.record_for_chunk(src_cid)
                            if self._chunk_registry
                            else None
                        )
                        if record is not None and (
                            str(record.get("document_id") or "") in always_excl_ids
                            or str(record.get("document_name") or "") in always_excl_names
                        ):
                            continue
                        rerank_candidates.append(
                            {
                                "child_chunk_id": candidate.child_chunk_id,
                                "content": content_overrides.get(candidate.child_chunk_id)
                                or str((record or {}).get("content") or ""),
                                "rrf_score": candidate.rrf_score,
                            }
                        )
                    rerank_limit = (
                        max(options.top_k, len(rerank_candidates))
                        if self._procedure_graph is not None
                        else options.top_k
                    )
                    rerank_result = await self._reranker.rerank(
                        normalized_retrieval_question, rerank_candidates, limit=rerank_limit
                    )
                    rerank_trigger_reason = (
                        f"always_fallback:{rerank_result.fallback_reason}"
                        if rerank_result.fallback_reason
                        else "always"
                    )
                    ordered_ids = [
                        str(item["child_chunk_id"])
                        for item in rerank_result.candidates
                        if str(item.get("child_chunk_id") or "") in fused_by_id
                    ]
                    rerank_scores = {
                        str(item["child_chunk_id"]): (rank, float(item["rerank_score"]))
                        for rank, item in enumerate(rerank_result.candidates, 1)
                        if "rerank_score" in item
                    }
                    if rerank_result.fallback_reason is None and ordered_ids:
                        if self._procedure_graph is not None:
                            post_input: list[dict[str, Any]] = []
                            for rank_idx, cid in enumerate(ordered_ids, 1):
                                src_cid = page_overrides.get(cid, (cid, 0))[0]
                                base_row = dict(
                                    expanded_rows_by_id.get(cid)
                                    or {
                                        "child_chunk_id": cid,
                                        "source_chunk_id": src_cid,
                                        "page_start": (
                                            self._chunk_registry.record_for_chunk(src_cid) or {}
                                        ).get("page_start"),
                                        "procedure_id": None,
                                    }
                                )
                                base_row["rank"] = rank_idx
                                if cid in rerank_scores:
                                    base_row["rerank_score"] = rerank_scores[cid][1]
                                post_input.append(base_row)
                            completed_rows, post_overrides = complete_linked_after_rerank(
                                post_input,
                                self._procedure_graph,
                                limit=fusion_top_k,
                                max_linked_pages=self.settings.procedure_max_linked_pages,
                            )
                            content_overrides.update(post_overrides)
                            for row in completed_rows:
                                cid = str(row["child_chunk_id"])
                                src_cid = str(row.get("source_chunk_id") or cid)
                                row_page = row.get("page_start")
                                if row_page is not None and (cid != src_cid or "source_chunk_id" in row):
                                    page_overrides[cid] = (src_cid, int(row_page))
                            fused = tuple(
                                FusedCandidate(
                                    child_chunk_id=str(row["child_chunk_id"]),
                                    rrf_score=(
                                        fused_by_id[str(row["child_chunk_id"])].rrf_score
                                        if str(row["child_chunk_id"]) in fused_by_id
                                        else float(row.get("base_score") or 0.0)
                                    ),
                                    rrf_rank=int(row["rank"]),
                                    contributions=(
                                        fused_by_id[str(row["child_chunk_id"])].contributions
                                        if str(row["child_chunk_id"]) in fused_by_id
                                        else ()
                                    ),
                                )
                                for row in completed_rows
                            )
                        else:
                            fused = tuple(fused_by_id[cid] for cid in ordered_ids)
                evidence = _fused_evidence_payload(
                    fused,
                    self._chunk_registry,
                    rerank_scores=rerank_scores,
                    content_overrides=content_overrides,
                    page_overrides=page_overrides,
                )
            if self._scope_filter is not None:
                evidence = self._scope_filter.filter_excluded_evidence(
                    normalized_question, evidence
                )
            rerank_flat_scores = (
                {cid: score for cid, (_rk, score) in rerank_scores.items()}
                if rerank_scores
                else None
            )
            scoped = (
                self._manual_retriever.search(
                    normalized_retrieval_question,
                    evidence,
                    rerank_scores=rerank_flat_scores,
                    semantic_question=normalized_question,
                )
                if self._manual_retriever
                else None
            )
            if scoped is not None:
                decision = scoped.decision
            else:
                decision = select_evidence(
                    normalized_question,
                    evidence,
                    diversify=self.settings.evidence_selection_diversity_enabled,
                )
            if (
                self.settings.reranker_enabled
                and self.settings.reranker_mode == "conditional"
            ):
                scoped, decision, evidence, rerank_result, rerank_trigger_reason = await self._conditional_rerank(
                    semantic_question=normalized_question,
                    retrieval_query=normalized_retrieval_question,
                    options=options,
                    evidence=evidence,
                    scoped=scoped,
                    decision=decision,
                    fused=fused,
                )
        retrieval_ms = (time.perf_counter() - retrieval_started) * 1000
        rerank_applied_flag = bool(
            rerank_result and rerank_result.enabled and rerank_result.fallback_reason is None
        )
        rerank_trace_kwargs = {
            "retrieval_query": normalized_retrieval_question,
            "rerank_enabled": bool(rerank_result and rerank_result.enabled),
            "rerank_applied": rerank_applied_flag,
            "rerank_ms": (rerank_result.latency_ms if rerank_result else 0.0),
            "rerank_trace_candidates": (
                rerank_result.trace_candidates if rerank_applied_flag and rerank_result else ()
            ),
            "rerank_mode": self.settings.reranker_mode,
            "rerank_trigger_reason": rerank_trigger_reason,
            "serving_policy_fingerprint": serving_policy_fingerprint(self.settings),
            "rerank_provider": (rerank_result.provider if rerank_result else None),
            "rerank_latency_ms": (rerank_result.latency_ms if rerank_result else 0.0),
            "rerank_candidate_count": (rerank_result.candidate_count if rerank_result else 0),
            "rerank_final_count": (rerank_result.final_count if rerank_result else 0),
            "rerank_fallback_reason": (rerank_result.fallback_reason if rerank_result else None),
        }
        retrieved = _extract_retrieved(evidence)
        if scoped:
            present = {item["chunk_id"] for item in retrieved}
            for item in _extract_retrieved({"data": {"chunks": list(scoped.candidates)}}):
                if item["chunk_id"] not in present:
                    item["rank"] = len(retrieved) + 1
                    retrieved.append(item)
                    present.add(item["chunk_id"])
        retrieval_chunk_ids = tuple(item["chunk_id"] for item in retrieved)
        retrieval_meta = tuple(
            (item["file"], item["page"], item["chunk_id"]) for item in retrieved
        )
        selection_started = time.perf_counter()
        if scoped is None and not decision.allowed and self.settings.answer_grounding_enabled:
            partial_decision = select_partial_evidence(normalized_question, evidence)
            if partial_decision.allowed:
                decision = partial_decision
        evidence_selection_ms = (time.perf_counter() - selection_started) * 1000
        completed_context: tuple[ContextRecord, ...] = ()
        completion_candidates: list[dict[str, object]] = []
        completed_evidence: list[dict[str, object]] = []
        accepted_completion: list[dict[str, object]] = []
        coverage_requirements: tuple[str, ...] = ()
        coverage_before: tuple[str, ...] = ()
        coverage_after: tuple[str, ...] = ()
        completion_drop_reasons: list[str] = []
        completion_triggered = False
        supplemental_result = None
        supplemental_raw: list[dict[str, Any]] = []
        supplemental_grounding: tuple[EvidenceCandidate, ...] = ()
        if decision.allowed and self.settings.evidence_completion_enabled:
            registry = (
                self._chunk_registry.context_records(
                    knowledge_base_id=str(self.settings.qdrant_kb_id or ""),
                    generation_id=str(self.settings.qdrant_generation or ""),
                )
                if self._chunk_registry is not None
                else {}
            )
            selected_context_records = []
            for item in decision.selected:
                resolved_cid = (
                    item.citation.chunk_id
                    if item.citation.chunk_id in registry
                    else item.citation.chunk_id.split("#p", 1)[0]
                )
                if resolved_cid in registry:
                    selected_context_records.append(registry[resolved_cid])
            plan = plan_conditional_completion(
                classify_question_type(normalized_question),
                selected_context_records,
                registry,
                is_negative=any(term in normalized_question for term in ("不存在", "没有", "无此", "是否存在")),
                max_completion=self.settings.evidence_completion_max,
            )
            coverage_requirements = plan.coverage_requirements
            coverage_before = plan.before
            coverage_after = plan.after
            completion_triggered = bool(plan.accepted)
            completed_context = tuple(item.record for item in plan.accepted)
            completion_drop_reasons.extend(item.reason for item in plan.rejected)
            for item in completed_context:
                source_type = next((candidate.relation for candidate in plan.accepted if candidate.chunk_id == item.chunk_id), "adjacent")
                source_type = "parent_context" if source_type == "parent" else "adjacent"
                relation = next(("previous" if record.previous_chunk_id == item.chunk_id else "next" for record in selected_context_records if record.previous_chunk_id == item.chunk_id or record.next_chunk_id == item.chunk_id), None)
                row = {
                    "chunk_id": item.chunk_id,
                    "document_id": item.document_id,
                    "document_name": item.document_name,
                    "page_number": item.page_start,
                    "generation_id": item.generation_id,
                    "source_type": source_type,
                    "context_role": "context_only",
                    "completion_reason": next((candidate.reason for candidate in plan.accepted if candidate.chunk_id == item.chunk_id), "coverage_gap"),
                    "adjacent_relation": relation,
                    "used_for_answer": True,
                    "cited_in_answer": False,
                }
                completed_evidence.append(row)
                accepted_completion.append(row)
            completion_candidates = [
                {"chunk_id": item.chunk_id, "relation": item.relation, "reason": item.reason}
                for item in plan.candidates
            ]
            # One bounded second retrieval is allowed only after the
            # deterministic parent/adjacent plan leaves a gap.  Its results
            # are kept separate from initial ranking and metrics.
            pre_supplemental = run_supplemental_retrieval(
                normalized_question,
                knowledge_base_id=str(self.settings.qdrant_kb_id or ""),
                generation_id=str(self.settings.qdrant_generation or ""),
                selected=[{"chunk_id": item.citation.chunk_id} for item in decision.selected],
                coverage_before=coverage_before,
                coverage_after_context=coverage_after,
                question_type=classify_question_type(normalized_question),
                status="partial_answer",
                is_negative=any(term in normalized_question for term in ("不存在", "没有", "无此", "是否存在")),
                # Planning call: the actual bounded retrieval is performed
                # below with the exact SupplementalQuery.question.  Keeping
                # this side-effect-free avoids changing initial ranking.
                retrieve=lambda _query: (),
            ) if self.settings.supplemental_retrieval_enabled else None
            if pre_supplemental is not None and pre_supplemental.triggered and pre_supplemental.supplemental_query is not None:
                supplemental_query = pre_supplemental.supplemental_query
                supplemental_payload = await self._backend.aquery_data(
                    supplemental_query.question,
                    QueryOptions(mode=options.mode, top_k=supplemental_query.top_k, chunk_top_k=supplemental_query.top_k),
                )
                if self._chunk_registry is not None:
                    supplemental_payload = self._chunk_registry.hydrate_lightrag_evidence(
                        supplemental_payload
                    )
                if self._scope_filter is not None:
                    supplemental_payload = self._scope_filter.filter_excluded_evidence(
                        normalized_question, supplemental_payload
                    )
                supplemental_raw = _extract_retrieved(supplemental_payload)
                supplemental_raw = [
                    {
                        **item,
                        "knowledge_base_id": str(self.settings.qdrant_kb_id or ""),
                        "generation_id": str(self.settings.qdrant_generation or ""),
                        "document_id": item.get("document_id"),
                    }
                    for item in supplemental_raw
                ]
                supplemental_result = run_supplemental_retrieval(
                    supplemental_query.question,
                    knowledge_base_id=str(self.settings.qdrant_kb_id or ""),
                    generation_id=str(self.settings.qdrant_generation or ""),
                    selected=[{"chunk_id": item.citation.chunk_id} for item in decision.selected],
                    coverage_before=coverage_before,
                    coverage_after_context=coverage_after,
                    question_type=classify_question_type(normalized_question),
                    status="partial_answer",
                    is_negative=any(term in normalized_question for term in ("不存在", "没有", "无此", "是否存在")),
                    retrieve=lambda _query: supplemental_raw,
                )
                supplemental_grounding = tuple(
                    EvidenceCandidate(Citation(item["file"], item["page"], item["chunk_id"]), item["content"], len(decision.selected) + len(completed_context) + index)
                    for index, item in enumerate(supplemental_result.accepted, 1)
                )
                supplemental_evidence = [
                    {
                        "chunk_id": item.citation.chunk_id,
                        "document_name": item.citation.source_file,
                        "page_number": item.citation.page_number,
                        "generation_id": str(self.settings.qdrant_generation or ""),
                        "source_type": "supplemental",
                        "context_role": "supporting",
                        "completion_reason": "coverage_gap",
                        "used_for_answer": True,
                        "cited_in_answer": False,
                    }
                    for item in supplemental_grounding
                ]
                completed_evidence.extend(supplemental_evidence)
        is_catalog = bool(
            scoped is not None and scoped.overview_kind in ("catalog_overview", "catalog_topic")
        )
        is_comparison = (not is_catalog) and _is_comparison_question(normalized_question)
        scope_requirements = (
            ()
            if is_catalog
            else (tuple(f"{name} 的相关要求" for name in scoped.names) if scoped else ())
        )
        if not decision.allowed:
            audit = (
                build_non_generation_audit(
                    generation_invoked=False,
                    output_status="insufficient_evidence",
                    failure_categories=("evidence_gate_refusal",),
                )
                if self.settings.grounding_audit_enabled
                else None
            )
            trace = _build_retrieval_trace(
                original_query=question,
                normalized_query=normalized_question,
                options=options,
                retrieved=retrieved,
                selected=(),
                cited=(),
                normalization_ms=normalization_ms,
                retrieval_ms=retrieval_ms,
                evidence_selection_ms=evidence_selection_ms,
                feature_flags=_phase10b3i_trace_flags(self.settings),
                normalization=normalization,
                grounding_audit=audit,
                completion_candidates=completion_candidates,
                completed_evidence=completed_evidence,
                provider_contexts=(),
                completion_applied=bool(completed_context),
                coverage_requirements=coverage_requirements,
                coverage_before=coverage_before,
                coverage_after=coverage_after,
                completion_triggered=completion_triggered,
                accepted_completion=accepted_completion,
                completion_drop_reasons=completion_drop_reasons,
                **rerank_trace_kwargs,
            )
            return QueryResult(
                INSUFFICIENT_EVIDENCE_MESSAGE,
                (),
                mode,
                retrieval_chunk_ids,
                retrieval_meta,
                trace,
                answer_status="insufficient_evidence",
                unresolved_requirements=scope_requirements,
            )
        completion_candidates_for_grounding = tuple(
            EvidenceCandidate(
                Citation(item.document_name, item.page_start, item.chunk_id),
                item.text,
                len(decision.selected) + index,
            )
            for index, item in enumerate(completed_context, 1)
        )
        grounding_candidates = tuple(decision.selected) + completion_candidates_for_grounding + supplemental_grounding
        if retrieve_only:
            dify_records: list[dict[str, Any]] = []
            seen_cids: set[str] = set()
            for idx, item in enumerate(grounding_candidates, 1):
                cid = str(item.citation.chunk_id or "")
                if cid and cid in seen_cids:
                    continue
                if cid:
                    seen_cids.add(cid)
                raw_score = rerank_scores.get(cid, (idx, None))[1] if rerank_scores else None
                if raw_score is not None:
                    score = min(1.0, max(0.01, round(float(raw_score), 4)))
                else:
                    score = round(max(0.50, 0.96 - 0.05 * (idx - 1)), 4)
                dify_records.append(
                    {
                        "title": f"{item.citation.source_file}（第 {item.citation.page_number} 页）",
                        "content": f"[来源：{item.citation.source_file}，第 {item.citation.page_number} 页]\n{item.text}",
                        "score": score,
                        "metadata": {
                            "document_name": item.citation.source_file,
                            "page": int(item.citation.page_number),
                            "chunk_id": cid,
                            "retrieval_mode": mode,
                        },
                    }
                )
            trace = _build_retrieval_trace(
                original_query=question,
                normalized_query=normalized_question,
                options=options,
                retrieved=retrieved,
                selected=decision.selected,
                cited=(),
                normalization_ms=normalization_ms,
                retrieval_ms=retrieval_ms,
                evidence_selection_ms=evidence_selection_ms,
                feature_flags=_phase10b3i_trace_flags(self.settings),
                normalization=normalization,
                completion_candidates=completion_candidates,
                completed_evidence=completed_evidence,
                provider_contexts=(),
                completion_applied=bool(completed_context),
                **rerank_trace_kwargs,
            )
            return QueryResult(
                "",
                tuple(item.citation for item in grounding_candidates),
                mode,
                retrieval_chunk_ids,
                retrieval_meta,
                trace,
                "success",
                retrieved_records=tuple(dify_records),
            )
        context = _selected_context(decision.selected)
        if completed_context:
            context += "\n\n" + "\n\n".join(
                f"[补充上下文：{item.document_name} 第{item.page_start}页]\n{item.text}"
                for item in completed_context
            )
        if supplemental_grounding:
            context += "\n\n" + "\n\n".join(
                f"[补充检索证据：{item.citation.source_file} 第{item.citation.page_number}页]\n{item.text}"
                for item in supplemental_grounding
            )
        # Freeze the exact provider boundary inputs for the admin-only lineage
        # trace.  These are derived from the same context sent below; no
        # additional retrieval or model call is performed.
        provider_evidence_ids = tuple(f"E{index}" for index in range(1, len(grounding_candidates) + 1))
        provider_primary_evidence_ids = tuple(f"E{index}" for index in range(1, len(decision.selected) + 1))
        provider_completed_evidence_ids = tuple(
            f"E{len(decision.selected) + index}" for index in range(1, len(completed_context) + 1)
        )
        provider_supplemental_evidence_ids = tuple(
            f"E{len(decision.selected) + len(completed_context) + index}"
            for index in range(1, len(supplemental_grounding) + 1)
        )
        provider_context_order = tuple(item.citation.chunk_id for item in grounding_candidates)
        provider_context_sha256 = hashlib.sha256(context.encode("utf-8")).hexdigest()
        provider_context_token_estimate = max(1, len(context) // 4) if context else 0
        selected_coverage = tuple(coverage_after)
        structured_enabled = self.settings.structured_citation_output_enabled
        source_registry = SourceRegistry.from_evidence(
            tuple(
                EvidenceRef(
                    evidence_id=f"E{index}",
                    chunk_id=item.citation.chunk_id,
                    generation_id=str(self.settings.qdrant_generation or ""),
                    document_name=item.citation.source_file,
                    citation_id=f"cite_{index}",
                    context_role="primary",
                    text=item.text,
                    is_child=True,
                )
                for index, item in enumerate(decision.selected, 1)
            )
        )
        requirement_registry = RequirementRegistry.from_requirements(scope_requirements + coverage_requirements)
        # Only pass the callback when streaming was requested: third-party
        # backends implement the protocol without it.
        effective_thinking = (
            self.settings.llm_enable_thinking if enable_thinking is None else enable_thinking
        )
        thinking_pieces: list[str] = []
        thinking_started_at: float | None = None
        thinking_ended_at: float | None = None

        def _capture_thinking(text: str) -> None:
            nonlocal thinking_started_at
            if not text:
                return
            if thinking_started_at is None:
                thinking_started_at = time.perf_counter()
            thinking_pieces.append(text)
            if on_thinking is not None:
                on_thinking(text)

        def _forward_delta(text: str) -> None:
            nonlocal thinking_ended_at
            if thinking_started_at is not None and thinking_ended_at is None:
                thinking_ended_at = time.perf_counter()
            if on_delta is not None:
                on_delta(text)

        generate_kwargs: dict[str, Any] = {}
        if on_delta is not None:
            generate_kwargs["on_delta"] = _forward_delta
        if on_thinking is not None or (on_delta is not None and effective_thinking is True):
            sig = inspect.signature(self._backend.generate)
            accepts_varkw = any(
                param.kind is inspect.Parameter.VAR_KEYWORD
                for param in sig.parameters.values()
            )
            if accepts_varkw or "on_thinking" in sig.parameters:
                generate_kwargs["on_thinking"] = _capture_thinking
        if enable_thinking is not None:
            generate_kwargs["enable_thinking"] = enable_thinking
        structured_decision: StructuredCitationDecision | None = None
        structured_forced_status: Literal["insufficient_evidence"] | None = None
        rendered_comparison_table: RenderedComparisonTable | None = None
        backend_generate_call_count = 1
        if structured_enabled:
            system_prompt = _structured_citation_system_prompt(
                source_registry,
                requirement_registry,
                catalog_mode=is_catalog,
                comparison_mode=is_comparison,
            )
            answer = (
                await self._backend.generate(
                    normalized_question,
                    context,
                    system_prompt,
                    response_format={"type": "json_object"},
                    **generate_kwargs,
                )
            ).strip()
            structured_decision = validate_structured_citation_output(
                answer,
                source_registry,
                requirement_registry,
                str(self.settings.qdrant_generation or ""),
                scoped_question=normalized_question if (scoped and not is_catalog) else "",
                max_source_ids_per_point=max(4, len(source_registry.entries)) if is_catalog else 2,
            )
        else:
            system_prompt = _generation_system_prompt(context)
            if self.settings.answer_grounding_enabled:
                system_prompt += (
                    "答案可靠性要求：将每个可验证答案点绑定到证据中的具体内容；"
                    "未覆盖内容必须明确说明，不得补充常识或推断。\n"
                )
            answer = (
                await self._backend.generate(
                    normalized_question, context, system_prompt, **generate_kwargs
                )
            ).strip()
        thinking_content = "".join(thinking_pieces).strip() or None
        thinking_ms = (
            max(0, round(((thinking_ended_at or time.perf_counter()) - thinking_started_at) * 1000))
            if thinking_content is not None and thinking_started_at is not None
            else None
        )
        if not answer:
            audit = (
                build_non_generation_audit(
                    answer="",
                    generation_invoked=True,
                    output_status="insufficient_evidence",
                    failure_categories=("generation_empty",),
                )
                if self.settings.grounding_audit_enabled
                else None
            )
            trace = _build_retrieval_trace(
                original_query=question,
                normalized_query=normalized_question,
                options=options,
                retrieved=retrieved,
                selected=decision.selected,
                cited=(),
                normalization_ms=normalization_ms,
                retrieval_ms=retrieval_ms,
                evidence_selection_ms=evidence_selection_ms,
                feature_flags=_phase10b3i_trace_flags(self.settings),
                normalization=normalization,
                grounding_audit=audit,
                completion_candidates=completion_candidates,
                completed_evidence=completed_evidence,
                provider_contexts=(context,) if context else (),
                completion_applied=bool(completed_context),
                **rerank_trace_kwargs,
            )
            return QueryResult(
                INSUFFICIENT_EVIDENCE_MESSAGE,
                (),
                mode,
                retrieval_chunk_ids,
                retrieval_meta,
                trace,
                thinking_content=thinking_content,
                thinking_ms=thinking_ms,
            )
        citations = tuple(item.citation for item in decision.selected)
        if structured_decision is not None and structured_decision.valid:
            citations_by_chunk = {
                item.citation.chunk_id: item.citation for item in decision.selected
            }
            public_numbers = render_public_citation_numbers(
                structured_decision.answer_points
            )
            rendered_points: list[AnswerPoint] = []
            rendered_citations: list[Citation] = []
            for index, (point, numbers) in enumerate(
                zip(structured_decision.answer_points, public_numbers, strict=True), 1
            ):
                evidence_ids = tuple(
                    source_registry.resolve(source_id).evidence_id
                    for source_id in point.source_ids
                    if source_registry.resolve(source_id) is not None
                )
                for source_id in point.source_ids:
                    source = source_registry.resolve(source_id)
                    if source is None:
                        continue
                    citation = citations_by_chunk[source.chunk_id]
                    if citation not in rendered_citations:
                        rendered_citations.append(citation)
                rendered_points.append(
                    AnswerPoint(
                        point_id=f"P{index}",
                        content=(
                            point.text
                            + ""
                            .join(f"[{number}]" for number in numbers)
                        ),
                        evidence_ids=evidence_ids,
                        support_status="supported",
                    )
                )
            if not rendered_points or structured_decision.status == "insufficient_evidence":
                answer = INSUFFICIENT_EVIDENCE_MESSAGE
                citations = ()
                grounded = GroundedAnswer(
                    answer=answer,
                    citations=(),
                    answer_points=(),
                    status="insufficient_evidence",
                )
            else:
                answer = "\n".join(point.content for point in rendered_points)
                # Keep every selected, generation-local evidence item bound to the
                # grounded answer.  Provider source IDs are advisory and may omit
                # a context item even when it was used to produce the answer;
                # dropping it here creates a false citation miss across generations.
                citations = tuple(item.citation for item in grounding_candidates)
                grounded = GroundedAnswer(
                    answer=answer,
                    citations=citations,
                    answer_points=tuple(rendered_points),
                    status=structured_decision.status,
                )
                if structured_decision.comparison_table is not None:
                    rendered_comparison_table = RenderedComparisonTable(
                        columns=structured_decision.comparison_table.columns,
                        rows=tuple(
                            RenderedComparisonRow(
                                dimension=row.dimension,
                                cells=tuple(
                                    RenderedComparisonCell(
                                        text=cell.text,
                                        evidence_ids=tuple(
                                            resolved.evidence_id
                                            for sid in cell.source_ids
                                            if (resolved := source_registry.resolve(sid)) is not None
                                        ),
                                    )
                                    for cell in row.cells
                                ),
                            )
                            for row in structured_decision.comparison_table.rows
                        ),
                    )
        elif (
            structured_decision is not None
            and structured_decision.fallback_mode == "fallback_to_j0_postprocessing"
        ):
            answer = "\n".join(
                point.text for point in structured_decision.answer_points
                if condition_links_supported(point.text, tuple(item.text for item in grounding_candidates))
            )
            if not answer.strip():
                answer = INSUFFICIENT_EVIDENCE_MESSAGE
                citations = ()
                grounded = None
                structured_forced_status = "insufficient_evidence"
            else:
                grounded = (
                    build_answer_plan(
                        answer,
                        grounding_candidates,
                        citations
                        + tuple(
                            item.citation for item in completion_candidates_for_grounding
                        ),
                    )
                    if self.settings.answer_grounding_enabled
                    else None
                )
        elif structured_decision is not None:
            answer = INSUFFICIENT_EVIDENCE_MESSAGE
            citations = ()
            grounded = None
            structured_forced_status = "insufficient_evidence"
        else:
            grounded = (
                build_answer_plan(
                    answer,
                    grounding_candidates,
                    citations
                    + tuple(
                        item.citation for item in completion_candidates_for_grounding
                    ),
                )
                if self.settings.answer_grounding_enabled
                else None
            )
        support_reason_codes: list[str] = []
        if structured_decision and structured_decision.rejected_conditions:
            support_reason_codes.append("unsupported_parameter_condition")
        generated_point_ids: list[str] = []
        rejected_point_ids: list[str] = []
        recovery = evaluate_post_retrieval_recovery(
            question_type=classify_question_type(normalized_question),
            selected=[
                {"chunk_id": item.citation.chunk_id, "generation_id": str(self.settings.qdrant_generation or ""),
                 "document_name": item.citation.source_file, "page_number": item.citation.page_number,
                 "text": item.text}
                for item in grounding_candidates
            ],
            available_candidates=[
                {"chunk_id": item["chunk_id"], "generation_id": str(self.settings.qdrant_generation or ""),
                 "document_name": item["file"], "page_number": item["page"], "text": item.get("content", "")}
                for item in retrieved
            ],
            coverage_requirements=coverage_requirements,
            provider_evidence_ids=provider_evidence_ids,
            generated_answer_point_ids=tuple(point.point_id for point in (grounded.answer_points if grounded else ())),
            grounding_removed_point_ids=tuple(rejected_point_ids),
            generation_status=grounded.status if grounded else "success",
        )
        if (
            grounded is not None
            and self.settings.support_validator_v2_enabled
            and not (structured_decision is not None and structured_decision.valid)
        ):
            evidence_registry = {
                f"E{index}": EvidenceRef(
                    evidence_id=f"E{index}",
                    chunk_id=item.citation.chunk_id,
                    generation_id=str(self.settings.qdrant_generation or ""),
                    document_name=item.citation.source_file,
                    citation_id=f"cite_{index}",
                    context_role="primary",
                    text=item.text,
                    is_child=True,
                )
                for index, item in enumerate(grounding_candidates, 1)
            }
            structured_points = tuple(
                StructuredAnswerPoint(point.point_id, point.content, point.evidence_ids)
                for point in grounded.answer_points
            )
            validation = validate_answer_points(
                structured_points,
                evidence_registry,
                generation_id=str(self.settings.qdrant_generation or ""),
                safety_question=classify_question_type(normalized_question) == "safety",
            )
            generated_point_ids = [point.point_id for point in grounded.answer_points]
            rejected_point_ids = list(validation.invalid_point_ids)
            for result in validation.point_results:
                if result.reason:
                    support_reason_codes.extend(result.reason.split(";"))
            if validation.points:
                retained_ids = {point.point_id for point in validation.points}
                retained_answer_points = tuple(
                    replace(point, support_status="supported")
                    for point in grounded.answer_points
                    if point.point_id in retained_ids
                )
                retained_evidence = {
                    evidence_id
                    for point in validation.points
                    for evidence_id in point.evidence_ids
                }
                retained_citations = tuple(
                    citation
                    for index, citation in enumerate(grounded.citations, 1)
                    if f"E{index}" in retained_evidence
                )
                grounded = replace(
                    grounded,
                    answer="\n".join(point.content for point in retained_answer_points),
                    citations=retained_citations,
                    answer_points=retained_answer_points,
                    status=validation.status,
                    failure_categories=tuple(dict.fromkeys((*grounded.failure_categories, *support_reason_codes))),
                )
            elif grounded.answer_points:
                grounded = replace(
                    grounded,
                    answer=INSUFFICIENT_EVIDENCE_MESSAGE,
                    citations=(),
                    answer_points=(),
                    status="insufficient_evidence",
                    failure_categories=tuple(dict.fromkeys((*grounded.failure_categories, "support_validation_rejected_all"))),
                )
        trace = _build_retrieval_trace(
            original_query=question,
            normalized_query=normalized_question,
            options=options,
            retrieved=retrieved,
            selected=grounding_candidates,
            cited=grounded.citations if grounded else citations,
            normalization_ms=normalization_ms,
            retrieval_ms=retrieval_ms,
            evidence_selection_ms=evidence_selection_ms,
            feature_flags=_phase10b3i_trace_flags(self.settings),
            normalization=normalization,
            answer_plan=grounded.answer_points if grounded else (),
            grounding_audit=(grounded.grounding_audit if grounded and self.settings.grounding_audit_enabled else None),
            completion_candidates=completion_candidates,
            completed_evidence=completed_evidence,
            completion_applied=bool(completed_context),
            coverage_requirements=coverage_requirements,
            coverage_before=coverage_before,
            coverage_after=coverage_after,
            completion_triggered=completion_triggered,
            accepted_completion=accepted_completion,
            completion_context_order=tuple(item.chunk_id for item in completed_context),
            completion_sent_to_provider=bool(completed_context),
            completion_bound_answer_points=tuple(
                point.point_id for point in (grounded.answer_points if grounded else ())
                if any(evidence_id.startswith("E") and int(evidence_id[1:]) > len(decision.selected) for evidence_id in point.evidence_ids)
            ),
            completion_bound_claims=tuple(
                point.point_id for point in (grounded.answer_points if grounded else ())
                if any(evidence_id.startswith("E") and int(evidence_id[1:]) > len(decision.selected) for evidence_id in point.evidence_ids)
            ),
            completion_drop_reasons=completion_drop_reasons,
            coverage_requirement_ids=coverage_requirements,
            unsupported_assertion_audit=_unsupported_assertion_audit(
                grounded, grounding_candidates
            ),
            coverage_funnel_stage=("supplemental" if supplemental_result and supplemental_result.triggered else ("completion" if completed_context else "initial")),
            supplemental_retrieval_triggered=bool(supplemental_result and supplemental_result.triggered),
            supplemental_query_text=(supplemental_result.supplemental_query.question if supplemental_result and supplemental_result.supplemental_query else None),
            supplemental_query_sha256=(hash_supplemental_query(supplemental_result.supplemental_query.question) if supplemental_result and supplemental_result.supplemental_query else None),
            supplemental_query_different_from_normalized=bool(
                supplemental_result
                and supplemental_result.supplemental_query
                and supplemental_result.supplemental_query.question != normalized_question
            ),
            supplemental_candidates=(tuple({"chunk_id": item.get("chunk_id"), "rank": item.get("rank"), "document_id": item.get("document_id"), "generation_id": item.get("generation_id")} for item in supplemental_result.retrieved) if supplemental_result else ()),
            supplemental_accepted=(tuple({"chunk_id": item.get("chunk_id"), "rank": item.get("rank"), "document_id": item.get("document_id"), "generation_id": item.get("generation_id")} for item in supplemental_result.accepted) if supplemental_result else ()),
            supplemental_rejected=(tuple({"chunk_id": item.get("chunk_id"), "rank": item.get("rank"), "document_id": item.get("document_id"), "generation_id": item.get("generation_id")} for item in supplemental_result.rejected) if supplemental_result else ()),
            provider_evidence_ids=provider_evidence_ids,
            provider_primary_evidence_ids=provider_primary_evidence_ids,
            provider_completed_evidence_ids=provider_completed_evidence_ids,
            provider_supplemental_evidence_ids=provider_supplemental_evidence_ids,
            provider_context_order=provider_context_order,
            provider_contexts=(context,) if context else (),
            provider_context_sha256=provider_context_sha256,
            provider_evidence_count=len(grounding_candidates),
            provider_context_token_estimate=provider_context_token_estimate,
            backend_second_query_called=bool(supplemental_result and supplemental_result.triggered),
            structured_citation_flag=structured_enabled,
            json_mode_enabled=structured_enabled,
            source_registry_count=len(source_registry.entries),
            source_registry_sha256=source_registry.sha256 if structured_enabled else None,
            requirement_registry_count=len(requirement_registry.entries),
            requirement_registry_sha256=(
                requirement_registry.sha256 if structured_enabled else None
            ),
            provider_raw_response_sha256=(
                structured_decision.raw_response_sha256
                if structured_decision is not None
                else None
            ),
            parsed_structured_output_sha256=(
                structured_decision.parsed_output_sha256
                if structured_decision is not None
                else None
            ),
            structured_output_valid=(
                structured_decision.valid if structured_decision is not None else False
            ),
            structured_citation_fallback=bool(
                structured_decision and structured_decision.fallback_mode
            ),
            structured_citation_fallback_mode=(
                structured_decision.fallback_mode
                if structured_decision is not None
                else None
            ),
            structured_citation_fallback_reason=(
                structured_decision.fallback_reason
                if structured_decision is not None
                else None
            ),
            backend_generate_call_count=backend_generate_call_count,
            **rerank_trace_kwargs,
            coverage_after_parent_adjacent=coverage_after,
            selected_coverage=selected_coverage,
            generated_coverage=tuple(point.point_id for point in (grounded.answer_points if grounded else ())),
            grounding_retained_coverage=selected_coverage if grounded and grounded.answer_points else (),
            grounding_answer_point_identity=tuple(point.point_id for point in (grounded.answer_points if grounded else ())),
            grounding_retained_answer_points=tuple(point.point_id for point in (grounded.answer_points if grounded else ())),
            grounding_removed_answer_points=tuple(rejected_point_ids),
            grounding_false_negative_diagnostics=(recovery.to_dict(),),
            generated_answer_points=tuple(generated_point_ids),
            rejected_answer_points=tuple(rejected_point_ids),
            support_validation_reason_codes=tuple(dict.fromkeys(support_reason_codes)),
            final_answer_point_ids=tuple(point.point_id for point in (grounded.answer_points if grounded else ())),
            unresolved_requirement_ids=(
                structured_decision.unresolved_requirement_ids
                if structured_decision is not None
                else tuple(item for item in coverage_requirements if item not in coverage_after)
            ),
        )
        final_citations = grounded.citations if grounded else citations
        evidence_ids_by_citation = {
            item.citation: f"E{index}"
            for index, item in enumerate(grounding_candidates, 1)
        }
        unresolved = {entry.label for entry in requirement_registry.entries
                      if entry.requirement_id in trace.unresolved_requirement_ids}
        covered = {evidence_id for point in grounded.answer_points if point.support_status == "supported"
                   for evidence_id in point.evidence_ids} if grounded else set()
        if rendered_comparison_table is not None:
            covered.update(
                evidence_id
                for row in rendered_comparison_table.rows
                for cell in row.cells
                for evidence_id in cell.evidence_ids
            )
        answered_manuals: set[str] = set()
        scope_name_by_label: dict[str, str] = {}
        if scoped and not is_catalog:
            answered_manuals = {
                citation.source_file
                for citation, evidence_id in evidence_ids_by_citation.items()
                if evidence_id in covered
            }
            scope_name_by_label = dict(zip(scope_requirements, scoped.names, strict=True))
            unresolved.update(
                label
                for name, label in zip(scoped.names, scope_requirements, strict=True)
                if name not in answered_manuals
            )
        final_status = grounded.status if grounded else (structured_forced_status or "success")
        if unresolved and final_status == "success":
            final_status = "partial_answer"
        display_unresolved: list[str] = []
        for entry in requirement_registry.entries:
            if entry.label not in unresolved:
                continue
            scoped_name = scope_name_by_label.get(entry.label)
            if scoped_name and scoped_name in answered_manuals:
                display_unresolved.append(f"{scoped_name} 中涉及的部分子问题")
            else:
                display_unresolved.append(entry.label)
        return QueryResult(
            grounded.answer if grounded else answer,
            final_citations,
            mode,
            retrieval_chunk_ids,
            retrieval_meta,
            trace,
            final_status,
            grounded.answer_points if grounded else (),
            grounded.failure_categories if grounded else (),
            citation_evidence_ids=tuple(evidence_ids_by_citation.get(item, "") for item in final_citations),
            unresolved_requirements=tuple(display_unresolved),
            thinking_content=thinking_content,
            thinking_ms=thinking_ms,
            comparison_table=rendered_comparison_table,
        )
