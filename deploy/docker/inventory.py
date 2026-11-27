"""Read-only comparison manifest for restored application and Qdrant data."""
import hashlib
import json
import os
import sqlite3
from pathlib import Path
from urllib.request import Request, urlopen


def stable_json(value):
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
        default=lambda value: {"binary_sha256": hashlib.sha256(value).hexdigest()},
    ).encode()


def digest(value):
    return hashlib.sha256(stable_json(value)).hexdigest()


def sql_manifest():
    path = Path("/app/data/db/industrial_rag.db")
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as db:
        db.execute("begin")
        if db.execute("pragma quick_check").fetchone() != ("ok",):
            raise RuntimeError("SQLite quick_check failed")
        tables = {}
        for (name,) in db.execute(
            "select name from sqlite_master where type='table' order by name"
        ).fetchall():
            ident = '"' + name.replace('"', '""') + '"'
            columns = db.execute(f"pragma table_info({ident})").fetchall()
            order = ",".join(str(i + 1) for i in range(len(columns)))
            h = hashlib.sha256()
            count = 0
            for row in db.execute(f"select * from {ident} order by {order}"):
                h.update(stable_json(row) + b"\n")
                count += 1
            tables[name] = {"rows": count, "sha256": h.hexdigest()}
        active = db.execute(
            "select k.id,g.id,g.generation,k.chunk_count from knowledge_bases k "
            "join vector_index_generations g on g.id=k.active_vector_generation_id "
            "order by k.id"
        ).fetchall()
        integrity = sorted(map(str, db.execute("pragma foreign_key_check").fetchall()))
        return {"tables": tables, "active": active, "foreign_key_check": integrity}


def qdrant_manifest():
    base = os.environ["QDRANT_URL"].rstrip("/")
    headers = {"Content-Type": "application/json"}
    if os.environ.get("QDRANT_API_KEY"):
        headers["api-key"] = os.environ["QDRANT_API_KEY"]

    def req(path, body=None):
        request = Request(
            base + path, data=None if body is None else stable_json(body), headers=headers
        )
        with urlopen(request, timeout=10) as response:
            return json.load(response)["result"]

    collections = {}
    for item in req("/collections")["collections"]:
        name = item["name"]
        endpoint = "/collections/" + name
        metadata = req(endpoint)
        count = req(endpoint + "/points/count", {"exact": True})["count"]
        sample = req(
            endpoint + "/points/scroll", {"limit": 3, "with_payload": True, "with_vector": True}
        )["points"]
        collections[name] = {
            "points": count,
            "shape_sha256": digest({
                "params": metadata["config"]["params"], "payload_schema": metadata["payload_schema"]
            }),
            "sample_sha256": digest(sample),
        }
    return {
        "collections": collections,
        "aliases": sorted(req("/aliases")["aliases"], key=lambda alias: alias["alias_name"]),
    }


if __name__ == "__main__":
    print(json.dumps({"sqlite": sql_manifest(), "qdrant": qdrant_manifest()}, sort_keys=True))
