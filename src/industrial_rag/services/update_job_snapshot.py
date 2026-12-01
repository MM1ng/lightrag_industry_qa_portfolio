"""Immutable, canonical execution-input snapshots for UpdateJob runtime work."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from industrial_rag.config import Settings

_REQUIRED_BY_OPERATION = {
    "add": ("source",),
    "replace": ("source", "target", "replacement"),
    "delete": ("target",),
    "reparse": ("source", "target", "configuration"),
    # A KB without an active generation is a valid reindex baseline.  The
    # explicit null is part of the snapshot and therefore its digest; only the
    # accepted document set and runtime configuration must be present.
    "reindex": ("configuration", "document_bindings"),
}


def snapshot_document(document: Any) -> dict[str, Any]:
    """Capture the document fields that define an accepted update input."""
    return {
        "document_id": document.id,
        "version": document.version,
        "source_hash": document.file_hash,
        "stored_file_name": document.stored_file_name,
    }


def snapshot_configuration(knowledge_base: Any) -> dict[str, Any]:
    """Capture parser, chunking, and embedding configuration at acceptance time."""
    return {
        "parser": knowledge_base.parser_name,
        "parser_version": knowledge_base.parser_version,
        "chunking_strategy": knowledge_base.chunking_strategy,
        "chunking_version": knowledge_base.chunking_version,
        "embedding_model": knowledge_base.embedding_model,
        "embedding_dimension": knowledge_base.embedding_dimension,
    }


def snapshot_base(generation: Any | None) -> dict[str, Any] | None:
    """Capture the immutable identity of an active base generation."""
    if generation is None:
        return None
    return {"generation_id": generation.id, "manifest_hash": generation.document_manifest_hash}


def _canonical_bytes(value: dict[str, Any]) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )


def build_input_snapshot(
    *,
    operation: str,
    knowledge_base_id: str,
    base_generation: dict[str, Any] | None,
    configuration: dict[str, Any] | None,
    source: dict[str, Any] | None = None,
    target: dict[str, Any] | None = None,
    replacement: dict[str, Any] | None = None,
    document_bindings: list[dict[str, Any]] | None = None,
    strategy_config_snapshot: Mapping[str, Any] | None = None,
    source_generation_id: str | None = None,
    bootstrap: bool = False,
) -> dict[str, Any]:
    """Build a versioned immutable execution intent and its semantic digest."""
    if operation not in _REQUIRED_BY_OPERATION:
        raise ValueError(f"unsupported snapshot operation: {operation}")
    if not knowledge_base_id:
        raise ValueError("knowledge_base_id is required")
    use_v2 = (
        strategy_config_snapshot is not None
        or source_generation_id is not None
        or bootstrap
    )
    values: dict[str, Any] = {
        "schema_version": 2 if use_v2 else 1,
        "operation": operation,
        "knowledge_base_id": knowledge_base_id,
        "base_generation": base_generation,
        "configuration": configuration,
        "source": source,
        "target": target,
        "replacement": replacement,
        "document_bindings": document_bindings,
    }
    if use_v2:
        if strategy_config_snapshot is not None:
            values["strategy_config_snapshot"] = dict(strategy_config_snapshot)
        if source_generation_id is not None:
            values["source_generation_id"] = source_generation_id
        if bootstrap:
            values["bootstrap"] = True
    for key in _REQUIRED_BY_OPERATION[operation]:
        if values[key] in (None, [], {}):
            raise ValueError(f"{key} is required for {operation} snapshot")
    values["input_digest"] = hashlib.sha256(_canonical_bytes(values)).hexdigest()
    return values


@dataclass(frozen=True, slots=True)
class ResolvedJobExecutionConfig:
    """Authoritative config resolved from UpdateJob.checkpoint['input_snapshot']."""

    input_schema_mode: str  # "none" | "v1" | "v2"
    strategy_config_snapshot: dict[str, Any] | None
    declared_strategy_hash: str | None
    source_generation_id: str | None
    is_bootstrap: bool = False
    document_bindings: tuple[dict[str, Any], ...] = ()


def _freeze_bindings(raw_bindings: Any) -> tuple[dict[str, Any], ...]:
    if not isinstance(raw_bindings, list):
        return ()
    return tuple(dict(item) for item in raw_bindings if isinstance(item, Mapping))


def resolve_job_config_snapshot(
    job: Any,
    base_settings: Settings,
    kb: Any,
) -> ResolvedJobExecutionConfig:
    """Resolve and verify UpdateJob config across None / v1 / v2 input_snapshot modes."""
    from industrial_rag.services.generation_config import (
        declared_strategy_hash,
        validate_config_snapshot,
    )

    checkpoint = dict(getattr(job, "checkpoint", None) or {})
    input_snapshot = checkpoint.get("input_snapshot")
    db_snapshot = getattr(job, "strategy_config_snapshot", None)
    db_hash = getattr(job, "declared_strategy_hash", None)

    if input_snapshot is None:
        if db_snapshot is not None or db_hash is not None:
            raise ValueError("job derived config column populated while input_snapshot is None")
        return ResolvedJobExecutionConfig(
            input_schema_mode="none",
            strategy_config_snapshot=None,
            declared_strategy_hash=None,
            source_generation_id=None,
            is_bootstrap=False,
            document_bindings=(),
        )

    if not isinstance(input_snapshot, Mapping):
        raise ValueError("checkpoint.input_snapshot must be an object")

    recorded_digest = input_snapshot.get("input_digest")
    without_digest = {k: v for k, v in input_snapshot.items() if k != "input_digest"}
    if recorded_digest and hashlib.sha256(_canonical_bytes(without_digest)).hexdigest() != recorded_digest:
        raise ValueError("checkpoint.input_snapshot digest verification failed")

    schema_version = int(input_snapshot.get("schema_version") or 1)
    source_generation_id = (
        str(input_snapshot["source_generation_id"])
        if input_snapshot.get("source_generation_id")
        else None
    )
    bindings = _freeze_bindings(input_snapshot.get("document_bindings"))
    if schema_version == 1:
        if db_snapshot is not None or db_hash is not None:
            raise ValueError("v1 input_snapshot cannot carry derived v2 config columns")
        if input_snapshot.get("bootstrap"):
            raise ValueError("v1 input_snapshot cannot carry bootstrap flag")
        return ResolvedJobExecutionConfig(
            input_schema_mode="v1",
            strategy_config_snapshot=None,
            declared_strategy_hash=None,
            source_generation_id=None,
            is_bootstrap=False,
            document_bindings=bindings,
        )

    if schema_version != 2:
        raise ValueError(f"unsupported input_snapshot schema_version: {schema_version}")

    raw_bootstrap = input_snapshot.get("bootstrap")
    if raw_bootstrap is not None and not isinstance(raw_bootstrap, bool):
        raise ValueError("checkpoint.input_snapshot.bootstrap must be a boolean")
    is_bootstrap = bool(raw_bootstrap)

    raw_cfg = input_snapshot.get("strategy_config_snapshot")
    if raw_cfg is None:
        if db_snapshot is not None or db_hash is not None:
            raise ValueError("v2 input_snapshot missing strategy_config_snapshot while derived column exists")
        return ResolvedJobExecutionConfig(
            input_schema_mode="v2",
            strategy_config_snapshot=None,
            declared_strategy_hash=None,
            source_generation_id=source_generation_id,
            is_bootstrap=is_bootstrap,
            document_bindings=bindings,
        )

    canonical_cfg = validate_config_snapshot(raw_cfg)
    computed_hash = declared_strategy_hash(canonical_cfg)
    if db_snapshot is not None:
        canonical_db = validate_config_snapshot(db_snapshot)
        if canonical_db != canonical_cfg:
            raise ValueError("UpdateJob.strategy_config_snapshot disagrees with checkpoint.input_snapshot")
    if db_hash is not None and db_hash != computed_hash:
        raise ValueError("UpdateJob.declared_strategy_hash disagrees with checkpoint.input_snapshot")

    return ResolvedJobExecutionConfig(
        input_schema_mode="v2",
        strategy_config_snapshot=canonical_cfg,
        declared_strategy_hash=computed_hash,
        source_generation_id=source_generation_id,
        is_bootstrap=is_bootstrap,
        document_bindings=bindings,
    )
