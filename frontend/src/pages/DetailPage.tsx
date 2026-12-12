import { useEffect, useMemo, useRef, useState } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { copyText, COPY_FAIL_HINT } from '@/lib/clipboard'
import { DEFAULT_WINDOW, homeHref, parseMode, parseWindow, type Mode } from '@/lib/modeUrl'
import { axisDateLabel, dateOnly } from '@/lib/dateLabel'
import ReactECharts from 'echarts-for-react'
import { fetchProductDetail, pct, num } from '@/lib/productApi'
import { isInBandLow } from '@/lib/utils'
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
  const [inputError, setInputError] = useState<string | null>(null)
  const [manualError, setManualError] = useState<string | null>(null)
  const [holdingsResetNote, setHoldingsResetNote] = useState<string | null>(null)
  const navigate = useNavigate()
  // 搜索新代码成功后会同步网址（/detail/:code）；跳过由此触发的那一次自动重算
  const skipParamLoad = useRef<string | null>(null)
  const bareCode = (c: string | undefined | null) => String(c || '').trim().toUpperCase().split('.')[0]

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
    setError(null)
    setInputError(null)
    if (opts?.manual) setManualError(null)
    const reqCode = (opts?.code ?? code).trim().toUpperCase()
    if (!/^\d{6}(\.(SH|SZ))?$/.test(reqCode)) {
      setInputError('请输入 6 位 ETF 代码，可带市场后缀（如 510300 或 510300.SH）。')
      return
    }
    // 输入校验：不再把 0 当 10 万、不再吞掉负数
    const cashStr = availableCash.trim()
    const cashNum = cashStr === '' ? null : Number(cashStr)
    if (cashNum !== null && (!Number.isFinite(cashNum) || cashNum <= 0)) {
      setInputError('可用资金必须大于 0 元（例如 100000）；不填则按默认 10 万元测算。')
      return
    }
    // 换了标的：上一只的持仓份数不适用，自动清零
    const switched = !!data?.thscode && bareCode(data.thscode) !== bareCode(reqCode)
    let holdStr = holdings.trim()
    if (switched && holdStr !== '' && holdStr !== '0') {
      holdStr = '0'
      setHoldings('0')
      setHoldingsResetNote(`已切换到 ${reqCode}，上一只 ETF 的当前持仓已重置为 0（如有该标的持仓请重新填写）。`)
    } else if (switched) {
      setHoldingsResetNote(null)
    }
    const holdNum = holdStr === '' ? null : Number(holdStr)
    if (holdNum !== null && (!Number.isFinite(holdNum) || holdNum < 0 || !Number.isInteger(holdNum))) {
      setInputError('当前持仓需填 0 或正整数份数（没有持仓填 0），不能为负数或小数。')
      return
    }
    let manualBody: any = null
    if (opts?.manual) {
      const b = Number(buyPct)
      const s = Number(sellPct)
      const bad = (v: number) => !Number.isFinite(v) || v < 0.2 || v > 30
      if (buyPct.trim() === '' || sellPct.trim() === '' || bad(b) || bad(s)) {
        setManualError('买入 / 卖出步长需在 0.2% ~ 30% 之间（填数字即可，例如 3 表示 3%）。')
        return
      }
      manualBody = { manual_buy_pct: b, manual_sell_pct: s }
      if (slices.trim() !== '') {
        const n = Number(slices)
        if (!Number.isInteger(n) || n < 2 || n > 60) {
          setManualError('切分笔数需填 2 ~ 60 的整数（上下各至少 1 格）；留空则用系统切分笔数。')
          return
        }
        manualBody.manual_slices = n
      }
    }
    setLoading(true)
    try {
      const body: any = {
        thscode: reqCode,
        window_days: opts?.windowDays ?? windowDays,
        use_synthetic: useSynthetic,
        mode: opts?.mode ?? mode,
        asymmetric,
        minute_scale: 5,
        force_refresh: !!opts?.force,
        available_cash: cashNum,
        current_holdings: holdNum,
      }
      if (manualBody) Object.assign(body, manualBody)
      const r = await fetchProductDetail(body)
      if (!r.ok) {
        // 失败时不再挂着上一只 ETF 的评测卡片
        setData(null)
        throw new Error(r.error || '加载失败')
      }
      setData(r)
      if (r.thscode) {
        setCode(String(r.thscode))
        // 同步网址：/detail/{code}?mode=…&w=…
        if (String(r.thscode) !== paramCode) {
          skipParamLoad.current = String(r.thscode)
          const q = new URLSearchParams(sp)
          q.set('mode', opts?.mode ?? mode)
          q.set('w', String(opts?.windowDays ?? windowDays))
          navigate(`/detail/${encodeURIComponent(String(r.thscode))}?${q.toString()}`, { replace: true })
        }
      }
      if (opts?.manual && r.manual_step && r.manual_step.ok === false) setManualError(r.manual_step.reason || '手动测算失败')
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
    if (skipParamLoad.current && paramCode === skipParamLoad.current) {
      skipParamLoad.current = null
      return
    }
    load({ code: paramCode || code })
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
    // 按 K 线归集成交：同一根 K 线上同方向多笔合并为一个标记，旁边用小数字写笔数（如 B3）
    type BarFills = { buy: any[]; sell: any[]; label: string }
    const byBar = new Map<number, BarFills>()
    fills.forEach((f: any, fi: number) => {
      const i = idx(f, fi)
      if (i < 0) return
      if (!byBar.has(i)) byBar.set(i, { buy: [], sell: [], label: deliveryAligned ? String(drows[fi].date) : String(series[i].date) })
      const g = byBar.get(i)!
      if (f.side === 'buy') g.buy.push(f)
      else if (f.side === 'sell') g.sell.push(f)
    })
    // 标记直接贴在对应 K 线的股价点上，不为避让挪开：
    // 只有一侧成交时，标记中心就在股价点上；同一根既买又卖时，S 紧贴股价点上方、B 紧贴下方。
    const SIZE = 15
    const HALF = SIZE / 2 + 1
    const mk = (i: number, side: 'buy' | 'sell', n: number, both: boolean) => ({
      coord: [i, series[i].price_nav],
      side,
      n,
      symbolOffset: both ? [0, side === 'buy' ? HALF : -HALF] : [0, 0],
      itemStyle: { color: side === 'buy' ? '#059669' : '#e11d48', borderColor: '#fff', borderWidth: 1 },
    })
    const marks: any[] = []
    Array.from(byBar.keys())
      .sort((a, b) => a - b)
      .forEach((i) => {
        const g = byBar.get(i)!
        const both = g.buy.length > 0 && g.sell.length > 0
        if (g.sell.length) marks.push(mk(i, 'sell', g.sell.length, both))
        if (g.buy.length) marks.push(mk(i, 'buy', g.buy.length, both))
      })

    const sideText = (f: any) =>
      f.reason === 'init' ? '买入(初始底仓)' : f.side === 'buy' ? '买入' : '卖出'
    const sideColor = (f: any) => (f.side === 'buy' ? '#059669' : '#e11d48')
    const fillLines = (i: number) => {
      const g = byBar.get(i)
      if (!g) return ''
      const all = [...g.buy, ...g.sell]
      const head = `<div style="margin-top:4px;font-weight:600">本根 K 线成交 ${all.length} 笔${
        g.buy.length ? `（买入 ${g.buy.length}` : '（'}${g.buy.length && g.sell.length ? '，' : ''}${
        g.sell.length ? `卖出 ${g.sell.length}` : ''
      }）</div>`
      const rows = all
        .map(
          (f: any) =>
            `<div><span style="color:${sideColor(f)};font-weight:600">${sideText(f)}</span>　成交价 ${f.price}　数量 ${Number(
              f.qty,
            ).toLocaleString()} 份</div>`,
        )
        .join('')
      return head + rows
    }

    const zoomed = series.length > 160
    const ZOOM_BARS = 40

    return {
      tooltip: {
        trigger: 'axis',
        triggerOn: 'mousemove|click',
        confine: true,
        // 浮动提示框在左右滑动的宽图里容易被滑动区域裁掉（手机上尤其明显），
        // 这里只保留竖向指示线，成交明细统一显示在图下方的明细栏里。
        showContent: false,
        // 挂到 body：图表比屏幕宽、外层可左右滑动时，提示框不会被滚动容器裁掉（手机上尤其明显）

        textStyle: { fontSize: 11 },
        formatter: (params: any) => {
          const arr = Array.isArray(params) ? params : [params]
          if (!arr.length) return ''
          const i = arr[0].dataIndex
          const g = byBar.get(i)
          const title = g ? g.label.replace('T', ' ').slice(0, 16) : String(arr[0].axisValueLabel ?? arr[0].name ?? '')
          const lines = arr
            .filter((p: any) => p.seriesType === 'line')
            .map((p: any) => `${p.marker}${p.seriesName}：${p.value == null ? '—' : Number(p.value).toFixed(4)}`)
          return [`<div style="font-weight:600">${title}</div>`, ...lines, fillLines(i)].join('')
        },
      },
      legend: { data: ['网格净值', '股价'], top: 0, textStyle: { color: '#78716c', fontSize: 11 } },
      grid: { left: 44, right: 16, top: 36, bottom: zoomed ? 62 : 28 },
      // 分时窗口有几百根 K 线：整图按每根 K 线留足标记宽度会宽到上万像素，改为在图内放大一段时间并用滑块左右拖动。
      // 放大后相邻 K 线拉开，标记仍贴在各自的股价点上。
      ...(zoomed
        ? {
            dataZoom: [
              {
                type: 'inside',
                xAxisIndex: 0,
                startValue: 0,
                endValue: ZOOM_BARS - 1,
                zoomOnMouseWheel: false,
                moveOnMouseWheel: false,
                moveOnMouseMove: true,
              },
              {
                type: 'slider',
                xAxisIndex: 0,
                startValue: 0,
                endValue: ZOOM_BARS - 1,
                height: 18,
                bottom: 8,
                brushSelect: false,
                showDetail: false,
              },
            ],
          }
        : {}),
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
            symbolSize: SIZE,
            data: marks,
            label: {
              color: '#fff',
              fontSize: 9,
              fontWeight: 700,
              formatter: (p: any) => {
                const d = p.data || {}
                const letter = d.side === 'buy' ? 'B' : 'S'
                return d.n > 1 ? `${letter}{c|${d.n}}` : letter
              },
              rich: { c: { color: '#fff', fontSize: 7, fontWeight: 700, padding: [0, 0, 4, 0] } },
            },
            emphasis: { scale: 1.25 },
          },
        },
      ],
    }
  }, [data])

  // 图的宽度：每根 K 线至少留出约一个标记的宽度，标记密时整张图加宽、左右滑动查看，
  // 这样相邻 K 线的标记也不会互相压住，且每个标记都留在自己的股价点上。
  // 图下方的成交明细：鼠标移到 / 点一下某根 K 线时，列出该根 K 线每一笔成交（手机上提示框可能被滑动区域挡住，这里始终能看到）
  const [pickedBar, setPickedBar] = useState<number | null>(null)
  useEffect(() => {
    setPickedBar(null)
  }, [data])
  const barFills = useMemo(() => {
    const series = data?.simulation?.equity_series || []
    const fills: any[] = data?.simulation?.fills || []
    const drows: any[] = data?.delivery?.rows || []
    const m = new Map<number, { label: string; items: any[] }>()
    if (!series.length) return m
    const keys = series.map((e: any) => String(e.date).replace('T', ' ').slice(0, 16))
    const aligned =
      drows.length === fills.length &&
      fills.every((f: any, i: number) => {
        const r = drows[i]
        return r && r.side_key === f.side && Number(r.qty) === Number(f.qty) && Math.abs(Number(r.price) - Number(f.price)) < 1e-9
      })
    fills.forEach((f: any, fi: number) => {
      let i = -1
      const bi = f?.bar_index
      if (typeof bi === 'number' && Number.isInteger(bi) && bi >= 0 && bi < series.length) i = bi
      else if (aligned) i = keys.indexOf(String(drows[fi].date).replace('T', ' ').slice(0, 16))
      if (i < 0) {
        const d = String(f?.date ?? '')
        i = series.findIndex((e: any) => e.date === d)
        if (i < 0) i = series.findIndex((e: any) => dateOnly(e.date) === dateOnly(d))
      }
      if (i < 0) return
      if (!m.has(i)) {
        const raw = aligned ? String(drows[fi].date) : String(series[i].date)
        m.set(i, { label: raw.replace('T', ' ').slice(0, 16), items: [] })
      }
      m.get(i)!.items.push(f)
    })
    m.forEach((g) => g.items.sort((a: any, b: any) => (a.side === b.side ? 0 : a.side === 'buy' ? -1 : 1)))
    return m
  }, [data])
  const simEvents = useMemo(
    () => ({
      updateAxisPointer: (e: any) => {
        const ax = e?.axesInfo?.[0]
        if (ax && typeof ax.value === 'number') setPickedBar(ax.value)
      },
      click: (prm: any) => {
        if (prm?.componentType === 'markPoint' && Array.isArray(prm?.data?.coord)) setPickedBar(prm.data.coord[0])
        else if (typeof prm?.dataIndex === 'number') setPickedBar(prm.dataIndex)
      },
    }),
    [],
  )

  const simBarCount = data?.simulation?.equity_series?.length || 0
  const simChartZoomed = simBarCount > 160
  const simChartMinWidth = simChartZoomed ? 0 : Math.max(640, 60 + simBarCount * 17)

  const cs = data?.config_sheet
  const suit = data?.suitability
  const sim = data?.simulation?.metrics
  const inBandRatio: number | null = data?.in_band_ratio ?? sim?.in_band_ratio ?? null
  const idleRatio: number | null = data?.idle_cash_ratio ?? sim?.idle_cash_ratio ?? null
  const inBandFallback = !!data?.in_band_fallback
  const inBandWarning: string | null =
    inBandFallback || isInBandLow(inBandRatio)
      ? data?.in_band_warning?.text ||
        (inBandFallback
          ? '这个窗口走势偏单边，没有任何一组参数能让价格有一半以上的时间停在网格区间内，当前参数是兜底选择，窗口里大部分时间价格在网格之外。'
          : '价格有超过一半的时间在网格区间之外，这段时间网格基本不成交。')
      : null
  const extreme = data?.extreme
  const anchorCmp = data?.anchor_comparison || data?.window_meta?.anchor_comparison
  const gp = data?.grid_profit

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
            <input
              className="xh-input"
              value={code}
              onChange={(e) => setCode(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && !loading) load({ force: true })
              }}
              placeholder="输入 6 位代码，如 159915"
            />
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
            <input className="xh-input" inputMode="decimal" value={availableCash} onChange={(e) => setAvailableCash(e.target.value)} />
          </div>
          <div>
            <label className="xh-label">当前持仓(股)</label>
            <input className="xh-input" inputMode="numeric" value={holdings} onChange={(e) => { setHoldings(e.target.value); setHoldingsResetNote(null) }} />
          </div>
          <button className="xh-btn" disabled={loading} onClick={() => load({ force: true })}>
            {loading ? '计算中…' : '生成方案'}
          </button>
          <UpdatedAt data={data} />
          <Link to={homeHref(mode, windowDays)} className="text-[13px] text-orange-600 font-semibold py-2">
            ← 返回榜单
          </Link>
        </div>
        {inputError && <div className="mt-2 text-sm text-red-600 font-semibold" data-testid="input-error">{inputError}</div>}
        {error && <div className="mt-2 text-sm text-red-600" data-testid="load-error">{error}</div>}
        {holdingsResetNote && <div className="mt-2 text-[12px] text-amber-700">{holdingsResetNote}</div>}
        {data?.window_note && <p className="mt-2 text-[12px] text-stone-600">{data.window_note}</p>}
        {data?.intraday_note && <p className="mt-2 text-[12px] text-amber-800 bg-amber-50 border border-amber-100 rounded-lg px-3 py-2">{data.intraday_note}</p>}
      </section>

      {data && (
        <>
          {/* 适用性评测 */}
          <section className="xh-card overflow-hidden xh-sheet">
            <div className="bg-gradient-to-r from-orange-500 to-rose-500 px-4 py-2.5 text-white text-[13px] font-semibold flex items-center justify-between">
              <span>网格适用性评测</span>
              <span className="text-orange-100 text-[11px]">{data.is_synthetic ? '示例数据' : '真实行情数据'}</span>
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
                  {data.window_meta?.selection_rule ? ' · 选参：窗口内超额 Alpha 较高（ATR 定步长尺度，优先网内占比 ≥ 50%）' : ''}
                  {data.settlement ? ` · 交收 ${data.settlement}` : ''}
                  {data.window_meta?.search_space
                    ? ` · 步长搜索 ${(data.window_meta.search_space.step_min * 100).toFixed(1)}%~${(data.window_meta.search_space.step_max * 100).toFixed(1)}%`
                    : ''}
                  {data.window_meta?.atr_pct != null
                    ? ` · 窗前 ATR20 ${(Number(data.window_meta.atr_pct) * 100).toFixed(2)}%`
                    : ''}
                  {data.window_meta?.step_floor_override
                    ? ' · 步长由手续费下限决定（波动极低）'
                    : data.window_meta?.selected_k != null
                      ? ` · 约 ${Number(data.window_meta.selected_k).toFixed(2)}×ATR`
                      : ''}
                </div>
                {data.window_meta?.step_rationale && (
                  <p className="text-[11px] text-stone-500 mt-1 leading-relaxed">{data.window_meta.step_rationale}</p>
                )}
                {data.window_meta?.atr_note && (
                  <p className="text-[11px] text-stone-400 mt-0.5 leading-relaxed">{data.window_meta.atr_note}</p>
                )}
                {data.window_meta?.search_boundary_note && (
                  <p className="text-[11px] text-amber-700 mt-1 leading-relaxed">{data.window_meta.search_boundary_note}</p>
                )}
                {data.window_meta?.comparison_search_boundary_note && (
                  <p className="text-[11px] text-amber-700 mt-1 leading-relaxed">
                    中枢对照：{data.window_meta.comparison_search_boundary_note}
                  </p>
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
                <span className="badge info">
                  回测每笔约 {data.allocation.quantity_per_grid} 份
                  {cs?.quantity_per_grid != null && cs.quantity_per_grid !== data.allocation.quantity_per_grid
                    ? `（配置单按最新收盘价重算为 ${cs.quantity_per_grid} 份）`
                    : ''}
                </span>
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
            {inBandWarning && (
              <div
                className="mt-3 rounded-lg bg-amber-50 border border-amber-100 px-3 py-2 text-[12px] text-amber-800 leading-relaxed"
                data-testid="in-band-warning"
                role="note"
              >
                <span className="font-semibold">{inBandFallback ? '窗口单边走势明显：' : '网内时间不足一半：'}</span>
                {inBandWarning}
              </div>
            )}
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
                  <div className="k">峰值资金利用率</div>
                  <div className="v">{pct(sim.capital_utilization)}</div>
                </div>
                <div className="xh-metric">
                  <div className="k">跑赢满仓天数占比</div>
                  <div className="v">{pct(sim.win_rate)}</div>
                </div>
                <div className="xh-metric" data-testid="metric-static-base">
                  <div className="k">静态底仓收益</div>
                  <div className="v text-stone-800">{pct(sim.static_base_return)}</div>
                </div>
                <div className="xh-metric" data-testid="metric-in-band">
                  <div className="k">网内时间占比</div>
                  <div className={'v ' + (isInBandLow(inBandRatio) ? 'text-amber-600' : 'text-stone-800')}>{pct(inBandRatio, 1)}</div>
                  <div className="text-[10px] text-stone-400 leading-tight mt-0.5">收盘价在网格区间内的 K 线占比</div>
                </div>
                <div className="xh-metric" data-testid="metric-idle">
                  <div className="k">空仓时间占比</div>
                  <div className="v text-stone-800">{pct(idleRatio, 1)}</div>
                  <div className="text-[10px] text-stone-400 leading-tight mt-0.5">日终持仓为 0 的 K 线占比</div>
                </div>
                <div className="xh-metric" data-testid="metric-grid-net">
                  <div className="k">网格净贡献</div>
                  <div className={`v ${Number(sim.grid_net_contribution) >= 0 ? 'text-rose-600' : 'text-emerald-700'}`}>
                    {pct(sim.grid_net_contribution)}
                  </div>
                </div>
              </div>
            )}
            {sim && sim.grid_net_contribution != null && (
              <p className="mt-2 text-[12px] text-stone-600 leading-relaxed rounded-lg bg-stone-50 border border-stone-100 px-3 py-2" data-testid="alpha-split">
                超额 Alpha {pct(sim.alpha)} = 仓位效应 {pct(sim.holding_effect)}（网格平时不满仓：跌时少亏、涨时少赚）+ 网格净贡献{' '}
                {pct(sim.grid_net_contribution)}（相对同一份初始底仓静态持有，网格买卖本身多赚 / 少赚的部分）。
                基准与网格同一起跑线：首日开盘价买入，扣同一套佣金与每笔 1 跳滑点。「跑赢满仓天数占比」不是单笔交易胜率。
                {data.window_meta?.grid_cycles_min != null && (
                  <> 窗口内真正完成的「网格买入 → 卖出」闭环（两条路径较少者）{data.window_meta.grid_cycles_min} 次，卖出初始底仓不计入。</>
                )}
              </p>
            )}
            <div className="mt-3 overflow-x-auto">
              <div style={{ minWidth: simChartMinWidth }} data-testid="sim-chart">
                {simOption && (
                  <ReactECharts option={simOption} notMerge onEvents={simEvents} style={{ height: simChartZoomed ? 340 : 300 }} />
                )}
              </div>
            </div>
            {simChartMinWidth > 640 && (
              <p className="mt-1 text-[11px] text-stone-400">← 图表已按 K 线数量加宽，可左右滑动查看买卖点 →</p>
            )}
            {simChartZoomed && (
              <p className="mt-1 text-[11px] text-stone-400">
                分时 K 线较多，图中先放大显示开头约 40 根；拖动图下方滑块（或在图上左右拖动）查看其他时段，拖滑块两端可调整放大范围。
              </p>
            )}
            <div className="text-[11px] text-stone-500 mt-1 leading-relaxed space-y-0.5">
              <p>
                红线网格净值 · 蓝线股价（归一）·{' '}
                <span className="inline-block w-3.5 h-3.5 rounded-full bg-emerald-600 text-white text-[9px] font-bold text-center leading-[14px]">B</span>{' '}
                买入 ·{' '}
                <span className="inline-block w-3.5 h-3.5 rounded-full bg-rose-600 text-white text-[9px] font-bold text-center leading-[14px]">S</span>{' '}
                卖出（回测成交）
              </p>
              <p>
                每个标记都贴在对应那根 K 线的股价点上。同一根 K 线同方向成交多笔时合并为一个标记，右上角小数字是笔数，例如{' '}
                <span className="font-semibold text-emerald-700">B3</span> 表示这根 K 线买入 3 笔，
                <span className="font-semibold text-rose-700">S2</span> 表示卖出 2 笔。同一根既有买入又有卖出时，S 紧贴股价点上方、B 紧贴下方。
              </p>
              <p>鼠标移到或点一下某一天，图下方会列出该根 K 线每一笔的买入/卖出、成交价和数量。</p>
            </div>

            <div className="mt-2 rounded-lg border border-stone-100 bg-stone-50/60 px-3 py-2 text-[12px]" data-testid="bar-fills">
              {pickedBar != null && barFills.get(pickedBar) ? (
                (() => {
                  const g = barFills.get(pickedBar)!
                  const nb = g.items.filter((f: any) => f.side === 'buy').length
                  const ns = g.items.filter((f: any) => f.side === 'sell').length
                  return (
                    <>
                      <div className="font-semibold text-stone-800">
                        {g.label}　成交 {g.items.length} 笔
                        {nb ? `（买入 ${nb}${ns ? `，卖出 ${ns}` : ''}）` : ns ? `（卖出 ${ns}）` : ''}
                      </div>
                      <div className="mt-1 space-y-0.5">
                        {g.items.map((f: any, k: number) => (
                          <div key={k} className="text-stone-700">
                            <span className={f.side === 'buy' ? 'text-emerald-600 font-semibold' : 'text-rose-600 font-semibold'}>
                              {f.reason === 'init' ? '买入(初始底仓)' : f.side === 'buy' ? '买入' : '卖出'}
                            </span>
                            　成交价 {f.price}　数量 {Number(f.qty).toLocaleString()} 份
                          </div>
                        ))}
                      </div>
                    </>
                  )
                })()
              ) : pickedBar != null ? (
                <span className="text-stone-500">
                  {String(data?.simulation?.equity_series?.[pickedBar]?.date ?? '').replace('T', ' ').slice(0, 16)}　这根 K 线没有成交
                </span>
              ) : (
                <span className="text-stone-500">鼠标移到或点一下图上的某一天，这里列出该根 K 线每一笔的买入/卖出、成交价和数量。</span>
              )}
            </div>

            {anchorCmp && <AnchorComparison cmp={anchorCmp} />}
          </section>

          {/* 同口径样本外 */}
          {data.oos_validation && <OosValidation oos={data.oos_validation} />}

          {/* 配置单 */}
          {cs && (
            <section className="xh-card overflow-hidden xh-sheet">
              <div className="px-4 py-3 border-b border-stone-100 flex items-center justify-between gap-2 bg-gradient-to-r from-orange-50 to-white">
                <div>
                  <h2 className="text-[16px] font-bold text-stone-900">{cs.title || '网格配置单'}</h2>
                  <div className="text-[11px] text-orange-700 mt-0.5">{cs.framing}</div>
                </div>
                <button className="xh-btn shrink-0 whitespace-nowrap" onClick={copySheet}>
                  {copied === 'ok' ? '已复制' : copied === 'fail' ? '复制失败' : '一键复制'}
                </button>
              </div>
              {cs.anchor_split_note && (
                <div className="mx-4 mt-3 rounded-lg bg-orange-50 border border-orange-100 px-3 py-2 text-[12px] text-orange-800 leading-relaxed" data-testid="anchor-split-note">
                  {cs.anchor_split_note}
                  {cs.backtest_grid?.note ? <div className="mt-1 text-stone-600">{cs.backtest_grid.note}</div> : null}
                </div>
              )}
              {cs.broker_note && (
                <div className="mx-4 mt-2 rounded-lg bg-amber-50 border border-amber-100 px-3 py-2 text-[12px] text-amber-800 leading-relaxed" data-testid="broker-note">
                  实盘差异提示：{cs.broker_note}
                </div>
              )}
              <div className="p-4 space-y-0">
                <SheetRow k="涨跌类型" v={cs.price_type} />
                <SheetRow
                  k="波段基准价"
                  v={cs.basis === 'latest_close'
                    ? `${cs.anchor_price}（最新收盘价 ${cs.anchor_date ?? ''}）`
                    : `${cs.anchor_price}（回测窗首根 K 线 ${cs.anchor_date ?? ''} 开盘价）`}
                  emphasis
                />
                {cs.backtest_grid && (
                  <SheetRow
                    k="回测锚点"
                    v={`${cs.backtest_grid.anchor_price}（回测窗首日 ${cs.backtest_grid.anchor_date ?? ''} 开盘价，仅用于历史验证；回测格线 ${cs.backtest_grid.lower} ~ ${cs.backtest_grid.upper}）`}
                  />
                )}
                {anchorCmp?.center_anchor && (
                  <SheetRow
                    k="中枢锚点（参考）"
                    v={
                      anchorCmp.center_anchor.ok
                        ? `锚点 ${anchorCmp.center_anchor.anchor_price}（整个回测窗价格波动中枢，有前视）· 超额 Alpha ${pct(anchorCmp.center_anchor.alpha)} · 买入 ${stepPct(anchorCmp.center_anchor.buy_delta)} / 卖出 ${stepPct(anchorCmp.center_anchor.sell_delta)} · 切分 ${anchorCmp.center_anchor.fund_slices ?? '—'} 笔${anchorCmp.center_anchor.search_boundary_note ? ' · ' + anchorCmp.center_anchor.search_boundary_note : ''}`
                        : `对照不可用：${anchorCmp.center_anchor.reason || '—'}`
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
                    {asymmetric ? '已开启（按回测窗开始前的趋势调整买卖步长）' : '关闭（对称）'}
                    <button type="button" className="ml-2 text-[12px] text-orange-600 xh-tap" onClick={() => load()}>
                      应用
                    </button>
                  </label>
                </div>
                <SheetRow k="下一次买入价" v={cs.next_buy_price != null ? `< ${cs.next_buy_price}` : '—'} />
                <SheetRow k="下一次卖出价" v={cs.next_sell_price != null ? `> ${cs.next_sell_price}` : '—'} />
                <SheetRow k="当前股价" v={`${cs.current_price}（${cs.current_price_date}）`} />
                <SheetRow k="状态" v={cs.entry_label} />
                <SheetRow k="每次买卖数量" v={`${cs.quantity_per_grid} 份 · 约切分 ${cs.fund_slices} 笔`} emphasis />
                {gp?.ok && gp.at_anchor && (
                  <SheetRow
                    k="每格利润(估算)"
                    v={`约 ${money(gp.at_anchor.net)} 元/格（已扣费）`}
                    emphasis
                  />
                )}
                <SheetRow k="建议初始底仓" v={`${cs.suggested_initial_inventory} 份（需先手动买入）`} />
                {cs.holdings && (
                  <SheetRow k="你当前持仓" v={`${cs.holdings.user_holdings} 份 · ${cs.holdings.label}`} emphasis />
                )}
                {cs.max_position != null && (
                  <SheetRow k="最大持仓(建议)" v={`${cs.max_position} 份`} />
                )}
                {cs.cash_plan && <SheetRow k="资金核算" v={cs.cash_plan.note} />}
                {cs.small_capital_warning?.text && (
                  <div className="my-2 rounded-lg bg-rose-50 border border-rose-100 px-3 py-2 text-[12px] text-rose-700 leading-relaxed" data-testid="small-cap-warning">
                    {cs.small_capital_warning.text}
                  </div>
                )}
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
              {cs.broker_form && <BrokerForm form={cs.broker_form} />}
              {gp?.ok && gp.at_anchor && <GridProfit gp={gp} />}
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
                {extreme.assumption || '以当前预算与回测网格设计测算'} · {extreme.disclaimer}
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
                      <td>峰值资金利用率</td>
                      <td>{pct(data.manual_step.system.metrics.capital_utilization)}</td>
                      <td>{pct(data.manual_step.manual.metrics.capital_utilization)}</td>
                    </tr>
                    <tr data-testid="manual-in-band">
                      <td>网内时间占比</td>
                      <td className={isInBandLow(data.manual_step.system.in_band_ratio) ? 'text-amber-700' : ''}>
                        {pct(data.manual_step.system.in_band_ratio, 1)}
                      </td>
                      <td className={isInBandLow(data.manual_step.manual.in_band_ratio) ? 'text-amber-700' : ''}>
                        {pct(data.manual_step.manual.in_band_ratio, 1)}
                      </td>
                    </tr>
                    <tr>
                      <td>空仓时间占比</td>
                      <td>{pct(data.manual_step.system.idle_cash_ratio, 1)}</td>
                      <td>{pct(data.manual_step.manual.idle_cash_ratio, 1)}</td>
                    </tr>
                  </tbody>
                </table>
              </div>
            )}
            {manualError ? (
              <div className="text-sm text-red-600 mt-2 font-semibold" data-testid="manual-error">{manualError}</div>
            ) : (
              data.manual_step && data.manual_step.ok === false && (
                <div className="text-sm text-red-600 mt-2">{data.manual_step.reason}</div>
              )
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
            {data.delivery?.dual_path ? (
              <DualPathCompare dp={data.delivery.dual_path} />
            ) : data.delivery?.path_note ? (
              <p className="mt-2 text-[11px] text-amber-800 bg-amber-50 border border-amber-100 rounded-lg px-3 py-2 leading-relaxed">
                {data.delivery.path_note}
              </p>
            ) : null}
            {!!data.delivery?.rows?.length && (
              <div className="mt-2 text-[12px] text-stone-500" data-testid="delivery-count">
                共 {data.delivery.rows.length} 笔成交（含初始底仓），下表显示全部
                {data.delivery.rows.length > 12 ? '，可在表格内上下滚动' : ''}
              </div>
            )}
            <div className="xh-scroll-hint sm:hidden">← 左右滑动查看更多 →</div>
            <div className="overflow-auto mt-3 max-h-[520px] rounded-lg border border-stone-100" data-testid="delivery-scroll">
              <table className="xh-table xh-delivery-table">
                <thead>
                  <tr>
                    <th className="xh-sticky-col">日期</th>
                    <th>方向</th>
                    <th>成交价</th>
                    <th>股数</th>
                    <th>持仓(成交后)</th>
                    <th>当期持仓占比</th>
                    <th>ROIC</th>
                    <th>全账户</th>
                    <th>基准</th>
                    <th>年化</th>
                  </tr>
                </thead>
                <tbody>
                  {(data.delivery?.rows || []).map((r: any, i: number) => (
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

function money(v: number | null | undefined) {
  if (v == null || Number.isNaN(v)) return '—'
  return Number(v).toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
}

function pctStr(v: number | null | undefined) {
  if (v == null || Number.isNaN(v)) return '—'
  return `${+(v * 100).toFixed(2)}%`
}

/** 每格利润：按当前网格参数估算的一格价差收益（已扣费），以及回测中真实完成的网格来回 */
function GridProfit({ gp }: { gp: any }) {
  const a = gp.at_anchor
  const rz = gp.realized
  const sameRange = Math.abs(gp.net_max - gp.net_min) < 0.005
  return (
    <div className="mx-4 mb-3 rounded-xl border border-emerald-100 bg-emerald-50/40 p-3" data-testid="grid-profit">
      <div className="text-[14px] font-bold text-stone-900">每格利润（按配置单参数估算）</div>
      <div className="mt-1.5 text-[13px] text-stone-700 leading-relaxed">
        在 <span className="font-semibold">{a.buy_price}</span> 买入、<span className="font-semibold">{a.sell_price}</span> 卖出{' '}
        {Number(gp.quantity_per_grid).toLocaleString()} 份：毛利润约 {money(a.gross)} 元，扣买入佣金 {money(a.fee_buy)} 元、卖出佣金{' '}
        {money(a.fee_sell)} 元后（成交价已按买卖各 1 跳滑点计），<span className="font-bold text-emerald-700">每格净利润约 {money(a.net)} 元（已扣费）</span>。
      </div>
      <div className="mt-1 text-[12px] text-stone-600 leading-relaxed">
        这一格是配置单波段基准价 {gp.anchor_price}（最新收盘价）附近的一格，每格份数与上方配置单一致。
        {gp.asymmetric
          ? `非对称网格：买入步长 ${pctStr(gp.buy_delta)}、卖出步长 ${pctStr(gp.sell_delta)}，按相邻两条网格线的实际价差计算。`
          : `步长 ${pctStr(gp.buy_delta)}，按百分比。`}
        {sameRange
          ? ''
          : ` 各格价差随价位不同，全部 ${gp.pairs.length} 格的每格净利润约 ${money(gp.net_min)} ~ ${money(gp.net_max)} 元。`}
      </div>
      {gp.pairs?.length > 1 && (
        <div className="overflow-x-auto mt-2">
          <table className="xh-table xh-gp-table text-[12px]">
            <thead>
              <tr>
                <th>格（买入 → 卖出）</th>
                <th>毛利润</th>
                <th>两边佣金</th>
                <th>净利润</th>
              </tr>
            </thead>
            <tbody>
              {gp.pairs.map((p: any, i: number) => (
                <tr key={i} className={p === a || (p.buy_price === a.buy_price && p.sell_price === a.sell_price) ? 'bg-emerald-50 font-semibold' : ''}>
                  <td className="whitespace-nowrap">
                    {p.buy_price} → {p.sell_price}
                    {p.buy_price === a.buy_price && p.sell_price === a.sell_price ? '（基准价附近）' : ''}
                  </td>
                  <td>{money(p.gross)}</td>
                  <td>{money(p.fees)}</td>
                  <td>{money(p.net)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {rz && (
        <div className="mt-2 pt-2 border-t border-emerald-100 text-[12px] text-stone-700 leading-relaxed">
          <span className="font-semibold text-stone-800">回测实际完成的网格来回：</span>
          {rz.completed_cycles} 次，净利润合计 {money(rz.net_total)} 元（已扣费）
          {rz.net_avg != null ? `，平均每次 ${money(rz.net_avg)} 元` : ''}
          {rz.net_min != null ? `，单次 ${money(rz.net_min)} ~ ${money(rz.net_max)} 元` : ''}。
          {rz.open_grid_buys ? ` 另有 ${rz.open_grid_buys} 笔网格买入尚未卖出，未计入。` : ''}
          {rz.initial_inventory_sells
            ? ` 初始底仓卖出 ${rz.initial_inventory_sells} 次（净利润合计 ${money(rz.initial_inventory_net_total)} 元），没有对应的网格买入，不计入网格来回。`
            : ''}
          <div className="text-[11px] text-stone-400 mt-0.5">{rz.note}{rz.basis_note ? ' ' + rz.basis_note : ''}</div>
        </div>
      )}
      <div className="text-[11px] text-stone-400 mt-1.5 leading-relaxed">{gp.note}</div>
    </div>
  )
}

function stepPct(v: number | null | undefined) {
  if (v == null || Number.isNaN(v)) return '—'
  return `${(v * 100).toFixed(1)}%`
}

/** 首日开盘锚点（主口径） vs 中枢锚点（参考）并排 */
function AnchorComparison({ cmp }: { cmp: any }) {
  const c = cmp?.center_anchor
  const f = cmp?.first_open_anchor
  const gap = cmp?.alpha_gap_center_minus_first_open
  const cell = (side: any, main: boolean) => (
    <div className={`rounded-2xl border p-3.5 ${main ? 'border-orange-100 bg-gradient-to-b from-orange-50 to-white' : 'border-stone-200 bg-stone-50/60'}`}>
      <div className="flex items-center justify-between gap-2">
        <div className={`text-[13px] font-bold ${main ? 'text-orange-700' : 'text-stone-700'}`}>{side?.label || (main ? '首日开盘锚点（主口径）' : '中枢锚点（参考）')}</div>
        <span className={`text-[10px] px-1.5 py-0.5 rounded-full font-semibold ${main ? 'bg-orange-100 text-orange-700' : 'bg-stone-200 text-stone-600'}`}>
          {main ? '主口径' : '参考'}
        </span>
      </div>
      {side?.ok ? (
        <>
          <div className="text-[11px] text-stone-500 mt-2">超额 Alpha</div>
          <div className={`text-[26px] font-black tracking-tight ${main ? 'text-orange-600' : 'text-stone-800'}`}>{pct(side.alpha)}</div>
          <div className="mt-2 text-[12px] text-stone-600 leading-relaxed">
            锚点 {side.anchor_price ?? '—'}
            {main
              ? side.anchor_date
                ? `（回测段首根 K 线 ${side.anchor_date} 开盘价）`
                : '（首日开盘）'
              : '（整个回测窗的价格波动中枢，有前视）'}
            <br />
            买入 {stepPct(side.buy_delta)} · 卖出 {stepPct(side.sell_delta)} · 切分 {side.fund_slices ?? '—'} 笔
            {side.search_boundary_note ? (
              <>
                <br />
                <span className="text-amber-700">{side.search_boundary_note}</span>
              </>
            ) : null}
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
        <div className="text-[14px] font-bold text-stone-800">锚点对照：首日开盘（主） vs 中枢（参考）</div>
        {gap != null && (
          <span className="text-[12px] text-stone-500">
            中枢 − 首日开盘 = {gap >= 0 ? '+' : ''}
            {(gap * 100).toFixed(2)} 个百分点
          </span>
        )}
      </div>
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 mt-2.5">
        {cell(f, true)}
        {cell(c, false)}
      </div>
      {cmp?.note && <p className="text-[11px] text-stone-400 mt-2 leading-relaxed">{cmp.note}</p>}
    </div>
  )
}


/** 券商条件单逐项对照：每个输入框照填什么 */
function BrokerForm({ form }: { form: any }) {
  const groups: string[] = []
  for (const f of form.fields || []) if (!groups.includes(f.group)) groups.push(f.group)
  return (
    <div className="mx-4 mb-3 rounded-xl border border-sky-100 bg-sky-50/40 p-3" data-testid="broker-form">
      <div className="text-[14px] font-bold text-stone-900">{form.title}</div>
      <div className="text-[11px] text-stone-500 mt-0.5">左列是券商 App 网格条件单里的输入框，右列照着填；「一键复制」的文本里也带这份对照。</div>
      {groups.map((g) => (
        <div key={g} className="mt-2">
          <div className="text-[12px] font-semibold text-sky-800">{g}</div>
          <div className="mt-1 divide-y divide-sky-100 rounded-lg bg-white border border-sky-100">
            {(form.fields || []).filter((f: any) => f.group === g).map((f: any) => (
              <div key={f.key} className="px-2.5 py-2 sm:flex sm:gap-3">
                <div className="sm:w-[190px] shrink-0 text-[12px] text-stone-500">{f.field}</div>
                <div className="min-w-0">
                  <div className="text-[13px] font-semibold text-stone-900">
                    {f.value}
                    {f.copy_note ? <span className="ml-1 text-[11px] font-normal text-stone-500">（{f.copy_note}）</span> : null}
                  </div>
                  {f.note && <div className="text-[11px] text-stone-500 mt-0.5 leading-relaxed">{f.note}</div>}
                </div>
              </div>
            ))}
          </div>
        </div>
      ))}
      <p className="mt-2 text-[11px] text-stone-600 leading-relaxed">{form.aliases}</p>
      <p className="mt-1 text-[10px] text-stone-400 leading-relaxed">
        {form.disclaimer} 参考：
        {(form.sources || []).map((s: any, i: number) => (
          <span key={i}>
            {i ? '；' : ''}
            <a className="underline" href={s.url} target="_blank" rel="noreferrer">{s.label}</a>
          </span>
        ))}
      </p>
    </div>
  )
}

/** 同口径样本外：前窗选参 → 本窗验证，与窗口内结果并列 */
function OosValidation({ oos }: { oos: any }) {
  const ins = oos.in_sample || {}
  const o = oos.oos || {}
  const sel = oos.selected || {}
  const rows: [string, any, any, boolean][] = [
    ['全账户收益', ins.full_account_return, o.full_account_return, true],
    ['超额 Alpha', ins.alpha, o.alpha, true],
    ['网格净贡献', ins.grid_net_contribution, o.grid_net_contribution, true],
    ['最大回撤', ins.max_drawdown, o.max_drawdown, true],
    ['网内时间占比', ins.in_band_ratio, o.in_band_ratio, true],
    ['空仓时间占比', ins.idle_cash_ratio, o.idle_cash_ratio, true],
    ['成交笔数', ins.trade_count, o.trade_count, false],
    ['真闭环次数（较少路径）', ins.grid_cycles_min, o.grid_cycles_min, false],
  ]
  return (
    <section className="xh-card p-4" data-testid="oos-validation">
      <div className="flex items-center justify-between gap-2">
        <h2 className="text-[16px] font-bold text-stone-900">同口径样本外验证</h2>
        <span className="text-[11px] text-stone-400">
          前窗 {oos.train_start ?? '—'} ~ {oos.train_end ?? '—'} 选参 → 本窗 {oos.test_start ?? '—'} ~ {oos.test_end ?? '—'} 验证
        </span>
      </div>
      {oos.ok ? (
        <>
          <p className="mt-1 text-[12px] text-stone-600">
            前窗按同一套规则选出：买入 {pctStr(sel.buy_delta)} / 卖出 {pctStr(sel.sell_delta)} · 切分 {sel.n_slices} 笔（窗口内寻优得到的是 买入{' '}
            {pctStr(ins.buy_delta)} / 卖出 {pctStr(ins.sell_delta)} · {ins.n_slices} 笔）。
          </p>
          {sel.train_in_band_fallback && (
            <p className="mt-1 text-[12px] text-amber-700" data-testid="oos-in-band-fallback">
              前窗同样走势偏单边：没有任何一组参数让价格有一半以上的时间停在网格内，前窗参数是兜底选择（前窗网内占比 {pct(sel.train_in_band_ratio, 1)}）。
            </p>
          )}
          <div className="overflow-x-auto mt-2">
            <table className="xh-table text-[12px]">
              <thead>
                <tr>
                  <th></th>
                  <th>窗口内寻优（事后选参）</th>
                  <th>样本外（参数在本窗开始前已定）</th>
                  <th>差值</th>
                </tr>
              </thead>
              <tbody>
                {rows.map(([k, a, b, isPct]) => (
                  <tr key={k}>
                    <td className="whitespace-nowrap">{k}</td>
                    <td>{isPct ? pct(a) : a ?? '—'}</td>
                    <td className="font-semibold">{isPct ? pct(b) : b ?? '—'}</td>
                    <td className="text-stone-500 whitespace-nowrap">
                      {a == null || b == null ? '—' : isPct ? `${((b - a) * 100).toFixed(2)} 个百分点` : `${Number(b) - Number(a)}`}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      ) : (
        <p className="mt-2 text-[13px] text-amber-700">样本外验证不可用：{oos.reason || '—'}</p>
      )}
      <p className="mt-2 text-[11px] text-stone-400 leading-relaxed">{oos.note} 适用性评分里的「样本外」两项也取自这里。</p>
    </section>
  )
}

/** 交割单与上方卡片：双路径平均 vs 单路径（O-L-H-C） */
function DualPathCompare({ dp }: { dp: any }) {
  const fmt = (v: any) => (v == null ? '—' : Number(v).toLocaleString('zh-CN', { maximumFractionDigits: 2 }))
  return (
    <div className="mt-2 rounded-lg border border-amber-100 bg-amber-50 px-3 py-2 text-[12px] text-amber-900" data-testid="dual-path">
      <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
        <div>
          <div className="text-[11px] text-amber-700">双路径平均期末权益（上方卡片口径）</div>
          <div className="font-bold">{fmt(dp.equity_avg)} 元 · {pct(dp.return_avg)}</div>
          <div className="text-[11px] text-amber-700">成交约 {dp.trade_count_avg ?? '—'} 笔（两路径 {dp.trade_count_ohlc ?? '—'} / {dp.trade_count_olhc ?? '—'}）</div>
        </div>
        <div>
          <div className="text-[11px] text-amber-700">交割单单路径期末权益（O-L-H-C）</div>
          <div className="font-bold">{fmt(dp.equity_olhc)} 元 · {pct(dp.return_display)}</div>
          <div className="text-[11px] text-amber-700">本表成交 {dp.rows_trade_count ?? '—'} 笔（不含初始底仓）</div>
        </div>
        <div>
          <div className="text-[11px] text-amber-700">差额（单路径 − 平均）</div>
          <div className="font-bold">{fmt(dp.equity_diff)} 元</div>
        </div>
      </div>
      <div className="mt-1.5 text-[11px] leading-relaxed text-amber-800">{dp.explain}</div>
    </div>
  )
}
