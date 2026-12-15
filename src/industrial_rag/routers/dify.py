"""Dify External Knowledge API adapter router."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from industrial_rag.config import SUPPORTED_QUERY_MODES
from industrial_rag.db.session import get_session
from industrial_rag.errors import AppError
from industrial_rag.services.query_application_service import QueryApplicationService

router = APIRouter(prefix="/v1/dify", tags=["dify"])


class DifyRetrievalSetting(BaseModel):
    model_config = ConfigDict(extra="ignore")

    top_k: int = Field(default=6, ge=1, le=50)
    score_threshold: float = Field(default=0.0, ge=0.0, le=1.0)


class DifyRetrievalRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    knowledge_id: str = Field(min_length=1, max_length=128)
    query: str = Field(min_length=1, max_length=4000)
    retrieval_setting: DifyRetrievalSetting = Field(default_factory=DifyRetrievalSetting)
    metadata_condition: dict[str, Any] | None = None


class DifyRecord(BaseModel):
    content: str
    score: float
    title: str
    metadata: dict[str, Any]


class DifyRetrievalResponse(BaseModel):
    records: list[DifyRecord]


def _parse_knowledge_id(raw: str) -> tuple[str, str | None]:
    """Allow optional ':mode' suffix (e.g. '<kb_id>:naive' or '<kb_id>:mix')."""
    text = raw.strip()
    if ":" not in text:
        return text, None
    kb_id, mode = text.rsplit(":", 1)
    kb_id = kb_id.strip()
    mode = mode.strip().lower()
    if not kb_id or mode not in SUPPORTED_QUERY_MODES:
        raise HTTPException(
            status_code=422,
            detail={
                "error_code": 1002,
                "error_msg": f"Invalid knowledge_id or retrieval mode suffix: {raw}",
            },
        )
    return kb_id, mode


@router.post("/retrieval", response_model=DifyRetrievalResponse)
async def dify_external_retrieval(
    payload: DifyRetrievalRequest,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> DifyRetrievalResponse:
    """Serve LightRAG + MinerU + Qwen3 rerank retrieval results to Dify."""
    runtime_manager = getattr(request.app.state, "runtime_manager", None)
    base_settings = getattr(request.app.state, "resolved_settings", None)
    if runtime_manager is None or base_settings is None:
        raise HTTPException(
            status_code=503,
            detail={"error_code": 1001, "error_msg": "Knowledge retrieval service is not ready."},
        )

    kb_id, mode = _parse_knowledge_id(payload.knowledge_id)
    service = QueryApplicationService(
        session,
        base_settings=base_settings,
        runtime_manager=runtime_manager,
    )
    try:
        execution = await service.retrieve_active(
            kb_id,
            payload.query.strip(),
            retrieval_mode=mode,
            top_k=payload.retrieval_setting.top_k,
        )
    except AppError as error:
        if error.code in {"QUERY_REWRITE_AMBIGUOUS", "QUERY_REWRITE_FAILED"}:
            return DifyRetrievalResponse(records=[])
        raise HTTPException(
            status_code=error.status_code,
            detail={"error_code": 1002, "error_msg": error.message},
        ) from error

    threshold = float(payload.retrieval_setting.score_threshold)
    limit = int(payload.retrieval_setting.top_k)
    candidates = [
        DifyRecord(
            content=str(rec.get("content") or ""),
            score=float(rec.get("score") or 0.0),
            title=str(rec.get("title") or "unknown"),
            metadata=dict(rec.get("metadata") or {}),
        )
        for rec in execution.result.retrieved_records
        if float(rec.get("score") or 0.0) >= threshold
    ]
    candidates.sort(key=lambda item: item.score, reverse=True)
    return DifyRetrievalResponse(records=candidates[:limit])
