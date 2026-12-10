/** 网址里的 mode / w 参数：首页与详情页共用，保证顶部「日线/分时」、卡片内切换、返回榜单口径一致。 */
export type Mode = 'daily' | 'intraday'

export const DEFAULT_WINDOW: Record<Mode, number> = { daily: 90, intraday: 15 }
const WINDOWS: Record<Mode, number[]> = { daily: [30, 90, 365], intraday: [7, 15, 20] }

export function parseMode(v: string | null | undefined): Mode {
  return v === 'intraday' ? 'intraday' : 'daily'
}

/** 解析窗口天数；缺失或不属于该模式的可选窗口时用该模式默认值（日线 90 / 分时 15）。 */
export function parseWindow(v: string | null | undefined, mode: Mode): number {
  const n = Number(v)
  if (v != null && Number.isFinite(n) && WINDOWS[mode].includes(n)) return n
  return DEFAULT_WINDOW[mode]
}

export function modeQuery(mode: Mode, w: number): string {
  return `mode=${mode}&w=${w}`
}

export function homeHref(mode: Mode, w: number): string {
  return `/?${modeQuery(mode, w)}`
}

export function detailHref(thscode: string, mode: Mode, w: number): string {
  return `/detail/${thscode}?${modeQuery(mode, w)}`
}
