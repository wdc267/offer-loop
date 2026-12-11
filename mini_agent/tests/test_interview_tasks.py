"""验证面试报告检查点、审批和保守恢复边界。"""

import copy
import hashlib
import json
from pathlib import Path

import pytest

from mini_agent.interview_tasks import InterviewRunner, InterviewStore


@pytest.fixture
def store(tmp_path):
    """提供含合成简历、JD 和资料的隔离工作区。

    参数：
        tmp_path: pytest 临时目录。
    返回值：
        面试任务存储。
    """
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    for name in ("resume.md", "jd.txt"):
        (workspace / name).write_text(f"合成资料 {name}", encoding="utf-8")
    knowledge = tmp_path / "knowledge"
    knowledge.mkdir()
    (knowledge / "source.md").write_text("合成检索资料", encoding="utf-8")
    return InterviewStore(workspace)


def draft(store):
    """构造带原始字节证据的完整草稿。

    参数：
        store: 隔离任务存储。
    返回值：
        生成回调要求的完整字典。
    """
    source = store.workspace.parent / "knowledge" / "source.md"
    return {"report": "# 面试报告\n\n问题与证据\n", "evidence": [
        {"source": str(source), "version": hashlib.sha256(source.read_bytes()).hexdigest()}]}


def approve(prompt):
    """显式同意独立的报告保存审批。

    参数：
        prompt: 宿主审批提示。
    返回值：
        肯定答案。
    """
    return "yes"


def forbidden(*args):
    """阻止不应重放的生成或审批。

    参数：
        *args: 被调用参数。
    异常：
        AssertionError: 意外重放。
    """
    raise AssertionError("不应重放")


def interrupt(*args):
    """模拟只读阶段的用户中断。

    参数：
        *args: 回调参数。
    异常：
        KeyboardInterrupt: 模拟中断。
    """
    raise KeyboardInterrupt


def test_create_cross_instance_and_completed_no_replay(store, capsys):
    """新实例恢复同一检查点，完成后仅核对证据而不重新生成审批或写入。"""
    task = store.create("resume.md", "jd.txt")
    other = InterviewStore(store.workspace)
    assert other.load(task["id"]) == task
    result = InterviewRunner(other, lambda task: draft(store), approve).run(task["id"])
    assert result["status"] == "completed"
    target = store.workspace / "reports" / f"{task['id']}.md"
    assert target.read_text(encoding="utf-8") == draft(store)["report"]
    before = target.stat().st_mtime_ns
    assert InterviewRunner(store, forbidden, forbidden).run(task["id"]) == result
    assert target.stat().st_mtime_ns == before
    captured = capsys.readouterr()
    assert draft(store)["report"] in captured.out
    assert "source.md" not in captured.err and "面试报告" not in captured.err


def test_denied_draft_is_reused_only_on_explicit_run(store):
    """拒绝保存不写报告，再次显式运行复用草稿并重新审批。"""
    task = store.create("resume.md", "jd.txt")
    denied = InterviewRunner(store, lambda task: draft(store), lambda prompt: "no").run(task["id"])
    assert denied["status"] == "denied"
    assert not (store.workspace / "reports" / f"{task['id']}.md").exists()
    assert InterviewRunner(InterviewStore(store.workspace), forbidden, approve).run(task["id"])["status"] == "completed"


def test_existing_report_never_overwritten(store):
    """报告已存在时停止且不覆盖原字节。"""
    task = store.create("resume.md", "jd.txt")
    target = store.workspace / "reports" / f"{task['id']}.md"
    target.parent.mkdir()
    target.write_bytes(b"existing")
    result = InterviewRunner(store, lambda task: draft(store), approve).run(task["id"])
    assert result["status"] in {"failed", "unknown"}
    assert target.read_bytes() == b"existing"


@pytest.mark.parametrize("name", ["resume.md", "jd.txt", "source.md"])
def test_approval_rechecks_all_versions(store, name):
    """审批期间输入或检索证据变化应标为过期，不能保存报告。"""
    task = store.create("resume.md", "jd.txt")

    def mutate(prompt):
        """在审批窗口改变受核验文件。

        参数：
            prompt: 宿主审批提示。
        返回值：
            肯定答案。
        """
        path = (store.workspace.parent / "knowledge" / name if name == "source.md"
                else store.workspace / name)
        path.write_text("changed", encoding="utf-8")
        return "y"

    result = InterviewRunner(store, lambda task: draft(store), mutate).run(task["id"])
    assert result["status"] == "stale"
    assert not (store.workspace / "reports" / f"{task['id']}.md").exists()


def test_changed_input_stops_before_generation(store):
    """创建后输入变化直接过期，不能调用模型或审批。"""
    task = store.create("resume.md", "jd.txt")
    (store.workspace / "resume.md").write_bytes(b"changed")
    assert InterviewRunner(store, forbidden, forbidden).run(task["id"])["status"] == "stale"


def test_readonly_interrupt_retries_but_ready_draft_skips_generate(store):
    """只读生成中断可以重跑，草稿持久化后的审批中断不重新生成。"""
    task = store.create("resume.md", "jd.txt")
    with pytest.raises(KeyboardInterrupt):
        InterviewRunner(store, interrupt, forbidden).run(task["id"])
    assert store.load(task["id"])["status"] == "generating"
    with pytest.raises(KeyboardInterrupt):
        InterviewRunner(store, lambda task: draft(store), interrupt).run(task["id"])
    assert store.load(task["id"])["status"] == "draft"
    assert InterviewRunner(InterviewStore(store.workspace), forbidden, approve).run(task["id"])["status"] == "completed"


@pytest.mark.parametrize("exception", [ValueError("bad"), OSError("disk")])
def test_generate_failure_is_explicit_and_retryable(store, exception):
    """生成明确报错落为 failed，显式重试可以恢复。"""
    task = store.create("resume.md", "jd.txt")

    def fail(value):
        """模拟生成阶段明确失败。

        参数：
            value: 任务副本。
        异常：
            ValueError、OSError: 参数化故障。
        """
        raise exception

    assert InterviewRunner(store, fail, forbidden).run(task["id"])["status"] == "failed"
    assert InterviewRunner(store, lambda task: draft(store), approve).run(task["id"])["status"] == "completed"


def test_writing_interrupt_recovers_unknown_without_replay(store, monkeypatch):
    """写入过程中中断保留 writing，跨实例恢复仅标 unknown 且不重放。"""
    task = store.create("resume.md", "jd.txt")
    original = Path.open

    def interrupted(path, mode="r", *args, **kwargs):
        """只中断最终报告打开操作。

        参数：
            path: 目标路径。
            mode: 打开模式。
            *args: 位置参数。
            **kwargs: 关键字参数。
        返回值：
            未中断路径的文件对象。
        异常：
            KeyboardInterrupt: 报告写入中断。
        """
        if path.parent.name == "reports" and "x" in mode:
            raise KeyboardInterrupt
        return original(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", interrupted)
    with pytest.raises(KeyboardInterrupt):
        InterviewRunner(store, lambda task: draft(store), approve).run(task["id"])
    assert store.load(task["id"])["status"] == "writing"
    recovered = InterviewRunner(InterviewStore(store.workspace), forbidden, forbidden).run(task["id"])
    assert recovered["status"] == "unknown"
    assert InterviewRunner(store, forbidden, forbidden).run(task["id"]) == recovered


def test_output_tamper_marks_completed_stale(store):
    """已完成报告被改变后只标过期，不重新生成或审批。"""
    task = store.create("resume.md", "jd.txt")
    InterviewRunner(store, lambda task: draft(store), approve).run(task["id"])
    (store.workspace / "reports" / f"{task['id']}.md").write_bytes(b"tampered")
    assert InterviewRunner(store, forbidden, forbidden).run(task["id"])["status"] == "stale"


@pytest.mark.parametrize("broken", ["not json", '{"version":1,"version":1}', "[]"])
def test_bad_checkpoints_never_overwritten(store, broken):
    """损坏 JSON 或重复字段应拒绝读取和覆盖，保持坏库原字节。"""
    task = store.create("resume.md", "jd.txt")
    path = store.root / f"{task['id']}.json"
    path.write_text(broken, encoding="utf-8")
    with pytest.raises(ValueError):
        store.load(task["id"])
    with pytest.raises(ValueError):
        store.save(task)
    assert path.read_text(encoding="utf-8") == broken


@pytest.mark.parametrize("field,value", [
    ("version", True), ("version", 2), ("status", []), ("status", "completed"),
    ("workspace", "elsewhere"), ("draft", "forged"), ("evidence", [{}]),
    ("output_hash", "0" * 64), ("extra", None),
    ("audit", None), ("audit", {"references": [{}], "notes": []}),
])
def test_invalid_checkpoint_structure_is_rejected(store, field, value):
    """未知字段、非法版本和缺失完成证据均不能加载或覆盖。"""
    task = store.create("resume.md", "jd.txt")
    invalid = copy.deepcopy(task)
    invalid[field] = value
    path = store.root / f"{task['id']}.json"
    raw = json.dumps(invalid)
    path.write_text(raw, encoding="utf-8")
    with pytest.raises(ValueError):
        store.load(task["id"])
    with pytest.raises(ValueError):
        store.save(task)
    assert path.read_text(encoding="utf-8") == raw


@pytest.mark.parametrize("path", ["../resume.md", "/resume.md", "resume.doc", "./resume.md", "a/../resume.md"])
def test_input_path_restrictions(store, path):
    """输入只接受工作区内规范相对 Markdown、文本或 PDF 路径。"""
    with pytest.raises(ValueError):
        store.create(path, "jd.txt")


def test_input_size_and_link_rejected(store, monkeypatch):
    """输入超限或路径带联接都拒绝创建检查点。"""
    (store.workspace / "big.md").write_bytes(b"x" * (1024 * 1024 + 1))
    with pytest.raises(ValueError):
        store.create("big.md", "jd.txt")
    original = Path.is_junction
    monkeypatch.setattr(Path, "is_junction", lambda path: path.name == "resume.md" or original(path))
    with pytest.raises(ValueError):
        store.create("resume.md", "jd.txt")


def test_immutable_inputs_and_completed_evidence(store):
    """已有输入和完成草稿证据不可由保存接口改写。"""
    task = store.create("resume.md", "jd.txt")
    changed = copy.deepcopy(task)
    changed["inputs"]["resume.md"] = "0" * 64
    with pytest.raises(ValueError):
        store.save(changed)
    result = InterviewRunner(store, lambda task: draft(store), approve).run(task["id"])
    changed = copy.deepcopy(result)
    changed["draft"] += "tampered"
    changed["draft_hash"] = hashlib.sha256(changed["draft"].encode()).hexdigest()
    changed["output_hash"] = changed["draft_hash"]
    with pytest.raises(ValueError):
        store.save(changed)


def test_checkpoint_failure_stops_before_report_write(store, monkeypatch):
    """writing 检查点保存失败必须向上传播且不能写报告。"""
    task = store.create("resume.md", "jd.txt")
    original = store.save

    def fail_writing(value):
        """阻止 writing 检查点提交。

        参数：
            value: 待保存任务。
        异常：
            OSError: 模拟磁盘故障。
        """
        if value["status"] == "writing":
            raise OSError("disk")
        original(value)

    monkeypatch.setattr(store, "save", fail_writing)
    with pytest.raises(OSError):
        InterviewRunner(store, lambda task: draft(store), approve).run(task["id"])
    assert store.load(task["id"])["status"] == "draft"
    assert not (store.workspace / "reports" / f"{task['id']}.md").exists()


def test_generation_input_change_stops_before_approval(store):
    """模型生成期间输入变化时立即过期，不持久化草稿或进入审批。"""
    task = store.create("resume.md", "jd.txt")

    def mutate(value):
        """生成时改变 JD 输入。

        参数：
            value: 任务副本。
        返回值：
            模拟生成草稿。
        """
        (store.workspace / "jd.txt").write_bytes(b"changed")
        return draft(store)

    result = InterviewRunner(store, mutate, forbidden).run(task["id"])
    assert result["status"] == "stale"
    assert result["draft"] is None


def test_evidence_outside_authorized_root_is_not_read(store, monkeypatch):
    """检查点证据超出宿主授权范围时不得尝试读取任意绝对文件。"""
    task = store.create("resume.md", "jd.txt")
    generated = draft(store)
    source = store.workspace / "resume.md"
    generated["evidence"] = [{"source": str(source), "version": task["inputs"]["resume.md"]}]
    runner = InterviewRunner(store, lambda value: generated, forbidden)
    original = Path.open

    # 直接调用版本读取器，避免把合法的简历复核误判成资料读取。
    monkeypatch.setattr(Path, "open", forbidden)
    with pytest.raises(ValueError, match="授权"):
        runner._source_hash(str(source))
    monkeypatch.setattr(Path, "open", original)
    assert runner.run(task["id"])["status"] == "stale"


def test_explicit_single_pdf_root_accepts_large_evidence(store):
    """显式授权单 PDF 可以读取超过输入上限但不超过 16 MiB 的资料。"""
    source = store.workspace.parent / "manual.pdf"
    source.write_bytes(b"synthetic PDF" * 100_000)
    generated = draft(store)
    generated["evidence"] = [{"source": str(source), "version": hashlib.sha256(source.read_bytes()).hexdigest()}]
    task = store.create("resume.md", "jd.txt")
    runner = InterviewRunner(store, lambda value: generated, approve, knowledge_root=source)
    assert runner.run(task["id"])["status"] == "completed"
    assert InterviewRunner(store, forbidden, forbidden, knowledge_root=source).run(task["id"])["status"] == "completed"


def test_completed_evidence_change_is_stale(store):
    """已完成报告的来源资料变化只标过期，不能重新审批或覆盖输出。"""
    task = store.create("resume.md", "jd.txt")
    InterviewRunner(store, lambda value: draft(store), approve).run(task["id"])
    (store.workspace.parent / "knowledge" / "source.md").write_bytes(b"changed")
    assert InterviewRunner(store, forbidden, forbidden).run(task["id"])["status"] == "stale"


def test_report_io_failure_is_unknown(store, monkeypatch):
    """报告新建阶段发生 I/O 故障标为 unknown，不能假定没有副作用。"""
    task = store.create("resume.md", "jd.txt")
    original = Path.open

    def fail_report(path, mode="r", *args, **kwargs):
        """模拟报告创建发生磁盘故障。

        参数：
            path: 待打开路径。
            mode: 文件模式。
            *args: 额外位置参数。
            **kwargs: 额外关键字参数。
        返回值：
            非报告文件对象。
        异常：
            OSError: 报告写入失败。
        """
        if path.parent.name == "reports" and "x" in mode:
            raise OSError("disk unavailable")
        return original(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", fail_report)
    assert InterviewRunner(store, lambda value: draft(store), approve).run(task["id"])["status"] == "unknown"
    assert InterviewRunner(store, forbidden, forbidden).run(task["id"])["status"] == "unknown"


def test_completed_checkpoint_failure_preserves_writing_and_report(store, monkeypatch):
    """报告成功写入后检查点失败必须上抛，保留报告且恢复 unknown。"""
    task = store.create("resume.md", "jd.txt")
    original = store.save

    def fail_completed(value):
        """阻止 completed 检查点提交。

        参数：
            value: 待保存任务。
        异常：
            OSError: 模拟磁盘故障。
        """
        if value["status"] == "completed":
            raise OSError("disk")
        original(value)

    monkeypatch.setattr(store, "save", fail_completed)
    with pytest.raises(OSError):
        InterviewRunner(store, lambda value: draft(store), approve).run(task["id"])
    assert store.load(task["id"])["status"] == "writing"
    target = store.workspace / "reports" / f"{task['id']}.md"
    assert target.read_text(encoding="utf-8") == draft(store)["report"]
    assert InterviewRunner(InterviewStore(store.workspace), forbidden, forbidden).run(task["id"])["status"] == "unknown"


def test_checkpoint_limit_and_exclusive_lock(store):
    """超限检查点被拒绝，跨实例独占锁阻止重复执行。"""
    task = store.create("resume.md", "jd.txt")
    with store.lock(task["id"]):
        with pytest.raises(RuntimeError):
            InterviewRunner(InterviewStore(store.workspace), forbidden, forbidden).run(task["id"])
    path = store.root / f"{task['id']}.json"
    path.write_bytes(b" " * (2 * 1024 * 1024 + 1))
    with pytest.raises(ValueError):
        store.load(task["id"])
    with pytest.raises(ValueError):
        store.save(task)
    assert path.stat().st_size == 2 * 1024 * 1024 + 1


@pytest.mark.parametrize("kind", ["large", "junction", "unsupported", "missing"])
def test_unavailable_evidence_prevents_approval(store, monkeypatch, kind):
    """资料超限、联接、格式不支持或缺失时不能进入报告保存审批。"""
    task = store.create("resume.md", "jd.txt")
    generated = draft(store)
    source = Path(generated["evidence"][0]["source"])
    if kind == "large":
        source.write_bytes(b"x" * (16 * 1024 * 1024 + 1))
    elif kind == "junction":
        original = Path.is_junction
        monkeypatch.setattr(Path, "is_junction", lambda path: path == source or original(path))
    elif kind == "unsupported":
        generated["evidence"][0]["source"] = str(source.with_suffix(".exe"))
    else:
        generated["evidence"][0]["source"] = str(source.with_name("missing.md"))
    assert InterviewRunner(store, lambda value: generated, forbidden).run(task["id"])["status"] == "stale"


@pytest.mark.parametrize("evidence", [
    [{}], [{"source": "relative.md", "version": "0" * 64}],
    [{"source": 1, "version": "0" * 64}],
])
def test_malformed_generation_evidence_is_failed(store, evidence):
    """模型生成的证据结构不合法应明确 failed，而不是留下执行中状态。"""
    task = store.create("resume.md", "jd.txt")
    generated = {"report": "# 报告", "evidence": evidence}
    assert InterviewRunner(store, lambda value: generated, forbidden).run(task["id"])["status"] == "failed"


def test_generation_cannot_mutate_host_task(store):
    """注入回调收到任务副本，不能改变宿主的输入版本或报告输出边界。"""
    task = store.create("resume.md", "jd.txt")

    def mutate(value):
        """尝试从生成回调修改任务定义。

        参数：
            value: 隔离的任务副本。
        返回值：
            合法草稿。
        """
        value["inputs"]["resume.md"] = "0" * 64
        value["workspace"] = "elsewhere"
        value["id"] = "tampered"
        return draft(store)

    result = InterviewRunner(store, mutate, approve).run(task["id"])
    assert result["status"] == "completed"
    assert result["inputs"] == task["inputs"]
    assert result["workspace"] == task["workspace"]
    assert result["id"] == task["id"]


def test_reference_audit_is_immutable_after_draft(store):
    """已形成的参考快照与降级说明不可在拒绝保存后被改写或移除。"""
    task = store.create("resume.md", "jd.txt")
    generated = draft(store)
    generated["audit"] = {"references": [], "notes": ["未配置搜索；模型知识。"]}
    result = InterviewRunner(store, lambda _: generated, lambda _: "n").run(task["id"])
    changed = copy.deepcopy(result)
    changed["audit"]["notes"] = ["篡改"]
    with pytest.raises(ValueError, match="完成草稿"):
        store.save(changed)
    changed = copy.deepcopy(result)
    changed.pop("audit")
    with pytest.raises(ValueError, match="完成草稿"):
        store.save(changed)
    assert store.load(task["id"])["audit"] == generated["audit"]
