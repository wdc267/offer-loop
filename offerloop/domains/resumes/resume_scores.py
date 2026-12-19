"""Versioned, explainable writing rubric; never infer candidate competence."""

import re


META_LABEL = re.compile(
    r"^(?:组织|角色|时间|技术|姓名|年龄|性别|籍贯|民族|政治面貌|电话|手机|手机号|"
    r"联系电话|邮箱|电子邮箱|联系方式|出生日期|生日|出生年月|地址|现居地址|现居地|"
    r"求职意向|期望职位|期望城市|期望薪资|到岗时间|院校|学校|学校名称|学院|专业|"
    r"学历|学位|毕业时间|毕业院校|毕业日期|GPA|绩点|排名|GitHub|Github|github|"
    r"博客|个人网站|个人主页|技术博客)\s*[：:]",
    re.I,
)
EDUCATION_WORDS = re.compile(r"大学|学院|学校|中学|研究院")
EDUCATION_VERBS = re.compile(
    r"负责|实现|开发|参与|完成|优化|设计|构建|使用|部署|维护|排查"
)
TITLE_KINDS = (
    ("个人信息", "personal"),
    ("基本信息", "personal"),
    ("联系方式", "personal"),
    ("联系信息", "personal"),
    ("教育", "education"),
    ("学历", "education"),
    ("技能", "skills"),
    ("专业能力", "skills"),
    ("技术栈", "skills"),
    ("开源", "open_source"),
    ("项目", "project"),
    ("实习", "work"),
    ("工作", "work"),
    ("荣誉", "awards"),
    ("奖项", "awards"),
    ("获奖", "awards"),
    ("校园", "campus"),
    ("社团", "campus"),
    ("学生工作", "campus"),
    ("自我评价", "self_eval"),
    ("个人评价", "self_eval"),
    ("评价", "self_eval"),
)
EXPERIENCE_KINDS = ("project", "work", "open_source")
RESULT_OR_VALIDATION = re.compile(
    r"(?:\d+(?:\.\d+)?\s*(?:%|％|倍|ms|毫秒|s|秒|分钟|小时|天|万|w|W|\+|次|人|QPS|qps)"
    r"|提升|降低|减少|下降到|提高到|从.{0,12}到|测试|验证|评测|对照|日志|复现)"
)


def kind_for_title(title):
    """根据档案标题推断稳定的版块类型。

    参数：
        title: 版块标题文本。
    返回值：
        personal、education、skills、project、work、awards、campus、
        open_source、self_eval 或 other。
    """
    value = str(title or "").strip()
    if value in ("个人", "联系", "个人资料"):
        return "personal"
    for marker, kind in TITLE_KINDS:
        if marker in value:
            return kind
    return "other"


def is_education_line(text):
    """判断一行是否属于教育信息的学校/专业标题行。

    参数：
        text: 待判断的文本行。
    返回值：
        不含经历动作词且包含学校类后缀的短行返回 True。
    """
    value = str(text or "").strip()
    if not value or len(value) > 80 or re.search(r"[。；;]", value):
        return False
    return bool(EDUCATION_WORDS.search(value) and not EDUCATION_VERBS.search(value))


def is_meta_line(text):
    """判断一行是否为字段标签、联系信息或教育信息等结构行。

    参数：
        text: 待判断的文本行。
    返回值：
        属于【标题】、字段标签或教育信息行时返回 True。
    """
    value = str(text or "").strip()
    if not value:
        return True
    if re.fullmatch(r"【[^】]{1,40}】", value):
        return True
    if META_LABEL.match(value):
        return True
    if is_education_line(value):
        return True
    return False


def parse_fact_blocks(fact):
    """把已确认经历按【标题】拆成版块并保留原始行。

    参数：
        fact: 已确认经历文本，可能由档案标题和正文组成，也可能是一段纯文本。
    返回值：
        版块字典列表，每项包含 title、kind 和 lines；没有标题时返回单个
        general 版块，便于兼容手动粘贴经历。
    """
    text = str(fact or "")
    blocks = []
    current = None
    has_heading = False
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        match = re.fullmatch(r"【([^】]{1,40})】", line)
        if match:
            has_heading = True
            current = {
                "title": match.group(1),
                "kind": kind_for_title(match.group(1)),
                "lines": [],
            }
            blocks.append(current)
        else:
            if current is None:
                current = {"title": "", "kind": "preamble", "lines": []}
                blocks.append(current)
            current["lines"].append(line)
    if not has_heading:
        lines = [line for block in blocks for line in block["lines"]]
        return [{"title": "", "kind": "general", "lines": lines}]
    for block in blocks:
        if block["kind"] == "preamble":
            block["kind"] = "personal"
    return blocks


def _block_clauses(block):
    """提取一个版块中排除元信息后的正文短句。

    参数：
        block: parse_fact_blocks 返回的版块字典。
    返回值：
        逐句去除首尾空白后的文本列表；个人信息和教育版块返回空列表。
    """
    if block.get("kind") in ("personal", "education"):
        return []
    clauses = []
    for line in block.get("lines", []):
        if is_meta_line(line):
            continue
        for match in re.finditer(r"[^。；;\n]+", line):
            quote = match.group(0).strip()
            if quote:
                clauses.append(quote)
    return clauses


def experience_clauses(fact):
    """返回用于五维写作评分的项目/实习/工作正文短句。

    参数：
        fact: 已确认经历文本。
    返回值：
        只来自项目、实习、工作及开源版块的正文短句；无对应版块且带标题时
        返回空列表，纯文本经历则返回过滤元信息后的全部短句。
    """
    blocks = parse_fact_blocks(fact)
    if not any(block.get("title") for block in blocks):
        return _block_clauses(blocks[0]) if blocks else []
    selected = [block for block in blocks if block.get("kind") in EXPERIENCE_KINDS]
    if not selected:
        selected = [
            block for block in blocks if block.get("kind") in ("other", "general")
        ]
    clauses = []
    for block in selected:
        clauses.extend(_block_clauses(block))
    return clauses


def skill_clauses(fact):
    """返回用于技能实践依据匹配的正文短句。

    参数：
        fact: 已确认经历文本。
    返回值：
        来自项目、实习、工作、开源和技能版块的正文短句；排除个人信息、
        教育、荣誉、校园和自我评价等无关版块。
    """
    blocks = parse_fact_blocks(fact)
    if not any(block.get("title") for block in blocks):
        return _block_clauses(blocks[0]) if blocks else []
    selected = [
        block
        for block in blocks
        if block.get("kind") in EXPERIENCE_KINDS or block.get("kind") == "skills"
    ]
    if not selected:
        selected = [
            block for block in blocks if block.get("kind") in ("other", "general")
        ]
    clauses = []
    for block in selected:
        clauses.extend(_block_clauses(block))
    return clauses


def evaluate_writing(fact, matched, weak, missing, skill_evidence=None):
    """只依据对应版块的可见证据评分，未命中的检查项明确列为缺口。

    参数：
        fact: 已确认经历文本；会按版块限制各维度依据来源。
        matched: JD 中已有实践依据的技能列表。
        weak: 仅提及但缺少具体做法的技能列表。
        missing: JD 要求但经历中未找到的技能列表。
        skill_evidence: 可选技能到原句列表的映射。
    返回值：
        含 version、method、scope、total 和 dimensions 的五维评分字典。
    """
    sentences = experience_clauses(fact)
    checks = [
        (
            "project",
            "项目经验",
            40,
            [
                ("个人贡献", r"我|负责|独立|参与|主导"),
                ("实现方法", r"实现|设计|构建|开发|优化|采用"),
                ("技术选择原因", r"因为|为了|考虑|相比|选择|权衡"),
                ("效果验证", r"测试|验证|评测|对照|复现|日志"),
            ],
        ),
        (
            "completeness",
            "内容完整性",
            15,
            [
                ("业务目标", r"面向|用于|解决|目标|帮助|支持"),
                ("实现过程", r"通过|基于|实现|设计|流程"),
                ("结果或限制", r"结果|提升|降低|减少|完成|失败|不足|尚未"),
            ],
        ),
        (
            "structure",
            "结构清晰度",
            15,
            [
                ("经历分句", None),
                ("工作与方法", r"负责|设计|实现|开发"),
                ("验证或复盘", r"验证|测试|评测|复盘|改进|失败"),
            ],
        ),
        (
            "expression",
            "表达专业性",
            10,
            [
                ("具体技术名称", r"[A-Za-z][A-Za-z0-9+#.-]{1,}"),
                ("可核查结果或验证方法", RESULT_OR_VALIDATION),
            ],
        ),
    ]
    dimensions = []
    for key, name, maximum, rules in checks:
        evidence, gaps = [], []
        for label, pattern in rules:
            hits = (
                ([sentences[0]] if len(sentences) >= 2 else [])
                if pattern is None
                else [s for s in sentences if re.search(pattern, s)]
            )
            if hits:
                evidence.append({"criterion": label, "quote": hits[0]})
            else:
                gaps.append(label)
        dimensions.append(
            {
                "key": key,
                "name": name,
                "max": maximum,
                "score": round(maximum * len(evidence) / len(rules)),
                "evidence": evidence,
                "gaps": gaps,
            }
        )
    count = len(matched) + len(weak) + len(missing)
    dimensions.insert(
        1,
        {
            "key": "skills",
            "name": "技能匹配",
            "max": 20,
            "score": round(20 * len(matched) / count) if count else None,
            "evidence": [
                {"criterion": skill + " 实践依据", "quote": quote}
                for skill in matched
                for quote in (skill_evidence or {}).get(skill, [])[:1]
            ],
            "gaps": [
                *("需展开实践：" + s for s in weak),
                *("缺少记录：" + s for s in missing),
            ]
            if count
            else ["JD 未识别到技能，无法评分"],
        },
    )
    return {
        "version": "writing-rubric-v1",
        "method": "本地规则评分",
        "scope": "本次已确认经历与岗位 JD，不代表整份简历或真实能力，关键词命中不验证经历真实性。",
        "total": sum(d["score"] for d in dimensions) if count else None,
        "dimensions": dimensions,
    }
