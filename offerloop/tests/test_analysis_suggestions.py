"""Analysis skill extraction, suggestion quality and reflow regression tests."""

from offerloop.domains.resumes.resumes import reflow_lines, sections_v2
from offerloop.domains.roles.product import Analysis, classify


def test_skill_phrases_and_bonus_priorities():
    """英文多词技能整体保留，泛化词不抽成技能，加分项缺口降为低优先级。"""
    result = classify(
        Analysis(
            fact=(
                "使用 Python 完成 Prompt Engineering 与 Function Calling 实践，"
                "并完成向量检索模块开发，通过测试验证效果。"
            ),
            jd=(
                "负责大语言模型应用的需求分析与方案设计；"
                "要求熟悉 Prompt Engineering、Function Calling 与 Python；"
                "具备向量检索经验；能独立完成模块开发、测试与文档；Docker 优先。"
            ),
            role="大模型应用开发",
            confirmed=True,
        ),
        None,
    )
    assert set(result["matched"]) == {
        "Prompt Engineering",
        "Function Calling",
        "Python",
        "向量检索",
    }
    assert result["missing"] == []
    assert result["bonus_missing"] == ["Docker"]
    public_skills = result["matched"] + result["weak"] + result["missing"]
    assert "测试" not in public_skills
    assert "模型" not in public_skills
    assert "检索" not in public_skills
    assert "Engineering" not in public_skills
    assert "Calling" not in public_skills
    strategy_items = [
        item for item in result["improvements"] if item["kind"] == "strategy"
    ]
    assert strategy_items and strategy_items[0]["priority"] == "low"
    assert strategy_items[0]["mode"] == "strategy"
    assert "Docker" in strategy_items[0]["title"]


def test_rule_suggestions_are_rich_and_prioritize_verification():
    """稀疏经历能生成多维度通用建议，验证建议为高优先级且缺失技能不再默认高。"""
    result = classify(
        Analysis(
            fact="熟悉 Python",
            jd="要求 Python、Redis",
            role="后端开发",
            confirmed=True,
        ),
        None,
    )
    improvements = result["improvements"]
    rules = {
        item.get("rule"): item for item in improvements if item.get("kind") != "model"
    }
    assert {
        "verification",
        "contribution",
        "implementation",
        "reason",
        "goal",
        "result",
        "structure",
        "skill_gap",
    } <= set(rules)
    assert rules["verification"]["priority"] == "high"
    assert rules["skill_gap"]["priority"] == "medium"
    assert rules["structure"]["priority"] == "low"
    assert rules["skill_gap"]["kind"] == "strategy"
    assert rules["skill_gap"]["mode"] == "strategy"
    assert all(item["action"] for item in improvements)
    assert all(item["evidence"] for item in improvements)
    assert all(
        item["original"] == "" or item["original"] in result["fact"]
        for item in improvements
    )
    assert len(improvements) <= 10
    ranks = [
        {"high": 0, "medium": 1, "low": 2}[item["priority"]] for item in improvements
    ]
    assert ranks == sorted(ranks)


def test_model_suggestion_guards_quality_priority_and_duplicates():
    """模型建议降级坏标点改写、跳过坏问题、限制高优先级数量并合并重复项。"""
    fact = "我负责 Python 接口开发，通过测试验证延迟，通过对照实验确认效果。"

    class NoisyModel:
        """返回超量高优先级、重复项和坏标点文本的建议集合。"""

        def call(self, stage, data):
            """返回用于校验过滤的混合模型建议。"""
            return {
                "duties": ["负责接口开发"],
                "required": ["要求 Python"],
                "bonus": [],
                "rewrite": data["fact"],
                "improvements": [
                    {
                        "priority": "high",
                        "category": "项目",
                        "issue": "改写标点需修复",
                        "original": "我负责 Python 接口开发",
                        "rewrite": "我负责 Python 接口开发，，并通过测试验证延迟。",
                        "action": "确认测试方式是否真实。",
                    },
                    {
                        "priority": "high",
                        "category": "项目",
                        "issue": "补充个人贡献",
                        "action": "写清你亲自完成的模块与决策。",
                    },
                    {
                        "priority": "high",
                        "category": "项目",
                        "issue": "第三条高优先级",
                        "action": "补充真实做法。",
                    },
                    {
                        "priority": "high",
                        "category": "技能",
                        "issue": "缺少 Kafka 使用记录",
                        "action": "逐项确认真实使用情况。",
                    },
                    {
                        "priority": "low",
                        "category": "表达",
                        "issue": "标点重复的问题，，",
                        "action": "补充真实做法。",
                    },
                    {
                        "priority": "medium",
                        "category": "表达",
                        "issue": "未闭合括号",
                        "action": "补充（真实做法。",
                    },
                    {
                        "priority": "medium",
                        "category": "项目",
                        "issue": "补充个人贡献",
                        "action": "重复建议。",
                    },
                ],
            }

    result = classify(
        Analysis(
            fact=fact,
            jd="负责接口开发；要求 Python",
            role="后端开发",
            confirmed=True,
        ),
        NoisyModel(),
    )
    model_items = {
        item["issue"]: item
        for item in result["improvements"]
        if item["kind"] == "model"
    }
    assert set(model_items) == {
        "改写标点需修复",
        "补充个人贡献",
        "第三条高优先级",
        "缺少 Kafka 使用记录",
    }
    assert model_items["改写标点需修复"]["rewrite"] == ""
    assert model_items["改写标点需修复"]["action"] == "确认测试方式是否真实。"
    assert model_items["改写标点需修复"]["priority"] == "high"
    assert model_items["补充个人贡献"]["priority"] == "high"
    assert model_items["第三条高优先级"]["priority"] == "medium"
    assert model_items["缺少 Kafka 使用记录"]["priority"] == "medium"
    assert model_items["改写标点需修复"]["mode"] == "rewrite"
    assert model_items["补充个人贡献"]["mode"] == "supplement"
    assert len(result["improvements"]) <= 10


def test_model_suggestion_suppresses_duplicate_generic_rule_topic():
    """模型已覆盖验证主题时不再追加同主题的本地验证规则建议。"""

    class VerificationModel:
        """返回一条覆盖验证主题的合法模型建议。"""

        def call(self, stage, data):
            """返回关于验证步骤的模型建议。"""
            return {
                "duties": ["负责接口开发"],
                "required": ["要求 Python、Redis"],
                "bonus": [],
                "rewrite": data["fact"],
                "improvements": [
                    {
                        "priority": "high",
                        "category": "内容",
                        "issue": "补充验证步骤",
                        "action": "说明真实执行过的验证方法。",
                    }
                ],
            }

    result = classify(
        Analysis(
            fact="熟悉 Python",
            jd="负责接口开发；要求 Python、Redis",
            role="后端开发",
            confirmed=True,
        ),
        VerificationModel(),
    )
    assert any(
        item["kind"] == "model" and item["issue"] == "补充验证步骤"
        for item in result["improvements"]
    )
    assert all(item.get("rule") != "verification" for item in result["improvements"])


def test_structured_fact_keeps_metadata_out_of_rewrites_and_originals():
    """带标题和元信息的事实时，模型非法改写回退原文且建议不引用结构行。"""
    fact = (
        "【项目经历】\n"
        "组织：课程项目小组；角色：接口开发；时间：2026.06；技术：Python\n"
        "我使用 Python 完成接口开发。"
    )

    class StructuredModel:
        """尝试去掉结构行改写，并把标题和元信息当成建议原句。"""

        def call(self, stage, data):
            """返回只含正文的改写和引用结构行的建议。"""
            return {
                "duties": ["负责接口开发"],
                "required": ["要求 Python、Redis"],
                "bonus": [],
                "rewrite": "我使用 Python 完成接口开发。",
                "summary": "我使用 Python 完成接口开发。",
                "strengths": ["使用 Python 完成接口开发"],
                "improvements": [
                    {
                        "priority": "high",
                        "category": "项目",
                        "issue": "把标题当正文改写",
                        "original": "【项目经历】",
                        "action": "不要把标题当成错别字。",
                    },
                    {
                        "priority": "medium",
                        "category": "内容",
                        "issue": "把元信息当正文改写",
                        "original": (
                            "组织：课程项目小组；角色：接口开发；"
                            "时间：2026.06；技术：Python"
                        ),
                        "action": "不要把元信息当成正文句子。",
                    },
                ],
            }

    result = classify(
        Analysis(
            fact=fact,
            jd="负责接口开发；要求 Python、Redis",
            role="后端开发",
            confirmed=True,
        ),
        StructuredModel(),
    )
    assert result["method"] == "模型分类 · 原文已核验"
    assert result["rewrite"] == fact
    assert all(
        item["original"] == ""
        or (
            item["original"] in fact
            and "【" not in item["original"]
            and not item["original"].startswith("组织：")
        )
        for item in result["improvements"]
    )
    assert all(item["kind"] != "model" for item in result["improvements"])
    assert result["missing"] == ["Redis"]
    assert any(
        item["kind"] == "strategy" and item["mode"] == "strategy"
        for item in result["improvements"]
    )


def test_rating_evidence_stays_within_experience_sections():
    """五维评分只引用项目正文，不把荣誉奖项或年龄等个人信息当作依据。"""
    fact = (
        "【个人信息】\n"
        "姓名：张三；年龄：20；电话：13800000000\n"
        "【教育经历】\n"
        "示例学院——软件工程\n"
        "本科 2022.09 - 2026.06\n"
        "【荣誉奖项】\n"
        "参与 ACM 竞赛并获得奖项\n"
        "【项目经历】\n"
        "组织：课程项目；角色：后端开发；时间：2026.06；技术：Python、Redis\n"
        "我负责 Python 接口开发。"
    )
    result = classify(
        Analysis(
            fact=fact,
            jd="要求 Python、Redis",
            role="后端开发",
            confirmed=True,
        ),
        None,
    )
    assert result["matched"] == ["Python"]
    assert "Redis" in result["missing"]
    dimensions = {item["key"]: item for item in result["rating"]["dimensions"]}
    for dimension in dimensions.values():
        for evidence in dimension["evidence"]:
            assert "年龄" not in evidence["quote"]
            assert "ACM" not in evidence["quote"]
            assert "示例学院" not in evidence["quote"]
    project_quote = dimensions["project"]["evidence"][0]["quote"]
    assert "我负责 Python 接口开发" in project_quote
    expression = dimensions["expression"]["evidence"]
    assert any("Python" in item["quote"] for item in expression)
    assert all("年龄：20" != item["quote"] for item in expression)


def test_model_rejects_typo_claims_education_edits_and_single_char_swap():
    """模型不能把教育行当错别字改写，也不能替换单个中文错字或声称错别字。"""
    fact = (
        "【教育经历】\n"
        "示例学院——软件工程\n"
        "本科 2022.09 - 2026.06\n"
        "【项目经历】\n"
        "组织：课程项目；角色：开发；时间：2026.06；技术：Python\n"
        "我负责接口开发并完成测试验证。"
    )

    class TypoModel:
        """返回错别字声明、教育行改写和单字替换三类非法建议。"""

        def call(self, stage, data):
            """返回三条应被过滤或清空改写内容的模型建议。"""
            return {
                "duties": ["负责接口开发"],
                "required": ["要求 Python"],
                "bonus": [],
                "rewrite": data["fact"],
                "improvements": [
                    {
                        "priority": "low",
                        "category": "表达",
                        "issue": "修正错别字：学院写成学完",
                        "original": "示例学院——软件工程",
                        "rewrite": "示例学完——软件工程",
                        "action": "修正错字。",
                    },
                    {
                        "priority": "low",
                        "category": "表达",
                        "issue": "优化表达用词",
                        "original": "我负责接口开发并完成测试验证",
                        "rewrite": "我负责接口开发并完成测试验正",
                        "action": "确认用词是否准确。",
                    },
                ],
            }

    result = classify(
        Analysis(
            fact=fact,
            jd="负责接口开发；要求 Python",
            role="后端开发",
            confirmed=True,
        ),
        TypoModel(),
    )
    for item in result["improvements"]:
        assert "错别字" not in item["issue"]
        assert "学完" not in item["rewrite"]
        assert "验正" not in item["rewrite"]
        assert not (item["original"] and "学院" in item["original"])
    model_items = [item for item in result["improvements"] if item["kind"] == "model"]
    assert model_items and model_items[0]["rewrite"] == ""
    assert result["rewrite"] == fact


def test_guide_suggestions_cover_skills_split_duty_and_self_eval():
    """指南规则给出技术大小写、技能精简、职责分条与空泛评价的直接改写。"""
    fact = (
        "【个人信息】\n"
        "姓名：张三；电话：13800000000；邮箱：test@example.com\n"
        "【专业技能】\n"
        "熟悉 java、spring boot、mysql、redis、kafka、docker、linux、nginx、"
        "git、maven、gradle、junit、mybatis、hibernate、jpa\n"
        "【项目经历】\n"
        "组织：课程项目；角色：后端开发；时间：2026.06；技术：Java\n"
        "我负责订单服务开发；我实现缓存优化；我排查线上性能问题；通过测试验证响应时间并补充接口用例。\n"
        "【个人评价】\n"
        "勤奋吃苦，认真负责，学习能力强。"
    )
    result = classify(
        Analysis(
            fact=fact,
            jd="要求 Java",
            role="后端开发",
            confirmed=True,
        ),
        None,
    )
    rules = {
        item.get("rule"): item for item in result["improvements"] if item.get("rule")
    }
    assert "tech_case" in rules
    assert "Java" in rules["tech_case"]["rewrite"]
    assert "Spring Boot" in rules["tech_case"]["rewrite"]
    assert rules["tech_case"]["mode"] == "rewrite"
    assert "skill_focus" in rules
    assert rules["skill_focus"]["mode"] == "rewrite"
    assert "split_duty" in rules
    assert "1. " in rules["split_duty"]["rewrite"]
    assert "\n2. " in rules["split_duty"]["rewrite"]
    assert "self_eval" in rules
    assert "勤奋" in rules["self_eval"]["original"]
    assert "[补充真实项目/实习事例]" in rules["self_eval"]["rewrite"]
    assert all(item["mode"] for item in result["improvements"])
    assert len(result["improvements"]) <= 10


def test_improvement_quotas_limit_supplement_and_strategy():
    """补充类最多 3 条、策略类最多 2 条，缺失技能不进入高优先级。"""
    fact = "我负责 Python 接口开发，通过测试验证延迟。"

    class QuotaModel:
        """返回超量补充类、策略类和重复优先级建议。"""

        def call(self, stage, data):
            """返回 4 条补充建议和 3 条技能缺失策略建议。"""
            improvements = [
                {
                    "priority": "medium" if index else "high",
                    "category": "项目",
                    "issue": f"补充真实细节 {index}",
                    "action": "补充真实做法。",
                }
                for index in range(4)
            ]
            improvements.extend(
                {
                    "priority": "high",
                    "category": "技能",
                    "issue": f"缺少技能 Redis {index}",
                    "action": "确认是否真实使用过。",
                }
                for index in range(3)
            )
            return {
                "duties": ["负责接口开发"],
                "required": ["要求 Python"],
                "bonus": [],
                "rewrite": data["fact"],
                "improvements": improvements,
            }

    result = classify(
        Analysis(
            fact=fact,
            jd="负责接口开发；要求 Python",
            role="后端开发",
            confirmed=True,
        ),
        QuotaModel(),
    )
    improvements = result["improvements"]
    assert sum(item["mode"] == "supplement" for item in improvements) <= 3
    assert sum(item["mode"] == "strategy" for item in improvements) <= 2
    assert all(
        item["priority"] != "high"
        for item in improvements
        if item["mode"] == "strategy"
    )
    assert len(improvements) <= 10


def test_reflow_joins_wrapped_lines_without_merging_structure():
    """续行按中英文边界合并，标题、字段、日期项目头、列表项与元信息保持独立。"""
    text = (
        "个人信息\n"
        "姓名：李四\n"
        "项目经历\n"
        "项目名称：智能检索平台\n"
        "我负责接口平台的需求分析与方案设计\n"
        "并完成核心模块开发和测试。\n"
        "- 使用 Python 完成接口开发\n"
        "项目二 2026.01 - 2026.06\n"
        "负责检索服务开发。\n"
        "【项目经历】\n"
        "组织：示例团队；角色：后端开发；时间：2026.06；技术：Python\n"
        "我负责接口开发与测试。"
    )
    lines = reflow_lines(text).splitlines()
    assert "我负责接口平台的需求分析与方案设计并完成核心模块开发和测试。" in lines
    assert "项目名称：智能检索平台" in lines
    assert "项目二 2026.01 - 2026.06" in lines
    assert "- 使用 Python 完成接口开发" in lines
    assert "【项目经历】" in lines
    assert "组织：示例团队；角色：后端开发；时间：2026.06；技术：Python" in lines
    assert "我负责接口开发与测试。" in lines
    parsed = sections_v2(
        "项目经历\n我负责接口平台的需求分析与方案设计\n并完成核心模块开发和测试。"
    )
    assert parsed and parsed[0]["title"] == "项目经历"
    assert "需求分析与方案设计并完成核心模块开发和测试" in parsed[0]["text"]
