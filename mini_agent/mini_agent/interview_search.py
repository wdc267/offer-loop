"""固定端点的有界网络参考搜索，只发送白名单技术词，不抓取结果 URL。"""

import json
import os
import re
from datetime import datetime, timezone
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

TECH_TERMS = (
    "Agent Harness", "Multi-Agent", "Context Engineering", "Prompt Engineering",
    "LangGraph", "LangChain", "LlamaIndex", "FastAPI", "Flask", "Django", "Node.js",
    "PostgreSQL", "MySQL", "Redis", "MongoDB", "Docker", "Kubernetes", "Python",
    "JavaScript", "TypeScript", "Java", "Spring", "React", "Vue", "RAG", "MCP",
    "LLM", "Agent", "SFT", "SQL", "HTTP", "TCP", "JVM", "Kafka", "RabbitMQ",
    "Elasticsearch", "Linux", "Git", "asyncio", "OAuth", "JWT", "REST", "GraphQL",
)
MAX_SEARCH_BYTES = 256 * 1024


def technical_terms(text):
    """从文本中提取固定白名单技术词，不保留姓名、项目名或其他原文。

    参数：
        text: 模型分析的考点或检索词，仅在本地匹配。
    返回值：
        最多四个规范化技术词。
    """
    return [term for term in TECH_TERMS
            if re.search(r"(?<![a-z0-9_])" + re.escape(term) + r"(?![a-z0-9_])", text, re.I)][:4]


def safe_url(value):
    """检查引用 URL 是否为不含凭证和控制字符的 HTTP 或 HTTPS 地址。

    参数：
        value: 搜索响应中的 URL。
    返回值：
        地址是否适合记录为参考来源；不访问该地址。
    """
    if not isinstance(value, str) or len(value) > 2000 or any(ord(char) < 33 for char in value):
        return False
    try:
        parsed = urlsplit(value)
        return (parsed.scheme in {"https", "http"} and bool(parsed.hostname)
                and parsed.username is None and parsed.password is None)
    except ValueError:
        return False


class _NoRedirect(HTTPRedirectHandler):
    """拒绝带认证请求跳转到其他端点。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        """拒绝所有 HTTP 重定向。

        参数：
            req: 原始请求。
            fp: 原始响应流。
            code: 重定向状态码。
            msg: 状态说明。
            headers: 响应头。
            newurl: 服务端建议的目标地址。
        返回值：
            None，交由 urllib 抛出 HTTPError。
        """
        return None


class TavilySearch:
    """通过固定 HTTPS 端点获取最多两条有界参考摘要。"""

    def __init__(self, api_key):
        """绑定搜索凭证，不发起请求。

        参数：
            api_key: Tavily API key，仅用于固定端点认证。
        """
        self.api_key = api_key

    def __call__(self, query):
        """搜索技术面试参考并记录检索时刻，不宣称页面内容为最新。

        参数：
            query: 仅含白名单技术词的本地构造查询。
        返回值：
            含 URL、标题、摘要及 UTC 检索时间的列表。
        异常：
            OSError、ValueError: 网络请求失败、响应超限或结构非法。
        """
        payload = json.dumps({"query": query, "max_results": 2, "search_depth": "basic",
                              "include_answer": False, "include_raw_content": False}).encode("utf-8")
        request = Request("https://api.tavily.com/search", data=payload, method="POST",
                          headers={"Content-Type": "application/json",
                                   "Authorization": f"Bearer {self.api_key}"})
        with build_opener(_NoRedirect()).open(request, timeout=15) as response:
            raw = response.read(MAX_SEARCH_BYTES + 1)
        if len(raw) > MAX_SEARCH_BYTES:
            raise ValueError("搜索响应超过上限")
        body = json.loads(raw)
        if not isinstance(body, dict) or not isinstance(body.get("results"), list):
            raise ValueError("搜索结果格式非法")
        retrieved_at = datetime.now(timezone.utc).isoformat()
        results = []
        for item in body["results"][:2]:
            if (not isinstance(item, dict) or not safe_url(item.get("url"))
                    or not isinstance(item.get("content"), str) or not item["content"].strip()):
                continue
            title = item.get("title")
            results.append({"url": item["url"], "title": title[:200] if isinstance(title, str) else "",
                            "content": item["content"][:2000], "retrieved_at": retrieved_at})
        return results


def configured_search():
    """按环境变量创建可选搜索服务，不读取或修改配置文件。

    返回值：
        已配置时返回 TavilySearch，否则返回 None；离线入口不调用本函数。
    """
    key = os.getenv("TAVILY_API_KEY")
    return TavilySearch(key) if key else None
