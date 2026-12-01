"""Generation lifecycle API (Phase 9)."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from industrial_rag.auth import AuthenticatedActor, require_admin_actor
from industrial_rag.db.session import get_session
from industrial_rag.routers.schemas import (
    BootstrapGenerationRequest,
    GenerationActionResponse,
    GenerationRepublishRequest,
    GenerationRepublishResponse,
    GenerationSummary,
    GenerationValidateRequest,
    GenerationValidateResponse,
)
from industrial_rag.services.incremental_update_service import IncrementalUpdateService

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/v1/knowledge-bases/{kb_id}/generations", tags=["generations"]
)


def _summary(g: dict) -> GenerationSummary:
    return GenerationSummary(**g)


@router.get("", response_model=list[GenerationSummary])
async def list_generations(
    kb_id: str,
    _actor: AuthenticatedActor = Depends(require_admin_actor),
    session: AsyncSession = Depends(get_session),
) -> list[GenerationSummary]:
    svc = IncrementalUpdateService(session)
    return [_summary(g) for g in await svc.list_generations(kb_id)]


@router.get("/{generation_id}", response_model=GenerationSummary)
async def get_generation(
    kb_id: str,
    generation_id: str,
    _actor: AuthenticatedActor = Depends(require_admin_actor),
    session: AsyncSession = Depends(get_session),
) -> GenerationSummary:
    svc = IncrementalUpdateService(session)
    return _summary(await svc.get_generation(kb_id, generation_id))


@router.post("/{generation_id}/validate", response_model=GenerationValidateResponse)
async def validate_generation(
    kb_id: str,
    generation_id: str,
    request: Request,
    body: GenerationValidateRequest | None = None,
    actor: AuthenticatedActor = Depends(require_admin_actor),
    session: AsyncSession = Depends(get_session),
) -> GenerationValidateResponse:
    svc = IncrementalUpdateService(session)
    result = await svc.validate_generation(
        kb_id,
        generation_id,
        approved_by=actor.actor,
        suite_id=body.suite_id if body else None,
        suite_sha256=body.suite_sha256 if body else None,
    )
    return GenerationValidateResponse(**result)


@router.post("/{generation_id}/promote", response_model=GenerationActionResponse)
async def promote_generation(
    kb_id: str,
    generation_id: str,
    request: Request,
    actor: AuthenticatedActor = Depends(require_admin_actor),
    session: AsyncSession = Depends(get_session),
) -> GenerationActionResponse:
    svc = IncrementalUpdateService(session)
    result = await svc.promote_generation(
        kb_id,
        generation_id,
        approved_by=actor.actor,
    )
    runtime_manager = getattr(request.app.state, "runtime_manager", None)
    if runtime_manager is not None:
        await runtime_manager.evict_runtime(kb_id)
    return GenerationActionResponse(**result)


@router.post("/{generation_id}/rollback", response_model=GenerationActionResponse)
async def rollback_generation(
    kb_id: str,
    generation_id: str,
    request: Request,
    actor: AuthenticatedActor = Depends(require_admin_actor),
    session: AsyncSession = Depends(get_session),
) -> GenerationActionResponse:
    svc = IncrementalUpdateService(session)
    result = await svc.rollback_generation(
        kb_id,
        generation_id,
        approved_by=actor.actor,
    )
    runtime_manager = getattr(request.app.state, "runtime_manager", None)
    if runtime_manager is not None:
        await runtime_manager.evict_runtime(kb_id)
    return GenerationActionResponse(**result)


@router.post(
    "/{generation_id}/republish",
    status_code=202,
    response_model=GenerationRepublishResponse,
)
async def republish_generation(
    kb_id: str,
    generation_id: str,
    request: Request,
    body: GenerationRepublishRequest | None = None,
    actor: AuthenticatedActor = Depends(require_admin_actor),
    session: AsyncSession = Depends(get_session),
) -> GenerationRepublishResponse:
    svc = IncrementalUpdateService(session)
    result = await svc.reindex_kb(
        kb_id,
        source_generation_id=generation_id,
        candidate_config=body.candidate_config if body else None,
        request_id=getattr(request.state, "request_id", None),
        trace_id=getattr(request.state, "trace_id", None),
        created_by=actor.actor,
    )
    return GenerationRepublishResponse(**result)


@router.post(
    "/bootstrap",
    status_code=202,
    response_model=GenerationRepublishResponse,
)
async def bootstrap_generations(
    kb_id: str,
    request: Request,
    body: BootstrapGenerationRequest | None = None,
    actor: AuthenticatedActor = Depends(require_admin_actor),
    session: AsyncSession = Depends(get_session),
) -> GenerationRepublishResponse:
    svc = IncrementalUpdateService(session)
    result = await svc.bootstrap_kb(
        kb_id,
        candidate_config=body.candidate_config if body else None,
        execute=body.execute if body else True,
        idempotency_key=body.idempotency_key if body else None,
        request_id=getattr(request.state, "request_id", None),
        trace_id=getattr(request.state, "trace_id", None),
        created_by=actor.actor,
    )
    return GenerationRepublishResponse(**result)


@router.get("/{generation_id}/diff")
async def generation_diff(
    kb_id: str,
    generation_id: str,
    _actor: AuthenticatedActor = Depends(require_admin_actor),
    session: AsyncSession = Depends(get_session),
) -> dict:
    svc = IncrementalUpdateService(session)
    return await svc.generation_diff(kb_id, generation_id)
