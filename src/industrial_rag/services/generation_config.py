"""Versioned generation strategy config snapshot, hashing, and dual-side verification."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from industrial_rag.config import Settings
from industrial_rag.errors import AppError, AppErrorCode
from industrial_rag.structured_chunker import ChunkerConfig

CONFIG_SCHEMA_VERSION = 1

_ALLOWED_TOP_SECTIONS = frozenset({"config_schema_version", "parse", "chunking", "embedding", "query"})
_ALLOWED_PARSE_KEYS = frozenset({"parser_pipeline", "strict_parser_policy", "strict_parser_scope"})
_ALLOWED_PARSER_PIPELINES = frozenset({"pymupdf_v1", "mineru_structured_v1"})
_ALLOWED_STRICT_POLICIES = frozenset({"allow_fallback", "mineru_only"})
_ALLOWED_STRICT_SCOPES = frozenset({"changed_doc_only", "all_documents"})

_ALLOWED_CHUNKING_KEYS = frozenset(
    {
        "chunking_strategy",
        "chunking_version",
        "parent_target_tokens",
        "parent_max_tokens",
        "child_target_tokens",
        "child_min_tokens",
        "child_max_tokens",
        "child_overlap_tokens",
        "single_page_child_anchoring",
        "table_aware_chunking",
    }
)
_ALLOWED_EMBEDDING_KEYS = frozenset({"embedding_model", "embedding_dim", "chunk_token_size"})
_ALLOWED_QUERY_KEYS = frozenset(
    {
        "llm_model",
        "model_fallback_enabled",
        "llm_fallback_models",
        "llm_enable_thinking",
        "phase10b_query_mode",
        "phase10b_top_k",
        "phase10b_chunk_top_k",
        "sparse_retrieval_enabled",
        "sparse_top_k",
        "rrf_k",
        "reranker_enabled",
        "query_normalization_enabled",
        "answer_grounding_enabled",
        "evidence_selection_diversity_enabled",
        "evidence_completion_enabled",
        "evidence_completion_max",
        "support_validator_v2_enabled",
        "structured_generation_enabled",
        "supplemental_retrieval_enabled",
        "claim_citation_pruning_enabled",
        "grounding_false_negative_recovery_enabled",
        "coverage_aware_selection_enabled",
        "partial_generation_enabled",
        "structured_citation_output_enabled",
    }
)
_OPTIONAL_QUERY_KEYS = frozenset(
    {
        "procedure_retrieval_enabled",
        "toc_penalty_enabled",
        "bm25_doc_prefix_enabled",
        "procedure_max_linked_pages",
    }
)


class GenerationConfigIntegrityError(AppError):
    """Raised when DB and manifest frozen strategy snapshots disagree or are tampered."""

    def __init__(self, message: str) -> None:
        super().__init__(
            AppErrorCode.generation_invalid_state,
            message,
            status_code=409,
        )


def declared_strategy_hash(snapshot: Mapping[str, Any]) -> str:
    """Canonical SHA-256 of the declared generation strategy config snapshot."""
    payload = json.dumps(
        dict(snapshot),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _normalize_parser_pipeline(raw: str | None) -> str:
    val = (raw or "").strip()
    if val in {"mineru_structured_v1", "mineru", "MinerU", "mineru_online"}:
        return "mineru_structured_v1"
    if val in {"", "pymupdf_v1", "PyMuPDF", "pymupdf_standard_adapter"}:
        return "pymupdf_v1"
    raise ValueError(f"unsupported parser_pipeline: {raw!r}")


def _validate_procedure_max_linked_pages(raw_val: Any) -> int:
    if isinstance(raw_val, bool):
        raise ValueError("procedure_max_linked_pages cannot be boolean")
    val = int(raw_val)
    if not 1 <= val <= 5:
        raise ValueError("procedure_max_linked_pages must be between 1 and 5")
    return val


def validate_config_snapshot(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Validate and canonicalize a GenerationConfigSnapshot dict against the Stage 2 allowlist."""
    if not isinstance(raw, Mapping):
        raise ValueError("config_snapshot must be a mapping")
    unknown_top = set(raw.keys()) - _ALLOWED_TOP_SECTIONS
    if unknown_top:
        raise ValueError(f"unknown config_snapshot sections: {sorted(unknown_top)}")
    if int(raw.get("config_schema_version", 0)) != CONFIG_SCHEMA_VERSION:
        raise ValueError(f"unsupported config_schema_version: {raw.get('config_schema_version')!r}")

    parse = dict(raw.get("parse") or {})
    chunking = dict(raw.get("chunking") or {})
    embedding = dict(raw.get("embedding") or {})
    query = dict(raw.get("query") or {})

    for name, section, allowed in (
        ("parse", parse, _ALLOWED_PARSE_KEYS),
        ("chunking", chunking, _ALLOWED_CHUNKING_KEYS),
        ("embedding", embedding, _ALLOWED_EMBEDDING_KEYS),
        ("query", query, _ALLOWED_QUERY_KEYS),
    ):
        optional = _OPTIONAL_QUERY_KEYS if name == "query" else frozenset()
        unknown = set(section.keys()) - (allowed | optional)
        if unknown:
            raise ValueError(f"unknown keys in config_snapshot.{name}: {sorted(unknown)}")
        missing = allowed - set(section.keys())
        if missing:
            raise ValueError(f"missing keys in config_snapshot.{name}: {sorted(missing)}")

    if parse["parser_pipeline"] not in _ALLOWED_PARSER_PIPELINES:
        raise ValueError(f"invalid parser_pipeline: {parse['parser_pipeline']!r}")
    if parse["strict_parser_policy"] not in _ALLOWED_STRICT_POLICIES:
        raise ValueError(f"invalid strict_parser_policy: {parse['strict_parser_policy']!r}")
    if parse["strict_parser_scope"] not in _ALLOWED_STRICT_SCOPES:
        raise ValueError(f"invalid strict_parser_scope: {parse['strict_parser_scope']!r}")

    normalized_fallback = [str(m).strip() for m in (query["llm_fallback_models"] or []) if str(m).strip()]
    return {
        "config_schema_version": CONFIG_SCHEMA_VERSION,
        "parse": {
            "parser_pipeline": str(parse["parser_pipeline"]),
            "strict_parser_policy": str(parse["strict_parser_policy"]),
            "strict_parser_scope": str(parse["strict_parser_scope"]),
        },
        "chunking": {
            "chunking_strategy": str(chunking["chunking_strategy"]),
            "chunking_version": str(chunking["chunking_version"]),
            "parent_target_tokens": int(chunking["parent_target_tokens"]),
            "parent_max_tokens": int(chunking["parent_max_tokens"]),
            "child_target_tokens": int(chunking["child_target_tokens"]),
            "child_min_tokens": int(chunking["child_min_tokens"]),
            "child_max_tokens": int(chunking["child_max_tokens"]),
            "child_overlap_tokens": int(chunking["child_overlap_tokens"]),
            "single_page_child_anchoring": bool(chunking["single_page_child_anchoring"]),
            "table_aware_chunking": bool(chunking["table_aware_chunking"]),
        },
        "embedding": {
            "embedding_model": str(embedding["embedding_model"]),
            "embedding_dim": int(embedding["embedding_dim"]),
            "chunk_token_size": int(embedding["chunk_token_size"]),
        },
        "query": {
            "llm_model": str(query["llm_model"]),
            "model_fallback_enabled": bool(query["model_fallback_enabled"]),
            "llm_fallback_models": normalized_fallback,
            "llm_enable_thinking": (
                None if query["llm_enable_thinking"] is None else bool(query["llm_enable_thinking"])
            ),
            "phase10b_query_mode": str(query["phase10b_query_mode"]),
            "phase10b_top_k": int(query["phase10b_top_k"]),
            "phase10b_chunk_top_k": int(query["phase10b_chunk_top_k"]),
            "sparse_retrieval_enabled": bool(query["sparse_retrieval_enabled"]),
            "sparse_top_k": int(query["sparse_top_k"]),
            "rrf_k": int(query["rrf_k"]),
            "reranker_enabled": bool(query["reranker_enabled"]),
            "query_normalization_enabled": bool(query["query_normalization_enabled"]),
            "answer_grounding_enabled": bool(query["answer_grounding_enabled"]),
            "evidence_selection_diversity_enabled": bool(query["evidence_selection_diversity_enabled"]),
            "evidence_completion_enabled": bool(query["evidence_completion_enabled"]),
            "evidence_completion_max": int(query["evidence_completion_max"]),
            "support_validator_v2_enabled": bool(query["support_validator_v2_enabled"]),
            "structured_generation_enabled": bool(query["structured_generation_enabled"]),
            "supplemental_retrieval_enabled": bool(query["supplemental_retrieval_enabled"]),
            "claim_citation_pruning_enabled": bool(query["claim_citation_pruning_enabled"]),
            "grounding_false_negative_recovery_enabled": bool(
                query["grounding_false_negative_recovery_enabled"]
            ),
            "coverage_aware_selection_enabled": bool(query["coverage_aware_selection_enabled"]),
            "partial_generation_enabled": bool(query["partial_generation_enabled"]),
            "structured_citation_output_enabled": bool(query["structured_citation_output_enabled"]),
            **(
                {"procedure_retrieval_enabled": bool(query["procedure_retrieval_enabled"])}
                if "procedure_retrieval_enabled" in query
                else {}
            ),
            **(
                {"toc_penalty_enabled": bool(query["toc_penalty_enabled"])}
                if "toc_penalty_enabled" in query
                else {}
            ),
            **(
                {"bm25_doc_prefix_enabled": bool(query["bm25_doc_prefix_enabled"])}
                if "bm25_doc_prefix_enabled" in query
                else {}
            ),
            **(
                {
                    "procedure_max_linked_pages": _validate_procedure_max_linked_pages(
                        query["procedure_max_linked_pages"]
                    )
                }
                if "procedure_max_linked_pages" in query
                else {}
            ),
        },
    }


def build_candidate_config_snapshot(
    base_settings: Settings,
    kb: Any,
    *,
    candidate_override: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Assemble and validate a frozen candidate config snapshot from base settings, KB, and explicit overrides."""
    default_chunker = ChunkerConfig()
    kb_chunk_cfg = getattr(kb, "chunking_config", None) or {}
    parser_pipeline = _normalize_parser_pipeline(getattr(kb, "parser_name", None))
    strict_policy = "allow_fallback"
    if parser_pipeline == "mineru_structured_v1" and not base_settings.mineru_fallback_to_pymupdf:
        strict_policy = "mineru_only"

    snapshot: dict[str, Any] = {
        "config_schema_version": CONFIG_SCHEMA_VERSION,
        "parse": {
            "parser_pipeline": parser_pipeline,
            "strict_parser_policy": strict_policy,
            "strict_parser_scope": "changed_doc_only",
        },
        "chunking": {
            "chunking_strategy": (
                "mineru-structured-v1"
                if parser_pipeline == "mineru_structured_v1"
                else str(getattr(kb, "chunking_strategy", "pymupdf-v1") or "pymupdf-v1")
            ),
            "chunking_version": (
                "1.0.0"
                if parser_pipeline == "mineru_structured_v1"
                else str(getattr(kb, "chunking_version", default_chunker.version) or default_chunker.version)
            ),
            "parent_target_tokens": int(kb_chunk_cfg.get("parent_target_tokens", default_chunker.parent_target_tokens)),
            "parent_max_tokens": int(kb_chunk_cfg.get("parent_max_tokens", default_chunker.parent_max_tokens)),
            "child_target_tokens": int(kb_chunk_cfg.get("child_target_tokens", default_chunker.child_target_tokens)),
            "child_min_tokens": int(kb_chunk_cfg.get("child_min_tokens", default_chunker.child_min_tokens)),
            "child_max_tokens": int(kb_chunk_cfg.get("child_max_tokens", default_chunker.child_max_tokens)),
            "child_overlap_tokens": int(kb_chunk_cfg.get("child_overlap_tokens", default_chunker.child_overlap_tokens)),
            "single_page_child_anchoring": True,
            "table_aware_chunking": True,
        },
        "embedding": {
            "embedding_model": str(getattr(kb, "embedding_model", None) or base_settings.embedding_model),
            "embedding_dim": int(getattr(kb, "embedding_dimension", None) or base_settings.embedding_dim),
            "chunk_token_size": int(base_settings.chunk_token_size),
        },
        "query": {
            "llm_model": str(base_settings.llm_model),
            "model_fallback_enabled": bool(base_settings.model_fallback_enabled),
            "llm_fallback_models": list(base_settings.llm_fallback_models),
            "llm_enable_thinking": base_settings.llm_enable_thinking,
            "phase10b_query_mode": str(base_settings.phase10b_query_mode),
            "phase10b_top_k": int(base_settings.phase10b_top_k),
            "phase10b_chunk_top_k": int(base_settings.phase10b_chunk_top_k),
            "sparse_retrieval_enabled": bool(base_settings.sparse_retrieval_enabled),
            "sparse_top_k": int(base_settings.sparse_top_k),
            "rrf_k": int(base_settings.rrf_k),
            "reranker_enabled": bool(base_settings.reranker_enabled),
            "query_normalization_enabled": bool(base_settings.query_normalization_enabled),
            "answer_grounding_enabled": bool(base_settings.answer_grounding_enabled),
            "evidence_selection_diversity_enabled": bool(base_settings.evidence_selection_diversity_enabled),
            "evidence_completion_enabled": bool(base_settings.evidence_completion_enabled),
            "evidence_completion_max": int(base_settings.evidence_completion_max),
            "support_validator_v2_enabled": bool(base_settings.support_validator_v2_enabled),
            "structured_generation_enabled": bool(base_settings.structured_generation_enabled),
            "supplemental_retrieval_enabled": bool(base_settings.supplemental_retrieval_enabled),
            "claim_citation_pruning_enabled": bool(base_settings.claim_citation_pruning_enabled),
            "grounding_false_negative_recovery_enabled": bool(
                base_settings.grounding_false_negative_recovery_enabled
            ),
            "coverage_aware_selection_enabled": bool(base_settings.coverage_aware_selection_enabled),
            "partial_generation_enabled": bool(base_settings.partial_generation_enabled),
            "structured_citation_output_enabled": bool(base_settings.structured_citation_output_enabled),
        },
    }
    if base_settings.procedure_retrieval_enabled:
        snapshot["query"]["procedure_retrieval_enabled"] = True
        if base_settings.procedure_max_linked_pages != 2:
            snapshot["query"]["procedure_max_linked_pages"] = int(
                base_settings.procedure_max_linked_pages
            )
    if base_settings.toc_penalty_enabled:
        snapshot["query"]["toc_penalty_enabled"] = True
    if base_settings.bm25_doc_prefix_enabled:
        snapshot["query"]["bm25_doc_prefix_enabled"] = True

    if candidate_override:
        if not isinstance(candidate_override, Mapping):
            raise ValueError("candidate_config must be a mapping")
        unknown_override = set(candidate_override.keys()) - _ALLOWED_TOP_SECTIONS
        if unknown_override:
            raise ValueError(f"unsupported candidate_config sections: {sorted(unknown_override)}")
        for sec in ("parse", "chunking", "embedding", "query"):
            if sec in candidate_override:
                override_sec = candidate_override[sec]
                if not isinstance(override_sec, Mapping):
                    raise ValueError(f"candidate_config.{sec} must be a mapping")
                snapshot[sec].update(override_sec)
        if (
            snapshot["parse"]["parser_pipeline"] == "mineru_structured_v1"
            and "strict_parser_policy" not in dict(candidate_override.get("parse") or {})
            and not base_settings.mineru_fallback_to_pymupdf
        ):
            snapshot["parse"]["strict_parser_policy"] = "mineru_only"
        if (
            snapshot["parse"]["parser_pipeline"] == "mineru_structured_v1"
            and "chunking" not in candidate_override
            and snapshot["chunking"]["chunking_strategy"] in {"fixed_character", "pymupdf-v1"}
        ):
            snapshot["chunking"]["chunking_strategy"] = "mineru-structured-v1"
            snapshot["chunking"]["chunking_version"] = "1.0.0"

    return validate_config_snapshot(snapshot)


@dataclass(frozen=True, slots=True)
class ResolvedGenerationConfig:
    """Verified generation configuration or unauthenticated legacy indicator."""

    snapshot: dict[str, Any] | None
    declared_strategy_hash: str | None
    config_authenticated: bool
    provenance_mode: str  # "frozen_v1" | "legacy"


def resolve_generation_config(
    generation: Any,
    manifest: Any | None = None,
) -> ResolvedGenerationConfig:
    """Verify DB and manifest frozen config snapshots agree; refuse partial downgrade to legacy."""
    db_snapshot = getattr(generation, "strategy_config_snapshot", None)
    db_hash = getattr(generation, "declared_strategy_hash", None)
    mf_snapshot = getattr(manifest, "config_snapshot", None) if manifest is not None else None
    mf_hash = getattr(manifest, "declared_strategy_hash", None) if manifest is not None else None

    if db_snapshot is None and db_hash is None and mf_snapshot is None and mf_hash is None:
        return ResolvedGenerationConfig(
            snapshot=None,
            declared_strategy_hash=None,
            config_authenticated=False,
            provenance_mode="legacy",
        )

    if db_snapshot is None or not db_hash:
        raise GenerationConfigIntegrityError(
            "generation strategy_config_snapshot missing on DB side while manifest records frozen config"
        )
    if manifest is not None and (mf_snapshot is None or not mf_hash):
        raise GenerationConfigIntegrityError(
            "generation config_snapshot missing in chunk_manifest.json; refusing downgrade to legacy"
        )

    try:
        canonical_db = validate_config_snapshot(db_snapshot)
    except ValueError as exc:
        raise GenerationConfigIntegrityError(f"DB strategy_config_snapshot is invalid: {exc}") from exc
    computed_db_hash = declared_strategy_hash(canonical_db)
    if computed_db_hash != db_hash:
        raise GenerationConfigIntegrityError("DB declared_strategy_hash does not match strategy_config_snapshot")

    if manifest is not None:
        try:
            canonical_mf = validate_config_snapshot(mf_snapshot)
        except ValueError as exc:
            raise GenerationConfigIntegrityError(
                f"manifest config_snapshot is invalid: {exc}"
            ) from exc
        computed_mf_hash = declared_strategy_hash(canonical_mf)
        if computed_mf_hash != mf_hash or computed_mf_hash != computed_db_hash or canonical_mf != canonical_db:
            raise GenerationConfigIntegrityError(
                "generation frozen config mismatch between DB and chunk_manifest.json"
            )

    return ResolvedGenerationConfig(
        snapshot=canonical_db,
        declared_strategy_hash=computed_db_hash,
        config_authenticated=True,
        provenance_mode="frozen_v1",
    )


__all__ = [
    "CONFIG_SCHEMA_VERSION",
    "GenerationConfigIntegrityError",
    "ResolvedGenerationConfig",
    "build_candidate_config_snapshot",
    "declared_strategy_hash",
    "resolve_generation_config",
    "validate_config_snapshot",
]
