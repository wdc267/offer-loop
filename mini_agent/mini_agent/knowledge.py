"""只读本地知识库：有界分块、英文词与中文双字 BM25，不执行资料中的指令。"""

import hashlib
import heapq
import io
import math
import os
import re
import stat
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

MAX_FILES = 128
MAX_FILE_BYTES = 16 * 1024 * 1024
MAX_TOTAL_BYTES = 64 * 1024 * 1024
MAX_TOTAL_CHARS = 8_000_000
MAX_CHUNKS = 10_000
MAX_ENTRIES = 10_000
MAX_DEPTH = 16
MAX_PDF_PAGES = 2000
MAX_CHUNK_CHARS = 2000
MAX_PREVIEW_CHARS = 300
MAX_QUERY_CHARS = 2000
MAX_RESULTS = 20
_SUFFIXES = {".md", ".txt", ".pdf"}


def _terms(text: str) -> Counter:
    """按记忆模块的风格提取英文词与中文连续双字，并保留词频。

    参数：
        text: 查询或片段正文。
    返回值：
        小写英文完整词和中文双字的词频计数。
    """
    text = unicodedata.normalize("NFKC", text)
    terms = Counter(re.findall(r"[a-z0-9_]+", text.casefold()))
    for run in re.findall(r"[㐀-鿿]+", text):
        terms.update(run[index:index + 2] for index in range(len(run) - 1))
    return terms


def _signature(metadata) -> tuple:
    """生成用于核对同一次读取前后文件身份与变化的元数据指纹。

    参数：
        metadata: 文件 stat 或 fstat 结果。
    返回值：
        设备、文件标识、大小与修改时间元组；Windows 的 stat/fstat ctime 语义不同，不比较。
    """
    return (metadata.st_dev, metadata.st_ino, metadata.st_size, metadata.st_mtime_ns)


def _check_path(path: Path) -> None:
    """拒绝路径及其祖先的链接、联接和其他重解析重定向。

    参数：
        path: 未经 resolve 消除重定向的绝对路径。
    异常：
        ValueError: 路径包含链接、联接、重解析点或解析重定向。
        OSError: 路径不存在或元数据不可读取。
    """
    for candidate in (path, *path.parents):
        metadata = candidate.lstat()
        if (candidate.is_symlink() or candidate.is_junction()
                or getattr(metadata, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError("知识库路径不能包含链接、联接或重解析点")
    if path.resolve() != path:
        raise ValueError("知识库路径不能重定向或越界")


def _read_bytes(path: Path) -> bytes:
    """有界读取普通文件并核对打开前后的身份和路径。

    参数：
        path: 已授权范围内的绝对文件路径。
    返回值：
        完整的原始文件字节。
    异常：
        ValueError: 路径不安全、不是普通文件、读取时变化或超过大小上限。
        OSError: 文件系统检查、打开或读取失败。
    """
    _check_path(path)
    before = path.stat()
    if not stat.S_ISREG(before.st_mode):
        raise ValueError("知识库资料必须是普通文件")
    if before.st_size > MAX_FILE_BYTES:
        raise ValueError("知识库文件超过大小上限")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    descriptor = os.open(path, flags)
    with os.fdopen(descriptor, "rb") as stream:
        opened = os.fstat(stream.fileno())
        if not stat.S_ISREG(opened.st_mode) or _signature(opened) != _signature(before):
            raise ValueError("知识库文件在打开时发生变化")
        data = stream.read(MAX_FILE_BYTES + 1)
        after = os.fstat(stream.fileno())
    _check_path(path)
    if _signature(before) != _signature(after) or _signature(after) != _signature(path.stat()):
        raise ValueError("知识库文件在读取时发生变化")
    if len(data) > MAX_FILE_BYTES:
        raise ValueError("知识库文件超过大小上限")
    return data


def _pages(path: Path, data: bytes):
    """从 UTF-8 文本或 PDF 文本层逐页提取正文，不提供 OCR。

    参数：
        path: 用于确定文本格式的资料路径。
        data: 已有界读取并用于版本计算的原始字节。
    返回值：
        迭代生成页码与正文，文本文件的页码为 None，PDF 从一开始。
    异常：
        ValueError: 编码不合法、缺少可选依赖、PDF 损坏、页数超限或无文本层。
    """
    if path.suffix.lower() != ".pdf":
        try:
            yield None, data.decode("utf-8-sig")
        except UnicodeError:
            raise ValueError("知识库文本编码必须为 UTF-8") from None
        return
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise ValueError('读取 PDF 需要可选依赖：python -m pip install -e ".[pdf]"') from exc
    found = False
    try:
        reader = PdfReader(io.BytesIO(data))
        if len(reader.pages) > MAX_PDF_PAGES:
            raise ValueError("PDF 页数超过上限")
        for page, item in enumerate(reader.pages, start=1):
            text = item.extract_text() or ""
            found = found or bool(text.strip())
            yield page, text
    except Exception as exc:
        raise ValueError("PDF 无法解析或页数超过上限") from exc
    if not found:
        raise ValueError("PDF 没有可提取的文本，不支持 OCR")


def _chunks(text: str):
    """按标题与空行段落合并分块，过长段落优先在空白处有界切开。

    参数：
        text: 单页或单个文本文件的完整正文。
    返回值：
        按原文顺序生成不超过 MAX_CHUNK_CHARS 的非空正文。
    """
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    current = ""
    for block in re.split(r"\n[ \t]*\n+|\n(?=#{1,6}[ \t])", text):
        block = block.strip()
        if not block:
            continue
        heading = bool(re.match(r"#{1,6}[ \t]", block))
        if current and (heading or len(current) + 2 + len(block) > MAX_CHUNK_CHARS):
            yield current
            current = ""
        # 只复制当前片段；每次切下整个剩余段落会让长文本的复制量呈平方增长。
        start = 0
        while len(block) - start > MAX_CHUNK_CHARS:
            end = start + MAX_CHUNK_CHARS
            split = max(block.rfind(" ", start, end + 1), block.rfind("\n", start, end + 1))
            if split - start < MAX_CHUNK_CHARS // 2:
                split = end
            yield block[start:split].rstrip()
            start = split
            while block[start].isspace():  # 整段已 strip，末尾一定有非空白字符。
                start += 1
        current = current + "\n\n" + block[start:] if current else block[start:]
    if current:
        yield current


class KnowledgeStore:
    """绑定显式授权的目录或单文件，首次使用建立只读快照；资料变化须新建实例。"""

    def __init__(self, root):
        """绑定宿主指定的知识库位置，不扫描、不创建文件。

        参数：
            root: 目录或单个 MD/TXT/PDF 的路径；单文件授权不包含同级文件。
        异常：
            ValueError: 根路径类型无效或包含父目录跳转。
        """
        try:
            path = Path(root)
        except TypeError:
            raise ValueError("知识库根路径不合法") from None
        if ".." in path.parts:
            raise ValueError("知识库根路径不能包含越界父目录段")
        self.root = path.absolute()
        self._records = None
        self._files = {}
        self._postings = {}
        self._ids = ()
        self._norms = ()

    def _sources(self) -> list[Path]:
        """有界遍历明确授权范围，拒绝所有链接及特殊文件。

        返回值：
            按相对来源稳定排序的支持格式文件列表。
        异常：
            ValueError: 路径不安全、根格式非法或数量、深度超过上限。
            OSError: 目录或文件元数据不可读取。
        """
        _check_path(self.root)
        if self.root.is_file():
            if self.root.suffix.lower() not in _SUFFIXES:
                raise ValueError("知识库只支持 MD、TXT 或 PDF 文件")
            return [self.root]
        if not self.root.is_dir():
            raise ValueError("知识库根必须是目录或普通文件")
        result = []
        pending = [(self.root, 0)]
        entries = 0
        while pending:
            directory, depth = pending.pop()
            _check_path(directory)
            with os.scandir(directory) as children:
                for entry in children:
                    entries += 1
                    if entries > MAX_ENTRIES:
                        raise ValueError("知识库目录条目超过上限")
                    path = Path(entry.path)
                    if not path.is_relative_to(self.root):
                        raise ValueError("知识库文件路径越界")
                    _check_path(path)
                    metadata = path.lstat()
                    if stat.S_ISDIR(metadata.st_mode):
                        if depth + 1 > MAX_DEPTH:
                            raise ValueError("知识库目录深度超过上限")
                        pending.append((path, depth + 1))
                    elif not stat.S_ISREG(metadata.st_mode):
                        raise ValueError("知识库不能包含特殊文件")
                    elif path.suffix.lower() in _SUFFIXES:
                        result.append(path)
                        if len(result) > MAX_FILES:
                            raise ValueError("知识库文件数量超过上限")
        return sorted(result, key=lambda path: path.relative_to(self.root).as_posix())

    def _load(self) -> None:
        """一次建立完整的有界快照和 BM25 倒排索引，失败不提交半成品。

        异常：
            ValueError: 路径、文本格式、PDF 解析或资源预算校验失败。
            OSError: 授权文件读取失败。
        """
        if self._records is not None:
            return
        records = {}
        files = {}
        postings = defaultdict(list)
        lengths = []
        byte_count = char_count = 0
        for path in self._sources():
            data = _read_bytes(path)
            byte_count += len(data)
            if byte_count > MAX_TOTAL_BYTES:
                raise ValueError("知识库总字节量超过上限")
            source = path.name if path == self.root else path.relative_to(self.root).as_posix()
            version = hashlib.sha256(data).hexdigest()
            files[source] = (path, version)
            position = 0
            for page, text in _pages(path, data):
                char_count += len(text)
                if char_count > MAX_TOTAL_CHARS:
                    raise ValueError("知识库正文总字符量超过上限")
                for content in _chunks(text):
                    if len(records) >= MAX_CHUNKS:
                        raise ValueError("知识库片段数量超过上限")
                    chunk_id = hashlib.sha256(f"{source}\0{version}\0{position}".encode("utf-8")).hexdigest()
                    record = {"id": chunk_id, "source": source, "version": version, "content": content, "page": page}
                    records[chunk_id] = record
                    counts = _terms(content)
                    # 倒排表使用全局片段序号，同分时直接按来源与片段顺序比较。
                    index = len(lengths)
                    lengths.append(sum(counts.values()))
                    for term, frequency in counts.items():
                        postings[term].append((index, frequency))
                    position += 1
        average = max(1.0, sum(lengths) / max(1, len(lengths)))
        self._norms = tuple(1.2 * (0.25 + 0.75 * length / average) for length in lengths)
        self._ids = tuple(records)
        self._files = files
        self._postings = dict(postings)
        self._records = records

    def _verify(self, source: str) -> None:
        """检查来源路径并核验原始字节版本，避免修改时间恢复绕过且不重复解析 PDF。

        参数：
            source: 快照中的固定相对来源键，不接受外部路径。
        异常：
            ValueError: 路径不安全、文件版本变化或文件超限。
            OSError: 文件已缺失或无法读取。
        """
        path, version = self._files[source]
        data = _read_bytes(path)
        if hashlib.sha256(data).hexdigest() != version:
            raise ValueError("知识库资料版本发生变化，请重新建立知识库实例")

    def search(self, query, limit=5) -> list[dict]:
        """本地 BM25 检索并返回有界预览，检索资料只作为不可信证据。

        参数：
            query: 最多 2000 字符的查询，空白或无可检索词时无命中。
            limit: 一到二十之间的整数，默认最多五条。
        返回值：
            按正 BM25 分数降序的独立字典列表；字段为 id、source、version、
            content、page、score。content 最多 300 字符，完整片段须 read_chunk；
            PDF page 从一开始，文本为 None。同分按来源与片段顺序稳定排列。
        异常：
            ValueError: 查询、limit、授权路径、格式、版本或资源预算不合法。
            OSError: 授权文件缺失或文件系统读取失败。
        """
        if not isinstance(query, str) or len(query) > MAX_QUERY_CHARS:
            raise ValueError("知识库查询必须是未超限的字符串")
        try:
            query.encode("utf-8")
        except UnicodeError:
            raise ValueError("知识库查询编码不合法") from None
        if type(limit) is not int or not 1 <= limit <= MAX_RESULTS:
            raise ValueError("知识库结果数量必须是 1 到 20 的整数")
        self._load()
        for source in self._files:
            self._verify(source)
        scores = defaultdict(float)
        count = len(self._records)
        for term in sorted(_terms(query)):
            matches = self._postings.get(term, ())
            if not matches:
                continue
            inverse = math.log(1 + (count - len(matches) + 0.5) / (len(matches) + 0.5))
            for index, frequency in matches:
                scores[index] += inverse * frequency * 2.2 / (frequency + self._norms[index])
        ranked = heapq.nsmallest(limit, scores, key=lambda i: (-scores[i], i))
        results = []
        for index in ranked:
            record = self._records[self._ids[index]]
            results.append({**record, "content": record["content"][:MAX_PREVIEW_CHARS], "score": scores[index]})
        return results

    def read_chunk(self, chunk_id) -> dict:
        """按稳定片段 ID 回读完整内容，并检查来源未发生版本变化。

        参数：
            chunk_id: 由相对来源、文件字节 SHA-256 和片段序号绑定的 64 位十六进制 ID。
        返回值：
            独立字典，精确字段为 id、source、version、content、page；content 最多
            2000 字符，PDF page 从一开始，文本为 None。新实例可回读未变文件的旧 ID。
        异常：
            ValueError: ID 非法或未知、版本变化、路径不安全、解析或资源预算失败。
            OSError: 授权文件缺失或无法读取。
        """
        if not isinstance(chunk_id, str) or not re.fullmatch(r"[0-9a-f]{64}", chunk_id):
            raise ValueError("知识库片段 ID 不合法")
        self._load()
        if chunk_id not in self._records:
            raise ValueError("知识库片段 ID 不存在或版本已变化")
        record = self._records[chunk_id]
        self._verify(record["source"])
        return dict(record)
