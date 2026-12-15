"""对比表输出与拒答候选手册返还的单元测试。"""

from __future__ import annotations

import json

from fastapi.testclient import TestClient
from industrial_rag.api import _project_kb_answer, create_app
from industrial_rag.config import Settings
from industrial_rag.evidence_answer_schema import EvidenceRef
from industrial_rag.lightrag_service import (
    INSUFFICIENT_EVIDENCE_MESSAGE,
    AnswerPoint,
    Citation,
    QueryResult,
    _is_comparison_question,
    _structured_citation_system_prompt,
)
from industrial_rag.retrieval_trace import (
    TRACE_VERSION,
    RetrievalExecutionTrace,
    RetrievalTraceItem,
)
from industrial_rag.structured_citation_output import (
    RenderedComparisonCell,
    RenderedComparisonRow,
    RenderedComparisonTable,
    RequirementRegistry,
    SourceRegistry,
    validate_structured_citation_output,
)


class _StubRuntime:
    def __init__(self, result: QueryResult) -> None:
        self.result = result

    def query(self, question: str, *, mode: str, timeout: float, **_kwargs: object) -> tuple[QueryResult, float]:
        return self.result, 0.05

    def close(self) -> None:
        pass


def _registry() -> SourceRegistry:
    return SourceRegistry.from_evidence(
        (
            EvidenceRef(
                evidence_id="E1",
                chunk_id="c1",
                generation_id="gen-1",
                document_name="2288H.pdf",
                citation_id="cite_1",
                context_role="primary",
                text="FusionServer 2288H V7 最多支持 32 个 DDR5 内存插槽，最高工作温度 35 °C。",
                is_child=True,
            ),
            EvidenceRef(
                evidence_id="E2",
                chunk_id="c2",
                generation_id="gen-1",
                document_name="5288.pdf",
                citation_id="cite_2",
                context_role="primary",
                text="FusionServer 5288 V7 支持最多 44 个 3.5 英寸硬盘。",
                is_child=True,
            ),
        )
    )


def test_comparison_question_detection_and_prompt() -> None:
    assert _is_comparison_question("2288H V7 与 5288 V7 有什么区别？")
    assert _is_comparison_question("Compare 2288H vs 5288")
    assert not _is_comparison_question("2288H V7 支持多少个内存插槽？")

    prompt = _structured_citation_system_prompt(
        _registry(), RequirementRegistry.from_requirements(()), comparison_mode=True
    )
    assert "comparison_table" in prompt


def test_comparison_table_validation_guards_unsupported_and_unbounded_cells() -> None:
    payload = json.dumps(
        {
            "status": "success",
            "answer_points": [
                {"text": "2288H V7 侧重高密计算，5288 V7 侧重大容量存储。", "source_ids": ["S1", "S2"]}
            ],
            "comparison_table": {
                "columns": ["对比维度", "2288H V7", "5288 V7"],
                "rows": [
                    {
                        "dimension": "内存 / 硬盘核心配置",
                        "cells": [
                            {"text": "最多支持 32 个 DDR5 内存插槽", "source_ids": ["S1"]},
                            {"text": "最多支持 44 个 3.5 英寸硬盘", "source_ids": ["S2"]},
                        ],
                    },
                    {
                        "dimension": "未有依据或数值捏造的行",
                        "cells": [
                            {"text": "最高工作温度 99 °C", "source_ids": ["S1"]},
                            {"text": "无来源断言", "source_ids": []},
                        ],
                    },
                ],
            },
        },
        ensure_ascii=False,
    )
    decision = validate_structured_citation_output(
        payload, _registry(), RequirementRegistry.from_requirements(()), "gen-1"
    )
    assert decision.valid is True
    assert decision.comparison_table is not None
    # 第 2 行一个数值不被 S1 支持、另一个无 source_ids，均降为 "—" 后整行被过滤
    assert len(decision.comparison_table.rows) == 1
    row = decision.comparison_table.rows[0]
    assert row.cells[0].text == "最多支持 32 个 DDR5 内存插槽"
    assert row.cells[0].source_ids == ("S1",)
    assert row.cells[1].source_ids == ("S2",)


def test_project_kb_answer_renders_markdown_table_and_retains_table_citations() -> None:
    result = QueryResult(
        answer="2288H V7 与 5288 V7 定位不同。",
        citations=(
            Citation("2288H.pdf", 3, "c1"),
            Citation("5288.pdf", 4, "c2"),
        ),
        mode="mix",
        answer_status="success",
        answer_points=(
            AnswerPoint("P1", "两款机型定位不同。[1]", ("E1",), "supported"),
        ),
        citation_evidence_ids=("E1", "E2"),
        comparison_table=RenderedComparisonTable(
            columns=("对比维度", "2288H V7", "5288 V7"),
            rows=(
                RenderedComparisonRow(
                    dimension="内存与硬盘",
                    cells=(
                        RenderedComparisonCell("支持 32 个 DDR5 内存插槽", ("E1",)),
                        RenderedComparisonCell("支持 44 个 3.5 英寸硬盘", ("E2",)),
                    ),
                ),
            ),
        ),
    )
    response = _project_kb_answer(
        result,
        generation_id="gen-1",
        citation_document_ids={"2288H.pdf": "doc-1", "5288.pdf": "doc-2"},
        request_id="req-1",
        trace_id="trace-1",
        latency_ms=100,
        audit=None,
    )
    assert "| 对比维度 | 2288H V7 | 5288 V7 |" in response.answer
    assert "| 内存与硬盘 | 支持 32 个 DDR5 内存插槽[1] | 支持 44 个 3.5 英寸硬盘[2] |" in response.answer
    assert {c.document_name for c in response.citations} == {"2288H.pdf", "5288.pdf"}


def test_refusal_returns_deduped_clean_suggested_sources_without_citations() -> None:
    trace = RetrievalExecutionTrace(
        trace_version=TRACE_VERSION,
        original_query="X9900 V8 功耗是多少？",
        normalized_query="X9900 V8 功耗是多少？",
        retrieval_config=(),
        initial_results=(),
        rerank_applied=True,
        reranked_results=(
            RetrievalTraceItem(
                initial_rank=1,
                initial_score=0.9,
                retrieval_source="hybrid",
                document_id="doc-g",
                document_name="G8600.pdf",
                page_number=4,
                chunk_id="secret-chunk-1",
                content_excerpt="[来源：G8600.pdf 第4页]\n[parent_chunk_id=pc1]\n支持 8 块双宽 GPU 模组，最大电源 3000W。",
            ),
            RetrievalTraceItem(
                initial_rank=2,
                initial_score=0.8,
                retrieval_source="hybrid",
                document_id="doc-g",
                document_name="G8600.pdf",
                page_number=5,
                chunk_id="secret-chunk-2",
                content_excerpt="同一文档的第 5 页。",
            ),
            RetrievalTraceItem(
                initial_rank=3,
                initial_score=0.7,
                retrieval_source="hybrid",
                document_id="doc-2",
                document_name="2288H.pdf",
                page_number=2,
                chunk_id="secret-chunk-3",
                content_excerpt="2U2 路机架服务器供电规格。",
            ),
        ),
        final_selected_chunks=(),
        selected_chunk_ids=(),
        normalization_ms=1.0,
        retrieval_ms=10.0,
        rerank_ms=5.0,
        evidence_selection_ms=2.0,
    )
    result = QueryResult(
        INSUFFICIENT_EVIDENCE_MESSAGE,
        (),
        "mix",
        retrieval_meta=(("5288.pdf", 7, "secret-chunk-4"), ("OtherKB.pdf", 1, "unknown-c")),
        retrieval_trace=trace,
        answer_status="insufficient_evidence",
    )
    response = _project_kb_answer(
        result,
        generation_id="gen-1",
        citation_document_ids={"G8600.pdf": "doc-g", "2288H.pdf": "doc-2", "5288.pdf": "doc-5"},
        request_id="req-r",
        trace_id="trace-r",
        latency_ms=80,
        audit=None,
    )
    assert response.status == "insufficient_evidence"
    assert response.citations == []
    assert response.claims == []
    # 优先覆盖不同文档：G8600.pdf p.4 -> 2288H.pdf p.2 -> 5288.pdf p.7（跳过不属于本库的 OtherKB.pdf）
    assert [(s.document_name, s.page, s.document_id) for s in response.suggested_sources] == [
        ("G8600.pdf", 4, "doc-g"),
        ("2288H.pdf", 2, "doc-2"),
        ("5288.pdf", 7, "doc-5"),
    ]
    assert "parent_chunk_id" not in response.suggested_sources[0].excerpt
    assert "secret-chunk" not in response.model_dump_json()

    app = create_app(
        settings=Settings(api_key="offline-test-key"),
        runtime_factory=lambda _: _StubRuntime(result),
    )
    with TestClient(app) as client:
        res = client.post("/v1/query", json={"query": "X9900 V8 功耗？"})
    assert res.status_code == 200
    assert res.json()["status"] == "insufficient_evidence"
    assert res.json()["citations"] == []
