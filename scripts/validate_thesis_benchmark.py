"""Validate thesis_benchmark_v1 schema, counts, and ground-truth grounding against live chunks."""

from __future__ import annotations

import json
import sqlite3
import sys
from collections import Counter
from pathlib import Path

REPO_ROOT = Path(r"D:\基于Lightrag的工业手册问答系统\ira-iteration-1")
SUITE_DIR = REPO_ROOT / "evaluation" / "thesis_benchmark_v1"
DB_PATH = Path(r"C:\ira_uat_iso\xfusion_live\db\industrial_rag_xfusion.db")
KB_ID = "833b5d80ef0843d69ea779e457a95e6f"

EXPECTED_CATEGORIES = {
    "single_spec": 35,
    "solution_arch": 20,
    "cross_doc_multi_hop": 20,
    "cross_lingual": 15,
    "multi_turn_coref": 20,
    "hard_neg_sibling": 15,
    "hard_neg_oos": 15,
}

sys.path.insert(0, str(REPO_ROOT / "src"))
from industrial_rag.services.generation_artifacts import GenerationArtifactResolver  # noqa: E402
from industrial_rag.storage_layout import resolve_generation_workspace  # noqa: E402


def _load_doc_texts() -> dict[str, str]:
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    kb = dict(conn.execute("SELECT * FROM knowledge_bases WHERE id = ?", (KB_ID,)).fetchone())
    gen = dict(
        conn.execute(
            "SELECT * FROM vector_index_generations WHERE id = ?",
            (kb["active_vector_generation_id"],),
        ).fetchone()
    )
    conn.close()

    ws = resolve_generation_workspace(
        gen["workspace_path"], kb_id=kb["id"], generation=gen["generation"]
    )
    reg = GenerationArtifactResolver().resolve_registry(
        ws,
        expected_generation_id=gen["generation"],
        expected_child_manifest_hash=gen["child_chunks_manifest_hash"],
    )
    texts: dict[str, list[str]] = {}
    for rec in reg.all_records():
        doc = str(rec.get("document_name") or "")
        body = f"{rec.get('section_title') or ''} {rec.get('content') or ''}".lower()
        texts.setdefault(doc, []).append(body)
    return {doc: "\n".join(parts) for doc, parts in texts.items()}


def main() -> int:
    q_path = SUITE_DIR / "questions.jsonl"
    if not q_path.is_file():
        print(f"ERROR: Missing {q_path}")
        return 1

    rows = [
        json.loads(line)
        for line in q_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    if len(rows) != 140:
        print(f"ERROR: Expected 140 rows, got {len(rows)}")
        return 1

    ids = [r["id"] for r in rows]
    if len(set(ids)) != len(ids):
        print("ERROR: Duplicate case IDs found")
        return 1

    counts = Counter(r["category"] for r in rows)
    if dict(counts) != EXPECTED_CATEGORIES:
        print(f"ERROR: Category distribution mismatch: {dict(counts)} != {EXPECTED_CATEGORIES}")
        return 1

    doc_texts = _load_doc_texts()
    errors: list[str] = []

    for row in rows:
        cid = row["id"]
        pos = bool(row["expects_evidence"])
        if row["category"].startswith("hard_neg") and pos:
            errors.append(f"{cid}: hard_neg category must have expects_evidence=False")
        if not row["category"].startswith("hard_neg") and not pos:
            errors.append(f"{cid}: positive category must have expects_evidence=True")

        if pos:
            tdocs = row.get("target_docs") or []
            fgroups = row.get("fact_groups") or []
            if not tdocs:
                errors.append(f"{cid}: missing target_docs")
            if not fgroups:
                errors.append(f"{cid}: missing fact_groups")
            for doc in tdocs:
                if doc not in doc_texts:
                    errors.append(f"{cid}: unknown target_doc {doc!r}")
            combined = "\n".join(doc_texts.get(d, "") for d in tdocs)
            for grp in fgroups:
                if not any(kw.lower() in combined for kw in grp):
                    errors.append(f"{cid}: fact_group {grp} not found in target_docs {tdocs}")

    if errors:
        print(f"VALIDATION FAILED ({len(errors)} errors):")
        for e in errors[:20]:
            print("  -", e)
        return 1

    print(
        f"VALIDATION PASSED: {len(rows)} cases "
        f"({sum(1 for r in rows if r['expects_evidence'])} pos / "
        f"{sum(1 for r in rows if not r['expects_evidence'])} neg), "
        f"all fact_groups verified against {len(doc_texts)} indexed documents."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
