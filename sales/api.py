"""FastAPI 应用与下载接口。

接口：`GET /api/sales/contracts/{cid}/attachments/{aid}/download`

返回 5 分钟有效的预签名链接；顺序固定为「鉴权 → 查附件 → 读对象重算 SHA-256 → 比对 → 签 URL」。
失败响应体只含稳定错误码与通用文案，**不回显哈希或 object_key**（AC4）。

鉴权：真实环境从 IAM 取 `Actor`；本单用一个轻量请求头约定注入访问者，便于测试。
"""

from __future__ import annotations

import uuid

from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse

from .attachments import DownloadTicket, resolve_download
from .db import create_db_engine, new_session
from .errors import SalesError
from .identity import Actor
from .storage import MemoryObjectStore, ObjectStore


def _actor_from_headers(x_actor_id: str | None, x_actor_name: str | None) -> Actor:
    return Actor(id=x_actor_id or "", name=x_actor_name or "")


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    if request.client is not None and request.client.host:
        return request.client.host
    return ""


def create_app(
    *,
    engine=None,
    store: ObjectStore | None = None,
) -> FastAPI:
    """创建应用。`engine` 与 `store` 可注入（测试用内存存储；生产用 S3 与 PG）。"""

    app = FastAPI(title="会员空间平台 · 销售域附件服务", version="1.0.0")
    app.state.engine = engine or create_db_engine()
    app.state.store = store or MemoryObjectStore()

    @app.get("/healthz")
    def healthz():
        return {"status": "ok"}

    @app.get("/api/sales/contracts/{cid}/attachments/{aid}/download")
    def download_attachment(
        cid: str,
        aid: str,
        request: Request,
        x_actor_id: str | None = Header(default=None),
        x_actor_name: str | None = Header(default=None),
    ):
        actor = _actor_from_headers(x_actor_id, x_actor_name)
        session = new_session(app.state.engine)
        try:
            try:
                contract_id = uuid.UUID(cid)
                attachment_id = uuid.UUID(aid)
            except ValueError:
                raise SalesError("参数不合法", code="BAD_REQUEST", http_status=400)

            ticket: DownloadTicket = resolve_download(
                session,
                contract_id=contract_id,
                attachment_id=attachment_id,
                actor=actor,
                client_ip=_client_ip(request),
                store=app.state.store,
            )
            return {
                "url": ticket.url,
                "expires_in": ticket.expires_in,
                "method": "GET",
            }
        except SalesError as exc:
            return JSONResponse(
                status_code=exc.http_status,
                content={"error": {"code": exc.code, "message": exc.message}},
            )
        finally:
            session.close()

    return app


app = create_app()
