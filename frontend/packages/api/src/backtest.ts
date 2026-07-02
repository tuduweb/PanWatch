/** 回测系统 API 客户端 */

import { fetchAPI } from './client'

// ── Types ──────────────────────────────────────────────────────────

export interface BacktestResult {
  ok: boolean
  run_id?: number
  error?: string
  stock_symbol?: string
  stock_market?: string
  stock_name?: string
  security_type?: string
  signal_date?: string
  entry_price?: number | null
  exit_price?: number | null
  quantity?: number
  bt_pnl?: number
  bt_pnl_pct?: number
  bt_fees?: number
  bt_exit_reason?: string
  holding_days?: number
  holding_bars?: number
  cf_mode?: string
  cf_pnl?: number
  cf_return_pct?: number
  cf_current_price?: number | null
  delta_pnl?: number
  decision?: string
}

export interface BacktestRunItem {
  id: number
  source_type: string
  source_id: number | null
  stock_symbol: string
  stock_market: string
  stock_name: string
  security_type: string
  signal_date: string
  entry_price: number | null
  bt_pnl: number | null
  bt_pnl_pct: number | null
  bt_exit_reason: string
  cf_mode: string
  cf_pnl: number | null
  delta_pnl: number | null
  decision: string
  created_at: string
}

export interface BacktestRunDetail extends BacktestRunItem {
  stop_loss: number | null
  target_price: number | null
  holding_days: number
  bt_entry_date: string
  bt_entry_price: number | null
  bt_exit_date: string
  bt_exit_price: number | null
  bt_quantity: number | null
  bt_fees: number | null
  bt_holding_bars: number | null
  cf_holding_days: number | null
  cf_current_price: number | null
  cf_return_pct: number | null
  status: string
  params: Record<string, unknown>
}

export interface BatchBacktestResult {
  total: number
  correct: number
  wrong: number
  neutral: number
  avg_delta_pnl: number
  results: BacktestResult[]
  errors: Array<{ source_type: string; source_id: number; error: string }>
}

// ── API Functions ──────────────────────────────────────────────────

export const backtestApi = {
  /** 对模拟盘交易做反事实回测 */
  backtestTrade: (tradeId: number, cfMode: string = 'hold_cash') =>
    fetchAPI<BacktestResult>(`/backtest/trade/${tradeId}`, {
      method: 'POST',
      body: JSON.stringify({ cf_mode: cfMode }),
    }),

  /** 对真实持仓流水做反事实回测 */
  backtestPositionTrade: (positionTradeId: number, cfMode: string = 'hold_cash') =>
    fetchAPI<BacktestResult>(`/backtest/position-trade/${positionTradeId}`, {
      method: 'POST',
      body: JSON.stringify({ cf_mode: cfMode }),
    }),

  /** 对策略信号做回测 */
  backtestSignal: (signalRunId: number, opts?: {
    stop_loss?: number
    target_price?: number
    holding_days?: number
    cf_mode?: string
  }) =>
    fetchAPI<BacktestResult>(`/backtest/signal/${signalRunId}`, {
      method: 'POST',
      body: JSON.stringify(opts || {}),
    }),

  /** 手动回测 */
  backtestManual: (params: {
    symbol: string
    market?: string
    signal_date: string
    entry_price?: number | null
    stop_loss?: number | null
    target_price?: number | null
    holding_days?: number
    security_type?: string
    cf_mode?: string
  }) =>
    fetchAPI<BacktestResult>('/backtest/manual', {
      method: 'POST',
      body: JSON.stringify(params),
    }),

  /** 查询回测历史 */
  listRuns: (params?: {
    symbol?: string
    market?: string
    source_type?: string
    limit?: number
  }) => {
    const qs = new URLSearchParams()
    if (params?.symbol) qs.set('symbol', params.symbol)
    if (params?.market) qs.set('market', params.market)
    if (params?.source_type) qs.set('source_type', params.source_type)
    if (params?.limit) qs.set('limit', String(params.limit))
    const query = qs.toString()
    return fetchAPI<{ count: number; items: BacktestRunItem[] }>(
      `/backtest/runs${query ? `?${query}` : ''}`,
    )
  },

  /** 获取单次回测详情 */
  getRun: (runId: number) =>
    fetchAPI<BacktestRunDetail>(`/backtest/runs/${runId}`),

  /** 批量回测 */
  batchBacktest: (params: {
    market?: string | null
    strategy_code?: string | null
    date_from?: string | null
    date_to?: string | null
    source_type?: string | null
    cf_mode?: string
  }) =>
    fetchAPI<BatchBacktestResult>('/backtest/batch', {
      method: 'POST',
      body: JSON.stringify(params),
    }),
}
