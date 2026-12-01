"""Persistence operations for incremental update jobs."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import exists, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from industrial_rag.db.models import (
    KBOperationLease,
    ParsedArtifactReference,
    UpdateJob,
    UpdateJobStatus,
)


class UpdateJobRepository:
    """Async CRUD for UpdateJob rows."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, **values: Any) -> UpdateJob:
        job = UpdateJob(**values)
        self._session.add(job)
        await self._session.flush()
        return job

    async def get(self, job_id: str) -> UpdateJob | None:
        return await self._session.get(UpdateJob, job_id)

    async def get_by_kb_and_id(self, kb_id: str, job_id: str) -> UpdateJob | None:
        statement = select(UpdateJob).where(
            UpdateJob.id == job_id, UpdateJob.knowledge_base_id == kb_id
        )
        result = await self._session.execute(statement)
        return result.scalars().first()

    async def list_by_kb(
        self,
        kb_id: str,
        *,
        offset: int = 0,
        limit: int = 50,
    ) -> list[UpdateJob]:
        statement = (
            select(UpdateJob)
            .where(UpdateJob.knowledge_base_id == kb_id)
            .order_by(UpdateJob.created_at.desc())
            .offset(offset)
            .limit(limit)
        )
        result = await self._session.execute(statement)
        return list(result.scalars().all())

    async def find_active_for_kb(self, kb_id: str) -> UpdateJob | None:
        """Return the newest in-flight update job for a KB (serial guard)."""
        statement = (
            select(UpdateJob)
            .where(
                UpdateJob.knowledge_base_id == kb_id,
                UpdateJob.status.in_(
                    [
                        UpdateJobStatus.pending,
                        UpdateJobStatus.claimed,
                        UpdateJobStatus.running,
                        UpdateJobStatus.building,
                        UpdateJobStatus.validating,
                        UpdateJobStatus.recovery_required,
                    ]
                ),
            )
            .order_by(UpdateJob.created_at.desc())
            .limit(1)
        )
        result = await self._session.execute(statement)
        return result.scalars().first()

    async def find_ready_for_kb(self, kb_id: str) -> UpdateJob | None:
        """Return an unpromoted ready update job for a KB, if any."""
        statement = (
            select(UpdateJob)
            .where(
                UpdateJob.knowledge_base_id == kb_id,
                UpdateJob.status == UpdateJobStatus.ready,
            )
            .order_by(UpdateJob.created_at.desc())
            .limit(1)
        )
        result = await self._session.execute(statement)
        return result.scalars().first()

    async def find_by_candidate(self, candidate_generation_id: str) -> UpdateJob | None:
        statement = select(UpdateJob).where(
            UpdateJob.candidate_generation_id == candidate_generation_id
        )
        result = await self._session.execute(statement)
        return result.scalars().first()

    async def update(self, job_id: str, **values: Any) -> UpdateJob | None:
        job = await self.get(job_id)
        if job is None:
            return None
        for key, val in values.items():
            if hasattr(job, key):
                setattr(job, key, val)
        job.updated_at = datetime.now(tz=UTC)
        await self._session.flush()
        return job

    async def claim_next(
        self,
        *,
        worker_id: str,
        lease_token: str,
        fencing_token: int,
        now: datetime,
        lease_expires_at: datetime,
    ) -> UpdateJob | None:
        """Atomically claim one pending or recovery-required job."""
        eligible_statuses = [
            UpdateJobStatus.pending,
            UpdateJobStatus.recovery_required,
        ]
        candidate_id = (
            select(UpdateJob.id)
            .where(
                UpdateJob.status.in_(eligible_statuses),
                UpdateJob.attempt < UpdateJob.max_attempts,
            )
            .order_by(UpdateJob.created_at.asc(), UpdateJob.id.asc())
            .limit(1)
            .scalar_subquery()
        )
        statement = (
            update(UpdateJob)
            .where(
                UpdateJob.id == candidate_id,
                UpdateJob.status.in_(eligible_statuses),
            )
            .values(
                status=UpdateJobStatus.claimed,
                worker_id=worker_id,
                lease_token=lease_token,
                fencing_token=fencing_token,
                claimed_at=now,
                heartbeat_at=now,
                lease_expires_at=lease_expires_at,
                attempt=UpdateJob.attempt + 1,
                current_stage="claimed",
                updated_at=now,
            )
            .returning(UpdateJob)
        )
        result = await self._session.execute(statement)
        job = result.scalar_one_or_none()
        await self._session.commit()
        return job

    async def next_eligible(self) -> UpdateJob | None:
        statement = (
            select(UpdateJob)
            .where(
                UpdateJob.status.in_(
                    [UpdateJobStatus.pending, UpdateJobStatus.recovery_required]
                ),
                UpdateJob.attempt < UpdateJob.max_attempts,
            )
            .order_by(UpdateJob.created_at.asc(), UpdateJob.id.asc())
            .limit(1)
        )
        return (await self._session.execute(statement)).scalars().first()

    async def list_recoverable_ids(self) -> list[str]:
        statement = (
            select(UpdateJob.id)
            .where(
                UpdateJob.status.in_(
                    [UpdateJobStatus.pending, UpdateJobStatus.recovery_required]
                ),
                UpdateJob.attempt < UpdateJob.max_attempts,
            )
            .order_by(UpdateJob.created_at.asc(), UpdateJob.id.asc())
        )
        return list((await self._session.execute(statement)).scalars().all())

    async def claim_specific(
        self,
        job_id: str,
        *,
        worker_id: str,
        lease_token: str,
        fencing_token: int,
        now: datetime,
        lease_expires_at: datetime,
    ) -> UpdateJob | None:
        statement = (
            update(UpdateJob)
            .where(
                UpdateJob.id == job_id,
                UpdateJob.status.in_(
                    [UpdateJobStatus.pending, UpdateJobStatus.recovery_required]
                ),
                UpdateJob.attempt < UpdateJob.max_attempts,
            )
            .values(
                status=UpdateJobStatus.claimed,
                worker_id=worker_id,
                lease_token=lease_token,
                fencing_token=fencing_token,
                claimed_at=now,
                heartbeat_at=now,
                lease_expires_at=lease_expires_at,
                attempt=UpdateJob.attempt + 1,
                current_stage="claimed",
                updated_at=now,
            )
            .returning(UpdateJob)
        )
        result = await self._session.execute(statement)
        job = result.scalar_one_or_none()
        await self._session.commit()
        return job

    async def heartbeat_claim(
        self,
        job_id: str,
        *,
        worker_id: str,
        lease_token: str,
        fencing_token: int,
        now: datetime,
        lease_expires_at: datetime,
    ) -> bool:
        statement = (
            update(UpdateJob)
            .where(
                UpdateJob.id == job_id,
                UpdateJob.worker_id == worker_id,
                UpdateJob.lease_token == lease_token,
                UpdateJob.fencing_token == fencing_token,
                UpdateJob.lease_expires_at > now,
                UpdateJob.status.in_(
                    [
                        UpdateJobStatus.claimed,
                        UpdateJobStatus.running,
                        UpdateJobStatus.building,
                        UpdateJobStatus.validating,
                    ]
                ),
            )
            .values(
                heartbeat_at=now,
                lease_expires_at=lease_expires_at,
                updated_at=now,
            )
            .execution_options(synchronize_session=False)
        )
        result = await self._session.execute(statement)
        await self._session.commit()
        return result.rowcount == 1

    async def save_checkpoint(
        self,
        job_id: str,
        *,
        knowledge_base_id: str,
        worker_id: str,
        lease_token: str,
        fencing_token: int,
        attempt: int,
        checkpoint: dict[str, Any],
        status: UpdateJobStatus,
        now: datetime,
    ) -> bool:
        existing_row = await self._session.execute(
            select(UpdateJob.checkpoint).where(
                UpdateJob.id == job_id,
                UpdateJob.knowledge_base_id == knowledge_base_id,
            )
        )
        raw_existing_checkpoint = existing_row.scalar_one_or_none()
        existing_checkpoint = dict(raw_existing_checkpoint or {}) if raw_existing_checkpoint is not None else {}
        existing_snapshot = existing_checkpoint.get("input_snapshot")
        supplied_snapshot = checkpoint.get("input_snapshot")
        if existing_snapshot is not None and supplied_snapshot not in (None, existing_snapshot):
            raise ValueError("input_snapshot is immutable once an UpdateJob is accepted")
        existing_reference = existing_checkpoint.get("parsed_artifact_reference")
        supplied_reference = checkpoint.get("parsed_artifact_reference")
        if existing_reference is not None and supplied_reference not in (None, existing_reference):
            raise ValueError("parsed_artifact_reference is immutable within an attempt")
        existing_references = existing_checkpoint.get("parsed_artifact_references")
        supplied_references = checkpoint.get("parsed_artifact_references")
        if isinstance(existing_references, dict) and supplied_references is not None:
            if not isinstance(supplied_references, dict):
                raise ValueError("parsed_artifact_references must be a mapping")
            for doc_id, ref_val in existing_references.items():
                if (
                    isinstance(ref_val, dict)
                    and ref_val.get("attempt") == attempt
                    and doc_id in supplied_references
                    and supplied_references[doc_id] != ref_val
                ):
                    raise ValueError("parsed_artifact_references entry is immutable within an attempt")
        merged_checkpoint = {**existing_checkpoint, **checkpoint}
        if existing_snapshot is not None:
            merged_checkpoint["input_snapshot"] = existing_snapshot
        if existing_reference is not None:
            merged_checkpoint["parsed_artifact_reference"] = existing_reference
        if isinstance(existing_references, dict):
            preserved_refs = dict(supplied_references) if isinstance(supplied_references, dict) else {}
            for doc_id, ref_val in existing_references.items():
                if isinstance(ref_val, dict) and ref_val.get("attempt") == attempt:
                    preserved_refs[doc_id] = ref_val
                else:
                    preserved_refs.setdefault(doc_id, ref_val)
            merged_checkpoint["parsed_artifact_references"] = preserved_refs
        statement = (
            update(UpdateJob)
            .where(
                UpdateJob.id == job_id,
                UpdateJob.knowledge_base_id == knowledge_base_id,
                UpdateJob.worker_id == worker_id,
                UpdateJob.lease_token == lease_token,
                UpdateJob.fencing_token == fencing_token,
                UpdateJob.attempt == attempt,
                UpdateJob.lease_expires_at > now,
                exists(select(KBOperationLease.knowledge_base_id).where(
                    KBOperationLease.knowledge_base_id == knowledge_base_id,
                    KBOperationLease.lock_owner == worker_id,
                    KBOperationLease.lease_token == lease_token,
                    KBOperationLease.fencing_token == fencing_token,
                    KBOperationLease.expires_at > now,
                )),
                UpdateJob.status.in_(
                    [
                        UpdateJobStatus.claimed,
                        UpdateJobStatus.running,
                        UpdateJobStatus.building,
                        UpdateJobStatus.validating,
                    ]
                ),
            )
            .values(
                checkpoint=merged_checkpoint,
                status=status,
                current_stage=str(merged_checkpoint.get("stage") or status.value),
                heartbeat_at=now,
                updated_at=now,
            )
            .execution_options(synchronize_session=False)
        )
        result = await self._session.execute(statement)
        await self._session.commit()
        return result.rowcount == 1

    async def register_parsed_artifact_reference(
        self,
        job_id: str,
        *,
        worker_id: str,
        lease_token: str,
        fencing_token: int,
        attempt: int,
        reference: ParsedArtifactReference,
        now: datetime,
        multi_document: bool = False,
    ) -> bool:
        """Fenced, additive checkpoint registration for an attempt-owned parse."""
        if (reference.job_id, reference.knowledge_base_id, reference.attempt) != (
            job_id,
            reference.knowledge_base_id,
            attempt,
        ):
            raise ValueError("parsed artifact reference does not belong to this claim")
        existing_row = await self._session.execute(
            select(UpdateJob.checkpoint).where(
                UpdateJob.id == job_id,
                UpdateJob.knowledge_base_id == reference.knowledge_base_id,
            )
        )
        raw_existing = existing_row.first()
        if raw_existing is None:
            return False
        checkpoint = dict(raw_existing[0] or {})
        serialized = reference.to_checkpoint()
        if multi_document:
            raw_refs = checkpoint.get("parsed_artifact_references")
            refs: dict[str, Any] = dict(raw_refs) if isinstance(raw_refs, dict) else {}
            prior = refs.get(reference.document_id)
            if prior is not None and prior.get("attempt") == attempt and prior != serialized:
                raise ValueError("parsed artifact reference is immutable for an attempt")
            refs[reference.document_id] = serialized
            checkpoint["parsed_artifact_references"] = refs
        else:
            prior = checkpoint.get("parsed_artifact_reference")
            if prior is not None and prior.get("attempt") == attempt and prior != serialized:
                raise ValueError("parsed artifact reference is immutable for an attempt")
            checkpoint["parsed_artifact_reference"] = serialized
        current_lease = exists(
            select(KBOperationLease.knowledge_base_id).where(
                KBOperationLease.knowledge_base_id == reference.knowledge_base_id,
                KBOperationLease.lock_owner == worker_id,
                KBOperationLease.lease_token == lease_token,
                KBOperationLease.fencing_token == fencing_token,
                KBOperationLease.expires_at > now,
            )
        )
        statement = (
            update(UpdateJob)
            .where(
                UpdateJob.id == job_id,
                UpdateJob.knowledge_base_id == reference.knowledge_base_id,
                UpdateJob.worker_id == worker_id,
                UpdateJob.lease_token == lease_token,
                UpdateJob.fencing_token == fencing_token,
                UpdateJob.attempt == attempt,
                UpdateJob.lease_expires_at > now,
                current_lease,
                UpdateJob.status.in_(
                    [UpdateJobStatus.claimed, UpdateJobStatus.running, UpdateJobStatus.building]
                ),
            )
            .values(checkpoint=checkpoint, heartbeat_at=now, updated_at=now)
            .execution_options(synchronize_session=False)
        )
        result = await self._session.execute(statement)
        await self._session.commit()
        return result.rowcount == 1

    async def mark_succeeded_fenced(
        self,
        job_id: str,
        *,
        knowledge_base_id: str,
        worker_id: str,
        lease_token: str,
        fencing_token: int,
        attempt: int,
        result: dict[str, Any],
        now: datetime,
    ) -> bool:
        """Persist success only while the exact claimant still owns the KB lease."""
        current_lease = exists(
            select(KBOperationLease.knowledge_base_id).where(
                KBOperationLease.knowledge_base_id == knowledge_base_id,
                KBOperationLease.lock_owner == worker_id,
                KBOperationLease.lease_token == lease_token,
                KBOperationLease.fencing_token == fencing_token,
                KBOperationLease.expires_at > now,
            )
        )
        statement = (
            update(UpdateJob)
            .where(
                UpdateJob.id == job_id,
                UpdateJob.knowledge_base_id == knowledge_base_id,
                UpdateJob.worker_id == worker_id,
                UpdateJob.lease_token == lease_token,
                UpdateJob.fencing_token == fencing_token,
                UpdateJob.attempt == attempt,
                UpdateJob.lease_expires_at > now,
                current_lease,
                UpdateJob.status.in_(
                    [
                        UpdateJobStatus.claimed,
                        UpdateJobStatus.running,
                        UpdateJobStatus.validating,
                    ]
                ),
            )
            .values(
                status=UpdateJobStatus.succeeded,
                current_stage="succeeded",
                result=result,
                finished_at=now,
                heartbeat_at=now,
                lease_expires_at=None,
                updated_at=now,
            )
            .execution_options(synchronize_session=False)
        )
        changed = await self._session.execute(statement)
        await self._session.commit()
        return changed.rowcount == 1

    async def mark_expired_for_recovery(self, *, now: datetime) -> list[str]:
        statement = (
            update(UpdateJob)
            .where(
                UpdateJob.status.in_(
                    [
                        UpdateJobStatus.claimed,
                        UpdateJobStatus.running,
                        UpdateJobStatus.building,
                        UpdateJobStatus.validating,
                    ]
                ),
                UpdateJob.lease_expires_at.is_not(None),
                UpdateJob.lease_expires_at <= now,
            )
            .values(
                status=UpdateJobStatus.recovery_required,
                current_stage="recovery_required",
                worker_id=None,
                lease_token=None,
                fencing_token=None,
                claimed_at=None,
                heartbeat_at=None,
                lease_expires_at=None,
                updated_at=now,
            )
            .execution_options(synchronize_session=False)
            .returning(UpdateJob.id)
        )
        result = await self._session.execute(statement)
        job_ids = list(result.scalars().all())
        await self._session.commit()
        return job_ids

    async def mark_building(self, job_id: str, candidate_generation_id: str) -> UpdateJob | None:
        return await self.update(
            job_id,
            status=UpdateJobStatus.building,
            candidate_generation_id=candidate_generation_id,
            started_at=datetime.now(tz=UTC),
            current_stage="building_candidate",
        )

    async def mark_building_fenced(
        self,
        job_id: str,
        *,
        worker_id: str,
        lease_token: str,
        fencing_token: int,
        attempt: int,
        candidate_generation_id: str,
        now: datetime,
    ) -> bool:
        """Bind a candidate only while the exact persisted claimant remains current."""
        statement = (
            update(UpdateJob)
            .where(
                UpdateJob.id == job_id,
                UpdateJob.worker_id == worker_id,
                UpdateJob.lease_token == lease_token,
                UpdateJob.fencing_token == fencing_token,
                UpdateJob.attempt == attempt,
                UpdateJob.lease_expires_at > now,
                UpdateJob.status.in_([UpdateJobStatus.claimed, UpdateJobStatus.running]),
            )
            .values(
                status=UpdateJobStatus.building,
                candidate_generation_id=candidate_generation_id,
                started_at=now,
                current_stage="building_candidate",
                heartbeat_at=now,
                updated_at=now,
            )
            .execution_options(synchronize_session=False)
        )
        changed = await self._session.execute(statement)
        await self._session.commit()
        return changed.rowcount == 1

    async def mark_ready(self, job_id: str, result: dict | None = None) -> UpdateJob | None:
        values: dict[str, Any] = {
            "status": UpdateJobStatus.ready,
            "current_stage": "candidate_ready",
        }
        if result is not None:
            values["result"] = result
        return await self.update(job_id, **values)

    async def mark_promoted(self, job_id: str, approved_by: str | None = None) -> UpdateJob | None:
        return await self.update(
            job_id,
            status=UpdateJobStatus.promoted,
            current_stage="promoted",
            approved_by=approved_by or "api",
            finished_at=datetime.now(tz=UTC),
        )

    async def mark_failed(
        self,
        job_id: str,
        *,
        error_code: str | None = None,
        sanitized_error_message: str | None = None,
    ) -> UpdateJob | None:
        return await self.update(
            job_id,
            status=UpdateJobStatus.failed,
            current_stage="failed",
            error_code=error_code,
            sanitized_error_message=sanitized_error_message,
            finished_at=datetime.now(tz=UTC),
        )

    async def mark_failed_fenced(
        self,
        job_id: str,
        *,
        knowledge_base_id: str,
        worker_id: str,
        lease_token: str,
        fencing_token: int,
        attempt: int,
        error_code: str | None,
        sanitized_error_message: str | None,
        now: datetime,
    ) -> bool:
        """Persist failure only while the exact job claimant still owns the KB lease."""
        current_lease = exists(
            select(KBOperationLease.knowledge_base_id).where(
                KBOperationLease.knowledge_base_id == knowledge_base_id,
                KBOperationLease.lock_owner == worker_id,
                KBOperationLease.lease_token == lease_token,
                KBOperationLease.fencing_token == fencing_token,
                KBOperationLease.expires_at > now,
            )
        )
        statement = (
            update(UpdateJob)
            .where(
                UpdateJob.id == job_id,
                UpdateJob.knowledge_base_id == knowledge_base_id,
                UpdateJob.worker_id == worker_id,
                UpdateJob.lease_token == lease_token,
                UpdateJob.fencing_token == fencing_token,
                UpdateJob.attempt == attempt,
                UpdateJob.lease_expires_at > now,
                current_lease,
            )
            .values(
                status=UpdateJobStatus.failed,
                current_stage="failed",
                error_code=error_code,
                sanitized_error_message=sanitized_error_message,
                finished_at=now,
                heartbeat_at=now,
                updated_at=now,
            )
            .execution_options(synchronize_session=False)
        )
        changed = await self._session.execute(statement)
        await self._session.commit()
        return changed.rowcount == 1

    async def request_cancel(
        self,
        kb_id: str,
        job_id: str,
        *,
        actor: str,
        now: datetime,
    ) -> bool:
        """Persist non-blocking in-flight cancellation intent even while build holds the KB lease."""
        statement = (
            update(UpdateJob)
            .where(
                UpdateJob.id == job_id,
                UpdateJob.knowledge_base_id == kb_id,
                UpdateJob.status.notin_(
                    [
                        UpdateJobStatus.promoted,
                        UpdateJobStatus.rolled_back,
                        UpdateJobStatus.cancelled,
                    ]
                ),
            )
            .values(
                cancel_requested_at=func.coalesce(UpdateJob.cancel_requested_at, now),
                approved_by=actor,
                updated_at=now,
            )
            .execution_options(synchronize_session=False)
        )
        changed = await self._session.execute(statement)
        return changed.rowcount == 1

    async def get_cancel_state(
        self,
        job_id: str,
    ) -> tuple[UpdateJobStatus | None, datetime | None]:
        """Fetch live cancel state bypassing ORM identity-map cache."""
        statement = select(UpdateJob.status, UpdateJob.cancel_requested_at).where(
            UpdateJob.id == job_id
        )
        row = (await self._session.execute(statement)).first()
        if row is None:
            return None, None
        return row[0], row[1]

    async def mark_cancelled_fenced(
        self,
        job_id: str,
        *,
        knowledge_base_id: str,
        worker_id: str,
        lease_token: str,
        fencing_token: int,
        attempt: int,
        actor: str | None,
        now: datetime,
    ) -> bool:
        """Persist cancelled status while the exact job claimant still owns the KB lease."""
        current_lease = exists(
            select(KBOperationLease.knowledge_base_id).where(
                KBOperationLease.knowledge_base_id == knowledge_base_id,
                KBOperationLease.lock_owner == worker_id,
                KBOperationLease.lease_token == lease_token,
                KBOperationLease.fencing_token == fencing_token,
                KBOperationLease.expires_at > now,
            )
        )
        statement = (
            update(UpdateJob)
            .where(
                UpdateJob.id == job_id,
                UpdateJob.knowledge_base_id == knowledge_base_id,
                UpdateJob.worker_id == worker_id,
                UpdateJob.lease_token == lease_token,
                UpdateJob.fencing_token == fencing_token,
                UpdateJob.attempt == attempt,
                UpdateJob.lease_expires_at > now,
                current_lease,
            )
            .values(
                status=UpdateJobStatus.cancelled,
                current_stage="cancelled",
                approved_by=actor or UpdateJob.approved_by,
                cancel_requested_at=func.coalesce(UpdateJob.cancel_requested_at, now),
                error_code="MINERU_JOB_CANCELLED",
                sanitized_error_message="Update job cancelled",
                finished_at=now,
                heartbeat_at=now,
                updated_at=now,
            )
            .execution_options(synchronize_session=False)
        )
        changed = await self._session.execute(statement)
        await self._session.commit()
        return changed.rowcount == 1
