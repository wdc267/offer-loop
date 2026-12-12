"""验证两类检查点复用的有界读取与原子提交机制。"""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from mini_agent import interview_tasks, tasks


@pytest.fixture(params=[tasks, interview_tasks], ids=["task", "interview"])
def checkpoint(request, tmp_path):
    """为两类业务提供已保存的检查点及其调用模块。

    参数：
        request: 当前参数化业务模块。
        tmp_path: pytest 隔离目录。
    返回值：
        存储实例、合法任务和业务模块的元组。
    异常：
        ValueError、OSError: 合成输入或检查点创建失败。
    """
    module = request.param
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    for name in ("resume.md", "jd.txt"):
        (workspace / name).write_text("合成输入", encoding="utf-8")
    if module is tasks:
        store = tasks.TaskStore(workspace)
        task = store.create("inspect", "resume.md")
    else:
        store = interview_tasks.InterviewStore(workspace)
        task = store.create("resume.md", "jd.txt")
    return store, task, module


def test_nested_duplicate_rejects_load_and_overwrite(checkpoint):
    """合法结构中的嵌套重复字段也必须拒绝，保存时重新读取并保留坏原件。"""
    store, task, module = checkpoint
    path = store.root / f"{task['id']}.json"
    field = json.dumps("resume.md") + ":" + json.dumps(task["inputs"]["resume.md"])
    raw = tasks.serialized(task).replace(field, f"{field},{field}").encode("utf-8")
    path.write_bytes(raw)
    message = ("检查点版本、JSON 或内容不合法；原文件未修改" if module is tasks
               else "面试检查点不合法；原文件未修改")
    for operation in (lambda: store.load(task["id"]), lambda: store.save(task)):
        with pytest.raises(ValueError) as error:
            operation()
        assert str(error.value) == message
        assert path.read_bytes() == raw
    assert not list(store.root.glob("*.tmp"))


@pytest.mark.parametrize("grows_after_stat", [False, True], ids=["metadata", "bounded-read"])
def test_oversize_rejected_before_parsing(checkpoint, monkeypatch, grows_after_stat):
    """静态超限与元数据检查后增长均被拒绝，两类业务保留各自错误文案和原字节。"""
    store, task, module = checkpoint
    path = store.root / f"{task['id']}.json"
    raw = b" " * (module.MAX_FILE_BYTES + 1)
    path.write_bytes(raw)
    if grows_after_stat:
        original_stat = Path.stat

        def small_metadata(candidate, *args, **kwargs):
            """模拟检查点在元数据检查后增长。

            参数：
                candidate: 被检查路径。
                *args: 原位置参数。
                **kwargs: 原命名参数。
            返回值：
                检查点的缩小元数据，或其他路径的真实元数据。
            异常：
                OSError: 原路径查询失败。
            """
            metadata = original_stat(candidate, *args, **kwargs)
            return (SimpleNamespace(st_mode=metadata.st_mode, st_size=0)
                    if candidate == path else metadata)

        monkeypatch.setattr(Path, "stat", small_metadata)
        message = "检查点超过 2 MiB" if module is tasks else "面试检查点超过 2 MiB"
    else:
        message = ("检查点不是普通文件或超过 2 MiB" if module is tasks
                   else "检查点必须是至多 2 MiB 的普通文件")
    with pytest.raises(ValueError) as error:
        store.load(task["id"])
    assert str(error.value) == message
    assert path.read_bytes() == raw


def test_valid_task_with_mismatched_filename_is_not_overwritten(checkpoint):
    """业务结构合法但 ID 与文件名不同仍拒绝读取和覆盖，原件保持不变。"""
    store, task, module = checkpoint
    path = store.root / f"{task['id']}.json"
    raw = tasks.serialized({**task, "id": "task_" + "0" * 32}).encode("utf-8")
    path.write_bytes(raw)
    message = ("检查点 ID 与文件名不一致" if module is tasks
               else "面试检查点 ID 与文件名不一致")
    for operation in (lambda: store.load(task["id"]), lambda: store.save(task)):
        with pytest.raises(ValueError) as error:
            operation()
        assert str(error.value) == message
        assert path.read_bytes() == raw
    assert not list(store.root.glob("*.tmp"))


def test_temporary_collision_is_exclusive(checkpoint, monkeypatch):
    """临时文件重名时排他创建失败，旧检查点与残留文件均不得覆盖或删除。"""
    store, task, module = checkpoint
    path = store.root / f"{task['id']}.json"
    original = path.read_bytes()
    temporary = store.root / f".{task['id']}.fixed.tmp"
    temporary.write_bytes(b"retained failure evidence")
    monkeypatch.setattr(module, "uuid4", lambda: SimpleNamespace(hex="fixed"))
    with pytest.raises(FileExistsError):
        store.save(task)
    assert path.read_bytes() == original
    assert temporary.read_bytes() == b"retained failure evidence"


@pytest.mark.parametrize("failure", ["fsync", "replace"])
def test_atomic_failure_preserves_original_and_temporary(checkpoint, monkeypatch, failure):
    """同步或原子替换失败不覆盖原件、不清理临时文件，并兼容调用模块整体替换 os。"""
    store, task, module = checkpoint
    path = store.root / f"{task['id']}.json"
    original = path.read_bytes()
    if module is tasks:
        task["status"] = task["steps"][0]["status"] = "failed"
    else:
        task["status"] = "generating"
    calls = []
    real_os = module.os

    def sync(descriptor):
        """记录同步调用并在指定位置模拟故障。

        参数：
            descriptor: 临时文件描述符。
        返回值：
            无。
        异常：
            OSError: 指定的同步故障或真实磁盘故障。
        """
        calls.append("fsync")
        if failure == "fsync":
            raise OSError("storage failure")
        real_os.fsync(descriptor)

    def replace(source, target):
        """在原子替换前停止提交，保留已同步临时文件。

        参数：
            source: 临时文件路径。
            target: 检查点目标路径。
        返回值：
            无。
        异常：
            OSError: 固定替换故障。
        """
        calls.append("replace")
        assert source.parent == store.root and target == path
        raise OSError("storage failure")

    monkeypatch.setattr(module, "os", SimpleNamespace(fsync=sync, replace=replace))
    with pytest.raises(OSError, match="storage failure"):
        store.save(task)
    assert calls == (["fsync"] if failure == "fsync" else ["fsync", "replace"])
    assert path.read_bytes() == original
    assert store.load(task["id"]) == json.loads(original)
    temporary, = store.root.glob("*.tmp")
    assert temporary.read_bytes() == tasks.serialized(task).encode("utf-8")
