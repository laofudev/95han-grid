export type ProductHomeRequest = {
  window_days: number
  start?: string
  end?: string
  use_synthetic?: boolean
  budget?: number
  reserve_cash?: number
  fee_buffer?: number
  commission_rate?: number
  min_commission?: number
  thscodes?: string[]
  mode?: 'daily' | 'intraday'
  asymmetric?: boolean
  minute_scale?: number
  slippage_ticks?: number
  force_refresh?: boolean
}

export type ProductDetailRequest = ProductHomeRequest & {
  thscode: string
  manual_buy_pct?: number | null
  manual_sell_pct?: number | null
  manual_slices?: number | null
  available_cash?: number | null
  current_holdings?: number | null
}

export async function fetchProductHome(body: ProductHomeRequest) {
  const res = await fetch('/api/product/home', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
  return res.json()
}

export async function fetchProductDetail(body: ProductDetailRequest) {
  const res = await fetch('/api/product/detail', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
  return res.json()
}

export function pct(v: number | null | undefined, digits = 2) {
  if (v == null || Number.isNaN(v)) return '—'
  return `${(v * 100).toFixed(digits)}%`
}

export function num(v: number | null | undefined, digits = 3) {
  if (v == null || Number.isNaN(v)) return '—'
  return v.toFixed(digits)
}
