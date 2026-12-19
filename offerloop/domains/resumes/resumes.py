"""Bounded local file extraction and user-confirmed resume persistence."""

import io
import json
import re
import subprocess
import sys
import zipfile
from pathlib import Path
from urllib.parse import quote
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field, StringConstraints
from typing import Annotated, Literal
from starlette.concurrency import run_in_threadpool

from offerloop.infrastructure.storage import connect
from offerloop.runtime.privacy import names_in
from offerloop.domains.resumes.resume_layout import repair_skill_overflow

MAX_BYTES = 2 * 1024 * 1024
MAX_TEXT = 60000
MAX_FACT = 20000
RESUME_LAYOUT_VERSION = 5
MAX_IMAGE_PIXELS = 40_000_000
IMAGE_FORMATS = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG"}
ORIGINAL_MIME = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".txt": "text/plain; charset=utf-8",
    ".md": "text/plain; charset=utf-8",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}


def original_disposition(filename, download):
    """生成安全的 Content-Disposition 头，避免文件名换行注入。

    参数：
        filename: 上传时记录的文件名。
        download: 为 True 时按附件下载，否则按内联预览。
    返回值：
        含 ASCII 回退名和 RFC 5987 编码文件名的头字符串。
    """
    kind = "attachment" if download else "inline"
    clean = re.sub(r"[\r\n\x00]", "", str(filename or "resume"))
    name = Path(clean).name or "resume"
    extension = Path(name).suffix.lower()
    ascii_name = re.sub(r"[^A-Za-z0-9._-]", "_", name) or ("resume" + extension)
    return f"{kind}; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name, safe='')}"


SECTION_HEADING = re.compile(
    r"(个人信息|教育背景|教育经历|项目经历|项目经验|实习经历|工作经历|专业技能描述|专业技能|技能描述|技能|技能清单)(?:[：:](.*))?"
)
LIST_LINE = re.compile(r"^(?:[-*•●▪·]|\d+\s*[.、)）])")
LABEL_LINE = re.compile(r"^[^：:\n]{1,18}[：:]")
DATE_HEADER = re.compile(r"(?:20\d{2}[./年-]\d{1,2}.*(?:至今|20\d{2}))")
NEW_ITEM = re.compile(
    r"^(?:负责|参与|实现|设计|开发|构建|完成|编写|使用|基于|通过|独立|主导|协助|"
    r"项目名称|项目描述|项目职责|技术栈|工作内容|主要职责)"
)
SENTENCE_END = re.compile(r"[。！？!?；;：:]$")
META_LINE = re.compile(
    r"^(?:【[^】]+】|(?:组织|角色|时间|技术|姓名|电话|手机|手机号|联系电话|邮箱|电子邮箱|出生日期|生日|地址|现居地址|求职意向)[：:])"
)


def _is_ascii_alnum(character):
    """判断单个字符是否为英文字母或数字。

    参数：
        character: 待判断的单个字符。
    返回值：
        是 ASCII 字母或数字时返回 True，否则返回 False。
    """
    return bool(character) and bool(re.match(r"[A-Za-z0-9]", character))


def _is_cjk(character):
    """判断单个字符是否为常用中文字符。

    参数：
        character: 待判断的单个字符。
    返回值：
        是中文字符时返回 True，否则返回 False。
    """
    return bool(character) and "\u4e00" <= character <= "\u9fff"


def _join_wrapped(previous, current):
    """把被硬换行拆开的两行按中英文边界拼回一行。

    参数：
        previous: 上一行文本。
        current: 当前续行文本。
    返回值：
        合并后的文本；英文连字符断词会去掉行尾连字符，中英文之间保留空格。
    """
    if re.search(r"[A-Za-z]-$", previous) and re.match(r"[a-z]", current):
        return previous[:-1] + current
    last, first = previous[-1], current[0]
    if (_is_ascii_alnum(last) and (_is_ascii_alnum(first) or _is_cjk(first))) or (
        _is_cjk(last) and _is_ascii_alnum(first)
    ):
        return previous + " " + current
    if last in ",;:" and _is_ascii_alnum(previous[-2] if len(previous) > 1 else ""):
        return previous + " " + current
    return previous + current


def _should_join(previous, current):
    """判断当前行是否更像上一行被排版硬换行拆出的续行。

    参数：
        previous: 已整理出的上一行。
        current: 待判断的下一行。
    返回值：
        只在两行都不是标题、列表项、字段标签或日期项目头，且上一行未结束时返回 True。
    """
    if not previous or not current:
        return False
    if SECTION_HEADING.fullmatch(previous) or SECTION_HEADING.fullmatch(current):
        return False
    if META_LINE.match(previous) or META_LINE.match(current):
        return False
    if LIST_LINE.match(previous) or LIST_LINE.match(current):
        return False
    if DATE_HEADER.search(previous) or DATE_HEADER.search(current):
        return False
    if SENTENCE_END.search(previous):
        return False
    if LABEL_LINE.match(current) or NEW_ITEM.match(current):
        return False
    if LABEL_LINE.match(previous):
        value = re.split(r"[：:]", previous, maxsplit=1)[1]
        has_verb = re.search(
            r"(?:使用|具备|熟悉|掌握|负责|通过|基于|实现|设计|开发|参与|完成|优化|构建|部署|维护)",
            value,
        )
        return bool(has_verb) and (
            len(previous) >= 12 or previous.endswith(("，", ",", "、"))
        )
    return len(previous) >= 16 or previous.endswith(("，", ",", "、", "-", "—"))


def reflow_lines(text):
    """保守合并 PDF、DOCX、OCR 提取产生的排版硬换行。

    参数：
        text: 原始提取文本。
    返回值：
        逐行整理后的文本；标题、日期项目头、字段标签、列表项和短标签行保持独立，
        续行按中英文边界拼接，避免把正常条目误合并。
    """
    result = []
    for raw in (text or "").splitlines():
        line = raw.strip().strip("#").strip()
        if not line:
            result.append("")
            continue
        if result and result[-1] and _should_join(result[-1], line):
            result[-1] = _join_wrapped(result[-1], line)
        else:
            result.append(line)
    return "\n".join(result)


def extract(extension, raw, kind="resume"):
    """Parse a bounded document in an isolated process with a bounded timeout."""
    if kind == "knowledge":
        timeout = 60
    elif extension.lower() in IMAGE_FORMATS:
        timeout = 30
    else:
        timeout = 8
    try:
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "offerloop.domains.resumes.resumes",
                extension,
                kind,
            ],
            input=raw,
            capture_output=True,
            timeout=timeout,
            cwd=Path(__file__).resolve().parents[3],
        )
        if result.returncode:
            try:
                reason = json.loads(result.stdout).get("error")
            except ValueError:
                reason = None
            raise ValueError(reason or "文件无法解析，请检查文件是否完整。")
        data = json.loads(result.stdout)
    except subprocess.TimeoutExpired:
        raise ValueError(
            "资料解析超过 60 秒，请拆分文件后重试。"
            if kind == "knowledge"
            else "图片识别超时，请裁剪后重试或手动粘贴经历。"
            if extension.lower() in IMAGE_FORMATS
            else "解析超时，请手动粘贴经历。"
        ) from None
    text = data["text"].strip()
    if not text:
        if kind == "knowledge":
            raise ValueError(
                "资料未提取到文字，可能是扫描 PDF，请先转换为带文本的文件。"
            )
        if extension.lower() in IMAGE_FORMATS:
            raise ValueError("图片未识别到文字，请上传更清晰的图片或手动粘贴经历。")
        raise ValueError(
            "未提取到文字，可能是扫描 PDF。请上传文本型文件或手动粘贴经历。"
        )
    return text


def image_lines(extension, raw):
    """Validate a PNG/JPEG image header and recognize its text locally."""
    from PIL import Image, ImageOps
    import numpy as np

    expected = IMAGE_FORMATS[extension.lower()]
    try:
        with Image.open(io.BytesIO(raw)) as img:
            if img.format != expected:
                raise ValueError("图片内容与扩展名不一致，请检查文件格式。")
            width, height = img.size
            if width <= 0 or height <= 0 or width * height > MAX_IMAGE_PIXELS:
                raise ValueError("图片尺寸超过像素上限，请缩小后重试。")
            img.load()
            img = ImageOps.exif_transpose(img)
            if img.mode in ("RGBA", "LA") or (
                img.mode == "P" and "transparency" in img.info
            ):
                background = Image.new("RGB", img.size, "white")
                rgba = img.convert("RGBA")
                background.paste(rgba, mask=rgba.split()[-1])
                img = background
            else:
                img = img.convert("RGB")
            pixels = np.array(img)
    except ValueError:
        raise
    except Exception:
        raise ValueError("图片损坏或格式无效，无法提取文字。") from None
    result = recognize(pixels)
    return "\n".join(result)


def recognize(pixels):
    """Return recognized text lines for an RGB image array."""
    from rapidocr_onnxruntime import RapidOCR

    rows, _ = RapidOCR()(pixels)
    return [
        str(item[1]).strip()
        for item in (rows or [])
        if len(item) > 1 and str(item[1]).strip()
    ]


def parse(extension, raw, kind="resume"):
    """Extract text only; never execute embedded objects or external links."""
    extension = extension.lower()
    max_text = 12_000_000 if kind == "knowledge" else MAX_TEXT
    if extension in IMAGE_FORMATS:
        if kind != "resume":
            raise ValueError("知识库文件暂不支持图片格式。")
        text = image_lines(extension, raw)
    elif extension in (".md", ".txt"):
        text = raw.decode("utf-8-sig")
        if "\x00" in text:
            raise ValueError("invalid_text")
    elif extension == ".pdf":
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(raw))
        if reader.is_encrypted:
            raise ValueError("PDF 已加密，请先提供未加密版本。")
        limit = 1000 if kind == "knowledge" else 20
        if len(reader.pages) > limit:
            raise ValueError(f"PDF 超过 {limit} 页上限，请拆分文件。")
        pages = []
        size = 0
        for page in reader.pages:
            item = page.extract_text() or ""
            size += len(item)
            if size > max_text:
                raise ValueError(f"提取文字超过 {max_text} 字符上限，请拆分文件。")
            pages.append(item)
        text = "\n".join(pages)
    else:
        from docx import Document

        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            entries = archive.infolist()
            if (
                len(entries) > 200
                or sum(item.file_size for item in entries) > 8 * MAX_BYTES
            ):
                raise ValueError("zip_limit")
        document = Document(io.BytesIO(raw))
        blocks = [paragraph.text for paragraph in document.paragraphs]
        blocks.extend(
            " | ".join(cell.text for cell in row.cells)
            for table in document.tables
            for row in table.rows
        )
        text = "\n".join(blocks)
    if len(text) > max_text:
        raise ValueError(f"提取文字超过 {max_text} 字符上限，请拆分文件。")
    return text


def sections_v2(text, initial_title="个人信息"):
    """Split recognizable headings and label the leading block as personal information.

    参数：
        text: 待分段的简历原文。
        initial_title: 首个未命名分段的标题，旧数据迁移时传入原默认标题以识别自动分段。
    返回值：按原文顺序排列的分段列表，每项含标题与正文。
    """
    result = []
    title, lines = initial_title, []
    project_mode = False
    count = 0
    for line in reflow_lines(text).splitlines():
        clean = line.strip()
        heading = SECTION_HEADING.fullmatch(clean)
        if heading:
            if lines:
                result.append({"title": title, "text": "\n".join(lines)})
            title, lines = heading[1], [heading[2]] if heading[2] else []
            if "技能" in title:
                title = "专业技能"
            project_mode = title in ("项目经历", "项目经验")
        elif project_mode and re.match(
            r"(?:Java\s*后端|数据库|AI\s*工程实践|前端|网络与工具)\s*[：:]\s*(?:熟悉|熟练|掌握|了解|日常|具备)",
            clean,
            re.I,
        ):
            if lines:
                result.append({"title": title, "text": "\n".join(lines)})
            title, lines = "专业技能", [clean]
            project_mode = False
        elif (
            project_mode
            and re.search(r"(?:20\d{2}[./年-]\d{1,2}.*(?:至今|20\d{2}))", clean)
            and not re.match(r"(?:技术栈|项目描述|项目职责|负责|参与|完成)", clean)
            and len(clean) < 180
        ):
            if lines:
                result.append({"title": title, "text": "\n".join(lines)})
            count += 1
            title = "项目" + (
                {1: "一", 2: "二", 3: "三", 4: "四", 5: "五"}.get(count, str(count))
            )
            lines = [clean]
        elif clean:
            lines.append(clean)
    if lines:
        result.append({"title": title, "text": "\n".join(lines)})
    return result


def sections(text):
    """Repair skill overflow using the existing source summaries as anchors."""
    return repair_skill_overflow(sections_v2(text))


def get_resume(con, rid):
    """Read metadata while keeping original document bytes out of responses."""
    row = con.execute("SELECT data FROM resumes WHERE id=?", (str(rid),)).fetchone()
    if row is None:
        raise HTTPException(404, "找不到这份简历")
    data = json.loads(row[0])
    if data.get("layout_version") != RESUME_LAYOUT_VERSION:
        automatic = not data.get("sections_edited") and (
            data.get("layout_version") != 2
            or data["sections"] == sections_v2(data["text"])
            or data["sections"] == sections_v2(data["text"], "简历正文")
        )
        if automatic:
            data["sections"] = sections(data["text"])
            data["confirmed_sections"] = {}
        data["layout_version"] = RESUME_LAYOUT_VERSION
    return data


class Confirmation(BaseModel):
    """Confirm only the explicitly selected and edited training facts."""

    revision: int = Field(ge=0)
    fact: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_FACT)
    ]
    confirmed: Literal[True]
    section: int | None = Field(default=None, ge=0)


class ResumeName(BaseModel):
    """Keep a user-visible name separate from the original filename."""

    name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)
    ]


def router(db):
    """Create upload, restore and revision-guarded confirmation endpoints."""
    from uuid import UUID

    routes = APIRouter()
    with connect(db) as con:
        con.execute(
            "CREATE TABLE IF NOT EXISTS resume_versions(id TEXT,revision INTEGER,data TEXT,PRIMARY KEY(id,revision))"
        )

    @routes.get("/api/resumes")
    def listing():
        """List all resumes with backward-compatible display names."""
        with connect(db) as con:
            result = []
            for row in con.execute("SELECT data FROM resumes ORDER BY rowid DESC"):
                data = json.loads(row[0])
                result.append(
                    {
                        "id": data["id"],
                        "name": data.get("name", data["filename"]),
                        "filename": data["filename"],
                        "revision": data["revision"],
                        "confirmed": data["confirmed"],
                    }
                )
            return result

    @routes.patch("/api/resumes/{rid}")
    def rename(rid: UUID, request: ResumeName):
        """Rename without changing the confirmed-fact revision."""
        with connect(db, True) as con:
            data = get_resume(con, rid)
            data["name"] = request.name
            con.execute(
                "UPDATE resumes SET data=? WHERE id=?",
                (json.dumps(data, ensure_ascii=False), str(rid)),
            )
            return data

    @routes.delete("/api/resumes/{rid}")
    def delete(rid: UUID):
        """Delete the original and confirmation history, preserving interview snapshots."""
        with connect(db, True) as con:
            data = get_resume(con, rid)
            terms = names_in(data["text"])
            for row in con.execute(
                "SELECT id,data FROM sessions WHERE json_extract(data,'$.resume_id')=?",
                (str(rid),),
            ).fetchall():
                state = json.loads(row["data"])
                state["private_terms"] = sorted(
                    set(state.get("private_terms", [])) | terms
                )
                con.execute(
                    "UPDATE sessions SET data=? WHERE id=?",
                    (json.dumps(state, ensure_ascii=False), row["id"]),
                )
            con.execute("DELETE FROM resume_versions WHERE id=?", (str(rid),))
            con.execute("DELETE FROM resumes WHERE id=?", (str(rid),))
        return {"deleted": True}

    @routes.post("/api/resumes", status_code=201)
    async def upload(request: Request, filename: str):
        """Stream at most two MiB before passing bytes to the parser process."""
        if (
            not filename
            or len(filename) > 150
            or any(ch in filename for ch in "/\\:\x00")
        ):
            raise HTTPException(422, "文件名不合法")
        extension = Path(filename).suffix.lower()
        if extension not in (".pdf", ".docx", ".md", ".txt", ".png", ".jpg", ".jpeg"):
            raise HTTPException(415, "支持 PDF、DOCX、MD、UTF-8 TXT、PNG 和 JPEG 文件")
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > MAX_BYTES:
                raise HTTPException(413, "文件不能超过 2 MiB")
            raw.extend(chunk)
        if not raw:
            raise HTTPException(422, "文件为空")
        try:
            text = await run_in_threadpool(extract, extension, bytes(raw))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        data = {
            "id": str(uuid4()),
            "filename": filename,
            "revision": 0,
            "confirmed": False,
            "fact": "",
            "text": text,
            "sections": sections(text),
            "layout_version": RESUME_LAYOUT_VERSION,
        }
        with connect(db, True) as con:
            if con.execute("SELECT count(*) FROM resumes").fetchone()[0] >= 30:
                raise HTTPException(409, "最多保存 30 份简历")
            con.execute(
                "INSERT INTO resumes(id,data,original) VALUES(?,?,?)",
                (data["id"], json.dumps(data, ensure_ascii=False), bytes(raw)),
            )
        return data

    @routes.get("/api/resumes/{rid}/original")
    def original(rid: UUID, request: Request):
        """以内联或下载方式返回上传的原始简历文件。

        参数：
            rid: 简历 ID。
            request: 用于读取 download 查询参数的请求对象。
        返回值：
            带 MIME 类型、安全文件名和禁止嗅探头部的文件响应。
        异常：
            简历不存在时抛出 404；原始文件已不存在时抛出 410。
        """
        with connect(db) as con:
            row = con.execute(
                "SELECT original, data FROM resumes WHERE id=?", (str(rid),)
            ).fetchone()
        if row is None:
            raise HTTPException(404, "找不到这份简历")
        content = row["original"]
        if not content:
            raise HTTPException(410, "原始文件不可用")
        data = json.loads(row["data"])
        filename = data.get("filename", "resume")
        extension = Path(filename).suffix.lower()
        media_type = ORIGINAL_MIME.get(extension, "application/octet-stream")
        download = request.query_params.get("download") == "1"
        headers = {
            "Content-Disposition": original_disposition(filename, download),
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        }
        return Response(content=bytes(content), media_type=media_type, headers=headers)

    @routes.get("/api/resumes/{rid}")
    def read(rid: UUID):
        """Restore the extracted document and last confirmed fact selection."""
        with connect(db) as con:
            return get_resume(con, rid)

    @routes.get("/api/resumes/{rid}/versions")
    def versions(rid: UUID):
        """Read immutable confirmed revisions without altering active facts."""
        with connect(db) as con:
            get_resume(con, rid)
            return [
                json.loads(row[0])
                for row in con.execute(
                    "SELECT data FROM resume_versions WHERE id=? ORDER BY revision DESC",
                    (str(rid),),
                )
            ]

    @routes.post("/api/resumes/{rid}/confirm")
    def confirm(rid: UUID, request: Confirmation):
        """Keep user edits and reject a stale tab's confirmation."""
        with connect(db, True) as con:
            data = get_resume(con, rid)
            if data["revision"] != request.revision:
                raise HTTPException(409, "简历已更新，请刷新后重新确认")
            if request.section is not None:
                if request.section >= len(data["sections"]):
                    raise HTTPException(422, "段落不存在")
                data.setdefault("confirmed_sections", {})[str(request.section)] = (
                    request.fact
                )
            data.update(
                fact=request.fact, confirmed=True, revision=data["revision"] + 1
            )
            con.execute(
                "UPDATE resumes SET data=? WHERE id=?",
                (json.dumps(data, ensure_ascii=False), str(rid)),
            )
            con.execute(
                "INSERT INTO resume_versions VALUES(?,?,?)",
                (str(rid), data["revision"], json.dumps(data, ensure_ascii=False)),
            )
        return data

    return routes


if __name__ == "__main__":
    raw = sys.stdin.buffer.read(16 * 1024**2 + 1)
    if len(raw) > 16 * 1024**2:
        raise ValueError("file_limit")
    try:
        text = parse(sys.argv[1], raw, sys.argv[2] if len(sys.argv) > 2 else "resume")
        output = {"text": text}
        code = 0
    except Exception as exc:
        reason = str(exc)
        if not any(term in reason for term in ("上限", "加密", "图片", "知识库")):
            reason = "文件损坏或格式无效，无法提取文字。"
        output = {"error": reason}
        code = 1
    sys.stdout.buffer.write(json.dumps(output, ensure_ascii=False).encode("utf-8"))
    sys.exit(code)
