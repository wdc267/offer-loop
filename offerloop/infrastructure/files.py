"""Opaque file IDs: local implementation, replaceable by S3-compatible storage."""

import os
import re
from pathlib import Path
from uuid import uuid4


class LocalFiles:
    """Store original file bytes under opaque local file IDs."""

    def __init__(self, db):
        """Create a file adapter rooted next to the given database path.

        参数：
            db: 数据库文件路径，用于推导本地文件存放目录。
        """
        self.root = Path(str(db) + ".files")

    def path(self, key):
        """Resolve an opaque 32-character hex file ID to its local path.

        参数：
            key: 文件 ID，必须是 32 位小写十六进制字符串。

        返回值：
            对应的本地文件路径。

        异常：
            ValueError: 文件 ID 格式不合法时抛出。
        """
        if not re.fullmatch(r"[0-9a-f]{32}", key):
            raise ValueError("invalid_file_id")
        return self.root / key

    def put(self, content):
        """Persist bytes as a new opaque file and return its storage reference.

        参数：
            content: 需要落盘的原始字节内容。

        返回值：
            形如 ``b"offerloop-file:<id>"`` 的存储引用。
        """
        self.root.mkdir(parents=True, exist_ok=True)
        key = uuid4().hex
        with self.path(key).open("xb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        return ("offerloop-file:" + key).encode()

    def get(self, reference):
        """Read stored bytes for a reference or pass through legacy raw bytes.

        参数：
            reference: ``offerloop-file:`` 前缀引用，或数据库中的旧原始字节。

        返回值：
            引用对应的原始字节内容。

        异常：
            ValueError: 引用中的文件 ID 格式不合法。
            FileNotFoundError: 引用的本地文件不存在。
        """
        raw = bytes(reference)
        if not raw.startswith(b"offerloop-file:"):
            return raw  # Existing database originals remain readable.
        return self.path(raw[len(b"offerloop-file:") :].decode("ascii")).read_bytes()

    def remove(self, reference):
        """Reject permanent deletion because cleanup is intentionally disabled.

        参数：
            reference: 待删除的文件存储引用。

        异常：
            RuntimeError: 永久清理未启用时总是抛出，提示使用可恢复回收站。
        """
        raise RuntimeError("永久清理尚未启用，请使用可恢复的回收站")
