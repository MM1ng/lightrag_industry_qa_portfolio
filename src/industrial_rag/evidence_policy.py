"""Deterministic trust policy for structured LightRAG evidence."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from industrial_rag.citation_formatter import Citation, collect_citations

DOCUMENT_ALIASES = {
    "2196-ANSI-Manual-Chinese.pdf": frozenset({"2196", "summit", "2196-ansi-manual-chinese.pdf"}),
    "t1739cn.pdf": frozenset({"desmi", "t1739", "t1739cn.pdf"}),
}

_TOKEN_PATTERN = re.compile(r"[a-z0-9]+(?:[-_/.][a-z0-9]+)*|[\u3400-\u9fff]+")
_CJK_TOKEN_PATTERN = re.compile(r"[\u3400-\u9fff]+")
# Structural particles only.  Content-forming characters (对/中/能/可/应/要) are
# deliberately excluded so domain nouns such as 对中, 性能, 可靠, 应用, 要求
# survive segmentation; splitting inside them would erase the very terms the
# evidence gate needs to match.
_CJK_BOUNDARY_PATTERN = re.compile(
    "[的是了吗呢吧啊着地和与及或并在干从向把被将当其也都还而又再很更最已未这那所]+"
)
# Chapter index words are filler in ordinary prose but are exactly the terms an
# operator searches with ("安装步骤", "拆卸注意").  Treating them as generic
# filler made installation/disassembly questions unmatchable, so they stay
# matchable while the remaining instructional fillers remain filtered.
_CJK_INDEX_TERMS = frozenset({"安装", "拆卸", "检修", "启动", "停机", "型号", "规格"})
# Answer-shape words describe how an answer should look, not what it is about.
# Left inside a CJK run they produce junk terms such as 装步 / 安装步, which
# then never match manual prose and starve the generator of evidence.
_CJK_SCAFFOLD_PATTERN = re.compile(
    r"(?:有哪些|有什么|注意事项|注意什么|怎么办|哪些|哪个|排查|步骤|注意|事项|什么|方法|要求|说明|情况|过程|流程|时候|原因)+"
)
# Nouns naming the corpus itself rather than the question's subject.
_CJK_TOPIC_WORDS = frozenset({"泵", "水泵", "泵组", "设备", "机组", "系统", "手册"})
_SOURCE_HEADER_PATTERN = re.compile(r"\[\[INDUSTRIAL_RAG_SOURCE\b[^\]]*\]\]")
_PROVENANCE_LINE_PATTERN = re.compile(r"(?m)^\[来源：[^\r\n]*\][ \t]*\r?\n?")
_CJK_LINE_WRAP_PATTERN = re.compile(
    r"(?<=[\u3400-\u9fff])[ \t]*\r?\n[ \t]*(?=[\u3400-\u9fff])"
)
_TOC_LINE_PATTERN = re.compile(r"^.{1,45}\s+\d{1,3}$")
_INLINE_TOC_PAIR_PATTERN = re.compile(
    r"[\u3400-\u9fffA-Za-z][^\d\n]{0,18}\s+\d{1,3}(?=\s|$)"
)
_PARTS_LIST_PATTERN = re.compile(
    r"零件号\s+数量\s+描述|组合备件清单|位置编号\s+说明"
)
_PARTS_QUERY_PATTERN = re.compile(r"零件|备件|清单|编号|部件号|件号|型号|规格")
_CONTINUATION_STEP_PATTERN = re.compile(r"(?:^|\n)\s*[2-9]\.\s")
_MAX_SELECTED = 3
_CJK_NGRAM_LENGTHS = (2, 3, 4)
_GENERIC_CJK_PHRASE_PATTERN = re.compile(
    # Longest alternative first: with 怎么 before 怎么办 the regex consumed only
    # 怎么 and left a stray 办 behind, which then became its own token.
    r"(?:具体操作步骤|设备维护周期|具体操作|操作步骤|请说明|如何进行|怎么办|请问|如何|怎么|进行)+"
)
_CONDITION_NORMALIZATIONS = {
    "过高": "高",
    "高": "高",
    "过低": "低",
    "低": "低",
}
_CONDITION_PATTERN = re.compile(
    "|".join(re.escape(term) for term in sorted(_CONDITION_NORMALIZATIONS, key=len, reverse=True))
)
_CONDITION_ACTION_PATTERN = re.compile(r"降低|提高")
_RESPONSE_CUE_PATTERN = re.compile(
    r"怎么办|怎么|如何|排查|诊断|处理|原因|检查|停机|更换|维修|维护|应|需要|建议|立即"
)
_CONDITION_CONTEXT_PATTERN = re.compile(
    r"发生|发现|出现|存在|异常|故障|损坏|失效|导致|造成|超过|低于|过高|过低|后|时"
)
_ACTIONABLE_EVIDENCE_PATTERN = re.compile(
    r"检查|测量|监测|确保|验证|清洗|更换|调整|修复|关闭|停机|观察|提供"
)
_NON_SUBSTANTIVE_CJK_BIGRAMS = frozenset(
    {
        "检查",
        "更换",
        "操作",
        "步骤",
        "维护",
        "保养",
        "安装",
        "运行",
        "停机",
        "处理",
        "确定",
        "使用",
        "进行",
        "需要",
        "应该",
        "说明",
        "要求",
        "方法",
        "怎么",
        "如何",
        "请问",
        "办法",
        "什么",
        "哪些",
        "设备",
        "系统",
        "情况",
        "问题",
        "原因",
        "解决",
        "防止",
        "发现",
        "立即",
        "通过",
        "手册",
        "册中",
        "型号",
        "品牌",
        "必须",
        "购买",
        "指定",
        "哪个",
        "两份",
        "设置",
        "配置",
    }
)
# Chapter index terms stay matchable; see _CJK_INDEX_TERMS.
_GENERIC_CJK_BIGRAMS = frozenset(_NON_SUBSTANTIVE_CJK_BIGRAMS - _CJK_INDEX_TERMS)
_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "how",
        "is",
        "or",
        "please",
        "the",
        "what",
        "which",
        "了",
        "什么",
        "哪些",
        "哪个",
        "吗",
        "呢",
        "如何",
        "是否",
        "的",
        "为什么",
        "怎么",
        "请问",
    }
)


@dataclass(frozen=True, slots=True)
class EvidenceCandidate:
    citation: Citation
    text: str
    rank: int


@dataclass(frozen=True, slots=True)
class EvidenceDecision:
    allowed: bool
    routed_document: str | None
    selected: tuple[EvidenceCandidate, ...]


def is_toc_chunk(text: str) -> bool:
    """识别目录或页码索引块，用于在证据排序中柔和降权。"""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if (
        len(lines) >= 3
        and (sum(1 for line in lines if _TOC_LINE_PATTERN.match(line)) / len(lines)) >= 0.6
    ):
        return True
    if len(lines) <= 3 and len(text) <= 120 and len(_INLINE_TOC_PAIR_PATTERN.findall(text)) >= 3:
        return True
    return False


def structural_penalty(question: str, text: str) -> int:
    """对目录页与非零件问句中的零件清单赋予排序惩罚分。"""
    if is_toc_chunk(text):
        return 2
    if _PARTS_LIST_PATTERN.search(text) and not _PARTS_QUERY_PATTERN.search(question):
        return 1
    return 0


def normalize_line_wraps(text: str) -> str:
    """合并 PDF 抽取产生的中文单行断行（如“冲\\n洗管”），仅用于检索打分。"""
    return _CJK_LINE_WRAP_PATTERN.sub("", text)


def is_continuation_step(text: str) -> bool:
    """判断文本是否以第 2 步及之后的编号步骤续接上一页。"""
    return bool(_CONTINUATION_STEP_PATTERN.search(text))


def match_terms(text: str) -> frozenset[str]:
    """证据门槛使用的匹配词集合（公开封装，供其他模块复用）。"""
    return _tokens(text)


def distinct_terms(terms: set[str] | frozenset[str]) -> set[str]:
    """去除已被更长词包含的嵌套子串，防止单个复合词被 n-gram 重复计数。"""
    kept: list[str] = []
    for term in sorted(terms, key=lambda item: (-len(item), item)):
        if any(term in longer for longer in kept):
            continue
        kept.append(term)
    return set(kept)


# 前 2 个名额沿用原有宽松规则（与改造前每册 2 条的容量一致）；
# 第 3 个及之后的名额必须有足够边际收益，否则宁可少选，不凑满名额。
_LENIENT_SLOTS = 2
_MIN_NEW_CONCEPTS = 2
_MIN_SCORE_RATIO_FOR_SINGLE_CONCEPT = 0.5
# 严格名额中，同页候选需要更强的新增信息。
_MIN_NEW_CONCEPTS_SAME_PAGE = 3
# 跨页续接块至少与问题共享的独立概念数。
_MIN_CONTINUATION_CONCEPTS = 2

_PoolItem = tuple[int, int, frozenset[str], frozenset[str], EvidenceCandidate]


def _page_key(candidate: EvidenceCandidate) -> tuple[str, int]:
    return (candidate.citation.source_file, candidate.citation.page_number)


def _is_page_continuation(item: _PoolItem, anchor_pages: set[tuple[str, int]]) -> bool:
    """上一页是“锚点”证据（非续接选入）且本块以后续编号步骤开头，视为同一条款跨页。

    只认锚点页的下一页，避免 p.38 → p.39 → p.40 这样沿表格逐页链式扩张。
    """
    _penalty, _score, shared, _all_tokens, candidate = item
    previous_page = (candidate.citation.source_file, candidate.citation.page_number - 1)
    return (
        previous_page in anchor_pages
        and is_continuation_step(candidate.text)
        and len(distinct_terms(shared)) >= _MIN_CONTINUATION_CONCEPTS
    )


def _marginal_key(
    item: _PoolItem,
    covered_query_tokens: set[str],
    covered_pages: set[tuple[str, int]],
    anchor_pages: set[tuple[str, int]],
) -> tuple[int, int, int, int, int, int, int]:
    penalty, score, shared, _all_tokens, candidate = item
    new_concepts = len(distinct_terms(shared - covered_query_tokens))
    return (
        penalty,
        0 if new_concepts > 0 else 1,
        -new_concepts,
        0 if _is_page_continuation(item, anchor_pages) else 1,
        1 if _page_key(candidate) in covered_pages else 0,
        -score,
        candidate.rank,
    )


def _worth_adding(
    item: _PoolItem,
    *,
    strict: bool,
    top_score: int,
    covered_query_tokens: set[str],
    covered_all_tokens: set[str],
    covered_pages: set[tuple[str, int]],
    anchor_pages: set[tuple[str, int]],
) -> bool:
    _penalty, score, shared, all_tokens, candidate = item
    if not (all_tokens - covered_all_tokens):
        return False
    if _is_page_continuation(item, anchor_pages):
        return True
    new_concepts = len(distinct_terms(shared - covered_query_tokens))
    if _page_key(candidate) in covered_pages:
        return new_concepts >= (_MIN_NEW_CONCEPTS_SAME_PAGE if strict else 1)
    if not strict:
        return True
    if new_concepts >= _MIN_NEW_CONCEPTS:
        return True
    return new_concepts >= 1 and score >= top_score * _MIN_SCORE_RATIO_FOR_SINGLE_CONCEPT


def _select_diversified(
    question_tokens: frozenset[str],
    ranked_admitted: list[tuple[int, int, EvidenceCandidate]],
    *,
    cap: int,
) -> tuple[EvidenceCandidate, ...]:
    """按边际查询概念覆盖贪心筛选证据；超出基础容量的名额需达到收益门槛。"""
    if cap <= 0 or not ranked_admitted:
        return ()
    pool: list[_PoolItem] = [
        (
            penalty,
            score,
            _shared_content_terms(question_tokens, candidate.text),
            _tokens(candidate.text),
            candidate,
        )
        for penalty, score, candidate in ranked_admitted
    ]
    first = pool.pop(0)
    top_score = first[1]
    chosen = [first[4]]
    covered_query_tokens: set[str] = set(first[2])
    covered_all_tokens: set[str] = set(first[3])
    covered_pages = {_page_key(first[4])}
    anchor_pages = {_page_key(first[4])}

    while pool and len(chosen) < cap:
        pool.sort(
            key=lambda item: _marginal_key(item, covered_query_tokens, covered_pages, anchor_pages)
        )
        strict = len(chosen) >= _LENIENT_SLOTS
        picked_index = next(
            (
                index
                for index, item in enumerate(pool)
                if _worth_adding(
                    item,
                    strict=strict,
                    top_score=top_score,
                    covered_query_tokens=covered_query_tokens,
                    covered_all_tokens=covered_all_tokens,
                    covered_pages=covered_pages,
                    anchor_pages=anchor_pages,
                )
            ),
            None,
        )
        if picked_index is None:
            break
        picked = pool.pop(picked_index)
        if not _is_page_continuation(picked, anchor_pages):
            anchor_pages.add(_page_key(picked[4]))
        chosen.append(picked[4])
        covered_query_tokens.update(picked[2])
        covered_all_tokens.update(picked[3])
        covered_pages.add(_page_key(picked[4]))

    return tuple(chosen)


def select_evidence(question: str, payload: object, *, limit: int = 3, diversify: bool = False) -> EvidenceDecision:
    """Return traceable candidates that meet deterministic routing and overlap gates."""
    question_tokens = _tokens(question)
    question_conditions = _conditions(question)
    matched_documents = _matched_documents(question_tokens)
    routed_document = next(iter(matched_documents)) if len(matched_documents) == 1 else None
    candidates = _extract_candidates(payload)
    if matched_documents:
        candidates = [
            candidate
            for candidate in candidates
            if candidate.citation.source_file in matched_documents
        ]
    if _RESPONSE_CUE_PATTERN.search(question):
        actionable = [
            candidate
            for candidate in candidates
            if _ACTIONABLE_EVIDENCE_PATTERN.search(candidate.text)
        ]
        if actionable:
            candidates = actionable
    scored = [
        (
            _overlap(question, question_tokens, question_conditions, candidate.text),
            candidate,
        )
        for candidate in candidates
    ]
    # _overlap already encodes the substantive two-character condition rule
    # (score 2 for a concrete fault term inside a troubleshooting context), so a
    # score of 2 or more admits without a second subject check.
    admitted = [
        (
            _admits(question, _shared_content_terms(question_tokens, candidate.text))
            if _conditions_agree(question_conditions, candidate.text)
            else False
        )
        or score >= 2
        for score, candidate in scored
    ]
    admitted_pairs = [
        (score, candidate)
        for (score, candidate), ok in zip(scored, admitted, strict=True)
        if ok
    ]
    cap = min(max(limit, 0), _MAX_SELECTED)
    if not diversify:
        # 默认路径保持原有排序（匹配度优先、原始检索名次次之），不引入结构降权。
        ranked = sorted(admitted_pairs, key=lambda item: (-item[0], item[1].rank))
        selected = tuple(candidate for _score, candidate in ranked)[:cap]
    else:
        ranked_admitted = sorted(
            (
                (structural_penalty(question, candidate.text), score, candidate)
                for score, candidate in admitted_pairs
            ),
            key=lambda item: (item[0], -item[1], item[2].rank),
        )
        selected = _select_diversified(question_tokens, ranked_admitted, cap=cap)
    if not selected:
        return EvidenceDecision(False, None, ())
    return EvidenceDecision(True, routed_document, selected)


def select_partial_evidence(
    question: str, payload: object, *, limit: int = 2, minimum_overlap: int = 1
) -> EvidenceDecision:
    """Select a narrow fallback set for partial answers when the strict gate fails."""
    question_tokens = _tokens(question)
    matched_documents = _matched_documents(question_tokens)
    candidates = _extract_candidates(payload)
    if matched_documents:
        candidates = [candidate for candidate in candidates if candidate.citation.source_file in matched_documents]
    scored = [
        (_overlap(question, question_tokens, _conditions(question), candidate.text), candidate)
        for candidate in candidates
    ]
    selected = tuple(
        candidate
        for overlap, candidate in sorted(scored, key=lambda item: (-item[0], item[1].rank))
        if overlap >= minimum_overlap
    )[:limit]
    return EvidenceDecision(bool(selected), next(iter(matched_documents)) if len(matched_documents) == 1 else None, selected)


def _tokens(value: str) -> frozenset[str]:
    normalized = unicodedata.normalize("NFKC", value).casefold()
    normalized = normalized.replace("阀门", "截断装置")
    tokens: set[str] = set()
    for token in _TOKEN_PATTERN.findall(normalized):
        if _CJK_TOKEN_PATTERN.fullmatch(token):
            tokens.update(_cjk_terms(token))
            continue
        if token in _STOPWORDS:
            continue
        tokens.add(token)
    return frozenset(tokens)


def _matched_documents(tokens: frozenset[str]) -> frozenset[str]:
    filename_matches = frozenset(
        document for document in DOCUMENT_ALIASES if document.casefold() in tokens
    )
    if filename_matches:
        return filename_matches
    return frozenset(document for document, aliases in DOCUMENT_ALIASES.items() if tokens & aliases)


def _extract_candidates(payload: object) -> list[EvidenceCandidate]:
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), dict):
        return []
    data = payload["data"]
    candidates: list[EvidenceCandidate] = []
    identity_indexes: dict[tuple[str, int, str], int] = {}
    for field in ("references", "chunks"):
        values = data.get(field, [])
        if not isinstance(values, list):
            continue
        for value in values:
            if not isinstance(value, dict):
                continue
            citations = collect_citations({"data": {"references": [], "chunks": [value]}})
            if not citations:
                continue
            citation = citations[0]
            candidate_text = _candidate_text(value.get("content"))
            identity = (citation.source_file, citation.page_number, citation.chunk_id)
            existing_index = identity_indexes.get(identity)
            if existing_index is None:
                identity_indexes[identity] = len(candidates)
                candidates.append(
                    EvidenceCandidate(
                        citation=citation,
                        text=candidate_text,
                        rank=len(candidates),
                    )
                )
            elif not candidates[existing_index].text.strip() and candidate_text.strip():
                existing = candidates[existing_index]
                candidates[existing_index] = EvidenceCandidate(
                    citation=existing.citation,
                    text=candidate_text,
                    rank=existing.rank,
                )
    return candidates


def _candidate_text(content: object) -> str:
    if not isinstance(content, str):
        return ""
    without_headers = _SOURCE_HEADER_PATTERN.sub("", content)
    return _PROVENANCE_LINE_PATTERN.sub("", without_headers).strip()


def _cjk_terms(token: str) -> frozenset[str]:
    """Return matchable terms for one CJK run, without cross-word fragments.

    A whole unsegmented run such as ``泵的安装步骤是什么`` used to yield every
    2-4 character window, so ``泵的``/``的安``/``装步``/``骤是`` competed with
    real words while ``安装`` was filtered out as filler.  None of those
    fragments ever occurs verbatim in manual prose, so a question about
    installation could not match installation text at all.  Splitting the run on
    structural particles and answer-shape scaffolding first keeps the windows
    inside word-like segments.
    """

    if token in _STOPWORDS:
        return frozenset()
    terms: set[str] = set()
    for segment in _cjk_segments(token):
        terms.update(_segment_terms(segment))
    return frozenset(terms)


def _cjk_segments(token: str) -> tuple[str, ...]:
    """Split one CJK run into word-like segments (see ``_cjk_terms``).

    Corpus-wide topic nouns (泵/设备) are removed first: they name the manual's
    subject rather than the question's, and leaving them in splits compounds such
    as 型号规格 into 泵型 + 号规.
    """

    normalized = _GENERIC_CJK_PHRASE_PATTERN.sub("", token)
    normalized = _CJK_SCAFFOLD_PATTERN.sub("", normalized)
    for topic in _CJK_TOPIC_WORDS:
        normalized = normalized.replace(topic, "")
    normalized = _CONDITION_PATTERN.sub(
        lambda match: _CONDITION_NORMALIZATIONS[match.group()], normalized
    )
    if not normalized:
        return ()
    return tuple(part for part in _CJK_BOUNDARY_PATTERN.split(normalized) if part)


def _segment_terms(segment: str) -> frozenset[str]:
    """Return the segment itself plus its substantive 2-4 character windows."""

    candidates: set[str] = {segment}
    if len(segment) >= 3:
        for length in _CJK_NGRAM_LENGTHS:
            for index in range(len(segment) - length + 1):
                candidates.add(segment[index : index + length])
    return frozenset(
        term
        for term in candidates
        if term not in _STOPWORDS
        and not any(
            term[index : index + 2] in _GENERIC_CJK_BIGRAMS
            for index in range(len(term) - 1)
        )
    )


def _subject_segments(question: str) -> frozenset[str]:
    """Return the question's subject segments, excluding corpus-wide nouns.

    Used to decide whether a single shared term is specific enough: ``泵体``
    alone must not answer ``泵体泄漏怎么办`` because 泄漏 is the missing half of
    the subject, while ``安装`` alone may answer ``泵的安装步骤是什么``.
    """

    segments = [
        segment
        for token in _TOKEN_PATTERN.findall(unicodedata.normalize("NFKC", question).casefold())
        if _CJK_TOKEN_PATTERN.fullmatch(token)
        for segment in _cjk_segments(token)
    ]
    return frozenset(
        segment
        for segment in segments
        if len(segment) >= 2 and segment not in _CJK_TOPIC_WORDS
    )


def _subject_head(question: str) -> str | None:
    """Return the head noun of the question's subject, if any.

    Chinese noun phrases are head-final: ``泵体泄漏`` heads on ``泄漏``, so a
    chunk that only says ``泵体`` describes the machine but never the leak the
    question is about.  ``泵的安装步骤是什么`` reduces to the single segment
    ``安装``, which is its own head.
    """

    segments = sorted(_subject_segments(question))
    if not segments:
        return None
    return segments[-1][-2:] if len(segments[-1]) > 2 else segments[-1]


def _conditions(value: str) -> frozenset[str]:
    normalized = unicodedata.normalize("NFKC", value).casefold()
    state_text = _CONDITION_ACTION_PATTERN.sub("", normalized)
    return frozenset(
        _CONDITION_NORMALIZATIONS[match.group()]
        for match in _CONDITION_PATTERN.finditer(state_text)
    )


def _conditions_agree(
    question_conditions: frozenset[str], candidate_text: str
) -> bool:
    """Return False when the candidate states the opposite condition.

    ``轴承温度高`` must never be answered from ``温度低时检查冷却系统``: the
    numeric/token overlap is high while the meaning is reversed.
    """

    candidate_conditions = _conditions(candidate_text)
    if not question_conditions or not candidate_conditions:
        return True
    return not question_conditions.isdisjoint(candidate_conditions)


def _document_alias_tokens() -> frozenset[str]:
    """Alias words route a document and must not count as content overlap."""

    aliases = {document.casefold() for document in DOCUMENT_ALIASES}
    for values in DOCUMENT_ALIASES.values():
        aliases.update(alias.casefold() for alias in values)
    return frozenset(aliases)


_DOCUMENT_ALIAS_TOKENS = _document_alias_tokens()


def _shared_content_terms(
    question_tokens: frozenset[str], candidate_text: str
) -> frozenset[str]:
    """Shared terms that indicate content, excluding pure routing aliases."""

    return (question_tokens & _tokens(candidate_text)) - _DOCUMENT_ALIAS_TOKENS


def _admits(question: str, shared_terms: frozenset[str]) -> bool:
    """Decide whether the shared content terms justify answering from a chunk.

    Two independent content terms are convincing.  A single term is convincing
    only when it is the question's whole subject: ``安装`` may answer ``泵的
    安装步骤是什么``, but ``泵体`` must not answer ``泵体泄漏怎么办`` because the
    chunk never mentions the leak the question asks about.
    """

    if len(shared_terms) >= 2:
        return True
    if len(shared_terms) != 1:
        return False
    shared = next(iter(shared_terms))
    subject = _subject_segments(question)
    if len(subject) == 1 and subject == {shared}:
        return True
    # A single shared term must be the question's head noun (or inside it).
    # 泵体泄漏 asks about the leak, so sharing 泄漏 is enough while sharing only
    # 泵体 is not; 泵体漏油 needs 漏油, not 泵体.
    head = _subject_head(question)
    return head is not None and (shared == head or shared in head)


def _overlap(
    question: str,
    question_tokens: frozenset[str],
    question_conditions: frozenset[str],
    candidate_text: str,
) -> int:
    if not _conditions_agree(question_conditions, candidate_text):
        return 0
    shared_terms = question_tokens & _tokens(candidate_text)
    if len(shared_terms) == 1:
        term = next(iter(shared_terms))
        if (
            _CJK_TOKEN_PATTERN.fullmatch(term)
            and len(term) == 2
            and not question_conditions
            and _RESPONSE_CUE_PATTERN.search(question)
            and _RESPONSE_CUE_PATTERN.search(candidate_text)
            and _CONDITION_CONTEXT_PATTERN.search(candidate_text.replace(term, ""))
        ):
            return 2
    return len(shared_terms)
