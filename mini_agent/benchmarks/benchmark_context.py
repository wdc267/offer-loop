"""使用固定合成数据测量上下文处理，不调用模型、网络或用户存储。"""

import argparse
import copy
import io
import json
import statistics
import sys
import time
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

# 直接执行脚本时，只把仓库内已知的实现目录加入导入路径。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mini_agent.agent import run_turn
from mini_agent.context import ContextManager, request_chars
from mini_agent.knowledge import KnowledgeStore, _chunks
from mini_agent.memory import MEMORY_MARKER


class SyntheticArchive:
    """在内存中保留独立原文，模拟归档而不测磁盘性能。"""

    def __init__(self):
        """初始化每个样本独立使用的输出与快照。"""
        self.outputs, self.snapshots = {}, []

    def save_output(self, content, source):
        """保存完整合成正文。

        参数：
            content: 工具返回的正文。
            source: 原始来源说明。
        返回值：
            当前归档中的唯一 ID。
        """
        key = f"output-{len(self.outputs)}"
        self.outputs[key] = {"content": content, "source": source}
        return key

    def description(self, result_id):
        """返回归档元数据。

        参数：
            result_id: 已保存的输出 ID。
        返回值：
            与实际归档接口一致的来源、长度和 ID。
        """
        value = self.outputs[result_id]
        return {"result_id": result_id, "source": value["source"], "total_chars": len(value["content"])}

    def save_snapshot(self, messages):
        """保存与工作历史隔离的完整快照。

        参数：
            messages: 压缩前的历史。
        返回值：
            当前样本中的唯一快照 ID。
        """
        self.snapshots.append(copy.deepcopy(messages))
        return f"snapshot-{len(self.snapshots)}"


def memories():
    """构造两百条完整但无法装入剩余预算的记忆候选。

    返回值：
        合法、来源完整且 ID 唯一的合成记忆列表。
    """
    timestamp = "2026-01-01T00:00:00+00:00"
    content = "Python 项目经验：" + '中文\\"\n😀' * 60
    return [{"id": str(index), "kind": "fact", "content": content,
             "confirmation": "confirmed", "created_at": timestamp, "confirmed_at": timestamp,
             "source": {"origin": "user_input", "session_id": "synthetic", "excerpt": content}}
            for index in range(200)]


def run_case(name):
    """执行一个包含构造和结果核对的固定样本。

    参数：
        name: short_turn、memory_pressure、fallback 或 tool_pressure。
    异常：
        AssertionError: 输出、归档或精确预算不符合预期。
        ValueError: 场景名称不在支持范围。
    """
    if name == "short_turn":
        history = [{"role": "system", "content": "合成规则"}]
        assert run_turn("合成任务", history, synthetic_model, {}, {}) == "完成"
        assert len(history) == 3
        return
    active = {"role": "user", "content": "当前任务"}
    schemas = [{"type": "function", "function": {"name": "synthetic", "description": "合成工具" * 30}}]
    history = [{"role": "system", "content": "合成规则"},
               *[{"role": "user" if i % 2 == 0 else "assistant", "content": '旧\\"\n😀' * 100}
                 for i in range(200)], active]
    archive = SyntheticArchive()
    if name == "memory_pressure":
        base = request_chars(history, schemas)
        context = ContextManager(schemas=schemas, limit=base + 1)
        view = context.request_messages(history, memories=memories())
        assert view == history and all(MEMORY_MARKER not in m["content"] for m in view)
    elif name == "fallback":
        context = ContextManager(store=archive, schemas=schemas, limit=2000)
        context.prepare(history, active)
        assert history[-1] is active and len(archive.snapshots) == 1
        assert request_chars(history, schemas) <= context.limit
    elif name == "tool_pressure":
        history = [history[0], active]
        context = ContextManager(store=archive, schemas=schemas, limit=40000)
        for i in range(80):
            message = {"role": "tool", "tool_call_id": f"call-{i}", "content": '正文\\"\n😀' * 900}
            history.append(message)
            context.register_result(message, "read_resume", {"path": "synthetic.md"}, "ok")
        context.mark_seen(history)
        context._cheap(history)
        assert request_chars(history, schemas) <= context.limit
        assert len(archive.outputs) == 80
    else:
        raise ValueError("未知基准场景")


def synthetic_model(messages):
    """返回固定离线响应，不模拟真实模型延迟。

    参数：
        messages: Agent 构造的独立请求。
    返回值：
        不请求工具的完成消息。
    """
    return {"role": "assistant", "content": "完成"}


def run_scaled(name, count):
    """测量固定规模的长历史、长段落分块或重复检索。

    参数：
        name: trim、chunks 或 search。
        count: 旧轮次数、段落字符数或索引片段数。
    异常：
        AssertionError: 核心输出与预期不一致。
        ValueError: 未知场景。
    """
    if name == "chunks":
        text = "a" * count
        parts = list(_chunks(text))
        assert len(parts) == count // 2000 and "".join(parts) == text
    elif name == "trim":
        active = {"role": "user", "content": "当前任务"}
        history = [{"role": "user", "content": str(i)} for i in range(count)] + [active]
        context = ContextManager(store=SyntheticArchive(), limit=request_chars([active], []))
        context.prepare(history, active)
        assert history == [active] and history[0] is active
    elif name == "search":
        store = KnowledgeStore("synthetic.md")
        data = "\n".join(f"# python {i}" for i in range(count)).encode()
        with patch.object(store, "_sources", return_value=[store.root]), \
                patch("mini_agent.knowledge._read_bytes", return_value=data):
            for _ in range(20):
                results = store.search("python")
                assert [r["content"] for r in results] == [f"# python {i}" for i in range(5)]
    else:
        raise ValueError("未知基准场景")


def main():
    """运行预热与重复采样，在标准输出报告 JSON 耗时分布。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=7)
    parser.add_argument("--scaled", action="store_true", help="额外测量三档规模的裁剪、分块与检索")
    args = parser.parse_args()
    if args.samples < 1:
        parser.error("--samples 必须为正数")
    results = {}
    cases = [(name, run_case, (name,)) for name in ("short_turn", "memory_pressure", "fallback", "tool_pressure")]
    if args.scaled:
        for case, unit in (("trim", 100), ("chunks", 80000), ("search", 100)):
            for count in (unit, unit * 10, unit * 100):
                cases.append((f"{case}_{count}", run_scaled, (case, count)))
    for name, run, inputs in cases:
        with redirect_stderr(io.StringIO()):
            run(*inputs)
            durations = []
            for _ in range(args.samples):
                start = time.perf_counter()
                run(*inputs)
                durations.append((time.perf_counter() - start) * 1000)
        results[name] = {"median_ms": round(statistics.median(durations), 4),
                         "min_ms": round(min(durations), 4), "max_ms": round(max(durations), 4)}
    print(json.dumps({"python": sys.version.split()[0], "samples": args.samples,
                      "scope": "synthetic local processing, not live end-to-end", "results": results},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
