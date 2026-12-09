from __future__ import annotations

from industrial_rag.evidence_answer_schema import EvidenceRef
from industrial_rag.structured_citation_output import (
    RequirementRegistry,
    SourceRegistry,
    StructuredCitationPoint,
    render_public_citation_numbers,
    validate_structured_citation_output,
)
from pydantic import ValidationError


def _evidence(chunk_id: str, *, generation_id: str = "g1") -> EvidenceRef:
    return EvidenceRef(
        evidence_id=f"E-{chunk_id}",
        chunk_id=chunk_id,
        generation_id=generation_id,
        document_name="manual.pdf",
        citation_id=f"cite-{chunk_id}",
        text=f"child text for {chunk_id}",
        is_child=True,
    )


def _registry() -> SourceRegistry:
    return SourceRegistry.from_evidence((_evidence("c2"), _evidence("c1")))


def _requirements(*values: str) -> RequirementRegistry:
    return RequirementRegistry.from_requirements(values)


def test_source_ids_follow_child_provider_order() -> None:
    registry = _registry()

    assert registry.source_ids == ("S1", "S2")
    assert registry.resolve("S1").chunk_id == "c2"
    assert registry.resolve("S2").evidence_id == "E-c1"


def test_status_is_success_for_points_without_unresolved_requirements() -> None:
    decision = validate_structured_citation_output(
        '{"answer_points":[{"text":"答案","source_ids":["S1"]}],'
        '"unresolved_requirement_ids":[]}',
        _registry(),
        _requirements(),
        "g1",
    )

    assert decision.status == "success"
    assert decision.valid is True


def test_status_is_partial_for_points_with_unresolved_requirements() -> None:
    decision = validate_structured_citation_output(
        '{"answer_points":[{"text":"答案","source_ids":["S1"]}],'
        '"unresolved_requirement_ids":["R1"]}',
        _registry(),
        _requirements("need another fact"),
        "g1",
    )

    assert decision.status == "partial_answer"
    assert decision.valid is True


def test_status_is_insufficient_for_empty_points() -> None:
    decision = validate_structured_citation_output(
        '{"answer_points":[],"unresolved_requirement_ids":["R1"]}',
        _registry(),
        _requirements("need a fact"),
        "g1",
    )

    assert decision.status == "insufficient_evidence"
    assert decision.valid is True


def _decision_or_none(
    payload: str,
    registry: SourceRegistry | None = None,
    requirements: RequirementRegistry | None = None,
    generation_id: str = "g1",
):
    try:
        return validate_structured_citation_output(
            payload,
            registry or _registry(),
            requirements or _requirements(),
            generation_id,
        )
    except ValidationError:
        return None


def test_unknown_source_uses_atomic_j0_postprocessing() -> None:
    decision = _decision_or_none(
        '{"answer_points":[{"text":"答案","source_ids":["S9"]}],'
        '"unresolved_requirement_ids":[]}'
    )

    assert decision is not None
    assert decision.fallback_mode == "fallback_to_j0_postprocessing"


def test_wrong_generation_uses_atomic_j0_postprocessing() -> None:
    decision = _decision_or_none(
        '{"answer_points":[{"text":"答案","source_ids":["S1"]}],'
        '"unresolved_requirement_ids":[]}',
        SourceRegistry.from_evidence((_evidence("c1", generation_id="other"),)),
    )

    assert decision is not None
    assert decision.fallback_mode == "fallback_to_j0_postprocessing"


def test_more_than_two_or_duplicate_sources_uses_atomic_j0_postprocessing() -> None:
    decision = _decision_or_none(
        '{"answer_points":[{"text":"答案","source_ids":["S1","S1","S2"]}],'
        '"unresolved_requirement_ids":[]}'
    )

    assert decision is not None
    assert decision.fallback_mode == "fallback_to_j0_postprocessing"


def test_missing_answer_points_uses_safe_failure() -> None:
    decision = _decision_or_none('{"status":"success"}')

    assert decision is not None
    assert decision.fallback_mode == "safe_failure_no_second_generation"


def test_unknown_requirement_uses_atomic_j0_postprocessing() -> None:
    decision = _decision_or_none(
        '{"answer_points":[{"text":"答案","source_ids":["S1"]}],'
        '"unresolved_requirement_ids":["R9"]}',
        requirements=_requirements("known requirement"),
    )

    assert decision is not None
    assert decision.fallback_mode == "fallback_to_j0_postprocessing"


def test_parent_without_real_child_never_enters_source_registry() -> None:
    parent = EvidenceRef(
        evidence_id="E-parent",
        chunk_id="parent-1",
        generation_id="g1",
        document_name="manual.pdf",
        citation_id=None,
        text="parent text must not masquerade as a child",
        is_child=False,
    )

    assert SourceRegistry.from_evidence((parent,)).source_ids == ()


def test_public_citation_numbers_follow_first_answer_use_not_source_order() -> None:
    numbers = render_public_citation_numbers(
        (
            StructuredCitationPoint("first", ("S2",)),
            StructuredCitationPoint("second", ("S1", "S2")),
        )
    )

    assert numbers == ((1,), (2, 1))


def test_repeated_source_reuses_its_public_citation_number() -> None:
    numbers = render_public_citation_numbers(
        (
            StructuredCitationPoint("first", ("S1",)),
            StructuredCitationPoint("second", ("S1",)),
        )
    )

    assert numbers == ((1,), (1,))


def test_provenance_only_structured_point_is_not_semantic_answer_point() -> None:
    decision = validate_structured_citation_output(
        '{"answer_points":[{"text":"[[INDUSTRIAL_RAG_SOURCE file=manual.pdf page=9 chunk=c1]]",'
        '"source_ids":["S1"]}],"unresolved_requirement_ids":[]}',
        _registry(),
        _requirements(),
        "g1",
    )

    assert decision.answer_points == ()
    assert decision.status == "insufficient_evidence"


def test_structured_factual_point_keeps_fact_and_strips_internal_marker() -> None:
    decision = validate_structured_citation_output(
        '{"answer_points":[{"text":"泵轴每周旋转一次。[[INDUSTRIAL_RAG_SOURCE file=manual.pdf page=9 chunk=c1]]",'
        '"source_ids":["S1"]}],"unresolved_requirement_ids":[]}',
        _registry(),
        _requirements(),
        "g1",
    )

    assert decision.answer_points[0].text == "泵轴每周旋转一次。"

def test_table_reference_temperature_does_not_limit_bearing_maximum() -> None:
    import json
    from dataclasses import replace

    source = replace(
        _evidence("temperature"),
        text="表2所示信息是基于70°F的室温。最高轴承工作温度为175°F。",
    )
    for claim, expected in (
        ("最高轴承工作温度为175°F，该数据基于70°F室温条件。", "partial_answer"),
        ("在70°F室温条件下，最高轴承工作温度为175°F。", "partial_answer"),
        ("最高轴承工作温度为175°F。70°F为表2的室温基准。", "success"),
    ):
        payload = json.dumps({"answer_points": [{"text": claim, "source_ids": ["S1"]}]})
        result = validate_structured_citation_output(
            payload, SourceRegistry.from_evidence((source,)), _requirements(), "g1"
        )
        assert result.status == expected
        assert result.valid
        if expected == "partial_answer":
            assert result.answer_points[0].text == "manual.pdf：最高轴承工作温度为175°F。"
            assert result.answer_points[0].source_ids == ("S1",)


def test_adjacent_model_label_does_not_limit_a_direct_drive_rule() -> None:
    import json
    from dataclasses import replace

    source = replace(_evidence("temperature"),
        text="DNS标准结构为免维护轴承。对于直连结构轴承温度不得超过电机允许值。")
    payload = json.dumps({"answer_points": [
        {"text": "对于DNS标准结构直连轴承，温度不得超过电机允许值。", "source_ids": ["S1"]},
        {"text": "对于DNS标准结构（免维护轴承），直连结构的轴承温度不得超过电机允许值。", "source_ids": ["S1"]},
        {"text": "标准结构的轴承温度不得超过电机允许值。", "source_ids": ["S1"]},
        {"text": "对于直连结构，轴承温度不得超过电机允许值。", "source_ids": ["S1"]},
    ]})
    result = validate_structured_citation_output(
        payload, SourceRegistry.from_evidence((source,)), _requirements(), "g1"
    )
    assert result.status == "partial_answer"
    assert result.answer_points == (
        StructuredCitationPoint("对于直连结构，轴承温度不得超过电机允许值。", ("S1",)),
    )

def test_numeric_claim_preserves_units_and_explicit_condition() -> None:
    from industrial_rag.structured_citation_output import condition_links_supported

    sources = ("当室温为70°F时，轴承最高温度为175°F。",)
    assert condition_links_supported("室温为70°F时，轴承最高温度为175°F。", sources)
    for answer in (
        "轴承最高温度为175°C。",
        "室温为90°F时，轴承最高温度为175°F。",
        "轴承最高温度为185°F。",
    ):
        assert not condition_links_supported(answer, sources)
    assert condition_links_supported(
        "最终厚度为0.060英寸（约1.52毫米）。", ('0.060”',)
    )

def test_temperature_correction_keeps_the_verified_limit_and_measurement_location() -> None:
    import json
    from dataclasses import replace

    source = replace(
        _evidence("temperature"),
        text="确保水泵（泵组）的轴承温度不超过85°C（在轴承支架外测量）。",
    )
    for draft in (
        "95°C并不是手册规定的轴承温度上限，实际轴承温度不超过85°C，在轴承支架外测量。",
        "对于重载结构轴承，确保水泵（泵组）的轴承温度不超过85°C。",
    ):
        decision = validate_structured_citation_output(
            json.dumps({"answer_points": [{"text": draft, "source_ids": ["S1"]}]}),
            SourceRegistry.from_evidence((source,)), _requirements(), "g1",
        )
        assert decision.answer_points[0].source_ids == ("S1",)
        assert decision.answer_points[0].text == f"manual.pdf：{source.text}"

    wrong = validate_structured_citation_output(
        json.dumps({"answer_points": [{"text": "轴承温度不超过95°C。", "source_ids": ["S1"]}]}),
        SourceRegistry.from_evidence((source,)), _requirements(), "g1",
    )
    assert wrong.status == "insufficient_evidence"

def test_rejected_scoped_temperature_guess_falls_back_to_the_selected_verbatim_fact() -> None:
    import json
    from dataclasses import replace

    reference = "确保水泵（泵组）的轴承温度不超过85°C（在轴承支架外测量）。"
    registry = SourceRegistry.from_evidence((replace(_evidence("bearing-limit"), text=reference),))
    payload = json.dumps({"answer_points": [
        {"text": "该型泵允许轴承温度不超过95°C。", "source_ids": ["S1"]},
    ]})
    answer = validate_structured_citation_output(
        payload, registry, _requirements(), "g1",
        scoped_question="有人说这本手册允许轴承温度到95°C。请核对温度上限和测量位置。",
    )
    assert answer.status == "partial_answer"
    assert answer.answer_points[0].text == f"manual.pdf：{reference}"
    unrelated = validate_structured_citation_output(
        payload, registry, _requirements(), "g1",
        scoped_question="这本手册中电机报警继电器工作的最大电压和测量位置是什么？",
    )
    assert unrelated.status == "insufficient_evidence"


def test_catalog_mode_allows_up_to_four_source_ids_per_point() -> None:
    import json

    registry = SourceRegistry.from_evidence(
        (_evidence("c1"), _evidence("c2"), _evidence("c3"), _evidence("c4"))
    )
    payload = json.dumps(
        {
            "status": "success",
            "answer_points": [
                {
                    "text": "Summary for c1, c2, c3",
                    "source_ids": ["S1", "S2", "S3"],
                }
            ],
            "unresolved_requirement_ids": [],
        }
    )

    default_res = validate_structured_citation_output(payload, registry, _requirements(), "g1")
    assert default_res.valid is False
    assert "too_many_source_ids" in default_res.fallback_reason

    catalog_res = validate_structured_citation_output(
        payload, registry, _requirements(), "g1", max_source_ids_per_point=4
    )
    assert catalog_res.valid is True
    assert catalog_res.status == "success"
    assert catalog_res.answer_points[0].source_ids == ("S1", "S2", "S3")
