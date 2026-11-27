"""Select the current generation from restored SQLite before starting the API."""
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, "/app/scripts")
from check_active_indexes import check  # noqa: E402

from industrial_rag.storage_layout import kb_qdrant_generation_workspace  # noqa: E402


def main() -> None:
    path = Path("/app/data/db/industrial_rag.db")
    if not path.is_file():
        raise SystemExit("Restored SQLite database is missing")
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], check=True)
    kb_id = os.environ["QDRANT_KB_ID"]
    with sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True) as database:
        row = database.execute(
            "SELECT g.generation FROM knowledge_bases k "
            "JOIN vector_index_generations g ON g.id=k.active_vector_generation_id "
            "AND g.knowledge_base_id=k.id WHERE k.id=? AND k.status='ready' "
            "AND g.backend='qdrant' AND g.status='active'",
            (kb_id,),
        ).fetchone()
    if not row:
        raise SystemExit("The configured default KB has no active Qdrant generation")
    generation = row[0]
    workspace = kb_qdrant_generation_workspace(kb_id, generation)
    if not (workspace / "retrieval/chunk_manifest.json").is_file():
        raise SystemExit("The active generation workspace has not been restored")
    check(path, os.environ["QDRANT_URL"])
    os.environ["QDRANT_GENERATION"] = generation
    os.environ["LIGHTRAG_WORKING_DIR"] = str(workspace)
    os.execv(
        sys.executable,
        [
            sys.executable, "-m", "uvicorn", "industrial_rag.api:app",
            "--host", "0.0.0.0", "--port", "8000", "--no-proxy-headers",
        ],
    )


if __name__ == "__main__":
    main()