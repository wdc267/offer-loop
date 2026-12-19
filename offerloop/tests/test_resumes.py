"""Exercise uploaded synthetic resumes through the HTTP boundary."""

import io
from uuid import uuid4

import pytest
from docx import Document
from fastapi.testclient import TestClient
from pypdf import PdfWriter

from offerloop.app import create_app


def test_upload_confirm_and_interview(tmp_path):
    """Confirmed edits survive restarts and become immutable interview facts."""
    db = tmp_path / "resume.db"
    client = TestClient(create_app(db))
    response = client.post(
        "/api/resumes?filename=resume.md",
        content="项目经历\n检索项目：我负责 BM25。\n技能\nPython".encode(),
    )
    assert response.status_code == 201
    resume = response.json()
    assert resume["confirmed"] is False
    assert len(resume["sections"]) == 2
    url = "/api/resumes/" + resume["id"]
    assert (
        client.post(
            "/api/sessions",
            json={
                "fact": "伪造文本",
                "jd": "检索",
                "confirmed": True,
                "resume_id": resume["id"],
            },
        ).status_code
        == 409
    )
    confirmed = client.post(
        url + "/confirm",
        json={"revision": 0, "fact": "检索项目：我负责 BM25 评测。", "confirmed": True},
    )
    assert confirmed.is_success
    assert (
        client.post(
            url + "/confirm", json={"revision": 0, "fact": "旧稿", "confirmed": True}
        ).status_code
        == 409
    )
    client = TestClient(create_app(db))
    assert client.get(url).json()["fact"] == "检索项目：我负责 BM25 评测。"
    started = client.post(
        "/api/sessions",
        json={
            "fact": "被替换的正文",
            "jd": "检索",
            "confirmed": True,
            "resume_id": resume["id"],
            "resume_revision": 1,
        },
    )
    assert started.status_code == 201
    from offerloop.infrastructure.storage import connect, load

    with connect(db) as con:
        state = load(con, started.json()["id"])
    assert state["fact"] == "检索项目：我负责 BM25 评测。"
    assert (
        client.post(
            "/api/sessions",
            json={
                "fact": "文本",
                "jd": "检索",
                "confirmed": True,
                "resume_id": resume["id"],
                "resume_revision": 0,
            },
        ).status_code
        == 409
    )
    assert client.get("/api/resumes/" + str(uuid4())).status_code == 404
    assert (
        client.post(
            url + "/confirm", json={"revision": 1, "fact": " ", "confirmed": True}
        ).status_code
        == 422
    )
    assert (
        client.post(
            url + "/confirm", json={"revision": 1, "fact": "正文", "confirmed": False}
        ).status_code
        == 422
    )


@pytest.mark.parametrize(
    "filename,body,code",
    [
        ("a.exe", b"x", 415),
        ("../a.md", b"x", 422),
        ("a.txt", b"", 422),
        ("a.txt", b"\xff\xfe\x00", 422),
        ("a.txt", b"x" * (2 * 1024 * 1024 + 1), 413),
        ("a.pdf", b"broken", 422),
        ("a.docx", b"broken", 422),
        ("a.png", b"broken", 422),
        ("a.jpg", b"broken", 422),
        ("a.png", b"\x89PNG\r\n\x1a\n", 422),
        ("a.txt", b" " * 40, 422),
    ],
)
def test_reject_files(tmp_path, filename, body, code):
    """Reject unsupported, malformed and oversized input with a usable message."""
    client = TestClient(create_app(tmp_path / "files.db"))
    response = client.post("/api/resumes", params={"filename": filename}, content=body)
    assert response.status_code == code
    assert isinstance(response.json()["detail"], str)


def test_png_resume_upload_accepts_extension(tmp_path, monkeypatch):
    """PNG 和 JPEG 简历通过上传接口进入解析并保存分段。"""
    import io
    from PIL import Image

    client = TestClient(create_app(tmp_path / "image.db"))
    seen = []
    monkeypatch.setattr(
        "offerloop.domains.resumes.resumes.extract",
        lambda extension, raw, kind="resume": seen.append((extension, kind))
        or "项目经历\n我负责 Python 接口开发。",
    )
    for name, fmt in (("a.png", "PNG"), ("b.jpeg", "JPEG"), ("c.jpg", "JPEG")):
        raw = io.BytesIO()
        Image.new("RGB", (20, 20), "white").save(raw, format=fmt)
        result = client.post(
            "/api/resumes", params={"filename": name}, content=raw.getvalue()
        )
        assert result.status_code == 201
        assert "Python" in result.json()["text"]
    assert seen == [(".png", "resume"), (".jpeg", "resume"), (".jpg", "resume")]


def test_docx_and_scan(tmp_path):
    """Extract paragraphs from DOCX and identify PDFs without readable text."""
    client = TestClient(create_app(tmp_path / "formats.db"))
    stream = io.BytesIO()
    doc = Document()
    doc.add_paragraph("项目经历")
    doc.add_paragraph("我用 Python 完成检索项目。")
    doc.save(stream)
    result = client.post("/api/resumes?filename=a.docx", content=stream.getvalue())
    assert result.status_code == 201
    assert "Python" in result.json()["text"]
    pdf = PdfWriter()
    pdf.add_blank_page(width=300, height=300)
    stream = io.BytesIO()
    pdf.write(stream)
    result = client.post("/api/resumes?filename=scan.pdf", content=stream.getvalue())
    assert result.status_code == 422
    assert "扫描" in result.json()["detail"]


def test_pdf_text_and_limits(tmp_path):
    """Verify actual PDF text extraction and reject excessive pages."""
    from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject

    client = TestClient(create_app(tmp_path / "pdf.db"))
    writer = PdfWriter()
    page = writer.add_blank_page(width=300, height=300)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {
            NameObject("/Font"): DictionaryObject(
                {NameObject("/F1"): writer._add_object(font)}
            )
        }
    )
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 12 Tf 10 200 Td (Python BM25 project) Tj ET")
    page[NameObject("/Contents")] = writer._add_object(stream)
    output = io.BytesIO()
    writer.write(output)
    result = client.post("/api/resumes?filename=text.pdf", content=output.getvalue())
    assert result.status_code == 201
    assert "Python BM25" in result.json()["text"]
    for _ in range(20):
        writer.add_blank_page(width=300, height=300)
    output = io.BytesIO()
    writer.write(output)
    assert (
        client.post(
            "/api/resumes?filename=long.pdf", content=output.getvalue()
        ).status_code
        == 422
    )


def test_timeout_manual_and_unchanged_confirmation(tmp_path, monkeypatch):
    """A failed reupload preserves the earlier document; manual input still works."""
    import subprocess
    from offerloop.domains.resumes.resumes import extract

    client = TestClient(create_app(tmp_path / "timeout.db"))
    original = client.post(
        "/api/resumes?filename=a.txt", content="原始经历".encode()
    ).json()
    monkeypatch.setattr(
        "offerloop.domains.resumes.resumes.subprocess.run",
        lambda *a, **k: (_ for _ in ()).throw(subprocess.TimeoutExpired("parse", 8)),
    )
    with pytest.raises(ValueError, match="超时"):
        extract(".txt", b"x")
    assert client.post("/api/resumes?filename=b.txt", content=b"x").status_code == 422
    assert client.get("/api/resumes/" + original["id"]).json() == original
    assert (
        client.post(
            "/api/sessions", json={"confirmed": True, "fact": "手动输入", "jd": "开发"}
        ).status_code
        == 201
    )


def test_original_file_view_and_download(tmp_path):
    """简历原始文件可按原样内联预览、附件下载，并带有安全响应头。"""
    from offerloop.domains.resumes.resumes import original_disposition
    from offerloop.infrastructure.storage import connect

    db = tmp_path / "original.db"
    client = TestClient(create_app(db))
    raw = "项目经历\n我负责 Python 接口开发。".encode()
    uploaded = client.post("/api/resumes?filename=我的简历.md", content=raw)
    assert uploaded.status_code == 201
    rid = uploaded.json()["id"]
    base = "/api/resumes/" + rid + "/original"
    response = client.get(base)
    assert response.status_code == 200
    assert response.content == raw
    assert response.headers["content-type"].startswith("text/plain")
    assert response.headers["content-disposition"].startswith("inline;")
    assert "filename*=UTF-8''" in response.headers["content-disposition"]
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"] == "private, no-store"
    download = client.get(base, params={"download": "1"})
    assert download.status_code == 200
    assert download.content == raw
    assert download.headers["content-disposition"].startswith("attachment;")
    assert "filename*=UTF-8''" in download.headers["content-disposition"]
    assert client.get("/api/resumes/" + str(uuid4()) + "/original").status_code == 404
    with connect(db, True) as con:
        con.execute("UPDATE resumes SET original=? WHERE id=?", (b"", rid))
    missing = client.get(base)
    assert missing.status_code == 410
    assert "原始文件不可用" in missing.json()["detail"]
    header = original_disposition("a\r\nX-Injected: 1.pdf", False)
    assert "\r" not in header and "\n" not in header
