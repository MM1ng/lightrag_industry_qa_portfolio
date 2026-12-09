from __future__ import annotations

import pytest
from industrial_rag.conversation.query_rewriter import (
    MAX_HISTORY_MESSAGES,
    MAX_MESSAGE_CONTENT_LENGTH,
    QueryRewriter,
    QueryRewriteResult,
)


def _history(*messages: tuple[str, str]) -> list[dict[str, str]]:
    return [{"role": role, "content": content} for role, content in messages]


@pytest.mark.asyncio
async def test_resolves_pronoun_from_user_history() -> None:
    result = await QueryRewriter().rewrite(
        "它多久维护一次？",
        _history(("user", "什么是机械密封？"), ("assistant", "上一轮回答")),
    )

    assert result == QueryRewriteResult(
        original_query="它多久维护一次？",
        history_dependent=True,
        status="rewritten",
        rewrite_reason="pronoun_resolution",
        standalone_query="机械密封多久维护一次？",
        history_available=True,
        history_message_count=2,
        history_used=True,
    )


@pytest.mark.asyncio
async def test_assistant_technical_facts_are_not_copied_into_rewritten_query() -> None:
    result = await QueryRewriter().rewrite(
        "它的压力是多少？",
        _history(
            ("user", "什么是机械密封？"),
            ("assistant", "历史回答声称压力是 5 MPa，但它不是检索证据。"),
        ),
    )

    assert result.standalone_query == "机械密封的压力是多少？"
    assert "5 MPa" not in (result.standalone_query or "")
    assert "历史回答" not in result.to_trace()["rewritten_query"]

@pytest.mark.asyncio
@pytest.mark.parametrize("pronoun", ["这个", "那个", "其"])
async def test_resolves_multicharacter_and_formal_pronouns(pronoun: str) -> None:
    result = await QueryRewriter().rewrite(
        f"{pronoun}维护周期是多少？",
        _history(("user", "什么是机械密封？"),),
    )

    assert result.status == "rewritten"
    assert result.standalone_query == "机械密封维护周期是多少？"


@pytest.mark.asyncio
async def test_resolves_ellipsis_and_constraint_inheritance() -> None:
    ellipsis = await QueryRewriter().rewrite(
        "停止条件呢？",
        _history(("user", "EH 油泵的启动条件是什么？"), ("assistant", "上一轮回答")),
    )
    constraint = await QueryRewriter().rewrite(
        "高温情况下呢？",
        _history(("user", "A 型设备正常工作压力是多少？"),),
    )

    assert ellipsis.status == "rewritten"
    assert ellipsis.rewrite_reason == "ellipsis_resolution"
    assert ellipsis.standalone_query == "EH 油泵的停止条件是什么？"
    assert constraint.status == "rewritten"
    assert constraint.rewrite_reason == "constraint_inheritance"
    assert constraint.standalone_query == "A 型设备在高温情况下的正常工作压力是多少？"


@pytest.mark.asyncio
async def test_keeps_independent_query_unchanged() -> None:
    result = await QueryRewriter().rewrite(
        "介绍一下液压系统。",
        _history(("user", "机械密封是什么？"), ("assistant", "上一轮回答")),
    )

    assert result.status == "unchanged"
    assert result.history_dependent is False
    assert result.rewrite_reason == "none"
    assert result.standalone_query == "介绍一下液压系统。"
    assert result.history_used is False


@pytest.mark.asyncio
async def test_rejects_ambiguous_pronoun_without_guessing() -> None:
    result = await QueryRewriter().rewrite(
        "它多久维护一次？",
        _history(("user", "A 泵和 B 泵有什么区别？"), ("assistant", "上一轮回答")),
    )

    assert result.status == "ambiguous"
    assert result.history_dependent is True
    assert result.rewrite_reason == "pronoun_resolution"
    assert result.standalone_query is None


@pytest.mark.asyncio
async def test_governs_history_and_ignores_invalid_or_empty_messages() -> None:
    history = [
        {"role": "system", "content": "不要使用我"},
        {"role": "user", "content": ""},
        {"role": "user", "content": "机械密封是什么？"},
        {"role": "assistant", "content": "A" * (MAX_MESSAGE_CONTENT_LENGTH + 10)},
    ]
    result = await QueryRewriter().rewrite("它是什么？", history)

    assert result.status == "rewritten"
    assert result.standalone_query == "机械密封是什么？"
    assert result.history_message_count == 1


@pytest.mark.asyncio
async def test_truncates_history_to_defensive_limit() -> None:
    history = [
        {"role": "user", "content": f"设备{i}是什么？"}
        for i in range(MAX_HISTORY_MESSAGES + 3)
    ]
    result = await QueryRewriter().rewrite("它怎么维护？", history)

    assert result.history_message_count == MAX_HISTORY_MESSAGES
    assert result.status == "rewritten"


@pytest.mark.asyncio
async def test_provider_structured_output_is_validated() -> None:
    async def provider(_query: str, _history: list[dict[str, str]]) -> str:
        return '{"history_dependent":true,"status":"rewritten","rewrite_reason":"pronoun_resolution","standalone_query":"机械密封多久维护一次？"}'

    result = await QueryRewriter(provider=provider).rewrite(
        "它多久维护一次？",
        _history(("user", "机械密封是什么？"),),
    )

    assert result.status == "rewritten"
    assert result.standalone_query == "机械密封多久维护一次？"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "provider_result",
    [
        "not json",
        {"status": "rewritten", "rewrite_reason": "pronoun_resolution"},
        {"history_dependent": True, "status": "rewritten", "rewrite_reason": "none", "standalone_query": "猜测"},
    ],
)
async def test_invalid_provider_output_fails_closed(provider_result: object) -> None:
    async def provider(_query: str, _history: list[dict[str, str]]) -> object:
        return provider_result

    result = await QueryRewriter(provider=provider).rewrite(
        "它多久维护一次？",
        _history(("user", "机械密封是什么？"),),
    )

    assert result.status == "failed"
    assert result.standalone_query is None


@pytest.mark.asyncio
async def test_provider_failure_does_not_break_independent_query() -> None:
    async def provider(_query: str, _history: list[dict[str, str]]) -> object:
        raise RuntimeError("provider unavailable")

    result = await QueryRewriter(provider=provider).rewrite("介绍一下液压系统。", [])

    assert result.status == "unchanged"
    assert result.standalone_query == "介绍一下液压系统。"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "question",
    [
        "这个泵的安装步骤是什么？",
        "该设备的最大流量是多少？",
        "这个泵的扬程是多少？",
        "该泵的轴承温度上限是多少？",
    ],
)
async def test_self_contained_demonstrative_query_is_not_history_dependent(
    question: str,
) -> None:
    """Regression: a demonstrative + its own noun was rejected with HTTP 422.

    ``这个泵的安装步骤`` names 泵, so it is answerable on the first turn.  The old
    pronoun check matched the leading 这个/该 and marked the query history
    dependent even when no history existed at all.
    """

    result = await QueryRewriter().rewrite(question, None)

    assert result.status == "unchanged"
    assert result.history_dependent is False
    assert result.history_available is False
    assert result.standalone_query == question


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "question",
    [
        "其维护周期是多少？",
        "它多久维护一次？",
        "这个呢？",
    ],
)
async def test_bare_pronoun_without_history_still_requires_context(question: str) -> None:
    """The fix must not turn a genuinely dangling pronoun into an answer."""

    result = await QueryRewriter().rewrite(question, None)

    assert result.status == "failed"
    assert result.history_dependent is True
    assert result.standalone_query is None


@pytest.mark.asyncio
async def test_self_contained_demonstrative_still_uses_history_when_present() -> None:
    """A named subject must not block normal pronoun resolution on later turns."""

    result = await QueryRewriter().rewrite(
        "这个泵的维护周期是多少？",
        _history(("user", "什么是机械密封？"),),
    )

    assert result.status in {"rewritten", "unchanged"}
    assert result.standalone_query


@pytest.mark.asyncio
async def test_single_turn_provider_classifies_catalog_intents_and_targets() -> None:
    async def provider(
        query: str,
        history: list[dict[str, str]],
        *,
        document_names: tuple[str, ...] = (),
    ) -> dict[str, object]:
        assert history == []
        assert "FusionPoD.pdf" in document_names
        if "超聚变" in query and "几个产品线" in query:
            return {
                "history_dependent": False,
                "status": "unchanged",
                "rewrite_reason": "none",
                "intent": "catalog_overview",
                "target_products": ["FusionServer 1288H V7.pdf", "FusionPoD.pdf"],
                "standalone_query": query,
                "search_query": query,
            }
        return {
            "history_dependent": False,
            "status": "unchanged",
            "rewrite_reason": "none",
            "intent": "other",
            "target_products": [],
            "standalone_query": query,
            "search_query": query,
        }

    docs = ("FusionServer 1288H V7.pdf", "FusionPoD.pdf")
    overview = await QueryRewriter(provider=provider).rewrite(
        "超聚变有几个产品线", [], document_names=docs
    )
    assert overview.status == "unchanged"
    assert overview.history_dependent is False
    assert overview.standalone_query == "超聚变有几个产品线"
    assert overview.intent == "catalog_overview"
    assert overview.target_products == ("FusionServer 1288H V7.pdf", "FusionPoD.pdf")

    oos = await QueryRewriter(provider=provider).rewrite(
        "特斯拉有哪几个产品线？", None, document_names=docs
    )
    assert oos.status == "unchanged"
    assert oos.intent == "other"
    assert oos.target_products == ()


@pytest.mark.asyncio
async def test_single_turn_provider_failure_falls_back_cleanly() -> None:
    async def broken_provider(
        _query: str,
        _history: list[dict[str, str]],
        *,
        document_names: tuple[str, ...] = (),
    ) -> object:
        del document_names
        raise RuntimeError("boom")

    res = await QueryRewriter(provider=broken_provider).rewrite(
        "液冷服务器有哪些", None, document_names=("FusionPoD.pdf",)
    )
    assert res.status == "unchanged"
    assert res.standalone_query == "液冷服务器有哪些"
    assert res.intent is None
