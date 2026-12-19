"""Structured field extraction and legacy dossier fill regression tests."""

import json
from uuid import uuid4

from fastapi.testclient import TestClient

from offerloop.app import create_app
from offerloop.domains.resumes.dossier import kind_for
from offerloop.domains.resumes.resume_fields import extract_fields
from offerloop.infrastructure.storage import connect


def test_extract_fields_reads_explicit_resume_information():
    """明确写出的学校、专业、任职日期、技术栈和技能会被提取。"""
    education = extract_fields(
        "教育经历", "education", "示例大学 计算机专业 2020.09 - 2024.06\n本科"
    )
    assert education["organization"] == "示例大学"
    assert education["role"] == "计算机专业"
    assert education["start_date"] == "2020.09"
    assert education["end_date"] == "2024.06"

    work = extract_fields(
        "工作经历",
        "work",
        "公司名称：示例科技有限公司\n岗位：后端开发\n2023.07 - 2024.01\n负责接口开发。",
    )
    assert work["organization"] == "示例科技有限公司"
    assert work["role"] == "后端开发"
    assert (work["start_date"], work["end_date"]) == ("2023.07", "2024.01")

    project = extract_fields(
        "项目一",
        "project",
        "项目名称：面试系统\n技术栈：Python、FastAPI，熟悉 Docker\n完成接口与检索。",
    )
    assert project["organization"] == "面试系统"
    assert project["technologies"] == ["Python", "FastAPI", "Docker"]

    skills = extract_fields(
        "专业技能", "skills", "编程语言：熟悉 Python、Java\n数据库：了解 MySQL \n"
    )
    assert skills["technologies"] == ["Python", "Java", "MySQL"]
    assert skills["organization"] is None and skills["role"] is None


def test_extract_fields_leaves_unknown_values_empty():
    """描述性文字不会被猜测成公司、角色或日期，未写明的字段保持为空。"""
    fields = extract_fields(
        "项目经历", "project", "完成了一个内部工具，效果不错，负责主要开发工作。"
    )
    assert fields == {
        "organization": None,
        "role": None,
        "start_date": None,
        "end_date": None,
        "technologies": [],
    }


def test_dossier_get_fills_legacy_unconfirmed_records_only(tmp_path):
    """旧档案只在未确认记录上补齐缺失字段，已有值和已确认记录保持不变。"""
    db = tmp_path / "legacy-dossier.db"
    client = TestClient(create_app(db))
    resume = client.post(
        "/api/resumes?filename=facts.txt",
        content=(
            "教育经历\n示例大学 计算机专业 2020.09 - 2024.06\n"
            "项目经历\n项目名称：面试系统\n技术栈：Python\n完成接口。"
        ).encode(),
    ).json()
    sections = resume["sections"]
    assert len(sections) == 2
    records = [
        {
            "id": str(uuid4()),
            "kind": kind_for(section["title"]),
            "title": section["title"],
            "text": section["text"],
            "confirmed": index == 1,
            "source_section": index,
        }
        for index, section in enumerate(sections)
    ]
    records[0]["role"] = "人工填写的角色"
    with connect(db, True) as con:
        con.execute(
            "INSERT INTO dossiers VALUES(?,?)",
            (
                resume["id"],
                json.dumps(
                    {
                        "resume_revision": resume["revision"],
                        "revision": 1,
                        "records": records,
                    },
                    ensure_ascii=False,
                ),
            ),
        )
    loaded = client.get("/api/resumes/" + resume["id"] + "/dossier").json()
    first, second = loaded["records"]
    assert first["organization"] == "示例大学"
    assert first["role"] == "人工填写的角色"
    assert (first["start_date"], first["end_date"]) == ("2020.09", "2024.06")
    assert second["organization"] is None
    assert second["technologies"] == []


def test_dossier_get_migrates_legacy_personal_info_title(tmp_path):
    """旧自动分段和旧档案的首个“简历正文”标题会同步为“个人信息”，人工标题保持不变。"""
    db = tmp_path / "legacy-title.db"
    client = TestClient(create_app(db))
    text = "姓名：李四\n电话：13800138000\n教育经历\n示例大学"
    resume = client.post(
        "/api/resumes?filename=legacy.txt", content=text.encode()
    ).json()
    assert [item["title"] for item in resume["sections"]] == ["个人信息", "教育经历"]
    old_sections = [
        {"title": "简历正文", "text": "姓名：李四\n电话：13800138000"},
        {"title": "教育经历", "text": "示例大学"},
    ]
    for version in (2, 3):
        with connect(db, True) as con:
            data = json.loads(
                con.execute(
                    "SELECT data FROM resumes WHERE id=?", (resume["id"],)
                ).fetchone()[0]
            )
            data.update(layout_version=version, sections=old_sections)
            con.execute(
                "UPDATE resumes SET data=? WHERE id=?",
                (json.dumps(data, ensure_ascii=False), resume["id"]),
            )
        assert (
            client.get("/api/resumes/" + resume["id"]).json()["sections"][0]["title"]
            == "个人信息"
        )
    records = [
        {
            "id": str(uuid4()),
            "kind": "other",
            "title": "简历正文",
            "text": old_sections[0]["text"],
            "confirmed": True,
            "source_section": 0,
        },
        {
            "id": str(uuid4()),
            "kind": "education",
            "title": "人工标题",
            "text": "示例大学",
            "confirmed": True,
            "source_section": 1,
        },
    ]
    with connect(db, True) as con:
        data = json.loads(
            con.execute(
                "SELECT data FROM resumes WHERE id=?", (resume["id"],)
            ).fetchone()[0]
        )
        data["layout_version"] = 3
        con.execute(
            "UPDATE resumes SET data=? WHERE id=?",
            (json.dumps(data, ensure_ascii=False), resume["id"]),
        )
        con.execute(
            "INSERT INTO dossiers VALUES(?,?)",
            (
                resume["id"],
                json.dumps(
                    {
                        "resume_revision": resume["revision"],
                        "revision": 1,
                        "records": records,
                    },
                    ensure_ascii=False,
                ),
            ),
        )
    loaded = client.get("/api/resumes/" + resume["id"] + "/dossier").json()
    assert loaded["records"][0]["title"] == "个人信息"
    assert loaded["records"][1]["title"] == "人工标题"
