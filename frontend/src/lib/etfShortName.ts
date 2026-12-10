/**
 * 柱状图横轴用的 ETF 简称：去掉「ETF」及其后的基金公司名，不截断。
 *   中证2000ETF华泰柏瑞 → 中证2000
 *   银华日利ETF        → 银华日利
 * 若去掉基金公司后出现重名（如 纳指ETF广发 / 纳指ETF国泰、沪深300ETF华泰柏瑞 / 沪深300ETF嘉实），
 * 则在简称后补上基金公司以区分：纳指·广发、纳指·国泰。
 */
export function etfBaseName(name: unknown, thscode?: unknown): string {
  const s = String(name ?? '').trim()
  const base = s.replace(/ETF.*$/i, '').trim()
  return base || String(thscode ?? '').slice(0, 6) || s
}

export function etfCompany(name: unknown): string {
  const s = String(name ?? '').trim()
  const m = s.match(/ETF(.+)$/i)
  return m ? m[1].trim() : ''
}

export function etfShortNames(rows: Array<{ name?: unknown; thscode?: unknown }>): string[] {
  const bases = rows.map((r) => etfBaseName(r.name, r.thscode))
  const count = new Map<string, number>()
  for (const b of bases) count.set(b, (count.get(b) || 0) + 1)
  return bases.map((b, i) => {
    if ((count.get(b) || 0) <= 1) return b
    const co = etfCompany(rows[i].name)
    return co ? `${b}·${co}` : b
  })
}

/** 竖排：每个字符一行（中文字符正立，易读）。 */
export function verticalLabel(s: string): string {
  return Array.from(s).join('\n')
}
