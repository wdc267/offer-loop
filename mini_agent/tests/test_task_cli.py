"""验证任务 CLI 的本地分发与跨进程恢复。"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from mini_agent import __main__ as cli
from mini_agent.tasks import TaskStore


@pytest.fixture
def workspace(tmp_path):
    """创建不涉及仓库真实材料的合成工作区。"""
    path = tmp_path / "workspace"
    path.mkdir()
    (path / "resume.md").write_text("## 项目经历\n合成队列", encoding="utf-8")
    return path


def forbidden_model(*args):
    """拒绝本地命令初始化或调用模型。

    参数：
        *args: 意外传入的模型参数。
    异常：
        AssertionError: 模型不应参与固定任务。
    """
    raise AssertionError("本地任务不能调用模型")


def test_live_task_command_does_not_initialize_sdk(workspace, capsys):
    """即使设置真实模式工厂，本地任务仍不调用 SDK 且可完成。"""
    cli.run_session(None, workspace, "/task start inspect resume.md", model_factory=forbidden_model)
    output = capsys.readouterr()
    assert "completed" in output.out
    assert "项目经历" in output.out
    assert "合成队列" not in output.err
    assert len(TaskStore(workspace).list_ids()) == 1


def test_main_cli_arguments_dispatch_local_tasks(workspace, monkeypatch, capsys):
    """真实模式 CLI 参数进入本地任务，不读取密钥或初始化模型。"""
    project = workspace.parent
    monkeypatch.setattr(cli, "__file__", str(project / "mini_agent" / "mini_agent" / "__main__.py"))
    monkeypatch.setattr(sys, "argv", ["mini_agent", "--live", "/task start inspect resume.md"])
    monkeypatch.setattr(cli, "live_model", forbidden_model)
    cli.main()
    output = capsys.readouterr()
    assert "completed" in output.out
    assert "合成队列" not in output.err


def test_management_not_in_dialogue(workspace, monkeypatch):
    """本地任务结果不进入普通会话历史，也不作为长期记忆保存。"""
    inputs = iter(["/task start inspect resume.md", "普通指令", "/exit"])
    monkeypatch.setattr("builtins.input", lambda _: next(inputs))
    requests = []

    def model(messages):
        """记录普通请求。

        参数：
            messages: 实际模型请求。
        返回值：
            固定答复。
        """
        requests.append(messages)
        return {"role": "assistant", "content": "完成"}

    cli.run_session(model, workspace)
    assert len(requests) == 1
    assert len(requests[0]) == 2
    assert requests[0][-1]["content"] == "普通指令"
    assert not (workspace.parent / ".mini_agent" / "memory.json").exists()


def test_corrupt_task_list_does_not_block_other_tasks(workspace, capsys):
    """列表逐条报告坏检查点，其他健康任务仍可查看且坏文件未覆盖。"""
    store = TaskStore(workspace)
    bad = store.create("inspect", "resume.md")
    good = store.create("inspect", "resume.md")
    path = store.root / f"{bad['id']}.json"
    path.write_text("秘密坏 JSON", encoding="utf-8")
    cli.run_session(forbidden_model, workspace, "/task list")
    output = capsys.readouterr()
    assert good["id"] in output.out
    assert "检查点不可用" in output.out
    assert "秘密坏 JSON" not in output.out + output.err
    assert path.read_text(encoding="utf-8") == "秘密坏 JSON"


def test_subprocess_interrupt_restart_does_not_repeat_first_step(workspace):
    """CLI 首步完成后进程中断，重启恢复不再读取已完成步骤。"""
    package = Path(cli.__file__).resolve().parents[1]
    script = '''
import sys
from pathlib import Path
from mini_agent import __main__ as cli
mode, workspace, command = sys.argv[1:]
original = cli.make_tools

def tools(root, **kwargs):
    """装配跨进程故障注入工具。

    参数：
        root: 临时工作区。
        **kwargs: 原装配参数。
    返回值：
        带故障注入的工具映射。
    """
    result = original(root, **kwargs)
    if mode == "interrupt":
        def stop(**args):
            """模拟只读步骤中断。

            参数：
                **args: 工具参数。
            异常：
                KeyboardInterrupt: 进程中断。
            """
            raise KeyboardInterrupt
        result["analyze_resume"] = stop
    else:
        def forbidden(**args):
            """拒绝重复执行已完成步骤。

            参数：
                **args: 工具参数。
            异常：
                AssertionError: 重放已完成的读取。
            """
            raise AssertionError("completed read must not repeat")
        result["read_resume"] = forbidden
    return result
cli.make_tools = tools
try:
    cli.run_session(None, Path(workspace), command)
except KeyboardInterrupt:
    sys.exit(23)
'''
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONPATH": str(package)}
    first = subprocess.run([sys.executable, "-c", script, "interrupt", str(workspace),
                            "/task start inspect resume.md"], cwd=workspace.parent,
                           env=env, capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert first.returncode == 23, first.stdout + first.stderr
    task_id = re.search(r"task_[0-9a-f]{32}", first.stdout).group()
    checkpoint = workspace.parent / ".mini_agent" / "tasks" / f"{task_id}.json"
    before = json.loads(checkpoint.read_text(encoding="utf-8"))
    assert [step["status"] for step in before["steps"]] == ["completed", "running"]
    second = subprocess.run([sys.executable, "-c", script, "resume", str(workspace),
                             f"/task resume {task_id}"], cwd=workspace.parent,
                            env=env, capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert second.returncode == 0, second.stderr
    assert "completed" in second.stdout
    assert "项目经历" in second.stdout
    after = json.loads(checkpoint.read_text(encoding="utf-8"))
    assert after["steps"][0] == before["steps"][0]
    assert after["status"] == "completed"
