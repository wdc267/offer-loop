"""Knowledge documents have independent byte, page and extraction limits."""

import io
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from offerloop.app import create_app


def test_ten_mib_text_and_over_limit(tmp_path):
    """Accept an actual ten-MiB upload and reject bytes beyond the boundary."""
    client = TestClient(create_app(tmp_path / "large.db"))
    body = b"Python reference\n" + b" " * (10 * 1024**2 - 17)
    assert len(body) == 10 * 1024**2
    result = client.post("/api/documents?filename=large.txt", content=body)
    assert result.status_code == 200
    assert (
        client.post(
            "/api/documents?filename=too-large.txt", content=body + b"x"
        ).status_code
        == 413
    )


def test_long_pdf_is_supported_and_encryption_is_explicit(tmp_path):
    """Support reference books beyond the resume twenty-page cap."""
    client = TestClient(create_app(tmp_path / "pdf.db"))
    writer = PdfWriter()
    for _ in range(25):
        writer.add_blank_page(width=300, height=300)
    from pypdf.generic import NameObject, DictionaryObject, DecodedStreamObject

    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    writer.pages[0][NameObject("/Resources")] = DictionaryObject(
        {
            NameObject("/Font"): DictionaryObject(
                {NameObject("/F1"): writer._add_object(font)}
            )
        }
    )
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 12 Tf 10 200 Td (Java knowledge book) Tj ET")
    writer.pages[0][NameObject("/Contents")] = writer._add_object(stream)
    data = io.BytesIO()
    writer.write(data)
    assert (
        client.post(
            "/api/documents?filename=book.pdf", content=data.getvalue()
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/resumes?filename=resume.pdf", content=data.getvalue()
        ).status_code
        == 422
    )
    writer.encrypt("fixture")
    data = io.BytesIO()
    writer.write(data)
    result = client.post("/api/documents?filename=locked.pdf", content=data.getvalue())
    assert "加密" in result.json()["detail"]
