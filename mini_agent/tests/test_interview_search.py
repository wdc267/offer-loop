"""验证可选网络参考的隐私边界、有界响应及离线降级。"""

import json

import pytest

from mini_agent.interview_search import MAX_SEARCH_BYTES, TavilySearch, _NoRedirect, safe_url, technical_terms


def test_search_keywords_only_contain_whitelisted_technology():
    """包含姓名、邮箱和项目私有名称的考点仅提取固定白名单技术词。"""
    terms = technical_terms("张三 private@example.com 秘密项目 Agent Harness FastAPI Python 公司内部方案")
    assert terms == ["Agent Harness", "FastAPI", "Python", "Agent"]
    assert technical_terms("公司内部专有技术与个人经历") == []
    assert technical_terms("JavaScript") == ["JavaScript"]


@pytest.mark.parametrize(("url", "allowed"), [
    ("https://example.com/interviews", True),
    ("http://example.com/questions", True),
    ("file:///private.txt", False),
    ("https://user:password@example.com", False),
    ("https://example.com/\nprivate", False),
    ("https://[invalid", False),
    (None, False),
])
def test_reference_url_is_validated_without_fetching(url, allowed):
    """引用只接受不含凭证和控制字符的 HTTP 地址，不发起 URL 抓取。"""
    assert safe_url(url) is allowed


@pytest.mark.parametrize("oversized", [False, True])
def test_tavily_uses_fixed_endpoint_and_bounded_response(monkeypatch, oversized):
    """搜索使用固定认证端点并限制响应体，正常结果截断为两条有界快照。"""
    from mini_agent import interview_search

    raw = (b"x" * (MAX_SEARCH_BYTES + 1) if oversized else json.dumps({"results": [
        {"url": "https://example.com/q", "title": "title", "content": "x" * 3000},
        {"url": "file:///private", "content": "untrusted"},
        {"url": "https://example.com/ignored", "content": "ignored"},
    ]}).encode())
    calls = []

    class Response:
        """模拟不进行网络访问的响应流。"""

        def __enter__(self):
            """返回当前模拟流。

            返回值：
                当前模拟响应。
            """
            return self

        def __exit__(self, *args):
            """结束模拟读取。

            参数：
                *args: 上下文异常信息。
            """

        def read(self, size):
            """记录读取上限并返回模拟内容。

            参数：
                size: 调用方请求的最大字节数。
            返回值：
                有界模拟响应。
            """
            assert size == MAX_SEARCH_BYTES + 1
            return raw[:size]

    class Opener:
        """记录请求而不实际联网。"""

        def open(self, request, timeout):
            """校验端点、认证和请求参数。

            参数：
                request: 待发出的 urllib 请求。
                timeout: 请求超时秒数。
            返回值：
                模拟响应。
            """
            calls.append(request)
            assert request.full_url == "https://api.tavily.com/search"
            assert request.get_header("Authorization") == "Bearer synthetic-key"
            assert timeout == 15
            body = json.loads(request.data)
            assert body["query"] == "Python interview questions 2026"
            assert body["include_raw_content"] is False
            assert body["max_results"] == 2
            return Response()

    def opener(handler):
        """返回拒绝重定向的模拟客户端。

        参数：
            handler: urllib 重定向处理器。
        返回值：
            不联网的模拟客户端。
        """
        assert isinstance(handler, _NoRedirect)
        return Opener()

    monkeypatch.setattr(interview_search, "build_opener", opener)
    if oversized:
        with pytest.raises(ValueError, match="上限"):
            TavilySearch("synthetic-key")("Python interview questions 2026")
    else:
        result = TavilySearch("synthetic-key")("Python interview questions 2026")
        assert len(result) == 1
        assert len(result[0]["content"]) == 2000
        assert result[0]["retrieved_at"]
    assert len(calls) == 1


def test_search_redirect_does_not_forward_credentials():
    """搜索端点重定向被拒绝，认证请求不转发给结果网页。"""
    assert _NoRedirect().redirect_request(None, None, 302, "redirect", {}, "https://other.test") is None


def test_search_factory_does_not_require_configuration(monkeypatch):
    """未配置搜索 key 时返回 None，不触发配置读取或联网。"""
    from mini_agent.interview_search import configured_search

    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    assert configured_search() is None
    monkeypatch.setenv("TAVILY_API_KEY", "synthetic-key")
    assert isinstance(configured_search(), TavilySearch)
