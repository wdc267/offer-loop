"""覆盖记忆与工具批次、请求预算及会话错误的交界。"""

import copy
import json
import sys

from mini_agent import __main__ as cli
from mini_agent.agent import run_turn
from mini_agent.artifacts import ArtifactStore
from mini_agent.context import ContextManager, ContextOverflow, request_chars
from mini_agent.tools import TOOL_SCHEMAS
from test_memory_cli import record


def test_cancelled_forget_preserves_current_dialogue(tmp_path, monkeypatch):
    """取消删除不清空对话，原记录与先前答复继续可见。"""
    inputs = iter(["y"])
    monkeypatch.setattr("builtins.input", lambda _: next(inputs))
    workspace = tmp_path / "workspace"
    cli.run_session(cli.demo_model, workspace, "/memory add fact 实现任务队列")
    path = tmp_path / ".mini_agent" / "memory.json"
    original = path.read_bytes()
    memory_id = json.loads(original)["records"][0]["id"]
    requests = []

    def model(messages):
        """记录请求并生成用于核对历史的答复。

        参数：
            messages: 请求消息。
        返回值：
            固定答复。
        """
        requests.append(messages)
        return {"role": "assistant", "content": "原答复"}

    inputs = iter(["任务队列", f"/memory forget {memory_id}", "n", "任务队列", "/exit"])
    monkeypatch.setattr("builtins.input", lambda _: next(inputs))
    cli.run_session(model, workspace)
    assert path.read_bytes() == original
    assert any(m.get("content") == "原答复" for m in requests[-1])
    assert memory_id in json.dumps(requests[-1], ensure_ascii=False)


def test_memory_replace_failure_does_not_reset_dialogue(tmp_path, monkeypatch):
    """删除写入失败不得清空对话或声称已提交成功。"""
    from mini_agent import memory

    workspace = tmp_path / "workspace"
    monkeypatch.setattr("builtins.input", lambda _: "y")
    cli.run_session(cli.demo_model, workspace, "/memory add fact 实现任务队列")
    path = tmp_path / ".mini_agent" / "memory.json"
    original = path.read_bytes()
    memory_id = json.loads(original)["records"][0]["id"]
    requests = []

    def fail_replace(*args):
        """模拟原子替换失败。

        参数：
            args: 替换路径参数。
        异常：
            OSError: 模拟无写入权限。
        """
        raise OSError("denied")

    def model(messages):
        """记录原始对话是否保留。

        参数：
            messages: 请求视图。
        返回值：
            固定答复。
        """
        requests.append(messages)
        return {"role": "assistant", "content": "原答复"}

    monkeypatch.setattr(memory.os, "replace", fail_replace)
    inputs = iter(["任务队列", f"/memory forget {memory_id}", "y", "任务队列", "/exit"])
    monkeypatch.setattr("builtins.input", lambda _: next(inputs))
    cli.run_session(model, workspace)
    assert path.read_bytes() == original
    assert any(m.get("content") == "原答复" for m in requests[-1])


def test_memory_view_preserves_closed_tool_batch_and_full_schema_budget():
    """临时记忆不拆散工具批次，且预算计量包括真实工具 schema。"""
    call = {"id": "c1", "function": {"name": "read_resume", "arguments": "{}"}}
    history = [{"role": "system", "content": "规则"},
               {"role": "user", "content": "任务队列"},
               {"role": "assistant", "tool_calls": [call]},
               {"role": "tool", "tool_call_id": "c1", "content": "结果"}]
    original = copy.deepcopy(history)
    context = ContextManager(schemas=TOOL_SCHEMAS, limit=4000)
    view = context.request_messages(history, memories=[record()])
    assert view[-2:] == history[-2:]
    assert request_chars(view, TOOL_SCHEMAS) <= 4000
    assert history == original
    context.limit = request_chars(history, TOOL_SCHEMAS) + 20
    assert context.request_messages(history, memories=[record()]) == history


def test_memory_never_triggers_optional_summary():
    """必要历史能放下时，即使记忆过长也只舍弃记忆而不调用摘要。"""
    history = []

    def forbidden(_):
        """阻止可选记忆触发摘要。

        参数：
            _: 不应出现的摘要输入。
        异常：
            AssertionError: 被意外调用。
        """
        raise AssertionError("可选记忆不应触发摘要")

    requests = []

    def model(messages):
        """保存实际请求并正常完成。

        参数：
            messages: 模型请求。
        返回值：
            完成答复。
        """
        requests.append(messages)
        return {"role": "assistant", "content": "完成"}

    context = ContextManager(schemas=[], limit=200, summarize=forbidden)
    run_turn("任务队列", history, model, {}, {}, context=context, memories=[record("队列" * 1000)])
    assert len(requests) == 1
    assert len(requests[0]) == 1


def test_retry_after_tool_does_not_replay_tool_or_recall(tmp_path):
    """工具已执行后超限只重试模型，不重复执行或携带旧召回。"""
    requests, executions = [], []

    def write():
        """记录合成副作用。

        返回值：
            成功说明。
        """
        executions.append("written")
        return "已写入"

    def model(messages):
        """先调用工具，再模拟超限，最后完成。

        参数：
            messages: 实发请求。
        返回值：
            工具调用或完成答复。
        异常：
            ContextOverflow: 第二次请求模拟超限。
        """
        requests.append(messages)
        if len(requests) == 1:
            return {"role": "assistant", "tool_calls": [{"id": "c1", "function": {
                "name": "write", "arguments": "{}"}}]}
        if len(requests) == 2:
            raise ContextOverflow("limit")
        return {"role": "assistant", "content": "完成"}

    context = ContextManager(store=ArtifactStore(tmp_path / "session"), schemas=[],
                             summarize=lambda _: "参考")
    assert run_turn("任务队列", [], model, {"write": write}, {}, context=context,
                    memories=[record()]) == "完成"
    assert executions == ["written"]
    assert len(requests) == 3
    assert "m1" not in json.dumps(requests[-1], ensure_ascii=False)
    assert requests[-1][-1]["role"] == "tool"


def test_live_repl_management_waits_until_first_normal_task(tmp_path, monkeypatch):
    """真实会话先执行多个管理命令，直到普通任务才初始化一次模型。"""
    factory_calls, requests = [], []

    def model(messages):
        """记录普通任务请求。

        参数：
            messages: 请求视图。
        返回值：
            完成消息。
        """
        requests.append(messages)
        return {"role": "assistant", "content": "完成"}

    def factory():
        """记录模型初始化次数。

        返回值：
            模型替身。
        """
        factory_calls.append(1)
        return model

    inputs = iter(["/memory list", "/memory add gap 任务队列有待验证", "y", "任务队列", "/exit"])
    monkeypatch.setattr("builtins.input", lambda _: next(inputs))
    cli.run_session(None, tmp_path / "workspace", model_factory=factory)
    assert factory_calls == [1]
    assert len(requests) == 1
    assert requests[0][-1] == {"role": "user", "content": "任务队列"}
    assert not any(m.get("content", "").startswith("/memory") for m in requests[0])


def test_actual_cli_boundary_add_search_forget_across_sessions(tmp_path, monkeypatch, capsys):
    """经 main 参数入口保存、重启搜索再删除，验证磁盘与输出一致。"""
    project = tmp_path / "project"
    monkeypatch.setattr(cli, "__file__", str(project / "mini_agent" / "mini_agent" / "__main__.py"))
    monkeypatch.setattr("builtins.input", lambda _: "y")
    monkeypatch.setattr(sys, "argv", ["mini_agent", "--live", "/memory add fact 我实现过任务队列"])
    cli.main()
    path = project / ".mini_agent" / "memory.json"
    memory_id = json.loads(path.read_text(encoding="utf-8"))["records"][0]["id"]
    monkeypatch.setattr(sys, "argv", ["mini_agent", "/memory search 任务队列"])
    cli.main()
    assert memory_id in capsys.readouterr().out
    monkeypatch.setattr(sys, "argv", ["mini_agent", "/memory forget " + memory_id])
    cli.main()
    assert json.loads(path.read_text(encoding="utf-8"))["records"] == []
