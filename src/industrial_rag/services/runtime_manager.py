"""Runtime manager for complete KB vector-index generations."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from industrial_rag.config import Settings
from industrial_rag.kb_runtime_settings import serving_policy_fingerprint
from industrial_rag.lightrag_service import LightRAGService, QueryMode, QueryResult
from industrial_rag.operational_metrics import operational_metrics
from industrial_rag.runtime_chunk_hydration import ChunkRegistry

logger = logging.getLogger(__name__)


class AsyncLightRAGService:
    """Async-friendly LightRAGService wrapper used by FastAPI routes."""

    def __init__(self, settings: Settings) -> None:
        self._svc = LightRAGService(settings)
        self._initialized = False
        self._init_started = False

    async def initialize(self) -> None:
        self._init_started = True
        await self._svc.initialize()
        self._initialized = True

    async def close(self) -> None:
        if self._initialized or self._init_started:
            self._initialized = False
            self._init_started = False
            await self._svc.close()

    def bind_chunk_registry(self, registry: ChunkRegistry) -> None:
        if self._initialized:
            raise RuntimeError("cannot replace a chunk registry on an initialized runtime")
        self._svc.bind_chunk_registry(registry)

    async def query(
        self,
        question: str,
        *,
        retrieval_query: str | None = None,
        mode: QueryMode = "mix",
        top_k: int = 12,
        chunk_top_k: int = 20,
        enable_thinking: bool | None = None,
        on_delta: Callable[[str], None] | None = None,
        on_thinking: Callable[[str], None] | None = None,
        query_intent: str | None = None,
        rewrite_target_products: Sequence[str] = (),
        retrieve_only: bool = False,
    ) -> QueryResult:
        if not self._initialized:
            raise RuntimeError("Service not initialized")
        kwargs: dict[str, Any] = {
            "mode": mode,
            "top_k": top_k,
            "chunk_top_k": chunk_top_k,
            "on_delta": on_delta,
            "on_thinking": on_thinking,
            "retrieve_only": retrieve_only,
        }
        if retrieval_query is not None:
            kwargs["retrieval_query"] = retrieval_query
        if enable_thinking is not None:
            kwargs["enable_thinking"] = enable_thinking
        if query_intent is not None:
            kwargs["query_intent"] = query_intent
        if rewrite_target_products:
            kwargs["rewrite_target_products"] = rewrite_target_products
        return await self._svc.query(question, **kwargs)

    async def ingest(self, chunks: Any) -> str:
        if not self._initialized:
            raise RuntimeError("Service not initialized")
        return await self._svc.ingest(chunks)

    @property
    def initialized(self) -> bool:
        return self._initialized


@dataclass(frozen=True, slots=True)
class RuntimeCacheKey:
    kb_id: str
    vector_backend: str
    generation: str | None
    generation_epoch: int
    enable_llm_cache: bool
    workspace: str
    embedding_model: str
    embedding_dim: int
    vector_workspace: str | None = None
    strategy_fingerprint: str | None = None
    runtime_role: str = "active"
    serving_policy_fingerprint: str = ""

    @classmethod
    def from_settings(
        cls,
        kb_id: str,
        settings: Settings,
        *,
        strategy_fingerprint: str | None = None,
        runtime_role: str = "active",
    ) -> RuntimeCacheKey:
        return cls(
            kb_id=kb_id,
            vector_backend=settings.vector_backend.value,
            generation=settings.qdrant_generation,
            generation_epoch=settings.generation_epoch,
            enable_llm_cache=settings.enable_llm_cache,
            workspace=str(settings.working_dir.resolve()),
            embedding_model=settings.embedding_model,
            embedding_dim=settings.embedding_dim,
            vector_workspace=settings.vector_workspace,
            strategy_fingerprint=strategy_fingerprint,
            runtime_role=runtime_role,
            serving_policy_fingerprint=serving_policy_fingerprint(settings),
        )


class KnowledgeBaseRuntimeManager:
    """Cache only runtimes matching the full active generation identity."""

    def __init__(
        self,
        *,
        max_cached: int = 8,
        service_factory: Callable[[Settings], Any] | None = None,
        cleanup_timeout_seconds: float = 2.0,
    ) -> None:
        self._max_cached = max_cached
        self._service_factory = service_factory or AsyncLightRAGService
        self._cleanup_timeout_seconds = cleanup_timeout_seconds
        self._runtimes: dict[RuntimeCacheKey, Any] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._pending_cleanups: dict[str, asyncio.Task[None]] = {}
        self._cleanup_tasks: set[asyncio.Task[None]] = set()

    def _schedule_aborted_cleanup(
        self, lock_key: str, kb_id: str, service: Any
    ) -> asyncio.Task[None] | None:
        close = getattr(service, "close", None)
        if not callable(close):
            return None

        async def _cleanup() -> None:
            try:
                async with asyncio.timeout(self._cleanup_timeout_seconds):
                    await close()
            except BaseException:
                logger.warning("Error closing aborted runtime for kb=%s", kb_id, exc_info=True)

        task = asyncio.create_task(_cleanup())
        self._cleanup_tasks.add(task)
        self._pending_cleanups[lock_key] = task

        def _on_done(done_task: asyncio.Task[None]) -> None:
            self._cleanup_tasks.discard(done_task)
            if self._pending_cleanups.get(lock_key) is done_task:
                self._pending_cleanups.pop(lock_key, None)

        task.add_done_callback(_on_done)
        return task

    async def get_runtime(
        self,
        kb_id: str,
        settings: Settings,
        *,
        chunk_registry: ChunkRegistry | None = None,
        strategy_fingerprint: str | None = None,
        runtime_role: str = "active",
    ) -> Any:
        key = RuntimeCacheKey.from_settings(
            kb_id,
            settings,
            strategy_fingerprint=strategy_fingerprint,
            runtime_role=runtime_role,
        )
        cached = self._runtimes.get(key)
        if cached is not None and cached.initialized:
            operational_metrics.increment("runtime_cache_hit_total")
            return cached
        operational_metrics.increment("runtime_cache_miss_total")
        lock_key = f"{kb_id}:{runtime_role}"
        lock = self._locks.setdefault(lock_key, asyncio.Lock())
        async with lock:
            pending = self._pending_cleanups.get(lock_key)
            if pending is not None and not pending.done():
                await asyncio.shield(pending)
            cached = self._runtimes.get(key)
            if cached is not None and cached.initialized:
                operational_metrics.increment("runtime_cache_hit_after_lock_total")
                return cached
            await self._close_mismatched_kb_runtimes(kb_id, keep=key)
            if len(self._runtimes) >= self._max_cached:
                await self._evict_one()
            service = self._service_factory(settings)
            try:
                if chunk_registry is not None:
                    bind_registry = getattr(service, "bind_chunk_registry", None)
                    if not callable(bind_registry):
                        raise RuntimeError("runtime service does not support chunk registry binding")
                    bind_registry(chunk_registry)
                await service.initialize()
            except asyncio.CancelledError:
                self._runtimes.pop(key, None)
                self._schedule_aborted_cleanup(lock_key, kb_id, service)
                raise
            except BaseException:
                self._runtimes.pop(key, None)
                task = self._schedule_aborted_cleanup(lock_key, kb_id, service)
                if task is not None:
                    await asyncio.shield(task)
                raise
            self._runtimes[key] = service
            logger.info(
                "Runtime created kb=%s role=%s backend=%s generation=%s workspace=%s",
                kb_id,
                runtime_role,
                key.vector_backend,
                key.generation,
                key.workspace,
            )
            return service

    async def close_runtime(self, kb_id: str) -> None:
        pending_keys = [
            lock_key
            for lock_key in list(self._pending_cleanups)
            if lock_key == kb_id or lock_key.startswith(f"{kb_id}:")
        ]
        for lock_key in pending_keys:
            task = self._pending_cleanups.get(lock_key)
            if task is not None and not task.done():
                await task
        keys = [key for key in self._runtimes if key.kb_id == kb_id]
        for key in keys:
            service = self._runtimes.pop(key)
            try:
                await service.close()
            except Exception:
                logger.warning("Error closing runtime for kb=%s", kb_id, exc_info=True)
        for lock_key in [k for k in self._locks if k == kb_id or k.startswith(f"{kb_id}:")]:
            self._locks.pop(lock_key, None)

    async def evict_runtime(self, kb_id: str) -> None:
        await self.close_runtime(kb_id)

    async def close_all(self) -> None:
        pending = [task for task in list(self._cleanup_tasks) if not task.done()]
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        for kb_id in {key.kb_id for key in self._runtimes}:
            await self.close_runtime(kb_id)
        self._locks.clear()

    def is_cached(self, kb_id: str) -> bool:
        return any(key.kb_id == kb_id for key in self._runtimes)

    async def _close_mismatched_kb_runtimes(self, kb_id: str, *, keep: RuntimeCacheKey) -> None:
        for key in [
            key
            for key in self._runtimes
            if key.kb_id == kb_id and key.runtime_role == keep.runtime_role and key != keep
        ]:
            service = self._runtimes.pop(key)
            await service.close()

    async def _evict_one(self) -> None:
        if self._runtimes:
            key = next(iter(self._runtimes))
            service = self._runtimes.pop(key)
            try:
                await service.close()
            except Exception:
                logger.warning("Error evicting runtime for kb=%s", key.kb_id, exc_info=True)
