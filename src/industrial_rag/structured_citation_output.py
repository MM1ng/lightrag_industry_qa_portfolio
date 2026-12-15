"""Request-local structured citation contracts.

This module is deliberately limited to deterministic source and requirement
identity.  It never asks a model whether a source semantically entails text.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictStr, ValidationError

from industrial_rag.citation_formatter import (
    is_provenance_only_fragment,
    strip_provenance_metadata,
)
from industrial_rag.evidence_answer_schema import EvidenceRef

StructuredStatus = Literal["success", "partial_answer", "insufficient_evidence"]
FallbackMode = Literal[
    "fallback_to_j0_postprocessing", "safe_failure_no_second_generation"
]


def _sha256(value: object) -> str:
    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True, slots=True)
class SourceEntry:
    source_id: str
    evidence: EvidenceRef
    content_sha256: str

    def trace_payload(self) -> dict[str, str]:
        return {
            "source_id": self.source_id,
            "evidence_id": self.evidence.evidence_id,
            "chunk_id": self.evidence.chunk_id,
            "generation_id": self.evidence.generation_id,
            "content_sha256": self.content_sha256,
        }


@dataclass(frozen=True, slots=True)
class SourceRegistry:
    entries: tuple[SourceEntry, ...]

    @classmethod
    def from_evidence(cls, evidence: tuple[EvidenceRef, ...]) -> SourceRegistry:
        entries = tuple(
            SourceEntry(
                source_id=f"S{index}",
                evidence=item,
                content_sha256=hashlib.sha256(item.text.encode("utf-8")).hexdigest(),
            )
            for index, item in enumerate(evidence, 1)
            if item.is_child and bool(item.citation_id) and bool(item.text.strip())
        )
        return cls(entries)

    @property
    def source_ids(self) -> tuple[str, ...]:
        return tuple(entry.source_id for entry in self.entries)

    @property
    def sha256(self) -> str:
        return _sha256([entry.trace_payload() for entry in self.entries])

    def resolve(self, source_id: str) -> EvidenceRef | None:
        for entry in self.entries:
            if entry.source_id == source_id:
                return entry.evidence
        return None


@dataclass(frozen=True, slots=True)
class RequirementEntry:
    requirement_id: str
    label: str


@dataclass(frozen=True, slots=True)
class RequirementRegistry:
    entries: tuple[RequirementEntry, ...]

    @classmethod
    def from_requirements(cls, requirements: tuple[str, ...]) -> RequirementRegistry:
        return cls(
            tuple(
                RequirementEntry(f"R{index}", label)
                for index, label in enumerate(requirements, 1)
                if label.strip()
            )
        )

    @property
    def requirement_ids(self) -> tuple[str, ...]:
        return tuple(entry.requirement_id for entry in self.entries)

    @property
    def sha256(self) -> str:
        return _sha256(
            [
                {"requirement_id": entry.requirement_id, "label": entry.label}
                for entry in self.entries
            ]
        )


class ProviderAnswerPoint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: StrictStr = Field(min_length=1)
    source_ids: list[StrictStr]


class ProviderComparisonCell(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: StrictStr = Field(min_length=1)
    source_ids: list[StrictStr] = Field(default_factory=list)


class ProviderComparisonRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dimension: StrictStr = Field(min_length=1)
    cells: list[ProviderComparisonCell]


class ProviderComparisonTable(BaseModel):
    model_config = ConfigDict(extra="forbid")

    columns: list[StrictStr]
    rows: list[ProviderComparisonRow]


class ProviderStructuredOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: StructuredStatus | None = None
    answer_points: list[ProviderAnswerPoint]
    unresolved_requirement_ids: list[StrictStr] = Field(default_factory=list)
    comparison_table: ProviderComparisonTable | None = None


@dataclass(frozen=True, slots=True)
class StructuredCitationPoint:
    text: str
    source_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class StructuredComparisonCell:
    text: str
    source_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class StructuredComparisonRow:
    dimension: str
    cells: tuple[StructuredComparisonCell, ...]


@dataclass(frozen=True, slots=True)
class StructuredComparisonTable:
    columns: tuple[str, ...]
    rows: tuple[StructuredComparisonRow, ...]


@dataclass(frozen=True, slots=True)
class RenderedComparisonCell:
    text: str
    evidence_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class RenderedComparisonRow:
    dimension: str
    cells: tuple[RenderedComparisonCell, ...]


@dataclass(frozen=True, slots=True)
class RenderedComparisonTable:
    columns: tuple[str, ...]
    rows: tuple[RenderedComparisonRow, ...]


@dataclass(frozen=True, slots=True)
class StructuredCitationDecision:
    valid: bool
    status: StructuredStatus
    answer_points: tuple[StructuredCitationPoint, ...]
    unresolved_requirement_ids: tuple[str, ...]
    fallback_mode: FallbackMode | None = None
    fallback_reason: str | None = None
    raw_response_sha256: str = ""
    parsed_output_sha256: str | None = None
    rejected_conditions: int = 0
    comparison_table: StructuredComparisonTable | None = None


def render_public_citation_numbers(
    points: tuple[StructuredCitationPoint, ...],
) -> tuple[tuple[int, ...], ...]:
    """Allocate public citation numbers by first answer appearance."""

    assigned: dict[str, int] = {}
    rendered: list[tuple[int, ...]] = []
    for point in points:
        numbers: list[int] = []
        for source_id in point.source_ids:
            if source_id not in assigned:
                assigned[source_id] = len(assigned) + 1
            numbers.append(assigned[source_id])
        rendered.append(tuple(numbers))
    return tuple(rendered)


def _safe_failure(payload: str, reason: str) -> StructuredCitationDecision:
    return StructuredCitationDecision(
        valid=False,
        status="insufficient_evidence",
        answer_points=(),
        unresolved_requirement_ids=(),
        fallback_mode="safe_failure_no_second_generation",
        fallback_reason=reason,
        raw_response_sha256=hashlib.sha256(payload.encode("utf-8")).hexdigest(),
    )


def _citation_fallback(
    *,
    points: tuple[StructuredCitationPoint, ...],
    unresolved: tuple[str, ...],
    payload: str,
    parsed_sha: str,
    reasons: list[str],
) -> StructuredCitationDecision:
    return StructuredCitationDecision(
        valid=False,
        status="partial_answer" if unresolved else "success",
        answer_points=points,
        unresolved_requirement_ids=unresolved,
        fallback_mode="fallback_to_j0_postprocessing",
        fallback_reason=";".join(dict.fromkeys(reasons)),
        raw_response_sha256=hashlib.sha256(payload.encode("utf-8")).hexdigest(),
        parsed_output_sha256=parsed_sha,
    )


_SENTENCES = re.compile(r"[。！？；!?;]|\n\s*\n|\.(?=\s|$)")
_QUANTITY = re.compile(
    # The range separator is written by escape (en dash U+2013) so this line
    # stays ASCII; manuals use it in ranges such as 20 to 80 C.
    r"(?<![\w.])([+-]?\d+(?:\.\d+)?)(?:\s*(?:\u2013|-|~|至)\s*([+-]?\d+(?:\.\d+)?))?"
    r"\s*(°\s*[CF]|°|mm|cm|MPa|kPa|bar|rpm|Hz|毫米|厘米|英寸|[”″\"]|滴|%)(?![a-z])",
    re.I | re.ASCII,
)
_SUFFIX_CONDITION = re.compile(r"基于|前提是|前提为|受限于|取决于|仅适用于|适用条件为")
_PREFIX_CONDITION = re.compile(r"^\s*(?:在|当|如果|若)?([^，,]+?)(?:条件下|情况下|时)[，,]\s*(.+)$")
_NAMED_DRIVE_RULE = re.compile(
    r"(?:对于|针对|适用于)\s*([a-z]{2,})[^，,。]{0,24}[，,]?\s*(?:直连|直联)", re.I
)
_TEMPERATURE_SCOPE = re.compile(r"重载结构|标准结构|直连结构|直联结构")
_BEARING_TEMPERATURE = re.compile(r"轴承(?:的)?(?:工作)?温度")
_DOCUMENT_ABSENCE = re.compile(r"(?:未|没有)(?:明确|具体|直接)?(?:给出|注明|规定|提到|列出)|未检索到")
_UNIT_ALIASES = {"毫米": "mm", "厘米": "cm", "英寸": "in", '"': "in", "”": "in", "″": "in"}
_LENGTHS = {"mm": Decimal(1), "cm": Decimal(10), "in": Decimal("25.4")}


def _quantities(text: str) -> set[tuple[Decimal, str]]:
    result = set()
    for first, last, raw_unit in _QUANTITY.findall(text):
        unit = re.sub(r"\s+", "", raw_unit).casefold()
        unit = _UNIT_ALIASES.get(unit, unit)
        if unit == "°" and "华氏度" in text:
            unit = "°f"
        for number in (first, last):
            if number:
                result.add((Decimal(number), unit))
    return result


def _supported_quantity(value: tuple[Decimal, str], provided: set[tuple[Decimal, str]]) -> bool:
    number, unit = value
    if value in provided:
        return True
    tolerance = Decimal("0.5").scaleb(min(0, number.as_tuple().exponent))
    for source_number, source_unit in provided:
        if source_unit == unit:
            continue
        if unit in _LENGTHS and source_unit in _LENGTHS:
            converted = source_number * _LENGTHS[source_unit] / _LENGTHS[unit]
        elif (source_unit, unit) == ("°f", "°c"):
            converted = (source_number - 32) * 5 / 9
        elif (source_unit, unit) == ("°c", "°f"):
            converted = source_number * 9 / 5 + 32
        else:
            continue
        if abs(number - converted) <= tolerance:
            return True
    return False


def _explicit_condition(
    clause: str,
) -> tuple[set[tuple[Decimal, str]], set[tuple[Decimal, str]]] | None:
    prefix = _PREFIX_CONDITION.search(clause)
    if prefix:
        condition, main = prefix.groups()
    else:
        suffix = _SUFFIX_CONDITION.search(clause)
        if not suffix:
            return None
        main, condition = clause[:suffix.start()], clause[suffix.end():]
        if re.search(r"(?:并非|并不|不|并不是|不应)\s*$", main):
            return None
    main_values, condition_values = _quantities(main), _quantities(condition)
    return (main_values, condition_values) if main_values and condition_values else None


def condition_links_supported(point: str, sources: tuple[str, ...]) -> bool:
    """Check explicit quantified conditions and model qualifiers within source clauses."""
    point = unicodedata.normalize("NFKC", point)
    normalized_sources = tuple(unicodedata.normalize("NFKC", source) for source in sources)
    evidence_clauses = [clause for source in normalized_sources for clause in _SENTENCES.split(source)]
    evidence_quantities = set().union(*(_quantities(source) for source in normalized_sources))
    if any(not _supported_quantity(value, evidence_quantities) for value in _quantities(point)):
        return False
    if _DOCUMENT_ABSENCE.search(point) and not any(
        re.sub(r"\s+", "", point).rstrip("。") in re.sub(r"\s+", "", source)
        for source in normalized_sources
    ):
        return False
    for clause in _SENTENCES.split(point):
        linked = _explicit_condition(clause)
        if linked:
            main_values, condition_values = linked
            if not any(
                any(_supported_quantity(value, source_link[0]) for value in main_values)
                and all(_supported_quantity(value, source_link[1]) for value in condition_values)
                for source in evidence_clauses
                if (source_link := _explicit_condition(source)) is not None
            ):
                return False
        temperatures = {value for value in _quantities(clause) if value[1] in {"°c", "°f"}}
        scopes = _TEMPERATURE_SCOPE.findall(clause)
        if scopes and (temperatures or _BEARING_TEMPERATURE.search(clause)) and not any(
            all(scope in source for scope in scopes)
            and (
                any(_supported_quantity(value, _quantities(source)) for value in temperatures)
                if temperatures else _BEARING_TEMPERATURE.search(source)
            )
            for source in evidence_clauses
        ):
            return False
        qualifier = _NAMED_DRIVE_RULE.search(clause)
        if qualifier and not any(
            re.search(rf"(?<![a-z0-9]){re.escape(qualifier.group(1))}(?![a-z0-9])", source, re.I)
            and re.search(r"直连|直联", source)
            for source in evidence_clauses
        ):
            return False
    return True


_UPPER_BOUND = re.compile(r"最高([\u3400-\u9fff]{2,24}?)(?:为|是|不得超过|不超过)")
_DIRECT_BOUND = re.compile(r"(?:^|的)([\u3400-\u9fff]{2,24}?)(?:不得超过|不超过|上限为|上限是)")
_CORRECTED_PREMISE = re.compile(r"并非|不是|不正确|不对|不符合|不准确|并未|而是|错误")


def _verified_independent_bound(
    point: StructuredCitationPoint, registry: SourceRegistry,
) -> StructuredCitationPoint | None:
    """Recover a verbatim cited bound when the draft adds an unsupported qualifier."""
    for draft in _SENTENCES.split(unicodedata.normalize("NFKC", point.text)):
        condition = _explicit_condition(draft)
        temperatures = {value for value in _quantities(draft) if value[1] in {"°c", "°f"}}
        if condition:
            main_values = condition[0]
        elif temperatures and (_CORRECTED_PREMISE.search(draft) or _TEMPERATURE_SCOPE.search(draft)):
            main_values = temperatures
        else:
            continue
        for source_id in point.source_ids:
            source = registry.resolve(source_id)
            if source is None:
                continue
            for sentence in _SENTENCES.split(source.text):
                normalized = unicodedata.normalize("NFKC", sentence).strip()
                bound = _UPPER_BOUND.match(normalized) or _DIRECT_BOUND.search(normalized)
                if not bound or bound.group(1) not in draft:
                    continue
                quantities = _quantities(normalized)
                if (
                    len(quantities) == 1
                    and any(_supported_quantity(value, quantities) for value in main_values)
                    and not any(word in normalized for word in ("条件", "情况下", "前提", "此时"))
                ):
                    text = re.sub(r"\s+", " ", sentence).strip()
                    return StructuredCitationPoint(f"{source.document_name}：{text}。", (source_id,))
    return None


_LIMIT_QUERY = re.compile(r"最高|上限|最大|最多|是否允许")
_MEASUREMENT_QUERY = re.compile(r"测量|测点|哪里测|在哪测")
_PARAMETER_TERMS = (
    ("轴承", "温度"),
    ("泵送液体", "温度"),
    ("入口", "压力"),
    ("出口", "压力"),
    ("工作", "压力"),
    ("转速",),
)


def _verified_limit_and_measurement(
    question: str, registry: SourceRegistry, generation_id: str,
) -> StructuredCitationPoint | None:
    """Recover one unambiguous, directly measured limit from the selected sources."""
    if not (_LIMIT_QUERY.search(question) and _MEASUREMENT_QUERY.search(question)):
        return None
    parameters = [terms for terms in _PARAMETER_TERMS if all(term in question for term in terms)]
    if len(parameters) != 1:
        return None
    candidates: dict[tuple[str, frozenset[tuple[Decimal, str]]], StructuredCitationPoint] = {}
    for entry in registry.entries:
        source = entry.evidence
        if source.generation_id != generation_id:
            continue
        for sentence in _SENTENCES.split(source.text):
            normalized = unicodedata.normalize("NFKC", sentence).strip()
            if (
                not all(term in normalized for term in parameters[0])
                or not ("测量" in normalized and ("外测量" in normalized or "处测量" in normalized))
                or not (_UPPER_BOUND.match(normalized) or _DIRECT_BOUND.search(normalized))
                or _explicit_condition(normalized)
                or re.search(r"如果|若|前提|条件下|此时", normalized)
            ):
                continue
            values = frozenset(_quantities(normalized))
            if len(values) != 1:
                continue
            text = re.sub(r"\s+", " ", sentence).strip()
            key = (source.document_name, values)
            candidates.setdefault(key, StructuredCitationPoint(f"{source.document_name}：{text}。", (entry.source_id,)))
    return next(iter(candidates.values())) if len(candidates) == 1 else None


def _validate_comparison_table(
    table: ProviderComparisonTable,
    registry: SourceRegistry,
    generation_id: str,
    max_source_ids_per_point: int,
) -> StructuredComparisonTable | None:
    """对对比表的每个单元格逐一做来源身份和条件约束校验，无有效依据降级为"—"。"""
    columns = tuple(col.strip() for col in table.columns if col.strip())
    if len(columns) < 3 or not table.rows:
        return None
    expected_cells = len(columns) - 1
    validated_rows: list[StructuredComparisonRow] = []
    for row in table.rows:
        dimension = re.sub(r"\s+", " ", strip_provenance_metadata(row.dimension)).strip()
        if not dimension:
            continue
        cells_in = list(row.cells[:expected_cells])
        while len(cells_in) < expected_cells:
            cells_in.append(ProviderComparisonCell(text="—", source_ids=[]))
        validated_cells: list[StructuredComparisonCell] = []
        has_supported_cell = False
        for cell in cells_in:
            clean_text = re.sub(r"\s+", " ", strip_provenance_metadata(cell.text)).strip()
            sids = tuple(cell.source_ids)
            if (
                not clean_text
                or clean_text in {"—", "-", "N/A", "无"}
                or is_provenance_only_fragment(clean_text)
                or not sids
                or len(sids) > max_source_ids_per_point
                or len(set(sids)) != len(sids)
            ):
                validated_cells.append(StructuredComparisonCell("—", ()))
                continue
            source_texts: list[str] = []
            valid_sources = True
            for source_id in sids:
                source = registry.resolve(source_id)
                if (
                    source is None
                    or source.generation_id != generation_id
                    or not source.is_child
                    or not source.citation_id
                    or not source.text.strip()
                ):
                    valid_sources = False
                    break
                source_texts.append(source.text)
            if not valid_sources or not condition_links_supported(clean_text, tuple(source_texts)):
                validated_cells.append(StructuredComparisonCell("—", ()))
                continue
            has_supported_cell = True
            validated_cells.append(StructuredComparisonCell(clean_text, sids))
        if has_supported_cell:
            validated_rows.append(StructuredComparisonRow(dimension, tuple(validated_cells)))
    if not validated_rows:
        return None
    return StructuredComparisonTable(columns=columns, rows=tuple(validated_rows))


def validate_structured_citation_output(
    payload: str,
    registry: SourceRegistry,
    requirements: RequirementRegistry,
    generation_id: str,
    *,
    scoped_question: str = "",
    max_source_ids_per_point: int = 2,
) -> StructuredCitationDecision:
    """Validate the minimum output contract and derive its consistent status."""

    raw_sha = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    try:
        parsed = ProviderStructuredOutput.model_validate_json(payload)
    except ValidationError as error:
        return _safe_failure(payload, f"core_schema_invalid:{error.errors()[0]['type']}")
    points = tuple(
        StructuredCitationPoint(strip_provenance_metadata(point.text), tuple(point.source_ids))
        for point in parsed.answer_points
        if not is_provenance_only_fragment(point.text)
    )
    unresolved = tuple(parsed.unresolved_requirement_ids)
    parsed_sha = _sha256(parsed.model_dump(mode="json"))
    reasons: list[str] = []
    for point in points:
        if len(point.source_ids) > max_source_ids_per_point:
            reasons.append("too_many_source_ids")
        if len(set(point.source_ids)) != len(point.source_ids):
            reasons.append("duplicate_source_id")
        for source_id in point.source_ids:
            source = registry.resolve(source_id)
            if source is None:
                reasons.append("unknown_source_id")
            elif source.generation_id != generation_id:
                reasons.append("wrong_generation")
            elif not source.is_child or not source.citation_id or not source.text.strip():
                reasons.append("parent_without_child_mapping")
    if len(set(unresolved)) != len(unresolved):
        reasons.append("duplicate_requirement_id")
    if any(requirement_id not in requirements.requirement_ids for requirement_id in unresolved):
        reasons.append("unknown_requirement_id")
    if reasons:
        return _citation_fallback(
            points=points,
            unresolved=unresolved,
            payload=payload,
            parsed_sha=parsed_sha,
            reasons=reasons,
        )
    retained_points = []
    rejected_conditions = 0
    for point in points:
        if not point.source_ids:
            continue
        source_texts = tuple(source.text for source_id in point.source_ids if (source := registry.resolve(source_id)))
        if condition_links_supported(point.text, source_texts):
            retained_points.append(point)
            continue
        rejected_conditions += 1
        recovered = _verified_independent_bound(point, registry)
        if recovered and recovered not in retained_points:
            retained_points.append(recovered)
    # A rejected model statement must not suppress an unambiguous source quote
    # answering a scoped request for both the limit and its measurement point.
    if rejected_conditions and scoped_question:
        verified = _verified_limit_and_measurement(scoped_question, registry, generation_id)
        if verified and not any(
            _quantities(unicodedata.normalize("NFKC", point.text))
            and set(verified.source_ids) & set(point.source_ids)
            for point in retained_points
        ):
            retained_points.append(verified)
    retained = tuple(retained_points)
    status: StructuredStatus
    if not retained:
        status = "insufficient_evidence"
    elif unresolved or rejected_conditions or len(retained) < len(points):
        status = "partial_answer"
    else:
        status = "success"
    comparison_table = (
        _validate_comparison_table(
            parsed.comparison_table,
            registry,
            generation_id,
            max_source_ids_per_point,
        )
        if parsed.comparison_table is not None and retained
        else None
    )
    return StructuredCitationDecision(
        valid=True,
        status=status,
        answer_points=retained,
        unresolved_requirement_ids=unresolved,
        raw_response_sha256=raw_sha,
        parsed_output_sha256=parsed_sha,
        rejected_conditions=rejected_conditions,
        comparison_table=comparison_table,
    )
