"""固定双步骤任务的严格检查点与进程级独占锁。"""

import hashlib
import json
import os
import re
import stat
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from .json_utils import unique_object
from .tools import resume_path

MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_TEXT_CHARS = 200_000
MAX_INPUT_BYTES = 1024 * 1024
TASK_ID = re.compile(r"task_[0-9a-f]{32}\Z")
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
STATUSES = {"pending", "running", "completed", "failed", "denied", "unknown", "stale"}
TASK_FIELDS = {"version", "id", "template", "template_version", "workspace", "path", "content",
               "inputs", "status", "steps"}
STEP_FIELDS = {"id", "tool", "args", "blocked_by", "owner", "status", "fingerprint",
               "evidence", "result", "error"}


def serialized(value):
    """生成稳定 JSON 表示。

    参数：
        value: JSON 数据。
    返回值：
        保留中文并按键排序的 JSON 字符串。
    """
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value):
    """计算文本的 SHA-256。

    参数：
        value: 待计算文本。
    返回值：
        十六进制摘要。
    """
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def check_path(path):
    """拒绝路径及其祖先的链接、联接和解析重定向。

    参数：
        path: 宿主选定的绝对路径。
    异常：
        ValueError: 路径包含链接或重定向。
        OSError: 路径检查失败。
    """
    for candidate in (path, *path.parents):
        if candidate.is_symlink() or candidate.is_junction() or candidate.resolve() != candidate:
            raise ValueError("任务路径不能包含链接、联接或重定向")


def file_hash(path):
    """有界读取普通文件并计算字节哈希，缺失返回 None。

    参数：
        path: 已选择的受控路径。
    返回值：
        SHA-256，或文件不存在时的 None。
    异常：
        ValueError: 路径非法、不是普通文件或大小超限。
        OSError: 文件读取失败。
    """
    check_path(path)
    try:
        metadata = path.stat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > MAX_INPUT_BYTES:
        raise ValueError("任务输入必须是至多 1 MiB 的普通文件")
    with path.open("rb") as stream:
        data = stream.read(MAX_INPUT_BYTES + 1)
    check_path(path)
    if len(data) > MAX_INPUT_BYTES:
        raise ValueError("任务输入超过大小上限")
    return hashlib.sha256(data).hexdigest()


def snapshot(workspace, path, template):
    """读取固定任务涉及的源文件和可能的派生文件状态。

    参数：
        workspace: 独立工作区绝对路径。
        path: 规范化相对路径。
        template: inspect 或 update。
    返回值：
        相对路径到哈希或缺失标记的映射。
    异常：
        ValueError: 路径、格式或文件上限不合法。
        OSError: 读取失败。
    """
    check_path(workspace / path)
    source = resume_path(workspace, path)
    paths = [source]
    if template == "update" and source.suffix.lower() == ".pdf":
        paths.append(source.with_name(f"{source.stem}_new.md"))
    return {item.relative_to(workspace).as_posix(): file_hash(item) for item in paths}


def step_specs(template, path, content):
    """构造固定步骤，禁止检查点改变工具分工或依赖。

    参数：
        template: 固定模板名。
        path: 简历相对路径。
        content: update 正文或 None。
    返回值：
        两个步骤的工具名和参数元组列表。
    """
    if template == "inspect":
        return [("read_resume", {"path": path}), ("analyze_resume", {"path": path})]
    return [("analyze_resume", {"path": path}), ("update_resume", {"path": path, "content": content})]


def fingerprint(task, index, before):
    """计算包含参数、输入和上游结果的步骤输入指纹。

    参数：
        task: 已校验的任务。
        index: 步骤索引。
        before: 执行前文件状态。
    返回值：
        稳定 SHA-256。
    """
    step = task["steps"][index]
    upstream = [digest(item["result"]) for item in task["steps"][:index]]
    return digest(serialized([task["template"], task["template_version"], step["tool"],
                              step["args"], before, upstream]))


def task_status(steps):
    """从步骤导出任务状态，未知副作用优先于输入过期。

    参数：
        steps: 有序步骤列表。
    返回值：
        任务状态。
    """
    for status in ("unknown", "stale", "running", "denied", "failed"):
        if any(step["status"] == status for step in steps):
            return status
    return "completed" if all(step["status"] == "completed" for step in steps) else "pending"


def valid_hash(value):
    """判断字段是否为 SHA-256 十六进制摘要。

    参数：
        value: 待校验字段。
    返回值：
        是否为合法摘要。
    """
    return isinstance(value, str) and DIGEST.fullmatch(value) is not None


def validate(task, workspace):
    """严格校验检查点结构、固定模板、状态组合和结果证据。

    参数：
        task: 从 JSON 读取或拟保存的任务。
        workspace: 绑定工作区。
    异常：
        ValueError: 任一字段、依赖、哈希或状态不合法。
    """
    if not isinstance(task, dict) or set(task) != TASK_FIELDS:
        raise ValueError("任务结构不合法")
    if (type(task["version"]) is not int or task["version"] != 1
            or type(task["template_version"]) is not int or task["template_version"] != 1
            or task["template"] not in ("inspect", "update")
            or task["workspace"] != str(workspace)):
        raise ValueError("检查点版本、模板或工作区不合法")
    if not isinstance(task["id"], str) or not TASK_ID.fullmatch(task["id"]):
        raise ValueError("任务 ID 不合法")
    path, content = task["path"], task["content"]
    if (not isinstance(path, str) or not path or len(path) > 1000 or "\\" in path
            or Path(path).is_absolute() or Path(path).as_posix() != path
            or any(part in ("..", ".") or ":" in part or Path(part).is_reserved() for part in Path(path).parts)
            or Path(path).suffix.lower() not in {".md", ".txt", ".pdf"}):
        raise ValueError("任务简历路径不合法")
    if task["template"] == "update":
        if not isinstance(content, str) or not content.strip() or len(content) > MAX_TEXT_CHARS:
            raise ValueError("任务正文为空或超限")
    elif content is not None:
        raise ValueError("只读模板不能有写入正文")
    expected_paths = {path}
    if task["template"] == "update" and Path(path).suffix.lower() == ".pdf":
        expected_paths.add(Path(path).with_name(f"{Path(path).stem}_new.md").as_posix())

    def states(value):
        """校验文件状态映射。

        参数：
            value: 待校验状态。
        返回值：
            是否为完整的有界哈希映射。
        """
        return (isinstance(value, dict) and set(value) == expected_paths
                and value[path] is not None and all(item is None or valid_hash(item) for item in value.values()))

    if not states(task["inputs"]):
        raise ValueError("任务输入证据不合法")
    steps = task["steps"]
    if not isinstance(steps, list) or len(steps) != 2:
        raise ValueError("任务必须包含两个固定步骤")
    expected = task["inputs"]
    for index, (step, (tool, args)) in enumerate(zip(steps, step_specs(task["template"], path, content))):
        if not isinstance(step, dict) or set(step) != STEP_FIELDS:
            raise ValueError("步骤结构不合法")
        if (step["id"] != f"s{index + 1}" or step["tool"] != tool or step["args"] != args
                or step["blocked_by"] != ([] if index == 0 else ["s1"]) or step["owner"] != "host"
                or not isinstance(step["status"], str) or step["status"] not in STATUSES
                or not isinstance(step["result"], str) or len(step["result"]) > MAX_TEXT_CHARS
                or not isinstance(step["error"], str) or len(step["error"]) > 80):
            raise ValueError("步骤分工、依赖或状态不合法")
        evidence = step["evidence"]
        if evidence is not None:
            if (not isinstance(evidence, dict) or set(evidence) != {"before", "after", "result_hash"}
                    or not states(evidence["before"]) or evidence["before"] != expected
                    or step["fingerprint"] != fingerprint(task, index, evidence["before"])):
                raise ValueError("步骤输入证据不合法")
            after = evidence["after"]
            if after is not None:
                if (not states(after) or evidence["result_hash"] != digest(step["result"])
                        or tool != "update_resume" and after != evidence["before"]):
                    raise ValueError("步骤结果证据不合法")
                if tool == "update_resume":
                    target = path if Path(path).suffix.lower() != ".pdf" else next(p for p in after if p != path)
                    if after[target] != digest(content.replace("\n", os.linesep)):
                        raise ValueError("写入证据与预期正文不一致")
                    if target != path and after[path] != evidence["before"][path]:
                        raise ValueError("PDF 原件不应被修改")
                expected = after
            elif evidence["result_hash"] is not None or step["result"]:
                raise ValueError("未完成步骤不能包含成功结果")
        elif step["fingerprint"] is not None or step["result"]:
            raise ValueError("无证据步骤不能包含输入指纹或结果")
        if step["status"] == "completed" and (evidence is None or evidence["after"] is None):
            raise ValueError("完成步骤缺少证据")
        if step["status"] == "running" and (evidence is None or evidence["after"] is not None):
            raise ValueError("执行中步骤证据不合法")
        if step["status"] == "pending" and (evidence is not None or step["error"]):
            raise ValueError("待执行步骤不应有执行记录")
        if step["status"] == "unknown" and (tool != "update_resume" or evidence is None):
            raise ValueError("未知写入必须包含执行开始证据")
        if tool == "update_resume" and step["status"] in {"failed", "denied"} and evidence is not None:
            raise ValueError("已开始写入不能标为可重试失败或拒绝")
        if evidence is not None and evidence["after"] is not None and step["status"] not in {"completed", "stale"}:
            raise ValueError("成功结果只能属于完成或过期步骤")
        if index and step["status"] != "pending" and steps[0]["status"] not in {"completed", "stale"}:
            raise ValueError("前置步骤未完成")
    if task["status"] != task_status(steps):
        raise ValueError("任务与步骤状态不一致")


class TaskStore:
    """保存固定任务检查点，不恢复会话或开放任意文件访问。"""

    _directory = "tasks"
    _validate = staticmethod(validate)
    _file_error = "检查点不是普通文件或超过 2 MiB"
    _size_error = "检查点超过 2 MiB"
    _content_error = "检查点版本、JSON 或内容不合法；原文件未修改"
    _id_error = "检查点 ID 与文件名不一致"

    def __init__(self, workspace):
        """绑定工作区和宿主固定任务目录。

        参数：
            workspace: 项目简历工作区。
        """
        self.workspace = Path(workspace).absolute()
        self.root = self.workspace.parent / ".mini_agent" / self._directory

    def _path(self, task_id):
        """验证 ID 和路径后返回检查点位置。

        参数：
            task_id: 宿主生成的任务 ID。
        返回值：
            固定目录内的 JSON 路径。
        异常：
            ValueError: ID 或路径不合法。
        """
        if not isinstance(task_id, str) or not TASK_ID.fullmatch(task_id):
            raise ValueError("任务 ID 不合法")
        path = self.root / f"{task_id}.json"
        check_path(path)
        return path

    def create(self, template, path, content=None):
        """从当前输入创建固定模板检查点，不执行工具。

        参数：
            template: inspect 或 update。
            path: 简历相对路径。
            content: update 完整正文。
        返回值：
            已保存的新任务。
        异常：
            ValueError: 模板、正文或路径非法。
            OSError: 输入读取或检查点写入失败。
        """
        if template not in ("inspect", "update"):
            raise ValueError("仅支持 inspect/update 模板")
        check_path(self.workspace)
        if not isinstance(path, str) or len(path) > 1000:
            raise ValueError("简历路径不合法")
        source = resume_path(self.workspace, path)
        check_path(self.workspace / path)
        path = source.relative_to(self.workspace).as_posix()
        task = {"version": 1, "id": f"task_{uuid4().hex}", "template": template,
                "template_version": 1, "workspace": str(self.workspace), "path": path,
                "content": content, "inputs": snapshot(self.workspace, path, template),
                "status": "pending", "steps": []}
        for index, (tool, args) in enumerate(step_specs(template, path, content)):
            task["steps"].append({"id": f"s{index + 1}", "tool": tool, "args": args,
                                  "blocked_by": [] if index == 0 else ["s1"], "owner": "host",
                                  "status": "pending", "fingerprint": None, "evidence": None,
                                  "result": "", "error": ""})
        with self.lock(task["id"]):
            self.save(task)
        return task

    def load(self, task_id):
        """有界读取并严格校验任务，不将损坏当成缺失。

        参数：
            task_id: 合法任务 ID。
        返回值：
            已校验任务。
        异常：
            ValueError: 文件、版本、JSON 或结构不合法。
            OSError: 文件读取失败。
        """
        path = self._path(task_id)
        metadata = path.stat()
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > MAX_FILE_BYTES:
            raise ValueError(self._file_error)
        with path.open("rb") as stream:
            raw = stream.read(MAX_FILE_BYTES + 1)
        check_path(path)
        if len(raw) > MAX_FILE_BYTES:
            raise ValueError(self._size_error)
        try:
            task = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object)
            self._validate(task, self.workspace)
        except (ValueError, TypeError, KeyError, RecursionError):
            raise ValueError(self._content_error) from None
        if task["id"] != task_id:
            raise ValueError(self._id_error)
        return task

    def save(self, task):
        """原子保存合法检查点，拒绝覆盖损坏记录或改变任务输入。

        参数：
            task: 拟提交完整任务；调用者执行期间持有 lock。
        返回值：
            无。
        异常：
            ValueError: 旧文件损坏、任务非法、不可变字段变化或大小超限。
            OSError: 存储失败，原检查点保持原样。
        """
        validate(task, self.workspace)
        path = self._path(task["id"])
        if path.exists():
            previous = self.load(task["id"])
            if any(task[key] != previous[key] for key in TASK_FIELDS - {"steps", "status"}):
                raise ValueError("不能改变任务定义或输入证据")
            transitions = {
                "pending": {"pending", "running", "denied", "failed", "stale"},
                "running": {"running", "completed", "failed", "denied", "unknown", "stale"},
                "failed": {"failed", "running", "denied", "stale"},
                "denied": {"denied", "running", "failed", "stale"},
                "completed": {"completed", "stale"},
                "unknown": {"unknown"}, "stale": {"stale"},
            }
            for old, new in zip(previous["steps"], task["steps"]):
                if new["status"] not in transitions[old["status"]]:
                    raise ValueError("非法步骤状态转移")
                if old["status"] in {"completed", "unknown", "stale"}:
                    if any(old[key] != new[key] for key in STEP_FIELDS - {"status", "error"}):
                        raise ValueError("不能改写已保存的终态证据")
        self._commit(task, path, MAX_FILE_BYTES, os, uuid4)

    def _commit(self, task, path, limit, os_module, new_id):
        """将已通过业务校验的任务原子提交，失败保留临时文件。

        参数：
            task: 已校验任务，旧文件复核与状态检查由调用方负责。
            path: 已通过路径检查的目标文件。
            limit: 序列化后的字节上限。
            os_module: 调用模块的系统接口，保留故障注入行为。
            new_id: 调用模块的临时文件唯一 ID 工厂。
        返回值：
            无。
        异常：
            ValueError: 大小超限或路径非法。
            OSError: 写入、同步或替换失败，原检查点不变。
        """
        raw = serialized(task).encode("utf-8")
        if len(raw) > limit:
            raise ValueError(self._size_error)
        self.root.mkdir(parents=True, exist_ok=True)
        check_path(path)
        temporary = self.root / f".{task['id']}.{new_id().hex}.tmp"
        check_path(temporary)
        with temporary.open("xb") as stream:
            stream.write(raw)
            stream.flush()
            os_module.fsync(stream.fileno())
        check_path(temporary)
        check_path(path)
        os_module.replace(temporary, path)

    def list_ids(self):
        """有界列出检查点 ID，不解析可能损坏的记录。

        返回值：
            最多 200 个排序 ID。
        异常：
            ValueError: 路径非法或任务超过列表上限。
        """
        check_path(self.root)
        ids = []
        for path in self.root.glob("task_*.json"):
            ids.append(path.stem)
            if len(ids) > 200:
                raise ValueError("任务列表超过 200 条，请人工管理明文检查点")
        return sorted(ids)

    @contextmanager
    def lock(self, task_id):
        """取得跨进程非阻塞独占锁，退出自动释放且不删除锁文件。

        参数：
            task_id: 合法任务 ID。
        返回值：
            持有操作系统锁的上下文管理器。
        异常：
            RuntimeError: 同任务已有执行者。
            ValueError: 存储路径非法。
            OSError: 锁文件创建失败。
        """
        with self._file_lock(self._path(task_id).with_suffix(".lock")):
            yield

    @contextmanager
    def workspace_lock(self):
        """串行化同工作区固定任务，覆盖审批、输入复核、执行与证据提交。

        返回值：
            工作区任务执行锁上下文。
        异常：
            RuntimeError: 工作区已有固定任务执行者。
            ValueError: 锁路径非法。
            OSError: 锁文件存储失败。
        """
        with self._file_lock(self.root / "workspace.lock"):
            yield

    @contextmanager
    def _file_lock(self, path):
        """持有固定路径上的操作系统独占锁。

        参数：
            path: 固定任务目录下的锁文件路径。
        返回值：
            锁上下文，不删除文件。
        异常：
            RuntimeError: 已有持锁者。
            ValueError: 路径非法。
            OSError: 锁文件 I/O 失败。
        """
        check_path(path)
        self.root.mkdir(parents=True, exist_ok=True)
        check_path(path)
        with path.open("a+b") as stream:
            if path.stat().st_size == 0:
                stream.write(b"0")
                stream.flush()
            stream.seek(0)
            try:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise RuntimeError("任务正在执行") from None
            try:
                yield
            finally:
                stream.seek(0)
                if os.name == "nt":
                    msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
