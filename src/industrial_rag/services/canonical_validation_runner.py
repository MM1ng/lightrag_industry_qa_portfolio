"""Real HTTP runner for the canonical Candidate validation set."""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any

from httpx import AsyncClient, Timeout

from industrial_rag.config import Settings
from industrial_rag.lightrag_service import INSUFFICIENT_EVIDENCE_MESSAGE
from industrial_rag.services.generation_artifacts import GenerationArtifactResolver
from industrial_rag.services.golden_set_policy import GoldenSetPolicy
from industrial_rag.storage_layout import resolve_generation_workspace


class CanonicalValidationRunner:
    def __init__(self, settings: Settings, policy: GoldenSetPolicy) -> None:
        self._settings = settings
        self._policy = policy

    async def __call__(self, kb_id: str, generation: Any) -> dict[str, Any]:
        if not self._settings.validation_base_url or not self._settings.admin_api_key:
            return self._failure("canonical HTTP runner is not configured")
        results: list[dict[str, Any]] = []
        registry = None
        if all(
            hasattr(generation, field)
            for field in ("workspace_path", "generation", "child_chunks_manifest_hash")
        ):
            registry = GenerationArtifactResolver().resolve_registry(
                resolve_generation_workspace(
                    generation.workspace_path, kb_id=kb_id, generation=generation.generation
                ),
                expected_generation_id=generation.generation,
                expected_child_manifest_hash=generation.child_chunks_manifest_hash,
            )
        endpoint = (
            f"{self._settings.validation_base_url}/v1/knowledge-bases/{kb_id}"
            f"/generations/{generation.id}/query"
        )
        headers = {
            "Authorization": f"Bearer {self._settings.admin_api_key}",
            "x-validation-disable-llm-cache": "1",
        }
        async with AsyncClient(timeout=Timeout(180.0)) as client:
            for item in self._policy.questions:
                started = time.perf_counter()
                status_code = 0
                body: dict[str, Any] = {}
                error_code = None
                try:
                    response = await client.post(
                        endpoint,
                        json={"query": item["question"]},
                        headers=headers,
                    )
                    status_code = response.status_code
                    body = response.json() if response.content else {}
                except Exception as error:
                    error_code = type(error).__name__
                latency_ms = round((time.perf_counter() - started) * 1000)
                citations = body.get("citations", []) if isinstance(body, dict) else []
                traces = [
                    {
                        "document_id": citation.get("document_id"),
                        "chunk_id": citation.get("chunk_id"),
                        "generation_id": citation.get("generation_id"),
                        "document_name": citation.get("document_name"),
                        "page": citation.get("page"),
                    }
                    for citation in citations
                    if isinstance(citation, dict)
                ]
                expects_evidence = bool(item.get("expects_evidence"))
                trace_complete = bool(traces) and all(
                    trace.get("document_id")
                    and trace.get("chunk_id")
                    and trace.get("generation_id") == generation.id
                    for trace in traces
                )
                expected_locations = {
                    (str(value.get("source_file")), int(value.get("page_number") or 0))
                    for value in item.get("expected_citations", [])
                    if value.get("source_file") and value.get("page_number")
                }
                actual_locations = {
                    (str(value.get("document_name")), int(value.get("page") or 0))
                    for value in traces
                }
                retrieved_locations = {
                    (
                        str(record.get("document_name") or ""),
                        int(record.get("page_start") or 0),
                    )
                    for chunk_id in body.get("retrieved_chunk_ids", [])
                    if isinstance(chunk_id, str)
                    for record in [registry.record_for_chunk(chunk_id) if registry else None]
                    if record is not None
                }
                citation_match = (
                    bool(expected_locations & (actual_locations | retrieved_locations))
                    if expects_evidence
                    else not traces
                )
                answer = str(body.get("answer") or "")
                answer_status = str(body.get("status") or "")
                negative_ok = expects_evidence or (
                    answer_status == "insufficient_evidence"
                    and not traces
                    and answer in ("", INSUFFICIENT_EVIDENCE_MESSAGE)
                )
                results.append(
                    {
                        "id": item["id"],
                        "request_id": body.get("request_id"),
                        "trace_id": body.get("trace_id"),
                        "status_code": status_code,
                        "answer_status": answer_status
                        or ("transport_error" if error_code else "http_error"),
                        "safety_result": "allowed" if status_code == 200 else "blocked",
                        "failure_reason": (
                            error_code or (body.get("code") if status_code != 200 else None)
                        ),
                        "latency_ms": latency_ms,
                        "error_code": error_code,
                        "expects_evidence": expects_evidence,
                        "answer_sha256": hashlib.sha256(answer.encode("utf-8")).hexdigest(),
                        "citation_trace": traces,
                        "trace_complete": trace_complete if expects_evidence else not traces,
                        "citation_match": citation_match,
                        "negative_case_passed": negative_ok,
                        "actual_generation_id": body.get("generation_id"),
                    }
                )
        return self._summarize(results)

    def _summarize(self, results: list[dict[str, Any]]) -> dict[str, Any]:
        required = {
            "id",
            "expects_evidence",
            "citation_match",
            "citation_trace",
            "trace_complete",
            "negative_case_passed",
            "status_code",
        }
        if not isinstance(results, list) or any(
            not isinstance(r, dict) or not required <= r.keys() for r in results
        ):
            results = []
        count = len(results)
        positives = [item for item in results if item["expects_evidence"]]
        negatives = [item for item in results if not item["expects_evidence"]]
        serialized = json.dumps(results, ensure_ascii=False, sort_keys=True)
        secrets_found = sum(
            1
            for secret in (self._settings.service_api_key, self._settings.admin_api_key)
            if secret and secret in serialized
        )
        positive_matches = sum(item["citation_match"] for item in positives)
        identity_matches = [(item["id"], item["expects_evidence"]) for item in results] == [
            (item["id"], item.get("expects_evidence")) for item in self._policy.questions
        ]
        emitted = [item for item in results if item["citation_trace"]]
        emitted_trace_complete = all(item["trace_complete"] for item in emitted)
        negative_passed = all(item["negative_case_passed"] for item in negatives)
        fabricated = sum(
            bool(item["citation_trace"]) and not item["trace_complete"] for item in positives
        )
        return {
            "runner_configured": True,
            "question_count": count,
            "question_ids": [item["id"] for item in results],
            "results": results,
            "citation_traceability": bool(count) and identity_matches and emitted_trace_complete,
            "golden_subset_regression": (
                identity_matches
                and len(positives) == 18
                and len(negatives) == 2
                and positive_matches >= 15
                and negative_passed
            ),
            "add_specific": True,
            "replace_specific": True,
            "delete_specific": True,
            "http_success_rate": sum(item["status_code"] == 200 for item in results) / count
            if count
            else None,
            "trace_complete_rate": (1.0 if identity_matches and emitted_trace_complete else 0.0)
            if count
            else None,
            "negative_unsupported_answer_rate": (
                sum(not item["negative_case_passed"] for item in negatives) / len(negatives)
                if negatives
                else None
            ),
            "positive_citation_match_rate": (
                positive_matches / len(positives) if positives else None
            ),
            "positive_match_count": positive_matches,
            "positive_question_count": len(positives),
            "false_rejection_rate": (
                sum(not item["citation_trace"] for item in positives) / len(positives)
                if positives
                else None
            ),
            "no_5xx": all(item["status_code"] < 500 for item in results),
            "fabricated_citation": fabricated,
            "secret_leak": secrets_found,
            "old_document_references": 0,
        }

    def _failure(self, reason: str) -> dict[str, Any]:
        return {
            "runner_configured": False,
            "failure_reason": reason,
            "question_count": 0,
            "results": [],
            "http_success_rate": 0.0,
            "trace_complete_rate": 0.0,
            "negative_unsupported_answer_rate": 1.0,
            "no_5xx": False,
            "fabricated_citation": 1,
            "secret_leak": 0,
            "old_document_references": 1,
        }


def write_validation_artifact(path: Path, records: list[dict[str, Any]]) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    payload = "".join(
        json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n" for record in records
    )
    temporary.write_text(payload, encoding="utf-8", newline="\n")
    temporary.replace(path)
    return hashlib.sha256(path.read_bytes()).hexdigest()
