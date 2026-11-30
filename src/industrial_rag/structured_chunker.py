"""Structured chunker: groups ParsedBlocks into ParentChunk / ChildChunk trees.

Strategy: ``"pymupdf-v1"`` (based on current PyMuPDF parser output).
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from lightrag.utils import TiktokenTokenizer  # tiktoken-backed (cl100k_base)

from industrial_rag.parser_models import (
    BlockType,
    ChildChunk,
    ContentType,
    ParentChunk,
    ParsedBlock,
)

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ChunkerConfig:
    parent_target_tokens: int = 1500
    parent_max_tokens: int = 2200
    child_target_tokens: int = 450
    child_min_tokens: int = 120
    child_max_tokens: int = 700
    child_overlap_tokens: int = 80
    merge_small_children: bool = True
    table_aware_chunking: bool = True
    strategy: str = "pymupdf-v1"
    version: str = "0.1.0"

    # Heading breadcrumbs
    embedding_heading_depth: int = 3  # max heading levels to prepend
    heading_separator: str = " > "


# ---------------------------------------------------------------------------
# Tokenizer (lazy singleton)
# ---------------------------------------------------------------------------

_tokenizer: TiktokenTokenizer | None = None


def _get_tokenizer() -> TiktokenTokenizer:
    global _tokenizer
    if _tokenizer is None:
        _tokenizer = TiktokenTokenizer("gpt-4o-mini")
    return _tokenizer


def count_tokens(text: str) -> int:
    return len(_get_tokenizer().encode(text))


# ---------------------------------------------------------------------------
# ID generation — deterministic, content-based
# ---------------------------------------------------------------------------


def _content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def _normalized_text_for_id(text: str) -> str:
    """Collapse whitespace for deterministic ID generation."""
    import re

    return re.sub(r"\s+", " ", text).strip()


def make_parent_chunk_id(
    document_id: str,
    section_path: tuple[str, ...],
    page_start: int | None,
    page_end: int | None,
    content: str,
    *,
    strategy: str = "pymupdf-v1",
    version: str = "0.1.0",
    group_ordinal: int = 0,
) -> str:
    """Deterministic parent chunk ID."""
    norm = _normalized_text_for_id(content)
    h = _content_hash(norm)
    sp = "-".join(s.replace(" ", "_")[:20] for s in section_path[:3]) or "root"
    pages = f"p{page_start or 0}-{page_end or 0}"
    return f"pchunk-{strategy}-{document_id[:12]}-{pages}-g{group_ordinal}-{sp}-{h}"


def make_child_chunk_id(
    parent_chunk_id: str,
    ordinal: int,
    content: str,
    *,
    strategy: str = "pymupdf-v1",
    version: str = "0.1.0",
) -> str:
    """Deterministic child ID including the complete parent identity.

    The legacy implementation used only the last 16 characters of the parent
    ID. Since that suffix was content-derived, identical text in different
    page ranges collided. The full parent identity plus ordinal and normalized
    content now participates in the digest, keeping repeated text at distinct
    document positions distinct without using paths or randomness.
    """
    norm = _normalized_text_for_id(content)
    identity = f"{parent_chunk_id}|{strategy}|{version}|{ordinal}|{norm}"
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]
    return f"cchunk-{strategy}-{digest}-{ordinal:03d}"


def make_document_id(source_file: str) -> str:
    """Deterministic document ID from file name."""
    h = _content_hash(source_file.casefold())
    return f"doc-{h}"


def make_document_version(source_file: str) -> str:
    return "1"


# ---------------------------------------------------------------------------
# Helper: build section_path from heading blocks
# ---------------------------------------------------------------------------


def _build_section_path(
    current_headings: list[tuple[int, str]],
    max_depth: int = 5,
) -> tuple[str, ...]:
    if not current_headings:
        return ()
    return tuple(title for _, title in current_headings[:max_depth])


def _build_heading_breadcrumb(
    section_path: tuple[str, ...],
    *,
    max_depth: int = 3,
    separator: str = " > ",
) -> str:
    if not section_path:
        return ""
    return separator.join(section_path[-max_depth:])


# ---------------------------------------------------------------------------
# Content type detection
# ---------------------------------------------------------------------------


_WARNING_KEYWORDS = frozenset(
    {
        "警告", "小心", "危险", "注意安全", "禁止", "必须佩戴",
        "warning", "caution", "danger",
    }
)
_FAULT_KEYWORDS = frozenset(
    {
        "故障", "原因", "排除", "诊断", "处理方法", "可能原因", "检查方法",
        "troubleshooting", "fault",
    }
)
_STEP_KEYWORDS = frozenset(
    {
        "步骤", "操作步骤", "拆卸步骤", "安装步骤", "装配步骤",
        "procedure", "step",
    }
)
_TABLE_LABELS = frozenset(
    {
        "型号", "规格", "参数", "尺寸", "额定", "流量", "扬程",
        "specification", "dimension", "parameter",
    }
)

_BLOCK_ORDER_SCORE: dict[BlockType, int] = {
    BlockType.heading: 0,
    BlockType.warning: 1,
    BlockType.paragraph: 2,
    BlockType.list_item: 3,
    BlockType.table: 4,
    BlockType.table_row: 5,
    BlockType.note: 6,
    BlockType.formula: 7,
    BlockType.image: 8,
    BlockType.page_header: -1,
    BlockType.page_footer: -1,
    BlockType.unknown: 99,
}


def _score_block_order(bt: BlockType) -> int:
    return _BLOCK_ORDER_SCORE.get(bt, 99)


def _detect_content_type(blocks: Sequence[ParsedBlock]) -> ContentType:
    """Heuristic content-type detection from a sequence of blocks."""
    text = " ".join(b.text for b in blocks).casefold()
    block_types = {b.block_type for b in blocks}
    if BlockType.heading in block_types and len(blocks) <= 3:
        return ContentType.section_heading
    if BlockType.warning in block_types or any(
        kw in text for kw in _WARNING_KEYWORDS
    ):
        return ContentType.safety_warning
    if BlockType.table in block_types or any(
        kw in text for kw in _TABLE_LABELS
    ):
        return ContentType.parameter_table
    if any(kw in text for kw in _FAULT_KEYWORDS):
        return ContentType.fault_diagnosis
    if any(kw in text for kw in _STEP_KEYWORDS):
        return ContentType.operation_steps
    return ContentType.normal_text


# ---------------------------------------------------------------------------
# Splitting logic
# ---------------------------------------------------------------------------


def _sentences(text: str) -> list[str]:
    """Split text into sentence-ish segments at natural boundaries without breaking decimals."""
    import re

    pattern = re.compile(
        r"(?:(?<=[。！？!?\n])|(?<=\.)(?=\s|$))\s*"
    )
    parts = pattern.split(text)
    return [p.strip() for p in parts if p.strip()]


def _extract_table_header_and_rows(table_text: str) -> tuple[list[str], list[str]]:
    """Split formatted table text into repeating header lines and data rows."""
    lines = [line.rstrip() for line in table_text.splitlines() if line.strip()]
    if not lines:
        return [], []
    if any(line.startswith(("表格标题：", "列：")) for line in lines[:3]):
        header_lines: list[str] = []
        idx = 0
        while idx < len(lines) and (
            lines[idx].startswith("表格标题：")
            or lines[idx].startswith("列：")
        ):
            header_lines.append(lines[idx])
            idx += 1
        return header_lines, lines[idx:]
    pipe_indices = [i for i, line in enumerate(lines) if "|" in line]
    if pipe_indices:
        first_pipe = pipe_indices[0]
        sep_idx = next(
            (
                i
                for i in range(first_pipe, min(len(lines), first_pipe + 4))
                if "|" in lines[i] and "---" in lines[i]
            ),
            None,
        )
        header_end = (sep_idx + 1) if sep_idx is not None else (first_pipe + 1)
        if sep_idx is not None and header_end < len(lines):
            next_line = lines[header_end]
            if "|" in next_line and any(
                unit_hint in next_line.casefold()
                for unit_hint in ("(mm)", "(in)", "(inch)", "(°c)", "(°f)", "(kpa)", "(bar)", "(m³/h)", "(rpm)")
            ):
                header_end += 1
        return lines[:header_end], lines[header_end:]
    return [], lines


def _split_table_text_by_rows(
    table_text: str,
    *,
    target_tokens: int,
    max_tokens: int,
) -> list[str]:
    """Split a long table strictly at line boundaries, repeating headers on every continuation."""
    if count_tokens(table_text) <= max_tokens:
        return [table_text]
    header_lines, data_rows = _extract_table_header_and_rows(table_text)
    if not data_rows:
        return [table_text]
    header_prefix = "\n".join(header_lines)
    header_tokens = count_tokens(header_prefix) if header_prefix else 0
    row_budget = max(64, target_tokens - header_tokens)
    hard_limit = max(row_budget, max_tokens)

    chunks: list[str] = []
    current_rows: list[str] = []
    for row in data_rows:
        candidate_lines = ([*header_lines, *current_rows, row] if header_lines else [*current_rows, row])
        candidate_text = "\n".join(candidate_lines)
        if current_rows and count_tokens(candidate_text) > min(target_tokens, hard_limit):
            chunks.append("\n".join([*header_lines, *current_rows] if header_lines else current_rows))
            current_rows = [row]
            continue
        if not current_rows and count_tokens(candidate_text) > hard_limit:
            row_tokens = _get_tokenizer().encode(row)
            win = max(64, hard_limit - header_tokens - 16)
            for start in range(0, len(row_tokens), win):
                part = _get_tokenizer().decode(row_tokens[start : min(start + win, len(row_tokens))])
                part_lines = [*header_lines, part] if header_lines else [part]
                chunks.append("\n".join(part_lines))
            continue
        current_rows.append(row)
    if current_rows:
        chunks.append("\n".join([*header_lines, *current_rows] if header_lines else current_rows))
    return chunks or [table_text]


def _split_long_text(
    text: str,
    target_tokens: int,
    max_tokens: int,
    *,
    overlap_tokens: int = 80,
) -> list[str]:
    """Split a single long paragraph into child-sized pieces at sentence boundaries."""
    tokens = _get_tokenizer().encode(text)
    if len(tokens) <= max_tokens:
        return [text]

    sentences_list = _sentences(text)
    if len(sentences_list) <= 1:
        # Can't split nicely — force-chunk by token window
        chunks: list[str] = []
        for start in range(0, len(tokens), target_tokens - overlap_tokens):
            end = min(start + target_tokens, len(tokens))
            chunks.append(_get_tokenizer().decode(tokens[start:end]))
        return chunks

    # Greedy sentence packing
    result: list[str] = []
    buf: list[str] = []
    buf_tokens = 0
    for sent in sentences_list:
        st = count_tokens(sent)
        if buf_tokens + st > target_tokens and buf:
            result.append(" ".join(buf))
            # carry overlap: keep last sentence as context
            if overlap_tokens > 0 and len(buf) >= 1:
                last = buf[-1]
                lt = count_tokens(last)
                buf = [last] if lt < overlap_tokens * 2 else []
                buf_tokens = sum(count_tokens(s) for s in buf)
            else:
                buf = []
                buf_tokens = 0
        buf.append(sent)
        buf_tokens += st
    if buf:
        result.append(" ".join(buf))
    return result


def _split_blocks_by_physical_page(
    blocks: Sequence[tuple[str, int | None]],
    target_tokens: int,
    max_tokens: int,
    *,
    overlap_tokens: int = 80,
) -> list[tuple[str, int | None, int | None]]:
    """按物理页切分父组块序列并复用 _split_long_text。

    新建且已知页码的可引用子块严格保持单物理页（page_start == page_end == page_num），
    保留同页内 overlap 与跨页 ParentChunk 上下文，禁止跨页 overlap 或短跨页合并导致
    单页 Citation 与 content 错页。未知页（page_number=None）保持独立且输出 (None, None)，
    不与已知页混并，也不发明页码。
    """
    page_runs: list[tuple[int | None, list[str]]] = []
    for part_text, page_num in blocks:
        if page_runs and page_runs[-1][0] == page_num:
            page_runs[-1][1].append(part_text)
        else:
            page_runs.append((page_num, [part_text]))

    result: list[tuple[str, int | None, int | None]] = []
    for page_num, parts in page_runs:
        page_text = "\n\n".join(parts)
        for piece in _split_long_text(
            page_text,
            target_tokens=target_tokens,
            max_tokens=max_tokens,
            overlap_tokens=overlap_tokens,
        ):
            result.append((piece, page_num, page_num))
    return result


# ---------------------------------------------------------------------------
# Main chunker entry point
# ---------------------------------------------------------------------------


def _resolve_document_parser(
    blocks: Sequence[ParsedBlock],
    *,
    parser: str | None,
    parser_version: str | None,
) -> tuple[str, str | None]:
    if parser is not None:
        return parser, parser_version
    observed: list[tuple[str, str | None]] = [
        (b.parser, b.parser_version)
        for b in blocks
        if b.parser and b.parser != "unknown"
    ]
    if not observed:
        return "PyMuPDF", parser_version or "1.28.0"
    unique_parsers = {item[0] for item in observed}
    if len(unique_parsers) > 1:
        raise ValueError(
            f"mixed parsers in single document chunking: {sorted(unique_parsers)}"
        )
    chosen_parser = observed[0][0]
    chosen_version = parser_version
    if chosen_version is None:
        chosen_version = next((ver for _, ver in observed if ver), None)
        if chosen_parser == "PyMuPDF" and chosen_version is None:
            chosen_version = "1.28.0"
    return chosen_parser, chosen_version


def build_parent_child_chunks(
    blocks: Sequence[ParsedBlock],
    source_file: str,
    *,
    config: ChunkerConfig | None = None,
    parser: str | None = None,
    parser_version: str | None = None,
) -> tuple[list[ParentChunk], list[ChildChunk]]:
    """Group ParsedBlocks into Parent-Chunk / Child-Chunk trees.

    Strategy:
    1. Group contiguous blocks under the same parent (topic/heading).
    2. Keep BlockType.table isolated from prose/warnings when table_aware_chunking is enabled.
    3. Split each group's text into child-sized pieces per physical page.
    4. Assign ``ParentChunk`` and ``ChildChunk`` while preserving parser provenance.
    """
    cfg = config or ChunkerConfig()
    doc_id = make_document_id(source_file)
    doc_ver = make_document_version(source_file)

    # 1. Sort blocks by (page, position)
    sorted_blocks = sorted(
        blocks,
        key=lambda b: (
            b.page_number or 0,
            b.bbox[1] if b.bbox else 0,
            b.bbox[0] if b.bbox else 0,
            _score_block_order(b.block_type),
        ),
    )
    resolved_parser, resolved_parser_version = _resolve_document_parser(
        sorted_blocks,
        parser=parser,
        parser_version=parser_version,
    )

    # 2. Group into parent-level segments (split at H1/H2 boundaries, isolating tables)
    heading_stack: list[tuple[int, str]] = []
    groups: list[list[ParsedBlock]] = []
    current_group: list[ParsedBlock] = []

    for block in sorted_blocks:
        if block.block_type == BlockType.page_header or block.block_type == BlockType.page_footer:
            continue  # skip boilerplate

        if cfg.table_aware_chunking and block.block_type == BlockType.table:
            if current_group:
                groups.append(current_group)
                current_group = []
            groups.append([block])
            continue

        if block.block_type == BlockType.heading:
            # Determine heading level from text heuristics
            level = _guess_heading_level(block.text)
            # Pop deeper headings off stack
            while heading_stack and heading_stack[-1][0] >= level:
                heading_stack.pop()
            heading_stack.append((level, block.text[:80].strip()))
            # Flush previous group
            if current_group:
                groups.append(current_group)
                current_group = []
        current_group.append(block)
    if current_group:
        groups.append(current_group)

    # 3. For each group, build parent + children
    parents: list[ParentChunk] = []
    children: list[ChildChunk] = []

    for group_idx, group in enumerate(groups):
        if not group:
            continue
        is_isolated_table = (
            cfg.table_aware_chunking
            and len(group) == 1
            and group[0].block_type == BlockType.table
        )
        content_type = (
            ContentType.parameter_table if is_isolated_table else _detect_content_type(group)
        )
        section_path = group[0].section_path or ()
        section_title = group[0].section_title

        # Collect text and block-level physical pages from all non-empty blocks
        group_blocks: list[tuple[str, int | None]] = []
        fallback_pages: list[int] = []
        for b in group:
            stripped = b.text.strip()
            if stripped:
                group_blocks.append((stripped, b.page_number))
            if b.page_number is not None:
                fallback_pages.append(b.page_number)

        full_text = "\n\n".join(part for part, _ in group_blocks)
        if not full_text.strip():
            continue

        text_pages = [pg for _, pg in group_blocks if pg is not None] or fallback_pages
        page_start = min(text_pages) if text_pages else None
        page_end = max(text_pages) if text_pages else None

        parent_tokens = count_tokens(full_text)
        parent_id = make_parent_chunk_id(
            doc_id, section_path, page_start, page_end,
            full_text, strategy=cfg.strategy, version=cfg.version, group_ordinal=group_idx,
        )
        parent_hash = _content_hash(full_text)

        table_id: str | None = None
        table_columns: list[str] = []
        parent_metadata: dict[str, object] = {"group_index": group_idx}
        if is_isolated_table:
            table_block = group[0]
            table_id = str(
                table_block.metadata.get("table_id")
                or f"tbl-{_content_hash(f'{doc_id}|{page_start or 0}|{table_block.block_id}')}"
            )
            raw_cols = (
                list(table_block.table_headers)
                if table_block.table_headers
                else list(table_block.metadata.get("table_columns") or ())
            )
            table_columns = [str(col) for col in raw_cols if str(col).strip()]
            parent_metadata["block_type"] = "table"
            parent_metadata["table_id"] = table_id
            if table_columns:
                parent_metadata["table_columns"] = table_columns

        parent = ParentChunk(
            parent_chunk_id=parent_id,
            document_id=doc_id,
            document_name=source_file,
            document_version=doc_ver,
            page_start=page_start,
            page_end=page_end,
            section_path=section_path,
            section_title=section_title,
            content_type=content_type,
            content=full_text,
            token_count=parent_tokens,
            source_hash=parent_hash,
            parser=resolved_parser,
            parser_version=resolved_parser_version,
            child_chunk_ids=(),
            metadata=parent_metadata,
        )

        # Split into child-sized pieces per physical page while keeping the cross-page parent context
        if is_isolated_table:
            table_pieces = _split_table_text_by_rows(
                full_text,
                target_tokens=cfg.child_target_tokens,
                max_tokens=cfg.child_max_tokens,
            )
            child_pieces = [(piece, page_start, page_end) for piece in table_pieces]
        else:
            child_pieces = _split_blocks_by_physical_page(
                group_blocks,
                target_tokens=cfg.child_target_tokens,
                max_tokens=cfg.child_max_tokens,
                overlap_tokens=cfg.child_overlap_tokens,
            )
        child_ids: list[str] = []
        first_table_child_id: str | None = None
        for child_ord, (piece, child_page_start, child_page_end) in enumerate(child_pieces):
            pt = count_tokens(piece)
            # Build embedding text: heading breadcrumb + content
            breadcrumb = _build_heading_breadcrumb(
                section_path,
                max_depth=cfg.embedding_heading_depth,
                separator=cfg.heading_separator,
            )
            emb_content = f"{breadcrumb}\n{piece}" if breadcrumb else piece

            child_id = make_child_chunk_id(
                parent_id, child_ord, piece,
                strategy=cfg.strategy, version=cfg.version,
            )
            if is_isolated_table and first_table_child_id is None:
                first_table_child_id = child_id
            child_ids.append(child_id)

            child_metadata: dict[str, object] = {}
            if is_isolated_table and table_id is not None:
                child_metadata = {
                    "block_type": "table",
                    "table_id": table_id,
                    "table_header_chunk_id": first_table_child_id,
                }
                if table_columns:
                    child_metadata["table_columns"] = table_columns

            child = ChildChunk(
                chunk_id=child_id,
                parent_chunk_id=parent_id,
                document_id=doc_id,
                document_name=source_file,
                document_version=doc_ver,
                page_start=child_page_start,
                page_end=child_page_end,
                section_path=section_path,
                section_title=section_title,
                content_type=content_type,
                content=piece,
                embedding_content=emb_content,
                token_count=pt,
                source_hash=_content_hash(piece),
                parent_source_hash=parent_hash,
                parser=resolved_parser,
                parser_version=resolved_parser_version,
                chunking_strategy=cfg.strategy,
                chunking_version=cfg.version,
                metadata=child_metadata,
            )
            children.append(child)

        # Update parent with child IDs
        parents.append(
            ParentChunk(
                parent_chunk_id=parent.parent_chunk_id,
                document_id=parent.document_id,
                document_name=parent.document_name,
                document_version=parent.document_version,
                page_start=parent.page_start,
                page_end=parent.page_end,
                section_path=parent.section_path,
                section_title=parent.section_title,
                content_type=parent.content_type,
                content=parent.content,
                token_count=parent.token_count,
                source_hash=parent.source_hash,
                parser=parent.parser,
                parser_version=parent.parser_version,
                child_chunk_ids=tuple(child_ids),
                metadata=parent.metadata,
            )
        )

    return parents, children


def _guess_heading_level(text: str) -> int:
    """Heuristic: count leading digits/dots or estimate from content."""
    import re

    cleaned = text.strip()
    # "第5章" or "第 5 章" style
    m = re.match(r"第\s*(\d+)\s*[章节篇]", cleaned)
    if m:
        return min(int(m.group(1)), 6)
    m = re.match(r"^(\d+)[\.\s)]", cleaned)
    if m:
        return min(int(m.group(1)), 6)
    if m := re.match(r"^([一二三四五六七八九十]+)[、.]", cleaned):
        digits = {
            "一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
            "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
        }
        level = digits.get(m.group(1), 1)
        return min(level, 6)
    # Appendix / letters
    if re.match(r"^附录\s*[A-Z]", cleaned):
        return 2
    return 1  # default top-level


# ---------------------------------------------------------------------------
# PyMuPDF → ParsedBlocks converter
# ---------------------------------------------------------------------------


def pymupdf_chunks_to_blocks(
    chunks: Sequence[Any],  # DocumentChunk
    source_file: str,
) -> list[ParsedBlock]:
    """Convert existing DocumentChunk objects into ParsedBlocks.

    Each DocumentChunk becomes one or more ParsedBlocks after light
    paragraph-level splitting.
    """
    blocks: list[ParsedBlock] = []
    for idx, chunk in enumerate(chunks):
        text = chunk.text
        page = chunk.page_number
        section = chunk.section_title
        sp = (section,) if section else ()

        # Simple paragraph detection: split on double-newline
        paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]
        if not paragraphs:
            paragraphs = [text]

        for para_idx, para in enumerate(paragraphs):
            bt = BlockType.paragraph
            ct = ContentType.normal_text

            # Heading heuristic
            stripped = para.strip()
            if len(stripped) <= 120 and (
                stripped.isupper()
                or any(
                    kw in stripped
                    for kw in [
                        "章", "节", "附录", "简介", "安全", "目录",
                        "安装", "操作", "维护", "保养", "故障",
                    ]
                )
            ):
                bt = BlockType.heading
                ct = ContentType.section_heading

            # Warning
            if any(w in stripped for w in _WARNING_KEYWORDS):
                bt = BlockType.warning
                ct = ContentType.safety_warning

            blocks.append(
                ParsedBlock(
                    block_id=f"{chunk.chunk_id}-p{para_idx}",
                    block_type=bt,
                    text=stripped,
                    page_number=page,
                    section_path=sp,
                    section_title=section,
                    content_type=ct,
                    token_count=count_tokens(stripped),
                    parser="PyMuPDF",
                    parser_version="1.28.0",
                    source_file=source_file,
                    source_page=page,
                    metadata={"source_chunk_id": chunk.chunk_id},
                )
            )
    return blocks
