"""Local Windows-account protected credentials, never returned to the browser."""

import ctypes
import sys
from ctypes import wintypes
from pathlib import Path

import httpx
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, SecretStr, field_validator

from offerloop.infrastructure.storage import connect


def protect(value: bytes, decrypt=False):
    """Use Windows DPAPI with no interactive UI; refuse plaintext fallback."""
    if sys.platform != "win32":
        raise RuntimeError("当前密钥保存仅支持 Windows 本机账户加密")

    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]

    buffer = ctypes.create_string_buffer(value)
    source = Blob(len(value), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    result = Blob()
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    operation = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    operation.argtypes = [
        ctypes.POINTER(Blob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(Blob),
    ]
    operation.restype = wintypes.BOOL
    if not operation(
        ctypes.byref(source), None, None, None, None, 1, ctypes.byref(result)
    ):
        raise RuntimeError("密钥加解密失败，请使用保存时的 Windows 账户")
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        kernel.LocalFree(result.data)


def read_key(db):
    """None means legacy configuration, empty means explicitly cleared."""
    if db is None:
        return None
    db = Path(db).with_name("model-settings.db")
    if not db.exists():
        return None
    with connect(db) as con:
        if not con.execute(
            "SELECT 1 FROM sqlite_master WHERE name='model_credentials'"
        ).fetchone():
            return None
        row = con.execute(
            "SELECT encrypted FROM model_credentials WHERE id=1"
        ).fetchone()
    if row is None:
        return None
    return protect(row[0], decrypt=True).decode() if row[0] else ""


class KeyInput(BaseModel):
    """SecretStr keeps validation errors and representations free of secrets."""

    model_config = ConfigDict(hide_input_in_errors=True)
    api_key: SecretStr

    @field_validator("api_key")
    @classmethod
    def valid_key(cls, value):
        raw = value.get_secret_value()
        if not 8 <= len(raw) <= 512 or any(ord(c) < 33 or ord(c) > 126 for c in raw):
            raise ValueError("密钥须为 8～512 个非空白 ASCII 字符")
        return value


def credential_routes(db):
    """Manage a single fixed-provider credential in the local database."""
    db = Path(db).with_name("model-settings.db")
    with connect(db) as con:
        con.execute(
            "CREATE TABLE IF NOT EXISTS model_credentials(id INTEGER PRIMARY KEY, encrypted BLOB NOT NULL)"
        )
    router = APIRouter(prefix="/api/settings/model")

    @router.api_route("", methods=["GET", "PUT", "DELETE"])
    async def settings(request: Request, response: Response):
        response.headers["Cache-Control"] = "no-store"
        if request.headers.get("origin") and request.headers["origin"] != str(
            request.base_url
        ).rstrip("/"):
            raise HTTPException(403, "仅允许本机页面操作密钥")
        if request.method == "PUT":
            if (
                request.headers.get("content-type", "").split(";")[0]
                != "application/json"
            ):
                raise HTTPException(415, "请使用 JSON 请求")
            try:
                value = KeyInput.model_validate(await request.json())
            except (ValueError, TypeError):
                raise HTTPException(
                    422, "密钥须为 8～512 个非空白 ASCII 字符"
                ) from None
            try:
                encrypted = protect(value.api_key.get_secret_value().encode())
            except RuntimeError as exc:
                raise HTTPException(400, str(exc)) from None
            with connect(db, True) as con:
                con.execute(
                    "INSERT OR REPLACE INTO model_credentials VALUES(1,?)", (encrypted,)
                )
        elif request.method == "DELETE":
            with connect(db, True) as con:
                con.execute(
                    "INSERT OR REPLACE INTO model_credentials VALUES(1,?)", (b"",)
                )
        with connect(db) as con:
            row = con.execute(
                "SELECT length(encrypted) FROM model_credentials WHERE id=1"
            ).fetchone()
        return {
            "configured": bool(row and row[0]),
            "mask": "••••••••" if row and row[0] else "",
            "source": "本机加密保存"
            if row and row[0]
            else "已清除"
            if row
            else "尚未在页面配置（真实模式可沿用原配置）",
            "provider": "DeepSeek",
            "model": "deepseek-flash",
        }

    @router.post("/test")
    def test_connection(request: Request, response: Response):
        if request.headers.get("origin") and request.headers["origin"] != str(
            request.base_url
        ).rstrip("/"):
            raise HTTPException(403, "仅允许本机页面操作密钥")
        response.headers["Cache-Control"] = "no-store"
        try:
            key = read_key(db)
            if not key:
                raise HTTPException(400, "请先保存 API Key")
            result = httpx.get(
                "https://api.deepseek.com/models",
                headers={"Authorization": "Bearer " + key},
                timeout=8,
                follow_redirects=False,
            )
            if result.status_code in (401, 403):
                raise HTTPException(400, "密钥无效或没有访问权限")
            if result.status_code != 200:
                raise HTTPException(502, "服务暂不可用，请稍后重试")
            return {"message": "连接成功，密钥验证通过；未发起文本生成。"}
        except (httpx.HTTPError, RuntimeError):
            raise HTTPException(502, "连接失败，请检查网络或重新保存密钥") from None

    return router
