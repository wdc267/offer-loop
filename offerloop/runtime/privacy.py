"""Local anonymization shared by preview and every remote model request."""

import json
import re
from offerloop.infrastructure.storage import connect

IDENTITY = re.compile(
    r"(?:姓名|候选人姓名|联系人|我叫|我的名字是)\s*[：:为]?\s*([\u4e00-\u9fff]{2,8}|[A-Za-z]+(?: [A-Za-z]+){0,2})"
)
PATTERNS = [
    re.compile(
        r"(?:联系电话|手机号码|手机号|手机|电话|联系方式)\s*[：:]\s*[+\d ()-]{5,30}"
    ),
    re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)"),
    re.compile(r"(?<!\d)(?:\+?86[\s-]?)?1[3-9]\d(?:[\s-]?\d){8}(?!\d)"),
    re.compile(r"(?<!\d)0\d{2,3}[-\s]\d{7,8}(?!\d)"),
    re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_\x60{|}~-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
    re.compile(
        r"(?:详细地址|家庭住址|现居地址|通讯地址|住址|地址)\s*[：:]\s*[^\n，,。；;]+"
    ),
    re.compile(r"(?:出生日期|生日|身份证号|证件号|护照号)\s*[：:]\s*[^\n，,。；;]+"),
]


def names_in(text):
    """Recognize explicit labels and a standalone name on the first header line."""
    names = {match[1] for match in IDENTITY.finditer(text)}
    first = text.strip().splitlines()[0] if text.strip() else ""
    header = re.split(r"[|｜·\t]", first)[0].strip().strip("#").strip()
    headings = {
        "个人简历",
        "简历",
        "教育背景",
        "教育经历",
        "项目经历",
        "项目经验",
        "实习经历",
        "工作经历",
        "专业技能",
        "技能清单",
        "求职简历",
        "简历正文",
        "个人信息",
    }
    if re.fullmatch(r"[\u4e00-\u9fff]{2,4}", header) and header not in headings:
        names.add(header)
    return names


def private_terms(db):
    """Read explicit identity labels from locally stored originals only."""
    if db is None:
        return set()
    with connect(db) as con:
        if not con.execute(
            "SELECT 1 FROM sqlite_master WHERE name='resumes'"
        ).fetchone():
            return set()
        terms = set()
        for row in con.execute("SELECT data FROM resumes"):
            data = json.loads(row[0])
            terms.update(names_in(data.get("text", "")))
            terms.update(
                match[1]
                for section in data.get("sections", [])
                for match in IDENTITY.finditer(section.get("text", ""))
            )
        return terms


def anonymize(value, terms=()):
    """Replace recognized private values and retain a local reverse mapping."""
    original_to_token = {}

    def token(text):
        """Allocate stable placeholders for this request."""
        if text not in original_to_token:
            original_to_token[text] = f"[个人信息{len(original_to_token) + 1}]"
        return original_to_token[text]

    def scrub(text):
        """Remove names and recognized contact and identity values."""
        names = set(terms) | {m[1] for m in IDENTITY.finditer(text)}
        for name in sorted(names, key=len, reverse=True):
            if name:
                text = text.replace(name, token(name))
        for pattern in PATTERNS:
            text = pattern.sub(lambda m: token(m[0]), text)
        return text

    def walk(item):
        """Process nested request fields while preserving protocol keys."""
        if isinstance(item, str):
            return scrub(item)
        if isinstance(item, list):
            return [walk(v) for v in item]
        if isinstance(item, dict):
            return {k: walk(v) for k, v in item.items()}
        return item

    clean = walk(value)
    return clean, {v: k for k, v in original_to_token.items()}


def restore(value, mapping):
    """Restore placeholders locally for original-answer citation checks."""
    if isinstance(value, str):
        return re.sub(r"\[个人信息\d+\]", lambda m: mapping.get(m[0], m[0]), value)
    if isinstance(value, list):
        return [restore(v, mapping) for v in value]
    if isinstance(value, dict):
        return {k: restore(v, mapping) for k, v in value.items()}
    return value
