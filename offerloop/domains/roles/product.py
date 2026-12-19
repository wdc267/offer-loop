"""Role profiles, bounded JD analysis and user-selected sources."""

import hashlib
import json
import os
import re
import tempfile
from collections import Counter
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

import httpx
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field, ConfigDict
from starlette.concurrency import run_in_threadpool
from mini_agent.mini_agent.knowledge import KnowledgeStore
from offerloop.infrastructure.storage import connect, load
from offerloop.domains.resumes.resumes import extract, get_resume, MAX_FACT
from offerloop.runtime.models import LiveModel
from offerloop.runtime.privacy import anonymize, private_terms
from offerloop.domains.resumes.resume_scores import (
    evaluate_writing,
    experience_clauses,
    is_education_line,
    is_meta_line,
    parse_fact_blocks,
    skill_clauses,
)
from offerloop.domains.knowledge.library import initialize_library
from offerloop.infrastructure.files import LocalFiles

DEFAULT_ROLE = "AI 应用开发"
ROLES = {
    DEFAULT_ROLE: "检索、模型调用、评测与失败处理",
    "后端开发": "接口设计、数据库事务、并发与缓存",
    "前端开发": "组件状态、交互、可访问性与性能",
    "测试开发": "测试设计、接口自动化与缺陷定位",
    "运维开发": "Linux、网络、监控与故障恢复",
    "央国企信息技术": "计算机基础、信息系统与结构化表达",
    "银行科技": "业务连续性、数据保护、风险控制与开发",
}

# 内置岗位的默认 JD 参考 BOSS直聘、智联招聘、牛客及企业招聘官网公开信息整理，
# 仅作练习模板，不代表任一企业或岗位的实时招聘要求。
ROLE_JDS = {
    DEFAULT_ROLE: (
        "【岗位职责】\n"
        "1. 负责大模型应用的需求分析、方案设计与落地，围绕 RAG 检索增强、Agent 工具调用、知识库问答和内容生成等场景完成 Prompt 设计、工作流编排与效果评测。\n"
        "2. 建设测试问题集与评测指标，分析召回准确率、回答质量、延迟和调用成本，持续迭代线上效果。\n"
        "3. 与产品、后端和算法团队协作完成接口集成、权限控制、部署监控与线上问题排查。\n"
        "【任职要求】\n"
        "1. 计算机相关专业本科及以上，熟悉 Python，掌握 HTTP、数据库与 Linux 基础。\n"
        "2. 理解大语言模型与 Transformer 基本原理，熟悉至少一种主流模型 API 或应用开发框架。\n"
        "3. 具备向量检索、Embedding、Prompt Engineering、Function Calling 或工作流编排的实践经验，能独立完成模块开发、测试与文档。\n"
        "【加分项】\n"
        "有 RAG 或 Agent 上线项目、模型微调、评测体系建设、Docker/Kubernetes 部署或开源作品经验。"
    ),
    "后端开发": (
        "【岗位职责】\n"
        "1. 负责核心业务系统的后端架构设计、领域建模、接口开发与持续迭代，覆盖交易、订单、库存、支付、履约、售后或中台等业务场景，编写设计、接口和数据库文档。\n"
        "2. 基于 Spring Boot/Spring Cloud/MyBatis 或 Go/Python 服务框架实现微服务与公共组件，明确服务边界、调用关系、幂等与降级策略。\n"
        "3. 负责数据库设计、SQL 与索引优化、事务与锁处理，合理使用 Redis 缓存、消息队列和分布式锁，处理缓存一致性、消息可靠投递与重复消费。\n"
        "4. 参与高并发、高可用与分布式系统建设，开展容量评估、限流熔断、灰度发布、容灾降级和性能调优，保障系统稳定运行。\n"
        "5. 建设监控告警、日志追踪与线上问题排查机制，参与故障复盘、代码评审、技术方案评审和研发规范落地。\n"
        "6. 配合产品、前端、测试、运维和算法团队完成需求拆解、联调、自动化测试、CI/CD 与投产变更。\n"
        "【任职要求】\n"
        "1. 本科及以上，计算机、软件工程等相关专业；社招通常要求 3 年以上后端开发经验，校招重视计算机基础与项目实践。\n"
        "2. 熟练掌握 Java、Go 或 Python 中至少一门，理解集合、IO、多线程/协程、JVM/运行时基础与常见设计模式，具备良好的编码规范。\n"
        "3. 熟悉 Spring Boot/Spring Cloud/MyBatis 或 Gin/Go-Zero 等框架，理解微服务、RPC、注册发现、配置中心与分布式事务基本概念。\n"
        "4. 熟悉 MySQL/PostgreSQL 等关系型数据库，掌握 SQL 优化、索引原理、事务隔离级别、锁与 MVCC，了解分库分表及读写分离。\n"
        "5. 熟悉 Redis 常用数据结构、过期淘汰、持久化、缓存穿透/击穿/雪崩与双写一致性，了解 Kafka/RabbitMQ/RocketMQ 等消息队列。\n"
        "6. 掌握 HTTP/TCP、数据结构、算法、操作系统和 Linux 常用命令，熟悉 Git、Docker/Kubernetes、Jenkins/GitLab CI 等工程化工具。\n"
        "【加分项】\n"
        "1. 有高并发（如万级/十万级 QPS）、分布式系统、微服务治理、性能调优或线上稳定性治理经验。\n"
        "2. 有云原生、Service Mesh、可观测性、分布式缓存/存储、消息推送或搜推/结算等复杂业务系统经验。\n"
        "3. 有 AI 应用、Agent/RAG、AI Coding 工具提效经验，或有开源项目、技术博客、技术方案主导经历。\n"
        "【常见技术栈】\n"
        "Java/Spring Boot/Spring Cloud/MyBatis、Go/Gin/Go-Zero、Python、MySQL/PostgreSQL、Redis、Kafka/RabbitMQ/RocketMQ、Elasticsearch、Docker/Kubernetes、Linux、Git、CI/CD。\n"
        "【常见业务方向】\n"
        "交易/订单/支付/库存/履约/售后、电商与本地生活、金融科技、企业 SaaS、基础架构与中间件、消息推送与搜索推荐。"
    ),
    "前端开发": (
        "【岗位职责】\n"
        "1. 负责 Web、H5、小程序等页面与业务功能开发，将产品需求和设计稿转化为可维护的前端实现。\n"
        "2. 封装复用组件，维护或建设前端工程化配置，提升开发效率和代码质量。\n"
        "3. 优化页面加载、渲染和交互性能，处理兼容性与移动端适配。\n"
        "4. 与产品、设计、后端协作联调，参与代码评审、问题排查和体验改进。\n"
        "【任职要求】\n"
        "1. 本科及以上，计算机相关专业，掌握 HTML、CSS、JavaScript（ES6+）和 TypeScript。\n"
        "2. 熟练使用 Vue3 或 React 至少一种及其状态管理、路由生态，理解组件化和响应式原理。\n"
        "3. 熟悉 Vite/Webpack、Git、浏览器渲染与 HTTP 基础，具备接口联调、调试与测试意识。\n"
        "【加分项】\n"
        "有性能指标优化、跨端或小程序、Node.js、前端测试、可访问性或 XSS/CSRF 防护经验，能使用 AI Coding 工具提升效率。"
    ),
    "测试开发": (
        "【岗位职责】\n"
        "1. 参与需求评审，制定测试计划、策略与用例，覆盖功能、接口、性能、兼容性和异常场景。\n"
        "2. 设计并维护接口、UI 与端到端自动化测试及测试工具，接入 CI/CD 和测试环境。\n"
        "3. 搭建测试数据与 Mock 服务，跟踪缺陷并协助研发定位，输出测试报告与风险结论。\n"
        "4. 推动质量流程、测试覆盖率和回归效率持续改进。\n"
        "【任职要求】\n"
        "1. 本科及以上，计算机相关专业，熟悉 Java、Python、Go 或 JavaScript 至少一门，能编写脚本和自动化框架。\n"
        "2. 熟悉 HTTP、数据库 SQL、Linux 常用命令与网络基础。\n"
        "3. 掌握 Pytest/JUnit/TestNG、Selenium/Playwright、Postman、JMeter 等至少一类测试工具，具备问题分析与沟通协作能力。\n"
        "【加分项】\n"
        "有测试平台、精准测试、性能与稳定性测试、移动端或金融业务测试经验，了解 AI 辅助测试实践。"
    ),
    "运维开发": (
        "【岗位职责】\n"
        "1. 负责 Linux 服务器、容器平台与中间件的部署、配置、监控和故障处理，保障服务稳定运行。\n"
        "2. 建设 CI/CD 流水线、基础设施自动化和发布回滚流程，维护标准化镜像与环境。\n"
        "3. 开发或维护运维工具与平台，完善监控告警、日志、CMDB 和容量管理。\n"
        "4. 参与故障复盘、安全加固、备份容灾与资源成本优化。\n"
        "【任职要求】\n"
        "1. 本科及以上，计算机相关专业，熟悉 Linux、TCP/IP、HTTP 与 Shell。\n"
        "2. 掌握 Python 或 Go 至少一门，能编写自动化脚本或工具。\n"
        "3. 熟悉 Docker/Kubernetes、Nginx、Git 与 Jenkins/GitLab CI，了解 Prometheus、Zabbix 或 ELK 等监控日志组件及 MySQL/Redis 基础运维。\n"
        "【加分项】\n"
        "有云原生或多云、Terraform/Ansible、高可用与灾备、GPU 或大数据集群运维经验，或有运维平台开源项目。"
    ),
    "央国企信息技术": (
        "【岗位职责】\n"
        "1. 参与信息系统需求分析、方案论证、模块开发、测试与上线，负责系统运行维护、网络与数据安全、信息化项目管理及用户支持。\n"
        "2. 编写技术方案、设计文档、操作手册与汇报材料，配合完成采购、等保合规、信创适配和跨部门协调。\n"
        "3. 跟踪数字化与人工智能技术，推动成果在业务场景中落地。\n"
        "【任职要求】\n"
        "1. 本科及以上（部分岗位要求硕士），计算机、软件工程、电子信息、自动化等相关专业，应届生需按要求按时取得学历学位。\n"
        "2. 掌握至少一门编程语言与数据库基础，熟悉 Linux、网络和常用办公及文档工具。\n"
        "3. 具备良好的逻辑分析、沟通协作、文档写作与责任意识，符合招聘单位政审、体检等基本条件。\n"
        "【加分项】\n"
        "有信创软硬件适配、国产数据库与中间件、网络安全或项目管理证书、学生干部或竞赛经历，以及大数据、AI 项目实践。"
    ),
    "银行科技": (
        "【岗位职责】\n"
        "1. 参与银行核心、信贷、渠道、数据平台或风控系统的设计、开发、测试与运维。\n"
        "2. 基于 Java 与微服务实现业务功能，参与接口、数据库、缓存、消息队列和批处理开发。\n"
        "3. 配合需求与合规要求完成数据安全、权限控制、监管报送和投产变更，参与性能调优、容灾演练与生产问题排查。\n"
        "4. 编写设计、接口、操作与投产文档，与业务、测试和运维团队协作交付。\n"
        "【任职要求】\n"
        "1. 本科及以上，计算机、软件工程等相关专业，熟悉 Java 及 Spring Boot/Spring Cloud/MyBatis 或同类技术。\n"
        "2. 掌握数据库 SQL、事务与索引基础，了解 Linux、Redis、消息队列、分布式和微服务概念。\n"
        "3. 具备规范意识与沟通协作能力，能适应驻场、投产或轮值安排。\n"
        "【加分项】\n"
        "有银行核心、信贷、支付或监管报送经验，熟悉分布式事务与高并发、国产数据库和操作系统、信创适配，或具备数据开发与安全合规经验。"
    ),
}


def clause_spans(text):
    """Locate each non-empty statement with exact offsets in the source text."""
    spans = []
    for match in re.finditer(r"[^。；;\n]+", text or ""):
        raw = match.group(0)
        quote = raw.strip()
        if quote:
            offset = match.start() + len(raw) - len(raw.lstrip())
            spans.append({"start": offset, "end": offset + len(quote), "quote": quote})
    return spans


def clauses(text):
    """Preserve full statements as evidence units."""
    return [span["quote"] for span in clause_spans(text)]


def _is_structural(quote):
    """判断条款是否只是档案标题、个人信息标签或字段元信息。

    参数：
        quote: 待判断的条款文本。
    返回值：
        属于标题、个人信息标签、教育信息行或字段元信息时返回 True。
    """
    text = (quote or "").strip()
    if not text:
        return True
    if re.fullmatch(
        r"(?:个人信息|教育背景|教育经历|项目经历|项目经验|实习经历|工作经历|"
        r"专业技能描述|专业技能|技能描述|技能清单|简历正文)",
        text,
    ):
        return True
    return is_meta_line(text) or is_education_line(text)


def _has_structural(text):
    """判断经历文本是否包含档案标题或字段元信息。

    参数：
        text: 待检查的经历文本。
    返回值：
        至少有一个条款属于标题或元信息时返回 True。
    """
    return any(_is_structural(span["quote"]) for span in clause_spans(text))


def _content_spans(text):
    """返回项目、实习和工作正文中可供建议引用和重排的条款。

    参数：
        text: 已确认经历文本。
    返回值：
        只来自项目/实习/工作/开源版块的 span 列表；没有可用正文时返回空列表。
    """
    return [{"quote": quote} for quote in experience_clauses(text)]


def _content_clauses(text):
    """提取经历中可供分析与定位的正文句子列表。

    参数：
        text: 已确认经历文本。
    返回值：
        过滤掉标题和元信息后的正文字符串列表。
    """
    return [span["quote"] for span in _content_spans(text)]


def locate(quote, source, sections=None):
    """Return exact offsets and optional resume section for an existing quote."""
    start = source.find(quote)
    if start < 0:
        return None
    location = {"start": start, "end": start + len(quote), "quote": quote}
    if sections:
        for index, section in enumerate(sections):
            text = section.get("text", "")
            if quote in text:
                offset = text.find(quote)
                location.update(
                    section_index=index,
                    section_title=section.get("title"),
                    section_start=offset,
                    section_end=offset + len(quote),
                )
                break
    return location


def fact_provenance(fact, resume=None):
    """Build stable fact ID and version metadata for analysis and rewrite links."""
    if resume:
        return {
            "fact_id": "resume:" + str(resume["id"]),
            "fact_version": resume["revision"],
            "resume_id": str(resume["id"]),
            "resume_revision": resume["revision"],
        }
    digest = hashlib.sha256(fact.encode()).hexdigest()
    return {
        "fact_id": "pasted:" + digest[:16],
        "fact_version": digest,
        "resume_id": None,
        "resume_revision": None,
    }


def rewrite_provenance(fact, rewrite, base, sections=None):
    """Map every rewritten clause back to its original paragraph and fact version."""
    original = clause_spans(fact)
    used = set()
    mapping = []
    for rewritten_index, out in enumerate(clause_spans(rewrite)):
        for index, item in enumerate(original):
            if index in used or item["quote"] != out["quote"]:
                continue
            used.add(index)
            original_location = locate(item["quote"], fact, sections)
            mapping.append(
                {
                    "rewritten_index": rewritten_index,
                    "rewritten_start": out["start"],
                    "rewritten_end": out["end"],
                    "rewritten_quote": out["quote"],
                    "original_index": index,
                    "original": original_location,
                    "fact_id": base["fact_id"],
                    "fact_version": base["fact_version"],
                }
            )
            break
    return {
        **base,
        "original_paragraph": locate(fact, fact, sections)
        if fact
        else {"start": 0, "end": 0, "quote": ""},
        "clauses": mapping,
    }


def role_profiles(con):
    """Resolve stable built-in keys to user-edited target drafts."""
    saved = {
        r["key"]: dict(r)
        for r in con.execute(
            "SELECT m.key,t.* FROM template_targets m JOIN targets t ON t.id=m.target_id"
        )
    }
    return [
        {
            "key": key,
            "focus": focus,
            **saved.get(
                key,
                {
                    "id": None,
                    "name": key,
                    "jd": ROLE_JDS.get(key, focus),
                    "revision": 0,
                },
            ),
        }
        for key, focus in ROLES.items()
        if not con.execute(
            "SELECT 1 FROM disabled_roles WHERE key=?", (key,)
        ).fetchone()
    ]


def safe_rewrite(fact, proposed):
    """Restrict generated edits to permutations of the original facts."""
    return (
        isinstance(proposed, str)
        and len(proposed) <= MAX_FACT
        and Counter(clauses(fact)) == Counter(clauses(proposed))
    )


def _clause_key(text):
    """生成用于容错匹配的条款键，忽略序号、空白和常见标点差异。

    参数：
        text: 待匹配的条款文本。
    返回值：
        归一化后的字符串键。
    """
    value = re.sub(r"^\s*\d+\s*[.、)）]\s*", "", str(text or ""))
    return re.sub(r"[\s，,。；;：:、.（）()【】\[\]“”\"'‘’!！?？]", "", value).lower()


def _align_jd_groups(parts, groups, defaults):
    """把模型分类结果对齐到原始 JD 条款，缺失条款按本地规则补齐。

    参数：
        parts: JD 原始条款列表。
        groups: 模型返回的 duties、required、bonus 三组结果。
        defaults: 每条原始条款的本地默认分组名称。
    返回值：
        对齐后的 duties、required、bonus 字典；结构非法或未匹配任何原句时返回 None。
    """
    names = ("duties", "required", "bonus")
    if len(groups) != 3 or not all(isinstance(group, list) for group in groups):
        return None
    keys = [_clause_key(part) for part in parts]
    assigned = {}
    matched = 0
    for name, group in zip(names, groups):
        for item in group:
            if not isinstance(item, str):
                return None
            index = next(
                (
                    i
                    for i, part in enumerate(parts)
                    if i not in assigned and part == item
                ),
                None,
            )
            if index is None:
                key = _clause_key(item)
                index = next(
                    (
                        i
                        for i, part_key in enumerate(keys)
                        if i not in assigned and key and part_key == key
                    ),
                    None,
                )
            if index is not None:
                assigned[index] = name
                matched += 1
    if parts and matched == 0:
        return None
    result = {name: [] for name in names}
    for index, part in enumerate(parts):
        result[assigned.get(index, defaults[index])].append(part)
    return result


def _rewrite_from_order(fact, order):
    """按模型给出的原句下标排列重建只重排原句的安全改写。

    参数：
        fact: 已确认经历原文。
        order: 模型返回的原句下标数组。
    返回值：
        合法重排后的文本；下标缺失、重复或越界时返回 None。
    """
    originals = clauses(fact)
    if not isinstance(order, list) or len(order) != len(originals):
        return None
    if any(isinstance(index, bool) or not isinstance(index, int) for index in order):
        return None
    if sorted(order) != list(range(len(originals))):
        return None
    if not originals or order == list(range(len(originals))):
        return fact
    if _has_structural(fact):
        return None
    candidate = "。".join(originals[index] for index in order)
    return candidate if safe_rewrite(fact, candidate) else None


def _rewrite_from_text(fact, proposed):
    """从模型改写文本中还原安全顺序，容忍轻微标点或措辞差异。

    参数：
        fact: 已确认经历原文。
        proposed: 模型返回的 rewrite 文本。
    返回值：
        仅由原句重排得到的安全改写；无法对应原文时返回 None。
    """
    if not isinstance(proposed, str) or not proposed.strip():
        return None
    if _has_structural(fact):
        return fact if proposed.strip() == fact.strip() else None
    if safe_rewrite(fact, proposed):
        return proposed
    originals = clauses(fact)
    outputs = clauses(proposed)
    if not originals or not outputs:
        return None
    used = set()
    order = []
    for output in outputs:
        index = next(
            (
                i
                for i, original in enumerate(originals)
                if i not in used and original == output
            ),
            None,
        )
        if index is None:
            key = _clause_key(output)
            index = next(
                (
                    i
                    for i, original in enumerate(originals)
                    if i not in used and _clause_key(original) == key
                ),
                None,
            )
        if index is None:
            scores = [
                (
                    SequenceMatcher(
                        None, _clause_key(output), _clause_key(original)
                    ).ratio(),
                    i,
                )
                for i, original in enumerate(originals)
                if i not in used
            ]
            best = max(scores, default=(0, -1))
            if best[0] >= 0.75:
                index = best[1]
        if index is None:
            return None
        used.add(index)
        order.append(index)
    if not order:
        return None
    order.extend(index for index in range(len(originals)) if index not in used)
    if order == list(range(len(originals))):
        return fact
    candidate = "。".join(originals[index] for index in order)
    return candidate if safe_rewrite(fact, candidate) else None


ANALYSIS_CATEGORIES = ("项目", "技能", "内容", "表达")


def _grounded_text(text, allowed):
    """检查模型生成的英文技术词和数字是否都能在允许原文中找到。

    参数：
        text: 待检查的模型文本。
        allowed: 允许引用的原文内容。
    返回值：
        通过检查返回 True，出现原文外技术词或数字时返回 False。
    """

    def terms(value):
        """提取长度不少于 2 的英文技术词并归一化。

        参数：
            value: 待提取单词的文本。
        返回值：
            小写且去除首尾点号和连字符的英文单词集合。
        """
        tokens = {
            token.lower().rstrip(".-")
            for token in re.findall(r"[A-Za-z][A-Za-z0-9+#.\-]*", value or "")
        }
        return {token for token in tokens if len(token) >= 2}

    if not terms(text) <= terms(allowed):
        return False
    numbers = set(re.findall(r"\d+(?:\.\d+)?", text or ""))
    allowed_numbers = set(re.findall(r"\d+(?:\.\d+)?", allowed or ""))
    return numbers <= allowed_numbers


def _short_join(values, limit=5):
    """把字符串列表截短拼接为中文顿号列表。

    参数：
        values: 待拼接的字符串序列。
        limit: 最多保留的条目数。
    返回值：
        顿号分隔的文本；超出上限时末尾追加“ 等”。
    """
    shown = "、".join(values[:limit])
    return shown + (" 等" if len(values) > limit else "")


SKILL_CONTEXT = re.compile(
    r"要求|熟悉|掌握|了解|理解|具备|熟练|精通|使用|应用|实践|经验|优先|会|能"
)
ENGLISH_STOPWORDS = {
    "a",
    "an",
    "and",
    "are",
    "as",
    "at",
    "be",
    "by",
    "experience",
    "familiar",
    "for",
    "from",
    "in",
    "is",
    "of",
    "on",
    "or",
    "plus",
    "responsible",
    "the",
    "to",
    "using",
    "with",
    "year",
    "years",
}
# 只收录明确的技能名词，避免从“模块开发、测试与文档”抽出泛化词“测试”。
ENGLISH_TOKEN = re.compile(r"(?<![A-Za-z0-9])[A-Za-z][A-Za-z0-9+#.\-]*(?![A-Za-z0-9])")
SKILL_PHRASES = tuple(
    (
        "Prompt Engineering",
        "Function Calling",
        "Tool Calling",
        "Chain of Thought",
        "Machine Learning",
        "Deep Learning",
        "Large Language Models",
        "Large Language Model",
        "Natural Language Processing",
        "Computer Vision",
        "Spring Boot",
        "Spring Cloud",
        "React Native",
        "Power BI",
        "Data Mining",
        "Knowledge Graph",
        "Vector Database",
        "Retrieval Augmented Generation",
        "Unit Testing",
    )
)
# 只收录明确的技能名词，避免从“模块开发、测试与文档”抽出泛化词“测试”。
CONTROLLED_SKILLS = tuple(
    sorted(
        {
            "大语言模型",
            "向量检索",
            "工作流编排",
            "模型微调",
            "评测体系",
            "数据库",
            "网络",
            "算法",
            "缓存",
            "并发",
            "数据结构",
            "操作系统",
            "消息队列",
            "微服务",
            "分布式",
            "高并发",
            "自动化测试",
            "性能测试",
            "单元测试",
            "测试平台",
            "项目管理",
            "沟通协作",
            "文档写作",
            "开源作品",
        }
    )
)
VALIDATION_WORDS = "验证|评测|测试|日志|对照|样例|复现"
RULE_TOPICS = {
    "verification": r"验证|评测|测试|复现|日志|对照",
    "contribution": r"个人贡献|个人负责|负责边界|独立完成|主导",
    "implementation": r"实现方法|实现过程|关键步骤|技术方案",
    "reason": r"选型|为什么|权衡|相比|技术选择",
    "goal": r"业务目标|使用场景|解决.*问题",
    "result": r"结果|限制|收益|不足|指标",
    "structure": r"分句|拆分|断句|结构",
    "tech": r"技术名称|具体技术|技术名",
    "skill_showcase": r"前置|技能.*经历|绑定证据|技能栏",
    "tech_case": r"大小写|技术名词",
    "split_duty": r"拆分|单条|职责.*一个|一条.*一个",
    "tech_arch": r"技术架构|科普|无效解释",
    "project_intro": r"项目简介|压缩.*三行|简介",
    "skill_focus": r"技能栏|专业技能|核心技能|精简",
    "self_eval": r"个人评价|自我评价|空泛形容词",
    "vague": r"模糊描述|具体角色|什么角色",
    "limit_duty": r"超过 8 条|保留重点|筛选",
    "diverse_duty": r"职责方向|性能优化.*排查|集中.*优化",
    "work_order": r"时间倒序|倒序",
    "personal_info": r"个人信息",
    "job_intent": r"求职意向|期望职位|期望城市",
    "education_complete": r"教育经历.*要素|学历.*专业.*学校|补全教育",
    "campus_trim": r"校园经历",
    "open_source": r"开源项目",
}


def _text_quality(text):
    """检查模型生成的文本是否存在明显重复标点、异常断句或未闭合符号。

    参数：
        text: 待检查的模型文本。
    返回值：
        文本非空且无明显标点、括号、引号或控制字符问题时返回 True。
    """
    if not isinstance(text, str) or not text.strip():
        return False
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", text):
        return False
    if re.search(r"([，,。；;：:、！？!?])\1", text):
        return False
    if re.search(r"[，,、]\s*[。；;：:]|[。；;：:]\s*[，,、]", text):
        return False
    if re.match(r"^[，,。；;：:、！？!?]", text):
        return False
    if re.search(r"[，,、：:]$", text):
        return False
    pairs = {"（": "）", "(": ")", "【": "】", "[": "]", "{": "}", "《": "》"}
    stack = []
    for character in text:
        if character in pairs:
            stack.append(pairs[character])
        elif character in pairs.values():
            if not stack or stack.pop() != character:
                return False
    if stack:
        return False
    if text.count("“") != text.count("”") or text.count('"') % 2:
        return False
    return True


def _skill_pattern(skill):
    """为技能名称生成英文边界和空白容错匹配正则。

    参数：
        skill: 技能名称，可包含空格或中英文。
    返回值：
        可用于 JD 与经历匹配的正则字符串。
    """
    tokens = [part for part in re.split(r"\s+", (skill or "").strip()) if part]
    body = r"\s+".join(re.escape(token) for token in tokens)
    prefix = r"(?<![A-Za-z0-9])" if re.match(r"[A-Za-z0-9]", skill or "") else ""
    suffix = r"(?![A-Za-z0-9])" if re.search(r"[A-Za-z0-9]$", skill or "") else ""
    return prefix + body + suffix


def _extract_skills(parts):
    """从 JD 条款中提取英文技术短语和受控中文技能词。

    参数：
        parts: 已归类的 JD 条款列表，例如必备项或加分项。
    返回值：
        去重后的技能名称列表；保留 Prompt Engineering 等多词短语，不拆分单词。
    """
    result = []
    seen = set()

    def add(skill):
        """按不区分大小写的键去重并保留首次出现的技能写法。

        参数：
            skill: 候选技能名称。
        返回值：
            无；新技能会追加到 result。
        """
        value = re.sub(r"\s+", " ", (skill or "").strip())
        key = value.lower()
        if value and key not in seen:
            seen.add(key)
            result.append(value)

    for part in parts:
        text = str(part or "")
        if not text.strip():
            continue
        context = bool(SKILL_CONTEXT.search(text)) or not re.search(
            r"[一-鿿]{2,}", text
        )
        if context:
            tokens = list(ENGLISH_TOKEN.finditer(text))
            index = 0
            while index < len(tokens):
                phrase = None
                for candidate in SKILL_PHRASES:
                    words = candidate.split()
                    end = index + len(words)
                    if end > len(tokens):
                        continue
                    matched = all(
                        tokens[index + offset].group(0).lower() == words[offset].lower()
                        for offset in range(len(words))
                    )
                    if not matched:
                        continue
                    adjacent = all(
                        not text[
                            tokens[index + offset].end() : tokens[
                                index + offset + 1
                            ].start()
                        ].strip()
                        for offset in range(len(words) - 1)
                    )
                    if adjacent:
                        phrase = candidate
                        break
                if phrase:
                    add(phrase)
                    index += len(phrase.split())
                    continue
                token = tokens[index].group(0)
                index += 1
                if token.lower() in ENGLISH_STOPWORDS:
                    continue
                if len(token) == 1 and not token.isupper():
                    continue
                add(token)
        masked = text
        for term in CONTROLLED_SKILLS:
            if term in masked:
                add(term)
                masked = masked.replace(term, " " * len(term))
    return result


def _evaluate_skills(skills, fact_clauses):
    """对照经历正文判断每项技能是有实践依据、说明不足还是缺少记录。

    参数：
        skills: 待评估的技能列表。
        fact_clauses: 已确认经历的正文句子列表。
    返回值：
        (matched, weak, missing, evidence) 四元组；evidence 映射技能到命中原句列表。
    """
    matched, weak, missing = [], [], []
    evidence = {}
    for skill in skills:
        pattern = _skill_pattern(skill)
        hits = [s for s in fact_clauses if re.search(pattern, s, re.I)]
        evidence[skill] = hits
        if not hits:
            missing.append(skill)
        elif any(
            re.search("实现|负责|优化|使用|完成|开发|构建|设计", s)
            and not re.search("没有|未使用|未做|不会|未掌握", s)
            for s in hits
        ):
            matched.append(skill)
        else:
            weak.append(skill)
    return matched, weak, missing, evidence


def _pick_quote(spans, pattern=None):
    """从经历正文条款中挑选适合作为建议原文的句子。

    参数：
        spans: 正文条款 span 列表。
        pattern: 可选的优先匹配正则。
    返回值：
        优先匹配 pattern 且不是短字段标签的原句；没有匹配时退回第一句或空字符串。
    """
    quotes = [span["quote"] for span in spans]
    non_label = [
        quote for quote in quotes if not re.match(r"^[^：:\n]{1,12}[：:]", quote)
    ]
    pool = non_label or quotes
    if pattern:
        for quote in pool:
            if re.search(pattern, quote):
                return quote
        for quote in quotes:
            if re.search(pattern, quote):
                return quote
    return pool[0] if pool else ""


def _make_rule(
    fact,
    sections,
    whole_fact,
    *,
    issue,
    category,
    action,
    kind,
    priority,
    mode,
    original="",
    evidence="",
    jd_location=None,
    rule="",
    title=None,
    rewrite="",
):
    """构造一条字段完整并可定位原文的本地规则建议。

    参数：
        fact: 已确认经历原文。
        sections: 可选简历分段。
        whole_fact: 整段经历的定位信息。
        issue: 问题描述。
        category: 项目/技能/内容/表达。
        action: 可执行的改写或补充行动。
        kind: 建议来源类型。
        priority: high/medium/low。
        mode: rewrite 表示可直接改写现有经历，strategy 表示投递策略参考，
            supplement 表示需补充真实经历或学习。
        original: 可选对应原句。
        evidence: 可选依据文本。
        jd_location: 可选 JD 定位。
        rule: 本地规则标识，用于去重。
        title: 可选卡片标题。
        rewrite: 可直接采用的改写示例；为空表示只提供行动建议。
    返回值：
        完整建议字典。
    """
    location = locate(original, fact, sections) if original else whole_fact
    item = {
        "title": title or issue,
        "issue": issue,
        "category": category,
        "evidence": evidence or original or fact,
        "original": original,
        "rewrite": rewrite,
        "action": action,
        "kind": kind,
        "priority": priority,
        "mode": mode,
        "location": location or whole_fact,
        "jd_location": jd_location,
    }
    if rule:
        item["rule"] = rule
    return item


def _rubric_improvements(fact, spans, rating, sections, whole_fact, matched):
    """根据五维评分缺口生成与岗位无关的通用质量建议。

    参数：
        fact: 已确认经历原文。
        spans: 过滤元信息后的正文条款 span 列表。
        rating: evaluate_writing 生成的评分结果。
        sections: 可选简历分段。
        whole_fact: 整段经历的定位信息。
        matched: 已有实践依据的技能列表。
    返回值：
        按通用质量、验证和技能展示规则生成的建议列表。
    """
    gaps = {item["key"]: set(item["gaps"]) for item in rating["dimensions"]}
    project = gaps.get("project", set())
    completeness = gaps.get("completeness", set())
    structure = gaps.get("structure", set())
    expression = gaps.get("expression", set())
    items = []
    if (
        "效果验证" in project
        or "验证或复盘" in structure
        or "可核查结果或验证方法" in expression
    ):
        target = next(
            (
                span["quote"]
                for span in spans
                if not re.search(VALIDATION_WORDS, span["quote"])
            ),
            spans[0]["quote"] if spans else "",
        )
        items.append(
            _make_rule(
                fact,
                sections,
                whole_fact,
                rule="verification",
                kind="verification",
                priority="high",
                category="内容",
                mode="rewrite",
                issue="补充项目验证过程与结果",
                original=target,
                action=(
                    "选择一项真实实现，补充验证步骤、测试方法或失败样例；"
                    "没有测量数据时说明验证方式，保留未知数值，不要编造指标。"
                ),
            )
        )
    if "个人贡献" in project:
        items.append(
            _make_rule(
                fact,
                sections,
                whole_fact,
                rule="contribution",
                kind="rubric",
                priority="high",
                category="项目",
                mode="rewrite",
                issue="突出个人贡献与负责边界",
                original=_pick_quote(spans),
                action=(
                    "写清你亲自完成的模块、步骤或决策，以及与他人协作的接口；"
                    "只保留真实分工，不把团队成果全部写成个人成果。"
                ),
            )
        )
    if "实现方法" in project or "实现过程" in completeness:
        items.append(
            _make_rule(
                fact,
                sections,
                whole_fact,
                rule="implementation",
                kind="rubric",
                priority="medium",
                category="项目",
                mode="rewrite",
                issue="补充实现方法与关键步骤",
                original=_pick_quote(spans, r"实现|设计|构建|开发|负责|参与|完成"),
                action=(
                    "按“要解决的问题—采用的做法—我完成的步骤”补全实现过程，"
                    "让读者能看出方案如何落地。"
                ),
            )
        )
    if "技术选择原因" in project:
        items.append(
            _make_rule(
                fact,
                sections,
                whole_fact,
                rule="reason",
                kind="rubric",
                priority="medium",
                category="项目",
                mode="rewrite",
                issue="说明技术选型原因或权衡",
                original=_pick_quote(spans, r"[A-Za-z]{2,}|实现|设计|开发|负责"),
                action=(
                    "补充为什么选择该方案、比较过哪些替代方案以及考虑的限制"
                    "（性能、成本、复杂度等）；没有比较经历时写真实约束即可。"
                ),
            )
        )
    if "业务目标" in completeness:
        items.append(
            _make_rule(
                fact,
                sections,
                whole_fact,
                rule="goal",
                kind="rubric",
                priority="medium",
                category="内容",
                mode="rewrite",
                issue="补充项目业务目标或使用场景",
                original=_pick_quote(spans),
                action=(
                    "用一句话说明项目面向谁、解决什么问题或用于什么场景，"
                    "让技术细节有明确目标。"
                ),
            )
        )
    if "结果或限制" in completeness:
        items.append(
            _make_rule(
                fact,
                sections,
                whole_fact,
                rule="result",
                kind="rubric",
                priority="medium",
                category="内容",
                mode="rewrite",
                issue="补充可核查的结果或真实限制",
                original=_pick_quote(spans),
                action=(
                    "补充真实的结果、收益或已知限制；没有量化数据时写清验证方式"
                    "或不足，不要编造指标。"
                ),
            )
        )
    if "具体技术名称" in expression:
        items.append(
            _make_rule(
                fact,
                sections,
                whole_fact,
                rule="tech",
                kind="rubric",
                priority="medium",
                category="表达",
                mode="rewrite",
                issue="写出具体技术名称",
                original=_pick_quote(spans),
                action=(
                    "把泛泛的“相关技术”替换为真实使用的语言、框架或工具名称；"
                    "确实使用过再写，不确定就不写。"
                ),
            )
        )
    if "经历分句" in structure:
        items.append(
            _make_rule(
                fact,
                sections,
                whole_fact,
                rule="structure",
                kind="rubric",
                priority="low",
                category="表达",
                mode="rewrite",
                issue="拆分长句，按经历要点分句",
                original=_pick_quote(spans),
                action=(
                    "将长段拆成“背景或目标—个人做法—结果验证”等完整句子，"
                    "每句只表达一个重点，便于快速扫描。"
                ),
            )
        )
    if matched:
        target = ""
        for span in spans:
            if any(
                re.search(_skill_pattern(skill), span["quote"], re.I)
                for skill in matched
            ):
                target = span["quote"]
                break
        target = target or _pick_quote(spans)
        items.append(
            _make_rule(
                fact,
                sections,
                whole_fact,
                rule="skill_showcase",
                kind="rubric",
                priority="low",
                category="技能",
                mode="rewrite",
                issue="把匹配技能前置并绑定真实经历",
                original=target,
                action=(
                    "把与目标岗位最相关的 2–3 项技能放到经历开头或技能栏前列，"
                    "并在项目句里写清使用场景；其他岗位要求不必逐条硬凑。"
                ),
            )
        )
    return items


TECH_CANONICAL = {
    "java": "Java",
    "javascript": "JavaScript",
    "typescript": "TypeScript",
    "python": "Python",
    "go": "Go",
    "spring boot": "Spring Boot",
    "spring cloud": "Spring Cloud",
    "spring mvc": "Spring MVC",
    "mybatis": "MyBatis",
    "mysql": "MySQL",
    "postgresql": "PostgreSQL",
    "redis": "Redis",
    "kafka": "Kafka",
    "rabbitmq": "RabbitMQ",
    "rocketmq": "RocketMQ",
    "elasticsearch": "Elasticsearch",
    "docker": "Docker",
    "kubernetes": "Kubernetes",
    "linux": "Linux",
    "git": "Git",
    "http": "HTTP",
    "https": "HTTPS",
    "tcp": "TCP",
    "sql": "SQL",
    "jvm": "JVM",
    "html": "HTML",
    "css": "CSS",
    "vue": "Vue",
    "react": "React",
    "node.js": "Node.js",
    "nginx": "Nginx",
    "mongodb": "MongoDB",
    "prometheus": "Prometheus",
    "grafana": "Grafana",
    "jenkins": "Jenkins",
    "github": "GitHub",
    "gitlab": "GitLab",
    "rag": "RAG",
    "llm": "LLM",
    "api": "API",
    "sdk": "SDK",
    "prompt engineering": "Prompt Engineering",
    "function calling": "Function Calling",
    "c++": "C++",
    "c#": "C#",
}
TECH_CASING_PATTERN = re.compile(
    r"(?<![A-Za-z0-9])("
    + "|".join(
        r"\s+".join(re.escape(part) for part in token.split())
        for token in sorted(TECH_CANONICAL, key=len, reverse=True)
    )
    + r")(?![A-Za-z0-9])",
    re.I,
)
TYPO_CLAIM = re.compile(r"错别字|错字|别字|断句|语病")
VAGUE_PHRASE = re.compile(
    r"扮演了?很重要|重要角色|参与(?:了)?(?:相关|一些|部分)(?:工作|项目)|"
    r"负责(?:一些|相关|部分)(?:工作|项目)?|做了?(?:一些|很多|大量)|"
    r"有一定的|较强的|良好(?:的)?(?:沟通|团队)"
)
SELF_EVAL_CLICHE = re.compile(
    r"勤奋|吃苦|踏实|认真负责|责任心强|学习能力强|沟通能力强|"
    r"抗压能力|性格开朗|积极向上|吃苦耐劳"
)
TECH_EXPLANATION = re.compile(
    r"(?:是(?:一个|一种|一款|属于)?|主要用于|用于|提供了|可以帮助|用来|能够)"
    r".{0,40}(?:框架|组件|技术|工具|中间件|平台|库|数据库|缓存|消息队列|服务|"
    r"引擎|系统|容器)"
)
PERF_WORDS = re.compile(r"优化|排查|定位|性能|QPS|qps|响应时间|延迟|死锁|超时")
DATE_IN_LINE = re.compile(r"((?:19|20)\d{2})(?:[./年\-](\d{1,2}))?")


def _canonical_line(line):
    """规范一行中的常见技术名词大小写。

    参数：
        line: 待规范的技术名词所在行。
    返回值：
        (改写后文本, 变更对列表)；没有大小写差异时改写文本与原行相同。
    """
    changes = []

    def replace(match):
        """按受控词表替换单个技术名词并记录变更。"""
        raw = match.group(0)
        key = re.sub(r"\s+", " ", raw).lower()
        canonical = TECH_CANONICAL.get(key)
        if canonical and canonical != raw:
            changes.append((raw, canonical))
            return canonical
        return raw

    rewritten = TECH_CASING_PATTERN.sub(replace, line)
    return rewritten, changes


def _guide_tech_case(fact, blocks, sections, whole_fact):
    """生成技术名词大小写规范建议。

    参数：
        fact: 已确认经历原文。
        blocks: parse_fact_blocks 解析出的版块列表。
        sections: 可选简历分段。
        whole_fact: 整段经历的定位信息。
    返回值：
        命中大小写问题时返回一条可直接改写建议，否则返回空列表。
    """
    candidates = []
    for block in blocks:
        if block.get("kind") == "skills":
            candidates.extend(block.get("lines", []))
        for line in block.get("lines", []):
            if re.match(r"^技术\s*[：:]", line) and line not in candidates:
                candidates.append(line)
    for line in candidates:
        rewritten, changes = _canonical_line(line)
        if not changes or rewritten == line:
            continue
        pairs = "、".join(f"{old} → {new}" for old, new in changes[:4])
        return [
            _make_rule(
                fact,
                sections,
                whole_fact,
                rule="tech_case",
                kind="guide",
                priority="medium",
                category="技能",
                issue="规范技术名词大小写",
                original=line,
                rewrite=rewritten,
                mode="rewrite",
                action=f"统一技术名词大小写：{pairs}。",
            )
        ]
    return []


def _split_duty_points(line):
    """把一条职责按分号或动作分句拆成独立要点。

    参数：
        line: 待拆分的职责文本。
    返回值：
        至少两个要点时返回要点列表，否则返回空列表。
    """
    parts = [part.strip("。；; ") for part in re.split(r"[；;]", line) if part.strip()]
    if len(parts) < 2 and (
        len(line) >= 60
        or re.search(
            r"[，,]\s*(?:并|同时|以及|且)?(?:负责|参与|实现|开发|优化|设计|完成|构建|使用|排查|解决)",
            line,
        )
    ):
        parts = [
            part.strip("，,。；; ") for part in re.split(r"[，,]", line) if part.strip()
        ]
    return parts if len(parts) >= 2 else []


def _guide_split_duty(fact, blocks, sections, whole_fact):
    """生成职责拆分和单条精简建议。

    参数：
        fact: 已确认经历原文。
        blocks: parse_fact_blocks 解析出的版块列表。
        sections: 可选简历分段。
        whole_fact: 整段经历的定位信息。
    返回值：
        命中可拆分长职责时返回一条改写建议，否则返回空列表。
    """
    for block in blocks:
        if block.get("kind") not in ("project", "work", "open_source"):
            continue
        for line in block.get("lines", []):
            if is_meta_line(line) or len(line) < 40:
                continue
            points = _split_duty_points(line)
            if not points or (
                len(line) < 60 and not re.search(r"[；;]", line) and len(points) < 3
            ):
                continue
            rewrite = "\n".join(
                f"{index}. {point}" for index, point in enumerate(points, start=1)
            )
            return [
                _make_rule(
                    fact,
                    sections,
                    whole_fact,
                    rule="split_duty",
                    kind="guide",
                    priority="medium",
                    category="项目",
                    issue="拆分长职责，一条只写一个功能点",
                    original=line,
                    rewrite=rewrite,
                    mode="rewrite",
                    action="每条职责只保留一个功能点或模块，单条不超过三行，便于快速扫描。",
                )
            ]
    return []


def _guide_tech_arch(fact, blocks, sections, whole_fact):
    """生成删除技术科普解释、只保留技术名词的建议。

    参数：
        fact: 已确认经历原文。
        blocks: parse_fact_blocks 解析出的版块列表。
        sections: 可选简历分段。
        whole_fact: 整段经历的定位信息。
    返回值：
        命中技术解释句时返回一条改写建议，否则返回空列表。
    """
    for block in blocks:
        if block.get("kind") not in ("project", "work", "open_source"):
            continue
        for line in block.get("lines", []):
            if is_meta_line(line) or not re.search(r"[A-Za-z]{2,}", line):
                continue
            parts = [
                part.strip("，,。；; ")
                for part in re.split(r"[，,；;]", line)
                if part.strip()
            ]
            kept = [part for part in parts if not TECH_EXPLANATION.search(part)]
            if len(kept) == len(parts):
                continue
            rewrite = "；".join(kept).strip("；;。 ") + ("。" if kept else "")
            if not rewrite:
                names = re.findall(
                    r"[A-Z][A-Za-z0-9+#.-]*(?:\s+[A-Z][A-Za-z0-9+#.-]*)?", line
                )
                if names:
                    rewrite = "、".join(dict.fromkeys(names)) + "。"
            if not rewrite or rewrite == line:
                continue
            return [
                _make_rule(
                    fact,
                    sections,
                    whole_fact,
                    rule="tech_arch",
                    kind="guide",
                    priority="medium",
                    category="项目",
                    issue="技术架构只写技术名词，删除无效解释",
                    original=line,
                    rewrite=rewrite,
                    mode="rewrite",
                    action="技术栈直接列技术名词即可，删除框架/中间件是什么的科普说明。",
                )
            ]
    return []


def _guide_project_intro(fact, blocks, sections, whole_fact):
    """生成项目简介压缩建议。

    参数：
        fact: 已确认经历原文。
        blocks: parse_fact_blocks 解析出的版块列表。
        sections: 可选简历分段。
        whole_fact: 整段经历的定位信息。
    返回值：
        命中过长项目简介时返回一条改写建议，否则返回空列表。
    """
    for block in blocks:
        if block.get("kind") != "project":
            continue
        lines = [line for line in block.get("lines", []) if not is_meta_line(line)]
        if not lines:
            continue
        line = lines[0]
        if len(line) <= 90:
            continue
        first = re.split(r"(?<=[。！？])", line)[0].strip()
        if not first or first == line:
            first = ""
            for part in re.split(r"[，,；;]", line):
                candidate = (first + "，" + part) if first else part
                if len(candidate) > 80:
                    break
                first = candidate
            first = first.strip("，,；;。 ") + "。" if first else ""
        rewrite = first if first and first != line else ""
        return [
            _make_rule(
                fact,
                sections,
                whole_fact,
                rule="project_intro",
                kind="guide",
                priority="medium",
                category="项目",
                issue="项目简介压缩到三行内",
                original=line,
                rewrite=rewrite,
                mode="rewrite",
                action="项目介绍保留项目对象、核心场景和目标，控制在三行内，细节放到个人职责。",
            )
        ]
    return []


def _guide_skill_focus(fact, blocks, sections, whole_fact, matched):
    """生成专业技能精简与核心技能前置建议。

    参数：
        fact: 已确认经历原文。
        blocks: parse_fact_blocks 解析出的版块列表。
        sections: 可选简历分段。
        whole_fact: 整段经历的定位信息。
        matched: 已有实践依据的技能列表。
    返回值：
        技能栏过杂或过长时返回一条建议，否则返回空列表。
    """
    matched_keys = {skill.lower() for skill in matched}
    for block in blocks:
        if block.get("kind") != "skills":
            continue
        lines = [line for line in block.get("lines", []) if not is_meta_line(line)]
        joined = "；".join(lines)
        tokens = [
            token.strip()
            for token in re.split(r"[、,，;；|｜/]+", joined)
            if token.strip()
        ]
        detailed = any(
            re.search(r"用于|实现|负责|原理|工作流程|作用", line) and len(line) > 30
            for line in lines
        )
        if not detailed and len(tokens) < 12 and len(joined) <= 120:
            continue
        ordered = sorted(
            tokens,
            key=lambda token: 0 if token.lower() in matched_keys else 1,
        )
        rewrite = "、".join(ordered) if len(tokens) >= 2 else ""
        if rewrite:
            rewrite, _ = _canonical_line(rewrite)
        if rewrite == joined or not rewrite:
            rewrite = ""
        original = max(lines, key=len) if lines else ""
        return [
            _make_rule(
                fact,
                sections,
                whole_fact,
                rule="skill_focus",
                kind="guide",
                priority="medium",
                category="技能",
                issue="精简专业技能，突出核心技能",
                original=original,
                rewrite=rewrite,
                mode="rewrite",
                action="保留 3–5 项与目标方向最相关的核心技能并前置，不要把技能栏写成百科或项目细节。",
            )
        ]
    return []


def _guide_self_eval(fact, blocks, sections, whole_fact):
    """生成个人评价空泛表述改写建议。

    参数：
        fact: 已确认经历原文。
        blocks: parse_fact_blocks 解析出的版块列表。
        sections: 可选简历分段。
        whole_fact: 整段经历的定位信息。
    返回值：
        命中空泛个人评价时返回一条建议，否则返回空列表。
    """
    for block in blocks:
        if block.get("kind") != "self_eval":
            continue
        for line in block.get("lines", []):
            if not SELF_EVAL_CLICHE.search(line):
                continue
            return [
                _make_rule(
                    fact,
                    sections,
                    whole_fact,
                    rule="self_eval",
                    kind="guide",
                    priority="medium",
                    category="内容",
                    issue="替换个人评价中的空泛表述",
                    original=line,
                    rewrite="用 [补充真实项目/实习事例] 说明具体场景、个人行动和结果，删除勤奋、吃苦等空泛形容词。",
                    mode="rewrite",
                    action="选择 1–2 个真实经历举例说明能力，不写无法验证的性格评价。",
                )
            ]
    return []


def _guide_vague(fact, blocks, sections, whole_fact):
    """生成模糊表述具体化建议。

    参数：
        fact: 已确认经历原文。
        blocks: parse_fact_blocks 解析出的版块列表。
        sections: 可选简历分段。
        whole_fact: 整段经历的定位信息。
    返回值：
        命中模糊描述时返回一条补充建议，否则返回空列表。
    """
    for block in blocks:
        if block.get("kind") not in ("project", "work", "open_source"):
            continue
        for line in block.get("lines", []):
            if is_meta_line(line) or not VAGUE_PHRASE.search(line):
                continue
            return [
                _make_rule(
                    fact,
                    sections,
                    whole_fact,
                    rule="vague",
                    kind="guide",
                    priority="medium",
                    category="表达",
                    issue="避免模糊描述，写清角色、技术、场景和结果",
                    original=line,
                    action="把“很重要/参与相关工作”改为具体职责或个人角色，并补充真实技术、场景和结果。",
                    mode="supplement",
                )
            ]
    return []


def _guide_duty_mix(fact, blocks, sections, whole_fact):
    """生成职责数量与方向分布建议。

    参数：
        fact: 已确认经历原文。
        blocks: parse_fact_blocks 解析出的版块列表。
        sections: 可选简历分段。
        whole_fact: 整段经历的定位信息。
    返回值：
        命中职责过多或方向过于集中时返回相应建议列表。
    """
    clauses = []
    for block in blocks:
        if block.get("kind") not in ("project", "work", "open_source"):
            continue
        for line in block.get("lines", []):
            if is_meta_line(line):
                continue
            for match in re.finditer(r"[^。；;\n]+", line):
                quote = match.group(0).strip()
                if quote:
                    clauses.append(quote)
    items = []
    if len(clauses) > 8:
        items.append(
            _make_rule(
                fact,
                sections,
                whole_fact,
                rule="limit_duty",
                kind="guide",
                priority="low",
                category="项目",
                issue="个人职责超过 8 条，筛选保留重点",
                action="围绕岗位相关性和个人贡献保留 8 条左右，删除重复或边缘工作。",
                mode="strategy",
            )
        )
    perf = [quote for quote in clauses if PERF_WORDS.search(quote)]
    if len(clauses) >= 3 and len(perf) >= 3 and len(perf) * 10 >= len(clauses) * 6:
        items.append(
            _make_rule(
                fact,
                sections,
                whole_fact,
                rule="diverse_duty",
                kind="guide",
                priority="low",
                category="项目",
                issue="职责集中在性能优化或问题排查，补充功能/架构亮点",
                original=perf[0],
                action="保留代表性优化或排查项，同时从已有工作中挖掘功能设计、架构、数据一致性等亮点。",
                mode="rewrite",
            )
        )
    return items


def _guide_work_order(fact, blocks, sections, whole_fact):
    """生成实习/工作经历时间倒序检查建议。

    参数：
        fact: 已确认经历原文。
        blocks: parse_fact_blocks 解析出的版块列表。
        sections: 可选简历分段。
        whole_fact: 整段经历的定位信息。
    返回值：
        存在多段且未按时间倒序时返回一条建议，否则返回空列表。
    """
    dates = []
    for block in blocks:
        if block.get("kind") != "work":
            continue
        for line in block.get("lines", []):
            match = DATE_IN_LINE.search(line)
            if match:
                month = int(match.group(2) or 1)
                dates.append((int(match.group(1)), month))
                break
    if len(dates) < 2 or dates == sorted(dates, reverse=True):
        return []
    return [
        _make_rule(
            fact,
            sections,
            whole_fact,
            rule="work_order",
            kind="guide",
            priority="low",
            category="表达",
            issue="实习/工作经历按时间倒序排列",
            action="将最近一段经历放在最前，按结束或开始时间从近到远排列。",
            mode="rewrite",
        )
    ]


def _guide_personal(fact, blocks, sections, whole_fact):
    """生成个人信息与求职意向完整性建议。

    参数：
        fact: 已确认经历原文。
        blocks: parse_fact_blocks 解析出的版块列表。
        sections: 可选简历分段。
        whole_fact: 整段经历的定位信息。
    返回值：
        个人信息缺少基础字段时返回补充建议；求职意向缺失时返回策略提示。
    """
    if not any(block.get("title") for block in blocks):
        return []
    personal = next(
        (block for block in blocks if block.get("kind") == "personal"), None
    )
    if personal is None:
        return []
    text = "\n".join(personal.get("lines", []))
    checks = (
        ("姓名", r"姓名\s*[：:]|名字\s*[：:]"),
        ("电话", r"(?:电话|手机|联系电话|联系方式)\s*[：:]"),
        ("邮箱", r"(?:邮箱|电子邮箱)\s*[：:]|[\w.+-]+@[\w.-]+"),
    )
    missing = [label for label, pattern in checks if not re.search(pattern, text)]
    items = []
    if missing:
        items.append(
            _make_rule(
                fact,
                sections,
                whole_fact,
                rule="personal_info",
                kind="guide",
                priority="low",
                category="内容",
                issue="个人信息缺少：" + "、".join(missing),
                action="补充真实基础联系方式；GitHub/博客仅在内容有代表性时填写，不强制填写。",
                mode="supplement",
            )
        )
    if not re.search(r"求职意向|期望职位|期望城市|期望岗位", text):
        items.append(
            _make_rule(
                fact,
                sections,
                whole_fact,
                rule="job_intent",
                kind="guide",
                priority="low",
                category="内容",
                issue="可补充求职意向（期望职位/期望城市）",
                action="海投可填写较宽泛的岗位方向和城市范围，此项可选，不作为硬性要求。",
                mode="strategy",
            )
        )
    return items


def _guide_education(fact, blocks, sections, whole_fact):
    """生成教育经历要素完整性建议。

    参数：
        fact: 已确认经历原文。
        blocks: parse_fact_blocks 解析出的版块列表。
        sections: 可选简历分段。
        whole_fact: 整段经历的定位信息。
    返回值：
        教育版块缺少学历、专业、学校或毕业时间时返回一条补充建议。
    """
    education_blocks = [block for block in blocks if block.get("kind") == "education"]
    if not education_blocks:
        return []
    lines = [line for block in education_blocks for line in block.get("lines", [])]
    text = "\n".join(lines)
    has_school = bool(re.search(r"大学|学院|学校|研究院|院校\s*[：:]", text))
    has_major = bool(
        "专业" in text
        or any(
            re.search(r"(?:大学|学院|学校)\s*(?:——|—|--|-|｜|\|)\s*\S+", line)
            for line in lines
        )
    )
    has_degree = bool(re.search(r"本科|硕士|博士|专科|学士|研究生|学历", text))
    has_date = bool(re.search(r"(?:19|20)\d{2}|毕业", text))
    missing = [
        label
        for label, found in (
            ("学校", has_school),
            ("专业", has_major),
            ("学历", has_degree),
            ("毕业时间", has_date),
        )
        if not found
    ]
    if not missing:
        return []
    return [
        _make_rule(
            fact,
            sections,
            whole_fact,
            rule="education_complete",
            kind="guide",
            priority="low",
            category="内容",
            issue="补全教育经历要素：" + "、".join(missing),
            action="确保教育经历能看出学校、专业、学历和毕业时间；已有写法无需当作错别字改写。",
            mode="supplement",
        )
    ]


def _guide_optional_sections(fact, blocks, sections, whole_fact):
    """生成校园经历与开源项目版块的可选优化建议。

    参数：
        fact: 已确认经历原文。
        blocks: parse_fact_blocks 解析出的版块列表。
        sections: 可选简历分段。
        whole_fact: 整段经历的定位信息。
    返回值：
        命中可精简校园经历或缺少开源项目说明时返回建议列表。
    """
    items = []
    for block in blocks:
        text = "\n".join(block.get("lines", []))
        if block.get("kind") == "campus" and re.search(
            r"社团|学生会|文体|志愿|活动", text
        ):
            items.append(
                _make_rule(
                    fact,
                    sections,
                    whole_fact,
                    rule="campus_trim",
                    kind="guide",
                    priority="low",
                    category="内容",
                    issue="校园经历可精简，仅保留对求职有帮助的内容",
                    action="与目标岗位无关的社团活动可删除或压缩为一行，避免占用简历篇幅。",
                    mode="strategy",
                )
            )
        if block.get("kind") == "open_source" and not re.search(
            r"https?://|github", text, re.I
        ):
            items.append(
                _make_rule(
                    fact,
                    sections,
                    whole_fact,
                    rule="open_source",
                    kind="guide",
                    priority="low",
                    category="内容",
                    issue="开源项目可补充链接与个人贡献",
                    action="补充仓库/项目链接，并写清你负责的模块和可验证成果；没有代表性内容可直接删除该版块。",
                    mode="strategy",
                )
            )
    return items


def _guide_improvements(fact, blocks, sections, whole_fact, matched):
    """生成对齐简历写作指南的本地建议。

    参数：
        fact: 已确认经历原文。
        blocks: parse_fact_blocks 解析出的版块列表。
        sections: 可选简历分段。
        whole_fact: 整段经历的定位信息。
        matched: 已有实践依据的技能列表。
    返回值：
        可改写或策略提示类指南建议列表，供合并排序后截断。
    """
    items = []
    items.extend(_guide_tech_case(fact, blocks, sections, whole_fact))
    items.extend(_guide_split_duty(fact, blocks, sections, whole_fact))
    items.extend(_guide_tech_arch(fact, blocks, sections, whole_fact))
    items.extend(_guide_project_intro(fact, blocks, sections, whole_fact))
    items.extend(_guide_skill_focus(fact, blocks, sections, whole_fact, matched))
    items.extend(_guide_self_eval(fact, blocks, sections, whole_fact))
    items.extend(_guide_vague(fact, blocks, sections, whole_fact))
    items.extend(_guide_duty_mix(fact, blocks, sections, whole_fact))
    items.extend(_guide_work_order(fact, blocks, sections, whole_fact))
    items.extend(_guide_personal(fact, blocks, sections, whole_fact))
    items.extend(_guide_education(fact, blocks, sections, whole_fact))
    items.extend(_guide_optional_sections(fact, blocks, sections, whole_fact))
    return items


def _text_fingerprint(value):
    """归一化建议标题文本，用于合并重复建议。

    参数：
        value: 建议标题或问题描述。
    返回值：
        去除空白和常见标点并转小写的字符串。
    """
    return re.sub(
        r"[\s，,。；;：:、！？!?（）()【】\[\]“”\"'‘’]", "", str(value or "")
    ).lower()


def _rule_covered(rule, items):
    """判断本地规则主题是否已被模型或其他规则建议覆盖。

    参数：
        rule: 本地规则标识。
        items: 已选中的建议列表。
    返回值：
        已有建议的问题或行动文本命中该规则主题时返回 True。
    """
    pattern = RULE_TOPICS.get(rule)
    if not pattern:
        return False
    return any(
        re.search(
            pattern,
            str(item.get("issue", "")) + " " + str(item.get("action", "")),
        )
        for item in items
    )


def _minimal_rewrite_ok(original, rewrite):
    """检查模型改写是否出现明显的单字替换误改。

    参数：
        original: 模型引用的经历原句。
        rewrite: 模型给出的改写文本。
    返回值：
        未发现中文单字替换时返回 True，发现疑似错字篡改时返回 False。
    """
    if not original or not rewrite or original == rewrite:
        return True
    matcher = SequenceMatcher(None, original, rewrite)
    for tag, start_a, end_a, start_b, end_b in matcher.get_opcodes():
        if tag != "replace":
            continue
        old = original[start_a:end_a]
        new = rewrite[start_b:end_b]
        if (
            len(old) == 1
            and len(new) == 1
            and re.match(r"[一-鿿]", old)
            and re.match(r"[一-鿿]", new)
        ):
            return False
    return True


def _combine_improvements(model_items, rule_items):
    """合并模型建议与规则建议，按优先级和可执行类型排序并限制补充类数量。

    参数：
        model_items: 已通过校验的模型建议列表。
        rule_items: 本地规则生成的建议列表。
    返回值：
        最多 10 条、高到低排序、同优先级优先可直接改写/策略提示的列表；
        补充类最多 3 条、策略类最多 2 条。
    """
    priority_order = {"high": 0, "medium": 1, "low": 2}
    mode_order = {"rewrite": 0, "strategy": 1, "supplement": 2}
    candidates = [(0, item) for item in model_items]
    for item in rule_items:
        if item.get("rule") and _rule_covered(item["rule"], model_items):
            continue
        candidates.append((1, item))
    candidates.sort(
        key=lambda pair: (
            priority_order[pair[1]["priority"]],
            mode_order.get(pair[1].get("mode", "supplement"), 2),
            pair[0],
        )
    )
    selected = []
    seen = set()
    counts = Counter()
    for _, item in candidates:
        if len(selected) >= 10:
            break
        key = (item["category"], _text_fingerprint(item["issue"]))
        if key in seen:
            continue
        mode = item.get("mode") or (
            "rewrite" if item.get("original") or item.get("rewrite") else "supplement"
        )
        if mode == "supplement" and counts["supplement"] >= 3:
            continue
        if mode == "strategy" and counts["strategy"] >= 2:
            continue
        selected.append(item)
        seen.add(key)
        counts[mode] += 1
    return selected


def _model_summary(value, allowed):
    """校验模型返回的整体评价，拒绝为空、过长或引用原文外技术词的文本。

    参数：
        value: 模型返回的 JSON 对象。
        allowed: 允许引用的事实、JD 与岗位名称文本。
    返回值：
        可展示的整体评价字符串；不合法时返回空字符串。
    """
    raw = value.get("summary")
    if not isinstance(raw, str):
        return ""
    summary = raw.strip()
    if not summary or len(summary) > 300 or not _grounded_text(summary, allowed):
        return ""
    return summary


def _model_strengths(value, fact):
    """校验模型返回的优势亮点，只保留有事实依据且数量受限的条目。

    参数：
        value: 模型返回的 JSON 对象。
        fact: 已确认经历原文。
    返回值：
        最多 5 条通过校验的优势亮点字符串列表。
    """
    raw = value.get("strengths")
    if not isinstance(raw, list):
        return []
    strengths = []
    for item in raw:
        if len(strengths) >= 5:
            break
        if not isinstance(item, str):
            continue
        text = item.strip()
        if (
            not text
            or len(text) > 80
            or not _grounded_text(text, fact)
            or text in strengths
        ):
            continue
        strengths.append(text)
    return strengths


def _model_improvements(value, fact, sections, whole_fact):
    """校验模型建议，过滤虚假文字问题、虚构原句、误改与过量高优先级。

    参数：
        value: 模型返回的 JSON 对象。
        fact: 已确认经历原文。
        sections: 可选简历分段；用于定位原句所在段落。
        whole_fact: 整段经历的定位信息，作为未提供原句建议的兜底位置。
    返回值：
        最多 8 条字段完整的改进建议列表；高优先级最多保留 2 条，
        技能缺失类建议降为中优先级并标记为 strategy。
    """
    raw = value.get("improvements")
    if not isinstance(raw, list):
        return []
    result = []
    seen = set()
    high_used = 0
    for item in raw:
        if len(result) >= 8:
            break
        if not isinstance(item, dict):
            continue
        priority = str(item.get("priority", "")).strip().lower()
        category = str(item.get("category", "")).strip()
        issue = str(item.get("issue", "")).strip()
        if (
            priority not in ("high", "medium", "low")
            or category not in ANALYSIS_CATEGORIES
            or not issue
            or len(issue) > 160
            or not _text_quality(issue)
            or TYPO_CLAIM.search(issue)
        ):
            continue
        original = item.get("original")
        original = original.strip() if isinstance(original, str) else ""
        if original and (
            len(original) > 500 or original not in fact or _is_structural(original)
        ):
            continue
        rewrite = item.get("rewrite")
        rewrite = rewrite.strip() if isinstance(rewrite, str) else ""
        if rewrite and not original:
            rewrite = ""
        if rewrite and (
            len(rewrite) > 400
            or not _text_quality(rewrite)
            or not _grounded_text(rewrite, fact)
            or not _minimal_rewrite_ok(original, rewrite)
        ):
            rewrite = ""
        if rewrite and original and rewrite == original:
            rewrite = ""
        action = item.get("action")
        action = action.strip() if isinstance(action, str) else ""
        if action and (len(action) > 400 or not _text_quality(action)):
            action = ""
        if not rewrite and not action:
            continue
        if not action and rewrite:
            action = "可参考建议表达修改，并确认内容属实后采用。"
        missing_skill_claim = bool(
            category == "技能" and re.search("缺少|缺失|未找到|没有记录|未覆盖", issue)
        )
        if priority == "high":
            if high_used >= 2 or missing_skill_claim:
                priority = "medium"
            else:
                high_used += 1
        mode = (
            "strategy"
            if missing_skill_claim
            else "rewrite"
            if original or rewrite
            else "supplement"
        )
        key = (category, _text_fingerprint(issue), original, rewrite)
        if key in seen:
            continue
        seen.add(key)
        location = locate(original, fact, sections) if original else whole_fact
        result.append(
            {
                "title": issue,
                "issue": issue,
                "category": category,
                "evidence": original,
                "original": original,
                "rewrite": rewrite,
                "action": action,
                "kind": "model",
                "priority": priority,
                "mode": mode,
                "location": location or whole_fact,
                "jd_location": None,
            }
        )
    return result


def _fallback_summary(matched, weak, missing):
    """根据技能匹配结果生成不依赖外部模型的整体评价。

    参数：
        matched: 已有实践依据的技能列表。
        weak: 有提及但说明不足的技能列表。
        missing: JD 要求但经历未覆盖的技能列表。
    返回值：
        中文整体评价字符串。
    """
    if matched:
        summary = f"当前经历体现了 {_short_join(matched)} 的实践依据"
    else:
        summary = "当前经历暂未命中 JD 中明确识别的技能依据"
    gaps = []
    if weak:
        gaps.append(f"{_short_join(weak)} 的说明还不够具体")
    if missing:
        gaps.append(f"JD 要求的 {_short_join(missing)} 尚未找到记录")
    if gaps:
        return summary + "，" + "；".join(gaps) + "。建议先补充真实细节，再优化表达。"
    if matched:
        return summary + "，下一步可把具体做法、取舍和验证结果写得更清楚。"
    return "当前 JD 未识别到明确技能要求，建议补充岗位要求或经历中的具体技术细节后重新分析。"


def _fallback_strengths(matched, rating):
    """根据技能依据与五维评分证据生成优势亮点标签。

    参数：
        matched: 已有实践依据的技能列表。
        rating: evaluate_writing 生成的五维评分结果。
    返回值：
        最多 5 条优势亮点字符串列表。
    """
    strengths = []
    if matched:
        strengths.append(f"已提供 {_short_join(matched)} 的实践依据")
    for dimension in rating["dimensions"]:
        if dimension["key"] == "skills" or not dimension["score"]:
            continue
        labels = [item["criterion"] for item in dimension["evidence"]]
        if labels:
            strengths.append(f"{dimension['name']}已覆盖{'、'.join(labels[:3])}")
    return list(dict.fromkeys(strengths))[:5]


class Analysis(BaseModel):
    """A confirmed fact and the JD to compare against."""

    model_config = ConfigDict(str_strip_whitespace=True)
    fact: str = Field(min_length=1, max_length=MAX_FACT)
    jd: str = Field(min_length=1, max_length=2000)
    role: str = Field(min_length=1, max_length=80)
    confirmed: Literal[True]
    resume_id: UUID | None = None
    resume_revision: int | None = None


class Target(BaseModel):
    """Editable job name and JD, stored locally."""

    model_config = ConfigDict(str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=80)
    jd: str = Field(max_length=2000)
    revision: int | None = Field(default=None, ge=0)


def classify(data, model, resume=None):
    """结合本地证据规则与可选模型输出生成评分、核心评价和改进建议。

    参数：
        data: 已确认的简历经历、岗位 JD 与目标岗位。
        model: 可选的模型客户端；为空时仅使用本地规则。
        resume: 可选的简历记录，用于定位原句所在段落。
    返回值：
        包含分组、技能依据、五维评分、核心评价、优势亮点和建议的字典。
    """
    parts = [part for part in clauses(data.jd) if not re.fullmatch(r"【[^】]+】", part)]
    jd_spans = clause_spans(data.jd)
    content_spans = _content_spans(data.fact)
    content_clauses = [span["quote"] for span in content_spans]
    sections = resume.get("sections", []) if resume else None
    base = fact_provenance(data.fact, resume)
    whole_fact = locate(data.fact, data.fact, sections) or {
        "start": 0,
        "end": len(data.fact),
        "quote": data.fact,
    }
    local_duties = [p for p in parts if re.search("负责|参与|职责|承担", p)]
    local_bonus = [p for p in parts if re.search("加分|优先|更佳", p)]
    local_required = [p for p in parts if p not in local_duties + local_bonus]
    duties, bonus, required = local_duties, local_bonus, local_required
    rewrite = data.fact
    method = "本地规则"
    model_summary = ""
    model_strengths = []
    model_improvements = []
    if model:
        defaults = []
        for part in parts:
            if part in local_bonus:
                defaults.append("bonus")
            elif part in local_duties:
                defaults.append("duties")
            else:
                defaults.append("required")
        for attempt in range(2):
            try:
                value = model.call(
                    "analysis",
                    {
                        "jd": parts,
                        "fact": data.fact,
                        "role": data.role,
                        "repair": bool(attempt),
                    },
                )
                if not isinstance(value, dict):
                    continue
                aligned = _align_jd_groups(
                    parts,
                    [value.get(key) for key in ("duties", "required", "bonus")],
                    defaults,
                )
                if aligned is None:
                    continue
                proposed_rewrite = None
                if "rewrite_order" in value:
                    proposed_rewrite = _rewrite_from_order(
                        data.fact, value["rewrite_order"]
                    )
                if proposed_rewrite is None and "rewrite" in value:
                    proposed_rewrite = _rewrite_from_text(data.fact, value["rewrite"])
                if proposed_rewrite is None and _has_structural(data.fact):
                    proposed_rewrite = data.fact
                if proposed_rewrite is None:
                    continue
                duties, required, bonus = (
                    aligned["duties"],
                    aligned["required"],
                    aligned["bonus"],
                )
                rewrite = proposed_rewrite
                model_summary = _model_summary(
                    value,
                    "\n".join((data.fact, data.jd, data.role)),
                )
                model_strengths = _model_strengths(value, data.fact)
                model_improvements = _model_improvements(
                    value, data.fact, sections, whole_fact
                )
                method = "模型分类 · 原文已核验"
                break
            except (ValueError, TypeError, KeyError):
                continue
            except (httpx.HTTPError, RuntimeError, TimeoutError):
                break
        if method == "本地规则":
            method = "模型未通过校验或调用失败，已使用本地规则并保留原文"
    required_skills = _extract_skills(
        required or [part for part in duties if part not in bonus]
    )
    required_keys = {skill.lower() for skill in required_skills}
    bonus_skills = [
        skill for skill in _extract_skills(bonus) if skill.lower() not in required_keys
    ]
    skill_text = skill_clauses(data.fact)
    matched, weak, missing, evidence = _evaluate_skills(required_skills, skill_text)
    bonus_matched, bonus_weak, bonus_missing, bonus_evidence = _evaluate_skills(
        bonus_skills, skill_text
    )
    all_skills = required_skills + bonus_skills
    if not model and not _has_structural(data.fact):
        ordered = sorted(
            content_clauses,
            key=lambda sentence: sum(
                bool(re.search(_skill_pattern(skill), sentence, re.I))
                for skill in all_skills
            ),
            reverse=True,
        )
        candidate = "。".join(ordered)
        if ordered != content_clauses and safe_rewrite(data.fact, candidate):
            rewrite = candidate

    def jd_location(skill):
        """定位 JD 中首次出现指定技能的条款。"""
        pattern = _skill_pattern(skill)
        for span in jd_spans:
            if re.search(pattern, span["quote"], re.I):
                return locate(span["quote"], data.jd)
        return None

    rating = evaluate_writing(data.fact, matched, weak, missing, evidence)
    summary = model_summary or _fallback_summary(matched, weak, missing)
    strengths = model_strengths or _fallback_strengths(matched, rating)
    blocks = parse_fact_blocks(data.fact)
    rule_items = _guide_improvements(data.fact, blocks, sections, whole_fact, matched)
    rule_items.extend(
        _rubric_improvements(
            data.fact, content_spans, rating, sections, whole_fact, matched
        )
    )
    gap_parts = []
    if missing:
        gap_parts.append("缺失 " + "、".join(missing))
    if weak:
        gap_parts.append("说明不足 " + "、".join(weak))
    bonus_gaps = bonus_missing + [
        skill for skill in bonus_weak if skill not in bonus_missing
    ]
    if bonus_gaps:
        gap_parts.append("加分项未体现 " + "、".join(bonus_gaps))
    if gap_parts:
        primary = missing or weak or bonus_gaps
        weak_quotes = list(
            dict.fromkeys(quote for skill in weak for quote in evidence.get(skill, []))
        )
        evidence_text = (
            "JD 提到 "
            + "、".join(missing + [s for s in weak if s not in missing] + bonus_gaps)
            + "，经历正文中记录不足或未找到。"
        )
        if weak_quotes:
            evidence_text += "已提及原句：" + "；".join(weak_quotes[:3])
        rule_items.append(
            _make_rule(
                data.fact,
                sections,
                whole_fact,
                rule="skill_gap",
                kind="strategy",
                title="岗位技能匹配提示：" + _short_join(primary),
                issue="岗位技能匹配提示：" + "；".join(gap_parts) + "。",
                category="技能",
                evidence=evidence_text,
                action=(
                    "海投不必逐项硬凑：逐项确认真实使用情况，"
                    "真实使用过的补充场景、个人工作和验证方式；"
                    "没有记录的作为面试准备或学习清单，避免改写成已完成经历。"
                ),
                priority="medium" if (missing or weak) else "low",
                mode="strategy",
                jd_location=jd_location(primary[0]),
            )
        )
    improvements = _combine_improvements(model_improvements, rule_items)
    return {
        **data.model_dump(mode="json"),
        "summary": summary,
        "strengths": strengths,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "improvements": improvements,
        "rating": rating,
        "id": str(uuid4()),
        "duties": duties,
        "required": required,
        "bonus": bonus,
        "matched": matched,
        "weak": weak,
        "missing": missing,
        "evidence": evidence,
        "bonus_matched": bonus_matched,
        "bonus_weak": bonus_weak,
        "bonus_missing": bonus_missing,
        "bonus_evidence": bonus_evidence,
        "coverage": round(100 * len(matched) / len(required_skills))
        if required_skills
        else None,
        "rewrite": rewrite,
        "rewrite_source": rewrite_provenance(data.fact, rewrite, base, sections),
        **base,
        "method": method,
    }


def selected_refs(con, ids, query):
    """Use BM25 against the exact selected document versions."""
    if not ids:
        return []
    with tempfile.TemporaryDirectory() as folder:
        docs = {}
        for key in set(ids):
            row = con.execute(
                "SELECT * FROM documents WHERE id=? AND id NOT IN (SELECT id FROM deleted_documents WHERE active=1)",
                (str(key),),
            ).fetchone()
            if not row:
                raise HTTPException(409, "资料已失效，请重新选择")
            name = str(key) + ".txt"
            docs[name] = row
            (Path(folder) / name).write_bytes(row["text"].encode())
        hits = KnowledgeStore(folder).search(query[:2000], limit=5)
        for hit in hits:
            doc = docs[hit["source"]]
            hit.update(source=doc["name"], document_id=doc["id"])
        return hits


def product_routes(db, mode):
    """Expose local job and knowledge workflows."""
    routes = APIRouter(prefix="/api")
    with connect(db) as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS analyses(id TEXT PRIMARY KEY, data TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS documents(id TEXT PRIMARY KEY,name TEXT,text TEXT,version TEXT,original BLOB);
        CREATE TABLE IF NOT EXISTS targets(id TEXT PRIMARY KEY,name TEXT,jd TEXT,revision INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS template_targets(key TEXT PRIMARY KEY,target_id TEXT NOT NULL UNIQUE);
        CREATE TABLE IF NOT EXISTS disabled_roles(key TEXT PRIMARY KEY);
        """)
        initialize_library(con)

    @routes.get("/role-profiles")
    def profiles():
        """Return editable built-in role rows with their saved JD."""
        with connect(db) as con:
            return role_profiles(con)

    @routes.put("/role-profiles/{key}")
    def edit_profile(key: str, request: Target):
        """Save a template-backed target with conflict detection."""
        if key not in ROLES:
            raise HTTPException(404, "岗位模板不存在")
        with connect(db, True) as con:
            current = next((p for p in role_profiles(con) if p["key"] == key), None)
            if current is None:
                raise HTTPException(404, "岗位已删除")
            if request.revision != current["revision"]:
                raise HTTPException(409, "岗位已更新，请重新选择后编辑")
            if current["id"]:
                con.execute(
                    "UPDATE targets SET name=?,jd=?,revision=revision+1 WHERE id=?",
                    (request.name, request.jd, current["id"]),
                )
                key_id = current["id"]
            else:
                key_id = str(uuid4())
                con.execute(
                    "INSERT INTO targets VALUES(?,?,?,1)",
                    (key_id, request.name, request.jd),
                )
                con.execute("INSERT INTO template_targets VALUES(?,?)", (key, key_id))
            return dict(
                con.execute("SELECT * FROM targets WHERE id=?", (key_id,)).fetchone()
            )

    @routes.delete("/role-profiles/{key}")
    def delete_profile(key: str):
        """Remove the local template and its saved target without rewriting history."""
        if key not in ROLES:
            raise HTTPException(404, "岗位不存在")
        with connect(db, True) as con:
            row = con.execute(
                "SELECT target_id FROM template_targets WHERE key=?", (key,)
            ).fetchone()
            if row:
                con.execute("DELETE FROM targets WHERE id=?", (row[0],))
                con.execute("DELETE FROM template_targets WHERE key=?", (key,))
            con.execute("INSERT OR IGNORE INTO disabled_roles VALUES(?)", (key,))
        return {"deleted": True}

    @routes.delete("/targets/{tid}")
    def delete_target(tid: UUID):
        """Delete a user target, hiding its associated default if present."""
        with connect(db, True) as con:
            if not con.execute(
                "SELECT 1 FROM targets WHERE id=?", (str(tid),)
            ).fetchone():
                raise HTTPException(404, "岗位不存在")
            row = con.execute(
                "SELECT key FROM template_targets WHERE target_id=?", (str(tid),)
            ).fetchone()
            if row:
                con.execute("INSERT OR IGNORE INTO disabled_roles VALUES(?)", (row[0],))
                con.execute(
                    "DELETE FROM template_targets WHERE target_id=?", (str(tid),)
                )
            con.execute("DELETE FROM targets WHERE id=?", (str(tid),))
        return {"deleted": True}

    @routes.get("/targets")
    def targets():
        """List named job drafts without changing historical analyses."""
        with connect(db) as con:
            return [
                dict(row)
                for row in con.execute("SELECT * FROM targets ORDER BY rowid DESC")
            ]

    @routes.post("/targets", status_code=201)
    def create_target(request: Target):
        """Create a reusable user-controlled role and JD."""
        target = {
            "id": str(uuid4()),
            "name": request.name,
            "jd": request.jd,
            "revision": 0,
        }
        with connect(db, True) as con:
            con.execute("INSERT INTO targets VALUES(:id,:name,:jd,:revision)", target)
        return target

    @routes.get("/targets/{tid}")
    def read_target(tid: UUID):
        """Restore a saved draft after refresh."""
        with connect(db) as con:
            row = con.execute(
                "SELECT * FROM targets WHERE id=?", (str(tid),)
            ).fetchone()
            if not row:
                raise HTTPException(404, "岗位不存在")
            return dict(row)

    @routes.put("/targets/{tid}")
    def update_target(tid: UUID, request: Target):
        """Update only the draft, guarding concurrent edits when a revision is supplied."""
        with connect(db, True) as con:
            row = con.execute(
                "SELECT * FROM targets WHERE id=?", (str(tid),)
            ).fetchone()
            if not row:
                raise HTTPException(404, "岗位不存在")
            if request.revision is not None and row["revision"] != request.revision:
                raise HTTPException(409, "岗位已更新，请重新选择后编辑")
            con.execute(
                "UPDATE targets SET name=?,jd=?,revision=revision+1 WHERE id=?",
                (request.name, request.jd, str(tid)),
            )
            return dict(
                con.execute("SELECT * FROM targets WHERE id=?", (str(tid),)).fetchone()
            )

    @routes.post("/privacy/preview")
    async def preview(request: Request):
        """Preview the same local anonymization as the model transport."""
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > 64000:
                raise HTTPException(413, "预览内容过长")
            raw.extend(chunk)
        try:
            data = json.loads(raw)
        except (ValueError, UnicodeError):
            raise HTTPException(422, "预览内容格式不正确") from None
        preview_query = ""
        if isinstance(data, dict) and "_preview_query" in data:
            preview_query = data.pop("_preview_query")
            if not isinstance(preview_query, str) or len(preview_query) > 2000:
                raise HTTPException(422, "预览检索内容格式不正确")
        if isinstance(data, dict) and "_preview_documents" in data:
            ids = data.pop("_preview_documents")
            try:
                if not isinstance(ids, list) or len(ids) > 10:
                    raise ValueError()
                ids = [UUID(str(value)) for value in ids]
                query_jd = preview_query or str(data.get("jd", ""))
                query = str(data.get("fact", "")) + " " + query_jd
                if ids:
                    with connect(db) as con:
                        data["references"] = selected_refs(con, ids, query)
                else:
                    from offerloop.domains.interviews.engine import references

                    data["references"] = references(str(data.get("fact", "")), query_jd)
            except (ValueError, TypeError):
                raise HTTPException(422, "请选择有效资料") from None
        terms = private_terms(db)
        if isinstance(data, dict) and "_preview_session" in data:
            try:
                sid = str(UUID(str(data.pop("_preview_session"))))
                with connect(db) as con:
                    terms.update(load(con, sid).get("private_terms", []))
            except (ValueError, TypeError, KeyError):
                raise HTTPException(422, "面试记录不存在") from None
        clean, _ = anonymize(data, terms)
        return {"payload": clean}

    @routes.get("/roles")
    def roles():
        """List the built-in templates and previously used custom roles."""
        with connect(db) as con:
            return {
                **{
                    row[0]: "自定义岗位，按 JD 考察"
                    for row in con.execute("SELECT name FROM targets")
                },
                **{p["name"]: p["focus"] for p in role_profiles(con)},
            }

    @routes.post("/analysis")
    def analyze(data: Analysis):
        """Keep original confirmed evidence with each immutable result."""
        resume = None
        if data.resume_id:
            with connect(db) as con:
                resume = get_resume(con, data.resume_id)
            if not resume["confirmed"] or resume["revision"] != data.resume_revision:
                raise HTTPException(409, "请重新确认经历")
            data.fact = resume["fact"]
        model = (
            LiveModel(
                Path(
                    os.getenv(
                        "OFFERLOOP_LEDGER",
                        str(Path(__file__).resolve().parents[2] / "evaluation-cost.db"),
                    )
                ),
                privacy_db=db,
            )
            if mode == "live"
            else None
        )
        result = classify(data, model, resume=resume)
        with connect(db, True) as con:
            con.execute(
                "INSERT INTO analyses VALUES(?,?)",
                (result["id"], json.dumps(result, ensure_ascii=False)),
            )
        return result

    @routes.get("/analysis/{aid}")
    def lookup(aid: UUID):
        """Read an analysis after refresh."""
        with connect(db) as con:
            row = con.execute(
                "SELECT data FROM analyses WHERE id=?", (str(aid),)
            ).fetchone()
            if not row:
                raise HTTPException(404, "分析不存在")
            return json.loads(row[0])

    @routes.get("/documents")
    def documents():
        """List indexed metadata without returning all text."""
        with connect(db) as con:
            return [
                dict(r)
                for r in con.execute(
                    "SELECT d.id,d.name,d.version,length(d.text) AS chars,m.collection_id FROM documents d LEFT JOIN document_collections m ON m.id=d.id WHERE d.id NOT IN (SELECT id FROM deleted_documents WHERE active=1) ORDER BY d.rowid DESC"
                )
            ]

    @routes.post("/documents")
    @routes.put("/documents/{key}")
    async def upload(
        request: Request,
        filename: str,
        key: UUID | None = None,
        expected_version: str | None = None,
    ):
        """Accept bounded text documents and publish only complete extractions."""
        suffix = Path(filename).suffix.lower()
        if (
            suffix not in (".pdf", ".docx", ".md", ".txt")
            or len(filename) > 150
            or re.search(r"[\\/:\x00-\x1f]", filename)
        ):
            raise HTTPException(422, "请选择有效的 PDF、DOCX、MD 或 TXT")
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > 10 * 1024**2:
                raise HTTPException(413, "资料超过 10 MiB（10,485,760 字节）")
            raw.extend(chunk)
        try:
            text = await run_in_threadpool(extract, suffix, bytes(raw), "knowledge")
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        replacement = key is not None
        key = str(key or uuid4())
        version = hashlib.sha256(text.encode()).hexdigest()
        with connect(db, True) as con:
            current = con.execute(
                "SELECT * FROM documents WHERE id=? AND id NOT IN (SELECT id FROM deleted_documents WHERE active=1)",
                (key,),
            ).fetchone()
            if replacement and not current:
                raise HTTPException(404, "资料不存在")
            if replacement and current["version"] != expected_version:
                raise HTTPException(409, "资料已更新，请刷新后重试")
            if (
                not replacement
                and con.execute(
                    "SELECT count(*) FROM documents WHERE id NOT IN (SELECT id FROM deleted_documents WHERE active=1)"
                ).fetchone()[0]
                >= 100
            ):
                raise HTTPException(409, "资料库已满")
            if current:
                con.execute(
                    "INSERT OR IGNORE INTO document_versions VALUES(?,?,?,?,?)",
                    (
                        key,
                        current["version"],
                        current["name"],
                        current["text"],
                        current["original"],
                    ),
                )
            original = LocalFiles(db).put(raw)
            con.execute(
                "INSERT OR REPLACE INTO documents VALUES(?,?,?,?,?)",
                (key, filename, text, version, original),
            )
            con.execute(
                "INSERT OR IGNORE INTO document_versions VALUES(?,?,?,?,?)",
                (key, version, filename, text, original),
            )
        return {"id": key, "version": version}

    @routes.get("/documents/{key}")
    def download(key: UUID):
        """Return the original document as a download."""
        with connect(db) as con:
            row = con.execute(
                "SELECT original FROM documents WHERE id=? AND id NOT IN (SELECT id FROM deleted_documents WHERE active=1)",
                (str(key),),
            ).fetchone()
            if not row:
                raise HTTPException(404, "资料不存在")
            try:
                content = LocalFiles(db).get(row[0])
            except (OSError, ValueError):
                raise HTTPException(410, "原文件已不可用，请重新上传") from None
            return Response(content, media_type="application/octet-stream")

    @routes.delete("/documents/{key}")
    def remove(key: UUID):
        """Invalidate references in existing sessions within the same transaction."""
        with connect(db, True) as con:
            con.execute(
                "INSERT OR REPLACE INTO deleted_documents VALUES(?,1)", (str(key),)
            )
            for row in con.execute(
                "SELECT id,data FROM sessions WHERE instr(data,?)>0", (str(key),)
            ).fetchall():
                state = json.loads(row["data"])
                state["refs"] = [
                    r for r in state["refs"] if r.get("document_id") != str(key)
                ]
                con.execute(
                    "UPDATE sessions SET data=? WHERE id=?",
                    (json.dumps(state), row["id"]),
                )
        return {"removed": True}

    return routes
