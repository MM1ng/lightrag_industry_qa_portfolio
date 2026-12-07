"""Fail-safe asynchronous external reranker boundary."""

from __future__ import annotations

import asyncio
import math
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import httpx

DASHSCOPE_RERANK_ENDPOINT = (
    "https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank"
)

RerankProvider = Callable[
    [str, Sequence[Mapping[str, Any]]], Awaitable[Sequence[tuple[Mapping[str, Any], float]]]
]


class RerankRuntimeBlocked(RuntimeError):
    """Raised when strict evaluation cannot produce a valid rerank result."""


@dataclass(frozen=True, slots=True)
class RerankerResult:
    candidates: tuple[dict[str, Any], ...]
    trace_candidates: tuple[dict[str, Any], ...]
    enabled: bool
    provider: str
    latency_ms: float
    candidate_count: int
    final_count: int
    fallback_reason: str | None


class RerankerRuntime:
    def __init__(
        self,
        *,
        provider: RerankProvider | None,
        timeout_seconds: float = 2.0,
        provider_name: str = "custom",
        allow_fallback: bool = True,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("reranker timeout must be positive")
        self._provider = provider
        self._timeout_seconds = timeout_seconds
        self._provider_name = provider_name
        self._allow_fallback = allow_fallback

    async def rerank(
        self,
        query: str,
        candidates: Sequence[Mapping[str, Any]],
        *,
        limit: int,
    ) -> RerankerResult:
        if limit <= 0:
            raise ValueError("reranker limit must be positive")
        started = time.perf_counter()
        baseline = tuple(dict(candidate) for candidate in candidates)
        if self._provider is None:
            if not self._allow_fallback:
                raise RerankRuntimeBlocked("provider_unavailable")
            return self._fallback(baseline[:limit], started, "provider_unavailable")
        try:
            ranked = await asyncio.wait_for(
                self._provider(query, baseline), timeout=self._timeout_seconds
            )
            by_identity = {
                str(candidate.get("child_chunk_id") or ""): candidate for candidate in baseline
            }
            scored: list[tuple[int, dict[str, Any], float]] = []
            seen_child_ids: set[str] = set()
            for index, pair in enumerate(ranked):
                if not isinstance(pair, (tuple, list)) or len(pair) != 2:
                    continue
                candidate, score = pair
                if (
                    not isinstance(candidate, Mapping)
                    or isinstance(score, bool)
                    or not isinstance(score, (int, float))
                ):
                    continue
                numeric_score = float(score)
                if not math.isfinite(numeric_score):
                    continue
                child_id = str(candidate.get("child_chunk_id") or "")
                if not child_id or child_id in seen_child_ids:
                    continue
                original = by_identity.get(child_id)
                if original is None:
                    continue
                seen_child_ids.add(child_id)
                enriched = dict(original)
                enriched["rerank_score"] = numeric_score
                scored.append((index, enriched, numeric_score))
            if not scored:
                if not self._allow_fallback:
                    raise RerankRuntimeBlocked("invalid_provider_result")
                return self._fallback(baseline[:limit], started, "invalid_provider_result")
            scored.sort(key=lambda item: (-item[2], item[0]))
            trace_candidates = tuple(
                {**item[1], "rerank_rank": rank}
                for rank, item in enumerate(scored, 1)
            )
            final = tuple(item[1] for item in scored[:limit])
            return RerankerResult(
                candidates=final,
                trace_candidates=trace_candidates,
                enabled=True,
                provider=self._provider_name,
                latency_ms=(time.perf_counter() - started) * 1000,
                candidate_count=len(baseline),
                final_count=len(final),
                fallback_reason=None,
            )
        except RerankRuntimeBlocked:
            raise
        except TimeoutError:
            if not self._allow_fallback:
                raise RerankRuntimeBlocked("timeout")
            return self._fallback(baseline[:limit], started, "timeout")
        except Exception:
            if not self._allow_fallback:
                raise RerankRuntimeBlocked("provider_failure")
            return self._fallback(baseline[:limit], started, "provider_failure")

    def _fallback(
        self, baseline: tuple[dict[str, Any], ...], started: float, reason: str
    ) -> RerankerResult:
        return RerankerResult(
            candidates=baseline,
            trace_candidates=tuple(
                {**candidate, "rerank_rank": rank}
                for rank, candidate in enumerate(baseline, 1)
            ),
            enabled=False,
            provider=self._provider_name,
            latency_ms=(time.perf_counter() - started) * 1000,
            candidate_count=len(baseline),
            final_count=len(baseline),
            fallback_reason=reason,
        )


def build_dashscope_rerank_provider(
    *,
    api_key: str,
    model: str = "qwen3-rerank",
    endpoint: str | None = None,
    timeout_seconds: float = 10.0,
) -> RerankProvider:
    """Create an async DashScope text-rerank provider compatible with ``RerankerRuntime``."""
    target_endpoint = (endpoint or DASHSCOPE_RERANK_ENDPOINT).strip()
    if not api_key or not api_key.strip():
        raise ValueError("api_key is required for DashScope rerank provider")

    async def _provider(
        query: str, candidates: Sequence[Mapping[str, Any]]
    ) -> Sequence[tuple[Mapping[str, Any], float]]:
        if not candidates:
            return ()
        documents = [
            str(c.get("content") or c.get("text") or "") for c in candidates
        ]
        payload = {
            "model": model,
            "input": {"query": query, "documents": documents},
            "parameters": {"top_n": len(documents), "return_documents": False},
        }
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        async with httpx.AsyncClient(timeout=timeout_seconds) as client:
            response = await client.post(target_endpoint, json=payload, headers=headers)
            response.raise_for_status()
            body = response.json()
        raw_results = (body.get("output") or {}).get("results") or body.get("results")
        if not isinstance(raw_results, list):
            raise ValueError("DashScope rerank response missing results list")
        pairs: list[tuple[Mapping[str, Any], float]] = []
        for item in raw_results:
            if not isinstance(item, Mapping):
                continue
            idx = item.get("index")
            score = item.get("relevance_score")
            if isinstance(idx, int) and not isinstance(idx, bool) and 0 <= idx < len(candidates) and isinstance(score, (int, float)):
                pairs.append((candidates[idx], float(score)))
        return pairs

    return _provider


__all__ = [
    "DASHSCOPE_RERANK_ENDPOINT",
    "RerankProvider",
    "RerankRuntimeBlocked",
    "RerankerResult",
    "RerankerRuntime",
    "build_dashscope_rerank_provider",
]
