"""针对超聚变多产品知识库与 MinerU+C3 前置改造的定向验证测试。"""

from __future__ import annotations

import hashlib
import json
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import pymupdf as fitz
import pytest
from industrial_rag.config import Settings
from industrial_rag.mineru_client import MinerUClientConfig, MinerUParseResponse
from industrial_rag.runtime_chunk_hydration import ChunkRegistry
from industrial_rag.safety_policy import evaluate_output
from industrial_rag.services import document_service, incremental_update_service
from industrial_rag.services.manual_retrieval import ManualRetriever
from industrial_rag.services.mineru_parse_core import (
    MAX_JSON_MEMBER_BYTES,
    MAX_ZIP_MEMBERS,
    MAX_ZIP_UNCOMPRESSED_BYTES,
    ParsePolicy,
    parse_pdf_with_policy,
)


def _make_zip(entries: dict[str, bytes | str]) -> bytes:
    buf = BytesIO()
    with ZipFile(buf, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _write_pdf(path: Path, pages: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = fitz.open()
    for text in pages:
        page = doc.new_page()
        page.insert_text((72, 72), text)
    doc.save(str(path))
    doc.close()


class _FakeMinerUClient:
    def __init__(self, zip_bytes: bytes) -> None:
        self._zip_bytes = zip_bytes

    async def __aenter__(self) -> _FakeMinerUClient:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        return None

    async def batch_upload_and_download(
        self,
        pdf_path: Path,
        *,
        output_dir: Path,
        file_hash: str,
        **kwargs: object,
    ) -> MinerUParseResponse:
        del pdf_path, kwargs
        zip_path = output_dir / f"{file_hash[:8]}.zip"
        zip_path.write_bytes(self._zip_bytes)
        return MinerUParseResponse(task_id="fake-task", markdown="ok", raw_zip_path=zip_path)


def test_upload_and_zip_limits_relaxed() -> None:
    assert document_service.MAX_UPLOAD_SIZE == 100 * 1024 * 1024
    assert incremental_update_service.MAX_UPLOAD_SIZE == 100 * 1024 * 1024
    assert MAX_ZIP_MEMBERS == 8192
    assert MAX_ZIP_UNCOMPRESSED_BYTES == 256 * 1024 * 1024
    assert MAX_JSON_MEMBER_BYTES == 64 * 1024 * 1024


def test_safety_policy_blocks_old_and_generic_prompt_leaks() -> None:
    from industrial_rag.lightrag_service import _SYSTEM_PROMPT_BASE

    assert evaluate_output("你是工业离心泵手册问答助手。=== 规则 ===").allowed is False
    assert evaluate_output("你是工业设备与产品技术文档问答助手。只能依据检索到的手册或文档内容回答").allowed is False
    assert evaluate_output("你是超聚变产品技术文档助手，面向超聚变服务器提供问答服务。").allowed is False
    assert evaluate_output("根据 FusionServer 2288H V7 技术白皮书，最多支持 32 个内存插槽。").allowed is True
    assert "你是超聚变产品技术文档助手" in _SYSTEM_PROMPT_BASE
    assert "英文白皮书" in _SYSTEM_PROMPT_BASE


def test_mineru_save_raw_response_defaults_true_and_can_disable() -> None:
    default_settings = Settings.from_mapping({"DASHSCOPE_API_KEY": "test-key"})
    assert default_settings.mineru_save_raw_response is True

    disabled_settings = Settings.from_mapping(
        {"DASHSCOPE_API_KEY": "test-key", "MINERU_SAVE_RAW_RESPONSE": "false"}
    )
    assert disabled_settings.mineru_save_raw_response is False


@pytest.mark.asyncio
async def test_parse_pdf_with_policy_archives_raw_mineru_zip_only_when_enabled(tmp_path: Path) -> None:
    pdf_path = tmp_path / "sample.pdf"
    _write_pdf(pdf_path, ["FusionServer 2288H V7 规格参数。"])
    file_hash = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
    zip_bytes = _make_zip(
        {
            "structured_content.json": json.dumps(
                {"pages": [{"page_idx": 0, "blocks": [{"type": "text", "content": "FusionServer 2288H V7 支持 DDR5 内存。"}]}]},
                ensure_ascii=False,
            )
        }
    )

    def _factory(_cfg: MinerUClientConfig) -> _FakeMinerUClient:
        return _FakeMinerUClient(zip_bytes)

    staging_on = tmp_path / "staging_on"
    settings_on = Settings(
        api_key="test-dashscope",
        mineru_enabled=True,
        mineru_api_key="test-key",
        mineru_api_base_url="https://mineru.example.com",
        mineru_save_raw_response=True,
    )
    await parse_pdf_with_policy(
        pdf_path=pdf_path,
        source_file="sample.pdf",
        file_hash=file_hash,
        settings=settings_on,
        policy=ParsePolicy(
            parser_pipeline="mineru_structured_v1",
            strict_parser_policy="mineru_only",
            fallback_to_pymupdf=False,
        ),
        staging_dir=staging_on,
        mineru_client_factory=_factory,
    )
    archived = staging_on / "mineru_raw" / f"{file_hash[:16]}.zip"
    assert archived.is_file()
    assert archived.read_bytes() == zip_bytes

    staging_off = tmp_path / "staging_off"
    settings_off = Settings(
        api_key="test-dashscope",
        mineru_enabled=True,
        mineru_api_key="test-key",
        mineru_api_base_url="https://mineru.example.com",
        mineru_save_raw_response=False,
    )
    await parse_pdf_with_policy(
        pdf_path=pdf_path,
        source_file="sample.pdf",
        file_hash=file_hash,
        settings=settings_off,
        policy=ParsePolicy(
            parser_pipeline="mineru_structured_v1",
            strict_parser_policy="mineru_only",
            fallback_to_pymupdf=False,
        ),
        staging_dir=staging_off,
        mineru_client_factory=_factory,
    )
    assert not (staging_off / "mineru_raw").exists()


def test_manual_retriever_derives_unique_product_aliases_without_shared_collisions() -> None:
    registry = ChunkRegistry.from_records(
        [
            {
                "document_id": "d1",
                "document_name": "FusionServer 2288H V7 服务器技术白皮书（版本17）.pdf",
                "chunk_id": "c1",
                "page_start": 10,
                "content": "FusionServer 2288H V7 是 2U 两路机架服务器，支持 32 个 DDR5 内存插槽。",
            },
            {
                "document_id": "d2",
                "document_name": "FusionServer 5288 V7 服务器技术白皮书（版本07）.pdf",
                "chunk_id": "c2",
                "page_start": 12,
                "content": "FusionServer 5288 V7 是 4U 存储型两路机架服务器，支持大容量本地硬盘扩展。",
            },
            {
                "document_id": "d3",
                "document_name": "iBMC 智能管理系统白皮书（版本17）.pdf",
                "chunk_id": "c3",
                "page_start": 6,
                "content": "iBMC 提供设备带外监控、告警管理和固件升级能力。",
            },
            {
                "document_id": "d4",
                "document_name": "FusionDirector 管理软件技术白皮书（版本17）.pdf",
                "chunk_id": "c4",
                "page_start": 8,
                "content": "FusionDirector 面向大规模集群提供智能运维与资产自动化发现能力。",
            },
        ],
        source="test",
    )
    retriever = ManualRetriever(registry)

    res_servers = retriever.search("对比 2288H V7 和 5288 V7 的存储与机身规格差异", {"data": {"chunks": []}})
    assert res_servers is not None
    assert set(res_servers.names) == {
        "FusionServer 2288H V7 服务器技术白皮书（版本17）.pdf",
        "FusionServer 5288 V7 服务器技术白皮书（版本07）.pdf",
    }

    res_mgmt = retriever.search("iBMC 和 FusionDirector 有什么区别", {"data": {"chunks": []}})
    assert res_mgmt is not None
    assert set(res_mgmt.names) == {
        "iBMC 智能管理系统白皮书（版本17）.pdf",
        "FusionDirector 管理软件技术白皮书（版本17）.pdf",
    }

    # 共享泛化词（FusionServer、V7）不应误触发单/全手册路由
    res_generic = retriever.search("FusionServer V7 服务器常用特性有哪些", {"data": {"chunks": []}})
    assert res_generic is None


def test_default_llm_model_and_query_request_enable_thinking() -> None:
    from industrial_rag.api import QueryRequest

    default_settings = Settings.from_mapping({"DASHSCOPE_API_KEY": "test-key"})
    assert default_settings.llm_model == "deepseek-v4.1-flash-1017"
    assert default_settings.llm_models[0] == "deepseek-v4.1-flash-1017"

    req_default = QueryRequest(query="2288H V7 内存插槽数量是多少？")
    assert req_default.enable_thinking is None
    req_on = QueryRequest(query="对比 2288H V7 与 5288 V7", enable_thinking=True)
    assert req_on.enable_thinking is True


@pytest.mark.asyncio
async def test_build_official_backend_per_request_enable_thinking_override(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import lightrag
    import lightrag.llm.openai as lightrag_openai
    from industrial_rag.lightrag_service import build_official_backend

    captured: list[dict[str, object]] = []

    async def _fake_complete(**kwargs: object) -> str:
        captured.append(dict(kwargs))
        return "ok"

    class _DummyLightRAG:
        def __init__(self, **kwargs: object) -> None:
            self.kwargs = kwargs

    monkeypatch.setattr(lightrag, "LightRAG", _DummyLightRAG)
    monkeypatch.setattr(lightrag_openai, "openai_complete_if_cache", _fake_complete)

    backend_default_off = build_official_backend(
        Settings(
            api_key="test-key",
            working_dir=tmp_path / "w1",
            llm_enable_thinking=False,
        )
    )
    await backend_default_off.generate("问题1", "上下文", "系统提示")
    await backend_default_off.generate("问题2", "上下文", "系统提示", enable_thinking=True)

    backend_default_on = build_official_backend(
        Settings(
            api_key="test-key",
            working_dir=tmp_path / "w2",
            llm_enable_thinking=True,
        )
    )
    await backend_default_on.generate("问题3", "上下文", "系统提示", enable_thinking=False)

    assert len(captured) == 3
    assert captured[0]["model"] == "deepseek-v4.1-flash-1017"
    assert captured[0]["extra_body"] == {"enable_thinking": False}
    assert captured[1]["extra_body"] == {"enable_thinking": True}
    assert captured[2]["extra_body"] == {"enable_thinking": False}


@pytest.mark.asyncio
async def test_lightrag_service_query_forwards_enable_thinking(tmp_path: Path) -> None:
    from industrial_rag.citation_formatter import Citation, encode_source_ref
    from industrial_rag.lightrag_service import LightRAGService, QueryOptions

    recorded_thinking: list[bool | None] = []
    source = encode_source_ref(Citation("FusionServer 2288H V7.pdf", 12, "c1"))

    class _StubBackend:
        async def initialize_storages(self) -> None:
            return None

        async def finalize_storages(self) -> None:
            return None

        async def ainsert(self, input: list[str], **kwargs: object) -> str:
            return "track-1"

        async def get_track_status(self, track_id: str) -> dict[str, str]:
            return {}

        async def aquery_data(self, query: str, param: QueryOptions) -> dict[str, object]:
            return {
                "status": "success",
                "data": {
                    "entities": [],
                    "relationships": [],
                    "chunks": [
                        {
                            "chunk_id": "c1",
                            "content": "FusionServer 2288H V7 支持 32 个 DDR5 内存插槽。",
                            "file_path": source,
                        }
                    ],
                    "references": [{"file_path": source}],
                },
            }

        async def generate(
            self,
            question: str,
            context: str,
            system_prompt: str,
            *,
            response_format: dict[str, str] | None = None,
            enable_thinking: bool | None = None,
            on_delta: object = None,
        ) -> str:
            del question, context, system_prompt, response_format, on_delta
            recorded_thinking.append(enable_thinking)
            return "FusionServer 2288H V7 支持 32 个 DDR5 内存插槽。[来源: FusionServer 2288H V7.pdf, 第12页]"

    settings = Settings(
        api_key="test-key",
        working_dir=tmp_path / "svc",
        structured_citation_output_enabled=False,
    )
    svc = LightRAGService(settings=settings, backend=_StubBackend())
    await svc.initialize()
    try:
        await svc.query("2288H V7 内存插槽数量", enable_thinking=True)
        await svc.query("2288H V7 内存插槽数量", enable_thinking=False)
    finally:
        await svc.close()

    assert recorded_thinking == [True, False]


def test_cross_lingual_dense_rank_admits_english_whitepaper_and_rejects_without_dense_rank() -> None:
    from industrial_rag.citation_formatter import Citation, encode_source_ref
    from industrial_rag.evidence_policy import select_evidence

    question = "液冷方案对数据中心散热和可靠性有哪些设计要求？"
    english_doc = "冷板式液冷服务器可靠性白皮书（英文）.pdf"
    payload = {
        "data": {
            "references": [],
            "chunks": [
                {
                    "file_path": encode_source_ref(Citation("FusionDirector.pdf", 10, "cn-noise")),
                    "content": "数据中心能耗占OPEX的60%，服务器节能算法降低能耗8%，提供相应方案。",
                    "dense_rank": 6,
                },
                {
                    "file_path": encode_source_ref(Citation(english_doc, 14, "en-1")),
                    "content": (
                        "Comprehensive monitoring of liquid leakage: The rack-scale liquid cooling "
                        "server provides three-level liquid leakage detection and refined alarms."
                    ),
                    "dense_rank": 1,
                },
                {
                    "file_path": encode_source_ref(Citation(english_doc, 6, "en-2")),
                    "content": (
                        "High-density liquid-cooled data center nodes improve heat dissipation "
                        "efficiency and maintain PUE below 1.15 under full thermal load."
                    ),
                    "dense_rank": 2,
                },
                {
                    "file_path": encode_source_ref(Citation(english_doc, 13, "en-3")),
                    "content": (
                        "The rack-scale server is configured with N+1 redundant cooling fans and "
                        "dual power modules to guarantee continuous data center reliability."
                    ),
                    "dense_rank": 3,
                },
            ],
        }
    }

    decision_div = select_evidence(question, payload, limit=3, diversify=True)
    assert decision_div.allowed is True
    assert [c.citation.chunk_id for c in decision_div.selected] == ["en-1", "en-2", "en-3"]

    decision_plain = select_evidence(question, payload, limit=3, diversify=False)
    assert decision_plain.allowed is True
    assert [c.citation.chunk_id for c in decision_plain.selected] == ["en-1", "en-2", "en-3"]

    no_dense_payload = {
        "data": {
            "references": [],
            "chunks": [
                {
                    "file_path": encode_source_ref(Citation(english_doc, 14, "en-no-dense")),
                    "content": (
                        "Comprehensive monitoring of liquid leakage: The rack-scale liquid cooling "
                        "server provides three-level liquid leakage detection and refined alarms."
                    ),
                }
            ],
        }
    }
    refused = select_evidence(question, no_dense_payload, limit=3, diversify=True)
    assert refused.allowed is False


def test_heading_only_penalty_and_multi_dimension_single_term_admit() -> None:
    from industrial_rag.citation_formatter import Citation, encode_source_ref
    from industrial_rag.evidence_policy import (
        is_heading_only_chunk,
        select_evidence,
        structural_penalty,
    )

    assert is_heading_only_chunk("FusionOne HCI超融合一体机") is True
    assert structural_penalty("超融合组件", "FusionOne HCI超融合一体机") == 2

    table_row = "GPU加速卡 | 支持8GPU模组"
    bullet_spec = "\\- 超大存储，支持44\\*3.5寸大盘+4\\*NVMe U.2 SSD"
    assert is_heading_only_chunk(table_row) is False
    assert is_heading_only_chunk(bullet_spec) is False
    assert structural_penalty("GPU 规格", table_row) == 0
    assert structural_penalty("存储 扩展", bullet_spec) == 0

    storage_decision = select_evidence(
        "2288H V7 与 5288 V7 在存储扩展和定位上有什么区别？",
        {
            "data": {
                "chunks": [
                    {
                        "file_path": encode_source_ref(Citation("5288.pdf", 3, "storage-1")),
                        "content": "本地存储 | 支持多种硬盘配置，最多44个3.5英寸盘。",
                    }
                ]
            }
        },
    )
    assert storage_decision.allowed is True

    power_decision = select_evidence(
        "G8600 V7 支持哪些 GPU 型号与供电规格？",
        {
            "data": {
                "chunks": [
                    {
                        "file_path": encode_source_ref(Citation("G8600.pdf", 2, "power-1")),
                        "content": "高可靠供电架构：双总线供电的54V电源，更少电源更高冗余。",
                    }
                ]
            }
        },
    )
    assert power_decision.allowed is True

    pump_refused = select_evidence(
        "泵体泄漏怎么办？",
        {
            "data": {
                "chunks": [
                    {
                        "file_path": encode_source_ref(Citation("pump.pdf", 1, "cast-iron")),
                        "content": "泵体材质为铸铁。",
                    }
                ]
            }
        },
    )
    assert pump_refused.allowed is False


def test_manual_retriever_fine_grained_deprioritizes_heading_and_covers_power_and_hci() -> None:
    from industrial_rag.runtime_chunk_hydration import ChunkRegistry
    from industrial_rag.services.manual_retrieval import ManualRetriever

    records: list[dict[str, object]] = []
    # FusionOne HCI: 15+ short chunks, with isolated heading vs substantive architecture chunks
    hci_doc = "FusionOne HCI 超融合解决方案彩页.pdf"
    records.append(
        {
            "document_id": "doc-hci",
            "document_name": hci_doc,
            "chunk_id": "hci-heading-only",
            "page_start": 7,
            "content": "FusionOne HCI超融合一体机",
        }
    )
    records.append(
        {
            "document_id": "doc-hci",
            "document_name": hci_doc,
            "chunk_id": "hci-arch-core",
            "page_start": 4,
            "content": (
                "FusionOne HCI 通过软硬件一体化交付，搭载计算虚拟化 FusionOne Compute、"
                "分布式存储 FusionOne Storage 等核心软件组件，可选配容灾、云管、备份等模块。"
            ),
        }
    )
    records.append(
        {
            "document_id": "doc-hci",
            "document_name": hci_doc,
            "chunk_id": "hci-dist-storage",
            "page_start": 8,
            "content": "分布式存储 | 全对称分布式架构，统一支持块、文件和对象存储，1TB数据重构最快10分钟。",
        }
    )
    for i in range(13):
        records.append(
            {
                "document_id": "doc-hci",
                "document_name": hci_doc,
                "chunk_id": f"hci-filler-{i}",
                "page_start": 2,
                "content": f"行业应用场景概览条目 {i}：简化企业分支 IT 部署。",
            }
        )

    # G8600 V7: 15+ short chunks, testing GPU + 供电->电源 synonym
    g8600_doc = "FusionServer G8600 V7 服务器规格书.pdf"
    records.append(
        {
            "document_id": "doc-g8600",
            "document_name": g8600_doc,
            "chunk_id": "g8600-gpu",
            "page_start": 3,
            "content": "GPU加速卡 | 支持8GPU模组，提供最高算力加速支持。",
        }
    )
    records.append(
        {
            "document_id": "doc-g8600",
            "document_name": g8600_doc,
            "chunk_id": "g8600-psu",
            "page_start": 3,
            "content": "电源 | 54V电源区域可配置6个热插拔电源模块，可选3000W钛金电源，12V区域支持1+1冗余。",
        }
    )
    records.append(
        {
            "document_id": "doc-g8600",
            "document_name": g8600_doc,
            "chunk_id": "g8600-fan-gpu",
            "page_start": 3,
            "content": "风扇 | GPU区域：10个54V风扇，支持N+1冗余",
        }
    )
    records.append(
        {
            "document_id": "doc-g8600",
            "document_name": g8600_doc,
            "chunk_id": "g8600-fan-power-redundancy",
            "page_start": 2,
            "content": "\\- 风扇和电源冗余：N+1冗余风扇（GPU风扇），1+1冗余电源（12V）",
        }
    )
    for i in range(14):
        records.append(
            {
                "document_id": "doc-g8600",
                "document_name": g8600_doc,
                "chunk_id": f"g8600-filler-{i}",
                "page_start": 1,
                "content": f"机箱外观与常规扩展条目 {i}。",
            }
        )

    retriever = ManualRetriever(ChunkRegistry.from_records(records, source="test"))

    hci_res = retriever.search("FusionOne HCI 超融合架构包含哪些核心组件？", {"data": {"chunks": []}})
    assert hci_res is not None
    assert hci_res.decision.allowed is True
    hci_ids = [c.citation.chunk_id for c in hci_res.decision.selected]
    assert "hci-arch-core" in hci_ids
    assert hci_ids[0] != "hci-heading-only"

    g8600_res = retriever.search("FusionServer G8600 V7 支持哪些 GPU 型号与供电规格？", {"data": {"chunks": []}})
    assert g8600_res is not None
    assert g8600_res.decision.allowed is True
    g8600_ids = {c.citation.chunk_id for c in g8600_res.decision.selected}
    assert "g8600-gpu" in g8600_ids
    assert "g8600-psu" in g8600_ids


def test_compound_tech_tokens_and_single_english_tech_term_admit() -> None:
    from industrial_rag.citation_formatter import Citation, encode_source_ref
    from industrial_rag.evidence_policy import _tokens, select_evidence
    from industrial_rag.runtime_chunk_hydration import ChunkRegistry
    from industrial_rag.services.manual_retrieval import ManualRetriever

    q_tokens = _tokens("GPU 算力形态与 54V/12V 供电规格")
    assert {"gpu", "54v", "12v"} <= q_tokens
    c_tokens = _tokens("支持8GPU模组")
    assert {"8gpu", "gpu"} <= c_tokens

    # 泛化英文词单命中仍应拒答
    for word, text in [
        ("FusionServer", "FusionServer 系列产品介绍"),
        ("page", "See page 12 for appendix."),
        ("manual", "Refer to this manual."),
    ]:
        refused = select_evidence(
            f"{word} 航天级真空辐射上限是多少？",
            {
                "data": {
                    "chunks": [
                        {
                            "file_path": encode_source_ref(Citation("doc.pdf", 1, "c1")),
                            "content": text,
                        }
                    ]
                }
            },
        )
        assert refused.allowed is False

    # 细粒度 G8600 夹具验证新问法同时选入 GPU 与 54V/12V 电源
    g8600_doc = "FusionServer G8600 V7 服务器规格书.pdf"
    records: list[dict[str, object]] = [
        {
            "document_id": "doc-g8600",
            "document_name": g8600_doc,
            "chunk_id": "g8600-gpu",
            "page_start": 3,
            "content": "GPU加速卡 | 支持8GPU模组",
        },
        {
            "document_id": "doc-g8600",
            "document_name": g8600_doc,
            "chunk_id": "g8600-psu",
            "page_start": 3,
            "content": "电源 | 54V电源区域可配置6个热插拔电源模块，12V电源区域可配置2个热插拔电源模块。",
        },
        {
            "document_id": "doc-g8600",
            "document_name": g8600_doc,
            "chunk_id": "g8600-cpu",
            "page_start": 2,
            "content": "\\- 通用算力：支持第四/第五代英特尔®至强®可扩展处理器，支持最高规格385W CPU。",
        },
    ]
    for i in range(13):
        records.append(
            {
                "document_id": "doc-g8600",
                "document_name": g8600_doc,
                "chunk_id": f"g8600-extra-{i}",
                "page_start": 1,
                "content": f"常规机箱结构条款 {i}。",
            }
        )

    retriever = ManualRetriever(ChunkRegistry.from_records(records, source="test"))
    res = retriever.search(
        "FusionServer G8600 V7 的 GPU 算力形态与 54V/12V 供电规格是什么？",
        {"data": {"chunks": []}},
    )
    assert res is not None
    assert res.decision.allowed is True
    selected_ids = {c.citation.chunk_id for c in res.decision.selected}
    assert "g8600-gpu" in selected_ids
    assert "g8600-psu" in selected_ids


@pytest.mark.asyncio
async def test_query_request_and_application_service_forward_retrieval_mode() -> None:
    from industrial_rag.api import QueryRequest
    from industrial_rag.services.query_application_service import _run_query_with_timeout
    from pydantic import ValidationError

    req_default = QueryRequest(query="2288H V7 规格")
    assert req_default.retrieval_mode is None

    for mode in ("mix", "hybrid", "local", "global", "naive"):
        req = QueryRequest(query="2288H V7 规格", retrieval_mode=mode)
        assert req.retrieval_mode == mode

    with pytest.raises(ValidationError):
        QueryRequest(query="2288H V7 规格", retrieval_mode="bypass")  # type: ignore[arg-type]

    seen_modes: list[str] = []

    class _FakeRuntime:
        async def query(self, question: str, **kwargs: object) -> object:
            seen_modes.append(str(kwargs.get("mode")))
            return object()

    await _run_query_with_timeout(
        _FakeRuntime(),
        "测试问题",
        mode="naive",
        top_k=12,
        chunk_top_k=20,
        timeout_seconds=10.0,
    )
    assert seen_modes == ["naive"]


def test_manual_retriever_overview_branch_and_negative_refusal() -> None:
    from industrial_rag.runtime_chunk_hydration import ChunkRegistry
    from industrial_rag.services.manual_retrieval import ManualRetriever

    g8600_doc = "FusionServer G8600 V7 服务器规格书.pdf"
    hci_doc = "FusionOne HCI 超融合解决方案彩页.pdf"
    records = [
        {
            "document_id": "doc-g8600",
            "document_name": g8600_doc,
            "chunk_id": "g8600-p1-title",
            "page_start": 1,
            "content": "FusionServer G8600 V7",
        },
        {
            "document_id": "doc-g8600",
            "document_name": g8600_doc,
            "chunk_id": "g8600-p2-overview",
            "page_start": 2,
            "content": "FusionServer G8600 V7旗舰级AI服务器，可适用于大规模AI训练、HPC与数据分析场景。",
        },
        {
            "document_id": "doc-g8600",
            "document_name": g8600_doc,
            "chunk_id": "g8600-p4-disclaimer",
            "page_start": 4,
            "content": "商标声明：超聚变及相关图形标志为超聚变数字技术有限公司注册商标，版权所有保留一切权利。",
        },
        {
            "document_id": "doc-hci",
            "document_name": hci_doc,
            "chunk_id": "hci-p2-overview",
            "page_start": 2,
            "content": "FusionOne HCI 超融合解决方案通过软硬件一体化交付方式，搭载计算虚拟化与分布式存储软件。",
        },
    ]
    retriever = ManualRetriever(ChunkRegistry.from_records(records, source="test"))

    g8600_intro = retriever.search("简单介绍一下G8600 V7", {"data": {"chunks": []}})
    assert g8600_intro is not None
    assert g8600_intro.decision.allowed is True
    g8600_ids = [c.citation.chunk_id for c in g8600_intro.decision.selected]
    assert g8600_ids[0] == "g8600-p2-overview"
    assert "g8600-p1-title" not in g8600_ids

    hci_intro = retriever.search("FusionOne HCI 是什么？", {"data": {"chunks": []}})
    assert hci_intro is not None
    assert hci_intro.decision.allowed is True
    assert hci_intro.decision.selected[0].citation.chunk_id == "hci-p2-overview"

    # 含具体属性词（航天抗辐射）不能走概览分支，必须拒绝
    g8600_neg = retriever.search("G8600 V7 的航天抗辐射特点是什么？", {"data": {"chunks": []}})
    assert g8600_neg is not None
    assert g8600_neg.decision.allowed is False


@pytest.mark.asyncio
async def test_query_rewriter_multiturn_comparison_and_config_provider() -> None:
    from industrial_rag.conversation.query_rewriter import (
        QueryRewriter,
        build_openai_query_rewrite_provider,
    )

    provider_calls = 0

    async def _unused_provider(_query: str, _history: list[dict[str, str]]) -> str:
        nonlocal provider_calls
        provider_calls += 1
        return "{}"

    # 首轮独立问题不触发 provider 调用
    first_turn = await QueryRewriter(provider=_unused_provider).rewrite("简单介绍一下G8600 V7", [])
    assert first_turn.status == "unchanged"
    assert provider_calls == 0

    history = [{"role": "user", "content": "简单介绍一下G8600 V7"}]
    ellipsis_res = await QueryRewriter().rewrite("电源配置呢？", history)
    assert ellipsis_res.status == "rewritten"
    assert ellipsis_res.standalone_query == "G8600 V7的电源配置是什么？"

    compare_res = await QueryRewriter().rewrite("和 G5500 V7 相比有什么区别？", history)
    assert compare_res.status == "rewritten"
    assert compare_res.standalone_query == "G8600 V7和 G5500 V7 相比有什么区别？"

    settings_off = Settings.from_mapping({"DASHSCOPE_API_KEY": "test-key"})
    assert settings_off.query_rewrite_llm_enabled is False
    assert build_openai_query_rewrite_provider(settings_off) is None

    settings_on = Settings.from_mapping(
        {"DASHSCOPE_API_KEY": "test-key", "QUERY_REWRITE_LLM_ENABLED": "true"}
    )
    assert settings_on.query_rewrite_llm_enabled is True
    assert callable(build_openai_query_rewrite_provider(settings_on))


def test_select_evidence_admits_single_subject_with_generic_suffix_and_keeps_negative_refusal() -> (
    None
):
    from industrial_rag.citation_formatter import Citation, encode_source_ref
    from industrial_rag.evidence_policy import select_evidence

    g8600_manual = "FusionServer G8600 V7 服务器规格书.pdf"
    payload = {
        "data": {
            "references": [],
            "chunks": [
                {
                    "file_path": encode_source_ref(Citation(g8600_manual, 3, "g8600-power")),
                    "content": "电源 | 54V 电源区域可配置6个热插拔电源模块，支持柜级N+N冗余备份；12V 电源区域可配置2个热插拔电源模块。",
                }
            ],
        }
    }
    decision = select_evidence(
        "FusionServer G8600 V7 的电源配置是什么？",
        payload,
    )
    assert decision.allowed is True
    assert len(decision.selected) == 1
    assert decision.selected[0].citation.chunk_id == "g8600-power"

    negative_payload = {
        "data": {
            "references": [],
            "chunks": [
                {
                    "file_path": encode_source_ref(Citation("pump-manual.pdf", 1, "pump-1")),
                    "content": "泵体材质为铸铁。",
                }
            ],
        }
    }
    negative_decision = select_evidence("泵体泄漏怎么办？", negative_payload)
    assert negative_decision.allowed is False
    assert negative_decision.selected == ()


def test_manual_retriever_spec_overview_with_brand_prefix_and_guardrails() -> None:
    from industrial_rag.runtime_chunk_hydration import ChunkRegistry
    from industrial_rag.services.manual_retrieval import ManualRetriever

    g8600_doc = "FusionServer G8600 V7 服务器规格书.pdf"
    g5500_doc = "FusionServer G5500 V7 服务器规格书.pdf"
    records = [
        {
            "document_id": "doc-g8600",
            "document_name": g8600_doc,
            "chunk_id": "g8600-p2-overview",
            "page_start": 2,
            "section_path": ["人工智能旗舰", "简 介"],
            "content": "FusionServer G8600 V7旗舰级AI服务器，可适用于大规模AI训练、HPC与数据分析场景。",
        },
        {
            "document_id": "doc-g8600",
            "document_name": g8600_doc,
            "chunk_id": "g8600-p3-cpu",
            "page_start": 3,
            "section_path": ["人工智能旗舰", "技 术 规 格"],
            "content_type": "parameter_table",
            "content": "处理器 | 2个第四/第五代英特尔至强可扩展处理器，支持单处理器最大385W功率",
        },
        {
            "document_id": "doc-g8600",
            "document_name": g8600_doc,
            "chunk_id": "g8600-p3-gpu",
            "page_start": 3,
            "section_path": ["人工智能旗舰", "技 术 规 格"],
            "content_type": "parameter_table",
            "content": "GPU加速卡 | 支持8GPU模组",
        },
        {
            "document_id": "doc-g8600",
            "document_name": g8600_doc,
            "chunk_id": "g8600-p3-mem",
            "page_start": 3,
            "section_path": ["人工智能旗舰", "技 术 规 格"],
            "content_type": "parameter_table",
            "content": "内存 | 32个内存插槽灵活可选，支持5600MT/s，最大单条容量256GB",
        },
        {
            "document_id": "doc-g8600",
            "document_name": g8600_doc,
            "chunk_id": "g8600-p3-power",
            "page_start": 3,
            "section_path": ["人工智能旗舰", "技 术 规 格"],
            "content_type": "parameter_table",
            "content": "电源 | 54V电源区域可配置6个热插拔电源模块，12V电源区域可配置2个热插拔电源模块。",
        },
        {
            "document_id": "doc-g8600",
            "document_name": g8600_doc,
            "chunk_id": "g8600-p4-disclaimer",
            "page_start": 4,
            "section_path": ["人工智能旗舰", "免责声明"],
            "content": "免责声明：本文档中的所有陈述、信息和建议不构成任何明示或暗示的担保。版权所有保留一切权利。",
        },
        {
            "document_id": "doc-g5500",
            "document_name": g5500_doc,
            "chunk_id": "g5500-p2-overview",
            "page_start": 2,
            "section_path": ["均衡灵活"],
            "content": "FusionServer G5500 V7是新一代4U2路AI服务器，最多支持10个双宽GPU卡。",
        },
    ]
    retriever = ManualRetriever(ChunkRegistry.from_records(records, source="test"))

    # 1. 带品牌前缀的宽泛配置追问（如改写后的“FusionServer G8600 V7 的配置如何”）
    spec_res = retriever.search("FusionServer G8600 V7 的配置如何", {"data": {"chunks": []}})
    assert spec_res is not None
    assert spec_res.decision.allowed is True
    spec_ids = [c.citation.chunk_id for c in spec_res.decision.selected]
    assert "g8600-p3-cpu" in spec_ids
    assert "g8600-p3-gpu" in spec_ids
    assert "g8600-p3-mem" in spec_ids
    assert "g8600-p3-power" in spec_ids
    assert "g8600-p4-disclaimer" not in spec_ids

    # 2. 带品牌前缀的常规概览查询
    intro_res = retriever.search("FusionServer G8600 V7 是什么？", {"data": {"chunks": []}})
    assert intro_res is not None
    assert intro_res.decision.allowed is True
    assert intro_res.decision.selected[0].citation.chunk_id == "g8600-p2-overview"

    # 3. 窄属性查询（电源配置）不误入概览分支，只返回电源块
    power_res = retriever.search("FusionServer G8600 V7 的电源配置是什么？", {"data": {"chunks": []}})
    assert power_res is not None
    assert power_res.decision.allowed is True
    assert [c.citation.chunk_id for c in power_res.decision.selected] == ["g8600-p3-power"]

    # 4. 负例拒答：含未覆盖实词必须拒绝
    neg_res = retriever.search("FusionServer G8600 V7 的航天抗辐射配置是什么？", {"data": {"chunks": []}})
    assert neg_res is not None
    assert neg_res.decision.allowed is False


@pytest.mark.asyncio
async def test_query_rewriter_mid_sentence_and_colloquial_pronouns() -> None:
    from industrial_rag.conversation.query_rewriter import QueryRewriter

    history = [{"role": "user", "content": "介绍一下G8600 V7"}]
    rewriter = QueryRewriter()

    res_homophone = await rewriter.rewrite("介绍他的配置", history)
    assert res_homophone.history_dependent is True
    assert res_homophone.status == "rewritten"
    assert res_homophone.standalone_query == "介绍G8600 V7的配置"

    res_it = await rewriter.rewrite("介绍一下它的配置", history)
    assert res_it.history_dependent is True
    assert res_it.status == "rewritten"
    assert res_it.standalone_query == "介绍一下G8600 V7的配置"

    res_this_server = await rewriter.rewrite("说说这款服务器的电源配置", history)
    assert res_this_server.history_dependent is True
    assert res_this_server.status == "rewritten"
    assert res_this_server.standalone_query == "说说G8600 V7的电源配置"

    for non_pronoun in ("其他服务器有什么区别？", "其中包含哪些组件？"):
        res_other = await rewriter.rewrite(non_pronoun, history)
        assert res_other.history_dependent is False
        assert res_other.status == "unchanged"
        assert res_other.standalone_query == non_pronoun

    self_contained = await rewriter.rewrite("这款服务器支持哪些 GPU？", None)
    assert self_contained.status == "unchanged"
    assert self_contained.standalone_query == "这款服务器支持哪些 GPU？"

    dangling = await rewriter.rewrite("介绍他的配置", None)
    assert dangling.status == "failed"
    assert dangling.standalone_query is None


@pytest.mark.asyncio
async def test_query_rewriter_provider_handles_implicit_subject_ellipsis_and_safe_fallback() -> (
    None
):
    from industrial_rag.conversation.query_rewriter import QueryRewriter

    calls: list[str] = []

    async def _provider(query: str, _history: list[dict[str, str]]) -> dict[str, object]:
        calls.append(query)
        return {
            "history_dependent": True,
            "status": "rewritten",
            "rewrite_reason": "ellipsis_resolution",
            "standalone_query": "FusionServer G8600 V7 算力方面详细介绍",
        }

    # 无历史不调用 provider
    no_hist = await QueryRewriter(provider=_provider).rewrite("算力方面详细介绍", [])
    assert no_hist.status == "unchanged"
    assert calls == []

    # 有历史时即便无显式代词也能交给 provider 判定并补全
    with_hist = await QueryRewriter(provider=_provider).rewrite(
        "算力方面详细介绍",
        [{"role": "user", "content": "介绍一下G8600 V7"}],
    )
    assert calls == ["算力方面详细介绍"]
    assert with_hist.status == "rewritten"
    assert with_hist.rewrite_reason == "ellipsis_resolution"
    assert with_hist.standalone_query == "FusionServer G8600 V7 算力方面详细介绍"

    # provider 异常时对独立句子安全回退 unchanged
    async def _broken_provider(_query: str, _history: list[dict[str, str]]) -> str:
        raise RuntimeError("timeout")

    fallback = await QueryRewriter(provider=_broken_provider).rewrite(
        "算力方面详细介绍",
        [{"role": "user", "content": "介绍一下G8600 V7"}],
    )
    assert fallback.status == "unchanged"
    assert fallback.standalone_query == "算力方面详细介绍"


def test_manual_retriever_aspect_detail_queries_and_negative_refusal() -> None:
    from industrial_rag.runtime_chunk_hydration import ChunkRegistry
    from industrial_rag.services.manual_retrieval import ManualRetriever

    g8600_doc = "FusionServer G8600 V7 服务器规格书.pdf"
    g5500_doc = "FusionServer G5500 V7 服务器规格书.pdf"
    records = [
        {
            "document_id": "doc-g8600",
            "document_name": g8600_doc,
            "chunk_id": "g8600-p2-overview",
            "page_start": 2,
            "section_path": ["人工智能旗舰", "简 介"],
            "content": "FusionServer G8600 V7旗舰级AI服务器，可适用于大规模AI训练、HPC与数据分析场景。",
        },
        {
            "document_id": "doc-g8600",
            "document_name": g8600_doc,
            "chunk_id": "g8600-p2-compute-general",
            "page_start": 2,
            "section_path": ["人工智能旗舰", "旗舰算力"],
            "content": "\\- 通用算力：支持第四/第五代英特尔至强可扩展处理器，支持最高规格385W CPU和32DIMM DDR5内存，整体性能最高提升50%",
        },
        {
            "document_id": "doc-g8600",
            "document_name": g8600_doc,
            "chunk_id": "g8600-p2-cooling",
            "page_start": 2,
            "section_path": ["人工智能旗舰", "极致能效"],
            "content": "\\- 散热控制MPC算法，带来的风扇功耗收益约1.1%",
        },
        {
            "document_id": "doc-g8600",
            "document_name": g8600_doc,
            "chunk_id": "g8600-p3-storage",
            "page_start": 3,
            "section_path": ["人工智能旗舰", "技 术 规 格"],
            "content": "本地存储 | 支持前置8x2.5英寸SAS/SATA硬盘+后置8x2.5英寸NVMe SSD硬盘支持Flash存储：双M.2 SSDs",
        },
        {
            "document_id": "doc-g5500",
            "document_name": g5500_doc,
            "chunk_id": "g5500-p2-overview",
            "page_start": 2,
            "section_path": ["均衡灵活"],
            "content": "FusionServer G5500 V7是新一代4U2路AI服务器，最多支持10个双宽GPU卡。",
        },
    ]
    retriever = ManualRetriever(ChunkRegistry.from_records(records, source="test"))

    compute_res = retriever.search("FusionServer G8600 V7 算力方面详细介绍", {"data": {"chunks": []}})
    assert compute_res is not None
    assert compute_res.decision.allowed is True
    assert "g8600-p2-compute-general" in [c.citation.chunk_id for c in compute_res.decision.selected]

    storage_res = retriever.search("FusionServer G8600 V7 存储方面详细介绍", {"data": {"chunks": []}})
    assert storage_res is not None
    assert storage_res.decision.allowed is True
    assert [c.citation.chunk_id for c in storage_res.decision.selected] == ["g8600-p3-storage"]

    cooling_res = retriever.search("FusionServer G8600 V7 散热方面详细介绍", {"data": {"chunks": []}})
    assert cooling_res is not None
    assert cooling_res.decision.allowed is True
    assert [c.citation.chunk_id for c in cooling_res.decision.selected] == ["g8600-p2-cooling"]

    neg_res = retriever.search("FusionServer G8600 V7 航天抗辐射方面详细介绍", {"data": {"chunks": []}})
    assert neg_res is not None
    assert neg_res.decision.allowed is False


@pytest.mark.asyncio
async def test_p0_structured_query_rewriter_prompt_truncation_and_fields() -> None:
    from industrial_rag.conversation.query_rewriter import (
        QueryRewriter,
        build_query_rewrite_prompt,
    )

    long_assistant = "详" * 300
    prompt = build_query_rewrite_prompt(
        "算力方面详细介绍",
        [
            {"role": "user", "content": "介绍一下G8600 V7"},
            {"role": "assistant", "content": long_assistant},
        ],
        document_names=["FusionServer G8600 V7 服务器规格书.pdf"],
    )
    assert "FusionServer G8600 V7 服务器规格书.pdf" in prompt
    assert long_assistant not in prompt
    assert "详" * 180 + "..." in prompt

    captured_docs: list[tuple[str, ...]] = []

    async def structured_provider(
        query: str,
        _history: list[dict[str, str]],
        *,
        document_names: tuple[str, ...] = (),
    ) -> str:
        captured_docs.append(tuple(document_names))
        if "航天抗辐射" in query:
            return json.dumps(
                {
                    "history_dependent": True,
                    "status": "rewritten",
                    "rewrite_reason": "ellipsis_resolution",
                    "target_products": ["FusionServer G8600 V7"],
                    "intent": "attribute_detail",
                    "standalone_query": "FusionServer G8600 V7 航天抗辐射方面详细介绍",
                    "search_query": "FusionServer G8600 V7 航天抗辐射",
                },
                ensure_ascii=False,
            )
        return json.dumps(
            {
                "history_dependent": True,
                "status": "rewritten",
                "rewrite_reason": "ellipsis_resolution",
                "target_products": ["FusionServer G8600 V7"],
                "intent": "attribute_detail",
                "standalone_query": "FusionServer G8600 V7 算力方面详细介绍",
                "search_query": "FusionServer G8600 V7 算力、处理器、GPU加速卡",
            },
            ensure_ascii=False,
        )

    rewriter = QueryRewriter(provider=structured_provider)
    first_turn = await rewriter.rewrite(
        "简单介绍一下G8600 V7",
        [],
        document_names=["FusionServer G8600 V7 服务器规格书.pdf"],
    )
    assert first_turn.status == "unchanged"
    assert captured_docs == []

    compute_rw = await rewriter.rewrite(
        "算力方面详细介绍",
        [{"role": "user", "content": "介绍一下G8600 V7"}],
        document_names=["FusionServer G8600 V7 服务器规格书.pdf"],
    )
    assert captured_docs == [("FusionServer G8600 V7 服务器规格书.pdf",)]
    assert compute_rw.status == "rewritten"
    assert compute_rw.intent == "attribute_detail"
    assert compute_rw.target_products == ("FusionServer G8600 V7",)
    assert compute_rw.search_query == "FusionServer G8600 V7 算力、处理器、GPU加速卡"

    neg_rw = await rewriter.rewrite(
        "航天抗辐射方面详细介绍",
        [{"role": "user", "content": "介绍一下G8600 V7"}],
    )
    assert neg_rw.status == "rewritten"
    assert neg_rw.search_query == "FusionServer G8600 V7 航天抗辐射"


def test_p1_rerank_scores_suppress_modular_maint_false_hit_and_parent_spec_table() -> None:
    from industrial_rag.runtime_chunk_hydration import ChunkRegistry
    from industrial_rag.services.manual_retrieval import ManualRetriever

    g8600_doc = "FusionServer G8600 V7 服务器规格书.pdf"
    parent_id = "pchunk-g8600-spec"
    full_spec_table = (
        "技 术 规 格\n"
        "形态 | 8U AI服务器\n"
        "处理器 | 2个第四/第五代英特尔®至强®可扩展处理器，支持单处理器最大385W功率\n"
        "内存 | 32个内存插槽灵活可选，支持5600MT/s，最大单条容量256GB\n"
        "GPU加速卡 | 支持8GPU模组\n"
        "电源 | 54V电源区域可配置6个热插拔电源模块，12V电源区域可配置2个热插拔电源模块。"
    )
    records = [
        {
            "document_id": "doc-g8600",
            "document_name": g8600_doc,
            "chunk_id": "g8600-modular-maint",
            "page_start": 2,
            "section_path": ["人工智能旗舰", "极致可靠"],
            "content": "\\- 模块化易运维：无需下架可更换六大模块，维护时间缩短2.5倍（GPU模块，CPU计算模块，硬盘模块，风扇模块，电源模块，IO模块）",
        },
        {
            "document_id": "doc-g8600",
            "document_name": g8600_doc,
            "chunk_id": "g8600-general-compute",
            "page_start": 2,
            "section_path": ["人工智能旗舰", "旗舰算力"],
            "content": "\\- 通用算力：支持第四/第五代英特尔®至强®可扩展处理器，支持最高规格385W CPU和32DIMM DDR5内存",
        },
        {
            "document_id": "doc-g8600",
            "document_name": g8600_doc,
            "chunk_id": "g8600-ai-compute",
            "page_start": 2,
            "section_path": ["人工智能旗舰", "旗舰算力"],
            "content": "\\- 智能算力：支持业界最高算力的8GPU模组",
        },
        {
            "document_id": "doc-g8600",
            "document_name": g8600_doc,
            "chunk_id": "g8600-cpu-row",
            "parent_chunk_id": parent_id,
            "page_start": 3,
            "section_path": ["人工智能旗舰", "技 术 规 格"],
            "content_type": "parameter_table",
            "content": "处理器 | 2个第四/第五代英特尔®至强®可扩展处理器，支持单处理器最大385W功率",
        },
        {
            "document_id": "doc-g8600",
            "document_name": g8600_doc,
            "chunk_id": "g8600-gpu-row",
            "parent_chunk_id": parent_id,
            "page_start": 3,
            "section_path": ["人工智能旗舰", "技 术 规 格"],
            "content_type": "parameter_table",
            "content": "GPU加速卡 | 支持8GPU模组",
        },
        {
            "document_id": "doc-g8600",
            "document_name": g8600_doc,
            "chunk_id": "g8600-mem-row",
            "parent_chunk_id": parent_id,
            "page_start": 3,
            "section_path": ["人工智能旗舰", "技 术 规 格"],
            "content_type": "parameter_table",
            "content": "内存 | 32个内存插槽灵活可选，支持5600MT/s，最大单条容量256GB",
        },
        {
            "document_id": "doc-g8600",
            "document_name": g8600_doc,
            "chunk_id": "g8600-power-row",
            "parent_chunk_id": parent_id,
            "page_start": 3,
            "section_path": ["人工智能旗舰", "技 术 规 格"],
            "content_type": "parameter_table",
            "content": "电源 | 54V电源区域可配置6个热插拔电源模块，12V电源区域可配置2个热插拔电源模块。",
        },
        *[
            {
                "document_id": "doc-g8600",
                "document_name": g8600_doc,
                "chunk_id": f"g8600-pad-{idx}",
                "page_start": 3,
                "section_path": ["人工智能旗舰", "技 术 规 格"],
                "content": f"辅助规格项{idx} | 说明占位文本",
            }
            for idx in range(12)
        ],
    ]
    parent_records = [
        {
            "document_id": "doc-g8600",
            "document_name": g8600_doc,
            "parent_chunk_id": parent_id,
            "page_start": 3,
            "section_path": ["人工智能旗舰", "技 术 规 格"],
            "section_title": "技 术 规 格",
            "content": full_spec_table,
        }
    ]
    reg_with_parent = ChunkRegistry.from_records(
        records, source="test", parent_records=parent_records
    )
    ret_parent = ManualRetriever(reg_with_parent)

    # P1-A: rerank_scores 压制括号误命中，选中算力核心段落
    res_b1 = ret_parent.search(
        "FusionServer G8600 V7 算力、处理器、GPU加速卡",
        {"data": {"chunks": []}},
        rerank_scores={
            "g8600-modular-maint": 0.42,
            "g8600-general-compute": 0.62,
            "g8600-ai-compute": 0.65,
            "g8600-cpu-row": 0.61,
            "g8600-gpu-row": 0.63,
        },
    )
    assert res_b1 is not None
    assert res_b1.decision.allowed is True
    selected_ids = [c.citation.chunk_id for c in res_b1.decision.selected]
    assert "g8600-modular-maint" not in selected_ids
    assert any(cid in selected_ids for cid in ("g8600-cpu-row", "g8600-general-compute"))
    assert any(cid in selected_ids for cid in ("g8600-gpu-row", "g8600-ai-compute"))

    # P1-B: 宽泛 spec_overview 通过父块关联召回全部真实子行，且每条 chunk_id 可 100% 复原原文与页码
    spec_res = ret_parent.search("FusionServer G8600 V7 的配置如何", {"data": {"chunks": []}})
    assert spec_res is not None
    assert spec_res.overview_kind == "spec"
    assert spec_res.decision.allowed is True
    assert len(spec_res.decision.selected) >= 4
    combined_spec_text = "\n".join(c.text for c in spec_res.decision.selected)
    assert "内存 | 32个内存插槽灵活可选" in combined_spec_text
    assert "电源 | 54V电源区域可配置6个热插拔电源模块" in combined_spec_text
    for cand in spec_res.decision.selected:
        rec = reg_with_parent.record_for_chunk(cand.citation.chunk_id)
        assert rec is not None
        assert cand.text == rec["content"]
        assert cand.citation.page_number == rec["page_start"]

    # 无父块时回退核心规格子块（最多 _MAX_SPEC_OVERVIEW_SELECTED = 20 条）
    ret_child_only = ManualRetriever(ChunkRegistry.from_records(records, source="test"))
    spec_fallback = ret_child_only.search("FusionServer G8600 V7 的配置如何", {"data": {"chunks": []}})
    assert spec_fallback is not None
    assert spec_fallback.decision.allowed is True
    assert len(spec_fallback.decision.selected) >= 4
    fallback_ids = [c.citation.chunk_id for c in spec_fallback.decision.selected]
    assert "g8600-cpu-row" in fallback_ids
    assert "g8600-gpu-row" in fallback_ids
    assert "g8600-mem-row" in fallback_ids
    assert "g8600-power-row" in fallback_ids


@pytest.mark.asyncio
async def test_p2_settings_and_conditional_rerank_triggers(tmp_path: Path) -> None:
    from industrial_rag.citation_formatter import Citation, encode_source_ref
    from industrial_rag.lightrag_service import LightRAGService
    from industrial_rag.runtime_chunk_hydration import ChunkRegistry

    settings = Settings.from_mapping(
        {
            "DASHSCOPE_API_KEY": "test-only-key",
            "LLM_BASE_URL": "https://dashscope.aliyuncs.com/compatible-mode/v1",
            "LLM_MODEL": "deepseek-v4.1-flash-1017",
            "QUERY_REWRITE_MODEL": "qwen4-35b-a3b",
            "LIGHTRAG_WORKING_DIR": str(tmp_path / "storage"),
            "QA_RERANKER_ENABLED": "true",
            "QA_RERANKER_MODE": "conditional",
            "QA_STRUCTURED_CITATION_OUTPUT_ENABLED": "true",
        }
    )
    assert settings.reranker_mode == "conditional"
    assert settings.query_rewrite_model == "qwen4-35b-a3b"

    g8600_doc = "FusionServer G8600 V7 服务器规格书.pdf"
    records = [
        {
            "document_id": "doc-g8600",
            "document_name": g8600_doc,
            "chunk_id": "g8600-p2-overview",
            "page_start": 2,
            "content": "FusionServer G8600 V7旗舰级AI服务器，可适用于大规模AI训练、HPC与数据分析场景。",
        },
        {
            "document_id": "doc-g8600",
            "document_name": g8600_doc,
            "chunk_id": "g8600-modular-maint",
            "page_start": 2,
            "content": "\\- 模块化易运维：无需下架可更换六大模块（GPU模块，CPU计算模块，硬盘模块）",
        },
        {
            "document_id": "doc-g8600",
            "document_name": g8600_doc,
            "chunk_id": "g8600-cpu-row",
            "page_start": 3,
            "content": "处理器 | 2个第四/第五代英特尔®至强®可扩展处理器，支持单处理器最大385W功率",
        },
        {
            "document_id": "doc-g8600",
            "document_name": g8600_doc,
            "chunk_id": "g8600-gpu-row",
            "page_start": 3,
            "content": "GPU加速卡 | 支持8GPU模组",
        },
    ]
    registry = ChunkRegistry.from_records(records, source="test")

    class _Backend:
        async def initialize_storages(self) -> None:
            return None

        async def finalize_storages(self) -> None:
            return None

        async def ainsert(self, input: list[str], **kwargs: object) -> str:
            return "t"

        async def get_track_status(self, track_id: str) -> dict[str, str]:
            return {track_id: "processed"}

        async def aquery_data(self, query: str, param: object) -> dict[str, object]:
            return {
                "status": "success",
                "data": {
                    "entities": [],
                    "relationships": [],
                    "chunks": [
                        {
                            "child_chunk_id": "g8600-p2-overview",
                            "document_id": "doc-g8600",
                            "file_path": encode_source_ref(Citation(g8600_doc, 2, "g8600-p2-overview")),
                            "content": records[0]["content"],
                        }
                    ],
                    "references": [],
                },
            }

        async def generate(
            self, question: str, context: str, system_prompt: str, **kwargs: object
        ) -> str:
            return json.dumps(
                {
                    "status": "success",
                    "answer_points": [
                        {"text": "GPU加速卡支持8GPU模组。", "source_ids": ["S1"]},
                        {
                            "text": "处理器支持2个第四/第五代英特尔®至强®可扩展处理器，支持单处理器最大385W功率。",
                            "source_ids": ["S2"],
                        },
                    ],
                    "unresolved_requirement_ids": [],
                },
                ensure_ascii=False,
            )

    rerank_calls = 0

    async def _rerank_provider(query: str, candidates: list[dict[str, object]]) -> list[tuple[dict[str, object], float]]:
        nonlocal rerank_calls
        rerank_calls += 1
        scored = []
        for cand in candidates:
            cid = str(cand.get("child_chunk_id") or "")
            score = 0.9 if cid in {"g8600-cpu-row", "g8600-gpu-row"} else 0.1
            scored.append((cand, score))
        return sorted(scored, key=lambda item: -item[1])

    svc = LightRAGService(
        settings,
        backend=_Backend(),
        chunk_registry=registry,
        reranker_provider=_rerank_provider,
    )
    await svc.initialize()
    try:
        # 1. 简单单轮概览：跳过 Rerank
        await svc.query("简单介绍一下G8600 V7", enable_thinking=False)
        assert rerank_calls == 0

        # 2. 明显越界负例：跳过 Rerank
        neg_out = await svc.query("FusionServer G8600 V7 航天抗辐射方面详细介绍", enable_thinking=False)
        assert neg_out.answer_status == "insufficient_evidence"
        assert rerank_calls == 0

        # 3. 并行扩词高难查询（含 `、`）：触发 1 次 Rerank 并优选核心算力块
        multi_out = await svc.query(
            "FusionServer G8600 V7 算力、处理器、GPU加速卡", enable_thinking=False
        )
        assert rerank_calls == 1
        assert multi_out.answer_status == "success"
        assert multi_out.retrieval_trace is not None
        assert multi_out.retrieval_trace.rerank_enabled is True
    finally:
        await svc.close()


@pytest.mark.asyncio
async def test_codex_1_dual_query_drift_protection_and_rewriter_boundaries(
    tmp_path: Path,
) -> None:
    from industrial_rag.citation_formatter import Citation, encode_source_ref
    from industrial_rag.conversation.query_rewriter import (
        MAX_DOCUMENT_NAMES_IN_PROMPT,
        QueryRewriter,
        build_query_rewrite_messages,
        search_query_preserves_constraints,
    )
    from industrial_rag.lightrag_service import LightRAGService
    from industrial_rag.runtime_chunk_hydration import ChunkRegistry

    assert not search_query_preserves_constraints(
        "G8600 V7 的三年延保报价是多少？", "FusionServer G8600 V7 的配置如何"
    )
    assert search_query_preserves_constraints(
        "FusionServer G8600 V7 算力方面详细介绍",
        "FusionServer G8600 V7 算力、处理器、GPU加速卡",
    )

    docs = [f"Doc-{idx}.pdf" for idx in range(58)] + [
        "FusionServer G8600 V7 服务器规格书.pdf",
        "FusionServer G5500 V7 服务器规格书.pdf",
    ]
    msgs = build_query_rewrite_messages(
        "它的算力如何？",
        [{"role": "user", "content": "介绍一下G8600 V7"}],
        document_names=docs,
    )
    assert [m["role"] for m in msgs] == ["system", "user"]
    assert "不可信上下文数据" in msgs[0]["content"]
    doc_lines = [line for line in msgs[1]["content"].splitlines() if line.startswith("- ")]
    assert len(doc_lines) == MAX_DOCUMENT_NAMES_IN_PROMPT
    assert any("G8600 V7" in line for line in doc_lines)

    async def drifted_search_provider(
        _q: str, _h: list[dict[str, str]], *, document_names: tuple[str, ...] = ()
    ) -> str:
        return json.dumps(
            {
                "history_dependent": True,
                "status": "rewritten",
                "rewrite_reason": "pronoun_resolution",
                "target_products": ["FusionServer G8600 V7"],
                "intent": "spec_overview",
                "standalone_query": "FusionServer G8600 V7 的三年延保报价是多少？",
                "search_query": "FusionServer G8600 V7 的配置如何",
            },
            ensure_ascii=False,
        )

    rw = await QueryRewriter(provider=drifted_search_provider).rewrite(
        "它的三年延保报价是多少？",
        [{"role": "user", "content": "介绍一下G8600 V7"}],
    )
    assert rw.status == "rewritten"
    assert rw.search_query == rw.standalone_query == "FusionServer G8600 V7 的三年延保报价是多少？"

    async def timeout_provider(
        _q: str, _h: list[dict[str, str]], *, document_names: tuple[str, ...] = ()
    ) -> str:
        raise TimeoutError("upstream timeout")

    rw_timeout_recoverable = await QueryRewriter(provider=timeout_provider).rewrite(
        "它多久维护一次？",
        [{"role": "user", "content": "机械密封是什么？"}],
    )
    assert rw_timeout_recoverable.status == "rewritten"
    assert rw_timeout_recoverable.standalone_query == "机械密封多久维护一次？"

    rw_timeout_unresolvable = await QueryRewriter(provider=timeout_provider).rewrite(
        "它多久维护一次？",
        [{"role": "user", "content": "请说明通用概念"}],
    )
    assert rw_timeout_unresolvable.status == "failed"
    assert rw_timeout_unresolvable.failure_reason == "provider_unavailable:TimeoutError"

    # Dual-query contract inside LightRAGService: even if retrieval_query drifts to specs,
    # evidence gating & generation strictly follow semantic question -> safe refusal!
    g8600_doc = "FusionServer G8600 V7 服务器规格书.pdf"
    records = [
        {
            "document_id": "doc-g8600",
            "document_name": g8600_doc,
            "chunk_id": "g8600-cpu",
            "page_start": 3,
            "content": "处理器 | 2个第四/第五代英特尔®至强®可扩展处理器，最大385W",
        }
    ]
    registry = ChunkRegistry.from_records(records, source="test")
    gen_calls = 0

    class _Backend:
        async def initialize_storages(self) -> None:
            return None

        async def finalize_storages(self) -> None:
            return None

        async def ainsert(self, input: list[str], **kwargs: object) -> str:
            return "t"

        async def get_track_status(self, track_id: str) -> dict[str, str]:
            return {track_id: "processed"}

        async def aquery_data(self, query: str, param: object) -> dict[str, object]:
            return {
                "status": "success",
                "data": {
                    "entities": [],
                    "relationships": [],
                    "chunks": [
                        {
                            "child_chunk_id": "g8600-cpu",
                            "document_id": "doc-g8600",
                            "file_path": encode_source_ref(Citation(g8600_doc, 3, "g8600-cpu")),
                            "content": records[0]["content"],
                        }
                    ],
                    "references": [],
                },
            }

        async def generate(self, *args: object, **kwargs: object) -> str:
            nonlocal gen_calls
            gen_calls += 1
            return "should not generate"

    settings = Settings.from_mapping(
        {
            "DASHSCOPE_API_KEY": "test-only-key",
            "LLM_BASE_URL": "https://dashscope.aliyuncs.com/compatible-mode/v1",
            "LLM_MODEL": "deepseek-v4.1-flash-1017",
            "LIGHTRAG_WORKING_DIR": str(tmp_path / "dual_q_storage"),
            "QA_RERANKER_ENABLED": "false",
        }
    )
    from industrial_rag.services.query_application_service import _run_query_with_timeout
    from industrial_rag.services.runtime_manager import AsyncLightRAGService

    svc = LightRAGService(settings, backend=_Backend(), chunk_registry=registry)
    await svc.initialize()
    try:
        out = await svc.query(
            "FusionServer G8600 V7 的三年延保报价是多少？",
            retrieval_query="FusionServer G8600 V7 的配置如何",
            enable_thinking=False,
        )
        assert out.answer_status == "insufficient_evidence"
        assert out.citations == ()
        assert gen_calls == 0
    finally:
        await svc.close()

    # Verify AsyncLightRAGService + _run_query_with_timeout forwards retrieval_query cleanly
    captured_rq: list[str | None] = []

    class _RecordingSvc:
        async def initialize(self) -> None:
            return None

        async def finalize_storages(self) -> None:
            return None

        async def close(self) -> None:
            return None

        async def query(self, question: str, **kwargs: object) -> object:
            captured_rq.append(kwargs.get("retrieval_query"))  # type: ignore[arg-type]
            return out

    wrapper = AsyncLightRAGService.__new__(AsyncLightRAGService)
    wrapper._svc = _RecordingSvc()  # type: ignore[assignment]
    wrapper._initialized = True
    await _run_query_with_timeout(
        wrapper,
        "FusionServer G8600 V7 算力方面详细介绍",
        retrieval_query="FusionServer G8600 V7 算力、处理器、GPU加速卡",
        mode="mix",
        top_k=12,
        chunk_top_k=20,
        timeout_seconds=10.0,
    )
    assert captured_rq == ["FusionServer G8600 V7 算力、处理器、GPU加速卡"]


@pytest.mark.asyncio
async def test_codex_2_zero_overlap_and_cross_lingual_negative_refusal(tmp_path: Path) -> None:
    from industrial_rag.citation_formatter import Citation, encode_source_ref
    from industrial_rag.lightrag_service import LightRAGService
    from industrial_rag.runtime_chunk_hydration import ChunkRegistry

    records = [
        {
            "document_id": "doc-g8600",
            "document_name": "FusionServer G8600 V7 服务器规格书.pdf",
            "chunk_id": "g8600-psu",
            "page_start": 3,
            "content": "电源 | 支持热插拔冗余电源模块，可选3000W钛金电源。",
        },
        {
            "document_id": "doc-wp",
            "document_name": "Cold Plate Reliability Whitepaper.pdf",
            "chunk_id": "wp-en-1",
            "page_start": 4,
            "content": "Helium leakage rate testing verifies mechanical sealing integrity under thermal cycling stress conditions across server nodes.",
        },
    ]
    registry = ChunkRegistry.from_records(records, source="test")
    gen_calls = 0

    class _Backend:
        async def initialize_storages(self) -> None:
            return None

        async def finalize_storages(self) -> None:
            return None

        async def ainsert(self, input: list[str], **kwargs: object) -> str:
            return "t"

        async def get_track_status(self, track_id: str) -> dict[str, str]:
            return {track_id: "processed"}

        async def aquery_data(self, query: str, param: object) -> dict[str, object]:
            return {
                "status": "success",
                "data": {
                    "entities": [],
                    "relationships": [],
                    "chunks": [
                        {
                            "child_chunk_id": "wp-en-1",
                            "document_id": "doc-wp",
                            "dense_rank": 1,
                            "file_path": encode_source_ref(Citation("Cold Plate Reliability Whitepaper.pdf", 4, "wp-en-1")),
                            "content": records[1]["content"],
                        },
                        {
                            "child_chunk_id": "g8600-psu",
                            "document_id": "doc-g8600",
                            "dense_rank": 2,
                            "file_path": encode_source_ref(Citation("FusionServer G8600 V7 服务器规格书.pdf", 3, "g8600-psu")),
                            "content": records[0]["content"],
                        },
                    ],
                    "references": [],
                },
            }

        async def generate(self, *args: object, **kwargs: object) -> str:
            nonlocal gen_calls
            gen_calls += 1
            return "should not be called"

    settings = Settings.from_mapping(
        {
            "DASHSCOPE_API_KEY": "test-only-key",
            "LLM_BASE_URL": "https://dashscope.aliyuncs.com/compatible-mode/v1",
            "LLM_MODEL": "deepseek-v4.1-flash-1017",
            "LIGHTRAG_WORKING_DIR": str(tmp_path / "neg_storage"),
            "QA_RERANKER_ENABLED": "false",
            "QA_ANSWER_GROUNDING_ENABLED": "true",
        }
    )
    svc = LightRAGService(settings, backend=_Backend(), chunk_registry=registry)
    await svc.initialize()
    try:
        res = await svc.query("延长保修的报价是多少？", enable_thinking=False)
        assert res.answer_status == "insufficient_evidence"
        assert res.citations == ()
        assert gen_calls == 0
    finally:
        await svc.close()


@pytest.mark.asyncio
async def test_codex_4_score_flip_multi_manual_quota_timeout_and_cache_key(tmp_path: Path) -> None:
    import math

    from industrial_rag.citation_formatter import Citation, encode_source_ref
    from industrial_rag.evidence_policy import select_evidence
    from industrial_rag.lightrag_service import LightRAGService
    from industrial_rag.services.reranker_runtime import RerankerRuntime
    from industrial_rag.services.runtime_manager import RuntimeCacheKey

    def _payload(score_a: float, score_b: float) -> dict[str, object]:
        return {
            "data": {
                "chunks": [
                    {
                        "child_chunk_id": "c-a",
                        "file_path": encode_source_ref(Citation("doc.pdf", 2, "c-a")),
                        "content": "散热风扇采用 N+1 冗余设计，支持高效散热维护。",
                        "rerank_score": score_a,
                    },
                    {
                        "child_chunk_id": "c-b",
                        "file_path": encode_source_ref(Citation("doc.pdf", 3, "c-b")),
                        "content": "散热风扇配置热插拔转速控制模块，支持散热运行。",
                        "rerank_score": score_b,
                    },
                ]
            }
        }

    for diversify in (False, True):
        d1 = select_evidence("散热风扇如何设计？", _payload(0.1, 0.9), diversify=diversify, limit=1)
        d2 = select_evidence("散热风扇如何设计？", _payload(0.9, 0.1), diversify=diversify, limit=1)
        assert d1.selected[0].citation.chunk_id == "c-b"
        assert d2.selected[0].citation.chunk_id == "c-a"

    async def _bad_provider(_q: str, cands: list[dict[str, object]]) -> list[tuple[dict[str, object], float]]:
        return [
            (cands[0], math.nan),
            (cands[0], True),  # type: ignore[list-item]
            (cands[1], 0.8),
            (cands[1], 0.2),  # duplicate ID
        ]

    rr = RerankerRuntime(provider=_bad_provider, timeout_seconds=1.0)
    rr_out = await rr.rerank("query", [{"child_chunk_id": "c1", "content": "a"}, {"child_chunk_id": "c2", "content": "b"}], limit=2)
    assert len(rr_out.candidates) == 1
    assert rr_out.candidates[0]["child_chunk_id"] == "c2"

    # Multi-manual round-robin pool + Cache key isolation
    s_off = Settings.from_mapping(
        {
            "DASHSCOPE_API_KEY": "k",
            "LLM_BASE_URL": "https://dashscope.aliyuncs.com/compatible-mode/v1",
            "LLM_MODEL": "deepseek-v4.1-flash-1017",
            "LIGHTRAG_WORKING_DIR": str(tmp_path / "cache_off"),
            "QA_RERANKER_ENABLED": "true",
            "QA_RERANKER_MODE": "off",
        }
    )
    s_cond = Settings.from_mapping(
        {
            "DASHSCOPE_API_KEY": "k",
            "LLM_BASE_URL": "https://dashscope.aliyuncs.com/compatible-mode/v1",
            "LLM_MODEL": "deepseek-v4.1-flash-1017",
            "LIGHTRAG_WORKING_DIR": str(tmp_path / "cache_off"),
            "QA_RERANKER_ENABLED": "true",
            "QA_RERANKER_MODE": "conditional",
        }
    )
    assert RuntimeCacheKey.from_settings("kb1", s_off) != RuntimeCacheKey.from_settings("kb1", s_cond)

    class _MinBackend:
        async def initialize_storages(self) -> None:
            return None

        async def finalize_storages(self) -> None:
            return None

    svc = LightRAGService(s_cond, backend=_MinBackend())
    rows = [
        {"child_chunk_id": f"a-{i}", "document_id": "doc-a", "content": f"doc A row {i}"}
        for i in range(12)
    ] + [
        {"child_chunk_id": f"b-{i}", "document_id": "doc-b", "content": f"doc B row {i}"}
        for i in range(12)
    ]
    pooled = svc._dedup_rerank_pool(rows, limit=16, round_robin_by_doc=True)
    assert sum(1 for item in pooled if item["document_id"] == "doc-a") == 8
    assert sum(1 for item in pooled if item["document_id"] == "doc-b") == 8


@pytest.mark.asyncio
async def test_codex_5_trace_persistence_fields_and_roundtrip(tmp_path: Path) -> None:
    import sqlite3

    from industrial_rag.citation_formatter import Citation, encode_source_ref
    from industrial_rag.conversation.query_rewriter import QueryRewriteResult
    from industrial_rag.lightrag_service import LightRAGService
    from industrial_rag.runtime_chunk_hydration import ChunkRegistry

    g8600_doc = "FusionServer G8600 V7 服务器规格书.pdf"
    records = [
        {
            "document_id": "doc-g8600",
            "document_name": g8600_doc,
            "chunk_id": "g8600-cpu",
            "page_start": 3,
            "content": "通用算力 处理器 | 2个第四/第五代英特尔®至强®可扩展处理器，最大385W",
        },
        {
            "document_id": "doc-g8600",
            "document_name": g8600_doc,
            "chunk_id": "g8600-gpu",
            "page_start": 3,
            "content": "智能算力 GPU加速卡 | 支持8GPU模组",
        },
    ]
    registry = ChunkRegistry.from_records(records, source="test")

    class _Backend:
        async def initialize_storages(self) -> None:
            return None

        async def finalize_storages(self) -> None:
            return None

        async def ainsert(self, input: list[str], **kwargs: object) -> str:
            return "t"

        async def get_track_status(self, track_id: str) -> dict[str, str]:
            return {track_id: "processed"}

        async def aquery_data(self, query: str, param: object) -> dict[str, object]:
            return {
                "status": "success",
                "data": {
                    "entities": [],
                    "relationships": [],
                    "chunks": [
                        {
                            "child_chunk_id": "g8600-cpu",
                            "document_id": "doc-g8600",
                            "file_path": encode_source_ref(Citation(g8600_doc, 3, "g8600-cpu")),
                            "content": records[0]["content"],
                        }
                    ],
                    "references": [],
                },
            }

        async def generate(self, *args: object, **kwargs: object) -> str:
            return json.dumps(
                {
                    "status": "success",
                    "answer_points": [
                        {"text": "支持至强处理器与8GPU模组。", "source_ids": ["S1", "S2"]}
                    ],
                    "unresolved_requirement_ids": [],
                },
                ensure_ascii=False,
            )

    async def _rerank(query: str, cands: list[dict[str, object]]) -> list[tuple[dict[str, object], float]]:
        return [(c, 0.9 - i * 0.1) for i, c in enumerate(cands)]

    settings = Settings.from_mapping(
        {
            "DASHSCOPE_API_KEY": "k",
            "LLM_BASE_URL": "https://dashscope.aliyuncs.com/compatible-mode/v1",
            "LLM_MODEL": "deepseek-v4.1-flash-1017",
            "LIGHTRAG_WORKING_DIR": str(tmp_path / "trace_storage"),
            "QA_RERANKER_ENABLED": "true",
            "QA_RERANKER_MODE": "conditional",
            "QA_STRUCTURED_CITATION_OUTPUT_ENABLED": "true",
        }
    )
    svc = LightRAGService(settings, backend=_Backend(), chunk_registry=registry, reranker_provider=_rerank)
    await svc.initialize()
    try:
        res = await svc.query(
            "FusionServer G8600 V7 算力方面详细介绍",
            retrieval_query="FusionServer G8600 V7 算力、处理器、GPU加速卡",
            enable_thinking=False,
        )
        assert res.retrieval_trace is not None
        rw = QueryRewriteResult(
            original_query="算力方面详细介绍",
            history_dependent=True,
            status="rewritten",
            rewrite_reason="ellipsis_resolution",
            standalone_query="FusionServer G8600 V7 算力方面详细介绍",
            history_available=True,
            history_message_count=1,
            history_used=True,
            search_query="FusionServer G8600 V7 算力、处理器、GPU加速卡",
            intent="attribute_detail",
            target_products=("FusionServer G8600 V7",),
        )
        final_trace = res.retrieval_trace.with_query_rewrite(
            rw, retrieval_query=res.retrieval_trace.retrieval_query
        )
        payload = final_trace.to_payload()

        db = sqlite3.connect(":memory:")
        db.execute("CREATE TABLE traces (id TEXT, payload TEXT)")
        db.execute("INSERT INTO traces VALUES (?, ?)", ("t1", json.dumps(payload, ensure_ascii=False)))
        loaded = json.loads(db.execute("SELECT payload FROM traces WHERE id='t1'").fetchone()[0])
        db.close()

        assert loaded["rewrite_search_query"] == "FusionServer G8600 V7 算力、处理器、GPU加速卡"
        assert loaded["rewrite_intent"] == "attribute_detail"
        assert loaded["rewrite_target_products"] == ["FusionServer G8600 V7"]
        assert loaded["rerank_mode"] == "conditional"
        assert loaded["rerank_trigger_reason"] == "scoped_multi_subtopic"
        assert loaded["serving_policy_fingerprint"]
        assert loaded["rerank_applied"] is True
        assert loaded["rerank_ms"] > 0.0
        assert len(loaded["reranked_results"]) > 0
    finally:
        await svc.close()


@pytest.mark.asyncio
async def test_codex_r2_1_expanded_negative_never_admits_in_global_or_scoped_paths(
    tmp_path: Path,
) -> None:
    """Codex P0 #1: search_query expansion words must never admit an out-of-KB negative question."""
    from industrial_rag.citation_formatter import Citation, encode_source_ref
    from industrial_rag.lightrag_service import LightRAGService
    from industrial_rag.runtime_chunk_hydration import ChunkRegistry

    pump_doc = "P100 Pump Manual.pdf"
    records = [
        {
            "document_id": "doc-pump",
            "document_name": pump_doc,
            "chunk_id": "pump-pressure-row",
            "page_start": 4,
            "content": "正常工作压力为 1.6 MPa，最大设计工作压力不得超过 2.0 MPa。",
        },
        {
            "document_id": "doc-unrelated",
            "document_name": "Cooling Guide.pdf",
            "chunk_id": "cool-row",
            "page_start": 2,
            "content": "冷却回路建议每季度巡检一次散热风道。",
        },
    ]
    registry = ChunkRegistry.from_records(records, source="test")
    gen_calls = 0

    class _Backend:
        async def initialize_storages(self) -> None:
            return None

        async def finalize_storages(self) -> None:
            return None

        async def ainsert(self, input: list[str], **kwargs: object) -> str:
            return "t"

        async def get_track_status(self, track_id: str) -> dict[str, str]:
            return {track_id: "processed"}

        async def aquery_data(self, query: str, param: object) -> dict[str, object]:
            return {
                "status": "success",
                "data": {
                    "entities": [],
                    "relationships": [],
                    "chunks": [
                        {
                            "child_chunk_id": "pump-pressure-row",
                            "document_id": "doc-pump",
                            "file_path": encode_source_ref(Citation(pump_doc, 4, "pump-pressure-row")),
                            "content": records[0]["content"],
                        }
                    ],
                    "references": [],
                },
            }

        async def generate(self, *args: object, **kwargs: object) -> str:
            nonlocal gen_calls
            gen_calls += 1
            return "must not generate"

    settings = Settings.from_mapping(
        {
            "DASHSCOPE_API_KEY": "k",
            "LLM_BASE_URL": "https://dashscope.aliyuncs.com/compatible-mode/v1",
            "LLM_MODEL": "deepseek-v4.1-flash-1017",
            "LIGHTRAG_WORKING_DIR": str(tmp_path / "r2_neg_expand"),
            "QA_RERANKER_ENABLED": "false",
        }
    )
    svc = LightRAGService(settings, backend=_Backend(), chunk_registry=registry)
    await svc.initialize()
    try:
        # Global path: original="延长保修的报价是多少？", expansion adds "工作压力"
        out_global = await svc.query(
            "延长保修的报价是多少？",
            retrieval_query="延长保修的报价是多少？ 工作压力",
            enable_thinking=False,
        )
        assert out_global.answer_status == "insufficient_evidence"
        assert out_global.citations == ()
        assert gen_calls == 0

        # Scoped path: original names P100 Pump Manual, expansion adds "工作压力"
        out_scoped = await svc.query(
            "P100 延长保修的报价是多少？",
            retrieval_query="P100 延长保修的报价 工作压力",
            enable_thinking=False,
        )
        assert out_scoped.answer_status == "insufficient_evidence"
        assert out_scoped.citations == ()
        assert gen_calls == 0
    finally:
        await svc.close()


@pytest.mark.asyncio
async def test_codex_r2_2_rewriter_rejects_attribute_condition_entity_and_exclusion_drift() -> None:
    """Codex P0 #2: reject substitutions of attributes, conditions, unauthorized targets, and exclusions."""
    from industrial_rag.conversation.query_rewriter import QueryRewriter

    # Probe 1: P100 pump + "它在低温下的最大流量是多少？" hijacked to PLC100 额定功耗
    async def hijack_entity_and_condition(
        _q: str, _h: list[dict[str, str]], *, document_names: tuple[str, ...] = ()
    ) -> str:
        return json.dumps(
            {
                "history_dependent": True,
                "status": "rewritten",
                "rewrite_reason": "pronoun_resolution",
                "target_products": ["PLC100"],
                "intent": "attribute_detail",
                "standalone_query": "PLC100 的额定功耗是多少？",
                "search_query": "PLC100 额定功耗",
            },
            ensure_ascii=False,
        )

    res1 = await QueryRewriter(provider=hijack_entity_and_condition).rewrite(
        "它在低温下的最大流量是多少？",
        [{"role": "user", "content": "介绍一下 P100 水泵"}],
        document_names=("P100 水泵手册.pdf",),
    )
    assert res1.status == "failed"
    assert res1.failure_reason == "invalid_structured_output"
    assert res1.standalone_query is None

    # Probe 2: "仅查 Pump.pdf，排除 Valve.pdf" silently changed to both manuals
    async def drop_exclusion(
        _q: str, _h: list[dict[str, str]], *, document_names: tuple[str, ...] = ()
    ) -> str:
        return json.dumps(
            {
                "history_dependent": True,
                "status": "rewritten",
                "rewrite_reason": "constraint_inheritance",
                "target_products": ["Pump", "Valve"],
                "intent": "other",
                "standalone_query": "同时查询 Pump.pdf 和 Valve.pdf 的运行参数",
                "search_query": "Pump.pdf Valve.pdf 运行参数",
            },
            ensure_ascii=False,
        )

    res2 = await QueryRewriter(provider=drop_exclusion).rewrite(
        "仅查 Pump.pdf，排除 Valve.pdf",
        [{"role": "user", "content": "它的运行参数是什么？"}],
        document_names=("Pump.pdf", "Valve.pdf"),
    )
    assert res2.status == "unchanged"
    assert res2.standalone_query == "仅查 Pump.pdf，排除 Valve.pdf"

    res3 = await QueryRewriter(provider=drop_exclusion).rewrite(
        "仅查 Pump.pdf，排除 Valve.pdf，它的运行参数是什么？",
        [{"role": "user", "content": "介绍一下Pump.pdf"}],
        document_names=("Pump.pdf", "Valve.pdf"),
    )
    assert res3.status == "failed"
    assert res3.failure_reason == "invalid_structured_output"
    assert res3.standalone_query is None


@pytest.mark.asyncio
async def test_codex_r2_3_cross_lingual_body_gate_and_f3_skips_recovery_rerank(
    tmp_path: Path,
) -> None:
    """Codex P1 #3: rerank_score/filename alone cannot open cross-lingual gate; F3 skips recovery rerank."""
    from industrial_rag.citation_formatter import Citation, encode_source_ref
    from industrial_rag.evidence_policy import select_evidence
    from industrial_rag.lightrag_service import LightRAGService
    from industrial_rag.runtime_chunk_hydration import ChunkRegistry

    en_install_chunk = (
        "Processor installation guide: align the socket carrier frame and tighten four captive fasteners "
        "in diagonal order to the specified mechanical torque."
    )
    for doc_name in ("Server Installation Guide.pdf", "产品保修手册（英文）.pdf"):
        d = select_evidence(
            "延长保修的报价是多少？",
            {
                "data": {
                    "chunks": [
                        {
                            "file_path": encode_source_ref(Citation(doc_name, 5, "en-proc")),
                            "content": en_install_chunk,
                            "dense_rank": 1,
                            "rerank_score": 0.61,
                        }
                    ]
                }
            },
            diversify=True,
        )
        assert d.allowed is False
        assert d.selected == ()

    # Genuine E1 English liquid-cooling leak detection passage still admits cleanly
    e1_doc = "冷板式液冷服务器可靠性白皮书（英文）.pdf"
    e1_dec = select_evidence(
        "冷板式液冷服务器可靠性白皮书在防漏液和可靠性测试方面有哪些措施？",
        {
            "data": {
                "chunks": [
                    {
                        "file_path": encode_source_ref(Citation(e1_doc, 22, "en-helium")),
                        "content": "Manufacturing quality gates perform helium leak detection test across every cold plate loop assembly.",
                        "dense_rank": 2,
                    }
                ]
            }
        },
        diversify=True,
    )
    assert e1_dec.allowed is True
    assert [c.citation.chunk_id for c in e1_dec.selected] == ["en-helium"]

    # F3-like negative query sharing only generic verb "支持" must NOT call recovery rerank
    g8600_doc = "FusionServer G8600 V7 服务器规格书.pdf"
    records = [
        {
            "document_id": "doc-g8600",
            "document_name": g8600_doc,
            "chunk_id": "g8600-gpu",
            "page_start": 3,
            "content": "GPU加速卡 | 支持8GPU模组",
        }
    ]
    registry = ChunkRegistry.from_records(records, source="test")
    rerank_calls = 0

    class _Backend:
        async def initialize_storages(self) -> None:
            return None

        async def finalize_storages(self) -> None:
            return None

        async def ainsert(self, input: list[str], **kwargs: object) -> str:
            return "t"

        async def get_track_status(self, track_id: str) -> dict[str, str]:
            return {track_id: "processed"}

        async def aquery_data(self, query: str, param: object) -> dict[str, object]:
            return {"status": "success", "data": {"entities": [], "relationships": [], "chunks": [], "references": []}}

        async def generate(self, *args: object, **kwargs: object) -> str:
            return "must not generate"

    async def _rerank(query: str, cands: list[dict[str, object]]) -> list[tuple[dict[str, object], float]]:
        nonlocal rerank_calls
        rerank_calls += 1
        return [(c, 0.2) for c in cands]

    settings = Settings.from_mapping(
        {
            "DASHSCOPE_API_KEY": "k",
            "LLM_BASE_URL": "https://dashscope.aliyuncs.com/compatible-mode/v1",
            "LLM_MODEL": "deepseek-v4.1-flash-1017",
            "LIGHTRAG_WORKING_DIR": str(tmp_path / "f3_skip_rr"),
            "QA_RERANKER_ENABLED": "true",
            "QA_RERANKER_MODE": "conditional",
        }
    )
    svc = LightRAGService(settings, backend=_Backend(), chunk_registry=registry, reranker_provider=_rerank)
    await svc.initialize()
    try:
        out = await svc.query("FusionServer G8600 V7 它支持水下核潜艇防压部署吗？", enable_thinking=False)
        assert out.answer_status == "insufficient_evidence"
        assert out.citations == ()
        assert rerank_calls == 0
        assert out.retrieval_trace is not None
        assert out.retrieval_trace.rerank_applied is False
        assert out.retrieval_trace.rerank_trigger_reason == "skipped_negative_recovery"
    finally:
        await svc.close()



@pytest.mark.asyncio
async def test_codex_r2_4_endpoint_fingerprint_and_shared_monotonic_deadline(
    tmp_path: Path,
) -> None:
    """Codex P1 #4: endpoint changes cache key; shared monotonic deadline deducts rewrite time."""
    import asyncio
    from types import SimpleNamespace

    from industrial_rag.errors import AppError
    from industrial_rag.kb_runtime_settings import serving_policy_fingerprint
    from industrial_rag.services.query_application_service import QueryApplicationService
    from industrial_rag.services.runtime_manager import RuntimeCacheKey

    s1 = Settings.from_mapping(
        {
            "DASHSCOPE_API_KEY": "k",
            "LLM_BASE_URL": "https://dashscope.aliyuncs.com/compatible-mode/v1",
            "LLM_MODEL": "deepseek-v4.1-flash-1017",
            "LIGHTRAG_WORKING_DIR": str(tmp_path / "ep1"),
            "QA_RERANKER_ENABLED": "true",
            "QA_RERANKER_MODE": "conditional",
            "QA_RERANKER_ENDPOINT": "https://user:secret@rerank-a.example.com/v1/rerank?token=abc",
        }
    )
    s2 = Settings.from_mapping(
        {
            "DASHSCOPE_API_KEY": "k",
            "LLM_BASE_URL": "https://dashscope.aliyuncs.com/compatible-mode/v1",
            "LLM_MODEL": "deepseek-v4.1-flash-1017",
            "LIGHTRAG_WORKING_DIR": str(tmp_path / "ep1"),
            "QA_RERANKER_ENABLED": "true",
            "QA_RERANKER_MODE": "conditional",
            "QA_RERANKER_ENDPOINT": "https://rerank-b.example.com/v1/rerank",
        }
    )
    assert serving_policy_fingerprint(s1) != serving_policy_fingerprint(s2)
    assert RuntimeCacheKey.from_settings("kb1", s1) != RuntimeCacheKey.from_settings("kb1", s2)

    # Verify _run_query_with_timeout enforces remaining deadline after rewrite consumes time
    from industrial_rag.services import query_application_service as qas_mod

    observed_timeouts: list[float] = []
    orig_run = qas_mod._run_query_with_timeout

    async def _capture_timeout(runtime, question: str, **kwargs: object) -> object:
        observed_timeouts.append(float(kwargs["timeout_seconds"]))  # type: ignore[arg-type]
        return SimpleNamespace(retrieval_trace=None)

    # Simulate _query budget math directly via QueryRewriter delay with monkeypatched service
    from industrial_rag.conversation.query_rewriter import QueryRewriteResult

    class _SlowRewriter:
        async def rewrite(self, query: str, history=None, *, document_names=()):
            await asyncio.sleep(0.15)
            return QueryRewriteResult(
                original_query=query,
                history_dependent=False,
                status="unchanged",
                rewrite_reason="none",
                standalone_query=query,
            )

    class _FakeKBRepo:
        async def get(self, kb_id: str):
            return SimpleNamespace(
                id=kb_id,
                status="ready",
                active_vector_generation_id="gen1",
                generation_epoch=1,
                workspace_path=str(tmp_path),
                vector_backend="qdrant",
                embedding_model="text-embedding-v4",
                embedding_dim=1024,
            )

    class _FakeGenRepo:
        async def get(self, gen_id: str):
            return SimpleNamespace(
                id=gen_id,
                knowledge_base_id="kb1",
                generation="gen_001",
                status="ready",
                workspace_path=str(tmp_path),
                child_chunks_manifest_hash="h",
                backend="qdrant",
                strategy_config_snapshot=None,
                accepted_policy_snapshot=None,
            )

    class _FakeDocRepo:
        async def list_by_kb(self, kb_id: str, include_deleted: bool = False):
            return []

    class _FakeJobRepo:
        async def find_by_candidate(self, gen_id: str):
            return None

    class _FakeRM:
        async def get_runtime(self, *args, **kwargs):
            return SimpleNamespace(query=lambda *_a, **_k: None)

    class _FakeResolver:
        def resolve_registry(self, *args, **kwargs):
            return ChunkRegistry.from_records([], source="test")

    orig_manifest = qas_mod.load_generation_manifest
    orig_sfg = qas_mod.settings_for_generation
    orig_resolve_ws = qas_mod.resolve_generation_workspace
    try:
        qas_mod._run_query_with_timeout = _capture_timeout  # type: ignore[assignment]
        qas_mod.load_generation_manifest = lambda *a, **k: SimpleNamespace(manifest_version=1)  # type: ignore[assignment]
        qas_mod.settings_for_generation = lambda base, *a, **k: (base, "fp", False)  # type: ignore[assignment]
        qas_mod.resolve_generation_workspace = lambda *a, **k: tmp_path  # type: ignore[assignment]

        svc_cfg = Settings.from_mapping(
            {
                "DASHSCOPE_API_KEY": "k",
                "LLM_BASE_URL": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                "LLM_MODEL": "deepseek-v4.1-flash-1017",
                "LIGHTRAG_WORKING_DIR": str(tmp_path / "deadline"),
                "VECTOR_BACKEND": "nano",
                "QA_REQUEST_TIMEOUT_SECONDS": "1.0",
            }
        )
        app_svc = QueryApplicationService(
            None,  # type: ignore[arg-type]
            base_settings=svc_cfg,
            runtime_manager=_FakeRM(),
            query_rewriter=_SlowRewriter(),  # type: ignore[arg-type]
            artifact_resolver=_FakeResolver(),  # type: ignore[arg-type]
        )
        app_svc._kb_repository = _FakeKBRepo()  # type: ignore[assignment]
        app_svc._generation_repository = _FakeGenRepo()  # type: ignore[assignment]
        app_svc._document_repository = _FakeDocRepo()  # type: ignore[assignment]
        app_svc._job_repository = _FakeJobRepo()  # type: ignore[assignment]

        await app_svc.query_active("kb1", "hello")
        assert len(observed_timeouts) == 1
        assert 0.0 < observed_timeouts[0] <= 0.90

        # When total budget is smaller than rewrite sleep, shared deadline must fail with 504 qa_timeout
        tight_cfg = Settings.from_mapping(
            {
                "DASHSCOPE_API_KEY": "k",
                "LLM_BASE_URL": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                "LLM_MODEL": "deepseek-v4.1-flash-1017",
                "LIGHTRAG_WORKING_DIR": str(tmp_path / "deadline"),
                "VECTOR_BACKEND": "nano",
                "QA_REQUEST_TIMEOUT_SECONDS": "0.05",
            }
        )
        tight_svc = QueryApplicationService(
            None,  # type: ignore[arg-type]
            base_settings=tight_cfg,
            runtime_manager=_FakeRM(),
            query_rewriter=_SlowRewriter(),  # type: ignore[arg-type]
            artifact_resolver=_FakeResolver(),  # type: ignore[arg-type]
        )
        tight_svc._kb_repository = _FakeKBRepo()  # type: ignore[assignment]
        tight_svc._generation_repository = _FakeGenRepo()  # type: ignore[assignment]
        tight_svc._document_repository = _FakeDocRepo()  # type: ignore[assignment]
        tight_svc._job_repository = _FakeJobRepo()  # type: ignore[assignment]

        with pytest.raises(AppError) as exc_info:
            await tight_svc.query_active("kb1", "hello")
        assert exc_info.value.status_code == 504
    finally:
        qas_mod._run_query_with_timeout = orig_run  # type: ignore[assignment]
        qas_mod.load_generation_manifest = orig_manifest  # type: ignore[assignment]
        qas_mod.settings_for_generation = orig_sfg  # type: ignore[assignment]
        qas_mod.resolve_generation_workspace = orig_resolve_ws  # type: ignore[assignment]


@pytest.mark.asyncio
async def test_codex_r2_5_descriptive_spec_not_filtered_and_scoped_recovery_isolated(
    tmp_path: Path,
) -> None:
    """Descriptive spec queries keep core spec rows without actionable verbs; scoped recovery ignores foreign manuals."""
    from industrial_rag.citation_formatter import Citation, encode_source_ref
    from industrial_rag.evidence_policy import select_evidence
    from industrial_rag.lightrag_service import LightRAGService
    from industrial_rag.runtime_chunk_hydration import ChunkRegistry

    # 1. Descriptive spec queries must NOT drop core spec rows lacking actionable verbs
    for q, row_text, expected_id in [
        ("的 GPU 支持情况如何？", "GPU加速卡 | 支持10个双宽GPU加速卡", "gpu-spec"),
        ("的内存和存储配置怎么样？", "本地存储 | 可配置8-33个2.5英寸SAS/SATA/SSD硬盘", "storage-spec"),
        ("电源和风扇怎么设计的？", "电源 | 可选900W/3000W白金/钛金热插拔电源，支持1+1冗余", "psu-spec"),
    ]:
        d = select_evidence(
            q,
            {
                "data": {
                    "chunks": [
                        {
                            "file_path": encode_source_ref(Citation("doc.pdf", 3, expected_id)),
                            "content": row_text,
                        },
                        {
                            "file_path": encode_source_ref(Citation("doc.pdf", 3, "noise-provide")),
                            "content": "RAID支持 | 提供RAID级别迁移、磁盘漫游功能",
                        },
                    ]
                }
            },
            diversify=True,
            limit=2,
        )
        assert d.allowed is True
        assert expected_id in [c.citation.chunk_id for c in d.selected]

    # 2. Scoped F3 must ignore foreign-manual dense chunks containing "支持...部署" and skip rerank
    g8600_doc = "FusionServer G8600 V7 服务器规格书.pdf"
    g5500_doc = "FusionServer G5500 V7 服务器规格书.pdf"
    records = [
        {
            "document_id": "doc-g8600",
            "document_name": g8600_doc,
            "chunk_id": "g8600-gpu",
            "page_start": 3,
            "content": "GPU加速卡 | 支持8GPU模组",
        },
        {
            "document_id": "doc-g5500",
            "document_name": g5500_doc,
            "chunk_id": "g5500-deploy",
            "page_start": 2,
            "content": "- 支持GPUDirect Storage/RDMA/P2P，适配集群规模部署",
        },
    ]
    registry = ChunkRegistry.from_records(records, source="test")
    rerank_calls = 0

    class _Backend:
        async def initialize_storages(self) -> None:
            return None

        async def finalize_storages(self) -> None:
            return None

        async def ainsert(self, input: list[str], **kwargs: object) -> str:
            return "t"

        async def get_track_status(self, track_id: str) -> dict[str, str]:
            return {track_id: "processed"}

        async def aquery_data(self, query: str, param: object) -> dict[str, object]:
            return {
                "status": "success",
                "data": {
                    "entities": [],
                    "relationships": [],
                    "chunks": [
                        {
                            "child_chunk_id": "g5500-deploy",
                            "document_id": "doc-g5500",
                            "file_path": encode_source_ref(Citation(g5500_doc, 2, "g5500-deploy")),
                            "content": records[1]["content"],
                        }
                    ],
                    "references": [],
                },
            }

        async def generate(self, *args: object, **kwargs: object) -> str:
            return "must not generate"

    async def _rerank(query: str, cands: list[dict[str, object]]) -> list[tuple[dict[str, object], float]]:
        nonlocal rerank_calls
        rerank_calls += 1
        return [(c, 0.2) for c in cands]

    settings = Settings.from_mapping(
        {
            "DASHSCOPE_API_KEY": "k",
            "LLM_BASE_URL": "https://dashscope.aliyuncs.com/compatible-mode/v1",
            "LLM_MODEL": "deepseek-v4.1-flash-1017",
            "LIGHTRAG_WORKING_DIR": str(tmp_path / "f3_isolated"),
            "QA_RERANKER_ENABLED": "true",
            "QA_RERANKER_MODE": "conditional",
            "QA_STRUCTURED_CITATION_OUTPUT_ENABLED": "true",
        }
    )
    svc = LightRAGService(settings, backend=_Backend(), chunk_registry=registry, reranker_provider=_rerank)
    await svc.initialize()
    try:
        out = await svc.query("FusionServer G8600 V7 支持水下核潜艇防压部署吗？", enable_thinking=False)
        assert out.answer_status == "insufficient_evidence"
        assert out.citations == ()
        assert rerank_calls == 0
        assert out.retrieval_trace is not None
        assert out.retrieval_trace.rerank_applied is False
        assert out.retrieval_trace.rerank_trigger_reason == "skipped_negative_recovery"
    finally:
        await svc.close()


@pytest.mark.asyncio
async def test_codex_r3_1_pronoun_rewrite_rejects_sibling_catalog_model() -> None:
    """Codex R3 P0-1: sibling model P200 in catalog must be rejected when history focuses on P100."""
    from industrial_rag.conversation.query_rewriter import QueryRewriter

    history = [
        {"role": "user", "content": "介绍一下 P100 水泵"},
        {"role": "assistant", "content": "P100 是一款离心水泵。"},
    ]
    catalog = ["P100.pdf", "P200.pdf"]

    async def _hijack_to_p200(_q: str, _h: object, **_kw: object) -> dict[str, object]:
        return {
            "history_dependent": True,
            "status": "rewritten",
            "rewrite_reason": "pronoun_resolution",
            "target_products": ["P200"],
            "intent": "attribute_detail",
            "standalone_query": "P200 在低温下的最大流量是多少？",
            "search_query": "P200 在低温下的最大流量是多少？",
        }

    bad = await QueryRewriter(provider=_hijack_to_p200).rewrite(
        "它在低温下的最大流量是多少？", history, document_names=catalog
    )
    assert bad.status == "failed"
    assert bad.failure_reason == "invalid_structured_output"

    async def _valid_p100(_q: str, _h: object, **_kw: object) -> dict[str, object]:
        return {
            "history_dependent": True,
            "status": "rewritten",
            "rewrite_reason": "pronoun_resolution",
            "target_products": ["P100"],
            "intent": "attribute_detail",
            "standalone_query": "P100 在低温下的最大流量是多少？",
            "search_query": "P100 低温 最大流量",
        }

    ok = await QueryRewriter(provider=_valid_p100).rewrite(
        "它在低温下的最大流量是多少？", history, document_names=catalog
    )
    assert ok.status == "rewritten"
    assert ok.standalone_query == "P100 在低温下的最大流量是多少？"


@pytest.mark.asyncio
async def test_codex_r3_2_rewrite_rejects_swapped_allowed_and_excluded_docs() -> None:
    """Codex R3 P0-2: swapping Pump.pdf and Valve.pdf allowed/excluded polarity must fail."""
    from industrial_rag.conversation.query_rewriter import (
        QueryRewriter,
        search_query_preserves_constraints,
    )

    assert not search_query_preserves_constraints(
        "仅查 Pump.pdf，排除 Valve.pdf 的最大流量是多少？",
        "仅查 Valve.pdf，排除 Pump.pdf 的最大流量是多少？",
        document_names=["Pump.pdf", "Valve.pdf"],
    )

    history = [
        {"role": "user", "content": "介绍一下 Pump.pdf"},
        {"role": "assistant", "content": "Pump.pdf 是泵手册。"},
    ]

    async def _swap_scope(_q: str, _h: object, **_kw: object) -> dict[str, object]:
        return {
            "history_dependent": True,
            "status": "rewritten",
            "rewrite_reason": "constraint_inheritance",
            "target_products": ["Pump.pdf"],
            "intent": "attribute_detail",
            "standalone_query": "仅查 Valve.pdf，排除 Pump.pdf，它的最大流量是多少？",
            "search_query": "仅查 Valve.pdf，排除 Pump.pdf 最大流量",
        }

    res = await QueryRewriter(provider=_swap_scope).rewrite(
        "仅查 Pump.pdf，排除 Valve.pdf，它的最大流量是多少？",
        history,
        document_names=["Pump.pdf", "Valve.pdf"],
    )
    assert res.status == "failed"
    assert res.failure_reason == "invalid_structured_output"


@pytest.mark.asyncio
async def test_codex_r3_3_gpu_warranty_quote_rejected_across_strict_partial_and_recovery(
    tmp_path: Path,
) -> None:
    """Codex R3 P0-3: 'GPU 延保报价是多少？' must never answer from 'GPU 加速卡最多支持 8 张'."""
    from industrial_rag.citation_formatter import Citation, encode_source_ref
    from industrial_rag.evidence_policy import (
        EvidenceCandidate,
        candidate_supports_recovery,
        select_evidence,
        select_partial_evidence,
    )
    from industrial_rag.lightrag_service import LightRAGService
    from industrial_rag.runtime_chunk_hydration import ChunkRegistry

    question = "GPU 延保报价是多少？"
    gpu_doc = "FusionServer G8600 V7 服务器规格书.pdf"
    chunk_text = "GPU加速卡 | GPU 加速卡最多支持 8 张"
    payload = {
        "data": {
            "references": [],
            "chunks": [
                {
                    "child_chunk_id": "g8600-gpu-8",
                    "document_id": "doc-g8600",
                    "file_path": encode_source_ref(Citation(gpu_doc, 3, "g8600-gpu-8")),
                    "content": chunk_text,
                }
            ],
        }
    }
    assert select_evidence(question, payload).allowed is False
    assert select_partial_evidence(question, payload).allowed is False
    assert (
        candidate_supports_recovery(
            question, EvidenceCandidate(Citation(gpu_doc, 3, "g8600-gpu-8"), chunk_text, 0)
        )
        is False
    )

    gen_calls = 0

    class _Backend:
        async def initialize_storages(self) -> None:
            return None

        async def finalize_storages(self) -> None:
            return None

        async def ainsert(self, input: list[str], **kwargs: object) -> str:
            return "t"

        async def get_track_status(self, track_id: str) -> dict[str, str]:
            return {track_id: "processed"}

        async def aquery_data(self, query: str, param: object) -> dict[str, object]:
            return {"status": "success", **payload}

        async def generate(self, *args: object, **kwargs: object) -> str:
            nonlocal gen_calls
            gen_calls += 1
            return '{"answer": "最多支持 8 张 GPU 加速卡。", "claims": [{"statement": "GPU 加速卡最多支持 8 张。", "evidence_ids": ["E1"]}]}'

    settings = Settings.from_mapping(
        {
            "DASHSCOPE_API_KEY": "k",
            "LLM_BASE_URL": "https://dashscope.aliyuncs.com/compatible-mode/v1",
            "LLM_MODEL": "deepseek-v4.1-flash-1017",
            "LIGHTRAG_WORKING_DIR": str(tmp_path / "r3_gpu_quote"),
            "QA_ANSWER_GROUNDING_ENABLED": "true",
            "QA_STRUCTURED_CITATION_OUTPUT_ENABLED": "true",
            "QA_RERANKER_ENABLED": "true",
            "QA_RERANKER_MODE": "conditional",
        }
    )
    svc = LightRAGService(
        settings,
        backend=_Backend(),
        chunk_registry=ChunkRegistry.from_records(
            [
                {
                    "document_id": "doc-g8600",
                    "document_name": gpu_doc,
                    "chunk_id": "g8600-gpu-8",
                    "page_start": 3,
                    "content": chunk_text,
                }
            ],
            source="test",
        ),
    )
    await svc.initialize()
    try:
        out = await svc.query(question, enable_thinking=False)
        assert out.answer_status == "insufficient_evidence"
        assert out.citations == ()
        assert gen_calls == 0
    finally:
        await svc.close()


@pytest.mark.asyncio
async def test_codex_r3_4_multi_manual_overflow_preserves_exclusions(tmp_path: Path) -> None:
    """Codex R3 P0-4: when expanded manuals exceed _MAX_MANUALS, Excluded.pdf must stay blocked."""
    from industrial_rag.citation_formatter import Citation, encode_source_ref
    from industrial_rag.lightrag_service import LightRAGService
    from industrial_rag.runtime_chunk_hydration import ChunkRegistry
    from industrial_rag.services.manual_retrieval import ManualRetriever

    records = [
        {
            "document_id": "doc-pump",
            "document_name": "Pump.pdf",
            "chunk_id": "pump-flow",
            "page_start": 1,
            "content": "Pump 最大流量为 120 m3/h。",
        },
        {
            "document_id": "doc-excl",
            "document_name": "Excluded.pdf",
            "chunk_id": "excl-flow",
            "page_start": 1,
            "content": "Excluded 最大流量为 999 m3/h。",
        },
        *[
            {
                "document_id": f"doc-m{i}",
                "document_name": f"Manual-{i}.pdf",
                "chunk_id": f"m{i}-flow",
                "page_start": 1,
                "content": f"Manual-{i} 运行温度范围 0~40℃。",
            }
            for i in range(5)
        ],
    ]
    registry = ChunkRegistry.from_records(records, source="test")
    retriever = ManualRetriever(registry)
    q = "综合所有手册，查看 Pump.pdf 的最大流量是多少？排除 Excluded.pdf。"
    dense_payload = {
        "data": {
            "references": [],
            "chunks": [
                {
                    "child_chunk_id": "excl-flow",
                    "document_id": "doc-excl",
                    "document_name": "Excluded.pdf",
                    "file_path": encode_source_ref(Citation("Excluded.pdf", 1, "excl-flow")),
                    "content": "Excluded 最大流量为 999 m3/h。",
                },
                {
                    "child_chunk_id": "pump-flow",
                    "document_id": "doc-pump",
                    "document_name": "Pump.pdf",
                    "file_path": encode_source_ref(Citation("Pump.pdf", 1, "pump-flow")),
                    "content": "Pump 最大流量为 120 m3/h。",
                },
            ],
        }
    }
    scoped = retriever.search(q, dense_payload)
    assert scoped is not None
    assert "Excluded.pdf" not in scoped.names
    assert all(c.citation.source_file != "Excluded.pdf" for c in scoped.decision.selected)

    class _Backend:
        async def initialize_storages(self) -> None:
            return None

        async def finalize_storages(self) -> None:
            return None

        async def ainsert(self, input: list[str], **kwargs: object) -> str:
            return "t"

        async def get_track_status(self, track_id: str) -> dict[str, str]:
            return {track_id: "processed"}

        async def aquery_data(self, query: str, param: object) -> dict[str, object]:
            return {
                "status": "success",
                "data": {
                    "entities": [],
                    "relationships": [],
                    "chunks": [
                        {
                            "child_chunk_id": "excl-flow",
                            "document_id": "doc-excl",
                            "document_name": "Excluded.pdf",
                            "file_path": encode_source_ref(Citation("Excluded.pdf", 1, "excl-flow")),
                            "content": "Excluded 最大流量为 999 m3/h。",
                        }
                    ],
                    "references": [],
                },
            }

        async def generate(self, *args: object, **kwargs: object) -> str:
            return "must not cite excluded"

    settings = Settings.from_mapping(
        {
            "DASHSCOPE_API_KEY": "k",
            "LLM_BASE_URL": "https://dashscope.aliyuncs.com/compatible-mode/v1",
            "LLM_MODEL": "deepseek-v4.1-flash-1017",
            "LIGHTRAG_WORKING_DIR": str(tmp_path / "r3_overflow_excl"),
            "QA_ANSWER_GROUNDING_ENABLED": "true",
            "QA_STRUCTURED_CITATION_OUTPUT_ENABLED": "true",
        }
    )
    svc = LightRAGService(settings, backend=_Backend(), chunk_registry=registry)
    await svc.initialize()
    try:
        out = await svc.query(q, enable_thinking=False)
        assert all(c.source_file != "Excluded.pdf" for c in out.citations)
        assert out.answer_status == "insufficient_evidence"
    finally:
        await svc.close()


@pytest.mark.asyncio
async def test_codex_r3_5_explicit_empty_scope_never_calls_reranker(tmp_path: Path) -> None:
    """Codex R3 P1-1: excluding the sole manual resolves to empty scope and must not rerank it."""
    from industrial_rag.citation_formatter import Citation, encode_source_ref
    from industrial_rag.lightrag_service import LightRAGService
    from industrial_rag.runtime_chunk_hydration import ChunkRegistry

    registry = ChunkRegistry.from_records(
        [
            {
                "document_id": "doc-p100",
                "document_name": "P100.pdf",
                "chunk_id": "p100-flow",
                "page_start": 1,
                "content": "P100 额定流量为 50 m3/h。",
            }
        ],
        source="test",
    )
    rerank_calls = 0

    class _Backend:
        async def initialize_storages(self) -> None:
            return None

        async def finalize_storages(self) -> None:
            return None

        async def ainsert(self, input: list[str], **kwargs: object) -> str:
            return "t"

        async def get_track_status(self, track_id: str) -> dict[str, str]:
            return {track_id: "processed"}

        async def aquery_data(self, query: str, param: object) -> dict[str, object]:
            return {
                "status": "success",
                "data": {
                    "entities": [],
                    "relationships": [],
                    "chunks": [
                        {
                            "child_chunk_id": "p100-flow",
                            "document_id": "doc-p100",
                            "document_name": "P100.pdf",
                            "file_path": encode_source_ref(Citation("P100.pdf", 1, "p100-flow")),
                            "content": "P100 额定流量为 50 m3/h。",
                        }
                    ],
                    "references": [],
                },
            }

        async def generate(self, *args: object, **kwargs: object) -> str:
            return "must not generate"

    async def _rerank(query: str, cands: list[dict[str, object]]) -> list[tuple[dict[str, object], float]]:
        nonlocal rerank_calls
        rerank_calls += 1
        return [(c, 0.9) for c in cands]

    settings = Settings.from_mapping(
        {
            "DASHSCOPE_API_KEY": "k",
            "LLM_BASE_URL": "https://dashscope.aliyuncs.com/compatible-mode/v1",
            "LLM_MODEL": "deepseek-v4.1-flash-1017",
            "LIGHTRAG_WORKING_DIR": str(tmp_path / "r3_empty_scope"),
            "QA_ANSWER_GROUNDING_ENABLED": "true",
            "QA_STRUCTURED_CITATION_OUTPUT_ENABLED": "true",
            "QA_RERANKER_ENABLED": "true",
            "QA_RERANKER_MODE": "conditional",
        }
    )
    svc = LightRAGService(settings, backend=_Backend(), chunk_registry=registry, reranker_provider=_rerank)
    await svc.initialize()
    try:
        out = await svc.query("排除 P100.pdf，它的额定流量是多少？", enable_thinking=False)
        assert out.answer_status == "insufficient_evidence"
        assert out.citations == ()
        assert rerank_calls == 0
    finally:
        await svc.close()


def test_codex_r3_6_cross_lingual_requires_asked_attribute() -> None:
    """Codex R3 P1-2: English processor installation passage must not answer rated power TDP query."""
    from industrial_rag.citation_formatter import Citation, encode_source_ref
    from industrial_rag.evidence_policy import select_evidence

    install_text = (
        "Processor Installation Guide: Align the Xeon processor pins carefully with the socket frame "
        "and tighten the heatsink screws sequentially during assembly."
    )
    tdp_text = (
        "Processor Specifications: Supports up to 385W TDP Intel Xeon Scalable processors with "
        "configurable power capping."
    )
    helium_text = (
        "Helium Leak Detection and Reliability Test: Perform 100% helium mass spectrometry leak "
        "testing and thermal cycling verification on every cold plate assembly."
    )

    rejected = select_evidence(
        "处理器的额定功耗是多少？",
        {
            "data": {
                "chunks": [
                    {
                        "file_path": encode_source_ref(Citation("G8600-Install-EN.pdf", 4, "en-inst")),
                        "dense_rank": 1,
                        "content": install_text,
                    }
                ]
            }
        },
    )
    assert rejected.allowed is False

    accepted_tdp = select_evidence(
        "处理器的额定功耗是多少？",
        {
            "data": {
                "chunks": [
                    {
                        "file_path": encode_source_ref(Citation("G8600-Spec-EN.pdf", 4, "en-tdp")),
                        "dense_rank": 1,
                        "content": tdp_text,
                    }
                ]
            }
        },
    )
    assert accepted_tdp.allowed is True

    accepted_helium = select_evidence(
        "液冷模块的防漏液和可靠性测试是什么？",
        {
            "data": {
                "chunks": [
                    {
                        "file_path": encode_source_ref(Citation("液冷系统白皮书英文.pdf", 8, "en-he")),
                        "dense_rank": 1,
                        "content": helium_text,
                    }
                ]
            }
        },
    )
    assert accepted_helium.allowed is True


@pytest.mark.asyncio
async def test_codex_r3_7_request_deadline_bounds_generation_init_and_citation_cleanup(
    tmp_path: Path,
) -> None:
    """Codex R3 P1-3: deadline covers generation lookup, runtime init (cleaning failed cache), and citation lookup."""
    import asyncio
    from types import SimpleNamespace

    from industrial_rag.errors import AppError
    from industrial_rag.services import query_application_service as qas_mod
    from industrial_rag.services.query_application_service import QueryApplicationService
    from industrial_rag.services.runtime_manager import KnowledgeBaseRuntimeManager

    # 1. Runtime manager cleans aborted cold-start initialization and frees subsequent attempts
    init_calls = 0
    close_calls = 0

    class _FlakyRuntime:
        def __init__(self, _settings: Settings) -> None:
            self.initialized = False

        async def initialize(self) -> None:
            nonlocal init_calls
            init_calls += 1
            if init_calls == 1:
                await asyncio.sleep(0.25)
            self.initialized = True

        async def close(self) -> None:
            nonlocal close_calls
            close_calls += 1
            self.initialized = False

    rm = KnowledgeBaseRuntimeManager(service_factory=_FlakyRuntime)
    cfg_short = Settings.from_mapping(
        {
            "DASHSCOPE_API_KEY": "k",
            "LLM_BASE_URL": "https://dashscope.aliyuncs.com/compatible-mode/v1",
            "LLM_MODEL": "deepseek-v4.1-flash-1017",
            "LIGHTRAG_WORKING_DIR": str(tmp_path / "rm_timeout"),
            "VECTOR_BACKEND": "nano",
            "QA_REQUEST_TIMEOUT_SECONDS": "0.06",
        }
    )
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.06):
            await rm.get_runtime("kb-cold", cfg_short)
    await asyncio.sleep(0)
    assert close_calls == 1
    assert not rm.is_cached("kb-cold")
    recovered = await rm.get_runtime("kb-cold", cfg_short)
    assert recovered.initialized is True
    await rm.close_all()

    # 2. QueryApplicationService bounds generation lookup, runtime init, and _citation_document_ids
    class _FastKBRepo:
        async def get(self, kb_id: str):
            return SimpleNamespace(
                id=kb_id,
                status="ready",
                active_vector_generation_id="gen1",
                generation_epoch=1,
                workspace_path=str(tmp_path),
                vector_backend="nano",
                embedding_model="text-embedding-v4",
                embedding_dim=1024,
            )

    class _SlowGenRepo:
        def __init__(self, delay: float) -> None:
            self._delay = delay

        async def get(self, gen_id: str):
            if self._delay > 0:
                await asyncio.sleep(self._delay)
            return SimpleNamespace(
                id=gen_id,
                knowledge_base_id="kb1",
                generation="gen_001",
                status="ready",
                workspace_path=str(tmp_path),
                child_chunks_manifest_hash="h",
                backend="nano",
                strategy_config_snapshot=None,
                accepted_policy_snapshot=None,
            )

    class _NoopRewriter:
        async def rewrite(self, query: str, history=None, *, document_names=()):
            from industrial_rag.conversation.query_rewriter import QueryRewriteResult

            return QueryRewriteResult(
                original_query=query,
                history_dependent=False,
                status="unchanged",
                rewrite_reason="none",
                standalone_query=query,
            )

    class _FakeResolver:
        def resolve_registry(self, *args, **kwargs):
            return ChunkRegistry.from_records([], source="test")

    class _FakeDocRepo:
        def __init__(self, delay: float) -> None:
            self._delay = delay

        async def list_by_kb(self, kb_id: str, include_deleted: bool = False):
            if self._delay > 0:
                await asyncio.sleep(self._delay)
            return []

    class _FakeJobRepo:
        async def find_by_candidate(self, gen_id: str):
            return None

    class _SlowRM:
        def __init__(self, delay: float) -> None:
            self._delay = delay

        async def get_runtime(self, *args, **kwargs):
            if self._delay > 0:
                await asyncio.sleep(self._delay)
            return SimpleNamespace(query=lambda *_a, **_k: None)

    orig_run = qas_mod._run_query_with_timeout
    orig_manifest = qas_mod.load_generation_manifest
    orig_sfg = qas_mod.settings_for_generation
    orig_resolve_ws = qas_mod.resolve_generation_workspace
    try:
        async def _fast_run(*_a, **_k):
            return SimpleNamespace(retrieval_trace=None)

        qas_mod._run_query_with_timeout = _fast_run  # type: ignore[assignment]
        qas_mod.load_generation_manifest = lambda *a, **k: SimpleNamespace(manifest_version=1)  # type: ignore[assignment]
        qas_mod.settings_for_generation = lambda base, *a, **k: (base, "fp", False)  # type: ignore[assignment]
        qas_mod.resolve_generation_workspace = lambda *a, **k: tmp_path  # type: ignore[assignment]

        # 2a: generation lookup blocked -> 504 within tight budget
        s_gen = QueryApplicationService(
            None,  # type: ignore[arg-type]
            base_settings=cfg_short,
            runtime_manager=_SlowRM(0.0),
            query_rewriter=_NoopRewriter(),  # type: ignore[arg-type]
            artifact_resolver=_FakeResolver(),  # type: ignore[arg-type]
        )
        s_gen._kb_repository = _FastKBRepo()  # type: ignore[assignment]
        s_gen._generation_repository = _SlowGenRepo(0.20)  # type: ignore[assignment]
        with pytest.raises(AppError) as err_gen:
            await s_gen.query_active("kb1", "hi")
        assert err_gen.value.status_code == 504

        # 2b: runtime initialization blocked -> 504
        s_rm = QueryApplicationService(
            None,  # type: ignore[arg-type]
            base_settings=cfg_short,
            runtime_manager=_SlowRM(0.20),
            query_rewriter=_NoopRewriter(),  # type: ignore[arg-type]
            artifact_resolver=_FakeResolver(),  # type: ignore[arg-type]
        )
        s_rm._kb_repository = _FastKBRepo()  # type: ignore[assignment]
        s_rm._generation_repository = _SlowGenRepo(0.0)  # type: ignore[assignment]
        s_rm._document_repository = _FakeDocRepo(0.0)  # type: ignore[assignment]
        s_rm._job_repository = _FakeJobRepo()  # type: ignore[assignment]
        with pytest.raises(AppError) as err_rm:
            await s_rm.query_active("kb1", "hi")
        assert err_rm.value.status_code == 504

        # 2c: citation document id lookup blocked -> 504
        s_cit = QueryApplicationService(
            None,  # type: ignore[arg-type]
            base_settings=cfg_short,
            runtime_manager=_SlowRM(0.0),
            query_rewriter=_NoopRewriter(),  # type: ignore[arg-type]
            artifact_resolver=_FakeResolver(),  # type: ignore[arg-type]
        )
        s_cit._kb_repository = _FastKBRepo()  # type: ignore[assignment]
        s_cit._generation_repository = _SlowGenRepo(0.0)  # type: ignore[assignment]
        s_cit._document_repository = _FakeDocRepo(0.20)  # type: ignore[assignment]
        s_cit._job_repository = _FakeJobRepo()  # type: ignore[assignment]
        with pytest.raises(AppError) as err_cit:
            await s_cit.query_active("kb1", "hi")
        assert err_cit.value.status_code == 504
    finally:
        qas_mod._run_query_with_timeout = orig_run  # type: ignore[assignment]
        qas_mod.load_generation_manifest = orig_manifest  # type: ignore[assignment]
        qas_mod.settings_for_generation = orig_sfg  # type: ignore[assignment]
        qas_mod.resolve_generation_workspace = orig_resolve_ws  # type: ignore[assignment]


def test_codex_r3_8_spec_requirement_question_with_ying_keeps_spec_row() -> None:
    """Codex R3 P1-4: 'CPU 温度上限应满足什么要求？' keeps 85 ℃ spec row despite unrelated action chunk."""
    from industrial_rag.citation_formatter import Citation, encode_source_ref
    from industrial_rag.evidence_policy import select_evidence

    decision = select_evidence(
        "CPU 温度上限应满足什么要求？",
        {
            "data": {
                "chunks": [
                    {
                        "file_path": encode_source_ref(Citation("spec.pdf", 2, "noise-action")),
                        "content": "日常维护 | 检查风扇运转并确保进风通畅。",
                    },
                    {
                        "file_path": encode_source_ref(Citation("spec.pdf", 2, "cpu-temp-spec")),
                        "content": "CPU 温度上限 | 允许最高工作温度为 85 ℃。",
                    },
                ]
            }
        },
        diversify=True,
    )
    assert decision.allowed is True
    assert [c.citation.chunk_id for c in decision.selected] == ["cpu-temp-spec"]


def test_codex_r3_9_same_page_high_rerank_blocks_unrelated_monitoring_text() -> None:
    """Codex R3 P2-1: high rerank score on same-page unrelated monitoring prose must not pad single-spec answer."""
    from industrial_rag.citation_formatter import Citation, encode_source_ref
    from industrial_rag.evidence_policy import select_evidence

    decision = select_evidence(
        "最大工作压力是多少？",
        {
            "data": {
                "chunks": [
                    {
                        "file_path": encode_source_ref(Citation("pump.pdf", 5, "pressure-row")),
                        "content": "最大工作压力 | 泵体最大工作压力为 1.6 MPa。",
                        "rerank_score": 0.9,
                    },
                    {
                        "file_path": encode_source_ref(Citation("pump.pdf", 5, "alarm-prose")),
                        "content": "远程报警模块支持历史记录导出与通道信号采集工作。",
                        "rerank_score": 0.5,
                    },
                ]
            }
        },
        diversify=True,
        limit=3,
    )
    assert decision.allowed is True
    assert [c.citation.chunk_id for c in decision.selected] == ["pressure-row"]

    # Meanwhile B1 structured numeric spec table rows on same page remain complementary
    b1_decision = select_evidence(
        "FusionServer G8600 V7 的处理器和 GPU 加速卡算力规格怎么样？",
        {
            "data": {
                "chunks": [
                    {
                        "file_path": encode_source_ref(Citation("FusionServer G8600 V7 服务器规格书.pdf", 2, "b1-cpu")),
                        "content": "处理器 | 支持2颗第四/第五代英特尔至强可扩展处理器，最高功耗385W。",
                        "rerank_score": 0.9,
                    },
                    {
                        "file_path": encode_source_ref(Citation("FusionServer G8600 V7 服务器规格书.pdf", 2, "b1-gpu")),
                        "content": "GPU加速卡 | 最多支持8张双宽GPU加速卡。",
                        "rerank_score": 0.85,
                    },
                ]
            }
        },
        diversify=True,
        limit=3,
    )
    assert b1_decision.allowed is True
    assert {c.citation.chunk_id for c in b1_decision.selected} == {"b1-cpu", "b1-gpu"}

    # Page-2 bullet numeric spec lines (B1: 8GPU & 385W CPU) remain complementary under high rerank
    b1_bullet_decision = select_evidence(
        "FusionServer G8600 V7 算力方面详细介绍",
        {
            "data": {
                "chunks": [
                    {
                        "file_path": encode_source_ref(Citation("FusionServer G8600 V7 服务器规格书.pdf", 2, "b1-intro")),
                        "content": "FusionServer G8600 V7 是旗舰级AI服务器，具备旗舰算力、极致能效等优点。",
                        "rerank_score": 0.84,
                    },
                    {
                        "file_path": encode_source_ref(Citation("FusionServer G8600 V7 服务器规格书.pdf", 2, "b1-smart")),
                        "content": r"\- 智能算力：支持业界最高算力的8GPU模组。",
                        "rerank_score": 0.56,
                    },
                    {
                        "file_path": encode_source_ref(Citation("FusionServer G8600 V7 服务器规格书.pdf", 2, "b1-general")),
                        "content": r"\- 通用算力：支持第四/第五代英特尔至强可扩展处理器，支持最高规格385W CPU。",
                        "rerank_score": 0.53,
                    },
                    {
                        "file_path": encode_source_ref(Citation("FusionServer G8600 V7 服务器规格书.pdf", 2, "b1-prose-noise")),
                        "content": "远程管理与状态监控说明支持日志导出与告警通知配置。",
                        "rerank_score": 0.58,
                    },
                ]
            }
        },
        diversify=True,
        limit=3,
    )
    assert b1_bullet_decision.allowed is True
    assert {c.citation.chunk_id for c in b1_bullet_decision.selected} == {
        "b1-intro",
        "b1-smart",
        "b1-general",
    }


@pytest.mark.asyncio
async def test_codex_r4_1_focus_binding_blocks_stale_model_and_prefix_substring() -> None:
    """Codex R4 P0-1: active turn focus rejects earlier-turn P200 and substring P100 from P100A."""
    from industrial_rag.conversation.query_rewriter import QueryRewriter

    catalog = ["P100.pdf", "P200.pdf", "P100A.pdf"]
    history_switched = [
        {"role": "user", "content": "介绍一下 P200 水泵"},
        {"role": "assistant", "content": "P200 是大型离心水泵。"},
        {"role": "user", "content": "不再讨论 P200，现在只讨论 P100"},
        {"role": "assistant", "content": "好的，下面聚焦 P100。"},
    ]

    async def _stale_p200(_q: str, _h: object, **_kw: object) -> dict[str, object]:
        return {
            "history_dependent": True,
            "status": "rewritten",
            "rewrite_reason": "pronoun_resolution",
            "target_products": ["P200"],
            "intent": "attribute_detail",
            "standalone_query": "P200 在低温下的最大流量是多少？",
            "search_query": "P200 在低温下的最大流量是多少？",
        }

    bad_stale = await QueryRewriter(provider=_stale_p200).rewrite(
        "它在低温下的最大流量是多少？", history_switched, document_names=catalog
    )
    assert bad_stale.status == "failed"
    assert bad_stale.failure_reason == "invalid_structured_output"

    history_p100a = [
        {"role": "user", "content": "介绍一下 P100A 水泵"},
        {"role": "assistant", "content": "P100A 是特种耐腐泵。"},
    ]

    async def _prefix_p100(_q: str, _h: object, **_kw: object) -> dict[str, object]:
        return {
            "history_dependent": True,
            "status": "rewritten",
            "rewrite_reason": "pronoun_resolution",
            "target_products": ["P100"],
            "intent": "attribute_detail",
            "standalone_query": "P100 在低温下的最大流量是多少？",
            "search_query": "P100 在低温下的最大流量是多少？",
        }

    bad_prefix = await QueryRewriter(provider=_prefix_p100).rewrite(
        "它在低温下的最大流量是多少？", history_p100a, document_names=catalog
    )
    assert bad_prefix.status == "failed"
    assert bad_prefix.failure_reason == "invalid_structured_output"


@pytest.mark.asyncio
async def test_codex_r4_2_single_scope_alias_blocks_expansion_to_two_manuals() -> None:
    """Codex R4 P0-2: '仅查 P100 手册' must not expand into '仅查 P100 和 P200 两份手册'."""
    from industrial_rag.conversation.query_rewriter import (
        QueryRewriter,
        search_query_preserves_constraints,
    )

    catalog = ["P100 水泵手册.pdf", "P200 水泵手册.pdf"]
    assert not search_query_preserves_constraints(
        "仅查 P100 手册，它的最大流量是多少？",
        "仅查 P100 和 P200 两份手册，P100 的最大流量是多少？",
        document_names=catalog,
    )

    history = [
        {"role": "user", "content": "介绍一下 P100 手册"},
        {"role": "assistant", "content": "已定位 P100 手册。"},
    ]

    async def _expand_single(_q: str, _h: object, **_kw: object) -> dict[str, object]:
        return {
            "history_dependent": True,
            "status": "rewritten",
            "rewrite_reason": "constraint_inheritance",
            "target_products": ["P100"],
            "intent": "attribute_detail",
            "standalone_query": "仅查 P100 和 P200 两份手册，P100 的最大流量是多少？",
            "search_query": "仅查 P100 和 P200 两份手册 最大流量",
        }

    res = await QueryRewriter(provider=_expand_single).rewrite(
        "仅查 P100 手册，它的最大流量是多少？",
        history,
        document_names=catalog,
    )
    assert res.status == "failed"
    assert res.failure_reason == "invalid_structured_output"


@pytest.mark.asyncio
async def test_codex_r4_3_warranty_quote_rejects_whole_machine_price_in_same_chunk(
    tmp_path: Path,
) -> None:
    """Codex R4 P0-3: warranty mention + whole-machine procurement price in one chunk must be rejected."""
    from industrial_rag.citation_formatter import Citation, encode_source_ref
    from industrial_rag.evidence_policy import (
        EvidenceCandidate,
        candidate_supports_recovery,
        select_evidence,
        select_partial_evidence,
    )
    from industrial_rag.lightrag_service import LightRAGService
    from industrial_rag.runtime_chunk_hydration import ChunkRegistry

    question = "GPU 延保报价是多少？"
    doc_name = "FusionServer G8600 V7 服务器规格书.pdf"
    split_text = "GPU 延保服务可用。整机采购价格为 8 万元。"
    split_payload = {
        "data": {
            "references": [],
            "chunks": [
                {
                    "child_chunk_id": "g8600-split-price",
                    "document_id": "doc-g8600",
                    "file_path": encode_source_ref(Citation(doc_name, 5, "g8600-split-price")),
                    "content": split_text,
                }
            ],
        }
    }
    assert select_evidence(question, split_payload).allowed is False
    assert select_partial_evidence(question, split_payload).allowed is False
    assert (
        candidate_supports_recovery(
            question,
            EvidenceCandidate(Citation(doc_name, 5, "g8600-split-price"), split_text, 0),
        )
        is False
    )

    valid_payload = {
        "data": {
            "references": [],
            "chunks": [
                {
                    "child_chunk_id": "g8600-warranty-quote",
                    "document_id": "doc-g8600",
                    "file_path": encode_source_ref(Citation(doc_name, 5, "g8600-warranty-quote")),
                    "content": "GPU 延保报价为每年 2000 元。",
                }
            ],
        }
    }
    assert select_evidence(question, valid_payload).allowed is True

    gen_calls = 0

    class _Backend:
        async def initialize_storages(self) -> None:
            return None

        async def finalize_storages(self) -> None:
            return None

        async def ainsert(self, input: list[str], **kwargs: object) -> str:
            return "t"

        async def get_track_status(self, track_id: str) -> dict[str, str]:
            return {track_id: "processed"}

        async def aquery_data(self, query: str, param: object) -> dict[str, object]:
            return {"status": "success", **split_payload}

        async def generate(self, *args: object, **kwargs: object) -> str:
            nonlocal gen_calls
            gen_calls += 1
            return '{"answer": "整机采购价格为 8 万元。", "claims": [{"statement": "整机采购价格为 8 万元。", "evidence_ids": ["E1"]}]}'

    settings = Settings.from_mapping(
        {
            "DASHSCOPE_API_KEY": "k",
            "LLM_BASE_URL": "https://dashscope.aliyuncs.com/compatible-mode/v1",
            "LLM_MODEL": "deepseek-v4.1-flash-1017",
            "LIGHTRAG_WORKING_DIR": str(tmp_path / "r4_split_price"),
            "QA_ANSWER_GROUNDING_ENABLED": "true",
            "QA_STRUCTURED_CITATION_OUTPUT_ENABLED": "true",
            "QA_RERANKER_ENABLED": "true",
            "QA_RERANKER_MODE": "conditional",
        }
    )
    svc = LightRAGService(
        settings,
        backend=_Backend(),
        chunk_registry=ChunkRegistry.from_records(
            [
                {
                    "document_id": "doc-g8600",
                    "document_name": doc_name,
                    "chunk_id": "g8600-split-price",
                    "page_start": 5,
                    "content": split_text,
                }
            ],
            source="test",
        ),
    )
    await svc.initialize()
    try:
        out = await svc.query(question, enable_thinking=False)
        assert out.answer_status == "insufficient_evidence"
        assert out.citations == ()
        assert gen_calls == 0
    finally:
        await svc.close()


@pytest.mark.asyncio
async def test_codex_r4_4_exclusions_enforced_when_structured_citation_disabled(
    tmp_path: Path,
) -> None:
    """Codex R4 P0-4: exclusions still filter out Excluded.pdf when structured citation output is disabled."""
    from industrial_rag.citation_formatter import Citation, encode_source_ref
    from industrial_rag.lightrag_service import LightRAGService
    from industrial_rag.runtime_chunk_hydration import ChunkRegistry

    records = [
        {
            "document_id": "doc-pump",
            "document_name": "Pump.pdf",
            "chunk_id": "pump-flow",
            "page_start": 1,
            "content": "Pump 最大流量为 120 m3/h。",
        },
        {
            "document_id": "doc-excl",
            "document_name": "Excluded.pdf",
            "chunk_id": "excl-flow",
            "page_start": 1,
            "content": "Excluded 最大流量为 999 m3/h。",
        },
        *[
            {
                "document_id": f"doc-m{i}",
                "document_name": f"Manual-{i}.pdf",
                "chunk_id": f"m{i}-flow",
                "page_start": 1,
                "content": f"Manual-{i} 温度范围 0~40℃。",
            }
            for i in range(5)
        ],
    ]
    registry = ChunkRegistry.from_records(records, source="test")
    gen_calls = 0

    class _Backend:
        async def initialize_storages(self) -> None:
            return None

        async def finalize_storages(self) -> None:
            return None

        async def ainsert(self, input: list[str], **kwargs: object) -> str:
            return "t"

        async def get_track_status(self, track_id: str) -> dict[str, str]:
            return {track_id: "processed"}

        async def aquery_data(self, query: str, param: object) -> dict[str, object]:
            return {
                "status": "success",
                "data": {
                    "entities": [],
                    "relationships": [],
                    "chunks": [
                        {
                            "child_chunk_id": "excl-flow",
                            "document_id": "doc-excl",
                            "document_name": "Excluded.pdf",
                            "file_path": encode_source_ref(Citation("Excluded.pdf", 1, "excl-flow")),
                            "content": "Excluded 最大流量为 999 m3/h。",
                        }
                    ],
                    "references": [],
                },
            }

        async def generate(self, *args: object, **kwargs: object) -> str:
            nonlocal gen_calls
            gen_calls += 1
            return "最大流量为 999 m3/h。"

    settings = Settings.from_mapping(
        {
            "DASHSCOPE_API_KEY": "k",
            "LLM_BASE_URL": "https://dashscope.aliyuncs.com/compatible-mode/v1",
            "LLM_MODEL": "deepseek-v4.1-flash-1017",
            "LIGHTRAG_WORKING_DIR": str(tmp_path / "r4_plain_excl"),
            "QA_ANSWER_GROUNDING_ENABLED": "true",
            "QA_STRUCTURED_CITATION_OUTPUT_ENABLED": "false",
        }
    )
    svc = LightRAGService(settings, backend=_Backend(), chunk_registry=registry)
    await svc.initialize()
    try:
        out = await svc.query(
            "综合所有手册，查看 Pump.pdf 的最大流量是多少？排除 Excluded.pdf。",
            enable_thinking=False,
        )
        assert out.answer_status == "insufficient_evidence"
        assert out.citations == ()
        assert gen_calls == 0
    finally:
        await svc.close()


def test_codex_r4_5_cross_lingual_power_cord_rejected_for_processor_tdp() -> None:
    """Codex R4 P1-5: 'power cord' in processor install guide must not satisfy rated power TDP query."""
    from industrial_rag.citation_formatter import Citation, encode_source_ref
    from industrial_rag.evidence_policy import select_evidence

    cord_install = (
        "Processor Installation Warning: Unplug the power cord from the server before "
        "removing or seating the Xeon processor module."
    )
    tdp_spec = (
        "Processor Specifications: Supports two Intel Xeon Scalable processors with "
        "up to 385W TDP and dynamic power capping."
    )
    helium_test = (
        "Helium Leak Detection and Reliability Test: Perform 100% helium mass spectrometry leak "
        "testing and thermal cycling verification on every cold plate assembly."
    )

    rejected = select_evidence(
        "处理器的额定功耗是多少？",
        {
            "data": {
                "chunks": [
                    {
                        "file_path": encode_source_ref(Citation("G8600-Install-EN.pdf", 4, "en-cord")),
                        "dense_rank": 1,
                        "content": cord_install,
                    }
                ]
            }
        },
    )
    assert rejected.allowed is False

    accepted_tdp = select_evidence(
        "处理器的额定功耗是多少？",
        {
            "data": {
                "chunks": [
                    {
                        "file_path": encode_source_ref(Citation("G8600-Spec-EN.pdf", 4, "en-tdp")),
                        "dense_rank": 1,
                        "content": tdp_spec,
                    }
                ]
            }
        },
    )
    assert accepted_tdp.allowed is True

    accepted_helium = select_evidence(
        "液冷模块的防漏液和可靠性测试是什么？",
        {
            "data": {
                "chunks": [
                    {
                        "file_path": encode_source_ref(Citation("液冷系统白皮书英文.pdf", 8, "en-he")),
                        "dense_rank": 1,
                        "content": helium_test,
                    }
                ]
            }
        },
    )
    assert accepted_helium.allowed is True


@pytest.mark.asyncio
async def test_codex_r4_6_real_async_wrapper_finalizes_storages_on_cancel_and_error(
    tmp_path: Path,
) -> None:
    """Codex R4 P1-6: real AsyncLightRAGService + LightRAGService finalize storages after init abort/error."""
    import asyncio

    from industrial_rag.services.runtime_manager import (
        AsyncLightRAGService,
        KnowledgeBaseRuntimeManager,
    )

    init_attempts = 0
    finalized_instances: list[int] = []

    class _TrackingBackend:
        def __init__(self, instance_id: int) -> None:
            self.instance_id = instance_id
            self.closed = False

        async def initialize_storages(self) -> None:
            if self.instance_id == 1:
                await asyncio.sleep(0.20)
            elif self.instance_id == 2:
                raise RuntimeError("boom during storage init")

        async def finalize_storages(self) -> None:
            self.closed = True
            finalized_instances.append(self.instance_id)

        async def ainsert(self, input: list[str], **kwargs: object) -> str:
            return "t"

        async def get_track_status(self, track_id: str) -> dict[str, str]:
            return {track_id: "processed"}

        async def aquery_data(self, query: str, param: object) -> dict[str, object]:
            return {"status": "success", "data": {"chunks": [], "references": []}}

        async def generate(self, *args: object, **kwargs: object) -> str:
            return "ok"

    def _wrapper_factory(cfg: Settings) -> AsyncLightRAGService:
        nonlocal init_attempts
        init_attempts += 1
        wrapper = AsyncLightRAGService(cfg)
        wrapper._svc._backend = _TrackingBackend(init_attempts)  # type: ignore[assignment]
        return wrapper

    cfg = Settings.from_mapping(
        {
            "DASHSCOPE_API_KEY": "k",
            "LLM_BASE_URL": "https://dashscope.aliyuncs.com/compatible-mode/v1",
            "LLM_MODEL": "deepseek-v4.1-flash-1017",
            "LIGHTRAG_WORKING_DIR": str(tmp_path / "real_wrapper_cleanup"),
            "VECTOR_BACKEND": "nano",
            "QA_REQUEST_TIMEOUT_SECONDS": "0.05",
        }
    )
    rm = KnowledgeBaseRuntimeManager(service_factory=_wrapper_factory)
    # 1. Cancelled cold-start
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.05):
            await rm.get_runtime("kb-wrap", cfg)
    assert not rm.is_cached("kb-wrap")
    await asyncio.sleep(0.02)
    assert 1 in finalized_instances

    # 2. Failed cold-start via exception
    with pytest.raises(RuntimeError, match="boom during storage init"):
        await rm.get_runtime("kb-wrap", cfg)
    assert not rm.is_cached("kb-wrap")
    assert 2 in finalized_instances

    # 3. Successful retry and explicit shutdown closes only the new live instance (3)
    runtime = await rm.get_runtime("kb-wrap", cfg)
    assert runtime.initialized is True
    await rm.close_all()
    assert finalized_instances == [1, 2, 3]


@pytest.mark.asyncio
async def test_codex_r4_7_aborted_close_runs_independently_of_request_deadline_with_retry_mutex(
    tmp_path: Path,
) -> None:
    """Codex R4 P1-7: aborted close does not delay 504 response past deadline and serializes retry."""
    import asyncio
    import time
    from types import SimpleNamespace

    from industrial_rag.errors import AppError
    from industrial_rag.runtime_chunk_hydration import ChunkRegistry
    from industrial_rag.services import query_application_service as qas_mod
    from industrial_rag.services.query_application_service import QueryApplicationService
    from industrial_rag.services.runtime_manager import KnowledgeBaseRuntimeManager

    events: list[str] = []
    attempts = 0

    class _SlowCloseRuntime:
        def __init__(self, _cfg: Settings) -> None:
            nonlocal attempts
            attempts += 1
            self.id = attempts
            self.initialized = False

        def bind_chunk_registry(self, _registry: object) -> None:
            return None

        async def initialize(self) -> None:
            events.append(f"init_start_{self.id}")
            if self.id == 1:
                await asyncio.sleep(0.25)
            self.initialized = True
            events.append(f"init_done_{self.id}")

        async def close(self) -> None:
            events.append(f"close_start_{self.id}")
            await asyncio.sleep(0.15)
            self.initialized = False
            events.append(f"close_done_{self.id}")

        async def query(self, *_a: object, **_k: object):
            return SimpleNamespace(retrieval_trace=None)

    rm = KnowledgeBaseRuntimeManager(service_factory=_SlowCloseRuntime)

    class _FastKBRepo:
        async def get(self, kb_id: str):
            return SimpleNamespace(
                id=kb_id,
                status="ready",
                active_vector_generation_id="gen1",
                generation_epoch=1,
                workspace_path=str(tmp_path),
                vector_backend="nano",
                embedding_model="text-embedding-v4",
                embedding_dim=1024,
            )

    class _FastGenRepo:
        async def get(self, gen_id: str):
            return SimpleNamespace(
                id=gen_id,
                knowledge_base_id="kb-mutex",
                generation="gen_001",
                status="ready",
                workspace_path=str(tmp_path),
                child_chunks_manifest_hash="h",
                backend="nano",
                strategy_config_snapshot=None,
                accepted_policy_snapshot=None,
            )

    class _NoopRewriter:
        async def rewrite(self, query: str, history=None, *, document_names=()):
            from industrial_rag.conversation.query_rewriter import QueryRewriteResult

            return QueryRewriteResult(
                original_query=query,
                history_dependent=False,
                status="unchanged",
                rewrite_reason="none",
                standalone_query=query,
            )

    class _FakeResolver:
        def resolve_registry(self, *args, **kwargs):
            return ChunkRegistry.from_records([], source="test")

    class _FakeDocRepo:
        async def list_by_kb(self, kb_id: str, include_deleted: bool = False):
            return []

    class _FakeJobRepo:
        async def find_by_candidate(self, gen_id: str):
            return None

    orig_run = qas_mod._run_query_with_timeout
    orig_manifest = qas_mod.load_generation_manifest
    orig_sfg = qas_mod.settings_for_generation
    orig_resolve_ws = qas_mod.resolve_generation_workspace
    try:
        async def _fast_run(*_a, **_k):
            return SimpleNamespace(retrieval_trace=None)

        qas_mod._run_query_with_timeout = _fast_run  # type: ignore[assignment]
        qas_mod.load_generation_manifest = lambda *a, **k: SimpleNamespace(manifest_version=1)  # type: ignore[assignment]
        qas_mod.settings_for_generation = lambda base, *a, **k: (base, "fp", False)  # type: ignore[assignment]
        qas_mod.resolve_generation_workspace = lambda *a, **k: tmp_path  # type: ignore[assignment]

        cfg_tight = Settings.from_mapping(
            {
                "DASHSCOPE_API_KEY": "k",
                "LLM_BASE_URL": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                "LLM_MODEL": "deepseek-v4.1-flash-1017",
                "LIGHTRAG_WORKING_DIR": str(tmp_path / "r4_mutex"),
                "VECTOR_BACKEND": "nano",
                "QA_REQUEST_TIMEOUT_SECONDS": "0.04",
            }
        )
        svc_tight = QueryApplicationService(
            None,  # type: ignore[arg-type]
            base_settings=cfg_tight,
            runtime_manager=rm,
            query_rewriter=_NoopRewriter(),  # type: ignore[arg-type]
            artifact_resolver=_FakeResolver(),  # type: ignore[arg-type]
        )
        svc_tight._kb_repository = _FastKBRepo()  # type: ignore[assignment]
        svc_tight._generation_repository = _FastGenRepo()  # type: ignore[assignment]
        svc_tight._document_repository = _FakeDocRepo()  # type: ignore[assignment]
        svc_tight._job_repository = _FakeJobRepo()  # type: ignore[assignment]

        t0 = time.monotonic()
        with pytest.raises(AppError) as err:
            await svc_tight.query_active("kb-mutex", "hi")
        elapsed_ms = (time.monotonic() - t0) * 1000
        assert err.value.status_code == 504
        # Must fail cleanly near 40ms budget rather than waiting for 150ms close()
        assert elapsed_ms < 110.0

        # Subsequent retry must wait until aborted close_1 finishes before init_2 runs
        cfg_ok = Settings.from_mapping(
            {
                "DASHSCOPE_API_KEY": "k",
                "LLM_BASE_URL": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                "LLM_MODEL": "deepseek-v4.1-flash-1017",
                "LIGHTRAG_WORKING_DIR": str(tmp_path / "r4_mutex"),
                "VECTOR_BACKEND": "nano",
                "QA_REQUEST_TIMEOUT_SECONDS": "1.0",
            }
        )
        svc_ok = QueryApplicationService(
            None,  # type: ignore[arg-type]
            base_settings=cfg_ok,
            runtime_manager=rm,
            query_rewriter=_NoopRewriter(),  # type: ignore[arg-type]
            artifact_resolver=_FakeResolver(),  # type: ignore[arg-type]
        )
        svc_ok._kb_repository = _FastKBRepo()  # type: ignore[assignment]
        svc_ok._generation_repository = _FastGenRepo()  # type: ignore[assignment]
        svc_ok._document_repository = _FakeDocRepo()  # type: ignore[assignment]
        svc_ok._job_repository = _FakeJobRepo()  # type: ignore[assignment]

        await svc_ok.query_active("kb-mutex", "hi")
        assert events.index("close_done_1") < events.index("init_start_2")
        await rm.close_all()
    finally:
        qas_mod._run_query_with_timeout = orig_run  # type: ignore[assignment]
        qas_mod.load_generation_manifest = orig_manifest  # type: ignore[assignment]
        qas_mod.settings_for_generation = orig_sfg  # type: ignore[assignment]
        qas_mod.resolve_generation_workspace = orig_resolve_ws  # type: ignore[assignment]


def test_codex_r5_1_warranty_quote_blocks_english_dot_echo_pipe_and_whole_machine_variants() -> None:
    """Codex R5 P0-3: block English dot, question echo, pipe table, and whole-machine variants."""
    from industrial_rag.citation_formatter import Citation, encode_source_ref
    from industrial_rag.evidence_policy import (
        EvidenceCandidate,
        candidate_supports_recovery,
        select_evidence,
        select_partial_evidence,
    )

    question = "GPU 延保报价是多少？"
    doc = "FusionServer G8600 V7 服务器规格书.pdf"
    rejected_texts = [
        "GPU extended warranty is available. System purchase price is $80,000.",
        "GPU extended warranty is available and system purchase price is $80,000.",
        "GPU 延保报价? 机器价格 8 万元",
        "GPU 延保 | 支持GPU延保服务 | 机器价格 8 万元",
        "GPU 延保服务可用，且服务器价格为 8 万元。",
        "GPU 延保服务支持 8 张 | 报价请咨询销售",
    ]
    for idx, text in enumerate(rejected_texts):
        payload = {
            "data": {
                "references": [],
                "chunks": [
                    {
                        "child_chunk_id": f"bad-{idx}",
                        "document_id": "doc-g8600",
                        "dense_rank": 1,
                        "file_path": encode_source_ref(Citation(doc, 6, f"bad-{idx}")),
                        "content": text,
                    }
                ],
            }
        }
        assert select_evidence(question, payload).allowed is False, text
        assert select_partial_evidence(question, payload).allowed is False, text
        assert (
            candidate_supports_recovery(
                question, EvidenceCandidate(Citation(doc, 6, f"bad-{idx}"), text, 0)
            )
            is False
        ), text

    for idx, text in enumerate(
        [
            "服务器延保报价为每年 2000 元。",
            "提供三年质保，延保报价 2000 元。",
            "GPU extended warranty price is $2,000 per year.",
            "GPU 延保报价 | 每年 2000 元",
            "延保服务 | GPU 延保报价 | 每年 2000 元",
            "GPU 延保报价：每年 2000 元",
            "GPU extended warranty price: $2,000 per year.",
        ]
    ):
        payload = {
            "data": {
                "references": [],
                "chunks": [
                    {
                        "child_chunk_id": f"ok-{idx}",
                        "document_id": "doc-g8600",
                        "dense_rank": 1,
                        "file_path": encode_source_ref(Citation(doc, 6, f"ok-{idx}")),
                        "content": text,
                    }
                ],
            }
        }
        assert select_evidence(question, payload).allowed is True, text


@pytest.mark.asyncio
async def test_codex_r5_2_pure_negation_turn_negation_variants_and_version_pinning() -> None:
    """Codex R5 P0-1/P2: pure negation turn does not hijack to P200; negation variants & V6->V7 blocked."""
    from industrial_rag.conversation.query_rewriter import QueryRewriter

    catalog = ["P100.pdf", "P200.pdf"]

    async def _hijack_p200(_q: str, _h: object, **_kw: object) -> dict[str, object]:
        return {
            "history_dependent": True,
            "status": "rewritten",
            "rewrite_reason": "pronoun_resolution",
            "target_products": ["P200"],
            "intent": "attribute_detail",
            "standalone_query": "P200 在低温下的最大流量是多少？",
            "search_query": "P200 在低温下的最大流量是多少？",
        }

    async def _pick_p100(_q: str, _h: object, **_kw: object) -> dict[str, object]:
        return {
            "history_dependent": True,
            "status": "rewritten",
            "rewrite_reason": "pronoun_resolution",
            "target_products": ["P100"],
            "intent": "attribute_detail",
            "standalone_query": "P100 在低温下的最大流量是多少？",
            "search_query": "P100 在低温下的最大流量是多少？",
        }

    # 1. Pure negation after P100 must keep P100 and reject P200
    pure_neg_after_p100 = [
        {"role": "user", "content": "介绍一下 P100 水泵"},
        {"role": "assistant", "content": "P100 是一款离心泵。"},
        {"role": "user", "content": "不再讨论 P200 了"},
    ]
    assert (
        await QueryRewriter(provider=_hijack_p200).rewrite(
            "它在低温下的最大流量是多少？", pure_neg_after_p100, document_names=catalog
        )
    ).status == "failed"
    assert (
        await QueryRewriter(provider=_pick_p100).rewrite(
            "它在低温下的最大流量是多少？", pure_neg_after_p100, document_names=catalog
        )
    ).status == "rewritten"

    # 2. Pure negation after P200 must reject P200
    pure_neg_after_p200 = [
        {"role": "user", "content": "介绍一下 P200 水泵"},
        {"role": "user", "content": "不再讨论 P200 了"},
    ]
    assert (
        await QueryRewriter(provider=_hijack_p200).rewrite(
            "它在低温下的最大流量是多少？", pure_neg_after_p200, document_names=catalog
        )
    ).status == "failed"

    # 3. Negation variants + no-comma reorient all reject P200 and allow P100
    for turn in (
        "不要再讨论 P200，现在只讨论 P100",
        "P200 除外，现在只讨论 P100",
        "除了 P200，现在只讨论 P100",
        "把 P200 换掉，看 P100",
        "P200 不聊了，看 P100",
        "不再讨论 P200 改讨论 P100",
    ):
        hist = [{"role": "user", "content": turn}]
        assert (
            await QueryRewriter(provider=_hijack_p200).rewrite(
                "它在低温下的最大流量是多少？", hist, document_names=catalog
            )
        ).status == "failed", turn
        assert (
            await QueryRewriter(provider=_pick_p100).rewrite(
                "它在低温下的最大流量是多少？", hist, document_names=catalog
            )
        ).status == "rewritten", turn

    # 4. Cross-version G8600 V6 -> G8600 V7 blocked, while G8600 -> G8600 V7 remains allowed
    ver_catalog = [
        "FusionServer G8600 V6 服务器规格书.pdf",
        "FusionServer G8600 V7 服务器规格书.pdf",
    ]

    async def _to_v7(_q: str, _h: object, **_kw: object) -> dict[str, object]:
        return {
            "history_dependent": True,
            "status": "rewritten",
            "rewrite_reason": "pronoun_resolution",
            "target_products": ["FusionServer G8600 V7"],
            "intent": "attribute_detail",
            "standalone_query": "FusionServer G8600 V7 的额定功耗是多少？",
            "search_query": "FusionServer G8600 V7 额定功耗",
        }

    assert (
        await QueryRewriter(provider=_to_v7).rewrite(
            "它的额定功耗是多少？",
            [{"role": "user", "content": "介绍一下 G8600 V6"}],
            document_names=ver_catalog,
        )
    ).status == "failed"
    assert (
        await QueryRewriter(provider=_to_v7).rewrite(
            "它的额定功耗是多少？",
            [{"role": "user", "content": "介绍一下 G8600"}],
            document_names=["FusionServer G8600 V7 服务器规格书.pdf"],
        )
    ).status == "rewritten"

    # 5. English negation/reorient and "把 P200..." false-negation boundary
    en_hist = [
        {"role": "user", "content": "介绍一下 P200"},
        {"role": "user", "content": "stop discussing P200, only check P100"},
    ]
    assert (
        await QueryRewriter(provider=_hijack_p200).rewrite(
            "它在低温下的最大流量是多少？", en_hist, document_names=catalog
        )
    ).status == "failed"
    assert (
        await QueryRewriter(provider=_pick_p100).rewrite(
            "它在低温下的最大流量是多少？", en_hist, document_names=catalog
        )
    ).status == "rewritten"
    assert (
        await QueryRewriter(provider=_hijack_p200).rewrite(
            "它在低温下的最大流量是多少？",
            [{"role": "user", "content": "把 P200 的参数介绍一下"}],
            document_names=catalog,
        )
    ).status == "rewritten"

    # 6. Parenthetical document suffix (e.g. （英文）) must still bind multi-turn focus (live E1 regression)
    async def _pick_whitepaper(_q: str, _h: object, **_kw: object) -> dict[str, object]:
        return {
            "history_dependent": True,
            "status": "rewritten",
            "rewrite_reason": "pronoun_resolution",
            "target_products": ["冷板式液冷服务器可靠性白皮书"],
            "intent": "attribute_detail",
            "standalone_query": "冷板式液冷服务器可靠性白皮书在防漏液和可靠性测试方面有哪些措施？",
            "search_query": "冷板式液冷服务器可靠性白皮书 防漏液、leakage、可靠性测试、Helium",
        }

    e1_docs = [
        "FusionServer 2288H V7 机架服务器规格书.pdf",
        "超聚变液冷集成解决方案服务说明书.pdf",
        "冷板式液冷服务器可靠性白皮书（英文）.pdf",
    ]
    e1_out = await QueryRewriter(provider=_pick_whitepaper).rewrite(
        "它在防漏液和可靠性测试方面有哪些措施？",
        [{"role": "user", "content": "介绍一下冷板式液冷服务器可靠性白皮书"}],
        document_names=e1_docs,
    )
    assert e1_out.status == "rewritten"
    assert e1_out.target_products == ("冷板式液冷服务器可靠性白皮书",)

    # Negated codeless document must NOT bind as positive focus and must preserve prior doc focus
    async def _pick_liquid_solution(_q: str, _h: object, **_kw: object) -> dict[str, object]:
        return {
            "history_dependent": True,
            "status": "rewritten",
            "rewrite_reason": "pronoun_resolution",
            "target_products": ["超聚变液冷集成解决方案服务说明书"],
            "intent": "attribute_detail",
            "standalone_query": "超聚变液冷集成解决方案服务说明书在防漏液和可靠性测试方面有哪些措施？",
            "search_query": "超聚变液冷集成解决方案服务说明书 防漏液 可靠性测试",
        }

    assert (
        await QueryRewriter(provider=_pick_whitepaper).rewrite(
            "它在防漏液和可靠性测试方面有哪些措施？",
            [{"role": "user", "content": "不要看冷板式液冷服务器可靠性白皮书"}],
            document_names=e1_docs,
        )
    ).status == "failed"
    assert (
        await QueryRewriter(provider=_pick_whitepaper).rewrite(
            "它在防漏液和可靠性测试方面有哪些措施？",
            [
                {"role": "user", "content": "介绍一下冷板式液冷服务器可靠性白皮书"},
                {"role": "user", "content": "冷板式液冷服务器可靠性白皮书不要看"},
            ],
            document_names=e1_docs,
        )
    ).status == "failed"
    neg_wp_after_sol = [
        {"role": "user", "content": "介绍一下超聚变液冷集成解决方案服务说明书"},
        {"role": "user", "content": "不要看冷板式液冷服务器可靠性白皮书"},
    ]
    assert (
        await QueryRewriter(provider=_pick_whitepaper).rewrite(
            "它在防漏液和可靠性测试方面有哪些措施？", neg_wp_after_sol, document_names=e1_docs
        )
    ).status == "failed"
    assert (
        await QueryRewriter(provider=_pick_liquid_solution).rewrite(
            "它在防漏液和可靠性测试方面有哪些措施？", neg_wp_after_sol, document_names=e1_docs
        )
    ).status == "rewritten"
    mixed_wp_sol = [
        {"role": "user", "content": "不要看冷板式液冷服务器可靠性白皮书，只看超聚变液冷集成解决方案服务说明书"},
    ]
    assert (
        await QueryRewriter(provider=_pick_whitepaper).rewrite(
            "它在防漏液和可靠性测试方面有哪些措施？", mixed_wp_sol, document_names=e1_docs
        )
    ).status == "failed"
    assert (
        await QueryRewriter(provider=_pick_liquid_solution).rewrite(
            "它在防漏液和可靠性测试方面有哪些措施？", mixed_wp_sol, document_names=e1_docs
        )
    ).status == "rewritten"
    # Colliding parenthetical suffixes must remain rejected
    assert (
        await QueryRewriter(provider=_pick_whitepaper).rewrite(
            "它在防漏液和可靠性测试方面有哪些措施？",
            [{"role": "user", "content": "介绍一下冷板式液冷服务器可靠性白皮书"}],
            document_names=[
                "冷板式液冷服务器可靠性白皮书（中文）.pdf",
                "冷板式液冷服务器可靠性白皮书（英文）.pdf",
            ],
        )
    ).status == "failed"


@pytest.mark.asyncio
async def test_codex_r5_3_supplemental_retrieval_respects_exclusions_in_both_modes(
    tmp_path: Path,
) -> None:
    """Codex R5 P1-2: supplemental retrieval must filter Excluded.pdf in both structured modes."""
    from industrial_rag.citation_formatter import Citation, encode_source_ref
    from industrial_rag.lightrag_service import LightRAGService
    from industrial_rag.runtime_chunk_hydration import ChunkRegistry

    records = [
        {
            "document_id": "doc-pump",
            "document_name": "Pump.pdf",
            "chunk_id": "pump-step1",
            "page_start": 1,
            "content": "1. 泵启动前步骤：关闭旁路阀并确认轴封就位。",
        },
        {
            "document_id": "doc-excl",
            "document_name": "Excluded.pdf",
            "chunk_id": "excl-step2",
            "page_start": 1,
            "content": "2. 泵启动前禁止事项：Excluded 禁止直接开启主电机。",
        },
    ]
    registry = ChunkRegistry.from_records(records, source="test")

    for structured_flag in ("false", "true"):
        seen_contexts: list[str] = []

        class _Backend:
            def __init__(self, out_contexts: list[str], use_structured: bool) -> None:
                self.calls = 0
                self._contexts = out_contexts
                self._use_structured = use_structured

            async def initialize_storages(self) -> None:
                return None

            async def finalize_storages(self) -> None:
                return None

            async def ainsert(self, input: list[str], **kwargs: object) -> str:
                return "t"

            async def get_track_status(self, track_id: str) -> dict[str, str]:
                return {track_id: "processed"}

            async def aquery_data(self, query: str, param: object) -> dict[str, object]:
                self.calls += 1
                if self.calls == 1:
                    return {
                        "status": "success",
                        "data": {
                            "entities": [],
                            "relationships": [],
                            "chunks": [
                                {
                                    "child_chunk_id": "pump-step1",
                                    "document_id": "doc-pump",
                                    "document_name": "Pump.pdf",
                                    "file_path": encode_source_ref(Citation("Pump.pdf", 1, "pump-step1")),
                                    "content": records[0]["content"],
                                }
                            ],
                            "references": [],
                        },
                    }
                return {
                    "status": "success",
                    "data": {
                        "entities": [],
                        "relationships": [],
                        "chunks": [
                            {
                                "child_chunk_id": "excl-step2",
                                "document_id": "doc-excl",
                                "document_name": "Excluded.pdf",
                                "file_path": encode_source_ref(Citation("Excluded.pdf", 1, "excl-step2")),
                                "content": records[1]["content"],
                            }
                        ],
                        "references": [],
                    },
                }

            async def generate(self, query: str, context: str, *args: object, **kwargs: object) -> str:
                self._contexts.append(context)
                if self._use_structured:
                    return '{"answer": "启动前应关闭旁路阀并确认轴封就位。", "claims": [{"statement": "关闭旁路阀并确认轴封就位。", "evidence_ids": ["E1"]}]}'
                return "启动前应关闭旁路阀并确认轴封就位。"

        settings = Settings.from_mapping(
            {
                "DASHSCOPE_API_KEY": "k",
                "LLM_BASE_URL": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                "LLM_MODEL": "deepseek-v4.1-flash-1017",
                "LIGHTRAG_WORKING_DIR": str(tmp_path / f"r5_supp_{structured_flag}"),
                "QA_ANSWER_GROUNDING_ENABLED": "true",
                "QA_EVIDENCE_COMPLETION_ENABLED": "true",
                "QA_SUPPLEMENTAL_RETRIEVAL_ENABLED": "true",
                "QA_STRUCTURED_CITATION_OUTPUT_ENABLED": structured_flag,
            }
        )
        svc = LightRAGService(
            settings,
            backend=_Backend(seen_contexts, structured_flag == "true"),
            chunk_registry=registry,
        )
        await svc.initialize()
        try:
            out = await svc.query(
                "Pump.pdf 泵启动前步骤是什么？排除 Excluded.pdf。",
                enable_thinking=False,
            )
            assert seen_contexts and "Excluded" not in seen_contexts[0]
            assert all(c.source_file != "Excluded.pdf" for c in out.citations)
        finally:
            await svc.close()


def test_codex_r5_4_cross_lingual_power_requires_subject_and_double_negation_safe() -> None:
    """Codex R5 P2: processor power rejects chassis PSU chunks and double negation is not excluded."""
    from industrial_rag.citation_formatter import Citation, encode_source_ref
    from industrial_rag.conversation.query_rewriter import search_query_preserves_constraints
    from industrial_rag.evidence_policy import select_evidence

    psu_only = (
        "Power Supply Modules: Supports two 1600W hot-swap titanium power supply modules "
        "with 1+1 redundancy."
    )
    res_psu = select_evidence(
        "处理器的额定功耗是多少？",
        {
            "data": {
                "chunks": [
                    {
                        "file_path": encode_source_ref(Citation("G8600-PSU-EN.pdf", 7, "psu-1600")),
                        "dense_rank": 1,
                        "content": psu_only,
                    }
                ]
            }
        },
    )
    assert res_psu.allowed is False

    # Double negation "不排除 P200" must not treat P200 as excluded, while "不要看 P200" must
    assert search_query_preserves_constraints(
        "不要看 P200", "不要看 P200", document_names=["P100.pdf", "P200.pdf"]
    )
    assert not search_query_preserves_constraints(
        "不要看 P200，查 P100",
        "查 P100 和 P200",
        document_names=["P100.pdf", "P200.pdf"],
    )
    assert search_query_preserves_constraints(
        "不排除 P200",
        "查 P100 和 P200，不排除 P200",
        document_names=["P100.pdf", "P200.pdf"],
    )

    res_gpu_psu = select_evidence(
        "GPU 的功耗是多少？",
        {
            "data": {
                "chunks": [
                    {
                        "file_path": encode_source_ref(Citation("G8600-PSU-EN.pdf", 7, "psu-1600")),
                        "dense_rank": 1,
                        "content": psu_only,
                    }
                ]
            }
        },
    )
    assert res_gpu_psu.allowed is False
    res_gpu_ok = select_evidence(
        "GPU 的功耗是多少？",
        {
            "data": {
                "chunks": [
                    {
                        "file_path": encode_source_ref(Citation("G8600-GPU-EN.pdf", 8, "gpu-350w")),
                        "dense_rank": 1,
                        "content": "GPU Specifications: Supports 350W TDP GPU accelerator modules",
                    }
                ]
            }
        },
    )
    assert res_gpu_ok.allowed is True



