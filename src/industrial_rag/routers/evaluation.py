"""Administrator APIs for offline canonical validation and online evaluation."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Body, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from industrial_rag.auth import AuthenticatedActor, require_admin_actor
from industrial_rag.db.session import get_session
from industrial_rag.errors import AppError
from industrial_rag.services.evaluation_center_service import (
    EvaluationCenterError,
    EvaluationCenterService,
)
from industrial_rag.services.online_evaluation_service import (
    OnlineEvaluationConfigError,
    OnlineEvaluationNotFoundError,
    OnlineEvaluationService,
    OnlineEvaluationValidationError,
)

router = APIRouter(prefix="/v1/admin/evaluation", tags=["evaluation"])


class OnlineEvaluateRecordRequest(BaseModel):
    force: bool = False


class OnlineEvaluateBatchRequest(BaseModel):
    knowledge_base_id: str | None = Field(default=None, max_length=64)
    generation_id: str | None = Field(default=None, max_length=64)
    feedback_type: Literal["helpful", "unhelpful", "none"] | None = None
    limit: int = Field(default=5, ge=1, le=20)
    only_unscored: bool = True


@router.get("/knowledge-bases")
async def list_evaluation_knowledge_bases(
    request: Request,
    _actor: AuthenticatedActor = Depends(require_admin_actor),
    session: AsyncSession = Depends(get_session),
) -> dict:
    return {"items": await EvaluationCenterService(session, _settings_artifact_dir(request)).list_kb_summaries()}


@router.get("/online/summary")
async def get_online_evaluation_summary(
    request: Request,
    knowledge_base_id: str | None = Query(None, max_length=64),
    generation_id: str | None = Query(None, max_length=64),
    days: int = Query(30, ge=1, le=365),
    _actor: AuthenticatedActor = Depends(require_admin_actor),
    session: AsyncSession = Depends(get_session),
) -> dict:
    service = OnlineEvaluationService(session, settings=_resolved_settings(request))
    try:
        return await service.get_summary(
            knowledge_base_id=knowledge_base_id,
            generation_id=generation_id,
            days=days,
        )
    except OnlineEvaluationValidationError as error:
        raise AppError("online_eval_invalid", str(error), status_code=422) from error


@router.get("/online/records")
async def list_online_evaluation_records(
    request: Request,
    knowledge_base_id: str | None = Query(None, max_length=64),
    generation_id: str | None = Query(None, max_length=64),
    answer_status: Literal["answered", "insufficient_evidence", "refused"] | None = Query(None),
    feedback_type: Literal["helpful", "unhelpful", "none"] | None = Query(None),
    eval_status: Literal["unscored", "completed", "failed"] | None = Query(None),
    verdict: Literal["pass", "warn", "fail"] | None = Query(None),
    days: int | None = Query(None, ge=1, le=365),
    offset: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=100),
    _actor: AuthenticatedActor = Depends(require_admin_actor),
    session: AsyncSession = Depends(get_session),
) -> dict:
    service = OnlineEvaluationService(session, settings=_resolved_settings(request))
    return await service.list_records(
        knowledge_base_id=knowledge_base_id,
        generation_id=generation_id,
        answer_status=answer_status,
        feedback_type=feedback_type,
        eval_status=eval_status,
        verdict=verdict,
        days=days,
        offset=offset,
        limit=limit,
    )


@router.post("/online/records/{record_id}/evaluate")
async def evaluate_online_record(
    record_id: str,
    request: Request,
    payload: OnlineEvaluateRecordRequest | None = Body(default=None),
    _actor: AuthenticatedActor = Depends(require_admin_actor),
    session: AsyncSession = Depends(get_session),
) -> dict:
    service = OnlineEvaluationService(session, settings=_resolved_settings(request))
    try:
        return await service.evaluate_record(
            record_id,
            trigger_mode="manual",
            force=bool(payload.force) if payload is not None else False,
        )
    except OnlineEvaluationNotFoundError as error:
        raise AppError("online_eval_not_found", "目标对话记录不存在。", status_code=404) from error
    except OnlineEvaluationConfigError as error:
        raise AppError("online_eval_not_configured", str(error), status_code=400) from error


@router.post("/online/evaluate-batch")
async def evaluate_online_batch(
    payload: OnlineEvaluateBatchRequest,
    request: Request,
    _actor: AuthenticatedActor = Depends(require_admin_actor),
    session: AsyncSession = Depends(get_session),
) -> dict:
    service = OnlineEvaluationService(session, settings=_resolved_settings(request))
    try:
        return await service.evaluate_batch(
            knowledge_base_id=payload.knowledge_base_id,
            generation_id=payload.generation_id,
            feedback_type=payload.feedback_type,
            limit=payload.limit,
            only_unscored=payload.only_unscored,
        )
    except OnlineEvaluationConfigError as error:
        raise AppError("online_eval_not_configured", str(error), status_code=400) from error
    except OnlineEvaluationValidationError as error:
        raise AppError("online_eval_invalid", str(error), status_code=422) from error


@router.get("/knowledge-bases/{kb_id}")
async def get_evaluation_dashboard(
    kb_id: str,
    request: Request,
    generation_id: str | None = Query(None, max_length=64),
    compare_generation_id: str | None = Query(None, max_length=64),
    _actor: AuthenticatedActor = Depends(require_admin_actor),
    session: AsyncSession = Depends(get_session),
) -> dict:
    service = EvaluationCenterService(session, _settings_artifact_dir(request))
    try:
        return await service.get_dashboard(kb_id, generation_id, compare_generation_id)
    except EvaluationCenterError as error:
        raise AppError(error.code, error.message, status_code=404) from error


def _resolved_settings(request: Request):
    return getattr(request.app.state, "resolved_settings", None)


def _settings_artifact_dir(request: Request):
    resolved = _resolved_settings(request)
    if resolved is not None:
        return resolved.validation_artifact_dir
    return _artifact_dir()


def _artifact_dir():
    # Keep the read-only dashboard independent of model credentials.  The API
    # may be started for diagnostics before a full Settings object is resolved.
    import os
    from pathlib import Path

    from industrial_rag.config import PROJECT_ROOT

    raw = os.environ.get("VALIDATION_ARTIFACT_DIR")
    path = Path(raw) if raw else PROJECT_ROOT / "artifacts" / "validation-runs"
    return path if path.is_absolute() else PROJECT_ROOT / path
