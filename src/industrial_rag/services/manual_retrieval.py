"""按手册分册的有界词法检索。

- 问题点名了手册（文件名或品牌别名）时：沿用原有逻辑，整句 BM25 检索、每册按匹配度取前 2 条。
- 问题要求综合多份手册、但只点名了其中一部分时（如“综合两份手册……DESMI 手册……”）：
  展开到其余手册，并按子句路由、多子主题 BM25 融合、跨页续接与边际收益筛选证据。
- 只说“两份/所有手册”而未点名任何手册时：不介入，交给全局检索。
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import PurePath
from typing import Any

from industrial_rag.citation_formatter import Citation, encode_source_ref
from industrial_rag.evidence_policy import (
    DOCUMENT_ALIASES,
    EvidenceCandidate,
    EvidenceDecision,
    distinct_terms,
    is_continuation_step,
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
_EXCLUDED = re.compile(r"(?:(?:不要|不必|无需|不)(?:引用|检索|查询|参考|依据|纳入|使用|查)|不用|排除|忽略)(?:另一本|另一个|另一份)?\s*[^，,。；;]{0,18}$")
_FILENAME = re.compile(r"(?<![a-z0-9_.-])[a-z0-9][a-z0-9_.-]*\.pdf(?![a-z0-9])", re.I)


def _search_text(text: str) -> str:
    compact = normalize_line_wraps(text)
    return compact.replace("对正", "对中").replace("误差", "偏差")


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


@dataclass(frozen=True, slots=True)
class ManualSearch:
    names: tuple[str, ...]
    decision: EvidenceDecision
    candidates: tuple[dict[str, Any], ...]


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
        self._aliases = {}
        for key in groups:
            name = key[1]
            self._aliases[key] = {name.casefold(), PurePath(name).stem.casefold(), *DOCUMENT_ALIASES.get(name, ())}
        self._patterns = {
            alias: re.compile(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])", re.I)
            for alias in {item for names in self._aliases.values() for item in names}
        }
        self._indexes: dict[tuple[tuple[str, str], str], BM25Index] = {}
        self._registry = registry

    def _strip_aliases(self, text: str, keys: tuple[tuple[str, str], ...]) -> str:
        query = text
        aliases = sorted(
            {alias for key in keys for alias in self._aliases[key]},
            key=lambda item: (-len(item), item),
        )
        for alias in aliases:
            query = self._patterns[alias].sub(" ", query)
        query = _FILENAME.sub(" ", query)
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

    def search(self, question: str, evidence: dict[str, Any]) -> ManualSearch | None:
        matches: list[tuple[int, tuple[str, str]]] = []
        excluded_keys: set[tuple[str, str]] = set()
        for key, names in self._aliases.items():
            starts = [
                hit.start() for alias in names for hit in self._patterns[alias].finditer(question)
                if not alias.isdecimal() or _SCOPE_CUE.search(question)
            ]
            if any(_excluded(question, start) for start in starts):
                excluded_keys.add(key)
            elif starts:
                matches.append((min(starts), key))
        known_names = {key[1].casefold() for key in self._groups}
        unknown = tuple(dict.fromkeys(
            item.group() for item in _FILENAME.finditer(question)
            if item.group().casefold() not in known_names and not _excluded(question, item.start())
        ))
        if not matches and not unknown and not excluded_keys:
            # 只有“两份/所有手册”而没有点名任何手册：沿用全局检索（golden set 显示其效果更好）。
            return None
        matches.sort()
        matched_keys = tuple(key for _, key in matches)
        multi_manual_requested = (
            bool(_MULTI_MANUAL_CUE.search(question))
            and not bool(_SINGLE_SCOPE_ONLY_CUE.search(question))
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
            return None
        names = tuple(key[1] for key in requests) + unknown
        if len(set(names)) != len(names) or len(names) > _MAX_MANUALS:
            return ManualSearch(names, EvidenceDecision(False, None, ()), ())

        dense_chunks = evidence.get("data", {}).get("chunks", [])
        selected: list[EvidenceCandidate] = []
        candidates: list[dict[str, Any]] = []
        scope_keys = (*requests, *excluded_keys)
        for key in requests:
            same_document = [
                row for row in dense_chunks
                if isinstance(row, dict) and row.get("document_id") == key[0]
            ]
            if expanded:
                rows, decision = self._expanded_manual_search(
                    question, key, excluded_keys, scope_keys, same_document
                )
            else:
                rows, decision = self._legacy_manual_search(question, key, scope_keys, same_document)
            candidates.extend(rows)
            # Synonyms are used for ranking only. Every citation keeps the original text.
            for candidate in decision.selected:
                record = self._registry.record_for_chunk(candidate.citation.chunk_id)
                if record:
                    selected.append(EvidenceCandidate(candidate.citation, str(record["content"]), candidate.rank))
        return ManualSearch(
            names,
            EvidenceDecision(bool(selected), names[0] if len(names) == 1 else None, tuple(selected)),
            tuple(candidates),
        )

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
    ) -> tuple[list[dict[str, Any]], EvidenceDecision]:
        """原有逻辑：整句单查询 BM25，每册按匹配度取前 2 条（不做多样化）。"""
        query = question
        aliases = sorted(
            {alias for scope_key in scope_keys for alias in self._aliases[scope_key]},
            key=lambda item: (-len(item), item),
        )
        for alias in aliases:
            query = self._patterns[alias].sub(" ", query)
        query = _FILENAME.sub(" ", query)
        query = _legacy_search_text(_LEGACY_QUERY_FILLER.sub(" ", query).strip())
        hits = self._index(key, "legacy").search(query, limit=_LEGACY_HITS_PER_MANUAL)
        rows = self._rows(key, [hit.child_chunk_id for hit in hits], {hit.child_chunk_id: hit.score for hit in hits})
        decision = select_evidence(
            query,
            {"data": {"chunks": [
                {**row, "content": _legacy_search_text(str(row.get("content") or ""))}
                for row in rows + same_document
            ]}},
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
    ) -> tuple[list[dict[str, Any]], EvidenceDecision]:
        """作用域展开场景：按子句路由 + 多子主题 BM25 融合 + 跨页续接 + 边际收益筛选。"""
        app_clauses = self._applicable_clauses(question, key, excluded_keys)
        cleaned_clauses = [
            cleaned for cleaned in (self._strip_aliases(clause, scope_keys) for clause in app_clauses) if cleaned
        ]
        if not cleaned_clauses:
            fallback_q = self._strip_aliases(question, scope_keys)
            cleaned_clauses = [fallback_q] if fallback_q else [question.strip()]
        combined_q = " ".join(cleaned_clauses)
        subqueries = _build_subqueries(cleaned_clauses)
        index = self._index(key, "expanded")
        fused_scores: dict[str, float] = defaultdict(float)
        for sq_index, subquery in enumerate(subqueries):
            weight = 1.4 if sq_index == 0 else 1.0
            for hit in index.search(subquery, limit=_HITS_PER_MANUAL):
                rec = self._registry.record_for_chunk(hit.child_chunk_id)
                if not rec:
                    continue
                penalty = structural_penalty(combined_q, str(rec.get("content") or ""))
                penalty_factor = 1.0 if penalty == 0 else (0.35 if penalty == 1 else 0.15)
                fused_scores[hit.child_chunk_id] += weight * penalty_factor / (8.0 + hit.rank)
        ranked_ids = [
            chunk_id
            for chunk_id, _score in sorted(fused_scores.items(), key=lambda item: (-item[1], item[0]))
        ][:_HITS_PER_MANUAL]
        rows = self._rows(key, ranked_ids + self._continuation_chunks(key, ranked_ids, combined_q), fused_scores)
        per_manual_limit = _MAX_SELECTED_PER_MANUAL if len(subqueries) >= 3 else _SELECTED_PER_MANUAL
        decision = select_evidence(
            combined_q,
            {"data": {"chunks": [
                {**row, "content": _search_text(str(row.get("content") or ""))}
                for row in rows + same_document
            ]}},
            limit=per_manual_limit,
            diversify=True,
        )
        return rows, decision
