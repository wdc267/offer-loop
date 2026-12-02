"""覆盖记忆降级、可遍历管理及实际请求装箱的回归场景。"""

import copy
import json
import re

import pytest

from mini_agent import __main__ as cli
from mini_agent.agent import run_turn
from mini_agent.context import ContextManager, ContextOverflow, request_chars
from mini_agent.memory import MemoryStore, handle_memory_command, rank_memories, render_memory, select_memories
from test_context import MemoryStore as ArchiveStore
from test_memory import record, write_file


@pytest.mark.parametrize("archive", [False, True])
def test_optional_overflow_retries_without_archive_or_summary(archive):
    """带记忆请求超限后直接无记忆重试，不依赖归档或可用摘要器。"""
    requests, summaries = [], []

    def unavailable(messages):
        """模拟不可用摘要器。

        参数：
            messages: 不应发出的摘要请求。
        异常：
            RuntimeError: 模拟摘要服务故障。
        """
        summaries.append(messages)
        raise RuntimeError("unavailable")

    def model(messages):
        """仅拒绝包含记忆的请求。

        参数：
            messages: 实际请求视图。
        返回值：
            无记忆时的成功响应。
        异常：
            ContextOverflow: 请求包含可选记忆。
        """
        requests.append(messages)
        if len(messages) > 1:
            raise ContextOverflow("limit")
        return {"role": "assistant", "content": "完成"}

    store = ArchiveStore() if archive else None
    context = ContextManager(store=store, schemas=[], summarize=unavailable)
    history = []
    assert run_turn("Python", history, model, {}, {}, context=context, memories=[record()]) == "完成"
    assert len(requests) == 2
    assert requests[-1] == [{"role": "user", "content": "Python"}]
    assert summaries == []
    assert not archive or store.snapshots == []
    assert history == [{"role": "user", "content": "Python"}, {"role": "assistant", "content": "完成"}]


def test_optional_overflow_does_not_gain_a_third_request():
    """移除记忆后再次超限即停止，不追加摘要或第三次模型请求。"""
    requests = []

    def model(messages):
        """始终拒绝请求。

        参数：
            messages: 实际请求视图。
        异常：
            ContextOverflow: 模拟端点持续超限。
        """
        requests.append(messages)
        raise ContextOverflow("limit")

    answer = run_turn("Python", [], model, {}, {}, context=ContextManager(schemas=[]), memories=[record()])
    assert "重试仍" in answer
    assert len(requests) == 2
    assert len(requests[0]) == 2 and len(requests[1]) == 1


def test_uninjected_memory_keeps_existing_compaction_retry():
    """候选未实际注入时，服务端超限仍使用原有强制压缩路径。"""
    requests, summaries = [], []

    def summarize(messages):
        """记录强制摘要调用。

        参数：
            messages: 摘要请求。
        返回值：
            简短摘要。
        """
        summaries.append(messages)
        return "参考"

    def model(messages):
        """首次超限、补救成功。

        参数：
            messages: 执行请求。
        返回值：
            成功响应。
        异常：
            ContextOverflow: 首次请求超限。
        """
        requests.append(messages)
        if len(requests) == 1:
            raise ContextOverflow("limit")
        return {"role": "assistant", "content": "完成"}

    context = ContextManager(store=ArchiveStore(), schemas=[], summarize=summarize)
    assert run_turn("Python", [], model, {}, {}, context=context,
                    memories=[record(content="Python " + "中" * 1993)]) == "完成"
    assert len(requests) == 2 and len(summaries) == 1
    assert not any("[Memory" in m.get("content", "") for req in requests for m in req)


@pytest.mark.parametrize("field", ["content", "id", "session_id"])
@pytest.mark.parametrize("surrogate", ["\ud800", "\udfff"])
def test_escaped_surrogates_are_rejected_before_recall(tmp_path, field, surrogate):
    """JSON 转义的孤立代理字符在加载和生成时即拒绝，坏库不会被覆盖。"""
    value = record()
    if field == "session_id":
        value["source"][field] += surrogate
    else:
        value[field] += surrogate
        if field == "content":
            value["source"]["excerpt"] = value[field]
    path = tmp_path / "memory.json"
    original = json.dumps({"version": 1, "records": [value]}, ensure_ascii=True).encode("utf-8")
    path.write_bytes(original)
    store = MemoryStore(path)
    with pytest.raises(ValueError):
        store.load()
    with pytest.raises(ValueError):
        store.add(record("new"))
    if field == "id":
        store.new_id = lambda: value["id"]
    with pytest.raises(ValueError):
        store.new_record("fact", value["content"], value["source"]["session_id"])
    assert path.read_bytes() == original


def test_surrogate_memory_warns_and_normal_task_continues(tmp_path, capsys):
    """坏记忆在普通任务中安全降级，告警不泄漏正文且不改写文件。"""
    path = tmp_path / ".mini_agent" / "memory.json"
    path.parent.mkdir()
    value = record(content="Python private-secret \ud800")
    original = json.dumps({"version": 1, "records": [value]}, ensure_ascii=True).encode("utf-8")
    path.write_bytes(original)
    requests = []

    def model(messages):
        """检查请求可 UTF-8 编码。

        参数：
            messages: 普通任务请求。
        返回值：
            固定成功响应。
        """
        json.dumps(messages, ensure_ascii=False).encode("utf-8")
        requests.append(messages)
        return {"role": "assistant", "content": "完成"}

    cli.run_session(model, tmp_path / "workspace", "Python")
    output = capsys.readouterr()
    assert "完成" in output.out and "[Memory]" in output.err
    assert "private-secret" not in output.err
    assert len(requests) == 1 and len(requests[0]) == 2
    assert path.read_bytes() == original


@pytest.mark.parametrize("count", [35, 200])
def test_memory_pages_expose_every_id_without_writes(tmp_path, count):
    """相同关键词的记录可通过分页完整遍历，读取不确认且不改库。"""
    path = tmp_path / "memory.json"
    values = [record(f"m{i:03}", content="Python " + "!" * (i + 1)) for i in range(count)]
    write_file(path, values)
    original = path.read_bytes()
    store = MemoryStore(path)
    seen, confirmations = [], []
    pages = (count + 29) // 30
    for page in range(1, pages + 1):
        result = handle_memory_command(f"/memory list {page}", store, session_id="s1",
                                       confirm=lambda _: confirmations.append(1))
        ids = re.findall(r"^(m\d+) \[", result["text"], re.MULTILINE)
        assert 0 < len(ids) <= 30
        assert f"第 {page}/{pages} 页" in result["text"]
        if page < pages:
            assert f"/memory list {page + 1}" in result["text"]
        seen.extend(ids)
        assert result["reset_context"] is False
    assert seen == [item["id"] for item in values]
    assert confirmations == [] and path.read_bytes() == original


@pytest.mark.parametrize("page", ["0", "-1", "1.5", "abc", "1 2", "2"])
def test_invalid_or_out_of_range_page_is_explicit(tmp_path, page):
    """非法或超出范围的页码明确报错，不回落到第一页或触发写入。"""
    store = MemoryStore(tmp_path / "memory.json")
    result = handle_memory_command(f"/memory list {page}", store, session_id="s1", confirm=None)
    assert "页码" in result["text"]
    assert result["reset_context"] is False and not store.path.exists()
    assert "暂无记忆" in handle_memory_command("/memory list", store, session_id="s1", confirm=None)["text"]


def test_repl_preserves_trailing_spaces_and_normalized_exit(tmp_path, monkeypatch):
    """REPL 保存正文尾空格，与单次命令一致；空白输入和带空格退出仍正常。"""
    content = "Python Markdown  "
    inputs = iter(["   ", "/memory add summary " + content, "yes", " /exit  "])
    monkeypatch.setattr("builtins.input", lambda _: next(inputs))
    cli.run_session(cli.demo_model, tmp_path / "workspace")
    saved = MemoryStore(tmp_path / ".mini_agent" / "memory.json").load()[0]
    assert saved["content"] == saved["source"]["excerpt"] == content


def test_session_selects_sixth_candidate_using_actual_budget(tmp_path):
    """前五条放不下时继续检查候选，第六条能放下便注入且仍保留来源。"""
    path = tmp_path / ".mini_agent" / "memory.json"
    path.parent.mkdir()
    values = [record(f"large{i}", content="Python Java " + "x" * 110 + "!" * i) for i in range(5)]
    values.append(record("small6", content="Python"))
    write_file(path, values)
    assert len(select_memories(values, "Python Java")["records"]) == 5
    requests = []

    def model(messages):
        """记录两轮执行视图。

        参数：
            messages: 当前请求视图。
        返回值：
            固定成功响应。
        """
        requests.append(copy.deepcopy(messages))
        return {"role": "assistant", "content": "完成"}

    workspace = tmp_path / "workspace"
    cli.run_session(model, workspace, "Python Java")
    required = [m for m in requests[0] if not m.get("content", "").startswith("[Memory")]
    expected = ContextManager(schemas=cli.TOOL_SCHEMAS).request_messages(required, memories=[values[-1]])
    limit = request_chars(expected, cli.TOOL_SCHEMAS)
    cli.run_session(model, workspace, "Python Java", context_chars=limit)
    assert requests[-1] == expected
    assert "small6" in json.dumps(requests[-1], ensure_ascii=False)
    assert "large0" not in json.dumps(requests[-1], ensure_ascii=False)
    assert request_chars(requests[-1], cli.TOOL_SCHEMAS) == limit
    assert select_memories(values, "Python Java")["records"] == values[:5]


def test_rank_keeps_all_candidates_and_view_stops_at_five():
    """排序保留全部相关候选且同分稳定，最终视图最多五条并保持候选和历史不变。"""
    values = [record(f"m{i}", content="Python " + "!" * i) for i in range(8)]
    original = copy.deepcopy(values)
    ranked = rank_memories(values, "Python")
    assert ranked == values
    ranked[0]["content"] = "changed"
    assert values == original
    history = [{"role": "system", "content": "规则"}, {"role": "user", "content": "Python"}]
    before = copy.deepcopy(history)
    view = ContextManager(schemas=[]).request_messages(history, memories=values)
    assert view == [history[0], {"role": "assistant", "content": render_memory(values[:5])}, history[1]]
    block_chars = len(json.dumps(view[1], ensure_ascii=False, separators=(",", ":")))
    assert block_chars <= 4000 and values == original and history == before


@pytest.mark.parametrize("suffix", ["中", '"'])
def test_long_memory_is_saved_with_explicit_recall_warning(tmp_path, suffix):
    """合法长记忆仍完整保存，但确认和成功消息明确提示默认召回限制。"""
    store = MemoryStore(tmp_path / "memory.json")
    content = "Python " + suffix * 1993
    prompts = []
    result = handle_memory_command("/memory add summary " + content, store, session_id="s1",
                                   confirm=lambda prompt: prompts.append(prompt) or "yes")
    assert "不保证召回" in prompts[0] and content in prompts[0]
    assert "已保存记忆" in result["text"] and "无法默认召回" in result["text"]
    saved = store.load()[0]
    assert saved["content"] == saved["source"]["excerpt"] == content
    assert select_memories([saved], "Python")["records"] == []
    shown = handle_memory_command(f"/memory show {saved['id']}", store, session_id="s1", confirm=None)
    assert json.loads(shown["text"]) == saved
