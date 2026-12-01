"""Storage layout: generate isolated paths for each knowledge base.

All paths are derived deterministically from the KB id — never from
user-supplied names.  Added safety checks prevent traversal.
"""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path

# Root under which all KB data lives
_DATA_ROOT = Path(__file__).resolve().parents[2] / "data" / "knowledge_bases"

# Characters allowed in generated directory names
_SAFE_ID = re.compile(r"^[a-f0-9]{8,64}$")


def _validate_kb_id(kb_id: str) -> None:
    """Refuse any kb_id that does not look like a hex uuid."""
    if not _SAFE_ID.match(kb_id):
        raise ValueError(f"Invalid knowledge_base_id: {kb_id!r}")


def data_root() -> Path:
    env_root = os.environ.get("KB_DATA_ROOT", "").strip()
    if env_root:
        return Path(env_root)
    return _DATA_ROOT


def kb_base_dir(kb_id: str) -> Path:
    _validate_kb_id(kb_id)
    return data_root() / kb_id


def kb_workspace_dir(kb_id: str) -> Path:
    """Return the legacy Nano workspace path for existing knowledge bases."""
    return kb_base_dir(kb_id) / "lightrag"


def kb_nano_workspace(kb_id: str) -> Path:
    """Return the complete isolated workspace for a Nano generation."""
    return kb_base_dir(kb_id) / "nano" / "workspace"


def kb_qdrant_generations_dir(kb_id: str) -> Path:
    """Return the root containing isolated Qdrant generation workspaces."""
    return kb_base_dir(kb_id) / "qdrant" / "generations"


def kb_qdrant_generation_workspace(kb_id: str, generation: str) -> Path:
    """Return the complete local LightRAG workspace for one Qdrant generation."""
    if not re.fullmatch(r"g[a-z0-9]{8,63}", generation):
        raise ValueError(f"Invalid Qdrant generation: {generation!r}")
    return kb_qdrant_generations_dir(kb_id) / generation / "workspace"


def is_valid_generation_workspace(path: Path | str) -> bool:
    """Return whether a directory is a real, usable generation workspace.

    A bare ``is_dir()`` check is not enough: on Linux a Windows path such as
    ``D:\\ira_demo_data\\...`` is a *single legal directory name*, and LightRAG
    will happily create that stray directory under /app on first use. Requiring
    the frozen retrieval manifest prevents such a placeholder from being taken
    for the real workspace after the data has been moved or mounted elsewhere.
    """

    candidate = Path(path)
    return (candidate / "retrieval" / "chunk_manifest.json").is_file()


def resolve_generation_workspace(stored: Path | str, *, kb_id: str, generation: str) -> Path:
    """Return the generation workspace that exists on *this* host.

    ``vector_index_generations.workspace_path`` records an absolute path captured
    when the generation was built. Moving the data (or running inside a container
    where the host path is not mounted) leaves that path dangling, and the query
    path then fails with ``generation_invalid_state``. When the stored path is
    not a *valid* workspace (see ``is_valid_generation_workspace``), rebuild it
    from ``KB_DATA_ROOT`` + kb_id + generation.
    """

    candidate = Path(stored)
    if is_valid_generation_workspace(candidate):
        return candidate
    derived = kb_qdrant_generation_workspace(kb_id, generation)
    return derived if is_valid_generation_workspace(derived) else candidate


def kb_uploads_dir(kb_id: str) -> Path:
    return kb_base_dir(kb_id) / "uploads"


def kb_parsed_dir(kb_id: str) -> Path:
    return kb_base_dir(kb_id) / "parsed"


def kb_parsed_documents_dir(kb_id: str) -> Path:
    return kb_parsed_dir(kb_id) / "documents"


def kb_parsed_attempt_root(kb_id: str, job_id: str, attempt: int) -> Path:
    """Return the attempt-level directory holding all per-document parsed artifacts."""
    _validate_kb_id(kb_id)
    if not re.fullmatch(r"[a-f0-9]{8,64}", job_id):
        raise ValueError(f"Invalid update job id: {job_id!r}")
    if attempt < 1:
        raise ValueError("attempt must be positive")
    return kb_parsed_dir(kb_id) / "attempts" / job_id / str(attempt)


def kb_parsed_attempt_staging_dir(
    kb_id: str, job_id: str, attempt: int, document_id: str
) -> Path:
    """Return the immutable writer directory for one claimed parse attempt.

    ``current`` remains a legacy parser compatibility location.  Runtime-owned
    candidate builds must use this path and record it in their checkpoint.
    """
    if not re.fullmatch(r"[a-f0-9]{8,64}", document_id):
        raise ValueError(f"Invalid document id: {document_id!r}")
    return kb_parsed_attempt_root(kb_id, job_id, attempt) / document_id / "staging"


def kb_parent_chunks_dir(kb_id: str) -> Path:
    return kb_parsed_dir(kb_id) / "parent_chunks"


def kb_child_chunks_dir(kb_id: str) -> Path:
    return kb_parsed_dir(kb_id) / "child_chunks"


def kb_manifests_dir(kb_id: str) -> Path:
    return kb_parsed_dir(kb_id) / "manifests"


def kb_tasks_dir(kb_id: str) -> Path:
    return kb_base_dir(kb_id) / "tasks"


def kb_temp_dir(kb_id: str) -> Path:
    return kb_base_dir(kb_id) / "tmp"


def document_stored_path(kb_id: str, stored_file_name: str) -> Path:
    """Return the safe stored-file path for a document upload."""
    _validate_kb_id(kb_id)
    safe_name = re.sub(r"[^a-zA-Z0-9._-]", "_", stored_file_name)
    return kb_uploads_dir(kb_id) / safe_name


def resolve_registered_pdf(
    stored: str, *, kb_id: str, stored_file_name: str, file_hash: str
) -> Path:
    """Read an existing registered upload or its verified copy on this host."""
    recorded = Path(stored)
    if recorded.is_file():
        return recorded
    mounted = document_stored_path(kb_id, stored_file_name).resolve()
    if mounted.parent != data_root().resolve() / kb_id / "uploads":
        raise RuntimeError(f"Source PDF not found: {recorded}")
    if not mounted.is_file():
        raise RuntimeError(f"Source PDF not found: {recorded}")
    with mounted.open("rb") as file:
        if hashlib.file_digest(file, "sha256").hexdigest() != file_hash:
            raise RuntimeError("Mounted source PDF does not match the registered document")
    return mounted


# ---------------------------------------------------------------------------
# Safety checks for delete operations
# ---------------------------------------------------------------------------


def is_safe_to_delete(path: Path, *, kb_id: str) -> bool:
    """Return True only when ``path`` is inside the designated KB data tree
    and the KB id appears in the resolved path."""
    root = data_root().resolve()
    resolved = path.resolve()
    try:
        resolved.relative_to(root)
    except ValueError:
        return False  # outside KB data root
    # Must contain the kb_id in the path
    if kb_id not in str(resolved):
        return False
    # Must not be the root itself
    if resolved == root:
        return False
    # Must not be the project root
    if resolved == Path(__file__).resolve().parents[2]:
        return False
    return True


def is_safe_path_for_write(path: Path) -> bool:
    """Reject writes that traverse outside the project data directory."""
    root = data_root().resolve()
    resolved = path.resolve()
    try:
        resolved.relative_to(root)
    except ValueError:
        return False
    return True
