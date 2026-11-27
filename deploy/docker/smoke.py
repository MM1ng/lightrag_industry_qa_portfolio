"""Check the restored stack through its single loopback gateway."""
import argparse
import hashlib
import json
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urljoin
from urllib.request import ProxyHandler, Request, build_opener

import pymupdf
from dotenv import dotenv_values

KB = "c6e9f2fb47e54ab9b55891da2b3658c9"
PREFIX = f"/v1/knowledge-bases/{KB}"
GEN = "09570550f8c04336ada57ae83aeb17b8"
DOC1 = "296f24e9de574c5a8cbc99a8333e807b"
DOC2 = "386ae64397f0481f85c186f720937288"

p = argparse.ArgumentParser()
p.add_argument("--origin", required=True, choices=("http://127.0.0.1:5180", "http://127.0.0.1:5181"))
p.add_argument("--env-file", type=Path, required=True)
p.add_argument("--receipt", type=Path, required=True)
p.add_argument("--reference-uploads", type=Path, required=True)
p.add_argument("--query", action="store_true")
p.add_argument("--write-fixture", action="store_true")
a = p.parse_args()

if a.write_fixture and not (a.origin.endswith(":5180") and a.query):
    p.error("Only rehearsal accepts write fixtures, after a real query")

keys = dotenv_values(a.env_file)
admin = (keys.get("ADMIN_API_KEY") or "").strip()
service = (keys.get("SERVICE_API_KEY") or "").strip()
assert admin and service
client = build_opener(ProxyHandler({}))


def request(path, *, token=None, body=None, headers=None, timeout=12):
    headers = dict(headers or {})
    if token:
        headers["Authorization"] = "Bearer " + token
    if isinstance(body, dict):
        body = json.dumps(body, ensure_ascii=False).encode()
        headers["Content-Type"] = "application/json"
    assert path.startswith("/") and not path.startswith("//")
    return client.open(Request(a.origin + path, data=body, headers=headers), timeout=timeout)


def json_read(path, *, token=None, body=None, timeout=12):
    with request(path, token=token, body=body, timeout=timeout) as response:
        return json.load(response)


def rejects(path, status, token=None):
    try:
        with request(path, token=token):
            raise AssertionError("Expected rejection")
    except HTTPError as e:
        assert e.code == status, e.code


result = {}
for route in ("/chat", "/graph", "/admin/login", f"/admin/knowledge-bases/{KB}/contents"):
    with request(route) as response:
        assert response.status == 200 and "text/html" in response.headers["Content-Type"]
        assert b'id="app"' in response.read()
assert json_read("/readyz")["status"] == "ready"
assert "http" not in json_read("/version").get("version", "")
items = json_read(PREFIX + "/documents?limit=25", token=admin)["items"]
documents = {row["id"]: row for row in items}
assert documents.keys() >= {DOC1, DOC2}
references = {
    DOC1: a.reference_uploads / "t1739cn_77fd7ebf.pdf",
    DOC2: a.reference_uploads / "2196-ANSI-Manual-Chinese_e0f80874.pdf",
}
for doc, reference in references.items():
    with reference.open("rb") as file:
        assert hashlib.file_digest(file, "sha256").hexdigest() == documents[doc]["file_hash"]
with pymupdf.open(references[DOC1]) as original:
    expected_page = original[30].get_text()
with request(PREFIX + "/graph/native?limit=20") as graph:
    assert b"mynetwork" in graph.read(2_000_000)
result["routes_graph_document_list"] = "pass"

src = json_read(PREFIX + f"/documents/{DOC1}/source?page=31&generation_id={GEN}")
assert src["source_available"] and src["page"] == 31 and src["page_context"]
with request(src["source_url"]) as response:
    assert response.headers["Content-Type"] == "application/pdf"
    with pymupdf.open(stream=response.read(), filetype="pdf") as pdf:
        assert len(pdf) == 1 and pdf[0].get_text() == expected_page
rejects(PREFIX + f"/documents/{DOC1}/source-file?page=31&generation_id=wrong", 403)
for doc, last in ((DOC1, 62), (DOC2, 55)):
    path = PREFIX + f"/documents/{doc}/preview?page={last}"
    with request(path, token=admin) as response:
        assert int(response.headers["X-PDF-Page-Count"]) == last
        assert response.read(8) == b"\x89PNG\r\n\x1a\n"
    rejects(path, 401)
    rejects(path, 403, token=service)
result["original_citation_and_admin_previews"] = "pass"

if a.query:
    start = time.monotonic()
    first = None
    final = None
    delta_count = 0
    body = {"query": "离心泵启动前需要检查哪些项目？", "history": []}
    with request(PREFIX + "/query/stream", body=body, timeout=155) as stream:
        assert "text/event-stream" in stream.headers.get("Content-Type", "")
        for line in stream:
            if not line.startswith(b"data: "):
                continue
            if first is None:
                first = time.monotonic() - start
            event = json.loads(line[6:])
            if event["type"] == "delta":
                delta_count += 1
            if event["type"] == "error":
                raise AssertionError(f"Stream error: {event.get('code')}")
            if event["type"] == "final":
                final = event["payload"]
                break
    elapsed = time.monotonic() - start
    assert first is not None and final is not None and delta_count > 0
    assert elapsed - first > 0.3
    assert final["status"] in {"success", "partial_answer"} and final["citations"]
    result["query"] = {"status": final["status"], "citations": len(final["citations"]),
                       "request_id": final["request_id"], "first_event_seconds": round(first, 3),
                       "elapsed_seconds": round(elapsed, 3), "delta_events": delta_count}

if a.write_fixture:
    response = json_read("/v1/feedback", body={"request_id": final["request_id"],
                         "feedback_type":"helpful", "feedback_comment":"Isolated migration check"})
    assert response["feedback_type"] == "helpful"
    alias = json_read("/api/feedback", token=service,
                      body={"request_id": final["request_id"], "feedback_type": "helpful",
                            "feedback_comment": "Isolated migration check"})
    assert alias["id"] == response["id"]
    new = json_read("/v1/knowledge-bases", token=admin, body={
        "name":"IRA migration rehearsal fixture " + str(int(time.time())),
        "description":"Synthetic disposable rehearsal; not for serving or cutover.",
    })
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((48, 72), "Migration verification. Demonstration label: IRA-TEST-001.")
        binary = pdf.tobytes()
    boundary = "ira-rehearsal-20261119"
    data = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"rehearsal.pdf\""
            "\r\nContent-Type: application/pdf\r\n\r\n").encode() + binary + f"\r\n--{boundary}--\r\n".encode()
    with request(f"/v1/knowledge-bases/{new['id']}/documents", token=admin, body=data,
                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}"}, timeout=140) as reply:
        assert reply.status == 202
        entry = json.load(reply)
    assert entry["document_id"] and entry.get("job_id")
    job = json_read(f"/v1/knowledge-bases/{new['id']}/update-jobs/{entry['job_id']}", token=admin)
    assert job["status"] not in {"failed", "recovery_required"}
    result["writes"] = {"feedback": "pass", "fixture_kb": new["id"], "job_id": entry["job_id"],
                        "job_status": job["status"], "job_stage": job["current_stage"],
                        "candidate_generation_id": job.get("candidate_generation_id")}

a.receipt.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
print(json.dumps(result, ensure_ascii=False))
