# main-dev 合并 dev 到 main 的本地落地方案

> **状态：✅ 已完成（2026-08-31）。** 26 个冲突全解，实施记录见 `main-dev-session-memory.md`。

## Summary

- 从最新 `origin/main` 新建本地分支 `main-dev`，再执行 `git merge --no-ff origin/dev`。
- 合并策略：保留 `main` 的新基础设施和数据层架构，把 `dev` 的业务功能迁移进去。
- 当前模拟合并显示会有多处冲突，重点在后端 API、AI/collector/data layer、MCP、前端 Chat/Dashboard/DataSources/Settings。

## Key Changes

本地命令流程：

```bash
git fetch origin --prune
git status --short --branch
git switch main
git pull --ff-only origin main
git switch -c main-dev
git merge --no-ff origin/dev
```

冲突处理总原则：

- `main` 优先：保留 `marketdata` 独立包、SSE、MCP/PAT、Failover、Planning、OTel、交易日历等主线基础设施。
- `dev` 功能补入：交易记录、持仓快照回测、反事实回测、ETF 盯盘、Hermes/老马报告、概念标签、产业链归类、交易动作卡片、雪球采集、监管红线等都要保留。
- 对 `src/core/data_collector.py`、`src/collectors/*`、行情相关 API：不要回退到旧 collector 主导结构；把 `dev` 新功能适配到 `main` 的 marketdata/provider 架构。
- 对 MCP 冲突：以 `main` 的 MCP/PAT/鉴权/传输能力为基底，合入 `dev` 新增的盯盘、交易、回测、股票上下文工具。
- 对前端冲突：以 `main` 的新版布局、数据源页、设置页、Chat 流式能力为基底，合入 `dev` 新页面和业务控件。
- 对 DB models/migrations：合并为幂等迁移，确保交易记录、账户其他资产、持仓字段、报告/技能相关表结构都存在，避免重复建表或重复加列。

完成冲突后：

```bash
git add .
git commit
```

合并提交信息建议：

```text
merge: bring dev features onto main-dev
```

## Test Plan

先跑冲突高风险后端测试：

```bash
pytest tests/test_mcp_tools.py tests/test_chat_actions.py tests/test_backtest_service.py tests/test_position_add.py tests/test_position_close.py tests/test_kline_collector_cache.py
```

再跑完整后端测试：

```bash
pytest
```

前端验证：

```bash
cd frontend
pnpm install --frozen-lockfile
pnpm build
```

基础启动验证：

```bash
python server.py
```

确认服务能启动，核心路由注册无异常。

## Assumptions

- 不推送远端，只在本地生成 `main-dev` 分支和合并提交。
- `main-dev` 当前不存在，可以直接创建。
- 合并目标是“以 main 为基座吸收 dev 功能”，不是让 `dev` 覆盖 `main`。
- 如果测试暴露架构冲突，优先修复适配层，而不是删除 `main` 的近期基础设施能力。
