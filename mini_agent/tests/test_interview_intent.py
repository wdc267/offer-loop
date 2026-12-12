"""验证自然语言出题入口、资料补齐及既有审批和普通对话边界。"""

import json

import pytest

from mini_agent import __main__ as cli
from mini_agent.interview import demo_interview_model
from mini_agent.interview_intent import _explicit_paths, handle_interview_request


@pytest.fixture
def workspace(tmp_path):
    """提供只含合成简历和 JD 的独立工作区。"""
    root = tmp_path / "workspace"
    root.mkdir()
    (root / "resume.md").write_text("Java 教学项目", encoding="utf-8")
    (root / "jd.txt").write_text("Java 线程安全", encoding="utf-8")
    return root


def forbidden(*args, **kwargs):
    """阻止本地分发或管理操作意外初始化普通模型。

    参数：
        *args: 被阻止调用的位置参数。
        **kwargs: 被阻止调用的关键字参数。
    异常：
        AssertionError: 不应发生的模型调用。
    """
    raise AssertionError("不能调用普通模型")


def test_direct_offline_request_uses_existing_checkpoint_and_approval(workspace, monkeypatch, capsys):
    """明确指定资料即可离线出题，拒绝保存仍保留既有 denied 草稿且不进入聊天。"""
    prompts = []

    def decline(prompt):
        """记录唯一保存审批并拒绝。

        参数：
            prompt: 面试任务审批提示。
        返回值：
            否定回复。
        """
        prompts.append(prompt)
        return "n"

    monkeypatch.setattr("builtins.input", decline)
    cli.run_session(forbidden, workspace, "根据 resume.md 和 jd.txt 帮我出一套面试题")
    checkpoint, = (workspace.parent / ".mini_agent" / "interviews").glob("task_*.json")
    task = json.loads(checkpoint.read_text(encoding="utf-8"))
    assert task["status"] == "denied"
    assert (task["resume"], task["jd"]) == ("resume.md", "jd.txt")
    assert len(prompts) == 1 and "保存" in prompts[0]
    assert not (workspace / "reports").exists()
    output = capsys.readouterr()
    assert "固定演示模板" in output.out and "1、" in output.out
    assert "[UserPromptSubmit]" not in output.err


def test_missing_paths_are_requested_without_scanning_or_defaults(workspace, monkeypatch, capsys):
    """只说帮我出题会依次询问简历和 JD，即使已有唯一候选也不自动选择。"""
    answers = iter(["resume.md", "jd.txt", "y"])
    prompts = []

    def answer(prompt):
        """依次提供明确选择和保存确认。

        参数：
            prompt: 补充输入或保存提示。
        返回值：
            对应的测试输入。
        """
        prompts.append(prompt)
        return next(answers)

    monkeypatch.setattr("builtins.input", answer)
    cli.run_session(forbidden, workspace, "帮我出面试题")
    assert len(prompts) == 3
    assert "简历" in prompts[0] and "JD" in prompts[1] and "保存" in prompts[2]
    assert len(list((workspace / "reports").glob("task_*.md"))) == 1
    assert "面试题已保存" in capsys.readouterr().out


@pytest.mark.parametrize("query,expected", [
    ('根据 "my resume.md" 和 "backend jd.txt" 生成面试题', {"resume": "my resume.md", "jd": "backend jd.txt"}),
    ('简历：“张三 简历.md”，JD：“后端 岗位.txt”，帮我出面试题', {"resume": "张三 简历.md", "jd": "后端 岗位.txt"}),
    ('简历 a.md，JD b.txt，帮我出面试题', {"resume": "a.md", "jd": "b.txt"}),
    ('根据 a.md 和 b.txt 帮我出面试题', {"resume": None, "jd": None}),
    ('根据 resume.md 和 other_resume.md 以及 jd.txt 出面试题', {"resume": None, "jd": "jd.txt"}),
])
def test_explicit_path_roles_preserve_spaces_and_ambiguity(query, expected):
    """明确角色的路径保留原文及空格，未知角色或多个候选不能静默猜测。"""
    assert _explicit_paths(query) == expected


@pytest.mark.parametrize("answer", ["取消", "", "q", "/exit"])
def test_cancel_before_inputs_does_not_create_storage(workspace, answer):
    """补充资料时取消不会创建检查点、报告或调用模型。"""
    result = handle_interview_request("帮我出面试题", workspace, workspace.parent / "knowledge", ask=lambda _: answer)
    assert "取消" in result
    assert not (workspace.parent / ".mini_agent").exists()


@pytest.mark.parametrize("invalid", ["../resume.md", "/resume.md", "C:/resume.md", "dir/../resume.md", "resume.docx"])
def test_invalid_paths_stop_without_task_or_model(workspace, invalid):
    """补充输入仍受规范路径与格式校验，非法路径不能创建任务或初始化模型。"""
    result = handle_interview_request("帮我出面试题", workspace, workspace.parent / "knowledge",
                                      model_factory=forbidden, ask=lambda _: invalid)
    assert "未能开始" in result
    assert not (workspace.parent / ".mini_agent").exists()


def test_ambiguous_request_requires_confirmation_before_inputs(workspace):
    """能力询问不会直接出题，否定意图确认后既不询问路径也不创建任务。"""
    prompts = []
    result = handle_interview_request("你能生成面试题吗？", workspace, workspace.parent / "knowledge",
                                      ask=lambda prompt: prompts.append(prompt) or "n")
    assert len(prompts) == 1 and "生成面试题吗" in prompts[0]
    assert "未开始" in result
    assert not (workspace.parent / ".mini_agent").exists()


@pytest.mark.parametrize("query", ["分析简历", "面试时怎么解释线程安全？", "不要出面试题", "/interview list", "/memory search 面试题"])
def test_unrelated_negative_and_commands_do_not_start_offline_interview(workspace, query):
    """普通面试讨论、否定请求和原有命令不被离线规则误当成出题任务。"""
    assert handle_interview_request(query, workspace, workspace.parent / "knowledge", ask=forbidden) is None
    assert not (workspace.parent / ".mini_agent").exists()


def test_live_ambiguous_request_uses_isolated_router_then_existing_generation(workspace, monkeypatch, capsys):
    """真实模式的模糊表达只外发当前输入识别意图，再复用无工具生成与独立保存审批。"""
    query = "我想为面试准备一些针对性的提问，简历是 resume.md，岗位是 jd.txt"
    requests = []

    def model(messages):
        """识别意图后用固定合成模型出题，不访问真实端点。

        参数：
            messages: 独立意图或生成请求。
        返回值：
            合法路由或固定题目回复。
        """
        requests.append(messages)
        if len(requests) == 1:
            return {"content": json.dumps({"intent": "start", "resume": "resume.md", "jd": "jd.txt"})}
        return demo_interview_model(messages)

    monkeypatch.setattr("builtins.input", lambda _: "n")
    monkeypatch.setattr("mini_agent.interview_search.TavilySearch", lambda key: None)
    cli.run_session(forbidden, workspace, query, interview_model_factory=lambda: model)
    assert len(requests) == 3
    assert requests[0][-1] == {"role": "user", "content": query}
    assert "Java 教学项目" not in json.dumps(requests[0], ensure_ascii=False)
    assert len(list((workspace.parent / ".mini_agent" / "interviews").glob("task_*.json"))) == 1
    assert not (workspace / "reports").exists()
    assert "仅将本条输入" in capsys.readouterr().out


@pytest.mark.parametrize("reply", [
    {"content": "not json private-error"},
    {"content": '["start"]'},
    {"content": '{"intent":"start","intent":"chat","resume":null,"jd":null}'},
    {"content": '{"intent":"start","resume":"invented.md","jd":"jd.txt"}'},
    {"content": '{"intent":[],"resume":null,"jd":null}'},
    {"content": '{"intent":"start","resume":null,"jd":null,"extra":1}'},
    {"content": "{}", "tool_calls": [{"function": {"name": "update_resume"}}]},
])
def test_bad_router_reply_fails_closed_without_fallback_or_files(workspace, reply, capsys):
    """非法 JSON、重复字段、捏造路径和工具调用均停止，不执行普通模型或写入用户资料。"""
    query = "为面试准备一些提问，使用 resume.md 和 jd.txt"
    result = handle_interview_request(query, workspace, workspace.parent / "knowledge",
                                      model_factory=lambda: lambda _: reply, ask=forbidden)
    assert "未能开始" in result
    assert not (workspace.parent / ".mini_agent").exists()
    assert "private-error" not in capsys.readouterr().out


def test_live_chat_classification_returns_to_normal_conversation(workspace, monkeypatch, capsys):
    """模型识别为普通讨论后交回聊天，路由消息不污染聊天历史。"""
    query = "面试时怎么解释线程安全？"
    requests = []

    def chat(messages):
        """记录普通会话并返回完成响应。

        参数：
            messages: 真实聊天历史副本。
        返回值：
            固定普通答复。
        """
        requests.append(messages)
        return {"role": "assistant", "content": "讨论线程安全"}

    router = lambda: lambda _: {"content": '{"intent":"chat","resume":null,"jd":null}'}
    cli.run_session(chat, workspace, query, interview_model_factory=router)
    assert len(requests) == 1 and requests[0][-1]["content"] == query
    assert len(requests[0]) == 2
    assert not (workspace.parent / ".mini_agent").exists()
    assert "讨论线程安全" in capsys.readouterr().out


def test_router_failure_is_reported_without_private_endpoint_error(workspace, capsys):
    """意图端点不可用时安全停止，不泄漏错误正文、不降级执行或创建任务。"""
    def unavailable():
        """模拟意图模型初始化失败。

        异常：
            Exception: 带敏感正文的端点错误。
        """
        raise Exception("private-router-token")

    result = handle_interview_request("可以为面试准备一些题吗？", workspace, workspace.parent / "knowledge",
                                      model_factory=unavailable, ask=forbidden)
    assert "未能开始" in result
    assert "private-router-token" not in capsys.readouterr().out + result
    assert not (workspace.parent / ".mini_agent").exists()


def test_router_budget_stops_before_model_initialization(workspace):
    """意图请求也受完整 JSON 预算约束，超限时不初始化模型或读取资料。"""
    result = handle_interview_request("可以出面试题吗？", workspace, workspace.parent / "knowledge",
                                      model_factory=forbidden, context_chars=50, ask=forbidden)
    assert "未能开始" in result
    assert not (workspace.parent / ".mini_agent").exists()


@pytest.mark.parametrize("exception", [EOFError, KeyboardInterrupt])
def test_interrupted_path_prompt_leaves_no_task(workspace, exception):
    """询问资料时中断安全返回，不创建任务也不进入普通模型重放。"""
    def interrupt(prompt):
        """中断当前交互。

        参数：
            prompt: 路径询问提示。
        异常：
            EOFError、KeyboardInterrupt: 测试指定的中断。
        """
        raise exception

    result = handle_interview_request("帮我出面试题", workspace, workspace.parent / "knowledge", ask=interrupt)
    assert "中断" in result
    assert not (workspace.parent / ".mini_agent").exists()


def test_live_negative_request_never_initializes_router(workspace):
    """明确否定出题在真实模式也不触发路由调用、资料询问或任务创建。"""
    assert handle_interview_request("不要出面试题", workspace, workspace.parent / "knowledge",
                                     model_factory=forbidden, ask=forbidden) is None
    assert not (workspace.parent / ".mini_agent").exists()


def test_quoted_space_paths_roundtrip_through_existing_handler(workspace, monkeypatch, capsys):
    """含空格和中文的显式路径可直接出题，转换原命令时不拆错路径。"""
    (workspace / "我的 简历.md").write_text("Java 教学项目", encoding="utf-8")
    (workspace / "backend jd.txt").write_text("Java 线程安全", encoding="utf-8")
    monkeypatch.setattr("builtins.input", lambda _: "n")
    cli.run_session(forbidden, workspace, '用简历“我的 简历.md”和 JD“backend jd.txt”帮我出面试题')
    checkpoint, = (workspace.parent / ".mini_agent" / "interviews").glob("task_*.json")
    task = json.loads(checkpoint.read_text(encoding="utf-8"))
    assert (task["resume"], task["jd"]) == ("我的 简历.md", "backend jd.txt")
    assert task["status"] == "denied"
    assert "1、" in capsys.readouterr().out


def test_repl_returns_to_chat_after_cancel(workspace, monkeypatch, capsys):
    """补资料时取消只终止出题，下一条输入仍作为普通对话执行。"""
    answers = iter(["帮我出面试题", "取消", "上一条指令", "/exit"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    cli.run_session(cli.demo_model, workspace)
    output = capsys.readouterr()
    assert "已取消出题" in output.out and "上一条指令：无" in output.out
    assert not (workspace.parent / ".mini_agent").exists()
