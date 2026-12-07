"""Generic procedure graph, TOC downweighting, and first-page BM25 prefix helpers."""

from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

_STEP_ROW_RE = re.compile(r"^\s*\d{1,2}\s*[\.、\)]\s*\S")
_STEP_LINE_RE = re.compile(r"(?m)^\s*(\d{1,2})\s*[\.、]\s*(?!\d)(.+)$")
_SUBSTEP_LINE_RE = re.compile(r"(?m)^\s*(?:[a-zA-Z]\s*[\.\)）]|[(（][a-zA-Z0-9]{1,2}[)）])\s*\S")
_STEP_NOTE_PREFIX_RE = re.compile(
    r"^\s*(?:注意|警告|小心|提示|说明|备注|注|对于|NOTE|WARNING|CAUTION)\s*[:：！!]?",
    re.IGNORECASE,
)
_WARNING_BOX_HEAD_RE = re.compile(
    r"^\s*(?:警告|小心|注意|危险|WARNING|CAUTION|DANGER)\b",
    re.IGNORECASE,
)
_TOC_LEADER_RE = re.compile(r"(?:\.{3,}|…{2,}|—{2,})\s*\d+")
_TOC_PAIR_RE = re.compile(r"[\u3400-\u9fffA-Za-z][^\d\n]{0,20}\s+\d{1,3}(?=\s|$)")
_FOOTER_CONTACT_RE = re.compile(r"(?:电话|传真|Tel|Fax)\s*[:：]", re.IGNORECASE)


def _chunk_id_of(chunk: Mapping[str, Any]) -> str:
    return str(chunk.get("chunk_id") or chunk.get("child_chunk_id") or "").strip()


def is_toc_chunk(chunk: Mapping[str, Any]) -> bool:
    """Detect table-of-contents chunks using generic heading and leader patterns."""
    section = str(chunk.get("section_title") or "").strip()
    section_path = tuple(str(x).strip() for x in (chunk.get("section_path") or ()))
    text = str(chunk.get("content") or "").strip()
    if section == "目录" or section_path == ("目录",):
        return True
    if text.startswith("目录") and len(_TOC_PAIR_RE.findall(text)) >= 3:
        return True
    return len(_TOC_LEADER_RE.findall(text)) >= 2


def _is_boilerplate_footer(chunk: Mapping[str, Any]) -> bool:
    text = str(chunk.get("content") or "").strip()
    return len(text) <= 220 and bool(_FOOTER_CONTACT_RE.search(text))


def _estimate_tokens(text: str) -> int:
    cjk = sum(1 for ch in text if "\u3400" <= ch <= "\u9fff")
    other = len(text) - cjk
    return cjk + max(other // 3, 0)


def _extract_prose_step_numbers(chunk: Mapping[str, Any]) -> list[int]:
    """Extract consecutive numbered steps from prose blocks (excluding table rows and TOC)."""
    meta = chunk.get("metadata") or {}
    if meta.get("atom") == "table_row" or is_toc_chunk(chunk):
        return []
    text = str(chunk.get("content") or "")
    nums = [
        int(match.group(1))
        for match in _STEP_LINE_RE.finditer(text)
        if 1 <= int(match.group(1)) <= 30
    ]
    if not nums:
        return []
    if (
        str(chunk.get("content_type") or "") == "section_heading"
        and len(nums) == 1
        and len(text.strip()) <= 60
    ):
        return []
    return nums


def _split_chunk_by_physical_page(chunk: Mapping[str, Any]) -> list[tuple[int, list[str]]]:
    """Split a chunk back to physical pages via ``metadata.source_fragments`` when present."""
    meta = chunk.get("metadata") or {}
    sf = meta.get("source_fragments")
    if isinstance(sf, Mapping) and sf:
        pages: list[tuple[int, list[str]]] = []
        for page_key in sorted(sf, key=lambda key: int(key) if str(key).isdigit() else 10**9):
            if not str(page_key).isdigit():
                continue
            frags = [str(item).strip() for item in (sf[page_key] or ()) if str(item).strip()]
            if frags:
                pages.append((int(page_key), frags))
        if pages:
            return pages
    page_num = meta.get("source_page")
    if page_num is None:
        page_num = chunk.get("page_start") or 1
    text = str(chunk.get("content") or "").strip()
    return [(int(page_num), [text] if text else [])]


def _chunk_primary_page(chunk: Mapping[str, Any]) -> int:
    meta = chunk.get("metadata") or {}
    page_num = meta.get("source_page")
    if page_num is None:
        page_num = chunk.get("page_start") or 1
    return int(page_num)


@dataclass(frozen=True, slots=True)
class ProcedurePageItem:
    """Single-physical-page view of one procedure group anchored to a canonical child ID."""

    chunk_id: str
    canonical_chunk_id: str
    source_chunk_id: str
    procedure_id: str
    procedure_type: str
    document_name: str
    page_number: int
    page_start: int
    page_end: int
    section_path: tuple[str, ...]
    section_title: str | None
    content_type: str
    content: str
    member_chunk_ids: tuple[str, ...]
    procedure_pages: tuple[int, ...]
    image_refs: tuple[str, ...]
    metadata: dict[str, Any]


@dataclass(frozen=True, slots=True)
class ProcedureGroup:
    """Connected sequence of steps forming one table or prose procedure."""

    procedure_id: str
    procedure_type: str
    document_name: str
    section_path: tuple[str, ...]
    section_title: str | None
    pages: tuple[int, ...]
    anchor_chunk_ids: tuple[str, ...]
    member_chunk_ids: tuple[str, ...]
    page_items: dict[int, ProcedurePageItem]


@dataclass(frozen=True, slots=True)
class ProcedureGraph:
    """Lookup structure mapping canonical chunk IDs to their containing procedure group."""

    groups: dict[str, ProcedureGroup]
    chunk_to_membership: dict[str, tuple[str, int | None, bool]]

    def to_audit_dict(self) -> dict[str, Any]:
        return {
            "group_count": len(self.groups),
            "groups": [
                {
                    "procedure_id": g.procedure_id,
                    "procedure_type": g.procedure_type,
                    "document_name": g.document_name,
                    "section_path": list(g.section_path),
                    "section_title": g.section_title,
                    "pages": list(g.pages),
                    "anchor_chunk_ids": list(g.anchor_chunk_ids),
                    "member_chunk_ids": list(g.member_chunk_ids),
                    "page_items": {
                        str(p): {
                            "chunk_id": item.chunk_id,
                            "canonical_chunk_id": item.canonical_chunk_id,
                            "page_start": item.page_start,
                            "page_end": item.page_end,
                            "member_chunk_ids": list(item.member_chunk_ids),
                            "image_refs": list(item.image_refs),
                            "content_preview": item.content[:140],
                        }
                        for p, item in sorted(g.page_items.items())
                    },
                }
                for g in self.groups.values()
            ],
        }


def _dedupe_preserve(items: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        norm = item.strip()
        if norm and norm not in seen:
            seen.add(norm)
            out.append(norm)
    return out


def _build_page_items_for_group(
    *,
    procedure_id: str,
    procedure_type: str,
    document_name: str,
    section_path: tuple[str, ...],
    section_title: str | None,
    member_chunks: Sequence[Mapping[str, Any]],
    max_page_tokens: int = 1600,
) -> dict[int, ProcedurePageItem]:
    """Assemble strictly single-physical-page items for a procedure group."""
    per_page_texts: dict[int, list[str]] = defaultdict(list)
    per_page_frags: dict[int, list[str]] = defaultdict(list)
    per_page_members: dict[int, list[str]] = defaultdict(list)
    per_page_exact_members: dict[int, list[str]] = defaultdict(list)
    per_page_images: dict[int, list[str]] = defaultdict(list)

    for chunk in member_chunks:
        cid = _chunk_id_of(chunk)
        if not cid:
            continue
        meta = chunk.get("metadata") or {}
        img = meta.get("image_ref")
        page_splits = _split_chunk_by_physical_page(chunk)
        chunk_content_lines = [
            line.strip() for line in str(chunk.get("content") or "").splitlines() if line.strip()
        ]
        for page_num, frags in page_splits:
            per_page_members[page_num].append(cid)
            if chunk.get("page_start") == page_num:
                per_page_exact_members[page_num].append(cid)
            if isinstance(img, str) and img.strip():
                per_page_images[page_num].append(img.strip())
            per_page_frags[page_num].extend(frags)
            if len(page_splits) == 1 and chunk_content_lines:
                per_page_texts[page_num].append(str(chunk.get("content") or "").strip())
            else:
                per_page_texts[page_num].append("\n".join(frags))

    sorted_pages = tuple(sorted(per_page_texts))
    exact_by_page = {p: _dedupe_preserve(per_page_exact_members[p]) for p in sorted_pages}
    all_by_page = {p: _dedupe_preserve(per_page_members[p]) for p in sorted_pages}
    reserved_exact: dict[int, str] = {
        p: exact_by_page[p][0] for p in sorted_pages if exact_by_page[p]
    }
    used_ids: set[str] = set()
    page_items: dict[int, ProcedurePageItem] = {}
    for page_num in sorted_pages:
        parts = _dedupe_preserve(per_page_texts[page_num])
        body = "\n\n".join(parts)
        if section_title and not body.startswith(section_title):
            full_text = f"{section_title}\n\n{body}"
        else:
            full_text = body
        if _estimate_tokens(full_text) > max_page_tokens:
            return {}
        digest = hashlib.sha256(
            f"{procedure_id}|{page_num}|{full_text}".encode()
        ).hexdigest()[:12]
        frags_dedup = _dedupe_preserve(per_page_frags[page_num])
        imgs_dedup = tuple(_dedupe_preserve(per_page_images[page_num]))
        exact = exact_by_page[page_num]
        all_members = all_by_page[page_num]
        members_dedup = tuple(exact + [m for m in all_members if m not in exact])
        if not members_dedup:
            return {}
        reserved_by_other = {cid for op, cid in reserved_exact.items() if op != page_num}
        source_cid = ""
        canonical_id = ""
        for cid in exact:
            if cid not in used_ids:
                source_cid = cid
                canonical_id = cid
                used_ids.add(cid)
                break
        if not canonical_id:
            for cid in all_members:
                if cid not in used_ids and cid not in reserved_by_other:
                    source_cid = cid
                    canonical_id = cid
                    used_ids.add(cid)
                    break
        if not canonical_id:
            source_cid = members_dedup[0]
            canonical_id = f"{source_cid}#p{page_num}"
        page_items[page_num] = ProcedurePageItem(
            chunk_id=f"{procedure_id}-p{page_num}-{digest}",
            canonical_chunk_id=canonical_id,
            source_chunk_id=source_cid,
            procedure_id=procedure_id,
            procedure_type=procedure_type,
            document_name=document_name,
            page_number=page_num,
            page_start=page_num,
            page_end=page_num,
            section_path=section_path,
            section_title=section_title,
            content_type="operation_steps",
            content=full_text,
            member_chunk_ids=members_dedup,
            procedure_pages=sorted_pages,
            image_refs=imgs_dedup,
            metadata={
                "source_page": page_num,
                "source_chunk_id": source_cid,
                "source_fragments": {str(page_num): frags_dedup},
                "procedure_id": procedure_id,
                "procedure_type": procedure_type,
                "procedure_pages": list(sorted_pages),
                "member_chunk_ids": list(members_dedup),
                "image_refs": list(imgs_dedup),
            },
        )
    return page_items


def build_procedure_graph(
    children: Sequence[Mapping[str, Any]], *, max_page_tokens: int = 1600
) -> ProcedureGraph:
    """Detect table-based and prose consecutive-step procedures across chunk records."""
    ordered = list(children)
    groups: dict[str, ProcedureGroup] = {}
    chunk_to_membership: dict[str, tuple[str, int | None, bool]] = {}

    table_buckets: dict[str, list[tuple[int, Mapping[str, Any]]]] = defaultdict(list)
    for idx, ch in enumerate(ordered):
        meta = ch.get("metadata") or {}
        if meta.get("atom") == "table_row" and meta.get("table_id"):
            table_buckets[str(meta["table_id"])].append((idx, ch))

    table_member_indices: set[int] = set()
    for tid, indexed_rows in table_buckets.items():
        if len(indexed_rows) < 2:
            continue
        step_hits = sum(
            1 for _, row in indexed_rows if _STEP_ROW_RE.match(str(row.get("content") or ""))
        )
        if step_hits / len(indexed_rows) < 0.5:
            continue

        first_idx, first_row = indexed_rows[0]
        doc = str(first_row["document_name"])
        sec_path = tuple(str(x) for x in (first_row.get("section_path") or ()))
        sec_title = first_row.get("section_title")

        anchors: list[str] = []
        for lookback in range(first_idx - 1, max(-1, first_idx - 4), -1):
            prev = ordered[lookback]
            if str(prev.get("document_name") or "") != doc:
                break
            prev_sp = tuple(str(x) for x in (prev.get("section_path") or ()))
            if prev_sp != sec_path:
                break
            if str(prev.get("content_type") or "") == "section_heading" and not (
                prev.get("metadata") or {}
            ).get("atom"):
                aid = _chunk_id_of(prev)
                if aid:
                    anchors.append(aid)

        safe_tid = re.sub(r"[^A-Za-z0-9_.-]+", "_", tid)
        proc_id = f"proc-table-{safe_tid}"
        member_chunks = [row for _, row in indexed_rows]
        page_items = _build_page_items_for_group(
            procedure_id=proc_id,
            procedure_type="table_procedure",
            document_name=doc,
            section_path=sec_path,
            section_title=sec_title,
            member_chunks=member_chunks,
            max_page_tokens=max_page_tokens,
        )
        if not page_items:
            continue
        for idx, _ in indexed_rows:
            table_member_indices.add(idx)

        member_ids = tuple(_chunk_id_of(row) for row in member_chunks if _chunk_id_of(row))
        anchor_ids = tuple(reversed(anchors))
        groups[proc_id] = ProcedureGroup(
            procedure_id=proc_id,
            procedure_type="table_procedure",
            document_name=doc,
            section_path=sec_path,
            section_title=sec_title,
            pages=tuple(sorted(page_items)),
            anchor_chunk_ids=anchor_ids,
            member_chunk_ids=member_ids,
            page_items=page_items,
        )
        for aid in anchor_ids:
            chunk_to_membership[aid] = (proc_id, None, True)
        for row in member_chunks:
            cid = _chunk_id_of(row)
            if cid:
                chunk_to_membership[cid] = (proc_id, _chunk_primary_page(row), False)

    def _is_inline_warning_table(table_id: str) -> bool:
        rows = table_buckets.get(table_id) or ()
        if not rows or len(rows) > 2:
            return False
        first_txt = str(rows[0][1].get("content") or "").strip()
        return bool(_WARNING_BOX_HEAD_RE.match(first_txt))

    contiguous_runs: list[list[tuple[int, Mapping[str, Any]]]] = []
    cur_run: list[tuple[int, Mapping[str, Any]]] = []
    for idx, ch in enumerate(ordered):
        meta = ch.get("metadata") or {}
        if idx in table_member_indices or meta.get("atom") == "table_row":
            tid = str(meta.get("table_id") or "")
            if tid and idx not in table_member_indices and _is_inline_warning_table(tid):
                continue
            if cur_run:
                contiguous_runs.append(cur_run)
                cur_run = []
            continue
        if is_toc_chunk(ch) or _is_boilerplate_footer(ch):
            continue
        doc = str(ch["document_name"])
        sp = tuple(str(x) for x in (ch.get("section_path") or ()))
        if not sp:
            if cur_run:
                contiguous_runs.append(cur_run)
                cur_run = []
            continue
        if not cur_run:
            cur_run = [(idx, ch)]
            continue
        _, prev_ch = cur_run[-1]
        prev_doc = str(prev_ch["document_name"])
        prev_sp = tuple(str(x) for x in (prev_ch.get("section_path") or ()))
        prev_end = int(prev_ch.get("page_end") or prev_ch.get("page_start") or 1)
        cur_start = int(ch.get("page_start") or 1)
        if doc == prev_doc and sp == prev_sp and cur_start - prev_end <= 1:
            cur_run.append((idx, ch))
        else:
            contiguous_runs.append(cur_run)
            cur_run = [(idx, ch)]
    if cur_run:
        contiguous_runs.append(cur_run)

    for run in contiguous_runs:
        step_positions: list[tuple[int, list[int]]] = []
        for pos, (_, ch) in enumerate(run):
            nums = _extract_prose_step_numbers(ch)
            if nums:
                step_positions.append((pos, nums))
        if len(step_positions) < 2:
            continue

        def _is_intervening_prose_ok(mid_ch: Mapping[str, Any]) -> bool:
            if (
                (mid_ch.get("metadata") or {}).get("atom") == "warning"
                or str(mid_ch.get("content_type") or "") in ("safety_warning", "section_heading")
            ):
                return True
            mid_text = str(mid_ch.get("content") or "").strip()
            return bool(
                _SUBSTEP_LINE_RE.match(mid_text)
                or (_STEP_NOTE_PREFIX_RE.match(mid_text) and len(mid_text) <= 260)
                or (len(mid_text) <= 180 and not _extract_prose_step_numbers(mid_ch))
            )

        chains: list[list[tuple[int, list[int]]]] = []
        cur_chain: list[tuple[int, list[int]]] = [step_positions[0]]
        for pos, nums in step_positions[1:]:
            prev_pos, prev_nums = cur_chain[-1]
            intervening_ok = (pos - prev_pos <= 6) and all(
                _is_intervening_prose_ok(run[mid][1]) for mid in range(prev_pos + 1, pos)
            )
            prev_max = max(prev_nums)
            cur_min = min(nums)
            if intervening_ok and prev_max < cur_min <= prev_max + 2:
                cur_chain.append((pos, nums))
            else:
                chains.append(cur_chain)
                cur_chain = [(pos, nums)]
        chains.append(cur_chain)

        for chain in chains:
            if len(chain) < 2:
                continue
            start_pos = chain[0][0]
            end_pos = chain[-1][0]
            saw_trailing_substep = False
            last_end_page = _chunk_primary_page(run[end_pos][1])
            for next_pos in range(end_pos + 1, min(len(run), end_pos + 9)):
                next_ch = run[next_pos][1]
                if str(next_ch.get("content_type") or "") == "section_heading":
                    break
                if _extract_prose_step_numbers(next_ch):
                    break
                next_page = _chunk_primary_page(next_ch)
                if next_page - last_end_page > 1:
                    break
                next_text = str(next_ch.get("content") or "").strip()
                if _SUBSTEP_LINE_RE.match(next_text):
                    end_pos = next_pos
                    last_end_page = next_page
                    saw_trailing_substep = True
                    continue
                if _STEP_NOTE_PREFIX_RE.match(next_text) and len(next_text) <= 220:
                    end_pos = next_pos
                    last_end_page = next_page
                    continue
                if (
                    (next_ch.get("metadata") or {}).get("atom") == "warning"
                    or str(next_ch.get("content_type") or "") == "safety_warning"
                ):
                    end_pos = next_pos
                    last_end_page = next_page
                    continue
                if saw_trailing_substep and len(next_text) <= 220:
                    end_pos = next_pos
                    last_end_page = next_page
                    continue
                break
            anchors = []
            if start_pos > 0:
                _, lead_ch = run[start_pos - 1]
                if str(lead_ch.get("content_type") or "") == "section_heading" and not (
                    lead_ch.get("metadata") or {}
                ).get("atom"):
                    aid = _chunk_id_of(lead_ch)
                    if aid:
                        anchors.append(aid)

            member_chunks = [run[p][1] for p in range(start_pos, end_pos + 1)]
            doc = str(member_chunks[0]["document_name"])
            sec_path = tuple(str(x) for x in (member_chunks[0].get("section_path") or ()))
            sec_title = member_chunks[0].get("section_title")
            first_page = min(_chunk_primary_page(ch) for ch in member_chunks)
            first_cid = _chunk_id_of(member_chunks[0])
            raw_sig = f"{doc}|{'/'.join(sec_path)}|{first_page}|{first_cid}"
            proc_id = f"proc-prose-{hashlib.sha256(raw_sig.encode('utf-8')).hexdigest()[:10]}"
            page_items = _build_page_items_for_group(
                procedure_id=proc_id,
                procedure_type="prose_procedure",
                document_name=doc,
                section_path=sec_path,
                section_title=sec_title,
                member_chunks=member_chunks,
                max_page_tokens=max_page_tokens,
            )
            if not page_items:
                continue
            member_ids = tuple(_chunk_id_of(ch) for ch in member_chunks if _chunk_id_of(ch))
            anchor_ids = tuple(anchors)
            groups[proc_id] = ProcedureGroup(
                procedure_id=proc_id,
                procedure_type="prose_procedure",
                document_name=doc,
                section_path=sec_path,
                section_title=sec_title,
                pages=tuple(sorted(page_items)),
                anchor_chunk_ids=anchor_ids,
                member_chunk_ids=member_ids,
                page_items=page_items,
            )
            for aid in anchor_ids:
                if aid not in chunk_to_membership:
                    chunk_to_membership[aid] = (proc_id, None, True)
            for ch in member_chunks:
                cid = _chunk_id_of(ch)
                if cid and cid not in chunk_to_membership:
                    chunk_to_membership[cid] = (proc_id, _chunk_primary_page(ch), False)

    return ProcedureGraph(groups=groups, chunk_to_membership=chunk_to_membership)


def _linked_pages_in_order(pages: tuple[int, ...], hit_page: int, max_linked: int = 2) -> list[int]:
    others = [p for p in pages if p != hit_page]
    others.sort(key=lambda p: (abs(p - hit_page), 0 if p > hit_page else 1, p))
    return others[:max_linked]


def expand_with_procedures(
    ranked_items: Sequence[Mapping[str, Any]],
    children_by_id: Mapping[str, Mapping[str, Any]],
    graph: ProcedureGraph,
    *,
    limit: int = 20,
    max_linked_pages: int = 2,
    replace_anchor: bool = True,
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Expand procedure hits into full single-page items anchored to canonical child IDs.

    Returns ``(expanded_items, content_overrides)`` where ``content_overrides`` maps
    each emitted canonical ``child_chunk_id`` of a procedure page to that page's
    assembled full-procedure text.
    """
    expanded: list[dict[str, Any]] = []
    content_overrides: dict[str, str] = {}
    seen_proc_pages: set[tuple[str, int]] = set()
    seen_ids: set[str] = set()

    def _append_proc_page(
        group: ProcedureGroup,
        page_num: int,
        *,
        triggered_by: str,
        expansion_type: str,
        base_row: Mapping[str, Any],
    ) -> None:
        if len(expanded) >= limit:
            return
        key = (group.procedure_id, page_num)
        if key in seen_proc_pages:
            return
        page_item = group.page_items.get(page_num)
        if page_item is None:
            return
        canon_id = page_item.canonical_chunk_id
        if canon_id in seen_ids:
            return
        seen_proc_pages.add(key)
        seen_ids.add(canon_id)
        content_overrides[canon_id] = page_item.content
        expanded.append(
            {
                "child_chunk_id": canon_id,
                "source_chunk_id": page_item.source_chunk_id,
                "procedure_page_id": page_item.chunk_id,
                "document_name": page_item.document_name,
                "page_start": page_item.page_start,
                "page_end": page_item.page_end,
                "section_path": list(page_item.section_path),
                "section_title": page_item.section_title,
                "content_type": page_item.content_type,
                "content": page_item.content,
                "metadata": page_item.metadata,
                "triggered_by": triggered_by,
                "expansion_type": expansion_type,
                "procedure_id": group.procedure_id,
                "base_rank": base_row.get("rank"),
                "base_score": base_row.get("score", base_row.get("rrf_score")),
            }
        )

    for rank_idx, row in enumerate(ranked_items, 1):
        if len(expanded) >= limit:
            break
        cid = str(row["child_chunk_id"])
        row_with_rank = dict(row)
        row_with_rank.setdefault("rank", rank_idx)
        membership = graph.chunk_to_membership.get(cid)
        if membership is None:
            if cid in seen_ids:
                continue
            ch = children_by_id.get(cid)
            if ch is None:
                continue
            seen_ids.add(cid)
            expanded.append(
                {
                    **dict(row_with_rank),
                    "child_chunk_id": cid,
                    "document_name": ch.get("document_name"),
                    "page_start": ch.get("page_start"),
                    "page_end": ch.get("page_end"),
                    "section_path": list(ch.get("section_path") or ()),
                    "section_title": ch.get("section_title"),
                    "content_type": ch.get("content_type"),
                    "content": str(ch.get("content") or ""),
                    "metadata": dict(ch.get("metadata") or {}),
                    "triggered_by": cid,
                    "expansion_type": "direct",
                    "procedure_id": None,
                    "base_rank": row_with_rank.get("rank"),
                    "base_score": row_with_rank.get("score", row_with_rank.get("rrf_score")),
                }
            )
            continue

        proc_id, hit_page, is_anchor = membership
        group = graph.groups[proc_id]
        if is_anchor and not replace_anchor and cid not in seen_ids:
            ch = children_by_id.get(cid)
            if ch is not None:
                seen_ids.add(cid)
                expanded.append(
                    {
                        **dict(row_with_rank),
                        "child_chunk_id": cid,
                        "document_name": ch.get("document_name"),
                        "page_start": ch.get("page_start"),
                        "page_end": ch.get("page_end"),
                        "section_path": list(ch.get("section_path") or ()),
                        "section_title": ch.get("section_title"),
                        "content_type": ch.get("content_type"),
                        "content": str(ch.get("content") or ""),
                        "metadata": dict(ch.get("metadata") or {}),
                        "triggered_by": cid,
                        "expansion_type": "anchor",
                        "procedure_id": proc_id,
                        "base_rank": row_with_rank.get("rank"),
                        "base_score": row_with_rank.get("score", row_with_rank.get("rrf_score")),
                    }
                )
        primary_page = hit_page if hit_page is not None else group.pages[0]
        _append_proc_page(
            group,
            primary_page,
            triggered_by=cid,
            expansion_type="anchor_to_procedure" if is_anchor else "same_page_procedure",
            base_row=row_with_rank,
        )
        for linked_page in _linked_pages_in_order(
            group.pages, primary_page, max_linked=max_linked_pages
        ):
            _append_proc_page(
                group,
                linked_page,
                triggered_by=cid,
                expansion_type="linked_continuation_page",
                base_row=row_with_rank,
            )

    for final_rank, item in enumerate(expanded, 1):
        item["rank"] = final_rank
    return expanded, content_overrides


def complete_linked_after_rerank(
    reranked_items: Sequence[Mapping[str, Any]],
    graph: ProcedureGraph,
    *,
    limit: int = 20,
    max_linked_pages: int = 2,
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Fill adjacent continuation pages immediately after a reranked procedure hit."""
    present_proc_pages = {
        (it.get("procedure_id"), int(it["page_start"]))
        for it in reranked_items[:limit]
        if it.get("procedure_id") and it.get("page_start") is not None
    }
    out: list[dict[str, Any]] = []
    content_overrides: dict[str, str] = {}
    seen_ids: set[str] = set()

    for it in reranked_items:
        if len(out) >= limit:
            break
        cid = str(it.get("child_chunk_id") or "")
        if not cid or cid in seen_ids:
            continue
        seen_ids.add(cid)
        row = dict(it)
        out.append(row)
        if row.get("procedure_id") and row.get("content"):
            content_overrides[cid] = str(row["content"])

        pid = row.get("procedure_id")
        if pid and pid in graph.groups and row.get("page_start") is not None:
            group = graph.groups[str(pid)]
            cur_p = int(row["page_start"])
            neighbors = _linked_pages_in_order(group.pages, cur_p, max_linked=len(group.pages))
            added = 0
            for npage in neighbors:
                if added >= max_linked_pages or len(out) >= limit:
                    break
                if (pid, npage) in present_proc_pages:
                    continue
                pi = group.page_items.get(npage)
                if pi is None or pi.canonical_chunk_id in seen_ids:
                    continue
                seen_ids.add(pi.canonical_chunk_id)
                present_proc_pages.add((pid, npage))
                content_overrides[pi.canonical_chunk_id] = pi.content
                out.append(
                    {
                        "child_chunk_id": pi.canonical_chunk_id,
                        "source_chunk_id": pi.source_chunk_id,
                        "procedure_page_id": pi.chunk_id,
                        "document_name": pi.document_name,
                        "page_start": pi.page_start,
                        "page_end": pi.page_end,
                        "section_path": list(pi.section_path),
                        "section_title": pi.section_title,
                        "content_type": pi.content_type,
                        "content": pi.content,
                        "metadata": pi.metadata,
                        "triggered_by": cid,
                        "expansion_type": "post_rerank_linked_page",
                        "procedure_id": pid,
                        "base_rank": row.get("rank"),
                        "base_score": row.get("rerank_score", row.get("base_score")),
                        "rerank_score": row.get("rerank_score"),
                    }
                )
                added += 1

    for r_idx, item in enumerate(out, 1):
        item["rank"] = r_idx
    return out, content_overrides


def extract_document_bm25_prefixes(children: Iterable[Mapping[str, Any]]) -> dict[str, str]:
    """Extract normalized title and model tokens from each document's first page for BM25."""
    by_doc_p1: dict[str, list[str]] = defaultdict(list)
    for ch in children:
        if int(ch.get("page_start") or 0) == 1:
            txt = str(ch.get("content") or "").strip()
            doc = str(ch.get("document_name") or "").strip()
            if txt and doc:
                by_doc_p1[doc].append(txt)

    prefixes: dict[str, str] = {}
    for doc, texts in by_doc_p1.items():
        joined = " ".join(texts)
        cleaned = re.sub(r"https?://\S+|www\.\S+|\[([^\]]+)\]\([^\)]+\)", " ", joined)
        cleaned = re.sub(r"</?[a-zA-Z]+[^>]*>", " ", cleaned)
        cleaned = re.sub(r"[*_`/=©|：:]+", " ", cleaned)
        tokens: list[str] = []
        for match in re.finditer(r"[A-Za-z0-9]+(?:[-/.][A-Za-z0-9]+)*|[\u3400-\u9fff]{2,12}", cleaned):
            tok = match.group(0)
            if tok not in tokens:
                tokens.append(tok)
            if len(tokens) >= 24:
                break
        stem_tokens = re.findall(r"[A-Za-z0-9]+", doc.rsplit(".", 1)[0])
        for tok in stem_tokens:
            if tok not in tokens:
                tokens.append(tok)
        prefixes[doc] = " ".join(tokens)
    return prefixes


__all__ = [
    "ProcedureGraph",
    "ProcedureGroup",
    "ProcedurePageItem",
    "build_procedure_graph",
    "complete_linked_after_rerank",
    "expand_with_procedures",
    "extract_document_bm25_prefixes",
    "is_toc_chunk",
]
