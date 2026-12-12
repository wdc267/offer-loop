"""验证只读本地知识库的分块、BM25、版本校验与路径边界。"""

import hashlib
import io
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from mini_agent import knowledge
from mini_agent.knowledge import KnowledgeStore


@pytest.fixture
def documents(tmp_path):
    """创建用于检索与原文回读的中文和英文资料。

    参数：
        tmp_path: pytest 隔离临时目录。
    返回值：
        样例知识库目录。
    """
    (tmp_path / "nested").mkdir()
    (tmp_path / "nested" / "缓存.md").write_text(
        "# 缓存\n\nRedis 缓存穿透使用布隆过滤器。\n\n缓存雪崩可以随机过期。", encoding="utf-8"
    )
    (tmp_path / "python.TXT").write_bytes(b"\xef\xbb\xbf# Python\r\n\r\nPython generators yield values.")
    (tmp_path / "ignored.py").write_bytes(b"\xff")
    return tmp_path


def install_pdf(monkeypatch, pages):
    """安装可计数的 PDF 提取替身，避免测试依赖外部 PDF 文件。

    参数：
        monkeypatch: pytest 替换工具。
        pages: 各页提取文本列表。
    返回值：
        记录解析次数的列表。
    """
    calls = []

    class Reader:
        """提供最小 PDF 页迭代接口。"""

        def __init__(self, stream):
            """记录读取并构造文本页。

            参数：
                stream: 内存中的 PDF 字节流。
            """
            calls.append(stream.read())
            self.pages = [SimpleNamespace(extract_text=lambda text=text: text) for text in pages]

    monkeypatch.setitem(sys.modules, "pypdf", SimpleNamespace(PdfReader=Reader))
    return calls


def test_search_shape_chinese_english_and_complete_read(documents):
    """验证中英文召回、相对来源、字节版本及完整片段的稳定字段。"""
    store = KnowledgeStore(documents)
    hit = store.search("布隆过滤器")[0]
    assert set(hit) == {"id", "source", "version", "content", "page", "score"}
    assert hit["source"] == "nested/缓存.md"
    assert hit["page"] is None
    assert hit["version"] == hashlib.sha256((documents / hit["source"]).read_bytes()).hexdigest()
    assert hit["score"] > 0
    chunk = store.read_chunk(hit["id"])
    assert set(chunk) == {"id", "source", "version", "content", "page"}
    assert "布隆过滤器" in chunk["content"]
    assert store.search("GENERATORS")[0]["source"] == "python.TXT"
    assert store.search("布隆")
    assert store.search("不存在zzzz") == []
    assert store.search(" \n") == []
    assert store.search("!!!") == []


def test_single_file_does_not_scan_siblings_and_ids_survive_new_instance(documents):
    """验证显式单文件授权不扫描同级资料，重建实例后 ID 仍可回读。"""
    path = documents / "python.TXT"
    (documents / "bad.md").write_bytes(b"\xff")
    first = KnowledgeStore(path).search("python")[0]
    second = KnowledgeStore(path).search("python")[0]
    assert first == second
    assert first["source"] == "python.TXT"
    assert KnowledgeStore(path).read_chunk(first["id"])["content"].startswith("# Python")


def test_chunks_preserve_headings_paragraphs_and_bound_preview(tmp_path):
    """验证标题边界与超长段落均安全切块，预览截断不影响完整读取。"""
    (tmp_path / "guide.md").write_text("# First\n\nalpha\n\n# Second\n\n" + "needle " * 900, encoding="utf-8")
    store = KnowledgeStore(tmp_path)
    hits = store.search("first second needle", limit=20)
    chunks = [store.read_chunk(hit["id"])["content"] for hit in hits]
    assert len(chunks) >= 4
    assert all(0 < len(chunk) <= 2000 for chunk in chunks)
    assert all(len(hit["content"]) <= 300 for hit in hits)
    assert any(len(chunk) > 300 for chunk in chunks)
    assert any(chunk == "# First\n\nalpha" for chunk in chunks)
    assert not any("# First" in chunk and "# Second" in chunk for chunk in chunks)
    assert sum(chunk.count("needle") for chunk in chunks) == 900
    assert len({hit["id"] for hit in hits}) == len(hits)


def test_long_block_keeps_original_breaks_and_merges_short_tail():
    """长段落保留空格、换行与硬切边界，跳过断点空白后仍能合并下一段。"""
    parts = ["甲" * 2000, "乙" * 1000, "丙" * 2000, "丁" * 2000]
    text = parts[0] + " \t　" + parts[1] + "\r\n" + parts[2] + parts[3] + "尾\n\n下段"
    assert list(knowledge._chunks(text)) == [*parts, "尾\n\n下段"]


def test_top_matches_break_ties_by_source_not_query_term_order(tmp_path):
    """多词命中同分时按片段顺序截取前几条，而非按倒排表访问顺序；重复检索结果不变。"""
    path = tmp_path / "tie.md"
    headings = [f"# {'alpha' if i % 2 else 'zulu'} {i}" for i in range(50)]
    path.write_text("\n".join(headings), encoding="utf-8")
    store = KnowledgeStore(path)
    for limit in (1, 5, 20):
        matches = store.search("zulu alpha", limit)
        assert [item["content"] for item in matches] == headings[:limit]
        assert len({item["score"] for item in matches}) == 1


def test_compatibility_ideographs_match_without_changing_source(tmp_path):
    """验证兼容偏旁规范化后可中文召回，但片段原文仍保持原样。"""
    (tmp_path / "guide.txt").write_text("Java ⾯试技术，⽤户缓存。", encoding="utf-8")
    store = KnowledgeStore(tmp_path)
    hit = store.search("面试 用户")[0]
    assert "⾯试" in store.read_chunk(hit["id"])["content"]
    assert "⽤户" in hit["content"]


def test_bm25_ranking_length_normalization_and_stable_ties(tmp_path):
    """验证 BM25 偏好短相关正文，同分按稳定来源与位置顺序返回。"""
    for name, text in [("a.txt", "python"), ("b.txt", "python"), ("c.txt", "python " + "other " * 100)]:
        (tmp_path / name).write_text(text, encoding="utf-8")
    hits = KnowledgeStore(tmp_path).search("python", limit=2)
    assert [hit["source"] for hit in hits] == ["a.txt", "b.txt"]
    assert hits[0]["score"] == hits[1]["score"]


@pytest.mark.parametrize("query", [None, 1, [], "a" * 2001, "\ud800"])
def test_invalid_query_is_rejected(tmp_path, query):
    """验证查询类型、字符数量或编码不合法时明确报错。"""
    with pytest.raises(ValueError):
        KnowledgeStore(tmp_path).search(query)


@pytest.mark.parametrize("limit", [0, -1, 21, True, 1.5, None])
def test_invalid_result_limit_is_rejected(tmp_path, limit):
    """验证返回候选数只能使用一到二十之间的整数。"""
    with pytest.raises(ValueError):
        KnowledgeStore(tmp_path).search("python", limit=limit)


@pytest.mark.parametrize("chunk_id", [None, "", "../secret", "/etc/passwd", "f" * 64, {}, 1])
def test_unknown_or_invalid_id_cannot_be_used_as_path(documents, chunk_id):
    """验证非法或未知片段 ID 不会被当作文件路径读取。"""
    with pytest.raises(ValueError):
        KnowledgeStore(documents).read_chunk(chunk_id)


def test_changed_version_is_rejected_even_with_restored_mtime(tmp_path):
    """验证内容被等长替换且恢复修改时间时仍拒绝回读旧版本。"""
    path = tmp_path / "a.txt"
    path.write_text("python old", encoding="utf-8")
    store = KnowledgeStore(tmp_path)
    hit = store.search("python")[0]
    metadata = path.stat()
    path.write_text("python new", encoding="utf-8")
    os.utime(path, ns=(metadata.st_atime_ns, metadata.st_mtime_ns))
    with pytest.raises(ValueError, match="变化"):
        store.read_chunk(hit["id"])
    new_hit = KnowledgeStore(tmp_path).search("python")[0]
    assert new_hit["id"] != hit["id"]
    assert new_hit["version"] != hit["version"]
    with pytest.raises(ValueError):
        KnowledgeStore(tmp_path).read_chunk(hit["id"])


def test_search_rejects_changed_snapshot_and_returns_independent_data(documents):
    """验证返回值修改不能污染索引，资料变化后检索停止而不静默更新。"""
    store = KnowledgeStore(documents)
    hit = store.search("缓存")[0]
    hit["content"] = "corrupted"
    assert store.read_chunk(hit["id"])["content"] != "corrupted"
    (documents / "nested" / "缓存.md").write_text("缓存已更新", encoding="utf-8")
    with pytest.raises(ValueError, match="变化"):
        store.search("缓存")


def test_missing_empty_root_and_unsupported_file(tmp_path):
    """验证空目录返回无命中，缺失根或不支持的单文件均明确拒绝。"""
    assert KnowledgeStore(tmp_path).search("python") == []
    for path in [tmp_path / "missing", tmp_path / "unsupported.py"]:
        if path.suffix:
            path.write_text("text", encoding="utf-8")
        with pytest.raises((ValueError, OSError)):
            KnowledgeStore(path).search("python")


@pytest.mark.parametrize("kind", ["root", "file", "directory", "ancestor"])
def test_symlinks_are_rejected_without_following(tmp_path, kind):
    """验证根、文件、目录及祖先的符号链接均拒绝，不跟随读取。"""
    actual = tmp_path / "actual"
    actual.mkdir()
    (actual / "a.txt").write_text("python", encoding="utf-8")
    link = tmp_path / "link"
    try:
        if kind == "file":
            (actual / "alias.txt").symlink_to(actual / "a.txt")
            root = actual
        elif kind == "directory":
            (actual / "alias").symlink_to(actual, target_is_directory=True)
            root = actual
        else:
            link.symlink_to(actual, target_is_directory=True)
            root = link if kind == "root" else link / "a.txt"
    except OSError:
        pytest.skip("当前系统不允许创建符号链接")
    with pytest.raises(ValueError):
        KnowledgeStore(root).search("python")


def test_junction_detection_and_escaped_root_are_rejected(tmp_path, monkeypatch):
    """验证联接标记和包含越界父目录段的根路径不能通过校验。"""
    path = tmp_path / "a.txt"
    path.write_text("python", encoding="utf-8")
    monkeypatch.setattr(Path, "is_junction", lambda self: self == tmp_path)
    with pytest.raises(ValueError):
        KnowledgeStore(tmp_path).search("python")
    monkeypatch.setattr(Path, "is_junction", lambda self: False)
    with pytest.raises(ValueError):
        KnowledgeStore(tmp_path / ".." / tmp_path.name).search("python")


def test_link_replacement_after_search_is_rejected(documents, monkeypatch):
    """验证建立索引后出现路径重定向标记时拒绝使用旧片段。"""
    store = KnowledgeStore(documents)
    hit = store.search("缓存")[0]
    path = documents / hit["source"]
    monkeypatch.setattr(Path, "is_symlink", lambda self: self == path)
    with pytest.raises(ValueError):
        store.read_chunk(hit["id"])


@pytest.mark.parametrize(("constant", "value", "files"), [
    ("MAX_FILES", 1, {"a.txt": "python", "b.txt": "python"}),
    ("MAX_FILE_BYTES", 5, {"a.txt": "python"}),
    ("MAX_TOTAL_BYTES", 10, {"a.txt": "python", "b.txt": "python"}),
    ("MAX_TOTAL_CHARS", 10, {"a.txt": "python", "b.txt": "python"}),
    ("MAX_CHUNKS", 1, {"a.txt": "# A\n\npython\n\n# B\n\npython"}),
    ("MAX_ENTRIES", 1, {"a.txt": "python", "ignored.py": "unused"}),
])
def test_resource_limits_fail_closed(tmp_path, monkeypatch, constant, value, files):
    """验证文件数、字节量、总字符量、片段数及目录遍历均有硬上限。"""
    for name, text in files.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    monkeypatch.setattr(knowledge, constant, value)
    with pytest.raises(ValueError, match="上限"):
        KnowledgeStore(tmp_path).search("python")


def test_directory_depth_is_bounded(tmp_path, monkeypatch):
    """验证深层目录受到遍历深度上限约束，不会无限递归。"""
    (tmp_path / "one" / "two").mkdir(parents=True)
    monkeypatch.setattr(knowledge, "MAX_DEPTH", 1)
    with pytest.raises(ValueError, match="上限"):
        KnowledgeStore(tmp_path).search("python")


def test_invalid_utf8_is_not_silently_skipped(tmp_path):
    """验证已授权文本的错误编码显式失败，不把损坏库当作无命中。"""
    (tmp_path / "a.txt").write_bytes(b"\xff")
    with pytest.raises(ValueError, match="编码"):
        KnowledgeStore(tmp_path).search("python")


def test_pdf_extracts_pages_once_and_retains_page_location(tmp_path, monkeypatch):
    """验证 PDF 逐页保留一基页码，重复查询和回读不重新解析整书。"""
    path = tmp_path / "book.pdf"
    path.write_bytes(b"synthetic pdf bytes")
    calls = install_pdf(monkeypatch, ["# Cache\n\nRedis 缓存穿透", "Python generators", None])
    store = KnowledgeStore(path)
    hit = store.search("缓存")[0]
    assert hit["page"] == 1
    assert store.search("generators")[0]["page"] == 2
    assert store.read_chunk(hit["id"])["page"] == 1
    assert len(calls) == 1
    assert calls[0] == path.read_bytes()


@pytest.mark.parametrize("pages", [[None, "  "], ["x" * 11]])
def test_pdf_without_text_or_over_budget_is_rejected(tmp_path, monkeypatch, pages):
    """验证无文本层的 PDF 不运行 OCR，提取超出字符预算时停止。"""
    path = tmp_path / "book.pdf"
    path.write_bytes(b"pdf")
    install_pdf(monkeypatch, pages)
    monkeypatch.setattr(knowledge, "MAX_TOTAL_CHARS", 10)
    with pytest.raises(ValueError):
        KnowledgeStore(path).search("python")


def test_pdf_optional_dependency_missing_is_actionable(tmp_path, monkeypatch):
    """验证没有可选 PDF 依赖时明确报错，纯文本功能不受影响。"""
    path = tmp_path / "book.pdf"
    path.write_bytes(b"pdf")
    monkeypatch.setitem(sys.modules, "pypdf", None)
    with pytest.raises(ValueError, match="依赖"):
        KnowledgeStore(path).search("python")


def test_malformed_real_pdf_is_rejected(tmp_path):
    """验证损坏的真实 PDF 通过统一解析异常返回，不泄露解析器内部错误。"""
    pytest.importorskip("pypdf")
    path = tmp_path / "book.pdf"
    path.write_bytes(b"not a PDF")
    with pytest.raises(ValueError, match="PDF"):
        KnowledgeStore(path).search("python")


def test_real_pdf_without_text_layer_is_rejected(tmp_path):
    """验证真实无文本层 PDF 被明确拒绝，不使用 OCR 或其他外部服务。"""
    pypdf = pytest.importorskip("pypdf")
    writer = pypdf.PdfWriter()
    writer.add_blank_page(width=100, height=100)
    stream = io.BytesIO()
    writer.write(stream)
    path = tmp_path / "blank.pdf"
    path.write_bytes(stream.getvalue())
    with pytest.raises(ValueError, match="OCR"):
        KnowledgeStore(path).search("python")


def test_equal_chunks_have_distinct_source_and_position_ids(tmp_path):
    """验证相同正文仍按来源及片段位置区分 ID，不以正文散列混淆引用。"""
    for name in ["a.txt", "b.txt"]:
        (tmp_path / name).write_text("缓存" * 2000, encoding="utf-8")
    hits = KnowledgeStore(tmp_path).search("缓存", limit=20)
    assert len(hits) == 4
    assert len({hit["id"] for hit in hits}) == 4
    assert all(len(hit["content"]) == 300 for hit in hits)


def test_byte_version_changes_when_only_bom_changes(tmp_path):
    """验证版本绑定文件字节而非抽取文本，BOM 变化也使旧引用失效。"""
    path = tmp_path / "a.txt"
    path.write_bytes(b"python")
    store = KnowledgeStore(path)
    hit = store.search("python")[0]
    path.write_bytes(b"\xef\xbb\xbfpython")
    with pytest.raises(ValueError, match="变化"):
        store.read_chunk(hit["id"])
    fresh = KnowledgeStore(path).search("python")[0]
    assert fresh["version"] != hit["version"]
    assert fresh["content"] == hit["content"]


def test_metadata_only_change_keeps_same_version_and_cached_pdf(tmp_path, monkeypatch):
    """验证只变更修改时间不会误判正文版本，也不会再次提取 PDF。"""
    path = tmp_path / "book.pdf"
    path.write_bytes(b"pdf")
    calls = install_pdf(monkeypatch, ["python"])
    store = KnowledgeStore(path)
    hit = store.search("python")[0]
    metadata = path.stat()
    os.utime(path, ns=(metadata.st_atime_ns, metadata.st_mtime_ns + 1_000_000_000))
    assert store.search("python") == [hit]
    assert store.read_chunk(hit["id"])["content"] == "python"
    assert len(calls) == 1


def test_pdf_page_count_has_hard_limit(tmp_path, monkeypatch):
    """验证 PDF 页数过多时在正文提取前拒绝，控制解析工作量。"""
    path = tmp_path / "book.pdf"
    path.write_bytes(b"pdf")
    install_pdf(monkeypatch, ["python", "python"])
    monkeypatch.setattr(knowledge, "MAX_PDF_PAGES", 1)
    with pytest.raises(ValueError, match="上限"):
        KnowledgeStore(path).search("python")


def test_real_pdf_text_layer_roundtrip(tmp_path):
    """验证真实 PDF 的文本层可检索，返回正确页码并可完整回读。"""
    pypdf = pytest.importorskip("pypdf")
    from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject

    writer = pypdf.PdfWriter()
    page = writer.add_blank_page(width=300, height=300)
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"),
                             NameObject("/Subtype"): NameObject("/Type1"),
                             NameObject("/BaseFont"): NameObject("/Helvetica")})
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)})
    })
    content = DecodedStreamObject()
    content.set_data(b"BT /F1 12 Tf 10 200 Td (Python generators yield) Tj ET")
    page[NameObject("/Contents")] = writer._add_object(content)
    stream = io.BytesIO()
    writer.write(stream)
    path = tmp_path / "text.pdf"
    path.write_bytes(stream.getvalue())
    store = KnowledgeStore(path)
    hit = store.search("GENERATORS")[0]
    assert hit["page"] == 1
    assert "Python generators yield" in store.read_chunk(hit["id"])["content"]


def test_file_growing_during_read_is_rejected(tmp_path, monkeypatch):
    """验证检查大小后读取变长仍被检测，不会绕过有界文件读取。"""
    path = tmp_path / "a.txt"
    path.write_bytes(b"python")
    original_open = knowledge.os.open

    def growing_open(target, flags):
        """模拟预检查后文件内容增长。

        参数：
            target: 被读取的文件路径。
            flags: 原始只读打开标记。
        返回值：
            对增长后文件的只读描述符。
        """
        path.write_bytes(b"python" * 100)
        return original_open(target, flags)

    monkeypatch.setattr(knowledge.os, "open", growing_open)
    with pytest.raises(ValueError, match="变化"):
        KnowledgeStore(path).search("python")


def test_empty_text_has_no_chunks_and_initial_failure_can_retry(tmp_path):
    """验证空文本不生成空片段，加载失败修复后可用同一实例重新加载。"""
    (tmp_path / "empty.txt").write_text(" \n", encoding="utf-8")
    path = tmp_path / "a.txt"
    path.write_bytes(b"\xff")
    store = KnowledgeStore(tmp_path)
    with pytest.raises(ValueError):
        store.search("python")
    path.write_text("python", encoding="utf-8")
    assert len(store.search("python")) == 1
    assert len(store._records) == 1


def test_readonly_operations_leave_knowledge_bytes_and_inventory_unchanged(documents):
    """验证构造、检索和回读都不创建索引文件或写入知识资料。"""
    before = {path.relative_to(documents): path.read_bytes() for path in documents.rglob("*") if path.is_file()}
    store = KnowledgeStore(documents)
    for hit in store.search("python 缓存"):
        store.read_chunk(hit["id"])
    after = {path.relative_to(documents): path.read_bytes() for path in documents.rglob("*") if path.is_file()}
    assert before == after
