"""按手册分册的有界词法检索。

- 问题点名了手册（文件名或品牌别名）时：沿用原有逻辑，整句 BM25 检索、每册按匹配度取前 2 条。
- 问题要求综合多份手册、但只点名了其中一部分时（如“综合两份手册……DESMI 手册……”）：
  展开到其余手册，并按子句路由、多子主题 BM25 融合、跨页续接与边际收益筛选证据。
- 只说“两份/所有手册”而未点名任何手册时：不介入，交给全局检索。
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import PurePath
from typing import Any

from industrial_rag.citation_formatter import Citation, collect_citations, encode_source_ref
from industrial_rag.evidence_policy import (
    DOCUMENT_ALIASES,
    EvidenceCandidate,
    EvidenceDecision,
    distinct_terms,
    is_boilerplate_chunk,
    is_continuation_step,
    is_figure_caption_chunk,
    is_heading_only_chunk,
    is_toc_chunk,
    match_terms,
    normalize_line_wraps,
    select_evidence,
    structural_penalty,
)
from industrial_rag.runtime_chunk_hydration import ChunkRegistry
from industrial_rag.services.lexical_retrieval import BM25Index

_MAX_MANUALS = 4
_HITS_PER_MANUAL = 24
_SELECTED_PER_MANUAL = 2
_MAX_SELECTED_PER_MANUAL = 3
_MAX_SUBQUERIES = 8
_MIN_CONTINUATION_CONCEPTS = 2
_SCOPE_CUE = re.compile(r"手册|说明书|只查|仅查|只依据|仅依据|manual", re.I)
_MULTI_MANUAL_CUE = re.compile(
    r"(?:综合|结合|对比|比较|汇总|涵盖|依据|参考|分别)?(?:这)?(?:两份|两本|两个|全部|所有|各份|各本|多份|多本|不同)(?:泵|设备)?(?:手册|说明书|文档|资料)"
    r"|(?:综合|结合|对比|比较)(?:这)?(?:两份|两本)"
    r"|\b(?:both|all)\s+manuals\b",
    re.I,
)
_SINGLE_SCOPE_ONLY_CUE = re.compile(r"只查|仅查|只依据|仅依据|只看|仅看|仅限|只限|only\s+from", re.I)
_QUERY_FILLER = re.compile(
    r"综合两份|综合两本|结合两份|结合两本|对比两份|对比两本|这两份|这两本|两份|两本|所有手册|全部手册|"
    r"请分别|分别|各自|请核对|核对|列出|手册里的|手册里|手册|要求|是什么|测量条件|指出了什么|有哪些|有什么|若发生"
)
_CLAUSE_SPLIT = re.compile(r"[？?！!。；;]+")
# “及”仅在独立连接词位置切分，避免切碎“涉及/危及/及时/以及”等词。
_SUBTOPIC_SPLIT = re.compile(r"或者|以及|还是|或|(?<![涉危波顾企普论触])及(?![时格早])|/|、|[，,\s]+")
_EXCLUDED = re.compile(r"(?:(?:不要|不必|无需|不)(?:引用|检索|查询|参考|依据|纳入|使用|查|看)|不用|(?<!不)排除|忽略)(?:另一本|另一个|另一份)?\s*[^，,。；;]{0,18}$")
_FILENAME = re.compile(r"(?<![a-z0-9_.-])[a-z0-9][a-z0-9_.-]*\.pdf(?![a-z0-9])", re.I)
_MODEL_ALIAS_RE = re.compile(
    r"(?<![A-Za-z0-9])"
    r"((?:[A-Za-z]+\d+[A-Za-z0-9]*|[1-9]\d{2,}[A-Za-z]*))"
    r"(?:\s+(v\d+|\d{2}))?"
    r"(?![A-Za-z0-9])",
    re.I,
)
_BRAND_PHRASE_RE = re.compile(
    r"(?<![A-Za-z0-9])(fusionone\s+[a-z0-9]{2,}|fusionos\s+\d{2})(?![A-Za-z0-9])",
    re.I,
)
_CAMEL_PRODUCT_RE = re.compile(r"(?<![A-Za-z0-9])([A-Za-z]{4,})(?![A-Za-z0-9])")
_YEAR_ALIAS_RE = re.compile(r"^(?:19|20)\d{2}$")
_MAX_SPEC_OVERVIEW_SELECTED = 20
_STEM_LATIN_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9-]*")
_STEM_BRAND_PREFIXES = frozenset(
    {
        "fusionserver",
        "fusionone",
        "xfusion",
        "fusionpod",
        "fusionos",
        "fusiondirector",
    }
)
_OVERVIEW_CUE = re.compile(
    r"介绍|概述|简介|概况|讲讲|讲解|说说|聊聊|了解|是什么|是啥|特点|特性|优势|亮点|定位|主要功能|核心功能"
)
_SPEC_OVERVIEW_CUE = re.compile(r"配置|规格|参数|硬件|性能|形态|尺寸|接口|扩展")
_SPEC_SECTION_CUE = re.compile(
    r"技术规格|规格参数|产品规格|硬件规格|配置参数|主要参数|基本参数|spec",
    re.I,
)
_SPEC_PRIORITY_KEYS = (
    "形态",
    "处理器",
    "cpu",
    "gpu",
    "加速卡",
    "内存",
    "存储",
    "硬盘",
    "pcie",
    "pcle",
    "网络",
    "电源",
    "风扇",
    "尺寸",
    "管理",
)
_OVERVIEW_FILLER = re.compile(
    r"请|帮我|帮忙|麻烦|简单|简要|大概|大致|详细|全面|系统|展开|介绍|一下|下|概述|简介|概况|"
    r"讲讲|讲解|说说|说明|聊聊|了解|看下|看看|是什么|是啥|干什么用的|干嘛用的|有哪些|有什么|"
    r"特点|特性|优势|亮点|定位|产品|主要功能|核心功能|功能|配置|规格|参数|硬件|性能|主要|核心|基本|"
    r"整体|总体|全部|服务器|规格书|白皮书|说明书|彩页|手册|文档|资料|情况|表现|"
    r"怎么样|如何|什么|和|与|及|的|了|呢|吧|吗|啊|呀|[？?！!。，,、；;：:\s]+"
)
_OVERVIEW_BOILERPLATE = re.compile(
    r"商标声明|版权所有|Copyright|All rights reserved|免责声明|法律声明",
    re.I,
)
_MAX_CATALOG_OVERVIEW_SELECTED = 12
_MAX_CATALOG_TOPIC_SELECTED = 8
_CATALOG_INTRO_CUE = re.compile(
    r"产品介绍|产品定位|新一代|推出|解决方案|是针对|面向|基于|架构|feature|handbook|datasheet|rack-scale|liquid-cool",
    re.I,
)
_CATALOG_REPORT_DOC = re.compile(r"发展研究报告|研究报告|可靠性白皮书", re.I)
_GENERIC_FILENAME_WORDS = frozenset(
    {
        "ansi",
        "chinese",
        "compute",
        "datasheet",
        "english",
        "factory",
        "fusionone",
        "fusionserver",
        "guide",
        "issue",
        "manual",
        "server",
        "spec",
        "storage",
        "token",
        "user",
        "version",
        "whitepaper",
    }
)


def _derive_filename_aliases(name: str) -> set[str]:
    """从文件名提取可用于路由的产品型号与唯一英文产品标识。"""
    stem = PurePath(name).stem
    aliases: set[str] = set()
    stripped_stem = re.sub(r"\s*[（(][^（）()]{1,20}[）)]\s*$", "", stem).strip()
    if stripped_stem and stripped_stem != stem and len(stripped_stem) >= 2:
        aliases.add(stripped_stem.casefold())
    for match in _MODEL_ALIAS_RE.finditer(stem):
        model = match.group(1).casefold()
        ver = match.group(2).casefold() if match.group(2) else None
        if model.startswith("v") and model[1:].isdecimal():
            continue
        if _YEAR_ALIAS_RE.fullmatch(model):
            continue
        if model not in _GENERIC_FILENAME_WORDS:
            aliases.add(model)
            if ver:
                aliases.add(f"{model} {ver}")
    for match in _BRAND_PHRASE_RE.finditer(stem):
        aliases.add(" ".join(match.group(1).casefold().split()))
    for match in _CAMEL_PRODUCT_RE.finditer(stem):
        raw = match.group(1)
        lowered = raw.casefold()
        if lowered in _GENERIC_FILENAME_WORDS:
            continue
        # 仅保留带内部大小写变化的产品品牌词（如 iBMC、FusionDirector、FusionPoD）
        if any(c.islower() for c in raw) and any(c.isupper() for c in raw[1:]):
            aliases.add(lowered)
    return aliases


def _search_text(text: str) -> str:
    compact = normalize_line_wraps(text)
    return compact.replace("对正", "对中").replace("误差", "偏差").replace("供电", "电源")


# 原有点名手册检索路径使用的归一化与停用填充词，保持与改造前完全一致。
_LEGACY_HITS_PER_MANUAL = 8
_LEGACY_QUERY_FILLER = re.compile(r"请分别|分别|各自|请核对|核对|列出|手册里的|手册里|手册|要求|是什么|测量条件")


def _legacy_search_text(text: str) -> str:
    return text.replace("对正", "对中").replace("误差", "偏差")


def _excluded(question: str, start: int) -> bool:
    return bool(_EXCLUDED.search(re.split(r"[，,。；;]", question[:start])[-1].strip()))


def _build_subqueries(cleaned_clauses: list[str]) -> list[str]:
    """构造受控子查询：整体查询、各子句，再按子句轮流加入并列子主题（长片段优先）。

    轮流分配保证后面子句的子主题不会被前面子句的拆分挤出名额。
    """
    combined_q = " ".join(cleaned_clauses)
    subqueries: list[str] = [combined_q]
    if len(cleaned_clauses) > 1:
        subqueries.extend(cleaned_clauses)
    per_clause: list[list[str]] = []
    for clause in cleaned_clauses:
        parts = list(dict.fromkeys(
            part.strip("：: ")
            for part in _SUBTOPIC_SPLIT.split(clause)
            if len(part.strip("：: ")) >= 2
        ))
        if len(parts) < 2:
            per_clause.append([])
            continue
        # ≥3 字的片段单独成查询（长者优先）；“安全/润滑/风险”这类 2 字修饰词
        # 单独检索会泛化命中，因此并入最长片段组成一条组合查询。
        long_parts = sorted((part for part in parts if len(part) >= 3), key=lambda item: (-len(item), item))
        short_parts = [part for part in parts if len(part) <= 2]
        extras = list(long_parts)
        if long_parts and short_parts:
            extras.append(f"{long_parts[0]} {' '.join(short_parts)}")
        per_clause.append(extras)
    depth = 0
    while len(subqueries) < _MAX_SUBQUERIES and any(depth < len(items) for items in per_clause):
        for items in per_clause:
            if depth < len(items) and items[depth] not in subqueries:
                subqueries.append(items[depth])
                if len(subqueries) >= _MAX_SUBQUERIES:
                    break
        depth += 1
    return subqueries[:_MAX_SUBQUERIES]


def derive_document_aliases(document_names: Sequence[str]) -> dict[str, frozenset[str]]:
    """Derive unambiguous product/document routing aliases keyed by lowercased document name."""
    cleaned = tuple(
        dict.fromkeys(
            str(name).strip()
            for name in document_names
            if isinstance(name, str) and str(name).strip()
        )
    )
    derived_by_doc: dict[str, set[str]] = {}
    alias_owners: dict[str, set[str]] = defaultdict(set)
    for name in cleaned:
        doc_fold = name.casefold()
        derived = _derive_filename_aliases(name)
        derived_by_doc[doc_fold] = derived
        for alias in derived:
            alias_owners[alias].add(doc_fold)
    result: dict[str, frozenset[str]] = {}
    for name in cleaned:
        doc_fold = name.casefold()
        unique_derived = {
            alias for alias in derived_by_doc[doc_fold] if len(alias_owners[alias]) == 1
        }
        result[doc_fold] = frozenset(
            {
                doc_fold,
                PurePath(name).stem.casefold(),
                *DOCUMENT_ALIASES.get(name, ()),
                *unique_derived,
            }
        )
    return result


@dataclass(frozen=True, slots=True)
class ManualSearch:
    names: tuple[str, ...]
    decision: EvidenceDecision
    candidates: tuple[dict[str, Any], ...]
    overview_kind: str | None = None
    excluded_doc_ids: tuple[str, ...] = ()
    excluded_doc_names: tuple[str, ...] = ()


class ManualRetriever:
    def __init__(self, registry: ChunkRegistry) -> None:
        groups: dict[tuple[str, str], list[Mapping[str, Any]]] = defaultdict(list)
        by_doc_page: dict[tuple[tuple[str, str], int], list[Mapping[str, Any]]] = defaultdict(list)
        for chunk_id in sorted(registry.available_chunk_ids):
            record = registry.record_for_chunk(chunk_id)
            if record and record.get("document_id") and record.get("document_name"):
                key = (str(record["document_id"]), str(record["document_name"]))
                groups[key].append(record)
                if record.get("page_start") is not None:
                    by_doc_page[(key, int(record["page_start"]))].append(record)
        self._groups = dict(groups)
        self._by_doc_page = dict(by_doc_page)
        aliases_by_doc = derive_document_aliases([key[1] for key in groups])
        self._aliases = {
            key: set(aliases_by_doc.get(key[1].casefold(), ()))
            for key in groups
        }
        self._patterns = {
            alias: re.compile(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])", re.I)
            for alias in {item for names in self._aliases.values() for item in names}
        }
        self._indexes: dict[tuple[tuple[str, str], str], BM25Index] = {}
        self._registry = registry

    @property
    def document_names(self) -> tuple[str, ...]:
        """Return sorted document names indexed by this retriever."""
        return tuple(sorted(key[1] for key in self._groups))

    def _strip_aliases(self, text: str, keys: tuple[tuple[str, str], ...]) -> str:
        query = text
        aliases = sorted(
            {alias for key in keys for alias in self._aliases[key]},
            key=lambda item: (-len(item), item),
        )
        for alias in aliases:
            query = self._patterns[alias].sub(" ", query)
        query = _FILENAME.sub(" ", query)
        brand_tokens = sorted(
            {
                tok
                for key in keys
                for tok in _STEM_LATIN_TOKEN_RE.findall(PurePath(key[1]).stem)
                if tok.casefold() in _STEM_BRAND_PREFIXES
                or (
                    len(tok) >= 6
                    and tok[0].isupper()
                    and tok[-1].islower()
                    and any(c.islower() for c in tok)
                    and any(c.isupper() for c in tok[1:])
                )
            },
            key=lambda item: (-len(item), item),
        )
        for tok in brand_tokens:
            query = re.sub(
                rf"(?<![A-Za-z0-9]){re.escape(tok)}(?![A-Za-z0-9])",
                " ",
                query,
                flags=re.I,
            )
        return _search_text(_QUERY_FILLER.sub(" ", query).strip())

    def _applicable_clauses(
        self,
        question: str,
        key: tuple[str, str],
        excluded_keys: set[tuple[str, str]],
    ) -> list[str]:
        clauses = [clause.strip() for clause in _CLAUSE_SPLIT.split(question) if clause.strip()]
        selected_clauses: list[str] = []
        for clause in clauses:
            mentioned = {
                doc_key
                for doc_key, names in self._aliases.items()
                if any(
                    not alias.isdecimal() or _SCOPE_CUE.search(clause)
                    for alias in names
                    for _ in self._patterns[alias].finditer(clause)
                )
            }
            # 只点名被排除手册的子句（如“不要引用 2196 手册”）不参与检索。
            if mentioned and mentioned <= excluded_keys:
                continue
            clause_keys = mentioned - excluded_keys
            if key in clause_keys or not clause_keys or _MULTI_MANUAL_CUE.search(clause):
                selected_clauses.append(clause)
        return selected_clauses or [question]

    def _continuation_chunks(
        self,
        key: tuple[str, str],
        ranked_ids: list[str],
        combined_query: str,
    ) -> list[str]:
        """对实质命中的跨页续接条款（如步骤 5-7）补充下一页相邻块，作为候选交给证据门槛。"""
        query_tokens = match_terms(combined_query)
        top_substantive = [
            chunk_id
            for chunk_id in ranked_ids
            if (rec := self._registry.record_for_chunk(chunk_id))
            and structural_penalty(combined_query, str(rec.get("content") or "")) == 0
        ][:2]
        present = set(ranked_ids)
        added: list[str] = []
        for chunk_id in top_substantive:
            record = self._registry.record_for_chunk(chunk_id)
            if not record or record.get("page_start") is None:
                continue
            next_page = int(record["page_start"]) + 1
            for next_record in self._by_doc_page.get((key, next_page), ()):
                next_id = str(next_record.get("chunk_id") or "")
                if not next_id or next_id in present:
                    continue
                raw_text = str(next_record.get("content") or "")
                norm_content = _search_text(raw_text)
                shared = distinct_terms(query_tokens & match_terms(norm_content))
                if len(shared) >= _MIN_CONTINUATION_CONCEPTS and (
                    is_continuation_step(raw_text) or len(norm_content) >= 60
                ):
                    added.append(next_id)
                    present.add(next_id)
        return added

    def strip_scope_aliases(self, question: str) -> str:
        """Public helper to strip known manual aliases from a query string."""
        return self._strip_aliases(question, tuple(self._groups.keys()))

    def _resolve_scope(
        self, admit_question: str
    ) -> tuple[list[tuple[int, tuple[str, str]]], set[tuple[str, str]], tuple[str, ...]]:
        matches: list[tuple[int, tuple[str, str]]] = []
        excluded_keys: set[tuple[str, str]] = set()
        for key, names in self._aliases.items():
            starts = [
                hit.start()
                for alias in names
                for hit in self._patterns[alias].finditer(admit_question)
                if not alias.isdecimal() or _SCOPE_CUE.search(admit_question)
            ]
            if any(_excluded(admit_question, start) for start in starts):
                excluded_keys.add(key)
            elif starts:
                matches.append((min(starts), key))
        known_names = {key[1].casefold() for key in self._groups}
        unknown = tuple(
            dict.fromkeys(
                item.group()
                for item in _FILENAME.finditer(admit_question)
                if item.group().casefold() not in known_names
                and not _excluded(admit_question, item.start())
            )
        )
        return matches, excluded_keys, unknown

    def excluded_documents(self, question: str) -> tuple[frozenset[str], frozenset[str]]:
        """Return (excluded_doc_ids, excluded_doc_names) explicitly excluded by question."""
        _, excluded_keys, _ = self._resolve_scope(question)
        return (
            frozenset(key[0] for key in excluded_keys),
            frozenset(key[1] for key in excluded_keys),
        )

    @staticmethod
    def filter_excluded_payload(
        excluded_ids: frozenset[str] | set[str],
        excluded_names: frozenset[str] | set[str],
        evidence: dict[str, Any],
    ) -> dict[str, Any]:
        """Strip chunks and references belonging to explicitly excluded documents."""
        if (not excluded_ids and not excluded_names) or not isinstance(evidence, dict):
            return evidence
        data = evidence.get("data")
        if not isinstance(data, dict):
            return evidence

        def _is_excluded_row(row: Any) -> bool:
            if not isinstance(row, Mapping):
                return False
            doc_id = str(row.get("document_id") or "").strip()
            if doc_id and doc_id in excluded_ids:
                return True
            doc_name = str(row.get("document_name") or "").strip()
            if doc_name and doc_name in excluded_names:
                return True
            cits = collect_citations({"data": {"references": [], "chunks": [dict(row)]}})
            return any(c.source_file in excluded_names for c in cits)

        filtered_data = dict(data)
        if isinstance(data.get("chunks"), list):
            filtered_data["chunks"] = [row for row in data["chunks"] if not _is_excluded_row(row)]
        if isinstance(data.get("references"), list):
            filtered_data["references"] = [
                row for row in data["references"] if not _is_excluded_row(row)
            ]
        return {**evidence, "data": filtered_data}

    def filter_excluded_evidence(self, question: str, evidence: dict[str, Any]) -> dict[str, Any]:
        """Strip chunks and references excluded by the semantic question."""
        excluded_ids, excluded_names = self.excluded_documents(question)
        return self.filter_excluded_payload(excluded_ids, excluded_names, evidence)

    def search(
        self,
        question: str,
        evidence: dict[str, Any],
        *,
        rerank_scores: Mapping[str, float] | None = None,
        semantic_question: str | None = None,
    ) -> ManualSearch | None:
        admit_question = (semantic_question or question).strip() or question
        matches, excluded_keys, unknown = self._resolve_scope(admit_question)
        if not matches and not unknown and not excluded_keys:
            # 只有“两份/所有手册”而没有点名任何手册：沿用全局检索（golden set 显示其效果更好）。
            return None
        matches.sort()
        matched_keys = tuple(key for _, key in matches)
        excluded_ids = frozenset(key[0] for key in excluded_keys)
        excluded_names = frozenset(key[1] for key in excluded_keys)
        excluded_id_tuple = tuple(sorted(excluded_ids))
        excluded_name_tuple = tuple(sorted(excluded_names))
        multi_manual_requested = (
            bool(_MULTI_MANUAL_CUE.search(admit_question))
            and not bool(_SINGLE_SCOPE_ONLY_CUE.search(admit_question))
            and len(self._groups) >= 2
        )
        remaining: tuple[tuple[str, str], ...] = ()
        if multi_manual_requested:
            matched_set = set(matched_keys)
            remaining = tuple(
                sorted(
                    (key for key in self._groups if key not in excluded_keys and key not in matched_set),
                    key=lambda item: item[1].casefold(),
                )
            )
        # 仅在“要求综合多份手册、但只点名了其中一部分”时展开作用域（C009 类问题）。
        # 其余点名场景保持原有检索与选择逻辑不变，避免影响既有问题的表现。
        expanded = bool(remaining)
        requests = matched_keys + remaining
        if expanded and len(requests) + len(unknown) > _MAX_MANUALS:
            if not excluded_keys:
                return None
            filtered_evidence = self.filter_excluded_payload(
                excluded_ids, excluded_names, evidence
            )
            if rerank_scores:
                data_block = filtered_evidence.get("data")
                if isinstance(data_block, dict) and isinstance(data_block.get("chunks"), list):
                    scored_chunks = []
                    for row in data_block["chunks"]:
                        if isinstance(row, Mapping):
                            cid = str(row.get("child_chunk_id") or row.get("chunk_id") or "")
                            if cid in rerank_scores:
                                scored_chunks.append({**row, "rerank_score": rerank_scores[cid]})
                                continue
                        scored_chunks.append(row)
                    filtered_evidence = {
                        **filtered_evidence,
                        "data": {**data_block, "chunks": scored_chunks},
                    }
            allowed_names = tuple(key[1] for key in requests) + unknown
            filtered_chunks = tuple(
                row
                for row in (filtered_evidence.get("data", {}).get("chunks") or [])
                if isinstance(row, dict)
            )
            overflow_decision = select_evidence(
                admit_question,
                filtered_evidence,
                diversify=True,
            )
            return ManualSearch(
                allowed_names,
                overflow_decision,
                filtered_chunks,
                excluded_doc_ids=excluded_id_tuple,
                excluded_doc_names=excluded_name_tuple,
            )
        names = tuple(key[1] for key in requests) + unknown
        if not names or len(set(names)) != len(names) or len(names) > _MAX_MANUALS:
            return ManualSearch(
                names,
                EvidenceDecision(False, None, ()),
                (),
                excluded_doc_ids=excluded_id_tuple,
                excluded_doc_names=excluded_name_tuple,
            )

        dense_chunks = evidence.get("data", {}).get("chunks", [])
        selected: list[EvidenceCandidate] = []
        candidates: list[dict[str, Any]] = []
        overview_kinds: set[str] = set()
        scope_keys = (*requests, *excluded_keys)
        for key in requests:
            same_document = [
                row for row in dense_chunks
                if isinstance(row, dict) and row.get("document_id") == key[0]
            ]
            incoming_by_key: dict[tuple[str, int | None], str] = {}
            incoming_by_id: dict[str, str] = {}
            source_chunk_by_id: dict[str, str] = {}
            for row in same_document:
                cid = str(row.get("child_chunk_id") or row.get("chunk_id") or "").strip()
                if not cid:
                    continue
                content_val = str(row.get("content") or "")
                raw_page = row.get("page_start")
                page_val = int(raw_page) if raw_page is not None else None
                if content_val:
                    incoming_by_key[(cid, page_val)] = content_val
                    incoming_by_id.setdefault(cid, content_val)
                src_cid = str(row.get("source_chunk_id") or "").strip()
                if src_cid:
                    source_chunk_by_id[cid] = src_cid
            overview_kind = (
                None
                if expanded
                else self._overview_query_kind(semantic_question or question, scope_keys)
            )
            use_expanded = expanded or self._is_fine_grained_manual(key)
            if overview_kind is not None:
                overview_kinds.add(overview_kind)
                rows, decision = self._overview_manual_search(
                    key,
                    same_document,
                    incoming_by_id=incoming_by_id,
                    kind=overview_kind,
                )
            elif use_expanded:
                rows, decision = self._expanded_manual_search(
                    question,
                    key,
                    excluded_keys,
                    scope_keys,
                    same_document,
                    incoming_by_id=incoming_by_id,
                    rerank_scores=rerank_scores,
                    admit_question=admit_question,
                )
            else:
                rows, decision = self._legacy_manual_search(
                    question,
                    key,
                    scope_keys,
                    same_document,
                    incoming_by_id=incoming_by_id,
                    rerank_scores=rerank_scores,
                    admit_question=admit_question,
                )
            candidates.extend(rows)
            # Synonyms are used for ranking only. Every citation keeps the original or C3 aggregated text.
            for candidate in decision.selected:
                cid = candidate.citation.chunk_id
                source_cid = source_chunk_by_id.get(cid, cid)
                record = self._registry.record_for_chunk(source_cid)
                if record:
                    text = (
                        incoming_by_key.get((cid, candidate.citation.page_number))
                        or incoming_by_id.get(cid)
                        or str(record["content"])
                    )
                    selected.append(EvidenceCandidate(candidate.citation, text, candidate.rank))
        return ManualSearch(
            names,
            EvidenceDecision(bool(selected), names[0] if len(names) == 1 else None, tuple(selected)),
            tuple(candidates),
            overview_kind=next(iter(overview_kinds)) if len(overview_kinds) == 1 else None,
            excluded_doc_ids=excluded_id_tuple,
            excluded_doc_names=excluded_name_tuple,
        )

    def _overview_query_kind(
        self, question: str, scope_keys: tuple[tuple[str, str], ...]
    ) -> str | None:
        """识别点名具体产品且剥离产品标识与口语引导词后仅余概览/配置意图的问题。"""
        stripped = question
        aliases = sorted(
            {alias for key in scope_keys for alias in self._aliases[key]},
            key=lambda item: (-len(item), item),
        )
        for alias in aliases:
            stripped = self._patterns[alias].sub(" ", stripped)
        stripped = _FILENAME.sub(" ", stripped)
        stem_tokens = sorted(
            {
                tok
                for key in scope_keys
                for tok in _STEM_LATIN_TOKEN_RE.findall(PurePath(key[1]).stem)
            },
            key=lambda item: (-len(item), item),
        )
        for tok in stem_tokens:
            stripped = re.sub(rf"(?<![A-Za-z0-9]){re.escape(tok)}(?![A-Za-z0-9])", " ", stripped, flags=re.I)
        stripped = stripped.strip()
        if _OVERVIEW_FILLER.sub("", stripped) != "":
            return None
        if _SPEC_OVERVIEW_CUE.search(stripped):
            return "spec"
        if _OVERVIEW_CUE.search(stripped):
            return "overview"
        return None

    def _is_overview_query(self, question: str, scope_keys: tuple[tuple[str, str], ...]) -> bool:
        """识别点名具体产品且剥离产品名与口语引导词后无特定属性词的概览查询。"""
        return self._overview_query_kind(question, scope_keys) is not None

    def _overview_manual_search(
        self,
        key: tuple[str, str],
        same_document: list[dict[str, Any]],
        *,
        incoming_by_id: Mapping[str, str] | None = None,
        kind: str = "overview",
    ) -> tuple[list[dict[str, Any]], EvidenceDecision]:
        """对产品概览或宽泛配置提问，分别选取简介正文或核心规格表格行。"""
        if kind == "spec":
            spec_picked = self._pick_spec_overview_candidates(key, incoming_by_id=incoming_by_id)
            if spec_picked:
                picked_ids = [cid for cid, _page, _text in spec_picked]
                rows = self._rows(
                    key,
                    picked_ids,
                    {cid: float(len(spec_picked) - idx) for idx, cid in enumerate(picked_ids)},
                )
                selected = tuple(
                    EvidenceCandidate(Citation(key[1], page, cid), text, idx)
                    for idx, (cid, page, text) in enumerate(spec_picked)
                )
                return rows, EvidenceDecision(bool(selected), key[1], selected)

        seen_ids: set[str] = set()
        ordered_candidates: list[tuple[str, int, str]] = []

        def _append_candidate(cid: str, page: int, text: str) -> None:
            if not cid or cid in seen_ids:
                return
            cleaned = text.strip()
            if len(cleaned) < 25 or is_toc_chunk(cleaned) or is_heading_only_chunk(cleaned):
                return
            seen_ids.add(cid)
            ordered_candidates.append((cid, page, text))

        for row in same_document:
            cid = str(row.get("child_chunk_id") or row.get("chunk_id") or "").strip()
            rec = self._registry.record_for_chunk(str(row.get("source_chunk_id") or cid))
            raw_page = row.get("page_start") or (rec.get("page_start") if rec else None) or 1
            text = str(row.get("content") or (rec.get("content") if rec else "") or "")
            _append_candidate(cid, int(raw_page), text)

        fallback_records = sorted(
            self._groups.get(key, ()),
            key=lambda rec: (int(rec.get("page_start") or 999), str(rec.get("chunk_id") or "")),
        )
        for rec in fallback_records:
            cid = str(rec.get("chunk_id") or "").strip()
            text = (incoming_by_id or {}).get(cid) or str(rec.get("content") or "")
            _append_candidate(cid, int(rec.get("page_start") or 1), text)

        substantive = [c for c in ordered_candidates if not _OVERVIEW_BOILERPLATE.search(c[2])]
        boilerplate = [c for c in ordered_candidates if _OVERVIEW_BOILERPLATE.search(c[2])]
        picked = (substantive + boilerplate)[:_MAX_SELECTED_PER_MANUAL]
        picked_ids = [cid for cid, _page, _text in picked]
        rows = self._rows(
            key,
            picked_ids,
            {cid: float(len(picked) - idx) for idx, cid in enumerate(picked_ids)},
        )
        selected = tuple(
            EvidenceCandidate(Citation(key[1], page, cid), text, idx)
            for idx, (cid, page, text) in enumerate(picked)
        )
        return rows, EvidenceDecision(bool(selected), key[1], selected)

    @staticmethod
    def _catalog_doc_bucket(doc_name: str) -> str:
        folded = doc_name.casefold()
        if any(k in folded for k in ("液冷", "fusionpod", "dh120e", "ch121l", "fusionwatt", "电源")):
            return "liquid_rack_power"
        if any(k in folded for k in ("g5500", "g8600", "token factory", "fusionone ai")):
            return "ai_server"
        if any(k in folded for k in ("fusionone hci", "fusionone compute", "fusionone storage", "vsan")):
            return "hci_storage_virt"
        if any(k in folded for k in ("fusiondirector", "fusionos", "智能管理平台", "ibmc")):
            return "mgmt_os"
        if any(k in folded for k in ("1288h", "2288h", "2488h", "5288", "机架服务器")):
            return "general_server"
        return PurePath(doc_name).stem.split()[0].casefold()

    @staticmethod
    def _is_substantive_catalog_chunk(cleaned: str) -> bool:
        return (
            len(cleaned) >= 30
            and not is_toc_chunk(cleaned)
            and not is_heading_only_chunk(cleaned)
            and not is_figure_caption_chunk(cleaned)
            and not is_boilerplate_chunk(cleaned)
            and not bool(_OVERVIEW_BOILERPLATE.search(cleaned))
        )

    def _resolve_catalog_target_keys(self, target_products: Sequence[str]) -> set[tuple[str, str]]:
        """将小模型返回的文档名或产品名称精确映射到冻结快照中的真实文档键。"""
        matched: set[tuple[str, str]] = set()
        for raw in target_products:
            target = str(raw).strip().casefold()
            if not target:
                continue
            target_stem = target[:-4] if target.endswith(".pdf") else target
            exact = [
                key
                for key in self._groups
                if key[1].casefold() == target or PurePath(key[1]).stem.casefold() == target_stem
            ]
            if exact:
                matched.update(exact)
                continue
            for key in self._groups:
                doc_fold = key[1].casefold()
                aliases = self._aliases.get(key, set())
                if target in doc_fold or any(
                    len(alias) >= 3 and (alias == target or alias in target or target in alias)
                    for alias in aliases
                ):
                    matched.add(key)
        return matched

    def _pick_best_catalog_chunks(
        self,
        key: tuple[str, str],
        *,
        dense_by_id: Mapping[str, str],
        dense_ids: set[str],
        limit: int = 1,
        target_bonus: float = 0.0,
        query_terms: Sequence[str] = (),
    ) -> list[tuple[tuple[float, int, str], str, int, str]]:
        doc_name = key[1]
        aliases = self._aliases.get(key, set())
        is_report = bool(_CATALOG_REPORT_DOC.search(doc_name))
        scored: list[tuple[tuple[float, int, str], str, int, str]] = []
        for rec in sorted(
            self._groups.get(key, ()),
            key=lambda r: (int(r.get("page_start") or 999), str(r.get("chunk_id") or "")),
        ):
            cid = str(rec.get("chunk_id") or "").strip()
            if not cid:
                continue
            text = dense_by_id.get(cid) or str(rec.get("content") or "")
            cleaned = text.strip()
            if not self._is_substantive_catalog_chunk(cleaned):
                continue
            page = int(rec.get("page_start") or 999)
            folded = cleaned.casefold()
            score = target_bonus
            if query_terms:
                term_hits = sum(1 for term in query_terms if term in folded)
                score += min(9.0, 3.0 * term_hits)
            if page <= 3:
                score += 3.0
            elif page <= 6:
                score += 1.0
            if any(alias in folded for alias in aliases if len(alias) >= 3):
                score += 4.0
            if _CATALOG_INTRO_CUE.search(cleaned):
                score += 3.0
            if cid in dense_ids:
                score += 2.0
            if "|" in cleaned.splitlines()[0]:
                score -= 1.0
            if 60 <= len(cleaned) <= 600:
                score += 2.0
            if is_report:
                score -= 4.0
            scored.append(((-score, page, cid), cid, int(rec.get("page_start") or 1), text))
        scored.sort(key=lambda item: item[0])
        return scored[:limit]

    @staticmethod
    def _catalog_query_terms(question: str, retrieval_query: str | None) -> tuple[str, ...]:
        raw_parts = [
            part.strip().casefold()
            for part in re.split(r"[\s,，、；;？?!！。]+", f"{retrieval_query or ''} {question}")
            if len(part.strip()) >= 2
        ]
        matched = sorted(match_terms(f"{retrieval_query or ''} {question}"), key=lambda x: (-len(x), x))
        return tuple(dict.fromkeys([*raw_parts, *matched]))[:24]

    def search_catalog(
        self,
        question: str,
        *,
        query_intent: str | None,
        target_products: Sequence[str] = (),
        retrieval_query: str | None = None,
        evidence: Mapping[str, Any] | None = None,
    ) -> ManualSearch | None:
        """基于小模型 Query Rewrite 识别的盘点意图与候选文档清单执行跨文档正文召回。"""
        if len(self._groups) < 2 or query_intent not in ("catalog_overview", "catalog_topic"):
            return None

        dense_chunks = [
            row
            for row in ((evidence or {}).get("data", {}).get("chunks") or [])
            if isinstance(row, Mapping)
        ]
        dense_ids = {
            str(row.get("child_chunk_id") or row.get("chunk_id") or "").strip()
            for row in dense_chunks
        }
        dense_by_id = {
            str(row.get("child_chunk_id") or row.get("chunk_id") or "").strip(): str(row.get("content") or "")
            for row in dense_chunks
        }
        matched_target_keys = self._resolve_catalog_target_keys(target_products)
        query_terms = self._catalog_query_terms(question, retrieval_query)

        if query_intent == "catalog_overview":
            bucketed: dict[str, list[tuple[tuple[float, int, str], tuple[str, str], str, int, str]]] = defaultdict(list)
            for key in sorted(self._groups.keys(), key=lambda item: item[1].casefold()):
                picked = self._pick_best_catalog_chunks(
                    key,
                    dense_by_id=dense_by_id,
                    dense_ids=dense_ids,
                    limit=1,
                    target_bonus=5.0 if key in matched_target_keys else 0.0,
                )
                if picked:
                    sk, cid, page, text = picked[0]
                    bucketed[self._catalog_doc_bucket(key[1])].append((sk, key, cid, page, text))
            if not bucketed:
                return None
            for items in bucketed.values():
                items.sort(key=lambda item: item[0])
            bucket_order = sorted(bucketed.keys(), key=lambda b: (bucketed[b][0][0][0], b))
            picked_items: list[tuple[tuple[str, str], str, int, str]] = []
            depth = 0
            while len(picked_items) < _MAX_CATALOG_OVERVIEW_SELECTED:
                progressed = False
                for bucket in bucket_order:
                    items = bucketed[bucket]
                    if depth < len(items):
                        _sk, key, cid, page, text = items[depth]
                        picked_items.append((key, cid, page, text))
                        progressed = True
                        if len(picked_items) >= _MAX_CATALOG_OVERVIEW_SELECTED:
                            break
                if not progressed:
                    break
                depth += 1
        else:
            if not matched_target_keys:
                return None
            doc_chunks: list[tuple[tuple[float, str], tuple[str, str], list[tuple[tuple[float, int, str], str, int, str]]]] = []
            for key in sorted(matched_target_keys, key=lambda item: item[1].casefold()):
                picked = self._pick_best_catalog_chunks(
                    key,
                    dense_by_id=dense_by_id,
                    dense_ids=dense_ids,
                    limit=2,
                    query_terms=query_terms,
                )
                if picked:
                    doc_chunks.append(((picked[0][0][0], key[1].casefold()), key, picked))
            if not doc_chunks:
                return None
            doc_chunks.sort(key=lambda item: item[0])
            picked_items = []
            for depth in range(2):
                for _dsk, key, chunks in doc_chunks:
                    if depth < len(chunks):
                        _csk, cid, page, text = chunks[depth]
                        picked_items.append((key, cid, page, text))
                        if len(picked_items) >= _MAX_CATALOG_TOPIC_SELECTED:
                            break
                if len(picked_items) >= _MAX_CATALOG_TOPIC_SELECTED:
                    break

        if not picked_items:
            return None
        all_rows: list[dict[str, Any]] = []
        selected: list[EvidenceCandidate] = []
        for idx, (key, cid, page, text) in enumerate(picked_items):
            all_rows.extend(self._rows(key, [cid], {cid: float(len(picked_items) - idx)}))
            selected.append(EvidenceCandidate(Citation(key[1], page, cid), text, idx))
        names = tuple(dict.fromkeys(key[1] for key, _, _, _ in picked_items))
        return ManualSearch(
            names,
            EvidenceDecision(True, None, tuple(selected)),
            tuple(all_rows),
            overview_kind=query_intent,
        )

    def _pick_spec_overview_candidates(
        self,
        key: tuple[str, str],
        *,
        incoming_by_id: Mapping[str, str] | None = None,
    ) -> list[tuple[str, int, str]]:
        """从文档分组中按核心参数优先级提取规格块，供宽泛配置提问使用。"""
        scored: list[tuple[tuple[int, int, int, int], str, int, str]] = []
        seen_ids: set[str] = set()
        for order_idx, rec in enumerate(self._groups.get(key, ())):
            cid = str(rec.get("chunk_id") or "").strip()
            if not cid or cid in seen_ids:
                continue
            text = (incoming_by_id or {}).get(cid) or str(rec.get("content") or "")
            cleaned = text.strip()
            if (
                not cleaned
                or is_toc_chunk(cleaned)
                or is_heading_only_chunk(cleaned)
                or _OVERVIEW_BOILERPLATE.search(cleaned)
            ):
                continue
            first_line = cleaned.splitlines()[0].strip()
            has_pipe_row = " | " in first_line
            min_len = 10 if has_pipe_row else 25
            if len(cleaned) < min_len:
                continue
            section_title = str(rec.get("section_title") or "").replace(" ", "")
            section_path = " ".join(str(x) for x in (rec.get("section_path") or ())).replace(" ", "")
            is_spec_chunk = (
                rec.get("content_type") == "parameter_table"
                or bool(_SPEC_SECTION_CUE.search(section_title))
                or bool(_SPEC_SECTION_CUE.search(section_path))
                or has_pipe_row
            )
            if not is_spec_chunk:
                continue
            seen_ids.add(cid)
            header_key = (
                first_line.split("|", 1)[0].strip().casefold()
                if "|" in first_line
                else first_line[:24].casefold()
            )
            key_priority = len(_SPEC_PRIORITY_KEYS)
            for p_idx, token in enumerate(_SPEC_PRIORITY_KEYS):
                if token in header_key:
                    key_priority = p_idx
                    break
            page = int(rec.get("page_start") or 999)
            sort_key = (
                0 if key_priority < len(_SPEC_PRIORITY_KEYS) else 1,
                key_priority,
                page,
                order_idx,
            )
            scored.append((sort_key, cid, int(rec.get("page_start") or 1), text))
        scored.sort(key=lambda item: item[0])
        if scored:
            anchor_cid = scored[0][1]
            parent = self._registry.parent_record_for_chunk(anchor_cid)
            if parent is not None:
                p_text = str(parent.get("content") or "").strip()
                p_sec = (
                    str(parent.get("section_title") or "")
                    + " "
                    + " ".join(str(x) for x in (parent.get("section_path") or ()))
                ).replace(" ", "")
                if bool(_SPEC_SECTION_CUE.search(p_sec)) and not _OVERVIEW_BOILERPLATE.search(p_text):
                    parent_id = str(parent.get("parent_chunk_id") or "").strip()
                    selected_rows: list[tuple[str, int, str]] = []
                    seen_selected: set[str] = set()
                    for rec in self._registry.child_records_for_parent(parent_id):
                        cid = str(rec.get("chunk_id") or "").strip()
                        if not cid or cid in seen_selected:
                            continue
                        text = (incoming_by_id or {}).get(cid) or str(rec.get("content") or "")
                        cleaned = text.strip()
                        if (
                            not cleaned
                            or is_toc_chunk(cleaned)
                            or is_heading_only_chunk(cleaned)
                            or _OVERVIEW_BOILERPLATE.search(cleaned)
                        ):
                            continue
                        seen_selected.add(cid)
                        selected_rows.append((cid, int(rec.get("page_start") or 1), text))
                    for _sk, cid, page, text in scored:
                        if cid in seen_selected:
                            continue
                        seen_selected.add(cid)
                        selected_rows.append((cid, page, text))
                        if len(selected_rows) >= _MAX_SPEC_OVERVIEW_SELECTED:
                            break
                    if selected_rows:
                        return selected_rows[:_MAX_SPEC_OVERVIEW_SELECTED]
        return [(cid, page, text) for _sk, cid, page, text in scored[:_MAX_SPEC_OVERVIEW_SELECTED]]

    def _is_fine_grained_manual(self, key: tuple[str, str]) -> bool:
        """识别 MinerU structured-rows 细粒度分块文档，避免点名查询受窄名额限制。"""
        records = self._groups.get(key, ())
        if len(records) < 15:
            return False
        avg_len = sum(len(str(rec.get("content") or "")) for rec in records) / len(records)
        return avg_len < 320

    def _index(self, key: tuple[str, str], mode: str) -> BM25Index:
        normalize = _search_text if mode == "expanded" else _legacy_search_text
        index = self._indexes.get((key, mode))
        if index is None:
            index = BM25Index.from_records(
                {**row, "content": normalize(str(row.get("content") or ""))}
                for row in self._groups[key]
            )
            self._indexes[(key, mode)] = index
        return index

    def _rows(
        self, key: tuple[str, str], chunk_ids: list[str], scores: Mapping[str, float]
    ) -> list[dict[str, Any]]:
        document_id, document_name = key
        rows = []
        for chunk_id in chunk_ids:
            record = self._registry.record_for_chunk(chunk_id)
            if not record:
                continue
            citation = Citation(document_name, int(record["page_start"]), chunk_id)
            rows.append({
                "child_chunk_id": chunk_id,
                "document_id": document_id,
                "file_path": encode_source_ref(citation),
                "content": record["content"],
                "section_path": record.get("section_path", ()),
                "retrieval_source": "manual_bm25",
                "score": scores.get(chunk_id, 0.0),
            })
        return rows

    def _legacy_manual_search(
        self,
        question: str,
        key: tuple[str, str],
        scope_keys: tuple[tuple[str, str], ...],
        same_document: list[dict[str, Any]],
        *,
        incoming_by_id: Mapping[str, str] | None = None,
        rerank_scores: Mapping[str, float] | None = None,
        admit_question: str | None = None,
    ) -> tuple[list[dict[str, Any]], EvidenceDecision]:
        """原有逻辑：整句单查询 BM25 召回，严格依据独立问题（admit_question）做证据准入。"""
        aliases = sorted(
            {alias for scope_key in scope_keys for alias in self._aliases[scope_key]},
            key=lambda item: (-len(item), item),
        )

        def _clean_legacy_q(raw_q: str) -> str:
            q = raw_q
            for alias in aliases:
                q = self._patterns[alias].sub(" ", q)
            q = _FILENAME.sub(" ", q)
            return _legacy_search_text(_LEGACY_QUERY_FILLER.sub(" ", q).strip())

        retrieval_q = _clean_legacy_q(question)
        admit_q = _clean_legacy_q(admit_question or question)
        hits = self._index(key, "legacy").search(retrieval_q, limit=_LEGACY_HITS_PER_MANUAL)
        rows = self._rows(key, [hit.child_chunk_id for hit in hits], {hit.child_chunk_id: hit.score for hit in hits})
        if incoming_by_id:
            for row in rows:
                cid = str(row.get("child_chunk_id") or "")
                if cid in incoming_by_id:
                    row["content"] = incoming_by_id[cid]
        payload_chunks = []
        for row in rows + same_document:
            cid = str(row.get("child_chunk_id") or row.get("chunk_id") or "")
            item = {**row, "content": _legacy_search_text(str(row.get("content") or ""))}
            if rerank_scores and cid in rerank_scores:
                item["rerank_score"] = rerank_scores[cid]
            payload_chunks.append(item)
        decision = select_evidence(
            admit_q,
            {"data": {"chunks": payload_chunks}},
            limit=_SELECTED_PER_MANUAL,
        )
        return rows, decision

    def _expanded_manual_search(
        self,
        question: str,
        key: tuple[str, str],
        excluded_keys: set[tuple[str, str]],
        scope_keys: tuple[tuple[str, str], ...],
        same_document: list[dict[str, Any]],
        *,
        incoming_by_id: Mapping[str, str] | None = None,
        rerank_scores: Mapping[str, float] | None = None,
        admit_question: str | None = None,
    ) -> tuple[list[dict[str, Any]], EvidenceDecision]:
        """作用域展开场景：按子句路由 + 多子主题 BM25 融合 + 严格依据独立问题准入。"""
        app_clauses = self._applicable_clauses(question, key, excluded_keys)
        cleaned_clauses = [
            cleaned for cleaned in (self._strip_aliases(clause, scope_keys) for clause in app_clauses) if cleaned
        ]
        if not cleaned_clauses:
            fallback_q = self._strip_aliases(question, scope_keys)
            cleaned_clauses = [fallback_q] if fallback_q else [question.strip()]
        admit_raw = admit_question or question
        admit_clauses = self._applicable_clauses(admit_raw, key, excluded_keys)
        cleaned_admit_clauses = [
            cleaned for cleaned in (self._strip_aliases(clause, scope_keys) for clause in admit_clauses) if cleaned
        ]
        if not cleaned_admit_clauses:
            fallback_admit = self._strip_aliases(admit_raw, scope_keys)
            cleaned_admit_clauses = [fallback_admit] if fallback_admit else [admit_raw.strip()]
        admit_combined_q = " ".join(cleaned_admit_clauses)
        subqueries = _build_subqueries(cleaned_clauses)
        index = self._index(key, "expanded")
        fused_scores: dict[str, float] = defaultdict(float)
        for sq_index, subquery in enumerate(subqueries):
            weight = 1.4 if sq_index == 0 else 1.0
            for hit in index.search(subquery, limit=_HITS_PER_MANUAL):
                rec = self._registry.record_for_chunk(hit.child_chunk_id)
                if not rec:
                    continue
                penalty = structural_penalty(admit_combined_q, str(rec.get("content") or ""))
                penalty_factor = 1.0 if penalty == 0 else (0.35 if penalty == 1 else 0.15)
                fused_scores[hit.child_chunk_id] += weight * penalty_factor / (8.0 + hit.rank)
        ranked_ids = [
            chunk_id
            for chunk_id, _score in sorted(fused_scores.items(), key=lambda item: (-item[1], item[0]))
        ][:_HITS_PER_MANUAL]
        rows = self._rows(key, ranked_ids + self._continuation_chunks(key, ranked_ids, admit_combined_q), fused_scores)
        if incoming_by_id:
            for row in rows:
                cid = str(row.get("child_chunk_id") or "")
                if cid in incoming_by_id:
                    row["content"] = incoming_by_id[cid]
        per_manual_limit = (
            _MAX_SELECTED_PER_MANUAL
            if (len(subqueries) >= 2 or self._is_fine_grained_manual(key))
            else _SELECTED_PER_MANUAL
        )
        payload_chunks = []
        for row in rows + same_document:
            cid = str(row.get("child_chunk_id") or row.get("chunk_id") or "")
            item = {**row, "content": _search_text(str(row.get("content") or ""))}
            if rerank_scores and cid in rerank_scores:
                item["rerank_score"] = rerank_scores[cid]
            payload_chunks.append(item)
        decision = select_evidence(
            admit_combined_q,
            {"data": {"chunks": payload_chunks}},
            limit=per_manual_limit,
            diversify=True,
        )
        return rows, decision
