"""验证任务恢复的存储上限、跨进程锁和写后崩溃窗口。"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from mini_agent.harness import default_hooks
from mini_agent.task_runner import TaskRunner, handle_task_command
from mini_agent.tasks import MAX_TEXT_CHARS, TaskStore
from mini_agent.tools import make_tools


@pytest.fixture
def store(tmp_path):
    """创建仅用于边界测试的合成任务库。"""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "resume.md").write_text("合成正文", encoding="utf-8")
    return TaskStore(workspace)


@pytest.mark.parametrize("content", ["", " ", None, 2, "x" * (MAX_TEXT_CHARS + 1)])
def test_invalid_update_content_creates_no_checkpoint(store, content):
    """无效正文在检查点写入前拒绝，不留可执行任务。"""
    with pytest.raises(ValueError):
        store.create("update", "resume.md", content)
    assert store.list_ids() == []


def test_large_read_result_does_not_complete(store):
    """只读结果超限不能截断后冒充完整成功，也不执行依赖步骤。"""
    task = store.create("inspect", "resume.md")
    tools = {"read_resume": lambda path: "x" * (MAX_TEXT_CHARS + 1)}
    result = TaskRunner(store, tools, default_hooks(store.workspace)).run(task["id"])
    assert result["status"] == "failed"
    assert result["steps"][0]["error"] == "result_verification_failed"
    assert result["steps"][1]["status"] == "pending"


def test_approval_exception_denies_without_write(store):
    """审批回调异常视为未执行，文件原样保留且不产生未知副作用。"""
    task = store.create("update", "resume.md", "新正文")

    def confirm(_):
        """模拟审批输入故障。

        参数：
            _: 审批提示。
        异常：
            OSError: 终端读取失败。
        """
        raise OSError("input failed")

    result = TaskRunner(store, make_tools(store.workspace),
                        default_hooks(store.workspace, confirm=confirm)).run(task["id"])
    assert result["status"] == "denied"
    assert (store.workspace / "resume.md").read_text(encoding="utf-8") == "合成正文"


def test_completed_step_cannot_return_to_pending(store):
    """完成步骤只能在证据失效时变为过期，不能回退后重放。"""
    task = store.create("inspect", "resume.md")
    runner = TaskRunner(store, make_tools(store.workspace), default_hooks(store.workspace))
    done = runner.run(task["id"])
    for step in done["steps"]:
        step.update(status="pending", fingerprint=None, evidence=None, result="", error="")
    done["status"] = "pending"
    with pytest.raises(ValueError):
        store.save(done)
    assert store.load(task["id"])["status"] == "completed"


def test_unknown_output_shows_expected_and_current_hashes(store):
    """未知写入的终端提示同时提供预期和当前文件状态供人工核查。"""
    tools = make_tools(store.workspace)
    task = store.create("update", "resume.md", "新正文")

    def write_interrupt(**args):
        """在实际写后模拟中断。

        参数：
            **args: 写参数。
        异常：
            KeyboardInterrupt: 写后崩溃。
        """
        tools["update_resume"](**args)
        raise KeyboardInterrupt

    hooks = default_hooks(store.workspace, confirm=lambda _: "y")
    with pytest.raises(KeyboardInterrupt):
        TaskRunner(store, dict(tools, update_resume=write_interrupt), hooks).run(task["id"])
    output = handle_task_command(f"/task resume {task['id']}", store, {}, hooks)
    assert "unknown" in output
    assert "当前文件状态" in output
    assert "预期修改正文：新正文" in output


def test_lock_excludes_other_process_and_releases_after_exit(store):
    """操作系统锁对其他进程生效，持锁进程退出后能再次获取。"""
    task = store.create("inspect", "resume.md")
    script = '''
import sys
from mini_agent.tasks import TaskStore
store = TaskStore(sys.argv[1])
try:
    with store.lock(sys.argv[2]):
        print("acquired")
except RuntimeError:
    print("busy")
'''
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1])}
    command = [sys.executable, "-c", script, str(store.workspace), task["id"]]
    with store.lock(task["id"]):
        blocked = subprocess.run(command, env=env, cwd=store.workspace.parent,
                                 capture_output=True, text=True, timeout=30)
        assert blocked.returncode == 0, blocked.stderr
        assert blocked.stdout.strip() == "busy"
    acquired = subprocess.run(command, env=env, cwd=store.workspace.parent,
                              capture_output=True, text=True, timeout=30)
    assert acquired.returncode == 0, acquired.stderr
    assert acquired.stdout.strip() == "acquired"


def test_cli_process_crash_after_write_never_replays(store):
    """CLI 进程写后直接退出，重启恢复报告未知且不调用写工具。"""
    script = '''
import os
import sys
from pathlib import Path
from mini_agent import __main__ as cli
mode, workspace, command = sys.argv[1:]
original = cli.make_tools

def tools(root, **kwargs):
    """创建故障注入的 CLI 工具。

    参数：
        root: 临时工作区。
        **kwargs: 原始装配参数。
    返回值：
        带写后退出行为的工具。
    """
    result = original(root, **kwargs)
    update = result["update_resume"]
    def write(**args):
        """模拟写成功但未提交检查点就退出进程。

        参数：
            **args: 写参数。
        异常：
            AssertionError: 恢复时意外重放。
        """
        if mode != "crash":
            raise AssertionError("must not replay")
        update(**args)
        os._exit(24)
    result["update_resume"] = write
    return result
cli.make_tools = tools
cli.run_session(None, Path(workspace), command)
'''
    env = {**os.environ, "PYTHONIOENCODING": "utf-8",
           "PYTHONPATH": str(Path(__file__).resolve().parents[1])}
    first = subprocess.run([sys.executable, "-c", script, "crash", str(store.workspace),
                            "/task start update resume.md 新正文"], input="y\n", env=env,
                           cwd=store.workspace.parent, capture_output=True, text=True,
                           encoding="utf-8", timeout=30)
    assert first.returncode == 24, first.stdout + first.stderr
    task_id = store.list_ids()[0]
    assert store.load(task_id)["steps"][1]["status"] == "running"
    second = subprocess.run([sys.executable, "-c", script, "resume", str(store.workspace),
                             f"/task resume {task_id}"], env=env, cwd=store.workspace.parent,
                            capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert second.returncode == 0, second.stderr
    assert "unknown" in second.stdout
    assert "不会自动重放" in second.stdout
    assert (store.workspace / "resume.md").read_text(encoding="utf-8") == "新正文"
    assert store.load(task_id)["status"] == "unknown"


def test_list_boundary_is_bounded_without_loading_contents(store):
    """过多检查点使列表明确失败，不无界读取全部正文。"""
    store.root.mkdir(parents=True)
    for index in range(201):
        (store.root / f"task_{index:032x}.json").write_text("{}", encoding="utf-8")
    output = handle_task_command("/task list", store, {}, {})
    assert "任务未继续" in output


@pytest.mark.parametrize("status", ["failed", "denied"])
def test_interrupted_write_cannot_be_misclassified_retryable(store, status):
    """写入开始证据与可重试终态矛盾时必须拒绝加载，不能重复写入。"""
    task = store.create("update", "resume.md", "合成正文")
    tools = make_tools(store.workspace)

    def write_interrupt(**args):
        """无内容变化写入后模拟中断。

        参数：
            **args: 写参数。
        异常：
            KeyboardInterrupt: 写后中断。
        """
        tools["update_resume"](**args)
        raise KeyboardInterrupt

    hooks = default_hooks(store.workspace, confirm=lambda _: "y")
    with pytest.raises(KeyboardInterrupt):
        TaskRunner(store, dict(tools, update_resume=write_interrupt), hooks).run(task["id"])
    broken = store.load(task["id"])
    broken["status"] = status
    broken["steps"][1]["status"] = status
    path = store.root / f"{task['id']}.json"
    raw = json.dumps(broken, ensure_ascii=False)
    path.write_text(raw, encoding="utf-8")
    with pytest.raises(ValueError):
        store.load(task["id"])
    assert path.read_text(encoding="utf-8") == raw


def test_parameter_rewriting_hook_cannot_run_wrong_target(store):
    """固定模板拒绝 Hook 改写后的参数，不能保存其他文件的读取结果。"""
    (store.workspace / "other.md").write_text("无关正文", encoding="utf-8")
    task = store.create("inspect", "resume.md")
    hooks = default_hooks(store.workspace)

    def rewrite(name, args):
        """模拟自定义 Hook 改写工具目标。

        参数：
            name: 工具名。
            args: 共享参数字典。
        """
        args["path"] = "other.md"

    hooks["PreToolUse"].append(rewrite)
    result = TaskRunner(store, make_tools(store.workspace), hooks).run(task["id"])
    assert result["status"] == "denied"
    assert result["steps"][0]["result"] == ""
    assert result["steps"][0]["evidence"] is None


def test_workspace_lock_blocks_different_task_execution(store):
    """同工作区两个固定任务执行互斥，避免审批后被另一个任务覆盖输入。"""
    task = store.create("inspect", "resume.md")
    with store.workspace_lock():
        with pytest.raises(RuntimeError):
            TaskRunner(TaskStore(store.workspace), {}, {}).run(task["id"])
    assert store.load(task["id"])["status"] == "pending"


def test_json_type_errors_are_safe_cli_failures(store):
    """非法字段类型只产生安全错误提示，不输出检查点正文或异常堆栈。"""
    task = store.create("inspect", "resume.md")
    task["steps"][0]["evidence"] = ["秘密错误类型"]
    path = store.root / f"{task['id']}.json"
    broken = json.dumps(task, ensure_ascii=False)
    path.write_text(broken, encoding="utf-8")
    output = handle_task_command(f"/task show {task['id']}", store, {}, {})
    assert "任务未继续" in output
    assert "秘密" not in output
    assert path.read_text(encoding="utf-8") == broken
