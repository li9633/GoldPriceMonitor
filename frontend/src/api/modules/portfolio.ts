import request from '@/api/request'

export type PlanStatus = 'active' | 'paused' | 'done' | 'cancelled'

/** 计划目标类型：定投买够 / 摊薄成本 / 收益目标 */
export type PlanGoalType = 'accumulate' | 'avg_cost' | 'return_target'

export interface PlanGoal {
  goal_type: PlanGoalType
  status: 'waiting' | 'actionable' | 'done' | 'no_position' | 'expired'
  action: 'WAIT' | 'BUY_PARTIAL' | 'HOLD' | 'ADD' | 'TAKE_PROFIT'
  /** 后端算好的一整句结论，数字已包含 */
  headline: string
  target_avg_price: number | null
  required_grams: number | null
  required_capital: number | null
  achievable_avg_price: number | null
  budget_shortfall: number | null
  target_return_pct: number | null
  target_price: number | null
  current_return_pct: number | null
  required_rise_pct: number | null
  days_left: number | null
  probability_pct: number | null
  probability_samples: number
  trigger_price: number | null
}

export interface PurchaseLot {
  id: number
  symbol: string
  trade_date: string
  grams: number
  price_per_gram: number
  fee: number
  channel: string
  note: string
  plan_id: number | null
  /** 是否为「期初持仓」（开始用本工具之前就持有的仓位） */
  is_opening: boolean
  created_at: string
  /** 后端派生字段：克数 × 单价，不含手续费 */
  amount: number
}

export interface PurchaseLotPayload {
  symbol: string
  trade_date: string
  grams: number
  price_per_gram: number
  fee?: number
  channel?: string
  note?: string
  plan_id?: number | null
  is_opening?: boolean
}

export type PurchaseLotUpdate = Partial<PurchaseLotPayload>

export interface SaleRecord {
  id: number
  symbol: string
  sale_date: string
  grams: number
  price_per_gram: number
  fee: number
  channel: string
  note: string
  created_at: string
  /** 后端派生字段：克数 × 单价，不含手续费 */
  amount: number
  /** 该笔卖出的已实现盈亏（移动平均口径，不含手续费） */
  realized_pnl: number | null
}

export interface SaleRecordPayload {
  symbol: string
  sale_date: string
  grams: number
  price_per_gram: number
  fee?: number
  channel?: string
  note?: string
}

export type SaleRecordUpdate = Partial<SaleRecordPayload>

export interface PurchasePlan {
  id: number
  symbol: string
  goal_type: PlanGoalType
  target_grams: number
  target_avg_price: number | null
  target_return_pct: number | null
  notify_daily: boolean
  budget: number | null
  tranches: number
  tranche_grams: number | null
  trigger_policy: Record<string, unknown>
  start_date: string | null
  end_date: string | null
  status: PlanStatus
  created_at: string
  updated_at: string
}

export interface PurchasePlanPayload {
  symbol: string
  goal_type?: PlanGoalType
  target_grams?: number
  target_avg_price?: number | null
  target_return_pct?: number | null
  notify_daily?: boolean
  budget?: number | null
  tranches?: number
  tranche_grams?: number | null
  trigger_policy?: Record<string, unknown>
  start_date?: string | null
  end_date?: string | null
  status?: PlanStatus
}

export interface PositionSummary {
  symbol: string
  lot_count: number
  total_grams: number
  total_cost: number
  total_fee: number
  avg_cost: number
  latest_price: number | null
  market_value: number | null
  unrealized_pnl: number | null
  unrealized_pnl_pct: number | null
  first_trade_date: string | null
  last_trade_date: string | null
  /** 卖出相关（移动平均口径） */
  sale_count: number
  total_sold_grams: number
  /** 累计已实现盈亏，不含手续费 */
  realized_pnl: number
  sale_fee: number
}

export interface PlanProgress {
  plan_id: number
  symbol: string
  target_grams: number
  filled_grams: number
  remaining_grams: number
  progress_pct: number
  tranches: number
  filled_tranches: number
  invested_amount: number
  avg_cost: number
  status: PlanStatus
  start_date: string | null
  end_date: string | null
  goal_type: PlanGoalType
  target_avg_price: number | null
  target_return_pct: number | null
  /** 目标型计划的实时结论；定投计划为 null */
  goal: PlanGoal | null
}

export interface PortfolioSummary {
  positions: PositionSummary[]
  plans: PlanProgress[]
  total_grams: number
  total_cost: number
  total_fee: number
  /** 任一品种拿不到行情时为 null，不要当成 0 */
  total_market_value: number | null
  total_unrealized_pnl: number | null
  total_unrealized_pnl_pct: number | null
  total_realized_pnl: number
  total_sale_fee: number
  total_sold_grams: number
  priced_symbols: string[]
}

export const portfolioApi = {
  // ---- 买入批次 ----
  listLots(symbol?: string) {
    return request.get<PurchaseLot[]>('/portfolio/lots', { params: { symbol } })
  },

  createLot(payload: PurchaseLotPayload) {
    return request.post<PurchaseLot>('/portfolio/lots', payload)
  },

  updateLot(id: number, payload: PurchaseLotUpdate) {
    return request.put<PurchaseLot>(`/portfolio/lots/${id}`, payload)
  },

  deleteLot(id: number) {
    return request.delete<null>(`/portfolio/lots/${id}`)
  },

  // ---- 卖出记录 ----
  listSales(symbol?: string) {
    return request.get<SaleRecord[]>('/portfolio/sales', { params: { symbol } })
  },

  createSale(payload: SaleRecordPayload) {
    return request.post<SaleRecord>('/portfolio/sales', payload)
  },

  updateSale(id: number, payload: SaleRecordUpdate) {
    return request.put<SaleRecord>(`/portfolio/sales/${id}`, payload)
  },

  deleteSale(id: number) {
    return request.delete<null>(`/portfolio/sales/${id}`)
  },

  // ---- 购买计划 ----
  listPlans(params?: { symbol?: string; status?: PlanStatus }) {
    return request.get<PurchasePlan[]>('/portfolio/plans', { params })
  },

  createPlan(payload: PurchasePlanPayload) {
    return request.post<PurchasePlan>('/portfolio/plans', payload)
  },

  updatePlan(id: number, payload: Partial<PurchasePlanPayload>) {
    return request.put<PurchasePlan>(`/portfolio/plans/${id}`, payload)
  },

  deletePlan(id: number) {
    return request.delete<null>(`/portfolio/plans/${id}`)
  },

  // ---- 持仓总览 ----
  getSummary(symbol?: string) {
    return request.get<PortfolioSummary>('/portfolio/summary', { params: { symbol } })
  }
}
