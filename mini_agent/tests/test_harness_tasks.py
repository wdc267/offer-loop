"""验证结构化工具执行接缝及原有 Harness 的兼容行为。"""

from unittest.mock import Mock, call

import pytest

from mini_agent import harness


def tool_call(arguments='{"value": "正文"}', name="sample"):
    """构造保留原始 JSON 参数的模型工具调用。

    参数：
        arguments: 模型给出的原始工具参数。
        name: 模型请求的工具名。
    返回值：
        带固定调用 ID 的工具调用字典。
    """
    return {"id": "task-call", "function": {"name": name, "arguments": arguments}}


def tool_message(content):
    """构造预期的原始工具消息。

    参数：
        content: 工具结果或错误、拒绝原因。
    返回值：
        保留角色和调用 ID 的工具消息字典。
    """
    return {"role": "tool", "tool_call_id": "task-call", "content": content}


@pytest.mark.parametrize("content", ["完成", "工具失败：这是正常正文", "操作未执行：这是正常正文"])
def test_execute_tool_returns_structured_success_in_lifecycle_order(content):
    """成功状态不从正文推断，所有执行前检查通过后才通知宿主并执行工具。

    参数：
        content: 工具正常返回的正文。
    """
    trace = Mock()
    trace.pre_first.return_value = None
    trace.pre_second.return_value = None
    trace.tool.return_value = content
    hooks = {"PreToolUse": [trace.pre_first, trace.pre_second], "PostToolUse": [trace.post]}

    outcome = harness.execute_tool(tool_call(), {"sample": trace.tool}, hooks, before_execute=trace.before)

    assert outcome["status"] == "ok"
    assert outcome["message"] == tool_message(content)
    assert trace.mock_calls == [
        call.pre_first("sample", {"value": "正文"}),
        call.pre_second("sample", {"value": "正文"}),
        call.before(), call.tool(value="正文"), call.post("sample", "ok", content),
    ]


@pytest.mark.parametrize("arguments", ["{", "[]", "null", "true", "1", '"text"', None])
def test_execute_tool_rejects_invalid_arguments_without_lifecycle_events(arguments):
    """JSON 解析错误和非对象参数返回 error，不能进入任何执行生命周期。

    参数：
        arguments: 非法 JSON 或不受支持的参数形态。
    """
    trace = Mock()
    outcome = harness.execute_tool(
        tool_call(arguments), {"sample": trace.tool},
        {"PreToolUse": [trace.pre], "PostToolUse": [trace.post]}, before_execute=trace.before,
    )

    assert outcome["status"] == "error"
    assert outcome["message"]["content"].startswith("工具失败：")
    assert outcome["message"] == tool_message(outcome["message"]["content"])
    assert trace.mock_calls == []


def test_execute_tool_rejects_unknown_tool_before_hooks():
    """未知工具返回 error，执行前回调、权限检查和工具均不运行。"""
    trace = Mock()
    outcome = harness.execute_tool(
        tool_call(name="missing"), {"sample": trace.tool},
        {"PreToolUse": [trace.pre], "PostToolUse": [trace.post]}, before_execute=trace.before,
    )

    assert outcome["status"] == "error"
    assert outcome["message"] == tool_message("工具失败：未知工具")
    assert trace.mock_calls == []


@pytest.mark.parametrize("reason", ["用户拒绝", "", False])
def test_execute_tool_preserves_pre_hook_denial_and_short_circuits(reason):
    """任何非 None 的权限拒绝都返回 denied，后续检查和执行均不发生。

    参数：
        reason: 执行前检查返回的拒绝原因。
    """
    trace = Mock()
    trace.deny.return_value = reason
    outcome = harness.execute_tool(
        tool_call(), {"sample": trace.tool},
        {"PreToolUse": [trace.deny, trace.later], "PostToolUse": [trace.post]},
        before_execute=trace.before,
    )

    assert outcome["status"] == "denied"
    assert outcome["message"] == tool_message(str(reason))
    assert trace.mock_calls == [call.deny("sample", {"value": "正文"})]


def test_execute_tool_fails_closed_when_pre_hook_raises(capsys):
    """权限检查异常转换为 denied，不触发宿主通知、后续检查或工具执行。

    参数：
        capsys: pytest 标准输出捕获器。
    """
    trace = Mock()
    trace.pre.side_effect = RuntimeError("private details")
    outcome = harness.execute_tool(
        tool_call(), {"sample": trace.tool},
        {"PreToolUse": [trace.pre, trace.later], "PostToolUse": [trace.post]},
        before_execute=trace.before,
    )

    assert outcome["status"] == "denied"
    assert outcome["message"] == tool_message("操作未执行：执行前检查失败。")
    assert trace.mock_calls == [call.pre("sample", {"value": "正文"})]
    assert "RuntimeError" in capsys.readouterr().err


@pytest.mark.parametrize("error_type", [OSError, TypeError, ValueError, RuntimeError, KeyboardInterrupt])
def test_before_execute_exception_propagates_without_tool_or_post_hook(error_type):
    """宿主执行前回调的异常保持原样传播，不能伪装成工具错误或触发工具执行。

    参数：
        error_type: 宿主回调抛出的异常类型。
    """
    trace = Mock()
    trace.pre.return_value = None
    error = error_type("宿主登记失败")
    trace.before.side_effect = error

    with pytest.raises(error_type) as caught:
        harness.execute_tool(
            tool_call(), {"sample": trace.tool},
            {"PreToolUse": [trace.pre], "PostToolUse": [trace.post]}, before_execute=trace.before,
        )

    assert caught.value is error
    assert trace.mock_calls == [call.pre("sample", {"value": "正文"}), call.before()]


@pytest.mark.parametrize("error_type", [OSError, TypeError, ValueError])
def test_execute_tool_reports_caught_tool_exceptions_as_error(error_type):
    """工具的预期异常返回 error，并将相同状态及内容交给执行后 Hook。

    参数：
        error_type: 工具执行中可转换为错误结果的异常类型。
    """
    trace = Mock()
    trace.tool.side_effect = error_type("执行失败")
    outcome = harness.execute_tool(
        tool_call(), {"sample": trace.tool}, {"PostToolUse": [trace.post]}, before_execute=trace.before,
    )

    assert outcome["status"] == "error"
    assert outcome["message"] == tool_message("工具失败：执行失败")
    assert trace.mock_calls == [
        call.before(), call.tool(value="正文"), call.post("sample", "error", "工具失败：执行失败"),
    ]


@pytest.mark.parametrize("runner", ["execute_tool", "run_tool"])
@pytest.mark.parametrize("error_type", [KeyboardInterrupt, RuntimeError])
def test_uncaught_tool_exception_propagates_without_result_notifications(runner, error_type):
    """工具中断或未约定异常直接传播，不触发执行后 Hook 或结果登记。

    参数：
        runner: 待验证的结构化或兼容执行入口。
        error_type: 不应转换为工具消息的异常类型。
    """
    trace = Mock()
    error = error_type("中断")
    trace.tool.side_effect = error
    kwargs = {"on_result": trace.result} if runner == "run_tool" else {}

    with pytest.raises(error_type) as caught:
        getattr(harness, runner)(tool_call(), {"sample": trace.tool}, {"PostToolUse": [trace.post]}, **kwargs)

    assert caught.value is error
    assert trace.mock_calls == [call.tool(value="正文")]


@pytest.mark.parametrize("error_type", [None, OSError, TypeError, ValueError])
def test_run_tool_reuses_execute_tool_and_preserves_result_notifications(monkeypatch, error_type):
    """兼容入口复用结构化执行，实际执行后的成功或错误都在 PostToolUse 之后登记。

    参数：
        monkeypatch: pytest 属性替换工具。
        error_type: 工具异常类型；None 表示执行成功。
    """
    execute = Mock(wraps=harness.execute_tool)
    monkeypatch.setattr(harness, "execute_tool", execute)
    trace = Mock()
    trace.pre.return_value = None
    trace.tool.return_value = "完成"
    if error_type is not None:
        trace.tool.side_effect = error_type("执行失败")
    status, content = ("ok", "完成") if error_type is None else ("error", "工具失败：执行失败")
    requested = tool_call()
    tools = {"sample": trace.tool}
    hooks = {"PreToolUse": [trace.pre], "PostToolUse": [trace.post]}

    message = harness.run_tool(requested, tools, hooks, on_result=trace.result)

    execute.assert_called_once_with(requested, tools, hooks)
    assert message == tool_message(content)
    assert trace.mock_calls == [
        call.pre("sample", {"value": "正文"}), call.tool(value="正文"),
        call.post("sample", status, content), call.result(message, "sample", {"value": "正文"}, status),
    ]
    assert trace.result.call_args.args[0] is message


@pytest.mark.parametrize("case", ["json", "shape", "unknown", "denied", "pre_error"])
def test_run_tool_does_not_register_unexecuted_results(case):
    """解析错误、未知工具及权限拒绝保留工具消息，但不登记为已执行结果。

    参数：
        case: 未实际执行工具的失败或拒绝场景。
    """
    trace = Mock()
    trace.pre.return_value = "拒绝"
    if case == "pre_error":
        trace.pre.side_effect = ValueError("检查失败")
    requested = tool_call("{" if case == "json" else "[]") if case in {"json", "shape"} else tool_call()
    tools = {} if case == "unknown" else {"sample": trace.tool}

    message = harness.run_tool(
        requested, tools, {"PreToolUse": [trace.pre], "PostToolUse": [trace.post]}, on_result=trace.result,
    )

    assert message == tool_message(message["content"])
    trace.tool.assert_not_called()
    trace.post.assert_not_called()
    trace.result.assert_not_called()


def test_run_tool_registers_argument_binding_error_after_attempted_execution():
    """JSON 对象合法但不能绑定工具参数时视为实际执行错误，仍触发 PostToolUse 和结果登记。"""
    trace = Mock()
    message = harness.run_tool(
        tool_call(), {"sample": str.upper}, {"PostToolUse": [trace.post]}, on_result=trace.result,
    )

    assert message["content"].startswith("工具失败：")
    assert trace.mock_calls == [
        call.post("sample", "error", message["content"]),
        call.result(message, "sample", {"value": "正文"}, "error"),
    ]


def test_run_tool_preserves_checked_arguments_in_result_registration():
    """结果登记接收权限检查后的同一参数对象，避免重新解析丢失已检查的参数。"""
    checked = []

    def pre(name, args):
        """记录权限检查使用的参数并模拟现有 Hook 的参数调整。

        参数：
            name: 工具名。
            args: 本次调用共享的可变参数字典。
        返回值：
            None，允许执行。
        """
        args["value"] = "检查后正文"
        checked.append(args)

    trace = Mock()
    trace.tool.return_value = "完成"
    message = harness.run_tool(
        tool_call(), {"sample": trace.tool}, {"PreToolUse": [pre]}, on_result=trace.result,
    )

    trace.tool.assert_called_once_with(value="检查后正文")
    trace.result.assert_called_once_with(message, "sample", {"value": "检查后正文"}, "ok")
    assert trace.result.call_args.args[2] is checked[0]


def test_post_hook_exception_does_not_change_success_or_skip_registration(capsys):
    """观察 Hook 异常仍被隔离，后续 Hook 和原有结果登记照常执行。

    参数：
        capsys: pytest 标准输出捕获器。
    """
    trace = Mock()
    trace.tool.return_value = "完成"
    trace.post_error.side_effect = RuntimeError("日志失败")
    message = harness.run_tool(
        tool_call(), {"sample": trace.tool}, {"PostToolUse": [trace.post_error, trace.post]},
        on_result=trace.result,
    )

    assert message == tool_message("完成")
    assert trace.mock_calls == [
        call.tool(value="正文"), call.post_error("sample", "ok", "完成"), call.post("sample", "ok", "完成"),
        call.result(message, "sample", {"value": "正文"}, "ok"),
    ]
    assert "RuntimeError" in capsys.readouterr().err


def test_on_result_exception_propagates_after_post_hook():
    """宿主结果登记异常保持向上传播，执行工具和 PostToolUse 不会重复运行。"""
    trace = Mock()
    trace.tool.return_value = "完成"
    error = ValueError("登记失败")
    trace.result.side_effect = error

    with pytest.raises(ValueError) as caught:
        harness.run_tool(
            tool_call(), {"sample": trace.tool}, {"PostToolUse": [trace.post]}, on_result=trace.result,
        )

    assert caught.value is error
    assert trace.mock_calls == [
        call.tool(value="正文"), call.post("sample", "ok", "完成"),
        call.result(tool_message("完成"), "sample", {"value": "正文"}, "ok"),
    ]
