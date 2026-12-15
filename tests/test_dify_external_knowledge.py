from __future__ import annotations

import asyncio

from httpx import ASGITransport, AsyncClient
from industrial_rag.api import create_app
from industrial_rag.config import Settings
from industrial_rag.lightrag_service import QueryResult
from industrial_rag.services.query_application_service import (
    GenerationQueryResult,
    QueryApplicationService,
)

SERVICE_KEY = "dify-test-service-key-32-characters"
ADMIN_KEY = "dify-test-admin-key-32-characters!!"


def _run(coro):
    return asyncio.run(coro)


def test_dify_retrieval_requires_auth_and_enforces_schema_filtering(monkeypatch) -> None:
    captured: list[tuple[str, str | None, int | None]] = []

    async def _fake_retrieve_active(self, kb_id, question, *, retrieval_mode=None, top_k=None):
        captured.append((kb_id, retrieval_mode, top_k))
        if "不存在" in question:
            return GenerationQueryResult(
                generation_id="gen-1",
                generation_name="gen_1",
                generation_epoch=1,
                result=QueryResult("", (), retrieval_mode or "mix", answer_status="insufficient_evidence"),
                citation_document_ids={},
            )
        return GenerationQueryResult(
            generation_id="gen-1",
            generation_name="gen_1",
            generation_epoch=1,
            result=QueryResult(
                "",
                (),
                retrieval_mode or "mix",
                retrieved_records=(
                    {
                        "title": "manual_b.pdf（第 8 页）",
                        "content": "[来源：manual_b.pdf，第 8 页]\n低分切片",
                        "score": 0.42,
                        "metadata": {"document_name": "manual_b.pdf", "page": 8},
                    },
                    {
                        "title": "manual_a.pdf（第 3 页）",
                        "content": "[来源：manual_a.pdf，第 3 页]\n高分核心规格",
                        "score": 0.93,
                        "metadata": {"document_name": "manual_a.pdf", "page": 3},
                    },
                ),
            ),
            citation_document_ids={},
        )

    monkeypatch.setattr(QueryApplicationService, "retrieve_active", _fake_retrieve_active)

    app = create_app()
    app.state.service_api_key = SERVICE_KEY
    app.state.admin_api_key = ADMIN_KEY
    app.state.runtime_manager = object()
    app.state.resolved_settings = Settings(api_key="test-key")

    async def _test():
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            unauth = await client.post(
                "/v1/dify/retrieval",
                json={"knowledge_id": "kb-1", "query": "DDR5 插槽数量"},
            )
            ok = await client.post(
                "/v1/dify/retrieval",
                headers={"Authorization": f"Bearer {SERVICE_KEY}"},
                json={
                    "knowledge_id": "kb-1:naive",
                    "query": "DDR5 插槽数量",
                    "retrieval_setting": {"top_k": 1, "score_threshold": 0.5},
                },
            )
            empty = await client.post(
                "/v1/dify/retrieval",
                headers={"Authorization": f"Bearer {ADMIN_KEY}"},
                json={
                    "knowledge_id": "kb-1",
                    "query": "不存在的参数",
                    "retrieval_setting": {"top_k": 5, "score_threshold": 0.0},
                },
            )
            bad_mode = await client.post(
                "/v1/dify/retrieval",
                headers={"Authorization": f"Bearer {SERVICE_KEY}"},
                json={"knowledge_id": "kb-1:unknown", "query": "hello"},
            )
            return unauth, ok, empty, bad_mode

    unauth, ok, empty, bad_mode = _run(_test())
    assert unauth.status_code == 401
    assert ok.status_code == 200
    body = ok.json()
    assert len(body["records"]) == 1
    assert body["records"][0]["title"] == "manual_a.pdf（第 3 页）"
    assert body["records"][0]["score"] == 0.93
    assert isinstance(body["records"][0]["metadata"], dict)
    assert body["records"][0]["metadata"]["page"] == 3
    assert captured[0] == ("kb-1", "naive", 1)

    assert empty.status_code == 200
    assert empty.json() == {"records": []}
    assert bad_mode.status_code == 422
