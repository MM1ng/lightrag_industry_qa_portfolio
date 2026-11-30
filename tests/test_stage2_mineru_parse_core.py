"""Stage 2 offline tests for MinerU ZIP extraction, table fidelity, and dual-entry consistency."""

from __future__ import annotations

import json
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import httpx
import pymupdf as fitz
import pytest
from industrial_rag.citation_formatter import collect_citations
from industrial_rag.config import Settings
from industrial_rag.db.models import (
    Document,
    DocumentStatus,
    KBStatus,
    KnowledgeBase,
)
from industrial_rag.db.session import get_session_factory, init_db, reset_for_testing
from industrial_rag.mineru_client import MinerUClient, MinerUClientConfig
from industrial_rag.runtime_chunk_hydration import ChunkRegistry
from industrial_rag.services.generation_artifacts import freeze_generation_child_chunks
from industrial_rag.services.incremental_update_service import IncrementalUpdateService
from industrial_rag.services.mineru_parse_core import (
    MinerUArchiveError,
    ParsePolicy,
    extract_mineru_zip,
    get_pdf_physical_page_count,
    parse_mineru_zip_to_chunks,
)
from industrial_rag.services.parse_service import ParseService, load_child_chunks

_REAL_INPUTS = Path(r"C:\Users\mming\Documents\Codex\2026-11-26\pdf-parser-comparison\inputs")
_REAL_MINERU = Path(r"C:\Users\mming\Documents\Codex\2026-11-26\pdf-parser-comparison\mineru")


def _make_zip(entries: dict[str, bytes | str]) -> bytes:
    buf = BytesIO()
    with ZipFile(buf, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _write_simple_pdf(path: Path, pages: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = fitz.open()
    for text in pages:
        page = doc.new_page()
        page.insert_text((72, 72), text)
    doc.save(str(path))
    doc.close()


# ---------------------------------------------------------------------------
# A. ZIP priority, corruption classification, page checks & blank pages
# ---------------------------------------------------------------------------


def test_structured_content_preferred_over_content_list() -> None:
    payload = _make_zip(
        {
            "structured_content.json": json.dumps(
                {"pages": [{"page_idx": 0, "blocks": [{"type": "text", "content": "来自主格式的正文。"}]}]},
                ensure_ascii=False,
            ),
            "abc_content_list.json": json.dumps(
                [{"page_idx": 0, "type": "text", "text": "来自次选格式的正文。"}],
                ensure_ascii=False,
            ),
        }
    )
    extraction = extract_mineru_zip(payload, pdf_page_count=1)
    assert extraction.source_format == "structured_content"
    assert extraction.items[0]["content"] == "来自主格式的正文。"


def test_corrupt_structured_content_raises_without_silent_content_list_fallback() -> None:
    payload = _make_zip(
        {
            "structured_content.json": "{not valid json",
            "abc_content_list.json": json.dumps(
                [{"page_idx": 0, "type": "text", "text": "不应静默读到此文本"}],
                ensure_ascii=False,
            ),
        }
    )
    with pytest.raises(MinerUArchiveError) as caught:
        extract_mineru_zip(payload, pdf_page_count=1)
    assert caught.value.error_code == "MINERU_STRUCTURED_CONTENT_CORRUPT"


def test_content_list_used_only_when_structured_content_absent() -> None:
    payload = _make_zip(
        {
            "doc_content_list.json": json.dumps(
                [{"page_idx": 0, "type": "text", "text": "仅次选格式。"}],
                ensure_ascii=False,
            )
        }
    )
    extraction = extract_mineru_zip(payload, pdf_page_count=1)
    assert extraction.source_format == "content_list"


def test_duplicate_members_and_unsafe_paths_and_page_bounds_rejected() -> None:
    dup_payload = _make_zip(
        {
            "a/structured_content.json": json.dumps({"pages": [{"page_idx": 0, "blocks": []}]}),
            "b/structured_content.json": json.dumps({"pages": [{"page_idx": 0, "blocks": []}]}),
        }
    )
    with pytest.raises(MinerUArchiveError) as dup_err:
        extract_mineru_zip(dup_payload, pdf_page_count=1)
    assert dup_err.value.error_code == "MINERU_ARCHIVE_DUPLICATE_MEMBER"

    slip_payload = _make_zip({"../escape.json": "{}"})
    with pytest.raises(MinerUArchiveError) as slip_err:
        extract_mineru_zip(slip_payload, pdf_page_count=1)
    assert slip_err.value.error_code == "MINERU_ARCHIVE_UNSAFE"

    oob_payload = _make_zip(
        {
            "structured_content.json": json.dumps(
                {"pages": [{"page_idx": 2, "blocks": [{"type": "text", "content": "越界页"}]}]}
            )
        }
    )
    with pytest.raises(MinerUArchiveError) as oob_err:
        extract_mineru_zip(oob_payload, pdf_page_count=2)
    assert oob_err.value.error_code == "MINERU_INVALID_PAGE_INDEX"


def test_blank_pages_recorded_without_error_but_all_empty_fails() -> None:
    with_blank = _make_zip(
        {
            "structured_content.json": json.dumps(
                {
                    "pages": [
                        {"page_idx": 0, "blocks": [{"type": "header", "content": "页眉噪声"}]},
                        {"page_idx": 1, "blocks": [{"type": "text", "content": "第2页有效内容。"}]},
                    ]
                },
                ensure_ascii=False,
            )
        }
    )
    _p, children, _ext, policy = parse_mineru_zip_to_chunks(
        with_blank, source_file="blank.pdf", pdf_page_count=2
    )
    assert policy.blank_pages == [1]
    assert [(c.page_start, c.page_end) for c in children] == [(2, 2)]

    all_empty = _make_zip(
        {
            "structured_content.json": json.dumps(
                {"pages": [{"page_idx": 0, "blocks": [{"type": "header", "content": "仅页眉"}]}]},
                ensure_ascii=False,
            )
        }
    )
    with pytest.raises(MinerUArchiveError) as empty_err:
        parse_mineru_zip_to_chunks(all_empty, source_file="empty.pdf", pdf_page_count=1)
    assert empty_err.value.error_code == "MINERU_EMPTY_EXTRACTION"


# ---------------------------------------------------------------------------
# B. Long table splitting & P-01 / D017 / S020 real archive acceptance
# ---------------------------------------------------------------------------


def test_long_html_table_repeats_headers_and_preserves_decimals() -> None:
    rows_html = "".join(
        f"<tr><td>最高 {150 + i * 5}° F</td><td>.060 (1.52)</td><td>{1.875 + i * 0.001:.3f}</td></tr>"
        for i in range(45)
    )
    html = (
        "<table><tbody>"
        "<tr><td colspan='3'>叶轮间隙</td></tr>"
        "<tr><td>泵送温度</td><td>CVO*</td><td>尺寸(in)</td></tr>"
        f"{rows_html}"
        "</tbody></table>"
    )
    payload = _make_zip(
        {
            "structured_content.json": json.dumps(
                {
                    "pages": [
                        {
                            "page_idx": 0,
                            "blocks": [
                                {"type": "text", "content": "警告：切勿在未断电时拆卸。"},
                                {
                                    "type": "table",
                                    "content": html,
                                    "captions": [{"bbox": [0.1, 0.1, 0.2, 0.2], "content": "表 6"}],
                                },
                            ],
                        }
                    ]
                },
                ensure_ascii=False,
            )
        }
    )
    _parents, children, _ext, _pol = parse_mineru_zip_to_chunks(
        payload, source_file="table.pdf", pdf_page_count=1
    )
    tbl_chunks = [c for c in children if c.metadata.get("block_type") == "table"]
    assert len(tbl_chunks) >= 2
    header_id = tbl_chunks[0].chunk_id
    for tc in tbl_chunks:
        assert tc.content_type.value == "parameter_table"
        assert tc.parser == "mineru_online"
        assert "表格标题：表 6 - 叶轮间隙" in tc.content
        assert "列：泵送温度 | CVO* | 尺寸(in)" in tc.content
        assert ". 060" not in tc.content
        assert "1. 52" not in tc.content
        assert "{'bbox'" not in tc.content
        assert tc.metadata["table_header_chunk_id"] == header_id


@pytest.mark.skipif(
    not (_REAL_INPUTS / "2196-ANSI-Manual-Chinese.pdf").is_file()
    or not (_REAL_MINERU / "2196-ANSI-Manual-Chinese.zip").is_file()
    or not (_REAL_INPUTS / "t1739cn.pdf").is_file()
    or not (_REAL_MINERU / "t1739cn.zip").is_file(),
    reason="local real PDF/MinerU archives absent",
)
def test_real_archives_p01_d017_s020_fidelity_and_dual_entry_parity(tmp_path: Path, monkeypatch) -> None:
    pdf_2196 = _REAL_INPUTS / "2196-ANSI-Manual-Chinese.pdf"
    zip_2196 = (_REAL_MINERU / "2196-ANSI-Manual-Chinese.zip").read_bytes()
    pdf_d = _REAL_INPUTS / "t1739cn.pdf"
    zip_d = (_REAL_MINERU / "t1739cn.zip").read_bytes()

    pages_2196 = get_pdf_physical_page_count(pdf_2196)
    pages_d = get_pdf_physical_page_count(pdf_d)
    assert pages_2196 == 55 and pages_d == 62

    # 1. P-01 (2196 p.19) & S020 (2196 p.29)
    _p2196, c2196, ext_2196, _pol_2196 = parse_mineru_zip_to_chunks(
        zip_2196, source_file="2196-ANSI-Manual-Chinese.pdf", pdf_page_count=pages_2196
    )
    assert ext_2196.source_format == "structured_content"
    assert all(c.parser == "mineru_online" for c in c2196)
    assert all(c.page_start == c.page_end and c.page_start is not None for c in c2196)

    p01_chunks = [c for c in c2196 if c.page_start == 19 and c.content_type.value == "parameter_table"]
    assert p01_chunks
    for tc in p01_chunks:
        assert "CVO*" in tc.content
        assert ".060 (1.52)" in tc.content
        assert ". 060" not in tc.content
        assert "<table" not in tc.content.casefold()
        assert "{'bbox'" not in tc.content
        assert "SUMMIT PUMP" not in tc.content

    snap_dir_2196 = tmp_path / "snap2196"
    doc_dummy = type("D", (), {"id": "doc-2196", "version": 1, "file_hash": "h2196", "original_file_name": "2196-ANSI-Manual-Chinese.pdf"})()
    manifest_2196 = freeze_generation_child_chunks(
        snap_dir_2196,
        generation_id="g-p01",
        document_children=[(doc_dummy, c) for c in c2196],
    )
    reg_2196 = ChunkRegistry.from_records(
        [c.to_dict() for c in c2196],
        source=str(snap_dir_2196),
    )
    assert manifest_2196.count == len(c2196)
    hydrated_p01 = reg_2196.hydrate_lightrag_evidence(
        {"data": {"chunks": [{"child_chunk_id": p01_chunks[0].chunk_id}], "references": []}}
    )
    p01_cites = collect_citations(hydrated_p01)
    assert [(c.source_file, c.page_number) for c in p01_cites] == [("2196-ANSI-Manual-Chinese.pdf", 19)]

    # Stage 1 unitless prompt check on hydrated P-01 evidence: verbatim passes, invented units fail.
    from industrial_rag.citation_formatter import Citation, encode_source_ref
    from industrial_rag.evidence_answer_schema import EvidenceRef
    from industrial_rag.structured_citation_output import (
        RequirementRegistry,
        SourceRegistry,
    )
    from industrial_rag.structured_citation_output import (
        validate_structured_citation_output as validate_p01_structured,
    )

    src_reg = SourceRegistry.from_evidence(
        (
            EvidenceRef(
                evidence_id="E1",
                chunk_id=p01_chunks[0].chunk_id,
                generation_id="g-p01",
                document_name="2196-ANSI-Manual-Chinese.pdf",
                citation_id=encode_source_ref(
                    Citation("2196-ANSI-Manual-Chinese.pdf", 19, p01_chunks[0].chunk_id)
                ),
                context_role="primary",
                text=hydrated_p01["data"]["chunks"][0]["content"],
                is_child=True,
            ),
        )
    )
    req_reg = RequirementRegistry.from_requirements(("P-01",))
    v_ok = validate_p01_structured(
        json.dumps(
            {
                "status": "success",
                "answer_points": [
                    {
                        "text": "对于 CVO* 型号，最高 175° F (80° C) 和最高 200° F (93° C) 下的叶轮间隙为 .060 (1.52)。",
                        "source_ids": ["S1"],
                    }
                ],
                "unresolved_requirement_ids": [],
            },
            ensure_ascii=False,
        ),
        src_reg,
        req_reg,
        "g-p01",
    )
    assert v_ok.status == "success"
    v_bad = validate_p01_structured(
        json.dumps(
            {
                "status": "success",
                "answer_points": [
                    {
                        "text": "对于 CVO* 型号，叶轮间隙为 .060 英寸 (1.52 mm)。",
                        "source_ids": ["S1"],
                    }
                ],
            },
            ensure_ascii=False,
        ),
        src_reg,
        req_reg,
        "g-p01",
    )
    assert v_bad.status == "insufficient_evidence"

    # S020 p.29 single-page anchoring
    p29_chunks = [c for c in c2196 if c.page_start == 29 and "填料环" in c.content]
    assert p29_chunks and all(c.page_end == 29 for c in p29_chunks)
    assert any("水封环" in c.content for c in p29_chunks)

    # 2. D017 (t1739cn p.27)
    _pd, cd, _ext_d, _pol_d = parse_mineru_zip_to_chunks(
        zip_d, source_file="t1739cn.pdf", pdf_page_count=pages_d
    )
    p27_chunks = [c for c in cd if c.page_start == 27 and c.content_type.value == "parameter_table"]
    assert len(p27_chunks) == 1
    d017 = p27_chunks[0]
    assert d017.parser == "mineru_online"
    assert "D (mm)" in d017.content and "S (mm)" in d017.content
    assert "360-410 | 5" in d017.content
    assert d017.metadata["table_columns"] == ["联轴器外圆直径 D (mm)", "联轴器之间的间隙 S (mm)"]

    # 3. Dual-entry parity: ParseService vs UpdateJob on isolated KB with MockTransport
    async def _dual_entry() -> None:
        monkeypatch.setenv("KB_DATA_ROOT", str(tmp_path / "kb_root"))
        db_path = tmp_path / "dual.db"
        monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_path.as_posix()}")
        reset_for_testing()
        await init_db()
        factory = get_session_factory()

        def make_mock_client(cfg: MinerUClientConfig) -> MinerUClient:
            def handler(request: httpx.Request) -> httpx.Response:
                if request.url.path == "/api/v4/file-urls/batch":
                    return httpx.Response(
                        200,
                        json={"data": {"batch_id": "b1", "file_urls": ["https://upload.test/doc.pdf"]}},
                    )
                if request.method == "PUT":
                    return httpx.Response(200)
                if "/api/v4/extract-results/batch/" in request.url.path:
                    return httpx.Response(
                        200,
                        json={
                            "data": {
                                "extract_result": [
                                    {"state": "done", "full_zip_url": "https://cdn.test/2196.zip"}
                                ]
                            }
                        },
                    )
                return httpx.Response(200, content=zip_2196)

            transport = httpx.MockTransport(handler)
            return MinerUClient(cfg, transport=transport, cdn_transport=transport)

        async with factory() as session:
            kb_norm = KnowledgeBase(
                id="a" * 32,
                name="normal-isolated",
                status=KBStatus.ready,
                workspace_path=str(tmp_path / "ws_norm"),
                upload_path=str(tmp_path / "up_norm"),
                parsed_path=str(tmp_path / "p_norm"),
                parser_name="mineru_online",
            )
            session.add(kb_norm)
            pdf_copy = tmp_path / "2196-ANSI-Manual-Chinese.pdf"
            pdf_copy.write_bytes(pdf_2196.read_bytes())
            import hashlib

            fhash = hashlib.sha256(pdf_copy.read_bytes()).hexdigest()
            doc_norm = Document(
                id="d" * 32,
                knowledge_base_id=kb_norm.id,
                original_file_name="2196-ANSI-Manual-Chinese.pdf",
                stored_file_name="2196-ANSI-Manual-Chinese.pdf",
                file_path=str(pdf_copy),
                file_hash=fhash,
                file_size=pdf_copy.stat().st_size,
                status=DocumentStatus.uploaded,
                parser_name="mineru_online",
            )
            session.add(doc_norm)
            await session.commit()

            settings = Settings(
                api_key="test-key",
                working_dir=tmp_path / "wd",
                mineru_enabled=True,
                mineru_api_key="muc-test-secret",
            )
            parsed_base = tmp_path / "kb_root" / kb_norm.id / "parsed" / "documents" / doc_norm.id
            manifest = await ParseService(session).parse_document(
                kb_norm.id,
                doc_norm.id,
                "task-norm",
                parsed_base=parsed_base,
                settings=settings,
                parse_policy=ParsePolicy(parser_pipeline="mineru_structured_v1", strict_parser_policy="allow_fallback"),
                mineru_client_factory=make_mock_client,
            )
            await session.commit()
            assert manifest["parser_used"] == "mineru_online"
            norm_children = load_child_chunks(parsed_base)
            assert [c.chunk_id for c in norm_children] == [c.chunk_id for c in c2196]

            # UpdateJob path
            kb_job = KnowledgeBase(
                id="b" * 32,
                name="job-isolated",
                status=KBStatus.ready,
                workspace_path=str(tmp_path / "ws_job"),
                upload_path=str(tmp_path / "up_job"),
                parsed_path=str(tmp_path / "p_job"),
                vector_backend="qdrant",
            )
            session.add(kb_job)
            await session.commit()

            qdrant_store: dict[str, dict[str, object]] = {}

            class FakeQdrant:
                async def collection_exists(self, name):
                    return name in qdrant_store

                async def create_collection(self, collection_name, **_kw):
                    qdrant_store.setdefault(collection_name, {})

                async def create_payload_index(self, **_kw):
                    pass

                async def count(self, collection_name, **_kw):
                    return type("R", (), {"count": len(qdrant_store.get(collection_name, {}))})()

                async def scroll(self, collection_name, **_kw):
                    return list(qdrant_store.get(collection_name, {}).values()), None

                async def upsert(self, collection_name, points, **_kw):
                    bucket = qdrant_store.setdefault(collection_name, {})
                    for pt in points:
                        bucket[str(pt.id)] = pt

                async def close(self):
                    pass

            class FakeLR:
                def __init__(self, st):
                    self.st = st
                    self._backend = self

                async def initialize(self):
                    pass

                async def close(self):
                    pass

                async def ainsert(self, *, input, ids, file_paths, split_by_character, **_kw):
                    from industrial_rag.vector_collections import CollectionNameResolver
                    from qdrant_client import models

                    root = Path(self.st.working_dir) / (self.st.vector_workspace or "")
                    root.mkdir(parents=True, exist_ok=True)
                    names = CollectionNameResolver(self.st.qdrant_collection_prefix).names_for(
                        kb_id=self.st.qdrant_kb_id or kb_job.id,
                        generation=self.st.qdrant_generation or "g",
                    )
                    for col in (names["chunks"], names["entities"], names["relationships"]):
                        qdrant_store.setdefault(col, {})
                    doc_token = ids[0]
                    parts = [p.strip() for p in input[0].split(split_by_character) if p.strip()]
                    chunk_ids: list[str] = []
                    for idx, part in enumerate(parts):
                        cid = f"{doc_token}-chunk-{idx:03d}"
                        chunk_ids.append(cid)
                        pid = hashlib.sha256(cid.encode()).hexdigest()[:32]
                        qdrant_store[names["chunks"]][pid] = models.PointStruct(
                            id=pid,
                            vector=[0.1] * 4,
                            payload={
                                "id": cid,
                                "kb_id": self.st.qdrant_kb_id,
                                "generation": self.st.qdrant_generation,
                                "content": part,
                                "document_id": doc_token,
                            },
                        )
                    ent_a = f"{doc_token}-ent-a"
                    ent_b = f"{doc_token}-ent-b"
                    for ename in (ent_a, ent_b):
                        qdrant_store[names["entities"]][ename] = models.PointStruct(
                            id=hashlib.sha256(ename.encode()).hexdigest()[:32],
                            vector=[0.2] * 4,
                            payload={
                                "id": ename,
                                "kb_id": self.st.qdrant_kb_id,
                                "generation": self.st.qdrant_generation,
                                "entity_name": ename,
                                "content": f"{ename}\n2196",
                                "source_id": chunk_ids[0],
                                "file_path": "2196-ANSI-Manual-Chinese.pdf",
                            },
                        )
                    rel_id = f"{doc_token}-rel"
                    qdrant_store[names["relationships"]][rel_id] = models.PointStruct(
                        id=hashlib.sha256(rel_id.encode()).hexdigest()[:32],
                        vector=[0.3] * 4,
                        payload={
                            "id": rel_id,
                            "kb_id": self.st.qdrant_kb_id,
                            "generation": self.st.qdrant_generation,
                            "src_id": ent_a,
                            "tgt_id": ent_b,
                            "content": "relates_to\t2196",
                            "source_id": chunk_ids[0],
                            "file_path": "2196-ANSI-Manual-Chinese.pdf",
                        },
                    )
                    status_file = root / "kv_store_doc_status.json"
                    statuses = json.loads(status_file.read_text(encoding="utf-8")) if status_file.is_file() else {}
                    statuses[doc_token] = {
                        "status": "processed",
                        "chunks_count": len(parts),
                        "chunks_list": chunk_ids,
                    }
                    status_file.write_text(json.dumps(statuses), encoding="utf-8")

            svc = IncrementalUpdateService(
                session,
                settings=Settings(
                    api_key="k",
                    working_dir=tmp_path / "wd2",
                    vector_backend="qdrant",
                    qdrant_url="http://qdrant.invalid",
                    mineru_enabled=True,
                    mineru_api_key="muc-test-secret",
                ),
                qdrant_client_factory=FakeQdrant,
                lightrag_service_factory=FakeLR,
                mineru_client_factory=make_mock_client,
            )
            res = await svc.add_document(
                kb_job.id,
                original_file_name="2196-ANSI-Manual-Chinese.pdf",
                content=pdf_2196.read_bytes(),
                candidate_config={
                    "parse": {
                        "parser_pipeline": "mineru_structured_v1",
                        "strict_parser_policy": "mineru_only",
                        "strict_parser_scope": "all_documents",
                    }
                },
            )
            from industrial_rag.storage_layout import resolve_generation_workspace

            gen = await svc._generation_repo.get(res["candidate_generation_id"])
            ws = resolve_generation_workspace(gen.workspace_path, kb_id=kb_job.id, generation=gen.generation)
            from industrial_rag.services.generation_artifacts import load_generation_child_chunks

            job_children = load_generation_child_chunks(
                ws, expected_generation_id=gen.generation, expected_child_manifest_hash=gen.child_chunks_manifest_hash
            )
            assert {
                c.chunk_id: (c.page_start, c.page_end, c.content, c.parser)
                for c in job_children
            } == {
                c.chunk_id: (c.page_start, c.page_end, c.content, c.parser)
                for c in norm_children
            }
            assert all(c.parser == "mineru_online" for c in job_children)

        reset_for_testing()

    import asyncio

    asyncio.run(_dual_entry())
