"""Environment-only configuration and non-destructive index compatibility checks."""

from __future__ import annotations

import hashlib
import json
import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv

from industrial_rag.vector_collections import VectorBackend

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_BAILIAN_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
SUPPORTED_QUERY_MODES = (
    "mix",
    "hybrid",
    "local",
    "global",
    "naive",
)
INDEX_METADATA_FILENAME = "industrial_rag_index.json"
DEFAULT_LLM_MODELS = (
    "deepseek-v4.1-flash-1017",
    "qwen3.8-flash",
    "qwen3.6-plus",
    "qwen3.6-flash",
    "qwen-plus",
    "qwen3.5-flash-2026-02-23",
)

# Minimum bearer-token length for ``SERVICE_API_KEY`` / ``ADMIN_API_KEY``.
# 32 characters matches the 256-bit entropy produced by
# ``secrets.token_urlsafe(32)`` and is the smallest value that keeps a
# brute-force/length-extension resistant token in every deployed environment.
API_KEY_MIN_LENGTH = 32

# Environments where a too-short key refuses to start.  ``local_dev`` is
# intentionally excluded: it only warns so that local iteration and the
# existing short-key test fixtures keep working.
KEY_LENGTH_ENFORCED_ENVIRONMENTS = frozenset({"local_staging", "staging", "production"})

# Anonymous (uncredentialed) browser surface rate limits, per client IP per
# minute.  0 disables the corresponding bucket.  Feedback gets a tighter budget
# because it writes rows; the rest of the anonymous surface shares one bucket.
DEFAULT_PUBLIC_RATE_LIMIT_PER_MINUTE = 30
DEFAULT_FEEDBACK_RATE_LIMIT_PER_MINUTE = 5

# Voice defaults. ASR and TTS are billed per call, so the feature ships off and
# carries its own tighter budget when enabled.
DEFAULT_VOICE_RATE_LIMIT_PER_MINUTE = 10
DEFAULT_VOICE_MAX_AUDIO_BYTES = 5_242_880
DEFAULT_VOICE_MAX_AUDIO_SECONDS = 60
DEFAULT_VOICE_TTS_MAX_CHARS = 600
# Upper bound on billed synthesis calls per request: an unexpectedly long
# answer costs a known maximum instead of an open-ended number of calls.
DEFAULT_VOICE_TTS_MAX_SEGMENTS = 8
# Measured on 2026-11-12 against the real upstream with IRA_VOICE_ENABLED=true:
# one 600-char segment took 88.7 s to synthesize, so the previous 60 s ceiling
# turned a legitimate long answer into VOICE_UPSTREAM_UNAVAILABLE.
DEFAULT_VOICE_TIMEOUT_SECONDS = 120.0
# Wall-clock budget for the whole speak request. Segments synthesize one after
# another, so without a bound an unexpectedly long answer could hold a browser
# for many minutes while still costing billed calls.
DEFAULT_VOICE_TTS_BUDGET_SECONDS = 120.0


def validate_api_key_length(name: str, value: str | None, environment: str) -> None:
    """Enforce the minimum API key length policy.

    ``None`` never participates in the length check: an absent key is a
    fail-closed condition handled by the API authentication middleware, not a
    "weak secret" condition.  Enforced environments raise, ``local_dev`` only
    logs a warning so local development stays frictionless.

    Args:
        name: Environment variable name, used in the error/log message.
        value: Configured key value, or ``None`` when unset.
        environment: ``IRA_DEPLOYMENT_ENVIRONMENT`` value.

    Raises:
        ValueError: If the key is shorter than ``API_KEY_MIN_LENGTH`` and the
            deployment environment requires a strong key.
    """
    if value is None:
        return
    if len(value) >= API_KEY_MIN_LENGTH:
        return
    if environment in KEY_LENGTH_ENFORCED_ENVIRONMENTS:
        raise ValueError(
            f"{name} 长度必须不少于 {API_KEY_MIN_LENGTH} 个字符"
            f"（当前长度 {len(value)}，IRA_DEPLOYMENT_ENVIRONMENT={environment}）；"
            '可用 python -c "import secrets;print(secrets.token_urlsafe(32))" 生成'
        )
    logger.warning(
        "%s is shorter than the recommended %d characters (current length %d); "
        "allowed only when IRA_DEPLOYMENT_ENVIRONMENT=%s",
        name,
        API_KEY_MIN_LENGTH,
        len(value),
        environment,
    )


class StorageCompatibilityError(RuntimeError):
    """Existing LightRAG data cannot safely be reused by this embedding configuration."""


@dataclass(frozen=True, slots=True)
class Settings:
    """Validated runtime settings for the single LightRAG knowledge base."""

    api_key: str = field(repr=False)
    service_api_key: str | None = field(default=None, repr=False)
    admin_api_key: str | None = field(default=None, repr=False)
    deployment_environment: str = "local_dev"
    llm_base_url: str = DEFAULT_BAILIAN_BASE_URL
    llm_model: str = "deepseek-v4.1-flash-1017"
    llm_fallback_models: tuple[str, ...] = ()
    model_fallback_enabled: bool = True
    llm_max_async: int = 8
    # ``None`` keeps the provider default; ``False`` asks hybrid-reasoning models
    # (Qwen3 family) to answer without a thinking phase.  Thinking models spend
    # the completion budget on ``reasoning_content`` first, which can leave the
    # visible answer empty and starve the grounding layer.
    llm_enable_thinking: bool | None = None
    embedding_model: str = "text-embedding-v4"
    embedding_dim: int = 1024
    chunk_token_size: int = 1600
    working_dir: Path = PROJECT_ROOT / "lightrag_storage"
    vector_backend: VectorBackend = VectorBackend.nano
    qdrant_url: str | None = None
    qdrant_api_key: str | None = field(default=None, repr=False)
    qdrant_collection_prefix: str = "ira_qdrant"
    qdrant_generation: str | None = None
    qdrant_kb_id: str | None = None
    qdrant_expected_minor: str = "1.13"
    generation_epoch: int = 0
    enable_llm_cache: bool = True
    query_normalization_enabled: bool = False
    answer_grounding_enabled: bool = False
    grounding_audit_enabled: bool = False
    evidence_selection_diversity_enabled: bool = False
    evidence_completion_enabled: bool = False
    evidence_completion_max: int = 2
    # Phase 10B-3I experimental controls.  These are deliberately fail-closed
    # and are not wired into the query path by this change.
    support_validator_v2_enabled: bool = False
    structured_generation_enabled: bool = False
    supplemental_retrieval_enabled: bool = False
    # Phase 10B-3J controls are fail-closed; query-path wiring opts in explicitly.
    claim_citation_pruning_enabled: bool = False
    grounding_false_negative_recovery_enabled: bool = False
    coverage_aware_selection_enabled: bool = False
    partial_generation_enabled: bool = False
    structured_citation_output_enabled: bool = False
    phase10b_query_mode: str = "mix"
    phase10b_top_k: int = 12
    phase10b_chunk_top_k: int = 20
    sparse_retrieval_enabled: bool = False
    sparse_top_k: int = 20
    rrf_k: int = 60
    reranker_enabled: bool = False
    reranker_mode: Literal["always", "conditional", "off"] = "always"
    reranker_timeout_seconds: float = 2.0
    reranker_model: str = "qwen3-rerank"
    reranker_endpoint: str | None = None
    procedure_retrieval_enabled: bool = False
    toc_penalty_enabled: bool = False
    bm25_doc_prefix_enabled: bool = False
    procedure_max_linked_pages: int = 2
    qa_request_timeout_seconds: float = 180.0
    validation_base_url: str | None = None
    validation_artifact_dir: Path = PROJECT_ROOT / "artifacts" / "validation-runs"
    validation_max_age_seconds: int = 3600
    retrieval_trace_ttl_seconds: int = 86_400
    online_eval_sample_rate: float = 0.0
    online_eval_judge_model: str | None = None
    online_eval_timeout_seconds: float = 45.0
    online_eval_max_concurrency: int = 2
    # Anonymous browser surface limits (requests/minute/client, 0 disables).
    public_rate_limit_per_minute: int = DEFAULT_PUBLIC_RATE_LIMIT_PER_MINUTE
    feedback_rate_limit_per_minute: int = DEFAULT_FEEDBACK_RATE_LIMIT_PER_MINUTE
    # Voice (speech input / spoken answers). Disabled by default because ASR and
    # TTS are billed per call.
    voice_enabled: bool = False
    voice_asr_model: str = "qwen3-asr-flash"
    voice_tts_model: str = "qwen3-tts-flash"
    voice_tts_voice: str = "Cherry"
    voice_max_audio_bytes: int = DEFAULT_VOICE_MAX_AUDIO_BYTES
    voice_max_audio_seconds: int = DEFAULT_VOICE_MAX_AUDIO_SECONDS
    voice_tts_max_chars: int = DEFAULT_VOICE_TTS_MAX_CHARS
    voice_tts_max_segments: int = DEFAULT_VOICE_TTS_MAX_SEGMENTS
    voice_timeout_seconds: float = DEFAULT_VOICE_TIMEOUT_SECONDS
    voice_tts_budget_seconds: float = DEFAULT_VOICE_TTS_BUDGET_SECONDS
    voice_rate_limit_per_minute: int = DEFAULT_VOICE_RATE_LIMIT_PER_MINUTE
    # Off by default: trusting ``X-Forwarded-For`` without a sanitising proxy in
    # front of the API lets a client forge its own rate-limit identity.
    trust_proxy_headers: bool = False
    # LightRAG per-generation isolation token. Derived per knowledge base by
    # settings_for_knowledge_base(); None keeps the legacy layout (workspace="")
    # used by pre-generation knowledge bases.
    vector_workspace: str | None = None
    mineru_enabled: bool = False
    mineru_api_base_url: str = "https://mineru.net"
    mineru_api_key: str | None = field(default=None, repr=False)
    mineru_api_version: str = "v4"
    mineru_request_timeout: float = 60.0
    mineru_task_timeout: float = 600.0
    mineru_poll_interval: float = 3.0
    mineru_max_retries: int = 3
    mineru_fallback_to_pymupdf: bool = True
    mineru_save_raw_response: bool = True
    query_rewrite_llm_enabled: bool = False
    query_rewrite_model: str | None = None

    def __post_init__(self) -> None:
        if (
            self.service_api_key is not None
            and self.admin_api_key is not None
            and self.service_api_key == self.admin_api_key
        ):
            raise ValueError("SERVICE_API_KEY 与 ADMIN_API_KEY 不得配置为相同值")
        if self.deployment_environment in {"local_staging", "staging", "production"} and (
            self.service_api_key is None or self.admin_api_key is None
        ):
            raise ValueError("staging/production 必须同时配置 SERVICE_API_KEY 和 ADMIN_API_KEY")
        validate_api_key_length(
            "SERVICE_API_KEY", self.service_api_key, self.deployment_environment
        )
        validate_api_key_length("ADMIN_API_KEY", self.admin_api_key, self.deployment_environment)
        if not isinstance(self.vector_backend, VectorBackend):
            object.__setattr__(self, "vector_backend", VectorBackend(self.vector_backend))
        if self.vector_backend is VectorBackend.qdrant and not self.qdrant_url:
            raise ValueError("VECTOR_BACKEND=qdrant 时必须配置 QDRANT_URL")
        if self.phase10b_query_mode not in SUPPORTED_QUERY_MODES:
            raise ValueError(
                f"PHASE10B_QUERY_MODE 必须为 {SUPPORTED_QUERY_MODES} 之一"
            )
        if self.phase10b_top_k <= 0 or self.phase10b_chunk_top_k < self.phase10b_top_k:
            raise ValueError("PHASE10B_TOP_K 必须为正数且 CHUNK_TOP_K 必须不小于 TOP_K")
        if not 1 <= self.procedure_max_linked_pages <= 5:
            raise ValueError("QA_PROCEDURE_MAX_LINKED_PAGES 必须在 1 到 5 之间")
        if not self.llm_model.strip():
            raise ValueError("LLM_MODEL 不能为空")
        if not self.llm_fallback_models:
            object.__setattr__(
                self,
                "llm_fallback_models",
                tuple(model for model in DEFAULT_LLM_MODELS if model != self.llm_model),
            )
        if not all(model.strip() for model in self.llm_fallback_models):
            raise ValueError("LLM_FALLBACK_MODELS 不能包含空模型名")
        if len(set(self.llm_models)) != len(self.llm_models):
            raise ValueError("LLM_MODEL 与 LLM_FALLBACK_MODELS 不能重复")
        if self.qa_request_timeout_seconds <= 0:
            raise ValueError("qa_request_timeout_seconds 必须为正数")
        if self.public_rate_limit_per_minute < 0:
            raise ValueError("IRA_PUBLIC_RATE_LIMIT_PER_MINUTE 不能为负数")
        if self.feedback_rate_limit_per_minute < 0:
            raise ValueError("IRA_FEEDBACK_RATE_LIMIT_PER_MINUTE 不能为负数")
        if not 0.0 <= self.online_eval_sample_rate <= 1.0:
            raise ValueError("ONLINE_EVAL_SAMPLE_RATE 必须在 0.0 到 1.0 之间")
        if self.online_eval_timeout_seconds <= 0:
            raise ValueError("ONLINE_EVAL_TIMEOUT_SECONDS 必须为正数")
        if self.online_eval_max_concurrency < 1:
            raise ValueError("ONLINE_EVAL_MAX_CONCURRENCY 不能小于 1")

    @property
    def llm_models(self) -> tuple[str, ...]:
        """Ordered model chain, starting with the currently preferred model."""

        return (self.llm_model, *self.llm_fallback_models)

    @classmethod
    def from_mapping(cls, values: Mapping[str, str | None]) -> Settings:
        api_key = (values.get("DASHSCOPE_API_KEY") or "").strip()
        service_api_key = (values.get("SERVICE_API_KEY") or "").strip() or None
        admin_api_key = (values.get("ADMIN_API_KEY") or "").strip() or None
        deployment_environment = (
            values.get("IRA_DEPLOYMENT_ENVIRONMENT") or "local_dev"
        ).strip().lower()
        base_url = (values.get("LLM_BASE_URL") or DEFAULT_BAILIAN_BASE_URL).rstrip("/")
        llm_model = (values.get("LLM_MODEL") or DEFAULT_LLM_MODELS[0]).strip()
        model_fallback_enabled = (
            (values.get("MODEL_FALLBACK_ENABLED") or "true").strip().lower() != "false"
        )
        fallback_value = values.get("LLM_FALLBACK_MODELS")
        if fallback_value is None or not fallback_value.strip():
            llm_fallback_models = tuple(model for model in DEFAULT_LLM_MODELS if model != llm_model)
        else:
            llm_fallback_models = tuple(model.strip() for model in fallback_value.split(","))
        embedding_model = (values.get("EMBEDDING_MODEL") or "text-embedding-v4").strip()
        try:
            embedding_dim = int(values.get("EMBEDDING_DIM") or "1024")
        except ValueError as error:
            raise ValueError("EMBEDDING_DIM 必须是整数") from error
        try:
            chunk_token_size = int(values.get("LIGHTRAG_CHUNK_TOKEN_SIZE") or "1600")
        except ValueError as error:
            raise ValueError("LIGHTRAG_CHUNK_TOKEN_SIZE 必须是整数") from error
        if chunk_token_size < 512:
            raise ValueError("LIGHTRAG_CHUNK_TOKEN_SIZE 不能小于 512")
        try:
            llm_max_async = int(values.get("LLM_MAX_ASYNC") or "8")
        except ValueError as error:
            raise ValueError("LLM_MAX_ASYNC 必须是整数") from error
        if not 1 <= llm_max_async <= 32:
            raise ValueError("LLM_MAX_ASYNC 必须在 1 到 32 之间")
        raw_enable_thinking = (values.get("LLM_ENABLE_THINKING") or "").strip().lower()
        if raw_enable_thinking in ("", "auto"):
            llm_enable_thinking: bool | None = None
        elif raw_enable_thinking in ("true", "1", "yes"):
            llm_enable_thinking = True
        elif raw_enable_thinking in ("false", "0", "no"):
            llm_enable_thinking = False
        else:
            raise ValueError("LLM_ENABLE_THINKING 必须是 true/false 或留空")
        raw_working_dir = values.get("LIGHTRAG_WORKING_DIR") or "./lightrag_storage"
        working_dir = Path(raw_working_dir)
        if not working_dir.is_absolute():
            working_dir = PROJECT_ROOT / working_dir
        raw_vector_backend = (values.get("VECTOR_BACKEND") or VectorBackend.nano.value).strip().lower()
        try:
            vector_backend = VectorBackend(raw_vector_backend)
        except ValueError as error:
            raise ValueError("VECTOR_BACKEND 必须为 nano 或 qdrant") from error
        qdrant_url = (values.get("QDRANT_URL") or "").strip().rstrip("/") or None
        qdrant_api_key = (values.get("QDRANT_API_KEY") or "").strip() or None
        qdrant_collection_prefix = (
            values.get("QDRANT_COLLECTION_PREFIX") or "ira_qdrant"
        ).strip()
        qdrant_generation = (values.get("QDRANT_GENERATION") or "").strip() or None
        qdrant_kb_id = (values.get("QDRANT_KB_ID") or "").strip() or None
        qdrant_expected_minor = (
            values.get("QDRANT_EXPECTED_MINOR") or "1.13"
        ).strip()
        enable_llm_cache = (
            (values.get("ENABLE_LLM_CACHE") or "true").strip().lower() != "false"
        )
        query_normalization_enabled = (
            (values.get("QA_QUERY_NORMALIZATION_ENABLED") or "false").strip().lower()
            == "true"
        )
        answer_grounding_enabled = (
            (values.get("QA_ANSWER_GROUNDING_ENABLED") or "false").strip().lower() == "true"
        )
        grounding_audit_enabled = (
            (values.get("QA_GROUNDING_AUDIT_ENABLED") or "false").strip().lower() == "true"
        )
        evidence_selection_diversity_enabled = (
            (values.get("QA_EVIDENCE_SELECTION_DIVERSITY_ENABLED") or "false").strip().lower() == "true"
        )
        evidence_completion_enabled = (
            (values.get("QA_EVIDENCE_COMPLETION_ENABLED") or "false").strip().lower() == "true"
        )
        support_validator_v2_enabled = (
            (values.get("QA_SUPPORT_VALIDATOR_V2_ENABLED") or "false").strip().lower()
            == "true"
        )
        structured_generation_enabled = (
            (values.get("QA_STRUCTURED_GENERATION_ENABLED") or "false").strip().lower()
            == "true"
        )
        supplemental_retrieval_enabled = (
            (values.get("QA_SUPPLEMENTAL_RETRIEVAL_ENABLED") or "false").strip().lower()
            == "true"
        )
        claim_citation_pruning_enabled = (
            (values.get("QA_CLAIM_CITATION_PRUNING_ENABLED") or "false").strip().lower()
            == "true"
        )
        grounding_false_negative_recovery_enabled = (
            (values.get("QA_GROUNDING_FALSE_NEGATIVE_RECOVERY_ENABLED") or "false").strip().lower()
            == "true"
        )
        coverage_aware_selection_enabled = (
            (values.get("QA_COVERAGE_AWARE_SELECTION_ENABLED") or "false").strip().lower()
            == "true"
        )
        partial_generation_enabled = (
            (values.get("QA_PARTIAL_GENERATION_ENABLED") or "false").strip().lower()
            == "true"
        )
        structured_citation_output_enabled = (
            (values.get("QA_STRUCTURED_CITATION_OUTPUT_ENABLED") or "false")
            .strip()
            .lower()
            == "true"
        )
        sparse_retrieval_enabled = (
            (values.get("QA_SPARSE_RETRIEVAL_ENABLED") or "false").strip().lower() == "true"
        )
        reranker_enabled = (
            (values.get("QA_RERANKER_ENABLED") or "false").strip().lower() == "true"
        )
        raw_reranker_mode = (values.get("QA_RERANKER_MODE") or "always").strip().lower()
        if raw_reranker_mode not in {"always", "conditional", "off"}:
            raise ValueError("QA_RERANKER_MODE 必须是 always、conditional 或 off")
        reranker_mode: Literal["always", "conditional", "off"] = raw_reranker_mode  # type: ignore[assignment]
        procedure_retrieval_enabled = (
            (values.get("QA_PROCEDURE_RETRIEVAL_ENABLED") or "false").strip().lower() == "true"
        )
        toc_penalty_enabled = (
            (values.get("QA_TOC_PENALTY_ENABLED") or "false").strip().lower() == "true"
        )
        bm25_doc_prefix_enabled = (
            (values.get("QA_BM25_DOC_PREFIX_ENABLED") or "false").strip().lower() == "true"
        )
        try:
            procedure_max_linked_pages = int(
                values.get("QA_PROCEDURE_MAX_LINKED_PAGES") or "2"
            )
        except ValueError as error:
            raise ValueError("QA_PROCEDURE_MAX_LINKED_PAGES 必须是整数") from error
        if not 1 <= procedure_max_linked_pages <= 5:
            raise ValueError("QA_PROCEDURE_MAX_LINKED_PAGES 必须在 1 到 5 之间")
        try:
            evidence_completion_max = int(values.get("QA_EVIDENCE_COMPLETION_MAX") or "2")
        except ValueError as error:
            raise ValueError("QA_EVIDENCE_COMPLETION_MAX 必须是整数") from error
        if not 0 <= evidence_completion_max <= 2:
            raise ValueError("QA_EVIDENCE_COMPLETION_MAX 必须在 0 到 2 之间")
        phase10b_query_mode = (values.get("PHASE10B_QUERY_MODE") or "mix").strip().lower()
        try:
            phase10b_top_k = int(values.get("PHASE10B_TOP_K") or "12")
            phase10b_chunk_top_k = int(values.get("PHASE10B_CHUNK_TOP_K") or "20")
            sparse_top_k = int(values.get("QA_SPARSE_TOP_K") or "20")
            rrf_k = int(values.get("QA_RRF_K") or "60")
            reranker_timeout_seconds = float(values.get("QA_RERANKER_TIMEOUT_SECONDS") or "2.0")
        except ValueError as error:
            raise ValueError("检索 top-k、RRF k 和 reranker timeout 配置格式无效") from error
        reranker_model = (values.get("QA_RERANKER_MODEL") or "qwen3-rerank").strip()
        if not reranker_model:
            raise ValueError("QA_RERANKER_MODEL 不能为空")
        reranker_endpoint = (values.get("QA_RERANKER_ENDPOINT") or "").strip() or None
        if phase10b_top_k <= 0 or phase10b_chunk_top_k < phase10b_top_k:
            raise ValueError("PHASE10B_TOP_K 和 PHASE10B_CHUNK_TOP_K 配置无效")
        if sparse_top_k <= 0 or rrf_k < 0 or reranker_timeout_seconds <= 0:
            raise ValueError("Sparse/RRF/Reranker 配置必须为有效正数")
        try:
            qa_request_timeout_seconds = float(
                values.get("QA_REQUEST_TIMEOUT_SECONDS") or "180"
            )
        except ValueError as error:
            raise ValueError("QA_REQUEST_TIMEOUT_SECONDS 必须是数字") from error
        if qa_request_timeout_seconds <= 0:
            raise ValueError("QA_REQUEST_TIMEOUT_SECONDS 必须为正数")
        validation_base_url = (
            values.get("VALIDATION_BASE_URL") or ""
        ).strip().rstrip("/") or None
        raw_validation_dir = values.get("VALIDATION_ARTIFACT_DIR") or (
            str(Path(values["KB_DATA_ROOT"]) / "artifacts" / "validation-runs")
            if values.get("KB_DATA_ROOT")
            else "./artifacts/validation-runs"
        )
        validation_artifact_dir = Path(raw_validation_dir)
        if not validation_artifact_dir.is_absolute():
            validation_artifact_dir = PROJECT_ROOT / validation_artifact_dir
        try:
            validation_max_age_seconds = int(
                values.get("VALIDATION_MAX_AGE_SECONDS") or "3600"
            )
        except ValueError as error:
            raise ValueError("VALIDATION_MAX_AGE_SECONDS 必须是整数") from error
        if validation_max_age_seconds < 60:
            raise ValueError("VALIDATION_MAX_AGE_SECONDS 不能小于 60")
        try:
            retrieval_trace_ttl_seconds = int(
                values.get("RETRIEVAL_TRACE_TTL_SECONDS") or "86400"
            )
        except ValueError as error:
            raise ValueError("RETRIEVAL_TRACE_TTL_SECONDS 必须是整数") from error
        if not 60 <= retrieval_trace_ttl_seconds <= 604_800:
            raise ValueError(
                "RETRIEVAL_TRACE_TTL_SECONDS 必须在 60 到 604800 之间"
            )
        try:
            public_rate_limit_per_minute = int(
                values.get("IRA_PUBLIC_RATE_LIMIT_PER_MINUTE")
                or str(DEFAULT_PUBLIC_RATE_LIMIT_PER_MINUTE)
            )
        except ValueError as error:
            raise ValueError("IRA_PUBLIC_RATE_LIMIT_PER_MINUTE 必须是整数") from error
        if public_rate_limit_per_minute < 0:
            raise ValueError("IRA_PUBLIC_RATE_LIMIT_PER_MINUTE 不能为负数")
        try:
            feedback_rate_limit_per_minute = int(
                values.get("IRA_FEEDBACK_RATE_LIMIT_PER_MINUTE")
                or str(DEFAULT_FEEDBACK_RATE_LIMIT_PER_MINUTE)
            )
        except ValueError as error:
            raise ValueError("IRA_FEEDBACK_RATE_LIMIT_PER_MINUTE 必须是整数") from error
        if feedback_rate_limit_per_minute < 0:
            raise ValueError("IRA_FEEDBACK_RATE_LIMIT_PER_MINUTE 不能为负数")

        def _voice_bool(name: str, default: bool) -> bool:
            raw = (values.get(name) or "").strip().lower()
            if not raw:
                return default
            return raw in {"1", "true", "yes", "on"}

        def _voice_int(name: str, default: int, *, minimum: int) -> int:
            raw = (values.get(name) or "").strip()
            if not raw:
                return default
            try:
                parsed = int(raw)
            except ValueError as error:
                raise ValueError(f"{name} 必须是整数") from error
            if parsed < minimum:
                raise ValueError(f"{name} 不能小于 {minimum}")
            return parsed

        def _voice_float(name: str, default: float, *, exclusive_minimum: float) -> float:
            raw = (values.get(name) or "").strip()
            if not raw:
                return default
            try:
                parsed = float(raw)
            except ValueError as error:
                raise ValueError(f"{name} 必须是数字") from error
            if parsed <= exclusive_minimum:
                raise ValueError(f"{name} 必须大于 {exclusive_minimum}")
            return parsed

        voice_enabled = _voice_bool("IRA_VOICE_ENABLED", False)
        voice_asr_model = (values.get("IRA_VOICE_ASR_MODEL") or "qwen3-asr-flash").strip()
        voice_tts_model = (values.get("IRA_VOICE_TTS_MODEL") or "qwen3-tts-flash").strip()
        voice_tts_voice = (values.get("IRA_VOICE_TTS_VOICE") or "Cherry").strip()
        voice_max_audio_bytes = _voice_int(
            "IRA_VOICE_MAX_AUDIO_BYTES", DEFAULT_VOICE_MAX_AUDIO_BYTES, minimum=1024
        )
        voice_max_audio_seconds = _voice_int(
            "IRA_VOICE_MAX_AUDIO_SECONDS", DEFAULT_VOICE_MAX_AUDIO_SECONDS, minimum=1
        )
        voice_tts_max_chars = _voice_int(
            "IRA_VOICE_TTS_MAX_CHARS", DEFAULT_VOICE_TTS_MAX_CHARS, minimum=1
        )
        voice_tts_max_segments = _voice_int(
            "IRA_VOICE_TTS_MAX_SEGMENTS", DEFAULT_VOICE_TTS_MAX_SEGMENTS, minimum=1
        )
        voice_timeout_seconds = _voice_float(
            "IRA_VOICE_TIMEOUT_SECONDS",
            DEFAULT_VOICE_TIMEOUT_SECONDS,
            exclusive_minimum=0.0,
        )
        voice_tts_budget_seconds = _voice_float(
            "IRA_VOICE_TTS_BUDGET_SECONDS",
            DEFAULT_VOICE_TTS_BUDGET_SECONDS,
            exclusive_minimum=0.0,
        )
        voice_rate_limit_per_minute = _voice_int(
            "IRA_VOICE_RATE_LIMIT_PER_MINUTE",
            DEFAULT_VOICE_RATE_LIMIT_PER_MINUTE,
            minimum=0,
        )

        trust_proxy_headers = (
            values.get("IRA_TRUST_PROXY_HEADERS") or ""
        ).strip().lower() in {"1", "true", "yes", "on"}

        online_eval_sample_rate = _voice_float(
            "ONLINE_EVAL_SAMPLE_RATE",
            0.0,
            exclusive_minimum=-1.0,
        )
        online_eval_judge_model = (values.get("ONLINE_EVAL_JUDGE_MODEL") or "").strip() or None
        online_eval_timeout_seconds = _voice_float(
            "ONLINE_EVAL_TIMEOUT_SECONDS",
            45.0,
            exclusive_minimum=0.0,
        )
        online_eval_max_concurrency = _voice_int(
            "ONLINE_EVAL_MAX_CONCURRENCY",
            2,
            minimum=1,
        )

        if not api_key:
            raise ValueError("必须通过环境变量 DASHSCOPE_API_KEY 提供百炼密钥")
        if base_url != DEFAULT_BAILIAN_BASE_URL:
            raise ValueError("LLM_BASE_URL 必须使用阿里云百炼北京 OpenAI 兼容端点")
        if embedding_model != "text-embedding-v4":
            raise ValueError("EMBEDDING_MODEL 必须为 text-embedding-v4")
        if embedding_dim != 1024:
            raise ValueError("EMBEDDING_DIM 必须为 1024")

        # MinerU config — defaults to disabled
        mineru_enabled = (values.get("MINERU_ENABLED") or "").strip().lower() == "true"
        mineru_api_base_url = (values.get("MINERU_API_BASE_URL") or "https://mineru.net").rstrip("/")
        mineru_api_key = (values.get("MINERU_API_KEY") or "").strip() or None
        mineru_api_version = (values.get("MINERU_API_VERSION") or "v4").strip()
        try:
            mineru_request_timeout = float(values.get("MINERU_REQUEST_TIMEOUT_SECONDS") or "60")
        except ValueError:
            mineru_request_timeout = 60.0
        try:
            mineru_task_timeout = float(values.get("MINERU_TASK_TIMEOUT_SECONDS") or "600")
        except ValueError:
            mineru_task_timeout = 600.0
        try:
            mineru_poll_interval = float(values.get("MINERU_POLL_INTERVAL_SECONDS") or "3")
        except ValueError:
            mineru_poll_interval = 3.0
        try:
            mineru_max_retries = int(values.get("MINERU_MAX_RETRIES") or "3")
        except ValueError:
            mineru_max_retries = 3
        mineru_fallback_to_pymupdf = (values.get("MINERU_FALLBACK_TO_PYMUPDF") or "true").strip().lower() != "false"
        mineru_save_raw_response = (values.get("MINERU_SAVE_RAW_RESPONSE") or "true").strip().lower() != "false"
        query_rewrite_llm_enabled = (
            (values.get("QUERY_REWRITE_LLM_ENABLED") or "").strip().lower()
            in {"1", "true", "yes", "on"}
        )
        query_rewrite_model = (values.get("QUERY_REWRITE_MODEL") or "").strip() or None

        return cls(
            api_key=api_key,
            service_api_key=service_api_key,
            admin_api_key=admin_api_key,
            deployment_environment=deployment_environment,
            llm_base_url=base_url,
            llm_model=llm_model,
            llm_fallback_models=llm_fallback_models,
            model_fallback_enabled=model_fallback_enabled,
            embedding_model=embedding_model,
            embedding_dim=embedding_dim,
            chunk_token_size=chunk_token_size,
            llm_max_async=llm_max_async,
            llm_enable_thinking=llm_enable_thinking,
            working_dir=working_dir.resolve(),
            vector_backend=vector_backend,
            qdrant_url=qdrant_url,
            qdrant_api_key=qdrant_api_key,
            qdrant_collection_prefix=qdrant_collection_prefix,
            qdrant_generation=qdrant_generation,
            qdrant_kb_id=qdrant_kb_id,
            qdrant_expected_minor=qdrant_expected_minor,
            enable_llm_cache=enable_llm_cache,
            query_normalization_enabled=query_normalization_enabled,
            answer_grounding_enabled=answer_grounding_enabled,
            grounding_audit_enabled=grounding_audit_enabled,
            evidence_selection_diversity_enabled=evidence_selection_diversity_enabled,
            evidence_completion_enabled=evidence_completion_enabled,
            evidence_completion_max=evidence_completion_max,
            support_validator_v2_enabled=support_validator_v2_enabled,
            structured_generation_enabled=structured_generation_enabled,
            supplemental_retrieval_enabled=supplemental_retrieval_enabled,
            claim_citation_pruning_enabled=claim_citation_pruning_enabled,
            grounding_false_negative_recovery_enabled=grounding_false_negative_recovery_enabled,
            coverage_aware_selection_enabled=coverage_aware_selection_enabled,
            partial_generation_enabled=partial_generation_enabled,
            structured_citation_output_enabled=structured_citation_output_enabled,
            phase10b_query_mode=phase10b_query_mode,
            phase10b_top_k=phase10b_top_k,
            phase10b_chunk_top_k=phase10b_chunk_top_k,
            sparse_retrieval_enabled=sparse_retrieval_enabled,
            sparse_top_k=sparse_top_k,
            rrf_k=rrf_k,
            reranker_enabled=reranker_enabled,
            reranker_mode=reranker_mode,
            reranker_timeout_seconds=reranker_timeout_seconds,
            reranker_model=reranker_model,
            reranker_endpoint=reranker_endpoint,
            procedure_retrieval_enabled=procedure_retrieval_enabled,
            toc_penalty_enabled=toc_penalty_enabled,
            bm25_doc_prefix_enabled=bm25_doc_prefix_enabled,
            procedure_max_linked_pages=procedure_max_linked_pages,
            qa_request_timeout_seconds=qa_request_timeout_seconds,
            validation_base_url=validation_base_url,
            validation_artifact_dir=validation_artifact_dir.resolve(),
            validation_max_age_seconds=validation_max_age_seconds,
            retrieval_trace_ttl_seconds=retrieval_trace_ttl_seconds,
            public_rate_limit_per_minute=public_rate_limit_per_minute,
            feedback_rate_limit_per_minute=feedback_rate_limit_per_minute,
            online_eval_sample_rate=online_eval_sample_rate,
            online_eval_judge_model=online_eval_judge_model,
            online_eval_timeout_seconds=online_eval_timeout_seconds,
            online_eval_max_concurrency=online_eval_max_concurrency,
            voice_enabled=voice_enabled,
            voice_asr_model=voice_asr_model,
            voice_tts_model=voice_tts_model,
            voice_tts_voice=voice_tts_voice,
            voice_max_audio_bytes=voice_max_audio_bytes,
            voice_max_audio_seconds=voice_max_audio_seconds,
            voice_tts_max_chars=voice_tts_max_chars,
            voice_tts_max_segments=voice_tts_max_segments,
            voice_timeout_seconds=voice_timeout_seconds,
            voice_tts_budget_seconds=voice_tts_budget_seconds,
            voice_rate_limit_per_minute=voice_rate_limit_per_minute,
            trust_proxy_headers=trust_proxy_headers,
            mineru_enabled=mineru_enabled,
            mineru_api_base_url=mineru_api_base_url,
            mineru_api_key=mineru_api_key,
            mineru_api_version=mineru_api_version,
            mineru_request_timeout=mineru_request_timeout,
            mineru_task_timeout=mineru_task_timeout,
            mineru_poll_interval=mineru_poll_interval,
            mineru_max_retries=mineru_max_retries,
            mineru_fallback_to_pymupdf=mineru_fallback_to_pymupdf,
            mineru_save_raw_response=mineru_save_raw_response,
            query_rewrite_llm_enabled=query_rewrite_llm_enabled,
            query_rewrite_model=query_rewrite_model,
        )

    @property
    def phase10b3i_feature_flags(self) -> dict[str, bool]:
        """Compatibility alias for the sanitized Phase 10B-3J flag set."""

        return self.phase10b3j_feature_flags

    @property
    def phase10b3j_feature_flags(self) -> dict[str, bool]:
        """Sanitized experimental flags suitable for traces and diagnostics."""

        return {
            "QA_SPARSE_RETRIEVAL_ENABLED": self.sparse_retrieval_enabled,
            "QA_RERANKER_ENABLED": self.reranker_enabled,
            "QA_SUPPORT_VALIDATOR_V2_ENABLED": self.support_validator_v2_enabled,
            "QA_STRUCTURED_GENERATION_ENABLED": self.structured_generation_enabled,
            "QA_SUPPLEMENTAL_RETRIEVAL_ENABLED": self.supplemental_retrieval_enabled,
            "QA_CLAIM_CITATION_PRUNING_ENABLED": self.claim_citation_pruning_enabled,
            "QA_GROUNDING_FALSE_NEGATIVE_RECOVERY_ENABLED": self.grounding_false_negative_recovery_enabled,
            "QA_COVERAGE_AWARE_SELECTION_ENABLED": self.coverage_aware_selection_enabled,
            "QA_PARTIAL_GENERATION_ENABLED": self.partial_generation_enabled,
            "QA_STRUCTURED_CITATION_OUTPUT_ENABLED": self.structured_citation_output_enabled,
        }

    @property
    def phase10b3i_config_sha256(self) -> str:
        """Compatibility alias for the Phase 10B-3J non-secret flag digest."""

        return self.phase10b3j_config_sha256

    @property
    def phase10b3j_config_sha256(self) -> str:
        """Stable digest of the non-secret Phase 10B-3J flag configuration."""

        payload = json.dumps(
            self.phase10b3j_feature_flags, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()

    @classmethod
    def from_env(cls) -> Settings:
        load_dotenv(PROJECT_ROOT / ".env", override=False)
        return cls.from_mapping(os.environ)


def check_storage_compatibility(
    storage_dir: Path, embedding_model: str, embedding_dim: int
) -> None:
    """Reject unknown or dimension-mismatched storage without deleting user data."""

    if not storage_dir.exists():
        return
    marker = storage_dir / INDEX_METADATA_FILENAME
    if not marker.exists():
        existing = [path for path in storage_dir.iterdir() if path.name != ".gitkeep"]
        if existing:
            raise StorageCompatibilityError(
                "现有 lightrag_storage 缺少本项目的维度标记；请先备份并手动重建该目录。"
            )
        return
    try:
        metadata = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise StorageCompatibilityError(
            "索引维度标记不可读；请先备份并手动重建 lightrag_storage。"
        ) from error
    if (
        metadata.get("embedding_model") != embedding_model
        or metadata.get("embedding_dim") != embedding_dim
    ):
        raise StorageCompatibilityError(
            "现有索引的 Embedding 模型或维度不一致；请先备份并手动重建 lightrag_storage。"
        )


def write_storage_metadata(storage_dir: Path, embedding_model: str, embedding_dim: int) -> None:
    storage_dir.mkdir(parents=True, exist_ok=True)
    marker = storage_dir / INDEX_METADATA_FILENAME
    temporary = marker.with_suffix(".tmp")
    temporary.write_text(
        json.dumps(
            {"embedding_model": embedding_model, "embedding_dim": embedding_dim},
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    temporary.replace(marker)
