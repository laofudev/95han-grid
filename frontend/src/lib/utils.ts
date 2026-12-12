import { clsx, type ClassValue } from 'clsx'
import { twMerge } from 'tailwind-merge'

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs))
}

export function pct(x: number | null | undefined, digits = 2) {
  if (x == null || Number.isNaN(x)) return '—'
  return `${(x * 100).toFixed(digits)}%`
}

export function money(x: number | null | undefined, digits = 2) {
  if (x == null || Number.isNaN(x)) return '—'
  return x.toLocaleString('zh-CN', { minimumFractionDigits: digits, maximumFractionDigits: digits })
}

/** 选参与提示共用的网内时间占比门槛（与后端 IN_BAND_MIN_RATIO 一致） */
export const IN_BAND_MIN_RATIO = 0.5

/** 网内占比低于 50%：窗口里一半以上时间价格在网格区间之外 */
export function isInBandLow(v: number | null | undefined) {
  return v != null && Number.isFinite(Number(v)) && Number(v) < IN_BAND_MIN_RATIO
}
