"""FastAPI application with KB lifecycle + legacy query compatibility."""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
import re
import secrets
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from typing import Annotated, Any, Literal, Protocol
from uuid import uuid4

from fastapi import BackgroundTasks, Depends, FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field, StringConstraints
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import Response

from industrial_rag.auth import (
    AuthenticatedActor,
    authenticate_bearer,
    derive_admin_session_secret,
    local_development_actor,
    require_admin_actor,
    verify_admin_session_token,
)
from industrial_rag.citation_formatter import (
    Citation,
    is_provenance_only_fragment,
    strip_provenance_metadata,
)
from industrial_rag.citation_selection import select_runtime_citations
from industrial_rag.claim_citation_pruning import prune_claim_citations
from industrial_rag.config import (
    DEFAULT_FEEDBACK_RATE_LIMIT_PER_MINUTE,
    DEFAULT_PUBLIC_RATE_LIMIT_PER_MINUTE,
    DEFAULT_VOICE_MAX_AUDIO_BYTES,
    DEFAULT_VOICE_RATE_LIMIT_PER_MINUTE,
    Settings,
)
from industrial_rag.db.session import close_db, get_session, init_db
from industrial_rag.errors import AppError
from industrial_rag.lightrag_service import INSUFFICIENT_EVIDENCE_MESSAGE, QueryResult
from industrial_rag.operational_metrics import operational_metrics
from industrial_rag.rate_limit import (
    BUCKET_DEFAULT,
    BUCKET_FEEDBACK,
    BUCKET_VOICE,
    AnonymousRateLimiter,
)
from industrial_rag.routers import (
    admin_auth,
    admin_diagnostics,
    dify,
    documents,
    evaluation,
    feedback,
    generation_gc,
    generations,
    graph,
    knowledge_bases,
    tasks,
    update_jobs,
    voice,
)
from industrial_rag.runtime import LightRAGRuntime
from industrial_rag.services.answer_feedback_service import (
    ELIGIBLE_ANSWER_STATUSES,
    AnswerFeedbackService,
    extract_retrieved_chunk_summaries,
)

logger = logging.getLogger(__name__)


class VoiceUploadLimitMiddleware:
    """Bound the complete multipart body before Starlette parses it."""

    def __init__(self, app: Any, settings_for_request: Callable[[], Any]) -> None:
        self.app = app
        self.settings_for_request = settings_for_request

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope['type'] != 'http' or scope['method'] != 'POST' or scope['path'] != '/v1/voice/transcribe':
            await self.app(scope, receive, send)
            return
        settings = self.settings_for_request()
        limit = int(getattr(settings, 'voice_max_audio_bytes', DEFAULT_VOICE_MAX_AUDIO_BYTES)) + 65536
        messages = []
        size = 0
        while True:
            message = await receive()
            if message['type'] == 'http.disconnect':
                return
            size += len(message.get('body', b''))
            if size > limit:
                response = JSONResponse({'code': 'VOICE_AUDIO_TOO_LARGE', 'message': '录音请求过大。'}, status_code=413)
                await response(scope, receive, send)
                return
            messages.append(message)
            if not message.get('more_body', False):
                break
        async def replay() -> Any:
            if messages:
                return messages.pop(0)
            return await receive()
        await self.app(scope, replay, send)

QueryText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
HistoryContent = Annotated[str, StringConstraints(min_length=1, max_length=2000)]


class QueryRuntime(Protocol):
    """Runtime operations used by the HTTP adapter."""

    def query(
        self,
        question: str,
        *,
        mode: Literal["mix"],
        timeout: float,
    ) -> tuple[QueryResult, float]: ...

    def close(self) -> None: ...


class HistoryMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: HistoryContent


RetrievalMode = Literal["mix", "hybrid", "local", "global", "naive"]


class QueryRequest(BaseModel):
    query: QueryText
    history: list[HistoryMessage] = Field(default_factory=list, max_length=10)
    enable_thinking: bool | None = None
    retrieval_mode: RetrievalMode | None = None


class CitationResponse(BaseModel):
    citation_id: str
    document_name: str
    page: int
    chunk_id: str
    document_id: str | None = None
    generation_id: str | None = None
    evidence_id: str | None = None


class ClaimResponse(BaseModel):
    claim_id: str
    text: str
    citation_ids: list[str]
    evidence_ids: list[str] = []


class EvidenceResponse(BaseModel):
    evidence_id: str
    citation_id: str | None = None
    document_name: str
    document_id: str | None = None
    page: int
    chunk_id: str
    generation_id: str | None = None
    section_path: list[str] = []
    excerpt: str = Field(default="", max_length=600)
    source_type: str = "initial"
    context_role: str = "primary"
    supports_claim_ids: list[str] = []
    completion_reason: str | None = None
    relevance_label: str = "核心依据"


class SuggestedSourceResponse(BaseModel):
    document_name: str
    document_id: str | None = None
    page: int
    generation_id: str | None = None
    excerpt: str = Field(default="", max_length=240)


class QueryResponse(BaseModel):
    request_id: str
    trace_id: str = ""
    status: Literal["success", "partial_answer", "insufficient_evidence", "safety_blocked"]
    answer: str
    citations: list[CitationResponse]
    claims: list[ClaimResponse]
    latency_ms: int
    retrieved_chunk_ids: list[str] = []
    shadow_audit: dict[str, Any] | None = None
    generation_id: str | None = None
    partial_reason: str | None = None
    evidence: list[EvidenceResponse] = []
    thinking_content: str | None = None
    thinking_ms: int | None = None
    suggested_sources: list[SuggestedSourceResponse] = []


class PublicError(BaseModel):
    request_id: str
    trace_id: str
    code: str
    message: str
    retryable: bool


_ERRORS: dict[str, tuple[int, str, bool]] = {
    "INVALID_REQUEST": (422, "请求内容不合法，请检查后重试。", False),
    "UNAUTHORIZED": (401, "未提供有效的服务凭据。", False),
    "ADMIN_PERMISSION_REQUIRED": (403, "该操作需要管理员权限。", False),
    "RETRIEVAL_TRACE_NOT_FOUND": (404, "检索追踪记录不存在或已过期。", False),
    "FEEDBACK_NOT_FOUND": (404, "该请求没有可反馈的业务回答。", False),
    "INDEX_NOT_READY": (503, "知识库索引尚未就绪，请稍后重试。", True),
    "TIMEOUT": (504, "知识库查询超时，请稍后重试。", True),
    "UPSTREAM_UNAVAILABLE": (502, "知识库服务暂时不可用，请稍后重试。", True),
    "EMPTY_QUESTION": (422, "问题不能为空。", False),
    "KB_NOT_FOUND": (404, "知识库不存在。", False),
    "GENERATION_NOT_READY": (503, "知识库生成尚未就绪，请稍后重试。", True),
    "RETRIEVAL_FAILED": (502, "检索服务暂时不可用，请稍后重试。", True),
    "EMBEDDING_FAILED": (502, "向量服务暂时不可用，请稍后重试。", True),
    "ANSWER_MODEL_FAILED": (502, "答案模型暂时不可用，请稍后重试。", True),
    "QA_TIMEOUT": (504, "问答请求超时，请稍后重试。", True),
    "SAFETY_POLICY_BLOCKED": (403, "该请求涉及高风险操作或超出系统安全边界，系统仅提供信息检索与分析，请人工复核。", False),
    "QUERY_REWRITE_AMBIGUOUS": (422, "当前问题存在多个可能的指代对象，请明确设备或对象后重试。", False),
    "QUERY_REWRITE_FAILED": (422, "当前问题依赖会话上下文，但无法安全改写，请补充明确的设备或对象。", False),
    "CITATION_AUDIT_WARNING": (200, "引用审计发现警告，请人工复核。", False),
    "RATE_LIMITED": (429, "请求过于频繁，请稍后重试。", True),
    "ADMIN_PASSWORD_ALREADY_SET": (409, "管理员密码已设置，请直接登录。", False),
    "ADMIN_PASSWORD_NOT_CONFIGURED": (409, "尚未设置管理员密码，请先完成首次密码设置。", False),
    "ADMIN_PASSWORD_INVALID": (401, "管理员密码错误，请重新输入。", False),
    "ADMIN_PASSWORD_POLICY": (422, "密码长度需为 6-128 位非空字符，且两次输入必须一致。", False),
    "INTERNAL_ERROR": (500, "系统内部错误，请稍后重试。", False),
}


def _log_query_rewrite_diagnostic(
    *, request_id: str, trace_id: str, knowledge_base_id: str, details: Mapping[str, Any]
) -> None:
    """Record bounded rewrite diagnostics without persisting conversation text."""

    allowed = {
        "original_query",
        "history_available",
        "history_message_count",
        "history_used",
        "rewrite_required",
        "rewrite_status",
        "rewrite_reason",
        "rewritten_query",
        "rewrite_failure_reason",
        "failure_reason",
        "rewrite_version",
        "rewrite_search_query",
        "rewrite_intent",
        "rewrite_target_products",
    }
    diagnostic = {
        "request_id": request_id,
        "trace_id": trace_id,
        "knowledge_base_id": knowledge_base_id,
        **{key: details[key] for key in allowed if key in details},
    }
    logger.info("Query rewrite diagnostic", extra={"query_rewrite_diagnostic": diagnostic})


def _request_id() -> str:
    return uuid4().hex


def _trace_id() -> str:
    return uuid4().hex


def _request_id_for(request: Request) -> str:
    request_id = getattr(request.state, "request_id", None)
    if request_id is None:
        request_id = _request_id()
        request.state.request_id = request_id
    return request_id


def _trace_id_for(request: Request) -> str:
    trace_id = getattr(request.state, "trace_id", None)
    if trace_id is None:
        trace_id = request.headers.get("x-trace-id") or _trace_id()
        request.state.trace_id = trace_id
    return trace_id


def _error_response(
    code: str,
    *,
    request_id: str | None = None,
    trace_id: str | None = None,
    status_code: int | None = None,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    default_status_code, message, retryable = _ERRORS[code]
    body = PublicError(
        request_id=request_id or _request_id(),
        trace_id=trace_id or _trace_id(),
        code=code,
        message=message,
        retryable=retryable,
    )
    return JSONResponse(
        status_code=status_code if status_code is not None else default_status_code,
        content=body.model_dump(),
        headers=headers,
    )


def _citation_response(
    citation: Citation,
    index: int,
    *,
    generation_id: str | None = None,
    document_id: str | None = None,
    evidence_id: str | None = None,
) -> CitationResponse:
    return CitationResponse(
        citation_id=f"cite_{index}",
        document_name=citation.source_file,
        page=citation.page_number,
        chunk_id=citation.chunk_id,
        document_id=document_id,
        generation_id=generation_id,
        evidence_id=evidence_id,
    )


def _shadow_audit_record(
    *,
    request_id: str,
    kb_id: str | None,
    generation: str | None,
    result: QueryResult,
) -> dict[str, Any]:
    """Non-blocking citation audit record (never alters the answer)."""
    from industrial_rag.shadow_audit import CitationShadowAudit

    audit = CitationShadowAudit(
        request_id=request_id,
        question_id=None,
        kb_id=kb_id,
        generation=generation,
        citations=tuple(
            {
                "chunk_id": citation.chunk_id,
                "document_name": citation.source_file,
                "page": citation.page_number,
            }
            for citation in result.citations
        ),
        context_chunk_ids=tuple(result.retrieval_chunk_ids),
        retrieved_chunk_ids=tuple(result.retrieval_chunk_ids),
        context_registry=tuple(result.retrieval_meta),
    )
    return audit.record


def _log_result(*, request_id: str, status: str, latency_ms: int) -> None:
    logger.info(
        "API request completed",
        extra={
            "request_id": request_id,
            "status": status,
            "latency_ms": latency_ms,
        },
    )


def _snapshot_answer_status(status: str) -> str | None:
    if status in {"success", "partial_answer"}:
        return "answered"
    if status == "insufficient_evidence":
        return "insufficient_evidence"
    if status == "safety_blocked":
        return "refused"
    return None


def _queue_answer_snapshot(
    background_tasks: BackgroundTasks,
    *,
    request_id: str,
    trace_id: str | None,
    generation_id: str | None,
    knowledge_base_id: str | None,
    question: str,
    response: QueryResponse,
    retrieval_trace: Any = None,
    settings: Any = None,
) -> None:
    answer_status = _snapshot_answer_status(response.status)
    if answer_status not in ELIGIBLE_ANSWER_STATUSES:
        return
    background_tasks.add_task(
        AnswerFeedbackService.record_answer_best_effort,
        request_id=request_id,
        trace_id=trace_id,
        generation_id=generation_id,
        knowledge_base_id=knowledge_base_id,
        question=question,
        answer=response.answer,
        answer_status=answer_status,
        citations=[citation.model_dump(exclude_none=True) for citation in response.citations],
        retrieved_chunks=extract_retrieved_chunk_summaries(retrieval_trace),
        latency_ms=response.latency_ms,
        settings=settings,
    )


def _queue_refusal_snapshot(
    background_tasks: BackgroundTasks,
    *,
    request_id: str,
    trace_id: str | None,
    knowledge_base_id: str | None,
    question: str,
) -> None:
    background_tasks.add_task(
        AnswerFeedbackService.record_answer_best_effort,
        request_id=request_id,
        trace_id=trace_id,
        generation_id=None,
        knowledge_base_id=knowledge_base_id,
        question=question,
        answer=_ERRORS["SAFETY_POLICY_BLOCKED"][1],
        answer_status="refused",
        citations=[],
        retrieved_chunks=[],
    )


def _api_keys_from_environment() -> tuple[str | None, str | None]:
    return (
        (os.environ.get("SERVICE_API_KEY") or "").strip() or None,
        (os.environ.get("ADMIN_API_KEY") or "").strip() or None,
    )


def _evidence_index(evidence_ids: list[str]) -> dict[str, CitationResponse]:
    """Map deterministic E1/E2 answer evidence IDs to public citations."""
    return {
        f"E{index}": citation
        for index, citation in enumerate(evidence_ids, start=1)
    }


def _claims_for_result(
    result: QueryResult,
    citations: list[CitationResponse],
    *,
    allow_legacy_fallback: bool = True,
    expected_generation_id: str | None = None,
) -> list[ClaimResponse]:
    points = [point for point in result.answer_points if point.support_status == "supported"]
    if not points:
        citation_ids = (
            [citation.citation_id for citation in citations]
            if allow_legacy_fallback and not any(citation.evidence_id for citation in citations)
            else ([citations[0].citation_id] if citations else [])
        )
        if not allow_legacy_fallback:
            citation_ids = []
        return [
            ClaimResponse(
                claim_id="claim_1",
                text=result.answer,
                citation_ids=citation_ids,
                evidence_ids=(
                    [citation.evidence_id for citation in citations if citation.evidence_id]
                    if allow_legacy_fallback
                    else []
                ),
            )
        ]
    by_evidence = {citation.evidence_id: citation for citation in citations if citation.evidence_id}
    output: list[ClaimResponse] = []
    citation_rows = [citation.model_dump() for citation in citations]
    for point in points:
        claim = {
            "claim_id": point.point_id,
            "text": point.content,
            "citation_ids": [
                by_evidence[evidence_id].citation_id
                for evidence_id in point.evidence_ids
                if evidence_id in by_evidence
            ],
            "evidence_ids": [evidence_id for evidence_id in point.evidence_ids if evidence_id in by_evidence],
        }
        pruned = prune_claim_citations(
            claim,
            citation_rows,
            expected_generation_id=expected_generation_id,
        ).claim
        if not pruned.get("citation_ids"):
            pruned["evidence_ids"] = []
        output.append(ClaimResponse(**pruned))
    return output


def _claims_and_runtime_citations(
    result: QueryResult,
    citations: list[CitationResponse],
    *,
    allow_legacy_fallback: bool = False,
    expected_generation_id: str | None = None,
) -> tuple[list[ClaimResponse], list[CitationResponse]]:
    """Project top-level citations from final runtime claim evidence only."""

    claims = _claims_for_result(
        result,
        citations,
        allow_legacy_fallback=allow_legacy_fallback,
        expected_generation_id=expected_generation_id,
    )
    selection = select_runtime_citations(
        claims=[claim.model_dump() for claim in claims],
        response_evidence=[citation.model_dump(exclude_none=True) for citation in citations],
    )
    retained_ids = {str(item.get("citation_id")) for item in selection.citations}
    projected = [citation for citation in citations if citation.citation_id in retained_ids]
    return claims, projected


def _project_kb_answer(
    result: QueryResult,
    *,
    generation_id: str,
    citation_document_ids: Mapping[str, str],
    request_id: str,
    trace_id: str,
    latency_ms: int,
    audit: dict[str, Any] | None,
) -> QueryResponse:
    """Build public text and links from the same surviving evidence bindings."""
    base = {
        "request_id": request_id, "trace_id": trace_id, "latency_ms": latency_ms,
        "retrieved_chunk_ids": list(result.retrieval_chunk_ids), "shadow_audit": audit,
        "generation_id": generation_id,
        "thinking_content": result.thinking_content,
        "thinking_ms": result.thinking_ms,
    }
    if result.answer_status == "safety_blocked":
        return QueryResponse(**base, status="safety_blocked", answer=_ERRORS["SAFETY_POLICY_BLOCKED"][1],
                             claims=[], citations=[])

    bindings = result.citation_evidence_ids
    if bindings and len(bindings) != len(result.citations):
        raise ValueError("Citation evidence bindings have the wrong cardinality")
    raw = [
        _citation_response(citation, index, generation_id=generation_id,
                           document_id=citation_document_ids.get(citation.source_file),
                           evidence_id=bindings[index - 1] if bindings else f"E{index}")
        for index, citation in enumerate(result.citations, 1)
    ]
    # Public citations must be addressable in this knowledge base.
    raw = [item for item in raw if item.document_id]
    claims, citations = _claims_and_runtime_citations(
        result, raw, expected_generation_id=generation_id
    )
    claims = [claim for claim in claims if claim.citation_ids and claim.text.strip()]
    if (
        result.answer_status == "insufficient_evidence"
        or result.answer == INSUFFICIENT_EVIDENCE_MESSAGE
        or not claims
    ):
        explanation = INSUFFICIENT_EVIDENCE_MESSAGE
        if result.unresolved_requirements:
            explanation += "当前无法确认：" + "、".join(result.unresolved_requirements) + "。"
        suggested_sources = _suggested_sources_for_refusal(
            result,
            citation_document_ids=citation_document_ids,
            generation_id=generation_id,
            limit=3,
        )
        return QueryResponse(
            **base,
            status="insufficient_evidence",
            answer=explanation,
            claims=[],
            citations=[],
            suggested_sources=suggested_sources,
        )

    # 若存在已通过逐格证据校验的对比表，将表格单元格引用的 evidence_id 一并纳入 citations
    table = getattr(result, "comparison_table", None)
    if table is not None:
        raw_by_evidence = {item.evidence_id: item for item in raw if item.evidence_id}
        existing_cids = {item.citation_id for item in citations}
        table_ev_ids = [
            ev_id
            for row in table.rows
            for cell in row.cells
            for ev_id in cell.evidence_ids
        ]
        for ev_id in table_ev_ids:
            candidate = raw_by_evidence.get(ev_id)
            if candidate is not None and candidate.citation_id not in existing_cids:
                citations.append(candidate)
                existing_cids.add(candidate.citation_id)

    numbers = {citation.citation_id: index for index, citation in enumerate(citations, 1)}
    by_evidence_cid = {item.evidence_id: item.citation_id for item in citations if item.evidence_id}
    claims = [
        claim.model_copy(update={
            "text": re.sub(r"\[\d+\]", "", claim.text).strip()
            + "".join(f"[{numbers[key]}]" for key in claim.citation_ids if key in numbers),
            "evidence_ids": [item.evidence_id for item in citations
                             if item.citation_id in claim.citation_ids and item.evidence_id],
        })
        for claim in claims
    ]
    dropped = len(claims) < len(result.answer_points)
    status = "partial_answer" if dropped or result.answer_status == "partial_answer" else "success"
    partial_reason = None
    if status == "partial_answer":
        partial_reason = (
            "当前手册证据尚不足以确认：" + "、".join(result.unresolved_requirements) + "。"
            if result.unresolved_requirements
            else "当前手册证据仅支持以下结论，其余内容尚未核实。"
        )
    table_markdown = (
        _render_comparison_table_markdown(table, by_evidence_cid=by_evidence_cid, numbers=numbers)
        if table is not None
        else ""
    )
    claims_text = "\n".join(claim.text for claim in claims)
    answer_text = f"{table_markdown}\n\n{claims_text}".strip() if table_markdown else claims_text
    return QueryResponse(
        **base, status=status, answer=answer_text,
        claims=claims, citations=citations, partial_reason=partial_reason,
        evidence=_evidence_for_result(result, citations, generation_id=generation_id),
    )


def _public_excerpt(value: object, *, max_len: int = 600) -> str:
    """清洗内部溯源标签，仅返回可公开展示的原文摘录。"""
    lines: list[str] = []
    for raw_line in str(value or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("[来源") or line.startswith("[parent_chunk_id"):
            continue
        line = strip_provenance_metadata(line)
        if line and not is_provenance_only_fragment(line):
            lines.append(line)
    return " ".join(lines)[:max_len]


def _render_comparison_table_markdown(
    table: Any,
    *,
    by_evidence_cid: Mapping[str, str],
    numbers: Mapping[str, int],
) -> str:
    """将已校验的对比表确定性渲染为带 [n] 引用的 Markdown 表格。"""
    columns = [str(col).replace("|", "/").strip() for col in getattr(table, "columns", ())]
    rows = getattr(table, "rows", ())
    if len(columns) < 3 or not rows:
        return ""
    lines = [
        "| " + " | ".join(columns) + " |",
        "| " + " | ".join("---" for _ in columns) + " |",
    ]
    for row in rows:
        dim = re.sub(r"\s+", " ", str(getattr(row, "dimension", "")).replace("|", "/")).strip()
        rendered_cells: list[str] = [dim or "—"]
        for cell in getattr(row, "cells", ()):
            raw_text = re.sub(r"\[\d+\]", "", str(getattr(cell, "text", ""))).replace("|", "/")
            clean = re.sub(r"\s+", " ", raw_text).strip()
            cell_nums: list[int] = []
            for ev_id in getattr(cell, "evidence_ids", ()):
                cid = by_evidence_cid.get(ev_id)
                if cid and cid in numbers and numbers[cid] not in cell_nums:
                    cell_nums.append(numbers[cid])
            if not clean or clean == "—" or not cell_nums:
                rendered_cells.append("—")
            else:
                rendered_cells.append(clean + "".join(f"[{n}]" for n in cell_nums))
        lines.append("| " + " | ".join(rendered_cells) + " |")
    return "\n".join(lines)


def _suggested_sources_for_refusal(
    result: QueryResult,
    *,
    citation_document_ids: Mapping[str, str],
    generation_id: str,
    limit: int = 3,
) -> list[SuggestedSourceResponse]:
    """拒答时从检索追踪与元数据中抽取最接近的候选手册（优先覆盖不同文档，不泄露内部 ID）。"""
    candidates: list[tuple[str, int, str]] = []
    trace = result.retrieval_trace
    if trace is not None:
        for item in (*getattr(trace, "reranked_results", ()), *getattr(trace, "initial_results", ())):
            doc_name = str(getattr(item, "document_name", "") or "").strip()
            page = int(getattr(item, "page_number", 0) or 0)
            excerpt = _public_excerpt(getattr(item, "content_excerpt", ""), max_len=180)
            if doc_name and page >= 1:
                candidates.append((doc_name, page, excerpt))
    for item in getattr(result, "retrieval_meta", ()) or ():
        if len(item) < 2:
            continue
        doc_name = str(item[0] or "").strip()
        try:
            page = int(item[1] or 0)
        except (TypeError, ValueError):
            page = 0
        if doc_name and page >= 1:
            candidates.append((doc_name, page, ""))

    valid = [
        (doc_name, page, excerpt)
        for doc_name, page, excerpt in candidates
        if doc_name in citation_document_ids
    ]
    chosen: list[tuple[str, int, str]] = []
    seen_docs: set[str] = set()
    seen_pairs: set[tuple[str, int]] = set()
    for doc_name, page, excerpt in valid:
        if doc_name in seen_docs:
            continue
        seen_docs.add(doc_name)
        seen_pairs.add((doc_name, page))
        chosen.append((doc_name, page, excerpt))
        if len(chosen) >= limit:
            break
    if len(chosen) < limit:
        for doc_name, page, excerpt in valid:
            if (doc_name, page) in seen_pairs:
                continue
            seen_pairs.add((doc_name, page))
            chosen.append((doc_name, page, excerpt))
            if len(chosen) >= limit:
                break
    return [
        SuggestedSourceResponse(
            document_name=doc_name,
            document_id=citation_document_ids.get(doc_name),
            page=page,
            generation_id=generation_id,
            excerpt=excerpt,
        )
        for doc_name, page, excerpt in chosen
    ]


def _evidence_for_result(
    result: QueryResult,
    citations: list[CitationResponse],
    *,
    generation_id: str | None,
) -> list[EvidenceResponse]:
    trace = result.retrieval_trace
    excerpt_by_identity: dict[tuple[str, int, str], str] = {}
    if trace is not None:
        for item in (*getattr(trace, "initial_results", ()), *getattr(trace, "reranked_results", ())):
            excerpt = _public_excerpt(getattr(item, "content_excerpt", ""))
            if excerpt:
                excerpt_by_identity.setdefault(
                    (
                        str(getattr(item, "document_name", "")),
                        int(getattr(item, "page_number", 0) or 0),
                        str(getattr(item, "chunk_id", "")),
                    ),
                    excerpt,
                )
    by_id = {citation.evidence_id: citation for citation in citations if citation.evidence_id}
    supports: dict[str, list[str]] = {key: [] for key in by_id}
    for point in result.answer_points:
        for evidence_id in point.evidence_ids:
            if evidence_id in supports:
                supports[evidence_id].append(point.point_id)
    return [
        EvidenceResponse(
            evidence_id=evidence_id,
            citation_id=citation.citation_id,
            document_name=citation.document_name,
            document_id=citation.document_id,
            page=citation.page,
            chunk_id=citation.chunk_id,
            generation_id=generation_id,
            excerpt=excerpt_by_identity.get(
                (citation.document_name, citation.page, citation.chunk_id),
                "",
            ),
            supports_claim_ids=supports[evidence_id],
            relevance_label="核心依据",
        )
        for evidence_id, citation in by_id.items()
    ]


# ---------------------------------------------------------------------------
# Query schema with optional knowledge_base_id
# ---------------------------------------------------------------------------


class QueryRequestV2(BaseModel):
    query: QueryText
    history: list[HistoryMessage] = Field(default_factory=list, max_length=10)
    knowledge_base_id: str | None = Field(default=None, max_length=64)
    enable_thinking: bool | None = None


def _query_schema(history: list[dict[str, str]]) -> dict[str, object]:
    """Backward-compatible v1 query schema: no knowledge_base_id."""
    return {
        "query": QueryText,
        "history": list[HistoryMessage],  # type: ignore[dict-item]
    }


_PUBLIC_EXACT_ROUTES: frozenset[tuple[str, str]] = frozenset(
    {
        ("GET", "/v1/knowledge-bases"),
        ("POST", "/v1/feedback"),
        ("GET", "/v1/admin/auth/status"),
        ("POST", "/v1/admin/auth/setup"),
        ("POST", "/v1/admin/auth/login"),
        # Speech endpoints are reachable anonymously like POST /query: the
        # workbench carries no browser token. Abuse is bounded by BUCKET_VOICE
        # rather than by credentials.
        ("POST", "/v1/voice/transcribe"),
        ("POST", "/v1/voice/speak"),
    }
)

_PUBLIC_DOCUMENT_SOURCE_SUFFIXES: tuple[str, ...] = ("/source", "/source-file")

_KB_ROUTE_PREFIX = "/v1/knowledge-bases/"
# Graph reads are knowledge-base scoped: /v1/knowledge-bases/{kb_id}/graph/{leaf}
_PUBLIC_GRAPH_LEAVES = frozenset({"overview", "neighborhood", "native", "explore"})

# Reachable without credentials even when no API keys are configured, so that
# container/platform health probes keep working in a fail-closed deployment.
_HEALTH_PATHS: frozenset[str] = frozenset(
    {"/readyz", "/healthz", "/ready", "/health", "/version"}
)

_INSECURE_LOCAL_DEV_FLAG = "IRA_DEV_INSECURE"
_INSECURE_LOCAL_DEV_TRUE = frozenset({"1", "true", "yes", "on"})

# Feedback writes get their own tighter budget on the anonymous surface.
_FEEDBACK_PATH = "/v1/feedback"


_PUBLIC_QUERY_LEAVES = frozenset({"query", "stream"})


def _is_public_kb_query_path(path: str) -> bool:
    """Match ``/v1/knowledge-bases/{kb_id}/query`` and its streaming sibling.

    ``/query/stream`` is the SSE variant of the same read; both must stay on the
    anonymous allowlist or the browser workbench cannot ask a question at all.
    """

    if not path.startswith(_KB_ROUTE_PREFIX):
        return False
    segments = [segment for segment in path[len(_KB_ROUTE_PREFIX) :].split("/") if segment]
    if len(segments) == 2:
        return segments[1] == "query"
    return len(segments) == 3 and segments[1] == "query" and segments[2] in _PUBLIC_QUERY_LEAVES


def _is_public_kb_graph_path(path: str) -> bool:
    """Match exactly ``/v1/knowledge-bases/{kb_id}/graph/{leaf}``.

    Graph reads used to live at ``/v1/graph/*`` and resolved their workspace from
    process settings, so an anonymous visitor saw whichever graph the deployment
    happened to be configured with. Scoping the path to a knowledge base keeps
    the read anonymous while making the target explicit.
    """

    if not path.startswith(_KB_ROUTE_PREFIX):
        return False
    segments = [segment for segment in path[len(_KB_ROUTE_PREFIX) :].split("/") if segment]
    return (
        len(segments) == 3
        and segments[1] == "graph"
        and segments[2] in _PUBLIC_GRAPH_LEAVES
    )


def _is_public_browser_request(request: Request) -> bool:
    """Allow the browser's ordinary-user surface without exposing service keys.

    The legacy ``/v1/query`` endpoint remains service-authenticated. The Vue
    workbench uses only the explicitly public, read-only/query paths below;
    every management mutation and admin diagnostic stays behind Bearer auth.

    The anonymous surface is an explicit allowlist rather than a pattern
    inferred from path shape, so a new route cannot become public by accident.
    See ``tests/test_public_route_contract.py`` for the pinned boundary.
    """

    method = request.method
    path = request.url.path
    if (method, path) in _PUBLIC_EXACT_ROUTES:
        return True
    if method == "GET" and _is_public_kb_graph_path(path):
        return True
    if (
        method == "GET"
        and path.startswith(_KB_ROUTE_PREFIX)
        and path.endswith(_PUBLIC_DOCUMENT_SOURCE_SUFFIXES)
    ):
        return True
    return method == "POST" and _is_public_kb_query_path(path)


def _dashscope_native_base_url(settings: Settings) -> str:
    """Return the DashScope native API base for the speech endpoints.

    ``llm_base_url`` points at the OpenAI-compatible surface
    (``.../compatible-mode/v1``), which has no multimodal-generation route. The
    speech API lives under ``.../api/v1`` on the same host, so the host is kept
    and the path replaced. A custom base that already ends in ``/api/v1`` is
    passed through unchanged.
    """

    configured = (settings.llm_base_url or "").strip()
    if not configured:
        return "https://dashscope.aliyuncs.com/api/v1"
    trimmed = configured.rstrip("/")
    if trimmed.endswith("/api/v1"):
        return trimmed
    marker = "/compatible-mode"
    if marker in trimmed:
        return trimmed.split(marker, 1)[0] + "/api/v1"
    return trimmed + "/api/v1"


def _insecure_local_dev_enabled(settings: Settings | None) -> bool:
    """Uncredentialed admin access requires an explicit local-only opt-in.

    A missing credential fails closed by default: management endpoints stay
    unreachable instead of silently granting administrator rights. Both
    ``local_dev`` and a truthy ``IRA_DEV_INSECURE`` are required.
    """

    environment = (
        settings.deployment_environment
        if settings is not None
        else (os.environ.get("IRA_DEPLOYMENT_ENVIRONMENT") or "local_dev")
    )
    if str(environment).strip().lower() != "local_dev":
        return False
    flag = (os.environ.get(_INSECURE_LOCAL_DEV_FLAG) or "").strip().lower()
    return flag in _INSECURE_LOCAL_DEV_TRUE


_READY_PROBE_TIMEOUT_SECONDS = 2.0
_READY_CACHE_TTL_SECONDS = 5.0
_READY_PROBE_CACHE_ATTR = "ready_probe_cache"


def _build_anonymous_rate_limiter(settings: Settings | None) -> AnonymousRateLimiter:
    """Create the per-app limiter for the unauthenticated browser surface."""
    return AnonymousRateLimiter(
        default_limit=(
            settings.public_rate_limit_per_minute
            if settings is not None
            else DEFAULT_PUBLIC_RATE_LIMIT_PER_MINUTE
        ),
        feedback_limit=(
            settings.feedback_rate_limit_per_minute
            if settings is not None
            else DEFAULT_FEEDBACK_RATE_LIMIT_PER_MINUTE
        ),
        voice_limit=(settings.voice_rate_limit_per_minute if settings is not None else DEFAULT_VOICE_RATE_LIMIT_PER_MINUTE),
        window_seconds=60.0,
    )


def _anonymous_rate_limit_bucket(request: Request) -> str:
    """Return the bucket an anonymous request draws from."""
    if request.method == "POST" and request.url.path in {"/v1/voice/transcribe", "/v1/voice/speak"}:
        return BUCKET_VOICE
    if request.method == "POST" and request.url.path in {
        _FEEDBACK_PATH,
        "/v1/admin/auth/login",
        "/v1/admin/auth/setup",
    }:
        return BUCKET_FEEDBACK
    return BUCKET_DEFAULT


def _anonymous_client_key(request: Request, *, trust_proxy_headers: bool) -> str:
    """Identify the anonymous caller.

    ``X-Forwarded-For`` is only honoured when the deployment explicitly declares
    a sanitising proxy in front of the API (``IRA_TRUST_PROXY_HEADERS``);
    otherwise any client could forge its own budget by setting the header.
    """
    if trust_proxy_headers:
        forwarded = request.headers.get("x-forwarded-for") or ""
        first_hop = forwarded.split(",")[0].strip()
        if first_hop:
            return first_hop
    client = request.client
    host = getattr(client, "host", None)
    # ASGI servers normally always report a peer address. When they do not, all
    # such requests share one bucket: over-restrictive rather than fail-open,
    # which is the right direction for an abuse brake.
    return host or "unknown"


def _rate_limited_response(
    *,
    limiter: AnonymousRateLimiter,
    client_key: str,
    bucket: str,
    request_id: str,
    trace_id: str,
) -> JSONResponse:
    retry_after = max(1, limiter.retry_after(client_key, bucket=bucket))
    operational_metrics.increment("rate_limited_total")
    _record_response_status(429)
    _log_result(request_id=request_id, status="RATE_LIMITED", latency_ms=0)
    return _error_response(
        "RATE_LIMITED",
        request_id=request_id,
        trace_id=trace_id,
        headers={"Retry-After": str(retry_after)},
    )

async def _db_reachable() -> bool:
    """Return whether a database session can be acquired within the timeout.

    Shared by ``/healthz`` and ``/ready`` so both report the same thing.  The
    ``asyncio.timeout`` guard is mandatory: these probes now run on the event
    loop instead of a worker thread, so an unresponsive database must not be
    able to block the loop.
    """
    try:
        async with asyncio.timeout(_READY_PROBE_TIMEOUT_SECONDS):
            async for _ in get_session():
                break
        return True
    except Exception:
        return False


async def _qdrant_reachable(settings: Settings) -> bool:
    """Return whether the configured Qdrant answers a collection listing."""
    try:
        from qdrant_client import AsyncQdrantClient
    except Exception:
        return False
    client = AsyncQdrantClient(
        url=settings.qdrant_url, timeout=_READY_PROBE_TIMEOUT_SECONDS
    )
    try:
        async with asyncio.timeout(_READY_PROBE_TIMEOUT_SECONDS):
            await client.get_collections()
        return True
    except Exception:
        return False
    finally:
        try:
            await client.close()
        except Exception:  # pragma: no cover - close must never mask the probe
            pass


def _ready_probe_cache(application: FastAPI) -> dict[str, tuple[float, bool]]:
    """Per-app readiness cache so parallel probes do not stampede."""
    cache = getattr(application.state, _READY_PROBE_CACHE_ATTR, None)
    if cache is None:
        cache = {}
        application.state.ready_probe_cache = cache
    return cache


async def _cached_probe(
    cache: dict[str, tuple[float, bool]],
    key: str,
    probe: Callable[[], Awaitable[bool]],
    *,
    timeout: float = _READY_PROBE_TIMEOUT_SECONDS,
) -> bool:
    """Run ``probe`` at most once per TTL per ``key``, bounded by ``timeout``.

    The bound is enforced here as well as inside the individual probes: the
    readiness probes execute on the event loop, so *no* probe implementation
    (including a replaced or hung one) may be allowed to stall the loop.
    """
    loop = asyncio.get_running_loop()
    entry = cache.get(key)
    if entry is not None and entry[0] > loop.time():
        return entry[1]
    try:
        async with asyncio.timeout(timeout):
            value = await probe()
    except Exception:
        value = False
    cache[key] = (loop.time() + _READY_CACHE_TTL_SECONDS, value)
    return value


def _log_auth_mode(settings: Settings, *, insecure_local_dev: bool) -> None:
    """Record the effective authentication mode so it is visible in startup logs."""

    if insecure_local_dev:
        logger.warning(
            "authentication mode=INSECURE_LOCAL_DEV: requests without credentials are treated as admin"
        )
    elif settings.service_api_key is None and settings.admin_api_key is None:
        logger.error(
            "authentication mode=FAIL_CLOSED: no API keys configured; "
            "every non-health endpoint returns 401"
        )
    else:
        logger.info(
            "authentication mode=bearer environment=%s",
            settings.deployment_environment,
        )


def _log_proxy_header_mode(settings: Settings) -> None:
    """Record whether client addresses may come from ``X-Forwarded-For``.

    The application layer can only choose whether *it* parses the header.  When
    the ASGI server rewrites ``request.client`` from ``X-Forwarded-For`` (uvicorn
    does this by default for peers listed in ``--forwarded-allow-ips``, which
    defaults to ``127.0.0.1``), a client can hand itself a fresh rate-limit
    bucket.  That rewrite happens before the app runs, so the only reliable
    control is the server launch flag; log the expectation so a mismatched
    deployment is visible at startup instead of only under abuse.
    """

    if settings.trust_proxy_headers:
        logger.warning(
            "proxy headers mode=TRUSTED: anonymous rate limiting keys on X-Forwarded-For; "
            "only safe when a proxy overwrites that header with the real peer address"
        )
    else:
        logger.info(
            "proxy headers mode=IGNORED: anonymous rate limiting keys on the socket peer; "
            "start uvicorn with --no-proxy-headers (or set --forwarded-allow-ips "
            "explicitly) so the server does not rewrite client addresses"
        )


def _record_response_status(status_code: int) -> None:
    """Count a request that short-circuits before the metrics middleware runs.

    Responses produced inside the authentication middleware never reach
    ``collect_operational_metrics``, so their status codes must be recorded
    here or ``http_status_401_total`` / ``http_status_429_total`` stay at zero.
    """

    operational_metrics.increment("http_request_total")
    operational_metrics.increment(f"http_status_{status_code}_total")


# ---------------------------------------------------------------------------
# Server-sent events for the streaming query
# ---------------------------------------------------------------------------

_SSE_POLL_SECONDS = 0.1
_SSE_KEEPALIVE_SECONDS = 15.0


def _sse_event(payload: Mapping[str, Any]) -> bytes:
    """Encode one server-sent event frame."""
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n".encode()


async def _query_event_stream(
    runner: Callable[..., Awaitable[dict[str, Any]]],
) -> AsyncIterator[bytes]:
    """Relay a query as SSE: stage, thinking/deltas, then the validated payload.

    The deltas are a *preview*.  Citation grounding needs the complete answer, so
    the only authoritative result is the ``final`` event — it carries exactly the
    payload the non-streaming endpoint returns, including an
    ``insufficient_evidence`` verdict when the answer cannot be grounded.  The
    client is expected to replace the preview with it.
    """

    events: asyncio.Queue[tuple[Literal["thinking", "delta"], str]] = asyncio.Queue()

    def _on_delta(text: str) -> None:
        if text:
            events.put_nowait(("delta", text))

    def _on_thinking(text: str) -> None:
        if text:
            events.put_nowait(("thinking", text))

    params = inspect.signature(runner).parameters
    accepts_thinking = (
        len(params) >= 2
        or any(p.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD) for p in params.values())
        or "on_thinking" in params
    )
    coro = runner(_on_delta, _on_thinking) if accepts_thinking else runner(_on_delta)
    task = asyncio.create_task(coro)
    try:
        yield _sse_event({"type": "stage", "stage": "retrieving"})
        thinking_started = False
        generating = False
        last_keepalive = time.monotonic()
        while True:
            if task.done() and events.empty():
                break
            try:
                kind, text = await asyncio.wait_for(events.get(), timeout=_SSE_POLL_SECONDS)
            except TimeoutError:
                if time.monotonic() - last_keepalive >= _SSE_KEEPALIVE_SECONDS:
                    last_keepalive = time.monotonic()
                    yield b": keep-alive\n\n"
                continue
            if kind == "thinking":
                if not thinking_started and not generating:
                    thinking_started = True
                    yield _sse_event({"type": "stage", "stage": "thinking"})
                yield _sse_event({"type": "thinking", "text": text})
            else:
                if not generating:
                    generating = True
                    yield _sse_event({"type": "stage", "stage": "generating"})
                yield _sse_event({"type": "delta", "text": text})
        try:
            payload = await task
        except AppError as error:
            code = getattr(error.code, "value", str(error.code))
            yield _sse_event(
                {"type": "error", "code": code, "message": error.message}
            )
            return
        except Exception:
            logger.exception("streaming query failed")
            yield _sse_event(
                {
                    "type": "error",
                    "code": "INTERNAL_ERROR",
                    "message": "查询没有完成，请稍后重试。",
                }
            )
            return
        yield _sse_event({"type": "final", "payload": payload})
    finally:
        # A disconnected client must release the model request and its runtime lock.
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


# ---------------------------------------------------------------------------
# App factory
# ---------------------------------------------------------------------------


def create_app(
    *,
    settings: Settings | None = None,
    runtime_factory: Callable[[Settings], QueryRuntime] = LightRAGRuntime,
    voice_provider: object | None = None,
) -> FastAPI:
    """Create an API whose settings and runtime are resolved during lifespan startup."""

    # Shared state visible to all routes
    _runtime_manager: Any = None

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        nonlocal _runtime_manager
        runtime: QueryRuntime | None = None
        resolved_settings: Settings | None = None
        application.state.runtime = None
        application.state.resolved_settings = None
        application.state.service_api_key = None
        application.state.admin_api_key = None
        application.state.runtime_manager = None

        # Init DB
        await init_db()

        try:
            resolved_settings = settings or Settings.from_env()
            application.state.resolved_settings = resolved_settings
            application.state.service_api_key = resolved_settings.service_api_key
            application.state.admin_api_key = resolved_settings.admin_api_key
            application.state.admin_session_secret = derive_admin_session_secret(
                resolved_settings.admin_api_key,
                secrets.token_bytes(32),
            )
            application.state.revoked_admin_jtis = set()
            application.state.admin_password_token_version = 1
            try:
                from industrial_rag.db.models import AdminCredential
                from industrial_rag.db.session import get_session_factory

                auth_factory = get_session_factory()
                async with auth_factory() as auth_session:
                    cred = await auth_session.get(AdminCredential, "default")
                    if cred is not None:
                        application.state.admin_password_token_version = cred.token_version
            except Exception:
                logger.warning("Failed to preload admin credential token version", exc_info=True)
            application.state.allow_insecure_local_dev = _insecure_local_dev_enabled(
                resolved_settings
            )
            application.state.anonymous_rate_limiter = _build_anonymous_rate_limiter(
                resolved_settings
            )
            _log_auth_mode(
                resolved_settings,
                insecure_local_dev=application.state.allow_insecure_local_dev,
            )
            _log_proxy_header_mode(resolved_settings)
            if (
                resolved_settings.deployment_environment
                in {"local_staging", "staging", "production"}
                and resolved_settings.qdrant_url is not None
            ):
                from industrial_rag.qdrant_compatibility import (
                    check_qdrant_compatibility,
                )

                application.state.qdrant_compatibility = (
                    await check_qdrant_compatibility(
                        resolved_settings.qdrant_url or "",
                        expected_minor=resolved_settings.qdrant_expected_minor,
                    )
                )
            runtime = runtime_factory(resolved_settings)
            application.state.runtime = runtime

            # Create runtime manager for multi-KB support
            from industrial_rag.services.runtime_manager import (
                KnowledgeBaseRuntimeManager,
            )
            _runtime_manager = KnowledgeBaseRuntimeManager()
            application.state.runtime_manager = _runtime_manager

            # Speech endpoints stay dormant unless explicitly enabled: ASR and
            # TTS are billed per call. An injected provider wins so tests never
            # touch the network.
            if voice_provider is not None:
                application.state.voice_provider = voice_provider
            elif resolved_settings.voice_enabled:
                from industrial_rag.voice_provider import DashScopeVoiceProvider

                application.state.voice_provider = DashScopeVoiceProvider(
                    api_key=resolved_settings.api_key or "",
                    # The voice API lives on the DashScope native endpoint, not
                    # the OpenAI-compatible one used for chat completions. Derive
                    # it from the configured host instead of reusing llm_base_url,
                    # which ends in /compatible-mode/v1 and would 404 here.
                    base_url=_dashscope_native_base_url(resolved_settings),
                    model=resolved_settings.voice_asr_model,
                    tts_model=resolved_settings.voice_tts_model,
                    voice=resolved_settings.voice_tts_voice,
                    # A full 600-char segment measured 88.7 s upstream on
                    # 2026-11-12, so the ceiling comes from settings rather than
                    # the adapter default, which was too short for that call.
                    timeout=resolved_settings.voice_timeout_seconds,
                )
            else:
                application.state.voice_provider = None


            # Start lifecycle task executor
            # Import handler impls so they self-register
            import industrial_rag.services.handler_impls  # noqa: F401
            from industrial_rag.db.session import get_session_factory
            from industrial_rag.services.lifecycle_task_executor import (
                LifecycleTaskExecutor,
            )

            _executor = LifecycleTaskExecutor(
                get_session_factory(),
                settings=resolved_settings,
                runtime_manager=_runtime_manager,
            )
            await _executor.start()
            application.state.task_executor = _executor
            from datetime import UTC, datetime

            from industrial_rag.repositories.update_job_repository import (
                UpdateJobRepository,
            )
            from industrial_rag.services.incremental_update_service import (
                IncrementalUpdateService,
            )

            factory = get_session_factory()
            async with factory() as recovery_session:
                repository = UpdateJobRepository(recovery_session)
                await repository.mark_expired_for_recovery(now=datetime.now(UTC))
                job_ids = await repository.list_recoverable_ids()

            async def recover_update_jobs() -> None:
                for job_id in job_ids:
                    async with factory() as recovery_session:
                        job = await UpdateJobRepository(recovery_session).get(job_id)
                        if job is None:
                            continue
                        try:
                            await IncrementalUpdateService(
                                recovery_session,
                                settings=resolved_settings,
                                runtime_manager=_runtime_manager,
                            ).resume_job(
                                job.knowledge_base_id,
                                job.id,
                                actor="system:startup-recovery",
                            )
                        except Exception as error:
                            logger.error(
                                "Startup recovery failed for update job %s: %s",
                                job.id,
                                type(error).__name__,
                            )

            application.state.update_recovery_task = asyncio.create_task(
                recover_update_jobs()
            )
        except Exception:
            deployment_environment = (
                resolved_settings.deployment_environment
                if resolved_settings is not None
                else os.environ.get("IRA_DEPLOYMENT_ENVIRONMENT", "local_dev").lower()
            )
            if deployment_environment in {"local_staging", "staging", "production"}:
                raise
            # local_dev must still boot with a partial environment, but "still
            # booting" cannot mean "cause discarded": without this line a failed
            # provider build looked exactly like a disabled feature.
            logger.warning(
                "startup incomplete in %s; continuing with degraded wiring",
                deployment_environment,
                exc_info=True,
            )
            if resolved_settings is None and settings is None:
                (
                    application.state.service_api_key,
                    application.state.admin_api_key,
                ) = _api_keys_from_environment()
        try:
            yield
        finally:
            recovery_task = getattr(application.state, "update_recovery_task", None)
            if recovery_task is not None and not recovery_task.done():
                recovery_task.cancel()
                try:
                    await recovery_task
                except asyncio.CancelledError:
                    pass
            executor = getattr(application.state, "task_executor", None)
            if executor is not None:
                await executor.stop()
            if runtime is not None:
                runtime.close()
            if _runtime_manager is not None:
                await _runtime_manager.close_all()
            await close_db()
            application.state.runtime = None
            application.state.resolved_settings = None

    application = FastAPI(lifespan=lifespan)
    application.add_middleware(VoiceUploadLimitMiddleware, settings_for_request=lambda: getattr(application.state, 'resolved_settings', None) or settings)
    # Computed eagerly so tests and non-lifespan clients observe the same
    # fail-closed default; lifespan recomputes it from resolved settings.
    application.state.allow_insecure_local_dev = _insecure_local_dev_enabled(settings)
    application.state.anonymous_rate_limiter = _build_anonymous_rate_limiter(settings)

    @application.middleware("http")
    async def collect_operational_metrics(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        response = await call_next(request)
        _record_response_status(response.status_code)
        return response

    # ------------------------------------------------------------------
    # Middleware
    # ------------------------------------------------------------------

    @application.middleware("http")
    async def authenticate_query_request(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        request_id = _request_id_for(request)
        trace_id = _trace_id_for(request)
        service_api_key: str | None = getattr(
            request.app.state, "service_api_key", None
        )
        admin_api_key: str | None = getattr(request.app.state, "admin_api_key", None)
        path = request.url.path
        if path in _HEALTH_PATHS:
            return await call_next(request)
        if service_api_key is None and admin_api_key is None:
            # Fail closed: an unconfigured deployment must not silently grant
            # administrator rights. Local development opts in explicitly.
            if not getattr(request.app.state, "allow_insecure_local_dev", False):
                _log_result(request_id=request_id, status="UNAUTHORIZED", latency_ms=0)
                _record_response_status(401)
                return _error_response(
                    "UNAUTHORIZED", request_id=request_id, trace_id=trace_id
                )
            request.state.authenticated_actor = local_development_actor()
            return await call_next(request)
        if _is_public_browser_request(request):
            request.state.authenticated_actor = AuthenticatedActor(
                role="service", actor="public-browser", credential_type="anonymous"
            )
            # Rate limiting belongs *inside* the anonymous branch, after the
            # credential_type is set and before the route runs.  Bearer and
            # local_dev actors return earlier and are never limited.
            limiter: AnonymousRateLimiter | None = getattr(
                request.app.state, "anonymous_rate_limiter", None
            )
            if limiter is not None and limiter.enabled:
                resolved = getattr(request.app.state, "resolved_settings", None)
                client_key = _anonymous_client_key(
                    request,
                    trust_proxy_headers=bool(
                        resolved is not None and resolved.trust_proxy_headers
                    ),
                )
                bucket = _anonymous_rate_limit_bucket(request)
                if not limiter.allow(client_key, bucket=bucket):
                    return _rate_limited_response(
                        limiter=limiter,
                        client_key=client_key,
                        bucket=bucket,
                        request_id=request_id,
                        trace_id=trace_id,
                    )
            return await call_next(request)
        def _verify_admin_session(token: str) -> AuthenticatedActor | None:
            secret: bytes | None = getattr(
                request.app.state, "admin_session_secret", None
            )
            if not secret:
                return None
            expected_version = int(
                getattr(request.app.state, "admin_password_token_version", 1)
            )
            revoked_jtis: set[str] | None = getattr(
                request.app.state, "revoked_admin_jtis", None
            )
            verified = verify_admin_session_token(
                token,
                secret=secret,
                expected_token_version=expected_version,
                revoked_jtis=revoked_jtis,
            )
            return None if verified is None else verified[0]

        actor = authenticate_bearer(
            request.headers.get("Authorization"),
            service_api_key=service_api_key,
            admin_api_key=admin_api_key,
            session_verifier=_verify_admin_session,
        )
        if actor is not None:
            request.state.authenticated_actor = actor
            return await call_next(request)
        _log_result(request_id=request_id, status="UNAUTHORIZED", latency_ms=0)
        return _error_response(
            "UNAUTHORIZED", request_id=request_id, trace_id=trace_id
        )

    # ------------------------------------------------------------------
    # Exception handlers
    # ------------------------------------------------------------------

    @application.exception_handler(StarletteHTTPException)
    async def framework_http_error_handler(
        request: Request,
        error: StarletteHTTPException,
    ) -> JSONResponse:
        return _error_response(
            "INVALID_REQUEST",
            request_id=_request_id_for(request),
            trace_id=_trace_id_for(request),
            status_code=error.status_code,
            headers=error.headers,
        )

    @application.exception_handler(RequestValidationError)
    async def invalid_request_handler(
        request: Request,
        _error: RequestValidationError,
    ) -> JSONResponse:
        return _error_response(
            "INVALID_REQUEST",
            request_id=_request_id_for(request),
            trace_id=_trace_id_for(request),
        )

    @application.exception_handler(AppError)
    async def app_error_handler(
        request: Request,
        error: AppError,
    ) -> JSONResponse:
        if error.code in _ERRORS:
            return _error_response(
                error.code,
                request_id=_request_id_for(request),
                trace_id=_trace_id_for(request),
                status_code=error.status_code,
            )
        return JSONResponse(
            status_code=error.status_code,
            content=PublicError(
                request_id=_request_id_for(request),
                trace_id=_trace_id_for(request),
                code=error.code,
                message="请求无法完成，请检查当前资源状态后重试。",
                retryable=error.status_code >= 500,
            ).model_dump(),
        )

    # ------------------------------------------------------------------
    # Health
    # ------------------------------------------------------------------

    @application.get("/readyz", response_model=None)
    def readyz(request: Request) -> dict[str, str] | JSONResponse:
        if request.app.state.runtime is None:
            return _error_response("INDEX_NOT_READY")
        return {"status": "ready"}

    @application.get("/healthz")
    async def healthz(request: Request) -> dict[str, str]:
        # The probe already carries its own 2 s guard; this outer one keeps the
        # endpoint bounded even if the probe is replaced by a slower
        # implementation, mirroring /ready.
        try:
            async with asyncio.timeout(_READY_PROBE_TIMEOUT_SECONDS):
                reachable = await _db_reachable()
        except TimeoutError:
            reachable = False
        if not reachable:
            return {"status": "degraded", "db": "unavailable"}
        return {"status": "ok", "db": "available"}

    @application.get("/health")
    async def health(request: Request) -> dict[str, str]:
        """Liveness: the application process is alive."""
        return {"status": "ok", "service": "industrial-rag-qa"}

    @application.get("/version")
    async def version(request: Request) -> dict[str, object]:
        """Version surface (no secrets)."""
        from industrial_rag.production_config import ProductionQASettings
        from industrial_rag.version import version_info

        info = version_info()
        try:
            qa = ProductionQASettings.from_env()
        except Exception:
            qa = None
        return {
            "app_version": info["app_version"],
            "release_channel": info["release_channel"],
            "git_commit": info["git_commit"],
            "config_version": info["config_version"],
            "strategy_version": info["strategy_version"],
            "build_time": info["build_time"],
            "parser_pipeline": qa.parser_pipeline if qa else None,
            "query_mode": qa.query_mode if qa else None,
            "answer_model": qa.answer_model if qa else None,
            "embedding_model": qa.embedding_model if qa else None,
            "phase10b3i_feature_flags": {
                "QA_SUPPORT_VALIDATOR_V2_ENABLED": qa.support_validator_v2_enabled if qa else False,
                "QA_STRUCTURED_GENERATION_ENABLED": qa.structured_generation_enabled if qa else False,
                "QA_SUPPLEMENTAL_RETRIEVAL_ENABLED": qa.supplemental_retrieval_enabled if qa else False,
                "QA_CLAIM_CITATION_PRUNING_ENABLED": qa.claim_citation_pruning_enabled if qa else False,
                "QA_GROUNDING_FALSE_NEGATIVE_RECOVERY_ENABLED": qa.grounding_false_negative_recovery_enabled if qa else False,
                "QA_COVERAGE_AWARE_SELECTION_ENABLED": qa.coverage_aware_selection_enabled if qa else False,
                "QA_PARTIAL_GENERATION_ENABLED": qa.partial_generation_enabled if qa else False,
                "QA_STRUCTURED_CITATION_OUTPUT_ENABLED": qa.structured_citation_output_enabled if qa else False,
            },
        }

    @application.get("/metrics")
    async def metrics() -> dict[str, Any]:
        return operational_metrics.snapshot()

    @application.get("/ready", response_model=None)
    async def ready(request: Request) -> dict[str, object] | JSONResponse:
        """Readiness: config legal, DB reachable, Qdrant reachable (when used).

        This handler runs on the event loop, so every probe is bounded by
        ``_READY_PROBE_TIMEOUT_SECONDS`` and memoised for
        ``_READY_CACHE_TTL_SECONDS`` on the app state.  Without both, a hung
        dependency would stall the loop and repeated probes would keep building
        ``AsyncQdrantClient`` instances.
        """
        components: dict[str, str] = {"config": "unknown", "db": "unknown", "qdrant": "n/a"}
        resolved = getattr(request.app.state, "resolved_settings", None)
        if resolved is None:
            components["config"] = "not_loaded"
            return JSONResponse(
                status_code=503,
                content={
                    "status": "not_ready",
                    "components": components,
                    "message": "runtime not initialized",
                },
            )
        components["config"] = "ok"
        cache = _ready_probe_cache(request.app)

        components["db"] = (
            "ok" if await _cached_probe(cache, "db", _db_reachable) else "unavailable"
        )
        if resolved.vector_backend.value == "qdrant":
            # The key carries backend identity so a generation switch cannot
            # reuse the previous backend's verdict.
            qdrant_key = (
                f"qdrant:{resolved.qdrant_url}:{resolved.qdrant_collection_prefix}"
                f":{resolved.qdrant_generation}"
            )
            qdrant_ok = await _cached_probe(
                cache, qdrant_key, lambda: _qdrant_reachable(resolved)
            )
            components["qdrant"] = "ok" if qdrant_ok else "unavailable"
        ready_status = components.get("db") == "ok" and components.get("qdrant") in {"ok", "n/a"}
        if ready_status:
            return {"status": "ready", "components": components}
        return JSONResponse(
            status_code=503,
            content={"status": "not_ready", "components": components},
        )

    # ------------------------------------------------------------------
    # Legacy query (backward compatible)
    # ------------------------------------------------------------------

    @application.post(
        "/v1/query", response_model=QueryResponse, response_model_exclude_none=True
    )
    def query(
        payload: QueryRequest,
        request: Request,
        background_tasks: BackgroundTasks,
    ) -> QueryResponse | JSONResponse:
        request_id = _request_id_for(request)
        trace_id = _trace_id_for(request)
        from industrial_rag.safety_policy import evaluate_input

        safety = evaluate_input(payload.query)
        if not safety.allowed:
            response = _error_response(
                "SAFETY_POLICY_BLOCKED",
                request_id=request_id,
                status_code=403,
            )
            _log_result(request_id=request_id, status="SAFETY_POLICY_BLOCKED", latency_ms=0)
            _queue_refusal_snapshot(
                background_tasks,
                request_id=request_id,
                trace_id=trace_id,
                knowledge_base_id=None,
                question=payload.query,
            )
            return response
        runtime: QueryRuntime | None = request.app.state.runtime
        if runtime is None:
            response = _error_response("INDEX_NOT_READY", request_id=request_id)
            _log_result(request_id=request_id, status="INDEX_NOT_READY", latency_ms=0)
            return response

        try:
            result, latency_seconds = runtime.query(
                payload.query,
                mode=payload.retrieval_mode or "mix",
                timeout=180.0,
            )
        except Exception as error:
            code = (
                "TIMEOUT"
                if isinstance(error, TimeoutError) or "timed out" in str(error).casefold()
                else "UPSTREAM_UNAVAILABLE"
            )
            response = _error_response(code, request_id=request_id)
            _log_result(request_id=request_id, status=code, latency_ms=0)
            return response

        latency_ms = round(latency_seconds * 1000)
        if result.answer == INSUFFICIENT_EVIDENCE_MESSAGE or not result.citations:
            response = QueryResponse(
                request_id=request_id,
                trace_id=trace_id,
                status="insufficient_evidence",
                answer=INSUFFICIENT_EVIDENCE_MESSAGE,
                citations=[],
                claims=[],
                latency_ms=latency_ms,
            )
            _log_result(
                request_id=request_id,
                status="insufficient_evidence",
                latency_ms=latency_ms,
            )
            _queue_answer_snapshot(
                background_tasks,
                request_id=request_id,
                trace_id=trace_id,
                generation_id=None,
                knowledge_base_id=None,
                question=payload.query,
                response=response,
                retrieval_trace=result.retrieval_trace,
            )
            return response

        citations = [
            _citation_response(citation, index)
            for index, citation in enumerate(result.citations, start=1)
        ]
        response = QueryResponse(
            request_id=request_id,
            trace_id=trace_id,
            status=result.answer_status,
            answer=result.answer,
            citations=citations,
            claims=_claims_for_result(result, citations),
            latency_ms=latency_ms,
            evidence=_evidence_for_result(result, citations, generation_id=None),
        )
        _log_result(request_id=request_id, status=result.answer_status, latency_ms=latency_ms)
        _queue_answer_snapshot(
            background_tasks,
            request_id=request_id,
            trace_id=trace_id,
            generation_id=None,
            knowledge_base_id=None,
            question=payload.query,
            response=response,
            retrieval_trace=result.retrieval_trace,
        )
        if os.environ.get("CITATION_SHADOW_AUDIT_ENABLED", "false").lower() == "true":
            from industrial_rag.shadow_audit import CitationShadowAudit

            audit = CitationShadowAudit(
                request_id=request_id,
                question_id=None,
                kb_id=None,
                generation=None,
                citations=tuple(
                    {
                        "chunk_id": citation.chunk_id,
                        "document_name": citation.source_file,
                        "page": citation.page_number,
                    }
                    for citation in result.citations
                ),
                context_chunk_ids=tuple(result.retrieval_chunk_ids),
                retrieved_chunk_ids=tuple(result.retrieval_chunk_ids),
                context_registry=tuple(result.retrieval_meta),
            )
            if request.headers.get("x-debug-audit") == "1":
                response.shadow_audit = audit.record
        return response

    # ------------------------------------------------------------------
    # KB-scoped query
    # ------------------------------------------------------------------

    async def _execute_kb_query(
        kb_id: str,
        payload: QueryRequest,
        request: Request,
        *,
        generation_id: str | None = None,
        background_tasks: BackgroundTasks | None = None,
        on_delta: Callable[[str], None] | None = None,
        on_thinking: Callable[[str], None] | None = None,
    ) -> QueryResponse | JSONResponse:
        request_id = _request_id_for(request)
        trace_id = _trace_id_for(request)
        from industrial_rag.safety_policy import evaluate_input

        safety = evaluate_input(payload.query)
        if not safety.allowed:
            response = _error_response(
                "SAFETY_POLICY_BLOCKED",
                request_id=request_id,
                trace_id=trace_id,
                status_code=403,
            )
            if background_tasks is not None:
                _queue_refusal_snapshot(
                    background_tasks,
                    request_id=request_id,
                    trace_id=trace_id,
                    knowledge_base_id=kb_id,
                    question=payload.query,
                )
            return response
        runtime_manager = getattr(request.app.state, "runtime_manager", None)
        base_settings = getattr(request.app.state, "resolved_settings", None)
        if runtime_manager is None or base_settings is None:
            return _error_response(
                "INDEX_NOT_READY", request_id=request_id, trace_id=trace_id
            )

        from industrial_rag.db.session import get_session_factory
        from industrial_rag.services.query_application_service import (
            QueryApplicationService,
        )

        started = time.perf_counter()
        try:
            async with get_session_factory()() as session:
                service = QueryApplicationService(
                    session,
                    base_settings=base_settings,
                    runtime_manager=runtime_manager,
                )
                if generation_id is None:
                    execution = await service.query_active(
                        kb_id,
                        payload.query,
                        history=[item.model_dump() for item in payload.history],
                        enable_thinking=payload.enable_thinking,
                        retrieval_mode=payload.retrieval_mode,
                        on_delta=on_delta,
                        on_thinking=on_thinking,
                    )
                else:
                    execution = await service.query_generation(
                        kb_id,
                        generation_id,
                        payload.query,
                        history=[item.model_dump() for item in payload.history],
                        disable_llm_cache=(
                            request.headers.get("x-validation-disable-llm-cache") == "1"
                        ),
                        enable_thinking=payload.enable_thinking,
                        retrieval_mode=payload.retrieval_mode,
                        on_delta=on_delta,
                        on_thinking=on_thinking,
                    )
        except AppError as error:
            if error.code == "index_not_ready":
                return _error_response(
                    "INDEX_NOT_READY", request_id=request_id, trace_id=trace_id
                )
            if error.code in {"QUERY_REWRITE_AMBIGUOUS", "QUERY_REWRITE_FAILED"}:
                _log_query_rewrite_diagnostic(
                    request_id=request_id,
                    trace_id=trace_id,
                    knowledge_base_id=kb_id,
                    details=error.details,
                )
            raise
        except TimeoutError:
            _log_result(request_id=request_id, status="TIMEOUT", latency_ms=0)
            return _error_response(
                "TIMEOUT", request_id=request_id, trace_id=trace_id
            )
        except Exception:
            _log_result(request_id=request_id, status="UPSTREAM_UNAVAILABLE", latency_ms=0)
            return _error_response(
                "UPSTREAM_UNAVAILABLE", request_id=request_id, trace_id=trace_id
            )

        result = execution.result
        latency_ms = round((time.perf_counter() - started) * 1000)
        audit = (
            _shadow_audit_record(
                request_id=request_id,
                kb_id=kb_id,
                generation=execution.generation_name,
                result=result,
            )
            if os.environ.get("CITATION_SHADOW_AUDIT_ENABLED", "false").lower()
            == "true"
            and request.headers.get("x-debug-audit") == "1"
            else None
        )
        response = _project_kb_answer(
            result,
            generation_id=execution.generation_id,
            citation_document_ids=execution.citation_document_ids,
            request_id=request_id,
            trace_id=trace_id,
            latency_ms=latency_ms,
            audit=audit,
        )
        from industrial_rag.services.retrieval_trace_service import (
            RetrievalTraceService,
        )

        await RetrievalTraceService(settings=base_settings).record_best_effort(
            request_id=request_id,
            trace_id=trace_id,
            knowledge_base_id=kb_id,
            execution=execution,
            end_to_end_ms=float(latency_ms),
        )
        if background_tasks is not None:
            _queue_answer_snapshot(
                background_tasks,
                request_id=request_id,
                trace_id=trace_id,
                generation_id=execution.generation_id,
                knowledge_base_id=kb_id,
                question=payload.query,
                response=response,
                retrieval_trace=execution.result.retrieval_trace,
                settings=base_settings,
            )
        return response

    @application.post(
        "/v1/knowledge-bases/{kb_id}/query",
        response_model=QueryResponse,
        response_model_exclude_none=True,
    )
    async def query_kb(
        kb_id: str,
        payload: QueryRequest,
        request: Request,
        background_tasks: BackgroundTasks,
    ) -> QueryResponse | JSONResponse:
        return await _execute_kb_query(
            kb_id, payload, request, background_tasks=background_tasks
        )

    @application.post("/v1/knowledge-bases/{kb_id}/query/stream")
    async def query_kb_stream(
        kb_id: str,
        payload: QueryRequest,
        request: Request,
    ) -> StreamingResponse:
        """Same query as ``/query``, delivered as server-sent events.

        The deltas are an unvalidated preview of the answer; the ``final`` event
        carries the same payload the non-streaming endpoint returns.
        """

        async def _runner(
            on_delta: Callable[[str], None],
            on_thinking: Callable[[str], None] | None = None,
        ) -> dict[str, Any]:
            background_tasks = BackgroundTasks()
            response = await _execute_kb_query(
                kb_id,
                payload,
                request,
                background_tasks=background_tasks,
                on_delta=on_delta,
                on_thinking=on_thinking,
            )
            # A client can submit feedback or close its connection on the final event.
            await background_tasks()
            if isinstance(response, JSONResponse):
                return {"error": json.loads(response.body)}
            return jsonable_encoder(response)

        return StreamingResponse(
            _query_event_stream(_runner),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @application.post(
        "/v1/knowledge-bases/{kb_id}/generations/{generation_id}/query",
        response_model=QueryResponse,
        response_model_exclude_none=True,
    )
    async def query_candidate_generation(
        kb_id: str,
        generation_id: str,
        payload: QueryRequest,
        request: Request,
        background_tasks: BackgroundTasks,
        _actor: AuthenticatedActor = Depends(require_admin_actor),
    ) -> QueryResponse | JSONResponse:
        return await _execute_kb_query(
            kb_id,
            payload,
            request,
            generation_id=generation_id,
            background_tasks=background_tasks,
        )

    # ------------------------------------------------------------------
    # Register new phase-2 routers
    # ------------------------------------------------------------------

    application.include_router(admin_auth.router)
    application.include_router(admin_diagnostics.router)
    application.include_router(dify.router)
    application.include_router(feedback.router)
    application.include_router(evaluation.router)
    application.include_router(feedback.compat_router)
    application.include_router(graph.router)
    application.include_router(voice.router)
    application.include_router(knowledge_bases.router)
    application.include_router(documents.router)
    application.include_router(tasks.router)
    application.include_router(generations.router)
    application.include_router(update_jobs.router)
    application.include_router(generation_gc.router)

    return application


app = create_app()
