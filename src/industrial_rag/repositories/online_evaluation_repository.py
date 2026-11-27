"""Persistence repository for online answer evaluation records."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import Select, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from industrial_rag.db.models import AnswerFeedbackRecord, OnlineEvaluationRecord


class OnlineEvaluationRepository:
    """Read and write online AI evaluation records joined with answer snapshots."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_feedback_by_id(self, record_id: str) -> AnswerFeedbackRecord | None:
        result = await self._session.execute(
            select(AnswerFeedbackRecord).where(AnswerFeedbackRecord.id == record_id)
        )
        return result.scalar_one_or_none()

    async def get_feedback_by_request_id(self, request_id: str) -> AnswerFeedbackRecord | None:
        result = await self._session.execute(
            select(AnswerFeedbackRecord).where(AnswerFeedbackRecord.request_id == request_id)
        )
        return result.scalar_one_or_none()

    async def get_by_feedback_id(self, feedback_record_id: str) -> OnlineEvaluationRecord | None:
        result = await self._session.execute(
            select(OnlineEvaluationRecord).where(
                OnlineEvaluationRecord.feedback_record_id == feedback_record_id
            )
        )
        return result.scalar_one_or_none()

    async def upsert_evaluation(
        self,
        *,
        feedback: AnswerFeedbackRecord,
        status: str,
        trigger_mode: str,
        judge_model: str | None,
        faithfulness_score: float | None = None,
        answer_relevance_score: float | None = None,
        citation_support_score: float | None = None,
        overall_score: float | None = None,
        verdict: str | None = None,
        rationale: str | None = None,
        error_message: str | None = None,
        evaluated_at: datetime | None = None,
    ) -> OnlineEvaluationRecord:
        existing = await self.get_by_feedback_id(feedback.id)
        now = datetime.now(UTC)
        if existing is not None:
            existing.knowledge_base_id = feedback.knowledge_base_id
            existing.generation_id = feedback.generation_id
            existing.status = status
            existing.trigger_mode = trigger_mode
            existing.judge_model = judge_model
            existing.faithfulness_score = faithfulness_score
            existing.answer_relevance_score = answer_relevance_score
            existing.citation_support_score = citation_support_score
            existing.overall_score = overall_score
            existing.verdict = verdict
            existing.rationale = rationale
            existing.error_message = error_message
            existing.evaluated_at = evaluated_at
            existing.updated_at = now
            await self._session.flush()
            return existing

        record = OnlineEvaluationRecord(
            feedback_record_id=feedback.id,
            request_id=feedback.request_id,
            knowledge_base_id=feedback.knowledge_base_id,
            generation_id=feedback.generation_id,
            status=status,
            trigger_mode=trigger_mode,
            judge_model=judge_model,
            faithfulness_score=faithfulness_score,
            answer_relevance_score=answer_relevance_score,
            citation_support_score=citation_support_score,
            overall_score=overall_score,
            verdict=verdict,
            rationale=rationale,
            error_message=error_message,
            evaluated_at=evaluated_at,
            created_at=now,
            updated_at=now,
        )
        self._session.add(record)
        await self._session.flush()
        return record

    async def list_joined_for_summary(
        self,
        *,
        knowledge_base_id: str | None = None,
        generation_id: str | None = None,
        created_from: datetime | None = None,
    ) -> list[tuple[AnswerFeedbackRecord, OnlineEvaluationRecord | None]]:
        filters = _build_filters(
            knowledge_base_id=knowledge_base_id,
            generation_id=generation_id,
            created_from=created_from,
        )
        query = (
            select(AnswerFeedbackRecord, OnlineEvaluationRecord)
            .outerjoin(
                OnlineEvaluationRecord,
                OnlineEvaluationRecord.feedback_record_id == AnswerFeedbackRecord.id,
            )
            .where(*filters)
            .order_by(AnswerFeedbackRecord.created_at.desc())
        )
        rows = (await self._session.execute(query)).all()
        return [(row[0], row[1]) for row in rows]

    async def list_joined_filtered(
        self,
        *,
        knowledge_base_id: str | None = None,
        generation_id: str | None = None,
        answer_status: str | None = None,
        feedback_type: str | None = None,
        eval_status: str | None = None,
        verdict: str | None = None,
        created_from: datetime | None = None,
        offset: int = 0,
        limit: int = 20,
    ) -> tuple[list[tuple[AnswerFeedbackRecord, OnlineEvaluationRecord | None]], int]:
        filters = _build_filters(
            knowledge_base_id=knowledge_base_id,
            generation_id=generation_id,
            answer_status=answer_status,
            feedback_type=feedback_type,
            eval_status=eval_status,
            verdict=verdict,
            created_from=created_from,
        )
        base_select: Select = (
            select(AnswerFeedbackRecord, OnlineEvaluationRecord)
            .outerjoin(
                OnlineEvaluationRecord,
                OnlineEvaluationRecord.feedback_record_id == AnswerFeedbackRecord.id,
            )
            .where(*filters)
            .order_by(AnswerFeedbackRecord.created_at.desc())
        )
        rows = (await self._session.execute(base_select.offset(offset).limit(limit))).all()
        total_query = (
            select(func.count(AnswerFeedbackRecord.id))
            .select_from(AnswerFeedbackRecord)
            .outerjoin(
                OnlineEvaluationRecord,
                OnlineEvaluationRecord.feedback_record_id == AnswerFeedbackRecord.id,
            )
            .where(*filters)
        )
        total = int((await self._session.execute(total_query)).scalar_one())
        return [(row[0], row[1]) for row in rows], total

    async def list_batch_candidates(
        self,
        *,
        knowledge_base_id: str | None = None,
        generation_id: str | None = None,
        feedback_type: str | None = None,
        only_unscored: bool = True,
        limit: int = 5,
    ) -> list[AnswerFeedbackRecord]:
        filters = _build_filters(
            knowledge_base_id=knowledge_base_id,
            generation_id=generation_id,
            feedback_type=feedback_type,
        )
        if only_unscored:
            filters.append(
                or_(
                    OnlineEvaluationRecord.id.is_(None),
                    OnlineEvaluationRecord.status != "completed",
                )
            )
        query = (
            select(AnswerFeedbackRecord)
            .outerjoin(
                OnlineEvaluationRecord,
                OnlineEvaluationRecord.feedback_record_id == AnswerFeedbackRecord.id,
            )
            .where(*filters)
            .order_by(AnswerFeedbackRecord.created_at.desc())
            .limit(limit)
        )
        return list((await self._session.execute(query)).scalars().all())


def _build_filters(
    *,
    knowledge_base_id: str | None = None,
    generation_id: str | None = None,
    answer_status: str | None = None,
    feedback_type: str | None = None,
    eval_status: str | None = None,
    verdict: str | None = None,
    created_from: datetime | None = None,
) -> list:
    filters: list = []
    if knowledge_base_id is not None:
        filters.append(AnswerFeedbackRecord.knowledge_base_id == knowledge_base_id)
    if generation_id is not None:
        filters.append(AnswerFeedbackRecord.generation_id == generation_id)
    if answer_status is not None:
        filters.append(AnswerFeedbackRecord.answer_status == answer_status)
    if feedback_type is not None:
        if feedback_type == "none":
            filters.append(AnswerFeedbackRecord.feedback_type.is_(None))
        else:
            filters.append(AnswerFeedbackRecord.feedback_type == feedback_type)
    if eval_status == "unscored":
        filters.append(OnlineEvaluationRecord.id.is_(None))
    elif eval_status in {"completed", "failed"}:
        filters.append(OnlineEvaluationRecord.status == eval_status)
    if verdict is not None:
        filters.append(OnlineEvaluationRecord.verdict == verdict)
    if created_from is not None:
        filters.append(AnswerFeedbackRecord.created_at >= created_from)
    return filters
