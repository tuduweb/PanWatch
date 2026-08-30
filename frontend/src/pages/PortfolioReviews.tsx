// 每日持仓复盘页:生成(单日/区间/全账户)、列表、详情(AI 摘要 + 个股截面)。
import { useCallback, useEffect, useState } from 'react'
import { RefreshCw, CalendarDays, TrendingUp, TrendingDown, Layers, AlertTriangle } from 'lucide-react'
import { fetchAPI, portfolioReviewsApi, type PortfolioReview } from '@panwatch/api'
import { Button } from '@panwatch/base-ui/components/ui/button'
import { Input } from '@panwatch/base-ui/components/ui/input'
import { Label } from '@panwatch/base-ui/components/ui/label'
import { Badge } from '@panwatch/base-ui/components/ui/badge'
import { useToast } from '@panwatch/base-ui/components/ui/toast'

interface AccountItem {
  id: number
  name: string
}

function fmtMoney(v: number | null | undefined): string {
  if (v == null) return '--'
  return v.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
}

function pnlColor(v: number | null | undefined): string {
  if (v == null) return ''
  return v > 0 ? 'text-red-600' : v < 0 ? 'text-green-600' : 'text-muted-foreground'
}

export default function PortfolioReviewsPage() {
  const { toast } = useToast()
  const [accounts, setAccounts] = useState<AccountItem[]>([])
  const [accountId, setAccountId] = useState<number | ''>('')
  const [singleDate, setSingleDate] = useState('')
  const [dateFrom, setDateFrom] = useState('')
  const [dateTo, setDateTo] = useState('')
  const [reviews, setReviews] = useState<PortfolioReview[]>([])
  const [selected, setSelected] = useState<PortfolioReview | null>(null)
  const [loading, setLoading] = useState(false)
  const [generating, setGenerating] = useState(false)

  const loadAccounts = useCallback(async () => {
    try {
      setAccounts(await fetchAPI<AccountItem[]>('/accounts'))
    } catch { /* ignore */ }
  }, [])

  const loadReviews = useCallback(async () => {
    setLoading(true)
    try {
      const data = await portfolioReviewsApi.list(
        accountId ? { account_id: Number(accountId) } : {},
      )
      setReviews(data)
    } catch (err: any) {
      toast(err instanceof Error ? err.message : '加载复盘列表失败', 'error')
    } finally {
      setLoading(false)
    }
  }, [accountId, toast])

  useEffect(() => { loadAccounts() }, [loadAccounts])
  useEffect(() => { loadReviews() }, [loadReviews])

  const handleGenerate = async (force = false) => {
    setGenerating(true)
    try {
      const params: Record<string, any> = { account_id: accountId || undefined, force }
      if (singleDate) params.review_date = singleDate
      else if (dateFrom && dateTo) { params.date_from = dateFrom; params.date_to = dateTo }
      else params.review_date = new Date().toISOString().slice(0, 10)
      const result = await portfolioReviewsApi.generate(params)
      toast(`已生成 ${result.generated} 天复盘${result.errors.length ? `,${result.errors.length} 天失败` : ''}`, 'success')
      await loadReviews()
      if (result.reviews.length > 0) setSelected(result.reviews[0])
    } catch (err: any) {
      toast(err instanceof Error ? err.message : '生成失败', 'error')
    } finally {
      setGenerating(false)
    }
  }

  const openDetail = async (review: PortfolioReview) => {
    setSelected(review)
  }

  return (
    <div className="p-4 md:p-6 max-w-5xl mx-auto space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h1 className="text-lg font-semibold">每日持仓复盘</h1>
          <p className="text-xs text-muted-foreground">
            结构化截面 + AI 摘要:今日总结 / 主要贡献 / 主要拖累 / 交易复盘 / 明日关注 / 风险事项
          </p>
        </div>
        <Button variant="outline" size="sm" onClick={() => loadReviews()}>
          <RefreshCw className="w-4 h-4 mr-1" /> 刷新
        </Button>
      </div>

      {/* 生成条件 */}
      <div className="card p-4 space-y-3">
        <div className="grid grid-cols-1 md:grid-cols-4 gap-3 items-end">
          <div>
            <Label>账户</Label>
            <select
              className="w-full mt-1 border rounded-md px-2 py-2 text-sm bg-background"
              value={accountId}
              onChange={(e) => setAccountId(e.target.value ? Number(e.target.value) : '')}
            >
              <option value="">全账户汇总</option>
              {accounts.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
            </select>
          </div>
          <div>
            <Label>单日</Label>
            <Input type="date" value={singleDate} onChange={(e) => { setSingleDate(e.target.value); setDateFrom(''); setDateTo('') }} />
          </div>
          <div>
            <Label>区间开始</Label>
            <Input type="date" value={dateFrom} onChange={(e) => { setDateFrom(e.target.value); setSingleDate('') }} />
          </div>
          <div>
            <Label>区间结束</Label>
            <Input type="date" value={dateTo} onChange={(e) => { setDateTo(e.target.value); setSingleDate('') }} />
          </div>
        </div>
        <div className="flex gap-2">
          <Button size="sm" onClick={() => handleGenerate(false)} disabled={generating}>
            <CalendarDays className="w-4 h-4 mr-1" /> {generating ? '生成中…' : '生成复盘'}
          </Button>
          <Button size="sm" variant="outline" onClick={() => handleGenerate(true)} disabled={generating}>
            强制重算
          </Button>
        </div>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
        {/* 复盘列表 */}
        <div className="space-y-2 lg:col-span-1">
          <div className="text-sm font-medium">复盘历史</div>
          {loading && <div className="text-xs text-muted-foreground">加载中…</div>}
          {!loading && reviews.length === 0 && (
            <div className="text-xs text-muted-foreground border rounded-lg p-4 text-center">
              暂无复盘,选择日期后点击「生成复盘」
            </div>
          )}
          {reviews.map((r) => (
            <button
              key={r.id}
              className={`w-full text-left border rounded-lg p-3 hover:bg-accent/50 transition-colors ${selected?.id === r.id ? 'ring-1 ring-primary' : ''}`}
              onClick={() => openDetail(r)}
            >
              <div className="flex items-center justify-between">
                <span className="text-sm font-medium">{r.review_date}</span>
                <span className={`text-sm font-mono ${pnlColor(r.metrics.day_pnl_cny)}`}>
                  {(r.metrics.day_pnl_cny ?? 0) >= 0 ? '+' : ''}{fmtMoney(r.metrics.day_pnl_cny)}
                </span>
              </div>
              <div className="text-[11px] text-muted-foreground mt-0.5">
                {r.account_id ? `账户 #${r.account_id}` : '全账户'} · {r.metrics.position_count ?? 0} 只持仓
              </div>
            </button>
          ))}
        </div>

        {/* 复盘详情 */}
        <div className="lg:col-span-2 space-y-4">
          {!selected && (
            <div className="border rounded-lg p-8 text-center text-sm text-muted-foreground">
              从左侧选择一天查看复盘详情
            </div>
          )}
          {selected && (
            <>
              {/* 指标卡 */}
              <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
                <div className="border rounded-lg p-3 text-center">
                  <div className="text-xs text-muted-foreground">当日盈亏</div>
                  <div className={`text-lg font-semibold font-mono ${pnlColor(selected.metrics.day_pnl_cny)}`}>
                    {(selected.metrics.day_pnl_cny ?? 0) >= 0 ? '+' : ''}{fmtMoney(selected.metrics.day_pnl_cny)}
                  </div>
                </div>
                <div className="border rounded-lg p-3 text-center">
                  <div className="text-xs text-muted-foreground">总市值</div>
                  <div className="text-lg font-semibold font-mono">{fmtMoney(selected.metrics.total_market_value_cny)}</div>
                </div>
                <div className="border rounded-lg p-3 text-center">
                  <div className="text-xs text-muted-foreground">当日交易</div>
                  <div className="text-lg font-semibold">{selected.metrics.trades_today ?? 0} 笔</div>
                </div>
                <div className="border rounded-lg p-3 text-center">
                  <div className="text-xs text-muted-foreground">最大权重</div>
                  <div className="text-lg font-semibold">{(selected.metrics.max_weight_pct ?? 0).toFixed(1)}%</div>
                </div>
              </div>

              {selected.metrics.concentration_warning && (
                <div className="flex items-center gap-2 text-xs text-amber-600 border border-amber-600/30 bg-amber-500/10 rounded-lg p-2">
                  <AlertTriangle className="w-4 h-4" />
                  组合集中度偏高:存在单一标的权重超过 60% 的风险
                </div>
              )}

              {/* AI 摘要 */}
              <div className="border rounded-lg p-4">
                <div className="text-sm font-medium mb-2 flex items-center gap-1">
                  <Layers className="w-4 h-4" /> AI 复盘摘要
                </div>
                <pre className="text-xs whitespace-pre-wrap font-sans leading-relaxed text-foreground/90">
                  {selected.ai_summary || '暂无摘要'}
                </pre>
              </div>

              {/* 个股截面 */}
              <div className="border rounded-lg overflow-hidden">
                <table className="w-full text-xs">
                  <thead className="bg-muted">
                    <tr>
                      <th className="p-2 text-left">标的</th>
                      <th className="p-2 text-right">数量</th>
                      <th className="p-2 text-right">收盘</th>
                      <th className="p-2 text-right">市值(CNY)</th>
                      <th className="p-2 text-right">当日盈亏</th>
                      <th className="p-2 text-right">权重</th>
                      <th className="p-2 text-center">贡献</th>
                    </tr>
                  </thead>
                  <tbody>
                    {selected.positions.map((p) => (
                      <tr key={`${p.market}:${p.symbol}`} className="border-t">
                        <td className="p-2">
                          <div className="font-medium">{p.name}</div>
                          <div className="text-[10px] text-muted-foreground font-mono">{p.symbol}</div>
                        </td>
                        <td className="p-2 text-right">{p.quantity}</td>
                        <td className="p-2 text-right">{p.close_price ?? '--'}</td>
                        <td className="p-2 text-right">{fmtMoney(p.market_value_cny)}</td>
                        <td className={`p-2 text-right font-mono ${pnlColor(p.day_pnl)}`}>
                          {p.day_pnl != null ? `${p.day_pnl >= 0 ? '+' : ''}${fmtMoney(p.day_pnl)}` : '--'}
                        </td>
                        <td className="p-2 text-right">{p.weight_pct != null ? `${p.weight_pct.toFixed(1)}%` : '--'}</td>
                        <td className="p-2 text-center">
                          {p.contribution === 'contribute' && (
                            <Badge className="text-red-600 bg-red-500/10"><TrendingUp className="w-3 h-3" /> 贡献</Badge>
                          )}
                          {p.contribution === 'drag' && (
                            <Badge className="text-green-600 bg-green-500/10"><TrendingDown className="w-3 h-3" /> 拖累</Badge>
                          )}
                          {p.contribution === 'neutral' && <Badge variant="secondary">持平</Badge>}
                        </td>
                      </tr>
                    ))}
                    {selected.positions.length === 0 && (
                      <tr><td colSpan={7} className="p-4 text-center text-muted-foreground">当日无持仓</td></tr>
                    )}
                  </tbody>
                </table>
              </div>

              {/* 当日交易 */}
              {selected.positions.some((p) => p.trades.length > 0) && (
                <div className="border rounded-lg p-4">
                  <div className="text-sm font-medium mb-2">当日交易</div>
                  <div className="space-y-1 text-xs">
                    {selected.positions.flatMap((p) =>
                      p.trades.map((t, i) => (
                        <div key={`${p.symbol}-${i}`} className="flex items-center gap-2">
                          <Badge variant="secondary">{t.side === 'buy' ? '买' : '卖'}</Badge>
                          <span className="font-mono">{p.symbol}</span>
                          <span>{t.quantity} × {t.price}</span>
                          <span className="text-muted-foreground ml-auto">{t.traded_at}</span>
                        </div>
                      )),
                    )}
                  </div>
                </div>
              )}
            </>
          )}
        </div>
      </div>
    </div>
  )
}
