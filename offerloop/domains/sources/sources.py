"""Bounded approved-source collection and review-before-publish role drafts."""

import hashlib
import ipaddress
import json
import os
import socket
import time
from html.parser import HTMLParser
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from offerloop.infrastructure.storage import connect


class DraftInput(BaseModel):
    role: str = Field(min_length=1, max_length=80)
    content: str = Field(min_length=1, max_length=2000)
    source_url: str = Field(default="", max_length=500)
    permission: bool = False


class FetchInput(BaseModel):
    role: str = Field(min_length=1, max_length=80)
    url: str = Field(max_length=500)


class Approve(BaseModel):
    target_id: UUID | None = None
    revision: int | None = None
    template_key: str | None = Field(default=None, max_length=80)


def initialize_sources(con):
    con.executescript("""
    CREATE TABLE IF NOT EXISTS source_drafts(id TEXT PRIMARY KEY,data TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS source_jobs(id TEXT PRIMARY KEY,data TEXT NOT NULL,lease REAL NOT NULL);
    """)


def approved_address(url):
    """Pin public DNS to the request while keeping original TLS SNI and Host."""
    parts = urlsplit(url)
    hosts = {
        h.strip().lower()
        for h in os.getenv("OFFERLOOP_SOURCE_HOSTS", "").split(",")
        if h.strip()
    }
    if (
        parts.scheme != "https"
        or parts.port not in (None, 443)
        or parts.username
        or parts.password
        or parts.fragment
        or not parts.hostname
        or parts.hostname.lower() not in hosts
    ):
        raise ValueError("来源未获平台许可，请使用授权资料手动导入")
    addresses = socket.getaddrinfo(parts.hostname, 443, type=socket.SOCK_STREAM)
    if not addresses or any(
        not ipaddress.ip_address(item[4][0]).is_global for item in addresses
    ):
        raise ValueError("禁止访问本机、私网或特殊网络地址")
    address = addresses[0][4][0]
    if ":" in address:
        address = "[" + address + "]"
    return parts, "https://" + address + (parts.path or "/") + (
        "?" + parts.query if parts.query else ""
    )


class VisibleText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hidden = 0
        self.values = []

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.hidden += 1

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.hidden = max(0, self.hidden - 1)

    def handle_data(self, data):
        if not self.hidden and data.strip():
            self.values.append(data.strip())


def collect(url):
    parts, pinned = approved_address(url)
    with httpx.Client(timeout=8, follow_redirects=False, trust_env=False) as client:
        with client.stream(
            "GET",
            pinned,
            headers={
                "Host": parts.hostname,
                "User-Agent": "OfferLoop-approved-source/1",
            },
            extensions={"sni_hostname": parts.hostname.encode()},
        ) as response:
            if response.status_code != 200:
                raise ValueError("来源受限或不可用，请导入授权快照")
            if not any(
                t in response.headers.get("content-type", "")
                for t in ("text/plain", "text/html")
            ):
                raise ValueError("仅支持静态文本来源")
            raw = bytearray()
            started = time.monotonic()
            for chunk in response.iter_bytes():
                if len(raw) + len(chunk) > 200000 or time.monotonic() - started > 10:
                    raise ValueError("来源超过大小或时间限制")
                raw.extend(chunk)
    parser = VisibleText()
    parser.feed(raw.decode("utf-8", errors="replace"))
    text = "\n".join(parser.values)
    if not text or any(
        word in text[:3000] for word in ("验证码", "captcha", "登录后查看")
    ):
        raise ValueError("来源需要验证，请导入授权快照")
    if len(text) > 2000:
        raise ValueError("页面正文超过 JD 限制，请手动选择相关内容导入")
    return text


def store_draft(con, role, content, url):
    draft = {
        "id": str(uuid4()),
        "role": role,
        "content": content,
        "source_url": url,
        "source_version": hashlib.sha256(content.encode()).hexdigest(),
        "status": "待审核",
        "published_at": None,
        "collected_at": int(time.time()),
    }
    con.execute(
        "INSERT INTO source_drafts VALUES(?,?)", (draft["id"], json.dumps(draft))
    )
    return draft


def run_source_job(db, clock=time.time):
    """Claim one bounded job; uncertain expired HTTP is not replayed automatically."""
    with connect(db, True) as con:
        initialize_sources(con)
        row = con.execute(
            "SELECT * FROM source_jobs WHERE lease<=? ORDER BY lease LIMIT 1",
            (clock(),),
        ).fetchone()
        if not row:
            return False
        job = json.loads(row["data"])
        if job["status"] != "queued":
            job.update(status="failed", notice="采集进程中断，请检查后重试或手动导入")
            con.execute(
                "UPDATE source_jobs SET data=?,lease=1e20 WHERE id=?",
                (json.dumps(job), row["id"]),
            )
            return True
        token = str(uuid4())
        job.update(status="running", token=token)
        con.execute(
            "UPDATE source_jobs SET data=?,lease=? WHERE id=?",
            (json.dumps(job), clock() + 30, row["id"]),
        )
    try:
        text = collect(job["url"])
        with connect(db, True) as con:
            current = json.loads(
                con.execute(
                    "SELECT data FROM source_jobs WHERE id=?", (row["id"],)
                ).fetchone()[0]
            )
            if current.get("status") != "running" or current.get("token") != token:
                return True
            draft = store_draft(con, job["role"], text, job["url"])
            job.update(status="done", draft_id=draft["id"])
            con.execute(
                "UPDATE source_jobs SET data=?,lease=1e20 WHERE id=?",
                (json.dumps(job), row["id"]),
            )
    except (ValueError, OSError, httpx.HTTPError):
        with connect(db, True) as con:
            current = json.loads(
                con.execute(
                    "SELECT data FROM source_jobs WHERE id=?", (row["id"],)
                ).fetchone()[0]
            )
            if current.get("status") != "running" or current.get("token") != token:
                return True
            job.update(
                status="failed", notice="来源受限、超限或网络失败；请手动导入授权快照"
            )
            con.execute(
                "UPDATE source_jobs SET data=?,lease=1e20 WHERE id=?",
                (json.dumps(job), row["id"]),
            )
    return True


def source_routes(db):
    with connect(db) as con:
        initialize_sources(con)
    routes = APIRouter(prefix="/api/sources")

    @routes.get("")
    def list_sources():
        with connect(db) as con:
            return {
                "drafts": [
                    json.loads(r[0])
                    for r in con.execute("SELECT data FROM source_drafts")
                ],
                "jobs": [
                    json.loads(r[0])
                    for r in con.execute("SELECT data FROM source_jobs")
                ],
            }

    @routes.post("/import", status_code=201)
    def manual(request: DraftInput):
        if not request.permission:
            raise HTTPException(422, "请确认资料使用授权")
        with connect(db, True) as con:
            return store_draft(con, request.role, request.content, request.source_url)

    @routes.post("/collect", status_code=202)
    def queue(request: FetchInput):
        try:
            approved_address(request.url)
        except (ValueError, OSError):
            raise HTTPException(422, "来源未获许可或地址不安全，请手动导入") from None
        job = {
            "id": str(uuid4()),
            "status": "queued",
            "role": request.role,
            "url": request.url,
        }
        with connect(db, True) as con:
            if (
                con.execute(
                    "SELECT count(*) FROM source_jobs WHERE lease<1e19"
                ).fetchone()[0]
                >= 3
            ):
                raise HTTPException(429, "最多三个待处理采集任务")
            con.execute(
                "INSERT INTO source_jobs VALUES(?,?,0)", (job["id"], json.dumps(job))
            )
        return job

    @routes.post("/jobs/{key}/cancel")
    def cancel(key: UUID):
        with connect(db, True) as con:
            row = con.execute(
                "SELECT data FROM source_jobs WHERE id=?", (str(key),)
            ).fetchone()
            if not row:
                raise HTTPException(404, "任务不存在")
            job = json.loads(row[0])
            job["status"] = "cancelled"
            con.execute(
                "UPDATE source_jobs SET data=?,lease=1e20 WHERE id=?",
                (json.dumps(job), str(key)),
            )
        return job

    @routes.post("/{key}/approve")
    def approve(key: UUID, request: Approve):
        with connect(db, True) as con:
            row = con.execute(
                "SELECT data FROM source_drafts WHERE id=?", (str(key),)
            ).fetchone()
            if not row:
                raise HTTPException(404, "草稿不存在")
            draft = json.loads(row[0])
            if draft["status"] == "已启用":
                return draft
            if request.target_id:
                target = str(request.target_id)
                current = con.execute(
                    "SELECT * FROM targets WHERE id=?", (target,)
                ).fetchone()
                if not current or current["revision"] != request.revision:
                    raise HTTPException(409, "岗位已变化，请重新审核")
                con.execute(
                    "UPDATE targets SET name=?,jd=?,revision=revision+1 WHERE id=?",
                    (draft["role"], draft["content"], target),
                )
            else:
                from offerloop.domains.roles.product import ROLES

                template_key = request.template_key or (
                    draft["role"] if draft["role"] in ROLES else ""
                )
                if template_key:
                    if template_key not in ROLES:
                        raise HTTPException(422, "岗位模板不存在")
                    existing = con.execute(
                        "SELECT target_id FROM template_targets WHERE key=?",
                        (template_key,),
                    ).fetchone()
                    if existing:
                        target = existing["target_id"]
                        current = con.execute(
                            "SELECT * FROM targets WHERE id=?", (target,)
                        ).fetchone()
                        if not current or current["revision"] != request.revision:
                            raise HTTPException(409, "岗位已变化，请重新审核")
                        con.execute(
                            "UPDATE targets SET name=?,jd=?,revision=revision+1 WHERE id=?",
                            (draft["role"], draft["content"], target),
                        )
                    else:
                        target = str(uuid4())
                        con.execute(
                            "INSERT INTO targets VALUES(?,?,?,1)",
                            (target, draft["role"], draft["content"]),
                        )
                        con.execute(
                            "INSERT INTO template_targets VALUES(?,?)",
                            (template_key, target),
                        )
                else:
                    target = str(uuid4())
                    con.execute(
                        "INSERT INTO targets VALUES(?,?,?,0)",
                        (target, draft["role"], draft["content"]),
                    )
            draft.update(status="已启用", target_id=target)
            con.execute(
                "UPDATE source_drafts SET data=? WHERE id=?",
                (json.dumps(draft), str(key)),
            )
        return draft

    return routes
