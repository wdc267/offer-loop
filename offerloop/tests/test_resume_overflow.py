"""Regressions for PDF content emitted after unrelated headings."""

from collections import Counter
import json

from fastapi.testclient import TestClient
from offerloop.app import create_app
from offerloop.infrastructure.storage import connect
from offerloop.domains.resumes.resumes import sections


TEXT = """工作经历
某企业 测试开发 2026.01 - 2026.05
项目经历
求职教练 2026.10 - 至今
技术栈：Python、FastAPI、STT/TTS
上传简历，结合岗位生成面试题并进行语音练习。
视频学习平台 2026.06 - 至今
技术栈：Java、Redis、FFmpeg
视频上传、转码、审核与检索，基于转写生成摘要。
专业技能
Java 后端：熟悉 Java 集合与并发。
数据库：熟悉 MySQL、Redis。
AI 工程实践：使用 Codex，具备 Vibe
Coding 实践经验。
前端：了解 Vue。
网络与工具：熟悉 HTTP、Git。
参与企业级扫描软件的研发，实现自动化回归测试框架。
设计 CSV 多语言数据层，减少测试人力。
简历智能分析：解析简历并分析岗位要求。
个性化面试 Agent：基于简历生成面试题。
语音交互系统：集成 STT/TTS 实现语音面试。
执行状态管理：设计运行机制，处理异常。
面试评估：基于面试回答给出反馈。
分片上传：Redis 管理视频分片。
异步转码：FFmpeg 合并视频并恢复任务。
视频学习助手：根据转写摘要与视频检索进行问答。"""


def test_skill_overflow_routes_without_losing_lines():
    """Separate the five skill bullets and restore work/project descriptions."""
    result = sections(TEXT)
    by_title = {part["title"]: part["text"] for part in result}
    assert by_title["专业技能"].endswith("网络与工具：熟悉 HTTP、Git。")
    assert "Coding 实践经验。" in by_title["专业技能"]
    assert "扫描软件" in by_title["工作经历"]
    assert "CSV" in by_title["工作经历"]
    assert "简历智能分析" in by_title["项目一"]
    assert "执行状态管理" in by_title["项目一"]
    assert "分片上传" in by_title["项目二"]
    assert "FFmpeg 合并" in by_title["项目二"]
    original = Counter(
        line
        for p in __import__(
            "offerloop.domains.resumes.resumes", fromlist=["sections_v2"]
        ).sections_v2(TEXT)
        for line in p["text"].splitlines()
    )
    assert Counter(line for p in result for line in p["text"].splitlines()) == original


def test_unclear_content_is_not_assigned_to_skills():
    """Keep unsupported descriptions visible without guessing their project."""
    parts = sections("专业技能\nPython：熟悉异步编程。\n实现某项内部工具，记录结果。")
    assert parts[0]["text"] == "Python：熟悉异步编程。"
    assert parts[1]["title"] == "待归类经历"


def test_old_auto_layout_upgrades_but_manual_edits_survive(tmp_path):
    """Re-read legacy automatic extraction while preserving old manual sections."""
    from offerloop.domains.resumes.resumes import sections_v2

    db = tmp_path / "upgrade.db"
    client = TestClient(create_app(db))
    resume = client.post(
        "/api/resumes?filename=sample.txt", content=TEXT.encode()
    ).json()
    with connect(db, True) as con:
        resume.update(layout_version=2, sections=sections_v2(TEXT))
        con.execute(
            "UPDATE resumes SET data=? WHERE id=?", (json.dumps(resume), resume["id"])
        )
    url = "/api/resumes/" + resume["id"]
    assert client.get(url).json()["sections"] == sections(TEXT)
    manual = [{"title": "个人整理", "text": "我自己整理的内容"}]
    with connect(db, True) as con:
        data = json.loads(
            con.execute(
                "SELECT data FROM resumes WHERE id=?", (resume["id"],)
            ).fetchone()[0]
        )
        data.update(layout_version=3, sections=manual, sections_edited=True)
        con.execute(
            "UPDATE resumes SET data=? WHERE id=?", (json.dumps(data), resume["id"])
        )
    assert client.get(url).json()["sections"] == manual
    with connect(db, True) as con:
        data = json.loads(
            con.execute(
                "SELECT data FROM resumes WHERE id=?", (resume["id"],)
            ).fetchone()[0]
        )
        data["layout_version"] = 2
        data.pop("sections_edited", None)
        con.execute(
            "UPDATE resumes SET data=? WHERE id=?", (json.dumps(data), resume["id"])
        )
    assert client.get(url).json()["sections"] == manual
