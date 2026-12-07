"""Stage 3 offline regressions for MinerU row chunking, C3 procedure/TOC/BM25-prefix, config compatibility & qwen3-rerank."""

from __future__ import annotations

import asyncio
import json
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from zipfile import ZipFile

import httpx
import pytest
from industrial_rag.config import Settings, write_storage_metadata
from industrial_rag.kb_runtime_settings import VectorBackend, settings_for_generation
from industrial_rag.lightrag_service import LightRAGService, _fused_evidence_payload
from industrial_rag.parser_models import BlockType, ChildChunk, ContentType, ParsedBlock
from industrial_rag.runtime_chunk_hydration import ChunkRegistry
from industrial_rag.services.generation_artifacts import (
    GenerationArtifactError,
    freeze_generation_child_chunks,
    generation_retrieval_dir,
)
from industrial_rag.services.generation_config import (
    GenerationConfigIntegrityError,
    build_candidate_config_snapshot,
    declared_strategy_hash,
    resolve_generation_config,
    validate_config_snapshot,
)
from industrial_rag.services.lexical_retrieval import BM25Index
from industrial_rag.services.mineru_parse_core import parse_mineru_zip_to_chunks
from industrial_rag.services.mineru_row_chunker import build_mineru_row_chunks
from industrial_rag.services.procedure_retrieval import (
    build_procedure_graph,
    complete_linked_after_rerank,
    expand_with_procedures,
    extract_document_bm25_prefixes,
    is_toc_chunk,
)
from industrial_rag.services.reranker_runtime import (
    DASHSCOPE_RERANK_ENDPOINT,
    build_dashscope_rerank_provider,
)
from industrial_rag.services.retrieval_fusion import HybridRetriever
from industrial_rag.services.rrf_fusion import FusedCandidate
from industrial_rag.structured_chunker import ChunkerConfig


def _make_zip(entries: dict[str, bytes | str]) -> bytes:
    buf = BytesIO()
    with ZipFile(buf, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _make_child_record(
    chunk_id: str,
    *,
    doc_id: str = "doc-1",
    doc_name: str = "2196-manual.pdf",
    page_start: int = 1,
    page_end: int | None = None,
    content: str = "",
    section_path: list[str] | None = None,
    content_type: str = "normal_text",
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "chunk_id": chunk_id,
        "parent_chunk_id": f"parent-{doc_id}-p{page_start}",
        "document_id": doc_id,
        "document_name": doc_name,
        "page_start": page_start,
        "page_end": page_start if page_end is None else page_end,
        "content": content,
        "content_type": content_type,
        "section_path": section_path or [],
        "metadata": metadata or {},
    }


# ---------------------------------------------------------------------------
# 1. MinerU structured rows chunker + backward compatibility
# ---------------------------------------------------------------------------


def test_mineru_row_chunker_splits_html_and_markdown_tables_single_page() -> None:
    html_table = (
        "<table>"
        "<tr><th>步骤</th><th>操作内容</th></tr>"
        "<tr><td>1.</td><td>关闭进口和出口隔离阀门并泄压。</td></tr>"
        "<tr><td>2.</td><td>使用扭矩扳手按 45 N·m 紧固压盖螺栓。</td></tr>"
        "</table>"
    )
    payload = _make_zip(
        {
            "structured_content.json": json.dumps(
                {
                    "pages": [
                        {
                            "page_idx": 0,
                            "blocks": [
                                {"type": "title", "content": "5.1 填料函维护"},
                                {"type": "text", "content": "WARNING: 严禁在泵带压状态下拆卸填料压盖！"},
                                {"type": "table", "content": html_table},
                            ],
                        },
                        {
                            "page_idx": 1,
                            "blocks": [
                                {
                                    "type": "table",
                                    "content": "| 参数 | 数值 |\n| --- | --- |\n| 最高轴承温度 | 85 ℃ |\n| 润滑油位 | 视镜中心 |",
                                }
                            ],
                        },
                    ]
                },
                ensure_ascii=False,
            )
        }
    )

    parents, children, _, _ = parse_mineru_zip_to_chunks(
        payload,
        source_file="pump-2196.pdf",
        pdf_page_count=2,
        chunker_config=ChunkerConfig(strategy="mineru-structured-rows"),
        parser_name="mineru_online",
        parser_version="mineru-v4-structured",
    )

    assert len(parents) >= 2
    assert all(ch.page_start == ch.page_end for ch in children)

    warnings = [ch for ch in children if ch.metadata.get("atom") == "warning"]
    assert len(warnings) == 1
    assert "严禁在泵带压状态下拆卸" in warnings[0].content
    assert warnings[0].metadata["source_page"] == 1

    table_rows = [ch for ch in children if ch.metadata.get("atom") == "table_row"]
    assert len(table_rows) == 4
    assert "关闭进口和出口隔离阀门并泄压" in table_rows[0].content
    assert table_rows[0].metadata["local_row"] == 1
    assert table_rows[0].metadata["source_page"] == 1
    assert "1" in table_rows[0].metadata["source_fragments"]
    assert table_rows[2].content == "最高轴承温度 | 85 ℃"
    assert table_rows[2].page_start == 2
    assert table_rows[2].page_end == 2
    assert table_rows[2].metadata["table_headers"] == ["参数", "数值"]
    assert "参数 | 数值" in table_rows[2].embedding_content


def test_mineru_structured_v1_unchanged_without_row_strategy() -> None:
    payload = _make_zip(
        {
            "structured_content.json": json.dumps(
                {
                    "pages": [
                        {
                            "page_idx": 0,
                            "blocks": [
                                {"type": "title", "content": "第1章 总则"},
                                {"type": "table", "content": "| A | B |\n| --- | --- |\n| 1 | x |\n| 2 | y |"},
                            ],
                        }
                    ]
                },
                ensure_ascii=False,
            )
        }
    )
    _, children, _, _ = parse_mineru_zip_to_chunks(
        payload,
        source_file="legacy.pdf",
        pdf_page_count=1,
        chunker_config=ChunkerConfig(strategy="mineru-structured-v1"),
    )
    assert children
    assert all(ch.metadata.get("atom") != "table_row" for ch in children)


def test_mineru_row_chunker_direct_table_list_input() -> None:
    blocks = [
        ParsedBlock(
            block_id="b1",
            block_type=BlockType.paragraph,
            text="拆卸联轴器前确认电源锁闭。",
            page_number=3,
            section_path=("6 拆卸",),
            content_type=ContentType.operation_steps,
        ),
        ParsedBlock(
            block_id="b2",
            block_type=BlockType.table,
            text="| 步骤 | 说明 |\n| --- | --- |\n| 1 | 拆除护罩 |\n| 2 | 拔出叶轮 |",
            page_number=3,
            section_path=("6 拆卸",),
            content_type=ContentType.parameter_table,
            table_headers=("步骤", "说明"),
        ),
    ]
    _, children = build_mineru_row_chunks(
        blocks, "pump.pdf", config=ChunkerConfig(strategy="mineru-structured-rows")
    )
    assert len(children) == 3
    assert children[0].metadata.get("atom") is None
    assert all(ch.metadata.get("atom") == "table_row" for ch in children[1:])
    assert [ch.content for ch in children[1:]] == ["1. 拆除护罩", "2. 拔出叶轮"]
    assert all("步骤 | 说明" in ch.embedding_content for ch in children[1:])
    assert all(c.page_start == c.page_end == 3 for c in children)


# ---------------------------------------------------------------------------
# 2. ProcedureGraph (table & prose procedures, cross-page fragment split, caps)
# ---------------------------------------------------------------------------


def test_procedure_graph_groups_tables_and_prose_splits_cross_page_fragments_and_skips_param_tables() -> None:
    records = [
        # Multi-page table procedure on p.17-18 including a chunk whose source_fragments spans p.17 and p.18
        _make_child_record(
            "t17-a",
            page_start=17,
            page_end=18,
            content_type="parameter_table",
            section_path=["4.2 泵的拆卸"],
            content="步骤1 | 关闭入口阀\n步骤2 | 放空泵壳液体",
            metadata={
                "atom": "table_row",
                "table_id": "tbl-disassembly",
                "source_fragments": {
                    "17": ["1. 关闭入口阀并挂牌上锁。"],
                    "18": ["2. 放空泵壳残留液体后松开外壳螺栓。"],
                },
            },
        ),
        _make_child_record(
            "t18-b",
            page_start=18,
            content_type="parameter_table",
            section_path=["4.2 泵的拆卸"],
            content="3. 用拉马拆下叶轮螺母。",
            metadata={"atom": "table_row", "table_id": "tbl-disassembly"},
        ),
        # Non-procedure parameter table (< 50% numbered rows) -> must NOT enter graph
        _make_child_record(
            "param-1",
            page_start=5,
            content_type="parameter_table",
            section_path=["2.1 性能参数"],
            content="额定流量: 120 m3/h",
            metadata={"atom": "table_row", "table_id": "tbl-spec"},
        ),
        _make_child_record(
            "param-2",
            page_start=5,
            content_type="parameter_table",
            section_path=["2.1 性能参数"],
            content="额定扬程: 55 m",
            metadata={"atom": "table_row", "table_id": "tbl-spec"},
        ),
        # Multi-page prose procedure spanning p.27-29
        _make_child_record(
            "p27",
            page_start=27,
            section_path=["7.1 机械密封安装步骤"],
            content="1. 清洁轴套表面并检查跳动量不超过 0.05 mm。",
        ),
        _make_child_record(
            "p28",
            page_start=28,
            section_path=["7.1 机械密封安装步骤"],
            content="2. 在动环 O 型圈涂抹适量硅基润滑脂。",
        ),
        _make_child_record(
            "p29",
            page_start=29,
            section_path=["7.1 机械密封安装步骤"],
            content="3. 按对角顺序紧固压盖螺母并盘车确认无卡阻。",
        ),
        # Oversized single page (> max_page_tokens=40) -> skipped
        _make_child_record(
            "huge-1",
            page_start=40,
            section_path=["9.1 调试步骤"],
            content=("1. 长步骤正文。" * 30),
        ),
        _make_child_record(
            "huge-2",
            page_start=41,
            section_path=["9.1 调试步骤"],
            content="2. 后续检查。",
        ),
    ]

    graph = build_procedure_graph(records, max_page_tokens=40)

    # Parameter table and oversized section should be excluded
    assert "param-1" not in graph.chunk_to_membership
    assert "huge-1" not in graph.chunk_to_membership
    assert "huge-2" not in graph.chunk_to_membership

    # Table procedure p.17-18 should have distinct physical page nodes with cleanly split fragments
    t_proc_id, t17_page, _ = graph.chunk_to_membership["t17-a"]
    assert t17_page == 17
    t17_item = graph.groups[t_proc_id].page_items[17]
    assert t17_item.page_number == 17
    assert "关闭入口阀" in t17_item.content
    assert "放空泵壳残留液体" not in t17_item.content

    t18_proc_id, t18_page, _ = graph.chunk_to_membership["t18-b"]
    assert t18_proc_id == t_proc_id and t18_page == 18
    t18_item = graph.groups[t18_proc_id].page_items[18]
    assert "放空泵壳残留液体" in t18_item.content
    assert "拉马拆下叶轮螺母" in t18_item.content

    # Prose procedure p.27-29 should respect max_linked_pages=2 when expanding from p27
    by_id = {r["chunk_id"]: r for r in records}
    expanded, overrides = expand_with_procedures(
        [{"child_chunk_id": "p27", "score": 0.9}],
        by_id,
        graph,
        limit=10,
        max_linked_pages=2,
    )
    # anchor + at most 2 linked continuation pages => max 3 items in total
    assert len(expanded) == 3
    assert [row["child_chunk_id"] for row in expanded] == ["p27", "p28", "p29"]
    assert all(row["child_chunk_id"] in overrides for row in expanded)

    # Post-rerank completion when max_linked_pages=1 only brings p28 (1 continuation)
    completed, comp_overrides = complete_linked_after_rerank(
        [expanded[0]],
        graph,
        limit=10,
        max_linked_pages=1,
    )
    assert [row["child_chunk_id"] for row in completed] == ["p27", "p28"]
    assert "p28" in comp_overrides


# ---------------------------------------------------------------------------
# 3. TOC penalty + BM25 doc prefix (in-memory only, strict artifact check preserved)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_toc_detection_and_hybrid_retriever_downweight() -> None:
    toc_record = _make_child_record(
        "c-toc",
        page_start=2,
        content=(
            "目 录\n"
            "1 安全注意事项 ............ 3\n"
            "2 安装准备 ............ 8\n"
            "3 对中调整 ............ 12\n"
            "4 故障排除 ............ 20\n"
        ),
    )
    body_record = _make_child_record(
        "c-body",
        page_start=12,
        content="3.2 联轴器对中调整：径向跳动和端面偏差均不得超过 0.05 mm。",
    )
    assert is_toc_chunk(toc_record) is True
    assert is_toc_chunk(body_record) is False

    sparse = BM25Index.from_records([toc_record, body_record])

    async def _dense_hits(_q: str) -> list[dict[str, Any]]:
        return [
            {"child_chunk_id": "c-toc", "score": 0.92},
            {"child_chunk_id": "c-body", "score": 0.85},
        ]

    retriever_no_penalty = HybridRetriever(
        dense_retriever=_dense_hits,
        sparse_index=sparse,
    )
    plain_fused = await retriever_no_penalty.retrieve("对中调整", top_k=5)
    assert plain_fused[0].child_chunk_id == "c-toc"

    toc_lookup = {"c-toc": True, "c-body": False}
    retriever_with_penalty = HybridRetriever(
        dense_retriever=_dense_hits,
        sparse_index=sparse,
        toc_penalty_fn=lambda cid: toc_lookup.get(cid, False),
        toc_multiplier=0.35,
    )
    penalized = await retriever_with_penalty.retrieve("对中调整", top_k=5)
    assert penalized[0].child_chunk_id == "c-body"
    assert penalized[1].child_chunk_id == "c-toc"


@pytest.mark.asyncio
async def test_extract_document_bm25_prefixes_and_init_rebuild_preserves_hash_guard(
    tmp_path: Path,
) -> None:
    doc1_cover = _make_child_record(
        "d1-p1",
        doc_id="doc-2196",
        doc_name="Goulds-2196-IOM.pdf",
        page_start=1,
        content="GOULDS PUMPS MODEL 2196 Installation, Operation and Maintenance Manual",
    )
    doc1_step = _make_child_record(
        "d1-p17",
        doc_id="doc-2196",
        doc_name="Goulds-2196-IOM.pdf",
        page_start=17,
        content="每三个月检查一次轴承润滑油位并补充清洁润滑油。",
    )
    doc2_step = _make_child_record(
        "d2-p10",
        doc_id="doc-3196",
        doc_name="3196-IOM.pdf",
        page_start=10,
        content="每月检查轴承润滑油位。",
    )

    prefixes = extract_document_bm25_prefixes([doc1_cover, doc1_step, doc2_step])
    assert "Goulds-2196-IOM.pdf" in prefixes
    assert "2196" in prefixes["Goulds-2196-IOM.pdf"]

    # Freeze real generation artifacts cleanly
    gen_ws = tmp_path / "gen_ws"
    gen_ws.mkdir(parents=True, exist_ok=True)
    docs_by_id = {
        "doc-2196": SimpleNamespace(
            id="doc-2196",
            version=1,
            file_hash="hash-2196",
            original_file_name="Goulds-2196-IOM.pdf",
        ),
        "doc-3196": SimpleNamespace(
            id="doc-3196",
            version=1,
            file_hash="hash-3196",
            original_file_name="3196-IOM.pdf",
        ),
    }
    doc_children = [
        (
            docs_by_id[r["document_id"]],
            ChildChunk(
                chunk_id=r["chunk_id"],
                parent_chunk_id=r["parent_chunk_id"],
                document_id=r["document_id"],
                document_name=r["document_name"],
                page_start=r["page_start"],
                page_end=r["page_end"],
                section_path=(),
                content_type=ContentType.normal_text,
                content=r["content"],
                token_count=max(1, len(r["content"]) // 2),
                parser="mineru_online",
                parser_version="mineru-v4-structured",
            ),
        )
        for r in (doc1_cover, doc1_step, doc2_step)
    ]
    freeze_generation_child_chunks(
        gen_ws,
        generation_id="gen-1",
        document_children=doc_children,
    )
    lex_path = generation_retrieval_dir(gen_ws) / "lexical_index.json"

    class _DummyBackend:
        async def initialize_storages(self) -> None:
            pass

    reg = ChunkRegistry.from_records([doc1_cover, doc1_step, doc2_step], source="frozen")
    svc_settings = Settings(
        api_key="test-key",
        working_dir=gen_ws,
        qdrant_generation="gen-1",
        sparse_retrieval_enabled=True,
        bm25_doc_prefix_enabled=True,
        enable_llm_cache=False,
    )
    write_storage_metadata(gen_ws, svc_settings.embedding_model, svc_settings.embedding_dim)
    svc = LightRAGService(svc_settings, backend=_DummyBackend(), chunk_registry=reg)
    await svc.initialize()
    assert svc._sparse_index is not None
    # Query mentioning "2196" now hits d1-p17 (p.17 body chunk) via injected document prefix!
    hits = svc._sparse_index.search("2196", limit=3)
    assert "d1-p17" in [h.child_chunk_id for h in hits]

    # Same frozen artifacts with bm25_doc_prefix_enabled=False do NOT match d1-p17 on "2196"
    svc_plain = LightRAGService(
        Settings(
            api_key="test-key",
            working_dir=gen_ws,
            qdrant_generation="gen-1",
            sparse_retrieval_enabled=True,
            bm25_doc_prefix_enabled=False,
            enable_llm_cache=False,
        ),
        backend=_DummyBackend(),
        chunk_registry=reg,
    )
    await svc_plain.initialize()
    assert svc_plain._sparse_index is not None
    plain_hits = svc_plain._sparse_index.search("2196", limit=3)
    assert [h.child_chunk_id for h in plain_hits] == ["d1-p1"]

    # Tampered lexical_index.json on disk must STILL fail verification even when bm25_doc_prefix_enabled=True
    tampered = json.loads(lex_path.read_text(encoding="utf-8"))
    tampered["child_manifest_hash"] = "0" * 64
    lex_path.write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
    svc_tampered = LightRAGService(svc_settings, backend=_DummyBackend(), chunk_registry=reg)
    with pytest.raises((GenerationArtifactError, ValueError)):
        await svc_tampered.initialize()


# ---------------------------------------------------------------------------
# 4. Backward compatibility for Settings / generation_config / kb_runtime_settings
# ---------------------------------------------------------------------------


def test_config_and_declared_strategy_hash_backward_compatible() -> None:
    base = Settings(
        api_key="k",
        sparse_retrieval_enabled=True,
    )
    kb = SimpleNamespace(
        id="kb-1",
        slug="kb-1",
        parser_name="mineru_online",
        chunking_strategy="mineru-structured-v1",
        embedding_model=base.embedding_model,
        embedding_dimension=base.embedding_dim,
        vector_backend=VectorBackend.nano,
    )

    snap_default = build_candidate_config_snapshot(base, kb)
    assert "procedure_retrieval_enabled" not in snap_default["query"]
    assert "toc_penalty_enabled" not in snap_default["query"]
    assert "bm25_doc_prefix_enabled" not in snap_default["query"]
    assert "procedure_max_linked_pages" not in snap_default["query"]

    # Legacy snapshot shape without any C3 keys must validate and yield identical hash
    legacy_shape = {
        "config_schema_version": snap_default["config_schema_version"],
        "parse": dict(snap_default["parse"]),
        "chunking": dict(snap_default["chunking"]),
        "embedding": dict(snap_default["embedding"]),
        "query": dict(snap_default["query"]),
    }
    assert declared_strategy_hash(snap_default) == declared_strategy_hash(validate_config_snapshot(legacy_shape))

    # Unknown keys remain strictly rejected
    bad_unknown = {
        **legacy_shape,
        "query": {**legacy_shape["query"], "unexpected_key": 123},
    }
    with pytest.raises(ValueError, match="unknown keys"):
        validate_config_snapshot(bad_unknown)

    # Invalid C3 bounds raise cleanly
    with pytest.raises(ValueError, match="QA_PROCEDURE_MAX_LINKED_PAGES"):
        Settings(api_key="k", procedure_max_linked_pages=0)
    with pytest.raises(ValueError, match="procedure_max_linked_pages"):
        validate_config_snapshot(
            {
                **legacy_shape,
                "query": {**legacy_shape["query"], "procedure_max_linked_pages": 6},
            }
        )

    # Enabled C3 flags validate, freeze, resolve & restore via settings_for_generation
    c3_base = Settings(
        api_key="k",
        sparse_retrieval_enabled=True,
        procedure_retrieval_enabled=True,
        toc_penalty_enabled=True,
        bm25_doc_prefix_enabled=True,
        procedure_max_linked_pages=3,
    )
    snap_c3 = build_candidate_config_snapshot(
        c3_base,
        kb,
        candidate_override={"chunking": {"chunking_strategy": "mineru-structured-rows"}},
    )
    assert snap_c3["chunking"]["chunking_strategy"] == "mineru-structured-rows"
    assert snap_c3["query"]["procedure_retrieval_enabled"] is True
    assert snap_c3["query"]["toc_penalty_enabled"] is True
    assert snap_c3["query"]["bm25_doc_prefix_enabled"] is True
    assert snap_c3["query"]["procedure_max_linked_pages"] == 3

    gen_obj = SimpleNamespace(
        id="gen-c3",
        kb_id="kb-1",
        generation="gen-1",
        workspace_path=".",
        collection_name="col",
        chunk_strategy="mineru-structured-rows",
        declared_strategy_hash=declared_strategy_hash(snap_c3),
        strategy_config_snapshot=snap_c3,
        artifact_hash="abc",
        chunk_manifest_hash="def",
        is_empty=False,
    )
    resolved = resolve_generation_config(gen_obj)
    assert resolved.snapshot is not None
    assert resolved.snapshot["query"]["toc_penalty_enabled"] is True

    # Corrupt hash raises GenerationConfigIntegrityError
    bad_gen = SimpleNamespace(**{**gen_obj.__dict__, "declared_strategy_hash": "0" * 64})
    with pytest.raises(GenerationConfigIntegrityError):
        resolve_generation_config(bad_gen)

    restored_settings, _, auth = settings_for_generation(
        Settings(api_key="k"),
        kb,
        gen_obj,
        working_dir=Path("."),
    )
    assert auth is True
    assert restored_settings.procedure_retrieval_enabled is True
    assert restored_settings.toc_penalty_enabled is True
    assert restored_settings.bm25_doc_prefix_enabled is True
    assert restored_settings.procedure_max_linked_pages == 3


# ---------------------------------------------------------------------------
# 5. DashScope qwen3-rerank provider + full LightRAGService.query() integration
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dashscope_rerank_provider_parses_results_via_mock_transport(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    def _handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("Authorization")
        captured["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "output": {
                    "results": [
                        {"index": 1, "relevance_score": 0.94},
                        {"index": 0, "relevance_score": 0.41},
                    ]
                }
            },
        )

    transport = httpx.MockTransport(_handler)
    real_async_client = httpx.AsyncClient
    monkeypatch.setattr(
        "industrial_rag.services.reranker_runtime.httpx.AsyncClient",
        lambda **kw: real_async_client(transport=transport, **kw),
    )

    provider = build_dashscope_rerank_provider(api_key="sk-test", model="qwen3-rerank", timeout_seconds=5.0)
    cands = [
        {"child_chunk_id": "c0", "content": "第2页 目录"},
        {"child_chunk_id": "c1", "content": "第17页 1. 关闭进口阀并泄压"},
    ]
    ranked = await provider("泵的拆卸步骤是什么", cands)

    assert captured["url"] == DASHSCOPE_RERANK_ENDPOINT
    assert captured["auth"] == "Bearer sk-test"
    assert captured["body"]["model"] == "qwen3-rerank"
    assert captured["body"]["input"]["query"] == "泵的拆卸步骤是什么"
    assert [(row["child_chunk_id"], score) for row, score in ranked] == [
        ("c1", pytest.approx(0.94)),
        ("c0", pytest.approx(0.41)),
    ]


@pytest.mark.asyncio
async def test_lightrag_query_c3_integration_and_rerank_fallbacks(tmp_path: Path) -> None:
    records = [
        _make_child_record(
            "c-toc",
            doc_id="d1",
            page_start=2,
            content="目录\n4.2 拆卸泵 ............ 17\n4.3 重新装配 ............ 19\n",
        ),
        _make_child_record(
            "c-p17",
            doc_id="d1",
            page_start=17,
            content_type="parameter_table",
            section_path=["4.2 拆卸泵"],
            content="1. 拆卸泵前先切断电机电源并关闭吸入及排出阀门。",
            metadata={"atom": "table_row", "table_id": "tbl-dis"},
        ),
        _make_child_record(
            "c-p18",
            doc_id="d1",
            page_start=18,
            content_type="parameter_table",
            section_path=["4.2 拆卸泵"],
            content="2. 拆卸泵时松开泵盖紧固螺栓，检查并吊出转子组件。",
            metadata={"atom": "table_row", "table_id": "tbl-dis"},
        ),
    ]
    registry = ChunkRegistry.from_records(records, source="test-frozen")

    class _FakeBackend:
        async def initialize_storages(self) -> None:
            pass

        async def aquery_data(self, _q: str, _options=None, *, param=None):
            return {
                "data": {
                    "chunks": [
                        {"child_chunk_id": "c-toc", "score": 0.95},
                        {"child_chunk_id": "c-p17", "score": 0.88},
                    ],
                    "references": [],
                }
            }

        async def generate(self, question: str, context: str, system_prompt: str, *_args, **_kw) -> str:
            # Verify expanded continuation content from page 18 reached LLM context
            assert "吊出转子组件" in context
            return "首先切断电源并关闭阀门，随后松开螺栓吊出转子组件 [2196-manual.pdf，第17页] [2196-manual.pdf，第18页]。"

    def _build_service(provider) -> LightRAGService:
        svc = LightRAGService(
            Settings(
                api_key="test-key",
                working_dir=tmp_path,
                sparse_retrieval_enabled=True,
                procedure_retrieval_enabled=True,
                toc_penalty_enabled=True,
                bm25_doc_prefix_enabled=True,
                procedure_max_linked_pages=2,
                reranker_enabled=True,
                reranker_timeout_seconds=0.05,
                structured_citation_output_enabled=False,
                answer_grounding_enabled=False,
                evidence_selection_diversity_enabled=False,
                evidence_completion_enabled=False,
                enable_llm_cache=False,
            ),
            backend=_FakeBackend(),
            chunk_registry=registry,
            reranker_provider=provider,
        )
        svc._initialized = True
        svc._sparse_index = BM25Index.from_records(records)
        svc._procedure_graph = build_procedure_graph(registry.all_records())
        return svc

    # 1) Normal rerank succeeds + C3 completes continuation page c-p18
    async def _good_rerank(_q: str, cands):
        return [
            (cand, 0.99 if cand["child_chunk_id"] == "c-p17" else 0.1)
            for cand in cands
        ]

    res_ok = await _build_service(_good_rerank).query("如何拆卸泵")
    assert res_ok.retrieval_trace is not None
    assert res_ok.retrieval_trace.rerank_enabled is True
    assert res_ok.retrieval_trace.rerank_fallback_reason is None
    assert {c.chunk_id for c in res_ok.citations} == {"c-p17", "c-p18"}

    # 2) Timeout falls back cleanly to C3 RRF order without error
    async def _slow_rerank(_q: str, cands):
        await asyncio.sleep(0.3)
        return [(cand, 0.5) for cand in cands]

    res_timeout = await _build_service(_slow_rerank).query("如何拆卸泵")
    assert res_timeout.retrieval_trace is not None
    assert res_timeout.retrieval_trace.rerank_enabled is False
    assert res_timeout.retrieval_trace.rerank_fallback_reason == "timeout"
    assert "c-p17" in res_timeout.retrieval_chunk_ids and "c-p18" in res_timeout.retrieval_chunk_ids
    assert list(res_timeout.retrieval_chunk_ids).index("c-p17") < list(
        res_timeout.retrieval_chunk_ids
    ).index("c-toc")

    # 3) Provider failure falls back cleanly to C3 RRF order without error
    async def _broken_rerank(_q: str, _cands):
        raise RuntimeError("dashscope 502")

    res_err = await _build_service(_broken_rerank).query("如何拆卸泵")
    assert res_err.retrieval_trace is not None
    assert res_err.retrieval_trace.rerank_enabled is False
    assert res_err.retrieval_trace.rerank_fallback_reason == "provider_failure"


# ---------------------------------------------------------------------------
# 6. Review fixes: headerless step-table, cross-page table_id, #pN anchor,
#    lettered sub-steps (S020), ManualRetriever C3 text, early rerank trace, endpoint
# ---------------------------------------------------------------------------


def test_mineru_row_chunker_headerless_steps_and_cross_page_table_id() -> None:
    blocks = [
        ParsedBlock(
            block_id="t50",
            block_type=BlockType.table,
            text="列：1. | 拆下螺栓。\n行1：2. | 拆下接头。",
            page_number=50,
            section_path=("9.1.1 拆卸机封",),
            content_type=ContentType.parameter_table,
            table_headers=("1.", "拆下螺栓。"),
        ),
        ParsedBlock(
            block_id="t51",
            block_type=BlockType.table,
            text="列：3. | 分离泵壳。\n行1：4. | 拆下叶轮。",
            page_number=51,
            section_path=("9.1.1 拆卸机封",),
            content_type=ContentType.parameter_table,
            table_headers=("3.", "分离泵壳。"),
        ),
        ParsedBlock(
            block_id="h_break",
            block_type=BlockType.heading,
            text="10.1 拧紧扭矩",
            page_number=52,
            section_path=("10.1 拧紧扭矩",),
            content_type=ContentType.section_heading,
        ),
        ParsedBlock(
            block_id="p52_tbl",
            block_type=BlockType.table,
            text="列：规格 | 扭矩\n行1：M20 | 300 Nm",
            page_number=52,
            section_path=("10.1 拧紧扭矩",),
            content_type=ContentType.parameter_table,
            table_headers=("规格", "扭矩"),
        ),
        ParsedBlock(
            block_id="p53_tbl",
            block_type=BlockType.table,
            text="| 规格 | 扭矩 |\n| --- | --- |\n| M30 | 800 Nm |",
            page_number=53,
            section_path=("10.1 拧紧扭矩",),
            content_type=ContentType.parameter_table,
        ),
    ]
    _, children = build_mineru_row_chunks(
        blocks, "t1739cn.pdf", config=ChunkerConfig(strategy="mineru-structured-rows")
    )
    rows_50_51 = [c for c in children if c.page_start in (50, 51)]
    assert [c.content for c in rows_50_51] == [
        "1. 拆下螺栓。",
        "2. 拆下接头。",
        "3. 分离泵壳。",
        "4. 拆下叶轮。",
    ]
    assert len({c.metadata["table_id"] for c in rows_50_51}) == 1

    # Graph now builds one multi-page table procedure across p.50-51
    recs = [
        _make_child_record(
            c.chunk_id,
            doc_name=c.document_name,
            page_start=c.page_start,
            page_end=c.page_end,
            content=c.content,
            section_path=list(c.section_path),
            content_type=c.content_type.value,
            metadata=dict(c.metadata),
        )
        for c in rows_50_51
    ]
    graph = build_procedure_graph(recs)
    assert len(graph.groups) == 1
    only_group = next(iter(graph.groups.values()))
    assert only_group.procedure_type == "table_procedure"
    assert only_group.pages == (50, 51)

    # Matching-header continuation tables (p.52 -> p.53) also share one table_id
    rows_52_53 = [
        c for c in children if c.page_start in (52, 53) and c.metadata.get("atom") == "table_row"
    ]
    assert [c.content for c in rows_52_53] == ["M20 | 300 Nm", "M30 | 800 Nm"]
    assert rows_52_53[0].metadata["table_id"] == rows_52_53[1].metadata["table_id"]


def test_cross_page_chunk_unique_page_anchor_and_lettered_substeps() -> None:
    # Single chunk spanning p.17-18 with no p.18-start chunk
    cross_records = [
        _make_child_record(
            "t17-only",
            page_start=17,
            page_end=18,
            content_type="parameter_table",
            section_path=["4.2 泵的拆卸"],
            content="1. 关闭入口阀。\n2. 拔出叶轮螺母。",
            metadata={
                "atom": "table_row",
                "table_id": "tbl-cross",
                "source_fragments": {
                    "17": ["1. 关闭入口阀。"],
                    "18": ["2. 拔出叶轮螺母。"],
                },
            },
        ),
        _make_child_record(
            "t17-step2",
            page_start=17,
            page_end=17,
            content_type="parameter_table",
            section_path=["4.2 泵的拆卸"],
            content="3. 排空泵壳液体。",
            metadata={"atom": "table_row", "table_id": "tbl-cross"},
        ),
    ]
    graph = build_procedure_graph(cross_records)
    group = next(iter(graph.groups.values()))
    assert group.pages == (17, 18)
    assert group.page_items[17].canonical_chunk_id == "t17-only"
    assert group.page_items[18].canonical_chunk_id == "t17-only#p18"
    assert group.page_items[18].source_chunk_id == "t17-only"

    expanded, overrides = expand_with_procedures(
        [{"child_chunk_id": "t17-only", "score": 0.9}],
        {r["chunk_id"]: r for r in cross_records},
        graph,
        limit=10,
        max_linked_pages=2,
    )
    assert [row["child_chunk_id"] for row in expanded] == ["t17-only", "t17-only#p18"]
    assert "t17-only#p18" in overrides

    # Fused payload preserves page_start=18 + source_chunk_id while remaining fail-closed
    reg = ChunkRegistry.from_records(cross_records, source="frozen")
    fused = [
        FusedCandidate(child_chunk_id="t17-only", rrf_score=0.5, rrf_rank=1, contributions=()),
        FusedCandidate(child_chunk_id="t17-only#p18", rrf_score=0.4, rrf_rank=2, contributions=()),
        FusedCandidate(child_chunk_id="unknown#p18", rrf_score=0.3, rrf_rank=3, contributions=()),
    ]
    payload = _fused_evidence_payload(
        fused,
        reg,
        content_overrides=overrides,
        page_overrides={"t17-only#p18": ("t17-only", 18), "unknown#p18": ("unknown", 18)},
    )
    chunks = payload["data"]["chunks"]
    assert [(c["chunk_id"], c["page_start"], c["source_chunk_id"]) for c in chunks] == [
        ("t17-only", 17, "t17-only"),
        ("t17-only#p18", 18, "t17-only"),
    ]
    assert "拔出叶轮螺母" in chunks[1]["content"]

    # Prose procedure absorbs trailing lettered sub-steps (S020 pattern on p.29)
    prose_records = [
        _make_child_record("s22", page_start=29, section_path=["装配步骤"], content="22. 顺时针上紧轴端压紧螺母。"),
        _make_child_record("s23", page_start=29, section_path=["装配步骤"], content="23. 对于填料密封泵，安装填料。"),
        _make_child_record("s23a", page_start=29, section_path=["装配步骤"], content="a. 首先，在填料函底部放入两个填料环。"),
        _make_child_record("s23b", page_start=29, section_path=["装配步骤"], content="b. 接着放入水封环，并错开90度。"),
        _make_child_record("s23c", page_start=29, section_path=["装配步骤"], content="c. 用手拧紧螺母。"),
    ]
    prose_graph = build_procedure_graph(prose_records)
    assert len(prose_graph.groups) == 1
    p29_item = next(iter(prose_graph.groups.values())).page_items[29]
    assert "a. 首先，在填料函底部放入两个填料环" in p29_item.content
    assert "b. 接着放入水封环" in p29_item.content
    assert "c. 用手拧紧螺母" in p29_item.content


@pytest.mark.asyncio
async def test_named_manual_structured_citation_preserves_c3_aggregated_context(
    tmp_path: Path,
) -> None:
    # Raw chunk c-p29-1 only has step 23; sibling c-p29-2 has sub-step a/b (水封环错开90度)
    records = [
        _make_child_record(
            "c-p29-1",
            doc_id="doc-2196",
            doc_name="2196-ANSI-Manual-Chinese.pdf",
            page_start=29,
            section_path=["装配步骤"],
            content="22. 安装填料函压盖。",
        ),
        _make_child_record(
            "c-p29-2",
            doc_id="doc-2196",
            doc_name="2196-ANSI-Manual-Chinese.pdf",
            page_start=29,
            section_path=["装配步骤"],
            content="23. 填料密封安装如下：\na. 放入两个填料环。\nb. 水封环接头错开 90 度对齐冲注口。",
        ),
    ]
    registry = ChunkRegistry.from_records(records, source="frozen")

    class _StructuredBackend:
        async def initialize_storages(self) -> None:
            pass

        async def aquery_data(self, _q: str, _options=None, *, param=None):
            return {
                "data": {
                    "chunks": [{"child_chunk_id": "c-p29-1", "score": 0.9}],
                    "references": [],
                }
            }

        async def generate(self, question: str, context: str, system_prompt: str, *_args, **_kw) -> str:
            # Verify ManualRetriever kept C3 aggregated p.29 text (both step 22 & step 23 a/b)!
            assert "水封环接头错开 90 度" in context
            assert "水封环接头错开 90 度" in system_prompt
            return json.dumps(
                {
                    "status": "success",
                    "answer_points": [{"text": "安装时水封环接头错开90度。", "source_ids": ["S1"]}],
                    "unresolved_requirement_ids": [],
                },
                ensure_ascii=False,
            )

    svc = LightRAGService(
        Settings(
            api_key="test-key",
            working_dir=tmp_path,
            sparse_retrieval_enabled=True,
            procedure_retrieval_enabled=True,
            structured_citation_output_enabled=True,
            reranker_enabled=False,
            enable_llm_cache=False,
        ),
        backend=_StructuredBackend(),
        chunk_registry=registry,
    )
    svc._initialized = True
    from industrial_rag.services.manual_retrieval import ManualRetriever

    svc._manual_retriever = ManualRetriever(registry)
    svc._sparse_index = BM25Index.from_records(records)
    svc._procedure_graph = build_procedure_graph(registry.all_records())

    result = await svc.query("2196手册中填料和水封环如何安装")
    assert result.answer_status == "success"
    assert "错开90度" in result.answer


@pytest.mark.asyncio
async def test_early_return_paths_preserve_rerank_trace_and_custom_endpoint(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured_urls: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        captured_urls.append(str(request.url))
        body = json.loads(request.content.decode("utf-8"))
        assert body["model"] == "qwen3-rerank-v2"
        return httpx.Response(
            200,
            json={"output": {"results": [{"index": 0, "relevance_score": 0.85}]}},
        )

    transport = httpx.MockTransport(_handler)
    real_async_client = httpx.AsyncClient
    monkeypatch.setattr(
        "industrial_rag.services.reranker_runtime.httpx.AsyncClient",
        lambda **kw: real_async_client(transport=transport, **kw),
    )

    custom_url = "https://dashscope.aliyuncs.com/compatible-api/v1/reranks"
    custom_settings = Settings.from_mapping(
        {
            "DASHSCOPE_API_KEY": "sk-test",
            "WORKING_DIR": str(tmp_path),
            "QA_SPARSE_RETRIEVAL_ENABLED": "true",
            "QA_RERANKER_ENABLED": "true",
            "QA_RERANKER_MODEL": "qwen3-rerank-v2",
            "QA_RERANKER_ENDPOINT": custom_url,
            "QA_STRUCTURED_CITATION_OUTPUT_ENABLED": "false",
            "ENABLE_LLM_CACHE": "false",
        }
    )
    assert custom_settings.reranker_model == "qwen3-rerank-v2"
    assert custom_settings.reranker_endpoint == custom_url

    records = [
        _make_child_record("c1", page_start=5, content="离心泵机械密封安装说明与润滑油标准。"),
    ]
    reg = ChunkRegistry.from_records(records, source="frozen")

    class _EmptyGenBackend:
        def __init__(self, empty_gen: bool) -> None:
            self._empty_gen = empty_gen

        async def initialize_storages(self) -> None:
            pass

        async def aquery_data(self, _q: str, _options=None, *, param=None):
            return {"data": {"chunks": [{"child_chunk_id": "c1", "score": 0.9}], "references": []}}

        async def generate(self, *_args, **_kw) -> str:
            return "" if self._empty_gen else "不该触发"

    # 1) Early return at evidence gate refusal still carries rerank trace metrics
    svc_refuse = LightRAGService(custom_settings, backend=_EmptyGenBackend(False), chunk_registry=reg)
    svc_refuse._initialized = True
    svc_refuse._sparse_index = BM25Index.from_records(records)
    res_refuse = await svc_refuse.query("完全不相关的火星探测器参数")
    assert res_refuse.answer_status == "insufficient_evidence"
    assert res_refuse.retrieval_trace is not None
    assert res_refuse.retrieval_trace.rerank_enabled is True
    assert res_refuse.retrieval_trace.rerank_provider == "dashscope-qwen3-rerank-v2"
    assert res_refuse.retrieval_trace.rerank_candidate_count == 1
    assert res_refuse.retrieval_trace.rerank_final_count == 1
    assert captured_urls == [custom_url]

    # 2) Early return at empty LLM generation also carries rerank trace metrics
    svc_empty = LightRAGService(custom_settings, backend=_EmptyGenBackend(True), chunk_registry=reg)
    svc_empty._initialized = True
    svc_empty._sparse_index = BM25Index.from_records(records)
    res_empty = await svc_empty.query("机械密封安装说明")
    assert res_empty.retrieval_trace is not None
    assert res_empty.retrieval_trace.rerank_enabled is True
    assert res_empty.retrieval_trace.rerank_provider == "dashscope-qwen3-rerank-v2"
    assert res_empty.retrieval_trace.rerank_candidate_count == 1
    assert len(captured_urls) == 2
