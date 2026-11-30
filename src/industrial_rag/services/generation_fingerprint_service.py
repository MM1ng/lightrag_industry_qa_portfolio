"""Deterministic fingerprints for complete vector-index inputs."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from industrial_rag.services.generation_artifacts import child_manifest_hash


@dataclass(frozen=True, slots=True)
class GenerationFingerprint:
    document_manifest_hash: str
    child_chunks_manifest_hash: str
    embedding_config_hash: str
    chunking_config_hash: str


def _hash(value: object) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def build_generation_fingerprint(
    knowledge_base: Any,
    document_children: Iterable[tuple[Any, Any]],
    *,
    config_snapshot: Mapping[str, Any] | None = None,
    embedding_model: str | None = None,
    embedding_dim: int | None = None,
) -> GenerationFingerprint:
    """Hash active documents, ChildChunks, embedding, and chunking reproducibly."""
    pairs = list(document_children)
    documents = {
        str(doc.id): {
            "id": str(doc.id),
            "version": int(doc.version),
            "file_hash": str(doc.file_hash),
        }
        for doc, _ in pairs
    }
    if config_snapshot is not None:
        emb = config_snapshot.get("embedding") or {}
        chk = config_snapshot.get("chunking") or {}
        embedding_cfg: dict[str, Any] = {
            "model": emb.get("embedding_model", knowledge_base.embedding_model),
            "dimension": int(emb.get("embedding_dim", knowledge_base.embedding_dimension)),
        }
        if "chunk_token_size" in emb:
            embedding_cfg["chunk_token_size"] = int(emb["chunk_token_size"])
        chunking_cfg: dict[str, Any] = {
            "strategy": chk.get("chunking_strategy", knowledge_base.chunking_strategy),
            "version": chk.get("chunking_version", knowledge_base.chunking_version),
            "config": {
                key: chk[key]
                for key in (
                    "parent_target_tokens",
                    "parent_max_tokens",
                    "child_target_tokens",
                    "child_min_tokens",
                    "child_max_tokens",
                    "child_overlap_tokens",
                    "single_page_child_anchoring",
                    "table_aware_chunking",
                )
                if key in chk
            },
        }
    else:
        embedding_cfg = {
            "model": embedding_model if embedding_model is not None else knowledge_base.embedding_model,
            "dimension": (
                int(embedding_dim)
                if embedding_dim is not None
                else knowledge_base.embedding_dimension
            ),
        }
        chunking_cfg = {
            "strategy": knowledge_base.chunking_strategy,
            "version": knowledge_base.chunking_version,
            "config": knowledge_base.chunking_config or {},
        }
    return GenerationFingerprint(
        document_manifest_hash=_hash([documents[key] for key in sorted(documents)]),
        child_chunks_manifest_hash=child_manifest_hash(pairs),
        embedding_config_hash=_hash(embedding_cfg),
        chunking_config_hash=_hash(chunking_cfg),
    )
