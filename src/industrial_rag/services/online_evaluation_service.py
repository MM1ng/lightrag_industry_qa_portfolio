"""Online evaluation metrics aggregation, lightweight LLM judge, and async sampling."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import random
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from openai import AsyncOpenAI, BadRequestError
from sqlalchemy.ext.asyncio import AsyncSession

from industrial_rag.config import DEFAULT_BAILIAN_BASE_URL, Settings
from industrial_rag.db.models import AnswerFeedbackRecord, OnlineEvaluationRecord
from industrial_rag.db.session import get_session_factory
from industrial_rag.repositories.online_evaluation_repository import OnlineEvaluationRepository

logger = logging.getLogger(__name__)

MAX_CONTEXT_CHUNKS = 12
MAX_CONTEXT_CHARS = 5000
MAX_RATIONALE_CHARS = 500
MAX_BATCH_LIMIT = 20

_BACKGROUND_TASKS: set[asyncio.Task[None]] = set()
_SAMPLE_SEMAPHORE: asyncio.Semaphore | None = None
_SAMPLE_SEMAPHORE_LIMIT: int | None = None


class OnlineEvaluationNotFoundError(LookupError):
    """Raised when the target feedback snapshot does not exist."""


class OnlineEvaluationConfigError(RuntimeError):
    """Raised when no judge API credential is configured."""


class OnlineEvaluationValidationError(ValueError):
    """Raised when online evaluation request arguments are invalid."""


@dataclass(frozen=True, slots=True)
class OnlineEvalRuntime:
    """Resolved runtime parameters for online evaluation without exposing secrets."""

    sample_rate: float
    judge_model: str
    timeout_seconds: float
    max_concurrency: int
    base_url: str
    api_key: str | None

    @property
    def judge_configured(self) -> bool:
        return bool(self.api_key and self.judge_model)


@dataclass(frozen=True, slots=True)
class JudgeOutput:
    """Structured score bundle produced by the lightweight online judge."""

    faithfulness: float
    answer_relevance: float
    citation_support: float
    rationale: str
    judge_model: str


@dataclass(frozen=True, slots=True)
class _JudgeSnapshot:
    feedback_id: str
    request_id: str
    question: str
    answer: str
    answer_status: str
    citations: tuple[dict[str, Any], ...]
    retrieved_chunks: tuple[dict[str, Any], ...]


JudgeCallable = Callable[[_JudgeSnapshot], Awaitable[JudgeOutput]]


def resolve_online_eval_runtime(settings: Settings | None = None) -> OnlineEvalRuntime:
    """Resolve online evaluation config from Settings with safe env override."""
    override_base = os.environ.get("ONLINE_EVAL_BASE_URL", "").strip().rstrip("/")
    override_key = os.environ.get("ONLINE_EVAL_API_KEY", "").strip()
    if settings is not None:
        judge_model = (
            settings.online_eval_judge_model
            or os.environ.get("ONLINE_EVAL_JUDGE_MODEL", "").strip()
            or settings.llm_model
            or "qwen-plus"
        )
        return OnlineEvalRuntime(
            sample_rate=settings.online_eval_sample_rate,
            judge_model=judge_model,
            timeout_seconds=settings.online_eval_timeout_seconds,
            max_concurrency=settings.online_eval_max_concurrency,
            base_url=override_base or settings.llm_base_url,
            api_key=override_key or settings.api_key or _env_api_key(),
        )

    sample_rate = _parse_float_env("ONLINE_EVAL_SAMPLE_RATE", 0.0, minimum=0.0, maximum=1.0)
    timeout_seconds = _parse_float_env("ONLINE_EVAL_TIMEOUT_SECONDS", 45.0, minimum=1.0)
    max_concurrency = _parse_int_env("ONLINE_EVAL_MAX_CONCURRENCY", 2, minimum=1)
    judge_model = (
        os.environ.get("ONLINE_EVAL_JUDGE_MODEL", "").strip()
        or os.environ.get("LLM_MODEL", "").strip()
        or "qwen-plus"
    )
    base_url = (
        override_base
        or os.environ.get("LLM_BASE_URL", "").strip().rstrip("/")
        or DEFAULT_BAILIAN_BASE_URL
    )
    return OnlineEvalRuntime(
        sample_rate=sample_rate,
        judge_model=judge_model,
        timeout_seconds=timeout_seconds,
        max_concurrency=max_concurrency,
        base_url=base_url,
        api_key=override_key or _env_api_key(),
    )


def parse_judge_response(raw_text: str, judge_model: str) -> JudgeOutput:
    """Parse and clamp strict JSON scores returned by the judge model."""
    cleaned = _strip_markdown_fence(raw_text.strip())
    payload = _decode_json_object(cleaned)
    faithfulness = _clamp_score(payload.get("faithfulness"), "faithfulness")
    answer_relevance = _clamp_score(payload.get("answer_relevance"), "answer_relevance")
    citation_support = _clamp_score(payload.get("citation_support"), "citation_support")
    raw_rationale = str(payload.get("rationale") or "").strip()
    rationale = raw_rationale[:MAX_RATIONALE_CHARS] if raw_rationale else "裁判已完成评分。"
    return JudgeOutput(
        faithfulness=faithfulness,
        answer_relevance=answer_relevance,
        citation_support=citation_support,
        rationale=rationale,
        judge_model=judge_model,
    )


def compute_overall_and_verdict(output: JudgeOutput) -> tuple[float, str]:
    """Compute bounded aggregate score and pass/warn/fail verdict."""
    overall = round(
        (output.faithfulness + output.answer_relevance + output.citation_support) / 3.0,
        4,
    )
    if overall >= 0.8 and output.faithfulness >= 0.75:
        verdict = "pass"
    elif overall >= 0.55:
        verdict = "warn"
    else:
        verdict = "fail"
    return overall, verdict


class OpenAIOnlineJudge:
    """Lightweight OpenAI-compatible judge for online conversation samples."""

    def __init__(self, runtime: OnlineEvalRuntime) -> None:
        if not runtime.api_key:
            raise OnlineEvaluationConfigError("未配置裁判模型 API 密钥（DASHSCOPE_API_KEY / OPENAI_API_KEY）。")
        self._runtime = runtime

    async def __call__(self, snapshot: _JudgeSnapshot) -> JudgeOutput:
        client = AsyncOpenAI(
            api_key=self._runtime.api_key,
            base_url=self._runtime.base_url,
            timeout=self._runtime.timeout_seconds,
        )
        messages = _build_judge_messages(snapshot)
        try:
            try:
                completion = await client.chat.completions.create(
                    model=self._runtime.judge_model,
                    temperature=0.0,
                    max_tokens=512,
                    messages=messages,
                    response_format={"type": "json_object"},
                    extra_body={"enable_thinking": False},
                )
            except (BadRequestError, TypeError):
                completion = await client.chat.completions.create(
                    model=self._runtime.judge_model,
                    temperature=0.0,
                    max_tokens=512,
                    messages=messages,
                )
            content = ""
            if completion.choices:
                content = completion.choices[0].message.content or ""
            if not content.strip():
                raise ValueError("裁判模型返回内容为空")
            return parse_judge_response(content, self._runtime.judge_model)
        finally:
            await client.close()


class OnlineEvaluationService:
    """Aggregates real chat metrics and runs on-demand or sampled AI evaluations."""

    def __init__(
        self,
        session: AsyncSession,
        *,
        settings: Settings | None = None,
        judge: JudgeCallable | None = None,
    ) -> None:
        self._session = session
        self._repository = OnlineEvaluationRepository(session)
        self._runtime = resolve_online_eval_runtime(settings)
        self._judge = judge

    async def get_summary(
        self,
        *,
        knowledge_base_id: str | None = None,
        generation_id: str | None = None,
        days: int = 30,
    ) -> dict[str, Any]:
        if days < 1 or days > 365:
            raise OnlineEvaluationValidationError("days 必须在 1 到 365 之间")
        created_from = datetime.now(UTC) - timedelta(days=days)
        rows = await self._repository.list_joined_for_summary(
            knowledge_base_id=knowledge_base_id,
            generation_id=generation_id,
            created_from=created_from,
        )

        total = len(rows)
        feedback_items = [pair[0] for pair in rows]
        answered = [r for r in feedback_items if r.answer_status == "answered"]
        insufficient = [r for r in feedback_items if r.answer_status == "insufficient_evidence"]
        refused = [r for r in feedback_items if r.answer_status == "refused"]

        citation_hits = sum(_has_valid_citation(r.citations) for r in answered)
        empty_evidence = sum(not r.retrieved_chunks for r in answered)
        helpful = sum(r.feedback_type == "helpful" for r in feedback_items)
        unhelpful = sum(r.feedback_type == "unhelpful" for r in feedback_items)
        feedback_count = helpful + unhelpful

        latencies = [
            float(r.latency_ms)
            for r in feedback_items
            if r.latency_ms is not None and math.isfinite(float(r.latency_ms)) and float(r.latency_ms) >= 0
        ]
        eval_items = [pair[1] for pair in rows if pair[1] is not None]
        completed_evals = [e for e in eval_items if e.status == "completed"]
        failed_evals = [e for e in eval_items if e.status == "failed"]

        return {
            "window_days": days,
            "total_queries": total,
            "answered_count": len(answered),
            "insufficient_evidence_count": len(insufficient),
            "refused_count": len(refused),
            "citation_presence_rate": _rate_dict(citation_hits, len(answered)),
            "empty_evidence_rate": _rate_dict(empty_evidence, len(answered)),
            "refusal_rate": _rate_dict(len(insufficient) + len(refused), total),
            "feedback_count": feedback_count,
            "helpful_count": helpful,
            "unhelpful_count": unhelpful,
            "feedback_coverage_rate": _rate_dict(feedback_count, total),
            "negative_feedback_rate": _rate_dict(unhelpful, feedback_count),
            "latency_sample_count": len(latencies),
            "latency_avg_ms": round(sum(latencies) / len(latencies), 1) if latencies else None,
            "latency_p50_ms": _nearest_rank(latencies, 0.50),
            "latency_p95_ms": _nearest_rank(latencies, 0.95),
            "ai_evaluated_count": len(completed_evals),
            "ai_failed_count": len(failed_evals),
            "ai_pass_count": sum(e.verdict == "pass" for e in completed_evals),
            "ai_warn_count": sum(e.verdict == "warn" for e in completed_evals),
            "ai_fail_count": sum(e.verdict == "fail" for e in completed_evals),
            "avg_faithfulness": _avg_score(completed_evals, "faithfulness_score"),
            "avg_answer_relevance": _avg_score(completed_evals, "answer_relevance_score"),
            "avg_citation_support": _avg_score(completed_evals, "citation_support_score"),
            "avg_overall_score": _avg_score(completed_evals, "overall_score"),
            "sample_rate": self._runtime.sample_rate,
            "judge_model": self._runtime.judge_model,
            "judge_configured": self._runtime.judge_configured,
        }

    async def list_records(
        self,
        *,
        knowledge_base_id: str | None = None,
        generation_id: str | None = None,
        answer_status: str | None = None,
        feedback_type: str | None = None,
        eval_status: str | None = None,
        verdict: str | None = None,
        days: int | None = None,
        offset: int = 0,
        limit: int = 20,
    ) -> dict[str, Any]:
        created_from = datetime.now(UTC) - timedelta(days=days) if days is not None else None
        rows, total = await self._repository.list_joined_filtered(
            knowledge_base_id=knowledge_base_id,
            generation_id=generation_id,
            answer_status=answer_status,
            feedback_type=feedback_type,
            eval_status=eval_status,
            verdict=verdict,
            created_from=created_from,
            offset=offset,
            limit=limit,
        )
        return {
            "items": [_serialize_joined_row(fb, ev) for fb, ev in rows],
            "total": total,
            "offset": offset,
            "limit": limit,
        }

    async def evaluate_record(
        self,
        record_id: str,
        *,
        trigger_mode: str = "manual",
        force: bool = False,
    ) -> dict[str, Any]:
        feedback = await self._repository.get_feedback_by_id(record_id)
        if feedback is None:
            raise OnlineEvaluationNotFoundError(record_id)
        existing = await self._repository.get_by_feedback_id(feedback.id)
        if not force and existing is not None and existing.status == "completed":
            return _serialize_joined_row(feedback, existing)

        judge = self._resolve_judge()
        snapshot = _to_snapshot(feedback)
        evaluation = await self._execute_and_persist_one(
            feedback=feedback,
            snapshot=snapshot,
            judge=judge,
            trigger_mode=trigger_mode,
        )
        await self._session.commit()
        return _serialize_joined_row(feedback, evaluation)

    async def evaluate_batch(
        self,
        *,
        knowledge_base_id: str | None = None,
        generation_id: str | None = None,
        feedback_type: str | None = None,
        limit: int = 5,
        only_unscored: bool = True,
    ) -> dict[str, Any]:
        if not 1 <= limit <= MAX_BATCH_LIMIT:
            raise OnlineEvaluationValidationError(f"limit 必须在 1 到 {MAX_BATCH_LIMIT} 之间")
        judge = self._resolve_judge()
        candidates = await self._repository.list_batch_candidates(
            knowledge_base_id=knowledge_base_id,
            generation_id=generation_id,
            feedback_type=feedback_type,
            only_unscored=only_unscored,
            limit=limit,
        )
        if not candidates:
            return {"requested": 0, "evaluated": 0, "failed": 0, "items": []}

        semaphore = asyncio.Semaphore(self._runtime.max_concurrency)
        snapshots = [_to_snapshot(item) for item in candidates]

        async def _eval_snapshot(snap: _JudgeSnapshot) -> tuple[_JudgeSnapshot, JudgeOutput | None, str | None]:
            async with semaphore:
                try:
                    output = await judge(snap)
                    return snap, output, None
                except Exception as error:
                    return snap, None, _safe_error_message(error, self._runtime.api_key)

        outcomes = await asyncio.gather(*[_eval_snapshot(snap) for snap in snapshots])
        feedback_by_id = {item.id: item for item in candidates}
        items: list[dict[str, Any]] = []
        evaluated_count = 0
        failed_count = 0
        now = datetime.now(UTC)

        for snap, output, error_msg in outcomes:
            fb = feedback_by_id[snap.feedback_id]
            if output is not None:
                overall, verdict = compute_overall_and_verdict(output)
                record = await self._repository.upsert_evaluation(
                    feedback=fb,
                    status="completed",
                    trigger_mode="batch",
                    judge_model=output.judge_model,
                    faithfulness_score=output.faithfulness,
                    answer_relevance_score=output.answer_relevance,
                    citation_support_score=output.citation_support,
                    overall_score=overall,
                    verdict=verdict,
                    rationale=output.rationale,
                    error_message=None,
                    evaluated_at=now,
                )
                evaluated_count += 1
            else:
                record = await self._repository.upsert_evaluation(
                    feedback=fb,
                    status="failed",
                    trigger_mode="batch",
                    judge_model=self._runtime.judge_model,
                    error_message=error_msg,
                    evaluated_at=now,
                )
                failed_count += 1
            items.append(_serialize_joined_row(fb, record))

        await self._session.commit()
        return {
            "requested": len(candidates),
            "evaluated": evaluated_count,
            "failed": failed_count,
            "items": items,
        }

    def _resolve_judge(self) -> JudgeCallable:
        if self._judge is not None:
            return self._judge
        return OpenAIOnlineJudge(self._runtime)

    async def _execute_and_persist_one(
        self,
        *,
        feedback: AnswerFeedbackRecord,
        snapshot: _JudgeSnapshot,
        judge: JudgeCallable,
        trigger_mode: str,
    ) -> OnlineEvaluationRecord:
        now = datetime.now(UTC)
        try:
            output = await judge(snapshot)
            overall, verdict = compute_overall_and_verdict(output)
            return await self._repository.upsert_evaluation(
                feedback=feedback,
                status="completed",
                trigger_mode=trigger_mode,
                judge_model=output.judge_model,
                faithfulness_score=output.faithfulness,
                answer_relevance_score=output.answer_relevance,
                citation_support_score=output.citation_support,
                overall_score=overall,
                verdict=verdict,
                rationale=output.rationale,
                error_message=None,
                evaluated_at=now,
            )
        except Exception as error:
            return await self._repository.upsert_evaluation(
                feedback=feedback,
                status="failed",
                trigger_mode=trigger_mode,
                judge_model=self._runtime.judge_model,
                error_message=_safe_error_message(error, self._runtime.api_key),
                evaluated_at=now,
            )


def schedule_sampled_online_evaluation(
    request_id: str,
    *,
    settings: Settings | None = None,
) -> bool:
    """Schedule a non-blocking sampled online evaluation task when enabled."""
    runtime = resolve_online_eval_runtime(settings)
    if runtime.sample_rate <= 0.0 or not runtime.judge_configured:
        return False
    if random.random() >= runtime.sample_rate:
        return False
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return False

    task = loop.create_task(_run_sampled_evaluation(request_id, settings))
    _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_TASKS.discard)
    return True


async def _run_sampled_evaluation(request_id: str, settings: Settings | None) -> None:
    runtime = resolve_online_eval_runtime(settings)
    semaphore = _get_sample_semaphore(runtime.max_concurrency)
    try:
        async with semaphore:
            factory = get_session_factory()
            async with factory() as session:
                repo = OnlineEvaluationRepository(session)
                feedback = await repo.get_feedback_by_request_id(request_id)
                if feedback is None:
                    return
                service = OnlineEvaluationService(session, settings=settings)
                await service.evaluate_record(feedback.id, trigger_mode="sampled", force=False)
    except Exception as error:
        logger.warning(
            "Sampled online evaluation failed request_id=%s error_type=%s",
            request_id,
            type(error).__name__,
        )


def _get_sample_semaphore(limit: int) -> asyncio.Semaphore:
    global _SAMPLE_SEMAPHORE, _SAMPLE_SEMAPHORE_LIMIT
    target = max(1, limit)
    if _SAMPLE_SEMAPHORE is None or target != _SAMPLE_SEMAPHORE_LIMIT:
        _SAMPLE_SEMAPHORE = asyncio.Semaphore(target)
        _SAMPLE_SEMAPHORE_LIMIT = target
    return _SAMPLE_SEMAPHORE


def _to_snapshot(feedback: AnswerFeedbackRecord) -> _JudgeSnapshot:
    return _JudgeSnapshot(
        feedback_id=feedback.id,
        request_id=feedback.request_id,
        question=feedback.question,
        answer=feedback.answer,
        answer_status=feedback.answer_status,
        citations=tuple(c for c in (feedback.citations or []) if isinstance(c, dict)),
        retrieved_chunks=tuple(c for c in (feedback.retrieved_chunks or []) if isinstance(c, dict)),
    )


def _build_judge_messages(snapshot: _JudgeSnapshot) -> list[dict[str, str]]:
    cited_ids = {
        str(c.get("chunk_id") or "").strip()
        for c in snapshot.citations
        if isinstance(c, Mapping) and str(c.get("chunk_id") or "").strip()
    }
    ordered_chunks = [
        chunk
        for _prio, _idx, chunk in sorted(
            (
                (0 if str(chunk.get("chunk_id") or "").strip() in cited_ids else 1, idx, chunk)
                for idx, chunk in enumerate(snapshot.retrieved_chunks)
            ),
            key=lambda item: (item[0], item[1]),
        )
    ]
    context_lines: list[str] = []
    used_chars = 0
    for idx, chunk in enumerate(ordered_chunks[:MAX_CONTEXT_CHUNKS], start=1):
        doc = str(chunk.get("document_name") or "未知手册")
        page = chunk.get("page") or "?"
        excerpt = str(chunk.get("content_excerpt") or "").strip()
        line = f"[{idx}] {doc} p.{page}: {excerpt}"
        if used_chars + len(line) > MAX_CONTEXT_CHARS:
            remaining = max(0, MAX_CONTEXT_CHARS - used_chars)
            if remaining > 32:
                context_lines.append(line[:remaining])
            break
        context_lines.append(line)
        used_chars += len(line)

    citations_desc = [
        f"{c.get('document_name') or c.get('source_file') or '未知'} p.{c.get('page') or c.get('page_number') or '?'}"
        for c in snapshot.citations[:MAX_CONTEXT_CHUNKS]
    ]
    context_block = "\n".join(context_lines) if context_lines else "(无检索片段)"
    citations_block = ", ".join(citations_desc) if citations_desc else "(无引用)"

    if snapshot.answer_status in {"insufficient_evidence", "refused"}:
        rubric = (
            "当前系统对该问题作出了拒答/证据不足回复。请严格对照【检索片段】评估：\n"
            "1. faithfulness：若检索片段确实不包含所问事实/指标（或仅有免责声明、目录、无关条目），合理拒答给 1.0；"
            "若仅部分无关给 0.75；若检索片段明明包含明确答案却误拒答，给 0.0~0.25。\n"
            "2. answer_relevance：拒答表达是否清晰切题、诚实说明未检索到依据（清晰合理给 0.9~1.0）。\n"
            "3. citation_support：拒答时引用是否保持为空且无编造来源（无引用且未编造来源给 1.0；否则给 0.0）。"
        )
    else:
        rubric = (
            "请先在内部将【模型回答】拆解为若干独立原子事实声明（产品型号、数值、单位、前提条件），逐条核对【检索片段】与【返回引用】，按离散锚点客观评分：\n"
            "1. faithfulness：1.0=全部事实/数值/条件均有检索片段直接支撑；0.75=主体忠实仅有轻微归纳措辞；"
            "0.5=部分陈述缺少原文直接支撑；0.25=存在明显数值/型号/条件错误；0.0=严重编造或与原文矛盾。\n"
            "2. answer_relevance：1.0=直接完整回应用户所问（跨文档盘点/计数问题基于已收录文档逐项列举亦给 0.9~1.0）；"
            "0.5=仅覆盖部分子问题或轻微偏题；0.0=完全答非所问。\n"
            "3. citation_support：1.0=核心结论均有真实对应的文档与页码引用支撑且无错引；"
            "0.5=部分结论缺少引用或页码不完全对应；0.0=无引用支撑或编造来源。"
        )

    system_prompt = (
        "你是工业设备手册问答系统的离线/在线质检裁判。你必须严格基于提供的证据片段打分，"
        "并只输出合法 JSON 对象，不要附加任何解释或 Markdown 标题。JSON 格式必须为：\n"
        '{"faithfulness": 0.0, "answer_relevance": 0.0, "citation_support": 0.0, "rationale": "不超过100字的中文简要评语"}'
    )
    user_prompt = (
        f"【回答状态】{snapshot.answer_status}\n"
        f"【用户问题】{snapshot.question}\n"
        f"【模型回答】{snapshot.answer}\n"
        f"【返回引用】{citations_block}\n"
        f"【检索片段】\n{context_block}\n\n"
        f"【评分细则】\n{rubric}"
    )
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]


def _serialize_joined_row(
    feedback: AnswerFeedbackRecord,
    evaluation: OnlineEvaluationRecord | None,
) -> dict[str, Any]:
    return {
        "id": feedback.id,
        "request_id": feedback.request_id,
        "trace_id": feedback.trace_id,
        "knowledge_base_id": feedback.knowledge_base_id,
        "generation_id": feedback.generation_id,
        "question": feedback.question,
        "answer": feedback.answer,
        "answer_status": feedback.answer_status,
        "feedback_type": feedback.feedback_type,
        "feedback_reason": feedback.feedback_reason,
        "feedback_comment": feedback.feedback_comment,
        "citations": list(feedback.citations or []),
        "retrieved_chunks": list(feedback.retrieved_chunks or []),
        "latency_ms": feedback.latency_ms,
        "created_at": _format_dt(feedback.created_at),
        "updated_at": _format_dt(feedback.updated_at),
        "review_result": {
            "answer_correct": feedback.answer_correct,
            "answer_complete": feedback.answer_complete,
            "citation_supported": feedback.citation_supported,
            "refusal_appropriate": feedback.refusal_appropriate,
            "root_cause": feedback.root_cause,
            "review_notes": feedback.review_notes,
        },
        "online_evaluation": (
            None
            if evaluation is None
            else {
                "id": evaluation.id,
                "status": evaluation.status,
                "trigger_mode": evaluation.trigger_mode,
                "judge_model": evaluation.judge_model,
                "faithfulness_score": evaluation.faithfulness_score,
                "answer_relevance_score": evaluation.answer_relevance_score,
                "citation_support_score": evaluation.citation_support_score,
                "overall_score": evaluation.overall_score,
                "verdict": evaluation.verdict,
                "rationale": evaluation.rationale,
                "error_message": evaluation.error_message,
                "evaluated_at": _format_dt(evaluation.evaluated_at),
                "updated_at": _format_dt(evaluation.updated_at),
            }
        ),
    }


def _strip_markdown_fence(text: str) -> str:
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        return "\n".join(lines).strip()
    return text


def _decode_json_object(text: str) -> dict[str, Any]:
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start == -1 or end <= start:
            raise ValueError("裁判输出不是有效 JSON")
        try:
            parsed = json.loads(text[start : end + 1])
        except json.JSONDecodeError as error:
            raise ValueError("裁判输出 JSON 解析失败") from error
    if not isinstance(parsed, dict):
        raise ValueError("裁判输出必须为 JSON 对象")
    return parsed


def _clamp_score(value: object, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"裁判输出缺少有效数值字段: {field_name}")
    numeric = float(value)
    if not math.isfinite(numeric):
        raise ValueError(f"裁判输出数值非法: {field_name}")
    return round(min(1.0, max(0.0, numeric)), 4)


def _rate_dict(numerator: int, denominator: int) -> dict[str, int | float | None]:
    return {
        "numerator": numerator,
        "denominator": denominator,
        "value": None if denominator == 0 else round(numerator / denominator, 6),
    }


def _nearest_rank(values: list[float], percentile: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, math.ceil(percentile * len(ordered)) - 1))
    return round(ordered[index], 1)


def _avg_score(records: Sequence[OnlineEvaluationRecord], attr: str) -> float | None:
    vals = [
        float(getattr(item, attr))
        for item in records
        if getattr(item, attr) is not None and math.isfinite(float(getattr(item, attr)))
    ]
    if not vals:
        return None
    return round(sum(vals) / len(vals), 4)


def _has_valid_citation(citations: object) -> bool:
    if not isinstance(citations, list):
        return False
    return any(
        isinstance(item, Mapping)
        and isinstance(item.get("chunk_id"), str)
        and bool(item["chunk_id"].strip())
        for item in citations
    )


def _format_dt(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC).isoformat()
    return value.isoformat()


def _safe_error_message(error: Exception, secret: str | None) -> str:
    msg = f"{type(error).__name__}: {error}"
    if secret and secret in msg:
        msg = msg.replace(secret, "***")
    return msg[:260]


def _env_api_key() -> str | None:
    return (
        os.environ.get("DASHSCOPE_API_KEY", "").strip()
        or os.environ.get("OPENAI_API_KEY", "").strip()
        or None
    )


def _parse_float_env(
    name: str,
    default: float,
    *,
    minimum: float | None = None,
    maximum: float | None = None,
) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    if not math.isfinite(value):
        return default
    if minimum is not None and value < minimum:
        return minimum
    if maximum is not None and value > maximum:
        return maximum
    return value


def _parse_int_env(name: str, default: int, *, minimum: int = 1) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(minimum, value)
