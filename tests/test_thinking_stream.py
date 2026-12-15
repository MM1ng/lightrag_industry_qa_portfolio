from __future__ import annotations

import asyncio
import json

from industrial_rag.api import _project_kb_answer, _query_event_stream
from industrial_rag.citation_formatter import Citation
from industrial_rag.lightrag_service import QueryResult


def _collect_sse(coro_gen) -> list[dict]:
    async def _run() -> list[dict]:
        frames: list[dict] = []
        async for chunk in coro_gen:
            line = chunk.decode("utf-8").strip()
            if line.startswith("data: "):
                frames.append(json.loads(line[6:]))
        return frames

    return asyncio.run(_run())


def test_query_event_stream_emits_thinking_before_generating_and_legacy_compatible() -> None:
    async def _legacy_runner(on_delta):
        on_delta("答案主体")
        return {"status": "success", "answer": "答案主体"}

    legacy_frames = _collect_sse(_query_event_stream(_legacy_runner))
    assert [f["type"] for f in legacy_frames] == ["stage", "stage", "delta", "final"]
    assert legacy_frames[0]["stage"] == "retrieving"
    assert legacy_frames[1]["stage"] == "generating"

    async def _thinking_runner(on_delta, on_thinking):
        on_thinking("先检索相关页码。")
        on_thinking("核对 DDR5 规格。")
        on_delta("支持 32 个槽位。")
        return {
            "status": "success",
            "answer": "支持 32 个槽位。",
            "thinking_content": "先检索相关页码。核对 DDR5 规格。",
            "thinking_ms": 320,
        }

    frames = _collect_sse(_query_event_stream(_thinking_runner))
    assert [(f["type"], f.get("stage") or f.get("text")) for f in frames[:-1]] == [
        ("stage", "retrieving"),
        ("stage", "thinking"),
        ("thinking", "先检索相关页码。"),
        ("thinking", "核对 DDR5 规格。"),
        ("stage", "generating"),
        ("delta", "支持 32 个槽位。"),
    ]
    assert frames[-1]["type"] == "final"
    assert frames[-1]["payload"]["thinking_content"] == "先检索相关页码。核对 DDR5 规格。"
    assert frames[-1]["payload"]["thinking_ms"] == 320


def test_project_kb_answer_includes_thinking_metadata_when_present() -> None:
    citation = Citation(chunk_id="c1", source_file="manual.pdf", page_number=5)
    res = QueryResult(
        answer="支持 32 个槽位。",
        citations=(citation,),
        mode="mix",
        answer_status="insufficient_evidence",
        thinking_content="检查手册第 5 页未见完整条件。",
        thinking_ms=480,
    )
    projected = _project_kb_answer(
        res,
        generation_id="gen-1",
        citation_document_ids={"manual.pdf": "doc-1"},
        request_id="req-1",
        trace_id="trace-1",
        latency_ms=900,
        audit=None,
    )
    assert projected.thinking_content == "检查手册第 5 页未见完整条件。"
    assert projected.thinking_ms == 480
