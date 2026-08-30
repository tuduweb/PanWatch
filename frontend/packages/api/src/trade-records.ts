import { fetchAPI, fetchFormData } from './client'

// ──────────────── Types ────────────────

export interface TradeRecord {
  id: number
  account_id: number
  symbol: string
  market: string
  stock_name: string
  side: 'buy' | 'sell' | 'dividend' | 'transfer'
  price: number | null
  quantity: number | null
  amount: number
  fee: number
  note: string | null
  source: 'manual' | 'image' | 'import'
  image_batch_id: string | null
  position_id: number | null
  traded_at: string
  created_at: string | null
  updated_at: string | null
  account_name: string | null
}

export interface RecognizedTrade {
  symbol: string | null
  name: string | null
  market: string
  side: string
  price: number | null
  quantity: number | null
  amount: number | null
  fee: number
  traded_at: string | null
  note: string
}

export interface RecognitionResult {
  batch_id: string
  trades: RecognizedTrade[]
  confidence: number
  warnings: string[]
}

export interface TradeRecordCreateParams {
  account_id: number
  symbol: string
  market?: string
  stock_name?: string
  side: string
  price?: number | null
  quantity?: number | null
  amount: number
  fee?: number
  note?: string | null
  source?: string
  image_batch_id?: string | null
  position_id?: number | null
  traded_at: string
}

export interface TradeRecordUpdateParams {
  symbol?: string
  market?: string
  stock_name?: string
  side?: string
  price?: number | null
  quantity?: number | null
  amount?: number
  fee?: number
  note?: string | null
  position_id?: number | null
  traded_at?: string
}

export interface TradeStatsTotal {
  buy_amount: number
  sell_amount: number
  buy_count: number
  sell_count: number
  fee: number
  net_amount: number
}

export interface TradeStatsMonthly extends TradeStatsTotal {
  month: string
}

export interface TradeStatsBySymbol extends TradeStatsTotal {
  key: string
  symbol: string
  market: string
  stock_name: string
}

export interface TradeStats {
  total: TradeStatsTotal
  monthly: TradeStatsMonthly[]
  by_symbol: TradeStatsBySymbol[]
}

// ──────────────── API ────────────────

export const tradeRecordsApi = {
  /** 交易记录列表 */
  list: (params?: {
    account_id?: number
    symbol?: string
    side?: string
    source?: string
    date_from?: string
    date_to?: string
    page?: number
    page_size?: number
  }) => {
    const qs = new URLSearchParams()
    if (params) {
      for (const [k, v] of Object.entries(params)) {
        if (v !== undefined && v !== null && v !== '') {
          qs.set(k, String(v))
        }
      }
    }
    const query = qs.toString()
    return fetchAPI<TradeRecord[]>(`/trade-records${query ? `?${query}` : ''}`)
  },

  /** 手动创建交易记录 */
  create: (data: TradeRecordCreateParams) =>
    fetchAPI<TradeRecord>('/trade-records', {
      method: 'POST',
      body: JSON.stringify(data),
    }),

  /** 编辑交易记录 */
  update: (id: number, data: TradeRecordUpdateParams) =>
    fetchAPI<TradeRecord>(`/trade-records/${id}`, {
      method: 'PUT',
      body: JSON.stringify(data),
    }),

  /** 删除交易记录 */
  delete: (id: number) =>
    fetchAPI<{ success: boolean }>(`/trade-records/${id}`, {
      method: 'DELETE',
    }),

  /** 上传图片识别交易信息 */
  recognize: (images: File[], accountId?: number) => {
    const formData = new FormData()
    images.forEach((img) => formData.append('images', img))
    if (accountId) formData.append('account_id', String(accountId))
    return fetchFormData<RecognitionResult>('/trade-records/recognize', formData, {
      timeoutMs: 120000, // AI 识别可能较慢
    })
  },

  /** 确认识别结果 */
  confirm: (batchId: string, trades: RecognizedTrade[], accountId: number) =>
    fetchAPI<{
      batch_id: string
      created_count: number
      records: TradeRecord[]
    }>('/trade-records/confirm', {
      method: 'POST',
      body: JSON.stringify({
        batch_id: batchId,
        account_id: accountId,
        trades,
      }),
    }),

  /** 交易统计 */
  stats: (params?: { account_id?: number; date_from?: string; date_to?: string }) => {
    const qs = new URLSearchParams()
    if (params) {
      for (const [k, v] of Object.entries(params)) {
        if (v !== undefined && v !== null && v !== '') {
          qs.set(k, String(v))
        }
      }
    }
    const query = qs.toString()
    return fetchAPI<TradeStats>(`/trade-records/stats${query ? `?${query}` : ''}`)
  },
}

// ──────────────── 交割单/流水导入(阶段二) ────────────────

export interface TradeImportRow {
  symbol: string
  stock_name: string
  side: string
  price: number | null
  quantity: number | null
  gross_amount: number | null
  net_amount: number | null
  amount: number | null
  commission: number
  stamp_tax: number
  transfer_fee: number
  other_fee: number
  traded_at: string
  settlement_date: string
  currency: string
  trade_no: string
  order_no: string
  warnings: string[]
}

export interface TradeImportPreviewResult {
  id: string
  account_id: number
  filename: string
  status: string
  warnings: string[]
  row_count: number
  rows: TradeImportRow[]
}

export interface TradeImportConfirmResult {
  id: string
  status: string
  stats: {
    created: number
    skipped: number
    updated: number
    errors: number
    cash_delta?: number
    error_details?: string[]
  }
}

export const tradeImportsApi = {
  /** 上传 CSV/XLSX 交割单/流水,返回解析预览批次(未入库) */
  async preview(file: File, accountId: number, profile = 'generic_cn'): Promise<TradeImportPreviewResult> {
    const formData = new FormData()
    formData.append('file', file)
    formData.append('account_id', String(accountId))
    formData.append('profile', profile)
    return fetchFormData<TradeImportPreviewResult>('/trade-imports/preview', formData, { timeoutMs: 120000 })
  },
  async confirm(batchId: string, syncPositions = true): Promise<TradeImportConfirmResult> {
    return fetchAPI<TradeImportConfirmResult>(`/trade-imports/${batchId}/confirm`, {
      method: 'POST',
      body: JSON.stringify({ sync_positions: syncPositions }),
    })
  },
  async getBatch(batchId: string): Promise<TradeImportPreviewResult> {
    return fetchAPI<TradeImportPreviewResult>(`/trade-imports/${batchId}`)
  },
  async discard(batchId: string): Promise<{ id: string; status: string }> {
    return fetchAPI(`/trade-imports/${batchId}`, { method: 'DELETE' })
  },
}
