"""FastAPI 应用与下载接口。

接口：`GET /api/sales/contracts/{cid}/attachments/{aid}/download`

返回 5 分钟有效的预签名链接；顺序固定为「鉴权 → 查附件 → 读对象重算 SHA-256 → 比对 → 签 URL」。
失败响应体只含稳定错误码与通用文案，**不回显哈希或 object_key**（AC4）。

鉴权来源（两选一，默认走生产路径）：

- 生产：上游 IAM 网关校验令牌签名后把已验签身份注入 `request.state.actor`（`sales.identity.Actor`）。
  本服务只信任该对象；**没有**就返回 401 `UNAUTHENTICATED`，绝不回退去读客户端可控的请求头。
- 本地/测试：仅当环境变量 `SALES_DEV_ACTOR=1` 时，才用 `x-actor-id`/`x-actor-name` 请求头构造
  `Actor`。这是 dev-only 桩，生产部署不设该变量即自动关闭；即便误设，网关也会先覆盖
  `request.state.actor` 且网关会剥离外部同名头。
"""

from __future__ import annotations

import os
import uuid

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .attachments import DownloadTicket, resolve_download
from .db import create_db_engine, new_session
from .errors import SalesError
from .identity import Actor
from .storage import MemoryObjectStore, ObjectStore

DEV_ACTOR_ENV = "SALES_DEV_ACTOR"


def _dev_actor_enabled() -> bool:
    return (os.environ.get(DEV_ACTOR_ENV) or "").strip().lower() in {"1", "true", "yes"}


def _unauthenticated() -> SalesError:
    return SalesError("未通过身份认证", code="UNAUTHENTICATED", http_status=401)


def _actor_from_dev_headers(request: Request) -> Actor:
    """dev-only：从请求头构造访问者。只在 `SALES_DEV_ACTOR=1` 时被调用。"""

    actor_id = (request.headers.get("x-actor-id") or "").strip()
    if not actor_id:
        raise _unauthenticated()
    return Actor(id=actor_id, name=(request.headers.get("x-actor-name") or "").strip())


def _resolve_actor(request: Request) -> Actor:
    """解析访问者。

    生产路径只读 `request.state.actor`（网关验签后注入）；缺失即 401，不读任何请求头，
    因此客户端无法通过伪造 `x-actor-id` 提升权限。dev 桩必须显式开启环境变量才生效。
    """

    if _dev_actor_enabled():
        return _actor_from_dev_headers(request)
    actor = getattr(request.state, "actor", None)
    if actor is None:
        raise _unauthenticated()
    return actor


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
    def download_attachment(cid: str, aid: str, request: Request):
        session = None
        try:
            # 鉴权在最前：未认证时连数据库与对象存储都不会被触达。
            actor = _resolve_actor(request)
            try:
                contract_id = uuid.UUID(cid)
                attachment_id = uuid.UUID(aid)
            except ValueError:
                raise SalesError("参数不合法", code="BAD_REQUEST", http_status=400)

            session = new_session(app.state.engine)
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
            if session is not None:
                session.close()

    return app


app = create_app()