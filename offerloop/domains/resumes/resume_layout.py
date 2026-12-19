"""Recover descriptions emitted after a skill heading without inventing content."""

import re

ACTION = r"(?:参与|负责|设计|开发|实现|构建|集成|搭建|优化|完成|编写|解析|基于|采用|支持|针对)"
FEATURE = re.compile(r"^[^：:\n]{2,35}[：:]\s*" + ACTION)
LABEL = re.compile(r"^[^：:\n]{2,35}[：:]")
COMMON = {
    "基于",
    "实现",
    "设计",
    "完成",
    "负责",
    "参与",
    "支持",
    "开发",
    "构建",
    "进行",
    "采用",
    "使用",
    "项目",
    "功能",
    "系统",
    "技术",
}


def terms(text):
    """Match distinctive words and Chinese bigrams against the existing project summaries."""
    result = set()
    for word in re.findall(r"[A-Za-z][A-Za-z0-9+#/.-]*|[\u4e00-\u9fff]+", text):
        if re.fullmatch(r"[\u4e00-\u9fff]+", word):
            result.update(word[i : i + 2] for i in range(len(word) - 1))
        else:
            result.add(word.lower())
    return result - COMMON


def repair_skill_overflow(parts):
    """End the skill run, route evidence-backed blocks and retain ambiguous text."""
    result = [dict(part) for part in parts]
    projects = [
        i
        for i, p in enumerate(result)
        if re.fullmatch(r"项目[一二三四五六七八九十\d]+", p["title"])
    ]
    work = [i for i, p in enumerate(result) if p["title"] in ("工作经历", "实习经历")]
    vocabulary = {i: terms(result[i]["text"]) for i in projects}
    unique = {
        i: words - set().union(*(v for key, v in vocabulary.items() if key != i))
        for i, words in vocabulary.items()
    }
    pending = []
    for part in result:
        if part["title"] != "专业技能":
            continue
        lines = part["text"].splitlines()
        boundary = next(
            (
                i
                for i, line in enumerate(lines)
                if re.match(ACTION, line) or FEATURE.match(line)
            ),
            len(lines),
        )
        if boundary == len(lines):
            continue
        part["text"] = "\n".join(lines[:boundary])
        blocks = []
        for line in lines[boundary:]:
            if not blocks or LABEL.match(line):
                blocks.append([line])
            else:
                blocks[-1].append(line)
        assignments = []
        for block in blocks:
            text = "\n".join(block)
            if len(work) == 1 and re.match(
                r"(?:参与|负责).*(?:企业|公司|团队|研发)", block[0]
            ):
                assignments.append(work[0])
                continue
            found = terms(text)
            label = terms(re.split(r"[：:]", block[0], maxsplit=1)[0])
            scores = sorted(
                (
                    (
                        sum(
                            min(len(t), 4) * (3 if t in label else 1)
                            for t in words & found
                        ),
                        index,
                    )
                    for index, words in unique.items()
                ),
                reverse=True,
            )
            best = scores[0] if scores else (0, None)
            runner = scores[1][0] if len(scores) > 1 else 0
            assignments.append(
                best[1] if best[0] >= 2 and best[0] > runner * 1.8 else None
            )
        # A body item with no own lexical anchor can belong to the same project
        # on both sides. Other ambiguous items stay visible for explicit editing.
        for i, target in enumerate(assignments):
            if target is None:
                left = next(
                    (x for x in reversed(assignments[:i]) if x is not None), None
                )
                right = next((x for x in assignments[i + 1 :] if x is not None), None)
                if left == right and left in projects:
                    assignments[i] = left
        for block, target in zip(blocks, assignments):
            text = "\n".join(block)
            if target is None:
                pending.append(text)
            else:
                result[target]["text"] += "\n" + text
    result = [part for part in result if part["text"]]
    if pending:
        result.append({"title": "待归类经历", "text": "\n".join(pending)})
    return result
