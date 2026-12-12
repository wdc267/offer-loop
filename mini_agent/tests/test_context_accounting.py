"""验证差量计量与完整 JSON 计量一致，并且不缓存跨调用的可变消息。"""

import copy

import pytest

from mini_agent import context as context_module
from mini_agent.context import ContextBudgetExceeded, ContextManager, request_chars
from mini_agent.memory import render_memory
from test_context import MemoryStore, batch
from test_memory import record


@pytest.mark.parametrize("history", [[], [{"role": "system", "content": '规则\\"\n😀'}],
                                      [{"role": "user", "content": "问题"}]])
@pytest.mark.parametrize("margin", [-1, 0, 1])
def test_memory_insertion_matches_full_json_at_exact_boundary(history, margin):
    """空历史、纯系统历史和普通历史都按真实 JSON 边界整条注入记忆，不漏算逗号或转义。"""
    memories = [record(content='中文\\"\n😀\x00')]
    block = {"role": "assistant", "content": render_memory(memories)}
    position = next((i for i, message in enumerate(history) if message["role"] != "system"), len(history))
    expected = [*history[:position], block, *history[position:]]
    schemas = [{"type": "function", "function": {"name": "合成", "description": '定义\\"\n😀'}}]
    context = ContextManager(schemas=schemas, limit=request_chars(expected, schemas) + margin)
    original = copy.deepcopy(history)
    view = context.request_messages(history, memories=memories)
    assert view == (expected if margin >= 0 else history)
    assert request_chars(view, schemas) <= context.limit
    assert history == original


def test_request_accounting_observes_mutated_nested_messages_and_schemas():
    """请求之间修改嵌套调用或工具定义会立即影响预算，不能复用过期长度。"""
    history = [{"role": "assistant", "tool_calls": [{"function": {"arguments": "{}"}}]}]
    schemas = [{"type": "function", "function": {"name": "synthetic"}}]
    context = ContextManager(schemas=schemas, limit=request_chars(history, schemas))
    assert context.request_messages(history) == history
    history[0]["tool_calls"][0]["function"]["arguments"] = '正文\\"\n😀' * 10
    with pytest.raises(ContextBudgetExceeded):
        context.request_messages(history)
    context.limit = request_chars(history, schemas)
    assert context.request_messages(history) == history
    schemas[0]["function"]["description"] = "新增说明" * 10
    with pytest.raises(ContextBudgetExceeded):
        context.request_messages(history)


def test_memory_candidates_do_not_reserialize_unchanged_history(monkeypatch):
    """多个候选无法装箱时只计量一次完整历史，仍继续尝试后续候选。"""
    memories = [record(memory_id=f"memory-{i}", content="候选" * 100) for i in range(100)]
    history = [{"role": "user", "content": "旧历史" * 1000}]
    size = request_chars(history, [])
    calls = []
    original = context_module.request_chars

    def counted(messages, schemas):
        """记录完整请求的计量调用。

        参数：
            messages: 待计量的完整历史。
            schemas: 当前工具定义。
        返回值：
            与真实编码完全一致的字符数。
        """
        calls.append(len(messages))
        return original(messages, schemas)

    monkeypatch.setattr(context_module, "request_chars", counted)
    assert ContextManager(limit=size + 1).request_messages(history, memories=memories) == history
    assert calls == [1]


def reference_cheap(context, messages, force):
    """用每次完整计量的原有行为构造对照结果。

    参数：
        context: 对照用的独立上下文管理器。
        messages: 合成工具消息历史。
        force: 是否强制尝试所有预览收缩。
    """
    live = {id(message) for message in messages}
    results = [result for key, result in context._results.items() if key in live]
    for result in results:
        if len(result["message"]["content"]) > context.large_result_limit:
            context._shorten(result, context.preview_chars)
    if request_chars(messages, context.schemas) <= context.limit and not force:
        return
    ordered = [result for result in results if result["seen"]] + [result for result in results if not result["seen"]]
    for keep in (256, 0):
        for result in ordered:
            if request_chars(messages, context.schemas) <= int(context.limit * 0.8) and not force:
                return
            context._shorten(result, max(keep, 256) if not result["seen"] else keep)


@pytest.mark.parametrize("force", [False, True])
@pytest.mark.parametrize("seen", [False, True])
@pytest.mark.parametrize("repeat", [False, True])
def test_tool_shortening_matches_full_json_with_shared_message_objects(force, seen, repeat):
    """差量收缩与完整计量结果一致，重复消息引用、未读预览和 JSON 转义都不改变停止位置。"""
    history = [{"role": "user", "content": "读取"}]
    for index in range(12):
        history.extend(batch(content='正文\\"\n😀\x00' * 300, key=str(index)))
    if repeat:
        history.extend([history[-1], history[-1]])
    actual, expected = copy.deepcopy(history), copy.deepcopy(history)
    contexts = []
    for messages in (actual, expected):
        context = ContextManager(store=MemoryStore(), limit=13000)
        for message in messages:
            if message["role"] == "tool":
                context.register_result(message, "read_resume", {}, "ok")
        if seen:
            context.mark_seen(messages)
        contexts.append(context)
    contexts[0]._cheap(actual, force)
    reference_cheap(contexts[1], expected, force)
    assert actual == expected
    assert contexts[0].store.outputs == contexts[1].store.outputs
    assert request_chars(actual, []) == request_chars(expected, [])


@pytest.mark.parametrize("margin", [-1, 0, 1])
def test_fallback_exact_boundary_preserves_systems_and_complete_turns(margin):
    """裁剪按完整旧轮次和精确 JSON 边界停止，保留中间系统消息及当前输入对象。"""
    active = {"role": "user", "content": "当前"}
    system = {"role": "system", "content": '中间规则\\"\n😀'}
    tail = [{"role": "user", "content": '上一问\\"\n😀'}, {"role": "assistant", "content": "上一答"}]
    history = [{"role": "user", "content": "旧" * 1000}, system, *tail, active]
    context = ContextManager(limit=request_chars([system, *tail, active], []) + margin)
    context._snapshot = "already-archived"
    result = context._fallback(history, active)
    assert result == ([system, *tail, active] if margin >= 0 else [system, active])
    assert result[-1] is active and result[0] is system
    assert request_chars(result, []) <= context.limit
    assert len(history) == 5


def test_fallback_does_not_remove_required_active_turn():
    """必要的当前轮本身超限时返回失败，不为满足预算删除当前输入或后续消息。"""
    active = {"role": "user", "content": "当前" * 1000}
    history = [{"role": "user", "content": "旧问题"}, active, {"role": "assistant", "content": "当前答复"}]
    original = copy.deepcopy(history)
    context = ContextManager(limit=100)
    context._snapshot = "already-archived"
    assert context._fallback(history, active) is None
    assert history == original
