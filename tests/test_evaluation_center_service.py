from pathlib import Path

from industrial_rag.services.evaluation_center_service import EvaluationCenterService


def _service(tmp_path: Path) -> EvaluationCenterService:
    return EvaluationCenterService(None, tmp_path)  # type: ignore[arg-type]


def _row(question_id: str, *, positive: bool, hit: bool = True, trace: bool = True) -> dict:
    return {
        "id": question_id,
        "query": f"question {question_id}",
        "expects_evidence": positive,
        "answer_status": "success" if positive else "insufficient_evidence",
        "citation_match": hit,
        "negative_case_passed": not positive,
        "trace_complete": trace,
        "citation_trace": [{"document_name": "manual.pdf", "page": 2}] if hit and positive else [],
        "latency_ms": 10,
    }


def test_artifact_payload_exposes_gate_metrics(tmp_path: Path) -> None:
    payload = _service(tmp_path)._artifact_payload(
        [_row("Q1", positive=True), _row("Q2", positive=False)],
        tmp_path / "run.jsonl",
        None,
        "available",
    )

    assert payload["metrics"] == {
        "question_count": 2,
        "positive_match_count": 1,
        "positive_question_count": 1,
        "negative_passed_count": 1,
        "negative_question_count": 1,
        "citation_gate": True,
        "trace_gate": True,
        "negative_unsupported_gate": True,
        "latency_ms": 10,
    }


def test_compare_marks_question_and_metric_changes(tmp_path: Path) -> None:
    service = _service(tmp_path)
    before = service._artifact_payload([_row("Q1", positive=True, hit=False)], tmp_path / "before.jsonl", None, "available")
    after = service._artifact_payload([_row("Q1", positive=True, hit=True)], tmp_path / "after.jsonl", None, "available")

    comparison = service._compare(after, before)

    assert comparison["status"] == "comparable"
    assert comparison["metrics"]["positive_match_count"] == 1
    assert comparison["questions"][0]["changed"] is True


def test_compare_rejects_different_question_identity(tmp_path: Path) -> None:
    service = _service(tmp_path)
    before = service._artifact_payload([_row("Q1", positive=True)], tmp_path / "before.jsonl", None, "available")
    after = service._artifact_payload([_row("Q2", positive=True)], tmp_path / "after.jsonl", None, "available")

    comparison = service._compare(after, before)

    assert comparison["status"] == "not_comparable"
    assert "identity" in comparison["reason"]


def test_g1_blocked_header_is_not_a_negative_question_or_a_pass(tmp_path):
    service = _service(tmp_path)
    payload = service._artifact_payload([{"schema": "g1-validation-v1", "summary": {
        "outcome": "BLOCKED", "run": {"measurement_status": "NOT_MEASURED"},
        "policy_snapshot": {"questions": [], "effective_questions_sha256": "a" * 64}
    }}], tmp_path / "blocked.jsonl", None, "blocked")
    assert payload["questions"] == [] and payload["metrics"]["question_count"] == 0
    assert payload["gates"]["citation"] is None and payload["gates"]["trace"] is None
    assert service._compare(payload, payload)["status"] == "not_comparable"


def test_g1_same_id_different_question_hash_is_not_comparable(tmp_path):
    service = _service(tmp_path)
    payload = service._artifact_payload([_row("Q1", positive=True)], tmp_path / "one.jsonl", None, "available")
    other = {**payload, "effective_questions_sha256": "changed"}
    assert service._compare(payload, other)["status"] == "not_comparable"


def test_zero_positive_legacy_artifact_never_passes_positive_gates(tmp_path):
    payload = _service(tmp_path)._artifact_payload([_row("N1", positive=False)], tmp_path / "negative.jsonl", None, "available")
    assert payload["gates"]["citation"] is False and payload["gates"]["trace"] is False


def test_g1_header_official_gates_override_row_recalculation(tmp_path):
    service = _service(tmp_path)
    header = {
        "schema": "g1-validation-v1",
        "summary": {
            "outcome": "PASSED",
            "run": {"measurement_status": "MEASURED"},
            "policy_snapshot": {
                "effective_questions_sha256": "a" * 64,
                "questions": [
                    {"id": "S001", "question": "Q1", "expects_evidence": True},
                    {"id": "S002", "question": "Q2", "expects_evidence": True},
                    {"id": "N001", "question": "N1", "expects_evidence": False},
                ],
            },
            "gates": {
                "citation_traceability": {"passed": True, "status": "PASS"},
                "trace_complete_1_0": {"passed": True, "status": "PASS"},
                "negative_unsupported_0": {"passed": True, "status": "PASS"},
            },
        },
    }
    rows = [
        _row("S001", positive=True, hit=True, trace=True),
        {**_row("S002", positive=True, hit=True, trace=False), "answer_status": "insufficient_evidence", "citation_trace": []},
        _row("N001", positive=False, hit=True, trace=True),
    ]
    payload = service._artifact_payload([header, *rows], tmp_path / "passed.jsonl", None, "passed")
    assert payload["metrics"]["trace_gate"] is True
    assert payload["gates"]["trace"] is True
    assert payload["metrics"]["citation_gate"] is True
    assert payload["metrics"]["negative_unsupported_gate"] is True


def test_compare_explains_not_measured_status(tmp_path: Path) -> None:
    service = _service(tmp_path)
    measured = service._artifact_payload([_row("Q1", positive=True)], tmp_path / "measured.jsonl", None, "passed")
    blocked = service._artifact_payload(
        [{
            "schema": "g1-validation-v1",
            "summary": {
                "outcome": "BLOCKED",
                "run": {"measurement_status": "NOT_MEASURED"},
                "policy_snapshot": {"questions": [], "effective_questions_sha256": "a" * 64},
            },
        }],
        tmp_path / "blocked.jsonl",
        None,
        "blocked",
    )

    comparison = service._compare(measured, blocked)

    assert comparison["status"] == "not_comparable"
    assert "NOT_MEASURED" in comparison["reason"]


def test_compare_explains_legacy_without_fingerprint_both_directions(tmp_path: Path) -> None:
    service = _service(tmp_path)
    legacy = service._artifact_payload([_row("Q1", positive=True)], tmp_path / "legacy.jsonl", None, "archived")
    modern = {**legacy, "effective_questions_sha256": "b" * 64}

    modern_vs_legacy = service._compare(modern, legacy)
    legacy_vs_modern = service._compare(legacy, modern)

    assert modern_vs_legacy["status"] == "not_comparable"
    assert "对比版本为旧格式评估产物" in modern_vs_legacy["reason"]
    assert legacy_vs_modern["status"] == "not_comparable"
    assert "当前版本为旧格式评估产物" in legacy_vs_modern["reason"]


def test_compare_explains_different_question_fingerprints(tmp_path: Path) -> None:
    service = _service(tmp_path)
    base = service._artifact_payload([_row("Q1", positive=True)], tmp_path / "base.jsonl", None, "passed")
    before = {**base, "effective_questions_sha256": "a" * 64}
    after = {**base, "effective_questions_sha256": "b" * 64}

    comparison = service._compare(after, before)

    assert comparison["status"] == "not_comparable"
    assert "题集指纹" in comparison["reason"]


def test_compare_explains_different_question_counts(tmp_path: Path) -> None:
    service = _service(tmp_path)
    before = service._artifact_payload([_row("Q1", positive=True)], tmp_path / "before.jsonl", None, "archived")
    after = service._artifact_payload(
        [_row("Q1", positive=True), _row("Q2", positive=True)],
        tmp_path / "after.jsonl",
        None,
        "passed",
    )

    comparison = service._compare(after, before)

    assert comparison["status"] == "not_comparable"
    assert "当前 2 题，对比版本 1 题" in comparison["reason"]
    assert "question identity" in comparison["reason"]
