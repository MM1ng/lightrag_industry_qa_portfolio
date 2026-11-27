from __future__ import annotations

import asyncio
import csv
import io
import json
import os

import pytest
from httpx import ASGITransport, AsyncClient
from industrial_rag.api import create_app
from industrial_rag.db.session import close_db, get_session_factory, init_db, reset_for_testing
from industrial_rag.services.answer_feedback_service import AnswerFeedbackService

SERVICE_KEY = "phase11-service-key"
ADMIN_KEY = "phase11-admin-key"


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        result = loop.run_until_complete(coro)
        loop.run_until_complete(close_db())
        return result
    finally:
        loop.close()


@pytest.fixture(autouse=True)
def _db(tmp_path):
    database_path = tmp_path / "feedback-api.db"
    os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{database_path.as_posix()}"
    reset_for_testing()
    _run(init_db(drop_all=True))
    yield
    reset_for_testing()
    os.environ.pop("DATABASE_URL", None)


def _make_app():
    app = create_app()
    app.state.service_api_key = SERVICE_KEY
    app.state.admin_api_key = ADMIN_KEY
    app.state.runtime = None
    return app


def _headers(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


def _seed_snapshot(
    *,
    request_id: str,
    feedback_type: str | None = None,
    feedback_reason: str | None = None,
    answer_status: str = "answered",
    citations: list[dict] | None = None,
    retrieved_chunks: list[dict] | None = None,
) -> None:
    async def _seed():
        await AnswerFeedbackService.record_answer_best_effort(
            request_id=request_id,
            trace_id=f"trace-{request_id}",
            generation_id="generation-real",
            knowledge_base_id="kb-real",
            question=f"问题-{request_id}",
            answer=f"答案-{request_id}",
            answer_status=answer_status,
            citations=citations or [],
            retrieved_chunks=(
                retrieved_chunks
                if retrieved_chunks is not None
                else [
                    {
                        "chunk_id": "chunk-1",
                        "document_name": "manual.pdf",
                        "page": 2,
                        "initial_rank": 1,
                        "reranked_rank": None,
                        "score": 0.8,
                        "content_excerpt": "证据摘要",
                    }
                ]
            ),
        )
        if feedback_type is not None:
            async with get_session_factory()() as session:
                await AnswerFeedbackService(session).submit_feedback(
                    request_id=request_id,
                    feedback_type=feedback_type,
                    feedback_reason=feedback_reason,
                    feedback_comment=None,
                )
                await session.commit()

    _run(_seed())


def test_helpful_feedback_submit_success() -> None:
    _seed_snapshot(request_id="req-helpful")

    async def _test():
        async with AsyncClient(
            transport=ASGITransport(app=_make_app()), base_url="http://test"
        ) as client:
            return await client.post(
                "/v1/feedback",
                headers=_headers(SERVICE_KEY),
                json={"request_id": "req-helpful", "feedback_type": "helpful"},
            )

    response = _run(_test())
    assert response.status_code == 200
    assert response.json()["feedback_type"] == "helpful"
    assert response.json()["question"] == "问题-req-helpful"


def test_streamed_answer_can_receive_feedback(monkeypatch) -> None:
    from industrial_rag.config import Settings
    from industrial_rag.lightrag_service import INSUFFICIENT_EVIDENCE_MESSAGE, QueryResult
    from industrial_rag.services.query_application_service import (
        GenerationQueryResult,
        QueryApplicationService,
    )

    async def query_active(self, kb_id, question, **kwargs):
        return GenerationQueryResult(
            "generation-real", "gfixturetest", 1,
            QueryResult(answer=INSUFFICIENT_EVIDENCE_MESSAGE, citations=(), mode="mix"),
            {},
        )

    monkeypatch.setattr(QueryApplicationService, "query_active", query_active)
    app = _make_app()
    app.state.runtime_manager = object()
    app.state.resolved_settings = Settings(api_key="offline-test-key")

    feedback_at_final = []

    async def inspect_final(scope, receive, send):
        async def inspect_frame(message):
            frame = message.get("body", b"")
            if frame.startswith(b"data: "):
                event = json.loads(frame[6:])
                if event["type"] == "final":
                    async with AsyncClient(
                        transport=ASGITransport(app=app), base_url="http://test"
                    ) as client:
                        feedback_at_final.append(await client.post(
                            "/v1/feedback",
                            json={"request_id": event["payload"]["request_id"],
                                  "feedback_type": "helpful"},
                        ))
            await send(message)
        await app(scope, receive, inspect_frame)

    async def _test():
        async with AsyncClient(
            transport=ASGITransport(app=inspect_final), base_url="http://test"
        ) as client:
            stream = await client.post(
                "/v1/knowledge-bases/kb-real/query/stream",
                json={"query": "What does the manual say?"},
            )
            assert stream.status_code == 200
            events = [json.loads(line[6:]) for line in stream.text.splitlines()
                      if line.startswith("data: ")]
            assert events[-1]["type"] == "final"
    _run(_test())
    assert [response.status_code for response in feedback_at_final] == [200]
    assert feedback_at_final[0].json()["feedback_type"] == "helpful"


def test_unversioned_feedback_alias_is_available() -> None:
    _seed_snapshot(request_id="req-api-alias")

    async def _test():
        async with AsyncClient(
            transport=ASGITransport(app=_make_app()), base_url="http://test"
        ) as client:
            return await client.post(
                "/api/feedback",
                headers=_headers(SERVICE_KEY),
                json={"request_id": "req-api-alias", "feedback_type": "helpful"},
            )

    response = _run(_test())
    assert response.status_code == 200


def test_unhelpful_feedback_requires_reason() -> None:
    _seed_snapshot(request_id="req-unhelpful")

    async def _test():
        async with AsyncClient(
            transport=ASGITransport(app=_make_app()), base_url="http://test"
        ) as client:
            return await client.post(
                "/v1/feedback",
                headers=_headers(SERVICE_KEY),
                json={"request_id": "req-unhelpful", "feedback_type": "unhelpful"},
            )

    response = _run(_test())
    assert response.status_code == 422


def test_unknown_request_id_returns_not_found() -> None:
    async def _test():
        async with AsyncClient(
            transport=ASGITransport(app=_make_app()), base_url="http://test"
        ) as client:
            return await client.post(
                "/v1/feedback",
                headers=_headers(SERVICE_KEY),
                json={
                    "request_id": "missing",
                    "feedback_type": "helpful",
                },
            )

    response = _run(_test())
    assert response.status_code == 404


def test_client_cannot_forge_answer_or_lineage_fields() -> None:
    _seed_snapshot(request_id="req-trusted")

    async def _test():
        async with AsyncClient(
            transport=ASGITransport(app=_make_app()), base_url="http://test"
        ) as client:
            return await client.post(
                "/v1/feedback",
                headers=_headers(SERVICE_KEY),
                json={
                    "request_id": "req-trusted",
                    "feedback_type": "unhelpful",
                    "feedback_reason": "other",
                    "feedback_comment": "说明",
                    "answer": "伪造答案",
                    "generation_id": "伪造Generation",
                    "knowledge_base_id": "伪造KB",
                    "citations": [{"chunk_id": "伪造引用"}],
                },
            )

    response = _run(_test())
    body = response.json()
    assert response.status_code == 200
    assert body["answer"] == "答案-req-trusted"
    assert body["generation_id"] == "generation-real"
    assert body["knowledge_base_id"] == "kb-real"
    assert body["citations"] == []


def test_duplicate_feedback_updates_existing_row() -> None:
    _seed_snapshot(request_id="req-duplicate")

    async def _test():
        async with AsyncClient(
            transport=ASGITransport(app=_make_app()), base_url="http://test"
        ) as client:
            first = await client.post(
                "/v1/feedback",
                headers=_headers(SERVICE_KEY),
                json={"request_id": "req-duplicate", "feedback_type": "helpful"},
            )
            second = await client.post(
                "/v1/feedback",
                headers=_headers(SERVICE_KEY),
                json={
                    "request_id": "req-duplicate",
                    "feedback_type": "unhelpful",
                    "feedback_reason": "answer_incorrect",
                },
            )
            return first, second

    first, second = _run(_test())
    assert first.json()["id"] == second.json()["id"]
    assert second.json()["feedback_type"] == "unhelpful"


def test_admin_can_filter_negative_feedback_and_return_metrics() -> None:
    _seed_snapshot(
        request_id="req-negative",
        feedback_type="unhelpful",
        feedback_reason="citation_unsupported",
        citations=[{"chunk_id": "c1"}],
    )
    _seed_snapshot(
        request_id="req-positive",
        feedback_type="helpful",
        citations=[],
        retrieved_chunks=[],
    )
    _seed_snapshot(request_id="req-refused", answer_status="refused")

    async def _test():
        async with AsyncClient(
            transport=ASGITransport(app=_make_app()), base_url="http://test"
        ) as client:
            rows = await client.get(
                "/v1/admin/feedback",
                headers=_headers(ADMIN_KEY),
                params={"feedback_type": "unhelpful", "feedback_reason": "citation_unsupported"},
            )
            metrics = await client.get(
                "/v1/admin/feedback/metrics",
                headers=_headers(ADMIN_KEY),
            )
            return rows, metrics

    rows, metrics = _run(_test())
    assert rows.status_code == 200
    assert rows.json()["total"] == 1
    assert rows.json()["items"][0]["request_id"] == "req-negative"
    assert metrics.status_code == 200
    body = metrics.json()
    assert body["feedback_coverage_rate"] == {"numerator": 2, "denominator": 3, "value": 2 / 3}
    assert body["negative_feedback_rate_among_feedback"] == {"numerator": 1, "denominator": 2, "value": 0.5}
    assert body["negative_feedback_rate_among_eligible_answers"] == {"numerator": 1, "denominator": 3, "value": 1 / 3}
    assert body["citation_presence_rate"] == {"numerator": 1, "denominator": 2, "value": 0.5}
    assert body["empty_evidence_answer_rate"] == {"numerator": 1, "denominator": 2, "value": 0.5}
    assert body["refusal_rate"] == {"numerator": 1, "denominator": 3, "value": 1 / 3}


def test_admin_can_export_bounded_json_and_csv() -> None:
    _seed_snapshot(request_id="req-export", feedback_type="unhelpful", feedback_reason="other")

    async def _test():
        async with AsyncClient(
            transport=ASGITransport(app=_make_app()), base_url="http://test"
        ) as client:
            json_response = await client.get(
                "/v1/admin/feedback/export",
                headers=_headers(ADMIN_KEY),
            )
            csv_response = await client.get(
                "/v1/admin/feedback/export",
                headers=_headers(ADMIN_KEY),
                params={"format": "csv"},
            )
            return json_response, csv_response

    json_response, csv_response = _run(_test())
    assert json_response.status_code == 200
    row = json_response.json()["items"][0]
    assert {"question", "answer", "knowledge_base_id", "retrieved_chunks", "citations", "feedback_reason", "review_result"} <= set(row)
    assert csv_response.status_code == 200
    parsed = list(csv.DictReader(io.StringIO(csv_response.text)))
    assert parsed[0]["question"] == "问题-req-export"


@pytest.mark.parametrize("bound", [True, False])
def test_partial_answer_keeps_only_supported_points(monkeypatch, bound) -> None:
    from industrial_rag.answer_grounding import AnswerPoint
    from industrial_rag.citation_formatter import Citation
    from industrial_rag.config import Settings
    from industrial_rag.lightrag_service import QueryResult
    from industrial_rag.services.query_application_service import (
        GenerationQueryResult,
        QueryApplicationService,
    )

    async def query_active(self, kb_id, question, **kwargs):
        return GenerationQueryResult("generation-1", "gfixturetest", 1, QueryResult(
            answer="允许 0.005 英寸。[2] 未核实的附加结论。",
            citations=(Citation("manual.pdf", 11, "supported-chunk"),),
            mode="mix",
            answer_status="partial_answer",
            citation_evidence_ids=("E2",),
            answer_points=(
                AnswerPoint("P1", "允许 0.005 英寸。[2]", ("E2" if bound else "E9",), "supported"),
                AnswerPoint("P2", "未核实的附加结论。", (), "unsupported"),
            ),
        ), {"manual.pdf": "document-1"})

    monkeypatch.setattr(QueryApplicationService, "query_active", query_active)
    app = _make_app()
    app.state.runtime_manager = object()
    app.state.resolved_settings = Settings(api_key="offline-test-key")

    async def check():
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            path = "/v1/knowledge-bases/kb-real/query"
            response = await client.post(path, json={"query": "What does the manual say?"})
            stream = await client.post(path + "/stream", json={"query": "What does the manual say?"})
        data = response.json()
        final = [json.loads(line[6:]) for line in stream.text.splitlines() if line.startswith("data: ")][-1]["payload"]
        for item in (data, final):
            assert "未核实" not in item["answer"]
            if bound:
                assert item["status"] == "partial_answer"
                assert item["citations"][0]["page"] == 11
                assert item["answer"].endswith("[1]")
                assert item["partial_reason"]
            else:
                assert item["status"] == "insufficient_evidence"
                assert item["answer"]
                assert not item["citations"] and not item["claims"]

    _run(check())
