"""验证逐题降级、一次修复、本地兜底及其交付边界。"""

import copy
import json

import pytest

from mini_agent import __main__ as cli
from mini_agent.interview import InterviewGenerator, InterviewValidationError, demo_interview_model
from mini_agent.interview_intent import handle_interview_request
from mini_agent.knowledge import KnowledgeStore


@pytest.fixture
def generator(tmp_path):
    """创建不依赖真实模型或外部资料的独立生成器。"""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "resume.md").write_text("使用 Java\n实现教学队列", encoding="utf-8")
    (workspace / "jd.md").write_text("掌握 Java\n并发和线程安全", encoding="utf-8")
    return InterviewGenerator(workspace, KnowledgeStore(tmp_path / "missing"), demo_interview_model)


@pytest.mark.parametrize("repair_ok", [True, False])
def test_partial_failure_preserves_good_questions_and_repairs_once(generator, repair_ok):
    """部分题目失败只集中修复一次，保留原有合格题，修复失败才替换对应题。"""
    stages = []

    def model(messages):
        """提供一条合格题和一条坏引文，并控制修复结果。

        参数：
            messages: 当前模型请求。
        返回值：
            合成的分析、出题或修复回复。
        """
        data = json.loads(messages[-1]["content"])
        stages.append(data["stage"])
        body = json.loads(demo_interview_model(messages)["content"])
        if data["stage"] == "generate":
            good = body["questions"][0]
            good["question"] = "保留的合格题？"
            bad = copy.deepcopy(good)
            bad["question"] = "你在不存在的公司做过哪些项目？"
            bad["resume_quote"] = "private-invalid-quote"
            body["questions"].append(bad)
        elif data["stage"] == "repair":
            assert len(data["failures"]) == 1
            assert data["failures"][0]["index"] == 2
            assert "private-invalid-quote" not in json.dumps(data)
            body["questions"][0]["question"] = "修复后的岗位技术题？"
            if not repair_ok:
                body["questions"][0]["resume_quote"] = "private-invalid-quote"
        return {"content": json.dumps(body, ensure_ascii=False)}

    generator.model = model
    result = generator({"resume": "resume.md", "jd": "jd.md"})
    assert stages == ["plan", "generate", "repair"]
    assert result["report"].startswith("1、保留的合格题？\n2、")
    assert "不存在的公司" not in result["report"]
    assert "private-invalid-quote" not in json.dumps(result)
    assert ("修复后的岗位技术题" in result["report"]) == repair_ok
    assert ("本地岗位模板" in result["report"]) != repair_ok
    assert any("第 2 题：简历引用" in note for note in result["audit"]["notes"])


def test_resume_and_jd_whitespace_are_restored_without_repair(generator):
    """简历和 JD 引文仅空白不同且能唯一定位时直接通过，不额外请求修复。"""
    stages = []

    def model(messages):
        """将材料引文的换行替换为空格。

        参数：
            messages: 分析或出题请求。
        返回值：
            仅引文空白改变的模型回复。
        """
        data = json.loads(messages[-1]["content"])
        stages.append(data["stage"])
        body = json.loads(demo_interview_model(messages)["content"])
        for question in body.get("questions", []):
            for field in ("resume_quote", "jd_quote"):
                question[field] = question[field].replace("\n", " ")
        return {"content": json.dumps(body, ensure_ascii=False)}

    generator.model = model
    result = generator({"resume": "resume.md", "jd": "jd.md"})
    assert stages == ["plan", "generate"]
    assert "本地岗位模板" not in result["report"]
    assert any("简历引文仅空白不同" in note and "JD引文仅空白不同" in note
               for note in result["audit"]["notes"])


@pytest.mark.parametrize("stage", ["plan", "generate", "repair"])
def test_model_failure_at_each_stage_still_delivers_local_questions(generator, stage):
    """分析、生成或修复端点失败均可交付模板，且不泄漏端点异常正文。"""
    calls = []

    def model(messages):
        """在指定阶段模拟带敏感正文的端点失败。

        参数：
            messages: 模型请求。
        返回值：
            未失败阶段的合成回复。
        异常：
            RuntimeError: 指定阶段模拟失败。
        """
        data = json.loads(messages[-1]["content"])
        calls.append(data["stage"])
        if data["stage"] == stage:
            raise RuntimeError("private-endpoint-token")
        body = json.loads(demo_interview_model(messages)["content"])
        if stage == "repair" and "questions" in body:
            body["questions"][0]["resume_quote"] = "不存在的原文"
        return {"content": json.dumps(body, ensure_ascii=False)}

    generator.model = model
    result = generator({"resume": "resume.md", "jd": "jd.md"})
    assert "本地岗位模板" in result["report"]
    assert "掌握 Java 并发和线程安全" in result["report"]
    assert "private-endpoint-token" not in json.dumps(result)
    assert any("端点调用不可用" in note for note in result["audit"]["notes"])
    assert len(calls) <= 3


@pytest.mark.parametrize("bad", [{"questions": []}, {"questions": "invalid"}, {"other": []}])
def test_invalid_question_collection_falls_back_without_repair(generator, bad):
    """整批题目为空或结构非法时直接交付五道模板，不做无目标修复。"""
    calls = []

    def model(messages):
        """提供合法分析与非法整批题目。

        参数：
            messages: 当前请求。
        返回值：
            对应阶段的合成回复。
        """
        data = json.loads(messages[-1]["content"])
        calls.append(data["stage"])
        if data["stage"] == "plan":
            return demo_interview_model(messages)
        return {"content": json.dumps(bad)}

    generator.model = model
    result = generator({"resume": "resume.md", "jd": "jd.md"})
    assert calls == ["plan", "generate"]
    assert result["report"].count("【本地岗位模板】") == 5


@pytest.mark.parametrize("filename", ["resume.md", "jd.md"])
def test_empty_material_does_not_get_disguised_as_success(generator, filename):
    """必要资料没有有效内容时仍明确失败，不用模板伪装成功。"""
    (generator.workspace / filename).write_text(" \n\t", encoding="utf-8")
    with pytest.raises(InterviewValidationError, match="没有有效文本"):
        generator({"resume": "resume.md", "jd": "jd.md"})


def test_interrupt_is_not_swallowed_by_fallback(generator):
    """用户中断必须向上传递，不能偷偷继续生成或进入保存审批。"""
    def interrupted(messages):
        """模拟用户取消模型调用。

        参数：
            messages: 当前请求。
        异常：
            KeyboardInterrupt: 用户中断。
        """
        raise KeyboardInterrupt

    generator.model = interrupted
    with pytest.raises(KeyboardInterrupt):
        generator({"resume": "resume.md", "jd": "jd.md"})


@pytest.mark.parametrize("answer,expected", [("y", "completed"), ("n", "denied")])
def test_fallback_requires_approval_and_resume_reuses_draft(generator, monkeypatch, capsys, answer, expected):
    """模板草稿仍需独立审批，拒绝后恢复不重新调用模型且保留降级详情。"""
    calls = []

    def unavailable():
        """模拟仅调用一次的模型初始化失败。

        异常：
            RuntimeError: 合成端点故障。
        """
        calls.append("init")
        raise RuntimeError("private-factory-error")

    monkeypatch.setattr("builtins.input", lambda _: answer)
    cli.run_session(None, generator.workspace, "/interview start resume.md jd.md",
                    knowledge_path=generator.workspace.parent / "missing",
                    interview_model_factory=unavailable)
    path, = (generator.workspace.parent / ".mini_agent" / "interviews").glob("task_*.json")
    task = json.loads(path.read_text(encoding="utf-8"))
    assert task["status"] == expected
    assert calls == ["init"]
    target = generator.workspace / "reports" / f"{task['id']}.md"
    assert target.exists() == (answer == "y")
    if answer == "n":
        original = copy.deepcopy(task)
        monkeypatch.setattr("builtins.input", lambda _: "y")
        cli.run_session(None, generator.workspace, f"/interview resume {task['id']}",
                        interview_model_factory=unavailable)
        task = json.loads(path.read_text(encoding="utf-8"))
        assert task["status"] == "completed"
        assert task["draft"] == original["draft"]
        assert task["audit"] == original["audit"]
        assert calls == ["init"]
    assert target.read_text(encoding="utf-8") == task["draft"]
    cli.run_session(None, generator.workspace, f"/interview details {task['id']}",
                    interview_model_factory=unavailable)
    output = capsys.readouterr()
    assert "端点调用不可用" in output.out
    assert "本地岗位模板 5 道" in output.out
    assert "private-factory-error" not in output.out + output.err + json.dumps(task)


def test_empty_input_failure_keeps_safe_reason_in_details(generator, monkeypatch, capsys):
    """空资料不进入模板生成，失败检查点保留具体受控原因。"""
    (generator.workspace / "resume.md").write_text("\n", encoding="utf-8")
    cli.run_session(None, generator.workspace, "/interview start resume.md jd.md")
    path, = (generator.workspace.parent / ".mini_agent" / "interviews").glob("task_*.json")
    task = json.loads(path.read_text(encoding="utf-8"))
    assert task["status"] == "failed"
    assert task["draft"] is None
    assert "没有有效文本" in task["audit"]["notes"][0]
    assert "没有有效文本" in capsys.readouterr().out


def test_sentence_in_path_prompt_reports_exact_input_error(generator):
    """在路径框输入整句请求时说明角色和后缀规则，不误报模型生成失败。"""
    result = handle_interview_request(
        "帮我出面试题", generator.workspace, generator.workspace.parent / "missing",
        ask=lambda _: "根据 resume.pdf 和 jd.md 帮我出一套面试题")
    assert "简历路径无效" in result
    assert "文件后缀必须是 .md/.txt/.pdf" in result
    assert "不接受整句出题请求" in result
    assert not (generator.workspace.parent / ".mini_agent").exists()
