"""Parser coverage independent from the separately tested isolated HTTP process."""

import io
import pytest
from docx import Document
from pypdf import PdfWriter
from offerloop.domains.resumes.resumes import parse


def test_document_parsers_and_limits():
    assert parse(".txt", b"Python API") == "Python API"
    with pytest.raises(ValueError):
        parse(".txt", b"bad\x00text")
    doc = Document()
    doc.add_paragraph("Python project")
    doc.add_table(rows=1, cols=1).cell(0, 0).text = "API"
    raw = io.BytesIO()
    doc.save(raw)
    assert "API" in parse(".docx", raw.getvalue())
    pdf = PdfWriter()
    pdf.add_blank_page(width=100, height=100)
    raw = io.BytesIO()
    pdf.write(raw)
    assert not parse(".pdf", raw.getvalue()).strip()
    pdf.encrypt("synthetic")
    raw = io.BytesIO()
    pdf.write(raw)
    with pytest.raises(ValueError, match="加密"):
        parse(".pdf", raw.getvalue())
    pdf = PdfWriter()
    for _ in range(21):
        pdf.add_blank_page(width=100, height=100)
    raw = io.BytesIO()
    pdf.write(raw)
    with pytest.raises(ValueError, match="20"):
        parse(".pdf", raw.getvalue())
    assert len(parse(".pdf", raw.getvalue(), "knowledge").splitlines()) == 20


def _image_bytes(fmt, mode="RGB", size=(80, 60)):
    """生成指定格式的纯色测试图片字节。"""
    from PIL import Image

    raw = io.BytesIO()
    Image.new(mode, size, "white").save(raw, format=fmt)
    return raw.getvalue()


def test_image_parse_png_and_jpeg(monkeypatch):
    """PNG 与 JPEG 图片通过本地识别返回逐行文字。"""
    calls = []
    monkeypatch.setattr(
        "offerloop.domains.resumes.resumes.recognize",
        lambda pixels: calls.append(pixels.shape)
        or ["项目经历", "负责 Python 接口开发"],
    )
    png = _image_bytes("PNG")
    assert parse(".png", png) == "项目经历\n负责 Python 接口开发"
    assert parse(".JPG", _image_bytes("JPEG")) == "项目经历\n负责 Python 接口开发"
    assert calls[0] == (60, 80, 3)


def test_image_parse_transparent_and_mismatch(monkeypatch):
    """透明 PNG 转为白底 RGB，伪造扩展名、非简历用途与超像素图片被拒绝。"""
    monkeypatch.setattr(
        "offerloop.domains.resumes.resumes.recognize",
        lambda pixels: [str(pixels.shape)],
    )
    assert parse(".png", _image_bytes("PNG", "RGBA")) == "(60, 80, 3)"
    with pytest.raises(ValueError, match="扩展名"):
        parse(".png", _image_bytes("JPEG"))
    with pytest.raises(ValueError, match="图片损坏"):
        parse(".jpeg", b"not an image")
    with pytest.raises(ValueError, match="知识库"):
        parse(".png", _image_bytes("PNG"), "knowledge")
    monkeypatch.setattr("offerloop.domains.resumes.resumes.MAX_IMAGE_PIXELS", 100)
    with pytest.raises(ValueError, match="像素"):
        parse(".png", _image_bytes("PNG"))


def test_image_parse_empty_and_timeout(monkeypatch):
    """未识别出文字时返回空串，图片识别超时给出裁剪或手动粘贴提示。"""
    import subprocess
    from offerloop.domains.resumes.resumes import extract

    monkeypatch.setattr(
        "offerloop.domains.resumes.resumes.recognize", lambda pixels: []
    )
    assert parse(".png", _image_bytes("PNG")) == ""
    monkeypatch.setattr(
        "offerloop.domains.resumes.resumes.subprocess.run",
        lambda *a, **k: (_ for _ in ()).throw(subprocess.TimeoutExpired("parse", 30)),
    )
    with pytest.raises(ValueError, match="图片识别超时"):
        extract(".png", b"x")
