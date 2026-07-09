import { useState, useRef, useCallback } from 'react'
import { Upload, X, Camera, AlertTriangle, Check, Loader2 } from 'lucide-react'
import { tradeRecordsApi, type RecognizedTrade, type RecognitionResult } from '@panwatch/api'
import { Button } from '@panwatch/base-ui/components/ui/button'
import { Input } from '@panwatch/base-ui/components/ui/input'
import { Select, SelectTrigger, SelectValue, SelectContent, SelectItem } from '@panwatch/base-ui/components/ui/select'
import { useToast } from '@panwatch/base-ui/components/ui/toast'

interface TradeImageUploaderProps {
  /** 预选账户 ID */
  accountId?: number
  /** 确认成功后的回调 */
  onConfirmed?: () => void
  /** 取消回调 */
  onCancel?: () => void
}

export default function TradeImageUploader({ accountId, onConfirmed, onCancel }: TradeImageUploaderProps) {
  const { toast } = useToast()
  const fileInputRef = useRef<HTMLInputElement>(null)
  const [images, setImages] = useState<File[]>([])
  const [previews, setPreviews] = useState<string[]>([])
  const [recognizing, setRecognizing] = useState(false)
  const [confirming, setConfirming] = useState(false)
  const [result, setResult] = useState<RecognitionResult | null>(null)
  const [editedTrades, setEditedTrades] = useState<RecognizedTrade[]>([])

  // 添加图片
  const handleFileChange = useCallback((e: React.ChangeEvent<HTMLInputElement>) => {
    const files = Array.from(e.target.files || [])
    if (files.length === 0) return
    const newImages = [...images, ...files].slice(0, 5)
    setImages(newImages)

    // 生成预览
    const newPreviews = [...previews]
    for (const f of files) {
      if (newPreviews.length >= 5) break
      newPreviews.push(URL.createObjectURL(f))
    }
    setPreviews(newPreviews)

    // 清空结果
    setResult(null)
    setEditedTrades([])
  }, [images, previews])

  // 粘贴截图
  const handlePaste = useCallback((e: React.ClipboardEvent) => {
    const items = Array.from(e.clipboardData.items)
    const imageFiles = items
      .filter(item => item.type.startsWith('image/'))
      .map(item => item.getAsFile())
      .filter(Boolean) as File[]

    if (imageFiles.length === 0) return
    const newImages = [...images, ...imageFiles].slice(0, 5)
    setImages(newImages)

    const newPreviews = [...previews]
    for (const f of imageFiles) {
      if (newPreviews.length >= 5) break
      newPreviews.push(URL.createObjectURL(f))
    }
    setPreviews(newPreviews)
    setResult(null)
    setEditedTrades([])
  }, [images, previews])

  // 删除图片
  const removeImage = useCallback((index: number) => {
    setImages(prev => prev.filter((_, i) => i !== index))
    setPreviews(prev => {
      const url = prev[index]
      if (url) URL.revokeObjectURL(url)
      return prev.filter((_, i) => i !== index)
    })
    setResult(null)
    setEditedTrades([])
  }, [])

  // AI 识别
  const handleRecognize = useCallback(async () => {
    if (images.length === 0) return
    setRecognizing(true)
    try {
      const res = await tradeRecordsApi.recognize(images, accountId)
      setResult(res)
      setEditedTrades(res.trades)
      if (res.trades.length === 0) {
        toast('未识别到交易信息，请尝试更清晰的截图', 'error')
      }
    } catch (err: any) {
      toast(err instanceof Error ? err.message : '识别失败', 'error')
    } finally {
      setRecognizing(false)
    }
  }, [images, accountId, toast])

  // 更新编辑后的交易
  const updateTrade = useCallback((index: number, field: keyof RecognizedTrade, value: any) => {
    setEditedTrades(prev => {
      const next = [...prev]
      next[index] = { ...next[index], [field]: value }
      // 自动计算金额
      if ((field === 'price' || field === 'quantity') && next[index].price && next[index].quantity) {
        next[index].amount = Math.round(next[index].price! * next[index].quantity! * 100) / 100
      }
      return next
    })
  }, [])

  // 确认
  const handleConfirm = useCallback(async () => {
    if (!result || !accountId) return
    setConfirming(true)
    try {
      const res = await tradeRecordsApi.confirm(result.batch_id, editedTrades, accountId)
      toast(`成功录入 ${res.created_count} 条交易记录`, 'success')
      onConfirmed?.()
    } catch (err: any) {
      toast(err instanceof Error ? err.message : '确认失败', 'error')
    } finally {
      setConfirming(false)
    }
  }, [result, accountId, editedTrades, toast, onConfirmed])

  return (
    <div className="space-y-4" onPaste={handlePaste}>
      {/* 上传区域 */}
      {!result && (
        <>
          <div
            className="border-2 border-dashed border-muted-foreground/25 rounded-lg p-8 text-center cursor-pointer hover:border-primary/50 transition-colors"
            onClick={() => fileInputRef.current?.click()}
          >
            <Upload className="w-8 h-8 mx-auto mb-2 text-muted-foreground" />
            <p className="text-sm text-muted-foreground">
              点击上传或粘贴券商截图（最多 5 张）
            </p>
            <p className="text-xs text-muted-foreground/60 mt-1">
              支持同花顺、东方财富、通达信等 A 股券商成交截图
            </p>
            <input
              ref={fileInputRef}
              type="file"
              accept="image/*"
              multiple
              className="hidden"
              onChange={handleFileChange}
            />
          </div>

          {/* 图片预览 */}
          {previews.length > 0 && (
            <div className="flex gap-2 flex-wrap">
              {previews.map((src, i) => (
                <div key={i} className="relative group">
                  <img
                    src={src}
                    alt={`截图 ${i + 1}`}
                    className="w-24 h-24 object-cover rounded border"
                  />
                  <button
                    onClick={() => removeImage(i)}
                    className="absolute -top-1 -right-1 w-5 h-5 bg-destructive text-destructive-foreground rounded-full flex items-center justify-center opacity-0 group-hover:opacity-100 transition-opacity"
                  >
                    <X className="w-3 h-3" />
                  </button>
                </div>
              ))}
              {previews.length < 5 && (
                <button
                  onClick={() => fileInputRef.current?.click()}
                  className="w-24 h-24 border-2 border-dashed border-muted-foreground/25 rounded flex items-center justify-center hover:border-primary/50 transition-colors"
                >
                  <Camera className="w-6 h-6 text-muted-foreground" />
                </button>
              )}
            </div>
          )}

          {/* 识别按钮 */}
          {images.length > 0 && (
            <Button onClick={handleRecognize} disabled={recognizing} className="w-full">
              {recognizing ? (
                <>
                  <Loader2 className="w-4 h-4 mr-2 animate-spin" />
                  AI 识别中...
                </>
              ) : (
                <>
                  <Camera className="w-4 h-4 mr-2" />
                  开始识别 ({images.length} 张)
                </>
              )}
            </Button>
          )}
        </>
      )}

      {/* 识别结果 */}
      {result && (
        <>
          {/* 置信度和警告 */}
          <div className="flex items-center gap-2 text-sm">
            <span className="text-muted-foreground">识别置信度:</span>
            <span className={result.confidence >= 0.8 ? 'text-green-600' : result.confidence >= 0.5 ? 'text-yellow-600' : 'text-red-600'}>
              {Math.round(result.confidence * 100)}%
            </span>
            {result.warnings.length > 0 && (
              <div className="flex items-center gap-1 text-yellow-600 ml-2">
                <AlertTriangle className="w-4 h-4" />
                <span>{result.warnings.join('; ')}</span>
              </div>
            )}
          </div>

          {/* 编辑识别结果 */}
          {editedTrades.length > 0 ? (
            <div className="space-y-3">
              {editedTrades.map((trade, i) => (
                <div key={i} className="border rounded-lg p-3 space-y-2">
                  <div className="text-xs text-muted-foreground">交易 #{i + 1}</div>
                  <div className="grid grid-cols-4 gap-2">
                    <div>
                      <label className="text-xs text-muted-foreground">股票代码</label>
                      <Input
                        value={trade.symbol || ''}
                        onChange={e => updateTrade(i, 'symbol', e.target.value)}
                        placeholder="600519"
                        className="h-8 text-sm"
                      />
                    </div>
                    <div>
                      <label className="text-xs text-muted-foreground">股票名称</label>
                      <Input
                        value={trade.name || ''}
                        onChange={e => updateTrade(i, 'name', e.target.value)}
                        placeholder="贵州茅台"
                        className="h-8 text-sm"
                      />
                    </div>
                    <div>
                      <label className="text-xs text-muted-foreground">方向</label>
                      <Select
                        value={trade.side}
                        onValueChange={v => updateTrade(i, 'side', v)}
                      >
                        <SelectTrigger className="h-8 text-sm">
                          <SelectValue />
                        </SelectTrigger>
                        <SelectContent>
                          <SelectItem value="buy">买入</SelectItem>
                          <SelectItem value="sell">卖出</SelectItem>
                        </SelectContent>
                      </Select>
                    </div>
                    <div>
                      <label className="text-xs text-muted-foreground">价格</label>
                      <Input
                        type="number"
                        value={trade.price ?? ''}
                        onChange={e => updateTrade(i, 'price', e.target.value ? Number(e.target.value) : null)}
                        placeholder="1680.50"
                        className="h-8 text-sm"
                      />
                    </div>
                    <div>
                      <label className="text-xs text-muted-foreground">数量</label>
                      <Input
                        type="number"
                        value={trade.quantity ?? ''}
                        onChange={e => updateTrade(i, 'quantity', e.target.value ? Number(e.target.value) : null)}
                        placeholder="100"
                        className="h-8 text-sm"
                      />
                    </div>
                    <div>
                      <label className="text-xs text-muted-foreground">金额</label>
                      <Input
                        type="number"
                        value={trade.amount ?? ''}
                        onChange={e => updateTrade(i, 'amount', e.target.value ? Number(e.target.value) : null)}
                        placeholder="168050.00"
                        className="h-8 text-sm"
                      />
                    </div>
                    <div>
                      <label className="text-xs text-muted-foreground">手续费</label>
                      <Input
                        type="number"
                        value={trade.fee || ''}
                        onChange={e => updateTrade(i, 'fee', e.target.value ? Number(e.target.value) : 0)}
                        placeholder="5.00"
                        className="h-8 text-sm"
                      />
                    </div>
                    <div>
                      <label className="text-xs text-muted-foreground">成交时间</label>
                      <Input
                        value={trade.traded_at || ''}
                        onChange={e => updateTrade(i, 'traded_at', e.target.value)}
                        placeholder="2026-07-03 10:30:00"
                        className="h-8 text-sm"
                      />
                    </div>
                  </div>
                </div>
              ))}
            </div>
          ) : (
            <p className="text-sm text-muted-foreground text-center py-4">未识别到交易信息</p>
          )}

          {/* 操作按钮 */}
          <div className="flex gap-2 justify-end">
            <Button
              variant="outline"
              onClick={() => {
                setResult(null)
                setEditedTrades([])
              }}
            >
              重新识别
            </Button>
            <Button onClick={handleConfirm} disabled={confirming || editedTrades.length === 0}>
              {confirming ? (
                <>
                  <Loader2 className="w-4 h-4 mr-2 animate-spin" />
                  确认中...
                </>
              ) : (
                <>
                  <Check className="w-4 h-4 mr-2" />
                  确认录入 ({editedTrades.length} 条)
                </>
              )}
            </Button>
          </div>
        </>
      )}

      {/* 取消 */}
      <div className="flex justify-end">
        <Button variant="ghost" onClick={onCancel}>
          取消
        </Button>
      </div>
    </div>
  )
}
