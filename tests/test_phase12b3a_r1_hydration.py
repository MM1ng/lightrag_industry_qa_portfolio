from __future__ import annotations

import json

import pytest
from industrial_rag.citation_formatter import Citation, collect_citations, encode_chunk_header
from industrial_rag.runtime_chunk_hydration import ChunkRegistry, RuntimeChunkHydrator


def test_hydration_reads_exact_chunk_id_and_preserves_full_text(tmp_path) -> None:
    path = tmp_path / "chunks.jsonl"
    path.write_text(
        json.dumps(
            {
                "chunk_id": "c1",
                "generation_id": "g1",
                "content": "数值 10 mm，必须保持一致。",
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )

    result = RuntimeChunkHydrator.from_jsonl((path,)).hydrate(("c1",))

    assert result["c1"].hydration_status == "hydrated"
    assert result["c1"].text == "数值 10 mm，必须保持一致。"
    assert result["c1"].original_text_length == result["c1"].hydrated_text_length
    assert result["c1"].truncated is False
    assert result["c1"].hydration_source == str(path)


def test_hydration_fails_closed_for_missing_chunk(tmp_path) -> None:
    path = tmp_path / "chunks.jsonl"
    path.write_text("", encoding="utf-8")

    result = RuntimeChunkHydrator.from_jsonl((path,)).hydrate(("missing",))

    assert result["missing"].hydration_status == "missing"
    assert result["missing"].text == ""


def test_hydration_uses_exact_id_not_similarity_or_question(tmp_path) -> None:
    path = tmp_path / "chunks.jsonl"
    path.write_text(
        "\n".join(
            json.dumps({"chunk_id": chunk_id, "content": content})
            for chunk_id, content in (("c1", "alpha"), ("c2", "alpha question overlap"))
        )
        + "\n",
        encoding="utf-8",
    )

    result = RuntimeChunkHydrator.from_jsonl((path,)).hydrate(("c1",))

    assert tuple(result) == ("c1",)
    assert result["c1"].text == "alpha"


def test_hydration_rejects_evaluation_labels(tmp_path) -> None:
    path = tmp_path / "chunks.jsonl"
    path.write_text(
        json.dumps(
            {
                "chunk_id": "c1",
                "content": "runtime text",
                "supporting_actual_chunk_ids": ["c1"],
            }
        )
        + "\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="evaluation label"):
        RuntimeChunkHydrator.from_jsonl((path,))


def test_hydration_can_bound_text_and_records_truncation(tmp_path) -> None:
    path = tmp_path / "chunks.jsonl"
    path.write_text(
        json.dumps({"chunk_id": "c1", "content": "abcdef"}) + "\n",
        encoding="utf-8",
    )

    item = RuntimeChunkHydrator.from_jsonl((path,)).hydrate(("c1",), max_text_chars=4)["c1"]

    assert item.text == "abcd"
    assert item.original_text_length == 6
    assert item.hydrated_text_length == 4
    assert item.truncated is True


def test_canonical_hydration_keeps_exact_document_id_when_filenames_collide() -> None:
    """Filename matching would bind supplemental evidence to the first same-named document."""
    registry = ChunkRegistry.from_records(
        [
            {
                "chunk_id": "child-a",
                "document_id": "doc-a",
                "document_name": "manual.pdf",
                "page_start": 1,
                "content": "A",
            },
            {
                "chunk_id": "child-b",
                "document_id": "doc-b",
                "document_name": "manual.pdf",
                "page_start": 2,
                "content": "B",
            },
        ],
        source="frozen snapshot",
    )

    result = registry.hydrate_lightrag_evidence(
        {"data": {"chunks": [{"child_chunk_id": "child-b", "content": "untrusted"}]}}
    )

    assert result["data"]["chunks"][0]["document_id"] == "doc-b"


def test_canonical_hydration_recovers_child_id_from_parser_source_header() -> None:
    registry = ChunkRegistry.from_records(
        [{"chunk_id": "child-a", "document_id": "doc-a", "document_name": "manual.pdf", "page_start": 1, "content": "事实"}],
        source="frozen snapshot",
    )
    result = registry.hydrate_lightrag_evidence(
        {"data": {"chunks": [{"_id": "internal-id", "content": f"{encode_chunk_header(Citation('manual.pdf', 1, 'child-a'))}\n事实"}]}}
    )
    assert result["data"]["chunks"][0]["child_chunk_id"] == "child-a"


def test_chunk_to_registry_to_citation_page_consistency() -> None:
    """端到端离线验证：build_parent_child_chunks -> ChildChunk 往返 -> ChunkRegistry -> 最终 Citation 页码一致。"""
    from industrial_rag.citation_formatter import collect_citations
    from industrial_rag.parser_models import BlockType, ChildChunk, ParsedBlock
    from industrial_rag.structured_chunker import ChunkerConfig, build_parent_child_chunks

    blocks = [
        ParsedBlock(
            block_id="h",
            block_type=BlockType.heading,
            text="5 拆卸与重新组装",
            page_number=28,
        ),
        ParsedBlock(
            block_id="p28",
            block_type=BlockType.paragraph,
            text=" ".join([f"第28页泵体拆卸前置说明句{i}。" for i in range(18)]),
            page_number=28,
        ),
        ParsedBlock(
            block_id="p29",
            block_type=BlockType.paragraph,
            text=" ".join(["重新装填填料函时确保填料环、水封环和接头错开装入。"] * 18),
            page_number=29,
        ),
    ]
    _, children = build_parent_child_chunks(
        blocks,
        "2196-ANSI-Manual-Chinese.pdf",
        config=ChunkerConfig(child_target_tokens=260, child_max_tokens=400, child_overlap_tokens=60),
    )
    target_child = next(
        c for c in children
        if "填料环、水封环" in c.content and c.page_start == 29 and c.page_end == 29
    )

    roundtripped = ChildChunk.from_dict(target_child.to_dict())
    assert roundtripped.page_start == 29
    assert roundtripped.page_end == 29

    registry = ChunkRegistry.from_records([roundtripped.to_dict()], source="frozen snapshot")
    hydrated = registry.hydrate_lightrag_evidence(
        {
            "data": {
                "chunks": [
                    {
                        "child_chunk_id": roundtripped.chunk_id,
                        "content": "untrusted",
                    }
                ]
            }
        }
    )
    hit = hydrated["data"]["chunks"][0]
    assert hit["page_start"] == 29
    assert hit["page_end"] == 29

    citations = collect_citations(hydrated)
    assert len(citations) == 1
    assert citations[0].source_file == "2196-ANSI-Manual-Chinese.pdf"
    assert citations[0].page_number == 29
    assert citations[0].chunk_id == roundtripped.chunk_id

    ctx = registry.context_records(knowledge_base_id="kb", generation_id="gen")
    assert ctx[roundtripped.chunk_id].page_start == 29

    # 真实跨页短章节按物理页拆成两个单页子块；无页码旧块保持 page_start=None，不再在引用阶段伪造第 1 页
    edge_parents, edge_children = build_parent_child_chunks(
        [
            ParsedBlock(
                block_id="edge-28",
                block_type=BlockType.paragraph,
                text="第28页衔接。",
                page_number=28,
            ),
            ParsedBlock(
                block_id="edge-29",
                block_type=BlockType.paragraph,
                text="第29页延续。",
                page_number=29,
            ),
        ],
        "2196-ANSI-Manual-Chinese.pdf",
    )
    _, legacy_children = build_parent_child_chunks(
        [
            ParsedBlock(
                block_id="legacy-0",
                block_type=BlockType.paragraph,
                text="旧数据无页码条目。",
                page_number=None,
            )
        ],
        "legacy.pdf",
    )
    assert len(edge_parents) == 1
    assert edge_parents[0].page_start == 28 and edge_parents[0].page_end == 29
    assert [(c.page_start, c.page_end) for c in edge_children] == [(28, 28), (29, 29)]
    assert legacy_children[0].page_start is None and legacy_children[0].page_end is None

    edge_reg = ChunkRegistry.from_records(
        [edge_children[0].to_dict(), edge_children[1].to_dict(), legacy_children[0].to_dict()],
        source="frozen snapshot",
    )
    edge_hydrated = edge_reg.hydrate_lightrag_evidence(
        {
            "data": {
                "chunks": [
                    {"child_chunk_id": edge_children[0].chunk_id, "content": "x"},
                    {"child_chunk_id": edge_children[1].chunk_id, "content": "y"},
                    {"child_chunk_id": legacy_children[0].chunk_id, "content": "z"},
                ]
            }
        }
    )
    legacy_row = next(
        row for row in edge_hydrated["data"]["chunks"]
        if row["child_chunk_id"] == legacy_children[0].chunk_id
    )
    assert legacy_row["page_start"] is None
    assert legacy_row["file_path"] is None
    edge_cits = collect_citations(edge_hydrated)
    assert [(c.source_file, c.page_number) for c in edge_cits] == [
        ("2196-ANSI-Manual-Chinese.pdf", 28),
        ("2196-ANSI-Manual-Chinese.pdf", 29),
    ]


def _validate_claim_against_hydrated_chunk(
    registry: ChunkRegistry,
    chunk_id: str,
    claim_text: str,
) -> tuple[str, list[Citation]]:
    from industrial_rag.evidence_answer_schema import EvidenceRef
    from industrial_rag.structured_citation_output import (
        RequirementRegistry,
        SourceRegistry,
        validate_structured_citation_output,
    )

    hydrated = registry.hydrate_lightrag_evidence(
        {"data": {"chunks": [{"child_chunk_id": chunk_id, "content": "untrusted"}]}}
    )
    citations = list(collect_citations(hydrated))
    hit = hydrated["data"]["chunks"][0]
    ev = EvidenceRef(
        evidence_id="E1",
        chunk_id=hit["child_chunk_id"],
        document_id=hit["document_id"],
        document_name=hit["document_name"],
        is_child=True,
        citation_id=hit["file_path"],
        generation_id="gen-offline",
        text=hit["content"],
    )
    payload = json.dumps(
        {
            "status": "success",
            "answer_points": [{"text": claim_text, "source_ids": ["S1"]}],
            "unresolved_requirement_ids": [],
        },
        ensure_ascii=False,
    )
    decision = validate_structured_citation_output(
        payload,
        SourceRegistry.from_evidence((ev,)),
        RequirementRegistry.from_requirements(("R1",)),
        "gen-offline",
    )
    return decision.status, citations


def test_codex_counterexample_1_long_cross_page_overlap_citation_validation() -> None:
    """Codex 反例 1 全链路验收：长跨页开启 overlap 时，甲只准用 p.28 成功、乙只准用 p.29 成功。"""
    from industrial_rag.parser_models import BlockType, ChildChunk, ParsedBlock
    from industrial_rag.structured_chunker import ChunkerConfig, build_parent_child_chunks

    p28_body = " ".join(
        [f"第28页第{i}条泵轴和轴套拆卸检查步骤，确认已经安全断电并完成保护措施。" for i in range(16)]
        + ["示例甲的校验间隙为 7 mm。"]
    )
    p29_body = " ".join(
        ["示例乙的校验间隙为 17 mm。"]
        + [f"第29页第{i}步重新装填填料函时将填料环和水封环错开九十度压紧。" for i in range(16)]
    )
    _, children = build_parent_child_chunks(
        [
            ParsedBlock(block_id="h", block_type=BlockType.heading, text="5 拆卸与装配", page_number=28),
            ParsedBlock(block_id="b28", block_type=BlockType.paragraph, text=p28_body, page_number=28),
            ParsedBlock(block_id="b29", block_type=BlockType.paragraph, text=p29_body, page_number=29),
        ],
        "2196-ANSI-Manual-Chinese.pdf",
        config=ChunkerConfig(child_target_tokens=260, child_max_tokens=360, child_overlap_tokens=80),
    )
    snapshot = [ChildChunk.from_dict(c.to_dict()).to_dict() for c in children]
    registry = ChunkRegistry.from_records(snapshot, source="frozen snapshot")

    p28_target = next(c for c in children if c.page_start == 28 and "示例甲的校验间隙为 7 mm" in c.content)
    p29_target = next(c for c in children if c.page_start == 29 and "示例乙的校验间隙为 17 mm" in c.content)

    # 甲：正页 p.28 成功，错页 p.29（包括所有 p.29 子块）均不得 success
    st_jia_ok, cit_jia_ok = _validate_claim_against_hydrated_chunk(
        registry, p28_target.chunk_id, "示例甲的校验间隙为 7 mm。"
    )
    assert st_jia_ok == "success"
    assert [c.page_number for c in cit_jia_ok] == [28]
    for wrong_c in (c for c in children if c.page_start == 29):
        st_wrong, _ = _validate_claim_against_hydrated_chunk(
            registry, wrong_c.chunk_id, "示例甲的校验间隙为 7 mm。"
        )
        assert st_wrong == "insufficient_evidence"

    # 乙：正页 p.29 成功，错页 p.28 均不得 success
    st_yi_ok, cit_yi_ok = _validate_claim_against_hydrated_chunk(
        registry, p29_target.chunk_id, "示例乙的校验间隙为 17 mm。"
    )
    assert st_yi_ok == "success"
    assert [c.page_number for c in cit_yi_ok] == [29]
    for wrong_c in (c for c in children if c.page_start == 28):
        st_wrong, _ = _validate_claim_against_hydrated_chunk(
            registry, wrong_c.chunk_id, "示例乙的校验间隙为 17 mm。"
        )
        assert st_wrong == "insufficient_evidence"


def test_codex_counterexample_2_short_cross_page_citation_validation() -> None:
    """Codex 反例 2 全链路验收：短跨页正文拆分为单页子块，甲/乙分别仅可用正页成功且不引用错页。"""
    from industrial_rag.parser_models import BlockType, ChildChunk, ParsedBlock
    from industrial_rag.structured_chunker import ChunkerConfig, build_parent_child_chunks

    parents, children = build_parent_child_chunks(
        [
            ParsedBlock(block_id="b28", block_type=BlockType.paragraph, text="示例甲的校验间隙为 7 mm。", page_number=28),
            ParsedBlock(block_id="b29", block_type=BlockType.paragraph, text="示例乙的校验间隙为 17 mm。", page_number=29),
        ],
        "2196-ANSI-Manual-Chinese.pdf",
        config=ChunkerConfig(child_target_tokens=450, child_max_tokens=700),
    )
    assert len(parents) == 1 and parents[0].page_start == 28 and parents[0].page_end == 29
    assert [(c.page_start, c.page_end) for c in children] == [(28, 28), (29, 29)]

    registry = ChunkRegistry.from_records(
        [ChildChunk.from_dict(c.to_dict()).to_dict() for c in children],
        source="frozen snapshot",
    )
    c28, c29 = children

    st_jia_28, cit_jia_28 = _validate_claim_against_hydrated_chunk(registry, c28.chunk_id, "示例甲的校验间隙为 7 mm。")
    st_jia_29, _ = _validate_claim_against_hydrated_chunk(registry, c29.chunk_id, "示例甲的校验间隙为 7 mm。")
    st_yi_29, cit_yi_29 = _validate_claim_against_hydrated_chunk(registry, c29.chunk_id, "示例乙的校验间隙为 17 mm。")
    st_yi_28, _ = _validate_claim_against_hydrated_chunk(registry, c28.chunk_id, "示例乙的校验间隙为 17 mm。")

    assert st_jia_28 == "success" and [c.page_number for c in cit_jia_28] == [28]
    assert st_jia_29 == "insufficient_evidence"
    assert st_yi_29 == "success" and [c.page_number for c in cit_yi_29] == [29]
    assert st_yi_28 == "insufficient_evidence"


def test_genuine_cross_page_procedure_supported_by_real_per_page_children() -> None:
    """真实跨页规程由跨页 ParentChunk 保留上下文，由各自物理页的 ChildChunk 联合提供准确单页出处。"""
    from industrial_rag.evidence_answer_schema import EvidenceRef
    from industrial_rag.parser_models import BlockType, ChildChunk, ParsedBlock
    from industrial_rag.structured_chunker import build_parent_child_chunks
    from industrial_rag.structured_citation_output import (
        RequirementRegistry,
        SourceRegistry,
        validate_structured_citation_output,
    )

    parents, children = build_parent_child_chunks(
        [
            ParsedBlock(block_id="h", block_type=BlockType.heading, text="5.3 填料装配规程", page_number=28),
            ParsedBlock(block_id="p28", block_type=BlockType.paragraph, text="步骤1：先关闭进口阀并泄压至 0 MPa。", page_number=28),
            ParsedBlock(block_id="p29", block_type=BlockType.paragraph, text="步骤2：再将填料压盖预紧量控制在 1.5 mm。", page_number=29),
        ],
        "2196-ANSI-Manual-Chinese.pdf",
    )
    assert len(parents) == 1
    assert parents[0].page_start == 28 and parents[0].page_end == 29
    assert "0 MPa" in parents[0].content and "1.5 mm" in parents[0].content
    assert [(c.page_start, c.page_end) for c in children] == [(28, 28), (29, 29)]

    registry = ChunkRegistry.from_records(
        [ChildChunk.from_dict(c.to_dict()).to_dict() for c in children],
        source="frozen snapshot",
    )
    hydrated = registry.hydrate_lightrag_evidence(
        {
            "data": {
                "chunks": [
                    {"child_chunk_id": children[0].chunk_id, "content": "untrusted"},
                    {"child_chunk_id": children[1].chunk_id, "content": "untrusted"},
                ]
            }
        }
    )
    citations = collect_citations(hydrated)
    assert [(c.source_file, c.page_number) for c in citations] == [
        ("2196-ANSI-Manual-Chinese.pdf", 28),
        ("2196-ANSI-Manual-Chinese.pdf", 29),
    ]

    refs = tuple(
        EvidenceRef(
            evidence_id=f"E{idx}",
            chunk_id=hit["child_chunk_id"],
            document_id=hit["document_id"],
            document_name=hit["document_name"],
            is_child=True,
            citation_id=hit["file_path"],
            generation_id="gen-proc",
            text=hit["content"],
        )
        for idx, hit in enumerate(hydrated["data"]["chunks"], 1)
    )
    src_reg = SourceRegistry.from_evidence(refs)
    req_reg = RequirementRegistry.from_requirements(("R1",))
    ok_payload = json.dumps(
        {
            "status": "success",
            "answer_points": [
                {"text": "先关闭进口阀并泄压至 0 MPa。", "source_ids": ["S1"]},
                {"text": "再将填料压盖预紧量控制在 1.5 mm。", "source_ids": ["S2"]},
            ],
            "unresolved_requirement_ids": [],
        },
        ensure_ascii=False,
    )
    dec_ok = validate_structured_citation_output(ok_payload, src_reg, req_reg, "gen-proc")
    assert dec_ok.status == "success"
    assert [p.source_ids for p in dec_ok.answer_points] == [("S1",), ("S2",)]

    # 错页单源引用被拒收
    wrong_payload = json.dumps(
        {
            "status": "success",
            "answer_points": [
                {"text": "再将填料压盖预紧量控制在 1.5 mm。", "source_ids": ["S1"]},
            ],
            "unresolved_requirement_ids": [],
        },
        ensure_ascii=False,
    )
    assert validate_structured_citation_output(wrong_payload, src_reg, req_reg, "gen-proc").status == "insufficient_evidence"


@pytest.mark.asyncio
async def test_real_business_entrypoint_parser_to_frozen_snapshot_to_single_page_citation(tmp_path) -> None:
    """真实业务入口验证：MinerU Parser -> build_parent_child_chunks -> freeze_generation_child_chunks -> LightRAGService 单页 Citation。"""
    from io import BytesIO
    from types import SimpleNamespace
    from zipfile import ZipFile

    from industrial_rag.config import Settings
    from industrial_rag.lightrag_service import LightRAGService
    from industrial_rag.services.generation_artifacts import (
        GenerationArtifactResolver,
        freeze_generation_child_chunks,
    )
    from industrial_rag.services.parse_service import (
        _extract_pages_from_mineru_zip,
        _mineru_markdown_to_source_chunks,
    )
    from industrial_rag.structured_chunker import (
        build_parent_child_chunks,
        pymupdf_chunks_to_blocks,
    )

    buf = BytesIO()
    with ZipFile(buf, "w") as zf:
        zf.writestr(
            "demo_content_list.json",
            json.dumps(
                [
                    {"page_idx": 27, "text": "# 5 检修规范\n\n示例甲的校验间隙为 7 mm。"},
                    {"page_idx": 28, "text": "示例乙的校验间隙为 17 mm。"},
                ],
                ensure_ascii=False,
            ),
        )

    pages = _extract_pages_from_mineru_zip(buf.getvalue())
    src_chunks = _mineru_markdown_to_source_chunks(pages, "2196-ANSI-Manual-Chinese.pdf")
    blocks = pymupdf_chunks_to_blocks(src_chunks, "2196-ANSI-Manual-Chinese.pdf")
    parents, children = build_parent_child_chunks(blocks, "2196-ANSI-Manual-Chinese.pdf")

    assert len(parents) == 1 and parents[0].page_start == 28 and parents[0].page_end == 29
    assert [(c.page_start, c.page_end) for c in children] == [(28, 28), (29, 29)]

    doc = SimpleNamespace(
        id=children[0].document_id,
        version=1,
        file_hash="sha256-demo",
        original_file_name="2196-ANSI-Manual-Chinese.pdf",
    )
    gen_ws = tmp_path / "gen-s020-ws"
    manifest = freeze_generation_child_chunks(
        gen_ws,
        generation_id="gen-s020",
        document_children=[(doc, c) for c in children],
        document_parents=[(doc, p) for p in parents],
    )
    registry = GenerationArtifactResolver().resolve_registry(
        gen_ws,
        expected_generation_id="gen-s020",
        expected_child_manifest_hash=manifest.child_manifest_hash,
    )

    c28, c29 = children

    class OfflineBackend:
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
                    "chunks": [
                        {"child_chunk_id": c28.chunk_id, "content": "untrusted"},
                        {"child_chunk_id": c29.chunk_id, "content": "untrusted"},
                    ],
                    "references": [],
                },
            }

        async def generate(self, question: str, context: str, system_prompt: str, **kwargs: object) -> str:
            return (
                '{"status":"success","answer_points":['
                '{"text":"示例甲的校验间隙为 7 mm。","source_ids":["S1"]},'
                '{"text":"示例乙的校验间隙为 17 mm。","source_ids":["S2"]}'
                '],"unresolved_requirement_ids":[]}'
            )

    settings = Settings.from_mapping(
        {
            "DASHSCOPE_API_KEY": "test-only-key",
            "LLM_BASE_URL": "https://dashscope.aliyuncs.com/compatible-mode/v1",
            "LLM_MODEL": "qwen-plus-2025-07-28",
            "LIGHTRAG_WORKING_DIR": str(tmp_path / "storage"),
            "QDRANT_GENERATION": "gen-s020",
            "QA_STRUCTURED_CITATION_OUTPUT_ENABLED": "true",
        }
    )
    service = LightRAGService(settings, backend=OfflineBackend(), chunk_registry=registry)
    await service.initialize()
    res = await service.query("示例甲与示例乙的校验间隙分别是多少？")

    assert res.answer_status == "success"
    assert [(c.source_file, c.page_number, c.chunk_id) for c in res.citations] == [
        ("2196-ANSI-Manual-Chinese.pdf", 28, c28.chunk_id),
        ("2196-ANSI-Manual-Chinese.pdf", 29, c29.chunk_id),
    ]

