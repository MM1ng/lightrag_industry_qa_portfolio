"""Shared MinerU/PyMuPDF parsing core for normal ingestion and UpdateJob.

Stateless parse, ZIP extraction, layout noise filtering, colspan/rowspan table
fidelity, monotonic deadline & cancellation handling, and provenance verification.
This module never mutates DB rows or active generation pointers.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import shutil
import tempfile
import time
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from html.parser import HTMLParser
from io import BytesIO
from pathlib import Path, PurePosixPath
from typing import Any, Literal
from zipfile import BadZipFile, ZipFile

import pymupdf as fitz  # PyMuPDF

from industrial_rag import document_parser
from industrial_rag.config import Settings
from industrial_rag.mineru_client import (
    AbortCheck,
    MinerUCancelledError,
    MinerUClient,
    MinerUClientConfig,
    MinerUError,
    MinerULeaseLostError,
)
from industrial_rag.parser_models import (
    BlockType,
    ChildChunk,
    ContentType,
    ParentChunk,
    ParsedBlock,
)
from industrial_rag.structured_chunker import (
    ChunkerConfig,
    build_parent_child_chunks,
    count_tokens,
    pymupdf_chunks_to_blocks,
)

logger = logging.getLogger(__name__)

MAX_ZIP_MEMBERS = 8192
MAX_ZIP_UNCOMPRESSED_BYTES = 256 * 1024 * 1024  # 256 MiB
MAX_JSON_MEMBER_BYTES = 64 * 1024 * 1024  # 64 MiB

_LAYOUT_TYPES = frozenset({"header", "footer", "page_number"})
_WARNING_WORDS = ("警告", "小心", "危险", "注意安全", "warning", "caution", "danger")
_SPACE_RE = re.compile(r"[ \t]+")


class MinerUArchiveError(RuntimeError):
    """Structured error raised when a MinerU ZIP archive violates contract."""

    def __init__(self, error_code: str, message: str, *, detail: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.detail = detail or {}


class ParsePipelineError(RuntimeError):
    """Structured error raised when PDF parsing fails under active policy."""

    def __init__(self, error_code: str, message: str, *, stage: str = "parse") -> None:
        super().__init__(message)
        self.error_code = error_code
        self.stage = stage


def normalize_text(text: str) -> str:
    """Deterministic Unicode/newline/whitespace normalization without changing numbers/units."""
    value = unicodedata.normalize("NFC", text or "")
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    lines = [_SPACE_RE.sub(" ", line).rstrip() for line in value.split("\n")]
    out: list[str] = []
    blank = 0
    for line in lines:
        if not line.strip():
            blank += 1
            if blank == 1:
                out.append("")
        else:
            blank = 0
            out.append(line)
    return "\n".join(out).strip()


def get_pdf_physical_page_count(pdf_path: Path) -> int:
    """Read local PDF physical page count via PyMuPDF."""
    doc = fitz.open(str(pdf_path))
    try:
        count = len(doc)
    finally:
        doc.close()
    if count <= 0:
        raise ParsePipelineError(
            "PDF_INVALID_PAGE_COUNT",
            "PDF file contains zero physical pages",
            stage="preflight",
        )
    return count


def _extract_caption_text(raw: Any) -> str | None:
    if raw is None:
        return None
    if isinstance(raw, str):
        cleaned = normalize_text(raw)
        return cleaned or None
    if isinstance(raw, dict):
        return _extract_caption_text(raw.get("content") or raw.get("text"))
    if isinstance(raw, list):
        parts: list[str] = []
        for entry in raw:
            val = _extract_caption_text(entry)
            if val:
                parts.append(val)
        return " ".join(parts) if parts else None
    return None


@dataclass(frozen=True, slots=True)
class _Cell:
    text: str
    rowspan: int
    colspan: int


class _TableHTMLParser(HTMLParser):
    """Minimal deterministic HTML table parser preserving rowspan and colspan."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[list[_Cell]] = []
        self._row: list[_Cell] | None = None
        self._cell_text: list[str] = []
        self._cell_attrs: dict[str, str] = {}
        self._in_cell = False
        self._in_table = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {key: (value or "") for key, value in attrs}
        if tag == "table":
            self._in_table = True
        elif tag == "tr" and self._in_table:
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._in_cell = True
            self._cell_text = []
            self._cell_attrs = attr_map

    def handle_endtag(self, tag: str) -> None:
        if tag in ("td", "th") and self._in_cell:
            text = " ".join("".join(self._cell_text).split()).strip()
            try:
                rowspan = int(self._cell_attrs.get("rowspan", "1") or "1")
            except ValueError:
                rowspan = 1
            try:
                colspan = int(self._cell_attrs.get("colspan", "1") or "1")
            except ValueError:
                colspan = 1
            if self._row is not None:
                self._row.append(_Cell(text, max(1, rowspan), max(1, colspan)))
            self._in_cell = False
        elif tag == "tr" and self._row is not None:
            self.rows.append(self._row)
            self._row = None

    def handle_data(self, data: str) -> None:
        if self._in_cell:
            self._cell_text.append(data)


def _expand_html_table_grid(rows: list[list[_Cell]]) -> tuple[list[list[str]], list[bool]]:
    """Expand HTML colspan/rowspan into a rectangular 2D grid + per-row full-span banner flags."""
    grid: list[list[str]] = []
    pending_spans: dict[tuple[int, int], str] = {}
    is_banner: list[bool] = []

    for r_idx, raw_row in enumerate(rows):
        row_cells: dict[int, str] = {}
        c_idx = 0
        non_empty_source_cells = 0
        total_raw_colspan = 0
        for cell in raw_row:
            while (r_idx, c_idx) in pending_spans:
                row_cells[c_idx] = pending_spans.pop((r_idx, c_idx))
                c_idx += 1
            non_empty_source_cells += 1
            total_raw_colspan += cell.colspan
            for dc in range(cell.colspan):
                for dr in range(cell.rowspan):
                    if dr == 0:
                        row_cells[c_idx + dc] = cell.text if dc == 0 else ""
                    else:
                        pending_spans[(r_idx + dr, c_idx + dc)] = cell.text if dc == 0 else ""
            c_idx += cell.colspan
        while (r_idx, c_idx) in pending_spans:
            row_cells[c_idx] = pending_spans.pop((r_idx, c_idx))
            c_idx += 1
        width = max(row_cells) + 1 if row_cells else 0
        grid.append([row_cells.get(i, "") for i in range(width)])
        is_banner.append(non_empty_source_cells == 1 and total_raw_colspan > 1)

    max_cols = max((len(r) for r in grid), default=0)
    for r in grid:
        if len(r) < max_cols:
            r.extend([""] * (max_cols - len(r)))
    for i, raw_row in enumerate(rows):
        if is_banner[i] and sum(cell.colspan for cell in raw_row) < max_cols:
            is_banner[i] = False
    return grid, is_banner


def table_html_to_structured_text(
    raw_html: str,
    caption: str | None = None,
) -> tuple[str, tuple[str, ...]]:
    """Convert MinerU HTML table to deterministic structured text + column header tuple."""
    parser = _TableHTMLParser()
    try:
        parser.feed(raw_html or "")
    except Exception:
        text = normalize_text(re.sub(r"<[^>]+>", " ", raw_html or ""))
        return text, ()
    if not parser.rows:
        text = normalize_text(re.sub(r"<[^>]+>", " ", raw_html or ""))
        return text, ()

    grid, is_banner = _expand_html_table_grid(parser.rows)
    if not grid:
        return "", ()

    lines: list[str] = []
    cap = normalize_text(caption) if caption else ""
    banner_titles: list[str] = []
    start_row = 0
    while start_row < len(grid) and start_row < len(is_banner) and is_banner[start_row] and len(grid) > 1:
        banner_text = normalize_text(" ".join(cell for cell in grid[start_row] if cell))
        if banner_text:
            banner_titles.append(banner_text)
        start_row += 1

    title_parts = [p for p in (cap, *banner_titles) if p]
    if title_parts:
        lines.append("表格标题：" + " - ".join(title_parts))

    header_row = grid[start_row] if start_row < len(grid) else []
    columns = tuple(col.strip() for col in header_row if col.strip())
    if header_row:
        lines.append("列：" + " | ".join(header_row))
    for idx, row in enumerate(grid[start_row + 1 :], start=1):
        lines.append(f"行{idx}：" + " | ".join(row))
    return "\n".join(lines), columns


def _parse_markdown_table_headers(md_text: str) -> tuple[str, tuple[str, ...]]:
    """Extract column headers (merging unit sub-header rows when present) while keeping verbatim table text."""
    cleaned = normalize_text(md_text)
    lines = [line.strip() for line in cleaned.splitlines() if "|" in line]
    if not lines:
        return cleaned, ()
    split_rows = [
        [cell.strip() for cell in line.strip("|").split("|")]
        for line in lines
    ]
    sep_idx = next(
        (idx for idx, line in enumerate(lines[:4]) if "---" in line),
        None,
    )
    if sep_idx is not None and sep_idx >= 1:
        top_cols = split_rows[0]
        next_idx = sep_idx + 1
        if next_idx < len(split_rows) and len(split_rows[next_idx]) == len(top_cols):
            sub_row = split_rows[next_idx]
            if any("(" in cell and ")" in cell for cell in sub_row):
                merged = tuple(
                    f"{top} {sub}".strip() if sub and sub != top else top
                    for top, sub in zip(top_cols, sub_row, strict=False)
                )
                return cleaned, merged
        return cleaned, tuple(c for c in top_cols if c)
    return cleaned, tuple(c for c in split_rows[0] if c)


@dataclass(frozen=True, slots=True)
class MinerUZipExtraction:
    source_format: Literal["structured_content", "content_list"]
    items: tuple[dict[str, Any], ...]
    physical_page_count: int | None
    seen_page_numbers: tuple[int, ...]
    blank_pages: tuple[int, ...] = ()


def _validate_zip_member_safety(archive: ZipFile) -> list[str]:
    infos = archive.infolist()
    if len(infos) > MAX_ZIP_MEMBERS:
        raise MinerUArchiveError(
            "MINERU_ARCHIVE_UNSAFE",
            f"ZIP archive has too many members ({len(infos)})",
        )
    total_size = 0
    safe_names: list[str] = []
    for info in infos:
        normalized = info.filename.replace("\\", "/")
        pure = PurePosixPath(normalized)
        if normalized.startswith("/") or ".." in pure.parts or (len(normalized) >= 2 and normalized[1] == ":"):
            raise MinerUArchiveError(
                "MINERU_ARCHIVE_UNSAFE",
                f"ZIP archive contains unsafe member path: {info.filename}",
            )
        total_size += max(0, int(info.file_size))
        if total_size > MAX_ZIP_UNCOMPRESSED_BYTES:
            raise MinerUArchiveError(
                "MINERU_ARCHIVE_UNSAFE",
                "ZIP archive uncompressed size exceeds limit",
            )
        if not normalized.startswith("__MACOSX/"):
            safe_names.append(info.filename)
    return safe_names


def _validate_page_idx(raw_page_idx: Any, *, pdf_page_count: int | None) -> int:
    if isinstance(raw_page_idx, bool) or not isinstance(raw_page_idx, int) or raw_page_idx < 0:
        raise MinerUArchiveError(
            "MINERU_INVALID_PAGE_INDEX",
            f"MinerU page_idx was invalid: {raw_page_idx!r}",
        )
    if pdf_page_count is not None and raw_page_idx >= pdf_page_count:
        raise MinerUArchiveError(
            "MINERU_INVALID_PAGE_INDEX",
            f"MinerU page_idx {raw_page_idx} exceeds PDF physical pages ({pdf_page_count})",
        )
    return raw_page_idx


def _parse_structured_content(
    raw_bytes: bytes,
    *,
    pdf_page_count: int | None,
) -> MinerUZipExtraction:
    if len(raw_bytes) > MAX_JSON_MEMBER_BYTES:
        raise MinerUArchiveError(
            "MINERU_STRUCTURED_CONTENT_CORRUPT",
            "structured_content.json exceeds maximum allowed size",
        )
    try:
        payload = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise MinerUArchiveError(
            "MINERU_STRUCTURED_CONTENT_CORRUPT",
            "structured_content.json is invalid JSON",
        ) from exc

    if not isinstance(payload, dict) or not isinstance(payload.get("pages"), list):
        raise MinerUArchiveError(
            "MINERU_STRUCTURED_CONTENT_CORRUPT",
            "structured_content.json missing 'pages' list",
        )
    pages_raw = payload["pages"]
    if pdf_page_count is not None and len(pages_raw) > pdf_page_count:
        raise MinerUArchiveError(
            "MINERU_PAGE_COUNT_MISMATCH",
            f"structured_content.json page count ({len(pages_raw)}) exceeds PDF pages ({pdf_page_count})",
        )

    seen_indices: set[int] = set()
    normalized_items: list[dict[str, Any]] = []
    blank_pages: list[int] = []
    for page_obj in pages_raw:
        if not isinstance(page_obj, dict):
            raise MinerUArchiveError(
                "MINERU_STRUCTURED_CONTENT_CORRUPT",
                "structured_content.json page entry is not an object",
            )
        page_idx = _validate_page_idx(page_obj.get("page_idx"), pdf_page_count=pdf_page_count)
        if page_idx in seen_indices:
            raise MinerUArchiveError(
                "MINERU_PAGE_COUNT_MISMATCH",
                f"duplicate page_idx in structured_content.json: {page_idx}",
            )
        seen_indices.add(page_idx)
        blocks = page_obj.get("blocks")
        if blocks is None:
            blocks = []
        if not isinstance(blocks, list):
            raise MinerUArchiveError(
                "MINERU_STRUCTURED_CONTENT_CORRUPT",
                "structured_content.json page blocks must be a list",
            )
        if not blocks:
            blank_pages.append(page_idx + 1)
        for blk in blocks:
            if not isinstance(blk, dict):
                raise MinerUArchiveError(
                    "MINERU_STRUCTURED_CONTENT_CORRUPT",
                    "structured_content.json block is not an object",
                )
            normalized = dict(blk)
            normalized["page_idx"] = page_idx
            normalized_items.append(normalized)

    return MinerUZipExtraction(
        source_format="structured_content",
        items=tuple(normalized_items),
        physical_page_count=pdf_page_count,
        seen_page_numbers=tuple(sorted(i + 1 for i in seen_indices)),
        blank_pages=tuple(sorted(blank_pages)),
    )


def _parse_content_list(
    raw_bytes: bytes,
    *,
    pdf_page_count: int | None,
) -> MinerUZipExtraction:
    if len(raw_bytes) > MAX_JSON_MEMBER_BYTES:
        raise MinerUArchiveError(
            "MINERU_CONTENT_LIST_CORRUPT",
            "content_list.json exceeds maximum allowed size",
        )
    try:
        raw_items = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise MinerUArchiveError(
            "MINERU_CONTENT_LIST_CORRUPT",
            "content_list.json is invalid JSON",
        ) from exc

    if not isinstance(raw_items, list):
        raise MinerUArchiveError(
            "MINERU_CONTENT_LIST_CORRUPT",
            "content_list.json was not a JSON array",
        )

    normalized_items: list[dict[str, Any]] = []
    seen_indices: set[int] = set()
    for item in raw_items:
        if not isinstance(item, dict):
            raise MinerUArchiveError(
                "MINERU_CONTENT_LIST_CORRUPT",
                "content_list.json item was not an object",
            )
        page_idx = _validate_page_idx(item.get("page_idx"), pdf_page_count=pdf_page_count)
        seen_indices.add(page_idx)
        normalized_items.append(dict(item))

    if pdf_page_count is not None:
        blank_pages = tuple(
            pg for pg in range(1, pdf_page_count + 1) if (pg - 1) not in seen_indices
        )
    else:
        blank_pages = ()

    return MinerUZipExtraction(
        source_format="content_list",
        items=tuple(normalized_items),
        physical_page_count=pdf_page_count,
        seen_page_numbers=tuple(sorted(i + 1 for i in seen_indices)),
        blank_pages=blank_pages,
    )


def extract_mineru_zip(
    payload: bytes,
    *,
    pdf_page_count: int | None = None,
) -> MinerUZipExtraction:
    """Extract MinerU archive payload enforcing structured_content.json > *_content_list.json.

    If structured_content.json is present and corrupt, raises MINERU_STRUCTURED_CONTENT_CORRUPT
    without falling back to *_content_list.json.
    """
    try:
        with ZipFile(BytesIO(payload)) as archive:
            safe_names = _validate_zip_member_safety(archive)
            structured_names = [
                name
                for name in safe_names
                if PurePosixPath(name.replace("\\", "/")).name == "structured_content.json"
            ]
            content_list_names = [
                name
                for name in safe_names
                if (
                    PurePosixPath(name.replace("\\", "/")).name.endswith("_content_list.json")
                    or PurePosixPath(name.replace("\\", "/")).name == "content_list.json"
                )
            ]
            if len(structured_names) > 1 or len(content_list_names) > 1:
                raise MinerUArchiveError(
                    "MINERU_ARCHIVE_DUPLICATE_MEMBER",
                    "MinerU ZIP contains duplicate structured_content.json or content_list.json",
                )
            if len(structured_names) == 1:
                raw_bytes = archive.read(structured_names[0])
                return _parse_structured_content(raw_bytes, pdf_page_count=pdf_page_count)
            if len(content_list_names) == 1:
                raw_bytes = archive.read(content_list_names[0])
                return _parse_content_list(raw_bytes, pdf_page_count=pdf_page_count)
            raise MinerUArchiveError(
                "MINERU_ARCHIVE_MISSING_PAYLOAD",
                "MinerU result archive did not contain structured_content.json or content_list.json",
            )
    except MinerUArchiveError:
        raise
    except (BadZipFile, KeyError, OSError) as exc:
        raise MinerUArchiveError(
            "MINERU_ARCHIVE_UNSAFE",
            "MinerU result archive was invalid",
        ) from exc


# ---------------------------------------------------------------------------
# Block policy & ParsedBlock builder
# ---------------------------------------------------------------------------


def _raw_block_text(item: dict[str, Any]) -> str:
    btype = str(item.get("type") or "text")
    if btype == "table":
        return str(item.get("table_body") or item.get("content") or item.get("text") or "")
    if btype == "image":
        return str(
            _extract_caption_text(item.get("image_caption"))
            or _extract_caption_text(item.get("captions"))
            or item.get("content")
            or item.get("text")
            or ""
        )
    return str(
        item.get("content")
        or item.get("text")
        or item.get("table_body")
        or item.get("equation_latex")
        or ""
    )


def _classify_item(item: dict[str, Any], raw_text: str) -> tuple[BlockType, ContentType]:
    btype = str(item.get("type") or "text")
    norm = normalize_text(raw_text)
    if btype == "table":
        return BlockType.table, ContentType.parameter_table
    if btype == "image":
        return BlockType.image, ContentType.image_caption
    if any(word in norm.casefold() for word in _WARNING_WORDS):
        return BlockType.warning, ContentType.safety_warning
    if btype in {"doc_title", "title"}:
        return BlockType.heading, ContentType.section_heading
    level = item.get("level") if item.get("level") is not None else item.get("text_level")
    if btype == "paragraph_title":
        if level in (None, 1):
            return BlockType.heading, ContentType.section_heading
        if level == 2 and len(norm) <= 40 and not norm.endswith(("：", ":")):
            return BlockType.heading, ContentType.section_heading
    if level == 1:
        return BlockType.heading, ContentType.section_heading
    if level == 2 and len(norm) <= 40 and not norm.endswith(("：", ":")) and not norm.startswith(
        ("-", "•", "○", "●")
    ):
        return BlockType.heading, ContentType.section_heading
    return BlockType.paragraph, ContentType.normal_text


def _page_footnote_repeat_pages(items: Sequence[dict[str, Any]]) -> dict[str, set[int]]:
    repeat: dict[str, set[int]] = {}
    for item in items:
        if item.get("type") != "page_footnote":
            continue
        text = normalize_text(_raw_block_text(item))
        if text:
            repeat.setdefault(text, set()).add(int(item["page_idx"]) + 1)
    return repeat


@dataclass
class MinerUBlockPolicy:
    """Deterministic filtering & table fidelity policy over normalized MinerU items."""

    document_name: str
    items: tuple[dict[str, Any], ...]
    physical_page_count: int | None = None
    repeat_footnote_pages: int = 3
    audit: list[dict[str, Any]] = field(default_factory=list)
    blank_pages: list[int] = field(default_factory=list)

    def clean_pages(self) -> list[dict[str, Any]]:
        footnote_repeat = _page_footnote_repeat_pages(self.items)
        by_page: dict[int, list[dict[str, Any]]] = {}
        seen_pages: set[int] = set()
        audit: list[dict[str, Any]] = []

        for item in self.items:
            page_idx = int(item["page_idx"])
            page_number = page_idx + 1
            seen_pages.add(page_number)
            btype = str(item.get("type") or "text")
            raw_text = _raw_block_text(item)
            digest = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()[:16]

            def record_filtered(
                reason: str,
                *,
                pg: int = page_number,
                bt: str = btype,
                dig: str = digest,
            ) -> None:
                audit.append(
                    {
                        "page_number": pg,
                        "block_type": bt,
                        "block_hash": dig,
                        "filter_reason": reason,
                    }
                )

            if btype in _LAYOUT_TYPES:
                record_filtered("page_layout_boilerplate")
                continue
            if btype == "page_footnote":
                norm = normalize_text(raw_text)
                if norm and len(footnote_repeat.get(norm, set())) >= self.repeat_footnote_pages:
                    record_filtered("repeated_page_footnote_layout")
                    continue
            if btype == "image":
                cap = (
                    _extract_caption_text(item.get("image_caption"))
                    or _extract_caption_text(item.get("captions"))
                )
                if not cap:
                    record_filtered("image_without_text")
                    continue
                raw_text = cap
            if btype == "table" and not normalize_text(raw_text):
                record_filtered("table_without_text_body")
                continue
            if not normalize_text(raw_text):
                record_filtered("empty_block")
                continue

            block_type, content_type = _classify_item(item, raw_text)
            by_page.setdefault(page_number, []).append(
                {
                    "item": item,
                    "page_number": page_number,
                    "raw_text": raw_text,
                    "block_type": block_type,
                    "content_type": content_type,
                    "digest": digest,
                }
            )

        pages: list[dict[str, Any]] = []
        for page_number in sorted(by_page):
            blocks = sorted(
                by_page[page_number],
                key=lambda b: (
                    float((b["item"].get("bbox") or [0, 0, 0, 0])[1] or 0),
                    float((b["item"].get("bbox") or [0, 0, 0, 0])[0] or 0),
                ),
            )
            markdown_parts: list[str] = []
            for block in blocks:
                if block["block_type"] == BlockType.table:
                    caption = _extract_caption_text(
                        block["item"].get("captions") or block["item"].get("table_caption")
                    )
                    raw_body = str(block["raw_text"])
                    if "<table" in raw_body.casefold():
                        table_text, columns = table_html_to_structured_text(raw_body, caption=caption)
                        block["raw_html"] = raw_body
                    else:
                        table_text, columns = _parse_markdown_table_headers(raw_body)
                        if caption:
                            table_text = f"表格标题：{caption}\n{table_text}"
                    block["embedding_text"] = table_text
                    block["table_columns"] = columns
                    block["table_caption"] = caption
                    markdown_parts.append(table_text)
                else:
                    markdown_parts.append(normalize_text(block["raw_text"]))
            pages.append(
                {
                    "page_number": page_number,
                    "markdown": "\n\n".join(markdown_parts),
                    "blocks": blocks,
                }
            )

        if self.physical_page_count is not None:
            all_pages = set(range(1, self.physical_page_count + 1))
        else:
            all_pages = seen_pages
        self.blank_pages = sorted(all_pages - set(by_page.keys()))
        self.audit = audit
        if not any(page.get("blocks") for page in pages):
            raise MinerUArchiveError(
                "MINERU_EMPTY_EXTRACTION",
                "MinerU archive contained zero readable blocks after layout filtering",
            )
        return pages


def blocks_from_mineru_extraction(
    extraction: MinerUZipExtraction,
    source_file: str,
    *,
    parser_name: str = "mineru_online",
    parser_version: str = "mineru-v4-structured",
) -> tuple[list[ParsedBlock], MinerUBlockPolicy]:
    """Convert validated MinerUZipExtraction into structured ParsedBlocks."""
    policy = MinerUBlockPolicy(
        document_name=source_file,
        items=extraction.items,
        physical_page_count=extraction.physical_page_count,
    )
    pages = policy.clean_pages()
    blocks: list[ParsedBlock] = []
    current_headings: list[tuple[int, str]] = []
    ordinal = 0

    for page in pages:
        page_number = int(page["page_number"])
        for raw in page.get("blocks", []):
            ordinal += 1
            block_type = raw["block_type"]
            raw_bbox = raw["item"].get("bbox")
            bbox: tuple[float, float, float, float] | None = None
            if isinstance(raw_bbox, (list, tuple)) and len(raw_bbox) == 4:
                try:
                    bbox = tuple(float(x) for x in raw_bbox)  # type: ignore[assignment]
                except (TypeError, ValueError):
                    bbox = None

            if block_type == BlockType.heading:
                heading_text = normalize_text(raw["raw_text"])
                raw_lvl = raw["item"].get("level") or raw["item"].get("text_level") or 1
                try:
                    lvl = max(1, min(int(raw_lvl), 6))
                except (TypeError, ValueError):
                    lvl = 1
                while current_headings and current_headings[-1][0] >= lvl:
                    current_headings.pop()
                current_headings.append((lvl, heading_text[:80]))

            section_path = tuple(title for _, title in current_headings[:5])
            section_title = section_path[-1] if section_path else None
            metadata: dict[str, object] = {
                "mineru_block_hash": raw["digest"],
                "zip_source_format": extraction.source_format,
            }
            table_headers: tuple[str, ...] = ()
            table_caption: str | None = None
            if block_type == BlockType.table:
                text = raw["embedding_text"]
                table_headers = tuple(raw.get("table_columns") or ())
                table_caption = raw.get("table_caption")
                metadata["table_columns"] = list(table_headers)
                if "raw_html" in raw:
                    metadata["raw_html"] = raw["raw_html"]
            else:
                text = normalize_text(raw["raw_text"])

            blocks.append(
                ParsedBlock(
                    block_id=f"mineru-{page_number:03d}-{ordinal:04d}",
                    block_type=block_type,
                    text=text,
                    page_number=page_number,
                    section_path=section_path,
                    section_title=section_title,
                    bbox=bbox,
                    content_type=raw["content_type"],
                    token_count=count_tokens(text),
                    table_headers=table_headers,
                    table_caption=table_caption,
                    parser=parser_name,
                    parser_version=parser_version,
                    source_file=source_file,
                    source_page=page_number,
                    metadata=metadata,
                )
            )
    return blocks, policy


# ---------------------------------------------------------------------------
# Parse policy & shared document parsing orchestrator
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ParsePolicy:
    """Explicit execution contract for parsing one document."""

    parser_pipeline: str = "pymupdf_v1"  # pymupdf_v1 | mineru_structured_v1
    strict_parser_policy: str = "allow_fallback"  # allow_fallback | mineru_only
    fallback_to_pymupdf: bool = True

    @property
    def wants_mineru(self) -> bool:
        return self.parser_pipeline in {"mineru_structured_v1", "mineru", "MinerU", "mineru_online"}

    @property
    def is_strict_mineru(self) -> bool:
        return self.strict_parser_policy == "mineru_only"

    @property
    def effective_allow_fallback(self) -> bool:
        if self.is_strict_mineru:
            return False
        return bool(self.fallback_to_pymupdf)


@dataclass(frozen=True, slots=True)
class UnifiedParseResult:
    parents: tuple[ParentChunk, ...]
    children: tuple[ChildChunk, ...]
    provenance: dict[str, Any]
    page_count: int


def parse_mineru_zip_to_chunks(
    payload: bytes,
    *,
    source_file: str,
    pdf_page_count: int | None,
    chunker_config: ChunkerConfig | None = None,
    parser_name: str = "mineru_online",
    parser_version: str = "mineru-v4-structured",
) -> tuple[list[ParentChunk], list[ChildChunk], MinerUZipExtraction, MinerUBlockPolicy]:
    """Offline pure-function pipeline: MinerU ZIP bytes -> verified Parent/Child chunks."""
    extraction = extract_mineru_zip(payload, pdf_page_count=pdf_page_count)
    blocks, policy = blocks_from_mineru_extraction(
        extraction,
        source_file,
        parser_name=parser_name,
        parser_version=parser_version,
    )
    cfg = chunker_config or ChunkerConfig(strategy="mineru-structured-v1", version="1.0.0")
    if cfg.strategy == "mineru-structured-rows":
        from industrial_rag.services.mineru_row_chunker import build_mineru_row_chunks

        parents, children = build_mineru_row_chunks(
            blocks,
            source_file,
            config=cfg,
            parser=parser_name,
            parser_version=parser_version,
        )
    else:
        parents, children = build_parent_child_chunks(
            blocks,
            source_file,
            config=cfg,
            parser=parser_name,
            parser_version=parser_version,
        )
    if not children:
        raise MinerUArchiveError(
            "MINERU_EMPTY_EXTRACTION",
            "MinerU extraction generated zero child chunks",
        )
    if pdf_page_count is not None:
        for child in children:
            if (
                child.page_start is None
                or child.page_end is None
                or child.page_start < 1
                or child.page_end < child.page_start
                or child.page_end > pdf_page_count
                or child.page_start != child.page_end
            ):
                raise MinerUArchiveError(
                    "MINERU_INVALID_PAGE_INDEX",
                    f"ChildChunk {child.chunk_id} has invalid physical page ({child.page_start}, {child.page_end}) vs pdf_page_count={pdf_page_count}",
                )
    return parents, children, extraction, policy


def _validate_pdf_children_pages(children: Sequence[ChildChunk], pdf_page_count: int) -> None:
    if not children:
        raise ParsePipelineError("PDF_EMPTY_CHUNKS", "No child chunks produced", stage="chunk")
    for child in children:
        if (
            child.page_start is None
            or child.page_end is None
            or child.page_start < 1
            or child.page_start != child.page_end
            or child.page_end > pdf_page_count
        ):
            raise ParsePipelineError(
                "PDF_PAGE_MISSING",
                f"PDF ChildChunk {child.chunk_id} must anchor to a valid physical page 1..{pdf_page_count}, got ({child.page_start}, {child.page_end})",
                stage="chunk",
            )


def _sha256_child_records(children: Sequence[ChildChunk]) -> str:
    payload = "\n".join(
        json.dumps(child.to_dict(), ensure_ascii=False, sort_keys=True, default=str)
        for child in children
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def write_parsed_artifacts(
    out_dir: Path,
    *,
    document_id: str,
    source_pdf_sha256: str,
    parents: Sequence[ParentChunk],
    children: Sequence[ChildChunk],
    provenance: dict[str, Any],
) -> dict[str, Any]:
    """Write ParentChunk/ChildChunk JSONL + parse_provenance.json atomically to out_dir."""
    out_dir.mkdir(parents=True, exist_ok=True)
    parent_path = out_dir / "parent_chunks.jsonl"
    with parent_path.open("w", encoding="utf-8", newline="\n") as f:
        for p in parents:
            _ct = p.content_type
            ct_value = (
                _ct.value
                if hasattr(_ct, "value")
                else str(_ct)
                if not isinstance(_ct, str)
                else _ct
            )
            obj = {
                "parent_chunk_id": p.parent_chunk_id,
                "document_id": p.document_id,
                "document_name": p.document_name,
                "page_start": p.page_start,
                "page_end": p.page_end,
                "section_path": list(p.section_path),
                "section_title": p.section_title,
                "content_type": ct_value,
                "content": p.content,
                "token_count": p.token_count,
                "source_hash": p.source_hash,
                "parser": p.parser,
                "parser_version": p.parser_version,
                "child_chunk_ids": list(p.child_chunk_ids),
            }
            f.write(json.dumps(obj, ensure_ascii=False, sort_keys=True) + "\n")

    child_path = out_dir / "child_chunks.jsonl"
    with child_path.open("w", encoding="utf-8", newline="\n") as f:
        for c in children:
            d = c.to_dict() if hasattr(c, "to_dict") else dict(c.__dict__)
            f.write(
                json.dumps(
                    {
                        k: (v.value if hasattr(v, "value") else v)
                        for k, v in d.items()
                        if not k.startswith("_")
                    },
                    ensure_ascii=False,
                    sort_keys=True,
                    default=str,
                )
                + "\n"
            )

    full_provenance = {
        "provenance_schema_version": 1,
        "document_id": document_id,
        "source_pdf_sha256": source_pdf_sha256,
        **provenance,
        "parent_chunk_count": len(parents),
        "child_chunk_count": len(children),
        "child_chunks_sha256": _sha256_child_records(children),
    }
    (out_dir / "parse_provenance.json").write_text(
        json.dumps(full_provenance, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    return full_provenance


def verify_parsed_directory_provenance(
    parsed_dir: Path,
    children: Sequence[ChildChunk],
    *,
    require_provenance_for_non_pymupdf: bool = True,
    forbid_strict_mineru_direct_activation: bool = False,
    expected_document_id: str | None = None,
    expected_file_hash: str | None = None,
) -> dict[str, Any] | None:
    """Verify parse_provenance.json matches the exact loaded ChildChunks and policy guards."""
    prov_path = parsed_dir / "parse_provenance.json"
    if not prov_path.is_file():
        has_non_pymupdf = any(
            (child.parser != "PyMuPDF")
            or ("mineru" in str(child.chunking_strategy).casefold())
            or ("mineru" in str(child.chunk_id).casefold())
            for child in children
        )
        if require_provenance_for_non_pymupdf and has_non_pymupdf:
            raise ParsePipelineError(
                "PROVENANCE_MISSING",
                "Parsed artifact uses non-PyMuPDF/new-format chunks without parse_provenance.json",
                stage="verify",
            )
        return None
    try:
        prov = json.loads(prov_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ParsePipelineError(
            "PROVENANCE_CORRUPT",
            "parse_provenance.json is unreadable",
            stage="verify",
        ) from exc
    if not isinstance(prov, dict) or prov.get("provenance_schema_version") != 1:
        raise ParsePipelineError(
            "PROVENANCE_CORRUPT",
            "parse_provenance.json has unsupported schema",
            stage="verify",
        )
    if forbid_strict_mineru_direct_activation and prov.get("strict_parser_policy") == "mineru_only":
        raise ParsePipelineError(
            "STRICT_CANDIDATE_REQUIRES_UPDATE_JOB",
            "Strict MinerU candidate artifacts cannot be directly activated by IndexService",
            stage="verify",
        )
    if expected_document_id and prov.get("document_id") != expected_document_id:
        raise ParsePipelineError(
            "PROVENANCE_MISMATCH",
            "parse_provenance.json document_id mismatch",
            stage="verify",
        )
    if expected_file_hash and prov.get("source_pdf_sha256") != expected_file_hash:
        raise ParsePipelineError(
            "PROVENANCE_MISMATCH",
            "parse_provenance.json source_pdf_sha256 mismatch",
            stage="verify",
        )
    if int(prov.get("child_chunk_count", -1)) != len(children):
        raise ParsePipelineError(
            "PROVENANCE_MISMATCH",
            "parse_provenance.json child_chunk_count does not match loaded chunks",
            stage="verify",
        )
    if prov.get("child_chunks_sha256") != _sha256_child_records(children):
        raise ParsePipelineError(
            "PROVENANCE_MISMATCH",
            "parse_provenance.json child_chunks_sha256 does not match loaded chunks",
            stage="verify",
        )
    expected_parser = str(prov.get("parser_used") or "")
    if not expected_parser or any(child.parser != expected_parser for child in children):
        raise ParsePipelineError(
            "PROVENANCE_MISMATCH",
            "ChildChunk parser does not match parse_provenance.json parser_used",
            stage="verify",
        )
    return prov


async def _run_mineru_once(
    *,
    pdf_path: Path,
    source_file: str,
    file_hash: str,
    pdf_page_count: int,
    settings: Settings,
    tmp_work_dir: Path,
    raw_archive_dir: Path | None = None,
    chunker_config: ChunkerConfig | None = None,
    mineru_client_factory: Callable[[MinerUClientConfig], MinerUClient] | None = None,
    cancel_event: asyncio.Event | None = None,
    abort_check: AbortCheck | None = None,
    clock: Callable[[], float] | None = None,
) -> tuple[list[ParentChunk], list[ChildChunk], MinerUZipExtraction, MinerUBlockPolicy]:
    if not settings.mineru_api_key or not settings.mineru_api_base_url:
        raise ParsePipelineError(
            "MINERU_CONFIG_INVALID",
            "MinerU API key or base URL is not configured",
            stage="preflight",
        )
    now_fn = clock or time.monotonic
    deadline = now_fn() + float(settings.mineru_task_timeout)
    client_cfg = MinerUClientConfig(
        api_base_url=settings.mineru_api_base_url,
        api_key=settings.mineru_api_key,
        api_version=settings.mineru_api_version,  # type: ignore[arg-type]
        request_timeout=float(settings.mineru_request_timeout),
        task_timeout=float(settings.mineru_task_timeout),
        poll_interval=float(settings.mineru_poll_interval),
        max_retries=int(settings.mineru_max_retries),
    )
    client = (
        mineru_client_factory(client_cfg)
        if mineru_client_factory is not None
        else MinerUClient(client_cfg, clock=now_fn)
    )
    started = now_fn()
    async with client:
        resp = await client.batch_upload_and_download(
            pdf_path,
            output_dir=tmp_work_dir,
            file_hash=file_hash,
            deadline=deadline,
            cancel_event=cancel_event,
            abort_check=abort_check,
        )
    elapsed_ms = round((now_fn() - started) * 1000)
    if not resp.raw_zip_path or not resp.raw_zip_path.is_file():
        raise ParsePipelineError(
            resp.error_code or "MINERU_ARCHIVE_MISSING_PAYLOAD",
            f"MinerU did not yield an archive (elapsed_ms={elapsed_ms})",
            stage="download",
        )
    if raw_archive_dir is not None:
        try:
            raw_archive_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(resp.raw_zip_path, raw_archive_dir / f"{file_hash[:16]}.zip")
        except OSError as exc:
            logger.warning("Failed to archive raw MinerU ZIP for %s: %s", source_file, exc)
    raw_bytes = resp.raw_zip_path.read_bytes()
    return parse_mineru_zip_to_chunks(
        raw_bytes,
        source_file=source_file,
        pdf_page_count=pdf_page_count,
        chunker_config=chunker_config,
    )


async def parse_pdf_with_policy(
    *,
    pdf_path: Path,
    source_file: str,
    file_hash: str,
    settings: Settings,
    policy: ParsePolicy,
    staging_dir: Path,
    chunker_config: ChunkerConfig | None = None,
    mineru_client_factory: Callable[[MinerUClientConfig], MinerUClient] | None = None,
    cancel_event: asyncio.Event | None = None,
    abort_check: AbortCheck | None = None,
    clock: Callable[[], float] | None = None,
) -> UnifiedParseResult:
    """Shared parse orchestrator respecting strict/fallback policy, deadline, cancel, and lease."""
    pdf_page_count = get_pdf_physical_page_count(pdf_path)

    async def _check_cancel_before_stage() -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise ParsePipelineError("MINERU_JOB_CANCELLED", "Parsing job was cancelled", stage="cancel")
        if abort_check is not None:
            res = abort_check()
            if asyncio.iscoroutine(res):
                await res

    await _check_cancel_before_stage()

    if policy.wants_mineru:
        mineru_tmp = Path(tempfile.mkdtemp(prefix="ira_mu_"))
        try:
            parents, children, extraction, block_policy = await _run_mineru_once(
                pdf_path=pdf_path,
                source_file=source_file,
                file_hash=file_hash,
                pdf_page_count=pdf_page_count,
                settings=settings,
                tmp_work_dir=mineru_tmp,
                raw_archive_dir=(
                    staging_dir / "mineru_raw" if settings.mineru_save_raw_response else None
                ),
                chunker_config=chunker_config,
                mineru_client_factory=mineru_client_factory,
                cancel_event=cancel_event,
                abort_check=abort_check,
                clock=clock,
            )
            _validate_pdf_children_pages(children, pdf_page_count)
            await _check_cancel_before_stage()
            provenance = {
                "parser_requested": "mineru_online",
                "parser_used": "mineru_online",
                "parser_version": "mineru-v4-structured",
                "strict_parser_policy": policy.strict_parser_policy,
                "fallback_occurred": False,
                "fallback_reason": None,
                "zip_source_format": extraction.source_format,
                "physical_page_count": pdf_page_count,
                "parsed_page_count": len(extraction.seen_page_numbers),
                "blank_pages": list(block_policy.blank_pages),
                "chunking_strategy": children[0].chunking_strategy,
                "chunking_version": children[0].chunking_version,
            }
            return UnifiedParseResult(
                parents=tuple(parents),
                children=tuple(children),
                provenance=provenance,
                page_count=pdf_page_count,
            )
        except (MinerUCancelledError, MinerULeaseLostError) as exc:
            logger.warning(
                "MinerU terminated cleanly error_code=%s stage=mineru doc=%s",
                exc.error_code,
                source_file,
            )
            raise ParsePipelineError(exc.error_code, exc.error_code, stage="mineru") from exc
        except ParsePipelineError as exc:
            if exc.error_code in {"MINERU_JOB_CANCELLED", "MINERU_LEASE_LOST"}:
                raise
            logger.warning(
                "MinerU failed error_code=%s stage=%s strict=%s doc=%s",
                exc.error_code,
                exc.stage,
                policy.is_strict_mineru,
                source_file,
            )
            if not policy.effective_allow_fallback:
                raise
            fallback_reason = exc.error_code
        except (MinerUError, MinerUArchiveError) as exc:
            err_code = getattr(exc, "error_code", "MINERU_UPSTREAM_HTTP_ERROR")
            logger.warning(
                "MinerU failed error_code=%s strict=%s doc=%s",
                err_code,
                policy.is_strict_mineru,
                source_file,
            )
            if not policy.effective_allow_fallback:
                raise ParsePipelineError(err_code, err_code, stage="mineru") from exc
            fallback_reason = err_code
        except Exception as exc:
            logger.warning(
                "MinerU unexpected error type=%s strict=%s doc=%s",
                type(exc).__name__,
                policy.is_strict_mineru,
                source_file,
            )
            if not policy.effective_allow_fallback:
                raise ParsePipelineError(
                    "MINERU_UPSTREAM_HTTP_ERROR",
                    type(exc).__name__,
                    stage="mineru",
                ) from exc
            fallback_reason = "MINERU_UPSTREAM_HTTP_ERROR"
        finally:
            if mineru_tmp.exists():
                shutil.rmtree(mineru_tmp, ignore_errors=True)
    else:
        fallback_reason = None

    await _check_cancel_before_stage()
    source_chunks = document_parser.parse_pdf(pdf_path)
    if not source_chunks:
        raise ParsePipelineError("PDF_EMPTY_EXTRACTION", "PDF 解析未产生任何块", stage="pymupdf")
    blocks = pymupdf_chunks_to_blocks(source_chunks, source_file)
    if not blocks:
        raise ParsePipelineError("PDF_EMPTY_EXTRACTION", "未能生成 ParsedBlock", stage="pymupdf")
    cfg = chunker_config or ChunkerConfig(strategy="pymupdf-v1")
    parents, children = build_parent_child_chunks(
        blocks,
        source_file,
        config=cfg,
        parser="PyMuPDF",
        parser_version="1.28.0",
    )
    _validate_pdf_children_pages(children, pdf_page_count)
    await _check_cancel_before_stage()
    provenance = {
        "parser_requested": "mineru_online" if policy.wants_mineru else "PyMuPDF",
        "parser_used": "PyMuPDF",
        "parser_version": "1.28.0",
        "strict_parser_policy": policy.strict_parser_policy,
        "fallback_occurred": bool(fallback_reason),
        "fallback_reason": fallback_reason,
        "zip_source_format": None,
        "physical_page_count": pdf_page_count,
        "parsed_page_count": len({c.page_start for c in children if c.page_start is not None}),
        "blank_pages": sorted(
            set(range(1, pdf_page_count + 1))
            - {c.page_start for c in children if c.page_start is not None}
        ),
        "chunking_strategy": cfg.strategy,
        "chunking_version": cfg.version,
    }
    return UnifiedParseResult(
        parents=tuple(parents),
        children=tuple(children),
        provenance=provenance,
        page_count=pdf_page_count,
    )


__all__ = [
    "MinerUArchiveError",
    "MinerUBlockPolicy",
    "MinerUZipExtraction",
    "ParsePipelineError",
    "ParsePolicy",
    "UnifiedParseResult",
    "blocks_from_mineru_extraction",
    "extract_mineru_zip",
    "get_pdf_physical_page_count",
    "normalize_text",
    "parse_mineru_zip_to_chunks",
    "parse_pdf_with_policy",
    "table_html_to_structured_text",
    "verify_parsed_directory_provenance",
    "write_parsed_artifacts",
]
