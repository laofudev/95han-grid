import { useEffect, useMemo, useRef, useState } from 'react'
import { Link, useParams, useSearchParams } from 'react-router-dom'
import { copyText, COPY_FAIL_HINT } from '@/lib/clipboard'
import { DEFAULT_WINDOW, homeHref, parseMode, parseWindow, type Mode } from '@/lib/modeUrl'
import { axisDateLabel, dateOnly } from '@/lib/dateLabel'
import ReactECharts from 'echarts-for-react'
import { fetchProductDetail, pct, num } from '@/lib/productApi'
import { fetchSettingsDefaults } from '@/lib/api'
import { UpdatedAt } from '@/components/UpdatedAt'

export function DetailPage() {
  const { thscode: paramCode } = useParams()
  const [sp, setSp] = useSearchParams()
  const [code, setCode] = useState(paramCode || '159915.SZ')
  const urlMode = parseMode(sp.get('mode'))
  const [windowDays, setWindowDays] = useState(parseWindow(sp.get('w'), urlMode))
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [data, setData] = useState<any>(null)
  const [useSynthetic, setUseSynthetic] = useState(false)
  const [ready, setReady] = useState(false)
  const [copied, setCopied] = useState<'idle' | 'ok' | 'fail'>('idle')
  const [copiedDelivery, setCopiedDelivery] = useState<'idle' | 'ok' | 'fail'>('idle')
  const [buyPct, setBuyPct] = useState('')
  const [sellPct, setSellPct] = useState('')
  const [slices, setSlices] = useState('')
  const [mode, setMode] = useState<Mode>(urlMode)
  const [asymmetric, setAsymmetric] = useState(false)
  const [availableCash, setAvailableCash] = useState('100000')
  const [holdings, setHoldings] = useState('0')

  useEffect(() => {
    if (paramCode) setCode(paramCode)
  }, [paramCode])

  useEffect(() => {
    fetchSettingsDefaults()
      .then((d) => {
        setUseSynthetic(!d.fuyao_key_configured)
        setReady(true)
      })
      .catch(() => setReady(true))
  }, [])

  const load = async (opts?: { manual?: boolean; force?: boolean; mode?: Mode; windowDays?: number; code?: string }) => {
    setLoading(true)
    setError(null)
    try {
      const body: any = {
        thscode: (opts?.code ?? code).trim().toUpperCase(),
        window_days: opts?.windowDays ?? windowDays,
        use_synthetic: useSynthetic,
        mode: opts?.mode ?? mode,
        asymmetric,
        minute_scale: 5,
        force_refresh: !!opts?.force,
        available_cash: availableCash ? Number(availableCash) : null,
        current_holdings: holdings !== '' ? Number(holdings) : null,
      }
      if (opts?.manual && buyPct && sellPct) {
        body.manual_buy_pct = Number(buyPct)
        body.manual_sell_pct = Number(sellPct)
        if (slices) body.manual_slices = Number(slices)
      }
      const r = await fetchProductDetail(body)
      if (!r.ok) throw new Error(r.error || '加载失败')
      setData(r)
      if (r.thscode) setCode(String(r.thscode))
      if (r.manual_step?.system_defaults && !buyPct) {
        setBuyPct(String(r.manual_step.system_defaults.buy_pct))
        setSellPct(String(r.manual_step.system_defaults.sell_pct))
        setSlices(String(r.manual_step.system_defaults.n_slices))
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    if (!ready) return
    load()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ready, paramCode])

  // 网址里的 mode / w 变了（例如点顶部「日线/分时」pill）：同步到本页状态并按新模式重算当前标的
  const spMode = sp.get('mode')
  const spW = sp.get('w')
  useEffect(() => {
    const m = parseMode(spMode)
    const w = parseWindow(spW, m)
    if (m !== mode || w !== windowDays) {
      setMode(m)
      setWindowDays(w)
      if (ready) load({ mode: m, windowDays: w })
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [spMode, spW])

  // 本页下拉框改模式 / 窗口：写入网址（顶部 pill 同步），由上面的监听负责重算
  const syncUrl = (m: Mode, w: number) => {
    const next = new URLSearchParams(sp)
    next.set('mode', m)
    next.set('w', String(w))
    setSp(next, { replace: true })
  }

  // 收益模拟图的实际宽度：用来判断买卖点标记会不会互相压住（手机上图更窄，更容易重叠）
  const simChartWrap = useRef<HTMLDivElement | null>(null)
  const simChartRef = useRef<any>(null)
  const [simChartWidth, setSimChartWidth] = useState(0)
  useEffect(() => {
    const el = simChartWrap.current
    if (!el) return
    const update = () => setSimChartWidth(el.clientWidth)
    update()
    const ro = new ResizeObserver(update)
    ro.observe(el)
    return () => ro.disconnect()
  }, [data])

  const simOption = useMemo(() => {
    const series = data?.simulation?.equity_series || []
    if (!series.length) return null
    const fills = data?.simulation?.fills || []
    const seriesKeys = series.map((e: any) => String(e.date).replace('T', ' ').slice(0, 16))
    // 交割单行由同一批成交按相同顺序生成，且已定位到具体 K 线（分时带时分）：
    // 仅当逐笔 side/price/qty 都一致时才用它兜底（旧缓存没有 bar_index 时）。
    const drows: any[] = data?.delivery?.rows || []
    const deliveryAligned =
      drows.length === fills.length &&
      fills.every((f: any, i: number) => {
        const r = drows[i]
        return r && r.side_key === f.side && Number(r.qty) === Number(f.qty) && Math.abs(Number(r.price) - Number(f.price)) < 1e-9
      })
    // 成交日期 '2026-12-10' 与权益序列 '2026-12-10T00:00:00' 格式不同：先精确匹配，再按日期部分匹配
    const idx = (f: any, fi: number) => {
      const bi = f?.bar_index
      if (typeof bi === 'number' && Number.isInteger(bi) && bi >= 0 && bi < series.length) return bi
      if (deliveryAligned) {
        const k = String(drows[fi].date).replace('T', ' ').slice(0, 16)
        const j = seriesKeys.indexOf(k)
        if (j >= 0) return j
      }
      const d = String(f?.date ?? '')
      const exact = series.findIndex((e: any) => e.date === d)
      if (exact >= 0) return exact
      const k = dateOnly(d)
      return series.findIndex((e: any) => dateOnly(e.date) === k)
    }
    // 同一根 K 线上多笔同方向成交合并为一个标记（显示笔数），避免完全重叠
    const countByBar = (side: string) => {
      const byBar = new Map<number, number>()
      fills.forEach((f: any, fi: number) => {
        if (f.side !== side) return
        const i = idx(f, fi)
        if (i < 0) return
        byBar.set(i, (byBar.get(i) || 0) + 1)
      })
      return byBar
    }
    const buyBars = countByBar('buy')
    const sellBars = countByBar('sell')
    // 同一根 K 线既有买入又有卖出时，B 放在股价线下方、S 放在上方，避免两个圆点完全重叠显示成「BS」
    // 标记排布：
    // 1) 同一根 K 线既有买入又有卖出时，B 在股价线下方、S 在上方；
    // 2) 相邻几根 K 线的标记离得太近会互相压住（例如前一天的 B 和后一天的 S 叠成「BS」），
    //    这时把后一个标记沿竖直方向挪开，并用细线连回它对应的股价点。
    type Mk = { i: number; side: 'buy' | 'sell'; n: number }
    const all: Mk[] = [
      ...Array.from(buyBars.entries()).map(([i, n]) => ({ i, side: 'buy' as const, n })),
      ...Array.from(sellBars.entries()).map(([i, n]) => ({ i, side: 'sell' as const, n })),
    ].sort((a, b) => a.i - b.i || (a.side === 'sell' ? -1 : 1))
    // 先不挪动标记；图渲染出来后，用图表自己的坐标换算（像素）再排布，见下面的 effect
    const laid = all.map((m) => ({ ...m, dy: 0 }))
    const toPoint = (m: { i: number; n: number; dy: number }, color: string, label: string) => ({
      coord: [m.i, series[m.i].price_nav],
      value: m.n > 1 ? `${label}${m.n}` : label,
      symbolOffset: [0, m.dy],
      itemStyle: { color },
    })
    const buyMarks = laid.filter((m) => m.side === 'buy').map((m) => toPoint(m, '#059669', 'B'))
    const sellMarks = laid.filter((m) => m.side === 'sell').map((m) => toPoint(m, '#e11d48', 'S'))
    const leaderLines = laid
      .filter((m) => Math.abs(m.dy) > 0)
      .map((m) => [
        { coord: [m.i, series[m.i].price_nav], symbol: 'circle', symbolSize: 4 },
        { coord: [m.i, series[m.i].price_nav], symbol: 'none', symbolOffset: [0, m.dy] },
      ])

    return {
      tooltip: { trigger: 'axis' },
      legend: { data: ['网格净值', '股价'], top: 0, textStyle: { color: '#78716c', fontSize: 11 } },
      grid: { left: 44, right: 12, top: 36, bottom: 28 },
      xAxis: {
        type: 'category',
        data: series.map((e: any) => axisDateLabel(e.date)),
        axisLabel: { fontSize: 10, color: '#a8a29e' },
        axisLine: { lineStyle: { color: '#e7e5e4' } },
      },
      yAxis: {
        type: 'value',
        scale: true,
        axisLabel: { fontSize: 10, color: '#a8a29e' },
        splitLine: { lineStyle: { color: '#f5f5f4', type: 'dashed' } },
      },
      series: [
        {
          name: '网格净值',
          type: 'line',
          data: series.map((e: any) => e.equity_nav),
          showSymbol: false,
          lineStyle: { width: 2.4, color: '#ef4444' },
          itemStyle: { color: '#ef4444' },
        },
        {
          name: '股价',
          type: 'line',
          data: series.map((e: any) => e.price_nav),
          showSymbol: false,
          lineStyle: { width: 1.6, color: '#3b82f6' },
          itemStyle: { color: '#3b82f6' },
          markPoint: {
            symbol: 'circle',
            symbolSize: 22,
            label: { color: '#fff', fontSize: 10, fontWeight: 700 },
            data: [...buyMarks, ...sellMarks] as any,
          },
          markLine: {
            silent: true,
            symbol: 'none',
            lineStyle: { color: '#a8a29e', width: 1, type: 'solid' },
            label: { show: false },
            data: leaderLines as any,
          },
        },
      ],
    }
  }, [data])

  // 买卖点排布：渲染后读取每个标记对应股价点的真实像素位置，
  // 同一根 K 线既买又卖时 B 在下、S 在上；相邻标记会压住时沿竖直方向挪开，并用细线连回股价点。
  // 挪动范围限制在绘图区内，避免标记被裁掉。
  useEffect(() => {
    const inst = simChartRef.current?.getEchartsInstance?.()
    const series = data?.simulation?.equity_series || []
    if (!inst || !simOption || !series.length) return
    const SIZE = 22
    const fills: any[] = data?.simulation?.fills || []
    const byBar = (side: string) => {
      const m = new Map<number, number>()
      fills.forEach((f: any) => {
        if (f.side !== side) return
        const bi = f?.bar_index
        if (typeof bi === 'number' && bi >= 0 && bi < series.length) m.set(bi, (m.get(bi) || 0) + 1)
      })
      return m
    }
    const buyBars = byBar('buy')
    const sellBars = byBar('sell')
    // 与 simOption 中的标记顺序一致：先买后卖
    const order = [
      ...Array.from(buyBars.entries()).map(([i, n]) => ({ i, side: 'buy' as const, n })),
      ...Array.from(sellBars.entries()).map(([i, n]) => ({ i, side: 'sell' as const, n })),
    ]
    const sorted = [...order].sort((a, b) => a.i - b.i || (a.side === 'sell' ? -1 : 1))
    let rect: any = null
    try {
      rect = (inst as any).getModel().getComponent('grid').coordinateSystem.getRect()
    } catch {
      return
    }
    const topLimit = rect.y + SIZE / 2 + 1
    const bottomLimit = rect.y + rect.height - SIZE / 2 - 1
    const placed: { x: number; y: number }[] = []
    const dyOf = new Map<string, number>()
    for (const m of sorted) {
      const pt = inst.convertToPixel({ seriesIndex: 1 }, [m.i, series[m.i].price_nav]) as number[]
      if (!pt) continue
      const [x, y0] = pt
      const both = buyBars.has(m.i) && sellBars.has(m.i)
      const base = both ? (m.side === 'buy' ? 14 : -14) : 0
      // 以 2px 为步长，从离默认位置最近的地方开始找空位，避免大步长跳过可用的空隙
      const cands: number[] = [base]
      for (let k = 1; k <= 200; k++) cands.push(base - 2 * k, base + 2 * k)
      let chosen: number | null = null
      let fb = base
      let fbScore = Infinity
      for (const dy of cands) {
        const y = y0 + dy
        if (y < topLimit || y > bottomLimit) continue
        const hits = placed.filter((q) => Math.hypot(q.x - x, q.y - y) < SIZE + 2)
        if (!hits.length) {
          chosen = dy
          break
        }
        if (hits.length < fbScore) {
          fbScore = hits.length
          fb = dy
        }
      }
      if (chosen === null) {
        // 竖直方向放不下：夹在绘图区内，选重叠最少的位置
        chosen = Math.min(Math.max(y0 + fb, topLimit), bottomLimit) - y0
      }
      placed.push({ x, y: y0 + chosen })
      dyOf.set(`${m.side}-${m.i}`, chosen)
    }
    const mk = (m: { i: number; side: 'buy' | 'sell'; n: number }) => {
      const dy = dyOf.get(`${m.side}-${m.i}`) ?? 0
      return {
        coord: [m.i, series[m.i].price_nav],
        value: m.n > 1 ? `${m.side === 'buy' ? 'B' : 'S'}${m.n}` : m.side === 'buy' ? 'B' : 'S',
        symbolOffset: [0, dy],
        itemStyle: { color: m.side === 'buy' ? '#059669' : '#e11d48' },
      }
    }
    const leaders = order
      .filter((m) => Math.abs(dyOf.get(`${m.side}-${m.i}`) ?? 0) > 0.5)
      .map((m) => [
        { coord: [m.i, series[m.i].price_nav], symbol: 'circle', symbolSize: 4 },
        { coord: [m.i, series[m.i].price_nav], symbol: 'none', symbolOffset: [0, dyOf.get(`${m.side}-${m.i}`) ?? 0] },
      ])
    inst.setOption({ series: [{}, { markPoint: { data: order.map(mk) }, markLine: { data: leaders } }] })
  }, [simOption, data, simChartWidth])

  const cs = data?.config_sheet
  const suit = data?.suitability
  const sim = data?.simulation?.metrics
  const extreme = data?.extreme
  const anchorCmp = data?.anchor_comparison || data?.window_meta?.anchor_comparison

  const sheetText: string = (() => {
    if (!cs?.copy_text) return ''
    let text = String(cs.copy_text)
      .replaceAll('ETF网格研究看板', 'ETF网格罗盘')
      .replaceAll('95后小韩', 'ETF网格罗盘')
      .replaceAll('格研', 'ETF网格罗盘')
    const name = String(data?.name || '').trim()
    const code = String(data?.thscode || '').trim()
    const ident = name && code && name !== code ? `标的：${name}（${code}）` : name ? `标的：${name}` : code ? `标的：${code}` : ''
    if (ident && !text.includes(ident) && !(code && text.includes(code))) {
      const nl = text.indexOf('\n')
      text = nl >= 0 ? text.slice(0, nl + 1) + ident + '\n' + text.slice(nl + 1) : text + '\n' + ident
    }
    return text
  })()

  const copySheet = async () => {
    if (!sheetText) return
    const r = await copyText(sheetText)
    setCopied(r.ok ? 'ok' : 'fail')
    if (r.ok) setTimeout(() => setCopied('idle'), 1600)
  }

  const copyDelivery = async () => {
    if (!data?.delivery?.copy_tsv) return
    const r = await copyText(data.delivery.copy_tsv)
    setCopiedDelivery(r.ok ? 'ok' : 'fail')
    if (r.ok) setTimeout(() => setCopiedDelivery('idle'), 1600)
  }

  const scoreColor =
    (suit?.score_100 ?? 0) >= 80 ? 'from-emerald-400 to-teal-500' : (suit?.score_100 ?? 0) >= 60 ? 'from-orange-400 to-amber-500' : 'from-stone-300 to-stone-400'

  return (
    <div className="space-y-4 max-w-[720px] mx-auto">
      <section className="xh-card p-4">
        <div className="flex flex-wrap gap-2 items-end">
          <div className="flex-1 min-w-[140px]">
            <label className="xh-label">ETF 代码</label>
            <input className="xh-input" value={code} onChange={(e) => setCode(e.target.value)} placeholder="输入 6 位代码，如 159915" />
          </div>
          <div>
            <label className="xh-label">模式</label>
            <select
              className="xh-input"
              value={mode}
              onChange={(e) => {
                const m = e.target.value as Mode
                syncUrl(m, DEFAULT_WINDOW[m])
              }}
            >
              <option value="daily">日线稳健版</option>
              <option value="intraday">分时高频版</option>
            </select>
          </div>
          <div>
            <label className="xh-label">回测窗口</label>
            <select className="xh-input" value={windowDays} onChange={(e) => syncUrl(mode, Number(e.target.value))}>
              {mode === 'daily' ? (
                <>
                  <option value={30}>30天</option>
                  <option value={90}>90天</option>
                  <option value={365}>365天</option>
                </>
              ) : (
                <>
                  <option value={7}>7天</option>
                  <option value={15}>15天</option>
                  <option value={20}>20天</option>
                </>
              )}
            </select>
          </div>
          <div>
            <label className="xh-label">可用资金</label>
            <input className="xh-input" value={availableCash} onChange={(e) => setAvailableCash(e.target.value)} />
          </div>
          <div>
            <label className="xh-label">当前持仓(股)</label>
            <input className="xh-input" value={holdings} onChange={(e) => setHoldings(e.target.value)} />
          </div>
          <button className="xh-btn" disabled={loading} onClick={() => load({ force: true })}>
            {loading ? '计算中…' : '生成方案'}
          </button>
          <UpdatedAt data={data} />
          <Link to={homeHref(mode, windowDays)} className="text-[13px] text-orange-600 font-semibold py-2">
            ← 返回榜单
          </Link>
        </div>
        {error && <div className="mt-2 text-sm text-red-600">{error}</div>}
        {data?.intraday_note && <p className="mt-2 text-[12px] text-amber-800 bg-amber-50 border border-amber-100 rounded-lg px-3 py-2">{data.intraday_note}</p>}
      </section>

      {data && (
        <>
          {/* 适用性评测 */}
          <section className="xh-card overflow-hidden">
            <div className="bg-gradient-to-r from-orange-500 to-rose-500 px-4 py-2.5 text-white text-[13px] font-semibold flex items-center justify-between">
              <span>网格适用性评测</span>
              <span className="text-orange-100 text-[11px]">{data.is_synthetic ? '示例数据' : '扶摇真实数据'}</span>
            </div>
            <div className="p-4 flex gap-4 items-start">
              <div className={`shrink-0 w-[88px] h-[88px] rounded-full bg-gradient-to-br ${scoreColor} p-[3px] shadow-lg shadow-orange-200/50`}>
                <div className="w-full h-full rounded-full bg-white flex flex-col items-center justify-center">
                  <div className="text-[34px] font-black leading-none text-stone-900 tracking-tight">{suit?.score_100 ?? '—'}</div>
                  <div className="text-[10px] text-stone-500 mt-1">研究评分</div>
                </div>
              </div>
              <div className="min-w-0 flex-1">
                <div className="text-[18px] font-extrabold text-stone-900">
                  {data.name}
                  <span className="ml-2 text-[13px] font-medium text-stone-400">{data.thscode}</span>
                </div>
                <div className="inline-flex mt-1 text-[13px] font-bold text-orange-700 bg-orange-50 border border-orange-100 rounded-full px-2.5 py-0.5">
                  {suit?.label}
                </div>
                <p className="text-[13px] text-stone-600 mt-2 leading-relaxed">
                  <span className="font-semibold text-stone-800">回测分析：</span>
                  {data.backtest_blurb}
                </p>
                {suit?.framing && <p className="text-[11px] text-stone-400 mt-1.5 leading-relaxed">{suit.framing}</p>}
                <div className="mt-2 text-[11px] text-stone-500">
                  {data.mode_label}
                  {data.window_meta?.selection_rule ? ' · 选参：窗口内超额 Alpha 最高' : ''}
                  {data.settlement ? ` · 交收 ${data.settlement}` : ''}
                  {data.window_meta?.search_space
                    ? ` · 步长搜索 ${(data.window_meta.search_space.step_min * 100).toFixed(1)}%~${(data.window_meta.search_space.step_max * 100).toFixed(1)}%`
                    : ''}
                </div>
                {data.window_meta?.search_boundary_note && (
                  <p className="text-[11px] text-amber-700 mt-1 leading-relaxed">{data.window_meta.search_boundary_note}</p>
                )}
              </div>
            </div>
            {!!suit?.components?.length && (
              <div className="px-4 pb-4 grid grid-cols-2 sm:grid-cols-3 gap-2">
                {suit.components.map((c: any) => (
                  <div key={c.key} className="rounded-xl bg-stone-50 border border-stone-100 px-2.5 py-2">
                    <div className="text-[11px] text-stone-500 truncate">{c.label}</div>
                    <div className="text-[15px] font-bold text-stone-800">
                      {c.score == null ? '—' : Math.round(c.score * 100)}
                      <span className="text-[11px] font-normal text-stone-400"> · 权 {(c.weight * 100).toFixed(0)}%</span>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </section>

          {/* 资金分仓 */}
          <section className="xh-card p-4">
            <h2 className="text-[16px] font-bold text-stone-900">资金分仓建议 / 操作建议</h2>
            <p className="text-[14px] text-stone-700 mt-2 leading-relaxed">{data.allocation?.advice}</p>
            <div className="mt-3 flex flex-wrap gap-2">
              <span className="badge ok">建议仓位倾向：{data.allocation?.suggested_position_hint}</span>
              {data.allocation?.quantity_per_grid != null && (
                <span className="badge info">每笔约 {data.allocation.quantity_per_grid} 份</span>
              )}
              <span className="badge">研究预算 {Number(data.allocation?.budget || 0).toLocaleString()} 元</span>
            </div>
            <p className="text-[11px] text-stone-400 mt-2">{data.allocation?.chip?.limitation}</p>
          </section>

          {/* 收益模拟 */}
          <section className="xh-card p-4">
            <div className="flex items-center justify-between gap-2">
              <h2 className="text-[16px] font-bold text-stone-900">收益模拟</h2>
              <span className="text-[11px] text-stone-400">
                {data.simulation?.test_start} ~ {data.simulation?.test_end}
              </span>
            </div>
            {sim && (
              <div className="grid grid-cols-2 gap-2.5 mt-3">
                <div className="xh-metric">
                  <div className="k">网格收益 ROIC</div>
                  <div className="v text-emerald-600">{pct(sim.roic)}</div>
                </div>
                <div className="xh-metric">
                  <div className="k">满仓躺平（基准）</div>
                  <div className="v text-stone-800">{pct(sim.benchmark_return)}</div>
                </div>
                <div className="xh-metric">
                  <div className="k">全账户收益</div>
                  <div className="v text-stone-800">{pct(sim.full_account_return)}</div>
                </div>
                <div className="xh-metric">
                  <div className="k">超额 Alpha</div>
                  <div className="v text-orange-600">{pct(sim.alpha)}</div>
                </div>
                <div className="xh-metric">
                  <div className="k">资金利用率</div>
                  <div className="v">{pct(sim.capital_utilization)}</div>
                </div>
                <div className="xh-metric">
                  <div className="k">胜率</div>
                  <div className="v">{pct(sim.win_rate)}</div>
                </div>
              </div>
            )}
            <div className="mt-3 overflow-x-auto">
              <div ref={simChartWrap} style={{ minWidth: 640 }}>
                {simOption && <ReactECharts ref={simChartRef} option={simOption} notMerge style={{ height: 270 }} />}
              </div>
            </div>
            <p className="mt-1 text-[11px] text-stone-400 sm:hidden">手机屏幕较窄，图表可以左右滑动查看买卖点</p>
            <p className="text-[11px] text-stone-400 mt-1">红线网格净值 · 蓝线股价（归一）· B/S 为回测成交</p>

            {anchorCmp && <AnchorComparison cmp={anchorCmp} />}
          </section>

          {/* 配置单 */}
          {cs && (
            <section className="xh-card overflow-hidden">
              <div className="px-4 py-3 border-b border-stone-100 flex items-center justify-between gap-2 bg-gradient-to-r from-orange-50 to-white">
                <div>
                  <h2 className="text-[16px] font-bold text-stone-900">优选网格配置单</h2>
                  <div className="text-[11px] text-orange-700 mt-0.5">{cs.framing}</div>
                </div>
                <button className="xh-btn" onClick={copySheet}>
                  {copied === 'ok' ? '已复制' : copied === 'fail' ? '复制失败' : '一键复制'}
                </button>
              </div>
              <div className="p-4 space-y-0">
                <SheetRow k="涨跌类型" v={cs.price_type} />
                <SheetRow
                  k="波段基准价"
                  v={`${cs.anchor_price}（回测窗 ${cs.anchor_label ?? cs.anchor_date} 的价格波动中枢）`}
                />
                {anchorCmp?.first_open_anchor && (
                  <SheetRow
                    k="首日开盘锚点"
                    v={
                      anchorCmp.first_open_anchor.ok
                        ? `锚点 ${anchorCmp.first_open_anchor.anchor_price}（回测段首根 K 线 ${anchorCmp.first_open_anchor.anchor_date ?? ''} 开盘价）· 超额 Alpha ${pct(anchorCmp.first_open_anchor.alpha)} · 买入 ${stepPct(anchorCmp.first_open_anchor.buy_delta)} / 卖出 ${stepPct(anchorCmp.first_open_anchor.sell_delta)} · 切分 ${anchorCmp.first_open_anchor.fund_slices ?? '—'} 笔（仅对照，配置单仍按中枢锚点）`
                        : `对照不可用：${anchorCmp.first_open_anchor.reason || '—'}`
                    }
                  />
                )}
                <SheetRow
                  k="网格步长"
                  v={`买入 ${cs.grid_step.buy_pct}%　卖出 ${cs.grid_step.sell_pct}%`}
                  emphasis
                />
                <div className="flex gap-3 py-2.5 border-b border-stone-100 items-center">
                  <div className="w-[108px] shrink-0 text-[13px] text-stone-500">非对称网格</div>
                  <label className="flex items-center gap-2 text-[14px] font-semibold text-stone-800">
                    <input
                      type="checkbox"
                      checked={asymmetric}
                      onChange={(e) => setAsymmetric(e.target.checked)}
                    />
                    {asymmetric ? '已开启（按相对中枢调整买卖步长）' : '关闭（对称）'}
                    <button type="button" className="ml-2 text-[12px] text-orange-600 xh-tap" onClick={() => load()}>
                      应用
                    </button>
                  </label>
                </div>
                <SheetRow k="下一次买入价" v={cs.next_buy_price != null ? `< ${cs.next_buy_price}` : '—'} />
                <SheetRow k="下一次卖出价" v={cs.next_sell_price != null ? `> ${cs.next_sell_price}` : '—'} />
                <SheetRow k="当前股价" v={`${cs.current_price}（${cs.current_price_date}）`} />
                <SheetRow k="建仓提示" v={cs.entry_label} />
                <SheetRow k="每次买卖数量" v={`${cs.quantity_per_grid} 份 · 约切分 ${cs.fund_slices} 笔`} emphasis />
                <SheetRow k="建议初始底仓" v={`${cs.suggested_initial_inventory} 份`} />
                <SheetRow
                  k="价格波动区间"
                  v={`${cs.price_band.band_low} ~ ${cs.price_band.band_high}`}
                />
              </div>
              {copied === 'fail' && sheetText && (
                <div className="px-4 pb-3">
                  <div className="text-[12px] text-rose-600 font-semibold mb-1">{COPY_FAIL_HINT}</div>
                  <textarea
                    readOnly
                    className="xh-input text-[12px] font-mono"
                    rows={8}
                    value={sheetText}
                    onFocus={(e) => e.currentTarget.select()}
                  />
                </div>
              )}
              <p className="px-4 pb-3 text-[11px] text-stone-400 leading-relaxed">
                {cs.anchor_note} {cs.price_band.note}
              </p>
            </section>
          )}

          {/* 极端行情 */}
          {extreme && (
            <section className="xh-card p-4">
              <h2 className="text-[16px] font-bold text-stone-900">极端行情测算</h2>
              <p className="text-[12px] text-stone-500 mt-1">
                {extreme.assumption || '以约 10 万资金、50% 底仓、资金切分约 6 笔测算'} · {extreme.disclaimer}
              </p>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 mt-3">
                <div className="rounded-2xl border border-rose-100 bg-gradient-to-b from-rose-50 to-white p-3.5">
                  <div className="text-[13px] font-bold text-rose-600">单边上涨 · 卖出至清仓</div>
                  <div className="text-[28px] font-black tracking-tight text-stone-900 mt-1">{extreme.up.clear_price}</div>
                  <div className="text-[11px] text-stone-500">清仓价</div>
                  <div className="mt-2 text-[13px] text-stone-700">
                    账户 {pct(extreme.up.account_return)} · ROIC {pct(extreme.up.roic)}
                  </div>
                  <div className="text-[11px] text-stone-500 mt-1">{extreme.up.note}</div>
                </div>
                <div className="rounded-2xl border border-sky-100 bg-gradient-to-b from-sky-50 to-white p-3.5">
                  <div className="text-[13px] font-bold text-sky-600">单边下跌 · 买入至满仓</div>
                  <div className="text-[28px] font-black tracking-tight text-stone-900 mt-1">{extreme.down.full_price}</div>
                  <div className="text-[11px] text-stone-500">满仓价</div>
                  <div className="mt-2 text-[13px] text-stone-700">
                    账户 {pct(extreme.down.account_return)} · ROIC {pct(extreme.down.roic)}
                  </div>
                  <div className="text-[11px] text-stone-500 mt-1">{extreme.down.note}</div>
                </div>
              </div>
              <div className="mt-4 relative pt-1 pb-6">
                <div className="h-2.5 rounded-full bg-gradient-to-r from-sky-400 via-amber-200 to-rose-400" />
                <div className="absolute inset-x-0 top-5 flex justify-between text-[10px] text-stone-500">
                  <span>满仓 {extreme.bar.full_price}</span>
                  <span>基准 {num(extreme.bar.anchor, 3)}</span>
                  <span>清仓 {extreme.bar.clear_price}</span>
                </div>
              </div>
            </section>
          )}

          {/* 手动步长 */}
          <section className="xh-card p-4">
            <h2 className="text-[16px] font-bold text-stone-900">手动步长测算</h2>
            <p className="text-[12px] text-stone-500 mt-1">自己设买卖步长；分仓笔数可留空由系统切分数对比。对比看 ROIC / 账户收益 / 超额 Alpha。</p>
            <div className="grid grid-cols-3 gap-2 mt-3">
              <div>
                <label className="xh-label">买入步长 %</label>
                <input className="xh-input" value={buyPct} onChange={(e) => setBuyPct(e.target.value)} />
              </div>
              <div>
                <label className="xh-label">卖出步长 %</label>
                <input className="xh-input" value={sellPct} onChange={(e) => setSellPct(e.target.value)} />
              </div>
              <div>
                <label className="xh-label">切分笔数</label>
                <input className="xh-input" value={slices} onChange={(e) => setSlices(e.target.value)} />
              </div>
            </div>
            <button className="xh-btn mt-3" disabled={loading} onClick={() => load({ manual: true })}>
              对比测算
            </button>
            {data.manual_step?.ok && data.manual_step.manual && (
              <div className="overflow-x-auto mt-3">
                <table className="xh-table">
                  <thead>
                    <tr>
                      <th></th>
                      <th>系统</th>
                      <th>手动</th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr>
                      <td>步长</td>
                      <td>
                        {data.manual_step.system.buy_pct}% / {data.manual_step.system.sell_pct}%
                      </td>
                      <td>
                        {data.manual_step.manual.buy_pct}% / {data.manual_step.manual.sell_pct}%
                      </td>
                    </tr>
                    <tr>
                      <td>ROIC</td>
                      <td>{pct(data.manual_step.system.metrics.roic)}</td>
                      <td>{pct(data.manual_step.manual.metrics.roic)}</td>
                    </tr>
                    <tr>
                      <td>全账户</td>
                      <td>{pct(data.manual_step.system.metrics.full_account_return)}</td>
                      <td>{pct(data.manual_step.manual.metrics.full_account_return)}</td>
                    </tr>
                    <tr>
                      <td>超额 Alpha</td>
                      <td>{pct(data.manual_step.system.metrics.alpha)}</td>
                      <td>{pct(data.manual_step.manual.metrics.alpha)}</td>
                    </tr>
                    <tr>
                      <td>交易次数</td>
                      <td>{data.manual_step.system.trade_count}</td>
                      <td>{data.manual_step.manual.trade_count}</td>
                    </tr>
                    <tr>
                      <td>资金利用率</td>
                      <td>{pct(data.manual_step.system.metrics.capital_utilization)}</td>
                      <td>{pct(data.manual_step.manual.metrics.capital_utilization)}</td>
                    </tr>
                  </tbody>
                </table>
              </div>
            )}
            {data.manual_step && data.manual_step.ok === false && (
              <div className="text-sm text-red-600 mt-2">{data.manual_step.reason}</div>
            )}
          </section>

          {/* 交割单 */}
          <section className="xh-card p-4">
            <div className="flex items-center justify-between gap-2">
              <h2 className="text-[16px] font-bold text-stone-900">交割单</h2>
              <button className="xh-btn-ghost" onClick={copyDelivery}>
                {copiedDelivery === 'ok' ? '已复制' : copiedDelivery === 'fail' ? '复制失败' : '复制到 Excel'}
              </button>
            </div>
            {copiedDelivery === 'fail' && data.delivery?.copy_tsv && (
              <div className="mt-3">
                <div className="text-[12px] text-rose-600 font-semibold mb-1">{COPY_FAIL_HINT}（可粘贴到 Excel）</div>
                <textarea
                  readOnly
                  className="xh-input text-[12px] font-mono whitespace-pre"
                  rows={6}
                  value={data.delivery.copy_tsv}
                  onFocus={(e) => e.currentTarget.select()}
                />
              </div>
            )}
            <div className="xh-scroll-hint sm:hidden">← 左右滑动查看更多 →</div>
            <div className="overflow-x-auto mt-3">
              <table className="xh-table xh-delivery-table">
                <thead>
                  <tr>
                    <th className="xh-sticky-col">日期</th>
                    <th>方向</th>
                    <th>成交价</th>
                    <th>股数</th>
                    <th>持仓(成交后)</th>
                    <th>利用率</th>
                    <th>ROIC</th>
                    <th>全账户</th>
                    <th>基准</th>
                    <th>年化</th>
                  </tr>
                </thead>
                <tbody>
                  {(data.delivery?.rows || []).slice(0, 80).map((r: any, i: number) => (
                    <tr key={`${r.date}-${i}`}>
                      <td className="whitespace-nowrap xh-sticky-col">{r.date}</td>
                      <td className={r.side_key === 'buy' ? 'text-emerald-600 font-semibold' : 'text-rose-600 font-semibold'}>
                        {r.side}
                      </td>
                      <td>{r.price}</td>
                      <td>{r.qty}</td>
                      <td>{r.position_qty}</td>
                      <td>{pct(r.capital_utilization)}</td>
                      <td>{pct(r.roic)}</td>
                      <td>{pct(r.full_account_return)}</td>
                      <td>{pct(r.benchmark_return)}</td>
                      <td>{pct(r.annualized_return)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {!data.delivery?.rows?.length && (
              <div className="text-sm text-stone-400 mt-2">窗口内无网格成交（或仅有初始底仓）。</div>
            )}
            {data.delivery?.definitions && (
              <div className="mt-2 space-y-0.5 text-[11px] text-stone-400 leading-relaxed">
                {Object.values(data.delivery.definitions).map((t: any, i: number) => (
                  <div key={i}>· {t}</div>
                ))}
              </div>
            )}
          </section>

          <p className="text-[11px] text-stone-400 px-1 pb-2 leading-relaxed">{data.disclaimer}</p>
        </>
      )}
    </div>
  )
}

function SheetRow({ k, v, emphasis }: { k: string; v: string; emphasis?: boolean }) {
  return (
    <div className={`flex gap-3 py-2.5 border-b border-stone-100 last:border-0 ${emphasis ? 'bg-orange-50/50 -mx-4 px-4' : ''}`}>
      <div className="w-[108px] shrink-0 text-[13px] text-stone-500">{k}</div>
      <div className={`text-[14px] text-stone-900 ${emphasis ? 'font-bold' : 'font-semibold'}`}>{v}</div>
    </div>
  )
}

function stepPct(v: number | null | undefined) {
  if (v == null || Number.isNaN(v)) return '—'
  return `${(v * 100).toFixed(1)}%`
}

/** 中枢锚点（主口径） vs 首日开盘锚点（对照）并排 */
function AnchorComparison({ cmp }: { cmp: any }) {
  const c = cmp?.center_anchor
  const f = cmp?.first_open_anchor
  const gap = cmp?.alpha_gap_center_minus_first_open
  const cell = (side: any, main: boolean) => (
    <div className={`rounded-2xl border p-3.5 ${main ? 'border-orange-100 bg-gradient-to-b from-orange-50 to-white' : 'border-stone-200 bg-stone-50/60'}`}>
      <div className="flex items-center justify-between gap-2">
        <div className={`text-[13px] font-bold ${main ? 'text-orange-700' : 'text-stone-700'}`}>{side?.label || (main ? '中枢锚点（手册口径）' : '首日开盘锚点')}</div>
        <span className={`text-[10px] px-1.5 py-0.5 rounded-full font-semibold ${main ? 'bg-orange-100 text-orange-700' : 'bg-stone-200 text-stone-600'}`}>
          {main ? '主口径' : '对照'}
        </span>
      </div>
      {side?.ok ? (
        <>
          <div className="text-[11px] text-stone-500 mt-2">超额 Alpha</div>
          <div className={`text-[26px] font-black tracking-tight ${main ? 'text-orange-600' : 'text-stone-800'}`}>{pct(side.alpha)}</div>
          <div className="mt-2 text-[12px] text-stone-600 leading-relaxed">
            {main ? '中枢' : '锚点'} {side.anchor_price ?? '—'}
            {side.anchor_date ? `（回测段首根 K 线 ${side.anchor_date} 开盘价）` : main ? '（整个回测窗的价格波动中枢）' : ''}
            <br />
            买入 {stepPct(side.buy_delta)} · 卖出 {stepPct(side.sell_delta)} · 切分 {side.fund_slices ?? '—'} 笔
          </div>
        </>
      ) : (
        <div className="text-[12px] text-stone-500 mt-2">对照不可用：{side?.reason || '—'}</div>
      )}
    </div>
  )
  return (
    <div className="mt-4 pt-3 border-t border-stone-100">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="text-[14px] font-bold text-stone-800">锚点对照：中枢锚点 vs 首日开盘锚点</div>
        {gap != null && (
          <span className="text-[12px] text-stone-500">
            中枢 − 首日开盘 = {gap >= 0 ? '+' : ''}
            {(gap * 100).toFixed(2)} 个百分点
          </span>
        )}
      </div>
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 mt-2.5">
        {cell(c, true)}
        {cell(f, false)}
      </div>
      {cmp?.note && <p className="text-[11px] text-stone-400 mt-2 leading-relaxed">{cmp.note}</p>}
    </div>
  )
}
