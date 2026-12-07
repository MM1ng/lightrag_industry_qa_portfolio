"""Row- and warning-atomic MinerU chunker preserving strict single-page anchoring."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from typing import Any

from industrial_rag.parser_models import (
    BlockType,
    ChildChunk,
    ContentType,
    ParentChunk,
    ParsedBlock,
)
from industrial_rag.structured_chunker import (
    ChunkerConfig,
    _build_heading_breadcrumb,
    _content_hash,
    count_tokens,
    make_child_chunk_id,
    make_document_id,
    make_document_version,
    make_parent_chunk_id,
)

_ROW_PREFIX_RE = re.compile(r"^行\d+：")
_STEP_ROW_START_RE = re.compile(r"^\s*(\d{1,2})\s*[\.、\)]\s*\S")
_WARNING_BOX_HEAD_RE = re.compile(
    r"^\s*(?:警告|小心|注意|危险|WARNING|CAUTION|DANGER)\b",
    re.IGNORECASE,
)


def _is_md_separator_line(line: str) -> bool:
    if "|" not in line:
        return False
    raw_cells = [c.strip() for c in line.strip().strip("|").split("|")]
    non_empty = [c for c in raw_cells if c]
    return (
        bool(non_empty)
        and len(non_empty) == len(raw_cells)
        and all(re.fullmatch(r":?-{3,}:?", c) for c in non_empty)
    )


def _step_num_of(text: str) -> int | None:
    match = _STEP_ROW_START_RE.match(text)
    return int(match.group(1)) if match else None


def _is_warning_box_rows(rows: Sequence[str], headers: Sequence[str]) -> bool:
    if len(rows) > 2:
        return False
    head_txt = headers[0].strip() if headers else ""
    row_txt = rows[0].strip() if rows else ""
    return bool(
        (head_txt and _WARNING_BOX_HEAD_RE.match(head_txt))
        or (row_txt and _WARNING_BOX_HEAD_RE.match(row_txt))
    )


def _format_table_cells(cells: Sequence[str]) -> str:
    non_empty = [c.strip() for c in cells if c and c.strip()]
    if not non_empty:
        return ""
    if len(non_empty) >= 2 and re.fullmatch(r"\d{1,2}\.?", non_empty[0]):
        ord_tok = non_empty[0] if non_empty[0].endswith(".") else f"{non_empty[0]}."
        rest = " | ".join(non_empty[1:])
        return f"{ord_tok} {rest}"
    return " | ".join(non_empty)


def _extract_table_rows_and_headers(block: ParsedBlock) -> tuple[list[str], tuple[str, ...]]:
    text = str(block.text or "").strip()
    if "<table" in str((block.metadata or {}).get("raw_html") or "").casefold() and "行1：" not in text:
        from industrial_rag.services.mineru_parse_core import table_html_to_structured_text

        converted, _ = table_html_to_structured_text(
            str((block.metadata or {})["raw_html"]), caption=block.table_caption
        )
        if converted:
            text = converted

    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    rows: list[str] = []
    detected_headers: tuple[str, ...] = ()
    idx = 0
    while idx < len(lines):
        ln = lines[idx]
        if ln.startswith("表格标题："):
            idx += 1
            continue
        if ln.startswith("列："):
            col_body = ln[2:].strip()
            cells = [c.strip() for c in col_body.split("|") if c.strip()]
            if cells and _STEP_ROW_START_RE.match(col_body):
                formatted = _format_table_cells(cells)
                if formatted:
                    rows.append(formatted)
            elif cells and not detected_headers:
                detected_headers = tuple(cells)
            idx += 1
            continue
        if _ROW_PREFIX_RE.match(ln):
            body = _ROW_PREFIX_RE.sub("", ln, count=1)
            formatted = _format_table_cells([c.strip() for c in body.split("|")])
            if formatted:
                rows.append(formatted)
            idx += 1
            continue
        if "|" in ln:
            if idx + 1 < len(lines) and _is_md_separator_line(lines[idx + 1]):
                hdr_cells = [c.strip() for c in ln.strip().strip("|").split("|") if c.strip()]
                if hdr_cells and not detected_headers:
                    detected_headers = tuple(hdr_cells)
                idx += 2
                continue
            if _is_md_separator_line(ln):
                idx += 1
                continue
            cells = [c.strip() for c in ln.strip().strip("|").split("|")]
            formatted = _format_table_cells(cells)
            if formatted:
                rows.append(formatted)
            idx += 1
            continue
        idx += 1

    explicit_headers = tuple(
        h.strip()
        for h in block.table_headers
        if h and h.strip() and not _STEP_ROW_START_RE.match(h.strip())
    )
    effective_headers = explicit_headers or tuple(
        h for h in detected_headers if h and not _STEP_ROW_START_RE.match(h)
    )
    if rows:
        return rows, effective_headers
    return ([text] if text else []), effective_headers


def _extract_table_row_texts(block: ParsedBlock) -> list[str]:
    rows, _ = _extract_table_rows_and_headers(block)
    return rows


def _split_long_prose(text: str, max_tokens: int) -> list[str]:
    clean = text.strip()
    if not clean:
        return []
    if count_tokens(clean) <= max_tokens:
        return [clean]
    pieces: list[str] = []
    buf: list[str] = []
    for para in re.split(r"(?<=[。！？\n])", clean):
        part = para.strip()
        if not part:
            continue
        cand = ("\n".join(buf) + "\n" + part).strip() if buf else part
        if buf and count_tokens(cand) > max_tokens:
            pieces.append("\n".join(buf).strip())
            buf = [part]
        else:
            buf.append(part)
    if buf:
        pieces.append("\n".join(buf).strip())
    return pieces or [clean]


def build_mineru_row_chunks(
    blocks: Sequence[ParsedBlock],
    source_file: str,
    *,
    config: ChunkerConfig | None = None,
    parser: str = "mineru_online",
    parser_version: str = "mineru-v4-structured",
) -> tuple[list[ParentChunk], list[ChildChunk]]:
    """Chunk MinerU ParsedBlocks with row-level table atoms and single-page anchoring."""
    cfg = config or ChunkerConfig(strategy="mineru-structured-rows", version="0.1.0")
    doc_id = make_document_id(source_file)
    doc_ver = make_document_version(source_file)

    parents: list[ParentChunk] = []
    children: list[ChildChunk] = []
    # (table_id, section_path, page_num, normalized_headers, last_step_num, is_warning_box)
    prev_table: tuple[str, tuple[str, ...], int, tuple[str, ...], int | None, bool] | None = None
    grouped: list[tuple[tuple[str, ...], int, list[ParsedBlock]]] = []
    for blk in blocks:
        if blk.block_type in (BlockType.page_header, BlockType.page_footer):
            continue
        if not (blk.text or "").strip():
            continue
        if blk.page_number is None or blk.page_number < 1:
            raise ValueError(f"Block {blk.block_id} missing valid physical page_number")
        sp = tuple(blk.section_path)
        pg = int(blk.page_number)
        if (
            grouped
            and grouped[-1][0] == sp
            and grouped[-1][1] == pg
            and sum(count_tokens(b.text) for b in grouped[-1][2]) + count_tokens(blk.text)
            <= cfg.parent_target_tokens
        ):
            grouped[-1][2].append(blk)
        else:
            grouped.append((sp, pg, [blk]))

    for g_ord, (section_path, page_num, grp_blocks) in enumerate(grouped):
        parent_text = "\n\n".join(b.text.strip() for b in grp_blocks if b.text.strip())
        parent_hash = _content_hash(parent_text)
        section_title = section_path[-1] if section_path else grp_blocks[0].section_title
        parent_id = make_parent_chunk_id(
            doc_id,
            section_path,
            page_num,
            page_num,
            parent_text,
            strategy=cfg.strategy,
            version=cfg.version,
            group_ordinal=g_ord,
        )
        breadcrumb = _build_heading_breadcrumb(
            section_path,
            max_depth=cfg.embedding_heading_depth,
            separator=cfg.heading_separator,
        )
        child_ids: list[str] = []
        child_ord = 0

        for b_idx, blk in enumerate(grp_blocks):
            blk_meta: dict[str, Any] = dict(blk.metadata or {})
            if blk.block_type == BlockType.heading or (
                prev_table is not None
                and (section_path != prev_table[1] or page_num > prev_table[2] + 1)
            ):
                prev_table = None

            if blk.block_type == BlockType.table:
                row_texts, effective_headers = _extract_table_rows_and_headers(blk)
                norm_headers = tuple(
                    re.sub(r"\s+", "", h).casefold() for h in effective_headers if h
                )
                step_nums = [n for n in (_step_num_of(r) for r in row_texts) if n is not None]
                first_step = step_nums[0] if step_nums else None
                last_step = step_nums[-1] if step_nums else None
                is_warn_box = _is_warning_box_rows(row_texts, effective_headers)

                explicit_tid = blk_meta.get("table_id")
                if explicit_tid:
                    table_id = str(explicit_tid)
                elif (
                    prev_table is not None
                    and not is_warn_box
                    and not prev_table[5]
                    and section_path == prev_table[1]
                    and page_num == prev_table[2] + 1
                    and (
                        (norm_headers and norm_headers == prev_table[3])
                        or (
                            first_step is not None
                            and prev_table[4] is not None
                            and prev_table[4] < first_step <= prev_table[4] + 2
                        )
                    )
                ):
                    table_id = prev_table[0]
                else:
                    table_sig = hashlib.sha256(
                        f"{doc_id}|{page_num}|{blk.block_id}|{blk.table_caption or ''}".encode()
                    ).hexdigest()[:8]
                    table_id = f"{source_file}:{page_num}:{table_sig}"

                prev_table = (
                    table_id,
                    section_path,
                    page_num,
                    norm_headers,
                    last_step,
                    is_warn_box,
                )
                header_ctx = " | ".join(h for h in effective_headers if h)
                for local_row, row_text in enumerate(row_texts, 1):
                    emb_parts = [p for p in (breadcrumb, blk.table_caption or "", header_ctx, row_text) if p]
                    emb_text = "\n".join(emb_parts)
                    cid = make_child_chunk_id(
                        parent_id,
                        child_ord,
                        row_text,
                        strategy=cfg.strategy,
                        version=cfg.version,
                    )
                    child_ord += 1
                    child_ids.append(cid)
                    meta: dict[str, object] = {
                        "atom": "table_row",
                        "table_id": table_id,
                        "local_row": local_row,
                        "source_page": page_num,
                        "source_fragments": {str(page_num): [row_text]},
                    }
                    if effective_headers:
                        meta["table_headers"] = list(effective_headers)
                    if blk.image_ref:
                        meta["image_ref"] = blk.image_ref
                    children.append(
                        ChildChunk(
                            chunk_id=cid,
                            parent_chunk_id=parent_id,
                            document_id=doc_id,
                            document_name=source_file,
                            document_version=doc_ver,
                            page_start=page_num,
                            page_end=page_num,
                            section_path=section_path,
                            section_title=section_title,
                            content_type=blk.content_type,
                            content=row_text,
                            embedding_content=emb_text,
                            token_count=count_tokens(row_text),
                            source_hash=_content_hash(row_text),
                            parent_source_hash=parent_hash,
                            parser=parser,
                            parser_version=parser_version,
                            chunking_strategy=cfg.strategy,
                            chunking_version=cfg.version,
                            metadata=meta,
                        )
                    )
                continue

            is_warning = (
                blk.block_type == BlockType.warning or blk.content_type == ContentType.safety_warning
            )
            pieces = [blk.text.strip()] if is_warning else _split_long_prose(blk.text, cfg.child_max_tokens)
            for piece in pieces:
                emb_text = f"{breadcrumb}\n{piece}" if breadcrumb else piece
                cid = make_child_chunk_id(
                    parent_id,
                    child_ord,
                    piece,
                    strategy=cfg.strategy,
                    version=cfg.version,
                )
                child_ord += 1
                child_ids.append(cid)
                meta = {
                    "source_page": page_num,
                    "source_fragments": {str(page_num): [piece]},
                }
                if is_warning:
                    meta["atom"] = "warning"
                children.append(
                    ChildChunk(
                        chunk_id=cid,
                        parent_chunk_id=parent_id,
                        document_id=doc_id,
                        document_name=source_file,
                        document_version=doc_ver,
                        page_start=page_num,
                        page_end=page_num,
                        section_path=section_path,
                        section_title=section_title,
                        content_type=blk.content_type,
                        content=piece,
                        embedding_content=emb_text,
                        token_count=count_tokens(piece),
                        source_hash=_content_hash(piece),
                        parent_source_hash=parent_hash,
                        parser=parser,
                        parser_version=parser_version,
                        chunking_strategy=cfg.strategy,
                        chunking_version=cfg.version,
                        metadata=meta,
                    )
                )
            _ = b_idx

        dominant_ct = grp_blocks[0].content_type
        parents.append(
            ParentChunk(
                parent_chunk_id=parent_id,
                document_id=doc_id,
                document_name=source_file,
                document_version=doc_ver,
                page_start=page_num,
                page_end=page_num,
                section_path=section_path,
                section_title=section_title,
                content_type=dominant_ct,
                content=parent_text,
                token_count=count_tokens(parent_text),
                source_hash=parent_hash,
                parser=parser,
                parser_version=parser_version,
                child_chunk_ids=tuple(child_ids),
                metadata={"source_page": page_num},
            )
        )

    return parents, children


__all__ = ["build_mineru_row_chunks"]
