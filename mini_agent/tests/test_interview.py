"""验证 RAG 出题的来源约束、预算与离线演示。"""

import json

import pytest

from mini_agent.interview import InterviewGenerator, _source_quote, demo_interview_model
from mini_agent.knowledge import KnowledgeStore


@pytest.fixture
def materials(tmp_path):
    """准备不含真实隐私的简历、岗位和知识片段。"""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "resume.md").write_text("使用 Java 实现教学队列", encoding="utf-8")
    (workspace / "jd.md").write_text("掌握 Java 并发和线程安全", encoding="utf-8")
    knowledge = tmp_path / "knowledge"
    knowledge.mkdir()
    (knowledge / "java.md").write_text("Java 线程安全需要正确处理共享状态和并发访问。", encoding="utf-8")
    task = {"resume": "resume.md", "jd": "jd.md"}
    return workspace, knowledge, task


def test_demo_generates_cited_report(materials):
    """离线题目仅显示编号问题，参考快照和版本留在独立详情中。"""
    workspace, root, task = materials
    result = InterviewGenerator(workspace, KnowledgeStore(root), demo_interview_model)(task)
    assert result["report"].startswith("1、")
    assert result["report"].endswith("？\n")
    assert "离线演示" in result["report"]
    assert "java.md" not in result["report"]
    assert result["audit"]["references"][0]["source"] == "java.md"
    assert len(result["evidence"]) == 1
    assert result["evidence"][0]["source"] == str(root / "java.md")


def test_empty_retrieval_cannot_generate_questions(materials):
    """没有相关知识命中也可出题，详情明确标记未使用本地或网络参考。"""
    workspace, root, task = materials
    (root / "java.md").write_text("完全不同的烘焙食谱", encoding="utf-8")
    result = InterviewGenerator(workspace, KnowledgeStore(root), demo_interview_model)(task)
    assert result["report"].startswith("1、")
    assert result["evidence"] == []
    assert result["audit"]["references"] == []
    assert "使用模型知识" in result["audit"]["notes"][0]


def test_forged_citation_is_rejected(materials):
    """模型持续伪造引文时丢弃原题，改用不含伪造结论的本地模板。"""
    workspace, root, task = materials

    def model(messages):
        """在第二阶段插入伪造引文。

        参数：
            messages: 模型请求。
        返回值：
            带伪造引用的演示响应。
        """
        reply = demo_interview_model(messages)
        body = json.loads(reply["content"])
        if "questions" in body:
            body["questions"][0]["quote"] = "原文中不存在的技术结论"
        return {"role": "assistant", "content": json.dumps(body, ensure_ascii=False)}

    result = InterviewGenerator(workspace, KnowledgeStore(root), model)(task)
    assert "本地岗位模板" in result["report"]
    assert "不存在的依据" not in result["report"]
    assert any("修复未通过" in note for note in result["audit"]["notes"])


def test_necessary_evidence_over_budget_stops(materials):
    """必要材料超预算时不外发裁剪证据，使用明确标记的本地模板交付。"""
    workspace, root, task = materials
    result = InterviewGenerator(workspace, KnowledgeStore(root), demo_interview_model,
                                context_chars=100)(task)
    assert "本地岗位模板" in result["report"]
    assert "预算" in result["audit"]["notes"][0]


def test_tool_call_cannot_bypass_fixed_flow(materials):
    """分析阶段的模型不能借工具调用修改文件或跳过固定流程。"""
    workspace, root, task = materials

    def model(messages):
        """模拟非法工具调用。

        参数：
            messages: 请求消息。
        返回值：
            包含工具调用的模型回复。
        """
        return {"role": "assistant", "tool_calls": [{"id": "write"}]}

    result = InterviewGenerator(workspace, KnowledgeStore(root), model)(task)
    assert "工具" in result["audit"]["notes"][0]
    assert "本地岗位模板" in result["report"]
    assert (workspace / "resume.md").read_text(encoding="utf-8") == "使用 Java 实现教学队列"


@pytest.mark.parametrize("fault", ["topic_id", "reference_id", "resume_quote", "jd_quote"])
def test_question_must_match_actual_inputs_and_retrieval(materials, fault):
    """引用非法的原题不能直接交付，修复仍失败时替换为岗位模板。"""
    workspace, root, task = materials

    def model(messages):
        """向题目注入不存在的引用字段。

        参数：
            messages: 模型请求。
        返回值：
            篡改字段后的 JSON 回复。
        """
        body = json.loads(demo_interview_model(messages)["content"])
        if "questions" in body:
            body["questions"][0][fault] = "不存在的依据"
        return {"content": json.dumps(body, ensure_ascii=False)}

    result = InterviewGenerator(workspace, KnowledgeStore(root), model)(task)
    assert "本地岗位模板" in result["report"]
    assert "不存在的依据" not in result["report"]
    assert any("修复未通过" in note for note in result["audit"]["notes"])


def test_optional_memory_is_preserved_and_not_written(materials, monkeypatch):
    """可选记忆保留未验证标签进入临时请求，生成不会反向写入记忆库。"""
    from mini_agent import interview

    workspace, root, task = materials
    background = [{"id": "m1", "kind": "gap", "confirmation": "unverified",
                   "content": "Java 并发经验尚待验证",
                   "source": {"origin": "user_input", "session_id": "synthetic",
                              "excerpt": "Java 并发经验尚待验证"},
                   "created_at": "2026-12-04T12:00:00+08:00", "confirmed_at": None}]
    monkeypatch.setattr(interview.MemoryStore, "load", lambda self: background)
    monkeypatch.setattr(interview, "rank_memories", lambda records, query: records)
    requests = []

    def model(messages):
        """记录模型可见消息并复用离线模板。

        参数：
            messages: 含临时背景的请求。
        返回值：
            演示模型回复。
        """
        requests.append(json.dumps(messages, ensure_ascii=False))
        return demo_interview_model(messages)

    InterviewGenerator(workspace, KnowledgeStore(root), model)(task)
    assert all("unverified" in request for request in requests)
    assert not (workspace.parent / ".mini_agent" / "memory.json").exists()


@pytest.mark.parametrize("cross_topic", [False, True])
def test_host_topic_ids_bind_questions_to_retrieved_chunks(materials, cross_topic):
    """同名考点使用不同 ID；有效参考通过，跨考点引用仍被拒绝。"""
    workspace, root, task = materials
    (root / "java.md").write_text("Java protects shared state.", encoding="utf-8")
    (root / "sql.md").write_text("SQL uses indexes.", encoding="utf-8")

    def model(messages):
        """模拟分析同名考点并通过固定 ID 选择出题依据。

        参数：
            messages: 分析或生成请求。
        返回值：
            仅含固定 ID、不回传考点名称的 JSON 回复。
        """
        data = json.loads(messages[-1]["content"])
        if data["stage"] == "plan":
            body = {"topics": [{"topic": "基础知识", "query": "Java"},
                               {"topic": "基础知识", "query": "SQL"}]}
        else:
            assert [(item["topic_id"], item["topic"]) for item in data["topics"]] == [
                ("topic_1", "基础知识"), ("topic_2", "基础知识")]
            body = json.loads(demo_interview_model(messages)["content"])
            body["questions"][0]["reference_id"] = data["references"][0]["id"]
            body["questions"][0]["quote"] = data["references"][0]["content"]
            if cross_topic:
                body["questions"][0]["topic_id"] = "topic_2"
        return {"content": json.dumps(body, ensure_ascii=False)}

    generator = InterviewGenerator(workspace, KnowledgeStore(root), model)
    if cross_topic:
        result = generator(task)
        assert "本地岗位模板" in result["report"]
        assert any("参考引用编号无效" in note for note in result["audit"]["notes"])
    else:
        report = generator(task)["report"]
        assert report.startswith("1、")
        assert "topic_1" not in report


def test_whitespace_only_quote_is_restored_to_source(materials):
    """可选技术引文仅空白不同时校验通过，原文保留在详情而不进入题目。"""
    workspace, root, task = materials
    source = "Java 线程安全需要\n正确处理共享状态和并发访问。"
    (root / "java.md").write_text(source, encoding="utf-8")

    def model(messages):
        """模拟模型将技术引文中的换行改为空格。

        参数：
            messages: 分析或生成请求。
        返回值：
            仅修改技术引文空白的模型回复。
        """
        body = json.loads(demo_interview_model(messages)["content"])
        if "questions" in body:
            data = json.loads(messages[-1]["content"])
            body["questions"][0]["reference_id"] = data["references"][0]["id"]
            body["questions"][0]["quote"] = source.replace("\n", " ")
        return {"content": json.dumps(body, ensure_ascii=False)}

    result = InterviewGenerator(workspace, KnowledgeStore(root), model)(task)
    assert result["audit"]["references"][0]["content"] == source
    assert source.replace("\n", " ") not in result["report"]


@pytest.mark.parametrize(("quote", "content", "expected"), [
    ("Java\n线程安全", "Java 线程安全", "Java 线程安全"),
    ("共享 状态", "共享\t状态", "共享\t状态"),
    ("Java\n线程安全", "Java 线程安全；Java\t线程安全", None),
    ("a a", "aaa", None),
    ("线程\n安全", "线程安全；线程安全", None),
    ("线程安全", "线程安全；线程安全", "线程安全"),
    ("线程安全。", "线程安全！", None),
    ("线程…安全", "线程并发安全", None),
    ("Ｊａｖａ", "Java", None),
    (" \n\t", "Java 线程安全", None),
])
def test_source_quote_only_repairs_unique_whitespace_matches(quote, content, expected):
    """仅修复唯一的纯空白差异，拒绝歧义、标点改写和拼接，并保留精确匹配优先。"""
    assert _source_quote(quote, content) == expected


@pytest.mark.parametrize("source", ["Java 线程安全；Java\t线程安全", "Java 线程不安全"])
def test_ambiguous_or_rewritten_quote_cannot_generate_report(materials, source):
    """技术引文有歧义或改写时拒绝原题，但仍可交付标明降级的模板题。"""
    workspace, root, task = materials
    (root / "java.md").write_text(source, encoding="utf-8")

    def model(messages):
        """用非法技术引文替换离线模板引文。

        参数：
            messages: 分析或生成请求。
        返回值：
            包含待拒绝引文的模型回复。
        """
        body = json.loads(demo_interview_model(messages)["content"])
        if "questions" in body:
            data = json.loads(messages[-1]["content"])
            body["questions"][0]["reference_id"] = data["references"][0]["id"]
            body["questions"][0]["quote"] = "Java\n线程安全"
        return {"content": json.dumps(body, ensure_ascii=False)}

    result = InterviewGenerator(workspace, KnowledgeStore(root), model)(task)
    assert "本地岗位模板" in result["report"]
    assert any("技术引用不匹配" in note for note in result["audit"]["notes"])
