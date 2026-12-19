"""Editable fact dossier, saved and confirmed as one interview fact set."""

import json
from uuid import UUID, uuid4
from typing import Literal
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from offerloop.domains.resumes.resumes import MAX_FACT, get_resume
from offerloop.domains.resumes.resume_fields import extract_fields
from offerloop.infrastructure.storage import connect


class FactRecord(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    kind: Literal["education", "work", "project", "skills", "other"]
    title: str = Field(min_length=1, max_length=100)
    text: str = Field(min_length=1, max_length=60000)
    confirmed: bool = False
    source_section: int | None = Field(default=None, ge=0)
    organization: str | None = Field(default=None, max_length=150)
    role: str | None = Field(default=None, max_length=100)
    start_date: str | None = Field(default=None, max_length=20)
    end_date: str | None = Field(default=None, max_length=20)
    technologies: list[str] = Field(default_factory=list, max_length=40)


class DossierEdit(BaseModel):
    resume_revision: int = Field(ge=0)
    revision: int = Field(ge=0)
    records: list[FactRecord] = Field(max_length=100)


def kind_for(title):
    """根据记录标题猜出稳定的档案类别。

    参数：
        title: 档案记录标题。
    返回值：education、work、project、skills 或 other。
    """
    for marker, kind in (
        ("教育", "education"),
        ("工作", "work"),
        ("实习", "work"),
        ("项目", "project"),
        ("技能", "skills"),
    ):
        if marker in title:
            return kind
    return "other"


def compose_fact(records):
    """把全部档案记录及结构化字段合并为一份面试经历。

    参数：
        records: 档案记录字典列表，每项包含标题、正文及可选结构化字段。
    返回值：按记录顺序拼接、含字段标签的经历文本。
    异常：
        ValueError: 档案为空、记录缺少标题或正文，或合并后超过 MAX_FACT 字。
    """
    if not records:
        raise ValueError("至少保留一条档案记录。")
    blocks = []
    for index, record in enumerate(records, start=1):
        title = (record.get("title") or "").strip()
        text = (record.get("text") or "").strip()
        if not title or not text:
            raise ValueError(f"第 {index} 条记录需填写档案标题和档案内容。")
        details = []
        for key, label in (
            ("organization", "组织"),
            ("role", "角色"),
        ):
            value = (record.get(key) or "").strip()
            if value:
                details.append(f"{label}：{value}")
        start = (record.get("start_date") or "").strip()
        end = (record.get("end_date") or "").strip()
        if start or end:
            details.append("时间：" + " - ".join(item for item in (start, end) if item))
        technologies = [
            str(item).strip()
            for item in record.get("technologies") or []
            if str(item).strip()
        ]
        if technologies:
            details.append("技术：" + "、".join(technologies))
        lines = [f"【{title}】"]
        if details:
            lines.append("；".join(details))
        lines.append(text)
        blocks.append("\n".join(lines))
    fact = "\n\n".join(blocks)
    if len(fact) > MAX_FACT:
        raise ValueError(f"全部档案合并后超过 {MAX_FACT} 字，请精简后再保存。")
    return fact


def fill_missing(value, resume):
    """补全旧档案的缺失字段，并把自动生成的旧标题同步为“个人信息”。

    参数：
        value: 已保存的档案字典，会被就地规范化。
        resume: 当前简历字典，提供原文分段。
    返回值：None；直接补全缺失字段与旧默认标题，不覆盖已有值或人工标题。
    """
    sections = resume["sections"]
    for record in value.get("records", []):
        record.setdefault("organization", None)
        record.setdefault("role", None)
        record.setdefault("start_date", None)
        record.setdefault("end_date", None)
        record.setdefault("technologies", [])
        index = record.get("source_section")
        section = (
            sections[index]
            if isinstance(index, int) and 0 <= index < len(sections)
            else None
        )
        if (
            section
            and record.get("title") == "简历正文"
            and section.get("title") == "个人信息"
        ):
            record["title"] = "个人信息"
        if record.get("confirmed") or section is None:
            continue
        extracted = extract_fields(
            section["title"],
            record.get("kind") or kind_for(section["title"]),
            section["text"],
        )
        for key in ("organization", "role", "start_date", "end_date"):
            if record.get(key) is None:
                record[key] = extracted[key]
        if not record.get("technologies"):
            record["technologies"] = extracted["technologies"]


def dossier_routes(db):
    """创建结构化经历档案的读取、整档保存与确认记录接口。

    参数：
        db: SQLite 数据库路径。
    返回值：挂载在 /api/resumes 下的 APIRouter。
    """
    with connect(db) as con:
        con.execute(
            "CREATE TABLE IF NOT EXISTS dossiers(id TEXT PRIMARY KEY,data TEXT NOT NULL)"
        )
    routes = APIRouter(prefix="/api/resumes")

    def read(con, rid):
        """读取简历对应档案，必要时从原文分段初始化并补齐旧字段。

        参数：
            con: 已打开的数据库连接。
            rid: 简历 UUID。
        返回值：二元组，第一项为带 stale 标记的档案字典，第二项为简历字典。
        异常：
            HTTPException: 简历不存在时返回 404。
        """
        resume = get_resume(con, rid)
        row = con.execute(
            "SELECT data FROM dossiers WHERE id=?", (str(rid),)
        ).fetchone()
        if row:
            value = json.loads(row[0])
            fill_missing(value, resume)
        else:
            value = {
                "resume_revision": resume["revision"],
                "revision": 0,
                "records": [
                    {
                        "id": str(uuid4()),
                        "kind": kind_for(p["title"]),
                        "title": p["title"],
                        "text": p["text"],
                        "confirmed": False,
                        "source_section": i,
                        **extract_fields(p["title"], kind_for(p["title"]), p["text"]),
                    }
                    for i, p in enumerate(resume["sections"])
                ],
            }
        value["stale"] = value["resume_revision"] != resume["revision"]
        return value, resume

    @routes.get("/{rid}/dossier")
    def get(rid: UUID):
        """读取指定简历的结构化经历档案。

        参数：
            rid: 简历 UUID。
        返回值：档案字典，含 revision、resume_revision、stale 和 records。
        """
        with connect(db) as con:
            value, _ = read(con, rid)
        return value

    @routes.put("/{rid}/dossier")
    def save(rid: UUID, request: DossierEdit):
        """校验并保存整份档案，一键确认全部记录并更新简历的面试经历。

        参数：
            rid: 简历 UUID。
            request: 含档案版本、简历版本和完整记录列表的保存请求。
        返回值：更新后的档案字典；records 全部标记为已确认。
        异常：
            HTTPException: 记录无效、内容超限返回 422；版本过期返回 409。
        """
        result = request.model_dump(mode="json")
        records = result["records"]
        if not records:
            raise HTTPException(422, "至少保留一条档案记录。")
        for index, record in enumerate(records, start=1):
            record["title"] = record["title"].strip()
            record["text"] = record["text"].strip()
            record["confirmed"] = True
            if not record["title"] or not record["text"]:
                raise HTTPException(422, f"第 {index} 条记录需填写档案标题和档案内容。")
        if sum(len(r["text"]) for r in records) > 60000 or len(
            {r["id"] for r in records}
        ) != len(records):
            raise HTTPException(422, "档案内容超限或记录 ID 重复")
        try:
            fact = compose_fact(records)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        with connect(db, True) as con:
            value, resume = read(con, rid)
            if (
                request.revision != value["revision"]
                or request.resume_revision != resume["revision"]
            ):
                raise HTTPException(409, "简历或档案已更新，请重新读取并核对")
            if any(
                r["source_section"] is not None
                and r["source_section"] >= len(resume["sections"])
                for r in records
            ):
                raise HTTPException(422, "原文分段不存在")
            resume.update(fact=fact, confirmed=True, revision=resume["revision"] + 1)
            con.execute(
                "UPDATE resumes SET data=? WHERE id=?",
                (json.dumps(resume, ensure_ascii=False), str(rid)),
            )
            con.execute(
                "INSERT INTO resume_versions VALUES(?,?,?)",
                (
                    str(rid),
                    resume["revision"],
                    json.dumps(resume, ensure_ascii=False),
                ),
            )
            result["revision"] += 1
            result["resume_revision"] = resume["revision"]
            payload = json.dumps(result, ensure_ascii=False)
            if con.execute("SELECT 1 FROM dossiers WHERE id=?", (str(rid),)).fetchone():
                con.execute(
                    "UPDATE dossiers SET data=? WHERE id=?", (payload, str(rid))
                )
            else:
                con.execute("INSERT INTO dossiers VALUES(?,?)", (str(rid), payload))
        return {**result, "stale": False}

    @routes.get("/{rid}/facts")
    def confirmed_facts(rid: UUID):
        """读取当前未过期档案中已保存确认的记录。

        参数：
            rid: 简历 UUID。
        返回值：含档案 revision、stale 与已确认 records 的字典；过期时 records 为空。
        """
        with connect(db) as con:
            value, _ = read(con, rid)
        return {
            "revision": value["revision"],
            "stale": value["stale"],
            "records": [r for r in value["records"] if r["confirmed"]]
            if not value["stale"]
            else [],
        }

    return routes
