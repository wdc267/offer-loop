"""验证固定任务检查点的严格存储、路径和并发边界。"""

import copy
import json

import pytest

from mini_agent.tasks import TaskStore


@pytest.fixture
def store(tmp_path):
    """提供只包含合成简历的隔离任务库。"""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "resume.md").write_text("# 项目经历\n队列优化 30%", encoding="utf-8")
    return TaskStore(workspace)


def test_create_roundtrip_fixed_dependencies(store):
    """创建任务生成宿主 ID，固定分工和依赖可从新实例完整读取。"""
    task = store.create("inspect", "resume.md")
    loaded = TaskStore(store.workspace).load(task["id"])
    assert loaded == task
    assert task["status"] == "pending"
    assert [step["tool"] for step in task["steps"]] == ["read_resume", "analyze_resume"]
    assert task["steps"][1]["blocked_by"] == ["s1"]
    assert all(step["owner"] == "host" for step in task["steps"])


@pytest.mark.parametrize("change", [
    lambda task: task.update(version=2),
    lambda task: task.update(status="completed"),
    lambda task: task["steps"][0].update(status="invented"),
    lambda task: task["steps"][0].update(blocked_by=["s1"]),
    lambda task: task["steps"][0].update(blocked_by=["s2"]),
    lambda task: task["steps"][1].update(tool="delete_resume"),
    lambda task: task["steps"][0].update(status="completed"),
    lambda task: task.update(extra="field"),
    lambda task: task["steps"][0].update(owner="model"),
    lambda task: task.update(template=[]),
    lambda task: task.update(path="."),
    lambda task: task.update(path="folder/"),
    lambda task: task.update(status=[]),
    lambda task: task["steps"][0].update(evidence={"before": [], "after": None, "result_hash": None}),
])
def test_bad_checkpoint_rejected_without_overwrite(store, change):
    """未知版本、状态矛盾或篡改模板均拒绝读取，保存不覆盖坏原件。"""
    task = store.create("inspect", "resume.md")
    change(task)
    path = store.root / f"{task['id']}.json"
    broken = json.dumps(task, ensure_ascii=False)
    path.write_text(broken, encoding="utf-8")
    with pytest.raises(ValueError):
        store.load(task["id"])
    with pytest.raises(ValueError):
        store.save(task)
    assert path.read_text(encoding="utf-8") == broken


def test_corrupt_json_and_duplicate_keys_are_not_empty(store):
    """损坏 JSON 和重复字段不能被当成空任务或自动覆盖。"""
    task = store.create("inspect", "resume.md")
    path = store.root / f"{task['id']}.json"
    for broken in ('{"version":1,"version":1}', '隐私坏正文'):
        path.write_text(broken, encoding="utf-8")
        with pytest.raises(ValueError):
            store.load(task["id"])
        with pytest.raises(ValueError):
            store.save(task)
        assert path.read_text(encoding="utf-8") == broken


@pytest.mark.parametrize("task_id", ["../memory", "task_../../bad", "x", 1])
def test_invalid_ids_cannot_escape_store(store, task_id):
    """非法 ID 在拼接路径前被拒绝，不访问其他文件。"""
    with pytest.raises(ValueError):
        store.load(task_id)


def test_lock_is_exclusive_and_released(store):
    """同任务的第二个执行者被拒绝，退出锁后可以再次执行。"""
    task = store.create("inspect", "resume.md")
    with store.lock(task["id"]):
        with pytest.raises(RuntimeError, match="正在执行"):
            with TaskStore(store.workspace).lock(task["id"]):
                pytest.fail("不能重入同任务锁")
    with store.lock(task["id"]):
        assert store.load(task["id"])["status"] == "pending"


def test_atomic_replace_failure_preserves_original(store, monkeypatch):
    """原子替换失败时旧检查点保持原样，不能假装状态提交成功。"""
    task = store.create("inspect", "resume.md")
    original = store.load(task["id"])
    monkeypatch.setattr("mini_agent.tasks.os.replace", fail_replace)
    with pytest.raises(OSError):
        store.save(copy.deepcopy(task))
    assert store.load(task["id"]) == original


def fail_replace(*args):
    """模拟磁盘原子替换故障。

    参数：
        *args: 被替换函数的参数。
    异常：
        OSError: 固定磁盘故障。
    """
    raise OSError("disk unavailable")


def test_checkpoint_size_limit_checked_before_json(store):
    """超限检查点被有界读取拒绝。"""
    task = store.create("inspect", "resume.md")
    path = store.root / f"{task['id']}.json"
    path.write_bytes(b" " * (2 * 1024 * 1024 + 1))
    with pytest.raises(ValueError):
        store.load(task["id"])


def test_linked_store_rejected(tmp_path, monkeypatch):
    """任务目录链接不被用于保存检查点，无链接权限时模拟相同链接检查分支。"""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "resume.md").write_text("合成简历", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    parent = tmp_path / ".mini_agent"
    parent.mkdir()
    try:
        (parent / "tasks").symlink_to(outside, target_is_directory=True)
    except OSError:
        original = type(parent).is_symlink
        monkeypatch.setattr(type(parent), "is_symlink",
                            lambda path: path == parent / "tasks" or original(path))
    with pytest.raises(ValueError):
        TaskStore(workspace).create("inspect", "resume.md")
    assert list(outside.iterdir()) == []


def test_redirected_path_rejected(store, monkeypatch):
    """解析重定向即使没有可用的真实符号链接也必须被拒绝。"""
    task = store.create("inspect", "resume.md")
    original = type(store.root).resolve

    def redirected(path, *args, **kwargs):
        """模拟任务根路径解析到另一目录。

        参数：
            path: 被解析路径。
            *args: 原参数。
            **kwargs: 原命名参数。
        返回值：
            任务根的重定向路径，其他路径维持原解析。
        """
        return store.root.parent / "elsewhere" if path == store.root else original(path, *args, **kwargs)

    monkeypatch.setattr(type(store.root), "resolve", redirected)
    with pytest.raises(ValueError):
        store.load(task["id"])
