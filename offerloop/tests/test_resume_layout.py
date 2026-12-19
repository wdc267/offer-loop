"""Regression coverage for mixed project and skills extraction."""

from fastapi.testclient import TestClient
from offerloop.app import create_app


def test_projects_skills_and_generated_layout(tmp_path):
    """Split dated project headers and keep the section replacement endpoint removed."""
    client = TestClient(create_app(tmp_path / "layout.db"))
    text = "项目经历\n项目甲 AI 应用 · 个人项目 2026.10 - 至今\n技术栈：Python\n完成接口。\n项目乙 全栈开发 2026.06 - 至今\n完成检索。\n专业技能描述\nJava 后端：熟悉 Spring Boot\n数据库：熟悉 MySQL"
    result = client.post(
        "/api/resumes?filename=resume.txt", content=text.encode()
    ).json()
    assert [x["title"] for x in result["sections"]] == ["项目一", "项目二", "专业技能"]
    assert "Java 后端" not in result["sections"][1]["text"]
    url = "/api/resumes/" + result["id"]
    edits = [
        {"title": "项目一 · 接口项目", "text": "我实际负责接口。"},
        {"title": "专业技能", "text": "Python"},
    ]
    removed = client.put(url + "/sections", json={"revision": 0, "sections": edits})
    assert removed.status_code in (404, 405)
    assert result["text"] == text
    assert not result["confirmed"]


def test_missing_skills_heading():
    """Recognize a skill-description run without swallowing project technology lines."""
    from offerloop.domains.resumes.resumes import sections

    parts = sections(
        "项目经历\n项目甲 2026.10 - 至今\n技术栈：Python\n我完成接口。\nJava 后端：熟悉 Java 集合\n数据库：熟练掌握 MySQL"
    )
    assert parts[0]["title"] == "项目一"
    assert "技术栈" in parts[0]["text"]
    assert parts[1]["title"] == "专业技能"


def test_resume_analysis_improvements(tmp_path):
    """Ground advice in confirmed resume evidence and the target JD."""
    client = TestClient(create_app(tmp_path / "analysis.db"))
    result = client.post(
        "/api/analysis",
        json={
            "fact": "熟悉 Python，参与项目开发。",
            "jd": "要求 Python、Redis",
            "role": "后端开发",
            "confirmed": True,
        },
    ).json()
    assert any("Redis" in item["title"] for item in result["improvements"])
    assert any(item["evidence"] for item in result["improvements"])
    assert all(item["action"] for item in result["improvements"])


def test_edited_identity_stays_local(tmp_path):
    """Include newly corrected identity labels in the local privacy context."""
    from offerloop.runtime.privacy import private_terms, anonymize

    db = tmp_path / "privacy.db"
    client = TestClient(create_app(db))
    resume = client.post(
        "/api/resumes?filename=sample.txt",
        content="个人信息\n姓名：李四\n项目经历\n接口项目".encode(),
    ).json()
    assert resume["sections"]
    clean, _ = anonymize({"fact": "李四负责接口"}, private_terms(db))
    assert "李四" not in clean["fact"]


def test_personal_info_heading_and_privacy_names():
    """首个基础信息分段使用“个人信息”标题，且该标题不会被识别成人名。"""
    from offerloop.domains.resumes.resumes import sections_v2
    from offerloop.runtime.privacy import names_in

    plain = sections_v2("姓名：李四\n电话：13800138000\n教育经历\n示例大学")
    assert [item["title"] for item in plain] == ["个人信息", "教育经历"]
    explicit = sections_v2("个人信息\n姓名：李四\n教育经历\n示例大学")
    assert [item["title"] for item in explicit] == ["个人信息", "教育经历"]
    assert "个人信息" not in explicit[0]["text"]
    assert names_in("个人信息\n姓名：李四") == {"李四"}
