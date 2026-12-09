from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from httpx import ASGITransport, AsyncClient
from industrial_rag.api import create_app
from industrial_rag.config import Settings
from industrial_rag.db.session import close_db, get_session_factory, init_db, reset_for_testing
from industrial_rag.services.answer_feedback_service import AnswerFeedbackService
from industrial_rag.services.online_evaluation_service import (
    _BACKGROUND_TASKS,
    JudgeOutput,
    OnlineEvaluationService,
    OnlineEvaluationValidationError,
    compute_overall_and_verdict,
    parse_judge_response,
    schedule_sampled_online_evaluation,
)
from sqlalchemy import create_engine, inspect

SERVICE_KEY = "online-eval-service-key"
ADMIN_KEY = "online-eval-admin-key"


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        result = loop.run_until_complete(coro)
        loop.run_until_complete(close_db())
        return result
    finally:
        loop.close()


@pytest.fixture
def isolated_db(tmp_path):
    database_path = tmp_path / "online-eval.db"
    os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{database_path.as_posix()}"
    reset_for_testing()
    _run(init_db(drop_all=True))
    yield
    reset_for_testing()
    os.environ.pop("DATABASE_URL", None)


async def _seed_record(
    *,
    request_id: str,
    kb_id: str = "kb-1",
    gen_id: str = "gen-1",
    answer_status: str = "answered",
    citations: list[dict] | None = None,
    retrieved_chunks: list[dict] | None = None,
    latency_ms: float | None = 120.0,
    feedback_type: str | None = None,
    feedback_reason: str | None = None,
) -> str:
    await AnswerFeedbackService.record_answer_best_effort(
        request_id=request_id,
        trace_id=f"trace-{request_id}",
        generation_id=gen_id,
        knowledge_base_id=kb_id,
        question=f"泵检修问题 {request_id}？",
        answer=f"参考手册说明 {request_id}。",
        answer_status=answer_status,
        citations=citations if citations is not None else [{"chunk_id": "c-1", "document_name": "manual.pdf", "page": 3}],
        retrieved_chunks=(
            retrieved_chunks
            if retrieved_chunks is not None
            else [{
                "chunk_id": "c-1",
                "document_name": "manual.pdf",
                "page": 3,
                "initial_rank": 1,
                "reranked_rank": 1,
                "score": 0.9,
                "content_excerpt": "按规程断电泄压并锁闭开关。",
            }]
        ),
        latency_ms=latency_ms,
    )
    async with get_session_factory()() as session:
        if feedback_type is not None:
            record = await AnswerFeedbackService(session).submit_feedback(
                request_id=request_id,
                feedback_type=feedback_type,
                feedback_reason=feedback_reason,
                feedback_comment=None,
            )
            await session.commit()
            return record.id
        from industrial_rag.repositories.online_evaluation_repository import (
            OnlineEvaluationRepository,
        )

        record = await OnlineEvaluationRepository(session).get_feedback_by_request_id(request_id)
        assert record is not None
        return record.id


def test_parse_judge_response_handles_json_markdown_and_clamping() -> None:
    raw = """```json
    {"faithfulness": 1.3, "answer_relevance": 0.82, "citation_support": -0.1, "rationale": "回答准确，部分数字有轻微偏移。"}
    ```"""
    parsed = parse_judge_response(raw, "qwen-plus")

    assert parsed.faithfulness == 1.0
    assert parsed.answer_relevance == 0.82
    assert parsed.citation_support == 0.0
    assert "回答准确" in parsed.rationale

    with pytest.raises(ValueError, match="JSON"):
        parse_judge_response("not a json payload", "qwen-plus")

    with pytest.raises(ValueError, match="faithfulness"):
        parse_judge_response('{"faithfulness": true, "answer_relevance": 0.9, "citation_support": 0.9}', "qwen-plus")


def test_compute_overall_and_verdict_boundaries() -> None:
    assert compute_overall_and_verdict(JudgeOutput(0.9, 0.9, 0.9, "ok", "m")) == (0.9, "pass")
    # Overall >= 0.8 but faithfulness < 0.75 cannot pass
    assert compute_overall_and_verdict(JudgeOutput(0.7, 0.95, 0.95, "warn", "m"))[1] == "warn"
    assert compute_overall_and_verdict(JudgeOutput(0.6, 0.6, 0.6, "warn", "m"))[1] == "warn"
    assert compute_overall_and_verdict(JudgeOutput(0.3, 0.4, 0.5, "fail", "m"))[1] == "fail"


def test_get_summary_aggregates_metrics_p50_p95_and_ai_scores(isolated_db) -> None:
    async def _test():
        id1 = await _seed_record(
            request_id="req-1",
            kb_id="kb-1",
            answer_status="answered",
            latency_ms=100.0,
            feedback_type="helpful",
        )
        id2 = await _seed_record(
            request_id="req-2",
            kb_id="kb-1",
            answer_status="answered",
            citations=[],
            retrieved_chunks=[],
            latency_ms=300.0,
            feedback_type="unhelpful",
            feedback_reason="answer_incorrect",
        )
        await _seed_record(
            request_id="req-3",
            kb_id="kb-1",
            answer_status="insufficient_evidence",
            citations=[],
            latency_ms=500.0,
        )
        await _seed_record(
            request_id="req-other",
            kb_id="kb-2",
            answer_status="answered",
            latency_ms=999.0,
        )

        scores = {
            "req-1": JudgeOutput(0.9, 0.9, 0.9, "忠实且完整", "qwen-plus"),
            "req-2": JudgeOutput(0.6, 0.7, 0.5, "缺少依据支撑", "qwen-plus"),
        }

        async def _fake_judge(snapshot):
            return scores[snapshot.request_id]

        async with get_session_factory()() as session:
            service = OnlineEvaluationService(
                session,
                settings=Settings(api_key="test-key", online_eval_sample_rate=0.0),
                judge=_fake_judge,
            )
            await service.evaluate_record(id1)
            await service.evaluate_record(id2)
            return await service.get_summary(knowledge_base_id="kb-1")

    summary = _run(_test())
    assert summary["total_queries"] == 3
    assert summary["answered_count"] == 2
    assert summary["insufficient_evidence_count"] == 1
    assert summary["citation_presence_rate"]["numerator"] == 1
    assert summary["citation_presence_rate"]["denominator"] == 2
    assert summary["empty_evidence_rate"]["numerator"] == 1
    assert summary["refusal_rate"]["numerator"] == 1
    assert summary["feedback_coverage_rate"]["numerator"] == 2
    assert summary["negative_feedback_rate"] == {"numerator": 1, "denominator": 2, "value": 0.5}
    assert summary["latency_p50_ms"] == 300.0
    assert summary["latency_p95_ms"] == 500.0
    assert summary["ai_evaluated_count"] == 2
    assert summary["ai_pass_count"] == 1
    assert summary["ai_warn_count"] == 1
    assert summary["ai_fail_count"] == 0
    assert summary["avg_faithfulness"] == 0.75
    assert summary["avg_overall_score"] == 0.75
    assert summary["sample_rate"] == 0.0


def test_evaluate_record_idempotency_force_and_failure_redaction(isolated_db) -> None:
    calls = 0

    async def _test():
        nonlocal calls
        record_id = await _seed_record(request_id="req-idem")
        secret = "dummy-secret-test-token"

        async def _ok_judge(_snapshot):
            nonlocal calls
            calls += 1
            return JudgeOutput(0.85, 0.9, 0.85, f"第 {calls} 次评测", "qwen-plus")

        async with get_session_factory()() as session:
            service = OnlineEvaluationService(
                session,
                settings=Settings(api_key=secret),
                judge=_ok_judge,
            )
            first = await service.evaluate_record(record_id, force=False)
            second = await service.evaluate_record(record_id, force=False)
            forced = await service.evaluate_record(record_id, force=True)

        async def _boom_judge(_snapshot):
            raise RuntimeError(f"upstream failed with {secret}")

        async with get_session_factory()() as session:
            failing = OnlineEvaluationService(
                session,
                settings=Settings(api_key=secret),
                judge=_boom_judge,
            )
            failed = await failing.evaluate_record(record_id, force=True)

        return first, second, forced, failed, secret

    first, second, forced, failed, secret = _run(_test())
    assert calls == 2
    assert first["online_evaluation"]["rationale"] == "第 1 次评测"
    assert second["online_evaluation"]["rationale"] == "第 1 次评测"
    assert forced["online_evaluation"]["rationale"] == "第 2 次评测"
    assert failed["online_evaluation"]["status"] == "failed"
    assert secret not in (failed["online_evaluation"]["error_message"] or "")


def test_evaluate_batch_concurrency_safe_and_filters(isolated_db) -> None:
    async def _test():
        for idx in range(5):
            await _seed_record(
                request_id=f"req-batch-{idx}",
                feedback_type="unhelpful" if idx % 2 == 0 else None,
                feedback_reason="other" if idx % 2 == 0 else None,
            )

        async def _slow_judge(snapshot):
            await asyncio.sleep(0.01)
            return JudgeOutput(0.8, 0.85, 0.9, f"ok:{snapshot.request_id}", "qwen-plus")

        async with get_session_factory()() as session:
            service = OnlineEvaluationService(
                session,
                settings=Settings(api_key="test-key", online_eval_max_concurrency=2),
                judge=_slow_judge,
            )
            with pytest.raises(OnlineEvaluationValidationError):
                await service.evaluate_batch(limit=21)

            batch = await service.evaluate_batch(knowledge_base_id="kb-1", limit=4, only_unscored=True)
            unscored = await service.list_records(knowledge_base_id="kb-1", eval_status="unscored")
            completed = await service.list_records(knowledge_base_id="kb-1", eval_status="completed")
            no_feedback = await service.list_records(knowledge_base_id="kb-1", feedback_type="none")
            return batch, unscored, completed, no_feedback

    batch, unscored, completed, no_feedback = _run(_test())
    assert batch["requested"] == 4
    assert batch["evaluated"] == 4
    assert batch["failed"] == 0
    assert unscored["total"] == 1
    assert completed["total"] == 4
    assert no_feedback["total"] == 2


def test_schedule_sampled_evaluation_zero_and_non_blocking(isolated_db, monkeypatch) -> None:
    called: list[str] = []

    async def _fake_call(self, snapshot):
        await asyncio.sleep(0.01)
        called.append(snapshot.request_id)
        return JudgeOutput(0.9, 0.9, 0.9, "采样评测通过", "qwen-plus")

    monkeypatch.setattr(
        "industrial_rag.services.online_evaluation_service.OpenAIOnlineJudge.__call__",
        _fake_call,
    )

    async def _test():
        await _seed_record(request_id="req-sample")
        zero_scheduled = schedule_sampled_online_evaluation(
            "req-sample",
            settings=Settings(api_key="test-key", online_eval_sample_rate=0.0),
        )
        one_scheduled = schedule_sampled_online_evaluation(
            "req-sample",
            settings=Settings(api_key="test-key", online_eval_sample_rate=1.0),
        )
        if _BACKGROUND_TASKS:
            await asyncio.gather(*list(_BACKGROUND_TASKS))
        async with get_session_factory()() as session:
            rows = await OnlineEvaluationService(session).list_records(eval_status="completed")
            return zero_scheduled, one_scheduled, rows

    zero_scheduled, one_scheduled, rows = _run(_test())
    assert zero_scheduled is False
    assert one_scheduled is True
    assert called == ["req-sample"]
    assert rows["items"][0]["online_evaluation"]["trigger_mode"] == "sampled"


def test_online_evaluation_admin_routes_auth_and_actions(isolated_db, monkeypatch) -> None:
    async def _fake_call(self, snapshot):
        return JudgeOutput(0.88, 0.92, 0.85, "证据充分，回答准确。", "qwen-plus")

    monkeypatch.setattr(
        "industrial_rag.services.online_evaluation_service.OpenAIOnlineJudge.__call__",
        _fake_call,
    )

    async def _test():
        record_id = await _seed_record(request_id="req-route-1")
        await _seed_record(request_id="req-route-2")
        app = create_app()
        app.state.service_api_key = SERVICE_KEY
        app.state.admin_api_key = ADMIN_KEY
        app.state.resolved_settings = Settings(api_key="test-key")

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            unauth = await client.get("/v1/admin/evaluation/online/summary")
            service_only = await client.get(
                "/v1/admin/evaluation/online/summary",
                headers={"Authorization": f"Bearer {SERVICE_KEY}"},
            )
            summary = await client.get(
                "/v1/admin/evaluation/online/summary",
                headers={"Authorization": f"Bearer {ADMIN_KEY}"},
                params={"knowledge_base_id": "kb-1"},
            )
            one = await client.post(
                f"/v1/admin/evaluation/online/records/{record_id}/evaluate",
                headers={"Authorization": f"Bearer {ADMIN_KEY}"},
                json={"force": False},
            )
            batch = await client.post(
                "/v1/admin/evaluation/online/evaluate-batch",
                headers={"Authorization": f"Bearer {ADMIN_KEY}"},
                json={"knowledge_base_id": "kb-1", "limit": 5, "only_unscored": True},
            )
            records = await client.get(
                "/v1/admin/evaluation/online/records",
                headers={"Authorization": f"Bearer {ADMIN_KEY}"},
                params={"knowledge_base_id": "kb-1", "eval_status": "completed"},
            )
            return unauth, service_only, summary, one, batch, records

    unauth, service_only, summary, one, batch, records = _run(_test())
    assert unauth.status_code == 401
    assert service_only.status_code == 403
    assert summary.status_code == 200 and summary.json()["total_queries"] == 2
    assert one.status_code == 200 and one.json()["online_evaluation"]["verdict"] == "pass"
    assert batch.status_code == 200 and batch.json()["evaluated"] == 1
    assert records.status_code == 200 and records.json()["total"] == 2


def test_online_eval_alembic_round_trip(tmp_path, monkeypatch) -> None:
    database_path = tmp_path / "online-eval-mig.db"
    async_url = f"sqlite+aiosqlite:///{database_path.as_posix()}"
    sync_url = f"sqlite:///{database_path.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", async_url)
    reset_for_testing()
    config = Config("alembic.ini")

    command.upgrade(config, "head")
    inspector = inspect(create_engine(sync_url))
    assert "online_evaluations" in inspector.get_table_names()
    assert "latency_ms" in {col["name"] for col in inspector.get_columns("answer_feedback")}

    command.downgrade(config, "g1a1b2c3d4e5")
    inspector = inspect(create_engine(sync_url))
    assert "online_evaluations" not in inspector.get_table_names()
    assert "latency_ms" not in {col["name"] for col in inspector.get_columns("answer_feedback")}

    command.upgrade(config, "head")
    inspector = inspect(create_engine(sync_url))
    assert "online_evaluations" in inspector.get_table_names()
    reset_for_testing()


def test_production_sources_never_mention_ragas() -> None:
    root = Path(__file__).resolve().parents[1] / "src" / "industrial_rag"
    matches = [
        str(path)
        for path in root.rglob("*.py")
        if "ragas" in path.read_text(encoding="utf-8").lower()
    ]
    assert matches == []


def test_build_judge_messages_prioritizes_cited_chunks_and_discrete_rubric() -> None:
    from industrial_rag.services.online_evaluation_service import (
        _build_judge_messages,
        _JudgeSnapshot,
    )

    chunks = tuple(
        {
            "chunk_id": f"c-{i}",
            "document_name": "manual.pdf",
            "page": i,
            "content_excerpt": f"chunk excerpt {i}",
        }
        for i in range(1, 16)
    )
    snap = _JudgeSnapshot(
        feedback_id="fb-1",
        request_id="req-1",
        question="1288H V7 支持多少 DDR5 内存插槽？",
        answer="支持 32 个 DDR5 内存插槽。[1]",
        answer_status="answered",
        citations=({"chunk_id": "c-15", "document_name": "manual.pdf", "page": 15},),
        retrieved_chunks=chunks,
    )

    msgs = _build_judge_messages(snap)
    user_msg = msgs[1]["content"]
    assert "[1] manual.pdf p.15: chunk excerpt 15" in user_msg
    assert "拆解为若干独立原子事实声明" in user_msg
    assert "0.75" in user_msg


def test_resolve_online_eval_runtime_supports_endpoint_override(monkeypatch) -> None:
    from industrial_rag.config import Settings
    from industrial_rag.services.online_evaluation_service import resolve_online_eval_runtime

    monkeypatch.setenv("ONLINE_EVAL_BASE_URL", "http://127.0.0.1:11434/v1/")
    monkeypatch.setenv("ONLINE_EVAL_API_KEY", "ollama-local-key")
    settings = Settings.from_mapping(
        {
            "ONLINE_EVAL_SAMPLE_RATE": "1.0",
            "ONLINE_EVAL_JUDGE_MODEL": "qwen2.5:7b-instruct",
            "DASHSCOPE_API_KEY": "dashscope-key",
        }
    )

    rt = resolve_online_eval_runtime(settings)
    assert rt.base_url == "http://127.0.0.1:11434/v1"
    assert rt.api_key == "ollama-local-key"
    assert rt.judge_model == "qwen2.5:7b-instruct"
    assert rt.sample_rate == 1.0
