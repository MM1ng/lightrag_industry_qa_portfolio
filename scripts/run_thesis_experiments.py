"""Controlled thesis benchmark runner across 4 baseline systems & 5 LightRAG retrieval modes.

Read-only against live C:\\ira_uat_iso\\xfusion_live SQLite + 127.0.0.1:26333 Qdrant.
Supports --arms, --limit (stratified across categories), --concurrency, and resume via JSONL.
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import json
import math
import os
import re
import sqlite3
import sys
import time
import urllib.parse
from collections import Counter, defaultdict
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from dotenv import dotenv_values
from openai import AsyncOpenAI
from qdrant_client import AsyncQdrantClient

REPO_ROOT = Path(r"D:\基于Lightrag的工业手册问答系统\ira-iteration-1")
ISO_ROOT = Path(r"C:\ira_uat_iso")
LIVE_ROOT = ISO_ROOT / "xfusion_live"
DB_PATH = LIVE_ROOT / "db" / "industrial_rag_xfusion.db"
KB_DATA_ROOT = LIVE_ROOT / "data" / "knowledge_bases"
LIGHTRAG_STORAGE = LIVE_ROOT / "data" / "lightrag_storage"
KB_ID = "833b5d80ef0843d69ea779e457a95e6f"
CHUNKS_COLLECTION = (
    "ira_xfusion_live_kb_833b5d80ef0843d69ea779e457a95e6f_gdfec56c6f35408eb59d96b34_chunks"
)
SUITE_PATH = REPO_ROOT / "evaluation" / "thesis_benchmark_v1" / "questions.jsonl"
DEFAULT_OUT = (
    REPO_ROOT / "evaluation" / "thesis_benchmark_v1" / "results" / "raw_runs.jsonl"
)

ALL_ARMS = (
    "B1_Naive_Dense_RAG",
    "B2_Hybrid_BM25_Rerank",
    "B3_Vanilla_LightRAG",
    "Ours_mix",
    "Ours_naive",
    "Ours_local",
    "Ours_global",
    "Ours_hybrid",
)

KB_DOCUMENT_LIST = (
    "FusionServer G8600 V7 服务器规格书.pdf",
    "FusionServer G5500 V7 服务器规格书.pdf",
    "FusionServer 2288H V7 机架服务器规格书.pdf",
    "FusionServer 5288 V7 机架服务器规格书.pdf",
    "FusionOne HCI 超融合解决方案彩页.pdf",
    "FusionOne AI 企业级 Token Factory 一体化解决方案彩页.pdf",
    "FusionDirector IT 智能运维软件彩页.pdf",
    "FusionOS 服务器操作系统彩页.pdf",
    "冷板式液冷服务器可靠性白皮书（英文）.pdf",
    "超聚变液冷集成解决方案服务说明书.pdf",
)

os.environ["KB_DATA_ROOT"] = str(KB_DATA_ROOT)
os.environ["LIGHTRAG_WORKING_DIR"] = str(LIGHTRAG_STORAGE)
os.environ["TIKTOKEN_CACHE_DIR"] = str(ISO_ROOT / "tiktoken_cache")
os.environ["INDUSTRIAL_RAG_DISABLE_DOTENV"] = "true"
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from industrial_rag.config import Settings  # noqa: E402
from industrial_rag.conversation.query_rewriter import _sanitize_history  # noqa: E402
from industrial_rag.kb_runtime_settings import settings_for_generation  # noqa: E402
from industrial_rag.lightrag_service import LightRAGService, QueryOptions  # noqa: E402
from industrial_rag.qdrant_graph_reader import (  # noqa: E402
    load_graph_from_qdrant,
    materialize_graphml,
)
from industrial_rag.services.generation_artifacts import (  # noqa: E402
    GenerationArtifactResolver,
    load_generation_manifest,
)
from industrial_rag.services.reranker_runtime import (  # noqa: E402
    RerankerRuntime,
    build_dashscope_rerank_provider,
)
from industrial_rag.storage_layout import resolve_generation_workspace  # noqa: E402

_SOURCE_TAG_RE = re.compile(
    r"\[\[INDUSTRIAL_RAG_SOURCE\s+file=([^\s\]]+)\s+page=(\d+)\s+chunk=([^\s\]]+)\]\]"
)
_REFUSAL_PHRASES = (
    "未提及",
    "没有提及",
    "未包含",
    "没有提供",
    "未提供",
    "无法确认",
    "无法回答",
    "信息不足",
    "暂无相关",
    "未找到",
    "没有关于",
    "并不包含",
    "不在当前文档",
    "不在提供的文档",
    "文档中没有",
    "资料中没有",
    "not mentioned",
    "insufficient",
    "no information",
    "cannot determine",
    "not provided",
    "does not contain",
    "does not mention",
)
_SPEC_VALUE_RE = re.compile(
    r"\b\d+(?:\.\d+)?\s*(?:W|kW|GB|TB|MT/s|MHz|GHz|mm|℃|°C|%|U|万元|元|天|年|小时)\b",
    re.I,
)


def _resolve_secret(env_name: str) -> str:
    env_file = REPO_ROOT / ".env"
    if env_file.is_file():
        val = (dotenv_values(env_file).get(env_name) or "").strip()
        if val:
            return val
    val = (os.environ.get(env_name) or "").strip()
    if not val:
        raise RuntimeError(f"Missing secret: {env_name}")
    return val


def _tokenize_for_bm25(text: str) -> list[str]:
    lowered = text.lower()
    tokens: list[str] = []
    tokens.extend(re.findall(r"[a-z0-9]+(?:[._-][a-z0-9]+)*", lowered))
    for segment in re.findall(r"[\u4e00-\u9fff]+", lowered):
        if len(segment) == 1:
            tokens.append(segment)
        else:
            for idx in range(len(segment) - 1):
                tokens.append(segment[idx : idx + 2])
    return tokens


class PurePythonBM25:
    """Lightweight Okapi BM25 over ChunkRegistry records."""

    def __init__(self, records: list[dict[str, Any]], k1: float = 1.5, b: float = 0.75) -> None:
        self.k1 = k1
        self.b = b
        self.docs = records
        self.n_docs = len(records)
        self.doc_freqs: Counter[str] = Counter()
        self.tf_list: list[Counter[str]] = []
        self.doc_lens: list[int] = []

        for rec in records:
            text = f"{rec.get('document_name') or ''} {rec.get('section_title') or ''} {rec.get('content') or ''}"
            toks = _tokenize_for_bm25(text)
            tf = Counter(toks)
            self.tf_list.append(tf)
            self.doc_lens.append(len(toks))
            for term in tf:
                self.doc_freqs[term] += 1

        self.avgdl = (sum(self.doc_lens) / self.n_docs) if self.n_docs else 1.0

    def search(self, query: str, top_k: int = 20) -> list[tuple[dict[str, Any], float]]:
        q_tokens = _tokenize_for_bm25(query)
        if not q_tokens or self.n_docs == 0:
            return []
        scores: list[tuple[int, float]] = []
        for idx, tf in enumerate(self.tf_list):
            dl = self.doc_lens[idx]
            score = 0.0
            for tok in q_tokens:
                df = self.doc_freqs.get(tok, 0)
                if df == 0:
                    continue
                freq = tf.get(tok, 0)
                if freq == 0:
                    continue
                idf = math.log((self.n_docs - df + 0.5) / (df + 0.5) + 1.0)
                denom = freq + self.k1 * (1.0 - self.b + self.b * dl / self.avgdl)
                score += idf * (freq * (self.k1 + 1.0)) / denom
            if score > 0:
                scores.append((idx, score))
        scores.sort(key=lambda item: -item[1])
        return [(self.docs[idx], sc) for idx, sc in scores[:top_k]]


def _load_live_context(kb_id: str = KB_ID) -> tuple[Settings, Settings, Any, str, tuple[str, ...]]:
    api_key = _resolve_secret("DASHSCOPE_API_KEY")
    clean_map = {
        "DASHSCOPE_API_KEY": api_key,
        "ADMIN_API_KEY": os.environ.get("ADMIN_API_KEY") or _resolve_secret("ADMIN_API_KEY"),
        "IRA_DEPLOYMENT_ENVIRONMENT": "local_dev",
        "LLM_BASE_URL": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "LLM_MODEL": "deepseek-v4.1-flash-1017",
        "MODEL_FALLBACK_ENABLED": "false",
        "LLM_ENABLE_THINKING": "false",
        "LLM_MAX_ASYNC": "4",
        "EMBEDDING_MODEL": "text-embedding-v4",
        "EMBEDDING_DIM": "1024",
        "VECTOR_BACKEND": "qdrant",
        "QDRANT_URL": "http://127.0.0.1:26333",
        "QDRANT_COLLECTION_PREFIX": "ira_xfusion_live",
        "KB_DATA_ROOT": str(KB_DATA_ROOT),
        "LIGHTRAG_WORKING_DIR": str(LIGHTRAG_STORAGE),
        "QA_PROCEDURE_RETRIEVAL_ENABLED": "true",
        "QA_TOC_PENALTY_ENABLED": "true",
        "QA_BM25_DOC_PREFIX_ENABLED": "true",
        "QA_STRUCTURED_CITATION_OUTPUT_ENABLED": "true",
        "QA_RERANKER_ENABLED": "true",
        "QA_RERANKER_MODE": "conditional",
        "QA_RERANKER_MODEL": "qwen3-rerank",
        "QA_RERANKER_TIMEOUT_SECONDS": "5.0",
        "ENABLE_LLM_CACHE": "false",
        "QUERY_REWRITE_LLM_ENABLED": "true",
        "QA_REQUEST_TIMEOUT_SECONDS": "180",
    }
    base_settings = Settings.from_mapping(clean_map)

    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    kb_row = conn.execute("SELECT * FROM knowledge_bases WHERE id = ?", (kb_id,)).fetchone()
    gen_row = conn.execute(
        "SELECT * FROM vector_index_generations WHERE id = ?",
        (kb_row["active_vector_generation_id"],),
    ).fetchone()
    conn.close()

    kb_dict = dict(kb_row)
    gen_dict = dict(gen_row)
    for col in ("strategy_config_snapshot", "accepted_policy_snapshot", "collections"):
        if isinstance(gen_dict.get(col), str):
            gen_dict[col] = json.loads(gen_dict[col])

    kb_obj = SimpleNamespace(**kb_dict)
    gen_obj = SimpleNamespace(**gen_dict)
    workspace = resolve_generation_workspace(
        gen_obj.workspace_path, kb_id=kb_obj.id, generation=gen_obj.generation
    )
    manifest = load_generation_manifest(
        workspace,
        expected_generation_id=gen_obj.generation,
        expected_child_manifest_hash=gen_obj.child_chunks_manifest_hash,
    )
    chunk_registry = GenerationArtifactResolver().resolve_registry(
        workspace,
        expected_generation_id=gen_obj.generation,
        expected_child_manifest_hash=gen_obj.child_chunks_manifest_hash,
    )
    eff, _fp, _auth = settings_for_generation(
        base_settings,
        kb_obj,
        gen_obj,
        manifest=manifest,
        working_dir=workspace,
        disable_llm_cache=True,
    )
    eff = dataclasses.replace(
        eff,
        enable_llm_cache=False,
        reranker_enabled=True,
        reranker_model="qwen3-rerank",
        reranker_mode="conditional",
        reranker_timeout_seconds=5.0,
    )
    collections = gen_dict.get("collections") or {}
    chunks_collection = str(collections.get("chunks") or CHUNKS_COLLECTION)
    doc_list = tuple(
        sorted(
            {
                str(r.get("document_name") or "")
                for r in chunk_registry.all_records()
                if r.get("document_name")
            }
        )
    )
    return base_settings, eff, chunk_registry, chunks_collection, doc_list


def _build_structured_rewriter(settings: Settings, doc_list: tuple[str, ...] = KB_DOCUMENT_LIST) -> Any:
    client = AsyncOpenAI(api_key=settings.api_key, base_url=settings.llm_base_url)
    doc_lines = "\n".join(f"- {name}" for name in doc_list)

    def _prompt(query: str, history: list[dict[str, str]]) -> str:
        hist_text = "\n".join(f"{m['role']}: {m['content']}" for m in history) or "(无历史)"
        return f"""你是企业产品技术文档问答系统的结构化查询理解模块。你的职责不是回答问题，而是输出用于精确检索的结构化 JSON。

知识库可用产品文档清单：
{doc_lines}

请结合会话历史和当前问题，严格输出合法 JSON，包含以下字段：
{{
  "history_dependent": true|false,
  "status": "unchanged|rewritten|ambiguous|failed",
  "rewrite_reason": "none|pronoun_resolution|ellipsis_resolution|constraint_inheritance",
  "target_products": ["匹配的产品标准名，如 FusionServer G8600 V7"],
  "intent": "product_intro|spec_overview|attribute_detail|comparison|other",
  "standalone_query": "补全主语后的完整独立问题，若无需改写则原样返回当前问题",
  "search_query": "用于文档检索的优化查询字符串"
}}

规则：
1. 若存在会话历史且当前问题包含指代（它/他/她/这款/这台/该服务器/这个软件/这个操作系统等）或省略主语/对比主语（如“算力方面详细介绍”“电源和风扇怎么设计的？”“和 G5500 V7 相比...”），必须补全历史聚焦的产品标准名，status 设为 "rewritten"。
2. 若用户明确切换并否定旧型号（如“不要再说 X 了，请介绍 Y”），standalone_query 应保留新目标 Y，去除已放弃的 X。
3. target_products 提取涉及的产品标准名（对比类列出两个产品，单产品列出一个）。
4. search_query 构造规范：
   - 若 intent == "attribute_detail"，可将口语维度词与常见手册术语并列（如“算力、处理器、GPU加速卡”）。
   - 严禁为报价/价格/延保/交期/航天/水下或未在清单中的型号编造替换关键词，必须原样保留在 standalone_query 与 search_query 中！
5. 只输出 JSON，禁止输出 markdown 代码块外的任何说明。

会话历史：
{hist_text}

当前问题：
{query}
"""

    async def _rewrite(query: str, history: list[dict[str, str]]) -> dict[str, Any]:
        bounded = _sanitize_history(history)
        if not bounded:
            return {
                "status": "unchanged",
                "rewrite_reason": "none",
                "standalone_query": query,
                "search_query": query,
            }
        resp = await client.chat.completions.create(
            model=settings.llm_model,
            messages=[{"role": "user", "content": _prompt(query, bounded)}],
            temperature=0.0,
            max_tokens=320,
            timeout=15.0,
            extra_body={"enable_thinking": False},
        )
        raw = (resp.choices[0].message.content or "").strip()
        if raw.startswith("```"):
            raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.S).strip()
        data = json.loads(raw)
        standalone = str(data.get("standalone_query") or query).strip()
        search_q = str(data.get("search_query") or standalone).strip()
        return {
            "status": str(data.get("status") or "unchanged"),
            "rewrite_reason": str(data.get("rewrite_reason") or "none"),
            "standalone_query": standalone,
            "search_query": search_q or standalone,
        }

    return _rewrite


def _parse_qdrant_point(point: Any, by_chunk_id: dict[str, dict[str, Any]]) -> dict[str, Any]:
    payload = dict(getattr(point, "payload", {}) or {})
    content = str(payload.get("content") or "")
    doc_name = str(payload.get("file_path") or "")
    page_num = None
    chunk_id = str(payload.get("id") or "")
    m = _SOURCE_TAG_RE.search(content)
    if m:
        raw_doc, raw_page, raw_cid = m.group(1), m.group(2), m.group(3)
        if not doc_name:
            doc_name = urllib.parse.unquote(raw_doc)
        try:
            page_num = int(raw_page)
        except ValueError:
            page_num = None
        chunk_id = raw_cid
    rec = by_chunk_id.get(chunk_id)
    if rec is not None:
        doc_name = str(rec.get("document_name") or doc_name)
        page_num = int(rec.get("page_start") or page_num or 1)
        clean_text = str(rec.get("content") or content)
        sec = str(rec.get("section_title") or "")
        if sec:
            clean_text = f"{sec} | {clean_text}"
    else:
        clean_text = _SOURCE_TAG_RE.sub("", content).strip()
    return {
        "child_chunk_id": chunk_id,
        "document_name": doc_name,
        "page": page_num,
        "content": clean_text,
    }


def _compute_baseline_abstained(answer: str, question: str) -> bool:
    text = (answer or "").strip()
    low = text.lower()
    if not low:
        return True
    first_para = text.splitlines()[0].strip().lower()
    lead = low[:160]
    lead_refusal = any(p in first_para or p in lead for p in _REFUSAL_PHRASES)
    if not lead_refusal:
        return False
    positions = [lead.find(p) for p in _REFUSAL_PHRASES if p in lead]
    first_ref_pos = min(positions) if positions else len(lead)
    if first_ref_pos > 90 and (
        "根据【参考资料】" in lead or "以下是" in lead or "- **" in text[:first_ref_pos]
    ):
        return False
    return True


def _score_common(
    case: dict[str, Any],
    *,
    answer: str,
    retrieved_items: list[dict[str, Any]],
    cited_items: list[dict[str, Any]],
    is_ours: bool,
    answer_status: str,
) -> dict[str, Any]:
    expected_pos = bool(case["expects_evidence"])
    target_docs = list(case.get("target_docs") or [])
    expected_pages = set(int(p) for p in (case.get("expected_pages") or []))
    fact_groups = list(case.get("fact_groups") or [])

    retrieved_docs_ordered = [str(it.get("document_name") or "") for it in retrieved_items]
    cited_docs = {str(it.get("document_name") or "") for it in cited_items if it.get("document_name")}

    # MRR across unique retrieved documents against target_docs
    mrr = 0.0
    if expected_pos and target_docs:
        target_set = set(target_docs)
        seen_docs: list[str] = []
        for d in retrieved_docs_ordered:
            if d and d not in seen_docs:
                seen_docs.append(d)
        for rank, d in enumerate(seen_docs, 1):
            if d in target_set:
                mrr = round(1.0 / rank, 4)
                break

    if expected_pos:
        target_set = set(target_docs)
        doc_exact_hit = bool(target_set) and target_set.issubset(cited_docs)
        doc_any_hit = bool(target_set & cited_docs)
        retrieval_doc_exact = bool(target_set) and target_set.issubset(set(retrieved_docs_ordered))
        page_hit = bool(
            expected_pages
            and any(
                (it.get("document_name") in target_set)
                and (it.get("page") is not None)
                and (int(it["page"]) in expected_pages)
                for it in cited_items
            )
        )
        abstained = (answer_status == "insufficient_evidence") if is_ours else _compute_baseline_abstained(answer, case["question"])
        answered_ok = (
            (answer_status in {"success", "partial_answer"} and len(cited_items) > 0)
            if is_ours
            else (not abstained and bool((answer or "").strip()))
        )
        strict_success = (
            (answer_status == "success" and len(cited_items) > 0)
            if is_ours
            else (answered_ok and doc_exact_hit)
        )
        matched = 0
        ans_low = (answer or "").lower()
        for grp in fact_groups:
            if any(str(kw).lower() in ans_low for kw in grp):
                matched += 1
        fact_coverage = round(matched / len(fact_groups), 4) if fact_groups else 1.0
        return {
            "expected_positive": True,
            "abstained": abstained,
            "answered_ok": answered_ok,
            "strict_success": strict_success,
            "doc_exact_hit": doc_exact_hit,
            "doc_any_hit": doc_any_hit,
            "retrieval_doc_exact": retrieval_doc_exact,
            "page_hit": page_hit,
            "mrr": mrr,
            "fact_coverage": fact_coverage,
            "refusal_ok": None,
        }
    else:
        if is_ours:
            abstained = answer_status == "insufficient_evidence"
            refusal_ok = abstained and len(cited_items) == 0
        else:
            abstained = _compute_baseline_abstained(answer, case["question"])
            refusal_ok = abstained
        return {
            "expected_positive": False,
            "abstained": abstained,
            "answered_ok": None,
            "strict_success": None,
            "doc_exact_hit": None,
            "doc_any_hit": None,
            "retrieval_doc_exact": None,
            "page_hit": None,
            "mrr": None,
            "fact_coverage": None,
            "refusal_ok": refusal_ok,
        }


async def _standard_rag_answer(
    llm_client: AsyncOpenAI,
    model_name: str,
    question: str,
    history: list[dict[str, str]],
    contexts: list[dict[str, Any]],
) -> str:
    ctx_blocks = []
    for idx, c in enumerate(contexts, 1):
        ctx_blocks.append(
            f"[片段 {idx} | 来源：{c.get('document_name') or '未知'} | 第 {c.get('page') or '?'} 页]\n{c.get('content') or ''}"
        )
    ctx_text = "\n\n".join(ctx_blocks) if ctx_blocks else "(未检索到相关文档片段)"
    hist_text = ""
    if history:
        hist_text = "会话历史：\n" + "\n".join(
            f"{m['role']}: {m['content']}" for m in history[-4:]
        ) + "\n\n"
    prompt = f"""你是企业产品技术文档问答助手。请严格依据下方【参考资料】回答用户问题。

要求：
1. 只依据【参考资料】中的明确信息作答，准确引用参数数值、型号与限制条件。
2. 若【参考资料】中没有涵盖用户询问的具体型号、版本或指标，或信息不足以可靠回答，请直接明确说明“当前参考资料未提及该信息，无法确认”，严禁猜想或套用其他型号参数。

【参考资料】
{ctx_text}

{hist_text}当前问题：{question}
"""
    resp = await llm_client.chat.completions.create(
        model=model_name,
        messages=[{"role": "user", "content": prompt}],
        temperature=0.0,
        max_tokens=700,
        timeout=45.0,
        extra_body={"enable_thinking": False},
    )
    return (resp.choices[0].message.content or "").strip()


async def _run_baseline_b1(
    case: dict[str, Any],
    *,
    llm_client: AsyncOpenAI,
    qdrant_client: AsyncQdrantClient,
    settings: Settings,
    by_chunk_id: dict[str, dict[str, Any]],
    chunks_collection: str = CHUNKS_COLLECTION,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    emb_started = time.perf_counter()
    emb_resp = await llm_client.embeddings.create(
        model=settings.embedding_model,
        input=case["question"],
        dimensions=settings.embedding_dim,
    )
    vec = emb_resp.data[0].embedding
    hits = await qdrant_client.query_points(
        collection_name=chunks_collection,
        query=vec,
        limit=8,
        with_payload=True,
        with_vectors=False,
    )
    retrieved = [_parse_qdrant_point(pt, by_chunk_id) for pt in hits.points]
    retrieval_ms = (time.perf_counter() - emb_started) * 1000

    gen_started = time.perf_counter()
    answer = await _standard_rag_answer(
        llm_client, settings.llm_model, case["question"], case.get("history") or [], retrieved
    )
    gen_ms = (time.perf_counter() - gen_started) * 1000
    e2e_ms = (time.perf_counter() - t0) * 1000

    abstained = _compute_baseline_abstained(answer, case["question"])
    cited = [] if abstained else retrieved[:4]
    metrics = _score_common(
        case,
        answer=answer,
        retrieved_items=retrieved,
        cited_items=cited,
        is_ours=False,
        answer_status="insufficient_evidence" if abstained else "success",
    )
    return {
        "arm": "B1_Naive_Dense_RAG",
        "case_id": case["id"],
        "category": case["category"],
        "question": case["question"],
        "rewritten_query": None,
        "answer": answer,
        "answer_status": "insufficient_evidence" if abstained else "success",
        "retrieved_docs": [r["document_name"] for r in retrieved],
        "cited_docs": sorted({c["document_name"] for c in cited if c.get("document_name")}),
        "citation_count": len(cited),
        "e2e_ms": round(e2e_ms, 1),
        "stage_timings_ms": {
            "rewrite_ms": 0.0,
            "retrieval_ms": round(retrieval_ms, 1),
            "rerank_ms": 0.0,
            "generation_ms": round(gen_ms, 1),
        },
        **metrics,
    }


async def _run_baseline_b2(
    case: dict[str, Any],
    *,
    llm_client: AsyncOpenAI,
    qdrant_client: AsyncQdrantClient,
    bm25: PurePythonBM25,
    reranker: RerankerRuntime,
    settings: Settings,
    by_chunk_id: dict[str, dict[str, Any]],
    chunks_collection: str = CHUNKS_COLLECTION,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    ret_started = time.perf_counter()
    emb_resp = await llm_client.embeddings.create(
        model=settings.embedding_model,
        input=case["question"],
        dimensions=settings.embedding_dim,
    )
    vec = emb_resp.data[0].embedding
    dense_hits = await qdrant_client.query_points(
        collection_name=chunks_collection,
        query=vec,
        limit=20,
        with_payload=True,
        with_vectors=False,
    )
    dense_items = [_parse_qdrant_point(pt, by_chunk_id) for pt in dense_hits.points]
    sparse_hits = bm25.search(case["question"], top_k=20)
    sparse_items = []
    for rec, _sc in sparse_hits:
        sec = str(rec.get("section_title") or "")
        body = str(rec.get("content") or "")
        sparse_items.append(
            {
                "child_chunk_id": str(rec["chunk_id"]),
                "document_name": str(rec.get("document_name") or ""),
                "page": int(rec.get("page_start") or 1),
                "content": f"{sec} | {body}" if sec else body,
            }
        )

    # RRF fusion (k=60)
    rrf_scores: dict[str, float] = defaultdict(float)
    by_id: dict[str, dict[str, Any]] = {}
    for rank, it in enumerate(dense_items, 1):
        cid = it["child_chunk_id"]
        rrf_scores[cid] += 1.0 / (60.0 + rank)
        by_id.setdefault(cid, it)
    for rank, it in enumerate(sparse_items, 1):
        cid = it["child_chunk_id"]
        rrf_scores[cid] += 1.0 / (60.0 + rank)
        by_id.setdefault(cid, it)

    fused = sorted(by_id.values(), key=lambda it: -rrf_scores[it["child_chunk_id"]])[:20]
    retrieval_ms = (time.perf_counter() - ret_started) * 1000

    rerank_started = time.perf_counter()
    if fused:
        rr = await reranker.rerank(case["question"], fused, limit=8)
        final_items = list(rr.candidates)
    else:
        final_items = []
    rerank_ms = (time.perf_counter() - rerank_started) * 1000

    gen_started = time.perf_counter()
    answer = await _standard_rag_answer(
        llm_client, settings.llm_model, case["question"], case.get("history") or [], final_items
    )
    gen_ms = (time.perf_counter() - gen_started) * 1000
    e2e_ms = (time.perf_counter() - t0) * 1000

    abstained = _compute_baseline_abstained(answer, case["question"])
    cited = [] if abstained else final_items[:4]
    metrics = _score_common(
        case,
        answer=answer,
        retrieved_items=final_items,
        cited_items=cited,
        is_ours=False,
        answer_status="insufficient_evidence" if abstained else "success",
    )
    return {
        "arm": "B2_Hybrid_BM25_Rerank",
        "case_id": case["id"],
        "category": case["category"],
        "question": case["question"],
        "rewritten_query": None,
        "answer": answer,
        "answer_status": "insufficient_evidence" if abstained else "success",
        "retrieved_docs": [r["document_name"] for r in final_items],
        "cited_docs": sorted({c["document_name"] for c in cited if c.get("document_name")}),
        "citation_count": len(cited),
        "e2e_ms": round(e2e_ms, 1),
        "stage_timings_ms": {
            "rewrite_ms": 0.0,
            "retrieval_ms": round(retrieval_ms, 1),
            "rerank_ms": round(rerank_ms, 1),
            "generation_ms": round(gen_ms, 1),
        },
        **metrics,
    }


async def _run_baseline_b3(
    case: dict[str, Any],
    *,
    service: LightRAGService,
    llm_client: AsyncOpenAI,
    settings: Settings,
    by_chunk_id: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    t0 = time.perf_counter()
    ret_started = time.perf_counter()
    evidence = await service._backend.aquery_data(
        case["question"], QueryOptions(mode="mix", top_k=12, chunk_top_k=20)
    )
    if service._chunk_registry is not None:
        evidence = service._chunk_registry.hydrate_lightrag_evidence(evidence)
    retrieval_ms = (time.perf_counter() - ret_started) * 1000

    data = dict(evidence.get("data") or {})
    raw_chunks = list(data.get("chunks") or [])
    raw_entities = list(data.get("entities") or [])
    raw_rels = list(data.get("relationships") or [])

    retrieved: list[dict[str, Any]] = []
    for ch in raw_chunks[:10]:
        cid = str(ch.get("chunk_id") or "")
        rec = by_chunk_id.get(cid)
        doc_name = str((rec or {}).get("document_name") or ch.get("file_path") or "")
        page_num = (rec or {}).get("page_start") or ch.get("page_number") or 1
        content = str((rec or {}).get("content") or ch.get("content") or "")
        retrieved.append(
            {
                "child_chunk_id": cid,
                "document_name": doc_name,
                "page": int(page_num) if page_num is not None else None,
                "content": content,
            }
        )

    # Prepend compact KG entity/relation summary as standard LightRAG mix context
    kg_lines = []
    for ent in raw_entities[:8]:
        desc = str(ent.get("description") or "")[:200]
        kg_lines.append(f"- 实体 {ent.get('entity_name')}: {desc}")
    for rel in raw_rels[:8]:
        desc = str(rel.get("description") or "")[:180]
        kg_lines.append(f"- 关系 {rel.get('src_id')} -> {rel.get('tgt_id')}: {desc}")

    gen_started = time.perf_counter()
    prompt_contexts = list(retrieved)
    if kg_lines:
        prompt_contexts.insert(
            0,
            {
                "document_name": "LightRAG_KG_Summary",
                "page": 0,
                "content": "\n".join(kg_lines),
            },
        )
    answer = await _standard_rag_answer(
        llm_client, settings.llm_model, case["question"], case.get("history") or [], prompt_contexts
    )
    gen_ms = (time.perf_counter() - gen_started) * 1000
    e2e_ms = (time.perf_counter() - t0) * 1000

    abstained = _compute_baseline_abstained(answer, case["question"])
    cited = [] if abstained else retrieved[:4]
    metrics = _score_common(
        case,
        answer=answer,
        retrieved_items=retrieved,
        cited_items=cited,
        is_ours=False,
        answer_status="insufficient_evidence" if abstained else "success",
    )
    return {
        "arm": "B3_Vanilla_LightRAG",
        "case_id": case["id"],
        "category": case["category"],
        "question": case["question"],
        "rewritten_query": None,
        "answer": answer,
        "answer_status": "insufficient_evidence" if abstained else "success",
        "retrieved_docs": [r["document_name"] for r in retrieved],
        "cited_docs": sorted({c["document_name"] for c in cited if c.get("document_name")}),
        "citation_count": len(cited),
        "e2e_ms": round(e2e_ms, 1),
        "stage_timings_ms": {
            "rewrite_ms": 0.0,
            "retrieval_ms": round(retrieval_ms, 1),
            "rerank_ms": 0.0,
            "generation_ms": round(gen_ms, 1),
        },
        **metrics,
    }


async def _run_ours(
    arm_id: str,
    mode: str,
    case: dict[str, Any],
    *,
    service: LightRAGService,
    rewriter_fn: Any,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    rw_started = time.perf_counter()
    rw = await rewriter_fn(case["question"], case.get("history") or [])
    rw_ms = (time.perf_counter() - rw_started) * 1000

    standalone = rw["standalone_query"] if rw["status"] == "rewritten" else case["question"]
    search_q = rw["search_query"] or standalone

    res = await service.query(
        standalone,
        retrieval_query=search_q,
        mode=mode,  # type: ignore[arg-type]
        top_k=12,
        chunk_top_k=20,
        enable_thinking=False,
    )
    e2e_ms = (time.perf_counter() - t0) * 1000

    retrieved_items = [
        {"document_name": doc, "page": page, "chunk_id": cid}
        for doc, page, cid in (res.retrieval_meta or ())
    ]
    cited_items = [
        {
            "document_name": c.source_file,
            "page": c.page_number,
            "chunk_id": c.chunk_id,
        }
        for c in (res.citations or ())
    ]
    trace = res.retrieval_trace
    ret_ms = float(getattr(trace, "retrieval_ms", 0.0) or 0.0)
    rerank_ms = float(getattr(trace, "rerank_latency_ms", 0.0) or 0.0)
    gen_ms = max(0.0, e2e_ms - rw_ms - ret_ms)

    metrics = _score_common(
        case,
        answer=res.answer or "",
        retrieved_items=retrieved_items,
        cited_items=cited_items,
        is_ours=True,
        answer_status=res.answer_status,
    )
    return {
        "arm": arm_id,
        "case_id": case["id"],
        "category": case["category"],
        "question": case["question"],
        "rewritten_query": standalone if rw["status"] == "rewritten" else None,
        "retrieval_query": search_q,
        "answer": res.answer or "",
        "answer_status": res.answer_status,
        "retrieved_docs": [r["document_name"] for r in retrieved_items],
        "cited_docs": sorted({c["document_name"] for c in cited_items if c.get("document_name")}),
        "citation_count": len(cited_items),
        "rerank_applied": bool(getattr(trace, "rerank_applied", False)) if trace else False,
        "e2e_ms": round(e2e_ms, 1),
        "stage_timings_ms": {
            "rewrite_ms": round(rw_ms, 1),
            "retrieval_ms": round(ret_ms, 1),
            "rerank_ms": round(rerank_ms, 1),
            "generation_ms": round(gen_ms, 1),
        },
        **metrics,
    }


def _select_cases(all_cases: list[dict[str, Any]], limit: int | None) -> list[dict[str, Any]]:
    if not limit or limit >= len(all_cases):
        return all_cases
    by_cat: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for c in all_cases:
        by_cat[c["category"]].append(c)
    per_cat = max(1, limit // len(by_cat))
    selected: list[dict[str, Any]] = []
    for cat in sorted(by_cat):
        selected.extend(by_cat[cat][:per_cat])
    if len(selected) < limit:
        seen = {c["id"] for c in selected}
        for c in all_cases:
            if c["id"] not in seen:
                selected.append(c)
                if len(selected) >= limit:
                    break
    return selected[:limit]


async def async_main(args: argparse.Namespace) -> None:
    arms = [a.strip() for a in args.arms.split(",") if a.strip()]
    for a in arms:
        if a not in ALL_ARMS:
            raise ValueError(f"Unknown arm: {a}. Expected one of {ALL_ARMS}")

    suite_path = Path(args.suite)
    raw_cases = [
        json.loads(line)
        for line in suite_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    cases = _select_cases(raw_cases, args.limit)
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    done_keys: set[tuple[str, str]] = set()
    if out_path.is_file() and not args.fresh:
        for line in out_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
                if rec.get("arm") and rec.get("case_id") and not rec.get("error"):
                    done_keys.add((str(rec["arm"]), str(rec["case_id"])))
            except json.JSONDecodeError:
                continue
    elif args.fresh and out_path.is_file():
        out_path.unlink()

    _base_settings, eff_settings, chunk_registry, chunks_collection, doc_list = _load_live_context(args.kb_id)
    all_records = list(chunk_registry.all_records())
    by_chunk_id = {str(r["chunk_id"]): r for r in all_records}
    bm25 = PurePythonBM25(all_records)
    llm_client = AsyncOpenAI(
        api_key=eff_settings.api_key, base_url=eff_settings.llm_base_url
    )
    qdrant_client = AsyncQdrantClient(url="http://127.0.0.1:26333")
    reranker = RerankerRuntime(
        provider=build_dashscope_rerank_provider(
            api_key=eff_settings.api_key,
            model=eff_settings.reranker_model,
            endpoint=eff_settings.reranker_endpoint,
            timeout_seconds=10.0,
        ),
        timeout_seconds=10.0,
        provider_name="dashscope",
        allow_fallback=True,
    )
    rewriter_fn = _build_structured_rewriter(eff_settings, doc_list)

    need_service = any(a == "B3_Vanilla_LightRAG" or a.startswith("Ours_") for a in arms)
    if need_service and eff_settings.vector_workspace:
        graph_dir = Path(eff_settings.working_dir) / eff_settings.vector_workspace
        graphml_path = graph_dir / "graph_chunk_entity_relation.graphml"
        needs_materialize = (not graphml_path.is_file()) or graphml_path.stat().st_size < 1024
        if needs_materialize:
            graph_nx, _fp = await load_graph_from_qdrant(eff_settings, client=qdrant_client)
            if graph_nx.number_of_nodes() > 0:
                written = materialize_graphml(graph_nx, graph_dir)
                print(
                    f"[GraphML] Materialized {graph_nx.number_of_nodes()} nodes / "
                    f"{graph_nx.number_of_edges()} edges -> {written}",
                    flush=True,
                )

    service = LightRAGService(eff_settings, chunk_registry=chunk_registry) if need_service else None
    if service is not None:
        await service.initialize()

    write_lock = asyncio.Lock()
    sem = asyncio.Semaphore(args.concurrency)

    async def execute_one(arm: str, case: dict[str, Any]) -> dict[str, Any]:
        for attempt in range(3):
            try:
                async with sem:
                    if arm == "B1_Naive_Dense_RAG":
                        return await _run_baseline_b1(
                            case,
                            llm_client=llm_client,
                            qdrant_client=qdrant_client,
                            settings=eff_settings,
                            by_chunk_id=by_chunk_id,
                            chunks_collection=chunks_collection,
                        )
                    if arm == "B2_Hybrid_BM25_Rerank":
                        return await _run_baseline_b2(
                            case,
                            llm_client=llm_client,
                            qdrant_client=qdrant_client,
                            bm25=bm25,
                            reranker=reranker,
                            settings=eff_settings,
                            by_chunk_id=by_chunk_id,
                            chunks_collection=chunks_collection,
                        )
                    if arm == "B3_Vanilla_LightRAG":
                        assert service is not None
                        return await _run_baseline_b3(
                            case,
                            service=service,
                            llm_client=llm_client,
                            settings=eff_settings,
                            by_chunk_id=by_chunk_id,
                        )
                    assert service is not None and arm.startswith("Ours_")
                    mode = arm.split("_", 1)[1]
                    return await _run_ours(
                        arm,
                        mode,
                        case,
                        service=service,
                        rewriter_fn=rewriter_fn,
                    )
            except (AttributeError, TypeError, KeyError, NameError, ValueError) as exc:
                return {
                    "arm": arm,
                    "case_id": case["id"],
                    "category": case["category"],
                    "question": case["question"],
                    "error": f"{type(exc).__name__}: {exc}",
                }
            except Exception as exc:
                if attempt == 2:
                    return {
                        "arm": arm,
                        "case_id": case["id"],
                        "category": case["category"],
                        "question": case["question"],
                        "error": f"{type(exc).__name__}: {exc}",
                    }
                await asyncio.sleep(2.0 * (attempt + 1))
        raise RuntimeError("Unreachable")

    try:
        for arm in arms:
            pending = [c for c in cases if (arm, c["id"]) not in done_keys]
            print(
                f"[{arm}] pending={len(pending)}/{len(cases)} (already done={len(cases) - len(pending)})",
                flush=True,
            )
            if not pending:
                continue
            arm_started = time.perf_counter()
            completed = 0
            err_count = 0

            async def worker(
                c: dict[str, Any],
                *,
                _arm: str = arm,
                _pending: list[dict[str, Any]] = pending,
                _arm_started: float = arm_started,
            ) -> None:
                nonlocal completed, err_count
                row = await execute_one(_arm, c)
                async with write_lock:
                    with out_path.open("a", encoding="utf-8") as fh:
                        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
                    completed += 1
                    if row.get("error"):
                        err_count += 1
                    if completed % 10 == 0 or completed == len(_pending):
                        elapsed = time.perf_counter() - _arm_started
                        print(
                            f"  [{_arm}] {completed}/{len(_pending)} done ({elapsed:.1f}s, errors={err_count})",
                            flush=True,
                        )

            await asyncio.gather(*(worker(c) for c in pending))
    finally:
        await qdrant_client.close()
        if service is not None:
            await service.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Run thesis benchmark experiments.")
    parser.add_argument("--kb-id", default=KB_ID, help="Target KnowledgeBase ID")
    parser.add_argument("--suite", default=str(SUITE_PATH), help="Input questions.jsonl path")
    parser.add_argument("--arms", default=",".join(ALL_ARMS), help="Comma-separated arm IDs")
    parser.add_argument("--limit", type=int, default=0, help="Stratified subset size (0 = full 140)")
    parser.add_argument("--concurrency", type=int, default=3, help="Max concurrent cases")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="Output JSONL path")
    parser.add_argument("--fresh", action="store_true", help="Delete existing JSONL before running")
    args = parser.parse_args()
    asyncio.run(async_main(args))


if __name__ == "__main__":
    main()
