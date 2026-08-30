# main-dev 会话记忆(供下个 session 继续)

日期:2026-08-30 · 分支:本地 `main-dev`(未推送) · 基线:main + origin/dev 合并完成

## 已完成
- **阶段一合并**:26 个冲突全解。数据层保 marketdata 架构,K线/新闻/事件走包内 vendor,dev 的分钟K/分时/雪球 Playwright 探测移植并入;MCP 双网关:`/mcp`(PAT+审计) + `/api/mcp`(JWT/Basic+49工具);PAT 迁移重编号 119→128,dev 119-127 保留,幂等验证过。
- **关键重构**:数据源种子/对账从 server.py 抽到 `src/web/datasource_seed.py`(server 导入会劫持 app lifespan 并污染全局 shutting-down 标志,曾导致 test_trading_calendar 假失败);lifespan 启动时 reset_shutdown_state;test_mcp_tools/test_stock_featured 不再用 `with TestClient`。
- **阶段二全落地并已提交**(71726da 导入、be063a3 复盘、后续 MCP+前端 commit):`src/core/trade_importer.py`(CSV/XLSX 通用中文列名、import_id 去重、savepoint、_replay_position 回放重建持仓)、`src/core/portfolio_review.py`(截面重建+固定六段 AI 摘要 fail-soft)、迁移 129/130、REST `/api/trade-imports/*` `/api/portfolio/reviews*`、MCP 7 个扩展工具(写工具需 PAT mcp:write scope)、前端导入弹窗+复盘页。

## 未完成(下个 session 接手)
1. **全量 pytest 有 1 个偶发失败**(786 passed/1 failed,单跑相关文件全过,疑又一个测试顺序污染,上次未能定位是哪个用例;需 `pytest -q` 复现并二分)。
2. 本机 `~/.local/share/fonts` 装了 NotoSansCJKsc(PDF 测试依赖,新环境需重装);pnpm 需 `npm i -g pnpm`。
3. main-dev 仅在本地,测试稳定后可推送;docs/ 两份计划文档可标记完成。

验收基线:pytest 全绿目标 787+、`cd frontend && pnpm build` ✓、`python server.py` 启动 health 200 ✓。
