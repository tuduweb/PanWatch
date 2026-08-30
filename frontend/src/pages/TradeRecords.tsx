import { useEffect, useState, useCallback } from 'react'
import { Upload,
  Plus, Camera, BarChart3, Pencil, Trash2,
  ChevronLeft, ChevronRight,
  Image as ImageIcon, FileText,
} from 'lucide-react'
import {
  fetchAPI,
  tradeRecordsApi,
  tradeImportsApi,
  type TradeRecord,
  type TradeStats,
  type TradeImportPreviewResult,
  type TradeImportConfirmResult,
} from '@panwatch/api'
import { Button } from '@panwatch/base-ui/components/ui/button'
import { Input } from '@panwatch/base-ui/components/ui/input'
import { Label } from '@panwatch/base-ui/components/ui/label'
import { Badge } from '@panwatch/base-ui/components/ui/badge'
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription } from '@panwatch/base-ui/components/ui/dialog'
import { Select, SelectTrigger, SelectValue, SelectContent, SelectItem } from '@panwatch/base-ui/components/ui/select'
import { useToast } from '@panwatch/base-ui/components/ui/toast'
import TradeImageUploader from '@panwatch/biz-ui/components/trade-image-uploader'

// ──────────────── Types ────────────────

interface AccountItem {
  id: number
  name: string
  base_currency: string
}

interface StockItem {
  id: number
  symbol: string
  name: string
  market: string
}

// ──────────────── Helpers ────────────────

const SIDE_LABELS: Record<string, string> = {
  buy: '买入',
  sell: '卖出',
  dividend: '分红',
  transfer: '转账',
}

const SIDE_COLORS: Record<string, string> = {
  buy: 'bg-red-100 text-red-700 dark:bg-red-900/30 dark:text-red-400',
  sell: 'bg-green-100 text-green-700 dark:bg-green-900/30 dark:text-green-400',
  dividend: 'bg-blue-100 text-blue-700 dark:bg-blue-900/30 dark:text-blue-400',
  transfer: 'bg-gray-100 text-gray-700 dark:bg-gray-900/30 dark:text-gray-400',
}

const SOURCE_LABELS: Record<string, string> = {
  manual: '手动',
  image: '图片',
  import: '导入',
}

const SOURCE_COLORS: Record<string, string> = {
  manual: 'bg-blue-100 text-blue-600 dark:bg-blue-900/30 dark:text-blue-400',
  image: 'bg-green-100 text-green-600 dark:bg-green-900/30 dark:text-green-400',
  import: 'bg-purple-100 text-purple-600 dark:bg-purple-900/30 dark:text-purple-400',
}

function formatDateTime(dt: string | null | undefined): string {
  if (!dt) return '-'
  try {
    const d = new Date(dt)
    return d.toLocaleString('zh-CN', {
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
    })
  } catch {
    return dt
  }
}

function formatAmount(amount: number): string {
  if (Math.abs(amount) >= 10000) {
    return `${(amount / 10000).toFixed(2)}万`
  }
  return amount.toFixed(2)
}

// ──────────────── Component ────────────────

export default function TradeRecordsPage() {
  const { toast } = useToast()

  // 数据
  const [records, setRecords] = useState<TradeRecord[]>([])
  const [accounts, setAccounts] = useState<AccountItem[]>([])
  const [stocks, setStocks] = useState<StockItem[]>([])
  const [stats, setStats] = useState<TradeStats | null>(null)
  const [loading, setLoading] = useState(false)

  // 筛选
  const [filterAccountId, setFilterAccountId] = useState<number | ''>('')
  const [filterSide, setFilterSide] = useState<string>('')
  const [filterSymbol, setFilterSymbol] = useState('')
  const [filterDateFrom, setFilterDateFrom] = useState('')
  const [filterDateTo, setFilterDateTo] = useState('')

  // 分页
  const [page, setPage] = useState(1)
  const pageSize = 50

  // 弹窗
  const [showCreateDialog, setShowCreateDialog] = useState(false)
  const [showImageDialog, setShowImageDialog] = useState(false)
  const [showImportDialog, setShowImportDialog] = useState(false)
  const [showStatsDialog, setShowStatsDialog] = useState(false)
  const [showEditDialog, setShowEditDialog] = useState(false)
  const [editingRecord, setEditingRecord] = useState<TradeRecord | null>(null)

  // 创建表单
  const [formAccountId, setFormAccountId] = useState<number | ''>('')
  const [formSymbol, setFormSymbol] = useState('')
  const [formStockName, setFormStockName] = useState('')
  const [formMarket, setFormMarket] = useState('CN')
  const [formSide, setFormSide] = useState('buy')
  const [formPrice, setFormPrice] = useState('')
  const [formQuantity, setFormQuantity] = useState('')
  const [formAmount, setFormAmount] = useState('')
  const [formFee, setFormFee] = useState('0')
  const [formNote, setFormNote] = useState('')
  const [formTradedAt, setFormTradedAt] = useState('')
  const [submitting, setSubmitting] = useState(false)

  // ──── 数据加载 ────

  const loadRecords = useCallback(async () => {
    setLoading(true)
    try {
      const params: Record<string, any> = { page, page_size: pageSize }
      if (filterAccountId) params.account_id = filterAccountId
      if (filterSide) params.side = filterSide
      if (filterSymbol) params.symbol = filterSymbol
      if (filterDateFrom) params.date_from = filterDateFrom
      if (filterDateTo) params.date_to = filterDateTo
      const data = await tradeRecordsApi.list(params)
      setRecords(data)
    } catch (err: any) {
      toast(err instanceof Error ? err.message : '加载失败', 'error')
    } finally {
      setLoading(false)
    }
  }, [page, filterAccountId, filterSide, filterSymbol, filterDateFrom, filterDateTo, toast])

  const loadAccounts = useCallback(async () => {
    try {
      const data = await fetchAPI<AccountItem[]>('/accounts')
      setAccounts(data)
    } catch { /* ignore */ }
  }, [])

  const loadStocks = useCallback(async () => {
    try {
      const data = await fetchAPI<StockItem[]>('/stocks')
      setStocks(data)
    } catch { /* ignore */ }
  }, [])

  useEffect(() => {
    loadAccounts()
    loadStocks()
  }, [loadAccounts, loadStocks])

  useEffect(() => {
    loadRecords()
  }, [loadRecords])

  // ──── 手动创建 ────

  const resetForm = useCallback(() => {
    setFormAccountId(accounts.length > 0 ? accounts[0].id : '')
    setFormSymbol('')
    setFormStockName('')
    setFormMarket('CN')
    setFormSide('buy')
    setFormPrice('')
    setFormQuantity('')
    setFormAmount('')
    setFormFee('0')
    setFormNote('')
    setFormTradedAt(new Date().toISOString().slice(0, 16))
    setSubmitting(false)
  }, [accounts])

  const handleCreate = useCallback(async () => {
    if (!formAccountId || !formSymbol || !formSide) {
      toast('请填写必填项：账户、股票代码、方向', 'error')
      return
    }
    setSubmitting(true)
    try {
      const price = formPrice ? Number(formPrice) : null
      const quantity = formQuantity ? Number(formQuantity) : null
      const amount = formAmount ? Number(formAmount) : (price && quantity ? Math.round(price * quantity * 100) / 100 : 0)
      await tradeRecordsApi.create({
        account_id: formAccountId as number,
        symbol: formSymbol,
        market: formMarket,
        stock_name: formStockName,
        side: formSide,
        price,
        quantity,
        amount,
        fee: Number(formFee) || 0,
        note: formNote || null,
        source: 'manual',
        traded_at: formTradedAt || new Date().toISOString(),
      })
      toast('创建成功', 'success')
      setShowCreateDialog(false)
      loadRecords()
    } catch (err: any) {
      toast(err instanceof Error ? err.message : '创建失败', 'error')
    } finally {
      setSubmitting(false)
    }
  }, [formAccountId, formSymbol, formSide, formMarket, formStockName, formPrice, formQuantity, formAmount, formFee, formNote, formTradedAt, toast, loadRecords])

  // ──── 编辑 ────

  const handleEdit = useCallback((record: TradeRecord) => {
    setEditingRecord(record)
    setFormAccountId(record.account_id)
    setFormSymbol(record.symbol)
    setFormStockName(record.stock_name)
    setFormMarket(record.market)
    setFormSide(record.side)
    setFormPrice(record.price?.toString() || '')
    setFormQuantity(record.quantity?.toString() || '')
    setFormAmount(record.amount.toString())
    setFormFee(record.fee.toString())
    setFormNote(record.note || '')
    setFormTradedAt(record.traded_at?.slice(0, 16) || '')
    setShowEditDialog(true)
  }, [])

  const handleUpdate = useCallback(async () => {
    if (!editingRecord) return
    setSubmitting(true)
    try {
      await tradeRecordsApi.update(editingRecord.id, {
        symbol: formSymbol || undefined,
        market: formMarket || undefined,
        stock_name: formStockName || undefined,
        side: formSide || undefined,
        price: formPrice ? Number(formPrice) : undefined,
        quantity: formQuantity ? Number(formQuantity) : undefined,
        amount: formAmount ? Number(formAmount) : undefined,
        fee: formFee ? Number(formFee) : undefined,
        note: formNote || undefined,
        traded_at: formTradedAt || undefined,
      })
      toast('更新成功', 'success')
      setShowEditDialog(false)
      setEditingRecord(null)
      loadRecords()
    } catch (err: any) {
      toast(err instanceof Error ? err.message : '更新失败', 'error')
    } finally {
      setSubmitting(false)
    }
  }, [editingRecord, formSymbol, formMarket, formStockName, formSide, formPrice, formQuantity, formAmount, formFee, formNote, formTradedAt, toast, loadRecords])

  // ──── 删除 ────

  const handleDelete = useCallback(async (id: number) => {
    if (!confirm('确定删除这条交易记录？')) return
    try {
      await tradeRecordsApi.delete(id)
      toast('已删除', 'success')
      loadRecords()
    } catch (err: any) {
      toast(err instanceof Error ? err.message : '删除失败', 'error')
    }
  }, [toast, loadRecords])

  // ──── 统计 ────

  const loadStats = useCallback(async () => {
    try {
      const params: Record<string, any> = {}
      if (filterAccountId) params.account_id = filterAccountId
      if (filterDateFrom) params.date_from = filterDateFrom
      if (filterDateTo) params.date_to = filterDateTo
      const data = await tradeRecordsApi.stats(params)
      setStats(data)
      setShowStatsDialog(true)
    } catch (err: any) {
      toast(err instanceof Error ? err.message : '加载统计失败', 'error')
    }
  }, [filterAccountId, filterDateFrom, filterDateTo, toast])

  // ──── 股票搜索 ────

  const handleSymbolSearch = useCallback((value: string) => {
    setFormSymbol(value)
    // 自动填充名称
    const found = stocks.find(s => s.symbol === value)
    if (found) {
      setFormStockName(found.name)
      setFormMarket(found.market)
    }
  }, [stocks])

  // ──── 渲染 ────

  return (
    <div className="space-y-4">
      {/* 工具栏 */}
      <div className="flex items-center justify-between gap-4 flex-wrap">
        <div className="flex items-center gap-2 flex-wrap">
          {/* 账户筛选 */}
          <Select
            value={String(filterAccountId)}
            onValueChange={v => { setFilterAccountId(v === 'all' ? '' : Number(v)); setPage(1) }}
          >
            <SelectTrigger className="w-36 h-8 text-sm">
              <SelectValue placeholder="全部账户" />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">全部账户</SelectItem>
              {accounts.map(a => (
                <SelectItem key={a.id} value={String(a.id)}>{a.name}</SelectItem>
              ))}
            </SelectContent>
          </Select>

          {/* 股票代码搜索 */}
          <Input
            value={filterSymbol}
            onChange={e => { setFilterSymbol(e.target.value); setPage(1) }}
            placeholder="股票代码"
            className="h-8 w-28 text-sm"
          />

          {/* 方向筛选 */}
          <Select
            value={filterSide}
            onValueChange={v => { setFilterSide(v === 'all' ? '' : v); setPage(1) }}
          >
            <SelectTrigger className="w-24 h-8 text-sm">
              <SelectValue placeholder="方向" />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">全部</SelectItem>
              <SelectItem value="buy">买入</SelectItem>
              <SelectItem value="sell">卖出</SelectItem>
              <SelectItem value="dividend">分红</SelectItem>
              <SelectItem value="transfer">转账</SelectItem>
            </SelectContent>
          </Select>

          {/* 日期范围 */}
          <Input
            type="date"
            value={filterDateFrom}
            onChange={e => { setFilterDateFrom(e.target.value); setPage(1) }}
            className="h-8 w-32 text-sm"
            placeholder="开始日期"
          />
          <span className="text-muted-foreground text-sm">至</span>
          <Input
            type="date"
            value={filterDateTo}
            onChange={e => { setFilterDateTo(e.target.value); setPage(1) }}
            className="h-8 w-32 text-sm"
            placeholder="结束日期"
          />

          <Button variant="ghost" size="sm" onClick={() => { setFilterAccountId(''); setFilterSide(''); setFilterSymbol(''); setFilterDateFrom(''); setFilterDateTo(''); setPage(1) }}>
            重置
          </Button>
        </div>

        <div className="flex items-center gap-2">
          <Button variant="outline" size="sm" onClick={loadStats}>
            <BarChart3 className="w-4 h-4 mr-1" /> 统计
          </Button>
          <Button variant="outline" size="sm" onClick={() => { setShowImageDialog(true) }}>
            <Camera className="w-4 h-4 mr-1" /> 图片识别
          </Button>
          <Button variant="outline" size="sm" onClick={() => { setShowImportDialog(true) }}>
            <Upload className="w-4 h-4 mr-1" /> 导入交割单
          </Button>
          <Button size="sm" onClick={() => { resetForm(); setShowCreateDialog(true) }}>
            <Plus className="w-4 h-4 mr-1" /> 手动录入
          </Button>
        </div>
      </div>

      {/* 交易记录表格 */}
      <div className="border rounded-lg overflow-hidden">
        <table className="w-full text-sm">
          <thead>
            <tr className="bg-muted/50">
              <th className="px-3 py-2 text-left font-medium text-muted-foreground">时间</th>
              <th className="px-3 py-2 text-left font-medium text-muted-foreground">股票</th>
              <th className="px-3 py-2 text-left font-medium text-muted-foreground">方向</th>
              <th className="px-3 py-2 text-right font-medium text-muted-foreground">价格</th>
              <th className="px-3 py-2 text-right font-medium text-muted-foreground">数量</th>
              <th className="px-3 py-2 text-right font-medium text-muted-foreground">金额</th>
              <th className="px-3 py-2 text-right font-medium text-muted-foreground">手续费</th>
              <th className="px-3 py-2 text-left font-medium text-muted-foreground">来源</th>
              <th className="px-3 py-2 text-left font-medium text-muted-foreground">备注</th>
              <th className="px-3 py-2 text-right font-medium text-muted-foreground">操作</th>
            </tr>
          </thead>
          <tbody>
            {loading ? (
              <tr>
                <td colSpan={10} className="px-3 py-8 text-center text-muted-foreground">
                  加载中...
                </td>
              </tr>
            ) : records.length === 0 ? (
              <tr>
                <td colSpan={10} className="px-3 py-8 text-center text-muted-foreground">
                  暂无交易记录，点击「手动录入」或「图片识别」添加
                </td>
              </tr>
            ) : (
              records.map(r => (
                <tr key={r.id} className="border-t hover:bg-muted/30">
                  <td className="px-3 py-2 whitespace-nowrap">{formatDateTime(r.traded_at)}</td>
                  <td className="px-3 py-2">
                    <div className="font-medium">{r.stock_name || r.symbol}</div>
                    <div className="text-xs text-muted-foreground">{r.symbol}.{r.market}</div>
                  </td>
                  <td className="px-3 py-2">
                    <Badge variant="secondary" className={SIDE_COLORS[r.side] || ''}>
                      {SIDE_LABELS[r.side] || r.side}
                    </Badge>
                  </td>
                  <td className="px-3 py-2 text-right font-mono">{r.price != null ? r.price.toFixed(2) : '-'}</td>
                  <td className="px-3 py-2 text-right font-mono">{r.quantity != null ? r.quantity : '-'}</td>
                  <td className="px-3 py-2 text-right font-mono">{formatAmount(r.amount)}</td>
                  <td className="px-3 py-2 text-right font-mono text-muted-foreground">{r.fee > 0 ? r.fee.toFixed(2) : '-'}</td>
                  <td className="px-3 py-2">
                    <Badge variant="outline" className={SOURCE_COLORS[r.source] || ''}>
                      {r.source === 'image' && <ImageIcon className="w-3 h-3 mr-1" />}
                      {r.source === 'manual' && <FileText className="w-3 h-3 mr-1" />}
                      {SOURCE_LABELS[r.source] || r.source}
                    </Badge>
                  </td>
                  <td className="px-3 py-2 text-muted-foreground max-w-32 truncate">{r.note || '-'}</td>
                  <td className="px-3 py-2 text-right">
                    <div className="flex items-center justify-end gap-1">
                      <button onClick={() => handleEdit(r)} className="p-1 hover:bg-muted rounded" title="编辑">
                        <Pencil className="w-3.5 h-3.5" />
                      </button>
                      <button onClick={() => handleDelete(r.id)} className="p-1 hover:bg-muted rounded text-destructive" title="删除">
                        <Trash2 className="w-3.5 h-3.5" />
                      </button>
                    </div>
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>

      {/* 分页 */}
      <div className="flex items-center justify-between text-sm text-muted-foreground">
        <span>第 {page} 页</span>
        <div className="flex gap-1">
          <Button variant="outline" size="sm" disabled={page <= 1} onClick={() => setPage(p => p - 1)}>
            <ChevronLeft className="w-4 h-4" />
          </Button>
          <Button variant="outline" size="sm" onClick={() => setPage(p => p + 1)}>
            <ChevronRight className="w-4 h-4" />
          </Button>
        </div>
      </div>

      {/* 手动录入弹窗 */}
      <Dialog open={showCreateDialog || showEditDialog} onOpenChange={v => {
        if (!v) { setShowCreateDialog(false); setShowEditDialog(false); setEditingRecord(null) }
      }}>
        <DialogContent className="max-w-lg">
          <DialogHeader>
            <DialogTitle>{editingRecord ? '编辑交易记录' : '手动录入交易记录'}</DialogTitle>
            <DialogDescription>
              {editingRecord ? '修改交易记录信息' : '填写交易信息，录入后可在列表中查看和编辑'}
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-3">
            {/* 账户 */}
            <div>
              <Label className="text-xs">账户 *</Label>
              <Select value={String(formAccountId)} onValueChange={v => setFormAccountId(Number(v))}>
                <SelectTrigger className="h-8 text-sm">
                  <SelectValue placeholder="选择账户" />
                </SelectTrigger>
                <SelectContent>
                  {accounts.map(a => (
                    <SelectItem key={a.id} value={String(a.id)}>{a.name}</SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>

            {/* 股票 */}
            <div className="grid grid-cols-3 gap-2">
              <div>
                <Label className="text-xs">股票代码 *</Label>
                <Input
                  value={formSymbol}
                  onChange={e => handleSymbolSearch(e.target.value)}
                  placeholder="600519"
                  className="h-8 text-sm"
                />
              </div>
              <div>
                <Label className="text-xs">名称</Label>
                <Input
                  value={formStockName}
                  onChange={e => setFormStockName(e.target.value)}
                  placeholder="贵州茅台"
                  className="h-8 text-sm"
                />
              </div>
              <div>
                <Label className="text-xs">市场</Label>
                <Select value={formMarket} onValueChange={setFormMarket}>
                  <SelectTrigger className="h-8 text-sm">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="CN">A股</SelectItem>
                    <SelectItem value="HK">港股</SelectItem>
                    <SelectItem value="US">美股</SelectItem>
                  </SelectContent>
                </Select>
              </div>
            </div>

            {/* 方向 + 价格 + 数量 */}
            <div className="grid grid-cols-3 gap-2">
              <div>
                <Label className="text-xs">方向 *</Label>
                <Select value={formSide} onValueChange={setFormSide}>
                  <SelectTrigger className="h-8 text-sm">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="buy">买入</SelectItem>
                    <SelectItem value="sell">卖出</SelectItem>
                    <SelectItem value="dividend">分红</SelectItem>
                    <SelectItem value="transfer">转账</SelectItem>
                  </SelectContent>
                </Select>
              </div>
              <div>
                <Label className="text-xs">价格</Label>
                <Input
                  type="number"
                  value={formPrice}
                  onChange={e => {
                    setFormPrice(e.target.value)
                    const p = Number(e.target.value)
                    const q = Number(formQuantity)
                    if (p && q) setFormAmount(String(Math.round(p * q * 100) / 100))
                  }}
                  placeholder="1680.50"
                  className="h-8 text-sm"
                />
              </div>
              <div>
                <Label className="text-xs">数量</Label>
                <Input
                  type="number"
                  value={formQuantity}
                  onChange={e => {
                    setFormQuantity(e.target.value)
                    const p = Number(formPrice)
                    const q = Number(e.target.value)
                    if (p && q) setFormAmount(String(Math.round(p * q * 100) / 100))
                  }}
                  placeholder="100"
                  className="h-8 text-sm"
                />
              </div>
            </div>

            {/* 金额 + 手续费 */}
            <div className="grid grid-cols-2 gap-2">
              <div>
                <Label className="text-xs">金额 *</Label>
                <Input
                  type="number"
                  value={formAmount}
                  onChange={e => setFormAmount(e.target.value)}
                  placeholder="168050.00"
                  className="h-8 text-sm"
                />
              </div>
              <div>
                <Label className="text-xs">手续费</Label>
                <Input
                  type="number"
                  value={formFee}
                  onChange={e => setFormFee(e.target.value)}
                  placeholder="5.00"
                  className="h-8 text-sm"
                />
              </div>
            </div>

            {/* 时间 + 备注 */}
            <div className="grid grid-cols-2 gap-2">
              <div>
                <Label className="text-xs">成交时间</Label>
                <Input
                  type="datetime-local"
                  value={formTradedAt}
                  onChange={e => setFormTradedAt(e.target.value)}
                  className="h-8 text-sm"
                />
              </div>
              <div>
                <Label className="text-xs">备注</Label>
                <Input
                  value={formNote}
                  onChange={e => setFormNote(e.target.value)}
                  placeholder="可选备注"
                  className="h-8 text-sm"
                />
              </div>
            </div>

            <div className="flex gap-2 justify-end pt-2">
              <Button variant="outline" onClick={() => { setShowCreateDialog(false); setShowEditDialog(false); setEditingRecord(null) }}>
                取消
              </Button>
              <Button onClick={editingRecord ? handleUpdate : handleCreate} disabled={submitting}>
                {submitting ? '提交中...' : editingRecord ? '保存' : '录入'}
              </Button>
            </div>
          </div>
        </DialogContent>
      </Dialog>

      {/* 交割单导入弹窗 */}
      <TradeFileImporter
        defaultAccountId={filterAccountId ? Number(filterAccountId) : undefined}
        open={showImportDialog}
        onOpenChange={setShowImportDialog}
        onConfirmed={() => { setShowImportDialog(false); loadRecords() }}
      />

      {/* 图片识别弹窗 */}
      <Dialog open={showImageDialog} onOpenChange={setShowImageDialog}>
        <DialogContent className="max-w-2xl">
          <DialogHeader>
            <DialogTitle>图片识别交易记录</DialogTitle>
            <DialogDescription>
              上传券商成交截图，AI 自动识别交易信息
            </DialogDescription>
          </DialogHeader>
          <TradeImageUploader
            accountId={filterAccountId ? Number(filterAccountId) : undefined}
            onConfirmed={() => { setShowImageDialog(false); loadRecords() }}
            onCancel={() => setShowImageDialog(false)}
          />
        </DialogContent>
      </Dialog>

      {/* 统计弹窗 */}
      <Dialog open={showStatsDialog} onOpenChange={setShowStatsDialog}>
        <DialogContent className="max-w-2xl">
          <DialogHeader>
            <DialogTitle>交易统计</DialogTitle>
            <DialogDescription>按月和按股票汇总的交易数据</DialogDescription>
          </DialogHeader>
          {stats && (
            <div className="space-y-4 max-h-[60vh] overflow-y-auto">
              {/* 总计 */}
              <div className="grid grid-cols-3 gap-3">
                <div className="border rounded-lg p-3 text-center">
                  <div className="text-xs text-muted-foreground">买入总额</div>
                  <div className="text-lg font-semibold text-red-600">{formatAmount(stats.total.buy_amount)}</div>
                  <div className="text-xs text-muted-foreground">{stats.total.buy_count} 笔</div>
                </div>
                <div className="border rounded-lg p-3 text-center">
                  <div className="text-xs text-muted-foreground">卖出总额</div>
                  <div className="text-lg font-semibold text-green-600">{formatAmount(stats.total.sell_amount)}</div>
                  <div className="text-xs text-muted-foreground">{stats.total.sell_count} 笔</div>
                </div>
                <div className="border rounded-lg p-3 text-center">
                  <div className="text-xs text-muted-foreground">净买入</div>
                  <div className={`text-lg font-semibold ${stats.total.net_amount >= 0 ? 'text-red-600' : 'text-green-600'}`}>
                    {formatAmount(Math.abs(stats.total.net_amount))}
                    {stats.total.net_amount >= 0 ? ' 净买' : ' 净卖'}
                  </div>
                  <div className="text-xs text-muted-foreground">手续费 {formatAmount(stats.total.fee)}</div>
                </div>
              </div>

              {/* 按月 */}
              {stats.monthly.length > 0 && (
                <div>
                  <h4 className="text-sm font-medium mb-2">月度汇总</h4>
                  <table className="w-full text-sm">
                    <thead>
                      <tr className="border-b">
                        <th className="px-2 py-1 text-left text-muted-foreground">月份</th>
                        <th className="px-2 py-1 text-right text-muted-foreground">买入</th>
                        <th className="px-2 py-1 text-right text-muted-foreground">卖出</th>
                        <th className="px-2 py-1 text-right text-muted-foreground">净额</th>
                      </tr>
                    </thead>
                    <tbody>
                      {stats.monthly.map(m => (
                        <tr key={m.month} className="border-b">
                          <td className="px-2 py-1">{m.month}</td>
                          <td className="px-2 py-1 text-right font-mono text-red-600">{formatAmount(m.buy_amount)}</td>
                          <td className="px-2 py-1 text-right font-mono text-green-600">{formatAmount(m.sell_amount)}</td>
                          <td className={`px-2 py-1 text-right font-mono ${m.net_amount >= 0 ? 'text-red-600' : 'text-green-600'}`}>
                            {formatAmount(m.net_amount)}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}

              {/* 按股票 */}
              {stats.by_symbol.length > 0 && (
                <div>
                  <h4 className="text-sm font-medium mb-2">股票汇总</h4>
                  <table className="w-full text-sm">
                    <thead>
                      <tr className="border-b">
                        <th className="px-2 py-1 text-left text-muted-foreground">股票</th>
                        <th className="px-2 py-1 text-right text-muted-foreground">买入</th>
                        <th className="px-2 py-1 text-right text-muted-foreground">卖出</th>
                        <th className="px-2 py-1 text-right text-muted-foreground">净额</th>
                      </tr>
                    </thead>
                    <tbody>
                      {stats.by_symbol.slice(0, 20).map(s => (
                        <tr key={s.key} className="border-b">
                          <td className="px-2 py-1">
                            <div>{s.stock_name || s.symbol}</div>
                            <div className="text-xs text-muted-foreground">{s.symbol}.{s.market}</div>
                          </td>
                          <td className="px-2 py-1 text-right font-mono text-red-600">{formatAmount(s.buy_amount)}</td>
                          <td className="px-2 py-1 text-right font-mono text-green-600">{formatAmount(s.sell_amount)}</td>
                          <td className={`px-2 py-1 text-right font-mono ${s.net_amount >= 0 ? 'text-red-600' : 'text-green-600'}`}>
                            {formatAmount(s.net_amount)}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          )}
        </DialogContent>
      </Dialog>
    </div>
  )
}


// ──────────────── 交割单/流水文件导入(阶段二) ────────────────

function TradeFileImporter({
  open,
  onOpenChange,
  onConfirmed,
  defaultAccountId,
}: {
  open: boolean
  onOpenChange: (v: boolean) => void
  onConfirmed: () => void
  defaultAccountId?: number
}) {
  const { toast } = useToast()
  const [accountId, setAccountId] = useState<number | ''>(defaultAccountId ?? '')
  const [accounts, setAccounts] = useState<AccountItem[]>([])
  const [file, setFile] = useState<File | null>(null)
  const [preview, setPreview] = useState<TradeImportPreviewResult | null>(null)
  const [confirmResult, setConfirmResult] = useState<TradeImportConfirmResult | null>(null)
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    if (!open) return
    setPreview(null)
    setConfirmResult(null)
    setFile(null)
    fetchAPI<AccountItem[]>('/accounts').then(setAccounts).catch(() => {})
  }, [open])

  const handlePreview = async () => {
    if (!file) { toast('请先选择 CSV/XLSX 文件', 'error'); return }
    if (!accountId) { toast('请选择账户', 'error'); return }
    setBusy(true)
    try {
      const result = await tradeImportsApi.preview(file, Number(accountId))
      setPreview(result)
      toast(`解析成功 ${result.row_count} 行`, 'success')
    } catch (err: any) {
      toast(err instanceof Error ? err.message : '解析失败', 'error')
    } finally {
      setBusy(false)
    }
  }

  const handleConfirm = async () => {
    if (!preview) return
    setBusy(true)
    try {
      const result = await tradeImportsApi.confirm(preview.id)
      setConfirmResult(result)
      toast(`入库 ${result.stats.created} 条,跳过 ${result.stats.skipped} 条`, 'success')
    } catch (err: any) {
      toast(err instanceof Error ? err.message : '确认失败', 'error')
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-3xl">
        <DialogHeader>
          <DialogTitle>导入交割单 / 交易流水</DialogTitle>
          <DialogDescription>
            支持 CSV / XLSX(通用中文列名模板)。确认后自动入库交易记录并同步持仓与账户资金;重复导入自动去重。
          </DialogDescription>
        </DialogHeader>

        {confirmResult ? (
          <div className="space-y-4 py-2">
            <div className="grid grid-cols-4 gap-3 text-center">
              <div className="border rounded-lg p-3">
                <div className="text-xs text-muted-foreground">新建</div>
                <div className="text-xl font-semibold">{confirmResult.stats.created}</div>
              </div>
              <div className="border rounded-lg p-3">
                <div className="text-xs text-muted-foreground">跳过(重复)</div>
                <div className="text-xl font-semibold">{confirmResult.stats.skipped}</div>
              </div>
              <div className="border rounded-lg p-3">
                <div className="text-xs text-muted-foreground">失败</div>
                <div className="text-xl font-semibold text-red-600">{confirmResult.stats.errors}</div>
              </div>
              <div className="border rounded-lg p-3">
                <div className="text-xs text-muted-foreground">资金变动</div>
                <div className="text-lg font-semibold">{(confirmResult.stats.cash_delta ?? 0) >= 0 ? '+' : ''}{(confirmResult.stats.cash_delta ?? 0).toFixed(2)}</div>
              </div>
            </div>
            {(confirmResult.stats.error_details?.length ?? 0) > 0 && (
              <div className="text-xs text-red-600 space-y-1">
                {confirmResult.stats.error_details!.map((e, i) => <div key={i}>{e}</div>)}
              </div>
            )}
            <div className="flex justify-end gap-2">
              <Button variant="outline" onClick={() => { setConfirmResult(null); setPreview(null) }}>继续导入</Button>
              <Button onClick={onConfirmed}>完成</Button>
            </div>
          </div>
        ) : (
          <div className="space-y-4">
            <div className="grid grid-cols-2 gap-4">
              <div>
                <Label>导入账户</Label>
                <select
                  className="w-full mt-1 border rounded-md px-2 py-2 text-sm bg-background"
                  value={accountId}
                  onChange={(e) => setAccountId(e.target.value ? Number(e.target.value) : '')}
                >
                  <option value="">选择账户…</option>
                  {accounts.map((a) => (
                    <option key={a.id} value={a.id}>{a.name}</option>
                  ))}
                </select>
              </div>
              <div>
                <Label>文件(CSV / XLSX)</Label>
                <Input
                  type="file"
                  accept=".csv,.xlsx,.xlsm"
                  className="mt-1"
                  onChange={(e) => setFile(e.target.files?.[0] ?? null)}
                />
              </div>
            </div>

            {!preview && (
              <div className="flex justify-end">
                <Button onClick={handlePreview} disabled={busy || !file || !accountId}>
                  {busy ? '解析中…' : '解析预览'}
                </Button>
              </div>
            )}

            {preview && (
              <>
                {preview.warnings.length > 0 && (
                  <div className="text-xs text-amber-600 space-y-0.5">
                    {preview.warnings.map((w, i) => <div key={i}>⚠ {w}</div>)}
                  </div>
                )}
                <div className="border rounded-lg max-h-72 overflow-y-auto">
                  <table className="w-full text-xs">
                    <thead className="sticky top-0 bg-muted">
                      <tr>
                        <th className="p-2 text-left">代码</th>
                        <th className="p-2 text-left">名称</th>
                        <th className="p-2 text-left">方向</th>
                        <th className="p-2 text-right">价格</th>
                        <th className="p-2 text-right">数量</th>
                        <th className="p-2 text-right">金额</th>
                        <th className="p-2 text-left">时间</th>
                        <th className="p-2 text-left">提示</th>
                      </tr>
                    </thead>
                    <tbody>
                      {preview.rows.map((row, i) => (
                        <tr key={i} className="border-t">
                          <td className="p-2 font-mono">{row.symbol}</td>
                          <td className="p-2">{row.stock_name}</td>
                          <td className="p-2">{SIDE_LABELS[row.side] ?? row.side}</td>
                          <td className="p-2 text-right">{row.price ?? '--'}</td>
                          <td className="p-2 text-right">{row.quantity ?? '--'}</td>
                          <td className="p-2 text-right">{row.amount != null ? formatAmount(row.amount) : '--'}</td>
                          <td className="p-2">{row.traded_at || '--'}</td>
                          <td className="p-2 text-amber-600">{row.warnings.join(';')}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                <div className="flex justify-end gap-2">
                  <Button variant="outline" onClick={() => setPreview(null)}>重新选择</Button>
                  <Button onClick={handleConfirm} disabled={busy}>
                    {busy ? '入库中…' : `确认入库 ${preview.row_count} 行`}
                  </Button>
                </div>
              </>
            )}
          </div>
        )}
      </DialogContent>
    </Dialog>
  )
}
