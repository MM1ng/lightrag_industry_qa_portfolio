from __future__ import annotations

import pytest
from industrial_rag.citation_formatter import Citation, encode_chunk_header, encode_source_ref
from industrial_rag.evidence_policy import (
    EvidenceDecision,
    _tokens,
    is_boilerplate_chunk,
    is_figure_caption_chunk,
    is_heading_only_chunk,
    is_toc_chunk,
    select_evidence,
)

SUMMIT_MANUAL = "2196-ANSI-Manual-Chinese.pdf"
DESMI_MANUAL = "t1739cn.pdf"


def _path_candidate(source_file: str, page: int, chunk_id: str, text: str) -> dict[str, str]:
    citation = Citation(source_file, page, chunk_id)
    return {"file_path": encode_source_ref(citation), "content": text}


def _payload(*chunks: dict[str, str]) -> dict[str, object]:
    return {"data": {"references": [], "chunks": list(chunks)}}


def _header_candidate(
    source_file: str,
    page: int,
    chunk_id: str,
    text: str,
) -> dict[str, str]:
    citation = Citation(source_file, page, chunk_id)
    return {
        "file_path": "untrusted raw path",
        "content": f"{encode_chunk_header(citation)}\n{text}",
    }


def test_unique_summit_alias_routes_and_returns_only_three_best_chunks() -> None:
    chunks = (
        _path_candidate(SUMMIT_MANUAL, 1, "summit-1", "SUMMIT 2196 长期 存放 要求"),
        _path_candidate(SUMMIT_MANUAL, 2, "summit-2", "SUMMIT 2196 长期 存放"),
        _path_candidate(SUMMIT_MANUAL, 3, "summit-3", "SUMMIT 2196 存放 要求"),
        _path_candidate(SUMMIT_MANUAL, 4, "summit-4", "SUMMIT 2196 长期 要求"),
        _path_candidate(DESMI_MANUAL, 5, "desmi-1", "SUMMIT 2196 长期 存放 要求"),
    )

    decision = select_evidence("SUMMIT 2196 长期存放要求？", _payload(*chunks), limit=99)

    assert decision.allowed is True
    assert decision.routed_document == SUMMIT_MANUAL
    assert [item.citation.chunk_id for item in decision.selected] == [
        "summit-1",
        "summit-2",
        "summit-3",
    ]
    assert {item.citation.source_file for item in decision.selected} == {SUMMIT_MANUAL}


@pytest.mark.parametrize(
    ("alias", "expected_document"),
    [
        ("2196", SUMMIT_MANUAL),
        ("SuMmIt", SUMMIT_MANUAL),
        ("DESMI", DESMI_MANUAL),
        ("t1739", DESMI_MANUAL),
    ],
)
def test_each_exact_alias_routes_to_its_manual(alias: str, expected_document: str) -> None:
    candidate = _path_candidate(
        expected_document,
        8,
        f"{alias.casefold()}-chunk",
        f"{alias} 轴承 温度",
    )

    decision = select_evidence(f"{alias} 轴承 温度？", _payload(candidate))

    assert decision.allowed is True
    assert decision.routed_document == expected_document
    assert decision.selected[0].citation.source_file == expected_document


@pytest.mark.parametrize(
    ("filename", "expected_document", "other_document"),
    [
        ("2196-ansi-manual-chinese.pdf", SUMMIT_MANUAL, DESMI_MANUAL),
        ("t1739cn.pdf", DESMI_MANUAL, SUMMIT_MANUAL),
    ],
)
def test_explicit_filename_routes_and_excludes_the_other_manual(
    filename: str,
    expected_document: str,
    other_document: str,
) -> None:
    other = _path_candidate(other_document, 1, "other", f"{filename} 轴承 温度")
    expected = _path_candidate(expected_document, 2, "expected", "轴承 温度")

    decision = select_evidence(f"{filename} 轴承 温度", _payload(other, expected))

    assert decision.routed_document == expected_document
    assert {item.citation.source_file for item in decision.selected} == {expected_document}


def test_explicit_filename_takes_precedence_over_a_competing_generic_alias() -> None:
    summit = _path_candidate(SUMMIT_MANUAL, 1, "summit", "轴承 温度")
    desmi = _path_candidate(DESMI_MANUAL, 2, "desmi", "DESMI 轴承 温度")

    decision = select_evidence(
        "2196-ansi-manual-chinese.pdf DESMI 轴承 温度", _payload(desmi, summit)
    )

    assert decision.routed_document == SUMMIT_MANUAL
    assert {item.citation.source_file for item in decision.selected} == {SUMMIT_MANUAL}


def test_aliases_for_both_manuals_keep_cross_document_candidates() -> None:
    summit = _path_candidate(SUMMIT_MANUAL, 2, "summit", "SUMMIT 轴承 温度")
    desmi = _path_candidate(DESMI_MANUAL, 3, "desmi", "DESMI 轴承 温度")

    decision = select_evidence("SUMMIT DESMI 轴承 温度？", _payload(summit, desmi))

    assert decision.allowed is True
    assert decision.routed_document is None
    assert {item.citation.source_file for item in decision.selected} == {
        SUMMIT_MANUAL,
        DESMI_MANUAL,
    }


def test_ambiguous_aliases_exclude_unmatched_documents() -> None:
    summit = _path_candidate(SUMMIT_MANUAL, 2, "summit", "SUMMIT 轴承 温度")
    desmi = _path_candidate(DESMI_MANUAL, 3, "desmi", "DESMI 轴承 温度")
    unrelated = _path_candidate(
        "other-manual.pdf",
        4,
        "unrelated",
        "SUMMIT DESMI 轴承 温度",
    )

    decision = select_evidence("SUMMIT DESMI 轴承 温度？", _payload(summit, desmi, unrelated))

    assert decision.routed_document is None
    assert {item.citation.source_file for item in decision.selected} == {
        SUMMIT_MANUAL,
        DESMI_MANUAL,
    }


def test_chunk_header_is_a_trusted_metadata_decoder_path() -> None:
    candidate = _header_candidate(
        DESMI_MANUAL,
        11,
        "desmi-header",
        "DESMI 机械 密封 检查",
    )

    decision = select_evidence("DESMI 机械 密封 如何检查？", _payload(candidate))

    assert decision.allowed is True
    assert decision.selected[0].citation == Citation(DESMI_MANUAL, 11, "desmi-header")


def test_provenance_metadata_cannot_satisfy_overlap() -> None:
    candidate = _header_candidate(SUMMIT_MANUAL, 11, "unrelated", "无关内容")

    decision = select_evidence("火星基地 page 11", _payload(candidate))

    assert decision == EvidenceDecision(False, None, ())


def test_conflicting_chunk_header_cannot_satisfy_overlap() -> None:
    selected_citation = Citation(SUMMIT_MANUAL, 3, "selected")
    conflicting_header = encode_chunk_header(Citation(DESMI_MANUAL, 11, "conflicting"))
    candidate = {
        "file_path": encode_source_ref(selected_citation),
        "content": f"{conflicting_header}\n无关内容",
    }

    decision = select_evidence("火星基地 page 11", _payload(candidate))

    assert decision == EvidenceDecision(False, None, ())


def test_normalized_tokens_rank_by_overlap_then_original_rank() -> None:
    lower_rank = _path_candidate(
        DESMI_MANUAL,
        1,
        "lower-rank",
        "t1739 机械密封 50hz",
    )
    best = _path_candidate(
        DESMI_MANUAL,
        2,
        "best",
        "T1739 机械密封 50HZ MODEL-X",
    )
    tied_later = _path_candidate(
        DESMI_MANUAL,
        3,
        "tied-later",
        "T1739 机械密封 50HZ",
    )

    full_width_question = (
        "\uff34\uff11\uff17\uff13\uff19 机械密封 \uff15\uff10\uff28\uff5a "
        "\uff2d\uff2f\uff24\uff25\uff2c\uff0d\uff38"
    )
    decision = select_evidence(full_width_question, _payload(lower_rank, best, tied_later))

    assert [item.citation.chunk_id for item in decision.selected] == [
        "best",
        "lower-rank",
        "tied-later",
    ]


def test_reference_and_chunk_duplicates_merge_text_and_keep_first_rank() -> None:
    first = Citation(SUMMIT_MANUAL, 9, "same-page-first")
    second = Citation(SUMMIT_MANUAL, 9, "same-page-second")
    payload = {
        "data": {
            "references": [
                {"file_path": encode_source_ref(first)},
                {"file_path": encode_source_ref(second)},
            ],
            "chunks": [
                {
                    "file_path": encode_source_ref(second),
                    "content": "SUMMIT 轴承 温度",
                },
                {
                    "file_path": encode_source_ref(first),
                    "content": "SUMMIT 轴承 温度",
                },
            ],
        }
    }

    decision = select_evidence("SUMMIT 轴承 温度？", payload)

    assert [item.citation.chunk_id for item in decision.selected] == [
        "same-page-first",
        "same-page-second",
    ]
    assert [item.rank for item in decision.selected] == [0, 1]
    assert all(item.text == "SUMMIT 轴承 温度" for item in decision.selected)


def test_stopword_only_overlap_and_one_alias_refuses_without_a_route() -> None:
    candidate = _path_candidate(SUMMIT_MANUAL, 4, "stopwords", "SUMMIT 如何 什么 的")

    decision = select_evidence("SUMMIT 如何 什么 的？", _payload(candidate))

    assert decision == EvidenceDecision(False, None, ())


def test_unknown_question_with_unshared_terms_refuses() -> None:
    candidate = _path_candidate(SUMMIT_MANUAL, 5, "storage", "长期 存放 轴承 防腐")

    decision = select_evidence("火星基地零重力维护周期？", _payload(candidate))

    assert decision == EvidenceDecision(False, None, ())


def test_generic_chinese_bigrams_do_not_satisfy_the_evidence_gate() -> None:
    candidate = _path_candidate(
        SUMMIT_MANUAL,
        6,
        "generic-maintenance",
        "设备维护周期要求。",
    )

    decision = select_evidence("设备维护周期如何确定？", _payload(candidate))

    assert decision == EvidenceDecision(False, None, ())


def test_substantive_unspaced_chinese_phrase_passes_the_evidence_gate() -> None:
    candidate = _path_candidate(
        SUMMIT_MANUAL,
        7,
        "bearing-temperature",
        "轴承温度过高时检查润滑。",
    )

    decision = select_evidence("轴承温度过高怎么办？", _payload(candidate))

    assert decision.allowed is True
    assert decision.selected[0].citation.chunk_id == "bearing-temperature"


def test_generic_unspaced_chinese_instruction_does_not_pass_the_evidence_gate() -> None:
    candidate = _path_candidate(
        SUMMIT_MANUAL,
        8,
        "generic-instruction",
        "如何进行更换密封",
    )

    decision = select_evidence("如何进行检查轴承", _payload(candidate))

    assert decision == EvidenceDecision(False, None, ())


def test_generic_cjk_instruction_prefix_does_not_satisfy_overlap() -> None:
    candidate = _path_candidate(
        SUMMIT_MANUAL,
        9,
        "generic-prefix",
        "具体操作步骤更换密封",
    )

    decision = select_evidence("具体操作步骤检查轴承", _payload(candidate))

    assert decision == EvidenceDecision(False, None, ())


def test_domain_tokens_normalize_high_and_overhigh_for_near_chinese_phrasing() -> None:
    candidate = _path_candidate(
        SUMMIT_MANUAL,
        10,
        "bearing-high-temperature",
        "轴承温度过高时检查润滑。",
    )

    decision = select_evidence("轴承温度高怎么办？", _payload(candidate))

    assert decision.allowed is True
    assert decision.selected[0].citation.chunk_id == "bearing-high-temperature"


def test_general_cjk_terms_match_unseen_substantive_phrase() -> None:
    candidate = _path_candidate(
        SUMMIT_MANUAL,
        11,
        "rotor-imbalance",
        "转子不平衡时应检查联轴器。",
    )

    decision = select_evidence("转子不平衡怎么办？", _payload(candidate))

    assert decision.allowed is True
    assert decision.selected[0].citation.chunk_id == "rotor-imbalance"


def test_opposite_temperature_condition_refuses_otherwise_matching_evidence() -> None:
    candidate = _path_candidate(
        SUMMIT_MANUAL,
        12,
        "bearing-low-temperature",
        "轴承温度低时检查冷却系统。",
    )

    decision = select_evidence("轴承温度高怎么办？", _payload(candidate))

    assert decision == EvidenceDecision(False, None, ())


def test_generic_instruction_phrase_embedded_after_a_preamble_cannot_open_the_gate() -> None:
    candidate = _path_candidate(
        SUMMIT_MANUAL,
        13,
        "embedded-generic-instruction",
        "请说明具体操作步骤更换密封。",
    )

    decision = select_evidence("请说明具体操作步骤检查轴承", _payload(candidate))

    assert decision == EvidenceDecision(False, None, ())


@pytest.mark.parametrize(
    ("question", "text"),
    [
        ("泵体泄漏怎么办？", "发现泄漏后应立即停机。"),
        ("泵体漏油怎么办？", "发现漏油后应检查密封件。"),
    ],
)
def test_unseen_substantive_two_character_cjk_condition_passes_the_gate(
    question: str, text: str
) -> None:
    candidate = _path_candidate(SUMMIT_MANUAL, 14, "two-character-condition", text)

    decision = select_evidence(question, _payload(candidate))

    assert decision.allowed is True
    assert decision.selected[0].citation.chunk_id == "two-character-condition"


def test_lowering_a_temperature_is_not_an_opposite_low_temperature_condition() -> None:
    candidate = _path_candidate(
        SUMMIT_MANUAL,
        15,
        "lowering-temperature",
        "通过降低轴承温度防止过热。",
    )

    decision = select_evidence("轴承温度高怎么办？", _payload(candidate))

    assert decision.allowed is True
    assert decision.selected[0].citation.chunk_id == "lowering-temperature"


@pytest.mark.parametrize(
    "question",
    [
        "这两份泵手册中，Wi-Fi 配网和无线网络密码应该如何设置？",
        "两份手册指定必须购买哪个品牌、哪个型号的变频器？",
    ],
)
def test_generic_manual_metadata_overlap_does_not_open_the_gate(question: str) -> None:
    candidate = _path_candidate(
        SUMMIT_MANUAL,
        16,
        "generic-manual-metadata",
        "本手册介绍泵的安装、操作和维护要求。",
    )

    decision = select_evidence(question, _payload(candidate))

    assert decision == EvidenceDecision(False, None, ())


@pytest.mark.parametrize(
    ("question", "text"),
    [
        ("泵体泄漏怎么办？", "泵体材质为铸铁。"),
        ("泵体泄漏怎么办？", "泵体应每月维护。"),
        ("转子不平衡怎么办？", "转子应定期检查。"),
        ("轴承温度高怎么办？", "轴承应每月检查。"),
    ],
)
def test_single_shared_cjk_term_without_matching_evidence_refuses(question: str, text: str) -> None:
    candidate = _path_candidate(SUMMIT_MANUAL, 17, "single-generic-term", text)

    decision = select_evidence(question, _payload(candidate))

    assert decision == EvidenceDecision(False, None, ())


def test_troubleshooting_selection_keeps_actionable_chunk_ahead_of_manual_title_pages() -> None:
    question = "离心泵运行中振动突然增大怎么排查?"
    title_page = _path_candidate(
        SUMMIT_MANUAL,
        23,
        "title-page",
        "安装、操作及维护手册\n离心泵故障诊断及排除",
    )
    another_title_page = _path_candidate(
        SUMMIT_MANUAL,
        24,
        "another-title-page",
        "安装、操作及维护手册\n离心泵故障诊断及排除",
    )
    diagnostic_page = _path_candidate(
        DESMI_MANUAL,
        39,
        "diagnostic-page",
        "故障诊断\n水泵振动，运行数据不稳定。检查管道和配件。",
    )
    follow_up_page = _path_candidate(
        DESMI_MANUAL,
        42,
        "follow-up-page",
        "故障诊断\n观察水泵振动或噪音过大，提供运行读数和日志数据。",
    )

    decision = select_evidence(
        question,
        _payload(follow_up_page, title_page, another_title_page, diagnostic_page),
    )

    selected_ids = [item.citation.chunk_id for item in decision.selected]
    assert decision.allowed is True
    assert "diagnostic-page" in selected_ids
    assert "title-page" not in selected_ids
    assert "another-title-page" not in selected_ids


def test_chinese_cjk_tokens_do_not_cross_structural_particles() -> None:
    """Cross-particle fragments made ordinary Chinese questions unmatchable."""

    tokens = _tokens("泵的安装步骤是什么？")

    assert "安装" in tokens
    assert not {token for token in tokens if "的" in token or token.endswith("是")}


def test_installation_question_matches_installation_chunks() -> None:
    """Regression: 泵的安装步骤是什么 selected one chunk and answered nothing."""

    candidates = (
        _path_candidate(
            SUMMIT_MANUAL,
            23,
            "vibration-base",
            "当泵安装在减震台座上，进出口管路需要用挠性接头。",
        ),
        _path_candidate(
            SUMMIT_MANUAL,
            22,
            "shim-base",
            "在水泵底板和基础之间使用垫片，确保安装固定时泵脚不受拉力。",
        ),
        _path_candidate(
            SUMMIT_MANUAL,
            44,
            "foot-table",
            "泵 支脚类型 轴 架 尺寸 Z X A B C D SP E1 E2 F H U 键槽",
        ),
    )

    decision = select_evidence("泵的安装步骤是什么？", _payload(*candidates))

    selected_ids = [item.citation.chunk_id for item in decision.selected]
    assert decision.allowed is True
    assert "vibration-base" in selected_ids
    assert "shim-base" in selected_ids


def test_mechanical_seal_disassembly_question_matches_seal_evidence() -> None:
    candidate = _path_candidate(
        SUMMIT_MANUAL,
        32,
        "seal-leak",
        "机械密封在运行期间仅会出现轻微泄漏或不可见泄漏（如蒸汽）的情况。",
    )

    decision = select_evidence("2196 泵的机械密封拆卸注意什么？", _payload(candidate))

    assert decision.allowed is True
    assert decision.selected[0].citation.chunk_id == "seal-leak"


@pytest.mark.parametrize(
    ("question", "text"),
    [
        # The chunk names the machine but never the fault being asked about.
        ("泵体泄漏怎么办？", "泵体材质为铸铁。"),
        # Unrelated subject: sharing only the corpus noun must not admit.
        ("泵的安装步骤是什么？", "今天天气很好适合去公园散步。"),
        # Fabricated material spec that no chunk states.
        ("泵体泄漏怎么办？", "该泵由钛合金整体铸造。"),
    ],
)
def test_subject_only_or_unrelated_chunks_still_refuse(question: str, text: str) -> None:
    candidate = _path_candidate(SUMMIT_MANUAL, 18, "subject-only", text)

    decision = select_evidence(question, _payload(candidate))

    assert decision == EvidenceDecision(False, None, ())


def test_model_specification_question_matches_model_listing() -> None:
    """Regression: 2196 泵有哪些型号规格 refused despite the manual listing them."""

    candidate = _path_candidate(
        SUMMIT_MANUAL,
        46,
        "model-listing",
        "泵型号规格包括 SUMMIT PUMP 2196 / 2196-LF / 2196-R / 2796 型，"
        "以及 STO、MTO、LTO、XLO 和 XLO-17 型号。",
    )

    decision = select_evidence("2196 泵有哪些型号规格？", _payload(candidate))

    assert decision.allowed is True
    assert decision.selected[0].citation.chunk_id == "model-listing"


def test_model_specification_question_still_refuses_unrelated_chunk() -> None:
    candidate = _path_candidate(
        SUMMIT_MANUAL,
        47,
        "unrelated",
        "今天天气很好适合去公园散步。",
    )

    decision = select_evidence("2196 泵有哪些型号规格？", _payload(candidate))

    assert decision == EvidenceDecision(False, None, ())


def test_boilerplate_and_figure_caption_helpers_and_selection_demotion() -> None:
    boilerplate = _path_candidate(
        "FusionServer 1288H V7 机架服务器规格书.pdf",
        4,
        "bp-1",
        "超聚变是超聚变数字技术股份有限公司的商标或者注册商标。版权所有，未经许可不得转载。",
    )
    caption = _path_candidate(
        "中国信通院 算力中心冷板式液冷发展研究报告（2024）.pdf",
        34,
        "cap-1",
        "图 9 液冷服务器部署示意图",
    )
    short_label = _path_candidate(
        "FusionDirector IT 智能运维软件彩页.pdf",
        2,
        "lbl-1",
        "液冷服务器",
    )
    body = _path_candidate(
        "算力基础设施产品手册（含 FusionPoD 与 DH120E V8，英文）.pdf",
        46,
        "body-1",
        "FusionPoD 整机柜液冷服务器采用集中供电、总线盲插和 100% 全液冷设计，支持高密度计算节点。",
    )

    assert is_boilerplate_chunk(boilerplate["content"]) is True
    assert is_figure_caption_chunk(caption["content"]) is True
    assert is_figure_caption_chunk(body["content"]) is False

    for diversify_flag in (False, True):
        decision = select_evidence(
            "超聚变液冷服务器有哪些？",
            _payload(boilerplate, caption, short_label, body),
            limit=3,
            diversify=diversify_flag,
        )
        assert decision.allowed is True
        selected_ids = [item.citation.chunk_id for item in decision.selected]
        assert "bp-1" not in selected_ids
        assert selected_ids[0] == "body-1"


def test_front_matter_english_toc_cover_and_caict_copyright_detected() -> None:
    assert is_boilerplate_chunk(
        "本报告版权属于中国信息通信研究院，并受法律保护。转载、摘编或利用其它方式使用本报告文字或者观点的，应注明“来源：中国信息通信研究院”。"
    ) is True
    assert is_boilerplate_chunk(
        "本文中，只是为了描述的简洁和方便理解，用“xFusion”指代“xFusion Digital Technologies Co., Ltd.”。"
    ) is True
    assert is_toc_chunk(
        "About This Document P01 01 Essentials for Advanced Liquid-Cooled Data Centers P02 02 Advantages P05"
    ) is True
    assert is_heading_only_chunk("Cold-Plate Liquid-cooled Server Reliability White Paper") is True
    assert is_heading_only_chunk("This server supports hot-swap drives.") is False
