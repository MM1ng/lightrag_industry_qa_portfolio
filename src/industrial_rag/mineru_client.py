"""Typed MinerU API client — async HTTP client for the mineru.net REST API.

Supports both the Precision Extract API (v4, authenticated) and the
Agent Lightweight Extract API (v1, unauthenticated / anonymous).  The
caller selects the API version and base URL at construction time.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import logging
import secrets
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit, urlunsplit

import httpx

from industrial_rag.http_client import build_async_client

logger = logging.getLogger(__name__)


def sanitize_url(url: str | None) -> str:
    """Strip query/fragment/userinfo from a URL so signed credentials are never logged."""
    if not url:
        return "<NONE>"
    try:
        parts = urlsplit(str(url))
        host = parts.hostname or ""
        if parts.port:
            host = f"{host}:{parts.port}"
        if not parts.scheme or not host:
            return "<REDACTED_SIGNED_URL>"
        return urlunsplit((parts.scheme, host, parts.path or "/", "", ""))
    except Exception:
        return "<REDACTED_SIGNED_URL>"


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------


class MinerUTaskState(Enum):
    pending = "pending"
    running = "running"
    done = "done"
    failed = "failed"
    converting = "converting"
    waiting_file = "waiting-file"
    uploading = "uploading"
    unknown = "unknown"


@dataclass(frozen=True, slots=True)
class MinerUExtractProgress:
    extracted_pages: int = 0
    total_pages: int = 0
    start_time: str | None = None


@dataclass(frozen=True, slots=True)
class MinerUTaskResult:
    task_id: str
    state: MinerUTaskState
    data_id: str | None = None
    full_zip_url: str | None = None
    markdown_url: str | None = None
    err_msg: str | None = None
    err_code: str | None = None
    progress: MinerUExtractProgress | None = None

    @property
    def is_terminal(self) -> bool:
        return self.state in (
            MinerUTaskState.done,
            MinerUTaskState.failed,
        )

    @property
    def is_success(self) -> bool:
        return self.state == MinerUTaskState.done


@dataclass(frozen=True, slots=True)
class MinerUParseResponse:
    """Normalised MinerU parsing result used by the comparison pipeline."""

    task_id: str
    markdown: str | None = None
    json_content: dict[str, Any] | None = None
    pages: list[dict[str, Any]] = field(default_factory=list)
    tables: list[dict[str, Any]] = field(default_factory=list)
    images: list[str] = field(default_factory=list)
    raw_zip_path: Path | None = None
    error: str | None = None
    error_code: str | None = None

    @property
    def success(self) -> bool:
        return self.markdown is not None and self.error is None


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

MINERU_PRECISION_BASE = "https://mineru.net"
MINERU_AGENT_BASE = "https://mineru.net"


@dataclass(frozen=True, slots=True)
class MinerUClientConfig:
    api_base_url: str = MINERU_PRECISION_BASE
    api_key: str | None = field(default=None, repr=False)
    api_version: Literal["v4", "v1"] = "v4"
    request_timeout: float = 60.0
    task_timeout: float = 600.0
    poll_interval: float = 3.0
    max_retries: int = 3
    model_version: str = "pipeline"
    enable_formula: bool = True
    enable_table: bool = True
    language: str = "ch"
    is_ocr: bool = False

    @property
    def uses_precision_api(self) -> bool:
        return self.api_version == "v4"

    @property
    def requires_auth(self) -> bool:
        return self.uses_precision_api

    @property
    def _redacted_api_key(self) -> str:
        if not self.api_key:
            return "(not set)"
        return self.api_key[:4] + "…" if len(self.api_key) > 4 else "…"


# ---------------------------------------------------------------------------
# Client errors
# ---------------------------------------------------------------------------


class MinerUError(RuntimeError):
    """Base for all MinerU client errors with structured diagnostic error_code."""

    default_error_code = "MINERU_UPSTREAM_HTTP_ERROR"

    def __init__(
        self,
        message: str,
        *,
        task_id: str | None = None,
        error_code: str | None = None,
        http_status: int | None = None,
    ) -> None:
        super().__init__(message)
        self.task_id = task_id
        self.error_code = error_code or self.default_error_code
        self.http_status = http_status


class MinerUAuthError(MinerUError):
    """Invalid or expired API token."""

    default_error_code = "MINERU_AUTH_ERROR"


class MinerUTaskFailedError(MinerUError):
    """The remote task reached state=failed."""

    default_error_code = "MINERU_TASK_FAILED"

    def __init__(
        self,
        message: str,
        *,
        task_id: str,
        err_msg: str | None = None,
        err_code: str | None = None,
    ) -> None:
        super().__init__(message, task_id=task_id, error_code=self.default_error_code)
        self.err_msg = err_msg
        self.err_code = err_code


class MinerUTimeoutError(MinerUError):
    """Task or transfer did not complete within the monotonic deadline."""

    default_error_code = "MINERU_TASK_DEADLINE_EXCEEDED"


class MinerURateLimitError(MinerUError):
    """IP or account rate-limited."""

    default_error_code = "MINERU_RATE_LIMITED"


class MinerUValidationError(MinerUError):
    """Response from MinerU failed structural validation."""

    default_error_code = "MINERU_VALIDATION_ERROR"


class MinerUCancelledError(MinerUError):
    """Job or task cancelled while running or streaming."""

    default_error_code = "MINERU_JOB_CANCELLED"


class MinerULeaseLostError(MinerUError):
    """Worker lease or fencing token lost before completion."""

    default_error_code = "MINERU_LEASE_LOST"


class MinerULocalIOError(MinerUError):
    """Local filesystem error while preparing or writing MinerU result files."""

    default_error_code = "MINERU_LOCAL_IO_ERROR"


# ---------------------------------------------------------------------------
# Client
# ---------------------------------------------------------------------------


AbortCheck = Callable[[], Awaitable[None] | None]


class MinerUClient:
    """Async client for the mineru.net REST APIs with unified monotonic deadline & cancellation."""

    def __init__(
        self,
        config: MinerUClientConfig | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        cdn_transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._config = config or MinerUClientConfig()
        self._transport = transport
        self._cdn_transport = cdn_transport
        self._clock = clock or time.monotonic
        self._client: httpx.AsyncClient | None = None
        self._owns_client = False

    async def __aenter__(self) -> MinerUClient:
        await self._ensure_client()
        return self

    async def __aexit__(self, *args: object) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()
        self._client = None

    async def _ensure_client(self) -> httpx.AsyncClient:
        if self._client is None:
            headers: dict[str, str] = {"Accept": "application/json"}
            if self._config.api_key:
                headers["Authorization"] = f"Bearer {self._config.api_key}"
            kwargs: dict[str, Any] = {
                "base_url": self._config.api_base_url,
                "timeout": httpx.Timeout(self._config.request_timeout),
                "headers": headers,
            }
            if self._transport is not None:
                kwargs["transport"] = self._transport
            self._client = build_async_client(**kwargs)
            self._owns_client = True
        return self._client

    def _remaining(self, deadline: float | None) -> float:
        if deadline is None:
            return max(0.001, float(self._config.request_timeout))
        rem = deadline - self._clock()
        if rem <= 0:
            raise MinerUTimeoutError("MinerU task monotonic deadline exceeded")
        return rem

    async def _check_abort(
        self,
        *,
        deadline: float | None = None,
        cancel_event: asyncio.Event | None = None,
        abort_check: AbortCheck | None = None,
    ) -> float:
        if cancel_event is not None and cancel_event.is_set():
            raise MinerUCancelledError("MinerU operation cancelled")
        if abort_check is not None:
            maybe = abort_check()
            if inspect.isawaitable(maybe):
                await maybe
        return self._remaining(deadline)

    @staticmethod
    async def _cancel_and_drain_task(task: asyncio.Task[Any]) -> None:
        """Cancel an underlying HTTP/stream task, await exit, and close any resolved response."""
        if not task.done():
            task.cancel()
        try:
            unconsumed = await task
        except BaseException:
            unconsumed = None
        if unconsumed is not None and hasattr(unconsumed, "aclose"):
            try:
                await unconsumed.aclose()
            except BaseException:
                pass

    async def _await_with_bounds(
        self,
        coro: Awaitable[Any],
        *,
        timeout: float,
        cancel_event: asyncio.Event | None = None,
    ) -> Any:
        if timeout <= 0:
            if inspect.iscoroutine(coro):
                coro.close()
            raise MinerUTimeoutError("MinerU task monotonic deadline exceeded")
        if cancel_event is None:
            op_task = asyncio.ensure_future(coro)
            try:
                async with asyncio.timeout(timeout):
                    return await op_task
            except TimeoutError as exc:
                await self._cancel_and_drain_task(op_task)
                raise MinerUTimeoutError("MinerU in-flight request exceeded deadline") from exc
            except BaseException:
                await self._cancel_and_drain_task(op_task)
                raise

        if cancel_event.is_set():
            if inspect.iscoroutine(coro):
                coro.close()
            raise MinerUCancelledError("MinerU operation cancelled")

        op_task = asyncio.ensure_future(coro)
        cancel_task = asyncio.create_task(cancel_event.wait())
        op_settled = False
        try:
            done, _pending = await asyncio.wait(
                {op_task, cancel_task},
                timeout=timeout,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if cancel_task in done and cancel_event.is_set():
                op_settled = True
                await self._cancel_and_drain_task(op_task)
                raise MinerUCancelledError("MinerU operation cancelled in-flight")
            if op_task in done:
                op_settled = True
                return op_task.result()
            # Timed out before either completed.
            op_settled = True
            await self._cancel_and_drain_task(op_task)
            raise MinerUTimeoutError("MinerU in-flight operation exceeded monotonic deadline")
        except BaseException:
            if not op_settled:
                await self._cancel_and_drain_task(op_task)
            raise
        finally:
            if not cancel_task.done():
                cancel_task.cancel()
                try:
                    await cancel_task
                except BaseException:
                    pass

    async def _sleep_bounded(
        self,
        seconds: float,
        *,
        deadline: float | None = None,
        cancel_event: asyncio.Event | None = None,
        abort_check: AbortCheck | None = None,
    ) -> None:
        rem = await self._check_abort(
            deadline=deadline, cancel_event=cancel_event, abort_check=abort_check
        )
        wait_for = min(max(0.0, seconds), rem)
        if wait_for <= 0:
            raise MinerUTimeoutError("MinerU task monotonic deadline exceeded")
        await self._await_with_bounds(
            self._sleep(wait_for),
            timeout=rem + 0.05,
            cancel_event=cancel_event,
        )
        await self._check_abort(
            deadline=deadline, cancel_event=cancel_event, abort_check=abort_check
        )

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def submit_document(
        self,
        file_url: str,
        *,
        data_id: str | None = None,
        deadline: float | None = None,
        cancel_event: asyncio.Event | None = None,
        abort_check: AbortCheck | None = None,
    ) -> str:
        """Submit a document URL for extraction. Returns the task_id."""
        await self._ensure_client()
        cfg = self._config

        if cfg.uses_precision_api:
            payload: dict[str, Any] = {
                "url": file_url,
                "model_version": cfg.model_version,
                "is_ocr": cfg.is_ocr,
                "enable_formula": cfg.enable_formula,
                "enable_table": cfg.enable_table,
                "language": cfg.language,
            }
            if data_id:
                payload["data_id"] = data_id
            resp = await self._request_with_retry(
                "POST",
                "/api/v4/extract/task",
                json=payload,
                deadline=deadline,
                cancel_event=cancel_event,
                abort_check=abort_check,
            )
            data = resp.get("data", {})
            task_id = data.get("task_id") if isinstance(data, dict) else None
            if not isinstance(task_id, str) or not task_id:
                raise MinerUValidationError("No task_id in response")
            return task_id

        payload = {
            "url": file_url,
            "enable_table": cfg.enable_table,
            "is_ocr": cfg.is_ocr,
            "enable_formula": cfg.enable_formula,
            "language": cfg.language,
        }
        if data_id:
            payload["file_name"] = data_id
        resp = await self._request_with_retry(
            "POST",
            "/api/v1/agent/parse/url",
            json=payload,
            deadline=deadline,
            cancel_event=cancel_event,
            abort_check=abort_check,
        )
        data = resp.get("data", {})
        task_id = data.get("task_id") if isinstance(data, dict) else None
        if not isinstance(task_id, str) or not task_id:
            raise MinerUValidationError("No task_id in response")
        return task_id

    async def get_task_status(
        self,
        task_id: str,
        *,
        deadline: float | None = None,
        cancel_event: asyncio.Event | None = None,
        abort_check: AbortCheck | None = None,
    ) -> MinerUTaskResult:
        """Query the current state of a submitted task."""
        await self._ensure_client()
        cfg = self._config
        path = (
            f"/api/v4/extract/task/{task_id}"
            if cfg.uses_precision_api
            else f"/api/v1/agent/parse/{task_id}"
        )
        resp = await self._request_with_retry(
            "GET",
            path,
            deadline=deadline,
            cancel_event=cancel_event,
            abort_check=abort_check,
        )
        data = resp.get("data", {})
        if not isinstance(data, dict):
            raise MinerUValidationError("MinerU task status data is not an object")
        return self._parse_task_result(task_id, data)

    async def wait_for_completion(
        self,
        task_id: str,
        *,
        poll_interval: float | None = None,
        task_timeout: float | None = None,
        deadline: float | None = None,
        cancel_event: asyncio.Event | None = None,
        abort_check: AbortCheck | None = None,
    ) -> MinerUTaskResult:
        """Poll until the task reaches a terminal state or hits monotonic deadline."""
        interval = poll_interval if poll_interval is not None else self._config.poll_interval
        timeout = task_timeout if task_timeout is not None else self._config.task_timeout
        effective_deadline = deadline if deadline is not None else (self._clock() + timeout)

        try:
            while True:
                await self._check_abort(
                    deadline=effective_deadline,
                    cancel_event=cancel_event,
                    abort_check=abort_check,
                )
                result = await self.get_task_status(
                    task_id,
                    deadline=effective_deadline,
                    cancel_event=cancel_event,
                    abort_check=abort_check,
                )
                if result.is_terminal:
                    if result.state == MinerUTaskState.failed:
                        raise MinerUTaskFailedError(
                            f"Task {task_id} failed: {result.err_msg or 'unknown'}",
                            task_id=task_id,
                            err_msg=result.err_msg,
                            err_code=result.err_code,
                        )
                    return result
                if self._clock() >= effective_deadline:
                    raise MinerUTimeoutError(
                        f"Task {task_id} did not complete within {timeout:.0f}s",
                        task_id=task_id,
                    )
                await self._sleep_bounded(
                    interval,
                    deadline=effective_deadline,
                    cancel_event=cancel_event,
                    abort_check=abort_check,
                )
        except MinerUTimeoutError as exc:
            if "did not complete" in str(exc):
                raise
            raise MinerUTimeoutError(
                f"Task {task_id} did not complete within {timeout:.0f}s (deadline exceeded)",
                task_id=task_id,
            ) from exc

    async def download_result(
        self,
        url: str,
        *,
        output_dir: Path | None = None,
        deadline: float | None = None,
        cancel_event: asyncio.Event | None = None,
        abort_check: AbortCheck | None = None,
    ) -> Path:
        """Stream-download the ZIP/markdown into a `.part` file bounded by deadline & cancel."""
        dest = (output_dir or Path.cwd()) / _safe_filename_from_url(url)
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise MinerULocalIOError(
                f"Failed to prepare local download directory for {dest.name}: {exc}",
                error_code="MINERU_LOCAL_IO_ERROR",
            ) from exc
        part_path = dest.with_name(f".{secrets.token_hex(6)}.part")
        effective_deadline = (
            deadline
            if deadline is not None
            else (self._clock() + float(self._config.task_timeout))
        )

        client_kwargs: dict[str, Any] = {
            "timeout": httpx.Timeout(self._config.request_timeout),
        }
        cdn_transport = self._cdn_transport or self._transport
        if cdn_transport is not None:
            client_kwargs["transport"] = cdn_transport

        try:
            async with build_async_client(**client_kwargs) as dl:
                rem = await self._check_abort(
                    deadline=effective_deadline,
                    cancel_event=cancel_event,
                    abort_check=abort_check,
                )
                header_timeout = min(float(self._config.request_timeout), rem)
                request = dl.build_request("GET", url, timeout=header_timeout)
                response: httpx.Response | None = None
                try:
                    try:
                        response = await self._await_with_bounds(
                            dl.send(request, follow_redirects=True, stream=True),
                            timeout=header_timeout,
                            cancel_event=cancel_event,
                        )
                    except httpx.TimeoutException as exc:
                        raise MinerUTimeoutError(
                            f"MinerU result download timed out at {sanitize_url(url)}"
                        ) from exc
                    await self._check_abort(
                        deadline=effective_deadline,
                        cancel_event=cancel_event,
                        abort_check=abort_check,
                    )
                    if response.status_code >= 400:
                        raise MinerUError(
                            f"MinerU result download failed (HTTP {response.status_code}) at {sanitize_url(url)}",
                            http_status=response.status_code,
                        )
                    iterator = response.aiter_bytes()
                    try:
                        handle_ctx = part_path.open("wb")
                    except OSError as exc:
                        raise MinerULocalIOError(
                            f"Failed to open local staging file {part_path.name}: {exc}",
                            error_code="MINERU_LOCAL_IO_ERROR",
                        ) from exc
                    with handle_ctx as handle:
                        while True:
                            rem = await self._check_abort(
                                deadline=effective_deadline,
                                cancel_event=cancel_event,
                                abort_check=abort_check,
                            )
                            try:
                                chunk = await self._await_with_bounds(
                                    iterator.__anext__(),
                                    timeout=min(float(self._config.request_timeout), rem),
                                    cancel_event=cancel_event,
                                )
                            except StopAsyncIteration:
                                break
                            except httpx.TimeoutException as exc:
                                raise MinerUTimeoutError(
                                    f"MinerU result download timed out at {sanitize_url(url)}"
                                ) from exc
                            if chunk:
                                try:
                                    handle.write(chunk)
                                except OSError as exc:
                                    raise MinerULocalIOError(
                                        f"Failed to write downloaded bytes to {part_path.name}: {exc}",
                                        error_code="MINERU_LOCAL_IO_ERROR",
                                    ) from exc
                finally:
                    if response is not None:
                        await response.aclose()
            try:
                part_path.replace(dest)
            except OSError as exc:
                raise MinerULocalIOError(
                    f"Failed to finalize downloaded file {dest.name}: {exc}",
                    error_code="MINERU_LOCAL_IO_ERROR",
                ) from exc
            return dest
        except BaseException:
            if part_path.exists():
                try:
                    part_path.unlink()
                except OSError:
                    pass
            raise

    async def upload_to_signed_url(
        self,
        upload_url: str,
        pdf_bytes: bytes,
        *,
        deadline: float | None = None,
        cancel_event: asyncio.Event | None = None,
        abort_check: AbortCheck | None = None,
    ) -> None:
        """Upload PDF bytes to a pre-signed URL within the shared monotonic deadline."""
        effective_deadline = (
            deadline
            if deadline is not None
            else (self._clock() + float(self._config.task_timeout))
        )
        rem = await self._check_abort(
            deadline=effective_deadline,
            cancel_event=cancel_event,
            abort_check=abort_check,
        )
        client_kwargs: dict[str, Any] = {
            "timeout": httpx.Timeout(min(float(self._config.request_timeout), rem)),
        }
        cdn_transport = self._cdn_transport or self._transport
        if cdn_transport is not None:
            client_kwargs["transport"] = cdn_transport

        async with build_async_client(**client_kwargs) as put_client:
            put_resp = await self._await_with_bounds(
                put_client.put(
                    upload_url,
                    content=pdf_bytes,
                    headers={"Content-Length": str(len(pdf_bytes))},
                    timeout=min(float(self._config.request_timeout), rem),
                ),
                timeout=rem,
                cancel_event=cancel_event,
            )
            if put_resp.status_code < 200 or put_resp.status_code >= 300:
                raise MinerUError(
                    f"MinerU file upload failed (HTTP {put_resp.status_code}) at {sanitize_url(upload_url)}",
                    error_code="MINERU_UPSTREAM_HTTP_ERROR",
                    http_status=put_resp.status_code,
                )

    async def batch_upload_and_download(
        self,
        pdf_path: Path,
        *,
        output_dir: Path,
        file_hash: str | None = None,
        deadline: float | None = None,
        cancel_event: asyncio.Event | None = None,
        abort_check: AbortCheck | None = None,
    ) -> MinerUParseResponse:
        """Run batch v4 signed-upload -> poll -> stream download under one monotonic deadline."""
        cfg = self._config
        effective_deadline = (
            deadline
            if deadline is not None
            else (self._clock() + float(cfg.task_timeout))
        )
        pdf_bytes = pdf_path.read_bytes()
        digest = file_hash or hashlib.sha256(pdf_bytes).hexdigest()

        batch_payload = {
            "files": [{"name": pdf_path.name, "data_id": digest}],
            "model_version": cfg.model_version,
        }
        resp = await self._request_with_retry(
            "POST",
            "/api/v4/file-urls/batch",
            json=batch_payload,
            deadline=effective_deadline,
            cancel_event=cancel_event,
            abort_check=abort_check,
        )
        data = resp.get("data", {})
        batch_id = data.get("batch_id") if isinstance(data, dict) else None
        upload_urls = data.get("file_urls") if isinstance(data, dict) else None
        if not isinstance(batch_id, str) or not batch_id or not isinstance(upload_urls, list):
            raise MinerUValidationError("MinerU batch upload response invalid")
        if len(upload_urls) != 1 or not isinstance(upload_urls[0], str):
            raise MinerUValidationError("MinerU batch upload returned unexpected URL count")

        await self.upload_to_signed_url(
            upload_urls[0],
            pdf_bytes,
            deadline=effective_deadline,
            cancel_event=cancel_event,
            abort_check=abort_check,
        )

        result_url = f"/api/v4/extract-results/batch/{batch_id}"
        while True:
            await self._check_abort(
                deadline=effective_deadline,
                cancel_event=cancel_event,
                abort_check=abort_check,
            )
            result_resp = await self._request_with_retry(
                "GET",
                result_url,
                deadline=effective_deadline,
                cancel_event=cancel_event,
                abort_check=abort_check,
            )
            result_data = result_resp.get("data", {})
            extract_results = (
                result_data.get("extract_result") if isinstance(result_data, dict) else None
            )
            if not isinstance(extract_results, list) or len(extract_results) != 1:
                raise MinerUValidationError("MinerU extract results invalid", task_id=batch_id)
            er = extract_results[0]
            if not isinstance(er, dict):
                raise MinerUValidationError("MinerU extract result invalid", task_id=batch_id)
            state = er.get("state")
            if state == "done":
                archive_url = er.get("full_zip_url")
                if not isinstance(archive_url, str) or not archive_url:
                    raise MinerUValidationError("MinerU full_zip_url missing", task_id=batch_id)
                result_dir = output_dir / "mineru_result"
                result_dir.mkdir(parents=True, exist_ok=True)
                saved = await self.download_result(
                    archive_url,
                    output_dir=result_dir,
                    deadline=effective_deadline,
                    cancel_event=cancel_event,
                    abort_check=abort_check,
                )
                return MinerUParseResponse(task_id=batch_id, raw_zip_path=saved)
            if state == "failed":
                raise MinerUTaskFailedError(
                    f"MinerU task {batch_id} failed",
                    task_id=batch_id,
                    err_msg=str(er.get("err_msg") or "failed"),
                    err_code=str(er.get("err_code") or "") or None,
                )
            await self._sleep_bounded(
                float(cfg.poll_interval),
                deadline=effective_deadline,
                cancel_event=cancel_event,
                abort_check=abort_check,
            )

    async def parse_document(
        self,
        file_url: str,
        *,
        data_id: str | None = None,
        output_dir: Path | None = None,
    ) -> MinerUParseResponse:
        """Full end-to-end: submit -> poll -> download -> return normalised result."""
        deadline = self._clock() + float(self._config.task_timeout)
        task_id = await self.submit_document(file_url, data_id=data_id, deadline=deadline)
        try:
            result = await self.wait_for_completion(task_id, deadline=deadline)
        except MinerUTaskFailedError as exc:
            return MinerUParseResponse(
                task_id=task_id,
                error=f"MinerU failed: {exc.err_msg or 'unknown'}",
                error_code=exc.error_code,
            )
        except MinerUTimeoutError as exc:
            return MinerUParseResponse(
                task_id=task_id,
                error=f"MinerU timed out after {self._config.task_timeout:.0f}s",
                error_code=exc.error_code,
            )

        if not result.is_success:
            return MinerUParseResponse(
                task_id=task_id,
                error=f"Unexpected terminal state: {result.state.value}",
                error_code="MINERU_TASK_FAILED",
            )

        download_url = result.full_zip_url or result.markdown_url
        if not download_url:
            return MinerUParseResponse(
                task_id=task_id,
                error="No download URL in completed task result",
                error_code="MINERU_VALIDATION_ERROR",
            )

        try:
            saved_path = await self.download_result(
                download_url, output_dir=output_dir, deadline=deadline
            )
        except MinerUError as exc:
            return MinerUParseResponse(
                task_id=task_id,
                error=f"Download failed: {exc.error_code}",
                error_code=exc.error_code,
            )
        except Exception as exc:
            return MinerUParseResponse(
                task_id=task_id,
                error=f"Download failed: {type(exc).__name__}",
                error_code="MINERU_UPSTREAM_HTTP_ERROR",
            )

        return MinerUParseResponse(
            task_id=task_id,
            raw_zip_path=saved_path,
        )

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    async def _request_with_retry(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        deadline: float | None = None,
        cancel_event: asyncio.Event | None = None,
        abort_check: AbortCheck | None = None,
    ) -> dict[str, Any]:
        client = await self._ensure_client()
        last_exc: Exception | None = None
        for attempt in range(self._config.max_retries + 1):
            rem = await self._check_abort(
                deadline=deadline, cancel_event=cancel_event, abort_check=abort_check
            )
            req_timeout = min(float(self._config.request_timeout), rem)
            try:
                coro = (
                    client.post(path, json=json, timeout=req_timeout)
                    if method == "POST"
                    else client.get(path, timeout=req_timeout)
                )
                resp = await self._await_with_bounds(
                    coro, timeout=req_timeout, cancel_event=cancel_event
                )
            except (MinerUCancelledError, MinerULeaseLostError, MinerUTimeoutError):
                raise
            except httpx.TimeoutException as exc:
                last_exc = exc
                if attempt < self._config.max_retries:
                    await self._sleep_bounded(
                        self._config.poll_interval * (2**attempt),
                        deadline=deadline,
                        cancel_event=cancel_event,
                        abort_check=abort_check,
                    )
                    continue
                raise MinerUError(
                    f"Request timed out after {self._config.max_retries + 1} attempts",
                    error_code="MINERU_TASK_DEADLINE_EXCEEDED",
                ) from exc
            except httpx.NetworkError as exc:
                last_exc = exc
                if attempt < self._config.max_retries:
                    await self._sleep_bounded(
                        self._config.poll_interval * (2**attempt),
                        deadline=deadline,
                        cancel_event=cancel_event,
                        abort_check=abort_check,
                    )
                    continue
                raise MinerUError(
                    f"Network error: {type(exc).__name__}",
                    error_code="MINERU_UPSTREAM_HTTP_ERROR",
                ) from exc

            if resp.status_code == 401:
                raise MinerUAuthError(
                    "Invalid or expired MinerU API token. Set MINERU_API_KEY in .env.",
                    http_status=401,
                )
            if resp.status_code == 429:
                raise MinerURateLimitError(
                    "MinerU rate limit reached. Wait and retry, or reduce request frequency.",
                    http_status=429,
                )
            if resp.status_code >= 500:
                if attempt < self._config.max_retries:
                    await self._sleep_bounded(
                        self._config.poll_interval * (2**attempt),
                        deadline=deadline,
                        cancel_event=cancel_event,
                        abort_check=abort_check,
                    )
                    continue
                raise MinerUError(
                    f"MinerU server error (HTTP {resp.status_code})",
                    error_code="MINERU_UPSTREAM_HTTP_ERROR",
                    http_status=resp.status_code,
                )
            if resp.status_code >= 400:
                raise MinerUError(
                    f"MinerU HTTP error (HTTP {resp.status_code})",
                    error_code="MINERU_UPSTREAM_HTTP_ERROR",
                    http_status=resp.status_code,
                )

            try:
                body = resp.json()
            except Exception:
                raise MinerUError(
                    f"MinerU returned non-JSON response (HTTP {resp.status_code})",
                    error_code="MINERU_VALIDATION_ERROR",
                    http_status=resp.status_code,
                )
            if not isinstance(body, dict):
                raise MinerUValidationError(
                    f"MinerU response was not a JSON object: {type(body).__name__}"
                )
            return body

        raise MinerUError(
            f"Request failed after retries: {type(last_exc).__name__ if last_exc else 'unknown'}"
        )

    @staticmethod
    def _parse_task_result(task_id: str, data: dict[str, Any]) -> MinerUTaskResult:
        raw_state = data.get("state", "unknown")
        try:
            state = MinerUTaskState(raw_state)
        except ValueError:
            state = MinerUTaskState.unknown

        progress = None
        if "extract_progress" in data and isinstance(data["extract_progress"], dict):
            ep = data["extract_progress"]
            progress = MinerUExtractProgress(
                extracted_pages=int(ep.get("extracted_pages", 0)),
                total_pages=int(ep.get("total_pages", 0)),
                start_time=ep.get("start_time"),
            )

        return MinerUTaskResult(
            task_id=task_id,
            state=state,
            data_id=data.get("data_id"),
            full_zip_url=data.get("full_zip_url"),
            markdown_url=data.get("markdown_url"),
            err_msg=data.get("err_msg"),
            err_code=data.get("err_code"),
            progress=progress,
        )

    @staticmethod
    async def _sleep(seconds: float) -> None:
        await asyncio.sleep(seconds)


def _safe_filename_from_url(url: str) -> str:
    """Derive a safe filename from a download URL without exposing signed query params."""
    suffix = hashlib.sha256(url.encode()).hexdigest()[:12]
    clean_path = urlsplit(url).path
    if clean_path.endswith(".zip") or url.endswith(".zip"):
        return f"mineru_result_{suffix}.zip"
    if ".md" in clean_path.rsplit("/", 1)[-1]:
        return f"mineru_result_{suffix}.md"
    return f"mineru_result_{suffix}.bin"
