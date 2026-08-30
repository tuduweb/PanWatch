# main-dev 会话记忆(供下个 session 继续)

日期:2026-08-30(08-31 收尾) · 分支:`main-dev`(已推送 origin) · 基线:main + origin/dev 合并完成

## 已完成
- **阶段一合并**:26 个冲突全解。数据层保 marketdata 架构,K线/新闻/事件走包内 vendor,dev 的分钟K/分时/雪球 Playwright 探测移植并入;MCP 双网关:`/mcp`(PAT+审计) + `/api/mcp`(JWT/Basic+49工具);PAT 迁移重编号 119→128,dev 119-127 保留,幂等验证过。
- **关键重构**:数据源种子/对账从 server.py 抽到 `src/web/datasource_seed.py`(server 导入会劫持 app lifespan 并污染全局 shutting-down 标志,曾导致 test_trading_calendar 假失败);lifespan 启动时 reset_shutdown_state;test_mcp_tools/test_stock_featured 不再用 `with TestClient`。
- **阶段二全落地并已提交**(71726da 导入、be063a3 复盘、后续 MCP+前端 commit):`src/core/trade_importer.py`(CSV/XLSX 通用中文列名、import_id 去重、savepoint、_replay_position 回放重建持仓)、`src/core/portfolio_review.py`(截面重建+固定六段 AI 摘要 fail-soft)、迁移 129/130、REST `/api/trade-imports/*` `/api/portfolio/reviews*`、MCP 7 个扩展工具(写工具需 PAT mcp:write scope)、前端导入弹窗+复盘页。

## 收尾记录(2026-08-31,原未完成事项全部处理)
1. **偶发失败未复现**:全量 pytest 连续 3 轮均为 787 passed / 3 skipped(74.9s / 66.3s / 62.2s)。环境未装 pytest-randomly、测试顺序固定,上次单次失败疑时序/资源类,继续观察;若复现再二分。
2. **环境已就绪**:pnpm 已安装,NotoSansCJKsc 字体已在 `~/.local/share/fonts`。`pnpm build` ✓(6.95s,仅 chunk>500kB 常规警告)。
3. **`python server.py` 启动 health 200 复验通过**:注意监听 `:8002`(非 8000),验证后已关闭进程。
4. 两份计划文档(`main-dev-merge-plan.md`、`main-dev-portfolio-review-plan.md`)已标记完成。**`main-dev` 已推送 origin 并设 upstream**(2026-08-31):用户在 GitHub 注册本机 SSH 公钥后,origin 切换为 SSH URL(`git@github.com:tuduweb/PanWatch.git`)完成推送。备注:WSL 内 HTTPS 直连 GitHub 会被 reset,HTTP(S) 走本机代理 `192.168.50.1:7890`;SSH 22 端口直连可用。

验收基线:pytest 787 passed ✓、`pnpm build` ✓、server health 200 ✓ — 全部达成。
