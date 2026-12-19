"""Extract only explicit, conservative structured fields from resume sections."""

import re

DATE_RANGE = re.compile(
    r"((?:19|20)\d{2}(?:[./年\-]\d{1,2}月?)?)\s*(?:-|–|—|~|～|至|到)\s*"
    r"((?:19|20)\d{2}(?:[./年\-]\d{1,2}月?)?|至今|现在|今)"
)
SCHOOL = re.compile(
    r"([一-鿿A-Za-z][一-鿿A-Za-z0-9·（）()\-]{0,38}?"
    r"(?:大学|学院|学校|中学|研究院))"
)
WORK = re.compile(
    r"([一-鿿A-Za-z][一-鿿A-Za-z0-9·（）()\-]{0,38}?"
    r"(?:有限公司|股份有限公司|公司|集团|银行|科技|工作室|实验室|研究院|事务所|企业))"
)
PREFIX = re.compile(
    r"^(?:曾在|就职于|任职于|实习于|毕业于|就读于|我的|本人|所在的?|加入|在|于|该)"
)
GENERIC_ORG = {
    "学校",
    "学院",
    "大学",
    "中学",
    "公司",
    "企业",
    "集团",
    "银行",
    "单位",
    "科技",
    "工作室",
    "实验室",
    "研究院",
    "事务所",
}
SKILL_PREFIX = re.compile(
    r"^(?:熟练掌握|熟悉|掌握|了解|精通|会使用|能够使用|可以使用|日常使用|使用|具备|具有|擅长)"
)
DEGREE = re.compile(
    r"(?:全日制|统招|本科|硕士|博士|研究生|专科|学士|在读|应届|GPA\s*[:：]?\s*[\d.]+(?:/\d+)?)",
    re.I,
)
TOKEN_SEPARATORS = re.compile(r"[、,，;；|｜]+|以及|与|和|及")


def _clean(value, limit):
    """Trim surrounding whitespace and sentence punctuation, returning None if empty."""
    if not isinstance(value, str):
        return None
    value = value.strip().strip("。；;，,：: ")
    if not value or len(value) > limit:
        return None
    return value


def _labeled(text, labels, limit):
    """Return the first value after an explicit ``label:`` marker."""
    pattern = "|".join(
        re.escape(label) for label in sorted(labels, key=len, reverse=True)
    )
    match = re.search(r"(?:" + pattern + r")\s*[：:]\s*([^\n；;]+)", text)
    return _clean(DATE_RANGE.sub("", match.group(1)), limit) if match else None


def _strip_prefix(value):
    """Remove leading narrative prefixes from a candidate organization name."""
    if not value:
        return None
    changed = True
    while changed:
        new = PREFIX.sub("", value, count=1)
        changed = new != value
        value = new
    return value or None


def _date_range(text):
    """Return a clearly written date range as start/end strings, else (None, None)."""
    match = DATE_RANGE.search(text)
    if not match:
        return None, None
    start = _clean(match.group(1), 20)
    end_raw = match.group(2).strip()
    end = "至今" if end_raw in ("今", "现在") else _clean(end_raw, 20)
    return start, end


def _organization(kind, text):
    """Extract an organization only from explicit labels or strong name suffixes."""
    if kind == "education":
        explicit = _labeled(text, ["学校名称", "院校", "学校", "大学"], 150)
        if explicit:
            return explicit
        match = SCHOOL.search(text)
        if not match:
            return None
        candidate = _strip_prefix(match.group(1))
        if not candidate or candidate in GENERIC_ORG or len(candidate) < 3:
            return None
        return candidate
    if kind == "work":
        explicit = _labeled(text, ["公司名称", "工作单位", "单位", "公司", "企业"], 150)
        if explicit:
            return explicit
        match = WORK.search(text)
        if not match:
            return None
        candidate = _strip_prefix(match.group(1))
        if not candidate or candidate in GENERIC_ORG or len(candidate) < 3:
            return None
        return candidate
    if kind == "project":
        return _labeled(text, ["项目名称", "项目名"], 150)
    return None


def _header_role(kind, text, organization):
    """Infer a role/major from a compact header line that also names the organization."""
    if not organization:
        return None
    for line in text.splitlines():
        if organization not in line:
            continue
        rest = line.replace(organization, " ")
        rest = DATE_RANGE.sub(" ", rest)
        rest = DEGREE.sub(" ", rest)
        tokens = [
            token.strip(" |｜·-—–()（）")
            for token in re.split(r"\s+", rest)
            if token.strip(" |｜·-—–()（）")
        ]
        if len(tokens) == 1 and 2 <= len(tokens[0]) <= 40:
            if not re.search(r"[。；;：:，,]", tokens[0]):
                return tokens[0]
    return None


def _role(kind, text, organization):
    """Extract a role or major only from explicit labels or a compact header line."""
    value = _labeled(
        text,
        [
            "项目角色",
            "应聘岗位",
            "专业",
            "岗位",
            "职位",
            "职务",
            "角色",
            "担任",
            "方向",
        ],
        100,
    )
    if value:
        return value
    if kind in ("education", "work"):
        return _header_role(kind, text, organization)
    return None


def _split_tokens(value):
    """Split an explicit skill list into normalized, deduplicated tokens."""
    tokens = []
    for raw in TOKEN_SEPARATORS.split(value):
        token = raw.strip().strip("。；;，,：:()（）[]【】-—– ")
        previous = None
        while token != previous:
            previous = token
            token = SKILL_PREFIX.sub("", token).strip()
        if not token or len(token) > 40 or re.search(r"[。；;：:]", token):
            continue
        if token not in tokens:
            tokens.append(token)
        if len(tokens) >= 40:
            break
    return tokens


def _technologies(kind, text):
    """Extract technologies only from explicit labels or a dedicated skills section."""
    if kind == "skills":
        result = []
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            if re.search(r"[：:]", line):
                line = re.split(r"[：:]", line, maxsplit=1)[1]
            for token in _split_tokens(line):
                if token not in result:
                    result.append(token)
            if len(result) >= 40:
                break
        return result[:40]
    value = _labeled(text, ["技术栈", "使用技术", "技术标签", "开发环境", "技能"], 4000)
    return _split_tokens(value) if value else []


def extract_fields(title, kind, text):
    """Extract structured fields from one resume section without guessing unknowns.

    参数：
        title: 分段标题，用于保留既有分段标题信息。
        kind: 档案类别（education / work / project / skills / other）。
        text: 分段正文。
    返回值：包含 organization、role、start_date、end_date、technologies 的字典；
        无法明确识别的字段为 None 或空列表。
    """
    organization = _organization(kind, text)
    start, end = _date_range(text)
    return {
        "organization": organization,
        "role": _role(kind, text, organization),
        "start_date": start,
        "end_date": end,
        "technologies": _technologies(kind, text),
    }
