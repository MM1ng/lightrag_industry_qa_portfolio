from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from industrial_rag.api import _project_kb_answer
from industrial_rag.citation_formatter import Citation, encode_source_ref
from industrial_rag.config import Settings
from industrial_rag.evidence_policy import select_evidence
from industrial_rag.lightrag_service import LightRAGService
from industrial_rag.runtime_chunk_hydration import ChunkRegistry
from industrial_rag.services.manual_retrieval import (
    _MAX_MANUALS,
    _SUBTOPIC_SPLIT,
    ManualRetriever,
    _build_subqueries,
)

SUMMIT_MANUAL = "2196-ANSI-Manual-Chinese.pdf"
DESMI_MANUAL = "t1739cn.pdf"


def _c009_registry() -> ChunkRegistry:
    return ChunkRegistry.from_records(
        [
            {
                "document_id": "sum",
                "document_name": SUMMIT_MANUAL,
                "chunk_id": "sum-p5-toc",
                "page_start": 5,
                "content": (
                    "3. 安装 4\n"
                    "对正 5\n"
                    "填料函 5\n"
                    "集装式机械密封件 6\n"
                    "1 类机械密封件 6"
                ),
            },
            {
                "document_id": "sum",
                "document_name": SUMMIT_MANUAL,
                "chunk_id": "sum-p12-seal",
                "page_start": 12,
                "content": (
                    "警告！请勿使填料在干燥情况下运行，必须对其进行润滑。\n"
                    "仅在泵被锁定且密封件已泄压的情况下操作密封件。\n"
                    "1 类机械密封件\n"
                    "1. 将填料函盖顺着轴滑动。\n"
                    "2. 在轴上标出填料函面的位置。\n"
                    "3. 拧松填料函盖的螺栓并将其取下。"
                ),
            },
            {
                "document_id": "sum",
                "document_name": SUMMIT_MANUAL,
                "chunk_id": "sum-p13-lube",
                "page_start": 13,
                "content": (
                    "5. 在轴上的该尺寸处作标记。\n"
                    "6. 用硅脂或肥皂水润滑轴。将密封件在轴上滑动，并用定位螺钉固定。\n"
                    "7. 重新装配泵。"
                ),
            },
            {
                "document_id": "sum",
                "document_name": SUMMIT_MANUAL,
                "chunk_id": "sum-p31-parts",
                "page_start": 31,
                "content": (
                    "零件号 数量 描述\n"
                    "106 5 填料\n"
                    "250 1 机械密封件压盖\n"
                    "365 1 机械静环密封件\n"
                    "383 1 机械动环密封件"
                ),
            },
            {
                "document_id": "des",
                "document_name": DESMI_MANUAL,
                "chunk_id": "des-p38-stagnant",
                "page_start": 38,
                "content": (
                    "3. 首次启动前用手小心转动水泵，确保机械轴封的完整性。\n"
                    "7.1. 机械密封失效分析\n"
                    "由于长期系统停转/内部积水，滑动环卡滞在机械轴封内，可能导致功耗高或密封泄漏。\n"
                    "避免方式：定期转动水泵以避免卡滞，无法做到时排空水泵。"
                ),
            },
            {
                "document_id": "des",
                "document_name": DESMI_MANUAL,
                "chunk_id": "des-p38-dup",
                "page_start": 38,
                "content": (
                    "水泵由于存放后停转发生故障（因滑动环卡滞在机械轴封内），"
                    "短时间后机械密封失效/泄漏，避免方式：确保正确存放水泵。"
                ),
            },
            {
                "document_id": "des",
                "document_name": DESMI_MANUAL,
                "chunk_id": "des-p41-flush",
                "page_start": 41,
                "content": (
                    "泵内部件（如排气/冲\n"
                    "洗管）堵塞会导致机械轴封冷却/润滑液供应不足，并引发短时间后密封泄漏。\n"
                    "避免方式：确保水泵吸入侧过滤器/筛网尺寸合理，并定期拆卸部件清洗内部。"
                ),
            },
        ],
        source="test",
    )


class _StubStructuredBackend:
    def __init__(self, payload: dict[str, Any], dense_chunks: list[dict[str, Any]]) -> None:
        self._payload = payload
        self._dense_chunks = dense_chunks
        self.generate_calls: list[dict[str, Any]] = []

    async def initialize_storages(self) -> None:
        return None

    async def finalize_storages(self) -> None:
        return None

    async def ainsert(self, input: list[str], **kwargs: object) -> str:
        return "track"

    async def get_track_status(self, track_id: str) -> dict[str, str]:
        return {track_id: "processed"}

    async def aquery_data(self, query: str, param: object) -> dict[str, object]:
        return {
            "status": "success",
            "data": {
                "entities": [],
                "relationships": [],
                "chunks": list(self._dense_chunks),
                "references": [],
            },
        }

    async def generate(
        self, question: str, context: str, system_prompt: str, **kwargs: object
    ) -> str:
        self.generate_calls.append(
            {
                "question": question,
                "context": context,
                "system_prompt": system_prompt,
                **kwargs,
            }
        )
        return json.dumps(self._payload, ensure_ascii=False)


def _settings(tmp_path: Path) -> Settings:
    return Settings.from_mapping(
        {
            "DASHSCOPE_API_KEY": "test-only-key",
            "LLM_BASE_URL": "https://dashscope.aliyuncs.com/compatible-mode/v1",
            "LLM_MODEL": "qwen-plus-2025-07-28",
            "LIGHTRAG_WORKING_DIR": str(tmp_path / "storage"),
            "QDRANT_GENERATION": "g1",
            "QA_STRUCTURED_CITATION_OUTPUT_ENABLED": "true",
        }
    )


def test_c009_expands_both_manuals_and_covers_multi_subquestion_pages() -> None:
    retriever = ManualRetriever(_c009_registry())
    question = (
        "综合两份手册，操作机械密封前有哪些安全/润滑要求？"
        "若发生长期停转积水或冲洗管堵塞，DESMI 手册指出了什么风险及预防措施？"
    )
    scoped = retriever.search(question, {})

    assert scoped is not None
    assert set(scoped.names) == {SUMMIT_MANUAL, DESMI_MANUAL}
    assert scoped.decision.allowed is True

    selected_pairs = {
        (item.citation.source_file, item.citation.page_number)
        for item in scoped.decision.selected
    }
    selected_ids = {item.citation.chunk_id for item in scoped.decision.selected}

    assert (SUMMIT_MANUAL, 12) in selected_pairs
    assert (SUMMIT_MANUAL, 13) in selected_pairs
    assert (DESMI_MANUAL, 38) in selected_pairs
    assert (DESMI_MANUAL, 41) in selected_pairs
    assert "sum-p5-toc" not in selected_ids
    assert "des-p38-dup" not in selected_ids


def test_multi_manual_cue_without_named_manual_defers_to_global_retrieval() -> None:
    retriever = ManualRetriever(_c009_registry())

    assert retriever.search("综合两份手册，操作机械密封前有哪些安全要求？", {}) is None


def test_multi_manual_respects_single_only_and_exclusion_and_negative_refusal() -> None:
    retriever = ManualRetriever(_c009_registry())

    only_desmi = retriever.search(
        "只查 t1739cn.pdf 长期停转积水要求，不要引用另一本 2196 手册。", {}
    )
    assert only_desmi is not None
    assert only_desmi.names == (DESMI_MANUAL,)
    assert {item.citation.source_file for item in only_desmi.decision.selected} == {DESMI_MANUAL}

    excluded_summit = retriever.search(
        "综合两份手册，不要引用 2196 手册，查看机械密封安全要求？", {}
    )
    assert excluded_summit is not None
    assert excluded_summit.names == (DESMI_MANUAL,)

    negative = retriever.search("这两份泵手册中，Wi-Fi 配网和无线网络密码应该如何设置？", {})
    assert negative is None

    named_negative = retriever.search("综合两份手册，DESMI 手册中 Wi-Fi 配网密码如何设置？", {})
    assert named_negative is not None
    assert set(named_negative.names) == {SUMMIT_MANUAL, DESMI_MANUAL}
    assert named_negative.decision.allowed is False


def test_parts_query_still_matches_parts_table_after_structural_penalty() -> None:
    retriever = ManualRetriever(_c009_registry())
    parts_hit = retriever.search("SUMMIT 2196 机械密封零件号和备件清单是什么？", {})

    assert parts_hit is not None
    assert parts_hit.decision.allowed is True
    assert any(item.citation.chunk_id == "sum-p31-parts" for item in parts_hit.decision.selected)


def test_diversified_selection_counts_distinct_concepts_over_substring_ngrams() -> None:
    question = "长期停转积水或冲洗管堵塞如何处理？"
    payload = {
        "data": {
            "chunks": [
                {
                    "file_path": encode_source_ref(Citation(DESMI_MANUAL, 38, "p38-main")),
                    "content": "长期停转积水导致机械轴封卡滞，检查后排空水泵。",
                },
                {
                    "file_path": encode_source_ref(Citation(DESMI_MANUAL, 40, "p40-flush-only")),
                    "content": "运行后检查冲洗管接头是否松动并紧固。",
                },
                {
                    "file_path": encode_source_ref(Citation(DESMI_MANUAL, 41, "p41-clog-and-flush")),
                    "content": "排气/冲洗管堵塞时应清洗过滤筛网。",
                },
            ]
        }
    }

    decision = select_evidence(question, payload, limit=2, diversify=True)
    selected_ids = [item.citation.chunk_id for item in decision.selected]

    assert selected_ids[0] == "p38-main"
    assert selected_ids[1] == "p41-clog-and-flush"


@pytest.mark.asyncio
async def test_partial_reason_distinguishes_cited_manual_subquestion_vs_missing_manual(
    tmp_path: Path,
) -> None:
    registry = _c009_registry()
    dense = [
        {
            "child_chunk_id": "des-p38-stagnant",
            "document_id": "des",
            "content": "长期停转积水会卡滞滑动环。",
            "file_path": encode_source_ref(Citation(DESMI_MANUAL, 38, "des-p38-stagnant")),
        }
    ]

    # Case 1: t1739cn.pdf is already cited, yet LLM still marks R1 unresolved -> avoid contradiction.
    backend_subq = _StubStructuredBackend(
        {
            "status": "partial_answer",
            "answer_points": [{"text": "DESMI 手册指出长期停转会卡滞。", "source_ids": ["S1"]}],
            "unresolved_requirement_ids": ["R1"],
        },
        dense,
    )
    service_subq = LightRAGService(_settings(tmp_path), backend=backend_subq, chunk_registry=registry)
    await service_subq.initialize()
    res_subq = await service_subq.query("DESMI 手册长期停转和冲洗管要求？")

    assert res_subq.answer_status == "partial_answer"
    assert res_subq.unresolved_requirements == (f"{DESMI_MANUAL} 中涉及的部分子问题",)
    assert res_subq.retrieval_trace is not None
    assert res_subq.retrieval_trace.unresolved_requirement_ids == ("R1",)

    projected_subq = _project_kb_answer(
        res_subq,
        generation_id="g1",
        citation_document_ids={DESMI_MANUAL: "des", SUMMIT_MANUAL: "sum"},
        request_id="req-1",
        trace_id="tr-1",
        latency_ms=10,
        audit=None,
    )
    assert projected_subq.status == "partial_answer"
    assert (
        projected_subq.partial_reason
        == f"当前手册证据尚不足以确认：{DESMI_MANUAL} 中涉及的部分子问题。"
    )

    # Case 2: unknown.pdf has zero cited evidence -> keep missing manual wording.
    backend_missing = _StubStructuredBackend(
        {
            "status": "partial_answer",
            "answer_points": [{"text": "DESMI 手册指出长期停转会卡滞。", "source_ids": ["S1"]}],
            "unresolved_requirement_ids": ["R2"],
        },
        dense,
    )
    service_missing = LightRAGService(
        _settings(tmp_path), backend=backend_missing, chunk_registry=registry
    )
    await service_missing.initialize()
    res_missing = await service_missing.query("比较 t1739cn.pdf 和 unknown.pdf 的机械密封要求？")

    assert res_missing.answer_status == "partial_answer"
    assert res_missing.unresolved_requirements == ("unknown.pdf 的相关要求",)
    projected_missing = _project_kb_answer(
        res_missing,
        generation_id="g1",
        citation_document_ids={DESMI_MANUAL: "des", SUMMIT_MANUAL: "sum"},
        request_id="req-2",
        trace_id="tr-2",
        latency_ms=10,
        audit=None,
    )
    assert projected_missing.partial_reason == "当前手册证据尚不足以确认：unknown.pdf 的相关要求。"


@pytest.mark.asyncio
async def test_c009_complete_multi_manual_response_returns_success_without_partial_banner(
    tmp_path: Path,
) -> None:
    registry = _c009_registry()

    class CompleteC009Backend(_StubStructuredBackend):
        async def generate(
            self, question: str, context: str, system_prompt: str, **kwargs: object
        ) -> str:
            # Map answer points dynamically to the two manuals present in SourceRegistry.
            source_ids_summit = []
            source_ids_desmi = []
            current_sid = None
            for line in system_prompt.splitlines():
                if line.startswith("Source S"):
                    current_sid = line.split()[1]
                elif current_sid and f"document_name={SUMMIT_MANUAL}" in line:
                    source_ids_summit.append(current_sid)
                elif current_sid and f"document_name={DESMI_MANUAL}" in line:
                    source_ids_desmi.append(current_sid)
            payload = {
                "status": "success",
                "answer_points": [
                    {
                        "text": "SUMMIT 2196 要求泵锁定泄压并用硅脂或肥皂水润滑轴。",
                        "source_ids": source_ids_summit[:2],
                    },
                    {
                        "text": "DESMI 指出长期停转积水或冲洗管堵塞会导致泄漏。",
                        "source_ids": source_ids_desmi[:2],
                    },
                ],
                "unresolved_requirement_ids": [],
            }
            self.generate_calls.append(
                {
                    "question": question,
                    "context": context,
                    "system_prompt": system_prompt,
                    **kwargs,
                }
            )
            return json.dumps(payload, ensure_ascii=False)

    backend = CompleteC009Backend({}, [])
    service = LightRAGService(_settings(tmp_path), backend=backend, chunk_registry=registry)
    await service.initialize()

    result = await service.query(
        "综合两份手册，操作机械密封前有哪些安全/润滑要求？若发生长期停转积水或冲洗管堵塞，DESMI 手册指出了什么风险及预防措施？"
    )
    assert result.answer_status == "success"
    assert result.unresolved_requirements == ()
    assert {cit.source_file for cit in result.citations} == {SUMMIT_MANUAL, DESMI_MANUAL}

    projected = _project_kb_answer(
        result,
        generation_id="g1",
        citation_document_ids={DESMI_MANUAL: "des", SUMMIT_MANUAL: "sum"},
        request_id="req-3",
        trace_id="tr-3",
        latency_ms=10,
        audit=None,
    )
    assert projected.status == "success"
    assert projected.partial_reason is None


def _many_manual_registry(count: int) -> ChunkRegistry:
    return ChunkRegistry.from_records(
        [
            {
                "document_id": f"doc-{index}",
                "document_name": f"manual-{index}.pdf",
                "chunk_id": f"doc-{index}-c1",
                "page_start": 1,
                "content": "机械密封安装前必须将泵锁定并泄压，用硅脂润滑轴。",
            }
            for index in range(count)
        ],
        source="test",
    )


def test_partially_named_multi_manual_falls_back_to_global_when_kb_exceeds_limit() -> None:
    question = "综合所有手册，manual-0.pdf 中机械密封安装前有哪些要求？"
    retriever = ManualRetriever(_many_manual_registry(_MAX_MANUALS + 1))

    assert retriever.search(question, {}) is None

    small = ManualRetriever(_many_manual_registry(_MAX_MANUALS))
    scoped = small.search(question, {})
    assert scoped is not None
    assert len(scoped.names) == _MAX_MANUALS


def test_subqueries_round_robin_keeps_later_clause_subtopics() -> None:
    subqueries = _build_subqueries(
        ["，操作机械密封前 安全/润滑", "长期停转积水或冲洗管堵塞， 风险及预防措施"]
    )

    assert "长期停转积水" in subqueries
    assert "冲洗管堵塞" in subqueries
    assert "操作机械密封前" in subqueries
    assert "操作机械密封前 安全 润滑" in subqueries
    # 2 字修饰词不单独成查询，避免泛化命中。
    assert "安全" not in subqueries
    assert len(subqueries) <= 8


def test_subtopic_split_does_not_break_words_containing_ji() -> None:
    assert _SUBTOPIC_SPLIT.split("涉及机械密封的检修") == ["涉及机械密封的检修"]
    assert _SUBTOPIC_SPLIT.split("及时更换密封") == ["及时更换密封"]
    assert _SUBTOPIC_SPLIT.split("风险及预防措施") == ["风险", "预防措施"]


def test_clause_naming_only_excluded_manual_is_not_used_as_query() -> None:
    retriever = ManualRetriever(_c009_registry())
    clauses = retriever._applicable_clauses(
        "综合两份手册，查看机械密封安全要求？不要引用 2196 手册。",
        ("des", DESMI_MANUAL),
        {("sum", SUMMIT_MANUAL)},
    )

    assert clauses == ["综合两份手册，查看机械密封安全要求"]


def test_diversified_selection_does_not_pad_with_weak_single_concept_chunks() -> None:
    question = "长期停转积水或冲洗管堵塞时机械轴封有什么风险？"
    payload = {
        "data": {
            "chunks": [
                {
                    "file_path": encode_source_ref(Citation(DESMI_MANUAL, 38, "p38-main")),
                    "content": "长期停转积水导致滑动环卡滞在机械轴封内，造成泄漏，应定期转动水泵检查。",
                },
                {
                    "file_path": encode_source_ref(Citation(DESMI_MANUAL, 41, "p41-flush")),
                    "content": "排气/冲洗管堵塞导致机械轴封冷却不足，应清洗过滤筛网。",
                },
                {
                    "file_path": encode_source_ref(Citation(DESMI_MANUAL, 10, "p10-weak")),
                    "content": "运行前检查水泵，长期存放后重新确认。",
                },
            ]
        }
    }

    decision = select_evidence(question, payload, limit=3, diversify=True)

    assert [item.citation.chunk_id for item in decision.selected] == ["p38-main", "p41-flush"]


def test_default_selection_ordering_is_unchanged_by_structural_penalty() -> None:
    toc = _path_like(SUMMIT_MANUAL, 5, "toc", "集装式机械密封件 6\n1 类机械密封件 6\n机械密封件润滑 7")
    body = _path_like(SUMMIT_MANUAL, 12, "body", "机械密封件需润滑。")
    decision = select_evidence("机械密封件润滑", {"data": {"chunks": [toc, body]}})

    # 默认路径（diversify=False）保持匹配度优先：目录块匹配度更高时仍排在前面。
    assert decision.selected[0].citation.chunk_id == "toc"


def _path_like(source_file: str, page: int, chunk_id: str, text: str) -> dict[str, str]:
    return {"file_path": encode_source_ref(Citation(source_file, page, chunk_id)), "content": text}


def _xfusion_catalog_registry() -> ChunkRegistry:
    return ChunkRegistry.from_records(
        [
            {
                "document_id": "d1",
                "document_name": "FusionServer 1288H V7 机架服务器规格书.pdf",
                "chunk_id": "d1-p2-intro",
                "page_start": 2,
                "content": "FusionServer 1288H V7 是新一代 1U2 路通用机架服务器，适用于云计算与企业关键业务。",
            },
            {
                "document_id": "d1",
                "document_name": "FusionServer 1288H V7 机架服务器规格书.pdf",
                "chunk_id": "d1-p4-bp",
                "page_start": 4,
                "content": "超聚变是超聚变数字技术股份有限公司的商标或者注册商标。",
            },
            {
                "document_id": "d2",
                "document_name": "FusionServer G8600 V7 服务器规格书.pdf",
                "chunk_id": "d2-p2-intro",
                "page_start": 2,
                "content": "FusionServer G8600 V7 是面向大模型训练与推理的 8U AI 算力服务器。",
            },
            {
                "document_id": "d3",
                "document_name": "算力基础设施产品手册（含 FusionPoD 与 DH120E V8，英文）.pdf",
                "chunk_id": "d3-p46-pod",
                "page_start": 46,
                "content": (
                    "The FusionPoD rack-scale liquid-cooled server adopts 48 V centralized power supply "
                    "and blind-mating architecture for high-density computing."
                ),
            },
            {
                "document_id": "d4",
                "document_name": "FusionServer CH121L V5 液冷计算节点技术白皮书（版本04）.pdf",
                "chunk_id": "d4-p5-ch",
                "page_start": 5,
                "content": "CH121L V5 是配套全液冷机柜的新一代液冷计算节点服务器，具备高计算密度。",
            },
            {
                "document_id": "d5",
                "document_name": "FusionDirector IT 智能运维软件彩页.pdf",
                "chunk_id": "d5-p2-lbl",
                "page_start": 2,
                "content": "液冷服务器",
            },
            {
                "document_id": "d5",
                "document_name": "FusionDirector IT 智能运维软件彩页.pdf",
                "chunk_id": "d5-p2-fd",
                "page_start": 2,
                "content": "FusionDirector 是超聚变智能运维管理软件，支持服务器全生命周期管理与故障预测。",
            },
            {
                "document_id": "d6",
                "document_name": "FusionOne HCI 超融合解决方案彩页.pdf",
                "chunk_id": "d6-p2-hci",
                "page_start": 2,
                "content": "FusionOne HCI 超融合解决方案深度融合计算、存储与网络虚拟化能力。",
            },
        ],
        source="test",
    )


def test_catalog_inventory_overview_covers_product_lines_without_boilerplate() -> None:
    retriever = ManualRetriever(_xfusion_catalog_registry())
    res = retriever.search_catalog(
        "超聚变有几个产品线",
        query_intent="catalog_overview",
        target_products=[
            "FusionServer 1288H V7 机架服务器规格书.pdf",
            "FusionServer G8600 V7 服务器规格书.pdf",
            "FusionOne HCI 超融合解决方案彩页.pdf",
        ],
    )

    assert res is not None
    assert res.overview_kind == "catalog_overview"
    assert res.decision.allowed is True
    selected_ids = {c.citation.chunk_id for c in res.decision.selected}
    assert "d1-p4-bp" not in selected_ids
    assert "d5-p2-lbl" not in selected_ids
    assert {
        "FusionServer 1288H V7 机架服务器规格书.pdf",
        "FusionServer G8600 V7 服务器规格书.pdf",
        "算力基础设施产品手册（含 FusionPoD 与 DH120E V8，英文）.pdf",
        "FusionOne HCI 超融合解决方案彩页.pdf",
        "FusionDirector IT 智能运维软件彩页.pdf",
    } <= set(res.names)


def test_catalog_inventory_topic_lists_liquid_cooled_servers_and_ignores_label() -> None:
    retriever = ManualRetriever(_xfusion_catalog_registry())
    res = retriever.search_catalog(
        "液冷服务器有哪些",
        query_intent="catalog_topic",
        target_products=[
            "算力基础设施产品手册（含 FusionPoD 与 DH120E V8，英文）.pdf",
            "FusionServer CH121L V5 液冷计算节点技术白皮书（版本04）.pdf",
        ],
    )

    assert res is not None
    assert res.overview_kind == "catalog_topic"
    assert res.decision.allowed is True
    selected_ids = [c.citation.chunk_id for c in res.decision.selected]
    assert "d5-p2-lbl" not in selected_ids
    assert "d3-p46-pod" in selected_ids
    assert "d4-p5-ch" in selected_ids


@pytest.mark.parametrize(
    ("query_intent", "target_products"),
    [
        ("catalog_topic", ()),
        ("catalog_topic", ["不存在的产品手册.pdf"]),
        ("other", ["FusionServer 1288H V7 机架服务器规格书.pdf"]),
        ("attribute_detail", ["FusionServer 1288H V7 机架服务器规格书.pdf"]),
    ],
)
def test_catalog_inventory_refuses_unmatched_or_non_catalog_intent(
    query_intent: str, target_products: list[str] | tuple[str, ...]
) -> None:
    retriever = ManualRetriever(_xfusion_catalog_registry())
    res = retriever.search_catalog(
        "超聚变量子计算机有哪些",
        query_intent=query_intent,
        target_products=target_products,
    )
    assert res is None


def test_catalog_topic_retrieval_query_terms_boost_relevant_section() -> None:
    reg = ChunkRegistry.from_records(
        [
            {
                "document_id": "d1",
                "document_name": "中国信通院 算力中心冷板式液冷发展研究报告（2024）.pdf",
                "chunk_id": "r-intro",
                "page_start": 3,
                "content": "数字经济时代，算力作为新的生产力，广泛融合到社会生产生活的各个方面。",
            },
            {
                "document_id": "d1",
                "document_name": "中国信通院 算力中心冷板式液冷发展研究报告（2024）.pdf",
                "chunk_id": "r-xfusion",
                "page_start": 12,
                "content": "超聚变冷板式液冷服务器解决方案通过集中供电与总线盲插设计实现 PUE 低至 1.06。",
            },
            {
                "document_id": "d2",
                "document_name": "FusionServer CH121L V5 液冷计算节点技术白皮书（版本04）.pdf",
                "chunk_id": "c-main",
                "page_start": 5,
                "content": "CH121L V5 是配套全液冷机柜的半宽液冷计算节点服务器。",
            },
        ],
        source="test",
    )
    res = ManualRetriever(reg).search_catalog(
        "液冷服务器有几个，请说明",
        query_intent="catalog_topic",
        target_products=["中国信通院 算力中心冷板式液冷发展研究报告（2024）.pdf"],
        retrieval_query="液冷服务器 冷板式液冷",
    )
    assert res is not None
    selected_ids = [c.citation.chunk_id for c in res.decision.selected]
    assert selected_ids[0] == "r-xfusion"
