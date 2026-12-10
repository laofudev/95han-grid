/**
 * 图表横轴日期标签：
 * - 日线 '2026-07-30T00:00:00' / '2026-07-30' → '07-30'
 * - 分时 '2026-12-10T14:55:00' → '12-10 14:55'（保留时分，否则同一天多根会重名）
 */
export function axisDateLabel(raw: unknown): string {
  const s = String(raw ?? '')
  const m = s.match(/^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2}))?/)
  if (!m) return s
  const md = `${m[2]}-${m[3]}`
  if (m[4] != null && !(m[4] === '00' && m[5] === '00')) return `${md} ${m[4]}:${m[5]}`
  return md
}

/** 只取日期部分 YYYY-MM-DD。 */
export function dateOnly(raw: unknown): string {
  const s = String(raw ?? '')
  const m = s.match(/^(\d{4})-(\d{2})-(\d{2})/)
  return m ? `${m[1]}-${m[2]}-${m[3]}` : s
}
