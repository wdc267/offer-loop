"""验证集成任务 CLI 分发和模型权限隔离。"""

import json

import pytest

from mini_agent import __main__ as cli


@pytest.fixture
def workspace(tmp_path):
    """创建独立合成材料，避免使用真实书籍和隐私。"""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "resume.md").write_text("Java 教学项目", encoding="utf-8")
    (workspace / "jd.md").write_text("Java 线程安全", encoding="utf-8")
    knowledge = tmp_path / "knowledge"
    knowledge.mkdir()
    (knowledge / "java.md").write_text("Java 线程安全需要保护共享状态。", encoding="utf-8")
    return workspace


def test_interview_cli_reject_then_resume_without_model(workspace, monkeypatch, capsys):
    """拒绝保存后草稿跨会话保留，恢复不重新生成且需要重新确认。"""
    monkeypatch.setattr("builtins.input", lambda _: "n")
    cli.run_session(None, workspace, "/interview start resume.md jd.md",
                    knowledge_path=workspace.parent / "knowledge")
    checkpoints = list((workspace.parent / ".mini_agent" / "interviews").glob("task_*.json"))
    assert len(checkpoints) == 1
    task = json.loads(checkpoints[0].read_text(encoding="utf-8"))
    assert task["status"] == "denied"
    assert not (workspace / "reports" / f"{task['id']}.md").exists()
    monkeypatch.setattr("builtins.input", lambda _: "y")
    def forbidden():
        """恢复已有草稿时禁止再次初始化模型。

        异常：
            AssertionError: 模型工厂被调用。
        """
        raise AssertionError("已有草稿不能重新生成")

    cli.run_session(None, workspace, f"/interview resume {task['id']}",
                    knowledge_path=workspace.parent / "knowledge", interview_model_factory=forbidden)
    assert (workspace / "reports" / f"{task['id']}.md").exists()
    output = capsys.readouterr()
    assert "面试题已保存" in output.out
    assert "[Interview]" not in output.err
    assert str(workspace) not in output.out
    assert "保护共享状态" not in output.err


def test_management_does_not_initialize_live_model(workspace, capsys):
    """真实模式下列表与查看命令仍只在本地处理。"""
    def forbidden():
        """阻止管理命令初始化模型。

        异常：
            AssertionError: 工厂被调用。
        """
        raise AssertionError("本地查看不能初始化模型")

    cli.run_session(None, workspace, "/interview list", model_factory=forbidden,
                    interview_model_factory=forbidden)
    assert "没有" in capsys.readouterr().out


def test_default_corpus_is_only_selected_javaguide(workspace, monkeypatch):
    """默认入口仅授权指定 PDF，即使存在同级 knowledge 也不替换来源。"""
    from mini_agent import interview_cli

    received = []

    def handle(query, root, selected, **kwargs):
        """记录宿主明确选择的资料边界。

        参数：
            query: 原始命令。
            root: 工作区。
            selected: 选中的只读来源。
            **kwargs: 其余生成选项。
        返回值：
            本地结果。
        """
        received.append(selected)
        return "本地结果"

    monkeypatch.setattr(interview_cli, "handle_interview_command", handle)
    cli.run_session(None, workspace, "/interview list")
    assert received == [workspace.parent / "参考文档" / "JavaGuide面试突击版5.0.pdf"]


def test_endpoint_failure_is_checkpointed_without_private_error(workspace, capsys, monkeypatch):
    """模型初始化失败仍交付模板草稿，记录安全原因且保存仍需审批。"""
    monkeypatch.setattr("builtins.input", lambda _: "n")
    def unavailable():
        """模拟端点初始化失败。

        异常：
            Exception: 含敏感文本的服务错误。
        """
        raise Exception("private-endpoint-detail")

    cli.run_session(None, workspace, "/interview start resume.md jd.md",
                    knowledge_path=workspace.parent / "knowledge", interview_model_factory=unavailable)
    checkpoint = next((workspace.parent / ".mini_agent" / "interviews").glob("task_*.json"))
    task = json.loads(checkpoint.read_text(encoding="utf-8"))
    assert task["status"] == "denied"
    assert "本地岗位模板" in task["draft"]
    assert not (workspace / "reports").exists()
    output = capsys.readouterr()
    assert "private-endpoint-detail" not in output.out + output.err
    assert "模型初始化或端点调用不可用" in output.out
    assert "本地岗位模板 5 道" in output.out
    assert "private-endpoint-detail" not in json.dumps(task)


def test_no_retrieval_still_displays_numbered_questions(workspace, capsys, monkeypatch):
    """无本地参考时仍显示编号题目，降级说明仅留在详情。"""
    monkeypatch.setattr("builtins.input", lambda _: "n")
    (workspace.parent / "knowledge" / "java.md").write_text("烘焙食谱", encoding="utf-8")
    cli.run_session(None, workspace, "/interview start resume.md jd.md",
                    knowledge_path=workspace.parent / "knowledge")
    output = capsys.readouterr()
    assert "1、" in output.out
    assert "使用模型知识" not in output.out
    assert "[Interview]" not in output.err
    assert not (workspace / "reports").exists()


@pytest.mark.parametrize(("fault", "message"), [
    ("topic_id", "第 1 题：考点引用标识无效"),
    ("reference_id", "第 1 题：参考引用编号无效"),
    ("quote", "第 1 题：技术引用不匹配"),
    ("resume_quote", "第 1 题：简历引用不在原文中"),
    ("jd_quote", "第 1 题：JD 引用不在原文中"),
    ("json", "模型没有返回完整 JSON 对象"),
])
def test_generation_validation_reports_safe_reason_without_private_text(workspace, capsys, monkeypatch, fault, message):
    """失败原题以模板兜底，终端与详情保留受控原因但不泄漏非法字段。"""
    monkeypatch.setattr("builtins.input", lambda _: "n")
    monkeypatch.setattr("mini_agent.interview_cli.configured_search", lambda: None)
    from mini_agent.interview import demo_interview_model

    def model(messages):
        """注入包含敏感标记的非法模型输出。

        参数：
            messages: 分析或生成消息。
        返回值：
            含待拒绝字段或非法 JSON 的回复。
        """
        if fault == "json":
            return {"content": "private-invalid-model-text"}
        body = json.loads(demo_interview_model(messages)["content"])
        if "questions" in body:
            if fault == "quote":
                data = json.loads(messages[-1]["content"])
                body["questions"][0]["reference_id"] = data["references"][0]["id"]
            body["questions"][0][fault] = "private-invalid-model-text"
        return {"content": json.dumps(body, ensure_ascii=False)}

    def model_factory():
        """返回不调用真实端点的合成模型。

        返回值：
            生成非法响应的模型函数。
        """
        return model

    cli.run_session(None, workspace, "/interview start resume.md jd.md",
                    knowledge_path=workspace.parent / "knowledge", interview_model_factory=model_factory)
    checkpoint = next((workspace.parent / ".mini_agent" / "interviews").glob("task_*.json"))
    text = checkpoint.read_text(encoding="utf-8")
    task = json.loads(text)
    assert task["status"] == "denied"
    assert task["error"] == "permission_denied"
    assert "本地岗位模板" in task["draft"]
    assert any(message in note for note in task["audit"]["notes"])
    assert "private-invalid-model-text" not in text
    assert not (workspace / "reports").exists()
    output = capsys.readouterr()
    assert message in output.out
    assert "private-invalid-model-text" not in output.out + output.err
