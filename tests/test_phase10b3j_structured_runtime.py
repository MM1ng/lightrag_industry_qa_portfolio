from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from industrial_rag.citation_formatter import Citation, encode_source_ref
from industrial_rag.config import Settings
from industrial_rag.lightrag_service import INSUFFICIENT_EVIDENCE_MESSAGE, LightRAGService


class StructuredBackend:
    def __init__(self, reply: str) -> None:
        self.reply = reply
        self.generate_calls: list[dict[str, Any]] = []
        self.query_calls = 0

    async def initialize_storages(self) -> None:
        return None

    async def finalize_storages(self) -> None:
        return None

    async def ainsert(self, input: list[str], **kwargs: object) -> str:
        return "track"

    async def get_track_status(self, track_id: str) -> dict[str, str]:
        return {track_id: "processed"}

    async def aquery_data(self, query: str, param: object) -> dict[str, object]:
        self.query_calls += 1
        source = encode_source_ref(Citation("manual.pdf", 9, "child-1"))
        return {
            "status": "success",
            "data": {
                "entities": [],
                "relationships": [],
                "chunks": [
                    {"content": "轴承架油位应保持在观察窗中间位置。", "file_path": source}
                ],
                "references": [{"file_path": source}],
            },
        }

    async def generate(
        self, question: str, context: str, system_prompt: str, **kwargs: object
    ) -> str:
        self.generate_calls.append(
            {"question": question, "context": context, "system_prompt": system_prompt, **kwargs}
        )
        return self.reply


def _settings(tmp_path: Path, *, enabled: bool) -> Settings:
    return Settings.from_mapping(
        {
            "DASHSCOPE_API_KEY": "test-only-key",
            "LLM_BASE_URL": "https://dashscope.aliyuncs.com/compatible-mode/v1",
            "LLM_MODEL": "qwen-plus-2025-07-28",
            "LIGHTRAG_WORKING_DIR": str(tmp_path / "storage"),
            "QDRANT_GENERATION": "g1",
            "QA_STRUCTURED_CITATION_OUTPUT_ENABLED": str(enabled).lower(),
        }
    )


@pytest.mark.asyncio
async def test_valid_structured_output_calls_backend_once_and_maps_child(tmp_path: Path) -> None:
    backend = StructuredBackend(
        '{"status":"success","answer_points":[{"text":"油位应在观察窗中间。",'
        '"source_ids":["S1"]}],"unresolved_requirement_ids":[]}'
    )
    service = LightRAGService(_settings(tmp_path, enabled=True), backend=backend)
    await service.initialize()

    result = await service.query("轴承架油位应保持在什么位置？")

    assert len(backend.generate_calls) == 1
    assert backend.generate_calls[0]["response_format"] == {"type": "json_object"}
    assert "请只输出合法JSON" in backend.generate_calls[0]["system_prompt"]
    assert result.answer_points[0].evidence_ids == ("E1",)
    assert result.citations == (Citation("manual.pdf", 9, "child-1"),)
    assert result.retrieval_trace is not None
    assert result.retrieval_trace.structured_output_valid is True
    assert result.retrieval_trace.backend_generate_call_count == 1
    assert backend.query_calls == 1


@pytest.mark.asyncio
async def test_valid_structured_output_preserves_all_selected_context_citations(tmp_path: Path) -> None:
    class MultiContextBackend(StructuredBackend):
        async def aquery_data(self, query: str, param: object) -> dict[str, object]:
            self.query_calls += 1
            first = encode_source_ref(Citation("manual.pdf", 9, "child-1"))
            second = encode_source_ref(Citation("manual.pdf", 10, "child-2"))
            return {
                "status": "success",
                "data": {
                    "entities": [],
                    "relationships": [],
                    "chunks": [
                        {"content": "轴承架油位应在观察窗中间位置。", "file_path": first},
                        {"content": "轴承架油位需要定期检查。", "file_path": second},
                    ],
                    "references": [],
                },
            }

    backend = MultiContextBackend(
        '{"status":"success","answer_points":[{"text":"综合结论。",'
        '"source_ids":["S1"]}],"unresolved_requirement_ids":[]}'
    )
    service = LightRAGService(_settings(tmp_path, enabled=True), backend=backend)
    await service.initialize()

    result = await service.query("轴承架油位应保持在什么位置？")

    assert result.citations == (
        Citation("manual.pdf", 9, "child-1"),
        Citation("manual.pdf", 10, "child-2"),
    )


@pytest.mark.asyncio
async def test_invalid_source_uses_j0_postprocessing_without_second_generation(tmp_path: Path) -> None:
    backend = StructuredBackend(
        '{"status":"success","answer_points":[{"text":"保留文本。",'
        '"source_ids":["S9"]}],"unresolved_requirement_ids":[]}'
    )
    service = LightRAGService(_settings(tmp_path, enabled=True), backend=backend)
    await service.initialize()

    result = await service.query("轴承架油位应保持在什么位置？")

    assert result.answer == "保留文本。"
    assert len(backend.generate_calls) == 1
    assert result.retrieval_trace is not None
    assert result.retrieval_trace.structured_citation_fallback is True
    assert (
        result.retrieval_trace.structured_citation_fallback_mode
        == "fallback_to_j0_postprocessing"
    )


@pytest.mark.asyncio
async def test_unparseable_output_is_safe_without_second_generation(tmp_path: Path) -> None:
    backend = StructuredBackend("not json")
    service = LightRAGService(_settings(tmp_path, enabled=True), backend=backend)
    await service.initialize()

    result = await service.query("轴承架油位应保持在什么位置？")

    assert result.answer == INSUFFICIENT_EVIDENCE_MESSAGE
    assert result.answer_status == "insufficient_evidence"
    assert len(backend.generate_calls) == 1
    assert result.retrieval_trace is not None
    assert result.retrieval_trace.structured_citation_fallback is True
    assert (
        result.retrieval_trace.structured_citation_fallback_mode
        == "safe_failure_no_second_generation"
    )


@pytest.mark.asyncio
async def test_flag_off_keeps_existing_non_json_prompt_and_result_shape(tmp_path: Path) -> None:
    backend = StructuredBackend("原J0回答。")
    service = LightRAGService(_settings(tmp_path, enabled=False), backend=backend)
    await service.initialize()

    result = await service.query("轴承架油位应保持在什么位置？")

    assert len(backend.generate_calls) == 1
    assert "response_format" not in backend.generate_calls[0]
    assert "请只输出合法JSON" not in backend.generate_calls[0]["system_prompt"]
    assert result.answer == "原J0回答。"
    assert result.retrieval_trace is not None
    assert result.retrieval_trace.structured_citation_flag is False


def _packing_prompt() -> str:
    from industrial_rag.evidence_answer_schema import EvidenceRef
    from industrial_rag.lightrag_service import _structured_citation_system_prompt
    from industrial_rag.structured_citation_output import (
        RequirementRegistry,
        SourceRegistry,
    )

    refs = (
        EvidenceRef(
            evidence_id="E1",
            chunk_id="c1",
            generation_id="g1",
            document_name="manual.pdf",
            citation_id="cite_1",
            context_role="primary",
            text=(
                "编织填料作为所有泵的标准设备提供。安装压盖螺栓的螺母时，仅用手拧紧。"
                "在启动时调节压盖螺栓的螺母，达到每分钟滴漏 40-65 滴。"
                "若填料函装填不当导致过度滴漏，需要重新装填填料函。"
            ),
            is_child=True,
        ),
    )
    return _structured_citation_system_prompt(
        SourceRegistry.from_evidence(refs), RequirementRegistry.from_requirements(())
    )


def test_structured_prompt_requires_answering_from_partial_evidence() -> None:
    """Regression: the strict prompt made the model return zero answer points.

    Measured before the fix: the same prompt returned an empty answer_points
    list in 4 of 5 calls for a question the evidence clearly answered.
    """

    prompt = _packing_prompt()

    assert "必须输出答案点" in prompt
    assert "零件表" in prompt or "故障排查表" in prompt


def test_structured_prompt_still_allows_refusal_for_unrelated_sources() -> None:
    """Loosening must stay bounded: refusal remains the fallback, not the default."""

    prompt = _packing_prompt()

    assert "完全无关" in prompt
    assert "insufficient_evidence" in prompt


def test_unsupported_assertion_audit_records_invented_identifier() -> None:
    """Observation only: the point is recorded, not dropped."""

    from industrial_rag.answer_grounding import AnswerPoint
    from industrial_rag.citation_formatter import Citation
    from industrial_rag.evidence_policy import EvidenceCandidate
    from industrial_rag.lightrag_service import _unsupported_assertion_audit

    evidence = "对于直连结构，轴承温度不得超过电机允许值（具体按照电机铭牌要求，在电机外壳测量）。"
    candidates = (EvidenceCandidate(Citation("m.pdf", 45, "c1"), evidence, 1),)
    grounded = type(
        "G",
        (),
        {
            "answer_points": (
                AnswerPoint(
                    "P1",
                    "对于直连结构（API 682 标准），轴承温度不得超过电机允许值。",
                    ("E1",),
                    "supported",
                ),
            )
        },
    )()

    audit = _unsupported_assertion_audit(grounded, candidates)

    assert audit, "invented identifier must be recorded"
    assert set(audit[0]["unverified_identifiers"]) == {"682", "api"}


def test_unsupported_assertion_audit_ignores_faithful_restatement() -> None:
    from industrial_rag.answer_grounding import AnswerPoint
    from industrial_rag.citation_formatter import Citation
    from industrial_rag.evidence_policy import EvidenceCandidate
    from industrial_rag.lightrag_service import _unsupported_assertion_audit

    evidence = "对于直连结构，轴承温度不得超过电机允许值（具体按照电机铭牌要求，在电机外壳测量）。"
    candidates = (EvidenceCandidate(Citation("m.pdf", 45, "c1"), evidence, 1),)
    grounded = type(
        "G",
        (),
        {
            "answer_points": (
                AnswerPoint(
                    "P1",
                    "对于直连结构，轴承温度不得超过电机允许值。",
                    ("E1",),
                    "supported",
                ),
            )
        },
    )()

    assert _unsupported_assertion_audit(grounded, candidates) == ()


def test_unsupported_assertion_audit_accepts_identifier_present_in_any_candidate() -> None:
    """One supporting chunk is enough; only identifiers absent everywhere flag."""

    from industrial_rag.answer_grounding import AnswerPoint
    from industrial_rag.citation_formatter import Citation
    from industrial_rag.evidence_policy import EvidenceCandidate
    from industrial_rag.lightrag_service import _unsupported_assertion_audit

    candidates = (
        EvidenceCandidate(Citation("m.pdf", 45, "c1"), "轴承温度不得超过电机允许值。", 1),
        EvidenceCandidate(Citation("m.pdf", 46, "c2"), "参见 API 682 标准的相关要求。", 2),
    )
    grounded = type(
        "G",
        (),
        {
            "answer_points": (
                AnswerPoint("P1", "按 API 682 标准，轴承温度不得超过电机允许值。", ("E1",), "supported"),
            )
        },
    )()

    assert _unsupported_assertion_audit(grounded, candidates) == ()

@pytest.mark.asyncio
async def test_named_manuals_recover_a_page_outside_global_candidates(tmp_path: Path) -> None:
    from industrial_rag.runtime_chunk_hydration import ChunkRegistry

    class ScopedBackend(StructuredBackend):
        async def aquery_data(self, query, param):
            return {"data": {"chunks": [
                {"child_chunk_id": "sum-11", "content": "联轴器偏差须在0.005英寸内。",
                 "file_path": encode_source_ref(Citation("2196-ANSI-Manual-Chinese.pdf", 11, "sum-11"))},
            ]}}

    backend = ScopedBackend(
        '{"answer_points":[{"text":"联轴器偏差须在0.005英寸内。","source_ids":["S1"]},'
        '{"text":"高低偏差不超过0.1 mm。","source_ids":["S2"]}],"unresolved_requirement_ids":[]}'
    )
    registry = ChunkRegistry.from_records([
        {"document_id":"sum","document_name":"2196-ANSI-Manual-Chinese.pdf","chunk_id":"sum-11",
         "page_start":11,"content":"联轴器偏差须在0.005英寸内。"},
        {"document_id":"des","document_name":"t1739cn.pdf","chunk_id":"des-26",
         "page_start":26,"content":"用塞尺检查联轴器对中高低偏差，偏差值≤0.1 mm。"},
    ], source="test")
    service = LightRAGService(_settings(tmp_path, enabled=True), backend=backend, chunk_registry=registry)
    await service.initialize()
    result = await service.query("分别比较 SUMMIT 2196 和 DESMI t1739cn 手册的联轴器对中偏差。")
    assert {item.page_number for item in result.citations} == {11, 26}
    assert "R1" in backend.generate_calls[0]["system_prompt"]
    assert any(
        item.chunk_id == "des-26" and item.retrieval_source == "manual_bm25"
        for item in result.retrieval_trace.initial_results
    )

def test_scoped_retrieval_preserves_exclusions_and_unknown_manuals() -> None:
    from industrial_rag.runtime_chunk_hydration import ChunkRegistry
    from industrial_rag.services.manual_retrieval import ManualRetriever

    retriever = ManualRetriever(ChunkRegistry.from_records([
        {"document_id":"sum","document_name":"2196-ANSI-Manual-Chinese.pdf","chunk_id":"sum-11",
         "page_start":11,"content":"联轴器对正误差要求0.005英寸。"},
        {"document_id":"des","document_name":"t1739cn.pdf","chunk_id":"des-26",
         "page_start":26,"content":"联轴器对中高低偏差不超过0.1 mm。"},
    ], source="test"))
    known = retriever.search("只查 t1739cn.pdf 联轴器偏差，不要引用另一本 2196 手册。", {})
    assert known.names == ("t1739cn.pdf",)
    assert {c.citation.source_file for c in known.decision.selected} == {"t1739cn.pdf"}
    comparison = retriever.search("比较 t1739cn.pdf和unknown.pdf 的联轴器对中偏差。", {})
    assert comparison.names == ("t1739cn.pdf", "unknown.pdf")
    assert {c.citation.source_file for c in comparison.decision.selected} == {"t1739cn.pdf"}


def test_structured_prompt_preserves_unitless_table_values_verbatim() -> None:
    """P-01 回归：系统提示词明确要求无单位表值逐字保留原写法，禁止补写或换算单位。"""
    prompt = _packing_prompt()
    assert (
        "若表格或原文未标明单位，必须逐字保留原始数值写法，严禁自行补写或换算未出现的单位。"
        in prompt
    )


def test_p01_saved_outputs_replay_against_unmodified_structured_validator() -> None:
    """使用 P-01 已保存真实模型原始 JSON 与同一 S1 表块离线回放未改旧 Structured 校验。"""
    from industrial_rag.evidence_answer_schema import EvidenceRef
    from industrial_rag.structured_citation_output import (
        RequirementRegistry,
        SourceRegistry,
        validate_structured_citation_output,
    )

    p19_table_text = (
        "附录 A - 叶轮间隙设置\n\n"
        "叶轮间隙\n"
        "泵送温度 | STO | MTO/LTO | XLO/XLO-17 | LFO 和 2796 | CVO*\n"
        "-20 至 150° F (-29-66° C) | .005 (.13) | .008 (.20) | .015 (.38) | .060 (1.52)\n"
        "泵送温度：-20 至 150° F (-29-66° C) | STO：.005 (.13) | MTO/LTO：.008 (.20) | XLO/XLO-17：.015 (.38) | LFO 和 2796：.015 (.38) | CVO*：.060 (1.52)\n"
        "最高 175° F (80° C) | .005 (.13) | .008 (.20) | .015 (.38) | .060 (1.52)\n"
        "泵送温度：最高 175° F (80° C) | STO：.005 (.13) | MTO/LTO：.008 (.20) | XLO/XLO-17：.015 (.38) | LFO 和 2796：.015 (.38) | CVO*：.060 (1.52)\n"
        "最高 200° F (93° C) | .005 (.13) | .008 (.20) | .015 (.38) | .060 (1.52)\n"
        "泵送温度：最高 200° F (93° C) | STO：.005 (.13) | MTO/LTO：.008 (.20) | XLO/XLO-17：.015 (.38) | LFO 和 2796：.015 (.38) | CVO*：.060 (1.52)\n"
        "* 叶轮间隙设置在叶轮背面与填料函盖之间（仅对 CVO）"
    )
    refs = (
        EvidenceRef(
            evidence_id="E1",
            chunk_id="tbl-2196-ANSI-Manual-Chinese.pdf_19_3-p19-d764ef57af",
            generation_id="g1",
            document_name="2196-ANSI-Manual-Chinese.pdf",
            citation_id=encode_source_ref(
                Citation(
                    "2196-ANSI-Manual-Chinese.pdf",
                    19,
                    "tbl-2196-ANSI-Manual-Chinese.pdf_19_3-p19-d764ef57af",
                )
            ),
            context_role="primary",
            text=p19_table_text,
            is_child=True,
        ),
    )
    src_reg = SourceRegistry.from_evidence(refs)
    req_reg = RequirementRegistry.from_requirements(("P-01",))

    baseline_raw_json = (
        '{"status":"success","answer_points":[{"text":"在2196-ANSI-Manual-Chinese.pdf手册的叶轮间隙设置表中，'
        '对于CVO型号，当泵送温度为最高 175° F (80° C)时，叶轮间隙为 .060 英寸 (1.52 mm)；'
        '当泵送温度为最高 200° F (93° C)时，叶轮间隙同样为 .060 英寸 (1.52 mm)。","source_ids":["S1"]}]}'
    )
    generic_prompt_raw_json = (
        '{"status":"success","answer_points":[{"text":"在2196-ANSI-Manual-Chinese.pdf的附录A叶轮间隙设置表中，'
        'CVO型号在泵送温度最高175°F (80°C)时的叶轮间隙值为.060 (1.52)，'
        '在泵送温度最高200°F (93°C)时的叶轮间隙值也为.060 (1.52)。","source_ids":["S1"]}],'
        '"unresolved_requirement_ids":[]}'
    )

    rejected = validate_structured_citation_output(baseline_raw_json, src_reg, req_reg, "g1")
    accepted = validate_structured_citation_output(generic_prompt_raw_json, src_reg, req_reg, "g1")

    assert rejected.status == "insufficient_evidence"
    assert rejected.answer_points == ()
    assert accepted.status == "success"
    assert len(accepted.answer_points) == 1
    assert accepted.answer_points[0].source_ids == ("S1",)
