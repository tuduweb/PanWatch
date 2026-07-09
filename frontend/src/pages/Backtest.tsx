import { useEffect, useState, useCallback } from 'react'
import { useSearchParams } from 'react-router-dom'
import { FlaskConical, Play, TrendingUp, TrendingDown, Minus, RefreshCw, Plus, X, ChevronDown, ChevronRight } from 'lucide-react'
import {
  backtestApi,
  type BacktestResult,
  type BacktestRunItem,
  type SnapshotBacktestResult,
  type SnapshotResult,
  paperTradingApi,
  type PaperTradingTradeItem,
} from '@panwatch/api'
import { Button } from '@panwatch/base-ui/components/ui/button'
import { useToast } from '@panwatch/base-ui/components/ui/toast'

const CF_MODE_LABELS: Record<string, string> = {
  hold_cash: '持有现金',
  hold_stock: '持有到当前',
}

const DECISION_CONFIG: Record<string, { label: string; color: string; icon: typeof TrendingUp }> = {
  correct: { label: '正确决策', color: 'text-emerald-500', icon: TrendingUp },
  wrong: { label: '错误决策', color: 'text-rose-500', icon: TrendingDown },
  neutral: { label: '中性', color: 'text-muted-foreground', icon: Minus },
}

const EXIT_REASON_MAP: Record<string, string> = {
  stop_loss: '止损',
  target: '止盈',
  target_price: '止盈',
  expire: '到期',
  eod: '数据结束',
  manual: '手动平仓',
  signal_reversal: '信号反转',
  current: '当前价',
  unknown: '未知',
}

function formatCurrency(v: number | null | undefined) {
  if (v == null) return '--'
  return v.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
}

function PnlText({ value }: { value: number | null | undefined }) {
  if (value == null) return <span className="text-muted-foreground">--</span>
  const color = value > 0 ? 'text-rose-500' : value < 0 ? 'text-emerald-500' : 'text-muted-foreground'
  const prefix = value > 0 ? '+' : ''
  return <span className={color}>{prefix}{formatCurrency(value)}</span>
}

function PnlPctText({ value }: { value: number | null | undefined }) {
  if (value == null) return <span className="text-muted-foreground">--</span>
  const color = value > 0 ? 'text-rose-500' : value < 0 ? 'text-emerald-500' : 'text-muted-foreground'
  const prefix = value > 0 ? '+' : ''
  return <span className={color}>{prefix}{value.toFixed(2)}%</span>
}

function DecisionBadge({ decision }: { decision: string }) {
  const cfg = DECISION_CONFIG[decision] || DECISION_CONFIG.neutral
  const Icon = cfg.icon
  return (
    <span className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-xs font-medium ${cfg.color} bg-current/10`}>
      <Icon className="w-3 h-3" />
      {cfg.label}
    </span>
  )
}

// ── 回测结果卡片 ─────────────────────────────────────────────────

function BacktestResultCard({ result }: { result: BacktestResult }) {
  if (!result.ok) return null

  return (
    <div className="card p-4 space-y-3">
      {/* 标题行 */}
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-2">
          <span className="text-sm font-medium">{result.stock_name || result.stock_symbol}</span>
          <span className="text-xs text-muted-foreground">{result.stock_market}</span>
          {result.security_type === 'etf' && (
            <span className="px-1.5 py-0.5 text-[10px] rounded bg-blue-500/10 text-blue-500 font-medium">ETF</span>
          )}
        </div>
        <DecisionBadge decision={result.decision || 'neutral'} />
      </div>

      {/* 对比区域 */}
      <div className="grid grid-cols-2 gap-3">
        {/* 做了这笔交易 */}
        <div className="rounded-lg border border-border/60 p-3 space-y-1.5">
          <div className="text-xs text-muted-foreground font-medium">📈 做了这笔交易</div>
          <div className="text-xs space-y-0.5">
            <div>入场: <span className="font-mono">{formatCurrency(result.entry_price)}</span></div>
            <div>出场: <span className="font-mono">{formatCurrency(result.exit_price)}</span></div>
            <div>数量: <span className="font-mono">{result.quantity}</span></div>
            <div>原因: {EXIT_REASON_MAP[result.bt_exit_reason || ''] || result.bt_exit_reason}</div>
            <div>天数: {result.holding_days ?? result.holding_bars ?? '--'}</div>
          </div>
          <div className="pt-1 border-t border-border/40">
            <div className="text-xs text-muted-foreground">盈亏</div>
            <PnlText value={result.bt_pnl} />
            <span className="text-xs ml-1"><PnlPctText value={result.bt_pnl_pct} /></span>
          </div>
          {result.bt_fees != null && result.bt_fees > 0 && (
            <div className="text-[10px] text-muted-foreground">费用: {formatCurrency(result.bt_fees)}</div>
          )}
        </div>

        {/* 没做这笔交易 */}
        <div className="rounded-lg border border-border/60 p-3 space-y-1.5">
          <div className="text-xs text-muted-foreground font-medium">
            🔍 没做（{CF_MODE_LABELS[result.cf_mode || 'hold_cash']}）
          </div>
          {result.cf_mode === 'hold_cash' ? (
            <div className="text-xs space-y-0.5">
              <div>资金不动</div>
              <div>收益: 0.00</div>
            </div>
          ) : (
            <div className="text-xs space-y-0.5">
              <div>入场: <span className="font-mono">{formatCurrency(result.entry_price)}</span></div>
              <div>当前: <span className="font-mono">{formatCurrency(result.cf_current_price)}</span></div>
              <div>持有: {result.holding_days ?? '--'} 天</div>
            </div>
          )}
          <div className="pt-1 border-t border-border/40">
            <div className="text-xs text-muted-foreground">收益</div>
            <PnlText value={result.cf_pnl} />
            {result.cf_mode === 'hold_stock' && (
              <span className="text-xs ml-1"><PnlPctText value={result.cf_return_pct} /></span>
            )}
          </div>
        </div>
      </div>

      {/* 差异 */}
      <div className="flex items-center justify-between text-xs text-muted-foreground pt-1 border-t border-border/40">
        <span>差异（做了 − 没做）</span>
        <PnlText value={result.delta_pnl} />
      </div>
    </div>
  )
}

// ── Tab: 交易回测 ────────────────────────────────────────────────

function TradeBacktestTab() {
  const { toast } = useToast()
  const [trades, setTrades] = useState<PaperTradingTradeItem[]>([])
  const [loading, setLoading] = useState(true)
  const [backtesting, setBacktesting] = useState<number | null>(null)
  const [cfMode, setCfMode] = useState<string>('hold_cash')
  const [result, setResult] = useState<BacktestResult | null>(null)

  useEffect(() => {
    paperTradingApi.listTrades(30).then(data => {
      setTrades(data.items || [])
      setLoading(false)
    }).catch(() => setLoading(false))
  }, [])

  const handleBacktest = async (tradeId: number) => {
    setBacktesting(tradeId)
    setResult(null)
    try {
      const r = await backtestApi.backtestTrade(tradeId, cfMode)
      setResult(r)
      toast('回测完成', 'success')
    } catch (e: any) {
      toast('回测失败: ' + e.message, 'error')
    } finally {
      setBacktesting(null)
    }
  }

  if (loading) return <div className="text-center py-8 text-muted-foreground text-sm">加载中…</div>

  return (
    <div className="space-y-4">
      {/* 口径选择 */}
      <div className="flex items-center gap-2">
        <span className="text-xs text-muted-foreground">反事实口径：</span>
        <select
          className="text-xs rounded border border-border bg-background px-2 py-1"
          value={cfMode}
          onChange={e => setCfMode(e.target.value)}
        >
          <option value="hold_cash">持有现金</option>
          <option value="hold_stock">持有到当前</option>
        </select>
      </div>

      {/* 交易列表 */}
      {trades.length === 0 ? (
        <div className="text-center py-8 text-muted-foreground text-sm">暂无已平仓交易</div>
      ) : (
        <div className="space-y-1.5">
          {trades.map(t => (
            <div key={t.id} className="flex items-center justify-between px-3 py-2 rounded-lg bg-card border border-border/40">
              <div className="flex items-center gap-2 text-sm">
                <span className="font-medium">{t.stock_name || t.stock_symbol}</span>
                <span className="text-xs text-muted-foreground">{t.stock_market}</span>
                <span className="text-xs text-muted-foreground">@ {t.entry_price?.toFixed(2)} → {t.exit_price?.toFixed(2)}</span>
                <PnlPctText value={t.pnl_pct} />
              </div>
              <Button
                size="sm"
                variant="outline"
                className="text-xs h-7"
                disabled={backtesting === t.id}
                onClick={() => handleBacktest(t.id)}
              >
                {backtesting === t.id ? '回测中…' : '回测'}
              </Button>
            </div>
          ))}
        </div>
      )}

      {/* 结果 */}
      {result && <BacktestResultCard result={result} />}
    </div>
  )
}

// ── Tab: 手动回测 ────────────────────────────────────────────────

function ManualBacktestTab() {
  const { toast } = useToast()
  const [symbol, setSymbol] = useState('')
  const [market, setMarket] = useState('CN')
  const [signalDate, setSignalDate] = useState('')
  const [entryPrice, setEntryPrice] = useState('')
  const [stopLoss, setStopLoss] = useState('')
  const [targetPrice, setTargetPrice] = useState('')
  const [holdingDays, setHoldingDays] = useState('10')
  const [cfMode, setCfMode] = useState('hold_cash')
  const [securityType, setSecurityType] = useState('stock')
  const [loading, setLoading] = useState(false)
  const [result, setResult] = useState<BacktestResult | null>(null)

  const handleSubmit = async () => {
    if (!symbol || !signalDate) {
      toast('请填写股票代码和信号日期', 'error')
      return
    }
    setLoading(true)
    setResult(null)
    try {
      const r = await backtestApi.backtestManual({
        symbol,
        market,
        signal_date: signalDate,
        entry_price: entryPrice ? parseFloat(entryPrice) : null,
        stop_loss: stopLoss ? parseFloat(stopLoss) : null,
        target_price: targetPrice ? parseFloat(targetPrice) : null,
        holding_days: parseInt(holdingDays) || 10,
        security_type: securityType,
        cf_mode: cfMode,
      })
      setResult(r)
      toast('回测完成', 'success')
    } catch (e: any) {
      toast('回测失败: ' + e.message, 'error')
    } finally {
      setLoading(false)
    }
  }

  return (
    <div className="space-y-4">
      <div className="card p-4 space-y-3">
        <div className="grid grid-cols-2 gap-3">
          <div>
            <label className="text-xs text-muted-foreground">股票代码 *</label>
            <input className="w-full text-sm rounded border border-border bg-background px-2 py-1.5 mt-0.5" value={symbol} onChange={e => setSymbol(e.target.value)} placeholder="如 600519" />
          </div>
          <div>
            <label className="text-xs text-muted-foreground">市场</label>
            <select className="w-full text-sm rounded border border-border bg-background px-2 py-1.5 mt-0.5" value={market} onChange={e => setMarket(e.target.value)}>
              <option value="CN">A 股</option>
              <option value="HK">港股</option>
              <option value="US">美股</option>
            </select>
          </div>
          <div>
            <label className="text-xs text-muted-foreground">信号日期 *</label>
            <input type="date" className="w-full text-sm rounded border border-border bg-background px-2 py-1.5 mt-0.5" value={signalDate} onChange={e => setSignalDate(e.target.value)} />
          </div>
          <div>
            <label className="text-xs text-muted-foreground">入场价（空=次日开盘）</label>
            <input type="number" step="0.01" className="w-full text-sm rounded border border-border bg-background px-2 py-1.5 mt-0.5" value={entryPrice} onChange={e => setEntryPrice(e.target.value)} />
          </div>
          <div>
            <label className="text-xs text-muted-foreground">止损价</label>
            <input type="number" step="0.01" className="w-full text-sm rounded border border-border bg-background px-2 py-1.5 mt-0.5" value={stopLoss} onChange={e => setStopLoss(e.target.value)} />
          </div>
          <div>
            <label className="text-xs text-muted-foreground">止盈价</label>
            <input type="number" step="0.01" className="w-full text-sm rounded border border-border bg-background px-2 py-1.5 mt-0.5" value={targetPrice} onChange={e => setTargetPrice(e.target.value)} />
          </div>
          <div>
            <label className="text-xs text-muted-foreground">最大持有天数</label>
            <input type="number" className="w-full text-sm rounded border border-border bg-background px-2 py-1.5 mt-0.5" value={holdingDays} onChange={e => setHoldingDays(e.target.value)} />
          </div>
          <div>
            <label className="text-xs text-muted-foreground">证券类型</label>
            <select className="w-full text-sm rounded border border-border bg-background px-2 py-1.5 mt-0.5" value={securityType} onChange={e => setSecurityType(e.target.value)}>
              <option value="stock">股票</option>
              <option value="etf">ETF</option>
            </select>
          </div>
          <div>
            <label className="text-xs text-muted-foreground">反事实口径</label>
            <select className="w-full text-sm rounded border border-border bg-background px-2 py-1.5 mt-0.5" value={cfMode} onChange={e => setCfMode(e.target.value)}>
              <option value="hold_cash">持有现金</option>
              <option value="hold_stock">持有到当前</option>
            </select>
          </div>
        </div>
        <Button className="w-full" disabled={loading} onClick={handleSubmit}>
          {loading ? '回测中…' : <><Play className="w-3.5 h-3.5 mr-1" /> 执行回测</>}
        </Button>
      </div>
      {result && <BacktestResultCard result={result} />}
    </div>
  )
}

// ── Tab: 回测历史 ────────────────────────────────────────────────

function HistoryTab() {
  const [runs, setRuns] = useState<BacktestRunItem[]>([])
  const [loading, setLoading] = useState(true)

  const loadRuns = useCallback(() => {
    setLoading(true)
    backtestApi.listRuns({ limit: 50 }).then(data => {
      setRuns(data.items || [])
    }).catch(() => {}).finally(() => setLoading(false))
  }, [])

  useEffect(() => { loadRuns() }, [loadRuns])

  if (loading) return <div className="text-center py-8 text-muted-foreground text-sm">加载中…</div>

  if (runs.length === 0) {
    return <div className="text-center py-8 text-muted-foreground text-sm">暂无回测记录</div>
  }

  return (
    <div className="space-y-1.5">
      <div className="flex justify-end">
        <Button size="sm" variant="ghost" className="text-xs h-7" onClick={loadRuns}>
          <RefreshCw className="w-3 h-3 mr-1" /> 刷新
        </Button>
      </div>
      {runs.map(r => (
        <div key={r.id} className="flex items-center justify-between px-3 py-2 rounded-lg bg-card border border-border/40">
          <div className="flex items-center gap-2 text-sm">
            <span className="font-medium">{r.stock_name || r.stock_symbol}</span>
            <span className="text-xs text-muted-foreground">{r.stock_market}</span>
            <span className="text-xs text-muted-foreground">{r.signal_date}</span>
            <PnlText value={r.bt_pnl} />
            <span className="text-xs text-muted-foreground">({CF_MODE_LABELS[r.cf_mode] || r.cf_mode})</span>
          </div>
          <DecisionBadge decision={r.decision} />
        </div>
      ))}
    </div>
  )
}

// ── Tab: 持仓快照回测 ──────────────────────────────────────────────

function SnapshotBacktestTab() {
  const { toast } = useToast()
  const [dates, setDates] = useState<string[]>([])
  const [newDate, setNewDate] = useState('')
  const [source, setSource] = useState<string>('both')
  const [loading, setLoading] = useState(false)
  const [result, setResult] = useState<SnapshotBacktestResult | null>(null)
  const [expandedDate, setExpandedDate] = useState<string | null>(null)

  const addDate = () => {
    if (!newDate) return
    if (dates.includes(newDate)) {
      toast('该日期已添加', 'error')
      return
    }
    setDates(prev => [...prev, newDate].sort())
    setNewDate('')
  }

  const removeDate = (d: string) => {
    setDates(prev => prev.filter(x => x !== d))
  }

  const handleRun = async () => {
    if (dates.length === 0) {
      toast('请至少添加一个日期', 'error')
      return
    }
    setLoading(true)
    setResult(null)
    try {
      const r = await backtestApi.backtestSnapshot({
        dates,
        account_id: null,
        source,
      })
      setResult(r)
      toast('快照回测完成', 'success')
    } catch (e: any) {
      toast('快照回测失败: ' + e.message, 'error')
    } finally {
      setLoading(false)
    }
  }

  return (
    <div className="space-y-4">
      {/* 参数配置 */}
      <div className="card p-4 space-y-3">
        {/* 日期列表 */}
        <div>
          <label className="text-xs text-muted-foreground font-medium">选择对比日期（N 个）</label>
          <div className="flex items-center gap-2 mt-1">
            <input
              type="date"
              className="text-sm rounded border border-border bg-background px-2 py-1.5 flex-1"
              value={newDate}
              onChange={e => setNewDate(e.target.value)}
              onKeyDown={e => { if (e.key === 'Enter') addDate() }}
            />
            <Button size="sm" variant="outline" className="h-8 text-xs" onClick={addDate}>
              <Plus className="w-3 h-3 mr-1" /> 添加
            </Button>
          </div>
          {dates.length > 0 && (
            <div className="flex flex-wrap gap-1.5 mt-2">
              {dates.map(d => (
                <span key={d} className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-xs bg-primary/10 text-primary">
                  {d}
                  <button onClick={() => removeDate(d)} className="hover:text-destructive">
                    <X className="w-3 h-3" />
                  </button>
                </span>
              ))}
            </div>
          )}
        </div>

        {/* 数据源 */}
        <div className="flex items-center gap-4">
          <div className="flex items-center gap-2">
            <label className="text-xs text-muted-foreground">数据源：</label>
            <select
              className="text-xs rounded border border-border bg-background px-2 py-1"
              value={source}
              onChange={e => setSource(e.target.value)}
            >
              <option value="both">两者合并</option>
              <option value="position">实盘持仓</option>
              <option value="trade_record">交易记录</option>
            </select>
          </div>
        </div>

        <Button className="w-full" disabled={loading || dates.length === 0} onClick={handleRun}>
          {loading ? '回测中…' : <><Play className="w-3.5 h-3.5 mr-1" /> 执行快照回测</>}
        </Button>
      </div>

      {/* 结果 */}
      {result && result.snapshots && result.snapshots.length > 0 && (
        <div className="space-y-3">
          {/* 对比摘要 */}
          {result.comparison && 'best_date' in result.comparison && (
            <div className="card p-4">
              <div className="text-sm font-medium mb-2">📊 多线对比</div>
              <div className="grid grid-cols-3 gap-3">
                <div className="text-center">
                  <div className="text-xs text-muted-foreground">最佳日期</div>
                  <div className="text-sm font-semibold text-emerald-500">{(result.comparison as any).best_date}</div>
                  <PnlPctText value={(result.comparison as any).best_pnl_pct} />
                </div>
                <div className="text-center">
                  <div className="text-xs text-muted-foreground">最差日期</div>
                  <div className="text-sm font-semibold text-rose-500">{(result.comparison as any).worst_date}</div>
                  <PnlPctText value={(result.comparison as any).worst_pnl_pct} />
                </div>
                <div className="text-center">
                  <div className="text-xs text-muted-foreground">差异</div>
                  <PnlPctText value={(result.comparison as any).delta_pnl_pct} />
                  <div className="text-xs text-muted-foreground">
                    {formatCurrency((result.comparison as any).delta_pnl)}
                  </div>
                </div>
              </div>
            </div>
          )}

          {/* 每个日期的结果 */}
          {result.snapshots.map((snap: SnapshotResult) => (
            <div key={snap.snapshot_date} className="card p-4 space-y-2">
              {/* 日期头部 */}
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-2">
                  <span className="text-sm font-medium">{snap.snapshot_date}</span>
                  <span className="text-xs text-muted-foreground">{snap.position_count} 只</span>
                  {snap.warning && <span className="text-xs text-yellow-600">⚠ {snap.warning}</span>}
                  {snap.error && <span className="text-xs text-red-600">✗ {snap.error}</span>}
                </div>
                <div className="flex items-center gap-3 text-sm">
                  <span className="text-muted-foreground">成本: <span className="font-mono">{formatCurrency(snap.total_cost)}</span></span>
                  {snap.total_market_value != null && (
                    <span className="text-muted-foreground">市值: <span className="font-mono">{formatCurrency(snap.total_market_value)}</span></span>
                  )}
                  <PnlText value={snap.total_pnl} />
                  {snap.total_pnl_pct != null && <PnlPctText value={snap.total_pnl_pct} />}
                </div>
              </div>

              {/* 持仓明细（可展开） */}
              {snap.positions.length > 0 && (
                <div>
                  <button
                    className="flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground"
                    onClick={() => setExpandedDate(expandedDate === snap.snapshot_date ? null : snap.snapshot_date)}
                  >
                    {expandedDate === snap.snapshot_date ? <ChevronDown className="w-3 h-3" /> : <ChevronRight className="w-3 h-3" />}
                    持仓明细
                  </button>
                  {expandedDate === snap.snapshot_date && (
                    <table className="w-full text-xs mt-1">
                      <thead>
                        <tr className="border-b text-muted-foreground">
                          <th className="px-2 py-1 text-left">股票</th>
                          <th className="px-2 py-1 text-right">数量</th>
                          <th className="px-2 py-1 text-right">成本</th>
                          <th className="px-2 py-1 text-right">现价</th>
                          <th className="px-2 py-1 text-right">市值</th>
                          <th className="px-2 py-1 text-right">盈亏</th>
                          <th className="px-2 py-1 text-right">收益率</th>
                        </tr>
                      </thead>
                      <tbody>
                        {snap.positions.map((p, i) => (
                          <tr key={i} className="border-b border-border/30">
                            <td className="px-2 py-1">
                              <span className="font-medium">{p.stock_name || p.symbol}</span>
                              <span className="text-muted-foreground ml-1">{p.symbol}.{p.market}</span>
                            </td>
                            <td className="px-2 py-1 text-right font-mono">{p.quantity}</td>
                            <td className="px-2 py-1 text-right font-mono">{p.cost_price.toFixed(2)}</td>
                            <td className="px-2 py-1 text-right font-mono">{p.current_price?.toFixed(2) ?? '--'}</td>
                            <td className="px-2 py-1 text-right font-mono">{p.market_value != null ? formatCurrency(p.market_value) : '--'}</td>
                            <td className="px-2 py-1 text-right"><PnlText value={p.pnl} /></td>
                            <td className="px-2 py-1 text-right"><PnlPctText value={p.pnl_pct} /></td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  )}
                </div>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

// ── 主页面 ──────────────────────────────────────────────────────

const TABS = [
  { key: 'trade', label: '交易回测' },
  { key: 'snapshot', label: '持仓快照回测' },
  { key: 'manual', label: '手动回测' },
  { key: 'history', label: '回测历史' },
] as const

type TabKey = typeof TABS[number]['key']

export default function BacktestPage() {
  const [searchParams] = useSearchParams()

  // 支持从模拟盘跳转：?tab=trade&trade_id=123
  const initialTab = (searchParams.get('tab') as TabKey) || 'trade'
  const [activeTab, setActiveTab] = useState<TabKey>(initialTab)

  return (
    <div className="space-y-4">
      {/* 标题 */}
      <div className="flex items-center gap-2">
        <FlaskConical className="w-5 h-5 text-primary" />
        <h1 className="text-lg font-bold">回测</h1>
        <span className="text-xs text-muted-foreground">反事实推演：如果没做这笔交易，会怎样？</span>
      </div>

      {/* Tab 切换 */}
      <div className="flex gap-1 p-0.5 rounded-lg bg-muted/50 w-fit">
        {TABS.map(tab => (
          <button
            key={tab.key}
            className={`px-3 py-1.5 text-xs font-medium rounded-md transition-all ${
              activeTab === tab.key
                ? 'bg-background text-foreground shadow-sm'
                : 'text-muted-foreground hover:text-foreground'
            }`}
            onClick={() => setActiveTab(tab.key)}
          >
            {tab.label}
          </button>
        ))}
      </div>

      {/* Tab 内容 */}
      {activeTab === 'trade' && <TradeBacktestTab />}
      {activeTab === 'snapshot' && <SnapshotBacktestTab />}
      {activeTab === 'manual' && <ManualBacktestTab />}
      {activeTab === 'history' && <HistoryTab />}
    </div>
  )
}
