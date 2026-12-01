"""Document lifecycle API."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Depends, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from industrial_rag.auth import AuthenticatedActor, require_admin_actor
from industrial_rag.db.models import DocumentStatus, VectorIndexGenerationStatus
from industrial_rag.db.session import get_session
from industrial_rag.errors import AppError, AppErrorCode
from industrial_rag.repositories.knowledge_base_repository import KnowledgeBaseRepository
from industrial_rag.repositories.vector_index_generation_repository import (
    VectorIndexGenerationRepository,
)
from industrial_rag.routers.schemas import (
    DocumentReparseRequest,
    DocumentSourceResponse,
    DocumentSummary,
    DocumentTaskResponse,
    DocumentUpdateResponse,
    PaginatedResponse,
)
from industrial_rag.services.document_service import DocumentService
from industrial_rag.services.incremental_update_service import (
    MAX_UPLOAD_SIZE,
    IncrementalUpdateService,
)
from industrial_rag.storage_layout import data_root, document_stored_path

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/v1/knowledge-bases/{kb_id}/documents", tags=["documents"]
)


def _doc_to_summary(doc) -> DocumentSummary:
    return DocumentSummary(
        id=doc.id,
        knowledge_base_id=doc.knowledge_base_id,
        original_file_name=doc.original_file_name,
        file_hash=doc.file_hash,
        file_size=doc.file_size,
        version=doc.version,
        status=doc.status.value if hasattr(doc.status, "value") else str(doc.status),
        parse_status=doc.parse_status,
        index_status=doc.index_status,
        page_count=doc.page_count,
        parent_chunk_count=doc.parent_chunk_count,
        child_chunk_count=doc.child_chunk_count,
        created_at=doc.created_at.isoformat() if doc.created_at else None,
        updated_at=doc.updated_at.isoformat() if doc.updated_at else None,
        last_error=doc.last_error,
    )


def _source_error(code: str, message: str, status_code: int) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={
            "code": code,
            "message": message,
            "retryable": status_code >= 500,
        },
    )


async def _require_source_document(
    kb_id: str,
    doc_id: str,
    session: AsyncSession,
    *,
    generation_id: str | None = None,
):
    svc = DocumentService(session)
    try:
        doc = await svc.get(kb_id, doc_id)
    except AppError:
        return _source_error("SOURCE_DOCUMENT_NOT_FOUND", "原始文档不存在或已不可用。", 404)
    if doc.status == DocumentStatus.deleted:
        return _source_error("SOURCE_DOCUMENT_NOT_FOUND", "原始文档不存在或已不可用。", 404)
    if generation_id:
        generation = await VectorIndexGenerationRepository(session).get(generation_id)
        kb = await KnowledgeBaseRepository(session).get(kb_id)
        if (
            generation is None
            or generation.knowledge_base_id != kb_id
            or kb is None
            or kb.active_vector_generation_id != generation_id
        ):
            return _source_error("SOURCE_FORBIDDEN", "当前引用不属于这个知识库版本。", 403)
        if generation.status in {
            VectorIndexGenerationStatus.building,
            VectorIndexGenerationStatus.failed,
            VectorIndexGenerationStatus.deleted,
        }:
            return _source_error("SOURCE_FORBIDDEN", "当前知识库版本不可用于原文核验。", 403)
    return doc


def _pdf_page_count(path: Path) -> int:
    """Open a PDF and return its page count (synchronous, runs in a thread)."""
    import fitz  # type: ignore[import-not-found]

    with fitz.open(path) as pdf:
        return pdf.page_count


def _pdf_page_text(path: Path, page: int) -> str:
    """Extract normalised text for one page (synchronous, runs in a thread)."""
    import fitz  # type: ignore[import-not-found]

    with fitz.open(path) as pdf:
        if page > pdf.page_count:
            return ""
        text = pdf.load_page(page - 1).get_text("text").strip()
        return " ".join(text.split())[:1200]


def _mounted_pdf_path(kb_id: str, stored_file_name: str) -> Path | None:
    """Find a registered upload inside its knowledge base on this host."""
    try:
        path = document_stored_path(kb_id, stored_file_name).resolve()
        uploads = data_root().resolve() / kb_id / "uploads"
        if path.parent == uploads and path.suffix.lower() == ".pdf" and path.is_file():
            return path
    except (OSError, RuntimeError, ValueError):
        pass
    return None


def _source_file_path(doc, *, generation_id: str | None) -> Path | None:
    # Keep existing native installations readable. In Docker the persisted
    # Windows path may not exist. Only a verified active citation may use the
    # portable fallback on the ordinary-user route.
    recorded = Path(doc.file_path)
    if recorded.is_file():
        return recorded
    if generation_id and doc.is_active:
        return _mounted_pdf_path(doc.knowledge_base_id, doc.stored_file_name)
    return None


async def _validate_page(doc, page: int, path: Path | None) -> JSONResponse | None:
    if page < 1:
        return _source_error("SOURCE_PAGE_INVALID", "页码不存在，请检查引用页码。", 422)
    page_count = doc.page_count
    if page_count is None:
        try:
            if path is None:
                raise FileNotFoundError
            page_count = await asyncio.to_thread(_pdf_page_count, path)
        except Exception:
            return _source_error(
                "SOURCE_DOCUMENT_UNAVAILABLE", "当前无法读取原文，请稍后重试。", 404
            )
    if page > page_count:
        return _source_error("SOURCE_PAGE_NOT_FOUND", "页码不存在，请检查引用页码。", 404)
    return None


async def _page_context(path: Path, page: int) -> str:
    try:
        return await asyncio.to_thread(_pdf_page_text, path, page)
    except Exception:
        return ""


_UPLOAD_CHUNK_SIZE = 1024 * 1024


async def _read_upload_limited(
    file: UploadFile, *, max_bytes: int = MAX_UPLOAD_SIZE
) -> bytes:
    """Read an upload incrementally and abort once it exceeds ``max_bytes``.

    Reading the whole body first and checking the length afterwards lets a
    single request pull an unbounded amount of data into process memory.
    """

    declared = getattr(file, "size", None)
    if declared is not None and declared > max_bytes:
        raise _too_large(max_bytes)

    chunks: list[bytes] = []
    total = 0
    while chunk := await file.read(_UPLOAD_CHUNK_SIZE):
        total += len(chunk)
        if total > max_bytes:
            raise _too_large(max_bytes)
        chunks.append(chunk)
    return b"".join(chunks)


def _too_large(max_bytes: int) -> AppError:
    limit = (
        f"{max_bytes // (1024 * 1024)} MB" if max_bytes >= 1024 * 1024 else f"{max_bytes} bytes"
    )
    return AppError(
        AppErrorCode.file_too_large,
        f"文件超过 {limit} 上限。",
        status_code=413,
    )


def _single_page_pdf(file_path: Path, page: int) -> bytes:
    """Render a one-page PDF containing only the requested physical page."""

    import fitz  # type: ignore[import-not-found]

    with fitz.open(file_path) as source:
        if page < 1 or page > source.page_count:
            raise ValueError("page out of range")
        single = fitz.open()
        try:
            single.insert_pdf(source, from_page=page - 1, to_page=page - 1)
            return single.tobytes()
        finally:
            single.close()


def _inline_disposition(filename: str) -> str:
    return f"inline; filename*=utf-8''{quote(filename, safe='')}"


@router.post("", status_code=202, response_model=DocumentUpdateResponse)
async def upload_document(
    kb_id: str,
    file: UploadFile,
    request: Request,
    stage_only: bool = Query(False),
    actor: AuthenticatedActor = Depends(require_admin_actor),
    session: AsyncSession = Depends(get_session),
) -> DocumentUpdateResponse:
    if file.filename is None:
        raise ValueError("文件名不能为空")
    content = await _read_upload_limited(file)
    svc = IncrementalUpdateService(session)
    if stage_only:
        result = await svc.stage_document(
            kb_id,
            original_file_name=file.filename,
            content=content,
            mime_type=file.content_type or "application/pdf",
            created_by=actor.actor,
        )
        return DocumentUpdateResponse(**result)
    result = await svc.add_document(
        kb_id,
        original_file_name=file.filename,
        content=content,
        mime_type=file.content_type or "application/pdf",
        request_id=getattr(request.state, "request_id", None),
        trace_id=getattr(request.state, "trace_id", None),
        created_by=actor.actor,
    )
    result["operation"] = "add"
    return DocumentUpdateResponse(**result)


@router.put("/{doc_id}", status_code=202, response_model=DocumentUpdateResponse)
async def replace_document(
    kb_id: str,
    doc_id: str,
    file: UploadFile,
    request: Request,
    actor: AuthenticatedActor = Depends(require_admin_actor),
    session: AsyncSession = Depends(get_session),
) -> DocumentUpdateResponse:
    content = await _read_upload_limited(file)
    svc = IncrementalUpdateService(session)
    result = await svc.replace_document(
        kb_id,
        doc_id,
        content=content,
        original_file_name=file.filename,
        mime_type=file.content_type or "application/pdf",
        request_id=getattr(request.state, "request_id", None),
        trace_id=getattr(request.state, "trace_id", None),
        created_by=actor.actor,
    )
    result["operation"] = "replace"
    return DocumentUpdateResponse(**result)


@router.get("", response_model=PaginatedResponse)
async def list_documents(
    kb_id: str,
    _actor: AuthenticatedActor = Depends(require_admin_actor),
    include_deleted: bool = Query(False),
    status: str | None = Query(None),
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    session: AsyncSession = Depends(get_session),
) -> dict:
    svc = DocumentService(session)
    docs, total = await svc.list_by_kb(
        kb_id,
        include_deleted=include_deleted,
        status_filter=status,
        offset=offset,
        limit=limit,
    )
    return {
        "items": [_doc_to_summary(d) for d in docs],
        "total": total,
        "offset": offset,
        "limit": limit,
    }


@router.get("/{doc_id}", response_model=DocumentSummary)
async def get_document(
    kb_id: str,
    doc_id: str,
    _actor: AuthenticatedActor = Depends(require_admin_actor),
    session: AsyncSession = Depends(get_session),
) -> DocumentSummary:
    svc = DocumentService(session)
    doc = await svc.get(kb_id, doc_id)
    return _doc_to_summary(doc)


def _render_preview_page(
    kb_id: str, stored_file_name: str, page: int,
) -> tuple[bytes | None, int]:
    """Render the physical PDF page from the mounted, per-KB upload directory."""
    import fitz

    path = _mounted_pdf_path(kb_id, stored_file_name)
    if path is None:
        raise FileNotFoundError

    with fitz.open(path) as pdf:
        count = pdf.page_count
        if page > count:
            return None, count
        pdf_page = pdf.load_page(page - 1)
        bounds = pdf_page.rect
        zoom = min(2.2, 1700 / max(bounds.width, bounds.height, 1))
        pixmap = pdf_page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
        return pixmap.tobytes("png"), count


@router.get("/{doc_id}/preview", response_model=None)
async def preview_document_page(
    kb_id: str,
    doc_id: str,
    _actor: AuthenticatedActor = Depends(require_admin_actor),
    page: int = Query(1, ge=1),
    session: AsyncSession = Depends(get_session),
) -> Response:
    doc = await _require_source_document(kb_id, doc_id, session)
    if isinstance(doc, JSONResponse):
        return doc
    try:
        image, page_count = await asyncio.to_thread(
            _render_preview_page, kb_id, doc.stored_file_name, page,
        )
    except (FileNotFoundError, ValueError):
        return _source_error("PREVIEW_FILE_UNAVAILABLE", "未找到可预览的 PDF 原文。", 404)
    except Exception:
        logger.warning("PDF preview render failed", exc_info=True)
        return _source_error("PREVIEW_RENDER_FAILED", "当前无法预览此 PDF。", 503)
    if image is None:
        return _source_error("PREVIEW_PAGE_NOT_FOUND", "原文中没有这一页。", 404)
    return Response(
        content=image,
        media_type="image/png",
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "X-PDF-Page-Count": str(page_count),
        },
    )


@router.get("/{doc_id}/source", response_model=DocumentSourceResponse)
async def get_document_source(
    kb_id: str,
    doc_id: str,
    request: Request,
    page: int = Query(..., ge=1),
    generation_id: str | None = Query(None),
    evidence_id: str | None = Query(None),
    excerpt: str = Query("", max_length=600),
    session: AsyncSession = Depends(get_session),
) -> DocumentSourceResponse | JSONResponse:
    doc_or_error = await _require_source_document(
        kb_id, doc_id, session, generation_id=generation_id
    )
    if isinstance(doc_or_error, JSONResponse):
        return doc_or_error
    doc = doc_or_error
    file_path = _source_file_path(doc, generation_id=generation_id)
    page_error = await _validate_page(doc, page, file_path)
    if page_error is not None:
        return page_error
    source_url = None
    if file_path is not None:
        route = request.url_for("get_document_source_file", kb_id=kb_id, doc_id=doc_id).path
        params = {"page": str(page)}
        if generation_id:
            params["generation_id"] = generation_id
        if evidence_id:
            params["evidence_id"] = evidence_id
        # A relative URL preserves the browser's origin through Vite or Nginx.
        source_url = f"{route}?{urlencode(params)}"
    return DocumentSourceResponse(
        document_id=doc.id,
        document_name=doc.original_file_name,
        knowledge_base_id=kb_id,
        generation_id=generation_id,
        document_version=doc.version,
        page=page,
        page_count=doc.page_count,
        excerpt=excerpt,
        page_context=await _page_context(file_path, page) if file_path is not None else "",
        source_available=file_path is not None,
        source_url=source_url,
        unavailable_reason=None if file_path is not None else "当前无法打开原文，已保留引用摘录供核验。",
    )


@router.get("/{doc_id}/source-file", name="get_document_source_file", response_model=None)
async def get_document_source_file(
    kb_id: str,
    doc_id: str,
    page: int = Query(..., ge=1),
    generation_id: str | None = Query(None),
    session: AsyncSession = Depends(get_session),
) -> Response | JSONResponse:
    doc_or_error = await _require_source_document(
        kb_id, doc_id, session, generation_id=generation_id
    )
    if isinstance(doc_or_error, JSONResponse):
        return doc_or_error
    doc = doc_or_error
    file_path = _source_file_path(doc, generation_id=generation_id)
    page_error = await _validate_page(doc, page, file_path)
    if page_error is not None:
        return page_error
    if file_path is None:
        return _source_error("SOURCE_DOCUMENT_UNAVAILABLE", "当前无法打开原文，已保留引用摘录供核验。", 404)

    filename = doc.original_file_name or f"{doc.id}.pdf"
    if file_path.suffix.lower() == ".pdf":
        try:
            content = await asyncio.to_thread(_single_page_pdf, file_path, page)
        except Exception:
            logger.warning("source-file page extraction failed", exc_info=True)
            return _source_error(
                "SOURCE_DOCUMENT_UNAVAILABLE", "当前无法打开原文，已保留引用摘录供核验。", 404
            )
        return Response(
            content=content,
            media_type="application/pdf",
            headers={"Content-Disposition": _inline_disposition(filename), "Cache-Control": "private, no-store"},
        )

    return FileResponse(
        file_path,
        media_type=doc.mime_type or "application/octet-stream",
        filename=filename,
    )


@router.post("/{doc_id}/reparse", status_code=202, response_model=DocumentTaskResponse)
async def reparse_document(
    kb_id: str,
    doc_id: str,
    body: DocumentReparseRequest | None = None,
    _actor: AuthenticatedActor = Depends(require_admin_actor),
    session: AsyncSession = Depends(get_session),
) -> DocumentTaskResponse:
    svc = DocumentService(session)
    result = await svc.request_reparse(
        kb_id,
        doc_id,
        candidate_config=body.candidate_config if body else None,
    )
    return DocumentTaskResponse(**result)


@router.post("/{doc_id}/reindex", status_code=202, response_model=DocumentTaskResponse)
async def reindex_document(
    kb_id: str,
    doc_id: str,
    body: DocumentReparseRequest | None = None,
    _actor: AuthenticatedActor = Depends(require_admin_actor),
    session: AsyncSession = Depends(get_session),
) -> DocumentTaskResponse:
    svc = DocumentService(session)
    result = await svc.request_reindex(
        kb_id,
        doc_id,
        candidate_config=body.candidate_config if body else None,
    )
    return DocumentTaskResponse(**result)


@router.delete("/{doc_id}", status_code=202, response_model=DocumentUpdateResponse)
async def delete_document(
    kb_id: str,
    doc_id: str,
    request: Request,
    actor: AuthenticatedActor = Depends(require_admin_actor),
    session: AsyncSession = Depends(get_session),
) -> DocumentUpdateResponse:
    svc = IncrementalUpdateService(session)
    result = await svc.delete_document(
        kb_id,
        doc_id,
        request_id=getattr(request.state, "request_id", None),
        trace_id=getattr(request.state, "trace_id", None),
        created_by=actor.actor,
    )
    result["operation"] = "delete"
    return DocumentUpdateResponse(**result)
