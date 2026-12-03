"""固定双步骤执行与保守恢复，不恢复聊天或自动重放未知写入。"""

import json
import os
import sys

from .harness import execute_tool
from .tasks import (MAX_TEXT_CHARS, digest, fingerprint, snapshot,
                    task_status)


class InputChanged(ValueError):
    """审批期间输入变化，阻止实际工具执行。"""


class TaskRunner:
    """使用现有 Harness 执行宿主固定步骤并保存证据。"""

    def __init__(self, store, tools, hooks):
        """绑定任务存储、实际工具和生命周期检查。

        参数：
            store: TaskStore 实例。
            tools: 已装配的本地工具映射。
            hooks: 原有 Harness hooks，含审批。
        """
        self.store, self.tools, self.hooks = store, tools, hooks

    def _save(self, task):
        """由步骤导出任务状态并保存，不记录正文。

        参数：
            task: 当前任务。
        异常：
            OSError: 检查点保存失败。
            ValueError: 检查点无效。
        """
        task["status"] = task_status(task["steps"])
        self.store.save(task)
        print(f"[Task] {task['id']} {task['status']}", file=sys.stderr)

    def _stale(self, task, step):
        """将输入或证据失效标为过期并停止任务。

        参数：
            task: 当前任务。
            step: 受影响步骤。
        返回值：
            保存后的任务。
        """
        step["status"], step["error"] = "stale", "input_changed"
        self._save(task)
        return task

    def run(self, task_id):
        """显式执行或恢复一个固定任务，只跳过证据有效的完成步骤。

        参数：
            task_id: 待执行任务 ID。
        返回值：
            完成、拒绝、失败、过期或未知状态的检查点。
        异常：
            OSError: 存储失败；可能已有工具副作用，不回滚。
            ValueError: 检查点或文件边界非法。
            RuntimeError: 同任务被其他执行者占用。
            KeyboardInterrupt: 中断保留最后原子检查点。
        """
        with self.store.lock(task_id), self.store.workspace_lock():
            task = self.store.load(task_id)
            for step in task["steps"]:
                if step["status"] == "running" and step["tool"] == "update_resume":
                    step["status"], step["error"] = "unknown", "interrupted_write"
                    self._save(task)
            if any(step["status"] in {"unknown", "stale"} for step in task["steps"]):
                return task
            expected = task["inputs"]
            for step in task["steps"]:
                if step["status"] == "completed":
                    expected = step["evidence"]["after"]
            try:
                current = snapshot(self.store.workspace, task["path"], task["template"])
            except (OSError, ValueError):
                current = None
            if current != expected:
                return self._stale(task, task["steps"][0])
            for index, step in enumerate(task["steps"]):
                if step["status"] == "completed":
                    continue
                if any(item["status"] != "completed" for item in task["steps"][:index]):
                    return task
                before = current
                # 只读中断、明确失败与拒绝可显式重试，但不会继承旧审批。
                step.update(status="pending", fingerprint=None, evidence=None, result="", error="")

                def before_execute():
                    """审批通过后复核输入，并在实际工具调用前提交 running。

                    异常：
                        InputChanged: 审批期间输入变化。
                        OSError: 检查点失败，不能继续执行。
                    """
                    try:
                        checked = snapshot(self.store.workspace, task["path"], task["template"])
                    except (OSError, ValueError):
                        checked = None
                    if checked != before:
                        self._stale(task, step)
                        raise InputChanged("审批后输入变化")
                    step.update(status="running", fingerprint=fingerprint(task, index, before),
                                evidence={"before": before, "after": None, "result_hash": None})
                    self._save(task)

                call = {"id": f"{task_id}-{step['id']}", "function": {
                    "name": step["tool"], "arguments": json.dumps(step["args"], ensure_ascii=False)}}
                def fixed_args(name, args):
                    """固定模板拒绝前置 Hook 改写实际工具参数。

                    参数：
                        name: 通过前置检查的工具名。
                        args: 实际共享参数。
                    返回值：
                        参数偏离固定模板时的拒绝原因，否则 None。
                    """
                    if name != step["tool"] or args != step["args"]:
                        return "操作未执行：固定任务参数被改写。"
                    return None

                hooks = {**self.hooks, "PreToolUse": [*self.hooks.get("PreToolUse", []), fixed_args]}
                try:
                    outcome = execute_tool(call, self.tools, hooks, before_execute=before_execute)
                except InputChanged:
                    return task
                if outcome["status"] != "ok":
                    step["status"] = ("denied" if outcome["status"] == "denied" else
                                      "unknown" if step["tool"] == "update_resume"
                                      and step["evidence"] is not None else "failed")
                    step["error"] = "permission_denied" if step["status"] == "denied" else "tool_error"
                    self._save(task)
                    return task
                result = outcome["message"]["content"]
                try:
                    current = snapshot(self.store.workspace, task["path"], task["template"])
                    valid = isinstance(result, str) and len(result) <= MAX_TEXT_CHARS
                    if step["tool"] == "update_resume":
                        target = task["path"]
                        if target.lower().endswith(".pdf"):
                            target = next(path for path in current if path != task["path"])
                        # 现有文本工具按平台换行写入；证据哈希针对实际字节。
                        expected_hash = digest(task["content"].replace("\n", os.linesep))
                        valid = (valid and current[target] == expected_hash
                                 and all(current[path] == value for path, value in before.items() if path != target))
                    else:
                        valid = valid and current == before
                except (OSError, ValueError):
                    valid = False
                if not valid:
                    step["status"] = "unknown" if step["tool"] == "update_resume" else "failed"
                    step["error"] = "result_verification_failed"
                    self._save(task)
                    return task
                step.update(status="completed", result=result, error="")
                step["evidence"].update(after=current, result_hash=digest(result))
                self._save(task)
            return task


def describe(task, *, details=False, store=None):
    """展示任务状态，未知写入只显示核查信息而不提供强制完成。

    参数：
        task: 已校验检查点。
        details: 是否展示步骤结果与文件证据。
        store: 可选任务库，供未知或过期状态核查当前文件哈希。
    返回值：
        面向终端的状态文本，不用于事件日志。
    """
    lines = [f"{task['id']} {task['template']}：{task['status']}"]
    for step in task["steps"]:
        lines.append(f"  {step['id']} {step['tool']} [{step['status']}] owner={step['owner']} blocked_by={step['blocked_by']}")
        if details and step["result"]:
            lines.append(step["result"])
    if task["status"] in {"unknown", "stale"}:
        lines.append("停止：请人工核查文件与预期；不会自动重放或回滚。核查后另建任务，不支持强制标记完成。")
        lines.append(f"源文件：{task['path']}")
        if details:
            lines.append(f"预期修改正文：{task['content']}" if task["template"] == "update" else "只读任务")
            lines.append(f"执行证据：{json.dumps(task['steps'], ensure_ascii=False)}")
            if store is not None:
                try:
                    current = snapshot(store.workspace, task["path"], task["template"])
                    lines.append(f"当前文件状态：{json.dumps(current, ensure_ascii=False)}")
                except (ValueError, OSError):
                    lines.append("当前文件状态：不可读取或路径已变化，请人工核查。")
    return "\n".join(lines)


def handle_task_command(query, store, tools, hooks):
    """分发显式本地任务命令，错误不含正文且不覆盖坏检查点。

    参数：
        query: 用户原始命令，start 路径不含空白，正文为剩余文本。
        store: 当前项目 TaskStore。
        tools: 已绑定本地工具。
        hooks: Harness 权限和审批。
    返回值：
        终端状态、结果或明确失败提示。
    """
    parts = query.split(maxsplit=2)
    try:
        if len(parts) == 2 and parts[1] == "list":
            lines = []
            for task_id in store.list_ids():
                try:
                    lines.append(describe(store.load(task_id)))
                except (ValueError, OSError):
                    lines.append(f"{task_id}：检查点不可用，原文件未修改。")
            return "\n".join(lines) or "没有本地任务。"
        if len(parts) == 3 and parts[1] in {"show", "resume"}:
            task = (store.load(parts[2]) if parts[1] == "show" else
                    TaskRunner(store, tools, hooks).run(parts[2]))
            return describe(task, details=True, store=store)
        if len(parts) == 3 and parts[1] == "start":
            args = parts[2].split(maxsplit=2)
            if (len(args) == 2 and args[0] == "inspect" or
                    len(args) == 3 and args[0] == "update"):
                task = store.create(args[0], args[1], args[2] if len(args) == 3 else None)
                # 先公布 ID，便于此后的 Ctrl+C 或存储故障后显式恢复。
                print(f"[Task] 已创建 {task['id']}", flush=True)
                return describe(TaskRunner(store, tools, hooks).run(task["id"]), details=True, store=store)
    except (ValueError, OSError, RuntimeError) as exc:
        kind = type(exc).__name__
        return f"任务未继续（{kind}）：检查命令、输入、检查点和执行锁；原损坏文件未覆盖。已发生操作不回滚，恢复前先核查。"
    return ("用法：/task list | show <task_id> | resume <task_id> | "
            "start inspect <path> | start update <path> <完整正文>；path 不含空白。")
