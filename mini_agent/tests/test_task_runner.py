"""验证任务执行、输入证据及保守中断恢复。"""

import copy

import pytest

from mini_agent.harness import default_hooks
from mini_agent.task_runner import TaskRunner
from mini_agent.tasks import TaskStore
from mini_agent.tools import make_tools


@pytest.fixture
def setup(tmp_path):
    """提供合成简历、检查点库与真实本地工具。"""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "resume.md").write_text("## 项目经历\n实现队列，降低耗时 30%。", encoding="utf-8")
    store = TaskStore(workspace)
    tools = make_tools(workspace)
    return store, tools


def runner(store, tools, answer="y"):
    """构造使用固定审批的任务执行器。

    参数：
        store: 临时任务库。
        tools: 工具映射。
        answer: 审批回复。
    返回值：
        绑定真实 Harness 的执行器。
    """
    return TaskRunner(store, tools, default_hooks(store.workspace, confirm=lambda _: answer))


def test_inspect_completes_and_resume_skips_all(setup):
    """完成只读任务后恢复不再调用工具，保存结果可核验。"""
    store, tools = setup
    task = store.create("inspect", "resume.md")
    done = runner(store, tools).run(task["id"])
    assert done["status"] == "completed"
    assert "量化表述：1" in done["steps"][1]["result"]
    assert all(step["fingerprint"] and step["evidence"] for step in done["steps"])
    assert runner(store, {}).run(task["id"]) == done


def test_read_interruption_resumes_only_unfinished_step(setup):
    """第二个只读步骤中断后恢复仅重做未完成步骤，保留前步结果。"""
    store, tools = setup
    task = store.create("inspect", "resume.md")
    broken = dict(tools, analyze_resume=interrupt)
    with pytest.raises(KeyboardInterrupt):
        runner(store, broken).run(task["id"])
    saved = store.load(task["id"])
    assert [step["status"] for step in saved["steps"]] == ["completed", "running"]
    done = runner(store, {"analyze_resume": tools["analyze_resume"]}).run(task["id"])
    assert done["status"] == "completed"
    assert done["steps"][0] == saved["steps"][0]


def interrupt(**kwargs):
    """模拟工具开始后进程中断。

    参数：
        **kwargs: 工具参数。
    异常：
        KeyboardInterrupt: 模拟用户中断。
    """
    raise KeyboardInterrupt


def test_changed_input_stops_before_downstream_execution(setup):
    """恢复前原文变化使依赖链过期，不执行尚未完成的步骤。"""
    store, tools = setup
    task = store.create("inspect", "resume.md")
    with pytest.raises(KeyboardInterrupt):
        runner(store, dict(tools, analyze_resume=interrupt)).run(task["id"])
    (store.workspace / "resume.md").write_text("其他合成内容", encoding="utf-8")
    stale = runner(store, {}).run(task["id"])
    assert stale["status"] == "stale"
    assert stale["steps"][0]["status"] == "stale"


def test_write_interruption_never_replays_even_if_expected_file_exists(setup):
    """写入后中断即使文件与预期一致也转未知，不自动认领完成或重放。"""
    store, tools = setup
    task = store.create("update", "resume.md", "合成的新正文")

    def write_then_interrupt(**args):
        """完成实际写入后模拟崩溃。

        参数：
            **args: 原写入参数。
        异常：
            KeyboardInterrupt: 写后中断。
        """
        tools["update_resume"](**args)
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        runner(store, dict(tools, update_resume=write_then_interrupt)).run(task["id"])
    assert (store.workspace / "resume.md").read_text(encoding="utf-8") == "合成的新正文"
    unknown = runner(store, {}).run(task["id"])
    assert unknown["status"] == "unknown"
    assert unknown["steps"][1]["status"] == "unknown"
    assert runner(store, {}).run(task["id"])["status"] == "unknown"


def test_running_checkpoint_failure_prevents_write(setup, monkeypatch):
    """写前 running 保存失败不得进入实际写工具。"""
    store, tools = setup
    task = store.create("update", "resume.md", "不能被写入")
    original = (store.workspace / "resume.md").read_bytes()
    save = store.save

    def fail_running(record):
        """仅在写步骤的执行前检查点注入故障。

        参数：
            record: 拟保存检查点。
        异常：
            OSError: 写前存储失败。
        """
        if record["steps"][1]["status"] == "running":
            raise OSError("running save failed")
        save(record)

    monkeypatch.setattr(store, "save", fail_running)
    with pytest.raises(OSError):
        runner(store, tools).run(task["id"])
    assert (store.workspace / "resume.md").read_bytes() == original
    assert store.load(task["id"])["steps"][1]["status"] == "pending"


def test_completion_save_failure_recovers_as_unknown(setup, monkeypatch):
    """写成功后终态落盘失败保留 running，下一次恢复停在未知状态。"""
    store, tools = setup
    task = store.create("update", "resume.md", "新正文")
    save = store.save

    def fail_completed(record):
        """写步骤完成状态提交时注入故障。

        参数：
            record: 拟提交任务。
        异常：
            OSError: 最终提交失败。
        """
        if record["steps"][1]["status"] == "completed":
            raise OSError("completed save failed")
        save(record)

    monkeypatch.setattr(store, "save", fail_completed)
    with pytest.raises(OSError):
        runner(store, tools).run(task["id"])
    assert store.load(task["id"])["steps"][1]["status"] == "running"
    monkeypatch.setattr(store, "save", save)
    assert runner(store, {}).run(task["id"])["status"] == "unknown"


def test_write_error_is_unknown_not_retryable(setup):
    """写工具异常可能有部分副作用，因此不以普通失败自动重试。"""
    store, tools = setup
    task = store.create("update", "resume.md", "新正文")

    def partial_write(**args):
        """模拟部分写入后 I/O 错误。

        参数：
            **args: 写参数。
        异常：
            OSError: 部分写入后的磁盘错误。
        """
        (store.workspace / args["path"]).write_text("部分", encoding="utf-8")
        raise OSError("partial write")

    unknown = runner(store, dict(tools, update_resume=partial_write)).run(task["id"])
    assert unknown["status"] == "unknown"
    assert runner(store, {}).run(task["id"])["status"] == "unknown"


def test_denied_write_requires_fresh_approval_on_resume(setup):
    """拒绝后文件不变，显式恢复需再次审批才能执行。"""
    store, tools = setup
    task = store.create("update", "resume.md", "新正文")
    original = (store.workspace / "resume.md").read_bytes()
    denied = runner(store, tools, "n").run(task["id"])
    assert denied["status"] == "denied"
    assert (store.workspace / "resume.md").read_bytes() == original
    assert runner(store, tools, "n").run(task["id"])["status"] == "denied"
    done = runner(store, tools, "y").run(task["id"])
    assert done["status"] == "completed"
    assert (store.workspace / "resume.md").read_text(encoding="utf-8") == "新正文"


def test_completed_update_is_not_stale_from_own_write(setup):
    """完成写入后的核验使用最终文件状态，不误判前置分析输入过期。"""
    store, tools = setup
    task = store.create("update", "resume.md", "新正文\n第二行\r\n第三行")
    done = runner(store, tools).run(task["id"])
    assert done["status"] == "completed"
    assert runner(store, {}).run(task["id"]) == done
    (store.workspace / "resume.md").write_text("外部改动", encoding="utf-8")
    assert runner(store, {}).run(task["id"])["status"] == "stale"


def test_input_changed_during_approval_does_not_write(setup):
    """审批期间原文件发生变化时停止，不使用过期审批覆盖新文件。"""
    store, tools = setup
    task = store.create("update", "resume.md", "新正文")

    def confirm(_):
        """模拟用户审批期间外部修改。

        参数：
            _: 审批提示。
        返回值：
            同意。
        """
        (store.workspace / "resume.md").write_text("审批时变更", encoding="utf-8")
        return "y"

    hooks = default_hooks(store.workspace, confirm=confirm)
    stale = TaskRunner(store, tools, hooks).run(task["id"])
    assert stale["status"] == "stale"
    assert (store.workspace / "resume.md").read_text(encoding="utf-8") == "审批时变更"


def test_read_failure_can_explicitly_resume(setup):
    """只读工具明确失败不会标完成，显式恢复可以再次执行。"""
    store, tools = setup
    task = store.create("inspect", "resume.md")

    def fail(**kwargs):
        """模拟无副作用的读取失败。

        参数：
            **kwargs: 读取参数。
        异常：
            ValueError: 提取失败。
        """
        raise ValueError("read error")

    assert runner(store, dict(tools, read_resume=fail)).run(task["id"])["status"] == "failed"
    assert runner(store, tools).run(task["id"])["status"] == "completed"


def test_result_tampering_is_rejected(setup):
    """已完成记录的结果与证据哈希不一致时拒绝读取。"""
    store, tools = setup
    task = store.create("inspect", "resume.md")
    done = runner(store, tools).run(task["id"])
    bad = copy.deepcopy(done)
    bad["steps"][0]["result"] = "伪造结果"
    with pytest.raises(ValueError):
        store.save(bad)


def test_pdf_derived_target_verified_without_rewriting(tmp_path):
    """PDF 更新证据同时包含原件和派生 Markdown，恢复不覆盖派生文件。"""
    from pypdf import PdfWriter

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    with (workspace / "resume.pdf").open("wb") as stream:
        writer = PdfWriter()
        writer.add_blank_page(width=100, height=100)
        writer.write(stream)
    store = TaskStore(workspace)
    tools = make_tools(workspace)
    tools["analyze_resume"] = lambda path: "合成 PDF 分析"
    task = store.create("update", "resume.pdf", "新 Markdown")
    original = (workspace / "resume.pdf").read_bytes()
    assert runner(store, tools).run(task["id"])["status"] == "completed"
    assert runner(store, {}).run(task["id"])["status"] == "completed"
    assert (workspace / "resume.pdf").read_bytes() == original
    (workspace / "resume_new.md").write_text("外部改动", encoding="utf-8")
    assert runner(store, {}).run(task["id"])["status"] == "stale"
