# 报价审批记录 PDF 生成并归入合同附件（S3-SALES-036）

把一个报价版本（报价、审批链、计算快照）组装成「报价审批记录」PDF，作为
`type=approval_record`、`visibility=internal` 的合同附件归档；重新生成时旧附件作废、
新附件版本号 +1；下载接口在签名 URL 之前流式重算 SHA-256，对象被篡改时返回 500 并写安全告警。

## 技术栈与结构

- Python 3.11+ / FastAPI / SQLAlchemy 2 / Alembic / PostgreSQL 16；生产对象存储用 S3/MinIO（boto3）。
- `sales/approval_record.py`：只做数据组装，产出 `ApprovalRecordDoc`（字段顺序固定），不渲染、不碰存储。
- `render/template_stub.py`：模板渲染的本地桩，把文档渲染成真实可抽全文的 PDF（reportlab CID 字体）。
- `sales/attachments.py`：附件版本与替换；部分唯一索引 `UNIQUE (contract_id, type) WHERE superseded_at IS NULL` 兜底；下载前哈希复核与安全告警。
- `sales/archive.py`：编排「读报价版本 → 组装 → 渲染 → 落库」。
- `sales/db.py` / `sales/models.py` / `sales/storage.py` / `sales/api.py` / `sales/quote_source.py`。
- `alembic/`：建表迁移（含部分唯一索引）。

## 安装

```
python -m venv .venv
. .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

## 运行迁移（PostgreSQL 16）

连接串只从环境变量读入，仓库与正文里不含任何口令：

```
export SALES_DATABASE_URL='postgresql+psycopg://<user>:<password>@<host>:<port>/<db>'
python -m alembic upgrade head
```

预期输出（节选）：`Running upgrade  -> 0001_init, ...`，随后数据库出现 6 张 `sales_*` 表与部分唯一索引
`uq_sales_attachment_active`。

## 跑测试（默认 SQLite，零依赖、可复现）

```
python -m pytest -q
```

预期输出：`26 passed, 1 skipped`（跳过的是仅 PG 可跑的并发行级锁用例）。
要在 PostgreSQL 16 上跑（含并发用例）：

```
export SALES_TEST_PG_URL='postgresql+psycopg://<user>:<password>@<host>:<port>/<db>'
python -m pytest -q
```

预期输出：`27 passed`（PG 后端每个用例建独立 schema，用完 DROP）。

## 一键产出证据

```
python scripts/run_evidence.py
```

会把四组 AC 的 `pytest -v` 原始输出写到 `reports/ac1-attachment.log`、`ac2-pdf.log`、
`ac3-version.log`、`ac4-integrity.log`，并汇总 `reports/summary.json`（测试数、退出码、
样例 PDF 字节数与 SHA-256，均由脚本现算）。设置 `EVIDENCE_DIR=reports/pg16` 可把 PG16 结果另存。

## 样例 PDF

```
python scripts/generate_sample_pdf.py
```

生成 `samples/approval_record_sample.pdf`（企业名/姓名/内网 IP 全部虚构），含：基本信息、
报价明细、审批链每步（角色/姓名/动作/意见/时间/操作 IP）、被跳过步骤。

样例字节可复现：渲染器用 `SimpleDocTemplate(..., invariant=1)` 关掉 reportlab 自带的时间戳与
文档 ID，样例脚本给组装传入固定 `generated_at`，因此同一输入重复生成得到同一 SHA-256
（`tests/test_ac2_pdf.py::test_ac2_sample_pdf_reproducible` 断言两次渲染字节相等且等于仓库内文件）。

## 对接点与 mock 说明（如实）

- **模板渲染**：`render/template_stub.py` 是可运行的本地渲染桩。生产环境换成远程「文书渲染服务」
  适配器即可，`ApprovalRecordDoc` 结构与字段顺序不变。
- **对象存储**：业务层只依赖 `ObjectStore` 协议。测试用 `MemoryObjectStore`（进程内字典，提供
  `tamper()`/`delete()` 注入篡改与丢失），生产用 `S3ObjectStore`（boto3，预签名有效期 300 秒）。
- **DB**：测试默认 SQLite（`BEGIN IMMEDIATE` 提供等价写锁），PG16 用真实 `SELECT ... FOR UPDATE` 行锁；
  两后端用同一条部分唯一索引 DDL 表达「同一合同同一 type 只允许一条有效附件」。
- **鉴权来源**：生产由上游 IAM 网关校验令牌签名后把已验签身份注入 `request.state.actor`，
  服务只信任该对象，缺失即 401 `UNAUTHENTICATED`，**不会**回退去读客户端可控的请求头。
  仅当环境变量 `SALES_DEV_ACTOR=1`（本地/测试）时才启用 `x-actor-id`/`x-actor-name` 请求头桩，
  这是 dev-only 开关，生产不设即关闭。可见范围只由「合同负责人 / 其主管 / 会所负责人」三者决定，
  越权一律 404 且不读对象。
- **报价/审批链来源**：真实环境由 S3-SALES / S2-CRM 提供；本仓用 `sales_*` 镜像表承载，
  `load_quote_bundle` 换成上游接口调用即可，归档逻辑不变。

## 下载接口

`GET /api/sales/contracts/{cid}/attachments/{aid}/download`，顺序固定：
鉴权 → 查附件 → 流式读对象重算 SHA-256 → 比对 → 签 300 秒预签名 URL。
不一致返回 `500 ATTACHMENT_INTEGRITY_FAILED` 并写一条 `security_alert`，响应体不回显哈希与对象键；
对象丢失返回 `502 ATTACHMENT_OBJECT_MISSING`；无权限/不存在返回 404；未通过身份认证（生产路径
缺少已验签身份，或 dev 桩未开启却只带请求头）返回 `401 UNAUTHENTICATED`，且此时不建数据库会话、
不读对象、不签 URL。
