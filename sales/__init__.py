"""会员空间平台 · 销售域（报价审批记录归档）。

模块划分遵循「渲染与存储分离」：

- `approval_record` 只做数据组装，产出 `ApprovalRecordDoc`，不 import 存储客户端、不做渲染；
- `attachments` 管版本与替换（部分唯一索引兜底），以及可见性白名单；
- `quote_source` 是上游报价/审批链的读取口（当前由本仓的 mock 表提供）；
- `storage` 是对象存储端口，内存实现可被测试「篡改」，S3 实现走 boto3。
"""

__all__ = ["approval_record", "attachments", "quote_source", "storage", "models", "db", "errors", "identity"]
