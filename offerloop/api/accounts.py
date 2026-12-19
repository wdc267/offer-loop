"""Optional local multi-user gateway with isolated databases per account."""

import hashlib
import hmac
import json
import secrets
import sqlite3
import time
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles


def account_app(root, mode="demo", clock=time.time):
    """Authenticate before dispatching API requests; never accept a tenant path."""
    from offerloop.app import create_app

    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    database = root / "accounts.db"
    with sqlite3.connect(database) as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY,username TEXT UNIQUE,salt BLOB,password BLOB);
        CREATE TABLE IF NOT EXISTS logins(token TEXT PRIMARY KEY,user_id TEXT,expires REAL);
        CREATE TABLE IF NOT EXISTS attempts(address TEXT PRIMARY KEY,count INTEGER,reset REAL);
        """)
    app = FastAPI(title="OfferLoop accounts")
    children = {}

    @app.middleware("http")
    async def gateway(request: Request, call_next):
        path = request.url.path
        if not path.startswith("/api/"):
            return await call_next(request)
        if (
            request.method not in ("GET", "HEAD")
            and request.headers.get("origin")
            and request.headers["origin"] != str(request.base_url).rstrip("/")
        ):
            return JSONResponse({"detail": "不允许跨站请求"}, status_code=403)
        token = hashlib.sha256(
            request.cookies.get("offerloop_login", "").encode()
        ).hexdigest()
        with sqlite3.connect(database) as con:
            row = con.execute(
                "SELECT user_id FROM logins WHERE token=? AND expires>?",
                (token, clock()),
            ).fetchone()
        if path == "/api/auth/me":
            return JSONResponse(
                {
                    "authenticated": bool(row),
                    "multi_user": True,
                    "user_id": row[0] if row else None,
                }
            )
        if path == "/api/auth/logout" and request.method == "POST":
            with sqlite3.connect(database) as con:
                con.execute("DELETE FROM logins WHERE token=?", (token,))
            response = JSONResponse({"ok": True})
            response.delete_cookie("offerloop_login", path="/")
            return response
        if (
            path in ("/api/auth/login", "/api/auth/register")
            and request.method == "POST"
        ):
            address = request.client.host if request.client else "unknown"
            with sqlite3.connect(database) as con:
                con.execute("BEGIN IMMEDIATE")
                attempt = con.execute(
                    "SELECT count,reset FROM attempts WHERE address=?", (address,)
                ).fetchone()
                count = attempt[0] if attempt and attempt[1] > clock() else 0
                if count >= 20:
                    return JSONResponse(
                        {"detail": "请求过于频繁，请十分钟后重试"}, status_code=429
                    )
                con.execute(
                    "INSERT OR REPLACE INTO attempts VALUES(?,?,?)",
                    (address, count + 1, attempt[1] if count else clock() + 600),
                )
            try:
                body = await request.body()
                if len(body) > 4096:
                    raise ValueError()
                data = json.loads(body)
                username, password = data["username"], data["password"]
                if (
                    not isinstance(username, str)
                    or not isinstance(password, str)
                    or not 3 <= len(username) <= 60
                    or not 10 <= len(password) <= 128
                ):
                    raise ValueError()
            except (ValueError, KeyError, TypeError):
                return JSONResponse(
                    {"detail": "用户名需 3～60 字符，密码需 10～128 字符"},
                    status_code=422,
                )
            with sqlite3.connect(database) as con:
                user = con.execute(
                    "SELECT id,salt,password FROM users WHERE username=?", (username,)
                ).fetchone()
                if path.endswith("register"):
                    if con.execute("SELECT count(*) FROM users").fetchone()[0] >= 50:
                        return JSONResponse(
                            {"detail": "当前内测注册名额已满"}, status_code=429
                        )
                    if user:
                        return JSONResponse(
                            {"detail": "此用户名不可用"}, status_code=409
                        )
                    salt = secrets.token_bytes(16)
                    digest = hashlib.scrypt(
                        password.encode(), salt=salt, n=16384, r=8, p=1
                    )
                    uid = str(uuid4())
                    try:
                        con.execute(
                            "INSERT INTO users VALUES(?,?,?,?)",
                            (uid, username, salt, digest),
                        )
                    except sqlite3.IntegrityError:
                        return JSONResponse(
                            {"detail": "此用户名不可用"}, status_code=409
                        )
                else:
                    digest = hashlib.scrypt(
                        password.encode(),
                        salt=user[1] if user else b"0" * 16,
                        n=16384,
                        r=8,
                        p=1,
                    )
                    if not user or not hmac.compare_digest(digest, user[2]):
                        return JSONResponse(
                            {"detail": "用户名或密码错误"}, status_code=401
                        )
                    uid = user[0]
                raw_token = secrets.token_urlsafe(32)
                con.execute("DELETE FROM logins WHERE expires<=?", (clock(),))
                con.execute(
                    "INSERT INTO logins VALUES(?,?,?)",
                    (
                        hashlib.sha256(raw_token.encode()).hexdigest(),
                        uid,
                        clock() + 86400,
                    ),
                )
            response = JSONResponse({"authenticated": True, "user_id": uid})
            response.set_cookie(
                "offerloop_login",
                raw_token,
                httponly=True,
                samesite="strict",
                secure=request.url.scheme == "https",
                max_age=86400,
                path="/",
            )
            response.headers["Cache-Control"] = "no-store"
            return response
        if not row:
            return JSONResponse({"detail": "请先登录"}, status_code=401)
        uid = row[0]
        if uid not in children:
            from offerloop.migrate import upgrade

            tenant = root / (uid + ".db")
            upgrade(tenant)
            children[uid] = create_app(tenant, mode)
            tenant.touch(exist_ok=True)
        messages = []

        async def capture(message):
            messages.append(message)

        await children[uid](request.scope, request.receive, capture)
        from starlette.responses import Response

        start = messages[0]
        result = Response(
            b"".join(m.get("body", b"") for m in messages[1:]),
            status_code=start["status"],
        )
        result.raw_headers = start["headers"]
        return result

    build = Path(__file__).resolve().parents[1] / "web/dist"
    if build.is_dir():
        app.mount("/", StaticFiles(directory=build, html=True))
    return app
