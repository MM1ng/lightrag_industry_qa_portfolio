"""Collect registered files outside the source runtime mounts and restore them safely."""
import argparse
import hashlib
import json
import re
import shutil
import sqlite3
from collections import Counter
from pathlib import Path, PurePosixPath


def sha256(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def checked_id(value: str, pattern: str = r"[a-f0-9]{32}") -> str:
    if not re.fullmatch(pattern, value):
        raise ValueError(f"Unexpected database identifier: {value!r}")
    return value


def capture(args) -> None:
    from industrial_rag.services.generation_artifacts import load_generation_manifest

    package = args.package
    package.mkdir(parents=True, exist_ok=False)
    files = []
    absent = {"workspaces": [], "documents": [], "validation_artifacts": []}
    allowed = tuple(path.resolve() for path in args.source_root)

    def registered_path(raw: str) -> Path | None:
        candidate = Path(raw).resolve()
        if any(candidate.is_relative_to(root) for root in allowed):
            return candidate
        return None

    def add(source: Path, slot: str, target: Path, expected: str | None = None) -> None:
        if source.is_symlink() or not source.is_file():
            raise ValueError(f"Expected a regular file for {target.as_posix()}")
        digest = sha256(source)
        if expected and expected != digest:
            raise ValueError(f"File does not match its database digest: {target.as_posix()}")
        staged = package / slot / target
        staged.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, staged)
        if sha256(staged) != digest:
            raise RuntimeError(f"File changed while being staged: {target.as_posix()}")
        files.append({"slot": slot, "path": target.as_posix(), "sha256": digest,
                      "bytes": staged.stat().st_size, "source": str(source)})

    with sqlite3.connect(args.database.resolve().as_uri() + "?mode=ro", uri=True) as db:
        for kb, generation, path, expected in db.execute(
            "select knowledge_base_id,generation,workspace_path,child_chunks_manifest_hash "
            "from vector_index_generations where backend='qdrant' order by id"
        ):
            relative = (Path(checked_id(kb)) / "qdrant" / "generations"
                        / checked_id(generation, r"g[a-z0-9]{8,63}") / "workspace")
            manifest = Path("retrieval/chunk_manifest.json")
            if (args.mounted_kb / relative / manifest).is_file():
                continue
            source = registered_path(path)
            if source is None or not (source / manifest).is_file():
                absent["workspaces"].append({"kb_id": kb, "generation": generation})
                continue
            load_generation_manifest(source, expected_generation_id=generation,
                                     expected_child_manifest_hash=expected)
            for item in sorted(source.rglob("*")):
                if item.is_symlink():
                    raise ValueError("Unexpected symlink in a historical workspace")
                if item.is_file():
                    add(item, "kb", relative / item.relative_to(source))

        for kb, doc, name, path, expected in db.execute(
            "select knowledge_base_id,id,stored_file_name,file_path,file_hash "
            "from documents where file_path is not null order by id"
        ):
            if not re.fullmatch(r"[A-Za-z0-9._-]+\.pdf", name, re.IGNORECASE):
                raise ValueError(f"Unexpected stored PDF name for document {doc}")
            relative = Path(checked_id(kb)) / "uploads" / name
            if (args.mounted_kb / relative).is_file():
                if sha256(args.mounted_kb / relative) != expected:
                    raise ValueError(f"Mounted PDF hash mismatch for document {doc}")
                continue
            source = registered_path(path)
            if source is None or not source.is_file():
                absent["documents"].append({"kb_id": kb, "document_id": doc})
                continue
            add(source, "kb", relative, expected)

        for kb, gen, run, path, expected in db.execute(
            "select knowledge_base_id,generation_id,id,result_artifact_path,result_artifact_sha256 "
            "from validation_runs where result_artifact_path is not null order by id"
        ):
            relative = Path("validation-runs") / checked_id(kb) / checked_id(gen) / f"{checked_id(run)}.jsonl"
            source = registered_path(path)
            if source is None or not source.is_file():
                source = args.host_artifacts / relative
            if not source.is_file():
                absent["validation_artifacts"].append({"run_id": run})
                continue
            if not expected or not re.fullmatch(r"[a-f0-9]{64}", expected):
                raise ValueError(f"Registered validation result lacks a digest: {run}")
            add(source, "artifacts", relative, expected)

    (package / "manifest.json").write_text(
        json.dumps({"files": files, "not_located_on_host": absent}, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    print(json.dumps({"staged": Counter(row["slot"] for row in files),
                      "not_located_on_host": {key: len(value) for key, value in absent.items()}}))


def restore(args) -> None:
    manifest = json.loads((args.package / "manifest.json").read_text(encoding="utf-8"))
    roots = {"kb": args.mounted_kb.resolve(), "artifacts": args.host_artifacts.resolve()}
    seen = set()
    for row in manifest["files"]:
        relative = PurePosixPath(row["path"])
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("Unexpected absolute or parent path")
        root = roots[row["slot"]]
        target = root / relative
        source = args.package / row["slot"] / relative
        if not target.resolve().is_relative_to(root) or target.is_symlink() or target in seen:
            raise ValueError(f"Unexpected restore path: {relative}")
        seen.add(target)
        if not source.is_file() or source.stat().st_size != row["bytes"] or sha256(source) != row["sha256"]:
            raise ValueError(f"Historical file package mismatch: {relative}")
        if args.mode == "restore" and not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            with source.open("rb") as reader, target.open("xb") as writer:
                shutil.copyfileobj(reader, writer)
        if not target.is_file() or target.stat().st_size != row["bytes"] or sha256(target) != row["sha256"]:
            raise ValueError(f"Historical file does not match restore manifest: {relative}")
    print(json.dumps({"historical_files_verified": len(seen)}))


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("mode", choices=("capture", "restore", "verify"))
    p.add_argument("--package", type=Path, required=True)
    p.add_argument("--mounted-kb", type=Path, required=True)
    p.add_argument("--host-artifacts", type=Path, required=True)
    p.add_argument("--database", type=Path)
    p.add_argument("--source-root", type=Path, action="append", default=[])
    args = p.parse_args()
    if args.mode == "capture":
        if args.database is None or not args.source_root:
            p.error("capture requires --database and at least one --source-root")
        capture(args)
    else:
        restore(args)


if __name__ == "__main__":
    main()
