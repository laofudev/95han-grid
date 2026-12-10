export type ResearchResult = {
  ok: boolean
  error?: string
  research_id?: string
  result_dir?: string
  is_synthetic?: boolean
  data_source?: string
  P0?: number
  selected?: Record<string, any>
  scenarios?: Record<string, ScenarioMetrics>
  equity_series?: EquityPoint[]
  price_series?: PriceBar[]
  trades?: Trade[]
  warnings?: string[]
  candidate_count?: number
  feasible_count?: number
  rejected_candidates?: { k: number; width: number; reason?: string }[]
  ambiguous_bar_ratio?: number
  ambiguity?: AmbiguityDetail | null
  anchor?: AnchorInfo | null
  accounting_mode?: string
  price_basis?: string
  code_version?: string
  rejection_distribution?: Record<string, number>
  adjust_hints?: string[]
  issues?: string[]
  error_category?: string
  walkforward?: WalkForwardResult
}

export type SettingsDefaults = {
  fuyao_key_configured: boolean
  default_use_synthetic: boolean
  default_start: string
  default_end: string
  fuyao_available_from_estimate?: string
  price_basis?: string
  price_basis_label?: string
}

export async function fetchSettingsDefaults(): Promise<SettingsDefaults> {
  const res = await fetch('/api/settings/defaults')
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
  return res.json()
}

export type WalkForwardResult = {
  ok: boolean
  method?: string
  train_months?: number
  test_months?: number
  step_months?: number
  window_count?: number
  trial_count?: number
  warnings?: string[]
  windows?: WFWindow[]
  trials?: any[]
  heatmap?: { k: number; width: number; score: number; quantity: number; selected?: boolean; plateau_member?: boolean }[]
  continuous_equity?: { date: string; equity: number; cash: number; quantity: number; realized_pnl: number }[]
  fee_sensitivity?: { scenario: string; final_equity: number; total_return: number }[]
  score_lambdas?: Record<string, number>
  plateau_tolerance?: number
  note?: string
}

export type WFWindow = {
  window_id: string
  train_start: string
  train_end: string
  test_start: string
  test_end: string
  trial_count: number
  feasible_count: number
  selected?: Record<string, any> | null
  score?: number | null
  plateau_size: number
  independent_test?: Record<string, number> | null
  continuous_snapshot?: Record<string, number> | null
  train_hash: string
  warnings: string[]
}

export type ScenarioMetrics = {
  name: string
  path_label: string
  final_equity: number
  total_return: number
  annualized_return: number | null
  max_drawdown: number
  total_fees: number
  completed_cycles: number
  open_lots: number
  avg_inventory: number
  max_inventory: number
  days_out_of_band: number
  ambiguous_bar_ratio?: number | null
  buy_hold_final: number
  static_final: number
}

export type EquityPoint = {
  date: string
  equity: number
  cash: number
  quantity: number
  price: number
  drawdown: number | null
}

export type PriceBar = {
  date: string
  open: number
  high: number
  low: number
  close: number
}

export type Trade = {
  date: string
  side: string
  qty: number
  price: number
  fee: number
  reason: string
}

export type ResearchRequest = {
  thscode: string
  start: string
  end: string
  use_synthetic: boolean
  budget: number
  reserve_cash: number
  fee_buffer: number
  commission_rate: number
  min_commission: number
  stress_ratio: number
  max_stress_loss_rate: number
  settlement: string
  net_margin_lambda: number
  demo_example_46?: boolean
}

export async function runResearch(body: ResearchRequest): Promise<ResearchResult> {
  const res = await fetch('/api/research/run', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
  return res.json()
}

export function resultDirName(resultDir?: string): string | null {
  if (!resultDir) return null
  const parts = resultDir.replace(/\\/g, '/').split('/')
  return parts[parts.length - 1] || null
}

export function reasonLabel(reason: string): string {
  const map: Record<string, string> = {
    path: '路径穿越',
    gap: '开盘跳空',
    init: '初始底仓',
    legacy: '旧仓退出',
  }
  return map[reason] || reason
}

export type AmbiguityDetail = {
  ratio_all: number
  ratio_event_days: number
  ambiguous_bars: number
  event_days: number
  ambiguous_event_days: number
  total_bars: number
  legacy_cumulative_eod_ratio?: number
  top_dates?: { date: string; fills_ohlc: number; fills_olhc: number; cash_diff: number; qty_diff: number }[]
  definition?: string
}

export type AnchorInfo = {
  P0: number
  anchor_date?: string
  anchor_source?: string
  anchor_price_field?: string
  initial_inventory_price?: number
  atr?: number
  atr_bars_used?: number
  atr_window?: number
  atr_history_start?: string | null
  atr_history_end?: string | null
  warmup_bars_before_start?: number
  trading_start?: string
}


export type ScanPlan = {
  label: string
  label_key: string
  framing: string
  anchor_price: number
  anchor_date: string
  anchor_field?: string
  anchor_note?: string
  atr?: number
  atr_pct?: number
  k: number
  delta: number
  width_down: number
  width_up: number
  n_down: number
  n_up: number
  lines: number[]
  lower?: number
  upper?: number
  quantity_per_grid: number
  initial_inventory: number
  lower_buy_notional?: number
  reserve_cash_config?: number
  budget?: number
  fee_buffer?: number
  stress_price: number
  stress_loss: number
  stress_loss_rate: number
  narrowest_pair?: { net?: number; [k: string]: any }
  feasible?: boolean
  past_oos?: {
    test_start?: string
    test_end?: string
    neutral_return?: number
    neutral_mdd?: number
    oob_ratio?: number
    ambiguous_bar_ratio?: number
    scenario_spread?: number
    note?: string
  }
  failure_modes?: string[]
}

export type ScanItem = {
  rank: number
  thscode: string
  name: string
  category: string
  status: string
  score: number | null
  hard_passed: boolean
  hard_reasons?: string[]
  hard_details?: Record<string, any>
  summary: string
  reasons: string[]
  recent?: {
    er_short?: number | null
    er_long?: number | null
    return_short?: number | null
    return_long?: number | null
    atr_pct?: number | null
    vol_short_ann?: number | null
    last_date?: string
    last_close?: number
  }
  evidence?: {
    ok?: boolean
    reason?: string
    neutral_return?: number
    neutral_mdd?: number
    oob_ratio?: number
    ambiguous_bar_ratio?: number
    scenario_spread?: number
    test_start?: string
    test_end?: string
  }
  components?: Record<string, any>
  data_range?: { first: string; last: string; rows: number }
  plans?: {
    ok: boolean
    reason?: string
    anchor_price?: number
    anchor_date?: string
    disclaimer?: string
    plans: ScanPlan[]
  } | null
}

export type ScanResult = {
  ok: boolean
  scanned_at: string
  data_start: string
  data_end: string
  universe: {
    source: string
    path: string
    count: number
    categories: string[]
    list_api_available: boolean
    list_api_note: string
    description?: string
  }
  weights: Record<string, number>
  params: Record<string, any>
  warnings: string[]
  fetch_errors?: Record<string, string>
  count: number
  passed_hard: number
  items: ScanItem[]
  framing: string
}

export type ScanRequest = {
  start: string
  end: string
  use_synthetic: boolean
  budget: number
  reserve_cash: number
  fee_buffer: number
  commission_rate: number
  min_commission: number
  stress_ratio: number
  max_stress_loss_rate: number
  settlement: string
  net_margin_lambda: number
  oos_days?: number
  recent_short_days?: number
  recent_long_days?: number
  min_trading_days?: number
  min_median_amount?: number
  top_n_plans?: number
  thscodes?: string[]
}

export async function runScan(body: ScanRequest): Promise<ScanResult> {
  const res = await fetch('/api/scan/run', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
  return res.json()
}
