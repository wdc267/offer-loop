"""Resume limit, parser failure, layout snapshot and section edge cases."""

import io
import zipfile
from types import SimpleNamespace
from uuid import uuid4

import pytest
from docx import Document
from fastapi.testclient import TestClient

from offerloop.app import create_app
from offerloop.domains.resumes.resumes import (
    MAX_TEXT,
    extract,
    parse,
    sections_v2,
)
from offerloop.infrastructure.storage import connect


def test_resume_confirm_section_bounds_and_layout_snapshot(tmp_path):
    """Invalid sections are rejected and confirmations keep immutable revisions."""
    db = tmp_path / "resume-layout.db"
    client = TestClient(create_app(db))
    uploaded = client.post(
        "/api/resumes",
        params={"filename": "resume.md"},
        content="项目经历：负责接口开发\n".encode(),
    ).json()
    bad_section = client.post(
        "/api/resumes/" + uploaded["id"] + "/confirm",
        json={
            "revision": uploaded["revision"],
            "fact": "负责接口开发",
            "confirmed": True,
            "section": 9,
        },
    )
    assert bad_section.status_code == 422
    confirmed = client.post(
        "/api/resumes/" + uploaded["id"] + "/confirm",
        json={
            "revision": uploaded["revision"],
            "fact": "负责接口开发",
            "confirmed": True,
            "section": 0,
        },
    )
    assert confirmed.status_code == 200
    versions = client.get("/api/resumes/" + uploaded["id"] + "/versions").json()
    assert len(versions) == 1
    assert versions[0]["fact"] == "负责接口开发"

    with connect(db, True) as con:
        for index in range(30):
            con.execute(
                "INSERT INTO resumes VALUES(?,?,?)",
                (str(uuid4()), '{"id":"legacy"}', b"raw"),
            )
    capped = client.post(
        "/api/resumes",
        params={"filename": "extra.md"},
        content="项目经历：新增内容".encode(),
    )
    assert capped.status_code == 409


def test_resume_extract_and_parse_failures(monkeypatch):
    """Subprocess, empty knowledge text and size limits fail with explicit messages."""
    monkeypatch.setattr(
        "offerloop.domains.resumes.resumes.subprocess.run",
        lambda *a, **k: SimpleNamespace(returncode=1, stdout=b"not-json"),
    )
    with pytest.raises(ValueError, match="文件无法解析"):
        extract(".txt", b"content")
    monkeypatch.setattr(
        "offerloop.domains.resumes.resumes.subprocess.run",
        lambda *a, **k: SimpleNamespace(returncode=0, stdout=b'{"text":"   "}'),
    )
    with pytest.raises(ValueError, match="资料未提取到文字"):
        extract(".txt", b"content", kind="knowledge")
    with pytest.raises(ValueError, match="未提取到文字"):
        extract(".txt", b"content")

    class FakePage:
        """Page returning a fixed oversized text block."""

        def __init__(self, size):
            """Store number of characters to emit."""
            self.size = size

        def extract_text(self):
            """Return repeated text for the page."""
            return "A" * self.size

    class FakeReader:
        """PDF reader double exposing four oversized pages."""

        is_encrypted = False
        pages = [FakePage(16000) for _ in range(4)]

        def __init__(self, stream):
            """Accept the in-memory PDF stream."""

    monkeypatch.setattr("pypdf.PdfReader", FakeReader)
    with pytest.raises(ValueError, match="提取文字超过"):
        parse(".pdf", b"pdf")

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for index in range(201):
            archive.writestr(f"{index}.txt", "x")
    with pytest.raises(ValueError, match="zip_limit"):
        parse(".docx", buffer.getvalue())

    document = Document()
    document.add_paragraph("A" * (MAX_TEXT + 1))
    saved = io.BytesIO()
    document.save(saved)
    with pytest.raises(ValueError, match="提取文字超过"):
        parse(".docx", saved.getvalue())


def test_resume_section_parser_branches():
    """Section splitting handles empty headings, skill inline matches and blank lines."""
    assert sections_v2("项目经历\n数据库：熟悉 SQL")[0]["title"] == "专业技能"
    assert sections_v2("项目经历\n\n负责接口")[0]["text"] == "负责接口"
    assert sections_v2("项目经历") == []
