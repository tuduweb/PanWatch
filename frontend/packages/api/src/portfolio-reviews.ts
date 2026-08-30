import { fetchAPI } from './client'

// ──────────────── 每日持仓复盘(阶段二) ────────────────

export interface ReviewPosition {
  symbol: string
  market: string
  name: string
  quantity: number
  close_price: number | null
  prev_close: number | null
  market_value: number | null
  market_value_cny: number | null
  day_pnl: number | null
  day_pnl_pct: number | null
  total_pnl: number | null
  weight_pct: number | null
  contribution: 'contribute' | 'drag' | 'neutral' | string
  trades: { side: string; price: number | null; quantity: number | null; traded_at: string }[]
}

export interface PortfolioReview {
  id: number
  review_date: string
  account_id: number | null
  metrics: {
    account_id?: number | null
    scope?: string
    currency?: string
    total_market_value_cny?: number
    day_pnl_cny?: number
    position_count?: number
    trades_today?: number
    max_weight_pct?: number
    concentration_warning?: boolean
    top_contributor?: string | null
    top_drag?: string | null
  }
  ai_summary: string
  status: string
  error_message: string | null
  created_at: string
  positions: ReviewPosition[]
}

export interface ReviewGenerateResult {
  generated: number
  reviews: PortfolioReview[]
  errors: { date: string; error: string }[]
}

export interface ReviewListResult {
  count: number
  reviews: PortfolioReview[]
}

export const portfolioReviewsApi = {
  async generate(params: {
    review_date?: string
    date_from?: string
    date_to?: string
    account_id?: number
    force?: boolean
  }): Promise<ReviewGenerateResult> {
    return fetchAPI<ReviewGenerateResult>('/portfolio/reviews/generate', {
      method: 'POST',
      body: JSON.stringify(params),
    })
  },
  async list(params: { account_id?: number; date_from?: string; date_to?: string; limit?: number } = {}): Promise<PortfolioReview[]> {
    const qs = new URLSearchParams()
    Object.entries(params).forEach(([k, v]) => {
      if (v !== undefined && v !== null && v !== '') qs.set(k, String(v))
    })
    const query = qs.toString()
    return fetchAPI<PortfolioReview[]>(`/portfolio/reviews${query ? `?${query}` : ''}`)
  },
  async get(reviewDate: string, accountId?: number): Promise<PortfolioReview> {
    const query = accountId != null ? `?account_id=${accountId}` : ''
    return fetchAPI<PortfolioReview>(`/portfolio/reviews/${reviewDate}${query}`)
  },
}
