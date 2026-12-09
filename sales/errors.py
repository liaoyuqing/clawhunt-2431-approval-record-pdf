"""业务错误类型。

每个错误带稳定错误码（code）与 HTTP 状态，API 层统一转成
`{"error": {"code": ..., "message": ...}}` 形状的响应体。

注意：任何错误 message 都不得包含哈希值或对象存储键（AC4 要求失败响应体不回显）。
"""

from __future__ import annotations


class SalesError(Exception):
    """销售域业务异常基类。"""

    code = "SALES_ERROR"
    http_status = 500

    def __init__(self, message: str = "", *, code: str | None = None, http_status: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        if http_status is not None:
            self.http_status = http_status


class ContractNotFound(SalesError):
    """合同不存在，或当前访问者对该合同无权限（两者对外都返回 404，避免泄露存在性）。"""

    code = "CONTRACT_NOT_FOUND"
    http_status = 404


class AttachmentNotFound(SalesError):
    """附件不存在或不属于该合同。"""

    code = "ATTACHMENT_NOT_FOUND"
    http_status = 404


class QuoteVersionNotFound(SalesError):
    """报价版本不存在。"""

    code = "QUOTE_VERSION_NOT_FOUND"
    http_status = 404


class ApprovalChainMissing(SalesError):
    """非 rep 报价缺少审批链，拒绝生成（零写入）。"""

    code = "APPROVAL_CHAIN_MISSING"
    http_status = 422


class AttachmentIntegrityFailed(SalesError):
    """对象存储中的字节与库内 sha256 不一致（对象被篡改）。"""

    code = "ATTACHMENT_INTEGRITY_FAILED"
    http_status = 500


class AttachmentObjectMissing(SalesError):
    """对象存储中找不到该附件对象。"""

    code = "ATTACHMENT_OBJECT_MISSING"
    http_status = 502


class TemplateRenderError(SalesError):
    """模板渲染失败（例如字体缺字）。"""

    code = "TEMPLATE_RENDER_FAILED"
    http_status = 500


class ObjectStorageError(SalesError):
    """对象存储访问异常。"""

    code = "OBJECT_STORAGE_ERROR"
    http_status = 502
