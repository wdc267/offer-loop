"""面试报告固定任务的持久草稿、独立保存审批与保守恢复。"""

import copy
import hashlib
import json
import os
import stat
from pathlib import Path
from uuid import uuid4

from .tasks import (DIGEST, MAX_FILE_BYTES, MAX_TEXT_CHARS, TASK_ID, TaskStore,
                    check_path, digest, file_hash, serialized, unique_object)

MAX_EVIDENCE_BYTES = 16 * 1024 * 1024
MAX_EVIDENCE_COUNT = 200
FIELDS = {"version", "id", "workspace", "resume", "jd", "inputs", "status",
          "draft", "draft_hash", "evidence", "error", "output_hash"}
STATUSES = {"pending", "generating", "draft", "writing", "completed", "failed",
            "denied", "unknown", "stale"}
TRANSITIONS = {
    "pending": {"pending", "generating", "stale"},
    "generating": {"generating", "draft", "failed", "stale"},
    "draft": {"draft", "writing", "denied", "failed", "stale"},
    "failed": {"failed", "generating", "draft", "stale"},
    "denied": {"denied", "draft", "stale"},
    "writing": {"writing", "completed", "unknown"},
    "completed": {"completed", "stale"},
    "unknown": {"unknown"}, "stale": {"stale"},
}


def relative_input(value):
    """校验工作区内规范相对输入路径。

    参数：
        value: 简历或 JD 的相对路径字符串。
    返回值：
        原样的合法路径。
    异常：
        ValueError: 路径不规范、越界或格式不支持。
    """
    if (not isinstance(value, str) or not value or len(value) > 1000
            or "\\" in value or "\x00" in value or Path(value).is_absolute()
            or any(part in {"", ".", ".."} or ":" in part or Path(part).is_reserved()
                   for part in value.split("/"))
            or Path(value).as_posix() != value
            or Path(value).suffix.lower() not in {".md", ".txt", ".pdf"}):
        raise ValueError("输入必须是工作区内规范相对 .md/.txt/.pdf 路径")
    return value


def valid_hash(value):
    """判断字段是否为 SHA-256 十六进制摘要。

    参数：
        value: 待校验字段。
    返回值：
        是否为合法摘要。
    """
    return isinstance(value, str) and DIGEST.fullmatch(value) is not None


def validate_evidence(evidence):
    """校验证据的严格结构，不读取任何来源文件。

    参数：
        evidence: 来源记录列表。
    异常：
        ValueError: 来源、版本、数量或重复记录非法。
    """
    if not isinstance(evidence, list) or len(evidence) > MAX_EVIDENCE_COUNT:
        raise ValueError("资料证据数量不合法")
    seen = set()
    for record in evidence:
        if not isinstance(record, dict) or set(record) != {"source", "version"}:
            raise ValueError("资料证据结构不合法")
        source = record["source"]
        if (not isinstance(source, str) or not source or len(source) > 2000
                or "\x00" in source or not Path(source).is_absolute()
                or source in seen or not valid_hash(record["version"])):
            raise ValueError("资料来源或版本不合法")
        seen.add(source)


def validate_audit(audit):
    """校验可选参考快照和降级说明，不访问网络来源。

    参数：
        audit: 含 references 和 notes 的生成审计字典。
    异常：
        ValueError: 字段、数量、类型或长度不合法。
    """
    from .interview_search import safe_url

    if (not isinstance(audit, dict) or set(audit) != {"references", "notes"}
            or not isinstance(audit["references"], list) or len(audit["references"]) > 20
            or not isinstance(audit["notes"], list) or len(audit["notes"]) > 20
            or any(not isinstance(note, str) or len(note) > 200 for note in audit["notes"])):
        raise ValueError("参考详情结构不合法")
    fields = {"id", "kind", "topic_id", "source", "title", "content", "retrieved_at"}
    seen = set()
    for item in audit["references"]:
        if (not isinstance(item, dict) or set(item) != fields
                or any(not isinstance(value, str) or len(value) > 2000 for value in item.values())
                or item["kind"] not in {"local", "web"} or not item["id"] or item["id"] in seen
                or not item["content"].strip()
                or item["kind"] == "web" and not safe_url(item["source"])):
            raise ValueError("参考详情条目不合法")
        seen.add(item["id"])


def validate(task, workspace):
    """严格校验面试检查点结构和阶段证据，不使用 M7 模板校验。

    参数：
        task: 从 JSON 读取或待保存的完整任务。
        workspace: 宿主绑定工作区。
    异常：
        ValueError: 版本、字段、状态、大小或证据不一致。
    """
    if not isinstance(task, dict) or set(task) not in (FIELDS, FIELDS | {"audit"}):
        raise ValueError("面试检查点结构不合法")
    if "audit" in task:
        validate_audit(task["audit"])
    if (type(task["version"]) is not int or task["version"] != 1
            or task["workspace"] != str(workspace)
            or not isinstance(task["id"], str) or not TASK_ID.fullmatch(task["id"])):
        raise ValueError("面试检查点版本、工作区或 ID 不合法")
    paths = {relative_input(task["resume"]), relative_input(task["jd"])}
    if (not isinstance(task["inputs"], dict) or set(task["inputs"]) != paths
            or not all(valid_hash(value) for value in task["inputs"].values())):
        raise ValueError("面试输入证据不合法")
    status = task["status"]
    if not isinstance(status, str) or status not in STATUSES:
        raise ValueError("面试任务状态不合法")
    error = task["error"]
    if not isinstance(error, str) or len(error) > 80:
        raise ValueError("面试任务错误字段不合法")
    if bool(error) != (status in {"failed", "denied", "unknown", "stale"}):
        raise ValueError("面试状态与错误不一致")
    validate_evidence(task["evidence"])
    report = task["draft"]
    if report is None:
        if task["draft_hash"] is not None or task["evidence"]:
            raise ValueError("未生成草稿不能包含完成证据")
        if status not in {"pending", "generating", "failed", "stale"}:
            raise ValueError("当前状态缺少完成草稿")
    elif (not isinstance(report, str) or not report.strip() or len(report) > MAX_TEXT_CHARS
          or task["draft_hash"] != digest(report)
          or status in {"pending", "generating"}):
        raise ValueError("完成草稿或摘要不合法")
    output_hash = task["output_hash"]
    if output_hash is not None:
        if (status not in {"completed", "stale"} or report is None
                or not valid_hash(output_hash) or output_hash != task["draft_hash"]):
            raise ValueError("报告输出证据不合法")
    if status == "completed" and output_hash is None:
        raise ValueError("完成报告缺少输出证据")


def input_versions(workspace, resume, jd):
    """有界读取两个输入的原始字节版本。

    参数：
        workspace: 宿主工作区绝对路径。
        resume: 简历规范相对路径。
        jd: JD 规范相对路径。
    返回值：
        相对路径到 SHA-256 的映射。
    异常：
        ValueError: 输入缺失、越界、链接、格式或大小不合法。
        OSError: 文件读取失败。
    """
    versions = {}
    check_path(workspace)
    for name in (resume, jd):
        relative_input(name)
        value = file_hash(workspace / name)
        if value is None:
            raise ValueError("简历或 JD 文件不存在")
        versions[name] = value
    return versions


class InterviewStore(TaskStore):
    """复用固定任务路径检查和操作系统锁，隔离保存面试检查点。"""

    def __init__(self, workspace):
        """绑定工作区和独立 interviews 目录。

        参数：
            workspace: 输入及报告所属工作区。
        """
        super().__init__(workspace)
        self.root = self.workspace.parent / ".mini_agent" / "interviews"

    def create(self, resume_path, jd_path):
        """创建并持久化输入版本，不生成报告或恢复聊天。

        参数：
            resume_path: 工作区内相对简历路径。
            jd_path: 工作区内相对 JD 路径。
        返回值：
            已保存的 pending 任务。
        异常：
            ValueError: 路径、输入或检查点不合法。
            OSError: 输入读取或持久化失败。
        """
        task = {"version": 1, "id": f"task_{uuid4().hex}", "workspace": str(self.workspace),
                "resume": relative_input(resume_path), "jd": relative_input(jd_path),
                "inputs": input_versions(self.workspace, resume_path, jd_path),
                "status": "pending", "draft": None, "draft_hash": None,
                "evidence": [], "error": "", "output_hash": None}
        with self.lock(task["id"]):
            self.save(task)
        return task

    def load(self, task_id):
        """有界读取并严格校验面试检查点，不修复或覆盖坏库。

        参数：
            task_id: 宿主生成的合法任务 ID。
        返回值：
            已校验任务字典。
        异常：
            ValueError: 文件、版本、重复字段或状态不合法。
            OSError: 检查点读取失败。
        """
        path = self._path(task_id)
        metadata = path.stat()
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > MAX_FILE_BYTES:
            raise ValueError("检查点必须是至多 2 MiB 的普通文件")
        with path.open("rb") as stream:
            raw = stream.read(MAX_FILE_BYTES + 1)
        check_path(path)
        if len(raw) > MAX_FILE_BYTES:
            raise ValueError("面试检查点超过 2 MiB")
        try:
            task = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object)
            validate(task, self.workspace)
        except (ValueError, TypeError, KeyError, RecursionError):
            raise ValueError("面试检查点不合法；原文件未修改") from None
        if task["id"] != task_id:
            raise ValueError("面试检查点 ID 与文件名不一致")
        return task

    def save(self, task):
        """原子提交检查点，禁止篡改定义、完成草稿或终态证据。

        参数：
            task: 拟保存的完整任务；执行期间由调用方持锁。
        异常：
            ValueError: 坏库、非法状态转移、不可变字段变化或大小超限。
            OSError: 持久化失败；不回滚已发生操作。
        """
        validate(task, self.workspace)
        path = self._path(task["id"])
        if path.exists():
            old = self.load(task["id"])
            for key in {"id", "version", "workspace", "resume", "jd", "inputs"}:
                if old[key] != task[key]:
                    raise ValueError("不能改变面试任务定义或输入证据")
            if task["status"] not in TRANSITIONS[old["status"]]:
                raise ValueError("非法面试任务状态转移")
            immutable = set()
            if old["draft"] is not None:
                immutable.update({"draft", "draft_hash", "evidence", "audit"})
            if old["status"] in {"completed", "unknown", "stale"}:
                immutable.update(FIELDS - {"status", "error"})
            if any(old.get(key) != task.get(key) for key in immutable):
                raise ValueError("不能改写完成草稿或终态证据")
        raw = serialized(task).encode("utf-8")
        if len(raw) > MAX_FILE_BYTES:
            raise ValueError("面试检查点超过 2 MiB")
        self.root.mkdir(parents=True, exist_ok=True)
        check_path(path)
        temporary = self.root / f".{task['id']}.{uuid4().hex}.tmp"
        check_path(temporary)
        with temporary.open("xb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        check_path(temporary)
        check_path(path)
        os.replace(temporary, path)


class InterviewRunner:
    """执行可重跑的只读生成阶段与不可重放的独立审批写阶段。"""

    def __init__(self, store, generate, confirm=input, *, knowledge_root=None):
        """绑定宿主生成回调、独立审批和资料授权边界。

        参数：
            store: InterviewStore 实例。
            generate: 接收任务副本，返回 report/evidence 及可选 audit 的只读回调。
            confirm: 接收审批提示并返回用户答案的函数。
            knowledge_root: 显式授权资料文件或目录，默认工作区同级 knowledge。
        """
        self.store, self.generate, self.confirm = store, generate, confirm
        self.knowledge_root = (Path(knowledge_root).absolute() if knowledge_root is not None
                               else store.workspace.parent / "knowledge")

    def _save(self, task, status, error=""):
        """保存任务状态，不在终端打印常规进度日志。

        参数：
            task: 当前任务。
            status: 新状态。
            error: 不含正文的固定错误代码。
        异常：
            ValueError: 检查点非法。
            OSError: 检查点持久化失败，立即停止。
        """
        task.update(status=status, error=error)
        self.store.save(task)

    def _inputs_valid(self, task):
        """复核原始简历和 JD 版本。

        参数：
            task: 当前任务。
        返回值：
            输入边界和字节版本是否均未变化。
        """
        try:
            return input_versions(self.store.workspace, task["resume"], task["jd"]) == task["inputs"]
        except (OSError, ValueError):
            return False

    def _source_hash(self, source):
        """在宿主授权范围内流式核验单个资料原文件。

        参数：
            source: 证据声明的绝对来源字符串。
        返回值：
            至多 16 MiB 普通资料文件的 SHA-256。
        异常：
            ValueError: 来源越界、链接、格式或大小不合法。
            OSError: 来源读取失败。
        """
        root, path = self.knowledge_root, Path(source)
        check_path(root)
        if not path.is_absolute() or path.suffix.lower() not in {".md", ".txt", ".pdf"}:
            raise ValueError("资料来源路径或格式不合法")
        if root.is_file():
            allowed = path == root
        else:
            allowed = root.is_dir() and path.is_relative_to(root)
        if not allowed:
            raise ValueError("资料来源超出显式授权范围")
        check_path(path)
        metadata = path.stat()
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > MAX_EVIDENCE_BYTES:
            raise ValueError("资料必须是至多 16 MiB 的普通文件")
        result, count = hashlib.sha256(), 0
        with path.open("rb") as stream:
            while chunk := stream.read(min(65536, MAX_EVIDENCE_BYTES + 1 - count)):
                count += len(chunk)
                if count > MAX_EVIDENCE_BYTES:
                    raise ValueError("资料超过 16 MiB")
                result.update(chunk)
        check_path(path)
        return result.hexdigest()

    def _evidence_valid(self, task):
        """复核完成草稿及全部授权资料字节版本。

        参数：
            task: 当前任务。
        返回值：
            草稿和资料证据是否有效。
        """
        try:
            return (task["draft_hash"] == digest(task["draft"])
                    and all(self._source_hash(item["source"]) == item["version"]
                            for item in task["evidence"]))
        except (OSError, ValueError):
            return False

    def _stale(self, task):
        """将输入、资料、草稿或输出变化保存为不可重试的 stale。

        参数：
            task: 当前任务。
        返回值：
            已保存的过期任务。
        异常：
            ValueError、OSError: 检查点保存失败。
        """
        self._save(task, "stale", "version_changed")
        return task

    def _generate(self, task):
        """运行只读生成并提交完整不可变草稿，明确错误记为 failed。

        参数：
            task: 当前任务。
        返回值：
            草稿是否已准备好且版本有效。
        异常：
            KeyboardInterrupt: 中断保留 generating，显式恢复可重跑。
            ValueError、OSError: 检查点提交失败原样上抛，不混入生成失败。
        """
        self._save(task, "generating")
        try:
            result = self.generate(copy.deepcopy(task))
            if (not isinstance(result, dict)
                    or set(result) not in ({"report", "evidence"}, {"report", "evidence", "audit"})):
                raise ValueError("生成结果必须包含完整 report/evidence")
            report = result["report"]
            if not isinstance(report, str) or not report.strip() or len(report) > MAX_TEXT_CHARS:
                raise ValueError("生成草稿为空或超限")
            validate_evidence(result["evidence"])
            audit = copy.deepcopy(result.get("audit", {"references": [], "notes": []}))
            validate_audit(audit)
            generated = {**task, "draft": report, "draft_hash": digest(report),
                         "evidence": copy.deepcopy(result["evidence"]), "audit": audit}
        except (ValueError, OSError, TypeError):
            self._save(task, "failed", "generation_failed")
            return False
        if not self._inputs_valid(task):
            self._stale(task)
            return False
        if not self._evidence_valid(generated):
            self._stale(task)
            return False
        task.update(draft=generated["draft"], draft_hash=generated["draft_hash"],
                    evidence=generated["evidence"], audit=generated["audit"])
        self._save(task, "draft")
        return True

    def _write(self, task, target):
        """先提交 writing，再仅以排他新建模式写报告并 fsync 核验。

        参数：
            task: 审批与版本复核通过的任务。
            target: 宿主固定报告路径。
        返回值：
            completed 或 unknown 任务。
        异常：
            KeyboardInterrupt: 中断保留 writing，恢复时必须转 unknown。
            ValueError、OSError: 检查点持久化失败直接上抛；不回滚报告。
        """
        self._save(task, "writing")
        try:
            check_path(target)
            target.parent.mkdir(parents=True, exist_ok=True)
            check_path(target)
            with target.open("x", encoding="utf-8", newline="") as stream:
                stream.write(task["draft"])
                stream.flush()
                os.fsync(stream.fileno())
            if file_hash(target) != task["draft_hash"]:
                raise ValueError("报告落盘摘要不一致")
        except (OSError, ValueError):
            self._save(task, "unknown", "write_unverified")
            return task
        task["output_hash"] = task["draft_hash"]
        self._save(task, "completed")
        return task

    def run(self, task_id):
        """显式开始或恢复任务，不恢复聊天、继承审批或重放未知写入。

        参数：
            task_id: 用户显式 start/resume 的任务 ID；failed/denied 仅此入口重试。
        返回值：
            完成、失败、拒绝、过期或未知状态的任务字典。
        异常：
            ValueError: 检查点结构或受控路径非法。
            OSError: 检查点保存失败，立即停止且不回滚。
            RuntimeError: 同任务或工作区已被其他执行者锁定。
            KeyboardInterrupt、EOFError: 中断保留最后原子检查点。
        """
        with self.store.lock(task_id), self.store.workspace_lock():
            task = self.store.load(task_id)
            if task["status"] == "writing":
                self._save(task, "unknown", "interrupted_write")
            if task["status"] in {"unknown", "stale"}:
                return task
            if not self._inputs_valid(task):
                return self._stale(task)
            if task["draft"] is not None and not self._evidence_valid(task):
                return self._stale(task)
            target = self.store.workspace / "reports" / f"{task_id}.md"
            if task["status"] == "completed":
                try:
                    valid = file_hash(target) == task["output_hash"]
                except (OSError, ValueError):
                    valid = False
                return task if valid else self._stale(task)
            if task["draft"] is None:
                if not self._generate(task):
                    return task
            elif task["status"] in {"failed", "denied"}:
                self._save(task, "draft")
            print(task["draft"])
            answer = self.confirm("保存这些面试题？[y/N] ")
            if not isinstance(answer, str) or answer.strip().lower() not in {"y", "yes", "是"}:
                self._save(task, "denied", "permission_denied")
                return task
            if not self._inputs_valid(task) or not self._evidence_valid(task):
                return self._stale(task)
            try:
                check_path(target)
                exists = target.exists()
            except (OSError, ValueError):
                self._save(task, "failed", "output_unavailable")
                return task
            if exists:
                self._save(task, "failed", "output_exists")
                return task
            return self._write(task, target)
