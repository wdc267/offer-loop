"""验证记忆请求视图、会话管理和 CLI 的离线闭环。"""

import copy
import json
import sys

from mini_agent import __main__ as cli
from mini_agent.agent import run_turn
from mini_agent.artifacts import ArtifactStore
from mini_agent.context import ContextManager, ContextOverflow, request_chars


def record(content="实现任务队列", kind="fact"):
    """构造带来源的合成记忆。

    参数：
        content: 合成正文。
        kind: 记录类别。
    返回值：
        合法记录字典。
    """
    return {"id": "m1", "kind": kind, "content": content,
            "confirmation": "confirmed" if kind == "fact" else "unverified",
            "source": {"origin": "user_input", "session_id": "s1", "excerpt": content},
            "created_at": "2026-11-30T00:00:00+00:00",
            "confirmed_at": "2026-11-30T00:00:00+00:00" if kind == "fact" else None}


def test_request_view_uses_remaining_budget_without_mutating_history():
    """记忆只进入临时视图，空间不足时整条舍弃且真实用户原文不变。"""
    history = [{"role": "system", "content": "规则"}, {"role": "user", "content": "任务队列"}]
    original = copy.deepcopy(history)
    context = ContextManager(schemas=[], limit=4000)
    view = context.request_messages(history, memories=[record()])
    assert "m1" in json.dumps(view, ensure_ascii=False)
    assert view[-1] is history[-1]
    assert history == original
    context.limit = request_chars(history, [])
    assert context.request_messages(history, memories=[record()]) == history
    assert context.request_messages(history, memories=[record()], include_memories=False) == history


def test_turn_memory_does_not_enter_history_or_snapshot(tmp_path):
    """压缩快照和摘要只处理真实历史，执行模型单独收到召回数据。"""
    history = [{"role": "system", "content": "规则"},
               {"role": "user", "content": "旧问题"},
               {"role": "assistant", "content": "旧答复" * 2000}]
    summaries, requests = [], []

    def summarize(messages):
        """记录摘要输入并返回短摘要。

        参数：
            messages: 摘要输入。
        返回值：
            固定历史摘要。
        """
        summaries.append(copy.deepcopy(messages))
        return "历史参考"

    def model(messages):
        """记录执行请求。

        参数：
            messages: 实发视图。
        返回值：
            固定完成消息。
        """
        requests.append(messages)
        return {"role": "assistant", "content": "完成"}

    store = ArtifactStore(tmp_path / "session")
    context = ContextManager(store=store, schemas=[], limit=2200, summarize=summarize)
    assert run_turn("任务队列", history, model, {}, {}, context=context, memories=[record()]) == "完成"
    assert "m1" in json.dumps(requests[0], ensure_ascii=False)
    assert "Memory：" not in json.dumps(history, ensure_ascii=False)
    assert "Memory：" not in json.dumps(summaries, ensure_ascii=False)
    snapshots = list((store.root / "transcripts").glob("*.json"))
    assert snapshots
    assert all("Memory：" not in p.read_text(encoding="utf-8") for p in snapshots)


def test_overflow_retry_disables_memory(tmp_path):
    """服务端超限后沿用原补救机会，重试不携带可选记忆。"""
    requests = []

    def model(messages):
        """首个请求超限，第二个成功。

        参数：
            messages: 执行视图。
        返回值：
            完成消息。
        异常：
            ContextOverflow: 首次模拟服务端超限。
        """
        requests.append(messages)
        if len(requests) == 1:
            raise ContextOverflow("limit")
        return {"role": "assistant", "content": "完成"}

    context = ContextManager(store=ArtifactStore(tmp_path / "session"), schemas=[],
                             summarize=lambda _: "历史参考")
    run_turn("任务队列", [], model, {}, {}, context=context, memories=[record()])
    assert len(requests) == 2
    assert "m1" in json.dumps(requests[0], ensure_ascii=False)
    assert "m1" not in json.dumps(requests[1], ensure_ascii=False)


def test_live_management_does_not_initialize_model(tmp_path, monkeypatch, capsys):
    """真实模式的管理命令无需密钥或模型初始化即可执行。"""
    project = tmp_path / "project"
    monkeypatch.setattr(cli, "__file__", str(project / "mini_agent" / "mini_agent" / "__main__.py"))
    monkeypatch.setattr(sys, "argv", ["mini_agent", "--live", "/memory list"])

    def forbidden():
        """拒绝管理命令初始化模型。

        异常：
            AssertionError: 意外进入模型初始化。
        """
        raise AssertionError("管理命令不能初始化模型")

    monkeypatch.setattr(cli, "live_model", forbidden)
    cli.main()
    assert "记忆" in capsys.readouterr().out


def test_cli_restart_and_delete_reset_dialogue(tmp_path, monkeypatch, capsys):
    """保存后重启可召回，删除后当前对话和后续召回均不残留旧记录。"""
    workspace = tmp_path / "workspace"
    inputs = iter(["y"])
    monkeypatch.setattr("builtins.input", lambda _: next(inputs))
    cli.run_session(cli.demo_model, workspace, "/memory add fact 我实现过任务队列")
    payload = json.loads((tmp_path / ".mini_agent" / "memory.json").read_text(encoding="utf-8"))
    memory_id = payload["records"][0]["id"]
    requests = []

    def model(messages):
        """在首轮复述记忆以检查删除清空。

        参数：
            messages: 执行请求。
        返回值：
            合成答复。
        """
        requests.append(copy.deepcopy(messages))
        return {"role": "assistant", "content": "我实现过任务队列" if len(requests) == 1 else "完成"}

    inputs = iter(["任务队列", f"/memory forget {memory_id}", "y", "任务队列", "/exit"])
    monkeypatch.setattr("builtins.input", lambda _: next(inputs))
    cli.run_session(model, workspace)
    assert memory_id in json.dumps(requests[0], ensure_ascii=False)
    assert len(requests[1]) == 2
    assert requests[1][-1] == {"role": "user", "content": "任务队列"}
    assert json.loads((tmp_path / ".mini_agent" / "memory.json").read_text(encoding="utf-8"))["records"] == []
    assert "删除" in capsys.readouterr().out


def test_corrupt_memory_warns_without_breaking_normal_task(tmp_path, capsys):
    """损坏记忆告警而不影响普通任务，也不在日志泄漏坏文件正文。"""
    directory = tmp_path / ".mini_agent"
    directory.mkdir()
    path = directory / "memory.json"
    path.write_text("秘密损坏正文", encoding="utf-8")
    cli.run_session(cli.demo_model, tmp_path / "workspace", "上一条指令")
    output = capsys.readouterr()
    assert "上一条指令：无" in output.out
    assert "Memory" in output.err
    assert "秘密损坏正文" not in output.err
    assert path.read_text(encoding="utf-8") == "秘密损坏正文"
