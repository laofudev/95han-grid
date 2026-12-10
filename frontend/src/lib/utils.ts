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
