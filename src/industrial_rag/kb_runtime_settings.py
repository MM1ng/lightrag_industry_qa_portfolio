"""Build trusted per-knowledge-base LightRAG settings."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from industrial_rag.config import INDEX_METADATA_FILENAME, Settings
from industrial_rag.vector_collections import VectorBackend


def _sanitize_endpoint(url: str | None) -> str:
    raw = str(url or "").strip()
    if not raw:
        return "default"
    parts = urlsplit(raw)
    if not parts.scheme or not parts.hostname:
        return raw.split("?", 1)[0].split("#", 1)[0]
    host = parts.hostname.lower()
    if parts.port is not None:
        host = f"{host}:{parts.port}"
    path = parts.path.rstrip("/")
    return f"{parts.scheme.lower()}://{host}{path}"


def serving_policy_fingerprint(settings: Settings) -> str:
    """Compute a deterministic serving-policy fingerprint for cache isolation and trace auditing."""
    payload = {
        "reranker_enabled": bool(settings.reranker_enabled),
        "reranker_mode": str(settings.reranker_mode),
        "reranker_model": str(settings.reranker_model),
        "reranker_endpoint": _sanitize_endpoint(settings.reranker_endpoint),
        "reranker_timeout_seconds": float(settings.reranker_timeout_seconds),
        "query_rewrite_llm_enabled": bool(settings.query_rewrite_llm_enabled),
        "query_rewrite_model": str(settings.query_rewrite_model or settings.llm_model),
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=True).encode("utf-8")
    ).hexdigest()[:16]


def _resolve_workspace(
    record_workspace: Path | None,
    knowledge_base: Any,
    active_generation: str | None,
    backend: VectorBackend,
) -> Path:
    """Return a workspace path that is usable on this host.

    ``vector_index_generations.workspace_path`` stores an absolute path captured
    when the generation was built. That path is meaningless after moving the
    data (or inside a container), so when it is not a *valid* workspace the
    layout is rebuilt from ``KB_DATA_ROOT`` plus the KB id and generation name.
    Use the shared validity check so a stray directory created from a Windows
    path on Linux cannot be mistaken for the real workspace.
    """

    from industrial_rag.storage_layout import (
        is_valid_generation_workspace,
        kb_qdrant_generation_workspace,
    )

    if record_workspace is not None and is_valid_generation_workspace(record_workspace):
        return record_workspace
    fallback = Path(knowledge_base.workspace_path)
    if is_valid_generation_workspace(fallback):
        return fallback
    if backend is VectorBackend.qdrant and active_generation:
        derived = kb_qdrant_generation_workspace(knowledge_base.id, active_generation)
        if is_valid_generation_workspace(derived):
            return derived
    return record_workspace or fallback


def settings_for_knowledge_base(
    base: Settings,
    knowledge_base: Any,
    *,
    backend: VectorBackend | None = None,
    generation: str | None = None,
    working_dir: Path | None = None,
) -> Settings:
    """Derive runtime settings exclusively from trusted KB metadata."""
    selected_backend = backend or VectorBackend(knowledge_base.vector_backend)
    active_generation = generation
    active_record = getattr(knowledge_base, "active_vector_generation", None)
    if active_generation is None and active_record is not None:
        active_generation = active_record.generation
    if selected_backend is VectorBackend.qdrant and active_generation is None:
        raise RuntimeError("Qdrant knowledge base has no active generation record")
    if selected_backend is VectorBackend.qdrant and not base.qdrant_url:
        raise RuntimeError("Qdrant backend selected but QDRANT_URL is not configured")
    record_workspace = (
        Path(active_record.workspace_path)
        if selected_backend is VectorBackend.qdrant and active_record is not None and generation is None
        else None
    )
    return replace(
        base,
        embedding_model=knowledge_base.embedding_model,
        embedding_dim=knowledge_base.embedding_dimension,
        working_dir=(
            working_dir
            or _resolve_workspace(
                record_workspace, knowledge_base, active_generation, selected_backend
            )
        ).resolve(),
        vector_backend=selected_backend,
        qdrant_generation=(
            active_generation if selected_backend is VectorBackend.qdrant else None
        ),
        qdrant_kb_id=knowledge_base.id if selected_backend is VectorBackend.qdrant else None,
        generation_epoch=int(getattr(knowledge_base, "generation_epoch", 0) or 0),
        vector_workspace=(
            f"{selected_backend.value}-{active_generation}"
            if active_generation is not None
            else None
        ),
    )


def _legacy_embedding_config_hash(embedding_model: str, embedding_dim: int) -> str:
    payload = json.dumps(
        {"model": embedding_model, "dimension": int(embedding_dim)},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _has_materialized_index_storage(workspace_dir: Path, vector_workspace: str | None) -> bool:
    if not workspace_dir.is_dir():
        return False
    if vector_workspace and (workspace_dir / vector_workspace).is_dir():
        return True
    return any(
        entry.name.startswith(("kv_store_", "vdb_", "qdrant-", "nano-"))
        or entry.name.endswith(".graphml")
        for entry in workspace_dir.iterdir()
    )


def _resolve_legacy_generation_embedding(
    generation: Any,
    workspace_dir: Path,
    *,
    vector_workspace: str | None,
    kb_embedding_model: str,
    kb_embedding_dim: int,
) -> tuple[str, int]:
    """Resolve and verify the actual embedding config for legacy/v1 generations."""
    from industrial_rag.services.generation_config import GenerationConfigIntegrityError

    raw_status = getattr(generation, "status", None)
    status_val = getattr(raw_status, "value", raw_status)
    is_building = status_val in (None, "building")
    recorded_hash = getattr(generation, "embedding_config_hash", None)

    meta_path = workspace_dir / INDEX_METADATA_FILENAME
    if meta_path.is_file():
        try:
            metadata = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise GenerationConfigIntegrityError(
                f"generation {INDEX_METADATA_FILENAME} is unreadable: {exc}"
            ) from exc
        if not isinstance(metadata, Mapping):
            raise GenerationConfigIntegrityError(
                f"generation {INDEX_METADATA_FILENAME} must be a JSON object"
            )
        meta_model = metadata.get("embedding_model")
        meta_dim = metadata.get("embedding_dim")
        if (
            not isinstance(meta_model, str)
            or not meta_model.strip()
            or isinstance(meta_dim, bool)
            or not isinstance(meta_dim, int)
            or meta_dim <= 0
        ):
            raise GenerationConfigIntegrityError(
                f"generation {INDEX_METADATA_FILENAME} has invalid embedding_model or embedding_dim"
            )
        normalized_model = meta_model.strip()
        expected_hash = _legacy_embedding_config_hash(normalized_model, meta_dim)
        if recorded_hash:
            if recorded_hash != expected_hash:
                raise GenerationConfigIntegrityError(
                    f"generation embedding_config_hash disagrees with workspace {INDEX_METADATA_FILENAME}"
                )
            return normalized_model, meta_dim
        if is_building:
            return kb_embedding_model, kb_embedding_dim
        raise GenerationConfigIntegrityError(
            f"generation embedding_config_hash is missing; cannot authenticate {INDEX_METADATA_FILENAME}"
        )

    if is_building:
        return kb_embedding_model, kb_embedding_dim
    if _has_materialized_index_storage(workspace_dir, vector_workspace):
        raise GenerationConfigIntegrityError(
            f"generation workspace has index storage without {INDEX_METADATA_FILENAME}; "
            "refusing to open index with current KB embedding settings"
        )
    return kb_embedding_model, kb_embedding_dim


def settings_for_generation(
    base: Settings,
    knowledge_base: Any,
    generation: Any,
    *,
    manifest: Any | None = None,
    working_dir: Path | None = None,
    disable_llm_cache: bool = False,
) -> tuple[Settings, str | None, bool]:
    """Derive runtime Settings from a verified frozen generation config snapshot.

    Returns ``(effective_settings, strategy_fingerprint, config_authenticated)``.
    For legacy generations without frozen config on either side, resolves the
    generation's verified embedding config from ``industrial_rag_index.json`` and
    ``embedding_config_hash`` while keeping ``config_authenticated=False``.
    """
    from industrial_rag.services.generation_config import resolve_generation_config
    from industrial_rag.storage_layout import resolve_generation_workspace

    resolved = resolve_generation_config(generation, manifest)
    selected_backend = VectorBackend(
        getattr(generation, "backend", None)
        or getattr(knowledge_base, "vector_backend", None)
        or VectorBackend.qdrant.value
    )
    effective_working_dir = working_dir
    if effective_working_dir is None and getattr(generation, "workspace_path", None):
        effective_working_dir = resolve_generation_workspace(
            generation.workspace_path,
            kb_id=knowledge_base.id,
            generation=generation.generation,
        )
    derived = settings_for_knowledge_base(
        base,
        knowledge_base,
        backend=selected_backend,
        generation=generation.generation,
        working_dir=effective_working_dir,
    )
    if resolved.snapshot is None:
        resolved_emb_model, resolved_emb_dim = _resolve_legacy_generation_embedding(
            generation,
            derived.working_dir,
            vector_workspace=derived.vector_workspace,
            kb_embedding_model=derived.embedding_model,
            kb_embedding_dim=derived.embedding_dim,
        )
        effective_legacy = replace(
            derived,
            embedding_model=resolved_emb_model,
            embedding_dim=resolved_emb_dim,
            reranker_enabled=(
                False if base.reranker_mode == "off" else derived.reranker_enabled
            ),
            reranker_mode=base.reranker_mode,
            reranker_timeout_seconds=(
                max(base.reranker_timeout_seconds, 5.0)
                if base.reranker_mode == "conditional" and base.reranker_enabled
                else base.reranker_timeout_seconds
            ),
            enable_llm_cache=(False if disable_llm_cache else derived.enable_llm_cache),
        )
        return effective_legacy, None, False

    emb = resolved.snapshot["embedding"]
    qry = resolved.snapshot["query"]
    effective_reranker_mode = base.reranker_mode
    effective_reranker_enabled = bool(qry["reranker_enabled"])
    effective_reranker_timeout = base.reranker_timeout_seconds
    if effective_reranker_mode == "off":
        effective_reranker_enabled = False
    elif effective_reranker_mode == "conditional" and base.reranker_enabled:
        effective_reranker_enabled = True
        effective_reranker_timeout = max(base.reranker_timeout_seconds, 5.0)
    effective = replace(
        derived,
        embedding_model=str(emb["embedding_model"]),
        embedding_dim=int(emb["embedding_dim"]),
        chunk_token_size=int(emb["chunk_token_size"]),
        llm_model=str(qry["llm_model"]),
        model_fallback_enabled=bool(qry["model_fallback_enabled"]),
        llm_fallback_models=tuple(qry["llm_fallback_models"]),
        llm_enable_thinking=qry["llm_enable_thinking"],
        phase10b_query_mode=str(qry["phase10b_query_mode"]),
        phase10b_top_k=int(qry["phase10b_top_k"]),
        phase10b_chunk_top_k=int(qry["phase10b_chunk_top_k"]),
        sparse_retrieval_enabled=bool(qry["sparse_retrieval_enabled"]),
        sparse_top_k=int(qry["sparse_top_k"]),
        rrf_k=int(qry["rrf_k"]),
        reranker_enabled=effective_reranker_enabled,
        reranker_mode=effective_reranker_mode,
        reranker_timeout_seconds=effective_reranker_timeout,
        procedure_retrieval_enabled=bool(qry.get("procedure_retrieval_enabled", False)),
        toc_penalty_enabled=bool(qry.get("toc_penalty_enabled", False)),
        bm25_doc_prefix_enabled=bool(qry.get("bm25_doc_prefix_enabled", False)),
        procedure_max_linked_pages=int(qry.get("procedure_max_linked_pages", 2)),
        query_normalization_enabled=bool(qry["query_normalization_enabled"]),
        answer_grounding_enabled=bool(qry["answer_grounding_enabled"]),
        evidence_selection_diversity_enabled=bool(qry["evidence_selection_diversity_enabled"]),
        evidence_completion_enabled=bool(qry["evidence_completion_enabled"]),
        evidence_completion_max=int(qry["evidence_completion_max"]),
        support_validator_v2_enabled=bool(qry["support_validator_v2_enabled"]),
        structured_generation_enabled=bool(qry["structured_generation_enabled"]),
        supplemental_retrieval_enabled=bool(qry["supplemental_retrieval_enabled"]),
        claim_citation_pruning_enabled=bool(qry["claim_citation_pruning_enabled"]),
        grounding_false_negative_recovery_enabled=bool(qry["grounding_false_negative_recovery_enabled"]),
        coverage_aware_selection_enabled=bool(qry["coverage_aware_selection_enabled"]),
        partial_generation_enabled=bool(qry["partial_generation_enabled"]),
        structured_citation_output_enabled=bool(qry["structured_citation_output_enabled"]),
        enable_llm_cache=(False if disable_llm_cache else base.enable_llm_cache),
    )
    return effective, resolved.declared_strategy_hash, resolved.config_authenticated
