# main-dev 持仓复盘与交易/交割导入完善计划

> **状态：✅ 已完成（2026-08-31）。** 导入/复盘/MCP/前端均已落地并提交（71726da、be063a3、4724385、f277a61），实施记录见 `main-dev-session-memory.md`。

## Summary

- 实施分支：在已完成 `main + dev` 合并后的本地 `main-dev` 上继续开发。
- 第一版优先支持 CSV/XLSX 交割单/交易流水导入；图片识别沿用 `dev` 已有能力，不扩展 PDF/OCR。
- 导入流程采用“解析预览 -> 用户确认 -> 保存交易记录 -> 自动同步持仓/账户资金 -> 触发或回补每日复盘”。
- 每日复盘保存结构化行情/盈亏/交易/风险指标，并生成 AI 摘要；支持指定日期区间手动回补。
- MCP 暴露同一套导入、查询、复盘生成能力，复用 `main` 的 MCP/PAT/审计体系。

## Implementation Changes

### 交易与交割入库

- 复用合并后的 `TradeRecord` 作为交易事实源，新增交割字段：`settlement_date`、`currency`、`gross_amount`、`net_amount`、`commission`、`stamp_tax`、`transfer_fee`、`other_fee`、`trade_no`、`order_no`、`raw_payload`、`sync_status`。
- 新增 `TradeImportBatch` 表保存导入批次、文件名、解析状态、warnings、preview rows、确认时间；`import_id` 使用 `account_id + trade_no/order_no + traded_at + symbol + side + amount` 去重。
- 新增 `src/core/trade_importer.py`：支持 CSV stdlib 解析、XLSX 用 `openpyxl>=3.1.0`；内置通用字段映射，兼容常见中文列名如证券代码、证券名称、买卖方向、成交价格、成交数量、成交金额、手续费、印花税、过户费、发生金额、成交时间、交割日期。
- 确认导入时统一调用一个同步服务，生成/更新 `Stock`、`TradeRecord`、`PositionTrade`、`Position`、账户可用资金；编辑或删除已同步交易后必须重新重放该账户该标的流水，避免成本和现金漂移。

### 每日持仓复盘

- 新增 `PortfolioDailyReview` 和 `PortfolioDailyReviewPosition` 表，按 `review_date + account_id/all` 唯一保存复盘。
- 新增 `src/core/portfolio_review.py`，从交易记录重建当日持仓，使用 `marketdata` 获取日 K/收盘价/昨收/成交额等行情，计算当日盈亏、累计盈亏、买卖影响、仓位变化、集中度、贡献/拖累、风险提示。
- AI 摘要复用 `main` 的 failover AI client，prompt 输出固定为：今日总结、主要贡献、主要拖累、交易复盘、明日关注、风险事项。
- API 增加 `POST /portfolio/reviews/generate` 支持单日或日期区间回补，`GET /portfolio/reviews` 列表，`GET /portfolio/reviews/{date}` 详情；`/portfolio/ai-review` 保持实时体检，但可返回最近一条已落库复盘引用。

### MCP 接口

- 在合并后的 MCP 工具注册中新增：
  - `trade_imports.preview`：传本地文件路径或 CSV 文本，返回解析预览与 warnings。
  - `trade_imports.confirm`：确认批次并同步持仓/资金。
  - `trade_records.list` / `trade_records.create.batch`：查询或结构化批量写入交易记录。
  - `portfolio_reviews.generate`：生成单日或区间复盘。
  - `portfolio_reviews.list` / `portfolio_reviews.get`：查询复盘历史和详情。
- 写接口标记为 `access: write`、`risk_level: medium`，必须走 `main` 的 PAT 权限和 MCP 审计日志；导入确认和批量写入返回 created/skipped/updated/errors 明细。

### 前端

- 在 `dev` 的交易记录页基础上增加 CSV/XLSX 上传、字段预览、冲突/重复提示、确认入库结果。
- 新增或扩展持仓复盘入口：日期选择、区间回补、复盘列表、单日详情；页面展示组合指标、个股贡献、当日交易、AI 摘要。
- 保持 `main` 的首页/设置/Chat 流式体验；只把复盘结果以入口卡片或历史链接接入，不重做大布局。

## Public Interfaces

### REST

- `POST /trade-imports/preview` multipart file upload，参数 `account_id`、`profile?`，返回 `batch_id`、`rows`、`warnings`、`duplicates`。
- `POST /trade-imports/{batch_id}/confirm`，参数 `sync_positions=true`，返回导入和同步统计。
- `GET /trade-records` 增加交割字段过滤：`date_from`、`date_to`、`settlement_from`、`settlement_to`、`source`、`account_id`。
- `POST /portfolio/reviews/generate`，参数 `date` 或 `date_from/date_to`、`account_id?`、`force=false`。
- `GET /portfolio/reviews` 和 `GET /portfolio/reviews/{review_date}`。

### Types

- 前端 API 包新增 `trade-imports.ts`、`portfolio-reviews.ts`。
- 后端 Pydantic schema 与数据库字段保持同名蛇形命名，金额统一保存原币种，同时在复盘结果中保存 CNY 折算值。

## Test Plan

后端单测：

- CSV/XLSX 解析：中文列名映射、缺字段 warnings、重复交易跳过、手续费拆分、买卖方向归一化。
- 导入确认：创建 `TradeRecord`、同步 `PositionTrade`、更新持仓成本/数量、卖到零清仓、账户现金变化。
- 重放一致性：编辑/删除历史交易后，持仓成本、数量、现金可重复计算且幂等。
- 每日复盘：无交易日、仅持仓、当日买入、当日卖出、清仓、多账户、多市场汇率、行情缺失降级。
- MCP：新增 tools/list schema、preview/confirm/list/generate 权限、审计日志、错误码。

回归：

```bash
pytest tests/test_mcp_tools.py tests/test_chat_actions.py tests/test_backtest_service.py tests/test_position_add.py tests/test_position_close.py tests/test_kline_collector_cache.py
pytest
cd frontend && pnpm install --frozen-lockfile && pnpm build
```

启动验证：

```bash
python server.py
```

验证迁移可跑、路由注册成功、MCP `/mcp` 和 API `/api/*` 行为正常。

## Assumptions

- `main-dev` 已经完成前一份合并计划，具备 `TradeRecord`、`PositionTrade`、`BacktestRun`、`marketdata`、MCP/PAT 基座。
- 不支持券商专属复杂模板配置第一版，只做通用中文字段映射和可扩展 parser profile。
- PDF/OCR 不纳入第一版；图片识别只保留 `dev` 现有能力。
- 新迁移版本号使用合并后 `MIGRATIONS` 的最大版本号继续递增，不复用冲突过的版本号。
